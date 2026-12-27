"""离线回放的归一层：存档 summary.json 与库里的 individuals 都变成同一份逐点轨迹。

只读约定：
  * 存档只读 JSON，并记下 SHA-256，之后任何复算都能对回同一份实物；
  * 库用 mode=ro 和 query_only 建立只读事务，由 SQLite 在同一个快照中读取已提交的 WAL 内容。

归一后的每点是一个 dict，键见 POINT_COLUMNS；分组结果的键见 GROUP_COLUMNS。
字段分工与口径可参阅本机的 docs/bo_replay/README.md，公开仓库只随附合成夹具。
"""
from __future__ import annotations

import hashlib
import math
import ntpath
import json
import re
import sqlite3
from pathlib import Path

#: 引擎的状态（engine/bo_cold.py 的 assess）。有读数＝求解完成并取到指标。
MEASURED = frozenset({"feasible", "infeasible"})
MISSING = frozenset({"unavailable"})          # 求解完成但缺测
FAILED = frozenset({"solve_error", "interrupted"})

POINT_COLUMNS = ("task", "point", "stored_index", "phase", "label", "status", "failure_kind",
                 "error", "measured", "scored", "feasible", "objective", "objective_unit",
                 "objective_canonical", "objective_canonical_unit", "seconds",
                 "measured_before", "scored_before", "duplicate_of", "is_first_feasible",
                 "objective_mode", "best_so_far", "observed_best_so_far", "cumulative_seconds", "coord", "variables", "individual",
                 "reuse_source", "reuse_index")

GROUP_COLUMNS = ("group", "group_by", "trajectories", "tasks", "attempts", "measured", "scored",
                 "feasible", "duplicates", "solve_error", "interrupted", "unavailable",
                 "first_feasible_point", "seconds_total", "objective")

#: 单位换算表。同一量纲内换算；跨量纲只对齐到 CANONICAL 一列。
UNIT_FACTORS = {"Hz": 1.0, "kHz": 1e3, "MHz": 1e6, "GHz": 1e9,
                "W": 1.0, "kW": 1e3, "MW": 1e6, "GW": 1e9,
                "V": 1.0, "kV": 1e3, "MV": 1e6,
                "mm": 1.0, "cm": 1e1, "um": 1e-3, "\u00b5m": 1e-3, "m": 1e3, "μm": 1e-3,
                "%": 0.01, "1": 1.0}
UNIT_FAMILY = {unit: family for family, units in {
    "frequency": ("Hz", "kHz", "MHz", "GHz"), "power": ("W", "kW", "MW", "GW"),
    "voltage": ("V", "kV", "MV"), "length": ("mm", "cm", "um", "µm", "μm", "m"),
    "efficiency": ("%", "1"),
}.items() for unit in units}
CANONICAL = {"power": "MW", "frequency": "GHz", "efficiency": "%", "voltage": "V", "length": "mm"}
FAMILY_WORDS = (("功率", "power"), ("power", "power"), ("频率", "frequency"), ("freq", "frequency"),
                ("效率", "efficiency"), ("eff", "efficiency"), ("电压", "voltage"), ("volt", "voltage"),
                ("半径", "length"), ("radius", "length"))
#: 派生指标的后缀。先按后缀判，再按关键词判，否则 "功率_fluc_abs" 会被认成功率。
SUFFIXES = (("_fluc_rel", "fluctuation_rel"), ("_side_ratio", "side_ratio"),
            ("_is_extremum", "extremum"), ("_fluc_abs", "fluctuation_abs"))


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def metric_unit(metric: str):
    """指标名尾部括号里的单位，如 "功率 (GW)" → "GW"。没有括号就是没声明单位。"""
    if (metric or "").endswith("_fluc_abs"):
        return metric_unit(metric[:-len("_fluc_abs")])
    found = re.search(r"\(([^()]+)\)\s*$", metric or "")
    return found.group(1).strip() if found else None


def metric_family(metric: str):
    for suffix, family in SUFFIXES:
        if (metric or "").endswith(suffix):
            return family
    for word, family in FAMILY_WORDS:
        if word in (metric or "").lower():
            return family
    return None


