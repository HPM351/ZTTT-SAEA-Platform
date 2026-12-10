"""同一根管子的归档：给三件套提供两样不依赖轴向实验的东西（12-03 定稿，依据见 三件套开局定档_v0.3.1.md）。

1. 工作比窗口（working_ratio_window_text）：按本管归档点统计“起振率 / 效率中位 / 功率中位 按工作比分档”，放进管型节。
   工作比是三根管（12 腔 C 波段、6 腔 S 波段 ACO FR、10 腔 C 波段）上都成立的规律，但规律库按变量名匹配，
   阴极固定的管子载入不了 L008，所以这条不再经过规律库。本管归档不足 100 点时给三根管的跨管统计。
2. 归档方向表（regression_slopes）：没有轴向实验的管子，用归档点在基线附近的核加权局部回归当方向表。
   只进提示词，不进 GP 的核先验（回归是观察性的，变量之间相关）。

归档点口径：效率 0–100；功率按任务判断单位（GW 或 MW）；去重。阈值按各点自己的频率、阴极半径、磁场、阳极内半径算。
"""
import json
import sqlite3
from pathlib import Path

import numpy as np

from project_config import get_db_path
from .tube_describe import v_bh

ROOT = Path(__file__).resolve().parents[1]
MIN_POINTS_WINDOW = 100
MIN_POINTS_REGRESSION = 50
ALIVE_EFF = 5.0          # 起振：效率 ≥ 5%（与归档统计一致；引擎的可行门槛另算）


def _pick(metrics, prefixes):
    """按前缀取指标值，跳过波动、杂模比、曲线这类派生键；取名字最短的那个（“效率”优先于“效率 (%)”）。"""
    best = None
    for key, value in metrics.items():
        if any(s in key for s in ("fluc", "side", "curve", "波形", "mainmode", "Mainmode")):
            continue
        if any(key.startswith(p) for p in prefixes) and isinstance(value, (int, float)) and (best is None or len(key) < len(best[0])):
            best = (key, value)
    return None if best is None else best[1]


def _normalise(rows):
    """同一任务里的点统一单位：效率全小于 1.5 的是小数 → 百分数；起振者（统一后效率 ≥ 2%）功率中位大于 50 的是 MW → GW。"""
    effs = [r["eff"] for r in rows if r["eff"] is not None]
    frac = bool(effs) and max(effs) < 1.5
    for r in rows:
        if r["eff"] is not None and frac:
            r["eff"] *= 100
    pws = sorted(r["pw"] for r in rows if r["pw"] is not None and r["eff"] is not None and r["eff"] >= 2)
    mw = bool(pws) and pws[len(pws) // 2] > 50
    for r in rows:
        if r["pw"] is not None and mw:
            r["pw"] /= 1000
    return rows


def load_points(policy, task_ids, info):
    """这些任务（同一根管子）的归档点 → [{"p": 全部参数（变量 + 固定）, "x": 归一化, "eff", "pw", "f", "fluc", "alive", "stable", "wr"}]。
    info 是 tube_describe.describe 的 params（r_tip、r_tip_expr、n、cathode_r、cathode_variable），阈值用它算。
    口径：效率 0–100%（统一成百分数）、功率统一成 GW、去重；有电流记录的再要求 功率 ≈ 效率 × Va × 电流（相差 2 倍以内），
    旧提取方式留下的垃圾点（效率 > 100%、功率几十 GW）靠这两条去掉。"""
    db_path = get_db_path()
    if not db_path.is_file():
        return []
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    seen, rows = set(), []
    for tid in task_ids:
        try:
            cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0] or "{}")
        except (TypeError, sqlite3.Error):
            continue
        fixed = {p["name"]: p.get("val") for p in cfg.get("paramsList") or [] if not p.get("opt", True)}
        task_rows = []
        for pj, mj in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=? ORDER BY rowid", (tid,)):
            try:
                p, m = json.loads(pj), json.loads(mj)
            except (TypeError, ValueError):
                continue
            if not isinstance(m, dict) or any(n not in p for n in policy.names):
                continue
            eff, pw, f = _pick(m, ("效率", "Efficiency", "eff")), _pick(m, ("功率", "Power", "power")), _pick(m, ("频率", "Frequency", "freq"))
            if eff is None or f is None:
                continue
            full = {**fixed, **{n: float(p[n]) for n in policy.names}}
            key = tuple(round(full[n], 4) for n in policy.names)
            if key in seen:
                continue
            seen.add(key)
            fluc = m.get("效率_fluc_rel") if m.get("效率_fluc_rel") is not None else m.get("Efficiency_fluc_rel")
            va_name = policy.roles["voltage"]
            task_rows.append({"p": full, "x": ((np.array([full[n] for n in policy.names]) - policy.low) / policy.width).tolist(),
                              "eff": float(eff), "pw": None if pw is None else float(pw), "f": float(f), "fluc": fluc, "task": tid,
                              "cur": _pick(m, ("电流", "current", "Current")), "va": float(p.get(va_name, full.get(va_name, 0)) or 0)})
        _normalise(task_rows)
        for r in task_rows:
            if not 0 <= r["eff"] <= 100:
                continue
            if r["cur"] and r["eff"] > 0 and r["pw"] is not None and r["va"]:
                if not 0.5 <= r["pw"] * 1e9 / (r["eff"] / 100 * r["va"] * r["cur"]) <= 2:
                    continue
            r.pop("cur", None); r.pop("va", None)
            rows.append(r)
    db.close()
    for r in rows:
        r["alive"] = r["eff"] >= ALIVE_EFF
        r["stable"] = bool(r["alive"] and (r["fluc"] is None or r["fluc"] <= 0.2))
        r["wr"] = wr_of(r["p"], max(r["f"], 0.5) if r["alive"] else None, info, policy)
    return [r for r in rows if r["wr"] is not None]


