"""临时看护（只读）：接力起来后等前几个新点落地，打印每个点的来源、结果和参数，用来核对机制是不是按离线预演的那样触发。
用法: .venv/Scripts/python.exe tools/_relay_watch.py <任务id> <装回的点数> <等几个新点>
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tid, after, want = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])


def state():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    row = db.execute("SELECT state_json FROM checkpoints WHERE task_id=?", (tid,)).fetchone()
    status = db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    rows = db.execute("SELECT gen_index, params_json, metrics_json FROM individuals WHERE task_id=? AND gen_index>? ORDER BY gen_index",
                      (tid, after)).fetchall()
    db.close()
    if row:
        records = json.loads(row[0])["bo_state"]["records"]
    else:
        f = ROOT / "backups" / "bo_runs" / tid / "summary.json"
        records = json.loads(f.read_text(encoding="utf-8"))["records"] if f.exists() else []
    return records, (status[0] if status else "missing"), rows


deadline = time.time() + 5400
while time.time() < deadline:
    records, status, _ = state()
    if len(records) >= after + want or status in ("error", "stopped", "completed"):
        break
    time.sleep(20)
records, status, rows = state()
print(f"任务 {tid} 状态 {status}，记录 {len(records)} 条（装回 {after}）")
NAMES = ("anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va")
load = lambda v: json.loads(v) if isinstance(v, str) else (v or {})
for r, (gen, params, metrics) in zip(records[after:], rows):
    c = r.get("constraints") or {}
    params, metrics = load(params), load(metrics)
    bo = metrics.get("_bo", {})
    values = " / ".join(f"{(params or {}).get(n):g}" if isinstance((params or {}).get(n), (int, float)) else str((params or {}).get(n))
                        for n in NAMES)
    print(f"#{r['index']} {str(r.get('phase'))[:6]} {r.get('label')} | {bo.get('band')} | {r.get('status')} 可行={r.get('feasible')} | "
          f"峰 {c.get('频率 (GHz)')} 功率 {c.get('功率 (GW)')} 效率波动 {c.get('效率 (%)_fluc_rel')} "
          f"功率波动 {c.get('功率 (GW)_fluc_rel')} 杂模比 {c.get('频率 (GHz)_side_ratio')} | 耗时 {round(r.get('seconds') or 0)} s\n"
          f"     参数 {values} | 遥测 进带={bo.get('band') and '有'}")
    audit = bo.get("selection_audit") or {}
    if audit:
        chosen = audit.get("selected_choice") or {}
        print(f"     选点时：策略 {bo.get('strategy')} 预测频率 {chosen.get('predicted_frequency')} 可行概率 {bo.get('feasibility')} "
              f"候选池 覆盖 {audit.get('coverage_count')} 其他 {audit.get('sensitivity_count')}")
