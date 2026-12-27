"""搜索回放（P1 与离线 P2）：真实存档 → 逐点重评分、前缀选点重放、配对对照、
单参数与联合调频、开关对照、等价量纲不变性与无泄漏检查。

只读输入（存档 JSON 与可选的库）、只写 --out；不启动求解器、不调外部模型、不写活库、不发布。

与 tools/bo_replay 其余模块的分工：
  trajectory.py  归一层（存档 → 逐点轨迹、去重、单位、前缀量、计数）——本模块只读它的结论，不改它；
  versions.py    pre_p0 / p0 / worktree 三个版本的取源——本模块按标签取模块对象现算；
  replay.py      命令行入口与 points/groups/compare——本模块另写搜索口径的结果文件；
  engine/bo_cold.py 生产策略——本模块只调它（assess、propose、_candidate_pool、_search 的 judge），不改它。

存档里没有 config（paramsList / targetsList），所以本模块先从（归一化坐标, 物理取值）反解每个变量的
上下限与基准值、从约束清单反解目标与限值，再按反解出的配置把对应版本的 bo_cold.py 装起来重放。
反解得到什么、认不出什么逐条写在 search_summary.json 的 reconstruction 里；
重评分一致率与开局重合度就是这份反解的验收。

结果文件的列见 SEARCH_POINT_COLUMNS 等常量，真实回放报告仅保留在本机的 docs/bo_replay/ 中。
"""
from __future__ import annotations

import argparse
from copy import copy, deepcopy
import hashlib
import math
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import warnings
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.bo_replay import replay                              # noqa: E402
from tools.bo_replay import trajectory as tr                    # noqa: E402
from tools.bo_replay import versions                             # noqa: E402

#: 逐点结果：存档记录 + 重评分 + 违反度 + 调频分类 + 记录下来的选点审计。
SEARCH_POINT_COLUMNS = (
    "project_id", "tube", "task", "point", "index", "phase", "label", "strategy", "origin_kind",
    "status_recorded", "status_rescored", "feasible_recorded", "feasible_rescored",
    "objective", "objective_rescored", "objective_unit", "objective_canonical",
    "objective_canonical_unit", "seconds", "measured", "scored", "duplicate_of",
    "is_first_feasible", "attempts_before", "effective_before", "gap", "gap_blocked", "near_feasible",
    "in_band", "band_low", "band_high", "perturbation", "changed_variables", "displacement", "axis",
    "recorded_radius", "recorded_restart", "recorded_choice_source", "recorded_changed_choice",
    "coverage_count", "sensitivity_count",
)
#: 前缀选点：每个采样步 × 每个版本一行。
DECISION_COLUMNS = (
    "project_id", "tube", "task", "point", "version", "trained_on", "recorded_label",
    "recorded_strategy", "recorded_origin", "engine_label", "engine_phase", "engine_strategy",
    "hit_grid", "hit_loose", "distance", "pool_size", "recorded_in_pool", "recorded_rank",
    "recorded_pool", "recorded_predicted", "recorded_feasible_prob", "selected_source",
    "coverage_count", "sensitivity_count", "changed_choice", "radius", "restart", "note",
    "pool_scope", "challenger_center", "locked", "final_pool_size", "recorded_in_final_pool",
    "rank_scope", "config_source",
)
#: 单参数与联合调频。
PERTURB_COLUMNS = (
    "project_id", "tube", "task", "point", "kind", "pair", "variables", "displacement", "axis",
    "frequency", "frequency_delta", "objective", "objective_delta", "in_band", "baseline_in_band",
    "band_low", "band_high", "gap", "gap_blocked", "measured", "baseline_point", "matched_pair",
    "budget", "directions", "baseline_frequency", "before_offset", "after_offset", "baseline_gap",
)
#: 配对对照。
PAIR_COLUMNS = ("project_id", "tube", "stratum", "left", "right", "budget_left", "budget_right",
                "left_attempts", "right_attempts", "left_measured", "right_measured",
                "left_feasible", "right_feasible", "left_first_feasible", "right_first_feasible",
                "left_effective", "right_effective", "left_gap_first", "right_gap_first",
                "left_best", "right_best", "matched", "note")
#: 开关对照。
SWITCH_COLUMNS = ("project_id", "tube", "task", "switch", "value", "initial_points", "initial_joint",
                  "initial_spread", "limit_count", "rescue_ready", "quota", "idle_modules",
                  "decision_labels", "changed_fields", "changed", "note", "constructed", "triggered",
                  "trigger_reason", "evaluable", "decision_changed", "reuse_candidates",
                  "positions", "seed", "decision_coordinates")
#: 无泄漏检查。
LEAK_COLUMNS = ("project_id", "tube", "task", "point", "version", "continuing_label",
                "alone_label", "distance", "identical", "same_label", "same_coordinates",
                "config_source", "config_digest", "prefix_indices", "same_inputs",
                "continuing_x", "alone_x", "strict", "recorded_distance")

DECIMALS = 9
#: 主目标之外的量纲缺省单位（指标名没写单位时用，只作对照）。
DEFAULT_UNITS = {"power": "W", "frequency": "GHz", "efficiency": "%"}
#: 同一量纲的另一个单位，用来做等价换算不变性（按顺序取第一个与声明单位不同的）。
UNIT_CHOICES = {"power": ("GW", "MW", "kW"), "frequency": ("GHz", "MHz"), "efficiency": ("%",),
                "voltage": ("V", "kV"), "length": ("mm", "m")}
#: 存档不记、但口径必须一致的指标字段：从库里同工程的最近一次任务补（见 db_hints）。
#: 量纲、单位与倍率由指标名反解，必须自洽，所以不从库里抄；target_val 这类是「那次运行的目标」，
#: 抄过来就把改过目标的对照抹平了，也不抄。
TARGET_FIELDS = ("path", "extractMethod", "sourceFrequencyUnit", "unit", "freqUnit", "freq_interp",
                 "extremum_type", "bw_threshold", "bw_compare", "bw_freq_range", "require_extremum")
DIMENSIONLESS = ("_fluc_rel", "_side_ratio", "_is_extremum")

#: 开关对照表：开关名 → 说明。取值见 _values_for。
SWITCHES = (
    ("jointPerturbation", "开局带不带联合扰动点（也决定搜索阶段有没有敏感方向候选）"),
    ("band.enabled", "进带模块总开关"),
    ("band.pullIn", "进带模块的拉进带"),
    ("band.rescue", "进带模块的起振修复（界面上叫救活）"),
    ("lock.enabled", "锁频投影"),
    ("lock.soft", "锁频软限制"),
    ("trust.challengers", "卡住后换中心（挑战者）"),
    ("trust.shrink", "旧的缩放心域规则"),
    ("physics.workingRatio", "工作比约束"),
    ("reuse.enabled", "同一工程的历史复用"),
    ("parameterDecimals", "固定小数精度"),
)


# --------------------------------------------------------------------------------------
# 分层与去标识
# --------------------------------------------------------------------------------------

def parent_metric(metric: str) -> str:
    """派生指标的主读数名：功率 (GW)_fluc_rel → 功率 (GW)。tr.SUFFIXES 是（后缀, 量纲族）对。"""
    for suffix, _family in tr.SUFFIXES:
        if (metric or "").endswith(suffix):
            return metric[: -len(suffix)]
    return metric


def cavity_hint(source: str | None):
    """管型里的腔数：只认工程文件名里的 “N-cavity”（允许 - _ 空格分隔），认不出就是 None。"""
    found = re.search(r"(\d+)\s*[-_ ]?\s*cavity", (source or "").lower())
    return int(found.group(1)) if found else None


def cst_name(source: str | None) -> str | None:
    text = str(source or "")
    return Path(text.replace("\\", "/")).name if text else None


def profile(traj: dict, project_id: str) -> dict:
    """一份存档的分层信息：工程编号（去标识）、管型、目标量纲、频带与变量数。

    工程身份不直接用 .cst 路径（任务 3 F2：同一根管型在存档里对应四个路径），这里只按首现顺序编号；
    分层键另按「目标 + 约束指标 + 变量 + 频带」算，路径不同而口径相同的任务落在同一层。
    """
    objective = traj["objective"]
    bounds = {entry.get("metric"): entry for entry in (traj["constraints"] or [])}
    frequency = next((name for name in bounds
                      if tr.metric_family(parent_metric(name)) == "frequency"
                      and bounds[name].get("min") is not None and bounds[name].get("max") is not None), None)
    band = ((bounds.get(frequency, {}).get("min"), bounds.get(frequency, {}).get("max"))
            if frequency else (None, None))
    variables = list(traj["variables"] or [])
    return {
        "project_id": project_id, "project": traj["project"], "cst": cst_name(traj["project"]),
        "cavities": cavity_hint(traj["project"]), "variables": variables,
        "variable_count": len(variables), "objective": objective,
        "objective_family": tr.metric_family(objective), "objective_unit": tr.metric_unit(objective),
        "constraints": sorted({parent_metric(entry.get("metric"))
                               for entry in (traj["constraints"] or [])}),
        "band_metric": frequency, "band": band, "kind": traj["kind"],
        "budget": traj["budget"], "points": len(traj["points"]),
    }


def tube_label(info: dict) -> str:
    """分层用的管型叫法：腔数 · 变量数 · 目标量纲。腔数认不出就写“未知腔数”。"""
    return (f"{info['cavities'] or '未知腔数'}腔·{info['variable_count']}变量·"
            f"{info['objective_family'] or '无单位目标'}")


def stratum_key(info: dict) -> str:
    """分层键：目标、约束指标、变量与频带。工程路径不在里面。"""
    band = "-".join("none" if value is None else f"{value:g}" for value in info["band"])
    return "|".join([info["objective"] or "none", ",".join(info["constraints"]),
                     ",".join(info["variables"]), band])


def project_ids(trajectories: list[dict]) -> dict:
    """工程路径 → P1、P2…（按任务号顺序首现）。结果文件里不带路径。"""
    order: dict[str, str] = {}
    for traj in sorted(trajectories, key=lambda item: item["task"]):
        order.setdefault(traj["project"] or "unknown", f"P{len(order) + 1}")
    return order


