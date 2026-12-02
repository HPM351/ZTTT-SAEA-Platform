"""规律库与方向表的审查（12-02，用户要求接入优化过程之前最后审查一遍）。只用数据库和归档，不用仿真、不用 LLM。

查的东西：
A. 方向表：来源任务、基准点、按轴向步长归一的效应（箭头按它判），对比物理斜率。
B. 两次 19 点轴向实验并排（带内工作点 sim_908fb5b4e621、带外工作点 sim_fa0e460ce7ab）：每个变量 ±1 步和联合点的效率/功率/频率。
C. 12 腔全部独立实测点：工作比分档（L008）、σ 分档（L006）。
D. 可行簇内的标准化回归斜率与方向表对符号（观察性数据，只用来抓大方向上的矛盾）。
E. 规律库现状与 12 腔任务的载入情况。

用法: .venv/Scripts/python.exe tools/lawlib_audit.py
"""
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import archived_slopes, lawlib  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
import working_ratio_12cav as W  # noqa: E402

TASK = "sim_0b7822db30fa"
AXIAL = (("带内", "sim_908fb5b4e621"), ("带外", "sim_fa0e460ce7ab"))
BAND = (5.72, 5.88)
R_A, BFIELD, N = 21.0, 0.54, 12


def task_config(task_id):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    row = db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()
    db.close()
    return json.loads(row[0])


def task_records(task_id):
    return json.loads((ROOT / "backups" / "bo_runs" / task_id / "summary.json").read_text(encoding="utf-8"))["records"]


def m3(metrics):
    return (W.metric(metrics, "效率", ("fluc",)), W.metric(metrics, "功率", ("fluc",)), W.metric(metrics, "频率"))


def fmt(m):
    return "—" if m is None or m[0] is None else f"{m[0]:5.1f}% / {m[1]:.2f} GW / {m[2]:.3f} GHz"


def section_a(cfg, policy, archived):
    print("## A. 方向表\n")
    source = ColdBO(task_config(archived["task"]))
    diff = {k: (source.fixed[k], policy.fixed[k]) for k in policy.fixed if k in source.fixed and abs(float(source.fixed[k]) - float(policy.fixed[k])) > 1e-9}
    extra = {k: v for k, v in source.fixed.items() if k not in policy.fixed}
    print(f"来源任务 {archived['task']}，{archived['n_axis']} 个轴向记录；基准点指标 {json.dumps(archived['baseline'], ensure_ascii=False)}")
    print("来源任务的固定参数与当前任务：" + ("完全相同" if not diff and not extra else f"不同 {json.dumps(diff, ensure_ascii=False)}；来源任务多出 {json.dumps(extra, ensure_ascii=False) or '无'}"))
    base = task_records(archived["task"])[0]
    print(f"基准点实测：{fmt(m3(base.get('metrics') or {}))}，status={base.get('status')}")
    print("\n| 变量 | 实测范围 | 基准值 | " + " | ".join(f"{m}：斜率/单位、×半步长" for m in archived["slopes"]) + " |")
    print("|---|---|---|" + "---|" * len(archived["slopes"]))
    for i, name in enumerate(policy.names):
        cells = []
        for m, sl in archived["slopes"].items():
            slope = sl.get(name, 0.0)
            cells.append(f"{slope:+.3g} / {archived_slopes._effect(archived, archived['ranges'], m, name):+.3g}")
        lo, hi = archived["ranges"][name]
        print(f"| {name} | {lo:.4g}–{hi:.4g} | {policy.physical(policy.anchor)[name]:.4g} | " + " | ".join(cells) + " |")
    print()
    print(archived_slopes.direction_table_text(archived, policy))
    print()


def section_b(policy):
    print("## B. 两次 19 点轴向实验并排\n")
    for label, task_id in AXIAL:
        cfg = task_config(task_id)
        p = ColdBO(cfg)
        records = task_records(task_id)
        base = records[0]
        bx = base["x"]
        print(f"### {label}工作点 {task_id}：基准 {fmt(m3(base.get('metrics') or {}))}，杂模比 {W.metric(base.get('metrics') or {}, '杂模比') or W.metric(base.get('metrics') or {}, 'side')}，"
              f"{len(records)} 条记录，{sum(1 for r in records if r.get('axis') is not None)} 个轴向")
        print("| 变量 | −1 步 | 基准 | +1 步 | Δ效率(+−) | Δ功率(+−) | Δ频率(+−) |")
        print("|---|---|---|---|---|---|---|")
        for i, name in enumerate(p.names):
            neg = next((r for r in records if r.get("axis") == i and r["x"][i] < bx[i]), None)
            pos = next((r for r in records if r.get("axis") == i and r["x"][i] > bx[i]), None)
            if not neg or not pos:
                print(f"| {name} | 缺 | | 缺 | | | |"); continue
            mn, mb, mp = m3(neg["metrics"]), m3(base["metrics"]), m3(pos["metrics"])
            phys = [p.physical(r["x"])[name] for r in (neg, base, pos)]
            print(f"| {name}（{phys[0]:.4g} / {phys[1]:.4g} / {phys[2]:.4g}） | {fmt(mn)} | {fmt(mb)} | {fmt(mp)} | "
                  f"{mp[0] - mn[0]:+.1f} / {mp[0] - mb[0]:+.1f} | {mp[1] - mn[1]:+.2f} / {mp[1] - mb[1]:+.2f} | {mp[2] - mn[2]:+.3f} / {mp[2] - mb[2]:+.3f} |")
        # 设计好的 4 个联合点（轴向实验的一部分）与之后的搜索点分开列
        for r in records[1:]:
            if r.get("axis") is not None or r.get("index", 0) > 19:
                continue
            phys = p.physical(r["x"])
            delta = ", ".join(f"{n} {phys[n] - p.physical(bx)[n]:+.3g}" for n in p.names if abs(phys[n] - p.physical(bx)[n]) > 1e-9 * abs(p.width[p.names.index(n)]))
            print(f"- 联合点 #{r.get('index')}：{delta} → {fmt(m3(r.get('metrics') or {}))}（status={r.get('status')}）")
        search = [r for r in records[1:] if r.get("axis") is None and r.get("index", 0) > 19]
        if search:
            print(f"- 之后的搜索点 {len(search)} 条（#{search[0].get('index')}–#{search[-1].get('index')}），其中可行 {sum(bool(r.get('feasible')) for r in search)} 条，不逐条列。")
        print()


