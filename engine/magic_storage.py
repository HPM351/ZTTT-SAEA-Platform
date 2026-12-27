"""Traceable MAGIC storage and verified, non-destructive directory changes."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import database
import project_config as paths
from . import magic_installation as installation, magic_store as store
from .magic_paths import local
from .magic_source import fingerprint, require, signature

EXPORT = re.compile(r"MAGIC-[\w.-]+\.(?:zip|csv|m3d)", re.I)
RESERVE = 512 * 1024**2


def _nearest(path):
    for p in (path, *path.parents):
        if p.exists():
            require(p.is_dir(), f"目录被同名文件占用 · {p}")
            return p
    raise ValueError("找不到本机磁盘，请检查盘符和路径")


def destination(raw):
    raw = str(raw or "").strip().strip('"')
    target = local(raw or paths.get_data_dir() / "magic_runs", file=False)
    require(target.parent != target, "请选择专用文件夹，不可直接使用磁盘根目录")
    if os.name == "nt":
        require(all(not part.endswith((" ", ".")) and not Path(part).is_reserved()
                    and not re.search(r'[<>"|?*\x00-\x1f]', part) for part in target.parts[1:]),
                "MAGIC 目录名称含 Windows 保留字符或设备名")
    if paths.is_desktop_mode():
        install = paths._packaged_install_dir()
        if install:
            for protected in (install / "app", install / "runtime"):
                require(target != protected and protected not in target.parents, "请勿将归档放在程序更新会替换的目录中")
    require(target not in {paths.get_data_dir(), paths.get_bo_runs_dir(), paths.get_task_projects_dir(),
                           paths.get_logs_dir(), paths.get_configs_dir(), paths.APP_ROOT},
            "请为 MAGIC 单独选择一个子目录，例如 magic_runs")
    _nearest(target)
    return target


def _export_files(root):
    folder = local(root / "exports", file=False)
    if folder.is_dir():
        for entry in folder.iterdir():
            if EXPORT.fullmatch(entry.name):
                yield local(entry)


def _walk(tree):
    # Only descend into explicitly identified archives. Never follow linked folders.
    for child in local(tree, file=False).iterdir():
        if child.is_dir():
            yield from _walk(child)
        else:
            yield local(child)


def _rows(db):
    rows = db.query(database.MagicRun).order_by(database.MagicRun.id).all()
    for row in rows:
        require(row.status not in store.ACTIVE, "MAGIC 正在排队或运行，请结束后再更改目录")
        require(store.ID.fullmatch(row.id) and 1 <= row.attempt <= 999, "MAGIC 归档编号或次数无效")
    return rows


def _stamp(p):
    stat = p.stat()
    return (stat.st_size, stat.st_mtime_ns, stat.st_ino)


def _plan(db, target):
    source = store.root()
    rows = _rows(db)
    require(source not in target.parents and target not in source.parents, "新旧 MAGIC 目录不能相互嵌套")
    manifest, units, rebind = {}, [], []
    # Resolve from the trusted roots, never from an absolute path stored in a foreign database.
    for row in rows:
        origin = local(source / row.id, file=False)
        dest = local(target / row.id, file=False)
        if not origin.exists() and dest.is_dir():
            origin = dest
            rebind.append(row.id)
        for i in range(1, row.attempt + 1):
            attempt = local(origin / f"attempt-{i:03d}", file=False)
            require(attempt.is_dir(), f"找不到归档 · {attempt}。请先找回原文件或选择含完整归档的目录")
        units.append((origin, dest))
    for item in _export_files(source):
        units.append((item, local(target / "exports" / item.name, file=False)))
    size = needed = 0
    for origin, dest in units:
        if origin.is_dir():
            require(not dest.exists() or dest.is_dir(), f"目标存在同名文件 · {dest}")
            if origin != dest and dest.is_dir():
                for existing in _walk(dest):
                    original = local(origin / existing.relative_to(dest), file=False)
                    require(original.is_file(), f"目标归档存在额外文件，未合并 · {existing}")
            entries = _walk(origin)
        else:
            entries = [origin]
        for file in entries:
            other = local(dest / file.relative_to(origin), file=False) if file != origin else dest
            info = _stamp(file)
            size += info[0]
            if other.exists():
                require(_stamp(local(other))[0] == info[0], f"目标同名文件大小不同，未覆盖 · {other}")
            else:
                needed += info[0]
            manifest[str(file)] = (info, str(other), _stamp(other) if other.exists() else None)
    free = shutil.disk_usage(_nearest(target)).free
    require(free > needed + RESERVE, "目标磁盘空间不足以复制历史归档并保留 512 MiB")
    identity = signature([str(source), str(target), str(database.DB_PATH), manifest,
                          [(row.id, row.attempt, row.status, row.detail.get("hashes")) for row in rows]])
    result = dict(source=str(source), target=str(target), free=free, size=size, copy_bytes=needed,
                  records=len(rows), exports=len(units)-len(rows), files=len(manifest), rebind=len(rebind),
                  changed=target != source, plan_id=identity)
    return result, rows, manifest


def preview(db, raw):
    target = destination(raw)
    parent = _nearest(target)
    with tempfile.NamedTemporaryFile(dir=parent, prefix=".magic-check-"):
        pass
    if target == store.root():
        return dict(source=str(target), target=str(target), changed=False, free=shutil.disk_usage(parent).free)
    return _plan(db, target)[0]


def _verify_archive(row, target):
    detail = row.detail
    store.verify_snapshot(detail, target / row.id)
    hashes = detail.get("hashes") or {}
    deck = detail.get("deck", "")
    require(store.DECK.fullmatch(deck) and deck in hashes and Path(deck).name == deck, "归档缺少有效输入及摘要")
    for n in range(1, row.attempt + 1):
        here = local(target / row.id / f"attempt-{n:03d}", file=False)
        frozen = here / "submitted" if row.origin == "generated" and (here / "submitted").is_dir() else here
        for name, expected in hashes.items():
            require(name == Path(name).name and fingerprint(local(frozen / name)) == expected,
                    f"历史归档摘要不符 · {row.id} / {n} / {name}")
    if detail.get("has_results"):
        local(here / deck)
        local((here / deck).with_suffix(".log"))
        if not (here / deck).with_suffix(".grd").is_file():
            local(here / "Observe_Table.txt")
    return here


def _copy_verified(source, dest, created):
    if dest.exists():
        require(fingerprint(local(dest)) == fingerprint(source), f"目标文件内容不同，未覆盖 · {dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    local(dest.parent, file=False)
    # Interrupted writes never appear under a real filename. Only publish a verified copy.
    temp = dest.with_name(f".magic-{uuid4().hex}.part")
    try:
        digest = store._copy_result(source, temp)
        require(fingerprint(local(temp)) == digest, f"复制后校验失败 · {source.name}")
        _publish(temp, dest)
        created.append(dest)
    finally:
        temp.unlink(missing_ok=True)


def _publish(temp, dest):
    if os.name == "nt":
        temp.rename(dest)  # Windows rename never replaces an existing destination.
    else:
        os.link(temp, dest)
        temp.unlink()


def _previous(settings, exclude):
    # Location history is informational only. Never read or launch a recorded path.
    rows = settings.get("magic_previous_roots")
    if not isinstance(rows, list):
        return []
    return [dict(path=r["path"], switched=r.get("switched")) for r in rows
            if isinstance(r, dict) and isinstance(r.get("path"), str) and Path(r["path"]) not in exclude]


@contextmanager
def change_root(updates, current, confirmation, *, switching_workspace=False):
    """Called inside the shared task/workspace admission guard. Commit before releasing rollback."""
    if switching_workspace and updates.get("db_path") == "" and "magic_runs_dir" not in updates:
        # A new database with its own default archive. Keep the old pair intact.
        yield None
        return
    if "data_dir" in updates and not current.get("magic_runs_dir") and not updates.get("magic_runs_dir"):
        # A general data directory change alone must never strand an existing MAGIC library.
        if store.root().exists():
            updates["magic_runs_dir"] = str(store.root())
    if "magic_runs_dir" not in updates:
        yield None
        return
    raw = updates["magic_runs_dir"]
    target = destination(raw)
    updates["magic_runs_dir"] = str(target) if raw else ""
    if target == store.root():
        yield None
        return
    require("db_path" not in updates and "data_dir" not in updates,
            "请先单独保存 MAGIC 目录，再切换数据库或用户数据根目录")
    created = []
    try:
        with database.SessionLocal() as db:
            result, rows, manifest = _plan(db, target)
            require(not (result["records"] or result["exports"]) or confirmation == result["plan_id"],
                    "请先检查 MAGIC 目录并确认迁移。记录或目标目录有变化时需重新核对")
            target.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=local(target, file=False), prefix=".magic-check-"):
                pass
            for raw_path, (info, dest, existing) in manifest.items():
                path = local(raw_path)
                require(_stamp(path) == info, "迁移期间源文件发生变化，请重新检查")
                if str(path) != dest:
                    _copy_verified(path, local(dest, file=False), created)
                require(_stamp(path) == info, "复制时源文件发生变化，已停止迁移")
            for row in rows:
                here = _verify_archive(row, target)
                row.detail = {**row.detail, "archive": str(here)}
            db.flush()
            previous = _previous(current, {target, store.root()})
            if result["records"] > result["rebind"] or result["exports"]:
                previous.insert(0, dict(path=result["source"], switched=datetime.now().isoformat(timespec="seconds")))
            updates["magic_previous_roots"] = previous
            yield result, db
    except BaseException:
        # Only the files made by this call can be removed. Existing destinations are never replaced.
        for file in reversed(created):
            try:
                local(file).unlink()
            except (OSError, ValueError):
                pass
        raise


def _bo_snapshots(root):
    if not local(root, file=False).is_dir():
        return
    for job in root.iterdir():
        if not re.fullmatch(r"sim_[A-Za-z0-9_-]+", job.name):
            continue
        folder = local(job / "magic_review", file=False)
        if folder.is_dir():
            for file in folder.iterdir():
                if re.fullmatch(r"origin-[0-9a-f]{64}\.json", file.name):
                    yield local(file)


def _source_snapshot(row):
    digest = row.detail.get("pin_digest") or ""
    task_id = row.task_id or row.detail.get("source_task") or ""
    if re.fullmatch("[0-9a-f]{64}", str(digest)) and re.fullmatch("sim_[A-Za-z0-9_-]+", str(task_id)):
        return str(paths.get_bo_runs_dir() / task_id / "magic_review" / f"origin-{digest}.json")
    return None


def info(db):
    root = store.root()
    exports = local(root / "exports", file=False)
    data = dict(root=str(root), default_root=str(paths.get_data_dir() / "magic_runs"),
                exports=str(exports), solver=installation.status(), suggestion=installation.storage_suggestion(),
                database=str(database.DB_PATH), settings=str(paths.get_settings_path()),
                previous=_previous(paths.read_settings(), {root}),
                logs=str(paths.get_logs_dir()), bo_runs=str(paths.get_bo_runs_dir()),
                system_drive=os.name == "nt" and root.drive.casefold() == os.environ.get("SystemDrive", "C:").casefold(),
                active=store.busy(db), free=None, exists=root.is_dir(), records=[], errors=[])
    try:
        data["free"] = shutil.disk_usage(_nearest(root)).free
    except (OSError, ValueError) as exc:
        data["errors"].append(str(exc))
    for row in db.query(database.MagicRun).order_by(database.MagicRun.created_at.desc()).all():
        try:
            here = store.folder(row.id, row.attempt)
            deck = row.detail.get("deck", "")
            present = bool(store.DECK.fullmatch(deck) and Path(deck).name == deck and local(here / deck))
        except (OSError, ValueError):
            present = False
            here = None
        data["records"].append(dict(id=row.id, name=row.name, status=row.status, origin=row.origin,
                                    mode=row.detail.get("mode"), attempt=row.attempt, present=present,
                                    source=store.source_path(row), pin=_source_snapshot(row),
                                    solver=row.detail.get("solver_path"),
                                    archive=str(here) if here else str(root / row.id / f"attempt-{row.attempt:03d}"),
                                    recorded=row.detail.get("archive"), deck=row.detail.get("deck")))
    return data


def inventory(db, run_id=None, attempt=None, *, snapshots=False):
    """On-demand listing only. No raw reads or recursive disk walk when opening Settings."""
    solver = None
    if snapshots:
        require(not run_id and attempt is None, "请单独查看 BO 工程快照")
        folder = paths.get_bo_runs_dir()
        entries = _bo_snapshots(folder)
    elif run_id:
        require(store.ID.fullmatch(run_id), "归档标识无效")
        row = db.get(database.MagicRun, run_id)
        require(row and 1 <= (attempt or row.attempt) <= row.attempt, "归档次数不存在")
        number = attempt or row.attempt
        folder = store.folder(row.id, number)
        history = row.detail if number == row.attempt else next(
            (item for item in row.detail.get("attempts", []) if item.get("attempt") == number), {})
        solver = history.get("solver_path")
        require(folder.is_dir(), f"归档目录不存在 · {folder}")
        entries = _walk(folder)
    else:
        folder = store.root() / "exports"
        entries = _export_files(store.root())
    files = []
    for p in entries:
        try:
            meta = p.stat()
            files.append(dict(name=p.relative_to(folder).as_posix(), size=meta.st_size, mtime=meta.st_mtime_ns//1000000))
        except FileNotFoundError:
            continue
    files.sort(key=lambda f: f["name"] if run_id else -f["mtime"])
    return dict(folder=str(folder), files=files, total=sum(f["size"] for f in files), solver=solver)


def reveal(db, kind, run_id=None, attempt=None):
    if kind == "attempt":
        require(run_id and store.ID.fullmatch(run_id), "请先选择一份归档")
        row = db.get(database.MagicRun, run_id)
        require(row and 1 <= (attempt or row.attempt) <= row.attempt, "归档次数不存在")
        folder = store.folder(row.id, attempt or row.attempt)
    elif kind == "solver":
        folder = Path(installation.describe(paths.get_magic_config()["exe"])["directory"])
    else:
        dirs = {"archive": store.root(), "exports": store.root() / "exports",
                "database": Path(database.DB_PATH).parent, "logs": paths.get_logs_dir(),
                "settings": paths.get_settings_path().parent, "bo": paths.get_bo_runs_dir(),
                "program": paths.APP_ROOT, "data": paths.get_data_dir(), "configs": paths.get_configs_dir(),
                "projects": paths.get_task_projects_dir(), "documents": paths.get_assistant_docs_dir(),
                "errors": paths.get_error_packages_dir()}
        require(kind in dirs, "请选择设置中已有的文件位置")
        folder = dirs[kind]
    require(local(folder, file=False).is_dir(), "目录尚未生成或已移动，请先核对路径")
    require(os.name == "nt", "当前系统请复制路径后打开")
    os.startfile(str(folder))
    return {"path": str(folder)}


def save_export(stem, suffix, chunks=(), *, writer=None):
    """No arbitrary output paths. A unique name on the archive volume, even for multi-GiB ZIPs."""
    name = re.sub(r"[^\w.-]", "_", stem)[:90]
    filename = f"MAGIC-{name}-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.{suffix}"
    require(EXPORT.fullmatch(filename), "导出格式无效")
    folder = local(store.root() / "exports", file=False)
    folder.mkdir(exist_ok=True, parents=True)
    dest = local(folder / filename, file=False)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix=".part") as out:
        temp = Path(out.name)
        try:
            if writer:
                writer(out)
            else:
                for chunk in chunks:
                    out.write(chunk)
            size = out.tell()
            require(size > 0, "导出内容为空")
            out.close()
            _publish(temp, dest)
        finally:
            out.close()
            temp.unlink(missing_ok=True)
    return dict(path=str(dest), filename=filename, size=size)
