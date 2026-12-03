"""第三根管（C_260515，C 波段 10 腔，ACO 型）的离线泛用测试：只用归档数据和 LLM，不跑 CST。

归档：hf = 0 的两个 GA 任务（sim_140576，20 代 × 50；sim_38632）+ hf 扫描的基线点（sweep_5351 第 1 点，各参数取基准值）。
数据口径：功率单位是 MW；只留物理自洽的点（0 ≤ 效率 ≤ 100 且 功率 ≈ 效率 × Va × 电流，相差 2 倍以内）。
这根管没有轴向实验：方向表用归档点在基线附近的核加权局部回归算（“归档方向表”），不是 19 点实验。

测试一（quiz）：从归档抽 12 个设计当考题（结果不告诉 LLM），各组只差给什么信息：
  none   变量范围 + 基准点实测
  tube   + 管型节（结构、部件作用、B-H 推导含“Bz 是变量”的说明、σ）
  table  tube + 归档方向表
  laws   tube + 规律库里能载入的（L005）+ 12 腔 519 点的工作比统计（L008 的文字，当“另一根管子的统计”）
  all    tube + 归档方向表 + 规律
测试二（open）：开局设计，K1 = 管型 + 基准点实测；K3 = 管型 + 基准点 + 归档方向表 + 规律。
  打分：归档最近邻（k = 5，归一化 9 维框），近邻太远就标“无法打分”。

用法:
  .venv/Scripts/python.exe -u tools/c10_offline.py quiz [none tube table laws all]   # 断点续跑，已有结果的不重跑
  .venv/Scripts/python.exe -u tools/c10_offline.py open [K1 K3]
  .venv/Scripts/python.exe tools/c10_offline.py report
"""
import copy
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import archived_slopes, lawlib, llm_hooks, tube_describe  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402

PROJECT = r"F:\cst files\20260518\C_260515.cst"
TASKS = ("sim_38632", "sim_140576")          # hf = 0 的两个任务
NAMES = ["anode_out_r", "anode_in_r", "anode_cavity_angle", "plug_angle", "plug_in_r", "Bz", "anode_h", "endcap_r", "Va"]
N, R_C = 10, 9.5                              # 腔数、阴极半径（固定）
F_TARGET, F_TOL = 5.8, 0.2
WORK = ROOT / "backups" / "probes" / "c10_offline_20261202"
LOG = ROOT / "tools" / "c10_offline.log"
QUIZ_SIZE, BATCH = 12, 4
SYSTEM = "你是高功率微波器件（相对论磁控管）的 PIC 仿真顾问。只依据给出的信息做定量预测。只输出 JSON。"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- 策略与归档 ----------

def build_policy():
    """用当前引擎的配置格式给这根管建策略：变量框和固定参数取 sim_38632（hf = 0），目标与 R2 同格式（频率 5.8 ± 0.2）。"""
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    src = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_38632'").fetchone()[0])
    r2 = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_0b7822db30fa'").fetchone()[0])
    sweep = db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id='sweep_5351' ORDER BY rowid").fetchall()
    db.close()
    cfg = {"cstPath": PROJECT, "taskName": "C_260515 十腔离线泛用测试", "env": {"stableTime": 20.0, "useStableTime": True},
           "paramsList": src["paramsList"], "targetsList": copy.deepcopy(r2["targetsList"])}
    for t in cfg["targetsList"]:
        if t.get("mode") == "target":
            t.update(target_val=F_TARGET, tolerance=F_TOL, reference_scale=F_TARGET)
            (t.get("constraints") or {}).update(max_diff=F_TOL)
    bo = {k: v for k, v in r2["algo"]["bo"].items() if k != "llmAssist"}
    bo.update(initDesign="hybrid", confirmationCount=0, seed=21, centeredSlot=False)
    cfg["algo"] = {"type": "BO-COLD", "nPop": 1, "nGen": 30, "bo": bo}
    policy = ColdBO(cfg)
    # 基准点实测：hf 扫描的第 1 点（hf = 0，各参数取 val）
    p0, m0 = json.loads(sweep[0][0]), json.loads(sweep[0][1])
    assert p0.get("hf") == 0.0 and all(abs(p0[n] - policy.physical(policy.anchor)[n]) < 1e-9 for n in NAMES), "扫描基线与策略基准值不一致"
    found = {"task": "sweep_5351", "physical": {n: p0[n] for n in NAMES}, "status": "feasible",
             "metrics": {"效率 (%)": m0["Efficiency"], "效率 (%)_fluc_rel": m0["Efficiency_fluc_rel"],
                         "功率 (GW)": m0["Power"] / 1000, "功率 (GW)_fluc_rel": m0["Power_fluc_rel"],
                         "频率 (GHz)": m0["Frequency"], "频率 (GHz)_side_ratio": m0.get("Frequency_side_ratio")}}
    return cfg, policy, found


