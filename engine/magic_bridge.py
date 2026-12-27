"""MAGIC3D 进程管理及兼容旧模板的独立脚本接口。

本机手动复核使用 configured_solver 读取配置，由 magic_queue 负责进程。
输入由 magic_rebuild 构建并静态反读。generate_deck、extract_results、
verify_point 和 verify_best 仅供旧模板脚本兼容使用。
"""
import json
import logging
import math
import re
import tempfile
import subprocess
import time
from pathlib import Path

import numpy as np

from typing import Optional
from project_config import get_magic_config
from .bo_cold import UNIT_SCALES
from .magic_installation import describe

logger = logging.getLogger(__name__)

_magic_defaults = get_magic_config()
MAGIC_EXE = _magic_defaults["exe"]
TEMPLATE_DIR: Optional[Path] = (
    Path(_magic_defaults["template_dir"]) if _magic_defaults["template_dir"] else None
)
TEMPLATE_NAME = "A12_pic_1M.m3d"
_LEGACY_TEMPLATE_NAME = "CTX12_pic_1M.m3d"


def _resolve_magic_exe() -> str:
    configured = get_magic_config()["exe"]
    exe = configured or MAGIC_EXE
    if not exe:
        raise FileNotFoundError("未配置 MAGIC 可执行文件路径，请在“设置 -> 仿真软件路径”中填写 MAGIC 路径。")
    return exe


def _resolve_template_dir() -> Path:
    configured = get_magic_config()["template_dir"]
    if configured:
        return Path(configured)
    if TEMPLATE_DIR is not None:
        return TEMPLATE_DIR
    raise FileNotFoundError("未配置 MAGIC 模板目录，请在“设置 -> 仿真软件路径”中填写模板目录。")

# deck 中参数名到模板行的映射（跟 source_and_validation.json 一致）
DECK_PARAMS = {
    "anode_cavity_r": "anode_cavity_r",
    "anode_cavity_angle": "anode_cavity_angle",
    "cathode_r": "cathode_r",
    "slot_angle": "slot_angle",
    "slot_z2": "slot_z2",
    "plug_angle": "plug_angle",
    "slot_z1": "slot_z1",   # 派生参数（centeredSlot 联动）
}
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_ASSIGNMENTS = {
    **{name: (re.escape(symbol), "degrees" if name.endswith("_angle") else "mm", 1)
       for name, symbol in DECK_PARAMS.items()},
    "Va": ("CTXVoltageMax", "kilovolts", 1000),
    "Bz": (r"FUNCTION[ \t]+CTXBz[ \t]*\([ \t]*r[ \t]*,[ \t]*phi[ \t]*,[ \t]*z[ \t]*\)", "tesla", 1),
}


def _replace_literal(text, name, value):
    """仅替换一个明确赋值的数值，保留原单位、分号、注释及正号。"""
    symbol, unit, divisor = _ASSIGNMENTS[name]
    prefix = rf"^[ \t]*{symbol}[ \t]*=[ \t]*"
    if len(re.findall(prefix, text, re.M | re.I)) != 1:
        raise ValueError(f"MAGIC 模板中 {name} 必须恰好赋值一次")
    pattern = re.compile(rf"{prefix}(?P<number>{_NUMBER})[ \t]*{unit}[ \t]*;[ \t]*(?:!.*)?$",
                         re.M | re.I)
    match = pattern.search(text)
    number = float(value) / divisor
    if not match or not math.isfinite(number):
        raise ValueError(f"MAGIC 参数 {name} 数值、单位或语句格式不支持，要求 {unit} 和分号")
    sign = "+" if match["number"].startswith("+") and number >= 0 else ""
    rendered = str(int(number)) if number.is_integer() else str(number)
    out = text[:match.start("number")] + sign + rendered + text[match.end("number"):]
    verified = pattern.search(out)
    if not verified or float(verified["number"]) != number:
        raise ValueError(f"MAGIC 参数 {name} 写入后校验失败")
    return out