def canonical_unit(metric: str):
    """该指标换算到哪一列。fluctuation_abs 跟着父指标走。"""
    family = metric_family(metric)
    if family == "fluctuation_abs":
        return canonical_unit((metric or "")[:-len("_fluc_abs")])
    if family == "fluctuation_rel" or family == "side_ratio" or family == "extremum":
        return None                      # 相对量、比值和计数本来就无单位
    return CANONICAL.get(family)


def to_canonical(value, metric: str):
    """换算到该量纲的规范单位。返回 (值, 单位)；没声明时保留原值与空单位，量纲矛盾时两列留空。"""
    if value is None:
        return None, None
    unit, target = metric_unit(metric), canonical_unit(metric)
    if unit is None or target is None:
        return float(value), unit
    if unit not in UNIT_FAMILY or UNIT_FAMILY[unit] != UNIT_FAMILY[target]:
        return None, None
    return float(value) * UNIT_FACTORS[unit] / UNIT_FACTORS[target], target


def unit_report(trajectories) -> dict:
    """逐任务的指标单位清单：声明了什么、换算到哪一列、有没有对不上的。"""
    report = {}
    for traj in trajectories:
        rows = {}
        for metric in sorted({name for point in traj["points"] for name in metric_names(point)}):
            _, converted = to_canonical(0.0, metric)
            rows[metric] = {"declared": metric_unit(metric), "family": metric_family(metric),
                            "canonical": canonical_unit(metric),
                            "converted": converted == canonical_unit(metric)}
            if canonical_unit(metric) and converted is None:
                rows[metric]["issue"] = ("单位未声明，不能跨单位比较" if metric_unit(metric) is None
                                         else "单位未知或量纲冲突，不能比较")
        report[traj["task"]] = rows
    return report


# --------------------------------------------------------------------------------------
# 读入
# --------------------------------------------------------------------------------------

def open_readonly(path: Path):
    """返回只读连接和读取说明。调用方应在同一事务内完成读取并及时关闭连接。"""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        # BEGIN 默认延迟获取快照。先读目录，使稍后逐表读取时看到同一批已提交数据。
        connection.execute("SELECT rootpage FROM sqlite_master LIMIT 1").fetchone()
    except BaseException:
        connection.close()
        raise
    return connection, "SQLite 只读事务快照（mode=ro，query_only=ON，包含已提交的 WAL 内容）"


def point_from(task: str, record: dict, position: int, *, variables=(), params=None,
               origin: str = "archive") -> dict:
    """一条存档记录或一行个体记录 → 归一的点。缺字段一律留 None，不补造。"""
    observed = record.get("_bo") if isinstance(record.get("_bo"), dict) else record
    constraints = observed.get("constraints")
    if isinstance(constraints, list):       # 更早的存档只留了指标名，没有值
        constraints = {name: None for name in constraints}
    constraints = constraints if isinstance(constraints, dict) else {}
    metrics = observed.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    measured = {name: value for name, value in metrics.items()
                if not name.endswith("_curve") and isinstance(value, (int, float))}
    status = observed.get("status")
    values = [constraints.get(name) for name in constraints] + list(measured.values())
    x = record.get("x")
    return {
        "task": task,
        "point": position,
        "stored_index": observed.get("index", position),
        "individual": record.get("ind_index"),
        "reuse_source": (observed.get("reuse") or {}).get("source", observed.get("source")),
        "reuse_index": (observed.get("reuse") or {}).get("source_index", observed.get("source_index")),
        "phase": observed.get("phase"),
        "label": observed.get("label"),
        "status": status,
        "failure_kind": observed.get("failure_kind"),
        "error": observed.get("error"),
        "measured": bool(status in MEASURED) and any(value is not None for value in values),
        "scored": observed.get("objective") is not None,
        "feasible": bool(observed.get("feasible")),
        "objective": observed.get("objective"),
        "seconds": observed.get("seconds"),
        "coord": [float(value) for value in x] if isinstance(x, (list, tuple)) else None,
        "variables": {name: params[name] for name in variables if name in (params or {})},
        "_parameters": dict(params or {}),
        "_metrics": measured,
        "_constraints": constraints,
        "_origin": origin,
    }


