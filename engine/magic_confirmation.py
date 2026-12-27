"""Post-search MAGIC confirmation. No optimizer callbacks, scores or CST fallbacks."""
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
from tempfile import SpooledTemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from . import magic_bridge, magic_output, magic_report
from .magic_rebuild import build_bundle, task_candidate
from .magic_source import Unsupported, source_model, capture_source, bind_source, fingerprint, require, sha

logger = logging.getLogger(__name__)
FORMAT = "hpm-magic-confirmation-v1"
FINAL = {"completed", "incomplete", "failed", "blocked", "skipped", "stopped", "interrupted"}
INPUT = ("verify.m3d", "source.json", "mapping.json", "README.md", "sections.html")
OUTPUT = ("verify.log", "verify.sum", "Observe_Table.txt")
NOTE = ("CST 保留原任务的指标和提取方式。MAGIC 用原出口全截面净功率、源功、发射电流及局部场谱分别报告。"
        "全截面净功率与指定波导模功率口径不同，局部场的谱峰不能确定模式。"
        "不推算 CST 定义的效率，不按差值判定通过或修改排名。")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def preview(cfg, names):
    """Advisory only. A supported source can still have an unsupported optimum."""
    result = {"solver_configured": False, "family": None, "notes": []}
    try:
        magic_bridge.configured_solver()
        result["solver_configured"] = True
    except OSError as exc:
        result["notes"].append(str(exc)+"。未设置时只归档可生成的输入。")
    try:
        m = source_model(cfg["cstPath"], expected_revision=cfg["projectRevision"], active=names)
        result["family"] = m.family
    except (Unsupported, OSError) as exc:
        result["notes"].append("当前工程不能自动转换，CST 搜索仍可进行。"+str(exc)[:180])
    return result


def _root(folder):
    base = Path(folder)
    require(re.fullmatch(r"sim_[a-zA-Z0-9_-]+", base.name) and base.resolve() == base.absolute(),
            "任务归档路径无效或指向链接")
    path = base / "magic_review"
    require(not path.is_symlink() and path.resolve() == base/"magic_review" and
            not (base/"magic_review.cst").exists(), "复核目录与工程或链接冲突")
    return path


def _read_pin(folder, revision, digest):
    require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest), "缺少工程快照的核对摘要")
    path = _root(folder)/("origin-"+digest+".json")
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 64*1024*1024,
            "已锁定的工程元数据快照不可用")
    raw = path.read_bytes()
    require(sha(raw) == digest, "复核工程元数据与断点摘要不符")
    spec = json.loads(raw)
    require(spec["sha256"] == revision, "源工程版本与当前任务不一致")
    return spec


