"""临时脚本：把三臂试验各臂整理成逐点表（reports/THREE_ARM_DATA_20261204.md），供用户过数据。只读。"""
import io
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.bo_cold import ColdBO  # noqa: E402

ARCHIVE = ROOT / "backups" / "bo_runs"
F, P, E, EF, PF = "频率 (GHz)", "功率 (GW)", "效率 (%)", "效率 (%)_fluc_rel", "功率 (GW)_fluc_rel"
ARMS = [("A", "纯 BO：混合开局 15 点，无先验，无 LLM", "sim_5ed73d56b731"),
        ("B", "物理 BO：A + 可行前常数门槛先验（Va ≥ 428 kV，阴极 ≥ 10.5 mm），无 LLM。第一轮设计，参照行", "sim_063c3f9c85cd"),
        ("B′", "物理混合 BO：A + 工作比窗口（按候选阴极算，全程）+ σ 下界 + 物理开局点 4 个 + 物理名额 5 个，无 LLM", "sim_5543529085ec"),
        ("C", "完全体：工作比窗口 + σ 下界 + LLM 开局 4 个 + LLM 名额 5 个，防火墙（不碰本管归档）", "sim_fb8036800c63")]


def load(tid):
    s = json.load(io.open(ARCHIVE / tid / "summary.json", encoding="utf-8"))
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0])
    db.close()
    return ColdBO(cfg), s


def g(x, n=3):
    return "" if x is None else f"{x:.{n}f}"


def curve(records, n_init=15, search=28):
    feas = [r for r in records if r.get("feasible")]

    def best_upto(n):
        f = [r for r in records if r.get("index", 0) <= n and r.get("feasible")]
        return max((r["objective"] for r in f), default=None)
    return [feas[0]["index"] if feas else None,
            sum(1 for r in feas if r["index"] <= n_init + search), len(feas),
            g(best_upto(20)), g(best_upto(30)), g(best_upto(n_init + search)), g(best_upto(46)),
            round(sum(r.get("seconds") or 0 for r in records) / 3600, 2)]


out = ["# 三臂对比的逐点数据（12-04，A、B、B′、C 四臂）", "",
       "12 腔宽框，seed 21，每臂 46 次 = 开局 15 + 搜索 28 + 复核 3（没有可行点的臂不进复核）。A、B、B′、C 四臂先验来源 = 无（不碰本管归档）。",
       "约束：频率 5.72–5.88 GHz，功率 ≥ 0.2 GW，效率相对波动 ≤ 0.2，功率相对波动 ≤ 0.25，杂模比 ≤ 0.8；主目标功率。全部是第一次仿真值。", "",
       "设计迭代：A、B 是第一轮；B′、C 看过 A、B 的诊断才定型，A 没有得到同样的迭代。", ""]
out += ["## 1. 汇总", "", "| 臂 | 首次可行 | 搜索阶段可行点 | 可行点（含复核） | 第 20 次最佳 GW | 第 30 次最佳 GW | 搜索结束最佳 GW | 第 46 次最佳 GW | 仿真时长 h |",
        "|---|---|---|---|---|---|---|---|---|"]
loaded = {}
for key, desc, tid in ARMS:
    policy, s = load(tid)
    loaded[key] = (policy, s)
    c = curve(s["records"])
    out.append(f"| {key} | {c[0] or '无'} | {c[1]} | {c[2]} | {c[3] or '无'} | {c[4] or '无'} | {c[5] or '无'} | {c[6] or '无'} | {c[7]} |")
out += ["", "参照（不进三臂）：R1 纯 BO 铺开 19 点，首次可行 #26、搜索阶段可行 6、搜索结束 1.341 GW；R2 LLM + 本管归档，#2、13、2.306 GW（非零先验）。", ""]

