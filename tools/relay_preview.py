"""接力跑之前的离线预演：在原轨迹上每一步问“开关打开的引擎现在会选哪个点”，和原记录的下一个点比。

只回答一个问题：接力窗口里，开关从第几步开始让引擎的选择不同于原轨迹。如果窗口里每一步都和原轨迹相同，
接力就只是把原来的点重跑一遍（同参数重复），验证不了机制，这样的测试应当撤掉。
前 i 个记录照旧用开关全关的引擎重放（tools/launch_relay.py 的 replay），只在提问那一步换成开关打开的策略。

用法: .venv/Scripts/python.exe tools/relay_preview.py B|C|BP|A|R1
"""
import copy
import io
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402
from launch_relay import MARKS, TESTS, continuation_config, mark, replay, source_of  # noqa: E402


def center_index(policy, records):
    center = policy._center(records)
    hit = [r["index"] for r in records if np.allclose(r["x"], center)]
    return hit[0] if hit else None


def preview(key):
    cfg, summary = source_of(key)
    records, t = summary["records"], TESTS[key]
    off, on = ColdBO(cfg), ColdBO(continuation_config(cfg, key, len(ColdBO(cfg).initial)))
    print(f"===== 接力 {key}：窗口 = 搜索步 {t['after'] - len(off.initial) + 1} 起 {t['cap']} 步", flush=True)
    for i in range(t["after"] - 1, t["after"] + t["cap"] - 1):
        state, _, mismatches = replay(off, records, i + 1)
        nxt = records[i + 1]
        c_off, c_on = center_index(off, state["records"]), center_index(on, state["records"])
        trial = copy.deepcopy(state)
        try:
            proposal = on.propose(trial)
        except Exception as exc:  # noqa: BLE001
            proposal = {"label": f"出错 {type(exc).__name__}: {exc}", "challenger": None}
        same = proposal is not None and np.allclose(proposal["x"], nxt["x"])
        session = trial.get("challenger")
        print(f"  步 {nxt['index'] - len(off.initial):2d}（第 {nxt['index']:2d} 点）原记录 {MARKS[mark(off, records, nxt)]} "
              f"{nxt.get('objective') or 0:.3f} GW {(nxt.get('constraints') or {}).get('频率 (GHz)')} 半径 {nxt.get('radius')} | "
              f"中心 关 #{c_off} 开 #{c_on} | 半径 {state['radius']:.4f} | 开关打开后"
              f"{'选同一个点' if same else '选不同的点'}{'，开挑战者会话（锚点 #%s）' % session['index'] if session else ''}"
              f"{'，' + str(proposal.get('label')) if not same else ''}", flush=True)


if __name__ == "__main__":
    for key in sys.argv[1:] or ["B"]:
        preview(key.upper())
