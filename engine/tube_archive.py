"""同一源工程历史记录构成的工作比统计和局部回归方向，仅供大模型参考。

归档实测不足时不注入工作比建议。跨管对照实验须显式选择参考管。
"""
from contextlib import closing
import json
import re
import sqlite3

import numpy as np

from project_config import get_db_path
from .archived_slopes import _same_setup, matching_metric
from .bo_cold import UNIT_SCALES, number, ratio_conflict
from .tube_describe import valid_v_bh

MIN_POINTS_WINDOW = 100
MIN_POINTS_REGRESSION = 50
ALIVE_EFF = 5.0  # 只定义归档统计的计数口径。引擎的可行门槛另算。
_METRICS = {"eff": {"效率", "efficiency", "eff", "电子效率"},
            "pw": {"功率", "输出功率", "power", "output power"},
            "cur": {"电流", "current"}}
_QUANTITIES = {"eff": "efficiency", "pw": "power", "cur": "current"}
_SCALES = {"eff": {u: factor / UNIT_SCALES["efficiency"]["%"] for u, factor in UNIT_SCALES["efficiency"].items()},
           "pw": {u: factor / UNIT_SCALES["power"]["GW"] for u, factor in UNIT_SCALES["power"].items()},
           "cur": {"A": 1.0, "kA": 1000.0}}


def metric_definition(policy, key):
    """识别名称和转成 %、GW、A 的倍率。不从数值大小或前缀猜测物理量。"""
    declared, options = {}, {}
    for name, target in policy.targets.items():
        if target.get("quantity"):
            if target["quantity"] == _QUANTITIES[key]:
                # metrics 已乘过 multiplier，按目标的输出单位转至归档单位。
                declared[name] = _SCALES[key].get(str(target.get("outputUnit") or ""))
            continue
        match = re.fullmatch(r"\s*(.*?)(?:\s*[\[（(]([^\]）)]+)[\]）)])?\s*", name)
        if not match or match[1].strip().casefold() not in _METRICS[key]:
            continue
        unit = str(target.get("outputUnit") or target.get("unit") or match[2] or "").strip()
        unit = {"％": "%", "ratio": "1", "KW": "kW"}.get(unit, unit)
        scale = _SCALES[key].get(unit)
        if not unit:
            # 旧版内置模板的效率按小数 × 100，功率按 W × 1e-6 或 1e-9。
            multiplier = number(target.get("multiplier"))
            if key == "eff" and multiplier == 100:
                scale = 1.0
            elif key == "pw":
                scale = {1e-6: 1e-3, 1e-9: 1.0}.get(multiplier)
        options[name] = scale
    if policy.objective in declared:
        return policy.objective, declared[policy.objective]
    if policy.objective in options:
        return policy.objective, options[policy.objective]
    options = declared or options
    return next(iter(options.items())) if len(options) == 1 else (None, None)