for n, (key, desc, tid) in enumerate(ARMS):
    policy, s = loaded[key]
    pbp = s["parameters_by_point"]
    out += [f"## 2.{n + 1} {key} 臂逐点（{desc}；任务 {tid}；最佳候选复核 {'通过' if s.get('candidate_confirmed') else '未过'}）", "",
            "| # | 阶段 | 标签 | 腔半径 | 腔角 | 阴极 | 缝角 | 缝长 | 挡板角 | Va kV | 功率 GW | 频率 GHz | 效率 % | 效率波动 | 功率波动 | 工作比 | 可行 | 信赖域 | 秒 |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in s["records"]:
        p = pbp[str(r["index"])]
        c = r.get("constraints") or {}
        m = r.get("metrics") or {}
        mark = "**是**" if r.get("feasible") else ("否" if r.get("status") else "")
        wr = policy.working_ratio_at(r["x"]) if (policy.physics or {}).get("workingRatio") else None
        out.append(f"| {r['index']} | {r.get('phase')} | {str(r.get('label'))[:14]}{' *' if r.get('quota') else ''} | {p['anode_cavity_r']:.2f} | {p['anode_cavity_angle']:.1f} | {p['cathode_r']:.2f} | "
                   f"{p['slot_angle']:.2f} | {p['slot_z2']:.1f} | {p['plug_angle']:.1f} | {p['Va'] / 1e3:.0f} | {g(c.get(P))} | {g(c.get(F))} | {g(m.get(E), 1)} | "
                   f"{g(c.get(EF))} | {g(c.get(PF))} | {g(wr, 2)} | {mark} | {g(r.get('radius'))} | {round(r.get('seconds') or 0)} |")
    out.append("")
out += ["带 * 的是名额点（不经 GP 裁决）。", ""]

# 开局 15 点：同一设计在各臂的两次仿真
names = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]
pairs = [("A", "B"), ("A", "B′"), ("A", "C")]
out += ["## 3. 开局 15 个同参数设计在不同臂的仿真", "", "| 臂 | 一致 | 不同 | 不同的点（功率 A / 另一臂） |", "|---|---|---|---|"]
for a, b in pairs:
    sa, sb = loaded[a][1], loaded[b][1]
    pa, pb = sa["parameters_by_point"], sb["parameters_by_point"]
    same, diffs = 0, []
    for x, y in zip(sa["records"][:15], sb["records"][:15]):
        same_params = all(abs(pa[str(x["index"])][n] - pb[str(y["index"])][n]) < 1e-6 for n in names)
        if not same_params:
            diffs.append(f"#{x['index']}（设计不同）")
            continue
        cx, cy = x["constraints"], y["constraints"]
        px = None if cx.get(P) is None else round(cx[P], 2)
        py = None if cy.get(P) is None else round(cy[P], 2)
        agree = (px is None or px < 0.05) == (py is None or py < 0.05) and (px is None or py is None or abs(px - py) < 0.02)
        same += agree
        if not agree:
            diffs.append(f"#{x['index']}（{px} / {py}）")
    out.append(f"| {a} 对 {b} | {same} | {len(diffs)} | {'，'.join(diffs)} |")
out += ["", "判断“一致”的标准：两边是否起振一致，且功率差 < 0.02 GW。不同的是边缘设计，同参数有的次起振有的次不起振。", ""]

out += ["## 4. 首次可行之前的搜索点", ""]
for key, desc, tid in ARMS:
    s = loaded[key][1]
    recs, pbp = s["records"], s["parameters_by_point"]
    first = next((r["index"] for r in recs if r.get("feasible")), None)
    pre = [r for r in recs if r["phase"] == "search" and (first is None or r["index"] < first)]
    dead = [r["index"] for r in pre if not (r.get("constraints") or {}).get(P) or r["constraints"][P] < 0.05]
    unstable = [r["index"] for r in pre if (r.get("constraints") or {}).get(P) and r["constraints"][P] >= 0.2 and 5.72 <= r["constraints"][F] <= 5.88]
    out.append(f"- **{key} 臂**首次可行在{'第 ' + str(first) + ' 次' if first else '本臂没有出现'}，之前有 {len(pre)} 个搜索点：无功率的 {len(dead)} 个 {dead}，带内有功率但波动超标的 {len(unstable)} 个 {unstable}。")
out += [""]