def metric_names(point: dict) -> list[str]:
    """该点出现过的指标名：约束指标加实测指标，去掉波形。"""
    return sorted(set(point["_constraints"]) | set(point["_metrics"]))


def normalized_coords(config: dict | None, params: dict, point: dict):
    """归一化坐标。个体记录不存坐标，按 paramsList 的上下限从物理参数换算。"""
    if point["coord"]:
        return point["coord"]
    if not config or not params:
        return None
    active = [entry for entry in config.get("paramsList", []) if entry.get("opt")]
    if any(entry["name"] not in params or any(entry.get(k) is None for k in ("min", "max"))
           for entry in active):
        return None
    spans = {entry["name"]: (float(entry["min"]), float(entry["max"])) for entry in active}
    if not spans:
        return None
    names = list(spans)  # 对齐 ColdBO.names 的声明顺序
    coords = []
    for name in names:
        low, high = spans[name]
        coords.append(None if high == low else (float(params[name]) - low) / (high - low))
    return None if any(value is None for value in coords) else coords


def version_hint(summary: dict, origin: str = "archive") -> str:
    """归档版本靠字段特征判断，不看目录名或文件日期：projectRevision 是 v0.7.5 起才写的。

    库优先读取任务配置中的工程版本，缺少时记 unknown。
    """
    revision = summary.get("projectRevision")
    if revision:
        return revision
    return "pre_v0.7.5" if origin == "archive" else "unknown"


MODES = {"maximize": max, "minimize": min}


def declared_direction(summary, config=None):
    """仅用任务声明与模型元数据，不从后来的观测反推前缀。"""
    name = summary.get("objective")
    cfg = config or summary.get("config") or {}
    modes = {t.get("mode") for t in cfg.get("targetsList") or []
             if t.get("name") == name and t.get("mode") in MODES}
    if modes:
        return next(iter(modes)) if len(modes) == 1 else None
    modes = {m.get("direction") for m in summary.get("models") or []
             if isinstance(m, dict) and m.get("kind") == "objective" and m.get("metric") == name
             and m.get("direction") in MODES}
    if summary.get("objective_mode") in MODES:
        modes.add(summary["objective_mode"])
    return next(iter(modes)) if len(modes) == 1 else None


def trajectory_from(task: str, summary: dict, *, origin: str, path=None, config=None,
                    project=None, created_at=None, digest=None, digest_method=None) -> dict:
    config = config or summary.get("config")
    specs = (config or {}).get("paramsList") or []
    variables = list(summary.get("variable_names") or [p["name"] for p in specs if p.get("opt")])
    units = {**(summary.get("parameter_units") or {}),
             **{p["name"]: p["unit"] for p in specs if p.get("unit")}}
    fixed = {p["name"]: p.get("val") for p in specs if not p.get("opt")}
    params_by_point = summary.get("parameters_by_point") or {}
    points = []
    for position, record in enumerate(summary.get("records") or [], start=1):
        params = record.get("_params") or params_by_point.get(str(record.get("index", position))) or {}
        point = point_from(task, record, position, variables=variables, params={**fixed, **params},
                           origin=origin)
        point["_units"] = units
        point["_names"] = variables
        points.append(point)
    return {
        "task": task, "origin": origin, "path": str(path) if path else None,
        "digest": digest, "digest_method": digest_method, "name": summary.get("name"),
        "objective_mode": declared_direction(summary, config),
        "status": summary.get("status"), "kind": summary.get("kind"),
        "budget": summary.get("budget"), "completed": summary.get("completed"),
        "objective": summary.get("objective"), "constraints": summary.get("constraints"),
        "variables": variables, "project": project or summary.get("source"),
        "project_revision": summary.get("projectRevision") or (config or {}).get("projectRevision"),
        "version": version_hint(summary, origin),
        "config": config, "created_at": created_at, "points": points,
    }


