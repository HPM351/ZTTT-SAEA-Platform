"""状态回放（P1／离线 P2）：同一工程改目标后怎么重判，已完成任务追加前后怎么对上。

三块，各回答一问，全部只读输入、只写 --out：

  cband_recompute  本次 10 腔那一份去标识结果（reports/cband_20261223/points.csv，69 点）。
                   A/B 两轮的判据写在 CBAND_CRITERIA 里，逐点独立判定（不调 policy.assess、不读
                   别的文件），与记录里的「未过项」「按 A/B 判可行」逐点比对，并给分母与不可辨识项。

  reuse_audit      可读历史（只读库里的真任务＋合成夹具）写进临时库，改目标后重判（task_reuse.plan，
                   history 交接的实际入口）：可复用率、复验排序、误收／误排、去重。每条观测再用自己
                   写的 declared_limits／independent_verdict 独立判一遍，两边不一致的位置逐条列出。
                   覆盖同名不同工程、单位变化、边界变化、缺测、不兼容与重复设计。

  continuation     相同初值、种子、预算与确定性替身下实跑：一趟跑完 N+M 与「先跑 N、持久化并重启、
                   再追加 M」（continue 交接的实际入口：GET/POST /api/extend_optimization）。
                   逐点引擎（BO-COLD）与按代引擎（SAEA-GA）各一份，另加只能继承历史的路径、
                   重复追加、中断，以及历史复用开关与追加的相互作用。

命令行（在仓库根目录，只读输入，只写 --out）：

    python tools\\bo_replay\\state_report.py --out docs\\bo_replay\\out_state
    python tools\\bo_replay\\state_report.py --section cband          # 只跑 10 腔独立复算
    python tools\\bo_replay\\state_report.py --history-tasks 4        # 缩小真历史样本

产出（去标识：工程路径只留 P1、P2 这样的编号，见 deidentify）：
    cband.csv          10 腔逐点：记录列与独立复算并排
    reuse_points.csv   重判的逐条观测：来源、设计、排除原因、两边判定、排序与复验标记
    reuse_tasks.csv    重判的任务筛选：工程、兼容性、点数、复用与排除计数
    continuation.csv   追加对照的逐点行（一趟 vs 先 N 再追加），含首个不一致的位置
    continuation_state.csv  两条路径的搜索状态与计数对照
    switches.csv       历史复用开关 × 追加的相互作用
    summary.json       分母、缺失、排除原因、分组计数、基线、种子、可复现命令与缺口

不启动 CST、不调外部模型、不写活库、不发布。原库只用 mode=ro 和 query_only，SQLite 在只读事务内读取同一快照的已提交 WAL。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import Mock, patch
import warnings

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import database                                              # noqa: E402
from database import Checkpoint, Individual, Task             # noqa: E402
from engine import api_data_center, checkpoint_manager        # noqa: E402
from engine import job_files, llm_store, precheck, task_bo    # noqa: E402
from engine import task_saea                                  # noqa: E402
from engine.bo_cold import FREQUENCY_METHODS, number          # noqa: E402
from tools.bo_replay import trajectory as tr                  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "docs" / "bo_replay" / "out_state"
DEFAULT_DB = ROOT / "saea_data.db"
DEFAULT_CBAND = ROOT / "reports" / "cband_20261223" / "points.csv"

#: 本次 10 腔两轮的判据（任务 2 交接的 A/B 口径）。杂模比上限按那份结果的读数量级定为 10%：
#: 记录里点名「杂模比」的点最小读数是 10.13，没点名的最大读数是 9.86，所以判据取 10。
CBAND_CRITERIA = {
    "A": {"band_mhz": 20.0, "power_mw": 100.0, "fluct_pct": 10.0, "side_pct": 10.0, "rc": (10.0, 15.0)},
    "B": {"band_mhz": 100.0, "power_mw": 500.0, "fluct_pct": 10.0, "side_pct": 10.0, "rc": (8.0, 15.0)},
}
CBAND_ITEMS = (("频偏", "offset_mhz", "band"), ("功率", "power_mw", "min"),
               ("波动", "fluct_pct", "max"), ("杂模比", "side_pct", "max"), ("rcC", "rc", "range"))

CBAND_COLUMNS = ("round", "point", "phase", "status", "power_mw", "freq_ghz", "offset_mhz",
                 "fluct_pct", "side_pct", "rc", "recorded_items", "items_own_round",
                 "recorded_a", "verdict_a", "recorded_b", "verdict_b", "admitted", "admitted_rule")
REUSE_POINT_COLUMNS = ("case", "source", "source_index", "design", "cause", "own_cause", "reason",
                       "verdict_engine", "verdict_own", "objective", "priority", "reverify", "waveform")
REUSE_TASK_COLUMNS = ("case", "source", "project", "compatible", "reason", "points", "reused", "excluded")
CONTINUATION_COLUMNS = ("case", "engine", "path", "point", "index", "ind", "phase", "label", "origin",
                        "source", "source_index", "x", "feasible", "objective", "status", "same")
CONTINUATION_STATE_COLUMNS = ("case", "engine", "path", "field", "value", "other", "same")
SWITCH_COLUMNS = ("case", "reuse", "extend", "reuse_points", "reuse_records", "duplicates",
                  "candidates", "verify_used", "budget_total", "completed", "notes")

# ---------------------------------------------------------------------------------------------
# 去标识与写入
# ---------------------------------------------------------------------------------------------


def write(path: Path, rows: list, columns) -> Path:
    return tr.write_csv(Path(path), rows, columns)


def dump(path: Path, payload) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return path


def digest(path: Path) -> str:
    return tr.sha256(Path(path))


def counts(counter: Counter) -> dict:
    return {str(key): value for key, value in sorted(counter.items(), key=lambda item: str(item[0]))}


# ---------------------------------------------------------------------------------------------
# 1. 本次 10 腔：按两轮判据独立复算
# ---------------------------------------------------------------------------------------------


def cband_load(path: Path) -> list:
    """读那一份去标识结果：点号、阶段、状态、五份读数与三份记录列。缺读数的点照实留 None。"""
    import csv

    rows = []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for raw in csv.DictReader(handle):
            rows.append({
                "point": raw["点号"], "round": str(raw["点号"])[0], "phase": raw["阶段"],
                "status": raw["状态"], "power_mw": number(raw["功率MW"]), "freq_ghz": number(raw["主频GHz"]),
                "offset_mhz": number(raw["绝对频偏MHz"]), "fluct_pct": number(raw["波动%"]),
                "side_pct": number(raw["杂模比%"]), "rc": number(raw["rcC"]),
                "recorded_items": ([] if raw["未过项或状态"] in {"可行", "达标"}
                                   else [item for item in (raw["未过项或状态"] or "").split("、") if item]),
                "recorded_a": raw["按A判可行"] or None, "recorded_b": raw["按B判可行"] or None,
                "admitted": raw["可用于功率目标训练"] or None,
            })
    return rows


def cband_judge(point: dict, criteria: dict):
    """按一组判据独立判定一条观测：返回 (达标或 None, 未过项列表)。没跑完的点判不了，返回 None。"""
    if point["status"] in {"solve_error", "interrupted"}:
        return None, None
    failed = []
    for name, key, kind in CBAND_ITEMS:
        value = point.get(key)
        if kind == "band":
            known = value is not None and value <= criteria["band_mhz"]
        elif kind == "min":
            known = value is not None and value >= criteria["power_mw"]
        elif kind == "range":
            known = value is not None and criteria["rc"][0] <= value <= criteria["rc"][1]
        else:
            known = value is not None and value <= criteria[key]
        if not known:
            failed.append(name)
    return (not failed), failed


def cband_recompute(path: Path) -> dict:
    """逐点独立复算并与记录列比对。分母＝有读数的点；判不了、对不上、认不出的都记下来。"""
    points = cband_load(path)
    rows, agree, own_round, mismatches = [], Counter(), Counter(), []
    for point in points:
        verdict_a, items_a = cband_judge(point, CBAND_CRITERIA["A"])
        verdict_b, items_b = cband_judge(point, CBAND_CRITERIA["B"])
        own = items_a if point["round"] == "A" else items_b
        for name, recorded, mine in (("a", point["recorded_a"], verdict_a),
                                     ("b", point["recorded_b"], verdict_b)):
            if mine is None:                     # 求解没跑完的点：记录里那一格本来就是空的
                agree[name + "_blank"] += recorded is None
                continue
            key = (recorded, "1" if mine else "0")
            agree[name] += key[0] == key[1]
            if key[0] != key[1]:
                mismatches.append(f"{point['point']}/{name}")
        if own is None:
            own_round["unreadable"] += 1
        elif sorted(point["recorded_items"]) != sorted(own):
            own_round["differs"] += 1
            mismatches.append(point["point"] + "/items")
        else:
            own_round["same"] += 1
        rows.append({"round": point["round"], "point": point["point"], "phase": point["phase"],
                     "status": point["status"], "power_mw": point["power_mw"], "freq_ghz": point["freq_ghz"],
                     "offset_mhz": point["offset_mhz"], "fluct_pct": point["fluct_pct"],
                     "side_pct": point["side_pct"], "rc": point["rc"],
                     "recorded_items": "、".join(point["recorded_items"]),
                     "items_own_round": "、".join(own or []),
                     "recorded_a": point["recorded_a"], "verdict_a": "" if verdict_a is None else int(verdict_a),
                     "recorded_b": point["recorded_b"], "verdict_b": "" if verdict_b is None else int(verdict_b),
                     "admitted": point["admitted"],
                     "admitted_rule": int(point["status"] in {"feasible", "infeasible"}
                                          and point["fluct_pct"] is not None and point["fluct_pct"] <= 10)})
    readable = [point for point in points if point["status"] not in {"solve_error", "interrupted"}]
    named = [point["side_pct"] for point in readable
             if "杂模比" in point["recorded_items"] and point["side_pct"] is not None]
    unnamed = [point["side_pct"] for point in readable
               if "杂模比" not in point["recorded_items"] and point["side_pct"] is not None]
    return {
        "source": deidentify(path), "sha256": digest(path), "points": len(points), "readable": len(readable),
        "unreadable": len(points) - len(readable), "criteria": CBAND_CRITERIA,
        "agreement": {"按A判可行": agree["a"], "按B判可行": agree["b"], "未过项": own_round["same"]},
        "blank_both": {"按A判可行": agree["a_blank"], "按B判可行": agree["b_blank"],
                       "未过项": own_round["unreadable"]},
        "denominator": {"按A判可行": len(readable), "按B判可行": len(readable), "未过项": len(readable)},
        "mismatched_points": mismatches,
        "side_ratio_threshold_evidence": {
            "named_count": len(named), "named_min": min(named, default=None),
            "unnamed_count": len(unnamed), "unnamed_max": max(unnamed, default=None),
            "note": "判据取 10%：记录里点名杂模比的最小读数与未点名的最大读数之间"},
        "admitted_rule": "有读数且波动%≤10，请对照 admitted 与 admitted_rule 两列",
        "admitted_mismatches": [row["point"] for row in rows if row["admitted"] is not None
                                and row["admitted"] != str(row["admitted_rule"])],
        "rows": rows,
    }


# ---------------------------------------------------------------------------------------------
# 2. 合成夹具：确定性替身与配置
# ---------------------------------------------------------------------------------------------

POINT_VARIABLES = ({"id": "cathode_r", "name": "cathode_r", "min": 8.0, "max": 14.0, "val": 11.0, "opt": True},
                   {"id": "Va", "name": "Va", "min": 4.0e5, "max": 6.0e5, "val": 5.0e5, "opt": True},
                   {"id": "slot_angle", "name": "slot_angle", "min": 6.0, "max": 14.0, "val": 10.0, "opt": True})
FIXED_VARIABLE = {"id": "anode_h", "name": "anode_h", "min": 40.0, "max": 120.0, "val": 80.0, "opt": False}


def power_target(mode: str = "maximize", unit: str = "GW", multiplier: float = 1e-12,
                 source: str = "mW") -> dict:
    return {"id": "power", "name": "功率", "path": "Tables\\1D Results\\AVGpower", "quantity": "power",
            "sourceUnit": source, "outputUnit": unit, "multiplier": multiplier, "mode": mode,
            "extractMethod": "time_mean", "reference_scale": 100, "weight": 1, "target_val": 0,
            "tolerance": 0, "constraints": {"enable": True, "min": None, "max": None, "max_diff": None,
                                            "max_fluc": 10, "max_side_ratio": None, "fluc_type": "relative"}}


def efficiency_target() -> dict:
    return {"id": "efficiency", "name": "效率", "path": "Tables\\1D Results\\EFF",
            "quantity": "efficiency", "sourceUnit": "1", "outputUnit": "%", "multiplier": 100.0,
            "mode": "maximize", "extractMethod": "time_mean", "reference_scale": 100, "weight": 1,
            "target_val": 0, "tolerance": 0, "constraints": {"enable": False}}


def frequency_target(center: float = 5.8, tol: float = 0.05, side: float = 10) -> dict:
    return {"id": "frequency", "name": "频率", "path": "Tables\\1D Results\\FFT", "quantity": "frequency",
            "sourceUnit": "GHz", "outputUnit": "GHz", "multiplier": 1, "mode": "target",
            "extractMethod": "freq_peak", "sourceFrequencyUnit": "GHz", "reference_scale": center,
            "weight": 1, "target_val": center, "tolerance": tol,
            "constraints": {"enable": True, "min": None, "max": None, "max_diff": None,
                            "max_fluc": None, "max_side_ratio": side}}


def point_readings(parameters: dict) -> dict:
    """确定性替身的逐点读数：同一组参数永远同一份读数。不启动 CST、不调模型、不带随机。

    功率与频率随设计平滑变化，波动与杂模比随偏离程度变大；量纲按输出单位（GW、GHz）与相对比值。"""
    x = (parameters["cathode_r"] - 8.0) / 6.0
    v = (parameters["Va"] - 4.0e5) / 2.0e5
    s = (parameters["slot_angle"] - 6.0) / 8.0
    return {"功率": 1.4 * (1 - 0.35 * (x - 0.52) ** 2 - 0.25 * (v - 0.6) ** 2 - 0.2 * (s - 0.45) ** 2),
            "频率": 5.62 + 0.34 * x + 0.06 * v + 0.02 * s,
            "功率_fluc_rel": (4.0 + 30.0 * abs(x - 0.52) + 12.0 * abs(v - 0.6)) / 100.0,
            "频率_side_ratio": (8.0 + 40.0 * abs(s - 0.4)) / 100.0}


def batch_readings(parameters: dict) -> dict:
    """按代引擎的替身读数：score_and_validity 要 value 与波形，形状与既有用例一致。"""
    x = (parameters["cathode_r"] - 8.0) / 6.0
    v = (parameters["Va"] - 4.0e5) / 2.0e5
    s = (parameters["slot_angle"] - 6.0) / 8.0
    value = 120.0 * (1 - 0.4 * (x - 0.5) ** 2 - 0.3 * (v - 0.55) ** 2 - 0.2 * (s - 0.5) ** 2)
    return {"value": value, "value_curve": {"x": [0, 1], "y": [value, value * 0.9]}}


def point_config(cst_path, *, n_gen: int, objective: str = "功率", tol: float = 0.05,
                 side: float = 10, bounds=None, reuse=None, name: str = "状态回放夹具",
                 seed: int = 7, hybrid: int = 4, confirm: int = 2, fixed=None) -> dict:
    """逐点引擎（BO-COLD）的配置。band/lock/trust/physics 都关掉：本项只看状态与预算，不看进带。"""
    params = [dict(entry) for entry in POINT_VARIABLES] + [dict(FIXED_VARIABLE)]
    if bounds:
        for entry in params:
            if entry["name"] in bounds:
                entry["min"], entry["max"] = float(bounds[entry["name"]][0]), float(bounds[entry["name"]][1])
    if fixed:
        for entry in params:
            if entry["name"] in fixed:
                entry["val"] = float(fixed[entry["name"]])
    bo = {"objective": objective, "confirmationCount": confirm, "hybridRandom": hybrid,
          "jointPerturbation": False, "seed": seed, "frequencyMetric": "频率",
          "band": {"enabled": False}, "lock": {"enabled": False}, "trust": {"challengers": False},
          "physics": {"workingRatio": False},
          "roles": {"cathode_radius": "cathode_r", "voltage": "Va", "cavity_radius": "slot_angle"}}
    if reuse is not None:
        bo["reuse"] = reuse
    return {"cstPath": str(cst_path), "taskName": name, "env": {"stableTime": 20.0, "useStableTime": True},
            "paramsList": params,
            "targetsList": [power_target(), frequency_target(tol=tol, side=side)],
            "algo": {"type": "BO-COLD", "nPop": 1, "nGen": int(n_gen), "injectJson": None, "bo": bo}}


def batch_config(cst_path, *, n_gen: int, n_pop: int = 3, name: str = "状态回放夹具·按代") -> dict:
    """按代引擎（SAEA-GA）的配置。同一根管子的变量与固定参数，替身只给 value。"""
    params = [dict(entry) for entry in POINT_VARIABLES] + [dict(FIXED_VARIABLE)]
    return {"cstPath": str(cst_path), "taskName": name, "env": {"stableTime": 20.0, "useStableTime": True},
            "paramsList": params,
            "targetsList": [{"id": "value", "name": "value", "path": "Tables\\1D Results\\AVGpower",
                             "mode": "maximize", "extractMethod": "time_mean", "weight": 1,
                             "reference_scale": 100, "target_val": 0, "tolerance": 0}],
            "algo": {"type": "SAEA-GA", "nPop": int(n_pop), "nGen": int(n_gen), "injectJson": None,
                     "ga": {"recCode": "xovdp", "pc": 0.7, "mutCode": "mutuni", "pm": 0.25},
                     "pso": {"w": 0.8, "c1": 1.5, "c2": 1.5},
                     "bo": {"useAutoAcq": False, "acqFunc": "EI"}}}


def history_row(point: dict) -> dict:
    """夹具历史观测：一条个体记录（params_json / metrics_json / score）。"""
    return {"gen_index": point["gen_index"], "ind_index": point.get("ind_index", 1),
            "params_json": point["params"], "metrics_json": point["metrics"],
            "score": point.get("score"), "is_valid": bool(point.get("is_valid", False))}


def history_specs(config: dict, points: list, *, task_id: str, name: str, status: str = "completed",
                  created: str = "2026-11-01 00:00:00", project: str | None = None) -> dict:
    cfg = json.loads(json.dumps(config))
    if project is not None:
        cfg["cstPath"] = project
    return {"task": task_id, "name": name, "status": status, "created_at": created,
            "cst_path": cfg["cstPath"], "config": cfg, "rows": [history_row(item) for item in points]}


# ---------------------------------------------------------------------------------------------
# 3. 运行台：临时库、替身与真实入口
# ---------------------------------------------------------------------------------------------


class FakeModeler:
    def is_solver_running(self):
        return False

    def get_solver_run_info(self):
        return {"state": "FINISHED"}


class FakeProject:
    def __init__(self, path):
        self.path = str(path)
        self.model3d = FakeModeler()

    def close(self):
        pass


class FakeEnvironment:
    """cst.interface.DesignEnvironment 的替身。两个运行器都通过它开工程：
    task_bo 是 from cst.interface import DesignEnvironment 后 .new()，task_saea 是 DesignEnvironment()。"""

    opened: list = []

    @staticmethod
    def new():
        return FakeEnvironment()

    def set_quiet_mode(self, value):
        pass

    def pid(self):
        return 0

    def open_project(self, path):
        FakeEnvironment.opened.append(str(path))
        return FakeProject(path)

    def close(self):
        pass


class Recorder:
    """替身 WS 管理器：引擎推给页面的每一行留在内存里（不连浏览器），供事后读日志。"""

    def __init__(self):
        self.payloads = []

    def begin_run(self, task_id):
        sink = self

        class Publisher:
            async def send_to_task(self, message, key):
                try:
                    sink.payloads.append((key, json.loads(message)))
                except (TypeError, ValueError):
                    sink.payloads.append((key, {"type": "raw", "message": str(message)}))
        return Publisher()

    def logs(self, task_id) -> list:
        return [payload for key, payload in self.payloads if key == task_id]


class Workbench:
    """一台运行台：临时库＋替身求解器＋真实入口（main 的 REST 路由）。

    原库以 mode=ro、query_only 在同一只读事务中读取已提交 WAL，运行台只用自己目录里的库：
    跨任务、跨工程都不串库——每个 case 进一台，历史与本次任务同库但按任务号排除。"""

    def __init__(self, root: Path, sessions, archive: Path, recorder: Recorder, client, source: Path,
                 evaluate, batch_evaluate):
        self.root = Path(root)
        self.sessions = sessions
        self.archive = Path(archive)
        self.recorder = recorder
        self.client = client
        self.source = Path(source)
        self.evaluate = evaluate
        self.batch_evaluate = batch_evaluate
        self.calls = 0
        self.hook = None
        self.current = None
        self.opened = []

    # ---- 入口 ----
    def start(self, payload) -> str:
        response = self.client.post("/api/start_optimization", json=payload)
        if response.status_code != 200:
            raise RuntimeError(f"启动失败 {response.status_code}：{response.text[:400]}")
        self.current = response.json()["task_id"]
        return self.current

    def extend(self, task_id, extra) -> dict:
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": int(extra)})
        if response.status_code != 200:
            raise RuntimeError(f"追加失败 {response.status_code}：{response.text[:400]}")
        return response.json()

    def availability(self, task_id) -> dict:
        return self.client.get(f"/api/extend_optimization/{task_id}").json()

    def resume(self, task_id) -> dict:
        response = self.client.post(f"/api/resume_optimization/{task_id}")
        return {"status": response.status_code, "body": response.json()}

    # ---- 读 ----
    def rows(self, task_id) -> list:
        return self.client.get(f"/api/tasks/{task_id}/individuals").json()["individuals"]

    def records(self, task_id, engine: str) -> list:
        """逐点记录：逐点引擎读归档的 summary.json（含坐标、阶段与来源），按代引擎读库里的个体。"""
        if engine == "point":
            return self.summary(task_id)["records"]
        with self.sessions() as db:
            stored = (db.query(Individual).filter(Individual.task_id == task_id)
                      .order_by(Individual.gen_index, Individual.ind_index).all())
            return [{"gen_index": row.gen_index, "ind_index": row.ind_index, "params": row.params_json,
                     "score": row.score, "metrics": row.metrics_json, "is_valid": row.is_valid}
                    for row in stored]

    def status(self, task_id) -> str:
        return next(task["status"] for task in self.client.get("/api/tasks").json() if task["id"] == task_id)

    def config(self, task_id) -> dict:
        return next(task["config_json"] for task in self.client.get("/api/tasks").json()
                    if task["id"] == task_id)

    def summary(self, task_id) -> dict:
        return json.loads((self.archive / task_id / "summary.json").read_text(encoding="utf-8"))

    def checkpoint(self, task_id):
        with self.sessions() as db:
            row = db.get(Checkpoint, task_id)
            return None if row is None else {"gen": row.gen, "finished": bool(row.finished),
                                             "state": row.state_json}

    def restart_state(self, task_id, engine: str = "point"):
        """重启：新装一个策略对象，状态只从库里的断点读回来。返回 (状态, 说明)。

        逐点引擎走 task_bo._load_state（有断点就核对工程、参数、目标与逐点记录；没有断点就按逐点记录重建）。
        按代引擎读断点里的种群矩阵；没有断点时走 task_saea.inherit_batch_state，看能不能安全重建上一代。"""
        from engine.bo_cold import ColdBO

        with self.sessions() as db:
            row = db.get(Checkpoint, task_id)
        present = row is not None
        if engine != "point":
            config = self.config(task_id)
            algo = (config.get("algo") or {})
            names = [entry["name"] for entry in config.get("paramsList") or [] if entry.get("opt")]
            if present:
                return (row.state_json or {}).get("Chrom"), "断点（种群矩阵与仿真缓存都在断点里）"
            recovered = task_saea.inherit_batch_state(task_id, algo.get("type", "SAEA-GA"),
                                                      names, int(algo.get("nPop") or 0))
            if recovered is None:
                return None, "没有完成快照，且上一代个体号不齐：不能安全重建"
            return recovered[1], f"没有完成快照，按逐代记录重建上一代（{recovered[2]}）"
        policy = ColdBO(self.config(task_id))
        state = task_bo._load_state(task_id, policy)
        return state, ("断点（工程、参数、目标与逐点记录逐项核对）" if present
                       else "没有完成快照：逐点记录按任务库重建，搜索状态回到默认")

    def logs(self, task_id) -> list:
        return self.recorder.logs(task_id)

    def log_text(self, task_id) -> list:
        return [payload.get("message") for payload in self.logs(task_id)
                if payload.get("message") and payload.get("type") in {"info", "error", "finish", "stopped"}]

    # ---- 写历史（不跑引擎）----
    def seed(self, specs) -> list:
        written = []
        with self.sessions.begin() as db:
            for spec in specs:
                created = spec.get("created_at")
                if isinstance(created, str):
                    created = datetime.strptime(created[:19], "%Y-%m-%d %H:%M:%S")
                elif created is None:
                    created = datetime(2026, 1, 1)          # 真库里有任务没记创建时间：给个固定的旧日期
                task = Task(id=spec["task"], name=spec["name"], cst_path=spec.get("cst_path"),
                            status=spec.get("status", "completed"), config_json=spec["config"],
                            created_at=created)
                db.add(task)
                db.flush()          # 任务行先落下去：个体表的外键指着它
                for row in spec["rows"]:
                    individual = Individual(task_id=spec["task"], gen_index=row["gen_index"],
                                            ind_index=row.get("ind_index", 1),
                                            params_json=row["params_json"], score=row.get("score"),
                                            metrics_json=row["metrics_json"],
                                            is_valid=row.get("is_valid", False))
                    # 没有可用的原始波形，不能插入空行把它算成已覆盖。
                    db.add(individual)
                written.append(spec["task"])
        return written

    # ---- 替身求解器 ----
    def _point_sample(self, project, parameters, targets, cfg, work, env):
        self.calls += 1
        if self.hook:
            self.hook(self.calls, parameters, self.current)
        return dict(self.evaluate(parameters))

    def _batch_sample(self, project, parameters, targets, env, path):
        self.calls += 1
        if self.hook:
            self.hook(self.calls, parameters, self.current)
        return dict(self.batch_evaluate(parameters))


@contextmanager
def workbench(evaluate=point_readings, batch_evaluate=batch_readings, root=None, tag="", seed=np.random.seed):
    """一台运行台。ExitStack 里全是替身：求解器、CST 环境、大模型、管型描述与工程副本根目录。

    临时库由 main 的启动钩子建表（init_db 走被换掉的 SessionLocal），原库不碰。
    root 给定时多台运行台共用一个工程副本目录，tag 用来分开库与归档：互不串库，事后可翻。"""
    with ExitStack() as stack:
        holder = Path(root) if root else Path(stack.enter_context(TemporaryDirectory(prefix="bo_state_")))
        holder.mkdir(parents=True, exist_ok=True)
        source = holder / "synthetic.cst"
        if not source.exists():
            source.write_bytes(b"synthetic-tube-fixture")
        engine = database._create_sqlite_engine(
            f"sqlite:///{(holder / f'state{tag}.db').as_posix()}")
        stack.callback(engine.dispose)
        sessions = sessionmaker(bind=engine, autoflush=False)
        stack.enter_context(patch.object(database, "engine", engine))
        for module in (database, task_bo, task_saea, checkpoint_manager, api_data_center, llm_store,
                       __import__("main")):
            stack.enter_context(patch.object(module, "SessionLocal", sessions))
        main = sys.modules["main"]
        archive = holder / f"runs{tag}"
        for module in (main, task_bo):
            stack.enter_context(patch.object(module, "ARCHIVE_ROOT", archive))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", holder / "jobs"))
        stack.enter_context(patch.object(main, "CONFIG_DIR", str(holder / "configs")))
        recorder = Recorder()
        stack.enter_context(patch.object(main, "manager", recorder))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        stack.enter_context(patch.object(task_saea, "ErrorPackager"))

        # 两个运行器读法不同：task_bo 是 from cst.interface import DesignEnvironment，
        # task_saea 是 import cst.interface 后调用。同一份替身挂两处。
        package = ModuleType("cst")
        interface = ModuleType("cst.interface")
        interface.DesignEnvironment = FakeEnvironment
        package.interface = interface
        for name, module in (("cst", package), ("cst.interface", interface)):
            previous = sys.modules.get(name)
            stack.callback(sys.modules.__setitem__, name, previous)
            sys.modules[name] = module

        bench = Workbench(holder, sessions, archive, recorder, None, source, evaluate, batch_evaluate)
        stack.enter_context(patch.object(task_bo, "run_single_simulation", side_effect=bench._point_sample))
        stack.enter_context(patch.object(task_saea, "run_single_simulation", side_effect=bench._batch_sample))
        advisor = Mock(available=False, model="offline", fallback_models=[])
        stack.enter_context(patch.object(main, "precheck_advisor", return_value=advisor))
        stack.enter_context(patch.object(task_bo, "LLMAdvisor", return_value=advisor))
        stack.enter_context(patch.object(task_bo, "release_rag_model"))
        stack.enter_context(patch.object(precheck.tube_describe, "describe", return_value=("", {}, {})))
        stack.enter_context(patch.object(precheck.lawlib, "binding_block", return_value=(None, "")))
        stack.enter_context(patch.object(precheck.lawlib, "agent_bind"))
        from fastapi.testclient import TestClient

        bench.client = stack.enter_context(TestClient(main.app))
        bench.flags = main.task_status_flags
        try:
            yield bench
        finally:
            seed(SEED)          # 替身不写全局随机状态，但按代引擎的种群用 np.random，还原成同一个种子


SEED = 7


# ---------------------------------------------------------------------------------------------
# 4. 独立重判：不看 policy.assess，自己按声明的口径判一遍
# ---------------------------------------------------------------------------------------------


def declared_limits(config: dict) -> list:
    """配置里声明的约束：(指标, 父指标, 下限, 上限, 主目标是否必需)。与 bo_cold._limits 同一套声明，
    但这里自己算，不调它——两边不一致就是口径出了问题。"""
    limits: dict = {}

    def add(key, parent, low=None, high=None, required=False):
        bound = limits.setdefault(key, [parent, -np.inf, np.inf, False])
        if low is not None:
            bound[1] = max(bound[1], float(low))
        if high is not None:
            bound[2] = min(bound[2], float(high))
        bound[3] = bound[3] or required

    for target in config.get("targetsList") or []:
        name = target["name"]
        if target.get("mode") == "display_only":
            continue
        bounds = target.get("constraints") or {}
        if name not in {entry["name"] for entry in config.get("targetsList") or []
                        if (entry.get("path") or "").strip()}:
            continue
        if target.get("mode") == "target":
            tol = float(target["tolerance"])
            if bounds.get("enable") and bounds.get("max_diff"):
                tol = min(tol, float(bounds["max_diff"]))
            add(name, name, float(target["target_val"]) - tol, float(target["target_val"]) + tol)
        if bounds.get("enable"):
            if bounds.get("min") is not None or bounds.get("max") is not None:
                add(name, name, bounds.get("min"), bounds.get("max"))
            if bounds.get("max_fluc") is not None:
                absolute = bounds.get("fluc_type", "relative") == "absolute"
                maximum = float(bounds["max_fluc"])
                add(name + ("_fluc_abs" if absolute else "_fluc_rel"), name, None,
                    maximum if absolute else maximum / 100.0, required=True)
            if bounds.get("max_side_ratio") is not None:
                add(name + "_side_ratio", name, None, float(bounds["max_side_ratio"]) / 100.0)
    return [{"metric": key, "parent": value[0], "low": value[1], "high": value[2],
             "required": value[3]} for key, value in limits.items()]


def independent_verdict(config: dict, readings: dict, *, error: str | None = None) -> dict:
    """一条观测按当前口径独立判定：达标、未达标还是指标缺失，以及每一项的读数与超限量。"""
    targets = {entry["name"]: entry for entry in config.get("targetsList") or []}
    bo = (config.get("algo") or {}).get("bo") or {}
    candidates = [entry for entry in config.get("targetsList") or []
                  if entry.get("mode") in {"maximize", "minimize"} and (entry.get("path") or "").strip()]
    objective = bo.get("objective") or (candidates[0]["name"] if candidates else None)
    sign = 1 if any(entry["name"] == objective and entry.get("mode") == "maximize"
                    for entry in config.get("targetsList") or []) else -1
    frequency = bo.get("frequencyMetric") or next(
        (entry["name"] for entry in config.get("targetsList") or []
         if entry.get("mode") == "target" and entry.get("extractMethod") in FREQUENCY_METHODS), None)
    limits = declared_limits(config)

    def value_of(name, parent):
        entry = targets.get(parent) or {}
        base = number(readings.get(parent))
        if base is None or (entry.get("extractMethod") in FREQUENCY_METHODS and base <= 0):
            return None
        return number(readings.get(name))

    measured = {bound["metric"]: (None if error else value_of(bound["metric"], bound["parent"]))
                for bound in limits}
    known = [bound for bound in limits if measured[bound["metric"]] is not None]
    score = None if error else value_of(objective, objective)
    carrier = frequency is None or value_of(frequency, frequency) is not None
    usable = (score is not None and carrier and all(
        measured[bound["metric"]] is not None and
        max(bound["low"] - measured[bound["metric"]], measured[bound["metric"]] - bound["high"], 0.0) == 0
        for bound in limits if bound["required"]))
    feasible = usable and len(known) == len(limits) and all(
        max(bound["low"] - measured[bound["metric"]], measured[bound["metric"]] - bound["high"], 0.0) == 0
        for bound in known)
    # 同时汇总功率、频差和比例前，按声明的允许区间或单侧限制归一。
    # 独立复算零限值时的尺度，保持与当前复验排序约定一致。
    nonzero = [abs(value) for value in measured.values() if value and np.isfinite(value)]
    gap = 0.0
    for bound in known:
        lo, hi = bound["low"], bound["high"]
        value = measured[bound["metric"]]
        if np.isfinite(lo) and np.isfinite(hi) and hi > lo:
            scale = hi - lo
        else:
            scale = abs(lo if np.isfinite(lo) else hi)
            if not scale or not np.isfinite(scale):
                scale = float(np.median(nonzero)) if nonzero else 1.0
        gap += max(lo - value, value - hi, 0.0) / scale
    status = "feasible" if feasible else ("infeasible" if gap > 0 else "unavailable")
    return {"status": "solve_error" if error else status,
            "feasible": bool(feasible), "objective": score, "constraints": measured,
            "gap": gap if len(known) == len(limits) else None, "complete": len(known) == len(limits),
            "sign": sign, "objective_metric": objective, "limits": limits}


def independent_order(config: dict, candidates: list) -> list:
    """自己按「达标优先、主目标从好到坏、超限量从小到大、读数不全最后」重排一遍，供排序不变量核对。"""
    judged = [(item, independent_verdict(config, item["metrics"])) for item in candidates]
    ready = [pair for pair in judged if pair[1]["feasible"]]
    measured = [pair for pair in judged if not pair[1]["feasible"] and pair[1]["complete"]]
    rest = [pair for pair in judged if id(pair) not in {id(item) for item in ready}
            and id(pair) not in {id(item) for item in measured}]
    ready.sort(key=lambda pair: -pair[1]["sign"] * (pair[1]["objective"] or 0.0))
    measured.sort(key=lambda pair: pair[1]["gap"])
    return [item for item, _ in ready] + [item for item, _ in measured] + [item for item, _ in rest]


# ---------------------------------------------------------------------------------------------
# 5. 重判统计
# ---------------------------------------------------------------------------------------------


def design_text(parameters: dict) -> str:
    return ";".join(f"{name}={value:g}" for name, value in sorted((parameters or {}).items())
                    if isinstance(value, (int, float)))


def _normpath(path) -> str:
    return os.path.normcase(os.path.abspath(str(path))) if path else ""


def metric_key(target: dict):
    """一条指标结果的口径：结果路径、提取方式、原单位与结果单位、量纲系数、物理量。"""
    return ((target.get("path") or "").strip(), target.get("extractMethod", "time_mean"),
            target.get("sourceUnit"), target.get("outputUnit"), target.get("multiplier", 1),
            target.get("quantity"), target.get("sourceFrequencyUnit"))


def independent_screen(config: dict, specs: list) -> dict:
    """自己重筛一遍历史观测：返回 {(来源任务, 点号): {"cause": 排除原因, "verdict": 独立判定}}。

    判据与 task_reuse 同一套声明（工程路径与摘要、变量与固定参数、指标口径、边界、读数、重复设计），
    但代码独立写：两边结论不一致的地方就是口径分歧的位置。任务从新到旧、点号从大到小。"""
    names = [entry["name"] for entry in config.get("paramsList") or [] if entry.get("opt")]
    current = {entry["name"]: entry for entry in config.get("paramsList") or []}
    targets = {entry["name"]: entry for entry in config.get("targetsList") or []}
    project = _normpath(config.get("cstPath"))
    revision = config.get("projectRevision") or None
    bo_options = (config.get("algo") or {}).get("bo") or {}
    objective = bo_options.get("objective") or next(
        (entry["name"] for entry in config.get("targetsList") or []
         if entry.get("mode") in {"maximize", "minimize"} and (entry.get("path") or "").strip()), None)
    needed = sorted(({objective} | {bound["parent"] for bound in declared_limits(config)}) - {None})
    out: dict = {}
    seen: dict = {}
    for spec in sorted(specs, key=lambda item: (str(item.get("created_at")), item["task"]), reverse=True):
        cfg = spec.get("config") or {}
        active = [entry["name"] for entry in cfg.get("paramsList") or [] if entry.get("opt")]
        old_revision = cfg.get("projectRevision") or None
        fixed = {entry["name"]: entry.get("val") for entry in cfg.get("paramsList") or [] if not entry.get("opt")}
        reason = None
        if _normpath(spec.get("cst_path")) != project:
            reason = "project"
        elif not old_revision or not revision or old_revision != revision:
            reason = "project"
        elif set(active) != set(names):
            reason = "variables"
        elif any(abs(float(fixed[key]) - float(current[key]["val"])) > 1e-9
                 for key in fixed if key in current):
            reason = "variables"
        if reason:
            for row in spec["rows"]:
                out[(spec["task"], row["gen_index"])] = {"cause": reason, "verdict": None}
            continue
        historical = {entry["name"]: entry for entry in cfg.get("targetsList") or []}
        def band(target):
            if target.get("mode") != "target":
                return None
            limits = target.get("constraints") or {}
            width = limits.get("max_diff")
            if width is None and limits.get("enable") and limits.get("max_side_ratio") is not None:
                width = target.get("tolerance")
            return (target.get("target_val"), width) if width is not None else None
        # 该项只加载个体表，不读取波形。旧带外比无法说明新目标带外的峰高。
        changed = [key for key, target in targets.items() if target.get("extractMethod") in FREQUENCY_METHODS
                   and band(target) != band(historical.get(key, {}))]
        for row in sorted(spec["rows"], key=lambda item: item["gen_index"], reverse=True):
            metrics = row.get("metrics_json") or {}
            audit = metrics.get("_bo") if isinstance(metrics.get("_bo"), dict) else {}
            parameters = row.get("params_json") or {}
            readings = {name: value for name, value in metrics.items() if name != "_bo"}
            for name in changed:
                readings.pop(name + "_side_ratio", None)
            cause = None
            if audit.get("status") in {"solve_error", "interrupted"} or audit.get("error") or metrics.get("error"):
                cause = "failed"
            elif any(name not in historical or metric_key(historical[name]) != metric_key(targets.get(name) or {})
                     for name in needed):
                missing = [name for name in needed if name not in historical]
                cause = "objective" if objective in missing else "units"
            elif any(number(parameters.get(name)) is None for name in names):
                cause = "variables"
            elif any(number(parameters.get(name)) < float(current[name]["min"]) - 1e-9
                     or number(parameters.get(name)) > float(current[name]["max"]) + 1e-9 for name in names):
                cause = "variables"
            else:
                verdict = independent_verdict(config, readings)
                if verdict["objective_metric"] and verdict["objective"] is None:
                    cause = "data"
                else:
                    key = tuple(round(float(parameters.get(name)), 9) for name in names)
                    if key in seen:
                        cause = "duplicate"
                    else:
                        seen[key] = (spec["task"], row["gen_index"])
            out[(spec["task"], row["gen_index"])] = {"cause": cause,
                                                     "verdict": None if cause else
                                                     independent_verdict(config, readings)["status"]}
    return out


def reuse_audit(bench: Workbench, label: str, config: dict, specs: list, *, verify: int = 0,
                exclude: str | None = None, labels: dict | None = None) -> dict:
    """一台运行台里的重判：写历史、装策略、调 task_reuse.plan（history 交接的实际入口），
    再与自己独立重筛的结果逐条对照。只读：不仿真、不改旧任务的记录。"""
    from engine import task_reuse
    from engine.bo_cold import ColdBO

    labels = labels or {}
    bench.seed(specs)
    policy = ColdBO(config)
    with bench.sessions() as db:
        report = task_reuse.plan(policy, verify=verify, exclude=exclude, db=db)
    policy.adopt_reuse(report)
    report = policy.reuse_report
    candidates = report["candidates"]
    mine = independent_screen(config, specs)
    rows, tasks = [], []
    accepted = {}
    for item in report["excluded"]:
        key = (item["source"], item["source_index"])
        rows.append({"case": label, "source": item["source"], "source_index": item["source_index"],
                     "design": design_text(item["parameters"]), "cause": item["cause"],
                     "reason": item["reason"], "verdict_engine": None,
                     "verdict_own": (mine.get(key) or {}).get("verdict"),
                     "own_cause": (mine.get(key) or {}).get("cause"),
                     "objective": None, "priority": None, "reverify": False, "waveform": False})
    for item in candidates:
        key = (item["source"], item["source_index"])
        verdict = independent_verdict(config, item["metrics"])
        accepted[key] = item["status"]
        rows.append({"case": label, "source": item["source"], "source_index": item["source_index"],
                     "design": design_text(item["parameters"]), "cause": None,
                     "reason": item["reason"], "verdict_engine": item["status"],
                     "verdict_own": verdict["status"], "own_cause": (mine.get(key) or {}).get("cause"),
                     "objective": item["objective"], "priority": item["priority"],
                     "reverify": bool(item["reverify"]), "waveform": bool(item["waveform"])})
    for entry in report["tasks"]:
        tasks.append({"case": label, "source": entry["task"], "project": labels.get(entry["task"], "?"),
                      "compatible": not entry["reason"], "reason": entry["reason"],
                      "points": entry["points"], "reused": entry["reused"],
                      "excluded": entry["excluded"]})
    observed = sum(entry["points"] for entry in report["tasks"])
    causes = counts(Counter(item["cause"] for item in report["excluded"]))
    mine_causes = counts(Counter(value["cause"] for value in mine.values()))
    # 两边的接受集合与逐条判定
    engine_accepted = {(item["source"], item["source_index"]) for item in candidates}
    own_accepted = {key for key, value in mine.items() if value["cause"] is None}
    disagreements = [{"source": key[0], "source_index": key[1],
                      "engine": accepted.get(key), "own": mine[key]["verdict"]}
                     for key in sorted(engine_accepted & own_accepted, key=str)
                     if accepted.get(key) != mine[key]["verdict"]]
    wrong_accept = sorted(engine_accepted - own_accepted, key=str)
    wrong_exclude = sorted(own_accepted - engine_accepted, key=str)
    # 排序：自己按同一套口径重排，逐位比对
    expected = [(item["source"], item["source_index"])
                for item in independent_order(config, candidates)]
    actual = [(item["source"], item["source_index"]) for item in candidates]
    first_rank = next((position for position, pair in enumerate(zip(expected, actual), 1)
                       if pair[0] != pair[1]), None)
    trimmed = [{key: item[key] for key in ("source", "source_index", "parameters", "feasible", "status",
                                           "objective", "priority", "reverify", "reason")}
               for item in candidates]
    return {
        "case": label, "denominators": {"tasks_screened": len(report["tasks"]),
                                        "tasks_compatible": sum(1 for entry in report["tasks"]
                                                                if not entry["reason"]),
                                        "observations": observed, "candidates": len(candidates),
                                        "excluded": len(report["excluded"]),
                                        "duplicates": report["duplicates"], "verify": verify,
                                        "verify_used": report["budget"]["verify_used"],
                                        "budget_total": report["budget"]["total"],
                                        "opening": report["budget"]["opening"]},
        "reuse_rate": (len(candidates) / observed) if observed else None,
        "causes": causes, "own_causes": mine_causes,
        "agreement": {"accepted": len(engine_accepted & own_accepted), "engine_only": len(wrong_accept),
                      "own_only": len(wrong_exclude), "verdicts": len(disagreements)},
        "wrong_accept": [{"source": key[0], "source_index": key[1]} for key in wrong_accept][:12],
        "wrong_exclude": [{"source": key[0], "source_index": key[1]} for key in wrong_exclude][:12],
        "disagreements": disagreements[:12],
        "order": {"same": first_rank is None, "first_difference": first_rank,
                  "ranks": [item["priority"] for item in candidates],
                  "feasible_first": [bool(item["feasible"]) for item in candidates]},
        "prior_verdicts": {"kept": sum(1 for item in candidates if item["previous"]["feasible"] is not None),
                           "changed": sum(1 for item in candidates
                                          if item["previous"]["feasible"] is not None
                                          and bool(item["previous"]["feasible"]) != item["feasible"])},
        "candidates": trimmed,
        "rows": rows, "tasks": tasks,
    }


# ---------------------------------------------------------------------------------------------
# 6. 追加一致性
# ---------------------------------------------------------------------------------------------

IGNORED_POINT_KEYS = ("seconds",)
STATE_FIELDS = ("radius", "restart", "failures", "successes", "shrink_failures", "warm_done")


def design_rows(records: list, engine: str = "point") -> list:
    """逐点记录 → 对照行：位置、点号（或世代与个体号）、坐标、达标与目标读数。两种引擎同一形状。"""
    rows = []
    for position, record in enumerate(records, 1):
        if engine == "batch":
            parameters = record.get("params") or {}
            value = number(record.get("score"))
            rows.append({"point": position, "index": record.get("gen_index"),
                         "ind": record.get("ind_index"), "phase": None, "label": None, "origin": None,
                         "source": None, "source_index": None,
                         "x": [None if number(item) is None else round(float(item), 10)
                               for name, item in sorted(parameters.items())],
                         "feasible": record.get("is_valid"),
                         "objective": None if value is None else round(value, 9),
                         "status": None})
            continue
        value = number(record.get("objective"))
        rows.append({"point": position, "index": record.get("index"), "ind": None,
                     "phase": record.get("phase"), "label": record.get("label"),
                     "origin": record.get("origin"), "source": record.get("source"),
                     "source_index": record.get("source_index"),
                     "x": [None if number(item) is None else round(float(item), 12)
                           for item in (record.get("x") or [])],
                     "feasible": record.get("feasible"),
                     "objective": None if value is None else round(value, 9),
                     "status": record.get("status")})
    return rows


def state_signature(state: dict) -> dict:
    """逐点引擎的搜索状态指纹：记录条数、信赖域、卡住计数、开局点表与复验来源。"""
    records = state.get("records") or []
    reuse = state.get("reuse") or {}
    return {"records": len(records),
            **{key: state.get(key) for key in STATE_FIELDS},
            "opening": [None if number(item) is None else round(float(item), 12)
                        for point in (state.get("opening_plan") or {}).get("points", [])
                        for item in (point.get("x") or [])] or None,
            "reuse_candidates": len(reuse.get("candidates") or []),
            "reuse_verify": len(reuse.get("verify") or []),
            "reuse_reason": reuse.get("reason"),
            "pending": (state.get("pending") or {}).get("phase"),
            "band_tried": len(state.get("band_tried") or []),
            "quota_log": len(state.get("quota_log") or [])}


def batch_signature(checkpoint) -> dict:
    """按代引擎的种群状态指纹：断点里的世代、完成标记、种群矩阵、适应度排名与仿真缓存条数。"""
    state = (checkpoint or {}).get("state") or {}

    def flat(value):
        try:
            return [None if number(item) is None else round(float(item), 10)
                    for item in np.asarray(value, dtype=float).flatten()]
        except (TypeError, ValueError):
            return None

    return {"gen": (checkpoint or {}).get("gen"), "finished": (checkpoint or {}).get("finished"),
            "opt_names": state.get("opt_names"), "algo_type": state.get("algo_type"),
            "chrom_shape": [int(item) for item in np.asarray(state.get("Chrom")).shape]
            if state.get("Chrom") is not None else None,
            "chrom": flat(state.get("Chrom")),
            "fitnv_shape": [int(item) for item in np.asarray(state.get("FitnV")).shape]
            if state.get("FitnV") is not None else None,
            "fitnv": flat(state.get("FitnV")),
            "cache_entries": len(state.get("cache") or []),
            "pending_gen": state.get("pending_gen"), "cache_key_version": state.get("cache_key_version")}


def compare_records(case: str, engine: str, left: list, right: list, *, ignore=IGNORED_POINT_KEYS) -> dict:
    """两条路径的逐点记录对照：给首个不一致的位置与逐点一致率。"""
    rows, first = [], None
    for position in range(max(len(left), len(right))):
        before = left[position] if position < len(left) else None
        after = right[position] if position < len(right) else None
        same = True
        if before is None or after is None:
            same = False
        else:
            for key in sorted(set(before) | set(after)):
                if key in ignore:
                    continue
                if before.get(key) != after.get(key):
                    same = False
        if not same and first is None:
            first = {"point": position + 1,
                     "left": None if before is None else {key: before.get(key) for key in sorted(before)
                                                          if key not in ignore},
                     "right": None if after is None else {key: after.get(key) for key in sorted(after)
                                                          if key not in ignore}}
        rows.append({"case": case, "engine": engine, "path": "oneshot", **(before or {}), "same": same})
        rows.append({"case": case, "engine": engine, "path": "split", **(after or {}), "same": same})
    return {"rows": rows, "left": len(left), "right": len(right), "equal": sum(row["same"] for row in rows) // 2,
            "first_difference": first}


def bench_config(bench: Workbench, n_gen: int, engine: str) -> dict:
    """运行台上的夹具配置：两台运行台各自的工程副本路径。"""
    if engine == "point":
        return point_config(bench.source, n_gen=n_gen)
    return batch_config(bench.source, n_gen=n_gen)


def run_oneshot(bench: Workbench, config: dict, engine: str = "point") -> dict:
    """一趟跑完：启动到完成，读回逐点记录、断点状态与计数。"""
    task_id = bench.start(config)
    return {"task": task_id, "records": bench.records(task_id, engine),
            "state": bench.checkpoint(task_id), "status": bench.status(task_id),
            "rows": bench.rows(task_id), "summary": bench.summary(task_id) if engine == "point" else None,
            "availability": bench.availability(task_id), "logs": bench.log_text(task_id),
            "solver_calls": bench.calls}


def run_split(bench: Workbench, config: dict, engine: str = "point", extends=(2,), *, hook=None,
              reseed: bool = False) -> dict:
    """先跑 N、持久化并重启、再追加 M：每一步都走真实入口，重启只从库里读状态。

    reseed=True 时在追加之前把全局随机种子还原成 SEED：按代引擎的种群用 np.random，断点里没有它，
    所以跨进程续算相当于从同一个种子重新开始。这一项就是量化那个差。"""
    task_id = bench.start(config)
    first = bench.records(task_id, engine)
    restart, note = bench.restart_state(task_id, engine)
    signature = state_signature(restart) if engine == "point" else batch_signature(bench.checkpoint(task_id))
    responses = []
    bench.hook = hook
    if reseed:
        np.random.seed(SEED)
    try:
        for extra in extends:
            responses.append(bench.extend(task_id, extra))
    finally:
        bench.hook = None
    return {"task": task_id, "records": bench.records(task_id, engine), "first": first,
            "restart": {"note": note, "signature": signature},
            "responses": responses, "state": bench.checkpoint(task_id),
            "status": bench.status(task_id), "rows": bench.rows(task_id),
            "summary": bench.summary(task_id) if engine == "point" else None,
            "availability": bench.availability(task_id), "logs": bench.log_text(task_id),
            "solver_calls": bench.calls, "reseeded": reseed}


def inherit_case(bench: Workbench, label: str, engine: str, source: str, *, n: int, m: int) -> dict:
    """只能继承历史的路径：把完成快照删掉（模拟没有断点的旧任务），再追加。

    可保证的一致性与「不是原来那条轨迹」分开列：记录、预算、计数、坐标可核对，选点不可。"""
    task_id = bench.start(point_config(source, n_gen=n) if engine == "point"
                          else batch_config(source, n_gen=n))
    before = bench.records(task_id, engine)
    raw_before = bench.records(task_id, "batch")
    with bench.sessions.begin() as db:
        db.delete(db.get(Checkpoint, task_id))
    if bench.checkpoint(task_id) is not None:
        raise AssertionError("旧任务夹具仍有断点")
    plan = bench.availability(task_id)
    if bench.checkpoint(task_id) is not None or plan["resume"] != "inherited":
        raise AssertionError("只读查询生成断点或未正确识别无快照继承")
    response = bench.extend(task_id, m)
    after = bench.records(task_id, engine)
    if (response["resume"] != "inherited" or bench.status(task_id) != "completed"
            or bench.records(task_id, "batch")[:len(raw_before)] != raw_before):
        raise AssertionError("追加未完成或改写了旧观测")
    differences = Counter(k for a, b in zip(design_rows(before, engine), design_rows(after, engine))
                          for k in a if k != "point" and a.get(k) != b.get(k))
    kept = sum(1 for position, row in enumerate(after[:len(before)])
               if design_rows([row], engine)[0] == design_rows([before[position]], engine)[0])
    return {"case": label, "engine": engine, "task": task_id, "restart": plan["resume_note"],
            "raw_preserved": len(raw_before), "changed_fields": dict(differences), "no_checkpoint_before_post": True,
            "availability": bench.availability(task_id), "response": response,
            "records_kept": kept, "records_total": len(before), "records_after": len(after),
            "state": {"inherited": True},
            "logs": bench.log_text(task_id)}


# ---------------------------------------------------------------------------------------------
# 7. 夹具历史：同名不同工程、单位、边界、缺测、不兼容与重复设计
# ---------------------------------------------------------------------------------------------


def observed(config, gen_index, parameters, *, error=None, phase="search", label="BO 选点",
             policy=None, index=None):
    """一条历史观测：当时判过一次（policy.assess），读数与旧判定都留在记录里。"""
    from engine.bo_cold import ColdBO

    policy = policy or ColdBO(config)
    raw = {"error": error} if error else point_readings(parameters)
    judged = policy.assess(raw)
    metrics = {**raw, "_bo": {"status": judged["status"], "feasible": judged["feasible"],
                              "objective": judged["objective"], "constraints": judged["constraints"],
                              "phase": phase, "label": label, "index": index or gen_index, "seconds": 3.0}}
    return {"gen_index": gen_index, "params": parameters, "metrics": metrics,
            "score": judged["objective"], "is_valid": bool(judged["feasible"])}


def designs():
    """四个确定的设计：可行附近、可行附近（另一处）、越界的那个、与第一个重复的。"""
    return ({"cathode_r": 11.1, "Va": 5.2e5, "slot_angle": 9.1},
            {"cathode_r": 10.2, "Va": 5.4e5, "slot_angle": 10.4},
            {"cathode_r": 7.5, "Va": 4.4e5, "slot_angle": 7.2},
            {"cathode_r": 11.1, "Va": 5.2e5, "slot_angle": 9.1})


def fixture_cases(source) -> list:
    """每个 case 一台运行台：改目标后的当前配置＋覆盖各条排除原因的历史任务。"""
    good, mid, outside, repeat = designs()
    base = point_config(source, n_gen=8)
    loose = point_config(source, n_gen=8, tol=0.08, side=20)
    tight = point_config(source, n_gen=8, tol=0.04, side=8)
    revision = job_files.project_revision(source) if Path(source).is_file() else "offline-fixture-v1"
    for config in (base, loose, tight):
        config["projectRevision"] = revision
    same = history_specs(base, [observed(base, position, item) for position, item in
                                enumerate((good, mid, good, outside), 1)],
                         task_id="hist_same", name="同工程改目标·夹具", created="2026-11-01 00:00:00")
    other = history_specs(base, [observed(base, 1, good), observed(base, 2, mid)],
                          task_id="hist_other", name="同工程改目标·夹具",
                          created="2026-11-02 00:00:00",
                          project=str(Path(source).parent / "another_copy" / Path(source).name))
    units_config = json.loads(json.dumps(base))
    units_config["targetsList"][0]["sourceUnit"] = "W"
    units_config["targetsList"][0]["multiplier"] = 1e-9       # W → GW：倍率必须与单位换算一致
    units = history_specs(units_config, [observed(units_config, 1, good)],
                          task_id="hist_units", name="单位口径不同·夹具", created="2026-11-03 00:00:00")
    bounds_config = json.loads(json.dumps(base))
    for entry in bounds_config["paramsList"]:
        if entry["name"] == "cathode_r":
            entry["min"], entry["max"], entry["val"] = 9.0, 13.0, 10.5
    bounds = history_specs(bounds_config, [observed(bounds_config, 1, good),
                                           observed(bounds_config, 2, outside)],
                           task_id="hist_bounds", name="边界变化·夹具", created="2026-11-04 00:00:00")
    missing = [observed(base, 1, good)]
    broken = json.loads(json.dumps(point_readings(good)))
    broken["功率"] = None
    missing.append({"gen_index": 2, "params": dict(good), "metrics": {**broken, "_bo": {
        "status": "unavailable", "feasible": False, "objective": None, "constraints": {},
        "phase": "search", "label": "BO 选点", "index": 2, "seconds": 2.0}},
        "score": None, "is_valid": False})
    missing.append(observed(base, 3, mid, error="CST 求解超时"))
    holes = history_specs(base, missing, task_id="hist_missing", name="缺测与失败·夹具",
                          created="2026-11-05 00:00:00")
    duplicates = history_specs(base, [observed(base, 1, good), observed(base, 2, repeat)],
                               task_id="hist_dup_a", name="重复设计·夹具", created="2026-11-06 00:00:00")
    duplicates_b = history_specs(base, [observed(base, 2, mid)], task_id="hist_dup_b",
                                 name="重复设计·夹具", created="2026-11-07 00:00:00")
    objective_config = json.loads(json.dumps(base))
    objective_config["targetsList"][0] = efficiency_target()
    objective_config["algo"]["bo"]["objective"] = "效率"
    blind = history_specs(objective_config, [observed(objective_config, 1, good)],
                          task_id="hist_blind", name="主目标不可重算·夹具", created="2026-11-08 00:00:00")
    cases = [
        {"label": "夹具·同工程改目标（放宽）", "config": loose, "specs": [same], "verify": 2},
        {"label": "夹具·同工程改目标（收紧）", "config": tight, "specs": [same], "verify": 2},
        {"label": "夹具·同名不同工程", "config": loose, "specs": [other], "verify": 1},
        {"label": "夹具·单位口径不同", "config": loose, "specs": [units], "verify": 1},
        {"label": "夹具·边界变化", "config": loose, "specs": [bounds], "verify": 1},
        {"label": "夹具·缺测与失败", "config": loose, "specs": [holes], "verify": 1},
        {"label": "夹具·重复设计", "config": loose, "specs": [duplicates, duplicates_b], "verify": 1},
        {"label": "夹具·主目标不可重算", "config": loose, "specs": [blind], "verify": 1},
        {"label": "夹具·多任务混工程", "config": loose,
         "specs": [same, other, units, bounds, holes, duplicates, duplicates_b], "verify": 2},
    ]
    paths: list = []
    for case in cases:
        for spec in case["specs"]:
            if (spec.get("cst_path") or "") not in paths:
                paths.append(spec.get("cst_path") or "")
    for case in cases:
        case["labels"] = {spec["task"]: f"P{paths.index(spec.get('cst_path') or '') + 1}"
                          for spec in case["specs"]}
    return cases


def real_history(db_path: Path, *, projects: int = 2, limit: int = 8) -> tuple:
    """只读库里的真历史：按工程分组，取任务数最多的前 projects 个工程，每个工程最多 limit 个任务。

    由 trajectory.open_readonly 以 mode=ro、query_only 开启只读事务，让 SQLite 在同一快照读取已提交 WAL。"""
    import sqlite3

    connection, note = tr.open_readonly(Path(db_path))
    connection.row_factory = sqlite3.Row
    try:
        tasks = [dict(row) for row in connection.execute(
            "select id, name, cst_path, status, config_json, created_at from tasks order by created_at, id")]
        individuals = [dict(row) for row in connection.execute(
            "select task_id, gen_index, ind_index, params_json, metrics_json, score, is_valid "
            "from individuals order by task_id, gen_index, ind_index, id")]
    finally:
        connection.close()
    grouped: dict = {}
    for task in tasks:
        config = json.loads(task["config_json"]) if task.get("config_json") else None
        if not isinstance(config, dict) or not config.get("paramsList"):
            continue
        grouped.setdefault(task["cst_path"] or "unknown", []).append((task, config))
    chosen = sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0]))[:max(projects, 0)]
    specs = []
    for _path, entries in chosen:
        for task, config in sorted(entries, key=lambda item: str(item[0]["created_at"]), reverse=True)[:limit]:
            rows = []
            for row in individuals:
                if row["task_id"] != task["id"]:
                    continue
                rows.append({"gen_index": row["gen_index"], "ind_index": row["ind_index"],
                             "params_json": json.loads(row["params_json"] or "{}"),
                             "metrics_json": json.loads(row["metrics_json"] or "{}"),
                             "score": row["score"], "is_valid": bool(row["is_valid"])})
            if not rows:
                continue
            specs.append({"task": task["id"], "name": task["name"], "status": task["status"],
                          "created_at": str(task["created_at"]) if task["created_at"] else None,
                          "cst_path": task["cst_path"], "config": config, "rows": rows})
    return specs, note


def real_history_case(bench: Workbench, db_path: Path, *, projects: int, limit: int,
                      verify: int) -> dict | None:
    """真历史那一条：取一个真任务的配置，改目标（频带与杂模比放宽）后重判同一工程的历史观测。

    工程身份沿用配置中的源路径。映射到运行台下各自的占位路径，工程号和任务号只保留匿名编号。"""
    specs, note = real_history(Path(db_path), projects=projects, limit=limit)
    if not specs:
        return None
    for spec in specs:
        spec["cst_path"] = _normpath(spec["config"].get("cstPath") or spec.get("cst_path"))
    grouped = Counter(spec.get("cst_path") or "unknown" for spec in specs)
    order = sorted(grouped, key=lambda path: (-grouped[path], path))
    labels = {path: f"P{index + 1}" for index, path in enumerate(order)}
    ids = {task: f"H{i:04d}" for i, task in enumerate(sorted(spec["task"] for spec in specs), 1)}
    task_labels = {}
    dominant = order[0]
    for spec in specs:
        path = spec["cst_path"] or "unknown"
        spec["task"] = spec["name"] = ids[spec["task"]]
        task_labels[spec["task"]] = labels[path]
        placeholder = bench.source if path == dominant else bench.source.parent / labels[path] / bench.source.name
        spec["cst_path"] = spec["config"]["cstPath"] = str(placeholder)
    template = next(spec["config"] for spec in specs if spec["cst_path"] == str(bench.source))
    config = json.loads(json.dumps(template))
    config["taskName"] = "真历史改目标·重放"
    config["algo"]["nGen"] = 6
    config.setdefault("algo", {}).setdefault("bo", {})["reuse"] = {"enabled": True, "verify": verify}
    for target in config.get("targetsList") or []:
        if target.get("mode") == "target":
            target["tolerance"] = 0.12
            if (target.get("constraints") or {}).get("max_side_ratio"):
                target["constraints"]["max_side_ratio"] = 20
    return {"case": "真历史·改目标", "specs": specs, "note": note, "config": config,
            "labels": task_labels, "verify": verify,
            "projects": {labels[path]: {"tasks": grouped[path]} for path in order}}


# ---------------------------------------------------------------------------------------------
# 8. 历史复用开关与追加的相互作用
# ---------------------------------------------------------------------------------------------


def switch_case(bench: Workbench, label: str, config: dict, specs: list, *, extend: int | None) -> dict:
    """一台运行台：配不配复用、配了之后追加，看复验点跑没跑、有没有重复、预算怎么算。"""
    specs = json.loads(json.dumps(specs))
    for spec in specs:
        if _normpath(spec["cst_path"]) == _normpath(bench.source):
            spec["config"]["projectRevision"] = job_files.project_revision(bench.source)
    bench.seed(specs)
    task_id = bench.start(config)
    summary = bench.summary(task_id)
    first = {"reuse_records": sum(1 for row in summary["records"] if row.get("origin") == "reuse"),
             "completed": len(summary["records"]), "budget": summary["budget"],
             "reuse_candidates": len((summary.get("reuse") or {}).get("candidates") or [])}
    response = bench.extend(task_id, extend) if extend else None
    after = bench.summary(task_id)
    report = after["reuse"]
    options = config["algo"]["bo"]["reuse"]
    expected = options["verify"] if options["enabled"] else 0
    checks = [r for r in after["records"] if r["phase"] == "reuse"]
    if (len(checks) != expected or len(report["candidates"]) != (2 if options["enabled"] else 0)
            or report["duplicates"] != int(options["enabled"])
            or len({r["source_index"] for r in checks}) != expected
            or any(r["source"] != "hist_same" or not r.get("previous") for r in checks)
            or len(after["records"]) != after["budget"] or bench.calls != after["budget"]
            or first["reuse_records"] != expected or report["budget"]["verify_used"] != expected
            or first["budget"] + ((extend + config["algo"]["bo"]["confirmationCount"]) if extend else 0)
            != after["budget"]):
        raise AssertionError((label, first, report["budget"], report["duplicates"], bench.calls))
    repeated = [key for key, value in Counter(
        design_text((after.get("parameters_by_point") or {}).get(str(row.get("index"))) or {})
        for row in after["records"]).items() if value > 1]
    return {"case": label,
            "reuse": json.dumps((config["algo"].get("bo") or {}).get("reuse"), ensure_ascii=False),
            "extend": extend,
            "reuse_records": sum(1 for row in after["records"] if row.get("origin") == "reuse"),
            "duplicates": (after.get("reuse") or {}).get("duplicates"),
            "candidates": len((after.get("reuse") or {}).get("candidates") or []),
            "verify_used": ((after.get("reuse") or {}).get("budget") or {}).get("verify_used"),
            "budget_total": after["budget"], "completed": len(after["records"]),
            "notes": {"first": first, "availability": bench.availability(task_id),
                      "response": response, "logs": bench.log_text(task_id),
                      "repeated_designs": repeated, "solver_calls": bench.calls}}


# ---------------------------------------------------------------------------------------------
# 9. 汇总与命令行
# ---------------------------------------------------------------------------------------------


def signature_of(bench, task_id: str, engine: str, payload: dict) -> dict:
    """断点状态指纹。按代引擎看断点里的世代、种群矩阵、适应度排名与仿真缓存条数；
    逐点引擎看运行器续跑时真正读回的状态（task_bo._load_state：有断点逐项核对后读回，
    没有完成快照就按逐点记录重建）。两条路径的口径不同，各自成列，不强称同一份状态。"""
    if engine != "point":
        return batch_signature(payload)
    state, note = bench.restart_state(task_id, "point")
    return {**state_signature(state if isinstance(state, dict) else {}), "loaded_from": note}


def run_pair(label: str, engine: str, factory, n: int, m: int, extends=(None,),
             reseed: bool = False) -> dict:
    """两条路径各用一台运行台（各自一台库，不串库），再逐点对照。

    factory(bench, n_gen) 给配置：工程副本路径取自那一台运行台。
    reseed=True 时在追加之前把全局随机种子还原成 SEED：按代引擎的种群用 np.random，断点里没有它，
    同进程内手动还原种子仅作对照，不能代表真实跨进程重启。"""
    with workbench() as first:
        one = run_oneshot(first, factory(first, n + m), engine)
        one["signature"] = signature_of(first, one["task"], engine, one["state"])
    with workbench() as second:
        split = run_split(second, factory(second, n), engine,
                          extends=[extra or m for extra in extends], reseed=reseed)
        split["signature"] = signature_of(second, split["task"], engine, split["state"])
    left, right = (design_rows(item["records"], engine) for item in (one, split))
    comparison = compare_records(label, engine, left, right)
    if engine == "point":
        a, b = ([r for r in group if r["phase"] == "search"] for group in (left, right))
        if len(a) != n + m or len(b) != n + m:
            raise AssertionError("复核占用了搜索预算")
        comparison["search_pair"] = {"count": len(a), "same_x": sum(i["x"] == j["x"] for i, j in zip(a, b)),
                                     "same_objective": sum(i["objective"] == j["objective"] for i, j in zip(a, b))}
    left_state, right_state = one["signature"], split["signature"]
    state_rows = [{"case": label, "engine": engine, "path": "oneshot", "field": key,
                   "value": json.dumps(value, ensure_ascii=False, sort_keys=True),
                   "other": json.dumps(right_state.get(key), ensure_ascii=False, sort_keys=True),
                   "same": value == right_state.get(key)} for key, value in sorted(left_state.items())]
    return {"label": label, "engine": engine, "n": n, "m": m, "extends": [extra or m for extra in extends],
            "oneshot": one, "split": split, "comparison": comparison,
            "state": {"oneshot": left_state, "split": right_state, "rows": state_rows},
            "budget": {"oneshot": one["availability"], "split": split["availability"],
                       "extensions": (split["summary"] or {}).get("extensions")},
            "best": {"oneshot": (one["summary"] or {}).get("best_feasible"),
                     "split": (split["summary"] or {}).get("best_feasible")},
            "counts": {"oneshot_records": len(one["records"]), "split_records": len(split["records"]),
                       "split_first_records": len(split["first"]),
                       "solver_calls_oneshot": one["solver_calls"], "solver_calls_split": split["solver_calls"]}}


def trim_pair(case: dict) -> dict:
    """进 summary.json 的那一份：去掉逐点行与整份记录，留下计数、对照结论、状态与预算。"""
    return {"label": case["label"], "engine": case["engine"], "n": case["n"], "m": case["m"],
            "extends": case["extends"],
            "oneshot": {"task": case["oneshot"]["task"], "status": case["oneshot"]["status"],
                        "records": len(case["oneshot"]["records"]),
                        "solver_calls": case["oneshot"]["solver_calls"],
                        "availability": case["oneshot"]["availability"], "logs": case["oneshot"]["logs"]},
            "split": {"task": case["split"]["task"], "status": case["split"]["status"],
                      "records": len(case["split"]["records"]),
                      "first_records": len(case["split"]["first"]),
                      "solver_calls": case["split"]["solver_calls"], "reseeded": case["split"]["reseeded"],
                      "availability": case["split"]["availability"], "responses": case["split"]["responses"],
                      "restart": case["split"]["restart"], "logs": case["split"]["logs"]},
            "comparison": {key: value for key, value in case["comparison"].items() if key != "rows"},
            "state": {key: case["state"][key] for key in ("oneshot", "split")},
            "budget": case["budget"], "best": case["best"], "counts": case["counts"]}


def deidentify(path) -> str:
    """交付文件里不留开发机的绝对路径：仓库内的写成仓库相对路径，仓库外的只留文件名。"""
    resolved = Path(str(path))
    try:
        return resolved.resolve().relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        return "外部只读输入/" + resolved.name


def run_all(args) -> dict:
    warnings.filterwarnings("ignore", category=ConvergenceWarning)   # 替身读数上的 GP 拟合噪声，不进日志
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    commands = [f"python {Path(__file__).relative_to(ROOT).as_posix()} "
                + " ".join(f"--{key.replace('_', '-')} {deidentify(value) if key in ('out', 'db', 'cband') else value}"
                           for key, value in sorted(vars(args).items()) if value != "")]
    summary = {"tool": "tools/bo_replay/state_report.py", "seed": SEED, "commands": commands,
               "sections": {}, "gaps": []}
    sections = args.section.split(",") if args.section else ["all"]

    def wanted(name: str) -> bool:
        return "all" in sections or name in sections

    if wanted("cband") and Path(args.cband).is_file():
        report = cband_recompute(Path(args.cband))
        write(out / "cband.csv", report.pop("rows"), CBAND_COLUMNS)
        summary["sections"]["cband"] = report
    elif wanted("cband"):
        summary["gaps"].append(f"没有读到 10 腔结果 {deidentify(args.cband)}")

    # 一台共用的工程副本目录：每台运行台一个库、一个归档目录，互不串库，事后还能翻。
    with TemporaryDirectory(prefix="bo_state_work_") as holder:
        shared = Path(holder)
        source = str(shared / "synthetic.cst")
        Path(source).write_bytes(b"synthetic-tube-fixture")
        if wanted("reuse"):
            points, tasks, audits = [], [], {}
            for index, case in enumerate(fixture_cases(source)):
                with workbench(root=shared, tag=str(index)) as bench:
                    audit = reuse_audit(bench, case["label"], case["config"], case["specs"],
                                        verify=case["verify"], labels=case.get("labels"))
                points.extend(audit.pop("rows"))
                tasks.extend(audit.pop("tasks"))
                audits[case["label"]] = audit
            if args.db and Path(args.db).is_file():
                with workbench(root=shared, tag="real") as bench:
                    real = real_history_case(bench, Path(args.db), projects=args.projects,
                                             limit=args.history_tasks, verify=args.verify)
                if real is None:
                    summary["gaps"].append("只读库里没有带配置与逐点记录的任务")
                else:
                    # 原身份检查与路径分组假设严格分开。后者仅在临时库检查指标和排序。
                    with workbench(root=shared, tag="identity") as bench:
                        original = reuse_audit(bench, "真历史·原摘要", real["config"], real["specs"],
                                               verify=real["verify"], labels=real["labels"])
                        summary["sections"]["identity_gate"] = original["denominators"]
                    if not real["config"].get("projectRevision"):
                        real["config"]["projectRevision"] = "offline-path-group-only"
                        for spec in real["specs"]:
                            if (spec["cst_path"] == real["config"]["cstPath"]
                                    and not spec["config"].get("projectRevision")):
                                spec["config"]["projectRevision"] = "offline-path-group-only"
                        summary["gaps"].append("旧任务缺工程摘要，真历史改目标仅为离线路径分组假设，禁止据此在线复用")
                    with workbench(root=shared, tag="real-audit") as bench:
                        audit = reuse_audit(bench, real["case"], real["config"], real["specs"],
                                            verify=real["verify"], labels=real["labels"])
                    # 原始失败文本可能包含本机路径。保留排除分类和匿名设计编号。
                    design_ids = {}
                    for row in audit.pop("rows"):
                        if row["design"]:
                            row["design"] = design_ids.setdefault(row["design"], f"D{len(design_ids) + 1}")
                        row["reason"] = row["cause"] or row["verdict_engine"]
                        points.append(row)
                    for task in audit.pop("tasks"):
                        task["reason"] = None if task["compatible"] else "历史配置不兼容"
                        tasks.append(task)
                    for candidate in audit["candidates"]:
                        candidate.pop("parameters")
                        candidate.pop("reason")
                    audits[real["case"]] = audit
                    summary["sections"]["real_history"] = {"spec_count": len(real["specs"]), **{
                        key: value for key, value in real.items() if key not in ("specs", "config")}}
            write(out / "reuse_points.csv", points, REUSE_POINT_COLUMNS)
            write(out / "reuse_tasks.csv", tasks, REUSE_TASK_COLUMNS)
            summary["sections"]["reuse"] = audits
        summary["work"] = {"root": "临时工作目录（共用工程副本，跑完即删）",
                           "source": os.path.basename(source), "tags": "0..n 与 real"}

        if wanted("continuation"):
            cases = {}
            for label, engine, extends, reseed in (
                    ("逐点·一趟 vs 先N再追加", "point", (None,), False),
                    ("逐点·一趟 vs 分两次追加", "point",
                     (args.m // 2 or 1, args.m - (args.m // 2 or 1)), False),
                    ("按代·一趟 vs 先N再追加", "batch", (None,), False),
                    ("按代·追加前还原随机种子", "batch", (None,), True)):
                factory = lambda bench, n_gen, kind=engine: bench_config(bench, n_gen, kind)
                cases[label] = run_pair(label, engine, factory, args.n, args.m, extends=extends,
                                        reseed=reseed)
            rows, state_rows = [], []
            for case in cases.values():
                rows.extend(case["comparison"]["rows"])
                state_rows.extend(case["state"]["rows"])
            write(out / "continuation.csv", rows, CONTINUATION_COLUMNS)
            write(out / "continuation_state.csv", state_rows, CONTINUATION_STATE_COLUMNS)
            summary["sections"]["continuation"] = {label: trim_pair(case) for label, case in cases.items()}

        if wanted("inherit"):
            kept = {}
            for index, engine in enumerate(("point", "batch")):
                with workbench(root=shared, tag=f"inherit{index}") as bench:
                    kept[engine] = inherit_case(bench, f"继承·{engine}", engine, str(bench.source),
                                                n=args.n, m=args.m)
            summary["sections"]["inherit"] = kept

        if wanted("switch"):
            fixtures = fixture_cases(source)
            specs = fixtures[0]["specs"] + fixtures[2]["specs"]
            rows = []
            for index, (label, extend) in enumerate((
                    ("复用关·不追加", None), ("复用开·不追加", None), ("复用开·追加", 2),
                    ("复用关·追加", 2), ("复用开·verify=0", 1))):
                config = point_config(source, n_gen=4, reuse={"enabled": label.startswith("复用开"),
                                                              "verify": 0 if label.endswith("verify=0") else 2})
                with workbench(root=shared, tag=f"switch{index}") as bench:
                    rows.append(switch_case(bench, label, config, specs, extend=extend))
            write(out / "switches.csv", rows, SWITCH_COLUMNS)
            summary["sections"]["switch"] = rows

    dump(out / "summary.json", summary)
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="状态回放：改目标后的重判与追加前后的一致性")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="结果目录（默认 docs/bo_replay/out_state）")
    parser.add_argument("--section", default="",
                        help="cband,reuse,continuation,inherit,switch，逗号分隔；空＝全跑")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="只读的真库路径（不存在就跳过真历史）")
    parser.add_argument("--cband", default=str(DEFAULT_CBAND), help="10 腔那一份去标识结果")
    parser.add_argument("--projects", type=int, default=2, help="真历史取几个工程")
    parser.add_argument("--history-tasks", type=int, default=6, help="真历史每个工程最多取几个任务")
    parser.add_argument("--verify", type=int, default=2, help="真历史改目标后复验几个点")
    parser.add_argument("--n", type=int, default=6, help="先完成 N 个点（或代）")
    parser.add_argument("--m", type=int, default=3, help="追加 M 个点（或代）")
    args = parser.parse_args(argv)
    summary = run_all(args)
    for name, section in summary["sections"].items():
        flat = json.dumps(section, ensure_ascii=False)
        print(f"[{name}] {flat[:500]}{'…' if len(flat) > 500 else ''}")
    for gap in summary["gaps"]:
        print("[gap] " + gap)
    print(f"[out] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
