"""本机工作区的文件准备与可回退切换。旧工程源目录只读，活动库最后启用。"""
import json
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from sqlalchemy.orm import sessionmaker

import database
from . import llm_store


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with tmp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if tmp.read_bytes() != data:
            raise OSError(f"设置写入校验失败 {path}")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def restore_files_on_error(paths):
    # 这里仅保存小型设置文件。数据库与归档由下方同盘换名操作管理。
    originals = {p: p.read_bytes() if p.is_file() else None for p in paths}
    try:
        yield
    except BaseException as error:
        failures = []
        for path, data in reversed(list(originals.items())):
            try:
                if data is None:
                    if path.is_file():
                        path.unlink()
                elif not path.is_file() or path.read_bytes() != data:
                    atomic_bytes(path, data)
            except OSError as exc:
                failures.append(str(exc))
        if failures:
            raise RuntimeError(f"{error}。请核对未能还原的设置文件 {' / '.join(failures)}") from error
        raise


def check_lawlib(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("规律库完整性检查失败")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "laws" not in tables:
            raise ValueError("规律库缺少 laws 表")
        db.execute("SELECT law_id, status, vars, alpha, beta, statement, relation, metric FROM laws LIMIT 0")
        if "law_bindings" in tables:
            db.execute("SELECT vars_key, law_id, mapping, confidence, adapted, ts FROM law_bindings LIMIT 0")


def archive_sources(base):
    return [d for d in (base / "backups" / "bo_runs", base / "bo_runs") if d.is_dir()]


def _magic_records(conn):
    from .magic_store import ACTIVE, ID

    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='magic_runs'").fetchone():
        return {}
    records = {}
    for rid, attempt, status in conn.execute("SELECT id, attempt, status FROM magic_runs"):
        if not isinstance(rid, str) or not ID.fullmatch(rid) or not isinstance(attempt, int) or not 1 <= attempt <= 999:
            raise ValueError("MAGIC 记录编号或运行次数无效")
        if status in ACTIVE:
            raise ValueError("源工作区仍有排队或运行中的 MAGIC 复核，请完成或取消后再导入")
        records[rid] = attempt
    return records


def magic_plan(inspected, target, override=""):
    """Only migrate referenced archives. Never follow absolute paths stored in a foreign DB."""
    from .magic_store import local

    db = Path(inspected["db_path"])
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        records = _magic_records(conn)
    if not records:
        return {}, []
    inspected["magic_run_count"] = len(records)
    src = local(Path(override.strip()) if override.strip() else db.parent / "magic_runs", file=False)
    dst = local(target, file=False)
    inspected["sibling_magic_runs"] = str(src)
    items, missing = [], []
    for rid, attempt in sorted(records.items()):
        folder = local(src / rid, file=False)
        if not all((folder / f"attempt-{n:03d}").is_dir() for n in range(1, attempt+1)):
            missing.append(rid)
        elif src != dst:
            items.append((folder, dst / rid, "magic_runs"))
    if missing:
        raise ValueError(f"找不到 {len(missing)} 份完整的 MAGIC 归档（含 {missing[0]}）。请选择原数据目录里的 magic_runs 文件夹")
    return records, items


def stage_magic(source, dest):
    """Never traverse a reparse point or silently accept a changing solver output."""
    from .magic_store import local, _copy_result

    local(source, file=False)
    dest.mkdir(parents=True, exist_ok=False)
    for entry in source.iterdir():
        if entry.is_dir():
            stage_magic(entry, dest / entry.name)
        else:
            _copy_result(local(entry), dest / entry.name)


def bind_magic_archives(db_file, records, staged, target):
    """Check the actual snapshot before swapping anything, and rebase only the copied DB."""
    from .magic_store import local, DECK, verify_snapshot
    from .magic_source import fingerprint

    with closing(sqlite3.connect(db_file)) as conn, conn:
        if _magic_records(conn) != records:
            raise ValueError("MAGIC 记录在迁移期间发生变化，请重新预览")
        for rid, attempt in records.items():
            raw, origin = conn.execute("SELECT detail, origin FROM magic_runs WHERE id=?", (rid,)).fetchone()
            detail = json.loads(raw)
            deck = detail.get("deck", "")
            if not DECK.fullmatch(deck) or deck != Path(deck).name:
                raise ValueError(f"MAGIC 输入文件名无效 · {rid}")
            root = (staged if (staged / rid).is_dir() else target) / rid
            verify_snapshot(detail, root)
            hashes = detail.get("hashes") or {}
            if deck not in hashes:
                raise ValueError(f"MAGIC 缺少输入摘要 · {rid}")
            for n in range(1, attempt+1):
                sub = f"attempt-{n:03d}"
                here = local(root / sub, file=False)
                frozen = here / "submitted" if origin == "generated" and (here / "submitted").is_dir() else here
                for name, expected in hashes.items():
                    if Path(name).name != name or fingerprint(local(frozen / name)) != expected:
                        raise ValueError(f"MAGIC 归档与源库摘要不符 · {rid} / {sub} / {name}")
            if detail.get("has_results"):
                local(here / deck)
                local((here / deck).with_suffix(".log"))
                if not (here / deck).with_suffix(".grd").is_file():
                    local(here / "Observe_Table.txt")
            detail["archive"] = str(target / rid / sub)
            conn.execute("UPDATE magic_runs SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), rid))


def input_files(inspected, target_runs, target_configs, preference=""):
    """两种归档目录同时存在时按任务合并。重名任务只能选一份，禁止覆盖式混合。"""
    sources, duplicate = {}, []
    roots = archive_sources(Path(inspected["base_dir"]))
    for root in roots:
        for item in sorted(root.iterdir()):
            if item.name.startswith("_") or item.name.startswith("."):
                continue
            name = os.path.normcase(item.name)
            if name in sources:
                if item.resolve() == sources[name].resolve():
                    continue
                duplicate.append(item.name)
                if preference != "direct":
                    continue
            sources[name] = item
    files = [(item, target_runs / item.name, "bo_runs") for item in sources.values()]
    if inspected.get("sibling_configs"):
        files.extend((item, target_configs / item.name, "configs")
                     for item in sorted(Path(inspected["sibling_configs"]).glob("*.json"))
                     if item.name.lower() != "app_settings.json" and item.is_file())
    files = [entry for entry in files if entry[0].resolve() != entry[1].resolve()]
    return files, duplicate


def prepare_database(path, archives):
    """仅处理独立副本，不重置外部源库里可能仍在运行的任务。"""
    engine = database._create_sqlite_engine(f"sqlite:///{path}")
    try:
        sessions = sessionmaker(bind=engine)
        with sessions.begin() as db:
            stopped = db.query(database.Task).filter(database.Task.status.in_(("running", "stopping"))).update(
                {"status": "stopped"}, synchronize_session=False)
        logs = llm_store.import_archives(archives, factory=sessions)
        return sum(logs.values()), stopped
    finally:
        engine.dispose()


class WorkspaceSwap:
    """以任务目录为单位切换，避免不同运行的复盘文件混在同一任务目录。"""
    def __init__(self, staging, backups):
        self.staging = staging
        self.backups = backups
        self.undo = []
        self.conflicts = []

    def install(self, staged, target, label, *, keep_backup=False):
        target.parent.mkdir(parents=True, exist_ok=True)
        # 不能让同名任务的目录链接指向另一套工作区。
        if target.is_symlink() or (hasattr(target, "is_junction") and target.is_junction()):
            raise OSError(f"请先检查目标链接 {target}")
        previous = None
        if target.exists():
            previous = (self.backups if keep_backup else self.staging / "rollback") / label
            previous.parent.mkdir(parents=True, exist_ok=True)
            if previous.exists():
                raise FileExistsError(previous)
            target.replace(previous)
            if keep_backup:
                self.conflicts.append(str(previous))
        self.undo.append((target, previous))
        if staged is not None:
            staged.replace(target)

    def install_database(self, staged, target):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = target.with_name(target.name + suffix)
            if sidecar.exists():
                self.install(None, sidecar, sidecar.name)
        self.install(staged, target, target.name)

    def rollback(self):
        failures = []
        for i, (target, previous) in enumerate(reversed(self.undo)):
            try:
                if target.exists():
                    target.replace(self.staging / f"cancelled-{i}")
                if previous is not None:
                    previous.replace(target)
            except OSError as exc:
                failures.append(str(exc))
        if failures:
            raise OSError(f"未能完整还原，已保留暂存区 {self.staging} 和备份 {self.backups}。{' / '.join(failures)}")
