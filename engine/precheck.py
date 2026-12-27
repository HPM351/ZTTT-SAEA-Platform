"""开跑前的物理体检（《模块清洗_去留与参数清单》第 3 条的重做版，12-07）。点“启动”之后、建任务之前跑，只报告：不改配置、不仿真。

分工：
  大模型只做一件事：读管型描述和参数表，把参数对到物理角色（原来任务启动时单独调一次的规律绑定也并进这次调用）。
    拿不准的不硬认，留给用户在“物理角色”里手动指定。
  脚本算三件事：变量上下界的次序（阴极半径要小于阳极内半径）、电压范围够不够得着工作比窗口（按各个阴极半径算
    Buneman-Hartree 门槛，给出覆盖率）、基准值是不是贴着上下限。
  有发现时前端弹窗，用户选“跳过，照常跑”或“回去修改”。用户确认过的角色对应表按工程文件保存，下次同一根管子直接用。
任何一步没跑成都只是少一块：报告的 notes 里记一笔，不影响启动。
"""
import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
from time import time
from uuid import uuid4

import numpy as np

from . import lawlib, llm_store, tube_describe
from .bo_cold import DEFAULT_ROLES, ROLE_LABELS, ColdBO
from .tube_archive import ratio_conflict
from .tube_describe import valid_v_bh

logger = logging.getLogger(__name__)

# 引擎的角色与单位约定。量级筛选仅用于阻止误绑定，不是器件工作范围。
ROLE_HINTS = {
    "cathode_radius": "圆柱阴极发射面到器件轴线的半径，mm。区分直径、支撑和端帽尺寸",
    "voltage": "阴阳极间加速电压幅值，V。区分带符号电势与电压幅值",
    "anode_inner_radius": "互作用区阳极内缘到轴线的半径，叶片型结构取叶尖半径，mm",
    "magnetic_field": "用于互作用区的轴向磁通密度幅值，T。区分励磁电流与磁场强度 H",
    "cavity_radius": "从器件轴线量至阳极谐振腔外缘的半径，mm。区分孔腔自身半径、同轴腔尺寸",
    "slot_angle": "耦合缝的张角，°。区分阳极腔张角、叶片角和挡板角，结构不明确时留空",
}
# 管型描述里直接读出来的参数名
ROLE_FROM_TUBE = {"anode_inner_radius": "r_tip_expr", "cathode_radius": "cathode_r_expr"}
# 联合扰动的两对（同引擎 _initial_points）：腔半径配缝隙张角、阴极配电压
JOINT_PAIRS = (("cavity_radius", "slot_angle"), ("cathode_radius", "voltage"))
# 半径的次序：前一个必须小于后一个（互作用空间、叶片都得存在）
RADIUS_ORDER = (("cathode_radius", "anode_inner_radius"), ("anode_inner_radius", "cavity_radius"))
_ORDER_WHY = {"cathode_radius": "阴极顶到阳极上，没有互作用空间",
              "anode_inner_radius": "叶片顶端顶出腔外，阳极块成了实心"}
NEAR_BOUND = 0.05        # 基准值离上下限不到全量程的 5% 就算贴边
CATHODE_SAMPLES = 25     # 阴极范围上取多少个点算工作比的覆盖
ROLES_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）建模与优化的顾问。给你一台磁控管 PIC 仿真模型的结构描述和参数表，"
    "请把参数对到物理角色，并做规律变量的语义对应。优先依据结构、物理含义和单位，量级仅作辅助。"
    "这个器件没有的结构、拿不准的都给 null，不要硬对。只输出 JSON。"
)


def _fmt(value):
    return f"{float(value):.6g}"


def _range_of(policy, name):
    """参数在这根管子上的取值范围 (最小, 最大)，物理单位；固定参数两头一样。"""
    if name in policy.fixed:
        value = policy.fixed[name]
        return float(value), float(value)
    index = policy.names.index(name)
    return float(policy.low[index]), float(policy.high[index])


def _plausible(role, policy, name, r_tip=None):
    """大模型认的角色在量级上说不说得通（只拦明显离谱的，比如把电压认成一个半径、把角度认成腔半径）。
    r_tip 是管型描述读到的阳极内半径：阴极不能整个不小于它，腔半径不能整个不大于它。"""
    low, high = _range_of(policy, name)
    window = {"voltage": (2e4, 2e6), "magnetic_field": (0.05, 5.0)}.get(role)
    if window:
        return high >= window[0] and low <= window[1]
    if role == "slot_angle":
        return 0 <= low <= high <= 360
    if not 0 < (low + high) / 2 < 500:          # 半径：mm 量级
        return False
    if r_tip:
        if role == "cavity_radius" and high < r_tip:
            return False
        if role == "cathode_radius" and low >= r_tip:
            return False
        if role == "anode_inner_radius" and not 0.8 * r_tip <= (low + high) / 2 <= 1.2 * r_tip:
            return False
    return True


# ---------- 按工程保存的东西 ----------

def _tube_key(cst_path):
    from .job_files import project_identity
    key, revision = project_identity(cst_path)
    if revision:
        key += "|" + revision
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:16]


