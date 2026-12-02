"""R1 结果摘要（只读）：逐点列出 sim_51929fc1a9c2 的 46 个点，以及首次可行点、各读数的最佳值。

用法: .venv/Scripts/python.exe tools/r1_report.py [task_id]
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.bo_cold import ColdBO  # noqa: E402

TASK = sys.argv[1] if len(sys.argv) > 1 else "sim_51929fc1a9c2"
FREQ, EFL, PFL, SIDE = "频率 (GHz)", "效率 (%)_fluc_rel", "功率 (GW)_fluc_rel", "频率 (GHz)_side_ratio"


def cell(value, pattern="%.3f"):
    return "" if value is None else pattern % value


def main():
    summary = json.load(open(ROOT / "backups" / "bo_runs" / TASK / "summary.json", encoding="utf-8"))
    records = summary["records"]
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (TASK,)).fetchone()[0])
    db.close()
    policy = ColdBO(cfg)
    names = policy.names
    print(f"任务 {TASK} | {cfg['taskName']} | 状态 {summary.get('status')} | {len(records)} 点，预算 {summary.get('budget')}")
    print("变量:", " ".join(names))
    best, first = None, None
    for r in records:
        c = r.get("constraints") or {}
        p = policy.physical(r["x"])
        if r["feasible"]:
            first = first or r["index"]
            best = r["objective"] if best is None else max(best, r["objective"])
        print("%2d %-12s %-8s %-10s P=%-6s f=%-6s efl=%-6s pfl=%-6s side=%-4s best=%-6s %4.0fs | %s" % (
            r["index"], r["phase"], str(r.get("label")), r["status"], cell(r["objective"]), cell(c.get(FREQ)),
            cell(c.get(EFL)), cell(c.get(PFL)), cell(c.get(SIDE), "%.2f"), cell(best), r.get("seconds") or 0,
            " ".join("%.3g" % p[n] for n in names)))
    print(f"首次可行点: {first} | 最终最佳: {cell(best)} GW | 可行点数: {sum(1 for r in records if r['feasible'])}")
    for t in (19, 25, 35, 46):
        value = max((r["objective"] for r in records[:t] if r["feasible"]), default=None)
        print(f"  到第 {t:2d} 次: 最佳 {cell(value)} GW，可行点 {sum(1 for r in records[:t] if r['feasible'])} 个")
    in_band = sum(1 for r in records if (r.get("constraints") or {}).get(FREQ) is not None
                  and 5.72 <= r["constraints"][FREQ] <= 5.88)
    working = sum(1 for r in records if r["objective"] is not None)
    print(f"  带内 {in_band} 个，有可用功率 {working} 个，其中初始阶段 {sum(1 for r in records[:19] if r['objective'] is not None)} 个")


if __name__ == "__main__":
    main()
