import time
import gc
from math import isclose, isfinite
from pathlib import Path
import sys
import os
import json
import re
import traceback

import numpy as np

from project_config import ensure_cst_on_sys_path, get_error_packages_dir

ensure_cst_on_sys_path()

# 从同级目录导入 evaluator
from .evaluator import (analyze_spectrum, analyze_time_spectrum, extract_bandwidth,
                        extract_freq_point, get_time_domain_metric, _preview, _read_curve)
from .error_packager import ErrorPackager
from .signal_diagnosis import SIGNAL_SUFFIX, diagnose, diagnose_spectrum, unknown_report
from .task_runtime import task_status_flags


class NoEditableParameters(ValueError):
    pass


def validate_project_parameters(config):
    path = Path(config["cstPath"])
    if path.suffix.lower() != ".cst" or not path.is_file():
        raise ValueError("请选择存在的 .cst 项目文件")
    params = parse_cst_parameters(str(path), require_numeric=True)
    if config.get("projectParameterStamp"):
        from .project_evidence import parameter_stamp
        if config["projectParameterStamp"] != parameter_stamp(path, params):
            raise ValueError("工程参数来源、复制模式或原始数值已改变，请重新读取变量并核对基准。")
    if params:
        missing = {p["name"] for p in config.get("paramsList", [])}.difference(params)
        if missing:
            raise ValueError("工程可编辑参数中未找到：" + "、".join(sorted(missing)))
    return params


def _numeric_parameters(rows):
    """Only import literal numbers. Replacing a formula with its latest value breaks its dependencies."""
    params = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, expr = row.get("name"), row.get("expr")
        if not isinstance(name, str) or not name.strip() or isinstance(expr, bool):
            continue
        try:
            value = float(expr)
        except (ValueError, TypeError, OverflowError):
            continue
        if isfinite(value):
            params[name] = value
    return params


def parse_cst_parameters(cst_path, *, require_numeric=False):
    """副本优先使用 .cst 内的参数，直接运行时优先读取工程目录中的可编辑参数。"""
    if not cst_path or not str(cst_path).strip() or not Path(cst_path).name:
        return {}
    project = Path(cst_path)
    folder = project.with_suffix("")
    table = folder / "Model" / "Parameters.json"
    from_package = False
    try:
        from .job_files import prefer_packed_model
        from .tube_describe import _packed_entries, PROJECT_FILES
        key = "Model/Parameters.json"
        text = None
        if prefer_packed_model(project):
            packed = _packed_entries(project, PROJECT_FILES)
            from_package = bool(packed)
            text = packed.get(key)
            if from_package and not text:
                return {}  # 包内存在建模历史，禁止拼入同名旧目录中的参数。
        elif not table.is_file():
            text = _packed_entries(project, (key,)).get(key)
        if text is None and table.is_file():
            text = table.read_text(encoding="utf-8-sig")
        if text:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("parameters"), list):
                # Don't recover formulas as constants from an older Model.par.
                if data["parameters"]:
                    values = _numeric_parameters(data["parameters"])
                    if not values and require_numeric:
                        raise NoEditableParameters("工程参数表中只有公式或非数值参数，不允许改写派生参数")
                    return values
    except NoEditableParameters:
        raise
    except (OSError, ValueError):
        pass

    if from_package:
        return {}
    legacy = folder / "Model" / "Model.par"
    if not legacy.is_file():
        candidates = list(folder.rglob("Model.par"))
        if len(candidates) != 1:
            return {}
        legacy = candidates[0]
    for encoding in ("utf-8-sig", "gbk", "latin-1"):
        try:
            lines = legacy.read_text(encoding=encoding).splitlines()
        except UnicodeDecodeError:
            continue
        except OSError:
            return {}
        rows = []
        for line in lines:
            key, sep, field = line.partition("=")
            if sep:
                value = field.strip().removesuffix(";").strip()
                if value.startswith('"') and value.endswith('"'):
                    value = value[1:-1]
                rows.append({"name": key.strip(), "expr": value})
        values = _numeric_parameters(rows)
        if rows and not values and require_numeric:
            raise NoEditableParameters("旧版工程参数表中没有可编辑的数值参数")
        return values
    return {}


def _log(message):
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    print(message.encode(encoding, errors="backslashreplace").decode(encoding), flush=True)


def _license_error(message):
    text = str(message).casefold()
    return any(token in text for token in ("license", "licence", "flexnet", "许可证", "授权失败"))


