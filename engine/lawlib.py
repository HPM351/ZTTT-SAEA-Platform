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


def _resolve(law_vars, var_names):
    """规律变量 -> 任务变量映射（精确/归一化）。返回 dict 或 None（有变量无法映射）。"""
    mapping = {}
    for lv in law_vars:
        hit = next((tv for tv in var_names if _vars_compatible(lv, tv)), None)
        if hit is None or hit in mapping.values():
            return None
        mapping[lv] = hit
    return mapping


def _vars_key(var_names):
    return hashlib.md5("|".join(sorted(var_names)).encode()).hexdigest()[:16]


def load_laws(var_names, min_cred=0.4):
    """返回变量可映射到 var_names、可信度达标且未退役的规律（三级匹配）。

    返回 [{law_id, statement, relation, metric, cred, bound}]；库不存在/异常返回 []。
    """
    try:
        db = _connect()
        if db is None:
            return []
        rows = db.execute(
            "SELECT law_id, vars, relation, metric, statement, status, alpha, beta "
            "FROM laws WHERE status != 'falsified'").fetchall()
        bindings = {r["law_id"]: r for r in db.execute(
            "SELECT law_id, mapping, confidence, adapted FROM law_bindings WHERE vars_key=?",
            (_vars_key(var_names),)).fetchall()}
        db.close()
    except Exception:  # noqa: BLE001 红线：规律库任何异常静默降级
        logger.warning("规律库读取失败，本次注入跳过", exc_info=True)
        return []
    out = []
    for r in rows:
        try:
            vars_ = json.loads(r["vars"])
        except (TypeError, ValueError):
            continue
        bound = False
        if _resolve(vars_, var_names) is None:
            b = bindings.get(r["law_id"])
            if not b:
                continue
            try:
                mapping = json.loads(b["mapping"])
            except (TypeError, ValueError):
                continue
            if not mapping or not all(str(v) in var_names and v is not None for v in mapping.values()):
                continue
            bound = True
        cred = r["alpha"] / max(r["alpha"] + r["beta"], 1e-9)
        if cred < min_cred:
            continue
        b = bindings.get(r["law_id"])
        statement = (b["adapted"] if bound and b and b["adapted"] else r["statement"])
        out.append({"law_id": r["law_id"], "statement": statement,
                    "relation": r["relation"], "metric": r["metric"],
                    "cred": round(cred, 2), "status": r["status"], "bound": bound})
    return out


def agent_bind(var_names, advisor):
    """agent 语义绑定与配对提案：规律变量映射 + 本器件联合扰动配对建议，缓存落库。

    决策权在 agent（读变量名/模型语义现场判断），规则归一化只是其不可用时的降级。
    返回 (绑定规律数, 提案配对数)；无 advisor/任何失败返回 (0, 0)（降级）。
    """
    try:
        return _agent_bind(var_names, advisor)
    except Exception:  # noqa: BLE001
        logger.warning("规律库语义绑定失败（降级为规则匹配）", exc_info=True)
        return 0, 0


def _agent_bind(var_names, advisor):
    if advisor is None:
        return 0, 0
    db = _connect()
    if db is None:
        return 0, 0
    rows = db.execute("SELECT law_id, vars, statement FROM laws WHERE status != 'falsified'").fetchall()
    db.close()
    todo = []
    for r in rows:
        try:
            vars_ = json.loads(r["vars"])
        except (TypeError, ValueError):
            continue
        if _resolve(vars_, var_names) is None:
            todo.append({"law_id": r["law_id"], "vars": vars_, "statement": r["statement"]})
    prompt = (f"## 任务优化变量\n{', '.join(var_names)}\n\n## 待绑定规律\n"
              + ("\n".join(f"- {t['law_id']}: 变量 {t['vars']}；{t['statement'][:80]}" for t in todo)
                 if todo else "（无——规律库规律已全部规则匹配）")
              + '\n\n输出 JSON: {"bindings": [{"law_id": "...", "mapping": {"规律变量": "任务变量或null"}, '
                '"confidence": "high|medium|low", "adapted_statement": "改写到任务术语的规律一句话"}], '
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
        for b in payload.get("bindings", []):
            law_id, mapping = b.get("law_id"), b.get("mapping") or {}
            if law_id not in {t["law_id"] for t in todo}:
                continue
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


def suggest_pairs(var_names, min_cred=PAIR_MIN_CRED, max_pairs=PAIR_MAX):
    """配对建议：规律库可信 compensating 律 + agent 缓存提案 -> 任务变量名对列表。

    规律对优先（已验证知识），agent 提案补位（本器件客制化判断）；去重后截断。
    供 ColdBO 初始设计的联合扰动选择；异常/无匹配返回 []（调用方自行回退）。
    """
    out, seen = [], set()

    def add(a, b):
        k = tuple(sorted((a, b)))
        if k not in seen and a in var_names and b in var_names and a != b:
            seen.add(k)
            out.append((a, b))

    for law in load_laws(var_names, min_cred=min_cred):
        if law["relation"] != "compensating" or law["status"] != "active":
            continue
        try:
            db = _connect()
            if db is None:
                break
            vars_ = json.loads(db.execute("SELECT vars FROM laws WHERE law_id=?",
                                          (law["law_id"],)).fetchone()[0])
            db.close()
        except (TypeError, ValueError, sqlite3.Error):
            continue
        mapping = _resolve(vars_, var_names)
        if mapping and len(mapping) == 2:
            a, b = list(mapping.values())
            add(a, b)
        if len(out) >= max_pairs:
            return out
    try:
        db = _connect()
        if db is None:
            return out
        for row in db.execute("SELECT pair FROM pair_proposals WHERE vars_key=?",
                              (_vars_key(var_names),)).fetchall():
            try:
                a, b = json.loads(row["pair"])
            except (TypeError, ValueError):
                continue
            add(a, b)
            if len(out) >= max_pairs:
                break
        db.close()
    except sqlite3.Error:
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
