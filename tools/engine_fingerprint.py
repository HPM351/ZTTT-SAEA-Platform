"""引擎指纹（只读）：在真实轨迹的每个搜索步上，用该步之前的记录重建状态，让引擎选一次点，把所有选点做成一个哈希。
改引擎前后各跑一次，开关全关时哈希必须相同——证明新加的开关没有动到原有行为。

用法: .venv/Scripts/python.exe tools/engine_fingerprint.py [标签]
"""
import copy
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from engine.bo_cold import ColdBO  # noqa: E402
import launch_relay  # noqa: E402  它会把标准输出包成 UTF-8

F = "频率 (GHz)"
SOURCES = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "BP": "sim_5543529085ec", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
RUNS = {"A": ("A", "sim_5ed73d56b731"), "B": ("B", "sim_063c3f9c85cd"), "BP": ("BP", "sim_5543529085ec"), "C": ("C", "sim_fb8036800c63"),
        "R1": ("R1", "sim_51929fc1a9c2"), "接力A": ("A", "sim_d23e7cda6e6b"), "接力B": ("B", "sim_47e4ecdb597c"),
        "接力BP": ("BP", "sim_f87bfed9deab"), "接力C": ("C", "sim_3f073d143184")}


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else "unnamed"
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    plain = {k: ColdBO(json.loads(db.execute("select config_json from tasks where id=?", (t,)).fetchone()[0])) for k, t in SOURCES.items()}
    db.close()
    picks, skipped = [], 0
    for name, (arm, tid) in RUNS.items():
        policy = plain[arm]
        recs = [r for r in json.load(open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"] if r.get("metrics")]
        for i in range(max(len(policy.initial), 6), len(recs)):
            r = recs[i]
            if r["phase"] != "search" or r.get("quota") or r.get("challenger"):
                continue
            state, _, _ = launch_relay.replay(policy, recs, i)
            state["warm_done"] = True
            try:
                point = policy.propose(copy.deepcopy(state))
            except Exception as exc:  # noqa: BLE001
                skipped += 1
                picks.append([name, i + 1, "error", type(exc).__name__])
                continue
            picks.append([name, i + 1, point["label"], [round(v, 10) for v in point["x"]], round(float(state["radius"]), 10)])
    digest = hashlib.sha256(json.dumps(picks, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    out = ROOT / "tools" / f"engine_fingerprint_{tag}.json"
    out.write_text(json.dumps({"tag": tag, "steps": len(picks), "errors": skipped, "sha256": digest}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{tag}] 搜索步 {len(picks)} 个（出错 {skipped}），指纹 {digest}")


if __name__ == "__main__":
    main()
