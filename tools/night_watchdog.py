"""夜跑看门狗：每 30 分钟体检一次优化进程，能自愈的自愈，不能的告警。

检测项与动作:
1. 后端存活    — 挂了则重启（startup 自动复位 stale running），并 resume 之前在跑的任务
2. 任务推进    — running 但连续两轮(60min)无新点 → 告警（CST 卡死类，人工判断，不自动杀）
3. 僵尸 CST    — 无任务运行但存在用户态 CST 进程（持项目锁）→ 杀掉（GA 实验的真实故障复现）
4. 臂接力卡住  — 后端正常、某臂 stopped 超 30min 且接力未结束 → 代发 resume（与接力脚本双发会被 409 挡住，安全）
5. LLM 健康    — llm 臂调用计数与末次 tag（信息级；LLM 失败按设计降级，不算故障）

用法:
    .venv/Scripts/python.exe tools/night_watchdog.py          # 30 分钟循环
    .venv/Scripts/python.exe tools/night_watchdog.py --once   # 单次体检（调试）
日志: tools/watchdog.log，严重异常另弹 msg 窗口（best effort）
"""
import subprocess
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = [("control", "sim_9130437b5ad1"), ("llm", "sim_46c6be61427d")]
INTERVAL = 1800
LOG = ROOT / "tools" / "watchdog.log"
RELAY_LOG = ROOT / "tools" / "night_run.log"
BACKEND_LOG = ROOT / "tools" / "night_backend.log"


def log(msg, alert=False):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if alert:
        try:
            subprocess.Popen(["msg", "*", f"HPM 夜跑看门狗: {msg}"], cwd=str(ROOT))
        except FileNotFoundError:
            pass


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/get_running_task", timeout=5)
        return True
    except Exception:
        return False


def running_task():
    """后端视角的当前运行任务 id（后端不可用时返回 None）。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/get_running_task",
                                    timeout=10) as r:
            import json
            d = json.loads(r.read())
            return d.get("task_id")
    except Exception:
        return None


def db_status(tid):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    row = db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    n = db.execute("SELECT COUNT(*) FROM individuals WHERE task_id=?", (tid,)).fetchone()[0]
    db.close()
    return (row[0] if row else "missing"), n


def start_backend():
    out = open(BACKEND_LOG, "a", encoding="utf-8")
    subprocess.Popen([str(ROOT / ".venv" / "Scripts" / "python.exe"), "main.py"],
                     cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT)
    for _ in range(60):
        if backend_up():
            return True
        time.sleep(2)
    return False


def post_resume(tid):
    req = urllib.request.Request(
        f"http://127.0.0.1:8000/api/resume_optimization/{tid}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as exc:
        return f"ERR {exc}"


def user_cst_pids():
    """用户态 CST 进程（会话号>0）。Services 会话的 CST 服务是正常的，不算。"""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 4 and "cst" in parts[0].lower():
            try:
                if int(parts[3]) > 0:
                    pids.append((parts[0], parts[1]))
            except ValueError:
                continue
    return pids


def kill_user_cst(reason):
    for name, pid in user_cst_pids():
        subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True, timeout=15)
        log(f"已杀用户态 CST: {name} PID={pid}（{reason}）")


def relay_finished():
    try:
        return "全部结束" in RELAY_LOG.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False


def llm_stats(tid):
    p = ROOT / "backups" / "bo_runs" / tid / "llm" / "llm_log.jsonl"
    if not p.exists():
        return "无日志"
    lines = p.read_text(encoding="utf-8").strip().splitlines()
    if not lines:
        return "0 次调用"
    import json
    last = json.loads(lines[-1])
    return f"{len(lines)} 次调用, 末次 {last.get('tag', '?')}"


def check(state):
    """一轮体检。state 跨轮保存（计数基线/上轮状态），返回更新后的 state。"""
    # ---- 1. 后端存活 ----
    if not backend_up():
        log("后端不可达，尝试重启...", alert=True)
        if start_backend():
            log("后端已重启")
            last_tid = state.get("last_running")
            if last_tid:
                code = post_resume(last_tid)
                log(f"自愈: resume {last_tid} -> HTTP {code}")
        else:
            log("后端重启失败，下轮再试", alert=True)
            return state

    backend_tid = running_task()
    if backend_tid:
        state["last_running"] = backend_tid

    # ---- 2/4. 各臂状态 ----
    no_progress = []
    for label, tid in ARMS:
        st, n = db_status(tid)
        prev = state.setdefault("progress", {}).get(tid)
        state["progress"][tid] = (st, n)
        if st == "running":
            if prev and prev[0] == "running" and prev[1] == n:
                no_progress.append(f"{label}({tid}) 停在 {19 + n}/46 已超 {INTERVAL // 60} 分钟")
        elif st == "stopped" and not backend_tid and not relay_finished() \
                and prev and prev == (st, n):
            # 后端空转、接力没结束、该臂 stopped 且一轮没变化 → 代发 resume
            # （另一臂在跑时 backend_tid 非空，不会误触发）
            code = post_resume(tid)
            log(f"接力卡住自愈: {label} resume -> HTTP {code}")

    if no_progress:
        log("推进停滞告警: " + "; ".join(no_progress), alert=True)

    # ---- 3. 僵尸 CST ----
    any_running = any(db_status(tid)[0] == "running" for _, tid in ARMS)
    if not any_running and not backend_tid:
        kill_user_cst("无任务运行时的残留进程，防项目锁")

    # ---- 5. 摘要 ----
    parts = []
    for label, tid in ARMS:
        st, n = db_status(tid)
        parts.append(f"{label}={st} {19 + n}/46")
    log(f"体检: {'; '.join(parts)} | 后端任务={backend_tid or '无'} | "
        f"LLM[{ARMS[1][1][:8]}]: {llm_stats(ARMS[1][1])}")
    return state


if __name__ == "__main__":
    once = "--once" in sys.argv
    log(f"看门狗启动 ({'单次' if once else f'{INTERVAL // 60} 分钟循环'})")
    state = {}
    while True:
        try:
            state = check(state)
        except Exception as exc:
            log(f"体检本身异常: {exc!r}", alert=True)
        if once:
            break
        time.sleep(INTERVAL)
