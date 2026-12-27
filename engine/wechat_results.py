"""Read-only, text-only ClawBot result views. No arbitrary labels, paths or raw metadata."""
from __future__ import annotations

import math
import sys

from sqlalchemy import literal

from database import Individual
from .bo_cold import COLD_BO_TYPES, ROLE_LABELS, UNIT_SCALES, parameter_roles
from .result_readings import audit_of, display_metrics, review_links
from .chat_context import rank_samples, variable_params
from .home_summary import METRIC_KEYWORDS, _metric_name, _split_unit, bo_objective


_METRICS = {
    "效率": "效率", "eff": "效率", "efficiency": "效率", "电子效率": "电子效率",
    "功率": "功率", "power": "功率", "输出功率": "输出功率", "output power": "输出功率",
    "频率": "频率", "frequency": "频率", "freq": "频率", "中心频率": "中心频率",
    "频率偏差": "频率偏差", "频率误差": "频率误差", "带宽": "带宽", "bandwidth": "带宽",
    "电压": "电压", "电流": "电流", "增益": "增益", "gain": "增益",
}
_UNITS = {"%", "Hz", "kHz", "MHz", "GHz", "THz", "mW", "W", "kW", "MW", "GW", "TW",
          "dB", "dBm", "V", "kV", "A", "kA", "T", "mm", "cm", "m", "ns", "ms", "s"}
_RAW_NOTE = "未标单位的指标沿用任务原值。"


def _dict(value):
    return value if isinstance(value, dict) else {}


def _finite(n):
    return type(n) in (int, float) and abs(n) <= sys.float_info.max


def _format(value, unit=""):
    suffix = "%" if unit == "%" else f" {unit}" if unit else ""
    return f"{value:.8g}{suffix}"


def _metric(targets, key):
    """Prefer explicit units. Never echo a custom target name or guess power scales."""
    index, target = next(((i, t) for i, t in enumerate(targets, 1) if t.get("name") == key), (0, {}))
    quantity = target.get("quantity")
    if quantity:
        if not isinstance(quantity, str) or quantity not in METRIC_KEYWORDS:
            return f"指标 {index}", ""
        unit = target.get("outputUnit")
        if not isinstance(unit, str) or unit not in UNIT_SCALES[quantity]:
            unit = ""
        return METRIC_KEYWORDS[quantity][0], ("比值" if unit == "1" else unit)
    name, unit = _split_unit(key)
    display = target.get("display")
    if isinstance(display, str) and display.strip():
        display_name, display_unit = _split_unit(display)
        if display_name.casefold() in _METRICS:
            name = display_name
        unit = unit or display_unit
    label = _METRICS.get(name.strip().casefold(), f"指标 {index}" if index else "主目标")
    if unit == "％" or (not unit and label == "效率" and target.get("multiplier") == 100):
        unit = "%"
    return label, unit if unit in _UNITS else ""


def _companions(targets, metrics, primary):
    if not targets:
        targets = [{"name": key} for key in metrics if _split_unit(key)[0].casefold() in _METRICS]
    lines = []
    missing_unit = False
    for target in targets:
        name = target.get("name")
        if not isinstance(name, str) or name == primary or name.startswith("_"):
            continue
        value = metrics.get(name)
        if _finite(value):
            label, unit = _metric(targets, name)
            missing_unit |= not unit
            line = f"{label}  {_format(value, unit)}"
            center = target.get("target_val")
            if target.get("mode") == "target" and _finite(center):
                line += f"（目标 {_format(center, unit)}）"
            lines.append(line)
        if len(lines) == 5:
            break
    return lines, missing_unit