def generate_deck(params: dict, output_dir: Path) -> Path:
    """从模板生成参数化的 MAGIC deck。

    params: 物理单位参数 dict（与 policy.physical() 输出同格式）。
    返回生成的 .m3d 文件路径。
    """
    directory = _resolve_template_dir()
    template = directory / TEMPLATE_NAME
    if not template.exists() and (directory / _LEGACY_TEMPLATE_NAME).is_file():
        template = directory / _LEGACY_TEMPLATE_NAME
    if not template.exists():
        raise FileNotFoundError(f"MAGIC 模板不存在: {template}")

    text = template.read_text(encoding="utf-8")

    for name in _ASSIGNMENTS:
        if name in params:
            text = _replace_literal(text, name, params[name])
    if not params.keys() & _ASSIGNMENTS.keys():
        raise ValueError("没有可写入 MAGIC 模板的参数")

    output_dir.mkdir(parents=True, exist_ok=True)
    deck_path = output_dir / "verify.m3d"
    deck_path.write_text(text, encoding="utf-8")
    logger.info("MAGIC deck 已生成: %s", deck_path)
    return deck_path


def configured_solver() -> Path:
    """Manual verification uses only the local solver setting, never an imported executable path."""
    raw = get_magic_config()["exe"]
    if not raw:
        raise FileNotFoundError("请在设置的「MAGIC 求解与归档」中选择 MAGIC3D 可执行文件")
    try:
        return Path(describe(raw)["path"])
    except (ValueError, OSError) as exc:
        raise FileNotFoundError(f"MAGIC3D 路径无效，请重新验证求解器 · {exc}") from exc


def _wait(process, timeout, is_stopping, progress):
    if is_stopping is None:
        return process.wait(timeout=timeout)
    started, reported = time.monotonic(), 0.
    while True:
        elapsed = time.monotonic() - started
        if is_stopping():
            raise InterruptedError("已按要求停止本次 MAGIC 复核")
        if timeout is not None and elapsed >= timeout:
            raise subprocess.TimeoutExpired("MAGIC", timeout)
        if progress and elapsed - reported >= 20:
            reported = elapsed
            try:
                progress(int(elapsed))
            except Exception:
                logger.exception("MAGIC 进度通知失败")
        try:
            return process.wait(timeout=1.)
        except subprocess.TimeoutExpired:
            continue


def run_magic(deck_path: Path, timeout: Optional[int] = 14400, *, expected_sha256=None,
              is_stopping=None, before_launch=None, progress=None) -> dict:
    """Run a single owned process. Automatic runs require an audited, immutable input."""
    deck_path = Path(deck_path)
    work_dir, log_path = deck_path.parent, deck_path.with_suffix(".log")
    launched = False
    start = time.monotonic()

    def result(error=None, code=None, *, stopped=False):
        return {"completed": error is None, "error": error, "returncode": code,
                "log_path": str(log_path) if log_path.is_file() else None,
                "launched": launched, "stopped": stopped, "elapsed": round(time.monotonic()-start, 1)}

    if deck_path.is_symlink() or not deck_path.is_file():
        return result("MAGIC 输入文件不存在或为链接")
    if (any(p.exists() or p.is_symlink() for p in (log_path, work_dir/"Observe_Table.txt",
                                                   deck_path.with_suffix(".sum"))) or any(work_dir.glob("h*.csv"))):
        return result("工作目录有历史输出，须使用新目录")
    try:
        exe = str(configured_solver()) if expected_sha256 is not None else _resolve_magic_exe()
        if not Path(exe).is_file():
            return result("MAGIC 可执行文件不存在")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        listing = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, errors="replace", timeout=10, creationflags=flags)
        if listing.returncode != 0:
            return result("无法确认 MAGIC 进程状态")
        if "magic3d" in listing.stdout.lower() or "magic2d" in listing.stdout.lower():
            return result("另一个 MAGIC 实例正在运行，未启动第二个求解器")
        if is_stopping and is_stopping():
            return result("用户已停止，未启动 MAGIC", stopped=True)
        if expected_sha256 is not None:
            from .magic_source import fingerprint
            if fingerprint(deck_path) != expected_sha256:
                return result("MAGIC 输入文件在反读后已改变")
        if before_launch:
            before_launch()
        if is_stopping and is_stopping():
            return result("用户已停止，未启动 MAGIC", stopped=True)
        if expected_sha256 is not None and (deck_path.is_symlink() or fingerprint(deck_path) != expected_sha256):
            return result("MAGIC 输入文件在提交前已改变")
        start = time.monotonic()
        process = subprocess.Popen([exe, deck_path.name], cwd=str(work_dir),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, creationflags=flags)
        launched = True
        try:
            code = _wait(process, timeout, is_stopping, progress)
        except BaseException as exc:
            # Never kill any unrelated MAGIC instance, even after a stop or a failed callback.
            process.kill()
            process.wait(timeout=10)
            if isinstance(exc, InterruptedError):
                return result(str(exc), stopped=True)
            if isinstance(exc, subprocess.TimeoutExpired):
                return result(f"MAGIC 超时 ({timeout}s)")
            raise
        if code != 0:
            return result(f"MAGIC 退出码 {code}", code)
        if not log_path.is_file() or log_path.is_symlink():
            return result("没有本次运行的完成日志", code)
        if expected_sha256 is not None:
            if deck_path.is_symlink() or fingerprint(deck_path) != expected_sha256:
                return result("MAGIC 输入文件在运行过程中改变，结果无法归属", code)
        with log_path.open("r", encoding="utf-8", errors="replace") as log:
            success = False
            for line in log:
                if "*** ERROR ***" in line:
                    return result("MAGIC 日志有错误", code)
                if "Simulation completed successfully" in line:
                    success = True
            if not success:
                return result("MAGIC 日志缺少成功标记", code)
    except (OSError, subprocess.SubprocessError) as exc:
        return result(f"MAGIC 运行失败: {exc}")
    return result(code=code)


