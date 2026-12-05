"""临时脚本（只读）：一次优化从头到尾，GP 选点时的预测对事后实测的偏差，以及简单修正能不能把它压下去。

每个搜索点：选点时的预测取自运行记录（selected_choice.predicted_frequency、prediction、uncertainty、feasibility），
实测取自同一条记录。逐点对完之后按“只用这一步之前的误差”的方式（走一步看一步）试三种最简单的修正：
  偏置   预测减去之前各步误差的均值（至少攒 3 步）；
  近期偏置 同上，只用最近 5 步；
  仿射   实测 ≈ a × 预测 + b，a、b 用之前的步拟合（至少 6 步）。
另外用重放算两个别的预测器做对照：重采样中位 GP（24 次）、起振点上的岭回归（线性）。
只读，不跑仿真。用法：.venv/Scripts/python.exe tools/bias_walkthrough.py
"""
import io
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine.bo_cold import ColdBO, gp  # noqa: E402
from sklearn.linear_model import Ridge  # noqa: E402

F, P, S = "频率 (GHz)", "功率 (GW)", "频率 (GHz)_side_ratio"
RUNS = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
policy = ColdBO(launch_r3.build_config("C"))
ALIVE = 0.1
LO, HI = 5.72, 5.88


def alive(r):
    return (r.get("metrics") or {}).get(P) is not None and r["metrics"][P] >= ALIVE and not r.get("error")


def walk(steps, key_pred, key_act, window=None):
    """走一步看一步的偏置修正：返回 (原始误差列表, 修正后误差列表, 可用的步数)。"""
    raw, fixed, history = [], [], []
    for s in steps:
        if s.get(key_pred) is None or s.get(key_act) is None:
            history.append(None)
            continue
        e = s[key_pred] - s[key_act]
        raw.append(e)
        recent = [h for h in (history[-window:] if window else history) if h is not None]
        if len(recent) >= 3:
            fixed.append(e - float(np.mean(recent)))
        history.append(e)
    return raw, fixed


def affine(steps, key_pred, key_act):
    """走一步看一步的仿射修正：a、b 用之前的步拟合。"""
    raw, fixed, hist = [], [], []
    for s in steps:
        if s.get(key_pred) is None or s.get(key_act) is None:
            continue
        raw.append(s[key_pred] - s[key_act])
        if len(hist) >= 6:
            xp, xa = np.array([h[0] for h in hist]), np.array([h[1] for h in hist])
            a, b = np.polyfit(xp, xa, 1)
            fixed.append(a * s[key_pred] + b - s[key_act])
        hist.append((s[key_pred], s[key_act]))
    return raw, fixed


def mae(e):
    return float(np.mean(np.abs(e))) if len(e) else float("nan")