def sample_tasks(trajectories: list[dict], ids: dict, limit: int) -> list[str]:
    """选点重放的任务样本：每层先取预算最大的一个，再按层轮转补足 limit 个（确定性，不随机）。"""
    if limit <= 0 or limit >= len(trajectories):
        return [traj["task"] for traj in trajectories]
    by_stratum = defaultdict(list)
    for traj in trajectories:
        by_stratum[stratum_key(profile(traj, ids[traj["project"] or "unknown"]))].append(traj)
    for rows in by_stratum.values():
        rows.sort(key=lambda item: (-(int(item["budget"] or 0)), item["task"]))
    picked, index = [], 0
    while len(picked) < limit:
        added = False
        for rows in by_stratum.values():
            if index < len(rows):
                picked.append(rows[index]["task"])
                added = True
                if len(picked) >= limit:
                    break
        if not added:
            break
        index += 1
    return picked


# --------------------------------------------------------------------------------------
# 反解配置
# --------------------------------------------------------------------------------------

DROP_RECORD_KEYS = ("status", "objective", "feasible", "constraints", "metrics", "error", "index",
                    "seconds", "progress", "_bo", "selection_audit", "challenger", "band", "quota",
                    "strategy", "model", "radius", "restart", "acquisition", "prediction",
                    "uncertainty", "feasibility", "ensemble_weight", "candidate_index")


def archive_records(traj: dict):
    """(summary, records, parameters_by_point)。库任务没有 summary.json，本模块只管存档。"""
    if not traj.get("path"):
        raise ValueError(f"{traj['task']} 不是存档任务，没有 summary.json 可读")
    data = Path(traj["path"]).read_bytes()
    if traj.get("digest") and hashlib.sha256(data).hexdigest() != traj["digest"]:
        raise ValueError(f"{traj['task']} 的存档在读取后发生变化，请重新载入")
    summary = json.loads(data)
    return summary, list(summary.get("records") or []), summary.get("parameters_by_point") or {}


def proposal_of(record: dict) -> dict:
    """记录 → 选点提议：去掉 assess 与归档补上的字段，剩下的就是当时交给仿真器的那一份。"""
    return {key: value for key, value in record.items() if key not in DROP_RECORD_KEYS}


def readings_of(record: dict) -> dict:
    """记录 → 原始读数（assess 的输入）。报错的读数带 error。"""
    raw = dict(record.get("metrics") or {})
    if record.get("error"):
        raw["error"] = record["error"]
    return raw


def variable_spans(traj: dict, records: list[dict], parameters: dict) -> dict:
    """按（归一化坐标, 物理取值）反解每个变量的上下限。

    坐标与取值是仿射关系（physical：low + width·x），两个不同的取值就能定出上下限，其余点用来复核，
    残差写进 reconstruction。取值只有一种时上下限认不出，按 ±1 占位并标出来。
    """
    out = {}
    for position, name in enumerate(traj["variables"] or []):
        pairs = []
        for record in records:
            coords = record.get("x")
            params = parameters.get(str(record.get("index", 0))) or {}
            value = params.get(name)
            if isinstance(coords, (list, tuple)) and position < len(coords) and value is not None:
                try:
                    pairs.append((float(coords[position]), float(value)))
                except (TypeError, ValueError):
                    continue
        distinct = sorted({value for _, value in pairs})
        if len(distinct) >= 2:
            low_pair = min(pairs, key=lambda item: item[1])
            high_pair = max(pairs, key=lambda item: item[1])
            if high_pair[0] > low_pair[0]:
                slope = (high_pair[1] - low_pair[1]) / (high_pair[0] - low_pair[0])
                low = low_pair[1] - low_pair[0] * slope
                out[name] = {"low": float(low), "high": float(low + slope), "residual":
                             float(max(abs(low + x * slope - v) for x, v in pairs)),
                             "pairs": len(pairs), "distinct": len(distinct)}
                continue
        if pairs:
            out[name] = {"low": distinct[0] - 1.0, "high": distinct[0] + 1.0, "residual": 0.0,
                         "pairs": len(pairs), "distinct": len(distinct), "placeholder": True}
    return out


def detect_decimals(spans: dict, coords: list) -> int | None:
    """固定小数精度：能让全部坐标落在格点上、格数最小的那个小数位。认不出就是 None。"""
    for digits in range(7):
        scale = 10 ** digits
        steps = [round((row["high"] - row["low"]) * scale) for row in spans.values()]
        if not steps or any(step <= 0 for step in steps):
            continue
        if all(abs(value * step - round(value * step)) <= 1e-6 * max(1.0, abs(value * step))
               for row in coords for value, step in zip(row, steps)):
            return digits
    return None


def objective_mode(traj: dict, records: list[dict]) -> str | None:
    """原配置与模型声明优先。只有旧档的已知候选能唯一对应极值时才反推方向。"""
    if "best_feasible" not in traj and traj.get("path") and traj.get("origin") != "db":
        summary, _, _ = archive_records(traj)
        traj = {**summary, **traj}
    declared = tr.declared_direction(traj)
    if declared:
        return declared
    if (traj.get("objective_mode") or any(
            isinstance(m, dict) and m.get("kind") == "objective" and m.get("direction")
            and m.get("metric") == traj.get("objective") for m in traj.get("models") or [])):
        return None
    possible = set(tr.MODES)
    for field in ("best_feasible", "pre_confirmation_candidate"):
        candidate = traj.get(field) or {}
        value = candidate.get("objective")
        if value is None:
            continue
        scores = [r["objective"] for r in records if r.get("feasible") and r.get("objective") is not None
                  and r.get("phase") != "confirmation"
                  and (field == "best_feasible" or r.get("origin") != "reuse")]
        if not scores:
            return None
        possible &= {mode for mode, choose in tr.MODES.items()
                     if math.isclose(choose(scores), value, rel_tol=1e-10, abs_tol=1e-14)}
    return next(iter(possible)) if len(possible) == 1 else None


def targets_for(traj: dict, mode: str) -> list[dict]:
    """约束清单 → targetsList。派生约束（波动、杂模比）挂回主读数；主读数的界限只认它自己那一条。

    主目标一定进清单（有的存档只在约束里列了派生项），没有界限就只当目标。
    """
    objective = traj["objective"]
    entries = list(traj["constraints"] or [])
    if not any(entry.get("metric") == objective or (entry.get("metric") or "").startswith(objective)
               for entry in entries):
        entries = [{"metric": objective, "min": None, "max": None}] + entries
    parents, out = [], []
    for entry in entries:
        parent = parent_metric(entry.get("metric"))
        if parent in parents:
            continue
        parents.append(parent)
        frequency = tr.metric_family(parent) == "frequency"
        low, high = entry.get("min"), entry.get("max")
        target = {"name": parent, "path": f"cst://{parent}#result",
                  "mode": "target" if (frequency and low is not None and high is not None) else mode,
                  "extractMethod": "freq_peak" if frequency else "time_mean",
                  "constraints": {"enable": True}}
        if target["mode"] == "target":
            target.update(target_val=(low + high) / 2, tolerance=(high - low) / 2,
                          sourceFrequencyUnit="GHz")
        elif entry.get("metric") == parent:
            if low is not None:
                target["constraints"]["min"] = low
            if high is not None:
                target["constraints"]["max"] = high
        family = tr.metric_family(parent)
        target["quantity"] = {"power": "power", "frequency": "frequency",
                              "efficiency": "efficiency"}.get(family)
        target["sourceUnit"] = tr.metric_unit(parent) or DEFAULT_UNITS.get(family)
        target["outputUnit"] = target["sourceUnit"]
        target["multiplier"] = 1
        out.append(target)
    for entry in entries:
        target = next(item for item in out if item["name"] == parent_metric(entry.get("metric")))
        metric = entry.get("metric")
        if metric.endswith("_fluc_rel") and entry.get("max") is not None:
            target["constraints"].update(max_fluc=entry["max"] * 100, fluc_type="relative")
        elif metric.endswith("_fluc_abs") and entry.get("max") is not None:
            target["constraints"].update(max_fluc=entry["max"], fluc_type="absolute")
        elif metric.endswith("_side_ratio") and entry.get("max") is not None:
            target["constraints"]["max_side_ratio"] = entry["max"] * 100
    return out


