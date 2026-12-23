"""规律库运行时接口：prompt 注入（load_laws）与语义绑定（agent_bind）。

设计约定：
- 一切操作 try/except 静默降级——规律库不可用绝不影响优化主流程
- 变量匹配三级：精确名 → 归一化（radius≈r 等）→ agent LLM 绑定（缓存于 law_bindings 表）
- 加载仅限 active/candidate。状态由离线复核维护，已退役的记录不自动恢复。
- 运行中只缓存变量映射，不让模型改写供后续任务使用的物理陈述。
"""
import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from project_config import get_lawlib_db_path
from .law_catalog import reviewed

logger = logging.getLogger(__name__)

DB_PATH = get_lawlib_db_path()

BINDING_SYSTEM = (
    "你是物理仿真优化的变量语义匹配专家。给你一个优化任务的变量名列表"
    "（来自具体器件模型）和规律库条目，判断规律变量与任务变量的语义对应"
    "（如 cathode_r ≈ cathode_radius，Va ≈ anode_voltage）。不确定的映射给 null。只输出 JSON。"
)


def _connect():
    if not DB_PATH.exists():
        return None
    db = sqlite3.connect(str(DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS law_bindings ("
               "vars_key TEXT, law_id TEXT, mapping TEXT, confidence TEXT, adapted TEXT, ts TEXT,"
               "UNIQUE(vars_key, law_id))")
    return db


_ALIASES = {"radius": "r", "voltage": "v", "volt": "v", "va": "v",
            "length": "l", "len": "l", "angle": "ang"}


def _norm_var(name):
    """只接受完整词的同义名，不用前缀或后缀推断角色。"""
    tokens = re.split(r"[_\-\s]+", str(name).strip().lower())
    normalized = "".join(_ALIASES.get(t, t) for t in tokens if t)
    return "v" if normalized == "anodev" else normalized


def _vars_compatible(law_var, task_var):
    normalized = _norm_var(law_var)
    return bool(normalized) and normalized == _norm_var(task_var)


def _vars_key(var_names, scope=None):
    if scope and (not isinstance(scope, dict) or scope.get("cstPath")):
        from .job_files import project_identity
        key = json.dumps([*project_identity(scope), sorted(var_names)], ensure_ascii=False)
        return hashlib.sha256(key.encode()).hexdigest()
    # 兼容没有工程上下文的离线工具。实际任务有工程路径时不复用旧的全局缓存。
    return hashlib.md5("|".join(sorted(var_names)).encode()).hexdigest()[:16]


ACCEPTED_CONFIDENCE = ("high", "medium")

# 数值健全性：规律变量在任务变量上的量级窗口（单位按 CST 惯例 mm / V / deg）。
# 只拦明显不合理的映射（如把阴极半径绑到电压），宽松取窗，不替代 agent 判断。
_PLAUSIBLE_RANGE = {
    "Va": (2e4, 2e6), "Bz": (0.05, 5.0),
}
_RADIUS_RATIO = ("cathode_r", "anode_cavity_r")   # 阴极半径 / 阳极腔内半径的合理区间
_CATHODE_TO_CAVITY = (0.25, 0.75)


def _loads(text):
    try:
        return json.loads(text) if text else {}
    except (TypeError, ValueError):
        return {}


def _numeric_sanity(law_vars, mapping, values):
    """数值健全性：有参数值时才检查，无值（None）一律放行。

    返回 (出问题的规律变量列表, 原因)。只标出真正不合理的变量——一条规律因某个变量绑错
    被否决，不代表它其余变量的绑定也错。
    """
    if not values:
        return [], ""
    for lv in law_vars:
        tv = mapping.get(lv)
        v = values.get(tv)
        if v is None:
            continue
        window = _PLAUSIBLE_RANGE.get(lv)
        if window and not (window[0] <= abs(float(v)) <= window[1]):
            return [lv], f"{lv}->{tv}={v} 超出量级窗口 {window}"
    a, b = _RADIUS_RATIO
    if a in law_vars and b in law_vars and a != b:
        va, vb = values.get(mapping.get(a)), values.get(mapping.get(b))
        if va and vb and float(vb) > 0:
            ratio = float(va) / float(vb)
            if not (_CATHODE_TO_CAVITY[0] <= ratio <= _CATHODE_TO_CAVITY[1]):
                # 比值异常无法归因到单个变量，两个半径角色都标为可疑
                return [a, b], f"阴极/腔半径比 {ratio:.2f} 超出 {_CATHODE_TO_CAVITY}"
    return [], ""


def _mapping_for(vars_, var_names, binding):
    """单条规律的变量映射。

    优先级：过了置信度闸的 agent 绑定（agent 看过变量名+当前值，可纠正规则层）> 规则归一化。
    agent 绑定须覆盖该规律的全部变量；agent 不可用时回退规则层，规则匹不全则该规律不匹配。
    返回 (mapping, via_agent)；无法映射返回 (None, False)。
    """
    if binding is not None:
        if (binding["confidence"] or "").lower() not in ACCEPTED_CONFIDENCE:
            logger.info("规律 %s 的 agent 绑定被置信度闸拦下（confidence=%s），回退规则层",
                        binding["law_id"], binding["confidence"])
        else:
            agent_map = _loads(binding["mapping"])
            if isinstance(agent_map, dict) and set(agent_map) == set(vars_) and None in agent_map.values():
                # 针对本工程明确排除了某个结构时，不能再通过同名兜底把它加回来。
                return None, False
            if (isinstance(agent_map, dict) and set(agent_map) == set(vars_)
                    and all(isinstance(v, str) and v in var_names for v in agent_map.values())
                    and len(set(agent_map.values())) == len(agent_map)):   # 两个规律变量不得指向同一任务变量
                return dict(agent_map), True
    mapping = {}
    for lv in vars_:
        hits = [lv] if lv in var_names else [tv for tv in var_names if _vars_compatible(lv, tv)]
        if len(hits) != 1 or hits[0] in mapping.values():
            return None, False
        mapping[lv] = hits[0]
    return mapping, False


def _gate(law_maps, values):
    """一致性闸 + 数值健全性闸，对所有规律统一生效（规则匹配与 agent 绑定一视同仁）。

    law_maps: {law_id: (vars, mapping)}。
    返回 (通过的 law_id 集合, 被否决的 (规律变量, 任务变量) 集合)；被拦的写 info 日志留痕。
    """
    ok, rejected = set(), set()
    for law_id, (vars_, mapping) in law_maps.items():
        bad, why = _numeric_sanity(vars_, mapping, values)
        if not bad:
            ok.add(law_id)
            continue
        logger.info("规律 %s 被数值健全性闸拦下：%s", law_id, why)
        rejected.update((lv, mapping.get(lv)) for lv in bad)
    # 同一规律变量落到多个任务变量：涉及的规律作废，该变量的全部候选都不可信
    by_var = {}
    for law_id in ok:
        for lv, tv in law_maps[law_id][1].items():
            by_var.setdefault(lv, {}).setdefault(tv, set()).add(law_id)
    for lv, groups in by_var.items():
        if len(groups) > 1:
            involved = set().union(*groups.values())
            ok -= involved
            rejected.update((lv, tv) for tv in groups)
            logger.info("规律变量 %s 被绑到多个任务变量 %s，一致性闸作废规律 %s",
                        lv, {k: sorted(v) for k, v in groups.items()}, sorted(involved))
    return ok, rejected


def load_laws(var_names, min_cred=0.4, values=None, *, scope=None):
    """返回可映射、通过历史评分门槛且未退役的规律。cred 只用于排序筛选，不表示概率。

    values: 可选的任务变量基准值 dict（供数值健全性闸使用）；不传则只做置信度与一致性闸。
    验收闸对规则匹配与 agent 绑定统一生效：置信度闸（仅 agent 绑定）、一致性闸、数值健全性闸。
    返回原陈述、来源、审查状态和变量映射等。库不存在或发生异常时返回 []。
    """
    try:
        resolved = _resolve_all(var_names, scope)
        if resolved is None:
            return []
        rows, law_maps, via_agent = resolved
        accepted, _ = _gate(law_maps, values)
        return _pack(rows, law_maps, via_agent, accepted, min_cred)
    except Exception:  # noqa: BLE001 红线：规律库任何异常静默降级
        logger.warning("规律库读取失败，本次注入跳过", exc_info=True)
        return []


def _law_rows(db):
    """兼容旧安装。只更新已识别的内置陈述，不更改运行库和用户自建条目。"""
    rows = []
    for record in db.execute("SELECT * FROM laws WHERE status IN ('active','candidate') ORDER BY law_id"):
        row = dict(record)
        try:
            checked = reviewed(row)
        except (TypeError, ValueError):
            continue
        row["reviewed"] = bool(checked)
        if checked:
            row.update(checked)
        rows.append(row)
    return rows


def _resolve_all(var_names, scope=None):
    """读库并求出每条规律的映射。库不可用返回 None。"""
    db = _connect()
    if db is None:
        return None
    try:
        rows = _law_rows(db)
        bindings = {r["law_id"]: r for r in db.execute(
            "SELECT law_id, mapping, confidence FROM law_bindings WHERE vars_key=?",
            (_vars_key(var_names, scope),)).fetchall()}
    finally:
        db.close()
    law_maps, via_agent = {}, {}
    for r in rows:
        try:
            vars_ = json.loads(r["vars"])
        except (TypeError, ValueError):
            continue
        mapping, bound = _mapping_for(vars_, var_names, bindings.get(r["law_id"]))
        if mapping is not None:
            law_maps[r["law_id"]] = (vars_, mapping)
            via_agent[r["law_id"]] = bound
    return rows, law_maps, via_agent


def _pack(rows, law_maps, via_agent, accepted, min_cred):
    out = []
    for r in rows:
        if r["law_id"] not in accepted:
            continue
        cred = r["alpha"] / max(r["alpha"] + r["beta"], 1e-9)
        if cred < min_cred:
            continue
        # 绑定只决定参数对应关系。历史 adapted 文本可能反转结论或丢失适用条件。
        out.append({"law_id": r["law_id"], "statement": r["statement"],
                    "source_ref": r.get("source_ref") or "", "reviewed": r["reviewed"],
                    "relation": r["relation"], "metric": r["metric"],
                    "cred": round(cred, 2), "status": r["status"], "bound": via_agent[r["law_id"]],
                    "mapping": law_maps[r["law_id"]][1]})
    return out


def agent_bind(var_names, advisor, values=None, *, scope=None):
    """agent 语义绑定：规律变量到任务变量的语义映射，缓存落库。

    决策权在 agent（读变量名、当前值、模型语义现场判断），规则归一化只是其不可用时的降级。
    values: 任务变量当前值 dict，供 agent 做数值合理性判断（强烈建议传）。
    返回绑定规律数；无 advisor/任何失败返回 0（降级）。
    """
    try:
        return _agent_bind(var_names, advisor, values, scope=scope)
    except Exception:  # noqa: BLE001
        logger.warning("规律库语义绑定失败（降级为规则匹配）", exc_info=True)
        return 0


def _binding_work(var_names):
    """规则层的匹配结果：(对不上的规律 todo, 对上了的规律 pre)。库不可用返回 None。"""
    db = _connect()
    if db is None:
        return None
    try:
        rows = _law_rows(db)
    finally:
        db.close()
    todo, pre = [], []
    for r in rows:
        try:
            vars_ = json.loads(r["vars"])
        except (TypeError, ValueError):
            continue
        mapping = _mapping_for(vars_, var_names, None)[0]
        if mapping is None:
            todo.append({"law_id": r["law_id"], "vars": vars_, "metric": r["metric"]})
        else:
            pre.append({"law_id": r["law_id"], "mapping": mapping})
    return todo, pre


BINDING_ASK = ("只做物理上成立的对应，结合变量名、单位与当前值判断。"
               "该器件没有的结构或含义不明确时，映射给 null。")
BINDING_OUTPUT = ('输出 JSON: {"bindings": [{"law_id": "...", "mapping": {"规律变量": "任务变量或null"}, '
                  '"confidence": "high|medium|low"}], '
                  '"corrections": [{"law_id": "...", "mapping": {"规律变量": "任务变量"}, '
                  '"confidence": "high|medium|low"}]}')
BINDING_SHAPE = ('"bindings": [{"law_id": "...", "mapping": {"规律变量": "任务变量或null"}, '
                 '"confidence": "high|medium|low"}], '
                 '"corrections": [{"law_id": "...", "mapping": {"规律变量": "任务变量"}, '
                 '"confidence": "high|medium|low"}]')


def binding_block(var_names, values=None):
    """规律绑定那一节要问的事（开跑前体检把这件事并进认角色那次调用）。返回 (work, 文本)：
    文本是两份规律清单和判断要求，前面要自己给出变量名和当前值；没有库、或没有规律可绑时 work 是 None、文本是空串。
    work 原样交给 store_binding。"""
    work = _binding_work(var_names)
    if not work or not (work[0] or work[1]):
        return None, ""
    todo, pre = work
    return work, ("\n\n## 规则层无法匹配、需你绑定的规律\n"
                  + ("\n".join(f"- {t['law_id']}: 变量 {t['vars']}，涉及指标 {t['metric'] or '未指定'}" for t in todo)
                     if todo else "（无）")
                  + "\n\n## 规则层已给出的映射（请按数值合理性复核；不合理的在 corrections 里改）\n"
                  + ("\n".join(f"- {p['law_id']}: {p['mapping']}" for p in pre) if pre else "（无）")
                  + "\n\n" + BINDING_ASK)


def store_binding(var_names, work, payload, *, scope=None):
    """按工程及变量名集合缓存绑定与明确排除，返回完整绑定数。"""
    if not work or not isinstance(payload, dict):
        return 0
    db = _connect()
    if db is None:
        return 0
    todo, pre = work
    now = datetime.now().isoformat(timespec="seconds")
    key = _vars_key(var_names, scope)
    n_bind = 0
    try:
        offered = {t["law_id"]: set(t["vars"]) for t in todo}
        offered.update({p["law_id"]: set(p["mapping"]) for p in pre})
        for b in [*(payload.get("bindings") or []), *(payload.get("corrections") or [])]:
            if not isinstance(b, dict):
                continue
            law_id, mapping = b.get("law_id"), b.get("mapping") or {}
            if not isinstance(law_id, str) or law_id not in offered or not isinstance(mapping, dict):
                continue
            # 映射必须覆盖该规律的全部变量且都指向任务变量；任一为 null = agent 判定该器件无此结构
            if set(mapping) != offered[law_id] or not mapping:
                continue
            targets = [v for v in mapping.values() if v is not None]
            if (not all(isinstance(v, str) and v in var_names for v in targets)
                    or len(set(targets)) != len(targets)):
                continue
            db.execute("INSERT OR REPLACE INTO law_bindings VALUES (?,?,?,?,?,?)",
                       (key, law_id, json.dumps(mapping, ensure_ascii=False),
                        str(b.get("confidence") or "low"),
                        "", now))
            n_bind += int(len(targets) == len(mapping))
        db.commit()
    finally:
        db.close()
    if n_bind:
        logger.info("规律库语义绑定: %d 条映射已缓存（vars_key=%s）", n_bind, key)
    return n_bind


def _agent_bind(var_names, advisor, values=None, *, scope=None):
    if advisor is None:
        return 0
    work, block = binding_block(var_names, values)
    if not work:
        return 0

    def show(v):
        val = values.get(v) if values else None
        return f"{v}" + (f"={val:g}" if isinstance(val, (int, float)) else "")

    prompt = ("## 任务优化变量（名称=当前值，项目预期单位 mm/V/deg/T，需核对工程定义，不能以数值确定角色）\n"
              + ", ".join(show(v) for v in var_names)
              + block + "\n\n" + BINDING_OUTPUT)
    result = advisor.ask(BINDING_SYSTEM, prompt, thinking="disabled",
                         tag="law_binding", want_json=True)
    if not result:
        return 0
    return store_binding(var_names, work, result.get("json") or {}, scope=scope)


