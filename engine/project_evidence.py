"""Read-only evidence for explaining CST revisions. Never grants BO reuse."""
import hashlib
import json
from pathlib import Path
import re

from .job_files import check_project_revision
from .tube_describe import PROJECT_FILES, _project_texts


def _digest(value):
    canonical = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _parameters(rows):
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get("name")
        if not isinstance(name, str) or not name.strip() or name in result:
            return None
        values = {k: row[k] for k in ("expr", "value", "unit") if k in row}
        if not ("expr" in values or "value" in values):
            return None
        result[name] = _digest(values)
    return result


def parameter_stamp(project, parameters):
    """工程参数来源和原始常量的摘要，与用户调整后的优化基准分开保存。"""
    from .job_files import prefer_packed_model
    return _digest({"packed_first": prefer_packed_model(project), "parameters": parameters})


def current_evidence(project):
    """Only retain digests of model definitions, never expressions, code or results."""
    project = Path(project)
    evidence = {"version": 1}
    if project.suffix.lower() != ".cst" or not project.is_file():
        return evidence
    # Match the model source used by role inference. A partial packed project
    # must not be filled in using an unrelated directory of the same name.
    source = _project_texts(project, PROJECT_FILES, partial=True)
    for filename, key in zip(PROJECT_FILES, ("parameters", "history")):
        try:
            data = json.loads(source.get(filename) or "{}")
            rows = data.get(key) if isinstance(data, dict) else None
            if not isinstance(rows, list):
                continue
            if key == "parameters":
                parameters = _parameters(rows)
                if parameters is not None:
                    evidence[key] = parameters
            else:
                evidence[key] = {"count": len(rows), "digest": _digest(rows)}
        except (ValueError, RecursionError, OverflowError):
            # Missing or malformed definitions cannot prove that a section changed.
            continue

    # Check sidecars separately even if the active copy policy favours the package.
    # Only inspect these known local files, never paths from database records.
    directory = {}
    for name in (*PROJECT_FILES, "Model/Model.par"):
        file = project.with_suffix("") / name
        if file.is_file():
            try:
                directory[name] = hashlib.sha256(file.read_bytes()).hexdigest()
            except OSError:
                directory[name] = None
    if "Model/Model.par" not in directory:
        folder = project.with_suffix("")
        for legacy in sorted(folder.rglob("Model.par")):
            if legacy.is_file():
                directory[legacy.relative_to(folder).as_posix()] = hashlib.sha256(legacy.read_bytes()).hexdigest()
    if directory:
        evidence["directory"] = directory
    return evidence


def record_evidence(config):
    """Taken after configuration validation and kept outside the dataset identity."""
    if config.get("projectRevision"):
        evidence = current_evidence(config["cstPath"])
        check_project_revision(config)
        config["projectEvidence"] = evidence


def compare_evidence(previous, current):
    """Compare actual snapshots only. Optimizer bounds and values are not model evidence."""
    if not isinstance(previous, dict) or previous.get("version") != current.get("version"):
        return {"status": "unavailable", "reason": "旧任务未保存可比的参数与建模历史摘要，无法判断具体改动。"}
    before, after = previous.get("parameters"), current.get("parameters")
    params = {"status": "unavailable", "reason": "缺少可比较的参数表。"}
    model = {"status": "unavailable", "reason": "缺少可比较的建模历史。"}
    if (isinstance(before, dict) and isinstance(after, dict)
            and all(_valid_digest(v) for v in before.values())):
        params = {"status": "unchanged" if before == after else "changed",
                  "added": sorted(after.keys() - before.keys()),
                  "removed": sorted(before.keys() - after.keys()),
                  "changed": sorted(k for k in before.keys() & after.keys() if before[k] != after[k])}
    before, after = previous.get("history"), current.get("history")
    if (isinstance(before, dict) and isinstance(after, dict) and type(before.get("count")) is int
            and before["count"] >= 0 and _valid_digest(before.get("digest"))):
        model = {"status": "unchanged" if before["digest"] == after["digest"] else "changed",
                 "previous_count": before["count"], "current_count": after["count"]}
    available = sum(r["status"] != "unavailable" for r in (params, model))
    return {"status": ("unavailable", "partial", "ok")[available], "parameters": params, "history": model,
            "notice": "仅比较参数表达式、值、单位及建模历史记录，不能据此判定物理等价或跨版本复用。"}
