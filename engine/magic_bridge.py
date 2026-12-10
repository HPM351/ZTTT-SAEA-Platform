"""MAGIC 仿真桥接层：从优化参数自动生成 deck、运行仿真、提取结果。

三个入口:
- generate_deck(template, params, output_dir) -> .m3d 文件
- run_magic(deck_path, timeout) -> 完成状态
- extract_results(work_dir, stable_start) -> 与 cst_wrapper 同格式的 metrics dict
- verify_point(policy, x, work_dir) -> 单点 BO→MAGIC 复算

用法（在优化完成后）:
    from engine.magic_bridge import verify_best
    report = verify_best(task_id, policy, state)
"""
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np

from typing import Optional
from project_config import get_magic_config

logger = logging.getLogger(__name__)

_magic_defaults = get_magic_config()
MAGIC_EXE = _magic_defaults["exe"]
TEMPLATE_DIR: Optional[Path] = (
    Path(_magic_defaults["template_dir"]) if _magic_defaults["template_dir"] else None
)
TEMPLATE_NAME = "CTX12_pic_1M.m3d"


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
VOLTAGE_PATTERN = re.compile(r"(CTXVoltageMax\s*=\s*\+)(\S+)")


def generate_deck(params: dict, output_dir: Path) -> Path:
    """从模板生成参数化的 MAGIC deck。

    params: 物理单位参数 dict（与 policy.physical() 输出同格式）。
    返回生成的 .m3d 文件路径。
    """
    template = _resolve_template_dir() / TEMPLATE_NAME
    if not template.exists():
        raise FileNotFoundError(f"MAGIC 模板不存在: {template}")

    text = template.read_text(encoding="utf-8")

    for name, deck_name in DECK_PARAMS.items():
        if name not in params:
            continue
        value = params[name]
        # 匹配 "param_name = value unit ;" 格式
        pattern = re.compile(rf"({deck_name}\s*=\s*)(\S+)(.*)")
        replacement = rf"\g<1>{_format_value(value, deck_name)}\g<3>"
        text, count = pattern.subn(replacement, text, count=1)
        if count == 0:
            logger.warning("deck 参数 %s 未在模板中找到", deck_name)

    # 电压替换
    if "Va" in params:
        va_kv = params["Va"] / 1000.0
        text, count = VOLTAGE_PATTERN.subn(rf"\g<1>{va_kv:.0f}kilovolts", text, count=1)
        if count == 0:
            logger.warning("deck 电压参数未找到")

    # 磁场替换（如果有 Bz）
    if "Bz" in params:
        text = re.sub(r"(0\.\d+)\s*tesla", f"{params['Bz']}tesla", text)

    output_dir.mkdir(parents=True, exist_ok=True)
    deck_path = output_dir / "verify.m3d"
    deck_path.write_text(text, encoding="utf-8")
    logger.info("MAGIC deck 已生成: %s", deck_path)
    return deck_path


def _format_value(value, name):
    """根据参数名决定单位后缀。"""
    if name in ("anode_cavity_angle", "slot_angle", "plug_angle"):
        return f"{value}degrees"
    if name == "Va":
        return f"{value/1000:.0f}kilovolts"
    return f"{value}mm"


def run_magic(deck_path: Path, timeout: int = 14400) -> dict:
    """运行 MAGIC 仿真，等待完成。

    返回 {"completed": bool, "log_path": str, "error": str or None}
    """
    work_dir = deck_path.parent
    deck_name = deck_path.stem

    # 检查是否有其他 MAGIC 实例在跑
    result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=10)
    if "magic3d" in result.stdout.lower() or "magic2d" in result.stdout.lower():
        return {"completed": False, "error": "另一个 MAGIC 实例正在运行",
                "log_path": None}

    # 启动 MAGIC
    magic_exe = _resolve_magic_exe()
    if not Path(magic_exe).is_file():
        return {"completed": False, "error": f"MAGIC 可执行文件不存在: {magic_exe}", "log_path": None}
    cmd = [magic_exe, deck_path.name]
    logger.info("启动 MAGIC: %s (工作目录 %s)", " ".join(cmd), work_dir)
    process = subprocess.Popen(cmd, cwd=str(work_dir),
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)

    # 轮询等待完成
    log_path = work_dir / f"{deck_name}.log"
    start = time.time()
    while time.time() - start < timeout:
        time.sleep(15)
        if process.poll() is not None:
            break
        if log_path.exists():
            content = log_path.read_text(encoding="utf-8", errors="replace")
            if "Simulation completed successfully" in content:
                break
            if "*** ERROR ***" in content:
                return {"completed": False, "error": "MAGIC 报错",
                        "log_path": str(log_path)}
    else:
        process.kill()
        return {"completed": False, "error": f"MAGIC 超时 ({timeout}s)",
                "log_path": str(log_path)}

    elapsed = time.time() - start
    if log_path.exists():
        content = log_path.read_text(encoding="utf-8", errors="replace")
        if "Simulation completed successfully" not in content:
            return {"completed": False, "error": "MAGIC 未能正常完成",
                    "log_path": str(log_path)}

    return {"completed": True, "error": None, "log_path": str(log_path),
            "elapsed": round(elapsed, 1)}