from project_config import get_bo_runs_dir


def staging_folder(cst_path, run_root=None):
    """体检结果、角色表和调用记录按路径与版本区分。任务传入配置，单独查询可传路径。"""
    root = Path(run_root) if run_root is not None else get_bo_runs_dir()
    return root / ("_precheck_" + _tube_key(cst_path))


def advisor(cst_path, run_root=None):
    """体检用的大模型通道：调用记录落在归档根目录下这个工程的暂存目录里（用户确认后启动任务时再抄一份进任务记录）。"""
    from .llm_advisor import LLMAdvisor
    return LLMAdvisor(task_id=staging_folder(cst_path, run_root).name, run_root=run_root)


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def saved_roles(cst_path, run_root=None):
    """这根管子上次确认过的角色对应表 {角色: 参数名}；没有返回空字典。"""
    data = _read_json(staging_folder(cst_path, run_root) / "roles.json") or {}
    roles = data.get("roles")
    return {str(k): str(v) for k, v in roles.items()} if isinstance(roles, dict) else {}


def _save_roles(cst_path, run_root, roles, config=None):
    """工程模式下所有确认值都要保留。旧模式仍省略引擎自动采用的默认名。"""
    project_mode = (((config or {}).get("algo") or {}).get("bo") or {}).get("roleMode") == "project"
    keep = {role: name for role, name in roles.items()
            if role in ROLE_LABELS and name and (project_mode or name != DEFAULT_ROLES[role])}
    folder = staging_folder(config or cst_path, run_root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "roles.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"cst_path": str(cst_path), "saved_at": datetime.now().isoformat(timespec="seconds"),
                                     "roles": keep}, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def with_saved_roles(config_dict, run_root=None):
    """把上次确认过的角色对应表并进配置（页面上手动指定的优先，参数表里已经没有的名字不用）。返回同一个 dict。"""
    if (config_dict["algo"].get("bo") or {}).get("precheckId"):
        # 这次体检确认的映射已在 validate_precheck 中恢复，不再混入其他体检后来保存的映射。
        return config_dict
    saved = saved_roles(config_dict, run_root)
    if saved:
        known = {p["name"] for p in config_dict.get("paramsList") or []}
        bo = config_dict["algo"].setdefault("bo", None) or {}
        config_dict["algo"]["bo"] = bo
        manual = bo.get("roles") or {}
        # 用户把某参数分配给别的角色时，不用上次的绑定把同一参数占用两次。
        bo["roles"] = {**{k: v for k, v in saved.items()
                           if k in ROLE_LABELS and v in known and v not in manual.values()}, **manual}
    return config_dict


# ---------- 认角色 ----------

def resolve_roles(policy, info, saved):
    """角色对应表，依次采用手动指定、上次确认和几何读数。只有兼容模式回退到旧参数名。
    返回 ({角色: 参数名}, {角色: 来源})，只收这根管子上确实有的参数。"""
    known = set(policy.names) | set(policy.fixed)
    bo = policy.config["algo"].get("bo") or {}
    manual = bo.get("roles") or {}
    roles, sources = {}, {}
    geometry = {role: info.get(key) for role, key in ROLE_FROM_TUBE.items()}
    proposals = [("手动指定", manual), ("上次确认的", saved), ("管型描述", geometry)]
    if bo.get("roleMode") != "project":
        proposals.append(("默认名", DEFAULT_ROLES))
    for source, proposed in proposals:
        for role in ROLE_LABELS:
            name = proposed.get(role)
            if (role not in roles and isinstance(name, str) and name.strip() in known
                    and name.strip() not in roles.values()):
                roles[role], sources[role] = name.strip(), source
    return roles, sources


def _review_role_hints(policy, roles, sources, findings, metadata):
    """将本地候选与已确认的映射分开。存在歧义、说明或单位冲突时留给用户选择。"""
    hints = tube_describe.parameter_role_hints(policy.config.get("cstPath"), [*policy.names, *policy.fixed], metadata=metadata)
    project_mode = (policy.config["algo"].get("bo") or {}).get("roleMode") == "project"
    manual_only, reserved = set(), set()
    for hint in hints:
        role = hint["role"]
        selected = roles.get(role)
        candidates = hint["candidates"]
        if selected and sources.get(role) != "默认名":
            # 人工、历史确认或几何读数优先。只提示这个参数自身的单位冲突。
            candidates = [row for row in candidates if row["name"] == selected and row["compatible"] is False]
            if not candidates:
                continue
        conflict = any(row["compatible"] is False for row in candidates)
        uncertain = conflict or hint["ambiguous"]
        if not uncertain and (selected or (not project_mode and candidates[0]["source"] == "参数名")):
            continue
        manual_only.add(role)
        reserved.update(row["name"] for row in candidates)
        names = "、".join(f"{row['name']}（{row['unit'] or '单位未声明'}）" for row in candidates)
        why = "单位冲突" if conflict else "指向不唯一" if hint["ambiguous"] else f"根据{candidates[0]['source']}匹配"
        state = f"当前按{sources[role]}使用 {selected}" if selected else "未自动绑定"
        findings.append({"kind": "role_hint", "severity": "warn" if uncertain else "info",
                         "text": f"{hint['label']}（{hint['unit']}）{why}，候选为 {names}。{state}，请在物理角色中核对。"})
    return manual_only, reserved


