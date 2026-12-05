"""临时脚本（只读）：锚定预测（实测(锚点) + 重采样 GP 的“新点 − 锚点”差的中位数）能不能迁移到别的管子。

每个数据集内部逐步往前走，只用当前点之前的点；锚点必须在 0.2 以内，否则退回 GP。
  same   同一根 12 腔管的其他运行（R2、实验二纯 BO、宽框 A/B 之一），按原评估顺序；
  c10    10 腔 C_260515：hf = 0 的两个 GA 任务，去重清洗后打乱顺序，每隔几个点走一步；
  aco    8 腔 ACO FR：GA 任务 sim_106444，只取在数据里真的变了的变量，打乱顺序，每隔一个点走一步。
用法：.venv/Scripts/python.exe -u tools/anchor_transfer_test.py same|c10|aco
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine.bo_cold import gp  # noqa: E402

F, P, S = "频率 (GHz)", "功率 (GW)", "频率 (GHz)_side_ratio"
D_MAX, BOOT, MAX_TRAIN = 0.2, 24, 60
BINS = ((0.0, 0.05), (0.05, 0.1), (0.1, 0.2))


def mae(e):
    e = np.asarray(e, dtype=float)
    return float(np.mean(np.abs(e))) if len(e) else float("nan")


def walk(items, stride=1, start=12):
    """items 按评估顺序，每个含 x（归一化）、f（频率读数，可为 None）、alive、clean。返回活着的点上的对照。"""
    rows = []
    done = 0
    for t, it in enumerate(items):
        if t < start or not it["alive"] or (t - start) % stride:
            continue
        prev = items[:t]
        with_f = [q for q in prev if q["f"] is not None][-MAX_TRAIN:]
        if len(with_f) < 8:
            continue
        x = np.array(it["x"])
        X = np.array([q["x"] for q in with_f])
        y = np.array([q["f"] for q in with_f])
        full = gp(X, y)
        mu = float(full.predict(x[None, :])[0])
        new = mu
        d = None
        anchors = [q for q in prev if q["alive"] and q["clean"] and q["f"] is not None]
        if anchors:
            ax = np.array([q["x"] for q in anchors])
            j = int(np.argmin(np.max(np.abs(ax - x[None, :]), axis=1)))
            d = float(np.max(np.abs(ax[j] - x)))
            if d <= D_MAX:
                x0, f0 = ax[j], anchors[j]["f"]
                rng = np.random.default_rng(13)
                diffs = []
                for _ in range(BOOT):
                    pick = rng.integers(0, len(y), len(y))
                    if len(set(pick)) >= 6:
                        m = gp(X[pick], y[pick])
                        diffs.append(float(m.predict(x[None, :])[0] - m.predict(x0[None, :])[0]))
                new = f0 + float(np.median(diffs))
        rows.append({"d": d if d is not None else 9.0, "act": it["f"], "gp": mu, "new": new})
        done += 1
    return rows


def report(name, rows):
    raw = [q["gp"] - q["act"] for q in rows]
    new = [q["new"] - q["act"] for q in rows]
    print(f"\n===== {name}：{len(rows)} 个活着的点 =====")
    print(f"  全部          GP {mae(raw):.3f} → 锚定 {mae(new):.3f}   中位 {np.median(np.abs(raw)):.3f} → {np.median(np.abs(new)):.3f}   "
          f"≤ 0.03 的比例 {np.mean(np.abs(raw) <= 0.03):.0%} → {np.mean(np.abs(new) <= 0.03):.0%}")
    for lo, hi in BINS:
        sel = [q for q in rows if lo < q["d"] <= hi]
        if sel:
            r, n_ = [q["gp"] - q["act"] for q in sel], [q["new"] - q["act"] for q in sel]
            print(f"  离锚点 {lo}–{hi}  n={len(sel):3d}   GP {mae(r):.3f} → {mae(n_):.3f}   中位 {np.median(np.abs(r)):.3f} → {np.median(np.abs(n_)):.3f}   "
                  f"≤ 0.03 的比例 {np.mean(np.abs(r) <= 0.03):.0%} → {np.mean(np.abs(n_) <= 0.03):.0%}")
    far = [q for q in rows if q["d"] > D_MAX]
    if far:
        print(f"  （{len(far)} 个点在 0.2 内没有锚点，两边相同：{mae([q['gp'] - q['act'] for q in far]):.3f}）")


which = sys.argv[1] if len(sys.argv) > 1 else "same"
if which == "same":
    for tag, tid in (("R2 混合策略", "sim_0b7822db30fa"), ("实验二 纯 BO", "sim_b25c52263afb"), ("宽框纯 BO 5.325", "sim_9130437b5ad1")):
        recs = json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
        items = []
        for r in recs:
            m = r.get("metrics") or {}
            alive = not r.get("error") and m.get(P) is not None and m[P] >= 0.1
            side = (r.get("constraints") or {}).get(S)
            items.append({"x": r["x"], "f": m.get(F) if m.get(F) is not None and not r.get("error") else None,
                          "alive": alive, "clean": side is None or side <= 0.8})
        report(tag, walk(items, start=len([r for r in recs if r["phase"] != "search"])))
elif which == "c10":
    import c10_offline
    cfg, policy, found = c10_offline.build_policy()
    pts = c10_offline.load_points(policy)
    rng = np.random.default_rng(3)
    order = list(rng.permutation(len(pts)))
    items = [{"x": pts[i]["x"], "f": pts[i]["f"], "alive": pts[i]["alive"], "clean": pts[i]["side"] is None or pts[i]["side"] <= 0.8} for i in order]
    print(f"10 腔：{len(items)} 个去重清洗后的点，打乱顺序，每 10 个走一步；变量 {len(pts[0]['x'])} 个")
    report("10 腔 C_260515（别的管子）", walk(items, stride=10, start=200))
elif which == "aco":
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_106444'").fetchone()[0])
    lo = {p["name"]: p for p in cfg["paramsList"]}
    raw = [(json.loads(pj), json.loads(mj) if mj else {}) for pj, mj in
           db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id='sim_106444' ORDER BY rowid",)]
    db.close()
    names = [n for n in lo if len({round(p[n], 6) for p, _ in raw if n in p}) > 1]
    print("ACO FR 在数据里变了的变量：", names)
    items = []
    for p, m in raw:
        x = [(p[n] - lo[n]["min"]) / (lo[n]["max"] - lo[n]["min"]) for n in names]
        f = m.get("频率")
        alive = m.get("效率") is not None and m["效率"] >= 2          # 这份归档的效率是百分数
        items.append({"x": x, "f": f, "alive": alive, "clean": True})
    top = max((m.get("效率") or 0) for _, m in raw)
    print(f"ACO FR：{len(items)} 个点，效率最大 {top:.3f}，活着的 {sum(q['alive'] for q in items)} 个；打乱顺序，每 2 个走一步")
    rng = np.random.default_rng(5)
    items = [items[i] for i in rng.permutation(len(items))]
    report("8 腔 ACO FR（别的管子）", walk(items, stride=2, start=20))
