"""带内靠近偏好（bo.targetPull）的离线检验：拿已有运行的归档做单步重放。

做法：按真实顺序把一次运行的历史点逐个放进状态；每到一个搜索步，用同一份记录分别按“不开偏好”“权重 0.5”“权重 1.0”
各选一次候选（只选不跑），比较三者的 GP 预测频率、预测功率和可行概率，然后继续放进真实的历史点。
所以它回答的是“同一段历史下，这一步的选择会不会变、往哪变、拿多少预测功率换多少频率接近”，不是整条轨迹的反事实。
在线网络（ANN 混合）没有重建，重放里只有纯 GP。

用法: .venv/Scripts/python.exe tools/target_pull_replay.py [task_id ...]
"""
import copy
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402

DEFAULT = ["sim_0b7822db30fa", "sim_51929fc1a9c2", "sim_9130437b5ad1"]
LABELS = {"sim_0b7822db30fa": "R2 混合", "sim_51929fc1a9c2": "R1 普通", "sim_9130437b5ad1": "旧宽框运行"}
WEIGHTS = (None, 0.5, 1.0)


def load(task_id):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()[0])
    rows = db.execute("SELECT params_json, metrics_json, seconds FROM individuals WHERE task_id=? ORDER BY gen_index",
                      (task_id,)).fetchall() if has_seconds(db) else db.execute(
        "SELECT params_json, metrics_json, 0 FROM individuals WHERE task_id=? ORDER BY gen_index", (task_id,)).fetchall()
    db.close()
    return json.loads(json.dumps(cfg)), [(json.loads(p), json.loads(m), s) for p, m, s in rows]


def has_seconds(db):
    return any(r[1] == "seconds" for r in db.execute("PRAGMA table_info(individuals)"))


def replay(task_id):
    cfg, rows = load(task_id)
    center = None
    policies = []
    for weight in WEIGHTS:
        c = copy.deepcopy(cfg)
        c["algo"]["bo"] = {**(c["algo"].get("bo") or {})}
        if weight:
            c["algo"]["bo"]["targetPull"] = {"weight": weight}
        policies.append(ColdBO(c))
    base = policies[0]
    center = base.target_centers.get(base.frequency)
    n_init, n_search = len(base.initial), base.search_calls
    state = base.new_state()
    steps = []
    for k, (params, metrics, seconds) in enumerate(rows):
        if any(n not in params for n in base.names):
            break
        x = np.clip(base._snap((np.array([params[n] for n in base.names]) - base.low) / base.width), 0.0, 1.0)
        phase = "initial" if k < n_init else ("search" if k < n_init + n_search else "confirmation")
        if phase == "search":
            snapshot = copy.deepcopy(state)
            choices = []
            for policy in policies:
                proposal = policy._search(copy.deepcopy(snapshot))
                choice = proposal["selection_audit"]["selected_choice"]
                choices.append({"d_freq": abs(choice["predicted_frequency"] - center),
                                "objective": choice["predicted_objective"],
                                "feasibility": proposal["feasibility"],
                                "x": proposal["x"]})
            steps.append(choices)
        base.observe(state, base._point(x, phase, "归档"), metrics, seconds)
    return base, steps


def main():
    ids = sys.argv[1:] or DEFAULT
    out = []
    for task_id in ids:
        base_policy, steps = replay(task_id)
        center = base_policy.target_centers[base_policy.frequency]
        n_init, n_search = len(base_policy.initial), base_policy.search_calls
        out.append(f"### {task_id} {LABELS.get(task_id, '')}：初始 {n_init}、搜索 {n_search}，重放 {len(steps)} 个搜索步，目标中心 {center:g} GHz")
        if not steps:
            out.append("")
            continue
        base = np.array([[c["d_freq"], c["objective"], c["feasibility"]] for c in (s[0] for s in steps)])
        half = next(b.high - b.low for b in base_policy.limits if b.metric == base_policy.frequency) / 2
        out.append("| 设置 | 预测频率离中心均值 | 内半带候选占比 | 预测功率均值 (GW) | 预测功率下降的步数（这些步的功率比中位） | 预测可行概率均值 | 与不开偏好选同一个点 | 比不开偏好更靠近中心 / 更远 |")
        out.append("|---|---|---|---|---|---|---|---|")
        for weight, label in zip(WEIGHTS, ("不开", "权重 0.5", "权重 1.0")):
            arr = np.array([[c["d_freq"], c["objective"], c["feasibility"]] for c in (s[WEIGHTS.index(weight)] for s in steps)])
            same = np.array([np.array_equal(a[0]["x"], a[WEIGHTS.index(weight)]["x"]) for a in steps])
            closer = np.array([a[WEIGHTS.index(weight)]["d_freq"] < a[0]["d_freq"] - 1e-9 for a in steps])
            farther = np.array([a[WEIGHTS.index(weight)]["d_freq"] > a[0]["d_freq"] + 1e-9 for a in steps])
            drop = arr[:, 1] < base[:, 1] - 1e-12
            ratio = np.median(arr[drop, 1] / base[drop, 1]) if drop.any() else float("nan")
            out.append(f"| {label} | {arr[:, 0].mean():.4f} GHz | {int((arr[:, 0] <= half / 2).sum())}/{len(steps)} | "
                       f"{arr[:, 1].mean():.3f} | {int(drop.sum())}（{ratio:.2f}） | "
                       f"{arr[:, 2].mean():.3f} | {int(same.sum())}/{len(steps)} | "
                       f"{int(closer.sum())} / {int(farther.sum())} |")
        out.append("")
    text = "\n".join(out)
    print(text)
    (ROOT / "backups" / "probes" / "target_pull_replay.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
