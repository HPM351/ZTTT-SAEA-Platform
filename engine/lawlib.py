"""规律库运行时接口：prompt 注入（load_laws）与任务收尾回写（writeback_task_outcomes）。

设计约定（2026-11-23 与用户定稿）：
- 一切操作 try/except 静默降级——规律库不可用绝不影响优化主流程
- 退役双轨：失活 dormant=≥5 次使用 0 confirmed 且无 violated；
  证伪 falsified=≥2 个不同任务各自显著反号，注记失效范围不删除，仅人工复活
- prompt 弱证据永远不能证伪；回写只接受强证据类（配对探针交互项 / 单调符号一致性）
"""
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).resolve().parents[1] / "knowledge" / "lawlib.db"
DORMANT_MIN_USES = 5
FALSIFY_MIN_TASKS = 2


def _connect():
    if not DB_PATH.exists():
        return None
    db = sqlite3.connect(str(DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def load_laws(var_names, min_cred=0.4):
    """返回变量全部在 var_names 内、可信度达标且未退役的规律。

    返回 [{law_id, statement, relation, metric, cred}]；库不存在/异常返回 []。
    """
    try:
        db = _connect()
        if db is None:
            return []
        rows = db.execute(
            "SELECT law_id, vars, relation, metric, statement, status, alpha, beta "
            "FROM laws WHERE status != 'falsified'").fetchall()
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
        if not all(v in var_names for v in vars_):
            continue
        cred = r["alpha"] / max(r["alpha"] + r["beta"], 1e-9)
        if cred < min_cred:
            continue
        out.append({"law_id": r["law_id"], "statement": r["statement"],
                    "relation": r["relation"], "metric": r["metric"],
                    "cred": round(cred, 2), "status": r["status"]})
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
