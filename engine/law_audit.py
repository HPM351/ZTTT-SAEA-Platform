"""LLM 自报"用了哪条规律"与它的候选方向是否一致——验证 LLM 是否倾向于多报。

背景（2026-11-24 真实通道测试）：让 LLM 在输出里报告用了哪些规律，它一次报了全部 6 条，
但诊断里明确提到的只有 2 条。怀疑它把"看到了"说成"用了"。

做法：不读 LLM 的文字，只看它给的候选方向（数值）。
  只对【单变量、单调】的规律做判定——这类规律的"一致"有唯一的数值定义：
    规律说"X 增大 → 指标 Y 下降"，候选动了 X，就看候选想要的方向和规律推出来的方向是否相同。
  "候选想要的方向"不靠猜：由当前优化状态给出（定值指标偏低 = 要让它升，偏高 = 要让它降）。
  两条补偿规律和一条定性规律涉及两个变量的配合，"一致"没有唯一的数值定义，
  不做自动判定，记为 "not_checkable"——宁可少判，不硬凑结论。

每条被自报的规律得到三种结果之一：
  consistent   候选方向与规律相符
  contradicted 候选方向与规律相反   ← 多报的直接证据：嘴上说用了，手上反着来
  untouched    候选没动这个变量     ← 谈不上用没用
"""
import json
import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)


def _law_table(db_path):
    """{law_id: (vars, relation, sign_params)}；库不可用返回空表。"""
    try:
        db = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True)
        rows = db.execute("SELECT law_id, vars, relation, sign_params FROM laws").fetchall()
        db.close()
    except Exception:  # noqa: BLE001 红线：对账失败不影响候选
        return {}
    out = {}
    for lid, vars_, rel, sp in rows:
        try:
            out[lid] = (json.loads(vars_), rel, json.loads(sp or "{}"))
        except (TypeError, ValueError):
            continue
    return out


def _wanted_sign(diag_state, metric_wanted):
    """优化当前想让定值指标往哪边走：+1 升、-1 降、0 不需要动。"""
    if diag_state == "no_feasible_band_below":
        return +1
    if diag_state == "no_feasible_band_above":
        return -1
    return 0


def check_candidates(candidates, claimed_laws, diag_state, law_db):
    """对每条自报的单变量规律，判定它的候选方向是否与之相符。

    candidates: LLM 给的候选列表，每项含 "directions" {变量名: 分量}
    claimed_laws: LLM 自报用了的规律 id
    diag_state: kb_query.diagnose 给出的状态码
    law_db: 规律库路径
    返回 {law_id: {"result": consistent|contradicted|untouched|not_checkable", "detail": ...}}
    """
    laws = _law_table(law_db)
    verdict = {}
    for lid in claimed_laws:
        law = laws.get(lid)
        if law is None:
            verdict[lid] = {"result": "not_checkable", "detail": "规律不在库里"}
            continue
        vars_, rel, sign_params = law
        if rel != "monotone" or len(vars_) != 1 or "sign" not in sign_params:
            verdict[lid] = {"result": "not_checkable",
                            "detail": f"{rel} 型规律的一致性没有唯一的数值定义"}
            continue
        var = vars_[0]
        # 规律说 "var 增大 → 指标 变化 sign"。这里只处理定值型指标（由状态给出想要的方向）
        law_sign = 1 if sign_params["sign"] == "positive" else -1
        wanted = _wanted_sign(diag_state, None)
        if wanted == 0:
            verdict[lid] = {"result": "not_checkable", "detail": "定值指标已在带内，没有该走的方向"}
            continue
        # 要让指标走 wanted，var 应该往 wanted * law_sign 方向动
        expect = wanted * law_sign
        moved = [(c.get("directions", {}).get(var), c) for c in candidates]
        moved = [(d, c) for d, c in moved if isinstance(d, (int, float)) and abs(d) > 1e-9]
        if not moved:
            verdict[lid] = {"result": "untouched", "detail": f"候选都没动 {var}"}
            continue
        agree = sum(1 for d, _ in moved if (d > 0) == (expect > 0))
        total = len(moved)
        verdict[lid] = {
            "result": "consistent" if agree == total else ("contradicted" if agree == 0 else "mixed"),
            "detail": f"{var} 应往{'+' if expect > 0 else '-'}；动了它的候选 {agree}/{total} 个方向相符",
            "agree": agree, "total": total,
        }
    return verdict


def summarize(verdicts):
    """把逐次的判定汇总成一句可读的统计，写进任务收尾日志。"""
    from collections import Counter
    c = Counter(v["result"] for vs in verdicts for v in vs.values())
    n = sum(c.values())
    if not n:
        return "无自报的规律，无法对账"
    checked = c["consistent"] + c["contradicted"] + c["mixed"]
    return (f"自报规律共 {n} 次：方向相符 {c['consistent']}，相反 {c['contradicted']}，"
            f"部分相符 {c['mixed']}，候选未涉及 {c['untouched']}，无法自动判定 {c['not_checkable']}"
            + (f"；可判定的 {checked} 次里相符占 {c['consistent'] / checked:.0%}" if checked else ""))