def reconstruct(traj: dict, summary: dict, records: list[dict], parameters: dict, *, tube=None,
                seed=None, hybrid=None, joint=None, overrides=None, sign=None, hints=None) -> tuple[dict, dict]:
    """存档 → ColdBO 配置 + 一份反解说明（哪些是反解出来的、哪些是假定、哪些认不出）。

    hints 是从库里同工程任务读来的（耦合缝是否保持中心、稳态窗口、物理角色取法）：存档不记这些，
    但历史重判要与旧任务同判据，所以按证据补上并写明来源任务。
    """
    view = {**traj, **{k: summary[k] for k in ("objective_mode", "models", "config",
                                                  "pre_confirmation_candidate") if k in summary},
            "best_feasible": summary.get("best_feasible")}
    spans = variable_spans(view, records, parameters)
    coords = [record["x"] for record in records if isinstance(record.get("x"), (list, tuple))]
    digits = detect_decimals(spans, coords)
    baseline = next((record for record in records if record.get("phase") == "baseline"),
                    records[0] if records else {})
    base_params = parameters.get(str(baseline.get("index", 1))) or {}
    names = list(view["variables"] or [])
    params_list = []
    for name in names:
        row = spans.get(name)
        if row is None:
            continue
        params_list.append({"name": name, "min": row["low"], "max": row["high"],
                            "val": float(base_params[name]) if base_params.get(name) is not None
                            else row["low"], "opt": True})
    for name, value in sorted(base_params.items()):
        if name in names:
            continue
        try:
            params_list.append({"name": name, "val": float(value), "opt": False})
        except (TypeError, ValueError):
            continue
    phases = [record.get("phase") for record in records]
    initial = sum(phase in ("baseline", "sensitivity", "reuse") for phase in phases)
    search = sum(phase == "search" for phase in phases)
    recorded_confirm = sum(phase == "confirmation" for phase in phases)
    confirm = min(recorded_confirm, 3)          # 引擎只收 0..3 次复核
    budget = int(view["budget"] or 0)
    ngen = budget - initial - confirm if budget - initial - confirm > 0 else max(search, 1)
    spread = sum(str(record.get("label")) in ("铺开", "开局建议") for record in records)
    joint_count = sum(str(record.get("label") or "").startswith("联合扰动") for record in records)
    axis_points = sum("axis" in record for record in records)
    mode = objective_mode(view, records) if sign is None else sign
    if mode not in tr.MODES:
        raise ValueError("主目标方向未知，无法重建定向搜索")
    options = {"seed": seed if seed is not None else 7, "perturbation": 0.10,
               "confirmationCount": confirm, "objective": view["objective"]}
    if hybrid is not None:
        options["hybridRandom"] = int(hybrid)
    elif spread == 0:
        options["hybridRandom"] = 1
    if joint is not None:
        options["jointPerturbation"] = bool(joint)
    elif joint_count == 0:
        options["jointPerturbation"] = False
    if tube is not None:
        options["cavities"] = int(tube)
    env = {"useStableTime": True, "stableTime": 20}
    if hints:
        for key in ("centeredSlot", "roleMode"):
            if hints.get(key) is not None:
                options[key] = hints[key]
        for key in ("useStableTime", "stableTime"):
            if hints.get(key) is not None:
                env[key] = hints[key]
    options.update(overrides or {})
    config = {"cstPath": view["project"], "paramsList": params_list, "targetsList": targets_for(view, mode),
              "algo": {"type": view["kind"], "nGen": int(ngen), "bo": options}, "env": env}
    revision = view.get("project_revision") or (hints or {}).get("projectRevision")
    if revision:
        config["projectRevision"] = revision
    repaired = []
    for target in config["targetsList"]:
        source = ((hints or {}).get("targets") or {}).get(target["name"]) or {}
        for key, value in source.items():
            if value is not None and target.get(key) != value:
                target[key] = value
                repaired.append(f"{target['name']}.{key}")
    if repaired:
        meta_repair = repaired
    else:
        meta_repair = []
    meta = {
        "recovered": {
            "spans": {name: {"low": round(row["low"], DECIMALS), "high": round(row["high"], DECIMALS),
                             "residual": row["residual"], "pairs": row["pairs"],
                             "distinct": row["distinct"], "placeholder": row.get("placeholder", False)}
                      for name, row in spans.items()},
            "decimals": digits, "baseline_index": baseline.get("index"),
            "fixed_parameters": len(params_list) - len(names), "objective_mode": mode,
            "direction_source": ("override" if sign is not None else
                                 "declared" if tr.declared_direction(view) else "inferred_from_extrema"),
            "limits": None,
        },
        "assumed": {
            "seed": seed if seed is not None else 7, "seed_archived": seed is not None,
            "result_paths": "占位串（只影响提取口径，不影响读数）",
            "extract_method": "频率用 freq_peak，其余 time_mean",
            "hybridRandom": spread or 1, "jointPerturbation": joint_count > 0, "cavities": tube,
            "confirmationCount": confirm, "hints_from_library": hints or {},
            "targets_repaired_from_library": meta_repair,
        },
        "counts": {"points": len(records), "initial": initial, "search": search,
                   "confirmation_recorded": recorded_confirm, "budget": budget, "ngen": int(ngen),
                   "spread": spread, "joint": joint_count, "axis_points": axis_points,
                   "parameters": len(params_list)},
    }
    return config, meta


def policy(traj: dict, module, summary=None, records=None, parameters=None, *, tube=None, seed=None,
           overrides=None, sign=None, hints=None):
    """装起某个版本的策略对象，并把能从存档推断的管子参数交给它（腔数按工程文件名认）。

    预算对齐：存档的预算是「那次运行的开局 + 搜索 + 复核」，而重建出来的开局点表长度由版本决定
    （老运行有轴向扰动点，现在的混合开局没有），所以选点次数按预算减掉这一版的开局与复核反推，
    让 max_calls 与预算对上。前后两次构造的差别记在 meta 的 budget_alignment 里。
    """
    if summary is None:
        summary, records, parameters = archive_records(traj)
    config, meta = reconstruct(traj, summary, records, parameters, tube=tube, seed=seed,
                               overrides=overrides, sign=sign, hints=hints)
    bo = module.ColdBO(config)
    if tube is not None and hasattr(bo, "set_tube_parameters"):
        bo.set_tube_parameters(cavities=int(tube))
    budget = int(traj["budget"] or 0)
    first_pass = {"opening": len(bo.initial), "search": bo.search_calls, "confirm": bo.confirm_calls,
                  "max_calls": bo.max_calls, "budget": budget}
    reason = None
    if budget > 0:
        want = max(budget - bo.confirm_calls - len(bo.initial), 1)
        if want != config["algo"]["nGen"]:
            config = json.loads(json.dumps(config, ensure_ascii=False))
            config["algo"]["nGen"] = want
            bo = module.ColdBO(config)
            if tube is not None and hasattr(bo, "set_tube_parameters"):
                bo.set_tube_parameters(cavities=int(tube))
        if bo.max_calls != budget:
            reason = (f"预算 {budget} 装不下这一版的开局 {len(bo.initial)} 点加复核 {bo.confirm_calls} 次，"
                      f"选点次数只能收到 1")
    meta["budget_alignment"] = {"before": first_pass,
                                "after": {"opening": len(bo.initial), "search": bo.search_calls,
                                          "confirm": bo.confirm_calls, "max_calls": bo.max_calls,
                                          "budget": budget},
                                "aligned": bo.max_calls == budget, "reason": reason}
    meta["recovered"]["limits"] = [{"metric": bound.metric, "low": bound.low, "high": bound.high,
                                    "parent": bound.parent} for bound in bo.limits]
    return bo, config, meta


_LIBRARY: dict = {}


def _connect(path: Path, *, read_only: bool = True):
    """同一个 SQLite 原生只读事务同时覆盖数据库与已提交的 WAL。"""
    return tr.open_readonly(path)


def library(db_path):
    """库的只读入口：只读连接 + Connection.backup 备到私有临时库，ORM 只绑副本。

    为什么不能直接绑原库：database.rebind_database 会跑建表与迁移（DDL），原库是用户的实物，
    回放只该读它。所以：
      * db_path 为空或文件不存在 → None（不创建文件）；
      * 用 mode=ro 的 URI 连接原库并开 query_only，再用 Connection.backup 拷一份一致的快照
        （WAL 里的内容一并带走，不手工拼文件、不丢 WAL）；源连接随即关闭；
      * 之后 task_names / db_hints / 历史重判都在这份副本上跑，需要迁移的 ORM 也只碰副本；
      * close_library() 关掉本程序开的引擎并删掉自己建的临时副本。
    同一个路径只备一份（进程内缓存）。返回 {"path", "session", "note"}。
    """
    key = str(db_path) if db_path else ""
    if not key:
        return None
    if key in _LIBRARY:
        return _LIBRARY[key]
    path = Path(key)
    if not path.is_file():
        _LIBRARY[key] = None
        return None
    source, note = _connect(path)
    holder = Path(tempfile.mkdtemp(prefix="bo_replay_library_"))
    copied = holder / path.name
    engine = None
    try:
        import database
        from sqlalchemy.orm import sessionmaker
        target = sqlite3.connect(copied)
        try:
            source.backup(target)
        finally:
            target.close()
        engine = database._create_sqlite_engine(f"sqlite:///{copied.as_posix()}")
        database._initialize_schema(engine)
        entry = {"path": str(copied), "session": sessionmaker(bind=engine, autoflush=False),
                 "engine": engine, "note": note, "holder": str(holder)}
    except Exception:
        if engine is not None:
            engine.dispose()
        shutil.rmtree(holder, ignore_errors=True)
        raise
    finally:
        source.close()
    _LIBRARY[key] = entry
    return entry


def close_library():
    """只关闭私有副本使用的引擎。"""
    for entry in _LIBRARY.values():
        if entry:
            entry["engine"].dispose()
            shutil.rmtree(entry["holder"], ignore_errors=True)
    _LIBRARY.clear()


