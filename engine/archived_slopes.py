"""归档的轴向灵敏度：从同一根管子先前任务的 19 点轴向实验里取各变量的斜率（物理单位），给三件套的“耦合敏感度”件用。

混合开局里没有轴向扰动点，ColdBO._sensitivities 只认带 axis 标记的记录，
所以方向候选和运行中的 LLM 提示词在 R2 那类运行里实际上拿不到敏感度（12-02 核对）。
这里把先前任务的轴向斜率读出来：任务运行器把它放到 policy.archived_slopes，_sensitivities 在当前运行
没有轴向记录时回退到它；同一份数据也整理成方向表放进开局提示词。

数据来源：backups/bo_runs/<task_id>/summary.json 的 records（带 axis 标签、在源任务的归一化坐标里），
用源任务自己的策略对象算 _sensitivities，再除以源任务的量程换成物理单位。
"""
import json
import logging
import math
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from project_config import get_bo_runs_dir, get_db_path

logger = logging.getLogger(__name__)


def _project_key(path):
    # 运行中拿到的可能是每个任务自己的临时副本。匹配只使用原工程的规范完整路径。
    return os.path.normcase(os.path.abspath(str(path))) if path else None


def _same_setup(cfg, policy, project_path=None):
    """同名工程不等于同一台管。固定值、联动关系、稳态窗口都可能改变方向。"""
    current = policy.config
    path = _project_key(current.get("cstPath") or project_path)
    if not path or _project_key(cfg.get("cstPath")) != path:
        return False
    if cfg.get("projectRevision") != current.get("projectRevision"):
        return False
    params = cfg.get("paramsList") or []
    names = {p["name"] for p in params if p.get("opt", True)}
    fixed = {p["name"]: float(p["val"]) for p in params if not p.get("opt", True)}
    if (len(params) != len(names) + len(fixed) or names != set(policy.names)
            or fixed != policy.fixed):
        return False
    bo = (cfg.get("algo") or {}).get("bo") or {}
    if bo.get("roleMode") != ((current.get("algo") or {}).get("bo") or {}).get("roleMode"):
        return False
    if bool(bo.get("centeredSlot")) != policy.centered_slot:
        return False
    if policy.centered_slot:
        slot = bo.get("slotParameters") or {}
        if (slot.get("start", "slot_z1"), slot.get("end", "slot_z2"), slot.get("height", "anode_h")) != (
                policy.slot_start, policy.slot_end, policy.slot_height):
            return False
        from .bo_cold import archived_slot_sum
        try:
            total = archived_slot_sum(params, policy.slot_start, policy.slot_end, bo.get("parameterDecimals"))
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        if not math.isclose(total, policy.slot_sum, rel_tol=1e-12, abs_tol=1e-12):
            return False
    if bo.get("cavities") and policy.cavities and bo["cavities"] != policy.cavities:
        return False
    if any(policy.named(role) and policy.named(role) != name
           for role, name in (bo.get("roles") or {}).items() if name and role in policy.roles):
        return False
    env, now = cfg.get("env") or {}, current.get("env") or {}
    return (env.get("useStableTime", True) == now.get("useStableTime", True)
            and (not env.get("useStableTime", True) or env.get("stableTime", 20) == now.get("stableTime", 20)))


def matching_metric(source, current):
    """只有读同一条结果、提取与缩放约定相同的指标才可直接复用数值或斜率。"""
    if not source or not current or source.get("name") != current.get("name"):
        return False
    if any(source.get(key) != current.get(key) for key in ("quantity", "sourceUnit", "outputUnit")):
        return False
    if (not source.get("path") or source["path"].strip() != current["path"].strip()
            or source.get("extractMethod", "time_mean") != current.get("extractMethod", "time_mean")
            or float(source.get("multiplier", 1)) != float(current.get("multiplier", 1))):
        return False
    if source.get("sourceFrequencyUnit", "GHz") != current.get("sourceFrequencyUnit", "GHz"):
        return False
    return all(source.get(k) == current.get(k) for k in
               ("unit", "freqUnit", "target_val", "target_freq", "freq_interp", "extremum_type",
                "bw_threshold", "bw_compare", "bw_freq_range", "require_extremum"))


def _source_policy(task_id):
    db_path = get_db_path()
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row or not row[0]:
        raise ValueError(f"任务 {task_id} 没有配置")
    from .bo_cold import ColdBO
    return ColdBO(json.loads(row[0]))