def roles_prompt(policy, described, cst_path, asked, block, roles=None):
    """合并调用的提示词：管型节、参数表、已确定的物理角色（含用户补充的角色）、要认的角色、规律绑定。"""
    parts = []
    if described is not None:
        try:
            parts.append("## 管型结构（脚本从 CST 工程的建模历史树算出；长度 mm、角度 °；不使用任何历史仿真数据）\n"
                         + tube_describe.tube_section(cst_path, policy, described=described))
        except Exception:  # noqa: BLE001
            logger.exception("体检：管型节生成失败，提示词不带管型")
    rows = []
    for p in policy.config["paramsList"]:
        span = (f"{_fmt(p['min'])}–{_fmt(p['max'])}，基准 {_fmt(p['val'])}（优化变量）" if p["opt"]
                else f"固定 {_fmt(p['val'])}")
        rows.append(f"- {p['name']}：{span}")
    parts.append("## 参数表（引擎角色要求 mm / V / deg / T，不能据此假定工程实际单位。单位冲突时留空。）\n" + "\n".join(rows))
    # 已经对应上的角色和用户自己补充的说明：规律里的变量按它对应，还没认出的角色也参考（12-21）
    table = tube_describe.role_text(policy, roles)
    if table:
        parts.append("## 已确定的物理角色（引擎按角色认参数；规律里的变量按它对应，不用再认）\n" + table)
    if asked:
        parts.append("## 一、认物理角色\n引擎按物理角色找参数。把下面还没认出的角色对到参数名（优化变量、固定参数都可以）：\n"
                     + "\n".join(f"- {role}：{ROLE_LABELS[role]}——{ROLE_HINTS[role]}" for role in asked))
    if block:
        parts.append(("## 二、规律绑定" if asked else "## 规律绑定")
                     + "\n（绑定的目标只能是上面标了“优化变量”的参数）" + block)
    parts.append('## 输出 JSON\n{"roles": {"角色名": {"name": "参数名或 null", "confidence": "high|medium|low"}},\n '
                 + (lawlib.BINDING_SHAPE + ',\n ' if block else '') + '"note": "一句话：哪里拿不准"}')
    return "\n\n".join(parts)


def _recognized(policy, asked, payload, info=None, assigned=None):
    """从大模型的回复里取角色：参数名要在参数表里、量级要对、它自己的把握不能是 low。返回 (采用的, 没采用的和原因)。"""
    taken, rejected = {}, {}
    given = payload.get("roles") if isinstance(payload, dict) else None
    for role in asked:
        item = given.get(role) if isinstance(given, dict) else None
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        if name not in set(policy.names) | set(policy.fixed):
            rejected[role] = f"它对到了 {name}，参数表里没有这个名字"
        elif str(item.get("confidence", "")).lower() not in lawlib.ACCEPTED_CONFIDENCE:
            rejected[role] = "它自己把握不大"
        elif not _plausible(role, policy, name, (info or {}).get("r_tip")):
            rejected[role] = f"它对到了 {name}，量级不对"
        else:
            taken[role] = name
    # 两个角色都落到同一参数时不根据遍历次序猜谁是正确的。
    names = list(taken.values())
    for role, name in list(taken.items()):
        if name in (assigned or {}).values() or names.count(name) > 1:
            rejected[role] = f"参数 {name} 同时对应多个角色，需手动确认"
            del taken[role]
    return taken, rejected


def recognize(policy, described, cst_path, asked, block, advisor, roles=None):
    """认角色和规律绑定合成的一次调用。返回 (回复里的 JSON 或 None, 这次调用的信息)；任何失败都是 (None, 信息)。"""
    prompt = roles_prompt(policy, described, cst_path, asked, block, roles)
    info = {"prompt": prompt}
    try:
        # 关着思考、要得快：用户正等着启动，不按任务里那套 600 秒超时
        result = advisor.ask(ROLES_SYSTEM, prompt, thinking="disabled", tag="precheck", want_json=True,
                             timeout=120, retries=1)
    except Exception as exc:  # noqa: BLE001 红线：大模型环节任何异常不挡启动
        logger.exception("体检：认角色的大模型调用出错")
        return None, {**info, "error": f"调用出错（{type(exc).__name__}）"}
    if not result:
        return None, {**info, "error": "没有给出能解析的回复"}
    meta = result.get("meta") or {}
    payload = result.get("json")
    return payload, {**info, "model": meta.get("model"), "latency_s": meta.get("latency_s"),
                     "fell_back": bool(meta.get("fell_back")), "call_id": meta.get("call_id"),
                     "note": str(payload.get("note") or "") if isinstance(payload, dict) else ""}


# ---------- 脚本算的三件事 ----------

