"""临时冒烟（只读）：四个新开关在真实轨迹的状态上各走一步 propose，看会不会抛异常、输出像不像样。用完即删。
用法: .venv/Scripts/python.exe tools/_flags_smoke.py [任务id]
"""
import copy
import json
import sqlite3
import sys
import time
import traceback
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from engine.bo_cold import ColdBO  # noqa: E402
import launch_relay  # noqa: E402

TID = sys.argv[1] if len(sys.argv) > 1 else "sim_5ed73d56b731"
FLAGS = {
    "band": {"band": {"pullIn": True, "rescue": True, "cavities": 12}},
    "anchor": {"anchor": {"radius": 0.2}},
    "lock": {"lock": {"margin": 0.02}},
    "tilt": {"tilt": {"wrongShare": 0.3}},
    "all": {"band": {"pullIn": True, "rescue": True, "cavities": 12}, "anchor": {"radius": 0.2},
            "lock": {"margin": 0.02}, "tilt": {"wrongShare": 0.3}},
}


def main():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("select config_json from tasks where id=?", (TID,)).fetchone()[0])
    db.close()
    recs = [r for r in json.load(open(ROOT / "backups" / "bo_runs" / TID / "summary.json", encoding="utf-8"))["records"]
            if r.get("metrics")]
    plain = ColdBO(cfg)
    print("变量", plain.names, "固定", plain.fixed, "带", [(b.metric, b.low, b.high) for b in plain.limits])
    for name, bo in FLAGS.items():
        policy = ColdBO({**cfg, "algo": {**cfg["algo"], "bo": {**cfg["algo"]["bo"], **bo}}})
        for i in (18, 24, 30, 38, 44):
            if i >= len(recs):
                continue
            state, _, _ = launch_relay.replay(plain, recs, i)
            state["warm_done"] = True
            before = (len(state["records"]), round(state["radius"], 4), state["successes"], state["failures"])
            t = time.time()
            try:
                p = policy.propose(copy.deepcopy(state))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                continue
            audit = p.get("selection_audit") or {}
            chosen = audit.get("selected_choice") or {}
            print(f"[{name}] 第 {i + 1} 个点前（{before[0]} 个记录，半径 {before[1]}）→ {p['label']} | {p.get('strategy')} | "
                  f"{p.get('band')} | 预测频率 {chosen.get('predicted_frequency')} 可行概率 {p.get('feasibility')} | "
                  f"覆盖 {audit.get('coverage_count')} 其他 {audit.get('sensitivity_count')} | {time.time() - t:.1f}s", flush=True)


if __name__ == "__main__":
    main()