def _fixed_diff(source, current):
    """来源任务的固定参数与当前任务不同的项 {名: (来源值, 当前值)}。固定参数不同就不是同一根管子，方向表要说明。"""
    return {k: (float(source.fixed[k]), float(current.fixed[k])) for k in current.fixed
            if k in source.fixed and abs(float(source.fixed[k]) - float(current.fixed[k])) > 1e-9}


def load_archived_slopes(task_id, current=None):
    """返回 {"task", "names", "slopes": {指标: {变量: 物理单位斜率}}, "n_axis", "baseline": {指标: 值}, "ranges", "fixed_diff"}；
    失败抛异常由调用方降级。给了当前任务的策略对象（current）时，fixed_diff 是来源任务固定参数与当前任务不同的项。"""
    if not isinstance(task_id, str) or not task_id or Path(task_id).name != task_id or task_id in (".", ".."):
        raise ValueError("归档任务编号无效")
    source = _source_policy(task_id)
    if current is not None and not _same_setup(source.config, current):
        raise ValueError("归档任务与当前工程或参数设置不一致")
    summary = get_bo_runs_dir() / task_id / "summary.json"
    data = json.loads(summary.read_text(encoding="utf-8"))
    if (data.get("source") and _project_key(data["source"]) != _project_key(source.config.get("cstPath"))
            or data.get("projectRevision") != source.config.get("projectRevision")
            or data.get("variable_names", source.names) != source.names):
        raise ValueError("归档与数据库中的工程或变量顺序不一致")
    records = data["records"]
    if not records or records[0].get("error") or records[0].get("axis") is not None:
        raise ValueError("归档缺少有效的基准点")
    # 旧归档的 axis 只是索引。确保确实在同一基准上只改动了该坐标。
    selected = []
    for i, record in enumerate(records):
        axis = record.get("axis")
        if i and (axis is None or record.get("error") or record.get("status") == "solve_error"):
            continue
        x = record.get("x") or []
        if ((i and (type(axis) is not int or not 0 <= axis < len(source.names)))
                or len(x) != len(source.names) or not isinstance(record.get("metrics"), dict)
                or any(type(v) not in (float, int) or not 0 <= v <= 1
                       or (j != axis and not math.isclose(v, source.anchor[j], abs_tol=1e-8))
                       for j, v in enumerate(x))):
            raise ValueError("归档点与源任务的轴向实验不一致")
        selected.append(record)
    records = selected
    n_axis = len(records) - 1
    if n_axis < len(source.names):
        raise ValueError(f"任务 {task_id} 只有 {n_axis} 个轴向记录，不够 {len(source.names)} 个变量")
    slopes = {}
    for metric in source.targets:
        if current is not None and not matching_metric(source.targets[metric], current.targets.get(metric)):
            continue
        grad, known = source._sensitivities(records, metric)
        if known:
            values = {name: float(grad[i] / source.width[i]) for i, name in enumerate(source.names) if name in known}
            if values and all(math.isfinite(v) for v in values.values()):
                slopes[metric] = values
    if not slopes:
        raise ValueError("没有与当前任务兼容的轴向斜率")
    base = records[0]
    baseline = {metric: source.metric(base.get("metrics") or {}, metric) for metric in slopes}
    if source.objective in slopes:
        baseline[source.objective] = base.get("objective")
    return {"task": task_id, "names": list(source.names), "slopes": slopes, "n_axis": n_axis, "baseline": baseline,
            "ranges": measured_ranges(source, records),
            "fixed_diff": _fixed_diff(source, current) if current is not None else {}}


def measured_ranges(policy, records):
    """每个变量在轴向实验里实际取过的最小–最大物理值（含基准点）。不保证区间内单调。"""
    ranges = {}
    base = [float(v) for v in records[0]["x"]]
    for i, name in enumerate(policy.names):
        xs = [float(r["x"][i]) for r in records if r.get("axis") == i] + [base[i]]
        ends = []
        for x in (min(xs), max(xs)):
            point = list(base)
            point[i] = x
            ends.append(float(policy.physical(point)[name]))
        ranges[name] = (ends[0], ends[1])
    return ranges


def matching_tasks(policy, project_path):
    """同一根管子的归档任务：源工程路径、优化变量集合、固定参数、稳态窗口相同，从新到旧。返回 [(task_id, config)]。
    只看配置，不建策略对象——GA 时代的配置格式建不了现在的策略对象。任何一条读不了就跳过。"""
    db_path = get_db_path()
    if not db_path.is_file():
        return []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT id, config_json FROM tasks ORDER BY rowid DESC").fetchall()
    out = []
    for task_id, config_json in rows:
        try:
            cfg = json.loads(config_json) if config_json else {}
            if _same_setup(cfg, policy, project_path):
                out.append((task_id, cfg))
        except (TypeError, ValueError, OverflowError, AttributeError, KeyError):
            continue
    return out