def _wait_for_bo_postprocessing(modeler, result_wait, stop_requested, retry_log):
    # The primary solver can go idle while secondary quantities are still being evaluated.
    def poll():
        try:
            # 两轮轮询共用一次状态重读机会。
            if any(entry["stage"] == "result_read" for entry in retry_log):
                info = modeler.get_solver_run_info()
            else:
                info = _read_once_more(modeler.get_solver_run_info, retry_log, stop_requested)
            state = str(info.get("state") or "").strip().upper()
            if not state or state == "UNKNOWN":
                raise RuntimeError(info.get("message") or "CST 未返回求解状态")
            return {**info, "state": state}
        except InterruptedError:
            raise
        except Exception as exc:
            raise RuntimeError(f"无法确认 CST 后处理状态：{exc}") from exc

    time.sleep(max(5.0, result_wait))
    info = poll()
    window_seconds = 30
    for window in range(2):
        deadline = time.monotonic() + window_seconds
        for _ in range(window_seconds):
            if info.get("state") != "RUNNING":
                return info
            if stop_requested():
                raise InterruptedError("User stopped the task manually.")
            if time.monotonic() >= deadline:
                break
            time.sleep(1.0)
            info = poll()
        if info.get("state") != "RUNNING":
            return info
        if stop_requested():
            raise InterruptedError("User stopped the task manually.")
        if window == 0:
            # 只续等本次仿真。此时不能再次提交、更改参数或读取上一轮的结果。
            retry_log.append({"stage": "postprocessing", "error": f"等待 CST 后处理结束超时（{window_seconds} s）"})
            _log(f"  [CST] 后处理仍在运行，继续等本次结果，最多再等 {window_seconds} s")
    raise RuntimeError(f"等待 CST 后处理结束超时（两轮共 {2 * window_seconds} s，状态仍为 RUNNING）")


