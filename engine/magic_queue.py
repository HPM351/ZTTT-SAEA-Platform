"""Local, opt-in MAGIC jobs. One isolated process and journal per attempt."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import psutil

from database import SessionLocal, MagicRun
from . import magic_bridge, magic_evidence, magic_results, magic_store as store
from .magic_source import require, fingerprint

log = logging.getLogger(__name__)
MAX_PARALLEL = 5
INDEXERS = threading.Semaphore(1)
MAGIC_BIN = re.compile(r"magic3d(?:[_-](?:dbl|double|sng|single))?\.exe", re.I)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _save(db, row, status, message, **changed):
    row.status = status
    row.detail = {**row.detail, "message": message, **changed}
    if status in store.ENDED:
        row.detail["ended_at"] = now()
    db.commit()


def _journal(here, row, process, exe):
    proof = dict(run=row.id, attempt=row.attempt, pid=process.pid, created=psutil.Process(process.pid).create_time(),
                 exe=str(exe.resolve()), directory=str(here.resolve()))
    with (here/"process.json").open("x", encoding="utf8") as f:
        json.dump(proof, f)
        f.flush()
        os.fsync(f.fileno())
    return proof


def _owner(here, row):
    """A recycled PID, different binary or working directory grants no rights."""
    proof = json.loads(store.local(here/"process.json").read_text("utf8"))
    require(proof["run"] == row.id and proof["attempt"] == row.attempt and
            Path(proof["directory"]) == here and MAGIC_BIN.fullmatch(Path(proof["exe"]).name),
            "进程所有权记录不完整")
    if row.detail.get("process"):
        require(proof == row.detail["process"], "进程记录与数据库不一致")
    try:
        proc = psutil.Process(proof["pid"])
        require(abs(proc.create_time()-proof["created"]) < .001 and Path(proc.exe()) == Path(proof["exe"]) and
                Path(proc.cwd()) == here and [Path(s).name for s in proc.cmdline()[1:]] == ["verify.m3d"],
                "进程身份不符，未接管或停止其他进程")
        return proc
    except psutil.NoSuchProcess:
        return None


def _progress(here, requested):
    """Use a persisted physical timestamp, never wall-clock extrapolation."""
    stamp = None
    size = 0
    for suffix in (".fld", ".par", ".toc"):
        path = here/("verify"+suffix)
        try:
            if not path.is_file() or path.is_symlink():
                continue
            size += path.stat().st_size
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 1024*1024))
                tail = f.read(1024*1024)
            for token in re.findall(rb"\b(?:SOLIDFILL|PHASESPACE)\s+([\d.+\-ED]+)\s", tail):
                ns = float(token.replace(b"D", b"E")) * 1e9
                if 0 <= ns <= requested*1.001:
                    stamp = max(stamp or 0, ns)
        except (OSError, ValueError):
            continue
    return dict(time_ns=stamp, requested_ns=requested, bytes=size,
                percent=min(99.9, 100*stamp/requested) if stamp is not None and requested > 0 else None)


def _constraints(active_pids):
    if psutil.virtual_memory().available < 1024**3:
        return "可用内存不足 1 GiB，等待释放资源"
    if shutil.disk_usage(store.root()).free < 2*1024**3:
        return "归档磁盘可用空间不足 2 GiB，暂缓启动"
    for proc in psutil.process_iter(["pid", "name"]):
        if MAGIC_BIN.fullmatch(proc.info.get("name") or "") and proc.info.get("pid") not in active_pids:
            return "检测到其他 MAGIC 进程，待其退出后启动，不会终止外部进程"
    return ""


def _launch(row, here, exe):
    require(not any((here/name).exists() for name in ("verify.log", "process.json", "verify.grd", "console.txt")),
            "当前尝试已有运行痕迹，禁止覆盖，请手动重试")
    temp = here/"tmp"
    temp.mkdir(exist_ok=False)
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp)}
    with (here/"console.txt").open("xb") as output:
        proc = subprocess.Popen([str(exe), "verify.m3d"], cwd=str(here), env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        proof = _journal(here, row, proc, exe)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        raise
    return proc, proof


class EvidenceMismatch(ValueError):
    """Possible cross-write. Preserve files, withhold plots and stop new launches."""


def _verify_design(deck):
    tag = re.search(rb'(?m)^HEADER DEVICE "[^"]* (HPM-[A-F0-9]{24})";', deck.read_bytes())
    require(tag, "输入缺少设计标识，请重新生成")
    for ext in (".log", ".grd"):
        path = deck.with_suffix(ext)
        if not path.is_file():
            continue
        with store.local(path).open("rb") as fp:
            content = fp.read(262144 if ext == ".log" else 2048)
        # An input error before HEADER is not evidence of another running point.
        found = set(re.findall(rb"HPM-[A-F0-9]{24}", content.upper()))
        if found and found != {tag[1]}:
            raise EvidenceMismatch(f"{ext} 中的设计标识与本次输入冲突")
        if not found and ext == ".grd":
            raise EvidenceMismatch("GRD 未回写本次输入的设计标识")
    return tag[1].decode()


def _finish(db, row, here, code):
    if row.cancel:
        _save(db, row, "cancelled", "已停止本次复核，原输入及输出仍保留", exit_code=code)
        return
    if code not in (None, 0):
        _save(db, row, "failed", f"MAGIC 退出码为 {code}，请下载日志检查", exit_code=code)
        return
    _save(db, row, "indexing", "正在核对日志并为原始观测建立索引", exit_code=code)
    with INDEXERS:
        deck = store.deck_path(row)
        if fingerprint(deck) != row.detail["hashes"]["verify.m3d"]:
            raise EvidenceMismatch("运行期间 M3D 输入已改变")
        design_tag = _verify_design(deck)
        try:
            cat = magic_results.build_catalog(deck, row.detail["requested_ns"], submitted=True)
        except ValueError as exc:
            if any(hint in str(exc) for hint in ("不符", "不一致", "超出日志", "超过本次日志")):
                raise EvidenceMismatch(str(exc)) from exc
            raise
        cat["design_tag"] = design_tag
        complete = cat["log"]["complete"] and not cat.get("frame_conflicts")
        # Ensure an initialization-only result cannot masquerade as a complete review.
        missing = magic_results.invalid_generated_traces(cat)
        if missing:
            cat["warnings"].append("关键原始曲线未通过对象、单位、唯一性或采样数核对 · " + "、".join(missing))
            complete = False
        db.refresh(row)
        if row.cancel:
            _save(db, row, "cancelled", "已取消索引，原始结果已保留")
            return
        mapping = json.loads(store._submitted(row, row.attempt)["mapping.json"])
        report = magic_evidence.report(row, deck, cat, status="completed" if complete else "incomplete",
                                       code=code, mapping=mapping)
        for filename, payload in magic_evidence.documents(report).items():
            with store.local(here/filename, file=False).open("wb") as out:
                out.write(payload)
        db.refresh(row)
        if row.cancel:
            _save(db, row, "cancelled", "已取消报告整理，原始结果已保留")
            return
        row.catalog = cat
        _save(db, row, "completed" if complete else "incomplete",
              "已保存观测，请按原始口径核对" if complete else "日志、关键曲线或附件核对未通过，请查看诊断",
              has_results=True, log=cat["log"], counts=cat["counts"],
              size=sum(p.stat().st_size for p in store._files(deck)))


def _run(run_id, stop):
    with SessionLocal() as db:
        row = db.get(MagicRun, run_id)
        if not row or row.status not in store.ACTIVE:
            return
        recovered = row.status != "queued"
        proc = attached = None
        try:
            here = store.verified_inputs(row)
            if row.status == "indexing":
                _finish(db, row, here, row.detail.get("exit_code"))
                return
            if recovered:
                if not (here/"process.json").exists():
                    _save(db, row, "interrupted", "启动时未写完进程凭据，未自动重复提交")
                    return
                attached = _owner(here, row)
                if attached is None:
                    if not (here/"verify.grd").is_file() and not row.cancel:
                        _save(db, row, "interrupted", "上次进程已退出，未找到完整结果，请检查后重试")
                        return
                    _finish(db, row, here, None)
                    return
                _save(db, row, "running", "已重新连接本次运行的本机进程",
                      process=json.loads((here/"process.json").read_text("utf8")))
            else:
                if row.cancel:
                    _save(db, row, "cancelled", "已在排队时取消")
                    return
                exe = store.local(magic_bridge.configured_solver())
                if db.query(MagicRun).filter_by(id=row.id, status="queued", cancel=False).update(
                        {"status": "starting"}, synchronize_session=False) != 1:
                    db.rollback()
                    return
                db.commit()
                db.refresh(row)
                if row.cancel:
                    _save(db, row, "cancelled", "启动前已取消")
                    return
                proc, proof = _launch(row, here, exe)
                _save(db, row, "running", "本机求解中", process=proof, started_at=now())
            last = 0.
            while True:
                if stop.is_set():
                    return  # process continues; next service validates journal before reattaching
                db.refresh(row)
                alive = proc.poll() is None if proc is not None else attached.is_running()
                if not alive:
                    break
                if row.cancel:
                    _save(db, row, "cancelling", "正在停止此点的进程")
                    if proc is not None:
                        proc.kill()
                        proc.wait(timeout=15)
                    else:
                        owner = _owner(here, row)
                        if owner is not None:
                            owner.kill()
                            owner.wait(timeout=15)
                    break
                if time.monotonic()-last >= 5:
                    progress = _progress(here, row.detail["requested_ns"])
                    if progress != row.detail.get("progress"):
                        _save(db, row, "running", "本机求解中", progress=progress)
                    last = time.monotonic()
                stop.wait(1.)
            db.refresh(row)
            _finish(db, row, here, proc.returncode if proc is not None else None)
        except Exception as exc:
            log.exception("MAGIC run %s failed", run_id)
            db.rollback()
            # A transient DB / progress error must not release a live process slot.
            # Leave the atomic "starting" claim or the current running status for
            # the next pass, which validates the journal and never launches again.
            if ((proc is not None and proc.poll() is None) or
                    (attached is not None and attached.is_running())):
                log.warning("MAGIC process is still live, will verify journal on reconnect: %s", run_id)
                stop.wait(1.)
                return
            row = db.get(MagicRun, run_id)
            if row and row.status in store.ACTIVE:
                if isinstance(exc, EvidenceMismatch):
                    _save(db, row, "quarantined", str(exc)[:300]+"。已隔离输出并暂停后续启动，请核对归档。")
                else:
                    _save(db, row, "interrupted" if recovered else "failed", str(exc)[:400] or "本次复核异常")


def _try_lock():
    path = store.local(store.root()/".dispatcher.lock", file=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fp = path.open("a+b")
    try:
        fp.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fp
    except OSError:
        fp.close()
        return None


class Dispatcher:
    """Only active when a request exists. Do not claim the user's CST task slot."""
    def __init__(self):
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.workers = {}
        self.thread = None
        self.lock = threading.Lock()

    def start(self):
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.stop_event.clear()
                self.thread = threading.Thread(target=self._loop, daemon=True, name="magic-queue")
                self.thread.start()
            self.wake.set()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=4)

    def _worker(self, rid):
        try:
            _run(rid, self.stop_event)
        finally:
            self.wake.set()

    def _dispatch(self):
        self.workers = {k: t for k, t in self.workers.items() if t.is_alive()}
        with SessionLocal() as db:
            rows = db.query(MagicRun).filter(MagicRun.status.in_(store.ACTIVE)).order_by(
                MagicRun.created_at, MagicRun.ordinal).all()
            active = [r for r in rows if r.status != "queued" or r.id in self.workers]
            counts = Counter(r.batch for r in active)
            pids = {(r.detail.get("process") or {}).get("pid") for r in active}
            # Reattach first, even when resource pressure precludes new work.
            for row in active:
                if row.id not in self.workers:
                    self._spawn(row.id)
            waiting = [r for r in rows if r.id not in self.workers and r.status == "queued"]
            reason = ""
            if waiting and len(active) < MAX_PARALLEL:
                held = db.query(MagicRun.id).filter_by(status="quarantined").first()
                reason = "其他记录有文件冲突，需先核对隔离项" if held else _constraints(pids)
            for row in waiting:
                if self.stop_event.is_set():
                    break
                if row.cancel:
                    db.refresh(row)
                    if row.status == "queued" and row.cancel:
                        _save(db, row, "cancelled", "已在排队时取消")
                elif len(self.workers) >= MAX_PARALLEL:
                    continue
                elif reason:
                    if row.detail.get("message") != reason:
                        _save(db, row, "queued", reason)
                elif counts[row.batch] < row.parallel:
                    self._spawn(row.id)
                    counts[row.batch] += 1
            return bool(rows or self.workers)

    def _spawn(self, rid):
        thread = threading.Thread(target=self._worker, args=(rid,), daemon=True, name="magic-"+rid[:7])
        self.workers[rid] = thread
        thread.start()

    def _loop(self):
        lock = None
        try:
            while not self.stop_event.is_set():
                active = False
                self.wake.clear()
                try:
                    if lock is None and store.busy():
                        active = True
                        lock = _try_lock()
                    if lock is not None:
                        active = self._dispatch()
                        if not active:
                            lock.close()
                            lock = None
                except Exception:
                    active = True
                    log.exception("MAGIC queue deferred")
                self.wake.wait(2 if active else 60)
        finally:
            for thread in self.workers.values():
                thread.join(timeout=1)
            if lock:
                lock.close()


dispatcher = Dispatcher()
