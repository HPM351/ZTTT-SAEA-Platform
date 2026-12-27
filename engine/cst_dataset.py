"""Import existing CST observations as a dataset, without creating a solver job or a checkpoint."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from sqlalchemy import text

from database import Individual, Task, Waveform
from . import cst_external
from .bo_cold import COLD_BO_TYPES, ColdBO, number, validate_cst_targets
from .cst_wrapper import parse_cst_parameters
from .evaluator import score_and_validity
from .job_files import check_project_revision
from .project_evidence import record_evidence
from .precheck import with_saved_roles
from .task_reuse import dataset_metric, parameter_mismatch


def _prepare(config, *, run_root=None):
    algo = config["algo"]
    if algo["type"] not in COLD_BO_TYPES | {"BO"}:
        raise ValueError("CST 数据集只支持普通 BO 和混合 BO")
    source = Path(config["cstPath"])
    if not source.is_file() or source.suffix.lower() != ".cst":
        raise ValueError("请选择已有的 .cst 源工程")
    config["cstPath"] = str(source.absolute())
    config["projectRevision"] = check_project_revision(config)
    targets = config.get("targetsList") or []
    validate_cst_targets(targets, require_paths=True)
    if not any(t.get("mode") != "display_only" for t in targets):
        raise ValueError("请至少添加一个参与优化的目标")
    names = {p["name"] for p in config["paramsList"]}
    editable = set(parse_cst_parameters(config["cstPath"], require_numeric=True))
    missing = editable - names
    if missing:
        raise ValueError("当前配置缺少工程参数，请重新读取变量：" + "、".join(sorted(missing)))
    if editable and names - editable:
        raise ValueError("配置含有派生参数或未知变量，请重新读取 CST 变量：" + "、".join(sorted(names - editable)))
    if algo["type"] in COLD_BO_TYPES:
        with_saved_roles(config, run_root)
        return ColdBO(config)
    from .bo_planning import validate_batch_targets
    validate_batch_targets(targets)
    from .task_saea import _batch_parameters
    _batch_parameters(config)
    for t in targets:
        if t.get("mode", "maximize") not in {"maximize", "minimize", "target", "display_only"}:
            raise ValueError(f"{t['name']} 的目标模式无效")
        if t.get("mode") != "display_only" and (
                (number(t.get("reference_scale", 1)) or 0) <= 0 or
                number(t.get("weight", 1)) is None or float(t.get("weight", 1)) < 0):
            raise ValueError(f"{t['name']} 需配置正参考尺度及非负权重")
    return None


def _encode(obj):
    # Native CST and FFT routines may return numpy scalar types.
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"不支持的结果数据类型 {type(obj).__name__}")


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"), default=_encode)


def _assess(config, policy, metrics):
    if policy is None:
        score, valid = score_and_validity(metrics, config["targetsList"], "BO", distinguish_missing=True)
        if score is None:
            return None, {"feasible": False, "status": "unavailable"}
        return float(score), {"feasible": bool(valid), "status": "feasible" if valid else "infeasible"}
    judged = policy.assess(metrics)
    score = policy.sign * judged["objective"] if judged["feasible"] else None
    return score, judged


def inspect_dataset(config, name=None, *, run_root=None, row_limit=200):
    """Re-read on confirmation. The browser can send a digest, never the observations."""
    policy = _prepare(config, run_root=run_root)
    extracted = cst_external.read_cst_runs(config)
    check_project_revision(config)
    label = (name or "").strip() or f"CST · {Path(config['cstPath']).stem}"
    if len(label) > 160:
        raise ValueError("数据集名称不能超过 160 个字符")
    columns = [t["name"] for t in config["targetsList"]]
    variables = [p["name"] for p in config["paramsList"] if p["opt"]]
    data, rows = [], []
    for run in extracted["runs"]:
        params, raw = run["params"], run["metrics"]
        reason = parameter_mismatch(config, params, policy)
        score, judged = _assess(config, policy, raw)
        if policy is None and score is None and not reason:
            reason = "无法计算普通 BO 分数，请核对目标、约束和对应的原始读数"
        rows.append({"run_id": run["run_id"], "params": {k: params[k] for k in variables},
                     "metrics": {k: raw[k] for k in columns}, "reason": reason,
                     "feasible": None if reason else judged["feasible"]})
        if reason:
            continue
        metrics = {k: v for k, v in raw.items() if not k.endswith("_curve")}
        waves = {k: v for k, v in raw.items() if k.endswith("_curve") and v}
        metrics["_bo"] = {**judged, "phase": "import", "label": f"CST Run {run['run_id']}",
                          "run_id": run["run_id"]}
        data.append({"params": params, "metrics": metrics, "waves": waves, "score": score,
                     "valid": judged["feasible"]})
    for skipped in extracted["skipped"]:
        rows.append({"params": {}, "metrics": {}, "feasible": None, **skipped})

    # Cosmetic labels, random UI IDs, search budget and acquisition controls do not
    # create a second copy. Include actual observations, even when .cst has not changed.
    options = config["algo"].get("bo") or {}
    identity = {"path": os.path.normcase(config["cstPath"]), "revision": config["projectRevision"],
                "window": config["env"]["stableTime"], "type": config["algo"]["type"],
                "params": {p["name"]: {k: v for k, v in p.items() if k != "id"} for p in config["paramsList"]},
                "targets": [_target_identity(t) for t in config["targetsList"]],
                "options": {k: options.get(k) for k in ("objective", "frequencyMetric", "roles", "roleMode",
                            "cavities", "centeredSlot", "slotParameters", "parameterDecimals")}, "rows": rows}
    digest = hashlib.sha256(_canonical(identity).encode())
    for i, row in enumerate(data):
        serialized = _canonical(row)
        digest.update(serialized.encode())
        data[i] = json.loads(serialized)
    fingerprint = digest.hexdigest()
    warnings = []
    if row_limit is not None and len(rows) > row_limit:
        warnings.append(f"预览只显示前 {row_limit} 条，导入按全部记录统计。")
    if any(row["reason"] for row in rows):
        warnings.append("跳过的记录不会入库。请核对固定参数、扫描变量范围和结果路径。")
        for p in config["paramsList"]:
            key = p["name"]
            values = [run["params"][key] for run in extracted["runs"]]
            if not values:
                continue
            lo, hi = min(values), max(values)
            if (p["opt"] and (lo < p["min"] or hi > p["max"])) or (not p["opt"] and lo != hi):
                warnings.append(f"原工程中 {key} 的实测范围为 {lo:g} 至 {hi:g}，请核对变量设置。")
    if data and not any(row["valid"] for row in data):
        warnings.append("当前条件下没有达标点。入库仅保留观测，各模型会按有效读数分别筛选。")
    if any(row["metrics"].get(t["name"]) == 0 and (t.get("constraints") or {}).get("enable")
           and (t.get("constraints") or {}).get("max_fluc") is not None
           and (t.get("constraints") or {}).get("fluc_type", "relative") == "relative"
           for t in config['targetsList'] for row in data):
        warnings.append("存在均值为零的记录，相对波动无定义，不能作为该波动或受其约束的目标训练样本。")
    preview = {"name": label, "total": len(rows), "accepted": len(data), "skipped": len(rows) - len(data),
               "rows": rows[:row_limit], "warnings": warnings, "fingerprint": fingerprint}
    config["taskName"] = label
    config["cstDataset"] = {"version": 1, "fingerprint": fingerprint, "count": len(data),
                            "total": len(rows), "skipped": len(rows) - len(data)}
    record_evidence(config)
    return preview, config, data


def _target_identity(target):
    fields = ("mode", "weight", "reference_scale", "target_val", "tolerance")
    constraints = target.get("constraints") or {}
    return {**dataset_metric(target), **{k: target.get(k) for k in fields},
            "constraints": {k: v for k, v in constraints.items() if v is not None and
                            (k, v) not in (("enable", False), ("fluc_type", "relative"))}}


def dataset_id(fingerprint):
    return "cst_" + fingerprint[:24]


def persist(db, config, data):
    """Idempotent under concurrent requests, including data-center deletion and reimport."""
    meta = config["cstDataset"]
    task_id = dataset_id(meta["fingerprint"])
    if not data:
        raise ValueError("没有可入库的 CST 记录，请先核对预览中的跳过原因")
    with db.begin():
        db.execute(text("BEGIN IMMEDIATE"))
        existing = db.get(Task, task_id)
        if existing is not None:
            old = (existing.config_json or {}).get("cstDataset") or {}
            if existing.status != "imported" or old.get("fingerprint") != meta["fingerprint"]:
                raise ValueError("数据集编号与已有记录冲突，已保留原记录")
            return {"task_id": existing.id, "name": existing.name, "count": old["count"], "duplicate": True}
        db.add(Task(id=task_id, name=config["taskName"], cst_path=config["cstPath"],
                    config_json=config, status="imported"))
        db.flush()
        for index, row in enumerate(data, 1):
            point = Individual(task_id=task_id, gen_index=index, ind_index=1,
                               params_json=row["params"], metrics_json=row["metrics"],
                               score=row["score"], is_valid=row["valid"])
            db.add(point)
            if row["waves"]:
                db.flush()
                db.add(Waveform(individual_id=point.id, task_id=task_id, gen_index=index,
                                ind_index=1, waves_json=row["waves"]))
    return {"task_id": task_id, "name": config["taskName"], "count": len(data), "duplicate": False}
