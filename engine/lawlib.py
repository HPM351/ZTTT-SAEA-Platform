"""规律库运行时接口：prompt 注入（load_laws）、语义绑定（agent_bind）、配对建议（suggest_pairs）
与任务收尾回写（writeback_task_outcomes）。

设计约定（2026-11-23 与用户定稿）：
- 一切操作 try/except 静默降级——规律库不可用绝不影响优化主流程
- 变量匹配三级：精确名 → 归一化（radius≈r 等）→ agent LLM 绑定（缓存于 law_bindings 表）
- 退役双轨：失活 dormant=≥5 次使用 0 confirmed 且无 violated；
  证伪 falsified=≥2 个不同任务各自显著反号，注记失效范围不删除，仅人工复活
- prompt 弱证据永远不能证伪；回写只接受强证据类（配对探针交互项 / 单调符号一致性）
- 配对建议只认 active 且可信度达标（默认 0.6）的 compensating 律，上限 3 对控预算
"""
import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).resolve().parents[1] / "knowledge" / "lawlib.db"
DORMANT_MIN_USES = 5
FALSIFY_MIN_TASKS = 2
PAIR_MIN_CRED = 0.6
PAIR_MAX = 3

BINDING_SYSTEM = (
    "你是物理仿真优化的变量语义匹配与实验设计专家。给你一个优化任务的变量名列表"
    "（来自具体器件模型）和规律库条目。做两件事：1) 判断规律变量与任务变量的语义对应"
    "（如 cathode_r ≈ cathode_radius，Va ≈ anode_voltage）；2) 站在这根器件的物理上"
    "（同步条件、场分布、模式竞争），提出最多 3 个最值得做联合扰动探测的变量对"
    "——优先有补偿/强耦合物理的对，给出物理理由。不确定的映射给 null。只输出 JSON。"
)