def read_only(db_path):
    """只要一个只读连接（不建 ORM、不迁移、不备副本）。文件不在就是 None。"""
    if not db_path or not Path(db_path).is_file():
        return None
    connection, _note = _connect(Path(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def db_rows(db_path, table: str):
    """只读地取一张表（tasks / individuals）。库不在或读不动就是空表。"""
    connection = read_only(db_path)
    if connection is None:
        return []
    try:
        return [dict(row) for row in connection.execute(f"select * from {table}").fetchall()]
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def db_hints(db_path, project: str | None) -> dict:
    """库里同一份工程最近一次任务的口径（耦合缝是否保持中心、稳态窗口、物理角色取法、结果路径）。

    存档不记这些，但历史重判要与旧任务同判据，所以按库里的证据补上，并写明来自哪个任务。
    """
    if not project:
        return {}
    wanted = str(project).replace("\\", "/").lower()
    rows = db_rows(db_path, "tasks")
    rows.sort(key=lambda row: (str(row.get("created_at") or ""), str(row.get("id") or "")), reverse=True)
    for row in rows:
        config = row.get("config_json")
        config = json.loads(config) if isinstance(config, str) else (config or {})
        if not isinstance(config, dict):
            continue
        source = str(config.get("cstPath") or "").replace("\\", "/").lower()
        if source != wanted:
            continue
        bo = (config.get("algo") or {}).get("bo") or {}
        env = config.get("env") or {}
        targets = {}
        for target in config.get("targetsList") or []:
            if isinstance(target, dict) and target.get("name"):
                targets[target["name"]] = {key: value for key, value in target.items()
                                           if key in TARGET_FIELDS}
        return {"from": row.get("id"), "centeredSlot": bool(bo.get("centeredSlot")),
                "roleMode": bo.get("roleMode"), "projectRevision": config.get("projectRevision"),
                "useStableTime": env.get("useStableTime", True),
                "stableTime": env.get("stableTime", 20), "targets": targets}
    return {}


def seed_hint(name: str | None):
    """任务名里的种子（库里有 “seed21” 这样的写法）；认不出就是 None。"""
    found = re.search(r"seed\s*[_-]?\s*(\d+)", (name or "").lower())
    return int(found.group(1)) if found else None


def task_names(db_path) -> dict:
    """库里的任务名（只读，用来对回种子）。库不在或读不动就是空表。"""
    return {row["id"]: row.get("name") for row in db_rows(db_path, "tasks") if row.get("id")}


# --------------------------------------------------------------------------------------
# 逐点重评分、违反度与调频分类
# --------------------------------------------------------------------------------------

def rescore(traj: dict, bo, records: list[dict]) -> tuple[list[dict], dict]:
    """原轨迹重评分：同一条记录、当时的读数，按当前口径重新判定，与存档里的结论逐点比。

    不重算仿真、不改存档。三样各记一次一致率：状态、达标结论、主目标读数。
    """
    rows, changed = [], []
    counts = Counter()
    for position, record in enumerate(records, start=1):
        fresh = bo.assess(readings_of(record))
        recorded = record.get("objective")
        rescored = fresh["objective"]
        same_value = ((recorded is None) == (rescored is None)) and (
            recorded is None
            or abs(float(recorded) - float(rescored)) <= 1e-9 * max(1.0, abs(float(recorded))))
        rows.append({"task": traj["task"], "point": position, "index": record.get("index", position),
                     "phase": record.get("phase"), "label": record.get("label"),
                     "status_recorded": record.get("status"), "status_rescored": fresh["status"],
                     "feasible_recorded": bool(record.get("feasible")),
                     "feasible_rescored": bool(fresh["feasible"]),
                     "objective": recorded, "objective_rescored": rescored,
                     "constraints": {bound.metric: fresh["constraints"].get(bound.metric)
                                     for bound in bo.limits}})
        counts["points"] += 1
        counts["status_agree"] += int(record.get("status") == fresh["status"])
        counts["feasible_agree"] += int(bool(record.get("feasible")) == bool(fresh["feasible"]))
        counts["objective_agree"] += int(same_value)
        if record.get("status") != fresh["status"] or bool(record.get("feasible")) != bool(fresh["feasible"]):
            changed.append({"task": traj["task"], "point": position, "label": record.get("label"),
                            "recorded": record.get("status"), "rescored": fresh["status"]})
    return rows, {"counts": dict(counts), "changed": changed}


def violation_rows(bo, records: list[dict]) -> tuple[dict, list]:
    """逐点违反度：与 engine 的 _constraint_ranking 同一口径（相对超限量之和、超限项、single）。

    近可行按引擎判据：只差一项且相对超限量不超过一个约束尺度（_ConstraintGap.single）。
    返回 (按点号的字典, 排好序的原始条目)。ranked 是按违反度排的，所以点号要按记录对象认，不能按位置认。
    """
    engine = [{"x": record.get("x"), "constraints": record.get("constraints") or {},
               "metrics": record.get("metrics") or {}, "error": record.get("error"),
               "status": record.get("status"), "objective": record.get("objective"),
               "feasible": record.get("feasible"), "index": record.get("index"),
               "label": record.get("label"), "phase": record.get("phase")} for record in records]
    try:
        ranked = bo._constraint_ranking(engine)
    except (AttributeError, ValueError, IndexError, KeyError):
        return {}, []
    positions = {id(record): position for position, record in enumerate(engine, start=1)}
    rows = {}
    for item in ranked:
        rows[positions[id(item.record)]] = {
            "index": item.record.get("index"), "gap": round(item.distance, DECIMALS),
            "gap_blocked": [name for name, _ in item.blocked], "gap_linked": list(item.linked),
            "near_feasible": bool(item.single)}
    return rows, ranked


def band_of(bo):
    """频带约束的上下限；没有定频约束时是 (None, None)。"""
    if bo.frequency is None:
        return None, None
    bound = next((item for item in bo.limits if item.metric == bo.frequency), None)
    if bound is None:
        return None, None
    return (None if not np.isfinite(bound.low) else float(bound.low),
            None if not np.isfinite(bound.high) else float(bound.high))


def perturbation_rows(traj: dict, bo, records: list[dict], gaps: dict) -> tuple[list[dict], dict]:
    """只把明确记录出发点的拉进带动作当作调频，保留方向和同预算的真实读数。"""
    low, high = band_of(bo)
    rows, counts, earlier = [], Counter(), {}
    groups = defaultdict(list)
    names = list(traj.get("variables") or [])
    attempts = 0
    for position, record in enumerate(records, 1):
        band = record.get("band") or {}
        source = band.get("from")
        baseline = earlier.get(source)
        earlier[record.get("index", position)] = (position, record)
        if record.get("phase") != "search" or band.get("kind") != "pullIn":
            continue
        attempts += 1
        if not baseline:
            continue
        origin, start = baseline
        coords = record.get("x") or []
        base = start.get("x") or []
        if not coords or len(base) != len(coords) or len(base) != len(names):
            continue
        moves = [(names[i], float(x) - float(base[i])) for i, x in enumerate(coords)
                 if abs(float(x) - float(base[i])) > 1e-12]
        if not moves:
            continue
        variables = [name for name, _ in moves]
        directions = [1 if d > 0 else -1 for _, d in moves]
        kind = "single" if len(moves) == 1 else "joint"
        before = (start.get("metrics") or {}).get(bo.frequency)
        after = (record.get("metrics") or {}).get(bo.frequency)
        measured = (start.get("status") in tr.MEASURED and record.get("status") in tr.MEASURED
                    and all(v is not None and np.isfinite(v) for v in (before, after, low, high)))
        center = (low + high) / 2 if measured else None
        old, new = start.get("objective"), record.get("objective")
        counts[f"{kind}_points"] += 1
        counts[f"{kind}_measured"] += int(measured)
        row = {"task": traj["task"], "point": position, "kind": kind, "budget": traj.get("budget"),
               "baseline_point": source, "pair": "/".join(variables) if kind == "joint" else None,
               "axis": variables[0] if kind == "single" else None, "variables": variables,
               "directions": directions, "displacement": max(abs(d) for _, d in moves),
               "frequency": after, "baseline_frequency": before, "frequency_delta": after - before if measured else None,
               "before_offset": abs(before - center) if measured else None,
               "after_offset": abs(after - center) if measured else None,
               "in_band": bool(low <= after <= high) if measured else None,
               "baseline_in_band": bool(low <= before <= high) if measured else None,
               "band_low": low, "band_high": high,
               "objective": new, "objective_delta": new - old if None not in (old, new) else None,
               "measured": int(measured), "gap": gaps.get(position, {}).get("gap"),
               "gap_blocked": gaps.get(position, {}).get("gap_blocked"),
               "baseline_gap": gaps.get(origin, {}).get("gap"), "matched_pair": 0}
        rows.append(row)
        if measured:
            groups[(source, row["budget"])].append(row)

    pairs, matched = [], []
    for (origin, budget), items in groups.items():
        singles = [item for item in items if item["kind"] == "single"]
        joints = [item for item in items if item["kind"] == "joint"]
        for name in sorted({item["pair"] for item in joints}):
            directions = [tuple(item["directions"]) for item in joints if item["pair"] == name]
            pairs.append({"pair": name, "baseline_point": origin, "measured": len(directions),
                          "both_directions": int(any(tuple(-x for x in d) in directions for d in directions))})
        for joint in joints:
            signs = dict(zip(joint["variables"], joint["directions"]))
            for single in singles:
                if budget is None or signs.get(single["axis"]) != single["directions"][0]:
                    continue
                joint["matched_pair"] = single["matched_pair"] = 1
                matched.append({"task": traj["task"], "budget": budget, "baseline_point": origin,
                                "single": single["point"], "joint": joint["point"]})
    singles = {name for item in rows if item["kind"] == "single" for name in item["variables"]}
    joints = {name for item in rows if item["kind"] == "joint" for name in item["variables"]}
    return rows, {"points": len(rows), "attempts": attempts, "counts": dict(counts), "pairs": pairs,
                  "both_directions": sum(item["both_directions"] for item in pairs),
                  "matched": matched, "matched_comparisons": len(matched),
                  "single_variables": len(singles), "joint_variables": len(joints),
                  "shared_variables": sorted(singles & joints),
                  "entered_band": sum(row["in_band"] and not row["baseline_in_band"]
                                      for row in rows if row["measured"]),
                  "started_outside": sum(not row["baseline_in_band"] for row in rows if row["measured"])}


def replicate_rows(traj: dict, records: list[dict], points: list[dict]) -> dict:
    """重复修正效果：同一设计复测、复核复算，读数各变了多少（两种都报，不混成一个数）。"""
    by_key = defaultdict(list)
    for point in points:
        if point["measured"]:
            by_key[tr.design_key(point)].append(point)
    replicates = []
    for key, items in by_key.items():
        if len(items) < 2:
            continue
        readings = [(item["point"], item["_metrics"]) for item in items]
        names = sorted({name for _, metrics in readings for name in metrics})
        for name in names:
            values = [(position, float(metrics[name])) for position, metrics in readings
                      if name in metrics]
            if len(values) >= 2:
                first, second = values[0][1], values[1][1]
                replicates.append({"task": traj["task"], "metric": name,
                                   "points": [values[0][0], values[1][0]],
                                   "delta": round(second - first, DECIMALS),
                                   "relative": round(abs(second - first) / max(abs(first), 1e-12), DECIMALS)})
    confirmations = []
    for position, record in enumerate(records, start=1):
        source = record.get("candidate_index")
        if record.get("phase") != "confirmation" or source is None:
            continue
        original = next((item for item in records if item.get("index") == source), None)
        if original is None:
            continue
        here, there = record.get("metrics") or {}, original.get("metrics") or {}
        confirmations.append({"task": traj["task"], "point": position, "candidate_index": source,
                              "label": record.get("label"),
                              "deltas": {name: round(float(here[name]) - float(there[name]), DECIMALS)
                                         for name in here if isinstance(here.get(name), (int, float))
                                         and isinstance(there.get(name), (int, float))
                                         and not name.endswith("_curve")}})
    return {"replicates": replicates, "confirmations": confirmations,
            "counts": {"replicate_measurements": len(replicates),
                       "confirmation_repeats": len(confirmations)}}


# --------------------------------------------------------------------------------------
# 前缀选点：逐点重放与逐版本对照
# --------------------------------------------------------------------------------------

def open_loop(bo, records: list[dict], upto: int):
    """按记录喂观测到第 upto 条，返回状态。选点提议原样用记录里的那一份。"""
    state = bo.new_state()
    for record in records[:upto]:
        bo.observe(state, proposal_of(record), readings_of(record), float(record.get("seconds") or 0.0))
    return state


def origin_kind(record: dict) -> str:
    """这个点是引擎自己选的、大模型给的、开局给的，还是历史复验给的。"""
    label = str(record.get("label") or "")
    phase = record.get("phase")
    if phase == "reuse":
        return "history"
    if phase in ("baseline", "sensitivity"):
        return "opening"
    if phase != "search":
        return "confirmation"
    return "llm" if label.startswith(("名额·LLM", "换片区·LLM")) else "engine"


def judge_record(bo, state, recorded_x):
    """把记录下来的设计塞进候选池，看当时的 GP 怎么判它：名次、预测、可行概率。

    _search 的 judge 参数就是给这个用的（名额点裁判记录）。返回 None 表示这个版本不支持。
    """
    if recorded_x is None or not hasattr(bo, "_search"):
        return None
    mirror = {**state, "records": list(state["records"])}
    try:
        judge = []
        bo._search(mirror, extra_candidates=[list(recorded_x)], judge=judge, extra_labels=["记录点"])
        return judge[0] if judge else None
    except (RuntimeError, ValueError, IndexError, TypeError, AttributeError):
        return None


def _observe_proposal(bo, state, recorded_x, row):
    """跟随 propose 真实分支观察初始池及打分池，旁路和缺少观测接口的版本留空。"""
    probe = copy(bo)
    row.update(pool_scope="unobserved", locked=None, challenger_center=None,
               pool_size=None, recorded_in_pool=None, final_pool_size=None,
               recorded_in_final_pool=None)

    def membership(pool):
        if recorded_x is None or not hasattr(probe, "_point_key"):
            return None
        key = probe._point_key(np.asarray(recorded_x, dtype=float))
        return int(any(probe._point_key(x) == key for x in pool))

    initial = getattr(probe, "_candidate_pool", None)
    if initial is not None:
        def capture_initial(*args, **kwargs):
            result = initial(*args, **kwargs)
            pool, labels = result[:2]
            center = args[1] if len(args) > 1 else kwargs.get("center")
            covered = sum(label == "覆盖" for label in labels)
            row.update(pool_scope="initial", challenger_center=center is not None, locked=False,
                       pool_size=len(pool), coverage_count=covered, sensitivity_count=len(labels) - covered,
                       recorded_in_pool=membership(pool))
            return result
        probe._candidate_pool = capture_initial
    project = getattr(probe, "_lock_pool", None)
    if project is not None:
        def capture_lock(*args, **kwargs):
            row["locked"] = True
            return project(*args, **kwargs)
        probe._lock_pool = capture_lock
    score = getattr(probe, "_physics_adjustment", None)
    if score is not None:
        def capture_scored(pool, *args, **kwargs):
            row.update(final_pool_size=len(pool), recorded_in_final_pool=membership(pool))
            return score(pool, *args, **kwargs)
        probe._physics_adjustment = capture_scored
    result = probe.propose(deepcopy(state))
    if result and (result.get("band") or result.get("quota") or result.get("phase") != "search"):
        row.update(pool_scope="bypass", recorded_in_final_pool=None, final_pool_size=None)
    return result


def decision_row(traj: dict, info: dict, bo, records: list[dict], position: int, version: str):
    """第 position 条记录之前的前缀上，这个版本会选哪个点，与记录里的对照。"""
    record = records[position - 1]
    if record.get("phase") != "search":
        return None
    state = open_loop(bo, records, position - 1)
    row = {"project_id": info["project_id"], "tube": info["tube"], "task": traj["task"],
           "point": position, "version": version, "trained_on": len(state["records"]),
           "recorded_label": record.get("label"), "recorded_strategy": record.get("strategy"),
           "recorded_origin": origin_kind(record), "config_source": "full_archive_reconstruction"}
    try:
        point = _observe_proposal(bo, state, record.get("x"), row)
    except (RuntimeError, ValueError) as error:
        row["note"] = f"选点失败：{type(error).__name__}: {error}"
        return row
    if not point:
        row["note"] = "选点返回空"
        return row
    # 另行插入的候选只用于反事实排名，不是当时打分池的成员证据。
    if row["pool_scope"] == "initial":
        judged = judge_record(bo, deepcopy(state), record.get("x"))
        if judged is not None and not judged.get("duplicate"):
            row.update({"rank_scope": "counterfactual_insertion", "recorded_rank": judged.get("rank"),
                        "recorded_pool": judged.get("pool"), "recorded_predicted": judged.get("predicted_objective"),
                        "recorded_feasible_prob": judged.get("feasible_prob")})
    audit = point.get("selection_audit") or {}
    row.update({"engine_label": point.get("label"), "engine_phase": point.get("phase"),
                "engine_strategy": point.get("strategy"), "radius": point.get("radius"),
                "restart": point.get("restart"), "selected_source": audit.get("selected_source"),
                "changed_choice": audit.get("changed_choice")})
    if record.get("x") and point.get("x"):
        distance = float(np.max(np.abs(np.asarray(record["x"], dtype=float)
                                       - np.asarray(point["x"], dtype=float))))
        row["distance"] = round(distance, DECIMALS)
        row["hit_loose"] = int(distance <= 0.05)
        try:
            row["hit_grid"] = int(bo._point_key(np.asarray(record["x"], dtype=float))
                                  == bo._point_key(np.asarray(point["x"], dtype=float)))
        except (AttributeError, ValueError):
            row["hit_grid"] = None
    return row


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def leak_rows(traj: dict, info: dict, bo, records: list[dict], positions: set, version: str,
              *, fixed_config=None):
    """截断后缀并重新提议。全程反解只能检验给定配置的一致性，不能证明配置无泄漏。"""
    source = "external" if fixed_config is not None else "full_archive_reconstruction"
    config = deepcopy(fixed_config if fixed_config is not None else bo.config)
    digest = _fingerprint(config)

    def policy_for_check():
        return type(bo)(deepcopy(config)) if fixed_config is not None else deepcopy(bo)

    rows = []
    active = policy_for_check()
    state = active.new_state()
    for position, record in enumerate(records, 1):
        if record.get("phase") == "search" and position in positions:
            prefix = deepcopy(records[:position - 1])
            isolated = policy_for_check()
            truncated = open_loop(isolated, prefix, len(prefix))
            indices = [r.get("index", i) for i, r in enumerate(state["records"], 1)]
            same_inputs = (_fingerprint(active.config) == _fingerprint(isolated.config) == digest
                           and len(indices) == len(prefix)
                           and _fingerprint(state["records"]) == _fingerprint(truncated["records"]))
            try:
                continuing = active.propose(deepcopy(state)) or {}
                alone = isolated.propose(truncated) or {}
            except (RuntimeError, ValueError):
                continuing, alone = {}, {}
            left, right = continuing.get("x"), alone.get("x")
            distance = None
            if left is not None and right is not None and len(left) == len(right) and len(left):
                delta = np.abs(np.asarray(left, dtype=float) - np.asarray(right, dtype=float))
                if np.isfinite(delta).all():
                    distance = float(delta.max())
            same_label = continuing.get("label") is not None and continuing["label"] == alone.get("label")
            same_coords = distance is not None and distance <= 1e-12
            rows.append({"project_id": info["project_id"], "tube": info["tube"], "task": traj["task"],
                         "point": position, "version": version, "config_source": source,
                         "config_digest": digest, "prefix_indices": indices, "same_inputs": int(same_inputs),
                         "continuing_label": continuing.get("label"), "alone_label": alone.get("label"),
                         "continuing_x": left, "alone_x": right, "distance": distance,
                         "same_label": int(same_label), "same_coordinates": int(same_coords),
                         "strict": fixed_config is not None,
                         "identical": int(same_inputs and same_label and same_coords)})
        active.observe(state, proposal_of(record), readings_of(record), float(record.get("seconds") or 0.0))
        if position >= max(positions, default=0):
            break
    return rows, {"version": version, "checked": len(rows), "config_source": source,
                  "identical": sum(row["identical"] for row in rows),
                  "passed": bool(rows) and all(row["identical"] for row in rows)
                  if fixed_config is not None else None}


def spread_positions(records: list[dict], limit: int) -> list[int]:
    """搜索阶段点的点号，最多 limit 个、按等距取（确定性，不随机）。"""
    positions = [index for index, record in enumerate(records, start=1)
                 if record.get("phase") == "search"]
    if limit <= 0 or len(positions) <= limit:
        return positions
    if limit == 1:
        return [positions[len(positions) // 2]]
    step = (len(positions) - 1) / (limit - 1)
    return sorted({positions[round(index * step)] for index in range(limit)})


def decision_positions(records: list[dict], limit: int) -> list[int]:
    """选点重放的步：等距取样，再加上开头两步与首个可行点之后那一步。

    后三处是 P0 的进带、锁频与历史复用最容易改主意的地方（首个可行点一到，进带与锁频才上线），
    等距取样很容易整段错过，所以固定并进来。仍然确定性，不随机。
    """
    picked = set(spread_positions(records, limit))
    search = [index for index, record in enumerate(records, start=1)
              if record.get("phase") == "search"]
    picked.update(search[:2])
    first = next((index for index, record in enumerate(records, start=1) if record.get("feasible")), None)
    if first is not None:
        picked.add(first + 1)
    return sorted(index for index in picked if index <= len(records))


def initial_overlap(traj: dict, bo, records: list[dict]) -> dict:
    """开局点表的重合度：存档里的开局点有几个在重建出来的点表里。

    种子没归档，铺开点是拉丁超立方抽样，种子不同就对不上；基准点的位置是确定的。
    """
    recorded = [record.get("x") for record in records if record.get("phase") in ("baseline", "sensitivity")]
    engine = [point["x"] for point in bo.initial]
    hits = sum(any(max(abs(float(a) - float(b)) for a, b in zip(row, other)) < 1e-9 for other in engine)
               for row in recorded if row)
    return {"recorded": len(recorded), "engine": len(engine), "matched": hits,
            "share": round(hits / len(recorded), 6) if recorded else None}


# --------------------------------------------------------------------------------------
# 配对对照、开关对照、单位不变性
# --------------------------------------------------------------------------------------

def trajectory_summary(traj: dict, points: list[dict]) -> dict:
    """一条轨迹的预算与首可行口径（计数沿用 trajectory.accounting）。"""
    counts = tr.accounting(points)
    choose = tr.MODES.get(tr.declared_direction(traj))
    first = counts["first_feasible"]
    return {"task": traj["task"], "budget": traj["budget"], "points": len(points),
            "attempts": counts["attempts"], "measured": counts["measured"], "scored": counts["scored"],
            "feasible": counts["feasible"], "duplicates": counts["duplicates"],
            "solve_error": counts["solve_error"], "interrupted": counts["interrupted"],
            "unavailable": counts["unavailable"], "seconds_total": counts["seconds_total"],
            "attempts_to_first_feasible": first,
            "effective_to_first_feasible": (sum(point["measured"] for point in points[:first])
                                            if first is not None else None),
            "completion_status": traj["status"], "censored": first is None,
            "censor_kind": (None if first is not None else
                            "no_feasible" if traj["status"] == "completed" else "stopped"),
            "best_objective": choose((p["objective"] for p in points if p["feasible"]
                                      and p.get("phase") != "confirmation" and p["objective"] is not None),
                                     default=None) if choose else None}


def pair_rows(summaries: list[dict], infos: dict) -> list[dict]:
    """同一分层、同一预算与点数的轨迹两两配对；对不上的写明原因，不硬配。"""
    by_stratum = defaultdict(list)
    for row in summaries:
        info = infos[row["task"]]
        by_stratum[(info["project_id"], info["tube"], stratum_key(info))].append(row)
    out = []
    for key in sorted(by_stratum):
        project_id, tube, stratum = key
        candidates = sorted(by_stratum[key], key=lambda item: (item["budget"] or 0, item["task"]))
        for index, left in enumerate(candidates):
            for right in candidates[index + 1:]:
                same = ((left["budget"] or 0) == (right["budget"] or 0)
                        and left["points"] == right["points"] and left["attempts"] == right["attempts"])
                out.append({
                    "project_id": project_id, "tube": tube, "stratum": stratum,
                    "left": left["task"], "right": right["task"],
                    "budget_left": left["budget"], "budget_right": right["budget"],
                    "left_attempts": left["attempts"], "right_attempts": right["attempts"],
                    "left_measured": left["measured"], "right_measured": right["measured"],
                    "left_feasible": left["feasible"], "right_feasible": right["feasible"],
                    "left_first_feasible": left["attempts_to_first_feasible"],
                    "right_first_feasible": right["attempts_to_first_feasible"],
                    "left_effective": left["effective_to_first_feasible"],
                    "right_effective": right["effective_to_first_feasible"],
                    "left_best": left["best_objective"], "right_best": right["best_objective"],
                    "matched": int(same),
                    "note": None if same else "预算或点数不同",
                })
    return out


def apply_switch(config: dict, switch: str, value) -> dict:
    """开关写进配置副本（band.pullIn 这样的点号按键写）。"""
    clone = json.loads(json.dumps(config, ensure_ascii=False))
    options = clone["algo"]["bo"]
    head, _, tail = switch.partition(".")
    if not tail:
        options[head] = value
        return clone
    section = options.get(head)
    if not isinstance(section, dict):
        section = {}
        options[head] = section
    section[tail] = value
    return clone


def _values_for(switch: str) -> list:
    """这个开关取哪几个值：布尔开关翻两次；小数精度取 2 与关掉。"""
    if switch == "parameterDecimals":
        return [2, None]
    if switch == "lock.soft":
        return [True, None]
    if switch == "physics.workingRatio":
        return [False, None]
    return [False, True]


def switch_observables(bo) -> dict:
    """不看未来就能读出来的东西：开局点表、空闲模块、限值条数、救活与工作比是否就绪。"""
    initial = bo.initial
    labels = [str(point.get("label") or "") for point in initial]
    return {"initial_points": len(initial),
            "initial_joint": sum(label.startswith("联合扰动") for label in labels),
            "initial_spread": sum(label in ("铺开", "开局建议") for label in labels),
            "limit_count": len(bo.limits),
            "rescue_ready": bool(bo.band["rescue"]) and bool(bo._rescue_ready()),
            "idle_modules": "; ".join(bo.idle_modules()),
            "quota": json.dumps(bo.quota, ensure_ascii=False) if bo.quota else None}


def switch_baseline(bo, records: list[dict], positions: list[int]) -> dict:
    """构造期基准，与真实选点对照分开。"""
    return {"observables": switch_observables(bo)}


def _trace_trigger(bo, switch, fired):
    """仅记录启用分支真实到达的执行点。没有观察接口时保留未知。"""
    hook = {"band.enabled": "_band_target", "band.pullIn": "_pull_in", "band.rescue": "_rescue",
            "lock.enabled": "_lock_pool", "lock.soft": "_lock_pool",
            "trust.challengers": "_challenger", "trust.shrink": "_count",
            "physics.workingRatio": "working_ratio_at", "parameterDecimals": "_snap"}.get(switch)
    original = getattr(bo, hook, None) if hook else None
    if original is None:
        return

    def trace(*args, **kwargs):
        before = args[0].get("radius") if hook == "_count" else None
        result = original(*args, **kwargs)
        if hook == "_band_target":
            active = bool(result[1])
        elif hook == "_challenger":
            active = result is not None
        elif hook == "_count":
            active = args[0].get("radius") != before
        elif hook == "_lock_pool":
            active = bool(result[2]) and (switch != "lock.soft" or bo.lock_soft is not None)
        elif hook == "_snap":
            active = bo.grid_steps is not None
        elif hook == "working_ratio_at":
            active = result is not None
        else:
            active = True
        if active:
            fired.add(hook)
        return result

    setattr(bo, hook, trace)


def switch_rows(traj: dict, info: dict, module, config: dict, records: list[dict], positions: list[int],
                base: dict, tube, *, history_factory=None) -> list[dict]:
    """每个开关在相同前缀和相同种子下成对比较。复用仅接受调用方指定的前置历史快照。"""
    out = []
    for switch, _label in SWITCHES:
        pair = []
        for value in _values_for(switch):
            candidate = apply_switch(config, switch, value)
            row = {"project_id": info["project_id"], "tube": info["tube"], "task": traj["task"],
                   "switch": switch, "value": json.dumps(value), "constructed": 0, "triggered": None,
                   "positions": list(positions),
                   "evaluable": 0, "decision_changed": None, "changed": None}
            out.append(row)
            fired, choices = set(), []
            pair.append((row, choices))
            try:
                bo = module.ColdBO(candidate)
                if tube is not None and hasattr(bo, "set_tube_parameters"):
                    bo.set_tube_parameters(cavities=int(tube))
                row.update(constructed=1, seed=bo.seed)
                observables = switch_observables(bo)
                row.update(observables)
                differences = [key for key in observables if observables[key] != base["observables"].get(key)]
                row["changed_fields"] = ";".join(sorted(differences)) or None
                row["changed"] = int(bool(differences))
                if switch == "reuse.enabled":
                    if history_factory is None:
                        row["note"] = "没有指定早于目标任务的只读历史，未检验复用"
                        continue
                    from engine import task_reuse
                    history = task_reuse.plan(bo, exclude=traj["task"], factory=history_factory, verify=0)
                    bo.adopt_reuse(history)
                    row["reuse_candidates"] = len(bo.reuse_rows)
                    if bo.reuse_rows:
                        fired.add("plan+adopt_reuse")
                if switch == "jointPerturbation" and observables["initial_joint"]:
                    fired.add("initial_joint")
                _trace_trigger(bo, switch, fired)
                for position in positions:
                    proposal = bo.propose(open_loop(bo, records, position - 1))
                    if not proposal or proposal.get("x") is None or proposal.get("phase") != "search":
                        row["note"] = "该位置没有可比较的搜索提议"
                        break
                    choices.append((proposal.get("label"), tuple(proposal["x"])))
                row["decision_labels"] = ";".join(str(p[0]) for p in choices) or None
                row["decision_coordinates"] = [list(p[1]) for p in choices] or None
                row["triggered"] = int(bool(fired))
                row["trigger_reason"] = ";".join(sorted(fired)) or None
            except (RuntimeError, ValueError, TypeError, KeyError, AttributeError) as error:
                row["note"] = f"未完成对照，{type(error).__name__}"
        if (positions and any(row["triggered"] for row, _ in pair)
                and pair[0][0].get("seed") == pair[1][0].get("seed")
                and all(len(actions) == len(positions) for _, actions in pair)):
            for row, _ in pair:
                row["evaluable"] = 1
                row["decision_changed"] = int(pair[0][1] != pair[1][1])
        else:
            for row, _ in pair:
                row.setdefault("note", "缺少搜索位置或没有触发，未检验选点影响")
    return out


def rescaled_unit(config: dict, metric: str, unit: str, factor: float):
    """把主目标（连同它的派生约束）换成等价单位：指标名换写、限值同乘系数。

    返回 (新配置, 读数换算函数)。波动比与杂模比无单位，不跟着乘。
    """
    clone = json.loads(json.dumps(config, ensure_ascii=False))
    base = parent_metric(metric)
    renamed = re.sub(r"\([^()]+\)\s*$", "", base).strip() + f" ({unit})"

    def move(name: str) -> str:
        if name == base:
            return renamed
        return renamed + name[len(base):] if name.startswith(base) else name

    for target in clone["targetsList"]:
        if target["name"] == base or target["name"].startswith(base):
            target["name"] = move(target["name"])
            target["sourceUnit"] = unit
            target["outputUnit"] = unit
            bounds = target.get("constraints") or {}
            for key in ("min", "max"):
                if bounds.get(key) is not None:
                    bounds[key] = bounds[key] * factor
    if clone["algo"]["bo"].get("objective") == base:
        clone["algo"]["bo"]["objective"] = renamed
    return clone, move


def unit_invariance(traj: dict, module, config: dict, records: list[dict], points: list[dict]) -> dict:
    """等价量纲换算不变性：目标读数与限值同乘一个系数，判定必须不变、预测按同一系数缩放。

    两件事分开验：(1) 换单位后逐条 assess 的状态与达标结论一样；(2) 同一批坐标与读数下
    gp() 的预测只差那个系数。指标名没写单位、或有读数的点太少时不做，写明原因。
    """
    objective = traj["objective"]
    declared = tr.metric_unit(objective)
    family = tr.metric_family(objective)
    family = tr.metric_family(objective)
    if family not in tr.CANONICAL or declared is None:
        return {"checked": 0, "passed": None, "note": f"{objective} 没写单位，换算表认不出"}
    other = next((unit for unit in UNIT_CHOICES.get(family, ())
                  if unit != declared and unit in tr.UNIT_FACTORS), None)
    if other is None:
        return {"checked": 0, "passed": None, "note": f"{family} 没有第二个单位可换"}
    factor = tr.UNIT_FACTORS[declared] / tr.UNIT_FACTORS[other]
    variant, move = rescaled_unit(config, objective, other, factor)
    try:
        scaled = module.ColdBO(variant)
    except (ValueError, KeyError, TypeError) as error:
        return {"checked": 0, "passed": None, "note": f"换单位后构造失败：{type(error).__name__}: {error}"}
    disagree = []
    family = tr.metric_family(objective)
    for position, record in enumerate(records, start=1):
        raw = readings_of(record)
        before = module.ColdBO(config).assess(raw)
        raw_scaled = {move(name): (value * factor if _scales(name, family) else value)
                      for name, value in raw.items()}
        if raw.get("error"):
            raw_scaled["error"] = raw["error"]
        after = scaled.assess(raw_scaled)
        if before["status"] != after["status"] or bool(before["feasible"]) != bool(after["feasible"]):
            disagree.append({"point": position, "before": before["status"], "after": after["status"]})
        if (before["objective"] is None) != (after["objective"] is None):
            disagree.append({"point": position, "objective_missing": True})
    coords, values = [], []
    for point in points:
        if point["scored"] and point["objective"] is not None and point["coord"]:
            coords.append([float(value) for value in point["coord"]])
            values.append(float(point["objective"]))
    prediction = {}
    if len(coords) >= 3:
        x, y = np.asarray(coords), np.asarray(values)
        probe = np.asarray([coords[len(coords) // 2]])
        first = float(module.gp(x, y).predict(probe)[0])
        second = float(module.gp(x, y * factor).predict(probe)[0])
        prediction = {"points": len(coords), "before": round(first, DECIMALS),
                      "after_over_factor": round(second / factor, DECIMALS),
                      "relative_difference": round(abs(second - first * factor)
                                                   / max(abs(first * factor), 1e-12), 12)}
    return {"metric": objective, "renamed": move(objective), "factor": factor,
            "verdicts_checked": len(records), "verdicts_disagree": len(disagree),
            "disagreements": disagree[:10], "prediction": prediction,
            "passed": bool(not disagree and (not prediction or prediction["relative_difference"] < 1e-9))}


def _scales(name: str, family: str) -> bool:
    """这条读数跟着单位走吗：只换与主目标同量纲的读数，波动比、杂模比与是否极值点无单位。"""
    return tr.metric_family(name) == family and not name.endswith(DIMENSIONLESS)


def reuse_plan(traj: dict, bo, db_path=None, exclude=None, verify: int = 0) -> dict:
    """同一工程的历史重判入口（engine/task_reuse.plan），只读：不写库、不仿真、不动旧任务。

    存档里的工程路径就是历史任务的源工程路径，所以这里问的是「按当前口径重判，同一工程还有哪些
    历史观测可用、哪些被排除、排除理由是什么」。结论压缩后留在结果里（逐点读数不带）。
    库只读备份见 library()。不允许回落到用户默认数据库。
    """
    from engine import task_reuse
    entry = library(db_path)
    factory = (entry or {}).get("session")
    if factory is None:
        return {"task": traj["task"], "note": "无可用历史副本，未调用复用入口"}
    report = task_reuse.plan(bo, verify=verify, exclude=exclude, factory=factory)
    causes = Counter(item.get("cause") for item in report.get("excluded") or [])
    reasons = {}
    for item in report.get("excluded") or []:
        reasons.setdefault(item.get("cause"), item.get("reason"))
    compact = task_reuse.archive(report) or {}
    return {"task": traj["task"], "reason": report.get("reason"),
            "history_tasks": [{"task": item["task"], "status": item.get("status"),
                               "points": item.get("points"), "reused": item.get("reused"),
                               "excluded": item.get("excluded"), "reason": item.get("reason")}
                              for item in report.get("tasks") or []],
            "candidates": len(report.get("candidates") or []),
            "feasible_candidates": sum(bool(item.get("feasible")) for item in report.get("candidates") or []),
            "excluded": dict(causes), "reason_samples": reasons,
            "duplicates": report.get("duplicates"),
            "budget": report.get("budget"), "message": task_reuse.message(report),
            "compact": {key: value for key, value in compact.items() if key != "tasks"}}


# --------------------------------------------------------------------------------------
# 汇总与输出
# --------------------------------------------------------------------------------------

def build(trajectories: list[dict], *, ids: dict, decision_tasks: list[str], decision_steps: int,
          labels: list[str], db_path=None, leak: bool = False, tube_override=None,
          switches: bool = True, decimals: int = 6, scope: str = "project",
          reuse: bool = False, verify: int = 0, switch_steps: int = 1, fixed_configs=None,
          history_prefix_db=None, seed_override=None) -> dict:
    """跑完整份搜索回放，返回可序列化的结果（写结果文件与写报告都用它）。

    去重与前缀派生列沿用 replay.prepare（共享接口，不改它）：scope 决定 duplicate_of 在任务内还是
    同工程内判重。默认 project 在同一工程的不同任务间识别重复设计。
    reuse 给样本任务跑一遍历史重判入口（engine/task_reuse.plan），要配 --db。
    """
    preparation = replay.prepare(trajectories, decimals, scope)
    names = task_names(db_path)
    point_rows, decision_rows, perturb_rows, switch_rows_out, leak_out = [], [], [], [], []
    reuse_reports = {}
    summaries, infos, reconstructions, inputs = [], {}, {}, []
    decisions_by_version = defaultdict(list)
    rescore_totals, rescore_changed = Counter(), []
    module = versions.bo_module("worktree")
    for traj in trajectories:
        info = profile(traj, ids[traj["project"] or "unknown"])
        info["tube"] = tube_label(info)
        infos[traj["task"]] = info
        summary, records, parameters = archive_records(traj)
        direction = objective_mode({**traj, **summary, "best_feasible": summary.get("best_feasible")}, records)
        if direction is None:
            reconstructions[traj["task"]] = {"skipped_reason": "主目标方向未知，未进行定向重建",
                                               "digest": traj["digest"], "points": len(records)}
            continue
        supplied = seed_hint(names.get(traj["task"]))
        seed = supplied if seed_override is None else seed_override
        tube = tube_override if tube_override is not None else info["cavities"]
        hints = db_hints(db_path, traj["project"])
        bo, config, meta = policy(traj, module, summary, records, parameters, tube=tube, seed=seed,
                                  hints=hints)
        meta["assumed"].update(seed_archived=False, seed_source=(
            "override" if seed_override is not None else "database_hint" if supplied is not None else "assumed"))
        scored, agreement = rescore(traj, bo, records)
        gaps, _ranked = violation_rows(bo, records)
        gap_by_point = gaps
        perturbation, matchable = perturbation_rows(traj, bo, records, gap_by_point)
        low, high = band_of(bo)
        base_x = (records[0].get("x") or []) if records else []
        for position, (point, record) in enumerate(zip(traj["points"], records), start=1):
            gap = gap_by_point.get(position, {})
            moved = ([traj["variables"][index] for index, (here, there)
                      in enumerate(zip(record.get("x") or [], base_x))
                      if index < len(traj["variables"] or []) and abs(float(here) - float(there)) > 1e-12]
                     if record.get("x") else [])
            reading = (record.get("metrics") or {}).get(bo.frequency)
            perturbed = next((item for item in perturbation if item["point"] == position), None)
            audit = record.get("selection_audit") or {}
            point_rows.append({
                "project_id": info["project_id"], "tube": info["tube"], "task": traj["task"],
                "point": position, "index": record.get("index", position), "phase": record.get("phase"),
                "label": record.get("label"), "strategy": record.get("strategy"),
                "origin_kind": origin_kind(record),
                "status_recorded": record.get("status"),
                "status_rescored": scored[position - 1]["status_rescored"],
                "feasible_recorded": scored[position - 1]["feasible_recorded"],
                "feasible_rescored": scored[position - 1]["feasible_rescored"],
                "objective": record.get("objective"),
                "objective_rescored": scored[position - 1]["objective_rescored"],
                "objective_unit": point["objective_unit"], "objective_canonical": point["objective_canonical"],
                "objective_canonical_unit": point["objective_canonical_unit"],
                "seconds": record.get("seconds"), "measured": int(point["measured"]),
                "scored": int(point["scored"]), "duplicate_of": point["duplicate_of"],
                "is_first_feasible": point["is_first_feasible"], "attempts_before": position - 1,
                "effective_before": sum(item["measured"] for item in traj["points"][:position - 1]),
                "gap": gap.get("gap"), "gap_blocked": gap.get("gap_blocked"),
                "near_feasible": gap.get("near_feasible"),
                "in_band": None if (low is None or reading is None) else bool(low <= reading <= high),
                "band_low": low, "band_high": high,
                "perturbation": (perturbed or {}).get("kind"),
                "changed_variables": ";".join(moved) if moved else None,
                "displacement": (perturbed or {}).get("displacement"), "axis": record.get("axis"),
                "recorded_radius": record.get("radius"), "recorded_restart": record.get("restart"),
                "recorded_choice_source": audit.get("selected_source"),
                "recorded_changed_choice": audit.get("changed_choice"),
                "coverage_count": audit.get("coverage_count"),
                "sensitivity_count": audit.get("sensitivity_count"),
            })
        for row in perturbation:
            perturb_rows.append({**{key: info[key] for key in ("project_id", "tube")}, **row})
        summaries.append(trajectory_summary({**traj, "objective_mode": direction}, traj["points"]))
        rescore_totals.update(agreement["counts"])
        rescore_changed.extend(agreement["changed"])
        reconstructions[traj["task"]] = {
            "seed_from_task_name": supplied, "seed_override": seed_override, "reconstruction": meta,
            "initial_overlap": initial_overlap(traj, bo, records),
            "unit_invariance": unit_invariance(traj, module, config, records, traj["points"]),
            "replicates": replicate_rows(traj, records, traj["points"]),
            "perturbation": matchable,
        }
        inputs.append({"task": traj["task"], "project_id": info["project_id"], "cst": info["cst"],
                       "tube": info["tube"], "kind": traj["kind"], "status": traj["status"],
                       "budget": traj["budget"], "points": len(records), "seed": seed,
                       "version_hint": traj["version"], "project_revision": traj["project_revision"],
                       "digest": traj["digest"]})
        if traj["task"] in decision_tasks:
            if reuse and db_path:
                try:
                    reuse_reports[traj["task"]] = reuse_plan(traj, bo, db_path, exclude=traj["task"],
                                                             verify=verify)
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    reuse_reports[traj["task"]] = {"task": traj["task"],
                                                   "note": f"历史重判失败：{type(error).__name__}: {error}"}
            positions = decision_positions(records, decision_steps)
            for version in labels:
                try:
                    versioned = versions.bo_module(version)
                    bo_version, _config, _meta = policy(traj, versioned, summary, records, parameters,
                                                        tube=tube, seed=seed, hints=hints)
                except (ValueError, KeyError, TypeError) as error:
                    decision_rows.append({"project_id": info["project_id"], "tube": info["tube"],
                                          "task": traj["task"], "version": version,
                                          "note": f"构造失败：{type(error).__name__}: {error}"})
                    continue
                for position in positions:
                    row = decision_row(traj, info, bo_version, records, position, version)
                    if row is not None:
                        decision_rows.append(row)
                        decisions_by_version[version].append(row)
                if version == labels[-1] and leak:
                    rows_out, verdict = leak_rows(traj, info, bo_version, records,
                                                  set(spread_positions(records, max(2, decision_steps // 2))),
                                                  version, fixed_config=(fixed_configs or {}).get(traj["task"]))
                    leak_out.extend(rows_out)
                    reconstructions[traj["task"]]["leak"] = verdict
            if switches:
                positions = spread_positions(records, min(switch_steps, decision_steps))
                default = switch_baseline(bo, records, positions)
                prefix = library(history_prefix_db) if history_prefix_db else None
                switch_rows_out.extend(switch_rows(traj, info, module, config, records, positions,
                                                   default, tube, history_factory=(prefix or {}).get("session")))
    return {
        "generated_by": "tools/bo_replay/search_report.py",
        "versions": versions.describe(),
        "labels": labels, "decision_tasks": decision_tasks, "decision_steps": decision_steps,
        "preparation": preparation,
        "switches": [list(item) for item in SWITCHES],
        "inputs": inputs, "profiles": infos, "summaries": summaries,
        "points": point_rows, "decisions": decision_rows, "perturbations": perturb_rows,
        "pairs": pair_rows(summaries, infos), "switch_table": switch_rows_out, "leak": leak_out,
        "reconstruction": reconstructions,
        "reuse": reuse_reports,
        "rescore": {"counts": dict(rescore_totals), "changed": rescore_changed},
        "version_comparison": version_comparison(decisions_by_version, labels),
    }


def version_comparison(rows: dict, labels: list[str]) -> dict:
    """逐版本的选点对照：同一（任务, 点）上两个版本各选了什么，命中与差异各多少。"""
    out = {}
    for first, second in zip(labels, labels[1:]):
        left = {(row["task"], row["point"]): row for row in rows.get(first, [])}
        right = {(row["task"], row["point"]): row for row in rows.get(second, [])}
        shared = sorted(set(left) & set(right))
        same = sum(left[key].get("engine_label") == right[key].get("engine_label") for key in shared)
        hits = sum(int(row.get("hit_grid") or 0) for row in rows.get(second, []))
        out[f"{first}->{second}"] = {
            "points": len(shared), "same_label": same,
            "same_label_share": round(same / len(shared), 6) if shared else None,
            "record_hit_grid": hits,
            "record_hit_share": round(hits / len(rows.get(second, [])), 6) if rows.get(second) else None,
            "differences": [{"task": key[0], "point": key[1], "left": left[key].get("engine_label"),
                             "right": right[key].get("engine_label")}
                            for key in shared
                            if left[key].get("engine_label") != right[key].get("engine_label")][:40],
        }
    return out


def totals(payload: dict) -> dict:
    points = payload["points"]
    decisions = [row for row in payload["decisions"] if row.get("engine_label")]
    attributable = [row for row in decisions if row.get("recorded_origin") == "engine"]
    return {
        "trajectories": len(payload["inputs"]),
        "points": len(points),
        "measured": sum(int(row["measured"]) for row in points),
        "scored": sum(int(row["scored"]) for row in points),
        "feasible": sum(int(bool(row["feasible_recorded"])) for row in points),
        "budget_total": sum(int(row["budget"] or 0) for row in payload["inputs"]),
        "censored": sum(int(bool(row["censored"])) for row in payload["summaries"]),
        "no_feasible": sum(int(row["attempts_to_first_feasible"] is None) for row in payload["summaries"]),
        "rescore": payload["rescore"]["counts"],
        "decisions": {"rows": len(payload["decisions"]), "usable": len(decisions),
                      "attributable": len(attributable),
                      "record_hit_grid": sum(int(row.get("hit_grid") or 0) for row in decisions),
                      "record_hit_loose": sum(int(row.get("hit_loose") or 0) for row in decisions),
                      "recorded_in_pool": sum(int(row.get("recorded_in_pool") or 0) for row in decisions),
                      "final_pool_rows": sum(row.get("final_pool_size") is not None for row in decisions),
                      "recorded_in_final_pool": sum(int(row.get("recorded_in_final_pool") or 0)
                                                   for row in decisions if row.get("final_pool_size") is not None)
                      if any(row.get("final_pool_size") is not None for row in decisions) else None,
                      "pool_rows": sum(row.get("pool_size") is not None for row in decisions)},
        "perturbations": dict(Counter(row["kind"] for row in payload["perturbations"])),
        "repair_comparisons": sum((item.get("perturbation") or {}).get("matched_comparisons", 0)
                                  for item in payload["reconstruction"].values()),
        "pairs": {"rows": len(payload["pairs"]), "matched": sum(int(row["matched"]) for row in payload["pairs"])},
        "switch_table": {"rows": len(payload["switch_table"]),
                         "changed": sum(int(row.get("changed") or 0) for row in payload["switch_table"]),
                         "labels_present": sum(bool(row.get("decision_labels")) for row in payload["switch_table"]),
                         "constructed": sum(row.get("constructed") == 1 for row in payload["switch_table"]),
                         "triggered": sum(row.get("triggered") == 1 for row in payload["switch_table"])
                         if any(row.get("triggered") is not None for row in payload["switch_table"]) else None,
                         "evaluable_pairs": sum(row.get("evaluable") == 1 for row in payload["switch_table"]) // 2,
                         "decision_changed_pairs": sum(row.get("decision_changed") == 1
                                                       for row in payload["switch_table"]) // 2
                         if any(row.get("evaluable") for row in payload["switch_table"]) else None},
        "leak": {"rows": len(payload["leak"]),
                 "label_matches": sum(row.get("same_label") == 1 for row in payload["leak"]),
                 "strict_checked": sum(bool(row.get("strict")) for row in payload["leak"]),
                 "identical": sum(row.get("identical") == 1 for row in payload["leak"])
                 if any(row.get("identical") is not None for row in payload["leak"]) else None},
        "unknown_directions": sum("skipped_reason" in r for r in payload["reconstruction"].values()),
        "unit_invariance": {"passed": sum(int(bool(item.get("unit_invariance", {}).get("passed")))
                                         for item in payload["reconstruction"].values()),
                            "total": sum("unit_invariance" in r for r in payload["reconstruction"].values())},
    }


def write_results(out: Path, payload: dict) -> list[Path]:
    out = Path(out)
    written = [tr.write_csv(out / "search_points.csv", payload["points"], SEARCH_POINT_COLUMNS),
               tr.write_csv(out / "search_decisions.csv", payload["decisions"], DECISION_COLUMNS),
               tr.write_csv(out / "search_perturbations.csv", payload["perturbations"], PERTURB_COLUMNS),
               tr.write_csv(out / "search_pairs.csv", payload["pairs"], PAIR_COLUMNS),
               tr.write_csv(out / "search_switches.csv", payload["switch_table"], SWITCH_COLUMNS)]
    if payload["leak"]:
        written.append(tr.write_csv(out / "search_leak.csv", payload["leak"], LEAK_COLUMNS))
    versions.write_reference(out / "search_summary.json", {**payload, "totals": totals(payload)})
    return written


# --------------------------------------------------------------------------------------
# 命令行
# --------------------------------------------------------------------------------------

def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", action="store_true",
                        help="跑 tools/bo_replay/fixtures/mini_bo_runs 里的小样例")
    source.add_argument("--archive-root", help="bo_runs 目录（存档的父目录）")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "docs" / "bo_replay"
                                             / "out_search"), help="输出目录")
    parser.add_argument("--task", action="append", help="只跑这些任务（可重复）")
    parser.add_argument("--decision-tasks", type=int, default=6,
                        help="选点重放取几个任务（按分层轮转取样，0 表示全部）")
    parser.add_argument("--decision-steps", type=int, default=6, help="每个任务重放几个搜索步")
    parser.add_argument("--compare", default=",".join(versions.ORDER), help="逗号分隔的版本标签")
    parser.add_argument("--db", help="库路径（读任务名对回种子）")
    parser.add_argument("--cavities", type=int, help="腔数覆盖值（默认按工程文件名认）")
    parser.add_argument("--seed", type=int, help="重建配置用的种子（存档里没有种子）")
    parser.add_argument("--leak-check", action="store_true", help="比较连续和独立截断的前缀提议")
    parser.add_argument("--fixed-configs", help="按任务号索引的外生配置 JSON，仅用于严格前缀检查")
    parser.add_argument("--history-prefix-db", help="只含所有待测任务开始前数据的冻结库，专用于复用开关对照")
    parser.add_argument("--no-switches", action="store_true", help="跳过开关对照（最贵的一段）")
    parser.add_argument("--reuse", action="store_true", help="给样本任务跑历史重判入口（要配 --db）")
    parser.add_argument("--verify", type=int, default=0, help="历史重判安排几个复验点")
    parser.add_argument("--switch-steps", type=int, default=1,
                        help="开关对照在几步上取选点标签（每步都要拟合 GP，最贵的一段）")
    parser.add_argument("--dedupe-scope", default="project", choices=("task", "project", "all"),
                        help="重复设计按什么范围判重（默认同工程内，跨工程的重复也是样本）")
    parser.add_argument("--decimals", type=int, default=6, help="判重时变量取值的四舍五入位数")
    args = parser.parse_args(argv)

    root = (Path(__file__).resolve().parent / "fixtures" / "mini_bo_runs" if args.fixture
            else Path(args.archive_root))
    trajectories = tr.load_archive_root(root)
    if args.task:
        wanted = set(args.task)
        trajectories = [traj for traj in trajectories if traj["task"] in wanted]
    if not trajectories:
        print("没有读到任何存档", file=sys.stderr)
        return 2

    ids = project_ids(trajectories)
    labels = [item.strip() for item in args.compare.split(",") if item.strip()]
    decision_tasks = sample_tasks(trajectories, ids, args.decision_tasks)
    warnings.simplefilter("ignore")
    try:
        payload = build(trajectories, ids=ids, decision_tasks=decision_tasks,
                        decision_steps=args.decision_steps, labels=labels, db_path=args.db,
                        leak=args.leak_check, tube_override=args.cavities, switches=not args.no_switches,
                        decimals=args.decimals, scope=args.dedupe_scope, reuse=args.reuse,
                        verify=args.verify, switch_steps=args.switch_steps,
                        fixed_configs=tr.load_json(Path(args.fixed_configs)) if args.fixed_configs else None,
                        history_prefix_db=args.history_prefix_db, seed_override=args.seed)
        written = write_results(Path(args.out), payload)
    finally:
        close_library()
    print(json.dumps(totals(payload), ensure_ascii=False))
    print("选点重放任务：" + "、".join(decision_tasks))
    print("输出：" + "、".join(str(item) for item in written))
    return 0


if __name__ == "__main__":
    sys.exit(main())