def _file_timestamp(path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _last_solver_run(result_dir):
    # CST 为每个参数点追加一个独立 JSON 文档。
    decoder = json.JSONDecoder()
    remaining = (result_dir / "simulation_overview.json").read_text(encoding="utf-8-sig").lstrip()
    overview = {}
    while remaining:
        overview, end = decoder.raw_decode(remaining)
        remaining = remaining[end:].lstrip()
    return overview["solver_runs_and_tasks"]["solver_run"]


def _saved_baseline_id(result_dir, previous_writes, *, final=False):
    """探测启动时允许尚未写完。正常完成后若已有记录互相矛盾，禁止回退到 Run 0。"""
    try:
        for name in ("Model.log", "simulation_overview.json"):
            before = previous_writes.get(name)
            after = _file_timestamp(result_dir / name)
            if after is None or (before is not None and after <= before):
                if final and before is not None:
                    raise RuntimeError(f"PIC {name} 未更新，不能确认本次结果")
                return None
        log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace").lower()
        if "solver finished successfully" not in log or "*** error ***" in log:
            if final:
                raise RuntimeError("PIC Model.log 缺少成功记录或含有错误，已拒绝读取旧结果")
            return None
        ids = re.findall(r"creating parametric 1d results for run id\s+(\d+)\b", log)
        run = _last_solver_run(result_dir)
        run_id = run.get("opt_par_run_id")
        if type(run.get("return_code")) is not int or run["return_code"] != 1:
            if final:
                raise RuntimeError("PIC 本轮求解返回码异常，已拒绝读取旧结果")
            return None
        if ids and type(run_id) is int and run_id > 0 and int(ids[-1]) == run_id:
            return run_id
        if final and ids and (type(run_id) is not int or int(ids[-1]) != run_id):
            raise RuntimeError("PIC 完成日志与求解记录中的 Run ID 不一致")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if final:
            raise RuntimeError(f"无法核对本次 PIC 求解记录：{exc}") from exc
    return None


def _verified_pic_run_id(project, result_dir, previous_writes, target_paths, *, baseline=None):
    """Corroborate the generic PIC API error with this run's native artifacts."""
    def reject(reason):
        _log(f"  [CST] PIC 结果复核未通过：{reason}")
        return None

    try:
        for name, before in previous_writes.items():
            after = _file_timestamp(result_dir / name)
            if after is None or (before is not None and after <= before):
                return reject(f"{name} 缺失或未更新")

        model_log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace").lower()
        if "solver finished successfully" not in model_log or "*** error ***" in model_log:
            return reject("Model.log 缺少正常完成记录或含有错误")
        evaluated = set()
        if "Postprocessing.log" in previous_writes:
            post_log = (result_dir / "Postprocessing.log").read_text(encoding="utf-8", errors="replace")
            # 文件可能保留上一次的完成行，只能采用最后一轮后处理的记录。
            latest = post_log.rpartition("Template based post-processing started at:")[2]
            section, finished, _ = latest.partition("Template based post-processing finished at:")
            if not finished:
                return reject("后处理未记录完成")
            if re.search(r"(?im)(?:^\s*|\*+\s*|:\s*)(?:error|fatal|failed|aborted)\b", latest):
                return reject("后处理日志含有错误")
            evaluated = {name.casefold() for name in re.findall(
                r"(?im)^[ \t]*Evaluating[ \t]+'(.+)'[ \t]*:[ \t]*\d+(?:[.,]\d+)?[ \t]*s[ \t]*$", section)}

        run = _last_solver_run(result_dir)
        run_id = run["opt_par_run_id"]
        if type(run["return_code"]) is not int or run["return_code"] != 1 or type(run_id) is not int or run_id <= 0:
            return reject("求解返回码或 Run ID 无效")
        messages = project.get_messages()
        if any(str(message["type"]).upper() in {"ERROR", "FATAL"} for message in messages):
            return reject("CST 消息窗口存在错误")
        ids = re.findall(r"creating parametric 1d results for run id\s+(\d+)\b", model_log)
        if ids and int(ids[-1]) != run_id:
            return reject("Model.log 与 simulation_overview.json 的 Run ID 冲突")
        if not any(message["text"] == "Successfully finished Secondary Quantity Evaluation."
                   for message in messages):
            # CST 2024.5 的 PIC 可以完成模板后处理却不发送该通知。
            # 要求本轮两份原生记录明确指向同一 Run，且模板确实求值并完成。
            # 后续仍须验证当前及编号 Run 的参数与每条目标路径。
            templates = {p.replace("/", "\\").rsplit("\\", 1)[-1].casefold() for p in target_paths
                         if p.replace("/", "\\").casefold().startswith("tables\\")}
            if not (ids and run.get("solver_used") == "PD Particle in Cell" and templates):
                return reject("无二次量完成通知，且缺少同一 Run 的 PIC 及模板求值记录")
            if baseline is not None:
                # 保留原有的证据门槛。即使路径填错，也能在已完成的这一轮上修正后重新核对。
                baseline.update(run_id=run_id, evaluated=sorted(evaluated))
            if templates - evaluated:
                return reject("本轮未完成目标模板：" + "、".join(sorted(templates - evaluated)))
            _log(f"  [CST] 缺少二次量完成通知，使用本轮 PIC Run ID {run_id} 和模板完成日志交叉验证")
        return run_id
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        return reject(f"{type(exc).__name__}：{exc}")


def _run_completed(result_dir, previous_writes):
    """PIC 这一轮运行在 CST 自己写的记录里是不是正常算完的（12-11 加，停止指令发出后才用）：
    Model.log 是启动这一轮时重写的，里面要有 “solver finished successfully”、没有出错；simulation_overview.json 是
    追加的，最后一段是这一轮，return_code 得是 1。是返回 True，不是返回 False，读不出来返回 None（不下结论）。"""
    try:
        after = _file_timestamp(result_dir / "Model.log")
        before = previous_writes.get("Model.log")
        if after is None or (before is not None and after <= before):
            return False
        log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace").lower()
        if "solver finished successfully" not in log or "*** error ***" in log:
            return False

        # On abort, a fresh log accompanied by a previous run's exit code
        # cannot confirm that the current point completed normally.
        name = "simulation_overview.json"
        before = previous_writes.get(name)
        after = _file_timestamp(result_dir / name)
        if before is not None and (after is None or after <= before):
            return False
        return _last_solver_run(result_dir)["return_code"] == 1
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _scaled(value, multiplier):
    """Transform one scalar and never pass non-finite values into storage."""
    if value is None:
        return None
    result = float(value) * multiplier
    return result if isfinite(result) else None


def _run_parameters(values, required):
    params = {}
    for name, value in values.items():
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if isfinite(number):
            params[name] = number
    missing = sorted(required - params.keys())
    if missing:
        raise ValueError("本次运行缺少有效参数：" + "、".join(missing))
    return params


class RunResults:
    """给通用指标提取器提供单次运行视图。仅缓存这一次的结果，严禁退回 Run 0。"""

    def __init__(self, tree, run_id, required):
        self.tree = tree
        self.run_id = run_id
        self.params = _run_parameters(tree.get_parameter_combination(run_id), required)
        self.items = {}

    def get_3d(self):
        return self

    def get_result_item(self, path):
        if path not in self.items:
            item = self.tree.get_result_item(path, self.run_id)
            if item.run_id != self.run_id or item.treepath != path:
                raise ValueError(f"结果路径或运行编号不一致：{path}")
            if _run_parameters(item.get_parameter_combination(), self.params.keys()) != self.params:
                raise ValueError(f"结果的参数与本次运行不一致：{path}")
            self.items[path] = item
        return self.items[path]


def _extract_target(res, cfg, stable_time, *, raise_read_errors=False):
    """One target, one result-tree read. Missing measurements stay missing."""
    name, path = cfg["name"], cfg["path"].strip()
    method = cfg.get("extractMethod", "time_mean")
    multiplier = float(cfg.get("multiplier", 1.0))
    if not isfinite(multiplier) or not multiplier:
        raise ValueError("量纲系数须为非零有限数")
    curve = name + "_curve"
    if method in ("freq_peak", "time_fft"):
        if multiplier < 0:
            raise ValueError("频率量纲系数须为正数")
        target = cfg.get("target_val") if cfg.get("mode") == "target" else None
        limits = cfg.get("constraints") or {}
        gap = limits.get("max_diff") if limits.get("enable") else None
        if gap is None and limits.get("enable") and limits.get("max_side_ratio") is not None:
            gap = cfg.get("tolerance")
        # Both limits are specified in the unit of the returned frequency.
        # The spectrum itself stays in original CST units for plotting.
        target = float(target) / multiplier if target is not None else None
        gap = float(gap) / multiplier if gap is not None else None
        if method == "time_fft":
            frequency, ratio, spectrum = analyze_time_spectrum(
                res, path, stable_time, target, gap, raise_read_errors=raise_read_errors)
        else:
            frequency, ratio, spectrum = analyze_spectrum(
                res, path, target, gap, raise_read_errors=raise_read_errors, full_curve=True)
        metrics = {name: _scaled(frequency, multiplier) if frequency != -1 else -1, curve: spectrum}
        if ratio is not None:
            metrics[name + "_side_ratio"] = ratio
        metrics[name + SIGNAL_SUFFIX] = _signal_report(
            res, cfg, method=method, stable_time=stable_time, multiplier=multiplier,
            raise_read_errors=raise_read_errors, spectrum=spectrum, side_ratio=ratio)
        if method == "freq_peak" and spectrum is not None:
            # 整谱用于取峰和诊断，只有交给绘图与归档的曲线抽稀。
            metrics[curve] = _preview(spectrum["x"], spectrum["y"])
        return metrics

    if method == "0d_scalar":
        raw = np.asarray(res.get_3d().get_result_item(path).get_ydata())
        if raw.size != 1 or not np.isreal(raw).all():
            raise ValueError("单值提取规则需要一个实数读数")
        return {name: _scaled(np.real(raw).item(), multiplier)}

    if method == "bandwidth":
        data = extract_bandwidth(res, path, cfg.get("bw_threshold", -10.0),
                                 cfg.get("bw_compare", "less"), cfg.get("bw_freq_range"),
                                 raise_read_errors=raise_read_errors)
        metrics = {name: _scaled(data["value"], multiplier) if data["valid"] else None,
                   curve: data["curve"]}
        for field in ("start_freq", "end_freq", "center_freq"):
            metrics[f"{name}_{field}"] = data[field] if data["valid"] else None
        return metrics

    if method == "freq_point":
        required = cfg.get("require_extremum", False)
        extremum_type = cfg.get("extremum_type", "min") if required else None
        data = extract_freq_point(res, path, cfg.get("target_freq"), cfg.get("freq_interp", True), extremum_type,
                                  raise_read_errors=raise_read_errors)
        metrics = {name: _scaled(data["value"], multiplier) if data["valid"] else None,
                   name + "_actual_freq": data["actual_freq"] if data["valid"] else None,
                   curve: data["curve"]}
        if required:
            metrics[name + "_extremum_val"] = _scaled(data.get("extremum_val"), multiplier)
            metrics[name + "_extremum_freq"] = data.get("extremum_freq")
            metrics[name + "_is_extremum"] = float(data["is_extremum"]) if "is_extremum" in data else None
        return metrics

    if method == "time_mean":
        data = get_time_domain_metric(res, path, stable_time, raise_read_errors=raise_read_errors)
        return {name: _scaled(data["mean"], multiplier) if data["valid"] else None,
                curve: data["curve"], name + "_fluc_rel": data.get("fluc_rel"),
                name + "_fluc_abs": _scaled(data.get("fluc_abs"), abs(multiplier)),
                name + SIGNAL_SUFFIX: _signal_report(res, cfg, method=method, stable_time=stable_time,
                                                     multiplier=multiplier, raise_read_errors=raise_read_errors)}

    raise ValueError(f"无法识别的提取规则 {method}")


def _target_band(cfg, multiplier):
    """目标频带（中心，半宽），与提取主峰时用同一组数，并换算到频谱自己的单位。

    只对频率类提取有意义；没有目标值或没有带宽就返回 None，诊断里的峰值判定随之为未知。
    """
    if cfg.get("mode") != "target" or cfg.get("target_val") is None or not multiplier:
        return None
    limits = cfg.get("constraints") or {}
    gap = limits.get("max_diff") if limits.get("enable") else None
    if gap is None and limits.get("enable") and limits.get("max_side_ratio") is not None:
        gap = cfg.get("tolerance")
    try:
        return float(cfg["target_val"]) / float(multiplier), float(gap) / float(multiplier)
    except (TypeError, ValueError):
        return None


def _signal_report(res, cfg, *, method, stable_time, multiplier=1.0, raise_read_errors=False,
                   spectrum=None, side_ratio=None):
    """这一条结果路径的信号诊断。判不出来只记未知，不挡测量本身。

    时域路径（time_mean/time_fft）用原始时域样本判起振、稳态与后段；频谱路径（freq_peak）
    拿 analyze_spectrum 已经返回的谱判峰值，不再读一次结果树。
    """
    unit = cfg.get("outputUnit") or cfg.get("display") or None
    band = _target_band(cfg, multiplier) if method in ("freq_peak", "time_fft") else None
    try:
        if method == "freq_peak":
            if spectrum is None:
                return unknown_report(unit, "频谱读不出来，峰值与信号状态都记为未知")
            return diagnose_spectrum(spectrum["x"], spectrum["y"], band=band, value_unit=unit,
                                     side_ratio=side_ratio)
        samples = _read_curve(res, cfg["path"].strip(), raise_read_errors=raise_read_errors)
        if samples is None:
            return unknown_report(unit, "结果树读不出这条路径的曲线，信号状态记为未知")
        return diagnose(samples[0], samples[1], stable_start=stable_time, band=band, value_unit=unit,
                        check_peaks=method == "time_fft", side_ratio=side_ratio)
    except Exception as exc:                       # 诊断是附加读数，出错不拖垮测量
        return unknown_report(unit, f"信号诊断没有跑完：{exc}")


def _transient_read_error(exc):
    return isinstance(exc, OSError) or any(
        token in str(exc).casefold() for token in (
            "timed out", "timeout", "temporarily unavailable", "sharing violation", "being used",
            "file is locked", "正在使用", "被占用", "超时"))


def _retry_read(retry_log, stage, exc, stop_requested, **detail):
    if stop_requested():
        raise InterruptedError("User stopped the task manually.")
    _log(f"  [CST] 读取异常，稍后重读本次结果：{exc}")
    retry_log.append({"stage": stage, "error": str(exc), **detail})
    time.sleep(2.0)
    if stop_requested():
        raise InterruptedError("User stopped the task manually.")


def _read_once_more(read, retry_log, stop_requested, **detail):
    """只有临时文件占用、超时等访问错误可以在同一轮结果上重读一次。"""
    try:
        return read()
    except InterruptedError:
        raise
    except Exception as exc:
        if _license_error(exc) or not _transient_read_error(exc):
            raise
        _retry_read(retry_log, "result_read", exc, stop_requested, **detail)
    try:
        return read()
    except Exception as exc:
        retry_log[-1]["retry_error"] = str(exc)
        raise


def run_single_simulation(project, param_dict, targets_list, env_cfg, cst_path, cst_env=None):
    """
    执行单次 CST 仿真,提取特征并返回扁平化的物理量字典。
    支持动态目标列表解析与智能提取分发。
    所有优化、扫参与在线校验统一确认求解、结果归属和结果参数，旧设置无法跳过。
    """
    metrics = {}
    failed_param = None  # 记录 CST 参数写入失败的参数, 随报错包携带
    retry_log = []
    task_id = env_cfg.get("task_id")

    def stop_requested():
        return task_id and task_status_flags.get(task_id) in {"stopping", "stopped"}

    use_stable_time = env_cfg.get('useStableTime', True)
    try:
        stable_time = float(env_cfg.get('stableTime', 20.0)) if use_stable_time else None
        if stable_time is not None and not isfinite(stable_time):
            raise ValueError("稳态起点须为有限数")
        poll_interval = float(env_cfg.get('pollInterval', 15.0))
        solver_timeout = float(env_cfg.get('solverTimeout', 1800.0))
        if not all(isfinite(v) and v > 0 for v in (poll_interval, solver_timeout)):
            raise ValueError("轮询间隔和看门狗时限须为正的有限数")
        # 1. 写入参数
        modeler = project.model3d
        # 第一层预防: 写前确认 + 沉降等待
        # 上一轮求解器的后处理(Solver_PP/matrixcalc)可能仍在收尾, 且 is_solver_running 不可靠:
        # 主求解器退出即返回 False, 但 CST 内部后处理仍在占用。先等空闲+沉降, 再放行写入。
        _idle_wait = 0.0
        idle_ok = False
        while _idle_wait < 120.0:
            try:
                if not modeler.is_solver_running():
                    idle_ok = True
                    break
            except InterruptedError:
                raise
            except Exception as exc:
                if _license_error(exc):
                    raise
            if stop_requested():
                raise InterruptedError("User stopped the task manually.")
            time.sleep(1.0)
            _idle_wait += 1.0
        if not idle_ok:
            raise RuntimeError("CST 求解器仍在运行且 120s 内未退出, 拒绝写入参数(防竞态)")
        param_settle = float(env_cfg.get('paramSettle', 5.0))
        if param_settle > 0:
            time.sleep(param_settle)

        if stop_requested():
            raise InterruptedError("User stopped the task manually.")
        param_str = ', '.join(f'{k}={v}' for k, v in list(param_dict.items())[:3])
        _log(f"  [CST] 写入参数: {param_str}...")
        # 失败重试为可选保险而非主力(模态弹窗环境默认关闭): env paramRetry 设置次数, 每 5s 一次
        # Keep historical CST Run IDs in the private project.
        indices = {modeler.GetParameterName(i): i for i in range(modeler.GetNumberOfParameters())}
        precisions = env_cfg.get("parameterPrecision", {})
        changes = {}
        for name, value in param_dict.items():
            failed_param = f"{name}={value}"
            if name not in indices:
                raise ValueError(f"CST 项目中不存在参数 {name}")
            index = indices[name]
            expression = modeler.GetParameterSValue(index)
            if isinstance(expression, str) and name not in _numeric_parameters([{"name": name, "expr": expression}]):
                raise ValueError(f"CST 参数 {name} 由公式定义或不是数值常量，拒绝改写")
            if name in precisions:
                # Keep the editable CST expression in decimal form as well.
                literal = f"{value:.{precisions[name]}f}"
                if "." in literal:
                    literal = literal.rstrip("0").rstrip(".")
                if expression != literal:
                    changes[name] = literal
            elif not isclose(modeler.GetParameterNValue(index), value, rel_tol=1e-12):
                changes[name] = value
        for name, value in changes.items():
            failed_param = f"{name}={value}"
            if isinstance(value, str):
                modeler.StoreParameter(name, value)
            else:
                modeler.StoreDoubleParameter(name, float(value))
        if changes and modeler.RebuildOnParametricChange(False, False) is False:
            raise RuntimeError("CST 参数化重建失败")
        failed_param = None

        # 2. 非阻塞启动求解器并等待本轮完成证据。
        _log(f"  [CST] 启动求解器(非阻塞)... 轮询间隔 {poll_interval}s, 看门狗上限 {solver_timeout:.0f}s")
        native_dir = None
        previous_writes = {}
        target_paths = [target["path"].strip() for target in targets_list if (target.get("path") or "").strip()]
        if target_paths and modeler.get_active_solver_name() == "PT PIC":
            native_dir = Path(cst_path).with_suffix("") / "Result"
            names = ["Model.log", "simulation_overview.json"]
            if any(path.replace("/", "\\").casefold().startswith("tables\\") for path in target_paths):
                names.append("Postprocessing.log")
            previous_writes = {name: _file_timestamp(native_dir / name) for name in names}
        # 参数化重建后给前端一点沉降时间: 历史列表长的工程重建慢, 紧接着启动会报 "Simulation could not be started",
        # 且前端卡在"求解器运行中"(没有求解器进程, 工程也关不掉)。没给 rebuildSettle 时按建模历史树的长度算：
        # 每步 0.06 s、下限 3 s、上限 40 s（12-03 实测：12 腔 74 步 3 s 够，ACO FR 128 步要更长，C_260515 556 步要 30 s）
        if env_cfg.get('rebuildSettle') is None:
            try:
                history = Path(cst_path).with_suffix('') / 'Model' / '3D' / 'ModelHistory.json'
                steps = len(json.loads(history.read_text(encoding='utf-8')).get('history') or [])
            except Exception:  # noqa: BLE001 读不到历史树就按原来的默认 3 s
                steps = 50
            rebuild_settle = min(40.0, max(3.0, 0.06 * steps))
        else:
            rebuild_settle = float(env_cfg['rebuildSettle'])
        if rebuild_settle > 0:
            time.sleep(rebuild_settle)
        if stop_requested():
            raise InterruptedError("User stopped the task manually.")
        try:
            modeler.start_solver()
        except InterruptedError:
            raise                      # 停止指令, 不重试
        except Exception:
            # BO 的工程重开由任务层统一限次。启动接口抛错时求解器也可能在跑。
            metrics["_bo"] = {"start_exception": True}
            raise

        # 非阻塞启动后求解器进程可能尚未注册运行态: 先等到它确认真在运行,
        # 避免立即读成 False 而直接进入参数写入, 撞上"运行中写参数"的竞态
        _start_wait = 0.0
        confirmed_running = False
        while _start_wait < 60.0:
            try:
                if modeler.is_solver_running():
                    confirmed_running = True
                    break
            except InterruptedError:
                raise
            except Exception as exc:
                if _license_error(exc):
                    raise
            if stop_requested():
                try:
                    modeler.abort_solver()
                finally:
                    raise InterruptedError("User stopped the task manually.")
            if native_dir is not None and _saved_baseline_id(native_dir, previous_writes) is not None:
                # 短求解可能落在两次轮询之间，仍须有本轮两份日志和结果项互证。
                confirmed_running = True
                break
            time.sleep(1.0)
            _start_wait += 1.0

        if not confirmed_running:
            raise RuntimeError("CST 未进入求解状态，已拒绝读取该点的结果")

        elapsed = 0.0
        timed_out = False
        stopping = False
        while modeler.is_solver_running():
            # 停止检查：前端急停指令到达后，无需等待看门狗超时，直接中止求解器。
            # 发出中止后不在这一圈里往上走，等求解器真的停下（12-11）：它刚启动时常常不理会中止、照常把这一点算完，
            # 那样就照常读结果、记进记录；被中止的才算中断。最多等到看门狗上限
            if not stopping and stop_requested():
                stopping = True
                _log(f"  [CST] 收到停止指令({task_id})，中止求解器")
                try:
                    modeler.abort_solver()
                except Exception as abort_e:  # noqa: BLE001
                    _log(f"  [CST] abort_solver() 失败(仅记录): {abort_e}")
            # Recheck the running state at the deadline before aborting. A short
            # final poll can still contain a perfectly successful completion.
            if elapsed >= solver_timeout:
                # 疑似卡死: 中止求解器, 转成可捕获异常(自动触发报错打包+判死区)
                timed_out = True
                _log(f"  [CST] ⚠️ 求解器运行 {elapsed:.0f}s 仍未结束, 判定疑似卡死, 中止求解器")
                try:
                    modeler.abort_solver()
                except Exception as abort_e:  # noqa: BLE001
                    _log(f"  [CST] abort_solver() 失败(仅记录): {abort_e}")
                break
            wait = min(poll_interval, solver_timeout - elapsed)
            time.sleep(wait)
            elapsed += wait

        if timed_out:
            if stopping:
                raise InterruptedError("User stopped the task manually.")
            raise RuntimeError(f"CST 求解器疑似卡死(超过 {solver_timeout:.0f}s 未结束), 已中止")
        if stopping and env_cfg.get("requireFreshResults") is False:
            raise InterruptedError("User stopped the task manually.")

        result_wait = float(env_cfg.get('resultWaitTime', 3.0))
        try:
            run_info = _wait_for_bo_postprocessing(modeler, result_wait, stop_requested, retry_log)
        except RuntimeError:
            if stopping:                 # 停止之后后处理没等到头：和以前一样按中断算，不记成求解失败
                raise InterruptedError("User stopped the task manually.") from None
            raise
        _log(f"  [CST] 求解器结束 (耗时 {elapsed:.0f}s)，保存项目...")
        solver_state = str(run_info.get("state") or "").strip().upper()
        solver_message = run_info.get("message") or f"CST 求解状态为 {solver_state}"
        verify_pic = (native_dir is not None and solver_state == "ERROR"
                      and solver_message.strip() == "Terminated on unknown error")
        failed = solver_state not in {"SUCCESS", "FINISHED", "COMPLETED", "DONE"} and not verify_pic
        try:
            project.save()
        except InterruptedError:
            raise
        except Exception as exc:
            if failed:
                raise RuntimeError(f"{solver_message}；工程保存也失败：{exc}") from exc
            raise
        if stopping and (failed or (native_dir is not None and _run_completed(native_dir, previous_writes) is not True)):
            # 中止生效了（接口报的是中止，或者 CST 自己的记录里没有这一轮算完的痕迹）：这一点算中断
            raise InterruptedError("User stopped the task manually.")
        if failed:
            raise RuntimeError(solver_message)
        if stopping:
            _log(f"  [CST] 停止指令到达后求解器没有理会中止、照常把这一点算完了（耗时 {elapsed:.0f}s），照常读结果")

        # 3. 等待 CST 将结果写入磁盘
        _log(f"  [CST] 等待 {result_wait}s 让结果写入磁盘...")
        time.sleep(result_wait)

        baseline = {} if env_cfg.get("verifyBaseline") else None
        if verify_pic:
            verified_run_id = _verified_pic_run_id(project, native_dir, previous_writes, target_paths,
                                                   baseline=baseline)
        else:
            verified_run_id = _saved_baseline_id(native_dir, previous_writes, final=True) if native_dir is not None else None
        if baseline is not None and (not verify_pic or verified_run_id is not None or baseline):
            # 仅在求解已正常保存（或 PIC 有本轮完成依据）后允许在该 Run 上重读。
            baseline.setdefault("run_id", verified_run_id or 0)
            if not verify_pic and verified_run_id is not None:
                baseline.update(run_id=verified_run_id, saved_pic=True)
            metrics.setdefault("_bo", {})["baseline"] = baseline
        if verify_pic and verified_run_id is None:
            raise RuntimeError(solver_message)

        # 4. 校验结果文件
        import cst.results
        cst_dir = os.path.splitext(cst_path)[0]
        # CST 结果通常在 .results 目录下
        results_dir = cst_dir + '.results'
        if os.path.exists(results_dir):
            result_files = os.listdir(results_dir)
            total_size = sum(os.path.getsize(os.path.join(results_dir, f)) for f in result_files if os.path.isfile(os.path.join(results_dir, f)))
            _log(f"  [CST] 结果目录: {len(result_files)} 个文件, 总大小 {total_size / 1024:.1f} KB")

        # 5. 打开结果文件（带重试）
        res = None
        for attempt in range(3):
            try:
                res = cst.results.ProjectFile(cst_path, allow_interactive=True)
                break
            except InterruptedError:
                raise
            except Exception as open_e:
                _log(f"  [CST] ⚠️ 打开结果文件失败 (尝试 {attempt+1}/3): {open_e}")
                if _license_error(open_e) or attempt == 2:
                    raise RuntimeError(f"无法打开 CST 结果文件：{open_e}") from open_e
                _retry_read(retry_log, "result_open", open_e, stop_requested)

        if res is None:
            raise RuntimeError(f"无法打开 CST 结果文件 (已重试 3 次): {cst_path}")
        tree = _read_once_more(res.get_3d, retry_log, stop_requested)
        def check_parameters(current, label):
            mismatched = [name for name, value in param_dict.items()
                          if name not in current or not isclose(current[name], value, rel_tol=1e-10)]
            if mismatched:
                raise RuntimeError(f"CST {label} 的参数与本次提交不一致：{', '.join(mismatched)}")

        if param_dict and (verify_pic or verified_run_id is None):
            current = _read_once_more(lambda: tree.get_parameter_combination(0), retry_log, stop_requested)
            check_parameters(current, "当前 Run")
        if verified_run_id is not None:
            # 与外部导入共用同一套编号结果视图，避免通过复核后又回退至 Run 0。
            res = _read_once_more(lambda: RunResults(tree, verified_run_id, param_dict.keys()),
                                  retry_log, stop_requested)
            check_parameters(res.params, f"Run ID {verified_run_id}")
            for path in (target_paths if verify_pic else []):
                ids = _read_once_more(lambda: tree.get_run_ids(path), retry_log, stop_requested)
                if not {0, verified_run_id}.issubset(ids):
                    raise RuntimeError(f"CST Run ID {verified_run_id} 缺少本轮结果路径 {path}")
                _read_once_more(lambda: res.get_result_item(path), retry_log, stop_requested)
            _log(f"  [CST] 已核对本轮 PIC 完成记录和 Run ID {verified_run_id}")
        elif param_dict and target_paths:
            res = _read_once_more(lambda: RunResults(tree, 0, param_dict.keys()), retry_log, stop_requested)
            check_parameters(res.params, "Run ID 0")

        # 6. 每个结果路径独立处理，不用占位零冒充本轮实测。
        for cfg in targets_list:
            name = cfg.get("name")
            if not name or not (cfg.get("path") or "").strip():
                continue
            try:
                if isinstance(res, RunResults) and not verify_pic:
                    path = cfg["path"].strip()
                    ids = _read_once_more(lambda: tree.get_run_ids(path), retry_log, stop_requested)
                    if res.run_id not in ids:
                        raise ValueError(f"Run ID {res.run_id} 缺少本次输出路径 {path}")
                extracted = _read_once_more(lambda: _extract_target(res, cfg, stable_time, raise_read_errors=True),
                                            retry_log, stop_requested, target=name)
            except InterruptedError:
                raise
            except Exception as exc:
                if _license_error(exc):
                    raise
                if baseline is not None:
                    baseline.setdefault("read_errors", {})[name] = str(exc)[:240]
                _log(f"⚠️ 指标 [{name}] 提取失败，记录为缺失。原因: {exc}")
                metrics[name] = None
                continue
            if extracted.get(name) is None:
                _log(f"⚠️ 指标 [{name}] 无有效读数，请检查路径、提取规则及测量范围。")
            metrics.update(extracted)

    except InterruptedError as exc:
        # 急停指令：直接穿透，交由任务层做 stopped 收尾，不判死区、不打包报错
        if retry_log:
            exc.retry_log = retry_log
        raise
    except Exception as e:
        # 外层的 try-except 现在只负责捕捉"致命错误"
        # 例如:CST 软件卡死、求解器彻底报错没跑完、文件读写权限被拒等
        metrics['error'] = str(e)
        _log(f"❌ CST 致命仿真失败: {e}")
        _log(f"   完整堆栈:\n{traceback.format_exc()}")
        # 报错自动打包: 参数快照 + CST 日志 + 项目文件清单, 供带回本地分析
        try:
            ErrorPackager(
                name=env_cfg.get('jobName', 'cst_run'),
                out=str(get_error_packages_dir()),
                cfg={'params': param_dict, 'env_cfg': env_cfg},
                project=os.path.splitext(cst_path)[0],
                extra={'cst_path': cst_path, 'failed_param': failed_param},
            ).capture()
        except Exception as pack_e:
            _log(f"⚠️ 报错打包失败(不影响主流程): {pack_e}")
    finally:
        try:
            del res
        except:
            pass
        gc.collect()

    if retry_log:
        metrics.setdefault("_bo", {})["retry_log"] = retry_log
    return metrics