def _connect():
    if not DB_PATH.exists():
        return None
    db = sqlite3.connect(str(DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS law_bindings ("
               "vars_key TEXT, law_id TEXT, mapping TEXT, confidence TEXT, adapted TEXT, ts TEXT,"
               "UNIQUE(vars_key, law_id))")
    db.execute("CREATE TABLE IF NOT EXISTS pair_proposals ("
               "vars_key TEXT, pair TEXT, reason TEXT, ts TEXT, UNIQUE(vars_key, pair))")
    return db


_ALIASES = {"radius": "r", "voltage": "v", "volt": "v", "va": "v",
            "length": "l", "len": "l", "angle": "ang"}
_CANONICAL_LETTERS = {"v", "r", "l", "z", "b", "h"}


def _norm_var(name):
    """变量名归一化：按分隔符切 token、小写、同义展开后拼接。"""
    tokens = re.split(r"[_\-\s]+", str(name).strip().lower())
    return "".join(_ALIASES.get(t, t) for t in tokens if t)


def _vars_compatible(law_var, task_var):
    """精确或归一化兼容：全等 / 长词包含 / 短规范字母锚定（前缀或后缀）。

    规则匹配只是 agent 绑定的降级兜底，宁缺勿错——歧义情形交给 agent。
    """
    if law_var == task_var:
        return True
    a, b = _norm_var(law_var), _norm_var(task_var)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 4 and short in long_:
        return True
    if (short in _CANONICAL_LETTERS or len(short) >= 2) and \
            (long_.startswith(short) or long_.endswith(short)):
        return True
    return False


def _vars_key(var_names):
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
            if (set(agent_map) == set(vars_)
                    and all(isinstance(v, str) and v in var_names for v in agent_map.values())
                    and len(set(agent_map.values())) == len(agent_map)):   # 两个规律变量不得指向同一任务变量
                return dict(agent_map), True
    mapping = {}
    for lv in vars_:
        hit = next((tv for tv in var_names
                    if _vars_compatible(lv, tv) and tv not in mapping.values()), None)
        if hit is None:
            return None, False
        mapping[lv] = hit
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


def load_laws(var_names, min_cred=0.4, values=None):
    """返回变量可映射到 var_names、可信度达标且未退役的规律（三级匹配 + 验收闸）。

    values: 可选的任务变量基准值 dict（供数值健全性闸使用）；不传则只做置信度与一致性闸。
    验收闸对规则匹配与 agent 绑定统一生效：置信度闸（仅 agent 绑定）、一致性闸、数值健全性闸。
    返回 [{law_id, statement, relation, metric, cred, bound}]；库不存在/异常返回 []。
    """
    try:
        resolved = _resolve_all(var_names)
        if resolved is None:
            return []
        rows, law_maps, via_agent, bindings = resolved
        accepted, _ = _gate(law_maps, values)
        return _pack(rows, law_maps, via_agent, bindings, accepted, min_cred)
    except Exception:  # noqa: BLE001 红线：规律库任何异常静默降级
        logger.warning("规律库读取失败，本次注入跳过", exc_info=True)
        return []


def _resolve_all(var_names):
    """读库并求出每条规律的映射。返回 (rows, law_maps, via_agent, bindings)；库不可用返回 None。"""
    db = _connect()
    if db is None:
        return None
    try:
        rows = db.execute(
            "SELECT law_id, vars, relation, metric, statement, status, alpha, beta "
            "FROM laws WHERE status != 'falsified'").fetchall()
        bindings = {r["law_id"]: r for r in db.execute(
            "SELECT law_id, mapping, confidence, adapted FROM law_bindings WHERE vars_key=?",
            (_vars_key(var_names),)).fetchall()}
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
    return rows, law_maps, via_agent, bindings


def _rejected_roles(var_names, values=None):
    """被验收闸否决的 (规律变量, 任务变量) 角色对集合，供配对提案过滤使用。

    例如数值闸判定 curr 不是 Bz，则 (Bz, curr) 进入集合——agent 的配对提案若用到 curr，
    suggest_pairs 不采用。只含真正出问题的变量，不连累同规律其余变量。
    库不可用/异常返回空集（不过滤）。
    """
    try:
        resolved = _resolve_all(var_names)
        if resolved is None:
            return set()
        _, law_maps, _, _ = resolved
        return _gate(law_maps, values)[1]
    except Exception:  # noqa: BLE001 红线：过滤失败不过滤
        return set()


def _pack(rows, law_maps, via_agent, bindings, accepted, min_cred):
    out = []
    for r in rows:
        if r["law_id"] not in accepted:
            continue
        cred = r["alpha"] / max(r["alpha"] + r["beta"], 1e-9)
        if cred < min_cred:
            continue
        b, bound = bindings.get(r["law_id"]), via_agent[r["law_id"]]
        statement = (b["adapted"] if bound and b and b["adapted"] else r["statement"])
        out.append({"law_id": r["law_id"], "statement": statement,
                    "relation": r["relation"], "metric": r["metric"],
                    "cred": round(cred, 2), "status": r["status"], "bound": bound,
                    "mapping": law_maps[r["law_id"]][1]})
    return out


def agent_bind(var_names, advisor, values=None):
    """agent 语义绑定与配对提案：规律变量映射 + 本器件联合扰动配对建议，缓存落库。

    决策权在 agent（读变量名、当前值、模型语义现场判断），规则归一化只是其不可用时的降级。
    values: 任务变量当前值 dict，供 agent 做数值合理性判断（强烈建议传）。
    返回 (绑定规律数, 提案配对数)；无 advisor/任何失败返回 (0, 0)（降级）。
    """
    try:
        return _agent_bind(var_names, advisor, values)
    except Exception:  # noqa: BLE001
        logger.warning("规律库语义绑定失败（降级为规则匹配）", exc_info=True)
        return 0, 0


def _agent_bind(var_names, advisor, values=None):
    if advisor is None:
        return 0, 0
    db = _connect()
    if db is None:
        return 0, 0
    rows = db.execute("SELECT law_id, vars, statement FROM laws WHERE status != 'falsified'").fetchall()
    db.close()
    todo, pre = [], []
    for r in rows:
        try:
            vars_ = json.loads(r["vars"])
        except (TypeError, ValueError):
            continue
        mapping = _mapping_for(vars_, var_names, None)[0]
        if mapping is None:
            todo.append({"law_id": r["law_id"], "vars": vars_, "statement": r["statement"]})
        else:
            pre.append({"law_id": r["law_id"], "mapping": mapping})
    if not todo and not pre:
        return 0, 0

    def show(v):
        val = values.get(v) if values else None
        return f"{v}" + (f"={val:g}" if isinstance(val, (int, float)) else "")

    prompt = (f"## 任务优化变量（名称=当前值；单位按 CST 惯例 mm/V/deg/T）\n"
              + ", ".join(show(v) for v in var_names)
              + "\n\n## 规则层无法匹配、需你绑定的规律\n"
              + ("\n".join(f"- {t['law_id']}: 变量 {t['vars']}；{t['statement'][:80]}" for t in todo)
                 if todo else "（无）")
              + "\n\n## 规则层已给出的映射（请按数值合理性复核；不合理的在 corrections 里改）\n"
              + ("\n".join(f"- {p['law_id']}: {p['mapping']}" for p in pre) if pre else "（无）")
              + "\n\n要求：只做物理上成立的对应，结合变量名与当前值判断（阴极半径应明显小于阳极半径，"
                "电压量级为 1e5~1e6）；该器件没有的结构不要硬绑，映射给 null。"
              + '\n\n输出 JSON: {"bindings": [{"law_id": "...", "mapping": {"规律变量": "任务变量或null"}, '
                '"confidence": "high|medium|low", "adapted_statement": "改写到任务术语的规律一句话"}], '
                '"corrections": [{"law_id": "...", "mapping": {"规律变量": "任务变量"}, '
                '"confidence": "high|medium|low"}], '
                '"pairs": [{"vars": ["变量A", "变量B"], "reason": "一句话物理理由"}]}')
    result = advisor.ask(BINDING_SYSTEM, prompt, thinking="disabled",
                         tag="law_binding", want_json=True)
    if not result:
        return 0, 0
    payload = result.get("json") or {}
    now = datetime.now().isoformat(timespec="seconds")
    key = _vars_key(var_names)
    n_bind = n_pair = 0
    db = _connect()
    try:
        offered = {t["law_id"] for t in todo} | {p["law_id"] for p in pre}
        for b in [*payload.get("bindings", []), *payload.get("corrections", [])]:
            law_id, mapping = b.get("law_id"), b.get("mapping") or {}
            if law_id not in offered:
                continue
            # 映射必须覆盖该规律的全部变量且都指向任务变量；任一为 null = agent 判定该器件无此结构
            if not mapping or not all(
                    isinstance(v, str) and v in var_names for v in mapping.values()):
                continue
            db.execute("INSERT OR REPLACE INTO law_bindings VALUES (?,?,?,?,?,?)",
                       (key, law_id, json.dumps(mapping, ensure_ascii=False),
                        b.get("confidence", "low"),
                        str(b.get("adapted_statement") or ""), now))
            n_bind += 1
        for p in payload.get("pairs", []):
            pv = p.get("vars") or []
            if (isinstance(pv, list) and len(pv) == 2
                    and all(isinstance(v, str) and v in var_names for v in pv) and pv[0] != pv[1]):
                db.execute("INSERT OR REPLACE INTO pair_proposals VALUES (?,?,?,?)",
                           (key, json.dumps(pv, ensure_ascii=False),
                            str(p.get("reason") or "")[:200], now))
                n_pair += 1
        db.commit()
    finally:
        db.close()
    if n_bind or n_pair:
        logger.info("规律库语义绑定: %d 条映射 + %d 条配对提案已缓存（vars_key=%s）",
                    n_bind, n_pair, key)
    return n_bind, n_pair


def suggest_pairs(var_names, min_cred=PAIR_MIN_CRED, max_pairs=PAIR_MAX, values=None):
    """配对建议：规律库可信 compensating 律 + agent 缓存提案 -> 任务变量名对列表。

    规律对优先（已验证知识），agent 提案补位（本器件客制化判断）；去重后截断。
    values: 任务变量基准值，传给绑定验收闸做数值健全性检查。
    供 ColdBO 初始设计的联合扰动选择；异常/无匹配返回 []（调用方自行回退）。
    """
    out, seen = [], set()

    def add(a, b):
        k = tuple(sorted((a, b)))
        if k not in seen and a in var_names and b in var_names and a != b:
            seen.add(k)
            out.append((a, b))

    for law in load_laws(var_names, min_cred=min_cred, values=values):
        if law["relation"] != "compensating" or law["status"] != "active":
            continue
        mapping = law.get("mapping")
        if mapping and len(mapping) == 2:
            a, b = list(mapping.values())
            add(a, b)
        if len(out) >= max_pairs:
            return out
    # agent 提案补位：含被验收闸否决过的任务变量的提案不采用
    rejected_vars = {tv for _, tv in _rejected_roles(var_names, values)}
    try:
        db = _connect()
        if db is None:
            return out
        proposals = [r["pair"] for r in db.execute(
            "SELECT pair FROM pair_proposals WHERE vars_key=?",
            (_vars_key(var_names),)).fetchall()]
        db.close()
    except sqlite3.Error:
        return out
    for text in proposals:
        try:
            a, b = json.loads(text)
        except (TypeError, ValueError):
            continue
        if a in rejected_vars or b in rejected_vars:
            logger.info("agent 配对提案 (%s, %s) 含被闸否决的变量，不采用", a, b)
            continue
        add(a, b)
        if len(out) >= max_pairs:
            break
        pass
    return out


def record_outcome(law_id, task_id, applied_as, outcome, evidence=None):
    """写一条用法记录并更新 Beta。confirmed→α+1；violated→β+0.5 且跨任务累计≥2 触发证伪。"""
    db = _connect()
    if db is None:
        return
    try:
        now = datetime.now().isoformat(timespec="seconds")
        db.execute("INSERT INTO law_usage (law_id, ts, task_id, binding, applied_as, outcome, evidence) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (law_id, now, task_id, "{}", applied_as, outcome,
                    json.dumps(evidence or {}, ensure_ascii=False)))
        d_alpha = 1.0 if outcome == "confirmed" else 0.0
        d_beta = 0.5 if outcome == "violated" else 0.0
        if d_alpha or d_beta:
            db.execute("UPDATE laws SET alpha=alpha+?, beta=beta+? WHERE law_id=?",
                       (d_alpha, d_beta, law_id))
        if outcome == "violated":
            prior = db.execute(
                "SELECT COUNT(DISTINCT task_id) FROM law_usage "
                "WHERE law_id=? AND outcome='violated' AND applied_as != 'backtest' AND task_id != ?",
                (law_id, task_id)).fetchone()[0]
            if prior + 1 >= FALSIFY_MIN_TASKS:
                db.execute("UPDATE laws SET status='falsified' WHERE law_id=? AND status!='falsified'",
                           (law_id,))
                logger.info("规律 %s 已跨任务证伪（注记范围，保留审计）", law_id)
        # 失活检查：≥5 次使用 0 confirmed 且无 violated
        uses = db.execute(
            "SELECT COUNT(*) c, SUM(CASE WHEN outcome='confirmed' THEN 1 ELSE 0 END) ok, "
            "SUM(CASE WHEN outcome='violated' THEN 1 ELSE 0 END) bad FROM law_usage WHERE law_id=?",
            (law_id,)).fetchone()
        if uses["c"] >= DORMANT_MIN_USES and not uses["ok"] and not uses["bad"]:
            db.execute("UPDATE laws SET status='dormant' WHERE law_id=? AND status='active'",
                       (law_id,))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("规律库回写失败（不影响任务）", exc_info=True)
    finally:
        db.close()


def writeback_task_outcomes(task_id, policy, records):
    """任务收尾回写：配对探针交互项（强证据）+ 单调律符号一致性（弱权重按强计，判据严格）。

    由 task_bo 在终态调用；policy 需提供 interaction_report() 与 names/metric。
    """
    try:
        _writeback(task_id, policy, records)
    except Exception:  # noqa: BLE001 红线
        logger.warning("规律库收尾回写异常（不影响任务）", exc_info=True)


def _writeback(task_id, policy, records):
    db = _connect()
    if db is None:
        return
    laws = db.execute("SELECT law_id, vars, relation, metric, sign_params FROM laws "
                      "WHERE status IN ('active','candidate')").fetchall()
    db.close()
    if not laws:
        return
    # 本任务的交互项（来自初始设计配对点）
    try:
        inter_all = policy.interaction_report(records)
    except AttributeError:
        inter_all = {}
    # 单调律用的物理值与指标序列
    phys = [policy.physical(r["x"]) for r in records if r.get("metrics")]

    import numpy as np
    for law in laws:
        try:
            vars_ = json.loads(law["vars"])
            sign_params = json.loads(law["sign_params"] or "{}")
        except (TypeError, ValueError):
            continue
        metric = law["metric"].split("/")[0].strip()   # "效率/功率" 取主指标
        if law["relation"] == "compensating" and inter_all:
            inter_map = inter_all.get(metric) or {}
            expect = sign_params.get("interaction_sign") or {}
            for (a, b, s), vals in inter_map.items():
                key = "(+,+)" if s > 0 else "(-,-)"
                want = expect.get(key)
                if want is None or {a, b} != set(vars_):
                    continue
                got_pos = vals["interaction"] > 0
                if vals["ratio"] < 0.3:
                    continue    # 不显著不计
                outcome = "confirmed" if got_pos == (want == "positive") else "violated"
                record_outcome(law["law_id"], task_id, "pair_probe", outcome,
                               {"pair": [a, b], "dir": key, **vals})
                break
        elif law["relation"] == "monotone" and len(phys) >= 10 and len(vars_) == 1:
            var = vars_[0]
            xs, ys = [], []
            for p, r in zip(phys, records):
                if not r.get("metrics"):
                    continue
                y = policy.metric(r["metrics"], metric)
                if y is not None and p.get(var) is not None:
                    xs.append(p[var])
                    ys.append(y)
            if len(xs) < 10:
                continue
            rho = float(np.corrcoef(np.argsort(np.argsort(xs)), np.argsort(np.argsort(ys)))[0, 1]) \
                if len(set(xs)) > 1 else 0.0
            want = sign_params.get("sign")
            if want is None or abs(rho) < 0.3:
                continue
            outcome = "confirmed" if (rho > 0) == (want == "positive") else "violated"
            record_outcome(law["law_id"], task_id, "monotone_check", outcome,
                           {"spearman": round(rho, 3), "n": len(xs), "expect": want})
