"""宽框 A/B 预算扩展续跑：46→70 点（nGen 已改 48），热续跑两臂。

复用 night_run_wide_ab 的接力逻辑，但不跳过 completed 状态（本场景就是要续跑已完结任务）。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from night_run_wide_ab import ARMS, ensure_backend, log, n_individuals, resume, wait_terminal

if __name__ == "__main__":
    log(f"预算扩展续跑开始: {[a[1] for a in ARMS]} (总额 46->70)")
    if not ensure_backend():
        sys.exit(1)

    for label, tid in ARMS:
        log(f"[{label}] {tid} 触发续跑 resume...")
        try:
            code = resume(tid)
            log(f"[{label}] resume HTTP {code}")
        except Exception as exc:
            log(f"[{label}] resume 失败: {exc}")
            continue
        final = wait_terminal(tid, label, max_hours=5)
        log(f"[{label}] {tid} 终态={final}，累计 {19 + n_individuals(tid)}/70")

    log("扩展续跑全部结束")