for tag, tid in RUNS.items():
    recs = json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
    steps = []
    for k, r in enumerate(recs):
        if r["phase"] != "search" or r.get("error"):
            continue
        audit = r.get("selection_audit") or {}
        choice = audit.get("selected_choice") or {}
        judge = audit.get("gp_judge") or {}
        m = r.get("metrics") or {}
        hist = recs[:k]
        with_f = [q for q in hist if not q.get("error") and q["constraints"].get(F) is not None]
        only = [q for q in with_f if alive(q)]
        x = np.array(r["x"])[None, :]
        # 重放：全量 GP（和选点时一致，顺带核对记录）、重采样中位、岭回归
        X, y = np.array([q["x"] for q in with_f]), np.array([q["constraints"][F] for q in with_f])
        full = gp(X, y)
        mu, sd = full.predict(x, return_std=True)
        rng = np.random.default_rng(7)
        boot = []
        for _ in range(24):
            pick = rng.integers(0, len(y), len(y))
            if len(set(pick)) >= 6:
                boot.append(float(gp(X[pick], y[pick]).predict(x)[0]))
        ridge = None
        if len(only) >= 8:
            ridge = float(Ridge(alpha=1.0).fit(np.array([q["x"] for q in only]), np.array([q["constraints"][F] for q in only])).predict(x)[0])
        steps.append({"index": r["index"], "label": r.get("label"), "radius": r.get("radius"),
                      "gp_f": choice.get("predicted_frequency") if choice.get("predicted_frequency") is not None else judge.get("predicted_frequency"),
                      "re_f": float(mu[0]), "sd_f": float(sd[0]), "boot_f": float(np.median(boot)) if boot else None, "ridge_f": ridge,
                      "gp_P": r.get("prediction"), "sd_P": r.get("uncertainty"), "p_feas": r.get("feasibility"),
                      "act_f": m.get(F) if alive(r) else None, "act_P": m.get(P) if alive(r) else None,
                      "side": m.get(S), "feasible": r.get("feasible"), "dead": not alive(r)})
    if tag == "C":
        print("===== C 完全体，逐个搜索点：选点时 GP 的预测对实测 =====")
        print("  #   来源        半径   预测频率  实测频率  误差    GPσ   重采样中位  线性   | 预测功率 实测功率 可行概率 | 谱   结果")
        for s in steps:
            f = lambda v, n=3: "   —  " if v is None else f"{v:7.{n}f}"
            verdict = "死点" if s["dead"] else ("可行" if s["feasible"] else "不可行")
            print(f"  {s['index']:2d}  {str(s['label']):8s}  {s['radius']:.3f}  {f(s['gp_f'])}  {f(s['act_f'])}  "
                  f"{f(None if s['act_f'] is None else s['gp_f'] - s['act_f'])}  {f(s['sd_f'])}  {f(s['boot_f'])}  {f(s['ridge_f'])} | "
                  f"{f(s['gp_P'], 2)}   {f(s['act_P'], 2)}   {0 if s['p_feas'] is None else s['p_feas']:.2f}    | "
                  f"{0 if s['side'] is None else s['side']:.2f}  {verdict}")
    alive_steps = [s for s in steps if not s["dead"]]
    dead = [s for s in steps if s["dead"]]
    print(f"\n===== {tag}：搜索 {len(steps)} 步，活着 {len(alive_steps)}，死点 {len(dead)} =====")
    print("  频率误差（GHz，预测 − 实测，只算活着的点）：")
    for name, key in (("GP（选点时的）", "gp_f"), ("重采样中位 GP", "boot_f"), ("线性（起振点岭回归）", "ridge_f")):
        raw = [s[key] - s["act_f"] for s in alive_steps if s.get(key) is not None]
        r1, fixed1 = walk(alive_steps, key, "act_f")
        r5, fixed5 = walk(alive_steps, key, "act_f", window=5)
        print(f"    {name:16s} n={len(raw):2d}  偏置 {np.mean(raw):+.3f}  平均绝对误差 {mae(raw):.3f}  "
              f"→ 减偏置 {mae(fixed1):.3f}（n={len(fixed1)}）  减近期偏置 {mae(fixed5):.3f}（n={len(fixed5)}）")
    clean = [s for s in alive_steps if (s["side"] or 0) <= 0.8]
    dirty = [s for s in alive_steps if (s["side"] or 0) > 0.8]
    for name, group in (("谱干净", clean), ("谱脏", dirty)):
        e = [s["gp_f"] - s["act_f"] for s in group if s["gp_f"] is not None]
        if e:
            print(f"    GP 在{name}的点上：n={len(e)}  偏置 {np.mean(e):+.3f}  平均绝对误差 {mae(e):.3f}")
    inband = [s for s in alive_steps if LO <= s["act_f"] <= HI]
    e = [s["gp_f"] - s["act_f"] for s in inband if s["gp_f"] is not None]
    if e:
        print(f"    GP 在实测带内的点上：n={len(e)}  偏置 {np.mean(e):+.3f}  平均绝对误差 {mae(e):.3f}")
    ratio = [abs(s["gp_f"] - s["act_f"]) / s["sd_f"] for s in alive_steps if s["gp_f"] is not None and s["sd_f"]]
    if ratio:
        print(f"    频率的误差是 GP 自报 σ 的 {np.median(ratio):.1f} 倍（中位），90% 分位 {np.percentile(ratio, 90):.1f} 倍")
    ps = [s for s in alive_steps if s["gp_P"] is not None]
    rawP = [s["gp_P"] - s["act_P"] for s in ps]
    _, fixedP = walk(ps, "gp_P", "act_P")
    rawA, fixedA = affine(ps, "gp_P", "act_P")
    print(f"  功率误差（GW）：n={len(rawP)}  偏置 {np.mean(rawP):+.3f}  平均绝对误差 {mae(rawP):.3f}  → 减偏置 {mae(fixedP):.3f}（n={len(fixedP)}）  "
          f"仿射 {mae(fixedA):.3f}（n={len(fixedA)}）")
    if ps:
        scale = [s["act_P"] / s["gp_P"] for s in ps if s["gp_P"] > 0.05]
        ratioP = [abs(s["gp_P"] - s["act_P"]) / s["sd_P"] for s in ps if s["sd_P"]]
        print(f"    实测 ÷ 预测 的中位数 {np.median(scale):.2f}（{np.percentile(scale, 10):.2f}–{np.percentile(scale, 90):.2f}）；"
              f"误差是 GP 自报 σ 的 {np.median(ratioP):.1f} 倍（中位）")
    if dead:
        print(f"  死点 {len(dead)} 个：选点时 GP 预测功率的中位 {np.median([s['gp_P'] for s in dead if s['gp_P'] is not None]):.2f} GW，"
              f"可行概率的中位 {np.median([s['p_feas'] for s in dead if s['p_feas'] is not None]):.2f}")
    print()