def pin_source(folder, cfg, names, saved=None):
    """Only modeling metadata is needed. Respect 'clean' and in-place project modes."""
    revision = cfg["projectRevision"]
    if saved:
        _read_pin(folder, revision, saved)
        return saved
    source = Path(cfg["cstPath"])
    require(source.stem.lower() != "magic_review", "源工程与复核归档目录同名，请另选工程文件名")
    spec = capture_source(source, revision)
    bind_source(spec, active=names)
    raw = json.dumps(spec, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    digest = sha(raw)
    path = _root(folder)/("origin-"+digest+".json")
    path.parent.mkdir(exist_ok=True)
    if not path.exists() and not path.is_symlink():
        temporary = path.with_name(uuid4().hex+".part")
        try:
            with temporary.open("xb") as dst:
                dst.write(raw)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    _read_pin(folder, revision, digest)
    return digest


def snapshot(db, task):
    """Materialize all candidate evidence in a single read transaction."""
    from database import Checkpoint, Individual
    checkpoint = db.get(Checkpoint, task.id)
    rows = db.query(Individual).filter_by(task_id=task.id).order_by(
        Individual.gen_index, Individual.ind_index).all()

    def fields(row):
        return {col.name: getattr(row, col.name) for col in row.__table__.columns}

    return fields(task), fields(checkpoint) if checkpoint else None, [fields(row) for row in rows]


def _candidate(factory, task_id):
    from database import Task, begin_read_snapshot
    with factory() as db:
        begin_read_snapshot(db)
        stored = snapshot(db, db.get(Task, task_id))
    return task_candidate(*stored, closing=True)


def current(cfg, state, task_id):
    """Do not expose a previous attempt as the result of appended search points."""
    if not isinstance(state, dict):
        return None
    report = state.get("magic_review")
    algo = cfg.get("algo") or {}
    if (isinstance(report, dict) and report.get("format") == FORMAT and report.get("task_id") == task_id
            and (algo.get("bo") or {}).get("confirmationMode") == "magic"
            and report.get("search_calls") == algo.get("nGen")
            and report.get("project_revision") == cfg.get("projectRevision")
            and report.get("record_count") == len(state.get("records") or [])):
        return report
    return None


def public(task, checkpoint):
    if not task or not checkpoint or not isinstance(checkpoint.state_json, dict):
        return None
    report = current(task.config_json or {}, checkpoint.state_json.get("bo_state"), task.id)
    if report and report.get("status") not in FINAL and task.status not in {"running", "stopping"}:
        report = {**report, "status": "interrupted", "message": "复核中断，未取得完整的 MAGIC 报告"}
    return report


def _save_db(factory, task_id, report):
    """Modify only the report, never rewrite committed BO points from memory."""
    from database import Checkpoint
    with factory.begin() as db:
        row = db.get(Checkpoint, task_id)
        require(row and not row.finished and row.gen == report["record_count"], "复核期间断点已改变")
        envelope = row.state_json
        state = envelope["bo_state"]
        require(state.get("pending") is None and len(state["records"]) == row.gen and
                envelope["bo_binding"]["search_calls"] == report["search_calls"] and
                envelope["bo_binding"]["projectRevision"] == report["project_revision"],
                "不能将复核结果写入其他轮次的断点")
        row.state_json = {**envelope, "bo_state": {**state, "magic_review": report}}


def _archive(folder, report):
    run_id = report["run_id"]
    require(re.fullmatch("[0-9a-f]{32}", run_id), "复核编号无效")
    directory = _root(folder)/run_id
    require(not directory.is_symlink() and directory.resolve() == directory, "复核目录无效")
    return directory


def _write_report(directory, report):
    temporary = directory/(uuid4().hex+".tmp")
    with temporary.open("x", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, allow_nan=False, indent=2)
    temporary.replace(directory/"comparison.json")
    if report["status"] in FINAL:
        temporary.write_bytes(magic_report.html(report))
        temporary.replace(directory/"comparison.html")


def _output_files(directory):
    return {name: {"bytes": path.stat().st_size, "sha256": fingerprint(path)}
            for name in OUTPUT if (path := directory/name).is_file() and not path.is_symlink()
            and path.resolve() == path}


def package(folder, report):
    """Whitelist only this task's recorded files. Reject modified, linked or missing evidence."""
    require(report and report["status"] in FINAL and report["task_id"] == Path(folder).name, "尚无可下载的复核记录")
    directory = _archive(folder, report)
    payload = SpooledTemporaryFile(max_size=8*1024*1024)
    try:
        with ZipFile(payload, "w", compression=ZIP_DEFLATED, compresslevel=3) as z:
            z.writestr("comparison.json", json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
            z.writestr("comparison.html", magic_report.html(report))
            for name, meta in report.get("artifacts", {}).items():
                require(name in INPUT+OUTPUT, "发现未知复核文件")
                path = directory/name
                bad = "复核附件缺失或内容已变，请查看数据库保留的报告"
                require(not path.is_symlink() and path.is_file() and path.resolve() == path and
                        path.stat().st_size == meta["bytes"], bad)
                if name == "verify.m3d":
                    require(meta["sha256"] == (report.get("input") or {}).get("deck_sha256"), bad)
                # Check the actual bytes written into the private spool, before handing it to HTTP.
                digest, size = hashlib.sha256(), 0
                with path.open("rb") as src, z.open(name, "w", force_zip64=meta["bytes"] >= 2**31) as dst:
                    for part in iter(lambda: src.read(1024*1024), b""):
                        size += len(part)
                        require(size <= meta["bytes"], bad)
                        digest.update(part)
                        dst.write(part)
                require(size == meta["bytes"] and digest.hexdigest() == meta["sha256"], bad)
        payload.seek(0)
        return payload
    except BaseException:
        payload.close()
        raise


def _input(mapping):
    p, g = mapping["physics"], mapping["geometry"]
    return {"source": mapping["source"], "evaluated_parameter_sha256": mapping["evaluated_parameter_sha256"],
            "deck_sha256": mapping["readback"]["sha256"], "checked": mapping["readback"]["passed"],
            "cells": mapping["readback"]["cells"], "volumes": mapping["readback"]["volumes"],
            "copies": g["copies"], "comparison": mapping["readback"]["input_comparison"],
            "requested_V": p["requested_V"], "magnetic_T": p["magnetic_T"], "duration_ns": p["duration_ns"],
            "pulse_ns": p["pulse_ns"], "emission": p["emission"], "emitter": g["emitter"],
            "output_plane_mm": g["domain_mm"]["z_max"], "output_radius_mm": g["domain_mm"]["output_radius"],
            "generator": mapping.get("generator"), "review": mapping.get("review"),
            "limitations": mapping["limitations"][1:]}


def confirm(factory, folder, policy, state, stopping, notify, *, source_error=None):
    """Called only after the CST environment has closed. Never use the legacy fixed deck."""
    task_id, cfg = folder.name, policy.config
    old = current(cfg, state, task_id)
    if old and old["status"] in FINAL and (old["status"] != "stopped" or old.get("charged")):
        return old
    if old and old.get("charged"):
        # A crash can leave a live orphan. A persisted launch reservation must not produce two solves.
        report = {**old, "status": "interrupted", "finished_at": now(),
                  "message": "上次已预留 MAGIC 启动次数，进程结果无法确认，未重复提交。请检查原始日志。"}
        # Only the pre-launch inputs were sealed. An orphan may still be appending to the logs.
        try:
            _write_report(_archive(folder, report), report)
        except (OSError, Unsupported):
            report["archive_warning"] = "无法更新复核目录，中断记录已保留在任务库内"
        _save_db(factory, task_id, report)
        return report
    report = {"format": FORMAT, "task_id": task_id, "run_id": uuid4().hex,
              "project_revision": cfg.get("projectRevision"), "search_calls": policy.search_calls,
              "record_count": len(state["records"]), "started_at": now(), "charged": False, "cst": None,
              "input": None, "magic": None, "physical_equivalence_verified": False, "note": NOTE}
    directory = None

    def stage(status, message, *, final=False):
        report.update(status=status, message=message)
        if final:
            report["finished_at"] = now()
            if directory is not None:
                try:
                    if report["charged"]:
                        report["artifacts"] = {**report.get("artifacts", {}), **_output_files(directory)}
                except OSError:
                    report["archive_warning"] = "无法核对复核附件，报告保留在任务库内"
        if directory is not None:
            try:
                _write_report(directory, report)
            except OSError:
                if not final:
                    raise
                report["archive_warning"] = "无法写入复核目录，报告保留在任务库内"
        _save_db(factory, task_id, report)
        if not final:
            notify(message, report.copy())
        return report

    def launch():
        report["charged"] = True
        stage("running", f"MAGIC 正在独立复核本轮最优可行点 #{report['cst']['index']}")

    def progress(elapsed):
        notify(f"MAGIC 复核中，已等待 {elapsed//60} 分 {elapsed%60} 秒", report.copy())

    def perform():
        nonlocal directory
        path = _archive(folder, report)
        path.mkdir(parents=True, exist_ok=False)
        directory = path
        stage("preparing", "CST 搜索结束，正在核对最优点、源工程和 MAGIC 输入")
        if stopping():
            return "stopped", "复核已停止，未启动 MAGIC"
        if not policy.best([r for r in policy.own_records(state) if r.get("origin") != "reuse"]):
            return "skipped", "本轮没有自主设计的可行点，未启动 MAGIC"
        source, revision, active, candidate = _candidate(factory, task_id)
        report["cst"] = candidate
        require(revision == cfg["projectRevision"] and source == cfg["cstPath"], "复核源工程与任务不符")
        require(not source_error, str(source_error))
        spec = _read_pin(folder, revision, state.get("magic_source_digest"))
        require(spec["file"] == Path(source).name, "锁定的工程与提交文件名不符")
        model = bind_source(spec, candidate["parameters"], active=active)
        report["source_metadata_sha256"] = state["magic_source_digest"]
        bundle = build_bundle(model, candidate)
        mapping = json.loads(bundle["mapping.json"])
        bundle["README.md"] = ("# 自动复核归档\n\n先打开 comparison.html 查看最终状态和两边的结果。"
                               "下方核对单、mapping.json 和截面图生成于提交求解前，仅记录输入准备阶段。\n\n"
                               ).encode("utf8") + bundle["README.md"]
        require(mapping["readback"]["passed"] and mapping["source"]["sha256"] == revision and
                sha(bundle["verify.m3d"]) == mapping["readback"]["sha256"], "MAGIC 输入未通过反读核对")
        for name in INPUT:
            with (directory/name).open("xb") as f:
                f.write(bundle[name])
        report["input"] = _input(mapping)
        report["artifacts"] = {name: {"bytes": len(bundle[name]), "sha256": sha(bundle[name])} for name in INPUT}
        duration = report["input"]["duration_ns"]
        start = candidate["recorded_window_start_ns"]
        if start is not None and not 0 <= start < duration:
            return "blocked", "CST 统计起点在仿真时长之外，未擅自改变时间窗"
        if stopping():
            return "stopped", "已保留输入，用户停止了复核"
        result = magic_bridge.run_magic(directory/"verify.m3d", timeout=None,
                                        expected_sha256=report["input"]["deck_sha256"],
                                        before_launch=launch, is_stopping=stopping, progress=progress)
        report["charged"] = bool(result["launched"])
        native = report["magic"] = {k: result[k] for k in ("launched", "elapsed", "returncode", "error")}
        if result["stopped"]:
            return "stopped", result["error"]
        if not result["launched"]:
            return "blocked", result["error"]
        if fingerprint(directory/"verify.m3d") != report["input"]["deck_sha256"]:
            return "failed", "求解输入已改变，无法将 MAGIC 结果归属于候选点"
        native.update(magic_output.collect(directory, start, duration))
        if not result["completed"]:
            return "failed", result["error"]
        if native["issues"]:
            return "incomplete", "MAGIC 证据不完整。"+"；".join(native["issues"])
        return "completed", f"MAGIC 已完成第 {candidate['index']} 点复核，两套读数已分别归档"

    try:
        status, message = perform()
    except (Unsupported, OSError) as exc:
        status, message = ("failed" if report["charged"] else "blocked"), str(exc)[:500]
    except Exception as exc:
        logger.exception("[%s] MAGIC post-search review failed", task_id)
        status, message = "failed", "复核异常，CST 记录已保留。"+str(exc)[:300]
    return stage(status, message, final=True)
