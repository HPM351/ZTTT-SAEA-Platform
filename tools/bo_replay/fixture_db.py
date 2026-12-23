"""最小确定性库样例：一条 BO 任务、五个个体，最后一点只写进 WAL。

读数手填，没有仿真。变量 a 的量程 0-4、b 是 0-3，另有一个非优化变量 fixed 用来验证
只有 opt 的参数才进变量表。第 3 点是求解失败（无读数、有 failure_kind），第 5 点是中断。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

CONFIG = {"cstPath": "F:/fixture/cband_10_cavity.cst",
          "paramsList": [{"name": "a", "val": 1.0, "min": 0.0, "max": 4.0, "opt": True},
                         {"name": "b", "val": 1.0, "min": 0.0, "max": 3.0, "opt": True},
                         {"name": "fixed", "val": 2.0, "min": 0.0, "max": 9.0, "opt": False}],
          "targetsList": [{"name": "功率 (MW)", "mode": "maximize", "path": "value"}],
          "algo": {"type": "BO-COLD", "nGen": 4, "bo": {"seed": 4}}}

TASK = ("sim_fixture_db", "夹具库任务", CONFIG["cstPath"], "completed", "2026-12-20 09:00:00")

#: (点号, a, b, 功率, 可行)。功率为 None 表示没取到读数。
READINGS = [(1, 1.0, 1.0, 300.0, False), (2, 2.0, 1.5, 400.0, False),
            (3, 2.5, 2.0, None, False), (4, 3.0, 2.0, 600.0, True), (5, 3.5, 2.5, None, False)]


def write_database(path: Path):
    """写库并返回 (路径, 未关闭的连接)。调用方负责关闭，关闭前最后一点还在 WAL 里。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path))
    connection.execute("pragma journal_mode=wal")
    connection.execute("create table tasks (id text primary key, name text, cst_path text,"
                       " status text, config_json text, created_at text)")
    connection.execute("create table individuals (id integer primary key autoincrement,"
                       " task_id text, gen_index int, ind_index int, params_json text,"
                       " metrics_json text, score real, is_valid int)")
    connection.execute("insert into tasks values (?,?,?,?,?,?)",
                       (*TASK[:2], TASK[2], TASK[3], json.dumps(CONFIG), TASK[4]))
    for index, a, b, power, feasible in READINGS:
        if power is None:
            # 第 3 点是求解失败，第 5 点是中断：两者都没有读数。
            failed = index == 3
            observed = {"phase": "search", "label": "铺开",
                        "status": "solve_error" if failed else "interrupted",
                        "error": "超时" if failed else "用户停止", "seconds": 3.0,
                        "constraints": {"功率 (MW)": None}, "objective": None,
                        "failure_kind": "postprocessing_timeout" if failed else None,
                        "index": index}
        else:
            # 不可行的点也留着目标读数：真实存档就是这样，GP 才能用它们训练。
            observed = {"phase": "baseline" if index == 1 else "search",
                        "label": "基准" if index == 1 else "铺开",
                        "status": "feasible" if feasible else "infeasible",
                        "seconds": 10.0 + index, "constraints": {"功率 (MW)": power},
                        "objective": power, "feasible": feasible, "index": index}
        payload = {**({"功率 (MW)": power} if power is not None else {}), "_bo": observed}
        connection.execute("insert into individuals (task_id, gen_index, ind_index, params_json,"
                           " metrics_json, score, is_valid) values (?,?,?,?,?,?,?)",
                           (TASK[0], index, 1, json.dumps({"a": a, "b": b, "fixed": 2.0}),
                            json.dumps(payload), power, int(feasible)))
    connection.commit()
    return path, connection