def load_archive(path: Path) -> dict:
    """一份 bo_runs/<task>/summary.json。"""
    path = Path(path)
    content = path.read_bytes()
    return trajectory_from(path.parent.name, json.loads(content), origin="archive", path=path,
                           digest=hashlib.sha256(content).hexdigest(), digest_method="sha256:summary.json")


def load_archive_root(root: Path, task: str | None = None) -> list[dict]:
    """整个 bo_runs 目录，只读。task 给定时只取那一个。"""
    root = Path(root)
    found = sorted(root.glob("*/summary.json"))
    if task:
        found = [item for item in found if item.parent.name == task]
        if not found:
            raise FileNotFoundError(f"{root} 下没有 {task}/summary.json")
    return [load_archive(item) for item in found]


SNAPSHOT_DIGEST = "sha256:sqlite-query-v1:tasks(created_at,id)+individuals(task_id,gen_index,ind_index,id)"


def _snapshot_rows(connection, digest, table, order_by):
    cursor = connection.execute(f"SELECT * FROM {table} ORDER BY {order_by}")
    digest.update(json.dumps([table, [item[0] for item in cursor.description]]).encode() + b"\n")
    for row in cursor:
        # 用相同一行同时生成输入和摘要，包含事务可见的 WAL。二进制与字符串分开编码。
        data = [value if not isinstance(value, bytes) else {"blob": value.hex()} for value in row]
        digest.update(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
        yield dict(row)


def load_db(path: Path) -> list[dict]:
    """保留个体的原始代号和个体号。逐点记录以库内可行性为准，按归档配置恢复有效目标。"""
    connection, note = open_readonly(Path(path))
    connection.row_factory = sqlite3.Row
    try:
        digest = hashlib.sha256(SNAPSHOT_DIGEST.encode())
        tasks = list(_snapshot_rows(connection, digest, "tasks", "created_at, id"))
        by_task = {}
        for row in _snapshot_rows(connection, digest, "individuals", "task_id, gen_index, ind_index, id"):
            by_task.setdefault(row["task_id"], []).append(row)
        snapshot = digest.hexdigest()
    finally:
        connection.close()
    trajectories = []
    for task in tasks:
        rows = by_task.get(task["id"], [])
        if not rows:
            continue
        config = json.loads(task["config_json"]) if task.get("config_json") else None
        cfg = config or {}
        algo = cfg.get("algo") or {}
        objective = (algo.get("bo") or {}).get("objective")
        if not objective:
            objectives = [t["name"] for t in cfg.get("targetsList", [])
                          if t.get("mode") in ("maximize", "minimize") and t.get("path")]
            if len(objectives) == 1:
                objective = objectives[0]
        policy = None
        if str(algo.get("type", "")).upper().startswith("BO"):
            from engine.bo_cold import ColdBO
            try:
                policy = ColdBO(cfg)
                objective = policy.objective
            except (ValueError, KeyError, TypeError):
                # 不完整的旧配置没有可靠的重判口径。保留已存目标或有效点的读数。
                pass
        records = []
        for row in rows:
            metrics = json.loads(row["metrics_json"] or "{}")
            params = json.loads(row["params_json"] or "{}")
            observed = metrics.get("_bo") or {}
            valid = bool(row["is_valid"]) if row.get("is_valid") is not None else bool(observed.get("feasible"))
            status = observed.get("status") or ("solve_error" if metrics.get("error") else
                                                "feasible" if valid else "infeasible")
            if status in FAILED | MISSING:
                score = None
            elif "objective" in observed:
                score = observed["objective"]
            elif policy is not None:
                score = policy.assess(metrics, status=status)["objective"]
            else:
                score = metrics.get(objective) if valid else None
            observed = {**observed, "metrics": metrics, "index": row["gen_index"],
                        "status": status, "feasible": valid, "objective": score}
            records.append({"_bo": observed, "index": row["gen_index"], "ind_index": row["ind_index"],
                            "_params": params, "x": observed.get("x")})
        summary = {"status": task.get("status"), "name": task.get("name"),
                   "kind": (config or {}).get("algo", {}).get("type"), "source": task.get("cst_path"),
                   "objective": objective, "constraints": None, "budget": cfg.get("bo_total_calls"),
                   "completed": len(rows),
                   "variable_names": [p["name"] for p in (config or {}).get("paramsList", [])
                                      if p.get("opt")],
                   "records": records, "projectRevision": cfg.get("projectRevision")}
        traj = trajectory_from(task["id"], summary, origin="db", path=path, config=config,
                               project=task.get("cst_path"), created_at=task.get("created_at"),
                               digest=snapshot, digest_method=SNAPSHOT_DIGEST)
        traj["read_note"] = note
        for point in traj["points"]:
            point["coord"] = normalized_coords(config, point["variables"], point)
        trajectories.append(traj)
    return trajectories


# --------------------------------------------------------------------------------------
# 归一后的派生量
# --------------------------------------------------------------------------------------

def design_key(point: dict, decimals: int = 6):
    """物理参数同时比较名字、单位和固定值。裸归一化坐标只能在同一任务内比较。"""
    values = {**(point.get("_parameters") or {}), **(point.get("variables") or {})}
    units, names = point.get("_units", {}), tuple(point.get("_names", ()))
    try:
        if values and all(name in values for name in names):
            if not all(math.isfinite(float(v)) for v in values.values()):
                return None
            return ("physical", tuple((name, str(units.get(name) or ""), round(float(values[name]), decimals))
                                      for name in sorted(values)))
        coords = point.get("coord")
        if coords and all(math.isfinite(float(v)) for v in coords):
            return ("normalized", point["task"], names, tuple(round(float(v), decimals) for v in coords))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return None


def dedupe(points: list[dict], decimals: int = 6, seen: dict | None = None) -> int:
    """标出重复设计，duplicate_of 写成 "任务#点号"。

    只对有读数的点判重：失败或中断后重算同一设计不算重复。seen 给定时跨轨迹共用，
    用于同工程或全局去重；不给就是任务内去重。
    """
    seen = {} if seen is None else seen
    repeats = 0
    for point in points:
        key = design_key(point, decimals)
        point["duplicate_of"] = None
        if key is None or not point["measured"]:
            continue
        reference = f"{point['task']}#{point['point']}"
        if key in seen:
            point["duplicate_of"] = seen[key]
            repeats += 1
        else:
            seen[key] = reference
    return repeats


def scope_key(traj: dict, scope: str) -> str:
    """去重的作用域键：任务、工程或全局。"""
    if scope == "all":
        return "*"
    if scope == "project":
        path, revision = traj.get("project"), traj.get("project_revision")
        if not path or not revision or revision in ("unknown", "pre_v0.7.5"):
            return "task:" + traj["task"]
        return json.dumps([ntpath.normcase(ntpath.normpath(path)), revision], sort_keys=True)
    if scope == "task":
        return traj["task"]
    raise ValueError(f"未知的去重范围 {scope}")


def dedupe_trajectories(trajectories: list[dict], decimals: int = 6, scope: str = "task") -> int:
    """跨轨迹去重。同一作用域内按载入顺序判重，先出现的算原件。"""
    buckets = {scope_key(traj, scope): {} for traj in trajectories}
    return sum(dedupe(traj["points"], decimals, buckets[scope_key(traj, scope)]) for traj in trajectories)


def first_feasible(points: list[dict]):
    """首个可行点的点号。没有可行点时返回 None，不拿最接近的点冒充。"""
    return next((point["point"] for point in points if point["feasible"]), None)


def annotate(points: list[dict], objective_metric: str | None = None, mode=None) -> None:
    """逐点补上前缀量与规范单位列。

    measured_before / scored_before / best_so_far / cumulative_seconds 都是前缀量：
    第 n 点只看前 n-1 点，供无泄漏检查复用。objective_canonical 把目标读数换算到该量纲
    的规范单位（功率→MW、频率→GHz），供跨单位对照；目标指标名没给就留空。
    """
    first = first_feasible(points)
    best = observed = None
    choose = MODES.get(mode)
    seconds = 0.0
    measured_before = scored_before = 0
    for point in points:
        point["measured_before"] = measured_before
        point["scored_before"] = scored_before
        point["is_first_feasible"] = int(point["feasible"] and first == point["point"])
        point["objective_mode"] = mode
        point["best_so_far"] = best
        point["observed_best_so_far"] = observed
        point["cumulative_seconds"] = round(seconds, 6)
        if objective_metric is None or point["objective"] is None:
            point["objective_unit"] = point["objective_canonical"] = point["objective_canonical_unit"] = None
        else:
            value, unit = to_canonical(point["objective"], objective_metric)
            point["objective_unit"] = metric_unit(objective_metric)
            point["objective_canonical"] = None if value is None else round(value, 9)
            point["objective_canonical_unit"] = unit
        if choose and point["feasible"] and point["objective"] is not None:
            value = point["objective"]
            observed = value if observed is None else choose(observed, value)
            if point.get("phase") != "confirmation":
                best = value if best is None else choose(best, value)
        seconds += float(point["seconds"] or 0.0)
        measured_before += int(point["measured"])
        scored_before += int(point["scored"])


def accounting(points: list[dict]) -> dict:
    """仿真尝试与成功评估分开计数。attempts 是提交过的点数，measured 是取到读数的点数。"""
    return {
        "attempts": len(points),
        "measured": sum(point["measured"] for point in points),
        "scored": sum(point["scored"] for point in points),
        "feasible": sum(point["feasible"] for point in points),
        "duplicates": sum(point.get("duplicate_of") is not None for point in points),
        "solve_error": sum(point["status"] == "solve_error" for point in points),
        "interrupted": sum(point["status"] == "interrupted" for point in points),
        "unavailable": sum(point["status"] in MISSING for point in points),
        "seconds_total": round(sum(float(point["seconds"] or 0.0) for point in points), 3),
        "first_feasible": first_feasible(points),
        "no_feasible": first_feasible(points) is None,
    }


def group_key(traj: dict, by: str, points: list[dict] | None = None):
    if by == "task":
        return traj["task"]
    if by == "project":
        return traj["project"] or "unknown"
    if by == "time":
        return str(traj["created_at"])[:10] if traj.get("created_at") else "unknown"
    raise ValueError(f"未知的分组方式 {by}")


def groups(trajectories: list[dict], by: str) -> list[dict]:
    """分组结果。by 取 task / project / design / time。"""
    if by == "design":
        rows = {}
        for traj in trajectories:
            for point in traj["points"]:
                key = design_key(point)
                if key is None or not point["measured"]:
                    continue
                bucket = rows.setdefault((scope_key(traj, "project"), key), {"trajectories": set(), "tasks": set(), "points": [],
                                               "objective": traj["objective"]})
                bucket["trajectories"].add(traj["task"])
                bucket["tasks"].add(traj["task"])
                bucket["points"].append(point)
        return [_group_row(str(key), "design", value) for key, value in sorted(rows.items())]
    buckets = {}
    for traj in trajectories:
        key = group_key(traj, by)
        buckets.setdefault(key, {"trajectories": set(), "tasks": set(), "points": [],
                                 "objective": traj["objective"]})
        buckets[key]["trajectories"].add(traj["task"])
        buckets[key]["tasks"].add(traj["task"])
        buckets[key]["points"].extend(traj["points"])
    return [_group_row(key, by, value) for key, value in sorted(buckets.items())]


def _group_row(key: str, by: str, value: dict) -> dict:
    counts = accounting(value["points"])
    row = {"group": key, "group_by": by, "trajectories": len(value["trajectories"]),
           "tasks": ";".join(sorted(value["tasks"]))}
    row.update({name: counts[name] for name in GROUP_COLUMNS[4:12]})
    row.update({"first_feasible_point": counts["first_feasible"],
                "seconds_total": counts["seconds_total"], "objective": value["objective"]})
    return row


def write_csv(path: Path, rows: list[dict], columns) -> Path:
    import csv
    from tools.bo_replay.versions import export_value
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            row = export_value(row)
            writer.writerow({name: ("" if row.get(name) is None else
                                    json.dumps(row[name], ensure_ascii=False)
                                    if isinstance(row.get(name), (list, dict)) else row[name])
                             for name in columns})
    return path
