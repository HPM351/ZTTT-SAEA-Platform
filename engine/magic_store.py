"""Independent MAGIC verification library, separate from CST optimization state."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from tempfile import SpooledTemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from sqlalchemy import func
from sqlalchemy.exc import OperationalError

from database import MagicRun, Individual, Task, SessionLocal, begin_read_snapshot
from project_config import get_data_dir, get_magic_runs_dir
from . import magic_bridge, magic_confirmation, magic_rebuild, magic_results, magic_source
from .bo_cold import COLD_BO_TYPES
from .magic_paths import local
from .magic_source import require, Unsupported, fingerprint, signature

ACTIVE = ("queued", "starting", "running", "cancelling", "indexing")
ENDED = ("completed", "incomplete", "failed", "cancelled", "interrupted", "quarantined")
EXTS = (".m3d", ".log", ".grd", ".toc", ".fld", ".par", ".sum", ".vu3", ".OBI", ".OBR", ".tlg")
MARKER = "review-request.json"
ID = re.compile(r"[0-9a-f]{32}")
DECK = re.compile(r"[^<>:\"/\\|?*\x00-\x1f]{1,176}\.m3d", re.I)


def busy(db=None, task_id=None):
    if db is None:
        with SessionLocal() as session:
            return busy(session, task_id)
    try:
        q = db.query(MagicRun.id).filter(MagicRun.status.in_(ACTIVE))
        return (q if task_id is None else q.filter_by(task_id=task_id)).first() is not None
    except OperationalError as exc:
        if "no such table: magic_runs" in str(exc):
            return False
        raise


def root():
    return local(get_magic_runs_dir(get_data_dir()), file=False)


def folder(run_id, attempt):
    require(ID.fullmatch(run_id) and type(attempt) is int and 1 <= attempt <= 999,
            "复核归档标识无效")
    return local(root() / run_id / f"attempt-{attempt:03d}", file=False)


def deck_path(row):
    name = row.detail.get("deck", "")
    require(DECK.fullmatch(name) and name == Path(name).name, "输入文件名无效")
    return local(folder(row.id, row.attempt) / name)


def _files(deck, external=False):
    require(DECK.fullmatch(deck.name), "请选择 .m3d 输入文件")
    files = [local(deck)]
    for ext in EXTS[1:]:
        p = deck.with_suffix(ext)
        if p.exists():
            files.append(local(p))
        elif external:
            require(ext != ".log", f"请同时提供同名的 {ext} 结果")
    table = deck.parent / "Observe_Table.txt"
    if table.is_file() and (not external or (len(list(deck.parent.glob("*.m3d"))) == 1 and
                                            b"WRITE_TABLE" in deck.read_bytes().upper())):
        files.append(local(table))
    if external:
        require(deck.with_suffix(".grd") in files or table in files,
                "请提供同名 .grd 或与唯一输入匹配的 Observe_Table.txt")
    return files


def import_preview(path):
    source = local(path, file=False)
    if source.is_dir():
        decks = [p for p in source.iterdir() if p.suffix.lower() == ".m3d"]
        require(len(decks) == 1, "文件夹需含唯一的 .m3d，多个输入请直接选择其中一个文件")
        source = decks[0]
    source = local(source)
    require(0 < source.stat().st_size <= 32*1024**2, "M3D 为空或超过 32 MiB")
    files = _files(source, external=True)
    total = sum(p.stat().st_size for p in files)
    require(total <= 64*1024**3, "单份归档超过 64 GiB")
    log = magic_results._log(source, source.read_text("latin1"), None)
    return dict(deck=source.name, path=str(source), log=log, size=total,
                preview_id=signature([str(source), _stamp(files)]),
                files=[{"name": p.name, "size": p.stat().st_size} for p in files])


def _solver():
    try:
        return dict(available=True, path=str(magic_bridge.configured_solver()))
    except (ValueError, OSError) as exc:
        return dict(available=False, message=str(exc))


def public(row):
    d = row.detail
    return dict(id=row.id, task_id=row.task_id, name=row.name, batch=row.batch, ordinal=row.ordinal,
                uploaded=bool(d.get("uploaded")), source_path=source_path(row),
                status=row.status, origin=row.origin, source_index=row.source_index,
                source_individual=row.source_individual, source_no=d.get("source_no", row.source_index),
                source_task=d.get("source_task"), after_gen=row.after_gen, display_no=row.display_no,
                attempt=row.attempt, parallel=row.parallel, cancel=row.cancel, created_at=row.created_at,
                inputs_current=row.origin == "generated" and d.get("generator") == magic_source.GENERATOR_VERSION,
                updated_at=row.updated_at, **{k: d.get(k) for k in (
                    "message", "counts", "progress", "log", "revision", "inputs", "has_results",
                    "requested_ns", "started_at", "ended_at", "size", "mode", "deck", "archive", "generator", "review",
                    "family", "solver_path")})


def _snapshot(db, task_id):
    begin_read_snapshot(db)
    task = db.get(Task, task_id)
    require(task and task.status == "completed" and
            ((task.config_json or {}).get("algo") or {}).get("type") in COLD_BO_TYPES,
            "请选择已完成的普通 BO 或混合 BO 任务")
    return magic_confirmation.snapshot(db, task)


def _number(gen, previous):
    return gen + sum(1 for row in previous if row.after_gen < gen)


def _view_id(stored, prior):
    task, checkpoint, individuals = stored
    # Stable as jobs progress, changes when the CST candidate or numbering changes.
    payload = [task["id"], task["config_json"], (checkpoint or {}).get("gen"),
               [[r["id"], r["gen_index"], r["params_json"], r["metrics_json"], r["score"], r["is_valid"]]
                for r in individuals], [[r.id, r.display_no] for r in prior]]
    return magic_source.sha(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf8"))


def _assert_view(db, stored, view_id):
    if not view_id:
        return
    prior = db.query(MagicRun).filter_by(task_id=stored[0]["id"]).order_by(MagicRun.display_no).all()
    require(view_id == _view_id(stored, prior), "CST 记录或复核编号已经变化，请刷新任务后重新选点")


def options(db, task_id):
    stored = _snapshot(db, task_id)
    prior = db.query(MagicRun).filter_by(task_id=task_id).order_by(MagicRun.display_no).all()
    task, checkpoint, rows = stored
    best, points, issue = None, [], None
    try:
        _, points, best = magic_rebuild.review_points(*stored)
    except (Unsupported, TypeError, ValueError, KeyError, IndexError, AttributeError, ArithmeticError) as exc:
        issue = str(exc)[:320] if isinstance(exc, Unsupported) else "历史断点或参数不完整，无法核实自动转换"
    if not points and not issue:
        issue = "该任务没有可复核的本轮 CST 实测点。历史复验、旧复算和失败点均不可选。"
    by_index = {p["index"]: p for p in points}
    choices = []
    for row in rows:
        i = row["gen_index"]
        p = by_index.get(i)
        audit = (row.get("metrics_json") or {}).get("_bo") or {}
        readings = {key: value for key, value in (row.get("metrics_json") or {}).items()
                    if not key.startswith("_") and type(value) in (float, int)}
        choices.append(dict(index=i, readings=readings, no=_number(i, prior), individual_id=row["id"],
                            feasible=bool(row["is_valid"]), phase=audit.get("phase"), status=audit.get("status"),
                            params=row["params_json"], objective=p and p["objective"],
                            value=p and p["measured_value"], selectable=bool(p),
                            manual_link=can_link(row), best=(i == best)))
    cfg = task["config_json"]
    state = ((checkpoint or {}).get("state_json") or {}).get("bo_state") or {}
    return dict(task_id=task_id, name=task["name"], candidates=choices, best=best, issue=issue,
                view_id=_view_id(stored, prior),
                runs=[public(row) for row in prior], next_no=len(rows)+len(prior)+1,
                source=cfg.get("cstPath"), revision=cfg.get("projectRevision"),
                pinned=bool(state.get("magic_source_digest")), solver=_solver(),
                variables=[p["name"] for p in cfg.get("paramsList", []) if p.get("opt")],
                targets=[t["name"] for t in cfg.get("targetsList", []) if t.get("name")])


def can_link(row):
    audit = (row.get("metrics_json") or {}).get("_bo") or {}
    return (not audit.get("reuse") and audit.get("phase") not in ("confirmation", "reuse")
            and audit.get("status") in ("feasible", "infeasible") and row.get("ind_index") == 1)


def _select(stored, indices):
    if indices:
        policy, chosen, _ = magic_rebuild.review_points(*stored, indices=indices)
        return policy.names, chosen
    _, _, names, best = magic_rebuild.task_candidate(*stored)
    return names, [best]


def prepare(db, task_id, indices, project=None, view_id=None):
    """Fixed program only. Verify all requested coordinates before offering files."""
    from .task_bo import ARCHIVE_ROOT
    stored = _snapshot(db, task_id)
    task, checkpoint, rows = stored
    _assert_view(db, stored, view_id)
    active, candidates = _select(stored, indices)
    config = task["config_json"]
    revision = config["projectRevision"]
    digest = (checkpoint["state_json"].get("bo_state") or {}).get("magic_source_digest")
    if digest and not project:
        require(re.fullmatch(r"sim_[a-zA-Z0-9_-]+", task_id), "任务编号无效")
        spec = magic_confirmation._read_pin(ARCHIVE_ROOT/task_id, revision, digest)
        task = {**task, "pin_digest": digest}
    else:
        source = local(project or config["cstPath"])
        require(source.suffix.lower() == ".cst", "请提供原始 CST 工程")
        spec = magic_source.capture_source(source, revision)
    result = []
    for point in candidates:
        model = magic_source.bind_source(spec, point["parameters"], active=active)
        bundle = magic_rebuild.build_bundle(model, point)
        mapping = json.loads(bundle["mapping.json"])
        require(mapping["readback"]["passed"] and mapping["readback"]["sha256"] == magic_source.sha(
            bundle["verify.m3d"]), "输入静态反读未通过")
        result.append((point, rows[point["index"]-1]["id"], bundle, mapping))
    return task, len(rows), result


def inspect_inputs(db, task_id, indices, project=None, view_id=None):
    _, _, prepared = prepare(db, task_id, indices, project, view_id)
    return [input_review(files, m, p["index"]) for p, _, files, m in prepared]


def input_review(files, mapping, index=None):
    checked = mapping["readback"]
    return dict(index=index, digest=checked["sha256"], generator=mapping["generator"],
                family=mapping["source"]["family"], comparisons=checked["input_comparison"],
                cells=checked["cells"], notes=mapping["limitations"], review=mapping["review"],
                sections=files["sections.html"].decode("utf8"))


def bundle_bytes(db, task_id, indices, project=None, view_id=None):
    _, _, prepared = prepare(db, task_id, indices, project, view_id)
    files = {}
    for n, (point, _, bundle, _) in enumerate(prepared, 1):
        prefix = f"{n:02d}-CST-{point['index']}/" if len(prepared) > 1 else ""
        for name, data in bundle.items():
            files[prefix+name] = data
    return magic_rebuild.zipped(files)


def _reserve(db, task_id, count, prepared, batch, name, parallel, origin, details, import_key=None, *, status=None):
    previous = []
    if task_id:
        task = db.get(Task, task_id)
        require(task and task.status == "completed" and db.query(func.count(Individual.id)).filter_by(
            task_id=task_id).scalar() == count, "CST 任务已变化，请重新打开")
        previous = db.query(MagicRun).filter_by(task_id=task_id).order_by(MagicRun.display_no).all()
    rows = []
    for n, ((idx, individual), (run_id, detail)) in enumerate(zip(prepared, details), 1):
        no = count+len(previous)+n if task_id else None
        if task_id:
            detail.update(source_no=_number(idx, previous), source_task=task_id)
        row = MagicRun(id=run_id, batch=batch, ordinal=n, task_id=task_id, display_no=no,
                       source_index=idx, source_individual=individual, after_gen=count if task_id else None,
                       name=name, origin=origin, import_key=import_key,
                       status=status or ("queued" if origin == "generated" else "indexing"),
                       parallel=parallel, detail=detail)
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def _write_inputs(run_id, attempt, batch, files):
    here = folder(run_id, attempt)
    here.mkdir(parents=True, exist_ok=False)
    try:
        # The solver's writable input must not be the sole copy used to retry.
        original = here / "submitted"
        original.mkdir()
        checks = {}
        for name in magic_confirmation.INPUT:
            raw = files[name]
            (here/name).write_bytes(raw)
            (original/name).write_bytes(raw)
            checks[name] = magic_source.sha(raw)
        receipt = dict(id=run_id, attempt=attempt, batch=batch, hashes=checks)
        (here/MARKER).write_text(json.dumps(receipt), "utf8")
        return checks
    except BaseException:
        _remove_staging([here])
        raise


def _submitted(row, attempt):
    here = folder(row.id, attempt)
    require(row.origin == "generated" and row.detail["deck"] == "verify.m3d", "不能执行导入的文件")
    receipt = json.loads(local(here/MARKER).read_text("utf8"))
    require(receipt == dict(id=row.id, attempt=attempt, batch=row.batch, hashes=row.detail["hashes"]),
            "找不到本次本机提交的输入凭据")
    original = here / "submitted"
    if not original.exists():
        original = here  # pre-snapshot attempts are usable only if all hashes still match
    return _read_checked(original, magic_confirmation.INPUT, receipt["hashes"])


def _read_checked(parent, names, expected):
    files = {}
    for name in names:
        path = local(parent/name)
        require(path.stat().st_size <= 64*1024**2, f"{name} 大小异常")
        data = path.read_bytes()
        require(magic_source.sha(data) == expected.get(name), f"{name} 已被修改，拒绝使用")
        files[name] = data
    return files


def _check_launch_version(files):
    mapping = json.loads(files["mapping.json"])
    require(mapping.get("generator") == magic_source.GENERATOR_VERSION and
            mapping["readback"].get("program_checked") and mapping["readback"].get("zmin_face_checked") and
            magic_source.sha(files["verify.m3d"]) == mapping["readback"]["sha256"],
            "此输入不含当前版本的电壁和源功核验。原归档已保留，请从任务重新预览并生成复核点。")


def verified_inputs(row):
    here = folder(row.id, row.attempt)
    files = _submitted(row, row.attempt)
    if row.status == "queued" and not row.cancel:
        _check_launch_version(files)
    for name in magic_confirmation.INPUT:
        require(fingerprint(local(here/name)) == row.detail["hashes"][name], f"{name} 已被修改，禁止提交")
    return here


def _remove_staging(paths):
    # Only abandoned staging attempts created by the current call.
    for item in paths:
        try:
            if item.parent.parent == root() and ID.fullmatch(item.parent.name) and (
                    re.fullmatch(r"attempt-[0-9]{3}", item.name) and local(item, file=False) == item):
                shutil.rmtree(item)
                item.parent.rmdir()
        except OSError:
            pass


def submit(db, task_id, indices, project, batch, parallel, digests=None, view_id=None):
    require(ID.fullmatch(batch) and 1 <= parallel <= 5, "提交标识或并行数无效")
    previous = db.query(MagicRun).filter_by(batch=batch).order_by(MagicRun.ordinal).all()
    token = signature([task_id, indices, project, parallel, digests, view_id])
    if previous:
        require(all(row.detail.get("token") == token for row in previous), "本批次编号已用于其他请求")
        return [public(r) for r in previous]
    magic_bridge.configured_solver()
    task, count, prepared = prepare(db, task_id, indices, project, view_id)
    require(digests, "请先预览所选点的输入核对单，按顺序提交每份输入的摘要")
    require(digests == [m["readback"]["sha256"] for _, _, _, m in prepared],
            "输入已与预览不符，请重新核对后提交")
    request = [(p["index"], individual) for p, individual, _, _ in prepared]
    require(not db.query(MagicRun.id).filter(MagicRun.task_id == task_id, MagicRun.status.in_(ACTIVE),
            MagicRun.source_index.in_([i for i, _ in request])).first(), "所选点已有复核在进行，请勿重复提交")
    here = []
    try:
        details = []
        for point, _, bundle, mapping in prepared:
            rid = uuid4().hex
            hashes = _write_inputs(rid, 1, batch, bundle)
            here.append(folder(rid, 1))
            details.append((rid, dict(deck="verify.m3d", inputs=True, token=token,
                generator=mapping["generator"], review=mapping["review"],
                revision=mapping["source"]["sha256"], requested_ns=mapping["physics"]["duration_ns"],
                source_path=project or task["config_json"].get("cstPath"), family=mapping["source"]["family"],
                pin_digest=task.get("pin_digest"),
                candidate=point, mode="manual" if indices else "best", hashes=hashes,
                message="等待空闲名额", archive=str(here[-1]))))
        rows = _reserve(db, task_id, count, request, batch, task["name"], min(len(request), parallel),
                        "generated", details)
        result = [public(r) for r in rows]
        db.commit()
        return result
    except BaseException:
        db.rollback()
        _remove_staging(here)
        raise


def _stamp(paths):
    records = {}
    for p in paths:
        st = p.stat()
        records[p.name] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return records


def _copy_result(p, dest):
    before = p.stat()
    digest = hashlib.sha256()
    with p.open("rb") as f, dest.open("xb") as out:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            out.write(chunk)
            digest.update(chunk)
    after = p.stat()
    require((before.st_size, before.st_mtime_ns, before.st_ino) ==
            (after.st_size, after.st_mtime_ns, after.st_ino) and dest.stat().st_size == before.st_size,
            "复制时原文件发生变化，请在求解完全结束后导入")
    return digest.hexdigest()


def import_result(db, path, name=None, task_id=None, index=None, view_id=None, preview_id=None):
    """Only copy native outputs. No shell, MCL commands or macros are executed."""
    from . import magic_evidence
    preview = import_preview(path)
    require(not preview_id or preview_id == preview["preview_id"], "预览后文件发生了变化，请重新识别结果")
    require(bool(task_id) == bool(index), "手动关联时需同时指定任务和原始点")
    deck = Path(preview["path"])
    files = _files(deck, external=True)
    rid = uuid4().hex
    here = folder(rid, 1)
    here.mkdir(parents=True, exist_ok=False)
    try:
        require(shutil.disk_usage(here).free > preview["size"] + 512*1024**2, "磁盘需要容纳结果副本并留出 512 MiB")
        before = _stamp(files)
        require(sum(st[0] for st in before.values()) == preview["size"], "导入前文件已变化，请重新检查")
        checks = {p.name: _copy_result(p, here/p.name) for p in files}
        require(before == _stamp(_files(deck, external=True)), "原结果仍在写入，请在求解完全结束后导入")
        key = signature([task_id, index, checks])
        # Older records used only selected payload hashes. A changed log / TOC must
        # never reuse a stale completion verdict, even when all traces are identical.
        legacy = signature([task_id, index, checks[deck.name], checks.get(deck.with_suffix(".grd").name),
                            checks.get("Observe_Table.txt"), checks.get(deck.with_suffix(".fld").name),
                            checks.get(deck.with_suffix(".par").name)])
        legacy_grd = signature([task_id, index, checks[deck.name], checks.get(deck.with_suffix(".grd").name),
                                checks.get(deck.with_suffix(".fld").name), checks.get(deck.with_suffix(".par").name)])
        candidates = db.query(MagicRun).filter(MagicRun.import_key.in_([key, legacy, legacy_grd]))
        previous = next((r for r in candidates.order_by(MagicRun.created_at)
                         if r.detail.get("hashes") == checks), None)
        if previous:
            if (previous.catalog or {}).get("version", 0) < magic_results.CATALOG_VERSION:
                # Re-importing the same bytes can upgrade an old index without renumbering.
                existing = deck_path(previous)
                require(all(fingerprint(local(existing.parent / k)) == v for k, v in checks.items()),
                        "原归档与校验记录不一致，请核对后重试")
                cat = magic_results.build_catalog(here/deck.name)
                _set_import_catalog(previous, cat)
                db.commit()
            _remove_staging([here])
            return {**public(previous), "duplicate": True}
        cat = magic_results.build_catalog(here/deck.name)
        labels = dict(deck=deck.name, hashes=checks, source_path=str(deck), message="外部观测 · 未核验与 CST 的物理一致性",
                      counts=cat["counts"], log=cat["log"], size=preview["size"], archive=str(here),
                      has_results=True, mode="linked" if task_id else "standalone")
        count, individual = 0, None
        if task_id:
            stored = _snapshot(db, task_id)
            _assert_view(db, stored, view_id)
            task, _, candidates = stored
            count = len(candidates)
            match = next((r for r in candidates if r["gen_index"] == index), None)
            require(match and can_link(match), "仅能关联本任务已完成的实测 CST 点")
            labels.update(source_label=task["name"], candidate=magic_evidence.linked_candidate(task, match))
            individual = match["id"]
        rows = _reserve(db, task_id, count, [(index, individual)], uuid4().hex, (name or "").strip() or deck.stem,
                        1, "external", [(rid, labels)], key)
        row = rows[0]
        _set_import_catalog(row, cat)
        result = public(row)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        _remove_staging([here])
        raise


def _set_import_catalog(row, cat):
    row.catalog = cat
    conflict = cat.get("frame_conflicts", [])
    row.status = "completed" if cat["log"]["complete"] and not conflict else "incomplete"
    message = ("附件与本次记录无法核对，已隔离 " + "、".join(conflict)
               if conflict else "外部观测 · 未核验与 CST 的物理一致性")
    row.detail = {**row.detail, "message": message, "counts": cat["counts"], "log": cat["log"]}


def is_translation(row):
    return (row.origin == "generated" and row.detail.get("mode") == "translation"
            and row.task_id is None and row.source_index is None and row.source_individual is None
            and row.display_no is None and not row.detail.get("source_task") and not row.detail.get("candidate"))


def _translation_files(path, revision=None):
    source = local(path)
    require(source.suffix.lower() == ".cst", "请选择本机保存的 .cst 工程文件")
    model = magic_source.source_model(source, expected_revision=revision)
    files = magic_rebuild.build_bundle(model)
    _check_launch_version(files)
    mapping = json.loads(files["mapping.json"])
    require(mapping["readback"]["passed"] and mapping["candidate"] is None and
            mapping["source"]["sha256"] == fingerprint(source),
            "工程已变化或静态反读未通过，请保存 CST 后重新转译")
    return source, files, mapping


def upload_name(name):
    require(isinstance(name, str) and re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]{1,156}\.cst', name, re.I)
            and not Path(name).is_reserved() and Path(name).name == name,
            "请拖入一个名称有效的 .cst 文件")
    return name


def verify_snapshot(detail, archive):
    if detail.get("uploaded"):
        path = archive / "attempt-001" / "source" / upload_name(detail["uploaded"])
        require(fingerprint(local(path)) == detail.get("revision"), "转译工程快照与记录摘要不符")


def source_path(row):
    if row.detail.get("uploaded"):
        try:
            return str(folder(row.id, 1) / "source" / upload_name(row.detail["uploaded"]))
        except (ValueError, OSError):
            return None
    return row.detail.get("source_path")


def translate(db, path, name, batch, *, uploaded=False):
    """A durable input, not a job. It is never visible to the dispatcher until confirmed."""
    require(ID.fullmatch(batch), "转译请求标识无效")
    source, files, mapping = _translation_files(path)
    name = (name or "").strip() or source.stem[:160]
    revision = mapping["source"]["sha256"]
    token = signature(["translation", source.name if uploaded else str(source), revision, name, mapping["readback"]["sha256"]])
    existing = db.query(MagicRun).filter_by(batch=batch).first()
    if existing:
        require(is_translation(existing) and existing.detail.get("token") == token,
                "该请求对应另一份工程或参数，请重新选择工程")
        return public(existing)
    rid = uuid4().hex
    here = folder(rid, 1)
    checks = _write_inputs(rid, 1, batch, files)
    try:
        if uploaded:
            snapshot = here / "source" / upload_name(source.name)
            snapshot.parent.mkdir()
            source.rename(snapshot)
            source = snapshot
        detail = dict(mode="translation", inputs=True, token=token, source_path=str(source) if not uploaded else None,
                      uploaded=source.name if uploaded else None,
                      family=mapping["source"]["family"], revision=revision, deck="verify.m3d",
                      hashes=checks, archive=str(here), generator=mapping["generator"], review=mapping["review"],
                      requested_ns=mapping["physics"]["duration_ns"], size=sum(len(v) for v in files.values()),
                      message="已按工程存档参数生成输入，尚未运行。请核对后决定是否仿真。")
        row, = _reserve(db, None, 0, [(None, None)], batch, name, 1, "generated", [(rid, detail)], status="ready")
        result = public(row)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        _remove_staging([here])
        raise


def _approval_id(row):
    return signature([row.id, row.attempt, row.detail["revision"], row.detail["hashes"], row.detail["generator"]])


def translation_review(row):
    from .magic_sections import sections

    require(is_translation(row), "此记录不是独立转译")
    files = _submitted(row, row.attempt)
    if row.status == "ready":
        verified_inputs(row)
    mapping = json.loads(files["mapping.json"])
    source = json.loads(files["source.json"])
    require(mapping["candidate"] is None and mapping["source"]["sha256"] == source["sha256"] == row.detail["revision"]
            and mapping["readback"]["passed"] and mapping["readback"]["sha256"] == magic_source.sha(files["verify.m3d"])
            and mapping["source_json_sha256"] == magic_source.sha(files["source.json"]),
            "归档输入与原工程的核对信息不一致，请重新转译")
    # Render the preview ourselves. Do not execute an HTML file from a transferred workspace.
    info = input_review({**files, "sections.html": sections(mapping)}, mapping)
    physics = mapping["physics"]
    return dict(**info, receipt=_approval_id(row), parameters=source["parameters"],
                voltage=physics["requested_V"], field=physics["magnetic_T"][2], duration=physics["duration_ns"],
                deck=files["verify.m3d"].decode("ascii"))


def _verify_translation_source(row):
    # A restored library cannot grant execution rights to a supplied M3D file.
    # Regenerate from the original CST before each explicit submission.
    path = source_path(row)
    require(path, "缺少可核实的原 CST 工程路径，请重新转译")
    source = local(path, file=False)
    require(source.is_file(), "原 CST 文件已移动。请从新位置重新转译，已归档的输入仍可导出。")
    require(fingerprint(source) == row.detail["revision"], "原 CST 文件已变化，请重新转译并核对")
    _, files, _ = _translation_files(source, row.detail["revision"])
    require({name: magic_source.sha(raw) for name, raw in files.items()} == row.detail["hashes"],
            "工程或生成规则与核对时不同，请重新转译")


def start_translation(db, row, receipt):
    require(is_translation(row) and row.status == "ready" and row.attempt == 1 and not row.cancel,
            "只能启动未运行过的独立转译，请刷新记录")
    require(receipt == _approval_id(row), "本次核对与待运行文件不一致，请刷新后重新确认")
    exe = magic_bridge.configured_solver()
    _verify_translation_source(row)
    verified_inputs(row)
    detail = {**row.detail, "message": "已确认输入，等待本机求解", "solver_path": str(exe)}
    claimed = db.query(MagicRun).filter_by(id=row.id, status="ready", attempt=1, cancel=False).update(
        {"status": "queued", "detail": detail}, synchronize_session=False)
    require(claimed == 1, "此转译已提交，请刷新记录")
    db.commit()
    db.refresh(row)
    return public(row)


def retry(db, row):
    require(row.origin == "generated" and row.status in ("failed", "interrupted", "cancelled", "incomplete"),
            "该记录不能重试")
    if is_translation(row):
        _verify_translation_source(row)
    else:
        task = db.get(Task, row.task_id) if row.task_id else None
        require(task and task.status == "completed", "原任务已移除或正在追加")
        require(not db.query(MagicRun.id).filter(MagicRun.task_id == row.task_id, MagicRun.status.in_(ACTIVE),
                MagicRun.source_index == row.source_index).first(), "该点已有复核任务正在运行")
    magic_bridge.configured_solver()
    files = _submitted(row, row.attempt)
    _check_launch_version(files)
    old = row.detail
    attempt = row.attempt+1
    staged = folder(row.id, attempt)
    _write_inputs(row.id, attempt, row.batch, files)
    try:
        detail = {k: old[k] for k in ("deck", "inputs", "token", "revision", "requested_ns", "candidate",
                                      "generator", "review",
                                      "mode", "hashes", "source_no", "source_task", "source_path", "family", "uploaded", "pin_digest")
                  if k in old}
        detail.update(attempts=[*old.get("attempts", []), dict(attempt=row.attempt, status=row.status,
                      message=old.get("message"), ended_at=old.get("ended_at"), solver_path=old.get("solver_path"))],
                      message="重新排队，保留原编号",
                      archive=str(staged))
        row.detail, row.attempt, row.status, row.cancel, row.catalog = detail, attempt, "queued", False, None
        db.flush()
        result = public(row)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        _remove_staging([staged])
        raise


def report_zip(row, left=None, right=None):
    from . import magic_evidence
    require(row.status in {"completed", "incomplete"} and row.catalog, "本次没有可用观测")
    mapping = None
    if row.origin == "generated":
        mapping = json.loads(_submitted(row, row.attempt)["mapping.json"])
    report = magic_evidence.report(row, deck_path(row), row.catalog, mapping=mapping, left=left, right=right)
    return magic_rebuild.zipped(magic_evidence.documents(report))


def package(row, *, inputs=False, attempt=None, output=None):
    attempt = row.attempt if attempt is None else attempt
    require(1 <= attempt <= row.attempt, "复核次数不存在")
    require(inputs or row.status not in ACTIVE or attempt < row.attempt, "请在该次运行结束后下载完整结果")
    here = folder(row.id, attempt)
    name = row.detail.get("deck", "")
    require(DECK.fullmatch(name), "输入名称无效")
    deck = here/name
    generated = row.origin == "generated"
    frozen = _submitted(row, attempt) if generated else _read_checked(here, [name], row.detail["hashes"])
    extras = []
    if not inputs:
        if generated:
            extras.extend((f, f.name) for f in _files(deck) if f.name != name)
            extras.extend((here/n, n) for n in ("console.txt", "report.json", "comparison.html", MARKER) if (here/n).is_file())
            for filename, raw in frozen.items():
                if (here/filename).is_file() and fingerprint(local(here/filename)) != magic_source.sha(raw):
                    extras.append((here/filename, "changed/"+filename))
        else:
            allowed = {f.name for f in _files(deck)}
            for filename in row.detail["hashes"]:
                require(filename in allowed, "原始归档缺少文件，请核查数据目录")
                if filename != name:
                    extras.append((here/filename, filename))
    tmp = output if output is not None else SpooledTemporaryFile(max_size=8*1024**2, dir=root())
    try:
        with ZipFile(tmp, "w", allowZip64=True) as z:
            for filename, raw in frozen.items():
                z.writestr(filename, raw, compress_type=ZIP_DEFLATED)
            for path, filename in extras:
                path = local(path)
                expected = row.detail.get("hashes", {}).get(filename)
                info = ZipInfo.from_file(path, filename, strict_timestamps=False)
                info.compress_type = ZIP_STORED if path.stat().st_size > 8*1024**2 else ZIP_DEFLATED
                digest = hashlib.sha256()
                with path.open("rb") as src, z.open(info, "w", force_zip64=True) as dest:
                    for chunk in iter(lambda: src.read(1024*1024), b""):
                        dest.write(chunk)
                        if expected:
                            digest.update(chunk)
                require(not expected or digest.hexdigest() == expected, f"归档中的 {filename} 已发生变化")
        if output is None:
            tmp.seek(0)
        return tmp
    except BaseException:
        if output is None:
            tmp.close()
        raise
