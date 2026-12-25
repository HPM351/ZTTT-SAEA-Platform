"""只读试算已有任务和拟导入 CST 数据对 BO 的贡献，不创建数据库或导入凭据。"""

from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from engine import bo_planning, cst_dataset, task_reuse
from engine.bo_cold import COLD_BO_TYPES, MODEL_CAUSE_LABELS
from engine.cst_external import NoSavedResults
from engine.job_files import check_project_revision
from schemas import OptimizationConfig
from tools.bo_mcp import dataset_bridge


def _reasons(rows, labels):
    counts = Counter(row["cause"] for row in rows)
    return {labels.get(key, key): count for key, count in counts.items()}


def _summary(policy, report):
    """用求解器的逐模型规则判断准入，不拟合模型、不生成新点。"""
    candidates = report["candidates"]
    rejected = [task["reason"] for task in report.get("tasks", []) if task["reason"]]
    return {
        "usable": len(candidates),
        "feasible": sum(bool(item["feasible"]) for item in candidates),
        "duplicates": report.get("duplicates", 0),
        "exclusions": _reasons(report.get("excluded", []), task_reuse.REUSE_CAUSES),
        "excluded_tasks": len(rejected),
        "task_examples": [text[:120] for text in list(dict.fromkeys(rejected))[:3]],
        "models": [
            {"key": row["key"], "count": row["count"], "excluded": len(row["excluded"]),
             "reasons": _reasons(row["excluded"], MODEL_CAUSE_LABELS)}
            for row in policy.admission(task_reuse.observations(report))
        ],
    }


def _dataset(policy, config, db):
    try:
        report, prepared, data = dataset_bridge._read(config)
    except NoSavedResults:
        return {"status": "missing", "reason": "工程中尚无已保存结果。"}, None
    except (OSError, ValueError) as exc:
        folder = Path(config["cstPath"]).with_suffix("") / "Result"
        if not folder.exists():
            return {"status": "missing", "reason": "未找到工程配套结果目录。"}, None
        return {"status": "unverified", "reason": str(exc)[:240]}, None
    duplicate = dataset_bridge.is_duplicate(db, report["fingerprint"])
    screened = task_reuse.screen_dataset(policy, cst_dataset.dataset_id(report["fingerprint"]), prepared, data)
    skipped = [row for row in report["rows"] if row["reason"]]
    dataset = {
        "status": "ok", "total": report["total"], "accepted": report["accepted"],
        "skipped": report["skipped"], "duplicate": duplicate,
        "skip_examples": [text[:120] for text in list(dict.fromkeys(r["reason"] for r in skipped))[:3]],
        "accepted_feasible": sum(bool(item["valid"]) for item in data),
        **_summary(policy, screened),
    }
    return dataset, screened


def simulate(config: dict, db) -> dict:
    """按当前变量及目标假设开启历史，先筛库、再筛本地 Run，最后按设计键合并。

    新导入任务的观测优先，可能改变同一设计的可行性和模型准入。整批已入库时
    再次导入不会刷新其时间，保持数据库原有先后顺序。未获授权时绝不回落到默认库。
    """
    try:
        request = OptimizationConfig.model_validate(config)
    except ValidationError:
        raise ValueError("历史试算配置不完整，请核对工程、变量和目标。") from None
    if not request.projectRevision or request.algo.type not in COLD_BO_TYPES or not request.algo.bo:
        raise ValueError("请先读取工程并确认逐点 BO 草稿。")
    cfg = request.model_dump()
    check_project_revision(cfg)
    cfg["algo"]["bo"]["reuse"] = {"enabled": True, "verify": 0}
    policy = bo_planning._policy(cfg, run_root=cfg["cstPath"])
    current = None
    if db is not None:
        try:
            with db.no_autoflush:
                current = task_reuse.screen_history(policy, db)
        except Exception:
            # ORM errors can contain private database fields. Never report read failures as zero.
            raise ValueError("无法只读筛选历史库，已有设计与增量未知。请核对数据库后重试。") from None
    dataset, incoming = _dataset(policy, config, db)
    check_project_revision(cfg)
    result = {
        "status": "ok", "database": "checked" if db is not None else "not_configured",
        "current": _summary(policy, current) if current is not None else None,
        "dataset": dataset, "projected": None, "added_usable": None, "overlap": None,
        "notice": "只读试算，未入库。假设按当前参数精度及联动启用复用，最终以重新核验为准。",
    }
    if current is None:
        result["notice"] += " 未连接历史库，仅统计本地结果，数据库已有、重复与新增设计数未知。"
        return result
    if incoming is None:
        result["notice"] += " 未能试算外部数据增量。"
        return result

    before = {policy._point_key(row["x"]): row for row in current["candidates"]}
    extra = {policy._point_key(row["x"]): row for row in incoming["candidates"]}
    result["overlap"] = len(before.keys() & extra.keys())
    if dataset["duplicate"]:
        result.update(projected=result["current"], added_usable=0)
        result["notice"] += " 整批已入库，重复导入不会改变原有观测顺序。"
    else:
        # 筛库和筛 Run 都保留各自最新读数。新任务排在已有任务前，同设计以新读数为准。
        result["added_usable"] = len(extra) - result["overlap"]
        combined = {
            "candidates": list((before | extra).values()),
            "tasks": current["tasks"] + incoming["tasks"],
            "duplicates": current["duplicates"] + incoming["duplicates"] + result["overlap"],
            "excluded": current["excluded"] + incoming["excluded"] + [{"cause": "duplicate"}] * result["overlap"],
        }
        result["projected"] = _summary(policy, combined)
        if result["overlap"]:
            result["notice"] += " 同设计预计采用新导入的读数，达标与入模数可能增减。"
    return result
