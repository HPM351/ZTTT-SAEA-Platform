"""宽框 A/B 夜跑接力：启动后端 -> A 组(纯BO) -> 完成后自动 B 组(LLM)。

用法（挂机，串行，全程无人值守）:
    .venv/Scripts/python.exe tools/night_run_wide_ab.py

日志: tools/night_run.log（后端输出在 tools/night_backend.log）
"""
import subprocess
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = [
    ("control", "sim_9130437b5ad1"),
    ("llm", "sim_46c6be61427d"),
]
LOG = ROOT / "tools" / "night_run.log"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/docs", timeout=3)
        return True
    except Exception:
        return False


def task_status(tid):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    row = db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    db.close()
    return row[0] if row else "missing"


def n_individuals(tid):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    n = db.execute("SELECT COUNT(*) FROM individuals WHERE task_id=?", (tid,)).fetchone()[0]
    db.close()
    return n


def resume(tid):
    req = urllib.request.Request(
        f"http://127.0.0.1:8000/api/resume_optimization/{tid}", method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.status


def wait_terminal(tid, label, max_hours=8):
    """等待任务终态。先等 running 出现（防 stopped 初始态误判），再等完成。"""
    start = time.time()
    while time.time() - start < 600:  # 10 分钟内应进入 running
        if task_status(tid) == "running":
            break
        time.sleep(15)
    else:
        return "never_started"
    while time.time() - start < max_hours * 3600:
        s = task_status(tid)
        if s in ("completed", "error", "stopped"):
            return s
        time.sleep(60)
    return "timeout"


def ensure_backend():
    if backend_up():
        log("后端已在运行")
        return True
    log("启动后端...")
    out = open(ROOT / "tools" / "night_backend.log", "w", encoding="utf-8")
    subprocess.Popen([str(ROOT / ".venv" / "Scripts" / "python.exe"), "main.py"],
                     cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT)
    for _ in range(60):
        if backend_up():
            log("后端已就绪")
            return True
        time.sleep(2)
    log("后端启动失败")
    return False


if __name__ == "__main__":
    log(f"夜跑开始: {[a[1] for a in ARMS]}")
    if not ensure_backend():
        sys.exit(1)

    for label, tid in ARMS:
        st = task_status(tid)
        if st in ("completed",):
            log(f"[{label}] {tid} 已完成，跳过")
            continue
        log(f"[{label}] {tid} 状态={st}，触发 resume...")
        try:
            code = resume(tid)
            log(f"[{label}] resume HTTP {code}")
        except Exception as exc:
            log(f"[{label}] resume 失败: {exc}")
            continue
        final = wait_terminal(tid, label)
        log(f"[{label}] {tid} 终态={final}，本轮新增 {n_individuals(tid)} 点")

    log("全部结束")