def _confirmations(rows, primary, label, unit, config, ranked):
    """Describe the confirmation phase separately. Its points can have different inputs."""
    total = passed = 0
    values = []
    for row in rows:
        metrics = _dict(row.metrics_json)
        info = _dict(metrics.get("_bo"))
        if info.get("phase") != "confirmation":
            continue
        total += 1
        if row.is_valid and info.get("status") == "feasible":
            passed += 1
            if _finite(metrics.get(primary)):
                values.append(metrics[primary])
    line = f"复核 {total} 点 · 达标 {passed} 点"
    if values:
        low, high = min(values), max(values)
        line += f" · {label} {_format(low, unit)}"
        if high != low:
            line += f"～{_format(high, unit)}"
        if len(values) < passed:
            line += f"（{len(values)} 个读数）"
    elif passed:
        line += " · 缺少主目标读数"
    links = review_links(config, rows)
    old = cross = same = success = unknown = 0
    candidate = next((row for _, row in ranked if audit_of(row).get("phase") != "reuse"
                      and not audit_of(row).get("reuse")), None)
    for row in rows:
        if audit_of(row).get("phase") != "confirmation":
            continue
        link = links.get(row.id, {})
        if link.get("复核阶段") == "此前":
            old += 1
        elif link.get("同参数复核") is None:
            unknown += 1
        elif candidate is not None and link.get("候选点号") == candidate.gen_index and link["同参数复核"]:
            same += 1
            success += int(bool(row.is_valid and audit_of(row).get("status") == "feasible"))
        else:
            cross += 1
    lines = ["全任务累计（含历次及交叉复核）", line]
    if candidate is not None:
        current = f"本轮候选第 {candidate.gen_index} 点"
        if ranked[0][1].id != candidate.id:
            current += "（与历史复验最优点不同）"
        lines.append(current + (f" · 同参数复核 {same} 点，达标 {success} 点" if same else " · 暂无可确认的同参数复核"))
    if old or cross or unknown:
        lines.append(f"此前复核 {old} 点 · 本轮其他候选或交叉复核 {cross} 点 · 关联未知 {unknown} 点")
    return "\n".join(lines)


def _parameters(task, config, params):
    # Match the desktop variable order. Only built-in physical roles can supply labels.
    if task.id.startswith("nn_"):
        names = config.get("param_names") or []
    else:
        names = [p["name"] for p in variable_params(task)]
    bo = _dict(_dict(config.get("algo")).get("bo"))
    try:
        _, roles = parameter_roles(bo, names)
    except (ValueError, TypeError, AttributeError):
        roles = {}
    labels = {name: ROLE_LABELS[k] for k, name in roles.items()
              if k in ROLE_LABELS and isinstance(name, str)}
    values = [(i, name) for i, name in enumerate(names, 1)
              if isinstance(name, str) and _finite(params.get(name))]
    if not values:
        return ["未找到该点可显示的数值变量。"]
    lines = ["按变量顺序列出，单位同任务设置"]
    for i, name in values[:10]:
        label = labels.get(name, "变量")
        lines.append(f"{i}. {label}  {_format(params[name])}")
    if len(values) > 10:
        lines.append(f"另有 {len(values) - 10} 个变量，请在电脑端查看。")
    return lines


def _position(row, step_name):
    step = row.ind_index if step_name == "组" else row.gen_index
    suffix = f" · 个体 {row.ind_index}" if step_name in ("代", "批") else ""
    return f"第 {step} {step_name}{suffix}"


def _trend(ranked, unit, step_name, minimize):
    """Reduce to a chronological running best at each *comparable* step."""
    # rank_samples already orders by merit, so the first row in each generation wins.
    by_step = {}
    for value, row in ranked:
        step = row.ind_index if step_name == "组" else row.gen_index
        by_step.setdefault(step, value)
    running = []
    for step, value in sorted(by_step.items()):
        if running:
            value = (min if minimize else max)(running[-1][1], value)
        running.append((step, value))
    if len(running) == 1:
        step, value = running[0]
        return [f"第 {step} {step_name}  {_format(value, unit)}", "仅有一个可比记录，暂无法判断趋势。"]
    first, last = running[0][1], running[-1][1]
    lines = [f"首个可比值 {_format(first, unit)} → 当前最优 {_format(last, unit)}"]
    if first == last:
        lines.append("最优值尚未改善。")
    elif math.isfinite(last - first):
        delta = _format(abs(last - first), "个百分点" if unit == "%" else unit)
        lines.append(("累计降低 " if minimize else "累计提高 ") + delta)
    lines.append(f"最近可比较的 {min(5, len(running))} {step_name} · 累计最优")
    lines.extend(f"第 {i} {step_name}  {_format(v, unit)}" for i, v in running[-5:])
    return lines


def render_result(db, task, query: str, *, capture=None) -> str:
    """Only persisted samples belonging to this task may contribute to a reply."""
    try:
        return _render(db, task, query, capture=capture)
    except (KeyError, AttributeError, TypeError, OverflowError):
        # Malformed JSON shapes in older archives cannot establish a reliable ranking.
        return "任务配置或读数格式异常，暂无法比较。请在电脑端检查任务记录。"