def load_points(cfg, policy):
    """同一工程、同一组优化变量的全部任务的 individuals（物理参数 + 指标），按物理值去重。"""
    name = Path(cfg["cstPath"]).name
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    tasks = []
    for task_id, config_json in db.execute("SELECT id, config_json FROM tasks ORDER BY rowid"):
        c = json.loads(config_json) if config_json else {}
        if Path(c.get("cstPath") or "").name != name:
            continue
        try:
            other = ColdBO(c)
        except Exception:  # noqa: BLE001
            continue
        if set(other.names) != set(policy.names):
            continue
        tasks.append(task_id)
    pts, total = {}, 0
    for task_id in tasks:
        for p_json, m_json in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (task_id,)):
            p, m = json.loads(p_json), json.loads(m_json)
            if not all(v in p for v in W.VARS):
                continue
            eff, pw, f = m3(m)
            if f is None or eff is None or pw is None:
                continue
            total += 1
            key = tuple(round(p[v], 3) for v in W.VARS)
            pts.setdefault(key, {"p": {v: p[v] for v in W.VARS}, "eff": eff, "freq": f, "power": pw, "task": task_id,
                                 "fluc": W.metric(m, "效率_fluc_rel")})
    db.close()
    return list(pts.values()), total, tasks


def section_c(policy):
    pts, total, tasks = load_points(task_config(TASK), policy)
    print(f"## C. 12 腔全部独立实测点\n\n{len(tasks)} 个任务（{'、'.join(tasks)}），{total} 条记录，去重后 {len(pts)} 个独立物理点。\n")
    for r in pts:
        r["wr"] = W.ratio(R_A, r["p"]["cathode_r"], BFIELD, max(r["freq"], 0.5), N // 2, r["p"]["Va"])
        r["sigma"] = r["p"]["cathode_r"] / R_A
        r["inband"] = BAND[0] <= r["freq"] <= BAND[1]
    print("| 工作比 | 点数 | 起振(≥2%) | 带内 | 效率中位(起振者) | 效率≥20% | 效率≥33.5% | 最高效率 |")
    print("|---|---|---|---|---|---|---|---|")
    for lo, hi in ((0, 0.85), (0.85, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.25), (1.25, 1.3), (1.3, 9)):
        g = [r for r in pts if lo <= r["wr"] < hi]
        alive = [r["eff"] for r in g if r["eff"] >= 2]
        if not g:
            continue
        print(f"| {lo}–{min(hi, 9) if hi < 9 else '∞'} | {len(g)} | {len(alive)} | {sum(r['inband'] for r in g)} | "
              f"{np.median(alive) if alive else float('nan'):.1f}% | {sum(e >= 20 for e in alive)} | {sum(e >= 33.5 for e in alive)} | {max((r['eff'] for r in g), default=float('nan')):.1f}% |")
    print("\n| σ = r_c/r_a | 点数 | 起振 | 效率≥12% | 效率≥20% | 效率≥33.5% | 最高效率 |")
    print("|---|---|---|---|---|---|---|")
    for lo, hi in ((0, 0.45), (0.45, 0.50), (0.50, 0.55), (0.55, 0.58), (0.58, 0.62), (0.62, 1)):
        g = [r for r in pts if lo <= r["sigma"] < hi]
        if not g:
            continue
        print(f"| {lo:.2f}–{hi:.2f} | {len(g)} | {sum(r['eff'] >= 2 for r in g)} | {sum(r['eff'] >= 12 for r in g)} | {sum(r['eff'] >= 20 for r in g)} | "
              f"{sum(r['eff'] >= 33.5 for r in g)} | {max(r['eff'] for r in g):.1f}% |")
    # 窗口外的例外点：工作比 < 0.9 却 ≥ 20% 的、≥ 1.25 还 ≥ 20% 的
    print("\n工作比 < 0.9 但效率 ≥ 20% 的点：")
    for r in sorted((r for r in pts if r["wr"] < 0.9 and r["eff"] >= 20), key=lambda r: -r["eff"]):
        print(f"- {r['eff']:.1f}% / {r['power']:.2f} GW / {r['freq']:.3f} GHz，工作比 {r['wr']:.2f}，σ {r['sigma']:.3f}，腔 {r['p']['anode_cavity_r']:.2f} 缝长 {r['p']['slot_z2']:.1f} 缝角 {r['p']['slot_angle']:.2f} Va {r['p']['Va'] / 1e3:.0f} kV，{r['task']}")
    print("工作比 ≥ 1.25 的起振点：")
    for r in sorted((r for r in pts if r["wr"] >= 1.25 and r["eff"] >= 2), key=lambda r: -r["eff"]):
        print(f"- {r['eff']:.1f}% / {r['power']:.2f} GW / {r['freq']:.3f} GHz，工作比 {r['wr']:.2f}，σ {r['sigma']:.3f}，腔 {r['p']['anode_cavity_r']:.2f} 缝长 {r['p']['slot_z2']:.1f} 缝角 {r['p']['slot_angle']:.2f} Va {r['p']['Va'] / 1e3:.0f} kV，{r['task']}")
    return pts


def section_d(pts, policy, archived):
    print("\n## D. 可行簇内的回归斜率对方向表\n")
    cluster = [r for r in pts if r["inband"] and r["eff"] >= 20]
    print(f"带内且效率 ≥ 20% 的点 {len(cluster)} 个（观察性数据，变量之间相关，只看符号有没有大矛盾）。\n")
    X = np.array([[r["p"][n] for n in policy.names] for r in cluster], float)
    X = (X - X.mean(0)) / X.std(0)
    X1 = np.hstack([X, np.ones((len(X), 1))])
    print("| 变量 | " + " | ".join(f"{m}：簇内 β（标准化）" for m in archived["slopes"]) + " |")
    print("|---|" + "---|" * len(archived["slopes"]))
    for i, name in enumerate(policy.names):
        cells = []
        for m, sl in archived["slopes"].items():
            key = next((k for k in ("效率", "功率", "频率") if m.startswith(k)), None)
            if key is None:
                cells.append("（非效率/功率/频率）"); continue
            y = np.array([{"效率": r["eff"], "功率": r["power"], "频率": r["freq"]}[key] for r in cluster], float)
            beta = np.linalg.lstsq(X1, (y - y.mean()) / y.std(), rcond=None)[0][i]
            same = "同向" if np.sign(beta) == np.sign(sl.get(name, 0.0)) and abs(sl.get(name, 0.0)) > 0 else ("反向" if abs(sl.get(name, 0.0)) > 0 else "—")
            cells.append(f"{beta:+.2f}（{sl.get(name, 0.0):+.3g}，{same}）")
        print(f"| {name} | " + " | ".join(cells) + " |")
    # 簇内的取值范围：方向表只在轴向实验的实测范围内有效，这里看可行簇落在哪
    print("\n| 变量 | 可行簇内 5%–95% 分位 | 方向表实测范围 |")
    print("|---|---|---|")
    raw = np.array([[r["p"][n] for n in policy.names] for r in cluster], float)
    for i, name in enumerate(policy.names):
        lo, hi = np.percentile(raw[:, i], [5, 95])
        inside = lo >= archived["ranges"][name][0] and hi <= archived["ranges"][name][1]
        print(f"| {name} | {lo:.4g}–{hi:.4g} | {archived['ranges'][name][0]:.4g}–{archived['ranges'][name][1]:.4g}{'（簇在范围内）' if inside else ''} |")


def section_e(policy):
    print("\n## E. 规律库现状\n")
    db = sqlite3.connect(f"file:{ROOT / 'knowledge' / 'lawlib.db'}?mode=ro", uri=True)
    rows = db.execute("SELECT law_id, status, alpha, beta, vars, metric, statement FROM laws ORDER BY law_id").fetchall()
    db.close()
    loaded = {l.get("id") or l.get("law_id") for l in lawlib.load_laws(policy.names, values=policy.physical(policy.anchor))}
    print("| 规律 | 状态 | 可信度 | 变量 | 指标 | 12 腔载入 |")
    print("|---|---|---|---|---|---|")
    for law_id, status, a, b, vs, metric, _ in rows:
        cred = a / (a + b) if (a + b) else float("nan")
        print(f"| {law_id} | {status} | {cred:.0%}（{a:g}/{b:g}） | {vs} | {metric} | {'是' if law_id in loaded else '否'} |")
    for law_id, status, a, b, vs, metric, text in rows:
        print(f"\n[{law_id} {status} {a / (a + b):.0%}] {text}")


def main():
    cfg = task_config(TASK)
    policy = ColdBO(cfg)
    archived = archived_slopes.load_archived_slopes(AXIAL[0][1], policy)
    section_a(cfg, policy, archived)
    section_b(policy)
    pts = section_c(policy)
    section_d(pts, policy, archived)
    section_e(policy)


if __name__ == "__main__":
    main()