def load_points(policy, task_ids, info):
    """归档统一到效率 %、功率 GW、频率 GHz。不能确认口径的列留空，不用值域猜单位。"""
    db_path = get_db_path()
    eff_name, eff_scale = metric_definition(policy, "eff")
    power_name, power_scale = metric_definition(policy, "pw")
    freq_name = policy.frequency
    if not db_path.is_file() or not eff_scale or not freq_name or ratio_conflict(policy, info):
        return []
    seen, rows = set(), []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for tid in task_ids:
            try:
                cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0])
                if not _same_setup(cfg, policy):
                    continue
                targets = {t["name"]: t for t in cfg["targetsList"]}
                matched = {k for k in (eff_name, freq_name, power_name)
                           if k and matching_metric(targets.get(k), policy.targets.get(k))}
            except (TypeError, KeyError, AttributeError, ValueError, OverflowError, sqlite3.Error):
                continue
            if not {eff_name, freq_name} <= matched:
                continue
            for pj, mj in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=? ORDER BY rowid", (tid,)):
                try:
                    p, metrics = json.loads(pj), json.loads(mj)
                except (TypeError, ValueError):
                    continue
                if not isinstance(p, dict) or not isinstance(metrics, dict):
                    continue
                attempt = metrics.get("_bo") or {}
                if (not isinstance(attempt, dict) or attempt.get("error") or "error" in metrics
                        or attempt.get("status") == "solve_error"):
                    continue
                key = tuple(number(p.get(n)) for n in policy.names)
                if None in key or key in seen:
                    continue
                eff = number(metrics.get(eff_name))
                f = policy.frequency_to_ghz(number(metrics.get(freq_name)))
                if eff is None or not 0 <= eff * eff_scale <= 100 or f is None or f <= 0:
                    continue
                eff *= eff_scale
                pw = number(metrics.get(power_name)) if power_name in matched and power_scale else None
                if pw is not None:
                    pw *= power_scale
                x = (np.asarray(key) - policy.low) / policy.width
                full = {**policy.fixed, **dict(zip(policy.names, key))}
                if policy.centered_slot:
                    full[policy.slot_start] = policy.slot_sum - full[policy.slot_end]
                if any(k in p and (number(p[k]) is None or not np.isclose(float(p[k]), full[k],
                                                                           rtol=1e-10, atol=1e-12))
                       for k in policy.fixed):
                    continue
                # 不以某一管型的功率/电流关系筛样。电流方向、电效率与总效率的定义可能不同。
                fluc = number(metrics.get(eff_name + "_fluc_rel"))
                alive = eff >= ALIVE_EFF
                # 同一张分档表统一参考频率。不能根据被统计的效率切换分档依据。
                wr = wr_of(full, None, info, policy)
                if wr is None:
                    continue
                seen.add(key)
                rows.append({"p": full, "x": x.tolist(), "eff": eff, "pw": pw, "f": f, "fluc": fluc,
                             "task": tid, "alive": alive, "wr": wr})
    return rows


def _reference_ghz(policy):
    wr = (getattr(policy, "physics", None) or {}).get("workingRatio") or {}
    if wr.get("f0") is not None:
        return wr["f0"]
    return policy.frequency_to_ghz(policy.target_centers.get(policy.frequency))