def wr_of(full, f_ghz, info, policy):
    """一个设计的工作比。f 为 None 时按频率目标的中心算；磁场 / 阴极 / 阳极内半径是变量时取设计自己的值。"""
    va_name, rc_name, b_name = policy.roles["voltage"], policy.roles["cathode_radius"], policy.roles["magnetic_field"]
    if not info or not info.get("n") or va_name not in full:
        return None
    if not f_ghz:
        target = next((t["name"] for t in policy.targets.values() if t.get("mode") == "target"), None)
        f_ghz = policy.target_centers.get(target) if target else None
    if not f_ghz:
        return None
    r_a = full.get(info.get("r_tip_expr")) if info.get("r_tip_expr") in full else (
        full.get(policy.roles["anode_inner_radius"], info.get("r_tip")))
    r_c = full.get(rc_name) if info.get("cathode_variable") else info.get("cathode_r")
    b = full.get(b_name)                      # 磁场：变量或固定参数都在 full 里
    if not r_a or not r_c or not b:
        return None
    return full[va_name] / 1e3 / v_bh(f_ghz, r_a, r_c, b, int(info["n"]) // 2)


BINS = ((0, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.3), (1.3, 99))


def _bin_stats(rows, band=None):
    """按工作比分档：点数、起振率、起振者效率中位、起振者功率中位（band = (低, 高) 时再加带内稳定比例）。"""
    out = []
    for lo, hi in BINS:
        sel = [r for r in rows if lo <= r["wr"] < hi]
        alive = [r for r in sel if r["alive"]]
        if not sel:
            continue
        stable_in = [r for r in alive if r["stable"] and band and band[0] <= r["f"] <= band[1]]
        pws = [r["pw"] for r in alive if r["pw"] is not None]
        out.append({"lo": lo, "hi": hi, "n": len(sel), "alive": len(alive),
                    "eff": float(np.median([r["eff"] for r in alive])) if alive else None,
                    "pw": float(np.median(pws)) if pws else None,
                    "inband": (len(stable_in) / len(sel)) if band else None})
    return out


def _fmt_bin(s):
    text = f"{s['lo']:g}–{s['hi'] if s['hi'] < 99 else '以上'}：{s['n']} 个点里起振 {100 * s['alive'] / max(s['n'], 1):.0f}%"
    if s["eff"] is not None:
        text += f"，起振者效率中位 {s['eff']:.0f}%"
    if s["pw"] is not None:
        text += f"，功率中位 {s['pw']:.2f} GW"
    if s["inband"] is not None:
        text += f"，稳定带内 {100 * s['inband']:.0f}%"
    return text


def window_text(stats, label):
    """分档统计 → 提示词里的一段。效率峰值所在的档单独点出来，让 LLM 知道目标区间。"""
    best = max((s for s in stats if s["eff"] is not None), key=lambda s: s["eff"], default=None)
    head = (f"工作比窗口（{label}；工作比 = Va ÷ π 模 Buneman-Hartree 阈值，阈值按各点自己的频率、阴极半径、磁场、阳极内半径算）：")
    body = "；".join(_fmt_bin(s) for s in stats) + "。"
    tip = (f"效率峰值在 {best['lo']:g}–{best['hi'] if best['hi'] < 99 else '以上'}（{best['eff']:.0f}%）" if best else "") + \
          "。给设计时按它自己的频率、磁场、阴极半径算工作比，落在效率峰值所在的那一档附近；功率随工作比上升，代价是起振率下降。" + \
          "窗口两端（不到 0.9 或超过 1.3）大多是死的，但边界附近的点是否起振还取决于几何，不要只凭工作比判死。"
    return head + body + tip


# 三根管都算过的跨管统计（12-03，口径同 load_points：干净点、去重、死点按目标频率算阈值）：
# 没有本管归档时给这一段。按管子拆开，调用方可以只取其中几根（先验来源 = 别的管子时，本管的那一条不能给）。
CROSS_TUBE_HEAD = ("工作比窗口（来自别的管子的归档统计，本管没有归档）：工作比 = Va ÷ π 模 Buneman-Hartree 阈值，"
                   "阈值按设计自己的频率、阴极半径、磁场、阳极内半径算（没起振的按目标频率算）。按工作比分档的 起振率 / 起振者效率中位：")
CROSS_TUBE_STATS = {
    "c12": "12 腔 C 波段（500 点）：0.9–1.0 81% / 56%，1.0–1.1 78% / 53%，1.1–1.2 69% / 45%，1.2–1.3 58% / 33%，1.3 以上 3 个点全死",
    "c10": "10 腔 C 波段（1,035 点）：0.9–1.0 57% / 37%，1.0–1.1 82% / 41%，1.1–1.2 80% / 34%，1.2–1.3 78% / 22%，1.3 以上 49% / 10%",
    "aco_fr": "6 腔 S 波段 ACO FR（159 点）：0.9–1.0 76% / 29%，1.0–1.1 100% / 48%，1.1–1.2 96% / 14%，1.2–1.3 82% / 10%，1.3 以上 31% / 6%",
}
CROSS_TUBE_TAIL = ("这些管子一致：低于 0.9 不起振或很弱，效率峰值在 0.9–1.1，功率随工作比上升而起振率下降，1.3 以上大多不起振。"
                   "给设计时按它自己的值算工作比，目标落在 1.0–1.1；边界附近的点是否起振还取决于几何，不要只凭工作比判死。")
CROSS_TUBE_TEXT = CROSS_TUBE_HEAD + "；".join(CROSS_TUBE_STATS[k] for k in ("c12", "c10", "aco_fr")) + "。" + CROSS_TUBE_TAIL


def cross_tube_window_text(tubes=None):
    """跨管统计文本。tubes 是 CROSS_TUBE_STATS 的键列表，只取这几根管子；不给或为空则三根都给。
    不读任何归档。"""
    keys = [k for k in (tubes or list(CROSS_TUBE_STATS)) if k in CROSS_TUBE_STATS]
    if not keys:
        return ""
    return CROSS_TUBE_HEAD + "；".join(CROSS_TUBE_STATS[k] for k in keys) + "。" + CROSS_TUBE_TAIL


def working_ratio_window_text(policy, project_path, info, tubes=None):
    """本管归档够多就按本管统计，否则给跨管统计。读不到归档时也返回跨管统计，不让任务死在这里。
    tubes 给定时只返回这几根别的管子的跨管统计，完全不碰归档（先验来源 = 别的管子的试验用）。"""
    if tubes:
        return cross_tube_window_text(tubes)
    from .archived_slopes import matching_tasks
    try:
        pts = load_points(policy, [t for t, _ in matching_tasks(policy, project_path)], info)
        if len(pts) >= MIN_POINTS_WINDOW:
            target = next((t["name"] for t in policy.targets.values() if t.get("mode") == "target"), None)
            band = (policy.target_centers.get(target) - 0.2, policy.target_centers.get(target) + 0.2) if target and target in policy.target_centers else None
            return window_text(_bin_stats(pts, band), f"本管归档 {len(pts)} 个独立实测点")
    except Exception:  # noqa: BLE001 归档读不了就退回跨管统计
        pass
    return CROSS_TUBE_TEXT


def regression_slopes(policy, project_path, info, bandwidth=0.4, cutoff=0.8):
    """归档方向表：基线附近核加权局部回归（归一化坐标；频率只用起振点，效率和功率用全部点，死点效率记 0）。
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
    metrics = [("f", ("频率", "Freq", "freq")), ("eff", ("效率", "Eff", "eff")), ("pw", ("功率", "Power", "power"))]
    slopes = {}
    for key, prefixes in metrics:
        if not any(q[key] is not None for q in pts):
            continue
        name = next((t for t in policy.targets if any(t.startswith(p) for p in prefixes)), None)   # 用本任务自己的指标名（“效率”或“效率 (%)”）
        if name is None:
            continue
        use = (w > 0) & np.array([(q[key] is not None) and (q["alive"] if key == "f" else True) for q in pts])
        if use.sum() < 10:
            continue
        y = np.array([q[key] if q[key] is not None else 0.0 for q in pts])
        A = np.hstack([X - x0, np.ones((len(X), 1))])
        sw = np.sqrt(w[use])
        beta = np.linalg.lstsq(A[use] * sw[:, None], y[use] * sw, rcond=None)[0]
        slopes[name] = {n: float(beta[i] / policy.width[i]) for i, n in enumerate(policy.names)}
    if not slopes:
        return None
    strong = w >= 0.1 * w.max()
    ranges = {n: (float(policy.low[i] + np.percentile(X[strong, i], 5) * policy.width[i]),
                  float(policy.low[i] + np.percentile(X[strong, i], 95) * policy.width[i])) for i, n in enumerate(policy.names)}
    return {"task": f"本管归档 {len(pts)} 点在基线附近的核加权局部回归", "method": "regression", "names": list(policy.names),
            "n_axis": int(round(w.sum())), "slopes": slopes, "ranges": ranges, "fixed_diff": {}}
