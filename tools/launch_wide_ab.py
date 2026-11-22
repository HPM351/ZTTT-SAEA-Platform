"""宽参数框 A/B 实验：同一配置同一敏感度数据，唯一变量 = LLM 候选注入开关。

用法（晚上挂机）:
    # 先跑 A 组（纯 BO，无 LLM）
    .venv/Scripts/python.exe tools/launch_wide_ab.py control
    # A 组完成后跑 B 组（LLM thinking）
    .venv/Scripts/python.exe tools/launch_wide_ab.py llm
"""
import json
import sqlite3
import sys
import uuid
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402

SOURCE_TASK = "sim_fa0e460ce7ab"  # 5.325 GHz 历史任务
ARCHIVE = ROOT / "backups" / "bo_runs"

# 宽参数框（参照用户 GA 历史设置 style，体积比 ~2400x）
WIDE_RANGES = {
    "anode_cavity_r":     (25.5, 32.5),    # 2→7mm（用户 GA 用 6mm）
    "anode_cavity_angle": (12.0, 22.0),    # 4→10°（用户 GA 用 6°）
    "cathode_r":          (8.0, 14.0),     # 2→6mm（用户风格）
    "slot_angle":         (6.0, 14.0),     # 2.6→8°（远大于原始）
    "slot_z2":            (27.0, 39.0),    # 4→12mm（远大于原始）
    "plug_angle":         (13.0, 22.0),    # 2→9°（用户 GA 用 6°）
    "Va":                 (390000, 610000), # 100k→220k（用户 GA 用 100k）
}


def renormalize_records(records, old_policy, new_policy):
    """将旧范围的归一化坐标转换到新范围（物理值不变，坐标系变了）。"""
    new_records = []
    for r in records:
        x_old = np.array(r["x"])
        # 旧归一化 → 物理值
        phys = old_policy.low + old_policy.width * x_old
        # 物理值 → 新归一化（并 clip 到新范围内）
        x_new = np.clip((phys - new_policy.low) / new_policy.width, 0, 1)
        new_r = dict(r)
        new_r["x"] = x_new.tolist()
        new_records.append(new_r)
    return new_records


def prepare(arm):
    """创建任务档案 + 注入换算后的敏感度断点。arm: 'control' 或 'llm'"""
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    old_cfg = json.loads(db.execute(
        "SELECT config_json FROM tasks WHERE id=?", (SOURCE_TASK,)).fetchone()[0])
    db.close()

    # 修改参数范围
    cfg = json.loads(json.dumps(old_cfg))  # deep copy
    for p in cfg["paramsList"]:
        if p["name"] in WIDE_RANGES:
            lo, hi = WIDE_RANGES[p["name"]]
            # 基准值 clip 到新范围
            p["min"], p["max"] = lo, hi
            p["val"] = np.clip(p["val"], lo, hi)

    # 设置 LLM（B 组开，A 组关）
    llm_on = arm == "llm"
    cfg["algo"]["bo"]["llmAssist"] = {
        "enabled": llm_on, "thinking": "enabled" if llm_on else "disabled",
        "precheck": False,           # 关（不需要重复体检）
        "spaceAudit": False,         # 关（不停断点）
        "candidates": llm_on,        # B 组开候选注入
        "policyInterval": None,      # LLM-3 不开（控制唯一变量）
        "report": False,             # 结束报告关（不需要）
    }
    cfg["taskName"] = f"宽框{'LLM' if llm_on else '纯BO'} 5.325 A/B"
    cfg["algo"]["bo"]["pauseAfterSensitivity"] = False  # 跑全程

    # 构建新旧 policy 做坐标换算
    old_policy = ColdBO(old_cfg)
    new_policy = ColdBO(cfg)

    # 取历史敏感度记录并换算坐标
    records = json.load(open(ARCHIVE / SOURCE_TASK / "summary.json", encoding="utf-8"))["records"][:19]
    new_records = renormalize_records(records, old_policy, new_policy)

    # 验证换算正确性（抽第一个点对比物理值）
    old_phys = old_policy.physical(np.array(records[0]["x"]))
    new_phys = new_policy.physical(np.array(new_records[0]["x"]))
    for name in new_policy.names:
        assert abs(old_phys[name] - new_phys[name]) < 1e-6, \
            f"坐标换算错误: {name} {old_phys[name]} != {new_phys[name]}"

    # 创建任务 + 注入 checkpoint
    task_id = f"sim_{uuid.uuid4().hex[:12]}"
    bo_state = {
        "records": new_records, "pending": None, "radius": 0.35,
        "successes": 0, "failures": 0, "restart": False,
        "training_seen": 19, "network": None, "predictor_errors": [],
    }
    algo_type = cfg["algo"]["type"]
    db = sqlite3.connect(str(ROOT / "saea_data.db"))
    db.execute("BEGIN")
    db.execute("INSERT INTO tasks (id, name, cst_path, config_json, status) VALUES (?,?,?,?,?)",
               (task_id, cfg["taskName"], cfg["cstPath"],
                json.dumps(cfg, ensure_ascii=False), "stopped"))
    db.execute("INSERT INTO checkpoints (task_id, algo_type, gen, state_json) VALUES (?,?,?,?)",
               (task_id, algo_type, 19,
                json.dumps({"algo_type": algo_type, "gen": 19, "Chrom": [], "FitnV": [],
                            "cache": [], "bo_state": bo_state}, ensure_ascii=False)))
    db.commit()
    db.close()

    print(f"[{arm}] 任务 {task_id} 已创建")
    print(f"  参数范围: {', '.join(f'{n}={WIDE_RANGES[n]}' for n in new_policy.names)}")
    print(f"  敏感度: 19 点已注入（坐标已换算到新范围）")
    print(f"  LLM 候选注入: {'开' if llm_on else '关'}")
    print(f"  预算: {new_policy.max_calls} 点")
    return task_id


if __name__ == "__main__":
    arm = sys.argv[1] if len(sys.argv) > 1 else "control"
    assert arm in ("control", "llm"), "参数必须是 control 或 llm"
    tid = prepare(arm)
    print(f"\n启动命令:")
    print(f"curl -X POST http://127.0.0.1:8000/api/resume_optimization/{tid}")