def _axis_scale(label, units):
    part = re.split(r"\$\$\$|\bRANGE\s*\(", str(label), maxsplit=1)[0].strip()
    match = re.search(r"[\[(]([^()\[\]]+)[\])]\s*$", part)
    return units.get(match.group(1).strip() if match else part)


def extract_results(work_dir: Path, stable_start_ns: Optional[float] = 30.0) -> dict:
    """从 MAGIC 输出的 h*.csv 文件提取稳态指标。

    stable_start_ns: 稳态窗口起点（纳秒），与 CST env.stableTime 同语义。
    返回格式与 cst_wrapper.run_single_simulation 一致。
    """
    metrics = {}
    csv_files = sorted(work_dir.glob("h*.1.csv"))
    if not csv_files:
        return {"error": "MAGIC 输出目录中没有 h*.csv 文件"}

    issues = []
    stable_start_s = stable_start_ns * 1e-9 if stable_start_ns is not None else -math.inf
    raw = {}
    for csv_file in csv_files:
        try:
            data, meta = _parse_magic_csv(csv_file)
            if data is None:
                continue
            name = meta.get("name", "")
            scale = _axis_scale(meta.get("xlabel"), {"s": 1., "ms": 1e-3, "us": 1e-6,
                                                      "µs": 1e-6, "ns": 1e-9, "ps": 1e-12})
            if scale is None:
                issues.append(f"{csv_file.name} 时间单位未知")
                continue
            factor = 1.
            if "FIELD_POWER" in name.upper():
                factor = _axis_scale(meta.get("ylabel"), UNIT_SCALES["power"])
                if factor is None:
                    if meta.get("ylabel"):
                        issues.append(f"{csv_file.name} 功率单位未知")
                        continue
                    issues.append(f"{csv_file.name} 无纵轴单位，沿用 FIELD_POWER 的 W 约定")
                    factor = 1.
            mask = data["t"] * scale >= stable_start_s
            stable = data["v"][mask] * factor
            if len(stable) < 5:
                continue
            mean = float(np.mean(stable))
            fluc = float(np.max(np.abs(stable - mean)))
            raw[csv_file.stem] = {"name": name, "mean": mean, "fluc": fluc,
                                   "ylabel": meta.get("ylabel", "")}
        except Exception as exc:
            issues.append(f"{csv_file.name} 解析失败: {exc}")

    # 根据 name 字段映射到标准指标
    for key, info in raw.items():
        name = info["name"].upper()
        m, f = info["mean"], info["fluc"]

        if "FIELD_POWER" in name and "@RFPROBE" in name and "FILTER" not in name:
            # RF 输出功率（原始单位 W，除以 1e9 转 GW）
            metrics["功率 (GW)"] = m / 1e9
            metrics["功率 (GW)_fluc_rel"] = f / max(abs(m), 1e-12)
        elif "FIELD_POWER" in name and "@DCINLET" in name:
            metrics["输入功率 (W)"] = m
        elif "FIELD_POWER" in name and "E.J_PARTICLE" in name:
            metrics["粒子做功 (W)"] = m
        elif "FIELD_POWER" in name and "RFABSORB" in name:
            metrics["吸收段功率 (W)"] = m
        elif "FIELD_INTEGRAL" in name and "@DCGAP" in name:
            metrics["二极管电压 (V)"] = m
        elif "FIELD_ENERGY" in name:
            metrics["储能 (J)"] = m

    # 效率 = RF 输出 / 输入功率
    if "功率 (GW)" in metrics and "输入功率 (W)" in metrics:
        metrics["效率 (%)"] = metrics["功率 (GW)"] * 1e9 / max(abs(metrics["输入功率 (W)"]), 1e-12) * 100

    # 从 FFT CSV 提取频率
    freq = _extract_frequency_from_fft(work_dir, issues)
    if freq is not None:
        metrics["频率 (GHz)"] = freq

    if not any(k for k in metrics if k != "error"):
        metrics.setdefault("error", "未能提取任何有效指标")
    if issues:
        metrics["_issues"] = issues
    return metrics


