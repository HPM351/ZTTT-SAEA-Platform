"""归档的轴向灵敏度：从同一根管子先前任务的 19 点轴向实验里取各变量的斜率（物理单位），给三件套的“耦合敏感度”件用。

混合开局（initDesign=hybrid）里没有轴向扰动点，ColdBO._sensitivities 只认带 axis 标记的记录，
所以核先验、方向候选和运行中的 LLM 提示词在 R2 那类运行里实际上拿不到敏感度（12-02 核对）。
这里把先前任务的轴向斜率读出来：任务运行器把它放到 policy.archived_slopes，_sensitivities 在当前运行
没有轴向记录时回退到它；同一份数据也整理成方向表放进开局提示词。

数据来源：backups/bo_runs/<task_id>/summary.json 的 records（带 axis 标签、在源任务的归一化坐标里），
用源任务自己的策略对象算 _sensitivities，再除以源任务的量程换成物理单位。
"""
import json
import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]


def _source_policy(task_id):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    row = db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()
    db.close()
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
    from .bo_cold import ColdBO  # noqa: F401
    source = _source_policy(task_id)
    summary = ROOT / "backups" / "bo_runs" / task_id / "summary.json"
    records = json.loads(summary.read_text(encoding="utf-8"))["records"]
    n_axis = sum(1 for r in records if r.get("axis") is not None)
    if n_axis < len(source.names):
        raise ValueError(f"任务 {task_id} 只有 {n_axis} 个轴向记录，不够 {len(source.names)} 个变量")
    slopes = {}
    for metric in source.targets:
        grad, known = source._sensitivities(records, metric)
        if known:
            slopes[metric] = {name: float(grad[source.names.index(name)]) / float(source.width[source.names.index(name)]) for name in known}
    base = records[0]
    baseline = {metric: source.metric(base.get("metrics") or {}, metric) for metric in source.targets}
    baseline[source.objective] = base.get("objective")
    return {"task": task_id, "names": list(source.names), "slopes": slopes, "n_axis": n_axis, "baseline": baseline,
            "ranges": measured_ranges(source, records),
            "fixed_diff": _fixed_diff(source, current) if current is not None else {}}


def measured_ranges(policy, records):
    """每个变量在轴向实验里实际取过的最小–最大物理值（含基准点）。方向只在范围内有效，范围外是外推。"""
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
    """同一根管子的归档任务：工程文件名相同、优化变量集合相同、固定参数相同，从新到旧。返回 [(task_id, config)]。
    只看配置，不建策略对象——GA 时代的配置格式建不了现在的策略对象。任何一条读不了就跳过。"""
    name = Path(project_path).name
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    rows = db.execute("SELECT id, config_json FROM tasks ORDER BY rowid DESC").fetchall()
    db.close()
    out = []
    for task_id, config_json in rows:
        try:
            cfg = json.loads(config_json) if config_json else {}
            if Path(cfg.get("cstPath") or "").name != name:
                continue
            params = cfg.get("paramsList") or []
            names = {p["name"] for p in params if p.get("opt", True)}
            fixed = {p["name"]: p.get("val") for p in params if not p.get("opt", True)}
            if names != set(policy.names) or set(fixed) != set(policy.fixed):
                continue
            if any(abs(float(fixed[k]) - float(policy.fixed[k])) > 1e-9 for k in policy.fixed):
                continue
            out.append((task_id, cfg))
        except Exception:  # noqa: BLE001
            continue
    return out


def find_anchor_record(policy, project_path):
    """在归档里找当前任务基准点（优化变量全取基准值）的实测记录，给开局提示词当“已知能工作的点”。
    只认同一根管子先前用现在引擎跑过的任务（有 summary.json）；按任务从新到旧找，返回
    {"task", "metrics", "physical", "status"} 或 None。任何一条读不了就跳过。"""
    from .bo_cold import ColdBO
    target = policy.physical(policy.anchor)
    for task_id, cfg in matching_tasks(policy, project_path):
        try:
            source = ColdBO(cfg)
            path = ROOT / "backups" / "bo_runs" / task_id / "summary.json"
            if not path.exists():
                continue
            for r in json.loads(path.read_text(encoding="utf-8")).get("records") or []:
                metrics = r.get("metrics") or {}
                if not metrics or r.get("error"):
                    continue
                physical = source.physical(r["x"])
                if all(abs(float(physical[k]) - float(target[k])) <= 1e-3 * float(policy.width[i]) for i, k in enumerate(policy.names)):
                    return {"task": task_id, "metrics": metrics, "physical": physical, "status": r.get("status")}
        except Exception:  # noqa: BLE001
            continue
    return None