def load_points(policy):
    """hf = 0 两个任务的干净点，按参数去重。"""
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    seen, pts = set(), []
    for tid in TASKS:
        for pj, mj in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=? ORDER BY rowid", (tid,)):
            m = json.loads(mj) if mj else {}
            p = json.loads(pj)
            if not m.get("频率") or m.get("效率") is None or m.get("电流") is None:
                continue
            eff, pw = m["效率"], m["功率"] / 1000                       # 存的是 MW
            if not (0 <= eff <= 100) or not (eff == 0 or 0.5 <= pw * 1e9 / (eff / 100 * p["Va"] * m["电流"]) <= 2):
                continue                                                     # 物理不自洽的垃圾点
            key = tuple(round(p[n], 4) for n in NAMES)
            if key in seen:
                continue
            seen.add(key)
            fluc, pfluc = m.get("效率_fluc_rel"), m.get("功率_fluc_rel")
            pts.append({"task": tid, "p": {n: p[n] for n in NAMES}, "eff": eff, "pw": pw, "f": m["频率"],
                        "fluc": fluc, "pfluc": pfluc, "side": m.get("频率_side_ratio"),
                        "alive": eff >= 5, "stable": eff >= 5 and (fluc or 9) <= 0.2 and (pfluc or 9) <= 0.2,
                        "inband": abs(m["频率"] - F_TARGET) <= F_TOL})
    db.close()
    for q in pts:
        q["wr"] = q["p"]["Va"] / 1e3 / v_bh(max(q["f"], 0.5), q["p"]["anode_in_r"], R_C, q["p"]["Bz"], N // 2)
        q["x"] = ((np.array([q["p"][n] for n in NAMES]) - policy.low) / policy.width).tolist()
    return pts


def archive_slopes(policy, pts, bandwidth=0.4, cutoff=0.8):
    """归档方向表：基线附近核加权局部回归。频率只用起振点（死点的频率是噪声），效率和功率用全部干净点（死点效率记 0）。
    ranges 是权重不低于最大权重 10% 的点在各变量上的 5–95% 分位，相当于轴向实验的“实测范围”。"""
    X = np.array([q["x"] for q in pts]); x0 = policy.anchor
    d = np.sqrt(((X - x0) ** 2).sum(1))
    w = np.where(d <= cutoff, np.exp(-(d / bandwidth) ** 2), 0.0)
    slopes, ranges = {}, {}
    for key, metric in (("f", "频率 (GHz)"), ("eff", "效率 (%)"), ("pw", "功率 (GW)")):
        use = w > 0
        if key == "f":
            use = use & np.array([q["alive"] for q in pts])
        y = np.array([q[key] for q in pts])
        A = np.hstack([X - x0, np.ones((len(X), 1))])
        sw = np.sqrt(w[use])
        beta = np.linalg.lstsq(A[use] * sw[:, None], y[use] * sw, rcond=None)[0]
        slopes[metric] = {n: float(beta[i] / policy.width[i]) for i, n in enumerate(NAMES)}
    strong = w >= 0.1 * w.max()
    for i, n in enumerate(NAMES):
        lo, hi = np.percentile(X[strong, i], [5, 95])
        ranges[n] = (float(policy.low[i] + lo * policy.width[i]), float(policy.low[i] + hi * policy.width[i]))
    return {"task": f"{TASKS[1]}+{TASKS[0]} 归档在基线附近的核加权局部回归", "method": "regression", "names": list(NAMES),
            "n_axis": int(round(w.sum())), "slopes": slopes, "ranges": ranges, "fixed_diff": {}}


def knn_score(policy, pts, x, k=5, far=0.25):
    """归档最近邻打分：返回最近 k 个干净点的距离、效率中位、起振比例；最近邻距离超过 far 就说无法打分。"""
    X = np.array([q["x"] for q in pts])
    d = np.sqrt(((X - np.array(x)) ** 2).sum(1))
    idx = np.argsort(d)[:k]
    near = [pts[i] for i in idx]
    return {"nearest": float(d[idx[0]]), "scored": bool(d[idx[0]] <= far),
            "eff_median": float(np.median([q["eff"] for q in near])), "alive_fraction": float(np.mean([q["alive"] for q in near])),
            "f_median": float(np.median([q["f"] for q in near if q["alive"]])) if any(q["alive"] for q in near) else None,
            "inband_fraction": float(np.mean([q["inband"] and q["stable"] for q in near])),
            "neighbors": [{"eff": q["eff"], "f": q["f"], "pw": q["pw"], "d": float(d[i])} for i, q in zip(idx, near)]}


def law_texts(policy):
    """规律库里本管变量集能载入的（按名字匹配）+ 12 腔 519 点的工作比统计文字（L008），后者当“另一根管子的统计”。"""
    loaded = lawlib.load_laws(policy.names, values=policy.physical(policy.anchor))
    db = sqlite3.connect(f"file:{ROOT / 'knowledge' / 'lawlib.db'}?mode=ro", uri=True)
    l008 = db.execute("SELECT statement FROM laws WHERE law_id='L008'").fetchone()[0]
    db.close()
    lines = ["## 已验证物理规律库（本管变量能匹配上的；可信度为使用记录的 Beta 后验）"]
    for lw in loaded:
        lines.append(f"  - [{lw['law_id']} {lw['cred']:.0%}{'' if lw['status'] != 'candidate' else '|候选'}] {lw['statement']}")
    lines += ["", "## 来自另一根管子的工作比统计（12 腔 C 波段缝式磁控管，519 个独立实测点；工作比 = Va ÷ π 模 Buneman-Hartree 阈值，"
              "阈值按各点实际频率、阴极半径、磁场算。本管 N = 10，π 模 n = 5，Bz 和阳极内半径是变量，每个设计按自己的值算）：", l008]
    return "\n".join(lines)


# ---------- 测试一：考题 ----------

def pick_quiz(pts, seed=7):
    rng = np.random.default_rng(seed)
    x0 = np.array([(p - lo) / w for p, lo, w in zip([30, 22.5, 20, 16, 20, 0.32, 41, 20, 450000.0], [27, 20, 17, 13, 17, 0.28, 35, 16, 350000.0],
                                                   [6, 5, 6, 6, 6, 0.1, 12, 8, 150000.0])])
    far = lambda q: float(np.sqrt(((np.array(q["x"]) - x0) ** 2).sum())) > 0.2   # noqa: E731
    strata = [(lambda q: not q["alive"] and q["eff"] < 2, 4), (lambda q: q["alive"] and not q["inband"], 3),
              (lambda q: q["stable"] and q["inband"] and q["eff"] < 30, 2), (lambda q: q["stable"] and q["inband"] and 30 <= q["eff"] < 45, 1),
              (lambda q: q["stable"] and q["inband"] and q["eff"] >= 45, 2)]
    chosen = []
    for cond, n in strata:
        pool = [q for q in pts if cond(q) and far(q) and q not in chosen]
        idx = rng.choice(len(pool), size=min(n, len(pool)), replace=False)
        chosen += [pool[i] for i in idx]
    rng.shuffle(chosen)
    return chosen


ASK = """## 任务：预测 12 个已经仿真过的设计的结果（结果不告诉你）
下面每个设计给出九个优化变量的取值。请只依据上面给出的信息，对每个设计预测：
(a) 能否起振（效率 ≥ 2%）；
(b) 工作频率，GHz；
(c) 效率，%。
不要给区间，给单一数值。只输出 JSON：
{"predictions": [{"id": 1, "oscillates": true, "freq": 5.8, "eff": 30.0}, ...]}
"""


def quiz_prompt(arm, part, common, extra, quiz):
    parts = ["## 器件", common["bounds"], ""]
    if arm != "none":
        parts += [common["tube"], ""]
    if arm in ("table", "all"):
        parts += [extra["table"], ""]
    if arm in ("laws", "all"):
        parts += [extra["laws"], ""]
    parts += ["## 基准点实测（本管）：" + common["baseline"], "", ASK]
    parts += ["| id | " + " | ".join(NAMES) + " |", "|" + "---|" * (len(NAMES) + 1)]
    for k, q in enumerate(part):
        parts.append(f"| {quiz.index(q) + 1} | " + " | ".join(f"{q['p'][n] / 1e3:.1f} kV" if n == "Va" else f"{q['p'][n]:.4g}" for n in NAMES) + " |")
    return "\n".join(parts)


def run_quiz(arms):
    cfg, policy, found = build_policy()
    pts = load_points(policy)
    quiz = pick_quiz(pts)
    log(f"干净点 {len(pts)}，考题 {len(quiz)} 个")
    common = {"bounds": "优化变量（物理单位）:\n" + llm_hooks._bounds_table(policy),
              "tube": tube_describe.tube_section(PROJECT, policy), "baseline": llm_hooks.anchor_context_text(policy, found)}
    slopes = archive_slopes(policy, pts)
    extra = {"table": archived_slopes.direction_table_text(slopes, policy, "本管归档点的局部回归"), "laws": law_texts(policy)}
    save(WORK / "setup.json", {"quiz": quiz, "slopes": slopes, "baseline": found, "tube": common["tube"], "table": extra["table"], "laws": extra["laws"]})
    log("归档方向表：\n" + extra["table"])
    advisor = LLMAdvisor()
    for arm in arms:
        for b in range(0, QUIZ_SIZE, BATCH):
            path = WORK / f"quiz_{arm}_{b // BATCH}.json"
            if path.exists():
                continue
            part = quiz[b:b + BATCH]
            prompt = quiz_prompt(arm, part, common, extra, quiz)
            t0, info = time.time(), {}
            # 32k 预算下 tube 组前两批连续两次回复为空（约 6 分钟后耗尽，推理把输出预算烧光），改用 64k；预算不是信息，各组可比
            result = advisor.ask(SYSTEM, prompt, thinking="enabled", effort="high", max_tokens=65536, timeout=1500, retries=1, tag=f"c10_quiz_{arm}", want_json=True)
            meta = (result or {}).get("meta") or {}
            save(path, {"arm": arm, "batch": b // BATCH, "ids": [quiz.index(q) + 1 for q in part], "prompt": prompt,
                        "json": (result or {}).get("json"), "reasoning": (result or {}).get("reasoning") or "",
                        "model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "seconds": round(time.time() - t0),
                        "error": (result or {}).get("error"), "usage": meta.get("usage")})
            log(f"quiz {arm} 第 {b // BATCH + 1} 批完成，{round(time.time() - t0)} s，模型 {meta.get('model')}")


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1]) if len(a) > 2 else float("nan")