def _parse_magic_csv(path):
    """解析 MAGIC 输出的 CSV（含元数据头 + t,v 数据）。

    格式:
    "name","FIELD_INTEGRAL E.DL @DCGAP-#1.1"
    "xlabel","Time (s) $$$RANGE(...)"
    "ylabel","Voltage (V) $$$RANGE(...)"
    t,v
    1.72E-12,3.77
    ...
    """
    lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    if len(lines) < 5:
        return None, {}

    meta = {}
    for line in lines[:5]:
        if line.startswith('"') and '","' in line:
            parts = line.split('","', 1)
            if len(parts) == 2:
                meta[parts[0].strip('"').strip().lower()] = parts[1].rstrip('"').strip()

    data_start = 0
    for i, line in enumerate(lines):
        if line.strip().lower() == "t,v":
            data_start = i + 1
            break
    else:
        for i, line in enumerate(lines):
            try:
                float(line.split(",")[0])
                data_start = i
                break
            except (ValueError, IndexError):
                continue

    times, values = [], []
    for line in lines[data_start:]:
        parts = line.strip().split(",")
        if len(parts) >= 2:
            try:
                t, v = float(parts[0]), float(parts[1])
                if not (math.isfinite(t) and math.isfinite(v)):
                    raise ValueError("读数含非有限数值")
                times.append(t)
                values.append(v)
            except ValueError:
                continue

    if len(times) < 10:
        return None, meta
    return {"t": np.array(times), "v": np.array(values)}, meta


def _extract_frequency_from_fft(work_dir, issues=None):
    """先按横轴单位换算至 GHz，再筛选目标范围。没有可信单位时保留 CSV，不猜测。"""
    issues = [] if issues is None else issues
    for csv_file in sorted(work_dir.glob("h*.2.csv")):
        try:
            data, meta = _parse_magic_csv(csv_file)
        except (OSError, ValueError) as exc:
            issues.append(f"{csv_file.name} 解析失败: {exc}")
            continue
        if data is None:
            continue
        factor = _axis_scale(meta.get("xlabel"), UNIT_SCALES["frequency"])
        if factor is None:
            issues.append(f"{csv_file.name} 频率单位未知，未参与比较")
            continue
        freqs = data["t"] * factor
        mags = np.abs(data["v"])
        # 与原有频率验收范围一致，不能先让验收范围外的低频分量胜出再舍弃整条谱。
        mask = (freqs > 0.5) & (freqs < 20.0)
        if mask.sum() < 5 or not np.any(mags[mask]):
            issues.append(f"{csv_file.name} 在 0.5 至 20 GHz 之间没有足够的有效频谱数据")
            continue
        return float(freqs[mask][np.argmax(mags[mask])])
    return None