def _fmt_range(bounds):
    if not bounds:
        return "—"
    lo, hi = bounds
    return f"{lo:.4g}–{hi:.4g}" if lo != hi else f"{lo:.4g}"


def _arrow(value, scale):
    if scale <= 0 or abs(value) < 0.05 * scale:
        return "≈0"
    return "↑" if value > 0 else "↓"


def _effect(slopes, ranges, metric, name):
    """一个变量在该指标上的“按轴向步长的效应”：斜率 × 半步长。不同变量的物理单位不同（GW/mm、GW/kV、GHz/°），
    直接比斜率会把 Va 这种单位小的变量误判成 ≈0；按步长算才是实验真正测到的效应，各变量可比。没有实测范围时退回斜率本身。"""
    slope = slopes["slopes"][metric].get(name, 0.0)
    bounds = (ranges or {}).get(name)
    if not bounds:
        return slope
    return slope * abs(bounds[1] - bounds[0]) / 2.0


def direction_table_text(slopes, policy, label="本管先前的轴向实验"):
    """方向表：每个变量单独加大时各指标的方向，只给方向不给幅度（幅度是另一个工作点上测的，不能当量级用），并标出实测范围。
    ≈0 的判定按“斜率 × 半步长”比（各变量单位不同，不能直接比物理斜率）。"""
    metrics = [m for m in policy.targets if slopes["slopes"].get(m)]
    if not metrics:
        return ""
    header = [m if m != policy.objective else f"{m}（主目标）" for m in metrics]
    if slopes.get("method") == "regression":
        # 没有轴向实验的管子：方向来自归档点在基线附近的局部回归（观察性，变量之间相关），表头要说清楚
        lines = [f"## 灵敏度方向（来自{label}：{slopes['task']}，{slopes['n_axis']} 个点的加权局部回归）",
                 "只给方向。回归是观察性的，变量之间相关，只有最强的几个方向可信；换工作区后方向可能翻转，拿不准时按工作比窗口分情况判断。"
                 "≈0 的意思是该变量按一步的效应不到最强变量的 5%，不是绝对为零。范围是回归用到的点在该变量上的 5–95% 分位："
                 "范围内方向可信，范围外是外推，越远越不可靠。",
                 "| 变量加大 | 范围 | " + " | ".join(header) + " |", "|---|---|" + "---|" * len(metrics)]
    else:
        lines = [f"## 灵敏度方向（来自{label}：{slopes['task']} 的 {slopes['n_axis']} 个轴向扰动记录，"
                 f"{len(slopes['names'])} 个变量每个单独 ±1 步）",
                 "只给方向，幅度是在另一个工作点上测的，不要当量级用；换工作区后方向可能翻转，拿不准时按工作比窗口分情况判断。"
                 "≈0 的意思是该变量按一步的效应不到最强变量的 5%，不是绝对为零。实测范围是该变量在轴向实验里真正取过的最小–最大值（含基准点）："
                 "范围内方向可信，范围外是外推，越远越不可靠。",
                 "| 变量加大 | 实测范围 | " + " | ".join(header) + " |", "|---|---|" + "---|" * len(metrics)]
    diff = slopes.get("fixed_diff") or {}
    if diff:
        lines.insert(2, "注意：来源任务的固定参数与当前任务不同——"
                    + "、".join(f"{k} {a:g}（当前 {b:g}）" for k, (a, b) in diff.items())
                    + "。它是同一根管子的近似变体，方向可用，幅度更不能搬。")
    ranges = slopes.get("ranges") or {}
    for name in policy.names:
        if name not in slopes["slopes"][metrics[0]]:
            continue
        cells = []
        for m in metrics:
            scale = max(abs(_effect(slopes, ranges, m, n)) for n in slopes["slopes"][m])
            cells.append(_arrow(_effect(slopes, ranges, m, name), scale))
        bounds = ranges.get(name)
        lines.append(f"| {name} | {_fmt_range(bounds)} | " + " | ".join(cells) + " |")
    return "\n".join(lines)
