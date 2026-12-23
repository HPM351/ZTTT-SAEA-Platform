"""GP 精度、异常样本与稳态窗口的离线回放（任务 11）。

回答三件事，全部离线、只读、不仿真：

1. **GP 到底准不准**：每个代理模型（主目标、每条约束、频率辅助）在逐点上收了多少训练样本、
   排除了谁、为什么；在**同一可比验证集**上的 MAE / RMSE、单位、两种尺度无关误差与 95%
   区间覆盖。预测一律用「该点被评估之前的记录」拟合（前缀决策），拟合与标准化都不看未来。
   旧版（pre_p0 / P0）与新版（工作树）在同一批点上各拟一次，差多少逐点写出来。
2. **异常样本**：哪些点被信号诊断判成异常峰、弱信号、后段失稳，各多少；分别开关
   可信度过滤 / 功率样本准入 / 异常处理 / 稳态窗口四个因素，算 2^4 全因子设计里
   可辨识的主效应与两两交互（三阶残差也报出来，不藏）。
3. **稳态窗口**：对有时序的点，把用户窗口与「整条记录、诊断起振点、诊断稳态点、0.5×、2×」
   逐个对照，报稳态、功率、频率与可行判定的变化——逐点报，不用汇总数字顶替波形。

数据来源分几层，结果里逐条标明（见 `PROVENANCE`）：

* **真实历史**：`saea_data.db` 的 tasks / individuals / waveforms（只读打开，不写原库）。
  波形表存着 `<指标>_curve`。时间平均曲线可能已抽样，FFT 输出是频谱。只有能确认
  采样来源且有足够时间样本的指标进入窗口对照。
* **离线重算**：曲线是 `_preview` 之后的预览（时域最多 2000 点、谱最多 4000 点，保留极值），
  按曲线复算的读数与库里存的读数会有预览带来的差，差多少逐点记在 `recheck` 里。
* **模型估计**：`gp()` 的预测与其标准差，不是观测。
* **合成夹具**：`gp_fixtures.py`，只用来验统计口径与切分，不当实物。
* **已核实的衍生材料**：`reports/cband_20261223/`（10 腔那一轮）只读来核对其口径与单位，
  不当原始波形、也不重算（本轮 10 腔的任务既不在库里，也不在 38 份存档里）。

数值口径全部复用现成实现，不在这里另写：

* 拟合与准入：`engine/bo_cold.py` 的 `gp` / `model_plan` / `_admission_rows` / `_fit_entry` /
  `_row_value` / `_ledger_item` / `Limit.scale`；
* 信号判定：`engine/signal_diagnosis.py` 的 `diagnose` / `diagnose_spectrum`
  （与 `engine/cst_wrapper.py:_signal_report` 同一组参数与兜底）；
* 读数提取：`engine/evaluator.py` 的 `get_time_domain_metric` / `analyze_spectrum` /
  `analyze_time_spectrum`（经 `curve_results` 把库里的曲线当结果树喂进去）；
* 去重、单位、分组、选点位置与单位不变性：`tools/bo_replay/trajectory.py` 与
  `search_report.py`（`decision_positions` / `unit_invariance` / `readings_of` / `cst_name`）。

命令（隔离工作树根目录下，`.venv` 是共享安装的链接）：

    set PYTHONPATH=.
    .venv\\Scripts\\python.exe -X utf8 -m tools.bo_replay.gp_report --fixture --out docs\\bo_replay\\out_gp
    .venv\\Scripts\\python.exe -X utf8 -m tools.bo_replay.gp_report --db INPUT_DB ^
        --out LOCAL_OUT --limit 6 --factorial-tasks 3 --window-tasks 3
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import time
import warnings
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import bo_cold                                                # noqa: E402
from engine import evaluator                                              # noqa: E402
from engine import signal_diagnosis as sd                                 # noqa: E402
from tools.bo_replay import gp_fixtures as gf                             # noqa: E402
from tools.bo_replay import search_report as sr                           # noqa: E402
from tools.bo_replay import trajectory as tr                              # noqa: E402
from tools.bo_replay import versions                                      # noqa: E402

#: 95% 区间的正态分位数（区间覆盖率用）。
Z = 1.959963985
#: 自举次数：小样本下 MAE 的不确定性用它给区间。种子写死在调用处，跑两次一样。
BOOTSTRAP = 2000

PROVENANCE = {
    "live_db": "只读数据库的 tasks / individuals / waveforms，按指标检查轴和采样来源",
    "offline_recompute": "按存下来的曲线复算读数；曲线是 _preview 后的预览（时域 2000 点、谱 4000 点）",
    "model_estimate": "gp() 的预测与标准差，不是观测",
    "fixture": "gp_fixtures.py 的合成夹具，只验统计口径与切分",
    "derived": "reports/cband_20261223/ 的汇总表，只核实口径与单位，不重算",
}

#: 四个可开关的因素。名字与说明随结果一起写出去，事后读得懂。
FACTORS = (("confidence", "可信度过滤：信号不可信的读数入不入模"),
           ("power", "功率样本准入：主目标只用达标可用读数，还是每条有读数的点都入模"),
           ("outlier", "异常处理：异常峰与后段失稳的点入不入模"),
           ("window", "稳态窗口：按用户的稳态窗截起振，还是整条记录都算"))
FACTOR_NAMES = tuple(name for name, _ in FACTORS)

#: 六个稳态窗口。名字与规则同样随结果写出。
WINDOWS = (("user", "用户窗口：config.env.stableTime（useStableTime 关时不截）"),
           ("full", "整条记录：不截起振"),
           ("onset", "诊断给的起振结束点"),
           ("steady", "诊断给的稳态起点"),
           ("short", "用户窗口的 0.5 倍"),
           ("long", "用户窗口的 2 倍"))
WINDOW_RULES = dict(WINDOWS)

MODEL_COLUMNS = ("task", "point", "version", "model", "kind", "metric", "unit", "direction",
                 "extract", "reliability", "training_count", "total", "observed", "predicted",
                 "sd", "error", "abs_error", "relative_error", "covered", "probability",
                 "noise_source", "alpha", "reason", "comparable", "training", "repeat")
ACCURACY_COLUMNS = ("task", "version", "model", "kind", "metric", "unit", "scored", "failed",
                    "mae", "rmse", "unit_spread", "relative_mae", "relative_rmse", "mean_abs",
                    "coverage", "mae_ci_low", "mae_ci_high", "mae_sem", "training_mean",
                    "training_min", "total_mean", "reasons", "comparable_only")
SWITCH_COLUMNS = ("task", "cell", "confidence", "power", "outlier", "window", "outcome",
                  "training_count", "scored", "mae", "rmse", "coverage", "unit",
                  "model", "points", "truth", "eligible_window_history")
OUTLIER_COLUMNS = ("task", "point", "metric", "kind", "label", "snr", "drift_verdict",
                   "drift_ratio", "steady_start", "window_covers", "admitted", "cause", "reason")
WINDOW_COLUMNS = ("task", "point", "metric", "window", "window_rule", "start", "mean",
                  "fluc_abs", "fluc_rel", "objective", "status", "feasible", "kind",
                  "drift_verdict", "covers", "frequency", "changed", "axis", "axis_unit",
                  "sample_origin", "unit", "eligible", "unavailable_reason", "feasibility_changed")
DOMAIN_COLUMNS = ("task", "project", "tube", "points", "usable", "trainable_alone",
                  "group", "holdout_points", "in_domain_error", "holdout_error",
                  "unit_check", "reason")
CROSS_COLUMNS = ("task", "tube", "group", "projects_in_tube", "pool_points", "pool_from",
                 "holdout_points", "holdout_error", "in_domain_error", "reason", "validation_positions",
                 "unit", "origin", "excluded")
POINT_COLUMNS = ("task", "point", "index", "phase", "label", "status_recorded", "status",
                 "rescored", "error", "objective", "objective_unit", "feasible", "coords_ok",
                 "curves", "recheck_max", "signal_kind", "signal_cause", "duplicates_of",
                 "signal_source", "recheck_notes")
VERSION_COLUMNS = ("task", "point", "model", "metric", "unit", "version", "observed",
                   "predicted", "training_count", "reason", "training", "noise_source", "sd",
                   "alpha", "comparable", "repeat")


# --------------------------------------------------------------------------------------
# 库里的曲线当结果树
# --------------------------------------------------------------------------------------

class _CurveItem:
    """一条曲线，冒充 CST 结果树里的 Item（evaluator._read_curve 只用到这两个方法）。"""

    def __init__(self, x, y):
        self._x = np.asarray(x, dtype=float)
        self._y = np.asarray(y, dtype=float)

    def get_xdata(self):
        return self._x

    def get_ydata(self):
        return self._y


class CurveResults:
    """把一个点的 {<指标>_curve: {"x":…, "y":…}} 当成 CST 结果树，让 evaluator 原样跑。

    只读、不仿真：`get_time_domain_metric` / `analyze_spectrum` / `analyze_time_spectrum`
    的口径一个字不改。缺的路径返回 None，于是读数照旧算缺失，不补零。
    """

    def __init__(self, curves):
        self._curves = {str(name): (list(value["x"]), list(value["y"]))
                        for name, value in (curves or {}).items()
                        if isinstance(value, dict) and value.get("x") and value.get("y")}

    def get_3d(self):
        return self

    def get_result_item(self, path):
        entry = self._curves.get(str(path).strip())
        return None if entry is None else _CurveItem(*entry)

    def names(self):
        return sorted(self._curves)


def curve_results(curves) -> CurveResults:
    return CurveResults(curves)


def target_band(cfg: dict, multiplier):
    """目标频带（中心，半宽）：与 cst_wrapper._target_band 同一组数与同一条兜底规则。"""
    if cfg.get("mode") != "target" or cfg.get("target_val") is None or not multiplier:
        return None
    limits = cfg.get("constraints") or {}
    gap = limits.get("max_diff")
    if gap is None and limits.get("enable") and limits.get("max_side_ratio") is not None:
        gap = cfg.get("tolerance")
    try:
        return float(cfg["target_val"]) / float(multiplier), float(gap) / float(multiplier)
    except (TypeError, ValueError):
        return None


def stable_start_of(config: dict):
    """这条任务的稳态窗起点（原时间轴单位）。没开稳态截取就是 None。"""
    env = (config or {}).get("env") or {}
    if not env.get("useStableTime"):
        return None
    try:
        value = env.get("stableTime")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def parameter_spans(config: dict) -> dict:
    """优化变量的取值区间：{变量名: (下限, 上限)}。"""
    spans = {}
    for parameter in (config or {}).get("paramsList") or []:
        if not parameter.get("opt"):
            continue
        spans[parameter["name"]] = (float(parameter["min"]), float(parameter["max"]))
    return spans


def coords_of(config: dict, params: dict):
    """参数取值 → 归一化坐标（engine 的 physical 是 low + 宽度·x，这里反解）。

    缺一个变量就整条坐标记 None：半条坐标进不了 GP，补零会伪造位置。
    """
    spans = parameter_spans(config)
    coords = []
    for name in spans:
        value = (params or {}).get(name)
        if value is None:
            return None
        low, high = spans[name]
        coords.append(None if high == low else (float(value) - low) / (high - low))
    return coords


# --------------------------------------------------------------------------------------
# 记录：库任务与夹具共用
# --------------------------------------------------------------------------------------

def signal_report_for(cfg: dict, method, curve, *, stable_start, multiplier, side_ratio=None):
    """一条结果路径的信号诊断，参数与 cst_wrapper._signal_report 对齐。"""
    unit = cfg.get("outputUnit") or cfg.get("display") or None
    if curve is None:
        return sd.unknown_report(unit, "这条路径没有存下来的曲线，信号状态记为未知")
    band = target_band(cfg, multiplier) if method in ("freq_peak", "time_fft") else None
    try:
        if method == "freq_peak":
            return sd.diagnose_spectrum(curve["x"], curve["y"], band=band, value_unit=unit,
                                        side_ratio=side_ratio)
        return sd.diagnose(curve["x"], curve["y"], stable_start=stable_start, band=band,
                           value_unit=unit)
    except Exception as exc:                                       # noqa: BLE001
        return sd.unknown_report(unit, f"信号诊断没有跑完：{exc}")


def curve_info(target: dict, curves: dict) -> dict:
    """CST 保存 time_fft 的频谱。只有显式的原始时间轴才允许对它重新切窗。"""
    name = target["name"]
    key = name + "_curve"
    method = target.get("extractMethod", "time_mean")
    curve = curves.get(key) or {}
    axis = curve.get("axis") or ("time" if method == "time_mean" else "frequency")
    if method == "time_fft" and curves.get(name + "_time_curve"):
        key, axis = name + "_time_curve", "time"
        curve = curves[key]
    raw_time = axis == "time" and method in ("time_mean", "time_fft")
    # evaluator._preview 保留 1998 个等距索引并加入极值，达到此数就不能推断是原始采样。
    preview = bool(curve.get("preview")) or (method == "time_mean" and
               len(curve.get("x") or []) >= 1998 and curve.get("source") != "raw")
    origin = "time_preview" if preview and raw_time else ("time_samples" if raw_time else
             ("fft_spectrum" if method == "time_fft" else "frequency_samples"))
    axis_unit = curve.get("axis_unit") or (("ns" if method == "time_fft" else sd.TIME_UNIT) if raw_time else
                target.get("sourceFrequencyUnit") or ("GHz" if method == "time_fft" else None))
    issue = None
    if not curve.get("x") or not curve.get("y"):
        issue, origin = "无曲线", "missing"
    elif method not in ("time_mean", "time_fft", "freq_peak", "freq_point", "bandwidth"):
        issue = "提取方法不支持换窗"
    elif raw_time and axis_unit not in ("ns", sd.TIME_UNIT):
        issue = "时间轴单位不兼容"
    elif raw_time and preview:
        issue = "只有时域预览，无法确认原始采样"
    elif not raw_time:
        issue = "存储的频域数据不含原时序" if axis == "frequency" else "坐标轴与提取规则不兼容"
    return {"axis": axis, "axis_unit": axis_unit, "sample_origin": origin,
            "key": key, "rewindow": issue is None, "issue": issue}


def extract_readings(config: dict, curves: dict, *, stable_start):
    """按轴与采样来源路由到真实提取器。频谱仅作固定读数，不参与时窗分母。"""
    results = curve_results(curves)
    readings, notes = {}, []
    for target in config.get("targetsList") or []:
        name, method = target["name"], target.get("extractMethod", "time_mean")
        multiplier = float(target.get("multiplier", 1.0))
        spec = curve_info(target, curves)
        key = spec["key"]
        curve = curves.get(key)
        readings[name] = None
        if spec["issue"]:
            notes.append(f"{name} {spec['issue']}")
        if not curve:
            continue
        band = target_band(target, multiplier)
        if method in ("freq_peak", "time_fft") and spec["axis"] == "frequency":
            frequency, ratio, _ = evaluator.analyze_spectrum(results, key, *(band or (None, None)))
            diagnose_as = "freq_peak"
        elif method == "time_fft" and spec["rewindow"]:
            frequency, ratio, _ = evaluator.analyze_time_spectrum(
                results, key, stable_start, *(band or (None, None)))
            diagnose_as = method
        elif method == "time_mean" and spec["rewindow"]:
            data = evaluator.get_time_domain_metric(results, key, stable_start)
            readings[name] = data["mean"] * multiplier if data["valid"] else None
            readings[name + "_fluc_rel"] = data.get("fluc_rel")
            readings[name + "_fluc_abs"] = (data["fluc_abs"] * abs(multiplier)
                                             if data.get("fluc_abs") is not None else None)
            readings[name + sd.SIGNAL_SUFFIX] = signal_report_for(
                target, method, curve, stable_start=stable_start, multiplier=multiplier)
            continue
        elif method in ("freq_point", "bandwidth") and spec["axis"] == "frequency":
            if method == "freq_point":
                data = evaluator.extract_freq_point(
                    results, key, target.get("target_freq"), target.get("freq_interp", True),
                    target.get("extremum_type", "min") if target.get("require_extremum") else None)
            else:
                data = evaluator.extract_bandwidth(
                    results, key, target.get("bw_threshold", -10.0),
                    target.get("bw_compare", "less"), target.get("bw_freq_range"))
            readings[name] = data["value"] * multiplier if data["valid"] else None
            continue
        else:
            continue
        readings[name] = None if frequency == -1 else frequency * multiplier
        if ratio is not None:
            readings[name + "_side_ratio"] = ratio
        readings[name + sd.SIGNAL_SUFFIX] = signal_report_for(
            target, diagnose_as, curve, stable_start=stable_start, multiplier=multiplier,
            side_ratio=ratio)
    return readings, notes


def metric_names(config: dict) -> list[str]:
    return [target["name"] for target in (config or {}).get("targetsList") or []]


def signal_of(record: dict, metric: str):
    report = (record.get("metrics") or {}).get(metric + sd.SIGNAL_SUFFIX)
    return report if isinstance(report, dict) else None


def outlier_flags(record: dict, metrics=()) -> list[str]:
    """这个点的异常标记：异常峰、后段失稳（均值被拉偏）。逐指标记，供异常分组用。"""
    flags = []
    for metric in metrics:
        report = signal_of(record, metric)
        if report is None:
            continue
        if report.get("kind") == "anomalous_peak":
            flags.append(f"anomalous_peak:{metric}")
        if ((report.get("drift") or {}).get("verdict")) == "unstable":
            flags.append(f"unstable:{metric}")
    return sorted(set(flags))


def records_from_points(config: dict, points: list[dict], *, module=None, stable_start=None,
                        origin="live_db") -> tuple[list[dict], dict]:
    """点束（参数 + 读数 + 曲线）→ 引擎形状的记录。库任务与夹具走这一条路。

    逐点做四件事：按 paramsList 区间反解坐标、`assess` 重判状态与达标、按曲线复算读数
    （`recheck` 记下与库里存的读数差多少）、跑信号诊断。缺字段一律留 None，不补造。

    返回 (记录, 口径说明)：说明里有分母（多少点有坐标、有曲线、有读数、复算对不上）。
    """
    module = module or bo_cold
    bo = module.ColdBO(config)
    stable = stable_start_of(config) if stable_start is None else stable_start
    meta = {"task_points": len(points), "coords_ok": 0, "curves": 0, "readings": 0,
            "recheck_rows": 0, "recheck_max": None, "signals": Counter(), "unknown": 0,
            "rescored": 0, "stable_start": stable, "objective": bo.objective,
            "frequency": bo.frequency, "origin": origin}
    records = []
    for position, item in enumerate(points, start=1):
        curves = item.get("curves") or {}
        recorded = item.get("metrics") or {}
        observed = recorded.get("_bo") if isinstance(recorded.get("_bo"), dict) else {}
        error = observed.get("error") or recorded.get("error") or item.get("error")
        state = observed.get("status") or item.get("status") or recorded.get("status")
        failed = state in tr.FAILED or bool(error)
        raw = {}
        for name, value in recorded.items():
            if name in ("_bo", "error") or name.endswith("_curve") or name.endswith(sd.SIGNAL_SUFFIX):
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            raw[name] = float(value)
        if error:
            raw["error"] = str(error)
        assessed = bo.assess(raw, status=state if state in tr.FAILED else None)
        if failed:
            meta["failures"] = meta.get("failures", 0) + 1
        coords = coords_of(config, item.get("params") or {})
        metrics = dict(raw)
        recomputed, notes = {}, []
        if curves:
            recomputed, notes = extract_readings(config, curves, stable_start=stable)
        signal_source = {}
        for name in metric_names(config):
            key = name + sd.SIGNAL_SUFFIX
            saved = recorded.get(key) or (observed.get("metrics") or {}).get(key)
            if isinstance(saved, dict):
                metrics[key], signal_source[name] = saved, "stored"
            elif origin == "fixture" and key in recomputed:
                metrics[key], signal_source[name] = recomputed[key], "synthetic"
            else:
                # 旧库未记录诊断时，遵循生产准入，重提取结果只供独立核查。
                signal_source[name] = "unreported"
        record = {
            "index": item.get("index", position), "point": position,
            "gen": item.get("gen"), "ind": item.get("ind"),
            "phase": observed.get("phase") or item.get("phase"),
            "label": observed.get("label") or item.get("label"),
            "status_recorded": state, "signal_source": signal_source, "recomputed": recomputed,
            "source": (observed.get("reuse") or {}).get("source") or item.get("source"),
            "source_index": (observed.get("reuse") or {}).get("source_index", item.get("source_index")),
            "status": assessed["status"], "objective": assessed["objective"],
            "feasible": assessed["feasible"], "constraints": assessed["constraints"],
            "metrics": metrics, "readings": raw, "error": error or None,
            "seconds": observed.get("seconds") or item.get("seconds"),
            "x": [float(value) for value in coords] if coords and all(
                value is not None for value in coords) else None,
            "curves": curves, "recheck": None, "note": item.get("note"), "origin": origin,
        }
        meta["coords_ok"] += record["x"] is not None
        meta["curves"] += bool(curves)
        meta["readings"] += (assessed["objective"] is not None
                             or any(value is not None for value in assessed["constraints"].values()))
        if record["status_recorded"] and record["status_recorded"] != record["status"]:
            meta["rescored"] += 1
        for name, value in metrics.items():
            if name.endswith(sd.SIGNAL_SUFFIX) and isinstance(value, dict):
                kind = value.get("kind")
                if kind is None:
                    continue
                meta["signals"][kind] += 1
                meta["unknown"] += kind == "unknown"
        if recomputed:
            gaps, mismatched = [], []
            for target in config.get("targetsList") or []:
                name = target["name"]
                stored, fresh = raw.get(name), recomputed.get(name)
                if stored is None or fresh is None:
                    if stored is not None or fresh is not None:
                        mismatched.append(name)
                    continue
                gaps.append(abs(stored - fresh) / max(abs(stored), 1e-12))
            if gaps:
                worst = max(gaps)
                meta["recheck_rows"] += 1
                meta["recheck_max"] = (worst if meta["recheck_max"] is None
                                       else max(meta["recheck_max"], worst))
            record["recheck"] = {"max_relative_difference": max(gaps, default=None),
                                 "missing_one_side": mismatched, "notes": notes}
        records.append(record)
    meta.setdefault("failures", 0)
    meta["signals"] = dict(meta["signals"])
    return records, meta


def window_records(config: dict, records: list[dict], window: str) -> list[dict]:
    """只改变训练数据中可以重切窗的时域指标。其他观测和原失败状态始终保留。"""
    if window != "full":
        return records
    bo = bo_cold.ColdBO(config)
    out = []
    for record in records:
        curves = record.get("curves") or {}
        dynamic = [t for t in config["targetsList"] if curve_info(t, curves)["rewindow"]]
        if not dynamic or record.get("error") or record.get("status") in tr.FAILED:
            out.append(record)
            continue
        metrics = dict(record["metrics"])
        for target in dynamic:
            name = target["name"]
            for suffix in ("", "_fluc_abs", "_fluc_rel", "_side_ratio", sd.SIGNAL_SUFFIX):
                metrics.pop(name + suffix, None)
        readings, notes = extract_readings({"targetsList": dynamic}, curves, stable_start=None)
        metrics.update(readings)
        out.append({**record, **bo.assess(metrics), "metrics": metrics, "window": "full", "note": notes})
    return out


# --------------------------------------------------------------------------------------
# 只读数据库
# --------------------------------------------------------------------------------------

def open_db(db_path):
    """只读打开库：mode=ro + query_only，不建文件、不迁移、不写原库。

    使用 trajectory.open_readonly 建立一致的读事务，由 SQLite 读取已提交的 WAL 内容。
    """
    path = Path(db_path)
    if not path.is_file():
        return None, "库不在"
    connection, note = tr.open_readonly(path)
    try:
        connection.execute("pragma query_only = on")
    except sqlite3.Error:
        pass
    return connection, note


def task_rows(connection) -> list[dict]:
    try:
        rows = connection.execute("select id, name, cst_path, status, config_json, created_at "
                                  "from tasks order by created_at, id").fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(("task", "name", "cst_path", "status", "config_json", "created_at"), row))
            for row in rows]


def task_points(connection, task: str) -> tuple[list[dict], dict]:
    """一个任务的个体行 + 波形行 → 点束（带曲线）与元信息。"""
    try:
        rows = connection.execute(
            "select gen_index, ind_index, id, params_json, score, is_valid, metrics_json "
            "from individuals where task_id = ? order by gen_index, ind_index, id", (task,)).fetchall()
    except sqlite3.Error:
        rows = []
    waves = {}
    try:
        for gen, ind, payload in connection.execute(
                "select gen_index, ind_index, waves_json from waveforms where task_id = ?", (task,)):
            waves[(gen, ind)] = payload
    except sqlite3.Error:
        pass
    points, meta = [], {"individuals": len(rows), "waveforms": len(waves), "with_curves": 0}
    for gen, ind, key, params_json, score, valid, metrics_json in rows:
        metrics, params = _loads(metrics_json), _loads(params_json)
        curves = {}
        payload = waves.get((gen, ind))
        if payload:
            loaded = _loads(payload)
            if isinstance(loaded, dict):
                curves = {name: value for name, value in loaded.items()
                          if isinstance(value, dict) and value.get("x") and value.get("y")}
        meta["with_curves"] += bool(curves)
        points.append({"params": params, "metrics": metrics, "curves": curves,
                       "gen": gen, "ind": ind, "index": key, "score": score, "is_valid": valid})
    return points, meta


def _loads(payload):
    if isinstance(payload, dict) or payload is None:
        return payload or {}
    try:
        loaded = json.loads(payload)
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def db_bundles(db_path, *, tasks=None, limit=None, with_curves_only=False) -> dict:
    """库里的任务束：{task, name, cst_path, status, config, points, meta}。

    配置读不出来或构造 ColdBO 失败的任务跳过并记原因，不猜。
    """
    connection, note = open_db(db_path)
    out = {"bundles": [], "skipped": [], "note": note, "tasks_total": 0}
    if connection is None:
        return out
    try:
        rows = task_rows(connection)
        out["tasks_total"] = len(rows)
        wanted = set(tasks) if tasks else None
        for row in rows:
            if wanted is not None and row["task"] not in wanted:
                continue
            config = _loads(row.get("config_json"))
            if not config.get("paramsList"):
                out["skipped"].append({"task": row["task"], "reason": "没有 config 或 paramsList"})
                continue
            try:
                bo_cold.ColdBO(config)
            except (ValueError, KeyError, TypeError) as error:
                out["skipped"].append({"task": row["task"],
                                       "reason": f"配置不合法：{type(error).__name__}: {error}"})
                continue
            points, meta = task_points(connection, row["task"])
            if with_curves_only and not meta["with_curves"]:
                out["skipped"].append({"task": row["task"], "reason": "没有波形", **meta})
                continue
            if not points:
                out["skipped"].append({"task": row["task"], "reason": "没有个体记录", **meta})
                continue
            out["bundles"].append({"task": row["task"], "name": row["name"],
                                   "cst_path": row["cst_path"], "status": row["status"],
                                   "created_at": str(row.get("created_at") or ""),
                                   "config": config, "points": points, "meta": meta})
            if limit and len(out["bundles"]) >= limit:
                break
    finally:
        connection.close()
    return out


# --------------------------------------------------------------------------------------
# 选点位置
# --------------------------------------------------------------------------------------

def pick_positions(records: list[dict], limit: int) -> list[int]:
    """在哪些点上做前缀预测：有 search 阶段就用 search_report 的确定性取样，否则等距取。

    两种都是确定性取样，不随机；取样规则写进结果，便于事后核。
    """
    if any(record.get("phase") == "search" for record in records):
        return sr.decision_positions(records, limit)
    count = len(records)
    if limit <= 0 or limit >= count:
        return list(range(1, count + 1))
    step = count / limit
    picked = sorted({min(count, int(index * step) + 1) for index in range(limit)})
    return picked


# --------------------------------------------------------------------------------------
# 逐模型逐点对照
# --------------------------------------------------------------------------------------

def policy_bo(module, config: dict, factors: dict):
    """按因素开关造一个 ColdBO：不改生产代码，只在回放侧接上两个开关。

    * confidence 关：`_signal_verdict` 一律放行（有读数就入模）；
    * power 关：主目标模型改用「有读数就入模」的读数（绕过达标可用判据）。
    另两个因素（异常处理、稳态窗口）改的是记录集，见 policy_records / window_records。
    """
    bo = module.ColdBO(config)
    if not factors.get("confidence", True):
        bo._signal_verdict = lambda entry, record: (None, None)
    if not factors.get("power", True):
        objective = bo.objective

        def row_value(entry, record):
            if entry["kind"] != "objective":
                return (record.get("constraints") or {}).get(entry["metric"])
            return bo_cold.number((record.get("metrics") or {}).get(objective))

        bo._row_value = row_value
        bo._objective_gap = lambda record: None
    return bo


def policy_records(records: list[dict], metrics, factors: dict) -> list[dict]:
    """异常处理开关：关掉时把异常峰与后段失稳的点整条剔出训练集。"""
    if factors.get("outlier", True):
        return records
    return [record for record in records if not outlier_flags(record, metrics)]


def _history(records, position):
    """逐点任务每次一条记录。按代任务只能使用整代开始前已经完成的数据。"""
    generation = records[position - 1].get("gen")
    return [row for row in records[:position - 1] if row.get("x") and
            (generation is None or (row.get("gen") is not None and row["gen"] < generation))]


def model_rows(module, config: dict, records: list[dict], positions, *, factors=None,
               version="worktree", tag=None, keys=None, truth_records=None) -> list[dict]:
    """逐点、逐模型的前缀预测对照：用该点之前的记录拟合，在该点上比预测与观测。

    按代选择时还排除同一代其他个体。切换窗口或准入只改变训练，验证读数保持不变。
    同一设计先出现过、后面又出现时照样入模，由 `_admission_rows` 记成复测并按复测估噪声。
    `keys` 给了就只算那几个模型。`factors` 是四个开关的当前状态。
    """
    factors = factors or {name: True for name in FACTOR_NAMES}
    bo = policy_bo(module, config, factors)
    metrics = metric_names(config)
    rows = []
    for position in positions:
        if not 1 <= position <= len(records):
            continue
        target = (truth_records if truth_records is not None else records)[position - 1]
        if not target.get("x"):
            continue
        prefix = _history(records, position)
        repeat = any(bo._point_key(q["x"]) == bo._point_key(target["x"]) for q in prefix)
        history = policy_records(prefix, metrics, factors)
        admitted = bo._admission_rows(history, keys=keys)
        point = np.clip(np.asarray(target["x"], dtype=float).reshape(1, -1), 0.0, 1.0)
        for key, item in admitted.items():
            entry, report, training = item["plan"], item["report"], item["rows"]
            observed = module.ColdBO._row_value(bo, entry, target)
            fit, failure = None, report.get("reason")
            if training:
                try:
                    model, values = bo._fit_entry(entry, training)
                    mu, spread = model.predict(point, return_std=True)
                    fit = (model, float(mu[0]), float(spread[0]), len(values))
                except (ValueError, np.linalg.LinAlgError) as error:
                    failure = f"拟合失败：{type(error).__name__}: {error}"
            predicted = fit[1] if fit else None
            uncertainty = fit[2] if fit else None
            error_value = abs(predicted - observed) if fit and observed is not None else None
            row = {
                "task": tag, "point": position, "version": version, "model": key,
                "kind": entry["kind"], "metric": entry["metric"],
                "unit": entry.get("unit") or tr.metric_unit(entry["metric"]),
                "direction": entry["direction"], "extract": entry["extract"],
                "reliability": entry["reliability"],
                "training_count": fit[3] if fit else report["count"],
                "training": list(report["training"]), "repeat": repeat,
                "total": report["total"], "observed": observed, "predicted": predicted,
                "sd": uncertainty,
                "error": (observed - predicted) if error_value is not None else None,
                "abs_error": error_value,
                "relative_error": (error_value / abs(observed)
                                   if error_value is not None and observed else None),
                "covered": (error_value <= Z * uncertainty
                            if error_value is not None and uncertainty else None),
                "probability": None, "noise_source": None, "alpha": None,
                "reason": failure, "comparable": None,
            }
            if fit:
                row["noise_source"] = fit[0].noise_source_
                row["alpha"] = bo_cold.number(fit[0].alpha)
                bound = bo._bound_of(entry)
                if bound is not None and entry["kind"] != "objective":
                    ledger = bo._ledger_item(entry, report, (fit[0], np.array([fit[1]]),
                                                             np.array([fit[2]])), 0)
                    row["probability"] = ledger.get("probability")
            rows.append(row)
    return rows


def _legacy_rows(module, config, records, positions, label, tag):
    """按旧版 _search 的条件和尺度拟合原始 GP。旧版没有逐模型准入接口。"""
    bo = module.ColdBO(config)
    history = []
    for row in records:
        raw = row.get("readings", row.get("metrics", {}))
        status = row.get("status_recorded") or row.get("status")
        own = bo.assess(raw, status=status if status in tr.FAILED else None)
        history.append({**row, **own})
    frequency = next((bound for bound in bo.limits if bound.metric == bo.frequency), None)
    models = [("objective", bo.objective, None)]
    if frequency is not None:
        models.append(("constraint", bo.frequency, frequency))
    for position in positions:
        if not 1 <= position <= len(records) or not records[position - 1].get("x"):
            continue
        target = records[position - 1]
        prior = _history(history, position)
        repeat = any(bo._point_key(q["x"]) == bo._point_key(target["x"]) for q in prior)
        point = np.clip(np.asarray(target["x"], dtype=float).reshape(1, -1), 0.0, 1.0)
        for kind, metric, bound in models:
            def reading(row):
                return row["objective"] if bound is None else row["constraints"].get(metric)

            rows = [row for row in prior if reading(row) is not None]
            values = [reading(row) for row in rows]
            predicted = sd_value = noise = alpha = reason = None
            if values:
                scale = None
                if bound is not None:
                    scale = (bound.scale(values) if np.isfinite(bound.low) and np.isfinite(bound.high)
                             else max(abs(values[0]), *(abs(x) for x in (bound.low, bound.high)
                                                       if np.isfinite(x))) or 1.0)
                try:
                    model = module.gp([row["x"] for row in rows], values,
                                      flat_scale=scale, alpha=bo.gp_alpha)
                    mean, spread = model.predict(point, return_std=True)
                    predicted, sd_value = float(mean[0]), float(spread[0])
                    noise, alpha = model.noise_source_, bo_cold.number(model.alpha)
                except (ValueError, np.linalg.LinAlgError) as error:
                    reason = f"拟合失败：{type(error).__name__}: {error}"
            else:
                reason = "此前没有符合条件的记录"
            observed = reading(target)
            error = observed - predicted if observed is not None and predicted is not None else None
            target_cfg = next(t for t in config["targetsList"] if t["name"] == metric)
            yield {"task": tag, "point": position, "model": f"{kind}:{metric}", "metric": metric,
                   "unit": target_cfg.get("outputUnit") or tr.metric_unit(metric), "version": label,
                   "kind": kind, "observed": observed, "predicted": predicted, "sd": sd_value,
                   "noise_source": noise, "alpha": alpha, "error": error,
                   "abs_error": abs(error) if error is not None else None,
                   "covered": abs(error) <= Z * sd_value if error is not None else None,
                   "total": len(prior), "training_count": len(rows), "repeat": repeat,
                   "training": [row.get("index") for row in rows], "reason": reason}


def version_rows(config: dict, records: list[dict], positions, *, labels, tag=None, current_rows=None):
    """相同验证点、相同观测，分别进入各版本实际拟合路径。比较的是原始 GP 均值。"""
    out = []
    for label in labels:
        module = versions.bo_module(label)
        bo = module.ColdBO(config)
        if not hasattr(bo, "_admission_rows"):
            out.extend(_legacy_rows(module, config, records, positions, label, tag))
            continue
        keys = {f"objective:{bo.objective}", f"constraint:{bo.frequency}"}
        rows = (current_rows if label == versions.WORKTREE and current_rows is not None
                else model_rows(module, config, records, positions, keys=keys, version=label, tag=tag))
        out.extend(dict(row) for row in rows if row["model"] in keys)
    return out


# --------------------------------------------------------------------------------------
# 精度与可比性
# --------------------------------------------------------------------------------------


def _mean_interval(values, seed=0):
    """小样本的不确定性：均值、标准误，样本 ≥ 3 时再给确定性自举的 95% 区间。"""
    if not values:
        return None, None, None
    array = np.asarray(values, dtype=float)
    mean = float(array.mean())
    sem = float(array.std(ddof=1) / np.sqrt(len(array))) if len(array) > 1 else None
    if len(array) < 3:
        return mean, sem, None
    rng = np.random.default_rng(seed)
    draws = array[rng.integers(0, len(array), size=(BOOTSTRAP, len(array)))].mean(axis=1)
    return mean, sem, (float(np.percentile(draws, 2.5)), float(np.percentile(draws, 97.5)))


def accuracy(rows: list[dict], *, seed=0, comparable_only=False) -> list[dict]:
    """逐模型的精度汇总：分母、失败原因、MAE/RMSE 与单位、两种尺度无关误差、区间覆盖。

    * `unit_spread` 是同一批观测的全距（原量纲），`relative_mae` / `relative_rmse` 用它归一；
      `mean_abs` 用观测的平均绝对值归一。两种尺度无关误差都报，不挑对自己有利的那个。
    * 分母写清：`scored` 是有预测也有观测的点数，`failed` 是没拟合出来的点数与原因。
    * `comparable_only=True` 只统计各版本（各开关格）都判出预测的点，跨版本比较用这个。
    """
    pool = [row for row in rows if not row.get("repeat") and
            (not comparable_only or row.get("comparable"))]
    grouped = defaultdict(list)
    for row in pool:
        grouped[(row["task"], row["version"], row["model"], row.get("kind"), row["metric"],
                 row["unit"])].append(row)
    out = []
    for (task, version, model, kind, metric, unit), group in sorted(
            grouped.items(), key=lambda item: tuple(str(value) for value in item[0])):
        scored = [row for row in group if row.get("observed") is not None
                  and row.get("predicted") is not None]
        failed = [row for row in group if row.get("predicted") is None]
        observed = [float(row["observed"]) for row in scored]
        errors = [abs(float(row["observed"]) - float(row["predicted"])) for row in scored]
        squares = [value ** 2 for value in errors]
        covered = [row for row in scored if row.get("covered") is not None]
        counts = [row["training_count"] for row in group if row.get("training_count") is not None]
        totals = [row["total"] for row in group if row.get("total") is not None]
        mae, sem, interval = _mean_interval(errors, seed=seed)
        spread = (max(observed) - min(observed)) if len(observed) > 1 else None
        mean_abs = float(np.mean(np.abs(observed))) if observed and np.mean(np.abs(observed)) else None
        rmse = float(np.sqrt(np.mean(squares))) if squares else None
        out.append({
            "task": task, "version": version, "model": model, "kind": kind, "metric": metric,  # noqa: E501
            "unit": unit, "scored": len(scored), "failed": len(failed), "mae": mae, "rmse": rmse,
            "unit_spread": spread,
            "relative_mae": (mae / spread) if mae is not None and spread else None,
            "relative_rmse": (rmse / spread) if rmse is not None and spread else None,
            "mean_abs": (mae / mean_abs) if mae is not None and mean_abs else None,
            "coverage": (sum(bool(row["covered"]) for row in covered) / len(covered)
                         if covered else None),
            "mae_ci_low": interval[0] if interval else None,
            "mae_ci_high": interval[1] if interval else None, "mae_sem": sem,
            "training_mean": float(np.mean(counts)) if counts else None,
            "training_min": min(counts) if counts else None,
            "total_mean": float(np.mean(totals)) if totals else None,
            "reasons": dict(Counter(str(row["reason"]) for row in failed if row["reason"])),
            "comparable_only": bool(comparable_only),
        })
    return out


def mark_comparable(rows: list[dict], labels) -> int:
    """同一可比验证集：(任务, 点, 模型) 在每个给定版本／开关格上都判出预测的行标 comparable。

    跨版本、跨开关格的比较只看这个集合；集合大小由调用方逐版本报出来。
    """
    wanted = set(labels)
    keyed = defaultdict(list)
    for row in rows:
        row["comparable"] = False
        if row["version"] in wanted:
            keyed[(row["task"], row["point"], row["model"])].append(row)
    shared = 0
    for entries in keyed.values():
        same = (len(entries) == len(wanted)
                and {row["version"] for row in entries} == wanted
                and len({(row["observed"], row.get("unit")) for row in entries}) == 1
                and all(not row.get("repeat") and row["observed"] is not None and
                        row["predicted"] is not None for row in entries))
        for row in entries:
            row["comparable"] = same
            shared += bool(same)
    return shared


def version_pairs(rows: list[dict], labels) -> dict:
    """旧版 vs 新版：逐点差多少（只在两版都判出预测的点上算）。不能归因的地方写明。"""
    keyed = defaultdict(dict)
    for row in rows:
        keyed[(row["task"], row["point"], row["model"])][row["version"]] = row
    out = {}
    for first, second in zip(labels, labels[1:]):
        diffs = []
        for entries in keyed.values():
            left, right = entries.get(first), entries.get(second)
            if not left or not right or left.get("repeat") or right.get("repeat"):
                continue
            if left["predicted"] is None or right["predicted"] is None:
                continue
            if (left["observed"] is None or left["observed"] != right["observed"]
                    or left.get("unit") != right.get("unit")):
                continue
            unit_scale = max(abs(float(left["predicted"])), 1e-12)
            diffs.append({"task": left["task"], "point": left["point"], "model": left["model"],
                          "first": float(left["predicted"]), "second": float(right["predicted"]),
                          "difference": float(right["predicted"]) - float(left["predicted"]),
                          "relative": abs(float(right["predicted"]) - float(left["predicted"])) / unit_scale})
        out[f"{first}->{second}"] = {
            "points": len(diffs),
            "max_relative_difference": max((item["relative"] for item in diffs), default=None),
            "mean_relative_difference": (float(np.mean([item["relative"] for item in diffs]))
                                         if diffs else None),
            "identical": sum(1 for item in diffs if item["difference"] == 0.0),
            "examples": sorted(diffs, key=lambda item: -item["relative"])[:5],
        }
    return out


# --------------------------------------------------------------------------------------
# 2^4 全因子设计
# --------------------------------------------------------------------------------------

def cell_key(values: dict):
    return tuple((name, bool(values.get(name))) for name in FACTOR_NAMES)


def cell_label(values: dict) -> str:
    return ",".join(name if values.get(name) else f"-{name}" for name in FACTOR_NAMES)


def effects_of(outcomes: dict, *, required_factors=None) -> dict:
    """平衡设计的开减关与四角差。只对每个实际变化的因子都齐全的格子估计。"""
    valid = {key: value for key, value in outcomes.items()
             if value is not None and np.isfinite(value)}
    if not valid:
        return {"cells": 0, "complete": False, "residual_max": None}
    names = list(FACTOR_NAMES)
    varying = [name for name in names if len({dict(key)[name] for key in valid}) == 2]
    required = 2 ** len(varying)
    complete = len(valid) == required
    if required_factors is not None:
        required = 2 ** len(required_factors)
        complete = complete and set(varying) == set(required_factors)
    grand = float(np.mean(list(valid.values()))) if complete else None
    pairs = [(name, other) for i, name in enumerate(names) for other in names[i + 1:]]
    main, interactions, contrasts = {}, {}, {}

    def contrast(*factors):
        if not complete or not set(factors).issubset(varying):
            return None
        plus, minus = [], []
        for key, value in valid.items():
            sign = 1
            for factor in factors:
                sign *= 1 if dict(key)[factor] else -1
            (plus if sign == 1 else minus).append(value)
        return float(np.mean(plus) - np.mean(minus))

    for name in names:
        effect = contrast(name)
        main[name] = {"value": effect, "pairs": len(valid) // 2 if effect is not None else 0}
    for a, b in pairs:
        label = f"{a} x {b}"
        contrasts[label] = diff = contrast(a, b)
        interactions[label] = {"value": 2 * diff if diff is not None else None,
                               "corners": len(valid) // 4 if diff is not None else 0}
    residual = {}
    if complete:
        for key, value in valid.items():
            signs = {name: (1 if state else -1) for name, state in key}
            # ±1 编码下的系数是平衡对比的一半，即四角差的四分之一。
            fitted = grand + sum(signs[f] * main[f]["value"] / 2 for f in varying)
            fitted += sum(signs[a] * signs[b] * contrasts[f"{a} x {b}"] / 2
                          for a, b in pairs if a in varying and b in varying)
            residual[key] = round(value - fitted, 12)
    return {"cells": len(valid), "complete": complete, "required_cells": required,
            "varying": varying, "grand_mean": grand, "main_effects": main,
            "interactions": interactions, "interaction_contrasts": contrasts,
            "residual_max": max((abs(value) for value in residual.values()), default=None),
            "residual_examples": sorted(residual.items(), key=lambda item: -abs(item[1]))[:4]}


def _combinations(names):
    """名字集合的全部真假组合，元素是 {名字: 真假}。确定性顺序。"""
    if not names:
        return [{}]
    out = []
    for tail in _combinations(names[1:]):
        out.append({names[0]: False, **tail})
        out.append({names[0]: True, **tail})
    return out


SWITCH_OUTCOMES = ("objective_error", "frequency_error", "objective_coverage",
                   "objective_training")


def switch_rows(config: dict, records: list[dict], positions, *, tag=None, module=None,
                outcomes=SWITCH_OUTCOMES) -> tuple[list[dict], dict]:
    """一个任务上跑满 16 个开关格：每格在**可比验证集**上的结果与训练量。

    可比集 = 16 格都判出预测的 (点, 模型)：某格拟合不出来就整格退出比较，
    而不是悄悄少算几个点。返回 (SWITCH_COLUMNS 行, 该任务的可辨识效应)。
    四格差分只在同任务同点上做；跨任务汇总在 factorial_summary 里按任务先归一再平均。
    """
    module = module or bo_cold
    bo = module.ColdBO(config)
    objective, frequency = bo.objective, bo.frequency
    labels = [cell_label(dict(item)) for item in _combinations(list(FACTOR_NAMES))]
    per_cell = defaultdict(lambda: defaultdict(list))
    collected = []
    full = window_records(config, records, "full")
    eligible_positions = {row["point"] for row in full if row.get("window") == "full"}
    for flags in _combinations(list(FACTOR_NAMES)):
        label = cell_label(flags)
        subset = records if flags["window"] else full
        collected.append(model_rows(module, config, subset, positions, factors=flags,
                                    version=label, tag=tag, truth_records=records,
                                    keys=[f"objective:{objective}", f"constraint:{frequency}"]))
    rows_all = [row for cell in collected for row in cell]
    mark_comparable(rows_all, labels)
    for row in rows_all:
        if row["observed"] is None or not row.get("comparable"):
            continue
        bucket = per_cell[row["version"]]
        if row["model"] == f"objective:{objective}":
            bucket["objective"].append(row)
        if frequency is not None and row["model"] == f"constraint:{frequency}":
            bucket["frequency"].append(row)
    cells, rows = {}, []
    for flags in _combinations(list(FACTOR_NAMES)):
        label = cell_label(flags)
        bucket = per_cell[label]
        values = {}
        for name, group in (("objective", bucket["objective"]), ("frequency", bucket["frequency"])):
            if not group:
                continue
            errors = [row["abs_error"] for row in group if row["abs_error"] is not None]
            covered = [row["covered"] for row in group if row["covered"] is not None]
            counts = [row["training_count"] for row in group if row["training_count"] is not None]
            values[name] = {"mae": float(np.mean(errors)) if errors else None,
                            "rmse": (float(np.sqrt(np.mean([value ** 2 for value in errors])))
                                     if errors else None),
                            "coverage": (float(np.mean(covered)) if covered else None),
                            "training": float(np.mean(counts)) if counts else None,
                            "scored": len(group),
                            "unit": group[0]["unit"]}
        for outcome in outcomes:
            entry = None
            if outcome in ("objective_error", "objective_coverage", "objective_training"):
                source = values.get("objective") or {}
                field = {"objective_error": "mae", "objective_coverage": "coverage",
                         "objective_training": "training"}[outcome]
                entry = {"value": source.get(field), "scored": source.get("scored"),
                         "unit": source.get("unit"),
                         "rmse": source.get("rmse") if field == "mae" else None}
            elif outcome == "frequency_error":
                source = values.get("frequency") or {}
                entry = {"value": source.get("mae"), "scored": source.get("scored"),
                         "unit": source.get("unit"),
                         "rmse": source.get("rmse")}
            if entry is None or entry["value"] is None:
                continue
            common = bucket["frequency" if outcome == "frequency_error" else "objective"]
            prior = {r["point"] for row in common for r in _history(records, row["point"])}
            rows.append({"task": tag, "cell": label,
                         "model": common[0]["model"],
                         "points": [row["point"] for row in common],
                         "truth": [row["observed"] for row in common],
                         "eligible_window_history": len(prior & eligible_positions),
                         **{name: bool(flags[name]) for name in FACTOR_NAMES},
                         "outcome": outcome, "scored": entry["scored"],
                         "training_count": entry["value"] if outcome == "objective_training" else None,
                         "mae": entry["value"] if outcome.endswith("error") else None,
                         "rmse": entry.get("rmse") if outcome.endswith("error") else None,
                         "coverage": entry["value"] if outcome.endswith("coverage") else None,
                         "unit": entry.get("unit")})
            cells.setdefault(cell_key(flags), {})[outcome] = entry["value"]
    effects = {outcome: effects_of({key: value[outcome] for key, value in cells.items()
                                    if value.get(outcome) is not None}, required_factors=FACTOR_NAMES)
               for outcome in outcomes}
    for outcome, result in effects.items():
        if not any(row["outcome"] == outcome and row["eligible_window_history"] for row in rows):
            result["window_applicable"] = False
            if result.get("complete"):
                result["main_effects"]["window"] = {"value": None, "pairs": 0}
                for pair, entry in result["interactions"].items():
                    if "window" in pair:
                        entry.update(value=None, corners=0)
                        result["interaction_contrasts"][pair] = None
                result.update(residual_max=None, residual_examples=[])
    return rows, effects


def factorial_summary(per_task: dict) -> dict:
    """跨任务汇总：先在每个任务内算主效应与交互，再跨任务平均并给自举区间。

    不同任务的量纲不同，所以先在任务内归一（除以该任务的总均值）再跨任务平均，
    否则大任务会把小任务压掉。`per_task` 是 {任务: 该结果上的 effects_of 结论}。
    """
    per_outcome = {}
    for task, computed in sorted(per_task.items()):
        if not computed or not computed.get("complete"):
            continue
        per_outcome[task] = computed
    if not per_outcome:
        return {"tasks": 0}
    main, interaction = defaultdict(list), defaultdict(list)
    for task, item in per_outcome.items():
        grand = item.get("grand_mean") or 1.0
        for factor, entry in item["main_effects"].items():
            if entry["value"] is not None:
                main[factor].append(entry["value"] / grand)
        for label, entry in item["interactions"].items():
            if entry["value"] is not None:
                interaction[label].append(entry["value"] / grand)

    def summarize(values):
        mean, sem, interval = _mean_interval(values, seed=1)
        return {"mean_relative": mean, "sem": sem, "ci": list(interval) if interval else None,
                "tasks": len(values)}

    return {"tasks": len(per_outcome),
            "main_effects": {key: summarize(values) for key, values in main.items()},
            "interactions": {key: summarize(values) for key, values in interaction.items()}}


# --------------------------------------------------------------------------------------
# 稳态窗口对照
# --------------------------------------------------------------------------------------

def window_starts(config: dict, record: dict, metric=None) -> dict:
    """每个指标使用本指标的起振和稳态时间。无法定位的诊断窗保持缺失。"""
    user = stable_start_of(config)
    metric = metric or bo_cold.ColdBO(config).objective
    report = signal_of(record, metric)
    if report is None:
        report = (record.get("recomputed") or {}).get(metric + sd.SIGNAL_SUFFIX) or {}
    onset = (report.get("onset") or {}).get("time")
    steady = (report.get("steady") or {}).get("start")
    return {"user": user, "full": None, "onset": onset, "steady": steady,
            "short": user * 0.5 if user is not None else None,
            "long": user * 2.0 if user is not None else None}


def window_rows(config: dict, records: list[dict], *, module=None, tag=None, limit=None) -> list[dict]:
    """按不同历史位置等距抽样。固定频域读数可作判定输入，但不作时窗变化样本。"""
    bo = (module or bo_cold).ColdBO(config)
    targets = config.get("targetsList") or []
    with_curves = [row for row in records if row.get("curves")]
    if limit is not None and 0 < limit < len(with_curves):
        with_curves = [with_curves[i] for i in np.rint(
            np.linspace(0, len(with_curves) - 1, limit)).astype(int)]
    rows = []
    for record in with_curves:
        curves = record["curves"]
        starts = {t["name"]: window_starts(config, record, t["name"]) for t in targets}
        specs = {t["name"]: curve_info(t, curves) for t in targets}
        failed = record.get("error") or record.get("status") in tr.FAILED
        user = user_values = None
        for window, rule in WINDOWS:
            values, reasons = {}, {}
            eligible = set()
            for target in targets:
                metric = target["name"]
                spec = specs[metric]
                start = starts[metric][window]
                if spec["rewindow"] and start is None and window not in ("user", "full"):
                    reasons[metric] = "未检出对应的起振、稳态或用户窗起点"
                    continue
                readings, _ = extract_readings({"targetsList": [target]}, curves, stable_start=start)
                values.update(readings)
                if failed:
                    reasons[metric] = "原记录求解失败或中断"
                elif spec["issue"]:
                    reasons[metric] = spec["issue"]
                elif readings.get(metric) is None:
                    reasons[metric] = "窗内样本不足或无法有效提取"
                else:
                    eligible.add(metric)
            assessed = bo.assess(values)
            missing = any(values.get(t["name"]) is None and t.get("mode") != "display_only"
                          for t in targets)
            feasible = assessed["feasible"] if eligible and not missing else None
            if window == "user":
                user, user_values = feasible, values
            for target in targets:
                metric = target["name"]
                report = values.get(metric + sd.SIGNAL_SUFFIX) or {}
                drift, coverage = report.get("drift") or {}, report.get("window") or {}
                spec = specs[metric]
                before, after = user_values.get(metric), values.get(metric)
                changed = None
                if metric in eligible and window != "user" and before is not None:
                    changed = abs(before - after) > 1e-9
                rows.append({
                    "task": tag, "point": record["point"], "metric": metric, "window": window,
                    "window_rule": rule, "start": starts[metric][window] if spec["rewindow"] else None,
                    "axis": spec["axis"], "axis_unit": spec["axis_unit"],
                    "sample_origin": spec["sample_origin"], "unit": target.get("outputUnit"),
                    "eligible": metric in eligible, "unavailable_reason": reasons.get(metric),
                    "mean": after, "fluc_abs": values.get(metric + "_fluc_abs"),
                    "fluc_rel": values.get(metric + "_fluc_rel"),
                    "objective": assessed["objective"] if eligible else None,
                    "status": assessed["status"] if feasible is not None else "unavailable",
                    "feasible": feasible, "kind": report.get("kind"),
                    "drift_verdict": drift.get("verdict"), "covers": coverage.get("covers"),
                    "frequency": after if target.get("extractMethod") in ("freq_peak", "time_fft") else None,
                    "changed": changed, "feasibility_changed": (feasible != user if window != "user"
                                        and feasible is not None and user is not None else None)})
    return rows


def window_summary(rows: list[dict]) -> dict:
    """逐窗以 (任务, 点) 去重。另列逐指标分母和未判定原因。"""
    out = {}
    for key in WINDOW_RULES:
        group = [row for row in rows if row["window"] == key]
        valid = [row for row in group if row["eligible"]]
        def count(predicate):
            return len({(r["task"], r["point"]) for r in valid if predicate(r)})
        out[key] = {
            "eligible_points": count(lambda r: True),
            "eligible_by_metric": dict(Counter(row["metric"] for row in valid)),
            "feasible_known": count(lambda r: r["feasible"] is not None),
            "feasibility_changed": count(lambda r: r["feasibility_changed"]),
            "excluded_rows": dict(Counter(r["unavailable_reason"] for r in group if not r["eligible"]))}
    return out


# --------------------------------------------------------------------------------------
# 留组、独立训练与单位不变性
# --------------------------------------------------------------------------------------

def project_of(bundle: dict):
    """工程与管型：沿用 search_report 的两个只认文件名的判据（路径本身不定身份，任务 3 F2）。"""
    source = bundle.get("cst_path") or (bundle.get("config") or {}).get("cstPath")
    basename = sr.cst_name(source)
    label = ("project-" + hashlib.sha256(basename.casefold().encode("utf-8")).hexdigest()[:16]
             if basename else None)
    return label, sr.cavity_hint(source)


def tube_label(config: dict, bundle: dict) -> str:
    """管型叫法：腔数 · 变量数 · 目标量纲。腔数认不出就写未知腔数。"""
    project, cavities = project_of(bundle)
    bo = bo_cold.ColdBO(bundle["config"])
    return (f"{cavities or '未知腔数'}腔·{len(bo.names)}变量·"
            f"{tr.metric_family(bo.objective) or '无单位目标'}")


def holdout_row(config: dict, records: list[dict], *, bundle: dict, module=None, tag=None) -> dict:
    """一个任务的独立训练可用性：够不够自己拟一个 GP，够的话域内留出误差是多少。"""
    module = module or bo_cold
    bo = module.ColdBO(config)
    project, cavities = project_of(bundle)
    usable = [record for record in records if record.get("x")]
    reports = bo.admission(usable)
    trainable = {report["key"]: {"count": report["count"], "slope_ready": report["slope_ready"],
                                 "reason": report["reason"]} for report in reports}
    project_, tube = project, tube_label(config, bundle)
    return {"task": tag, "project": project_, "tube": tube, "points": len(records),
            "usable": len(usable), "trainable_alone": json.dumps(trainable, ensure_ascii=False,
                                                                 sort_keys=True),
            "group": "project", "holdout_points": None,
            "in_domain_error": None, "holdout_error": None, "unit_check": None,
            "reason": (None if usable else "没有一条点带坐标")}


def _coordinate_transform(target, donor):
    """Return a map from donor-normalized to target-normalized physical coordinates."""
    names, columns = target["variables"], donor["variables"]
    if set(names) != set(columns):
        return None, "变量集合不一致"
    active = {p["name"]: p for p in target["config"]["paramsList"]}
    other = {p["name"]: p for p in donor["config"]["paramsList"]}
    if set(active) != set(other):
        return None, "固定参数集合不一致"
    # Unit factors carry a dimension. A length and a voltage cannot share a scale.
    families = ({"m", "mm", "cm", "um", "µm"}, {"V", "kV", "MV"},
                {"Hz", "kHz", "MHz", "GHz"}, {"W", "kW", "MW", "GW"})
    terms = {}
    for k, p in active.items():
        q = other[k]
        u, v = p.get("unit") or tr.metric_unit(k), q.get("unit") or tr.metric_unit(k)
        if u == v:
            factor = 1.0
        elif any(u in units and v in units for units in families):
            factor = tr.UNIT_FACTORS[v] / tr.UNIT_FACTORS[u]
        else:
            return None, "参数单位不兼容"
        if k not in names:
            if p.get("val") is None or q.get("val") is None or not np.isclose(
                    float(p["val"]), factor * float(q["val"]), rtol=1e-10, atol=1e-12):
                return None, "固定参数取值不一致"
            continue
        lo, hi = float(p["min"]), float(p["max"])
        low, high = float(q["min"]) * factor, float(q["max"]) * factor
        if hi <= lo or high <= low:
            return None, "变量范围退化"
        terms[k] = (columns.index(k), (low - lo) / (hi - lo), (high - low) / (hi - lo))

    def project(x):
        mapped = [offset + scale * x[col] for col, offset, scale in (terms[k] for k in names)]
        if not all(-1e-10 <= value <= 1 + 1e-10 for value in mapped):
            return None
        return [min(1.0, max(value, 0.0)) for value in mapped]

    return project, None


def _same_project(a, b):
    # 同名或相同存档摘要均视作重叠，保守排除改名或换路径的工程副本。
    return (a["project"] == b["project"] or
            bool(a.get("revision") and a["revision"] == b.get("revision")))


def cross_domain(by_task: dict, *, module=None) -> list[dict]:
    """整工程留出。将外部样本投影到留出工程的物理范围，排除重复设计和来源。"""
    module = module or bo_cold
    out = []
    for task, item in sorted(by_task.items()):
        bo = module.ColdBO(item["config"])
        domain = {k: v for k, v in by_task.items() if v["origin"] == item["origin"]}
        hold = {task}
        while True:
            extra = {k for k, v in domain.items() if k not in hold and
                     any(_same_project(v, domain[h]) for h in hold)}
            if not extra:
                break
            hold.update(extra)
        seen = set()
        sources = set()
        for key in hold:
            held = domain[key]
            sources.update(held["sources"])
            project, _ = _coordinate_transform(item, held)
            if project:
                for row in held["designs"]:
                    x = project(row["x"])
                    if x is not None:
                        seen.add(bo._point_key(x))

        pool, borrowed, reasons = [], [], Counter()
        for other, donor in sorted(domain.items()):
            if other in hold:
                continue
            if not item["project"] or not donor["project"]:
                reasons["工程身份缺失"] += 1
                continue
            if donor["tube"] != item["tube"] or (item["origin"] == "live_db" and
                                                   not (item["known_tube"] and donor["known_tube"])):
                reasons["管型不相同或未确认"] += 1
                continue
            if (donor["identity"] != item["identity"] or
                    not donor["scale"] or not item["scale"]):
                reasons["目标量纲、提取方法或方向不兼容"] += 1
                continue
            project, issue = _coordinate_transform(item, donor)
            if issue:
                reasons[issue] += 1
                continue
            count = 0
            for row in donor["training"]:
                x = project(row["x"])
                if x is None:
                    reasons["超出留出工程的物理范围"] += 1
                    continue
                key = bo._point_key(x)
                if key in seen or row["source"] in sources:
                    reasons["重复设计或来源"] += 1
                    continue
                seen.add(key)
                sources.add(row["source"])
                pool.append({"x": x, "objective": row["objective"] * donor["scale"] / item["scale"]})
                count += 1
            if count:
                borrowed.append({"task": other, "points": count})

        paired, prediction, baseline, reason = [], None, None, None
        if not item["validation"]:
            reason = "无同时具有实测目标和域内前缀预测的独立设计"
        elif len(pool) < 2:
            reason = "跨工程可用的不同设计不足两个"
            if reasons:
                reason += "（" + "、".join(reasons) + "）"
        else:
            try:
                entry = next(e for e in bo.model_plan() if e["kind"] == "objective")
                model, _ = bo._fit_entry(entry, pool)
                in_errors, errors = [], []
                for row in item["validation"]:
                    value = float(model.predict(np.asarray([row["x"]]))[0])
                    if not np.isfinite(value):
                        continue
                    paired.append(row["point"])
                    errors.append(abs(value - row["objective"]))
                    in_errors.append(row["in_domain_error"])
                if errors:
                    prediction, baseline = float(np.mean(errors)), float(np.mean(in_errors))
                else:
                    reason = "没有有限的跨域预测"
            except (ValueError, np.linalg.LinAlgError, KeyError) as error:
                paired = []
                reason = f"跨域拟合失败：{type(error).__name__}"
        out.append({"task": task, "tube": item["tube"], "group": "project", "unit": item["unit"],
                    "origin": item["origin"], "excluded": dict(reasons),
                    "projects_in_tube": sorted({v["project"] for v in domain.values()
                                                if v["tube"] == item["tube"] and v["project"]}),
                    "pool_points": len(pool), "pool_from": json.dumps(borrowed, ensure_ascii=False),
                    "holdout_points": len(paired), "validation_positions": paired,
                    "holdout_error": prediction, "in_domain_error": baseline, "reason": reason})
    return out


def rescaled_config(config: dict, metric: str, unit: str, factor: float):
    """把主目标（连同派生约束）换成等价单位：指标名换写、限值同乘、**量纲系数一起改**。

    与 search_report.rescaled_unit 的差别只在最后一步：那边不改 multiplier，
    于是声明了 quantity 的配置（结构化目标）过不了 engine 的 `_validate_quantity`，
    单位不变性只能记「构造失败」。库里任务的指标没写 quantity，所以那边够用；
    夹具与结构化配置要走这边。
    """
    clone, move = sr.rescaled_unit(config, metric, unit, factor)
    for target in clone["targetsList"]:
        quantity = target.get("quantity")
        scales = {"power": gf.POWER_UNITS, "frequency": gf.FREQUENCY_UNITS,
                  "efficiency": gf.EFFICIENCY_UNITS}.get(quantity)
        if not scales:
            continue
        source, display = target.get("sourceUnit"), target.get("outputUnit")
        if source in scales and display in scales:
            target["multiplier"] = scales[source] / scales[display]
            target["outputUnit"] = display
    return clone, move


def unit_check(bundle: dict, records: list[dict], *, module=None, tag=None) -> dict:
    """等价量纲换算不变性：目标读数与限值同乘一个系数，判定必须不变、预测按同一系数缩放。

    两件事分开验：(1) 逐条 assess 的状态与达标结论一样、主目标缺失与否一样；
    (2) 同一批坐标与读数下 gp() 的预测只差那个系数。指标名没写单位、没有第二个单位可换、
    或有读数的点太少时不做，写明原因（不假装通过）。
    """
    module = module or bo_cold
    config = bundle["config"]
    bo = module.ColdBO(config)
    objective = bo.objective
    declared, family = tr.metric_unit(objective), tr.metric_family(objective)
    if declared is None or family not in tr.CANONICAL:
        return {"checked": 0, "passed": None, "note": f"{objective} 没写单位，换算表认不出"}
    choices = {"power": ("W", "kW", "MW", "GW"), "frequency": ("Hz", "kHz", "MHz", "GHz")}.get(family)
    other = next((unit for unit in choices or () if unit != declared), None)
    if other is None:
        return {"checked": 0, "passed": None, "note": f"{family} 或 {declared} 没有第二个单位可换"}
    factor = tr.UNIT_FACTORS[declared] / tr.UNIT_FACTORS[other]
    variant, move = rescaled_config(config, objective, other, factor)
    try:
        scaled = module.ColdBO(variant)
    except (ValueError, KeyError, TypeError) as error:
        return {"checked": 0, "passed": None,
                "note": f"换单位后构造失败：{type(error).__name__}: {error}"}
    scales = lambda name: tr.metric_family(name) == family and not name.endswith(  # noqa: E731
        ("_fluc_rel", "_side_ratio", "_is_extremum"))
    disagree = []
    for record in records:
        raw = record.get("readings") or {}
        before = bo.assess(raw)
        raw_scaled = {move(name): (value * factor if scales(name) else value)
                      for name, value in raw.items()}
        if raw.get("error"):
            raw_scaled["error"] = raw["error"]
        after = scaled.assess(raw_scaled)
        if before["status"] != after["status"] or bool(before["feasible"]) != bool(after["feasible"]):
            disagree.append({"point": record["point"], "before": before["status"],
                             "after": after["status"]})
        if (before["objective"] is None) != (after["objective"] is None):
            disagree.append({"point": record["point"], "objective_missing": True})
    coords = [record["x"] for record in records if record.get("x") and record.get("objective") is not None]
    values = [float(record["objective"]) for record in records
              if record.get("x") and record.get("objective") is not None]
    prediction = {}
    if len(coords) >= 3:
        x, y = np.asarray(coords), np.asarray(values)
        probe = np.asarray([coords[len(coords) // 2]])
        first = float(module.gp(x, y).predict(probe)[0])
        second = float(module.gp(x, y * factor).predict(probe)[0])
        prediction = {"points": len(coords), "before": round(first, 12),
                      "after_over_factor": round(second / factor, 12),
                      "relative_difference": round(abs(second - first * factor)
                                                   / max(abs(first * factor), 1e-12), 12)}
    return {"metric": objective, "renamed": move(objective), "other_unit": other, "factor": factor,
            "verdicts_checked": len(records), "verdicts_disagree": len(disagree),
            "disagreements": disagree[:10], "prediction": prediction,
            "passed": bool(not disagree and (not prediction or prediction["relative_difference"] < 1e-9))}


# --------------------------------------------------------------------------------------
# 已核实的衍生材料（10 腔那一轮）
# --------------------------------------------------------------------------------------

CBAND_FILES = ("GP_replay.csv", "wave_windows.csv", "points.csv")


def read_csv(path: Path):
    if not path.is_file():
        return None, None
    with open(path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader), list(reader.fieldnames or [])


def cband_report(root) -> dict:
    """核实 reports/cband_20261223 的衍生材料：单位、分母、能不能当原始波形用。

    那一轮的 10 腔任务既不在库里也不在 38 份存档里，所以只核对不重算：
    points.csv / wave_windows.csv 走 MW 与 GHz，GP_replay.csv 的目标读数是 W，
    三张表单位不同，混用之前必须先换算。
    """
    root = Path(root) if root else None
    if root is None or not root.is_dir():
        return {"root": str(root) if root else None, "present": False,
                "reason": "衍生材料目录不在本机"}
    out = {"root": str(root), "present": True, "files": {}}
    for name in CBAND_FILES:
        rows, columns = read_csv(root / name)
        if rows is None:
            out["files"][name] = {"present": False}
            continue
        entry = {"present": True, "rows": len(rows), "columns": columns}
        if name == "points.csv":
            entry["units"] = sorted({column for column in columns if "（" in column})
        if name == "GP_replay.csv":
            numeric = []
            for row in rows:
                try:
                    numeric.append(float(row.get("saved_obj")))
                except (TypeError, ValueError):
                    continue
            entry["saved_obj"] = {"count": len(numeric),
                                  "min": min(numeric) if numeric else None,
                                  "max": max(numeric) if numeric else None}
            entry["noise_sources"] = dict(Counter(str(row.get("obj_noise_source_new") or "")
                                                  for row in rows))
        if name == "wave_windows.csv":
            entry["windows"] = sorted({str(row.get("window") or row.get("窗口") or "")
                                       for row in rows})[:8]
        out["files"][name] = entry
    return out


# --------------------------------------------------------------------------------------
# 逐点账目与异常分组
# --------------------------------------------------------------------------------------

def point_rows(config: dict, records: list[dict], *, tag=None) -> list[dict]:
    """逐点账目：坐标、曲线、复算差、信号状态、重判状态与复测——分母都在这里。"""
    bo = bo_cold.ColdBO(config)
    metrics = metric_names(config)
    seen = {}
    out = []
    for record in records:
        key = bo._point_key(record["x"]) if record.get("x") else None
        duplicate = seen.get(key) if key else None
        if key:
            seen[key] = record["point"]
        kinds, causes = [], []
        for metric in metrics:
            report = signal_of(record, metric)
            if report is None:
                continue
            kinds.append(f"{metric}={report.get('kind')}")
            if report.get("kind") in ("anomalous_peak", "weak", "flat", "monotone"):
                causes.append(f"{metric}:{report.get('kind')}")
            if ((report.get("drift") or {}).get("verdict")) == "unstable":
                causes.append(f"{metric}:unstable")
        out.append({
            "task": tag, "point": record["point"], "index": record["index"],
            "phase": record.get("phase"), "label": record.get("label"),
            "status_recorded": record.get("status_recorded"), "status": record["status"],
            "rescored": bool(record.get("status_recorded")
                             and record.get("status_recorded") != record["status"]),
            "error": "求解未完成" if record.get("error") else None, "objective": record.get("objective"),
            "signal_source": record.get("signal_source"), "recheck_notes": record.get("recheck"),
            "objective_unit": tr.metric_unit(bo.objective), "feasible": record["feasible"],
            "coords_ok": record.get("x") is not None, "curves": bool(record.get("curves")),
            "recheck_max": ((record.get("recheck") or {}).get("max_relative_difference")),
            "signal_kind": ";".join(kinds) or None, "signal_cause": ";".join(causes) or None,
            "duplicates_of": duplicate,
        })
    return out


def outlier_rows(config: dict, records: list[dict], *, tag=None) -> list[dict]:
    """异常分组与弱信号清单：每个点每条读数的诊断结论，以及它在主目标模型里收没收。"""
    bo = bo_cold.ColdBO(config)
    metrics = metric_names(config)
    usable = [record for record in records if record.get("x")]
    reports = {report["key"]: report for report in bo.admission(usable)}
    objective = f"objective:{bo.objective}"
    excluded = {}
    for item in (reports.get(objective) or {}).get("excluded") or []:
        excluded[item["index"]] = item
    out = []
    for record in records:
        for metric in metrics:
            report = signal_of(record, metric)
            if report is None:
                continue
            drift = report.get("drift") or {}
            window = report.get("window") or {}
            drop = excluded.get(record["index"])
            out.append({
                "task": tag, "point": record["point"], "metric": metric,
                "kind": report.get("kind"), "label": report.get("label"),
                "snr": report.get("snr"), "drift_verdict": drift.get("verdict"),
                "drift_ratio": drift.get("ratio"),
                "steady_start": (report.get("steady") or {}).get("start"),
                "window_covers": window.get("covers"),
                "admitted": record["index"] not in excluded,
                "cause": (drop or {}).get("cause"), "reason": (drop or {}).get("reason"),
            })
    return out


# --------------------------------------------------------------------------------------
# 汇总一个任务
# --------------------------------------------------------------------------------------

def bundle_payload(bundle, records: list[dict], meta: dict, *, positions=4, with_windows=False,
                   with_switches=False, with_versions=False, module=None, window_points=20) -> dict:
    """一个任务（库任务或夹具束）里贵的那几段：逐模型前缀预测、窗口对照、开关格、旧版对照。

    记录与账目由调用方先算好（便宜、且跨域留出也要用），这里只算要拟 GP 的部分。
    """
    module = module or bo_cold
    config, tag = bundle["config"], bundle["task"]
    picked = pick_positions(records, positions)
    out = {"task": tag, "positions": picked,
           "points": point_rows(config, records, tag=tag),
           "models": model_rows(module, config, records, picked, tag=tag),
           "outliers": outlier_rows(config, records, tag=tag),
           "windows": (window_rows(config, records, module=module, tag=tag, limit=window_points)
                       if with_windows else []),
           "switches": [], "switch_effects": {}, "versions": [],
           "holdout": holdout_row(config, records, bundle=bundle, module=module, tag=tag),
           "unit_check": unit_check(bundle, records, module=module, tag=tag)}
    if with_switches:
        switches, effects = switch_rows(config, records, picked, tag=tag, module=module)
        out["switches"], out["switch_effects"] = switches, effects
    if with_versions:
        labels = [label for label in versions.ORDER if versions.available(label)]
        out["versions"] = version_rows(config, records, picked, labels=labels, tag=tag,
                                       current_rows=out["models"])
        mark_comparable(out["versions"], labels)
    return out


def cross_payload(bundle: dict, records: list[dict], item: dict) -> dict:
    """训练候选来自实际准入。留出样本仅取域内前缀已评分的不同物理设计。"""
    config, task = bundle["config"], bundle["task"]
    bo = bo_cold.ColdBO(config)
    source = bundle.get("cst_path") or config.get("cstPath")
    objective = bo.targets[bo.objective]
    unit = objective.get("outputUnit") or tr.metric_unit(bo.objective)
    family = objective.get("quantity") or tr.metric_family(bo.objective)
    scale = bo_cold.UNIT_SCALES.get(family, {}).get(unit)
    key = f"objective:{bo.objective}"
    observed = [r for r in records if r.get("x")]
    admitted = bo._admission_rows(observed, keys=[key])[key]["rows"]
    baseline = {r["point"]: r["abs_error"] for r in item["models"]
                if r["model"] == key and r.get("abs_error") is not None}
    designs, sources, train, validation = [], set(), [], []
    seen = set()
    for row in observed:
        x = row["x"]
        source_key = (row.get("source") or task, row.get("source_index") or row["index"])
        point = {"x": x, "objective": row["objective"], "source": source_key,
                 "point": row["point"]}
        designs.append(point)
        sources.add(source_key)
        design = bo._point_key(x)
        if design not in seen and row["point"] in baseline and row["objective"] is not None:
            validation.append({**point, "in_domain_error": baseline[row["point"]]})
        seen.add(design)
    admitted_points = {r["point"] for r in admitted}
    train = [p for p in designs if p["point"] in admitted_points]
    return {"task": task, "config": config, "tube": item["holdout"]["tube"],
            "project": item["holdout"]["project"], "revision": config.get("projectRevision"),
            "origin": bundle.get("origin") or (records[0].get("origin") if records else "live_db"),
            "objective": bo.objective, "unit": unit, "scale": scale,
            "identity": (family, objective.get("extractMethod", "time_mean"), objective.get("mode")),
            "variables": list(bo.names), "training": train, "validation": validation,
            "sources": sources, "designs": designs, "known_tube": sr.cavity_hint(source) is not None}


# --------------------------------------------------------------------------------------
# 组装、写盘、命令行
# --------------------------------------------------------------------------------------

def cache_path(out, task: str, compute=None) -> Path:
    """无标识的早期批次单独保留。不同输入和参数各用一份文件，改回参数仍可直接复用。"""
    root = Path(out) / "cache"
    if compute is None:
        return root / f"{task}.json"
    key = json.dumps([task, compute], sort_keys=True, ensure_ascii=False).encode("utf-8")
    return root / f"{hashlib.sha256(key).hexdigest()}.json"


def load_cache(out, task: str, compute=None):
    path = cache_path(out, task, compute)
    if not path.is_file():
        return None
    try:
        item = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if not isinstance(item, dict) or (compute is not None and item.get("task") != task):
        return None
    return item


def write_cache(out, task: str, payload: dict) -> Path:
    path = cache_path(out, task, payload.get("compute"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=float),
                    encoding="utf-8")
    return path


def _source_digest(labels):
    """实际可用的旧版本和本次回放实现发生变化时，不能继续套用先前的预测。"""
    digest = hashlib.sha256()
    for path in (__file__, bo_cold.__file__, evaluator.__file__, sd.__file__, tr.__file__, sr.__file__):
        digest.update(hashlib.sha256(Path(path).read_bytes()).digest())
    for label in labels:
        digest.update(versions.revision(label).encode("utf-8"))
    return digest.hexdigest()


def compute_of(*, positions: int, window_points: int, with_switches: bool, with_windows: bool,
               with_versions: bool, seed: int, records: list, config=None, cst_path=None,
               source_digest=None) -> dict:
    """逐条摘要包含读数、曲线、时间顺序和配置。报告只保存摘要，避免复制原始波形。"""
    digest = hashlib.sha256()
    for value in ((config, cst_path), *records):
        digest.update(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), default=float).encode("utf-8"))
        digest.update(b"\n")

    return {"positions": int(positions), "window_points": int(window_points),
            "switches": bool(with_switches), "windows": bool(with_windows),
            "versions": bool(with_versions), "seed": int(seed), "records": len(records),
            "records_digest": digest.hexdigest(), "source_digest": source_digest}


def cache_label(cached: dict, requested: dict):
    """仅复用计算标识完全匹配的结果，避免把未启用的开关或窗口混入汇总。"""
    stored = cached.get("compute")
    if not isinstance(stored, dict) or not stored:
        return "recomputed", {"note": "缺少计算标识"}
    if stored != requested:
        return "recomputed", {"differs": sorted(key for key in stored.keys() | requested.keys()
                                                if key not in stored or key not in requested
                                                or stored[key] != requested[key])}
    return "hit", {}


def fixture_bundles() -> list[dict]:
    """六条夹具束。cross_unit 的第二束挂在 paired 上，一起放进来当独立任务。"""
    out = []
    for bundle in gf.all_fixtures():
        bundle["origin"] = "fixture"
        out.append(bundle)
        paired = bundle.get("paired")
        if paired:
            paired["origin"] = "fixture"
            out.append(paired)
    return out


def build(*, db=None, cband=None, fixtures=True, tasks=None, limit=None, positions=4,
          factorial_tasks=3, window_tasks=3, window_points=20, with_versions=True, seed=0,
          out=None, cache=True, fresh=False) -> dict:
    """跑出一份完整结果。夹具总是跑；库任务按 --tasks / --limit 取样，分批可复用缓存。"""
    started = time.time()
    bundles = fixture_bundles() if fixtures else []
    skipped, note, total = [], None, 0
    if db:
        library = db_bundles(db, tasks=tasks, limit=limit, with_curves_only=False)
        bundles.extend(library["bundles"])
        skipped = library["skipped"]
        note, total = library["note"], library["tasks_total"]
    if tasks and not fixtures:
        wanted = set(tasks)
        bundles = [bundle for bundle in bundles if bundle["task"] in wanted]
    if not bundles:
        raise SystemExit("没有读到任何任务（库不在、或 --tasks 没选中）")

    fixtures = [bundle for bundle in bundles if bundle.get("origin") == "fixture"]
    live = sorted((bundle for bundle in bundles if bundle.get("origin") != "fixture"),
                  key=lambda bundle: bundle["task"])
    # 开关格与窗口对照是最贵的两段：夹具都跑（很小），库任务按任务名取前 N 个（确定性，不随机）
    factorial_ids = {bundle["task"] for bundle in fixtures} | {
        bundle["task"] for bundle in live[:max(factorial_tasks, 0)]}
    with_curves = [bundle for bundle in live
                   if any(point.get("curves") for point in bundle["points"])]
    window_ids = {bundle["task"] for bundle in fixtures
                  if any(point.get("curves") for point in bundle["points"])} | {
        bundle["task"] for bundle in with_curves[:max(window_tasks, 0)]}

    payload = {"provenance": PROVENANCE, "factors": dict(FACTORS), "windows": WINDOW_RULES,
               "inputs": [], "points": [], "models": [], "outliers": [], "windows_table": [],
               "switches": [], "versions": [], "domains": [], "unit_checks": {},
               "cross_domain": [], "accuracy": [], "version_pairs": {}, "effects": {},
               "skipped": skipped, "gaps": [], "commands": [], "timing": {}}
    per_task_switch = defaultdict(dict)
    cross_items = {}
    caches = {}
    labels = [label for label in versions.ORDER if versions.available(label)] if with_versions else []
    source_digest = _source_digest(labels)
    for bundle in bundles:
        task = bundle["task"]
        origin = "fixture" if bundle.get("origin") == "fixture" else "live_db"
        # 记录与账目每次都重算（便宜，且跨域留出也要用）；贵的几段走缓存
        records, meta = records_from_points(bundle["config"], bundle["points"], origin=origin)
        requested = compute_of(positions=positions, window_points=window_points,
                               with_switches=task in factorial_ids, with_windows=task in window_ids,
                               with_versions=with_versions, seed=seed, records=records,
                               config=bundle["config"], cst_path=bundle.get("cst_path"),
                               source_digest=source_digest)
        cached = load_cache(out, task, requested) if (cache and out and not fresh) else None
        label, note = ("computed", {})
        if cached is not None:
            label, note = cache_label(cached, requested)
            if label == "recomputed":
                cached = None
        if cached is not None:
            item = {**cached, "cache": label, "compute_note": note}
        else:
            started_at = time.time()
            item = bundle_payload(bundle, records, meta, positions=positions,
                                  with_windows=task in window_ids,
                                  with_switches=task in factorial_ids,
                                  with_versions=with_versions, window_points=window_points)
            item["seconds"] = round(time.time() - started_at, 2)
            item["compute"] = requested
            if out:
                write_cache(out, task, item)
            item["cache"] = label
        caches[task] = {"label": label, "compute": requested, "note": note,
                        "seconds": item.get("seconds")}
        print(f"   {task} 点 {len(records)} 缓存 {label}"
              + (f" 用时 {item.get('seconds')}s" if cached is None else "")
              + (f" {json.dumps(note, ensure_ascii=False)}" if note else ""), flush=True)
        item["positions"] = item.get("positions") or []
        item.setdefault("status", bundle.get("status"))
        payload["inputs"].append({
            "task": task, "origin": meta.get("origin"),
            "points": meta.get("task_points"), "coords_ok": meta.get("coords_ok"),
            "curves": meta.get("curves"), "readings": meta.get("readings"),
            "rescored": meta.get("rescored"), "failures": meta["failures"], "recheck_rows": meta.get("recheck_rows"),
            "recheck_max": meta.get("recheck_max"), "signals": meta.get("signals"),
            "unknown_signals": meta.get("unknown"), "stable_start": meta.get("stable_start"),
            "objective": meta.get("objective"), "frequency": meta.get("frequency"),
            "positions": item["positions"], "cache": item["cache"],
            "compute": requested, "compute_note": note,
        })
        payload["points"].extend(item["points"])
        payload["models"].extend(item["models"])
        payload["outliers"].extend(item["outliers"])
        payload["windows_table"].extend(item["windows"])
        payload["switches"].extend(item["switches"])
        payload["versions"].extend(item["versions"])
        objective = meta.get("objective")
        errors = [row["abs_error"] for row in item["models"]
                  if row["model"] == f"objective:{objective}" and row["abs_error"] is not None]
        item["holdout"]["in_domain_error"] = float(np.mean(errors)) if errors else None
        payload["domains"].append(item["holdout"])
        payload["unit_checks"][task] = item["unit_check"]
        cross_items[task] = cross_payload(bundle, records, item)
        for outcome, computed in (item.get("switch_effects") or {}).items():
            if computed and computed.get("cells"):
                per_task_switch[outcome][task] = computed

    for outcome in SWITCH_OUTCOMES:
        payload["effects"][outcome] = factorial_summary(per_task_switch.get(outcome, {}))
    payload["switch_effects_per_task"] = {
        outcome: dict(tasks) for outcome, tasks in per_task_switch.items()}

    if labels:
        payload["version_pairs"] = version_pairs(payload["versions"], labels)
    payload["version_accuracy"] = accuracy(payload["versions"], comparable_only=True)
    # 精度：逐模型一版（单版本，所有判出预测的点都算）＋跨版本可比集一版
    payload["accuracy"] = accuracy(payload["models"])

    payload["cross_domain"] = cross_domain(cross_items)
    matched = {row["task"]: row for row in payload["cross_domain"]}
    for domain in payload["domains"]:
        current = matched[domain["task"]]
        domain.update({k: current[k] for k in ("holdout_points", "holdout_error", "in_domain_error")})
        domain["reason"] = domain.get("reason") or current["reason"]
    payload["cband"] = cband_report(cband)
    payload["timing"] = {"seconds": round(time.time() - started, 2), "bundles": len(bundles),
                         "fixtures": sum(1 for bundle in bundles if bundle.get("origin") == "fixture")}
    # 每个任务到底是这一批算的、还是沿用缓存：分批跑时这段是唯一能对上号的东西
    payload["caches"] = caches
    payload["cache_labels"] = dict(Counter(str(entry["label"]) for entry in caches.values()))
    payload["totals"] = totals(payload)
    payload["gaps"] = gaps(payload)
    return payload


def gaps(payload: dict) -> list[str]:
    """资料缺口：写清哪一段没验、为什么，不用汇总数字顶替。"""
    out = []
    inputs = payload["inputs"]
    with_curves = [item for item in inputs if item["curves"]]
    if not with_curves:
        out.append("一条带曲线的点都没有：稳态窗口对照与复算读数都跑不了")
    else:
        out.append(f"{len(with_curves)} / {len(inputs)} 个任务带曲线，分窗有效点数见 totals.windows")
    if payload["cband"].get("present") is False:
        out.append(f"10 腔那一轮的衍生材料不在本机（{payload['cband'].get('root')}）")
    else:
        out.append("10 腔那一轮只核对了口径与单位，没有重算：它的任务既不在库里也不在存档里")
    if not payload["switches"]:
        out.append("开关对照没跑（任务样本为空）")
    if not payload["cross_domain"]:
        out.append("跨域留出没跑出来：同管型里没有第二个工程")
    if not any(item.get("holdout_error") is not None for item in payload["cross_domain"]):
        out.append("跨域留出未形成可比误差，分任务原因见 cross_domain")
    if payload["unit_checks"]:
        failed = [task for task, item in payload["unit_checks"].items()
                  if item.get("passed") is False]
        if failed:
            out.append(f"单位不变性没过：{'、'.join(sorted(failed)[:6])}")
    return out


def totals(payload: dict) -> dict:
    models = [row for row in payload["models"] if row["version"] == "worktree"]
    scored = [row for row in models if row["abs_error"] is not None and not row.get("repeat")]
    per_model = defaultdict(list)
    for row in scored:
        per_model[row["model"]].append(row["abs_error"])
    return {
        "inputs": len(payload["inputs"]),
        "points": len(payload["points"]),
        "points_with_curves": sum(item["curves"] for item in payload["inputs"]),
        "tasks_with_curves": sum(bool(item["curves"]) for item in payload["inputs"]),
        "failures": sum(item.get("failures", 0) for item in payload["inputs"]),
        "windows": window_summary(payload["windows_table"]),
        "coords_ok": sum(item["coords_ok"] for item in payload["inputs"]),
        "rescored": sum(item["rescored"] for item in payload["inputs"]),
        "signals": {kind: sum((item["signals"] or {}).get(kind, 0) for item in payload["inputs"])
                    for kind in sorted({kind for item in payload["inputs"]
                                        for kind in (item["signals"] or {})})},
        "unknown_signals": sum(item["unknown_signals"] for item in payload["inputs"]),
        "outliers": {"rows": len(payload["outliers"]),
                     "kinds": dict(Counter(row["kind"] for row in payload["outliers"])),
                     "not_admitted": sum(not row["admitted"] for row in payload["outliers"]),
                     "weak": sum(row["kind"] == "weak" for row in payload["outliers"])},
        "model_rows": len(models),
        "model_scored": len(scored),
        "mae_by_model": {model: (round(float(np.mean(values)), 9) if values else None)
                         for model, values in sorted(per_model.items())},
        "window_rows": len(payload["windows_table"]),
        "window_changes": {window: sum(1 for row in payload["windows_table"]
                                       if row["window"] == window and row["changed"])
                           for window in sorted({row["window"] for row in payload["windows_table"]})},
        "switch_rows": len(payload["switches"]),
        "version_rows": len(payload["versions"]),
        "cross_domain_rows": len(payload["cross_domain"]),
        "unit_invariance": {"passed": sum(bool(item.get("passed")) for item in
                                          payload["unit_checks"].values()),
                            "total": len(payload["unit_checks"])},
        "fixture_rows": sum(1 for item in payload["inputs"] if item["origin"] == "fixture"),
    }


def write_results(out, payload: dict) -> list[Path]:
    out = Path(out)
    written = [tr.write_csv(out / "gp_points.csv", payload["points"], POINT_COLUMNS),
               tr.write_csv(out / "gp_models.csv", payload["models"], MODEL_COLUMNS),
               tr.write_csv(out / "gp_accuracy.csv", payload["accuracy"], ACCURACY_COLUMNS),
               tr.write_csv(out / "gp_versions.csv", payload["versions"], VERSION_COLUMNS),
               tr.write_csv(out / "gp_version_accuracy.csv", payload["version_accuracy"],
                            ACCURACY_COLUMNS),
               tr.write_csv(out / "gp_outliers.csv", payload["outliers"], OUTLIER_COLUMNS),
               tr.write_csv(out / "gp_windows.csv", payload["windows_table"], WINDOW_COLUMNS),
               tr.write_csv(out / "gp_switches.csv", payload["switches"], SWITCH_COLUMNS),
               tr.write_csv(out / "gp_domains.csv", payload["domains"], DOMAIN_COLUMNS),
               tr.write_csv(out / "gp_cross.csv", payload["cross_domain"], CROSS_COLUMNS)]
    written.append(versions.write_reference(out / "gp_summary.json", payload))
    return written


def default_cband():
    """衍生材料目录：工作树里没有就往上找（用户主目录与隔离工作树共用同一个 reports）。"""
    for base in (ROOT, *ROOT.parents):
        candidate = base / "reports" / "cband_20261223"
        if candidate.is_dir():
            return str(candidate)
    return str(ROOT / "reports" / "cband_20261223")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    warnings.filterwarnings("ignore", category=Warning)
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", help="库路径（只读打开；不传就只跑夹具）")
    parser.add_argument("--fixture", action="store_true", help="连夹具一起跑（默认就跑）")
    parser.add_argument("--no-fixture", dest="fixture", action="store_false", help="只跑库任务")
    parser.add_argument("--cband", default=default_cband(),
                        help="已核实的衍生材料目录（10 腔那一轮）")
    parser.add_argument("--out", default=str(ROOT / "docs" / "bo_replay" / "out_gp"),
                        help="输出目录")
    parser.add_argument("--tasks", action="append",
                        help="只跑这些任务（可重复；一次给多个用逗号分隔）")
    parser.add_argument("--limit", type=int, help="最多取几个库任务")
    parser.add_argument("--positions", type=int, default=4, help="每个任务在几个点上做前缀预测")
    parser.add_argument("--factorial-tasks", type=int, default=3, help="开关对照取几个任务")
    parser.add_argument("--window-tasks", type=int, default=3, help="窗口对照取几个任务")
    parser.add_argument("--window-points", type=int, default=20,
                        help="窗口对照每个任务最多逐点比几个点（大任务按点序取前若干个）")
    parser.add_argument("--no-versions", dest="versions", action="store_false",
                        help="不做旧版对照（只跑工作树）")
    parser.add_argument("--no-cache", dest="cache", action="store_false", help="每次都重算")
    parser.add_argument("--fresh", action="store_true", help="忽略已有缓存重算")
    parser.add_argument("--seed", type=int, default=0, help="自举区间的种子（与任务种子无关）")
    parser.set_defaults(fixture=True, versions=True)
    args = parser.parse_args(argv)
    tasks = [item.strip() for chunk in (args.tasks or []) for item in chunk.split(",") if item.strip()]
    payload = build(db=args.db, cband=args.cband, fixtures=args.fixture, tasks=tasks or None,
                    limit=args.limit, positions=args.positions,
                    factorial_tasks=args.factorial_tasks, window_tasks=args.window_tasks,
                    window_points=args.window_points,
                    with_versions=args.versions, seed=args.seed, out=args.out,
                    cache=args.cache, fresh=args.fresh)
    written = write_results(args.out, payload)
    print(f"任务 {payload['totals']['inputs']}（夹具 {payload['totals']['fixture_rows']}），"
          f"点 {payload['totals']['points']}，逐模型行 {payload['totals']['model_rows']}，"
          f"窗口行 {payload['totals']['window_rows']}，开关行 {payload['totals']['switch_rows']}，"
          f"用时 {payload['timing']['seconds']}s")
    for path in written:
        print("  ", path)
    for item in payload["gaps"]:
        print("   缺口：", item)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