def _radius_span(policy, role, roles, info, fallback=None):
    """这个角色的半径在这根管子上的范围 (最小, 最大)：参数表里有就取参数的；阴极和阳极内半径取不到时用管型描述读到的数
    （配置里显式给了的优先）。"""
    name = roles.get(role)
    if name:
        return _range_of(policy, name)
    value = fallback or info.get({"cathode_radius": "cathode_r", "anode_inner_radius": "r_tip"}.get(role))
    return (float(value), float(value)) if value else None


def order_checks(policy, roles, info):
    """变量上下界的次序：阴极半径要小于阳极内半径，阳极内半径要小于阳极腔半径。给出不成立的那一段占多少。"""
    findings = []
    if (info or {}).get("radius_conflict") or getattr(policy, "radius_conflict", False):
        return findings
    for small, large in RADIUS_ORDER:
        s, l = _radius_span(policy, small, roles, info), _radius_span(policy, large, roles, info)
        if not s or not l or s[0] <= 0 or l[0] <= 0:
            continue
        if s[1] < l[0]:
            continue
        share = 1.0 if s[0] >= l[0] else (s[1] - l[0]) / (s[1] - s[0])
        label_s, label_l = ROLE_LABELS[small], ROLE_LABELS[large]
        text = (f"{label_s} {_fmt(s[0])} mm 不小于{label_l} {_fmt(l[0])} mm" if s[0] == s[1] else
                f"{label_s} {_fmt(s[0])}–{_fmt(s[1])} mm，{label_l}最小 {_fmt(l[0])} mm：{label_s}不小于{label_l}的那一段占它范围的 {share:.0%}")
        findings.append({"kind": "order", "severity": "warn" if share >= 0.5 else "info",
                         "text": f"{text}。按同轴半径定义且{label_l}取下限时，这样的组合几何上不成立（{_ORDER_WHY[small]}）"})
    return findings