def wr_of(full, f_ghz, info, policy):
    """工作比使用各点自己的几何、电压及磁场。未指定频率时取统一参考值。"""
    if (not info or ratio_conflict(policy, info) or not info.get("n") or info["n"] % 2
            or (policy.cavities and policy.cavities != info["n"])):
        return None
    voltage = full.get(policy.roles["voltage"])
    if f_ghz is None:
        f_ghz = _reference_ghz(policy)
    r_a = full.get(policy.roles["anode_inner_radius"], full.get(info.get("r_tip_expr"), info.get("r_tip")))
    r_c = full.get(policy.roles["cathode_radius"], info.get("cathode_r"))
    field = full.get(policy.roles["magnetic_field"], info.get("b"))
    threshold = valid_v_bh(f_ghz, r_a, r_c, field, int(info["n"]) // 2)
    if threshold is None or voltage is None or voltage <= 0:
        return None
    return voltage / 1000 / threshold


BINS = ((0, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.3), (1.3, float("inf")))


def _bin_stats(rows, band=None):
    """按工作比分档。带内比例以本次任务的频率约束为准，未记录波动时不推断稳定性。"""
    out = []
    for lo, hi in BINS:
        sel = [r for r in rows if lo <= r["wr"] < hi]
        alive = [r for r in sel if r["alive"]]
        if not sel:
            continue
        in_band = [r for r in alive if band and band[0] <= r["f"] <= band[1]]
        pws = [r["pw"] for r in alive if r["pw"] is not None]
        out.append({"lo": lo, "hi": hi, "n": len(sel), "alive": len(alive),
                    "eff": float(np.median([r["eff"] for r in alive])) if alive else None,
                    "pw": float(np.median(pws)) if pws else None, "n_pw": len(pws),
                    "inband": len(in_band) if band else None})
    return out


def _interval(lo, hi):
    return f"[{lo:g}, {hi:g})" if np.isfinite(hi) else f"≥{lo:g}"


def _fmt_bin(s):
    text = f"{_interval(s['lo'], s['hi'])}：效率过筛 {s['alive']}/{s['n']}"
    if s["eff"] is not None:
        text += f"，过筛者效率中位数 {s['eff']:.1f}%"
    if s["pw"] is not None:
        text += f"，其中有功率记录的 {s['n_pw']} 点功率中位数 {s['pw']:.4g} GW"
    if s["inband"] is not None:
        text += f"，过筛且频率带内 {s['inband']}/{s['n']}"
    return text


def window_text(stats, label):
    """分档只作描述统计。各档过筛后样本数悬殊，不向模型推荐最大中位数所在档。"""
    head = (f"工作比窗口（{label}）。工作比 = 电压幅值 ÷ π 模 Buneman-Hartree 参考电压，按各点几何和磁场计算。"
            f"过筛仅指效率 ≥ {ALIVE_EFF:g}%，分母为该档全部入表点。")
    body = "；".join(_fmt_bin(s) for s in stats) + "。"
    tip = "优化采样有选择偏差，过筛不能证明起振、稳态、模式或可行性。不得据此排除其他工作比或认定最优区间。"
    return head + body + tip


# 仅供显式指定来源的跨管对照。复算口径见 reports/knowledge-audit/归档与提示复核.md。
CROSS_TUBE_HEAD = ("工作比窗口（来自别的管子的归档统计，用户指定的跨管对照）。工作比 = 电压幅值 ÷ π 模 Buneman-Hartree 参考电压，"
                   "各组按固定参考频率及各点几何、磁场分档。下列为效率 ≥5% 点数/本档去重点数，括号内为过筛者效率中位数。")
CROSS_TUBE_STATS = {
    "c12": "12 腔 C 波段（179 点，sim_05e94516e81e，5.8 GHz）：[0, 0.9) 2/4（68.3%），[0.9, 1) 68/79（65.6%），"
           "[1, 1.1) 57/77（54.3%），[1.1, 1.2) 11/18（28.2%），[1.2, 1.3) 0/1，≥1.3 无样本",
    "c10": "C 波段（按 10 腔假设，903 点，sim_140576，5.8 GHz）：[0, 0.9) 11/40（21.7%），[0.9, 1) 61/96（43.2%），"
           "[1, 1.1) 153/186（38.2%），[1.1, 1.2) 280/335（32.3%），[1.2, 1.3) 124/158（19.1%），≥1.3 36/88（9.3%）",
    "aco_fr": "6 腔 S 波段 ACO FR（161 点，sim_106444，2.45 GHz）：[0, 0.9) 3/16（9.2%），[0.9, 1) 11/18（27.2%），"
              "[1, 1.1) 5/8（27.2%），[1.1, 1.2) 20/21（15.8%），[1.2, 1.3) 32/35（47.9%），≥1.3 25/63（6.0%）",
}
CROSS_TUBE_TAIL = "每组只取一个历史 GA 任务，采样有选择偏差，参考频率不指示实际模式。过筛比例不能代表起振概率或可行率，不得据此排除本管方案。"
CROSS_TUBE_TEXT = CROSS_TUBE_HEAD + "；".join(CROSS_TUBE_STATS.values()) + "。" + CROSS_TUBE_TAIL


def cross_tube_options():
    """仅列出提示词能引用的对照组。保留来源、频率及腔数假设，供界面核对。"""
    return [{"value": key, "label": text.partition("：")[0]} for key, text in CROSS_TUBE_STATS.items()]


def cross_tube_window_text(tubes=None):
    """仅返回明确指定的对照管型，不读任何归档。"""
    if not isinstance(tubes, (list, tuple)):
        return ""
    keys = [k for k in tubes if isinstance(k, str) and k in CROSS_TUBE_STATS]
    if not keys:
        return ""
    return CROSS_TUBE_HEAD + "；".join(CROSS_TUBE_STATS[k] for k in keys) + "。" + CROSS_TUBE_TAIL


def working_ratio_window_text(policy, project_path, info, tubes=None):
    """本管归档不足时不提供统计，避免自动向新管型注入其他器件的经验数字。
    tubes 给定时只返回这几根别的管子的跨管统计，完全不碰归档（先验来源 = 别的管子的试验用）。"""
    if ratio_conflict(policy, info):
        return ""
    if tubes is not None:
        return cross_tube_window_text(tubes)
    from .archived_slopes import matching_tasks
    try:
        pts = load_points(policy, [t for t, _ in matching_tasks(policy, project_path)], info)
        if len(pts) >= MIN_POINTS_WINDOW:
            limit = next((b for b in policy.limits if b.metric == policy.frequency), None)
            band = (policy.frequency_to_ghz(limit.low), policy.frequency_to_ghz(limit.high)) if limit else None
            return window_text(_bin_stats(pts, band), f"本管归档 {len(pts)} 个去重设计，统一参考频率 {_reference_ghz(policy):.12g} GHz")
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError, KeyError):
        pass
    return ""


