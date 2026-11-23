"""知识库检索的状态判定与检索词生成。

分工（2026-11-24 与用户定稿）：
- 规律库：始终在场，每个候选提示词都带适用的规律卡，约束候选方向（"不能怎么选"）
- 知识库：按需检索，检索词由当前优化状态生成，帮 LLM 理解"为什么卡住、往哪个机制上想"

检索词必须随状态变：之前用一句固定的话，46 个点查到的都是同样三段泛泛的概述。
"""
import logging

logger = logging.getLogger(__name__)


def _direction(value, low, high):
    """实测值相对目标带的位置。返回 'below' | 'above' | 'in' | None。"""
    if value is None:
        return None
    if value < low:
        return "below"
    if value > high:
        return "above"
    return "in"


def diagnose(policy, records):
    """根据 mode 判定优化当前卡在哪一类问题上。不认指标名，只认 mode 与实测值。

    返回 {"state": 状态码, "why": 一句人话说明, "hints": [检索用的物理关键词...]}。
    状态码按优先级从上到下判定：
      no_feasible_band_below  还没有可行点，定值指标偏低
      no_feasible_band_above  还没有可行点，定值指标偏高（过冲）
      no_feasible_other       还没有可行点，定值指标已在带内但别的约束不满足
      feasible_improving      已有可行点，主目标还在提升
      feasible_stalled        已有可行点，连续多个点没提升

    判定用"最新的几个点"而不是全部历史：搜索开始后一旦过冲，最新点已经说明问题，
    不能被敏感度阶段的大量旧点稀释（窄框 #20 冲到 6.0 后，若用多数票会一直判成"偏低"）。
    """
    feasible = [r for r in records if r.get("feasible")]
    targets = getattr(policy, "target_centers", {}) or {}
    n_init = len(policy.initial) if hasattr(policy, "initial") else 0
    search = [r for r in records if r.get("phase") == "search"]
    # 看最近的实测点：搜索阶段取最近 3 个；还没开始搜索则看敏感度阶段
    window = search[-3:] if len(search) >= 2 else records[-4:]
    band_status = {}
    for metric, center in targets.items():
        limit = next((b for b in policy.limits if b.metric == metric), None)
        low, high = (limit.low, limit.high) if limit else (center, center)
        vals = [r.get("constraints", {}).get(metric) for r in window]
        vals = [v for v in vals if v is not None]
        if not vals:
            continue
        sides = [_direction(v, low, high) for v in vals]
        # 最新点优先：最后一个点的位置就是结论；它若在带内再看倒数第二、三个
        last = sides[-1]
        if last != "in":
            band_status[metric] = last
        else:
            band_status[metric] = "in"
    del n_init

    below = [m for m, s in band_status.items() if s == "below"]
    above = [m for m, s in band_status.items() if s == "above"]

    # 检索词只用物理语言：知识库是手册和论文，混入变量名或优化术语会把语义检索带偏
    if not feasible:
        if below:
            return {"state": "no_feasible_band_below",
                    "why": f"尚无可行点，{', '.join(below)} 低于目标带",
                    "hints": ["谐振波长与谐振腔尺寸的关系", "孔槽形谐振腔参数计算", "缩短谐振波长"]}
        if above:
            return {"state": "no_feasible_band_above",
                    "why": f"尚无可行点，{', '.join(above)} 高于目标带（已过冲）",
                    "hints": ["谐振波长与谐振腔尺寸的关系", "增大谐振腔电感电容", "增大谐振波长"]}
        if targets:
            return {"state": "no_feasible_other",
                    "why": "定值指标已进带，但其他约束（波动、杂模比等）不满足",
                    "hints": ["模式竞争", "杂模抑制", "频率分隔度", "隔模带"]}
        return {"state": "no_feasible_no_target",
                "why": "尚无可行点，且没有定值型指标可判断方向",
                "hints": ["振荡稳定性", "工作特性"]}
    # 已有可行点：看最近 6 个点的累计最优有没有变化
    best_values = []
    best = None
    for r in records:
        if r.get("feasible") and r.get("objective") is not None:
            best = r["objective"] if best is None else (max(best, r["objective"]) if policy.sign > 0 else min(best, r["objective"]))
            best_values.append(best)
    recent = best_values[-6:]
    stalled = len(recent) >= 6 and (max(recent) - min(recent)) < 1e-9
    if stalled:
        return {"state": "feasible_stalled",
                "why": "已有可行点，但连续多个点主目标没有提升",
                "hints": ["电子效率的影响因素", "提高输出功率的途径", "能量输出器耦合"]}
    return {"state": "feasible_improving",
            "why": "已有可行点，主目标仍在提升",
            "hints": ["电子效率的影响因素", "输出功率与阳极电压电流的关系", "能量输出"]}


def build_query(policy, records):
    """返回 (检索词, 诊断 dict)。检索词 = 物理关键词，不含变量名、不含优化术语。"""
    diag = diagnose(policy, records)
    query = "磁控管 " + " ".join(diag["hints"][:3])
    diag["query"] = query
    return query, diag