def _same_parameters(first, second):
    return (bool(first) and first.keys() == second.keys() and
            all(math.isclose(float(first[k]), float(second[k]), rel_tol=1e-12, abs_tol=1e-12)
                for k in first))


def _comparable(policy, metrics, label, family, unit):
    values = []
    for name, value in metrics.items():
        target = getattr(policy, "targets", {}).get(name) or {}
        if target.get("quantity") == family:
            source = target.get("outputUnit")
        else:
            match = re.fullmatch(rf"{label}\s*\(([^)]+)\)", name)
            if not match:
                continue
            source = match[1]
        units = UNIT_SCALES[family]
        if source in units and isinstance(value, (int, float)) and math.isfinite(value):
            values.append(value * units[source] / units[unit])
    return values[0] if len(values) == 1 else None


def verify_point(policy, x, work_dir: Path, *, record=None) -> dict:
    """由调用方明确传入配对记录，复算之间不共用输出。"""
    params = policy.physical(np.asarray(x))
    if record is not None:
        recorded = record.get("_params") or policy.physical(np.asarray(record["x"]))
        if not _same_parameters(params, recorded):
            return {"error": "CST 参数与复核点不一致", "agreement": {}}
    active = {p["name"] for p in policy.config.get("paramsList", []) if p.get("opt")}
    missing_parameters = active - (params.keys() & _ASSIGNMENTS.keys())
    if missing_parameters:
        return {"error": "MAGIC 模板未能映射本次优化变量：" + "、".join(sorted(missing_parameters)), "agreement": {}}
    work_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="run_", dir=work_dir))
    output = {"work_dir": str(run_dir), "agreement": {}, "cst": (record or {}).get("metrics") or {}}
    if params.keys() - _ASSIGNMENTS.keys():
        output["unmapped_parameters"] = sorted(params.keys() - _ASSIGNMENTS.keys())
    env = policy.config.get("env") or {}
    start = float(env.get("stableTime", 20)) if env.get("useStableTime", True) else None
    output["stable_start_ns"] = start
    try:
        deck_path = generate_deck(params, run_dir)
        run_result = run_magic(deck_path)
        output["run"] = run_result
        if not run_result["completed"]:
            return {**output, "error": run_result["error"]}
        magic_metrics = extract_results(run_dir, stable_start_ns=start)
    except (OSError, TypeError, ValueError) as exc:
        return {**output, "error": str(exc)}
    output.update(magic=magic_metrics, elapsed=run_result.get("elapsed"))
    if "error" in magic_metrics:
        return {**output, "error": f"MAGIC 结果提取失败: {magic_metrics['error']}"}
    missing = {}
    for label, family, unit in (("功率", "power", "GW"), ("频率", "frequency", "GHz"),
                                ("效率", "efficiency", "%")):
        key = f"{label} ({unit})"
        cst = _comparable(policy, output["cst"], label, family, unit)
        if key not in magic_metrics or cst is None:
            missing[key] = "MAGIC 缺测" if key not in magic_metrics else "CST 读数缺失、重复或单位不明确"
            continue
        value = magic_metrics[key]
        diff = value - cst
        output["agreement"][key] = {"magic": value, "cst": cst, "diff": diff,
                                    "rel_diff": diff / abs(cst) if cst else None}
    if missing:
        output["not_compared"] = missing
    if not output["agreement"]:
        output["error"] = "没有可比的同单位指标"
    return output


def verify_best(task_id: str, policy, state: dict, archive_root: Path) -> dict:
    """对 BO 任务的最优点执行 MAGIC 复算。"""
    best = policy.best(state["records"])
    if best is None:
        return {"error": "无可行最优点"}

    work_dir = archive_root / task_id / "magic_verify"
    result = verify_point(policy, np.array(best["x"]), work_dir, record=best)
    result["best_index"] = best["index"]

    # 写入归档
    report_path = archive_root / task_id / "magic_verify" / "comparison.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                           encoding="utf-8")
    return result