def extract_results(work_dir: Path, stable_start_ns: float = 30.0) -> dict:
    """从 MAGIC 输出的 h*.csv 文件提取稳态指标。

    stable_start_ns: 稳态窗口起点（纳秒），与 CST env.stableTime 同语义。
    返回格式与 cst_wrapper.run_single_simulation 一致。
    """
    metrics = {}
    csv_files = sorted(work_dir.glob("h*.1.csv"))
    if not csv_files:
        return {"error": "MAGIC 输出目录中没有 h*.csv 文件"}

    stable_start_s = stable_start_ns * 1e-9
    raw = {}
    for csv_file in csv_files:
        try:
            data, meta = _parse_magic_csv(csv_file)
            if data is None:
                continue
            name = meta.get("name", "")
            mask = data["t"] >= stable_start_s
            stable = data["v"][mask]
            if len(stable) < 5:
                continue
            mean = float(np.mean(stable))
            fluc = float(np.max(np.abs(stable - mean)))
            raw[csv_file.stem] = {"name": name, "mean": mean, "fluc": fluc,
                                   "ylabel": meta.get("ylabel", "")}
        except Exception as exc:
            logger.warning("解析 %s 失败: %s", csv_file.name, exc)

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
    freq = _extract_frequency_from_fft(work_dir)
    if freq is not None:
        metrics["频率 (GHz)"] = freq

    if not any(k for k in metrics if k != "error"):
        metrics.setdefault("error", "未能提取任何有效指标")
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
                times.append(t)
                values.append(v)
            except ValueError:
                continue

    if len(times) < 10:
        return None, meta
    return {"t": np.array(times), "v": np.array(values)}, meta


def _steady_stats(data, label, stable_start, unit):
    """从时序数据提取稳态窗口统计量。"""
    mask = data["t"] >= stable_start
    stable = data["v"][mask]
    if len(stable) < 5:
        return {}
    return {
        label: float(np.mean(stable)),
        f"{label}_fluc_rel": float(np.max(np.abs(stable - np.mean(stable))) / max(abs(np.mean(stable)), 1e-12)),
        f"{label}_fluc_abs": float(np.max(np.abs(stable - np.mean(stable)))),
    }


def _extract_frequency_from_fft(work_dir):
    """从 FFT 类 CSV (.2.csv) 提取主峰频率。"""
    for csv_file in work_dir.glob("h*.2.csv"):
        data, meta = _parse_magic_csv(csv_file)
        if data is None:
            continue
        # FFT 的 x 轴是频率（原始单位 GHz 或 Hz，取决于 MAGIC 设置）
        freqs = data["t"]
        mags = np.abs(data["v"])
        if len(freqs) < 10:
            continue
        # 排除直流和极低频
        mask = (freqs > 0.1) & (freqs < 20.0)
        if mask.sum() < 5:
            continue
        peak_freq = freqs[mask][np.argmax(mags[mask])]
        # MAGIC FFT 可能输出 GHz 或 Hz
        if peak_freq > 1e6:  # Hz → GHz
            peak_freq /= 1e9
        if 0.5 < peak_freq < 20.0:
            return float(peak_freq)
    return None


def verify_point(policy, x, work_dir: Path) -> dict:
    """单点 BO→MAGIC 复算：生成 deck、运行、提取结果、与 CST 记录对比。

    x: 归一化坐标 (numpy array)
    返回 {"magic": metrics, "cst": metrics, "agreement": {...}}
    """
    params = policy.physical(x)

    # 生成 deck
    deck_path = generate_deck(params, work_dir)

    # 运行
    run_result = run_magic(deck_path)
    if not run_result["completed"]:
        return {"error": run_result["error"]}

    # 提取结果
    magic_metrics = extract_results(work_dir)
    if "error" in magic_metrics:
        return {"error": f"MAGIC 结果提取失败: {magic_metrics['error']}"}

    # 找 CST 记录中同参数的点（如果有）
    cst_metrics = {}
    for r in getattr(policy, '_verify_records', []):
        if np.allclose(policy.physical(np.array(r["x"])), params, rtol=1e-6):
            cst_metrics = r.get("metrics", {})
            break

    # 一致性对比
    agreement = {}
    for key in ("功率 (GW)", "频率 (GHz)", "效率 (%)"):
        if key in magic_metrics and key in cst_metrics:
            diff = magic_metrics[key] - cst_metrics[key]
            agreement[key] = {
                "magic": magic_metrics[key],
                "cst": cst_metrics[key],
                "diff": diff,
                "rel_diff": diff / max(abs(cst_metrics[key]), 1e-12),
            }

    return {"magic": magic_metrics, "cst": cst_metrics, "agreement": agreement,
            "elapsed": run_result.get("elapsed")}


def verify_best(task_id: str, policy, state: dict, archive_root: Path) -> dict:
    """对 BO 任务的最优点执行 MAGIC 复算。"""
    best = policy.best(state["records"])
    if best is None:
        return {"error": "无可行最优点"}

    work_dir = archive_root / task_id / "magic_verify"
    result = verify_point(policy, np.array(best["x"]), work_dir)
    result["best_index"] = best["index"]

    # 写入归档
    report_path = archive_root / task_id / "magic_verify" / "comparison.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                           encoding="utf-8")
    return result