def working_ratio_coverage(policy, roles, info):
    """电压范围够不够得着工作比窗口。阴极范围上逐点算 π 模 Buneman-Hartree 门槛（按引擎参考频率，阳极内半径和磁场取基准值——
    它们是优化变量时每个设计按自己的值，这里只看个大概），电压范围除以门槛就是够得着的工作比范围，再看和窗口重叠多少。
    返回算出来的数；工作比约束这次不生效、或者管子参数不全算不了时返回 None。"""
    wr = policy.physics.get("workingRatio")
    if wr is None or ratio_conflict(policy, info) or not policy._tube_inputs_ready():
        return None
    values = {**policy.physical(policy.anchor), **policy.fixed}
    r_a = values.get(roles.get("anode_inner_radius"), wr["rA"])
    b = values.get(roles.get("magnetic_field"), wr["b"])
    cathode = _radius_span(policy, "cathode_radius", roles, info, fallback=wr.get("rC"))
    low_v, high_v = _range_of(policy, policy.named("voltage"))
    window = wr["high"] - wr["low"]

    def at(r_c):
        """(够得着窗口的比例, 电压范围对应的工作比下限, 上限)"""
        threshold = valid_v_bh(wr["f0"], r_a, r_c, b, wr["n"] // 2)
        if threshold is None:
            return 0.0, None, None
        reach_low, reach_high = low_v / 1e3 / threshold, high_v / 1e3 / threshold
        cover = (min(reach_high, wr["high"]) - max(reach_low, wr["low"])) / window
        return min(max(cover, 0.0), 1.0), reach_low, reach_high

    if cathode is None or cathode[1] <= 0 or low_v <= 0 or high_v < low_v:
        return None

    def edge(outside, inside):
        """从够不着的一点到够得着的一点，二分找出“刚好够得着整个窗口”的阴极半径。"""
        for _ in range(40):
            middle = (outside + inside) / 2
            if at(middle)[0] >= 1 - 1e-9:
                inside = middle
            else:
                outside = middle
        return inside

    grid = np.linspace(cathode[0], cathode[1], CATHODE_SAMPLES) if cathode[1] > cathode[0] else [cathode[0]]
    rows = [(float(r_c), *at(float(r_c))) for r_c in grid]
    if not any(row[2] is not None for row in rows):
        return None
    # 门槛随阴极半径单调下降，电压范围对应的工作比整体往右挪，所以“够得着整个窗口”的阴极是连着的一段
    full = [i for i, row in enumerate(rows) if row[1] >= 1 - 1e-9]
    segment = None
    if full:
        lo = cathode[0] if full[0] == 0 else edge(rows[full[0] - 1][0], rows[full[0]][0])
        hi = cathode[1] if full[-1] == len(rows) - 1 else edge(rows[full[-1] + 1][0], rows[full[-1]][0])
        segment = (lo, hi)
    worst = min((row for row in rows if row[2] is not None), key=lambda row: row[1])
    baseline = values.get(roles.get("cathode_radius")) if roles.get("cathode_radius") in policy.names else None
    baseline_at = at(float(baseline)) if baseline is not None else None
    return {"low": wr["low"], "high": wr["high"], "low_v": low_v, "high_v": high_v, "r_a": r_a, "b": b,
            "n": wr["n"], "f0": wr["f0"], "cathode": cathode, "rows": rows, "full": segment, "worst": worst,
            # 整段够得着的阴极占阴极范围多少（按长度算，不是按取点数）
            "full_share": (0.0 if segment is None else 1.0 if len(rows) == 1
                           else (segment[1] - segment[0]) / (cathode[1] - cathode[0])),
            "baseline": baseline_at[0] if baseline_at and baseline_at[1] is not None else None}


def _ratio(value):
    return f"{float(value):.3g}"


def _cathode(value):
    return _fmt(round(float(value), 2))


def coverage_finding(coverage):
    """把覆盖的数写成一条发现；整个阴极范围都够得着时不写。"""
    if coverage["full"] is not None and coverage["full_share"] >= 1 - 1e-9:
        return None
    low, high = coverage["low"], coverage["high"]
    voltage = f"电压 {_fmt(coverage['low_v'] / 1e3)}–{_fmt(coverage['high_v'] / 1e3)} kV"
    how = (f"门槛按 {_fmt(coverage['f0'])} GHz、阳极内半径 {_fmt(coverage['r_a'])} mm、磁场 {_fmt(coverage['b'])} T、"
           f"{coverage['n']} 腔的 π 模算")
    worst_rc, worst_cover, reach_low, reach_high = coverage["worst"]
    if len(coverage["rows"]) == 1:
        reach = (f"对应工作比 {_ratio(reach_low)}–{_ratio(reach_high)}，够得着窗口的 {worst_cover:.0%}"
                 if reach_low is not None else "门槛算不出正数")
        text = f"工作比窗口 {_fmt(low)}–{_fmt(high)}：{voltage}，在阴极 {_cathode(worst_rc)} mm 处{reach}（{how}）"
    else:
        full = coverage["full"]
        valid = sum(row[2] is not None for row in coverage["rows"])
        head = (f"估计阴极 {_cathode(full[0])}–{_cathode(full[1])} mm 这一段够得着整个窗口（占阴极范围的 "
                f"{coverage['full_share']:.0%}）" if full else f"在 {valid} 个可计算的阴极半径采样点中未发现完整覆盖")
        if valid < len(coverage["rows"]):
            head += f"，另有 {len(coverage['rows']) - valid} 个采样点无法计算参考电压"
        text = (f"工作比窗口 {_fmt(low)}–{_fmt(high)}：{voltage}，{head}；阴极 {_cathode(worst_rc)} mm 处只够得着 "
                f"{worst_cover:.0%}"
                + (f"（那里的电压只对应工作比 {_ratio(reach_low)}–{_ratio(reach_high)}）"
                   if reach_low is not None else "（该处门槛无法计算）")
                + (f"；基准点的阴极处够得着 {coverage['baseline']:.0%}" if coverage["baseline"] is not None else "")
                + f"（{how}）")
    text += "。这只表示对设定工作比窗口的覆盖，不能据此判断起振或效率"
    warn = (coverage["baseline"] is not None and coverage["baseline"] < 1 - 1e-9) or coverage["full"] is None
    return {"kind": "working_ratio", "severity": "warn" if warn else "info", "text": text}


def baseline_checks(policy):
    """基准值贴着上下限的优化变量：往这一侧几乎没得调，联合扰动的点也会被跳过。"""
    anchor = policy.physical(policy.anchor)
    findings = []
    for i, name in enumerate(policy.names):
        side, share = ("下限", policy.anchor[i]) if policy.anchor[i] <= 0.5 else ("上限", 1 - policy.anchor[i])
        if share >= NEAR_BOUND:
            continue
        gap = anchor[name] - policy.low[i] if side == "下限" else policy.high[i] - anchor[name]
        findings.append({"kind": "baseline", "severity": "info",
                         "text": f"{name} 的基准值 {_fmt(anchor[name])} 贴着{side}（差 {_fmt(gap)}，全量程的 {share:.0%}），"
                                 "往这一侧几乎没得调"})
    return findings


# ---------- 整个流程 ----------

def run(config_dict, advisor=None, run_root=None):
    """跑一遍体检，返回给前端的报告：
      state    passed（没有发现）/ findings（有发现，等用户选）/ unavailable（没跑成，原因在 reason 里）
      roles    [{role, label, name, source}]  六个角色各对到了哪个参数、谁认的（name 为空是没认出）
      findings [{kind, severity, text}]       severity 是 warn（提醒）或 info（提示）
      notes    没跑成的那些步骤，给日志用
    不抛异常：里面任何一步失败都只是少一块。"""
    started = time()
    cst_path = str(config_dict.get("cstPath") or "")
    notes, findings = [], []
    report = {"state": "passed", "roles": [], "findings": findings, "notes": notes, "tube": {}, "llm": None}
    try:
        policy = ColdBO(config_dict)
    except Exception as exc:  # noqa: BLE001 配置本身不成立：留给启动接口去报错
        report.update(state="unavailable", reason=f"配置没通过引擎的检查：{exc}")
        return report

    described, info = None, {}
    try:
        if not policy.check_project_units(cst_path):
            described = tube_describe.describe(cst_path, policy)
            info = described[2] or {}
            policy.field_conflict = bool(info.get("field_conflict"))
            policy.radius_conflict = bool(info.get("radius_conflict"))
            if policy.field_conflict or policy.radius_conflict:
                areas = "、".join(k for k, v in (("磁场", policy.field_conflict), ("半径", policy.radius_conflict)) if v)
                findings.append({"kind": "physics_conflict", "severity": "warn",
                                 "text": f"工程建模历史与{areas}角色不能相互确认。已跳过工作比覆盖估算，请核对场定义、几何及角色。"})
    except tube_describe.IncompatibleTubeUnits as exc:
        policy.disable_tube_physics(exc)
    except Exception as exc:  # noqa: BLE001
        info = {}
        notes.append(f"管型描述没读出来（{type(exc).__name__}: {str(exc)[:60]}）：角色只能按名字认或用手动指定的；"
                     "阳极内半径、磁场、阴极半径按“物理角色”对应的参数取，腔数用手填的")

    saved = saved_roles(config_dict, run_root)
    roles, sources = resolve_roles(policy, info, saved)
    metadata = tube_describe.role_metadata(cst_path)
    # 上次确认或几何识别补入的角色，首次按任务配置查单位时还没有。
    conflicts = tube_describe.role_unit_conflicts(metadata[0], roles)
    if conflicts and not policy.unit_conflict:
        policy.disable_tube_physics("，".join(conflicts.values()))
    manual_only, reserved = _review_role_hints(policy, roles, sources, findings, metadata)
    asked = [] if policy.unit_conflict else [r for r in ROLE_LABELS if r not in roles and r not in manual_only]
    rejected = {}                      # 大模型给了答案但没通过的，连同原因说给用户

    # 大模型：认剩下的角色，顺带做规律绑定（合成一次调用）
    prompt = ""
    values = {**policy.physical(policy.anchor), **policy.fixed}
    try:
        llm = (config_dict["algo"].get("bo") or {}).get("llmAssist") or {}
        use_library = not policy.unit_conflict and (llm.get("warmStart") or {}).get("laws") is None
        work, block = lawlib.binding_block(policy.names, values) if use_library else (None, "")
    except Exception:  # noqa: BLE001 红线：规律库任何异常静默降级
        logger.exception("体检：读规律库失败，这次不做绑定")
        work, block = None, ""
    if asked or work:
        if advisor is None or not getattr(advisor, "available", False):
            notes.append("大模型不可用，没认出的角色可以在“物理角色”里手动指定"
                         + ("，规律绑定留给任务启动时做" if work else ""))
        else:
            payload, call = recognize(policy, described, cst_path, asked, block, advisor, roles)
            prompt = call.get("prompt") or ""
            report["llm"] = {k: call.get(k) for k in ("model", "latency_s", "fell_back", "error")}
            if payload is None:
                notes.append(f"大模型这一次没答上来（{call.get('error')}）：没认出的角色可以手动指定")
                if work:
                    # 合并的那一次没成：规律绑定按原来的办法单独做一次，任务启动时就不用再调
                    lawlib.agent_bind(policy.names, advisor, values=values, scope=config_dict)
            else:
                taken, rejected = _recognized(policy, asked, payload, info, assigned=roles)
                rejected.update(tube_describe.role_unit_conflicts(metadata[0], taken))
                for role, name in list(taken.items()):
                    if name in reserved or role in rejected:
                        rejected.setdefault(role, f"参数 {name} 需按工程说明手动核对")
                        del taken[role]
                        continue
                    roles[role], sources[role] = name, "大模型"
                if work:
                    try:
                        lawlib.store_binding(policy.names, work, payload, scope=config_dict)
                    except Exception:  # noqa: BLE001
                        logger.exception("体检：规律绑定写库失败")
                if call.get("note"):
                    report["llm"]["note"] = call["note"]
                # 这次调用怎么被采用（认出了哪些角色、哪些没通过和原因、它的备注）记进任务库的调用记录
                llm_store.explain(call.get("call_id"), None, (
                    "开跑前体检（认物理角色和规律绑定合成的一次调用）："
                    + ("采用 " + "、".join(f"{ROLE_LABELS[r]} = {n}" for r, n in taken.items()) if taken else "没有新认出的角色")
                    + ("；没通过：" + "，".join(f"{ROLE_LABELS[r]}（{why}）" for r, why in rejected.items()) if rejected else "")
                    + (f"；它的备注：{call.get('note')}" if call.get("note") else "") + "。"),
                    {"roles_taken": taken, "roles_rejected": rejected, "note": call.get("note")},
                    task_id=getattr(advisor, "task_id", None))

    # 角色齐了再重算一遍物理约束（工作比约束要认出电压才建），然后把管子参数交给策略对象——
    # 和任务启动时 prepare_warm_start 做的一样，下面判断哪些模块这次不生效要用。
    # 用户手填腔数优先，其余按管型描述及角色对应参数补齐。
    policy.roles.update(roles)
    options = policy.config["algo"].get("bo") or {}
    policy.physics = policy._physics_options(options.get("physics"))
    policy.quota = policy.physics.get("quota")
    try:
        policy.set_tube_parameters(cavities=info.get("n"), anode_inner_radius=info.get("r_tip"),
                                   cathode_radius=info.get("cathode_r"))
    except Exception:  # noqa: BLE001
        logger.exception("体检：管子参数交给策略对象失败")

    # 脚本的三件事，外加引擎自己能说出来的“这次不生效”
    missing = [role for role in ROLE_LABELS if role not in roles]
    if missing:
        text = "没认出的物理角色：" + "、".join(
            ROLE_LABELS[role] + (f"（{rejected[role]}）" if role in rejected else "") for role in missing)
        findings.append({"kind": "role", "severity": "info", "text": text})
    for note in policy.idle_modules():
        conflict = bool(policy.unit_conflict and policy.unit_conflict in note)
        findings.append({"kind": "idle", "severity": "warn" if conflict else "info", "text": f"这次不生效：{note}"})
    if policy.joint_perturbation and len(policy.names) < 2:
        findings.append({"kind": "pair", "severity": "info", "text": "只有一个优化变量，无联合扰动点"})
    elif not policy.joint_perturbation:
        findings.append({"kind": "pair", "severity": "info", "text": "开局不带联合扰动点（纯铺开）"})
    else:
        pairs = sum(1 for a, b in JOINT_PAIRS if policy.variable(a) and policy.variable(b))
        if pairs < len(JOINT_PAIRS):
            findings.append({"kind": "pair", "severity": "info",
                             "text": f"开局的联合扰动只有 {pairs} 对" + ("" if pairs else "，改成同时扰动前两个变量")
                                     + "（腔半径、缝隙张角、阴极半径、电压都是优化变量时是两对）"})
    if not policy.unit_conflict:
        findings.extend(order_checks(policy, roles, info))
    try:
        coverage = working_ratio_coverage(policy, roles, info)
        finding = coverage_finding(coverage) if coverage else None
        if coverage is None and not ratio_conflict(policy, info) and policy._tube_inputs_ready():
            notes.append("工作比门槛无法有效计算，请检查目标频率、腔数、半径、磁场和电压的单位及范围")
        if finding:
            findings.append(finding)
    except Exception:  # noqa: BLE001
        logger.exception("体检：工作比覆盖算不出来")
        notes.append("工作比的覆盖没算出来")
    findings.extend(baseline_checks(policy))
    findings.sort(key=lambda finding: finding["severity"] != "warn")     # 提醒排在前面，同类里保持原顺序

    report["roles"] = [{"role": role, "label": ROLE_LABELS[role], "name": roles.get(role), "source": sources.get(role)}
                       for role in ROLE_LABELS]
    # 腔数和阳极内半径最终用的是多少、从哪来的（手填 / 管型描述 / 角色表）：界面拿它告诉用户，免得看着像没认出
    wr = policy.physics.get("workingRatio") or {}
    report["tube"] = {"cavities": policy.band["cavities"] if policy.band["cavities"] is not None else wr.get("n"),
                      "anode_inner_radius": wr.get("rA"), "sources": dict(policy.tube_sources)}
    report["state"] = "findings" if findings else "passed"
    report["seconds"] = round(time() - started, 1)
    try:
        report["precheckId"] = _stage(cst_path, run_root, report, prompt, config_dict)
    except OSError:
        logger.exception("体检：结果没存下来，无法确认这一次的报告")
        report.update(state="unavailable", reason="体检结果未能保存，无法核对配置")
    return report


def _confirmed_roles(config, report):
    inferred = {r["role"]: r["name"] for r in report["roles"] if r.get("name")}
    return {**inferred, **((config["algo"].get("bo") or {}).get("roles") or {})}


def _config_hash(config, report):
    """前端会回填识别出的映射。把回填前后等价的配置规范成同一份，再比较。"""
    bo = dict(config["algo"].get("bo") or {}, roles=_confirmed_roles(config, report))
    for key in ("precheckId", "precheckDecision"):
        bo.pop(key, None)
    payload = dict(config, algo=dict(config["algo"], bo=bo))
    # 工程版本已包含在暂存目录标识中，旧客户端可不传回版本字段。
    payload.pop("projectRevision", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _stage(cst_path, run_root, report, prompt="", config=None):
    """每次预检独立保存，同时保留旧客户端使用的最近一份报告。"""
    folder = staging_folder(config or cst_path, run_root)
    folder.mkdir(parents=True, exist_ok=True)
    key = uuid4().hex
    content = json.dumps({
        "precheckId": key, "configHash": _config_hash(config, report) if config else None,
        "ts": time(), "cst_path": str(cst_path), "state": report.get("state"), "roles": report.get("roles") or [],
        "findings": report.get("findings") or [], "notes": report.get("notes") or [], "llm": report.get("llm"),
        "tube": report.get("tube") or {},
        "prompt": prompt, "seconds": report.get("seconds"),
    }, ensure_ascii=False, indent=2)
    (folder / f"{key}.json").write_text(content, encoding="utf-8")
    temporary = folder / f"{key}.tmp"
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(folder / "last.json")
    return key


def _staged_report(config, run_root):
    key = ((config.get("algo") or {}).get("bo") or {}).get("precheckId")
    if key and (len(key) != 32 or any(c not in "0123456789abcdef" for c in key)):
        return None
    staged = _read_json(staging_folder(config, run_root) / f"{key or 'last'}.json")
    if key and (not staged or staged.get("precheckId") != key):
        return None
    return staged


def staged_report(config, run_root=None):
    """这次启动用的那份体检报告（读不出来或对不上就是 None）。收尾复盘用它认角色的来源，读不出来只少一份出处。"""
    try:
        return _staged_report(config, run_root)
    except Exception:  # noqa: BLE001 红线：体检报告读不出来不挡复盘
        logger.exception("体检报告读取失败")
        return None


def validate_precheck(config, run_root=None):
    """只接受与本次启动配置相符的体检。旧客户端省略编号时也必须匹配配置摘要。"""
    bo = config["algo"].get("bo") or {}
    decision = bo.get("precheckDecision")
    if not decision and not bo.get("precheckId"):
        return
    staged = _staged_report(config, run_root)
    if (not staged or not staged.get("precheckId") or not isinstance(staged.get("roles"), list) or not decision
            or staged.get("state") != ("passed" if decision == "passed" else "findings")
            or staged.get("configHash") != _config_hash(config, staged)):
        raise ValueError("体检结果与当前配置不符或已失效，请重新体检")
    bo["precheckId"] = staged["precheckId"]
    bo["roles"] = _confirmed_roles(config, staged)


def report_text(staged, decision):
    """写进任务记录的正文（任务记录抽屉里“开跑前体检”那一条）。"""
    lines = ["开跑前体检（点“启动”之后、建任务之前做的，只报告、不改配置）。",
             "用户的选择：" + ("没有发现，照常跑" if decision == "passed" else "看过这些发现，选择跳过、照常跑"),
             "认出的角色：" + "；".join(
                 f"{r.get('label') or r.get('role')} = {r['name']}（{r.get('source')}）" if r.get("name")
                 else f"{r.get('label') or r.get('role')}：没认出" for r in staged.get("roles") or [])]
    # 腔数和阳极内半径最终用的是多少、从哪来的（12-21）
    tube, sources = staged.get("tube") or {}, (staged.get("tube") or {}).get("sources") or {}
    used = [f"腔数 {tube['cavities']:g}（{sources.get('cavities', '配置')}）"] if tube.get("cavities") else []
    if tube.get("anode_inner_radius"):
        used.append(f"阳极内半径 {tube['anode_inner_radius']:g} mm（{sources.get('rA', '配置')}）")
    if used:
        lines.append("管子参数用的是：" + "；".join(used))
    findings = staged.get("findings") or []
    if findings:
        lines.append(f"发现 {len(findings)} 项：")
        lines += [f"{k}. [{'提醒' if f.get('severity') == 'warn' else '提示'}] {f['text']}" for k, f in enumerate(findings, 1)]
    else:
        lines.append("没有发现问题。")
    if staged.get("notes"):
        lines.append("没跑成的步骤：" + "；".join(staged["notes"]))
    return "\n".join(lines)


def record_in_task(task_id, config_dict, decision, run_root=None):
    """任务启动时调用（启动请求里带着 precheckDecision，说明用户在体检之后确认过角色对应表）：角色表按工程存下来，
    体检的结果和用户的选择记进这个任务的大模型调用记录。找不到这个工程上一次的体检结果时什么都不做，返回 False。"""
    cst_path = str(config_dict.get("cstPath") or "")
    staged = _staged_report(config_dict, run_root)
    if not staged:
        return False
    try:
        _save_roles(cst_path, run_root, {r["role"]: r.get("name") for r in staged.get("roles") or []}, config_dict)
        root = Path(run_root) if run_root is not None else get_bo_runs_dir()
        folder = root / task_id / "llm"
        folder.mkdir(parents=True, exist_ok=True)
        call = staged.get("llm") or {}
        entry = {"ts": time(), "task_id": task_id, "tag": "precheck", "model": call.get("model"),
                 "thinking": "disabled", "latency_s": call.get("latency_s"), "fell_back": call.get("fell_back"),
                 "usage": None, "prompt": str(staged.get("prompt") or ""), "response": report_text(staged, decision),
                 "reasoning": ""}
        with open(folder / "llm_log.jsonl", "a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.exception("[%s] 体检记录没写进任务", task_id)
    # 同一条也进任务库（llm_calls 表）：按任务回溯每一步的原因时，体检的这一条和别的调用放在一处
    llm_store.record(task_id, entry, explanation=(
        "开跑前体检的结果和用户的选择（点“启动”之后、建任务之前做的，只报告、不改配置）：用户的选择是"
        + ("没有发现，照常跑" if decision == "passed" else "看过发现，选择跳过、照常跑") + "。全文见 response。"),
        meta={"kind": "precheck_report", "decision": decision, "state": staged.get("state"),
              "roles": {r.get("role"): r.get("name") for r in staged.get("roles") or []}})
    return True