def regression_slopes(policy, project_path, info, bandwidth=0.4, cutoff=0.8):
    """归档方向表：基线附近核加权局部回归（归一化坐标。频率限于通过效率筛选的点，效率和功率保留原读数）。
    有效点数不足 MIN_POINTS_REGRESSION 或缺指标时返回 None（调用方按没有方向表处理）。"""
    from .archived_slopes import matching_tasks
    pts = load_points(policy, [t for t, _ in matching_tasks(policy, project_path)], info)
    if len(pts) < MIN_POINTS_REGRESSION:
        return None
    X = np.array([q["x"] for q in pts]); x0 = np.array(policy.anchor)
    d = np.sqrt(((X - x0) ** 2).sum(1))
    w = np.where(d <= cutoff, np.exp(-(d / bandwidth) ** 2), 0.0)
    if w.sum() < MIN_POINTS_REGRESSION:
        return None
    metrics = [("f", policy.frequency), ("eff", metric_definition(policy, "eff")[0]),
               ("pw", metric_definition(policy, "pw")[0])]
    slopes, counts = {}, {}
    for key, name in metrics:
        if not any(q[key] is not None for q in pts):
            continue
        if name is None:
            continue
        use = (w > 0) & np.array([(q[key] is not None) and (q["alive"] if key == "f" else True) for q in pts])
        if use.sum() < max(10, len(policy.names) + 1):
            continue
        y = np.array([q[key] if q[key] is not None else 0.0 for q in pts])
        A = np.hstack([X - x0, np.ones((len(X), 1))])
        sw = np.sqrt(w[use])
        beta, _, rank, _ = np.linalg.lstsq(A[use] * sw[:, None], y[use] * sw, rcond=None)
        if rank < A.shape[1]:
            continue  # 变量共线或缺少变化，局部数据不足以识别各自的方向。
        slopes[name] = {n: float(beta[i] / policy.width[i]) for i, n in enumerate(policy.names)}
        counts[name] = int(use.sum())
    if not slopes:
        return None
    strong = w >= 0.1 * w.max()
    ranges = {n: (float(policy.low[i] + np.percentile(X[strong, i], 5) * policy.width[i]),
                  float(policy.low[i] + np.percentile(X[strong, i], 95) * policy.width[i])) for i, n in enumerate(policy.names)}
    return {"task": f"本管归档 {len(pts)} 个去重设计", "method": "regression", "names": list(policy.names),
            "n_axis": int(np.count_nonzero(w)), "counts": counts, "eff_filter": ALIVE_EFF,
            "slopes": slopes, "ranges": ranges, "fixed_diff": {}}