def report_quiz():
    setup = load(WORK / "setup.json")
    quiz = setup["quiz"]
    rows = []
    for arm in ("none", "tube", "table", "laws", "all"):
        preds = {}
        for b in range(0, QUIZ_SIZE, BATCH):
            data = load(WORK / f"quiz_{arm}_{b // BATCH}.json")
            for item in ((data or {}).get("json") or {}).get("predictions") or []:
                try:
                    preds[int(item["id"])] = item
                except (KeyError, TypeError, ValueError):
                    continue
        if not preds:
            continue
        truth = [q for k, q in enumerate(quiz, 1) if k in preds]
        got = [preds[k] for k in sorted(preds)]
        alive = np.array([q["alive"] for q in truth]); pred_alive = np.array([bool(p.get("oscillates")) for p in got])
        f_err = [abs(float(p["freq"]) - q["f"]) for p, q in zip(got, truth) if q["alive"] and p.get("freq") is not None]
        eff = np.array([q["eff"] for q in truth]); pred_eff = np.array([float(p["eff"]) if p.get("eff") is not None else np.nan for p in got])
        ok = ~np.isnan(pred_eff)
        rows.append({"arm": arm, "n": len(got), "osc_acc": float(np.mean(alive == pred_alive)),
                     "osc_acc_dead": float(np.mean(pred_alive[~alive] == False)) if (~alive).any() else None,   # noqa: E731
                     "f_mae": float(np.median(f_err)) if f_err else None, "f_bias": float(np.median([float(p["freq"]) - q["f"] for p, q in zip(got, truth) if q["alive"]])) if f_err else None,
                     "eff_rho": spearman(eff[ok], pred_eff[ok]), "eff_mae": float(np.median(np.abs(pred_eff[ok] - eff[ok]))),
                     "eff_rho_alive": spearman(eff[ok & alive], pred_eff[ok & alive]) if (ok & alive).sum() > 2 else None})
        print(f"\n[{arm}] 逐题：")
        for k, q in enumerate(quiz, 1):
            if k not in preds:
                continue
            p = preds[k]
            print(f"  #{k:2d} 真值 {'起振' if q['alive'] else '死':2s} {q['f']:.3f} GHz {q['eff']:5.1f}% | 预测 {'起振' if p.get('oscillates') else '死'} {p.get('freq')} GHz {p.get('eff')}%  工作比 {q['wr']:.2f}")
    print("\n| 组 | 题数 | 起振判断正确 | 死点判对 | 频率误差中位 GHz（偏差） | 效率秩相关 | 效率误差中位 | 起振者效率秩相关 |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        dead = "—" if r["osc_acc_dead"] is None else f"{r['osc_acc_dead']:.0%}"
        alive_rho = "—" if r["eff_rho_alive"] is None else f"{r['eff_rho_alive']:+.2f}"
        print(f"| {r['arm']} | {r['n']} | {r['osc_acc']:.0%} | {dead} | {r['f_mae']:.3f}（{r['f_bias']:+.3f}） | {r['eff_rho']:+.2f} | {r['eff_mae']:.1f} | {alive_rho} |")
    save(WORK / "quiz_report.json", rows)


# ---------- 测试二：开局设计 ----------

def run_open(arms, samples=3):
    cfg, policy, found = build_policy()
    pts = load_points(policy)
    slopes = archive_slopes(policy, pts)
    context = llm_hooks.anchor_context_text(policy, found)
    advisor = LLMAdvisor()
    for arm in arms:
        for s in range(1, samples + 1):
            path = WORK / f"open_{arm}_s{s}.json"
            if path.exists():
                continue
            kwargs = {"count": 4, "context": context, "tube": tube_describe.tube_section(PROJECT, policy), "timeout": 1500, "maxTokens": 65536, "effort": "high"}
            prompt = llm_hooks.warm_start_prompt(policy, kwargs)
            if arm == "K3":
                # 规律库那一节（本管只匹配到 L005）保留，再补归档方向表和 12 腔的工作比统计
                prompt = prompt.replace("## 同一器件已有的实测信息", archived_slopes.direction_table_text(slopes, policy, "本管归档点的局部回归") +
                                        "\n\n" + law_texts(policy).split("\n", 2)[2] + "\n\n## 同一器件已有的实测信息", 1)
            info, t0 = {}, time.time()
            # 提示词在 warm_start_prompt 的基础上改过（K3 补了方向表和统计），所以直接问再解析，不走 run_warm_start
            result = advisor.ask(llm_hooks.WARM_START_SYSTEM, prompt, thinking="enabled", effort="high",
                                 max_tokens=65536, timeout=1500, retries=1, tag=f"c10_open_{arm}", want_json=True)
            meta = (result or {}).get("meta") or {}
            payload = (result or {}).get("json")
            # 逐条落回参数框并和 LLM 原始条目配对（parse_warm_designs 只返回点，丢了条目；_landing 会量化，不能按数值反查）
            xs, designs, seen = [], [], set()
            for item in (payload or {}).get("designs") or []:
                x = llm_hooks._landing(policy, item.get("params") if isinstance(item, dict) else None)
                if x is None:
                    continue
                key = policy._point_key(x)
                if key in seen or key == policy._point_key(policy.anchor):
                    continue
                seen.add(key); xs.append(x)
                phys = policy.physical(x)
                designs.append({"params": {n: float(phys[n]) for n in NAMES}, "llm": item if isinstance(item, dict) else {}, "knn": knn_score(policy, pts, x),
                                "wr": phys["Va"] / 1e3 / v_bh(float((item.get("expected_freq") if isinstance(item, dict) else None) or F_TARGET), phys["anode_in_r"], R_C, phys["Bz"], N // 2)})
            save(path, {"arm": arm, "sample": s, "prompt": prompt, "json": payload, "reasoning": (result or {}).get("reasoning") or "",
                        "designs": designs, "model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "seconds": round(time.time() - t0)})
            log(f"open {arm} 第 {s} 次：{len(designs)} 个设计，{round(time.time() - t0)} s")


def report_open():
    setup = load(WORK / "setup.json")
    # GA 各代最佳（稳定带内）
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    gens = {}
    for gi, pj, mj in db.execute("SELECT gen_index, params_json, metrics_json FROM individuals WHERE task_id='sim_140576' ORDER BY gen_index"):
        m = json.loads(mj) if mj else {}
        if not m.get("频率") or m.get("效率") is None:
            continue
        e = m["效率"]
        if 0 <= e <= 100 and abs(m["频率"] - F_TARGET) <= F_TOL and (m.get("效率_fluc_rel") or 9) <= 0.2:
            gens[gi] = max(gens.get(gi, 0), e)
    db.close()
    first = {th: next((k for k, v in sorted(gens.items()) if v >= th), None) for th in (40, 45, 50, 55)}
    print("GA（sim_140576，每代 50 次）首次达到 40 / 45 / 50 / 55% 的代数：", first)
    for arm in ("K1", "K3"):
        for s in (1, 2, 3):
            data = load(WORK / f"open_{arm}_s{s}.json")
            if not data:
                continue
            print(f"\n[{arm} 第 {s} 次] 模型 {data.get('model')}，{data.get('seconds')} s")
            for d in data["designs"]:
                k, p, ll = d["knn"], d["params"], d["llm"]
                est = (f"最近邻效率中位 {k['eff_median']:.1f}%，近邻起振 {k['alive_fraction']:.0%}，带内 {k['inband_fraction']:.0%}" if k["scored"]
                       else f"最近干净点距离 {k['nearest']:.2f}，归档里没有近邻，无法打分")
                print(f"  LLM 预期 {ll.get('expected_freq')} GHz / {ll.get('expected_eff')}%（{ll.get('confidence')}）| Va {p['Va'] / 1e3:.0f} kV Bz {p['Bz']:.3f} "
                      f"r_in {p['anode_in_r']:.2f} r_out {p['anode_out_r']:.2f} 角 {p['anode_cavity_angle']:.1f} plug {p['plug_angle']:.1f}/{p['plug_in_r']:.1f} h {p['anode_h']:.1f} cap {p['endcap_r']:.1f} "
                      f"| 工作比 {d['wr']:.2f} | {est}")


def relink_open():
    """把已保存的开局设计结果按存下的 LLM 原始回答重新配对（早期版本按数值反查条目，量化后对不上）。"""
    cfg, policy, _found = build_policy()
    pts = load_points(policy)
    for arm in ("K1", "K3"):
        for s in (1, 2, 3):
            path = WORK / f"open_{arm}_s{s}.json"
            data = load(path)
            if not data:
                continue
            designs, seen = [], set()
            for item in (data.get("json") or {}).get("designs") or []:
                x = llm_hooks._landing(policy, item.get("params") if isinstance(item, dict) else None)
                if x is None:
                    continue
                key = policy._point_key(x)
                if key in seen or key == policy._point_key(policy.anchor):
                    continue
                seen.add(key)
                phys = policy.physical(x)
                designs.append({"params": {n: float(phys[n]) for n in NAMES}, "llm": item if isinstance(item, dict) else {}, "knn": knn_score(policy, pts, x),
                                "wr": phys["Va"] / 1e3 / v_bh(float((item.get("expected_freq") if isinstance(item, dict) else None) or F_TARGET), phys["anode_in_r"], R_C, phys["Bz"], N // 2)})
            data["designs"] = designs
            save(path, data)
            log(f"relink {arm} 第 {s} 次：{len(designs)} 个设计")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "quiz":
        run_quiz(sys.argv[2:] or ["none", "tube", "table", "laws", "all"])
    elif cmd == "open":
        run_open(sys.argv[2:] or ["K1", "K3"])
    elif cmd == "relink":
        relink_open()
    else:
        report_quiz(); report_open()