def _render(db, task, query, *, capture=None):
    config = _dict(task.config_json)
    sweep = task.id.startswith("sweep_")
    nn = task.id.startswith("nn_")
    algo = _dict(config.get("algo"))
    kind = algo.get("type")
    bo = not (sweep or nn) and isinstance(kind, str) and kind in COLD_BO_TYPES
    step_name = "组" if sweep else "点" if bo else "批" if kind == "BO" else "代"
    online = _dict(config.get("online"))
    if nn and online.get("enable") is not True:
        return "未确认有在线仿真验证。预测值不参与结果排名。"
    targets = [t for t in (online if nn else config).get("targetsList") or [] if isinstance(t, dict)]
    primary, minimize = None, False
    if bo:
        primary, minimize = bo_objective(config)
        configured = _dict(algo.get("bo")).get("objective")
        if not isinstance(primary, str) or not primary or (configured and primary != configured):
            return "任务未记录有效主目标，无法确定比较方向，暂无法比较。"
    elif sweep:
        primary = _metric_name(config, "efficiency") if targets else "效率"

    # Score-based runs can contain many thousands of rows. Load metrics only for
    # the winner. Never rank by a model prediction or read waveforms or logs.
    metrics = Individual.metrics_json if bo or sweep else literal(None).label("metrics_json")
    rows = db.query(Individual.id, Individual.gen_index, Individual.ind_index, Individual.score,
                    Individual.is_valid, metrics, Individual.params_json if bo and query == "best" else literal(None).label("params_json")).filter(Individual.task_id == task.id).all()
    if not rows:
        return "暂无已保存的仿真验证点。" if nn else "尚无已保存的仿真结果。"
    indexed = [r for r in rows if type(r.gen_index) is int and type(r.ind_index) is int]
    ranked, feasible = rank_samples(task, indexed)
    label, unit = _metric(targets, primary) if primary else ("综合分", "")
    confirmation = _confirmations(rows, primary, label, unit, config, ranked) if bo and query == "best" else ""
    # The shared lookup also matches "effective..." and "效率损失". Neither
    # establishes that maximizing this column is a useful sweep comparison.
    if sweep and primary:
        label = "效率"
    if not ranked:
        if bo:
            lines = [f"已记录 {len(rows)} 点，其中 {len(feasible)} 点可行。暂无可排名的主目标读数，复核点不参评。"]
            if confirmation:
                lines.append(confirmation)
                if not unit and feasible:
                    lines.append(_RAW_NOTE)
            return "\n".join(lines)
        if sweep:
            valid = [r for r in rows if r.is_valid and type(r.ind_index) is int]
            if valid:
                latest = max(valid, key=lambda r: r.ind_index)
                extra, missing_unit = _companions(targets, display_metrics(config, latest.metrics_json), None)
                if missing_unit:
                    extra.append(_RAW_NOTE)
                return "\n".join(["未找到可比较的效率，无法判定扫参最优组。",
                                  f"最近有效记录 · 第 {latest.ind_index} 组", *extra])
        return f"已记录 {len(rows)} 条，暂无有效且可排序的仿真结果。"

    best, winner = ranked[0]
    if capture and query in ("best", "params"):
        capture(winner)
    direction = "越小越好" if minimize else "越大越好"
    summary = f"{label}  {_format(best, unit)}（{direction}）"
    if bo:
        count = f"共 {len(rows)} 点 · 可行 {len(feasible)} 点 · 排名 {len(ranked)} 点（不含复核）"
    else:
        noun = "扫参组" if sweep else "仿真验证样本" if nn else "仿真样本"
        count = f"可比较的{noun} {len(ranked)}/{len(rows)}"
    if query == "trend":
        lines = [f"累计最优 · {label}（{direction}）", count, *_trend(ranked, unit, step_name, minimize)]
    else:
        title = "最优参数" if query == "params" else "最优结果"
        if sweep:
            title = f"{label}最高组" + ("参数" if query == "params" else "")
        lines = [f"{title} · {_position(winner, step_name)}", summary, count]
        selected = (Individual.task_id == task.id, Individual.id == winner.id)
        if query == "params":
            params = db.query(Individual.params_json).filter(*selected).scalar()
            lines.extend(_parameters(task, config, _dict(params)))
        else:
            values = winner.metrics_json if primary else db.query(Individual.metrics_json).filter(*selected).scalar()
            extra, missing_unit = _companions(targets, display_metrics(online if nn else config, values), primary)
            lines.extend(extra)
            if confirmation:
                lines.append(confirmation)
            if missing_unit or (primary and not unit):
                lines.append(_RAW_NOTE)
    if nn:
        lines.append("仅比较在线仿真验证点，排除模型预测。")
    return "\n".join(lines)