def _fmt_range(bounds):
    if not bounds:
        return "—"
    lo, hi = bounds

    def compact(value):
        text = f"{value:.4g}"
        return text if float(text) == value else f"{value:.12g}"

    return f"{compact(lo)}–{compact(hi)}" if lo != hi else compact(lo)


def _arrow(value, scale):
    if scale <= 0 or abs(value) < 0.05 * scale:
        return "≈0"
    return "↑" if value > 0 else "↓"


def _effect(slopes, ranges, metric, name):
    """一个变量在该指标上的“按轴向步长的效应”：斜率 × 半步长。不同变量的物理单位不同（GW/mm、GW/kV、GHz/°），
    直接比斜率会把 Va 这种单位小的变量误判成 ≈0；按步长算才是实验真正测到的效应，各变量可比。没有仿真采样范围时退回斜率本身。"""
    slope = slopes["slopes"][metric].get(name, 0.0)
    bounds = (ranges or {}).get(name)
    if not bounds:
        return slope
    return slope * abs(bounds[1] - bounds[0]) / 2.0


def direction_table_text(slopes, policy, label="本管先前的轴向实验"):
    """方向表：每个变量单独加大时各指标的方向，只给方向不给幅度（幅度是另一个工作点上测的，不能当量级用），并标出仿真采样范围。
    ≈0 的判定按“斜率 × 半步长”比（各变量单位不同，不能直接比物理斜率）。"""
    metrics = [m for m in policy.targets if slopes["slopes"].get(m)]
    if not metrics:
        return ""
    header = [m if m != policy.objective else f"{m}（主目标）" for m in metrics]
    if slopes.get("method") == "regression":
        # 没有轴向实验的管子：方向来自归档点在基线附近的局部回归（观察性，变量之间相关），表头要说清楚
        counts = slopes.get("counts") or {}
        sample = "，".join(f"{m} 用 {counts[m]} 点" for m in metrics if m in counts)
        if slopes.get("eff_filter") is not None and policy.frequency in metrics:
            sample += f"。频率仅拟合效率 ≥ {slopes['eff_filter']:g}% 的点，此筛选不能确认模式或起振"
        lines = [f"## 灵敏度方向（来自{label}：{slopes['task']}，{slopes['n_axis']} 个点的加权局部回归）",
                 (sample + "。" if sample else "") +
                 "箭头为基准点附近的局部关联。变量可能相关，方向不代表因果。"
                 "范围取权重至少为最大权重 10% 的全部邻近点在各轴的第 5–95 百分位，各指标的有效样本可不同。",
                 "| 变量加大 | 范围 | " + " | ".join(header) + " |", "|---|---|" + "---|" * len(metrics)]
    else:
        lines = [f"## 灵敏度方向（来自{label}：{slopes['task']} 的 {slopes['n_axis']} 个轴向扰动记录，"
                 f"{len(slopes['names'])} 个变量，未测到的方向留空）",
                 "箭头为归档轴向扰动中可用端点之间的差分方向。仿真采样范围为归档仿真取值的最小–最大值（含基准点）。",
                 "| 变量加大 | 仿真采样范围 | " + " | ".join(header) + " |", "|---|---|" + "---|" * len(metrics)]
    lines.insert(2, "≈0 表示按该轴所示半跨度折算的变化量小于本列最大绝对变化量的 5% 或全列为零。"
                 "无范围时按原斜率显示，量纲不同时不可横向比较。标记不代表统计显著性。范围内也可能变向，跨工况需重新验证。")
    diff = slopes.get("fixed_diff") or {}
    if diff:
        lines.insert(2, "注意：来源任务的固定参数与当前任务不同——"
                    + "、".join(f"{k} {a:g}（当前 {b:g}）" for k, (a, b) in diff.items())
                    + "。方向和幅度都需要重新核实。")
    ranges = slopes.get("ranges") or {}
    for name in policy.names:
        if not any(name in slopes["slopes"][m] for m in metrics):
            continue
        cells = []
        for m in metrics:
            if name not in slopes["slopes"][m]:
                cells.append("—")
                continue
            scale = max(abs(_effect(slopes, ranges, m, n)) for n in slopes["slopes"][m])
            cells.append(_arrow(_effect(slopes, ranges, m, name), scale))
        bounds = ranges.get(name)
        lines.append(f"| {name} | {_fmt_range(bounds)} | " + " | ".join(cells) + " |")
    return "\n".join(lines)