# 名额点
out += ["## 5. 名额点", "", "| 臂 | # | 提议者 | 角色 | 阴极 | Va kV | 腔半径 | 工作比 | 功率 GW | 频率 GHz | 效率 % | 可行 | LLM 预期 频率 / 效率 / 功率 | GP 裁判 可行概率 / 名次 | GP 本来会选 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for key in ("B′", "C"):
    policy, s = loaded[key]
    pbp = s["parameters_by_point"]
    for r in s["records"]:
        if not r.get("quota"):
            continue
        p, c, m = pbp[str(r["index"])], r.get("constraints") or {}, r.get("metrics") or {}
        judge = (r.get("selection_audit") or {}).get("gp_judge") or {}
        item = r["quota"].get("item") or {}
        expect = f"{g(item.get('expected_freq'))} / {g(item.get('expected_eff'), 1)} / {g(item.get('expected_power'))}" if item else "—"
        rank = f"{judge.get('feasible_prob'):.3f} / {judge.get('rank')}/{judge.get('pool')}" if judge.get("rank") else "—"
        out.append(f"| {key} | {r['index']} | {r['quota'].get('proposer')} | {r['quota'].get('role') or '—'} | {p['cathode_r']:.2f} | {p['Va'] / 1e3:.0f} | {p['anode_cavity_r']:.2f} | "
                   f"{policy.working_ratio_at(r['x']):.2f} | {g(c.get(P))} | {g(c.get(F))} | {g(m.get(E), 1)} | {'**是**' if r.get('feasible') else '否'} | {expect} | {rank} | {judge.get('selected_label')} |")
out += [""]

# LLM 的开局设计：预期对实测
policy, s = loaded["C"]
recs, pbp = s["records"], s["parameters_by_point"]
out += ["## 6. C 臂 LLM 开局设计：预期对实测", "", "| # | 腔半径 | 腔角 | 阴极 | 缝角 | 缝长 | 挡板角 | Va kV | 预期 频率 GHz / 效率 % | 实测 频率 GHz / 效率 % / 功率 GW | 频率差 | 可行 | 设计意图 |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for d in (s.get("warm_start") or {}).get("designs") or []:
    p = d.get("params") or {}
    hit = next((r for r in recs[:15] if all(abs(pbp[str(r["index"])][k] - p.get(k, 1e9)) < 1e-6 for k in p)), None)
    if hit is None:
        continue
    c, m = hit["constraints"], hit["metrics"]
    ef = d.get("expected_freq")
    gap = "" if ef is None or c.get(F) is None or (m.get(E) or 0) < 2 else f"{c[F] - ef:+.3f}"
    reason = (d.get("reason") or "").split("。")[0][:60]
    out.append(f"| {hit['index']} | {p['anode_cavity_r']:.2f} | {p['anode_cavity_angle']:.1f} | {p['cathode_r']:.2f} | {p['slot_angle']:.2f} | {p['slot_z2']:.1f} | {p['plug_angle']:.1f} | {p['Va'] / 1e3:.0f} | "
               f"{g(ef, 2)} / {g(d.get('expected_eff'), 0)} | {g(c.get(F))} / {g(m.get(E), 1)} / {g(c.get(P))} | {gap} | {'**是**' if hit['feasible'] else '否'} | {reason} |")
out += ["", f"模型 {s.get('warm_start', {}).get('model')}，提示词 {s.get('warm_start', {}).get('prompt_chars')} 字。", "",
        "## 7. 成绩单（最后一次名额时 LLM 看到的）", "", "```", __import__("engine.llm_hooks", fromlist=["quota_transcript_text"]).quota_transcript_text(policy, s), "```", "",
        "## 8. 文件", "", "- `backups\\bo_runs\\<任务 id>\\summary.json`（逐点记录、quota_log、warm_start）；`<任务 id>\\llm\\llm_log.jsonl`（LLM 调用）。",
        "- 启动脚本 `tools\\launch_r3.py`（plan / prepare / relay / status A|B|BP|C）；引擎 v0.4.0。"]

target = ROOT / "reports" / "THREE_ARM_DATA_20261204.md"
target.write_text("\n".join(out), encoding="utf-8")
print("写入", target, len(out), "行")
