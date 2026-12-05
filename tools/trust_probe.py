"""真机探针（12-04）：信赖域中心两条修法在离线重放里给出的第一批设计，直接仿真看结果。6 个设计约 25 分钟。
工程用四臂同一个源的副本，仿真设置与 C 臂一致（稳态窗口、约束、两位小数写参数）。不动任务库。

用法:
    .venv/Scripts/python.exe -u tools/trust_probe.py run      # 仿真（可断点续跑）
    .venv/Scripts/python.exe tools/trust_probe.py report
"""
import io
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.cst_wrapper import run_single_simulation  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
import launch_r3  # noqa: E402

WORK = ROOT / "backups" / "probes" / "trust_probe_20261204"
LOG = ROOT / "tools" / "trust_probe.log"
ORDER = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]
# 变量顺序同 ORDER：腔半径、腔角、阴极、缝角、缝长、挡板角、Va
DESIGNS = [
    {"key": "B_ch1", "source": "B 臂挑战者第一步（以 #23 2.01 GW / 5.625 GHz 为中心）",
     "values": [28.68, 13.72, 12.37, 10.61, 31.89, 17.08, 485000], "expect": "本臂 GP 5.81 GHz / 1.96 GW；大 GP 5.77 ± 0.05（带内）"},
    {"key": "C_ch1", "source": "C 臂挑战者第一步（以 #6 1.78 GW / 5.542 GHz 为中心）",
     "values": [28.04, 14.98, 13.49, 13.95, 31.84, 19.72, 446000], "expect": "本臂 GP 5.87 GHz / 1.73 GW；大 GP 5.63 ± 0.13（带外）"},
    {"key": "A_ch1", "source": "A 臂挑战者第一步（以 #22 2.02 GW / 5.500 GHz 为中心）",
     "values": [28.06, 12.87, 11.04, 10.37, 32.65, 18.21, 470000], "expect": "本臂 GP 5.59 GHz / 1.89 GW；大 GP 5.68 ± 0.08（带外）"},
    {"key": "LLM_ub31", "source": "LLM 拉进带（C 第 31 步前）：从 #6 改缝角 13.8→8.5、腔 27.3→28.0，阴极和电压不动",
     "values": [28.00, 15.80, 13.50, 8.50, 33.30, 19.80, 444000], "expect": "LLM 5.79 GHz / 40% / 1.6 GW；大 GP 5.52 ± 0.10（带外）"},
    {"key": "LLM_ub31_plug16", "source": "对照：上一个设计把挡板角 19.8→16.0（干净的大阴极点挡板角都在 15.7–16.8）",
     "values": [28.00, 15.80, 13.50, 8.50, 33.30, 16.00, 444000], "expect": "没有预期"},
    {"key": "LLM_ex21", "source": "LLM 探索（C 第 21 步前）：把 #6 的高功率要素搬进带内，阴极 12.0",
     "values": [27.60, 15.80, 12.00, 10.50, 33.30, 19.80, 465000], "expect": "LLM 5.82 ± 0.15 GHz / 55% / 1.3 GW；大 GP 5.81 ± 0.05（带内）"},
    {"key": "B_ch1_rep", "source": "B 臂挑战者第一步的同参数复算（最佳值要有复算）",
     "values": [28.68, 13.72, 12.37, 10.61, 31.89, 17.08, 485000], "expect": "同 B_ch1"},
    # 第二批（12-04 上午，用户批准）：“把数直接给 LLM”之后的回放设计——重采样中位的数，C 的两个检查点
    {"key": "LLM_ub21_med", "source": "LLM 拉进带（C 第 21 步前，给了频率斜率和位移）：从 #6 只把缝长 33.3→31.6，电压 444→405（工作比 1.08）",
     "values": [27.30, 15.80, 13.50, 13.80, 31.60, 19.80, 405000], "expect": "LLM 5.80 GHz / 38% / 1.5 GW；本臂 GP 6.08 ± 0.34；大 GP 5.91 ± 0.15"},
    {"key": "LLM_ub31_med", "source": "LLM 拉进带（C 第 31 步前，给了频率斜率和位移）：从 #6 缝长 33.3→32.5、阴极 13.5→12.1、电压 444→450（工作比 1.04）",
     "values": [27.30, 15.80, 12.10, 13.80, 32.50, 19.80, 450000], "expect": "LLM 5.80 GHz / 45% / 1.2 GW；本臂 GP 6.03 ± 0.12；大 GP 5.96 ± 0.07"},
    # 第三批（12-04 下午）：接力验证里两个新最佳的同参数复算（接力任务关了复算，最佳值要有复算）
    {"key": "B_relay40_rep", "source": "接力 B 的新最佳（sim_47e4ecdb597c 第 40 点，2.079 GW / 5.783 GHz）的同参数复算",
     "values": [28.64, 12.07, 12.85, 11.19, 31.46, 17.44, 501778.71], "expect": "接力实测 5.783 GHz / 2.079 GW"},
    {"key": "C_relay39_rep", "source": "接力 C 的新最佳（sim_3f073d143184 第 39 点，2.063 GW / 5.846 GHz）的同参数复算",
     "values": [27.29, 17.17, 13.46, 13.62, 32.80, 19.63, 462304.45], "expect": "接力实测 5.846 GHz / 2.063 GW"},
    # 第四批（12-04 15:10，用户要求）：B 的第 40 点第一次复算没起振，再跑一遍，以这一次为准
    {"key": "B_relay40_rep2", "source": "接力 B 第 40 点的第二次同参数复算（接力时 2.079 GW，第一次复算 0.003 GW 没起振）",
     "values": [28.64, 12.07, 12.85, 11.19, 31.46, 17.44, 501778.71], "expect": "此前两次：2.079 GW / 5.783 GHz；0.003 GW / 5.804 GHz"},
    # 第五批（12-04 傍晚，用户批准）：原 A 的三个“死在带内”的点，几何不动，只把阴极改到手册 σ = 0.85 − 3.83/N（11.15 mm）、
    # 电压取按新阴极算的 π 模门槛的 1.05 倍（494 kV）。检验“频率对了但没起振，是起振条件不对”这个假设
    {"key": "A16_fixstart", "source": "原 A 第 16 点（死在带内 5.846 GHz，阴极 9.37、407 kV、工作比 0.77）只改阴极 11.15、电压 494 kV",
     "values": [29.17, 16.50, 11.15, 8.52, 30.10, 18.01, 494306], "expect": "假设成立则起振且峰仍在带内；几何同原 A #16"},
    {"key": "A17_fixstart", "source": "原 A 第 17 点（死在带内 5.875 GHz，阴极 11.67、405 kV、工作比 0.90）只改阴极 11.15、电压 494 kV",
     "values": [27.78, 15.15, 11.15, 7.32, 33.47, 16.14, 494306], "expect": "假设成立则起振且峰仍在带内；几何同原 A #17"},
    {"key": "A21_fixstart", "source": "原 A 第 21 点（死在带内 5.737 GHz，阴极 14.0、488 kV、工作比 1.38）只改阴极 11.15、电压 494 kV",
     "values": [27.07, 15.96, 11.15, 9.04, 33.45, 15.89, 494306], "expect": "假设成立则起振且峰仍在带内；几何同原 A #21（也是可行点 #20 的几何）"},
    # 第六批（12-04 傍晚，用户批准）：把两步链条走通看。(1) B′ 的死中心 #3（10 步全死的根源）做同样的“只改阴极电压”；
    # (2) 从刚救活的 A16_fixstart（0.51 GW、峰 5.8875 高出上缘一格）再走一步拉进带：缝长 30.10 → 30.30（缝中心不变）
    {"key": "BP3_fixstart", "source": "原 B′ 第 3 点（B′ 的死中心：峰 5.796 在带内，阴极 10.6、574 kV、工作比 1.17）只改阴极 11.15、电压 494 kV",
     "values": [31.19, 21.54, 11.15, 7.35, 36.56, 20.67, 494306], "expect": "假设成立则起振且峰在带内或贴边；几何同原 B′ #3"},
    {"key": "A16_pullin", "source": "链条第二步：从 A16_fixstart（0.508 GW、干净、峰 5.8875 高出上缘一格）只把缝长 30.10 → 30.30",
     "values": [29.17, 16.50, 11.15, 8.52, 30.30, 18.01, 494306], "expect": "缝长加 0.2 mm 约降频 0.06 GHz → 峰 5.83 左右、带内、功率 0.5 GW 上下"},
    # 第七批（12-04 晚，用户批准的“12 + 2 复算”）：接力 B20（模块 1，sim_91150fd62d86）的同参数复算——
    # (1) 第 21 点是拉进带一步得到的可行点，机制成立与否看它；(2) 第 31 点是这次的新最佳
    {"key": "B20_relay21_rep", "source": "接力 B20 第 21 点（模块 1 拉进带：从 #20 把腔半径 28.48 → 28.12，1.420 GW / 5.858 GHz）的同参数复算",
     "values": [28.12, 14.26, 12.32, 10.99, 32.33, 17.5, 457493.55], "expect": "接力实测 5.858 GHz / 1.420 GW，可行"},
    {"key": "B20_relay31_rep", "source": "接力 B20 的新最佳（第 31 点，敏感方向 cathode_r / Va：阴极 12.99、482 kV，1.881 GW / 5.754 GHz）的同参数复算",
     "values": [28.12, 14.26, 12.99, 10.99, 32.33, 17.5, 482037.3], "expect": "接力实测 5.754 GHz / 1.881 GW，可行"},
    # 第八批（12-04 晚，模块 2 接力的“13 + 2 复算”）：接力 C30（锁频投影，sim_90b42b22508c）的前两名同参数复算
    {"key": "C30_relay40_rep", "source": "接力 C30 的最佳（第 40 点，LLM 名额·改进：28.15 / 15.5 / 12.1 / 8.6 / 32.8 / 16.8 / 490 kV，1.975 GW / 5.771 GHz）的同参数复算",
     "values": [28.15, 15.5, 12.1, 8.6, 32.8, 16.8, 490000], "expect": "接力实测 5.771 GHz / 1.975 GW，可行"},
    {"key": "C30_relay41_rep", "source": "接力 C30 的第二名（第 41 点，锁频投影：28.03 / 15.46 / 12.36 / 8.37 / 32.8 / 16.86 / 485.7 kV，1.958 GW / 5.846 GHz）的同参数复算",
     "values": [28.03, 15.46, 12.36, 8.37, 32.8, 16.86, 485721.85], "expect": "接力实测 5.846 GHz / 1.958 GW，可行"},
]
E, F, P, EF, PF, S = "效率 (%)", "频率 (GHz)", "功率 (GW)", "效率 (%)_fluc_rel", "功率 (GW)_fluc_rel", "频率 (GHz)_side_ratio"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def results_path():
    return WORK / "results.json"


def fmt(rec):
    m = rec["metrics"]
    g = lambda k, n=3: "—" if m.get(k) is None else f"{m[k]:.{n}f}"
    return (f"效率 {g(E, 1)}%，频率 {g(F, 4)}，功率 {g(P)} GW，效率波动 {g(EF)}，功率波动 {g(PF)}，杂模比 {g(S)}"
            f" → {'可行' if rec['assessed']['feasible'] else '不可行'}，{rec['seconds']:.0f} s" + (f"，错误 {rec['error']}" if rec.get("error") else ""))


def run():
    from cst.interface import DesignEnvironment
    cfg = launch_r3.build_config("C")
    policy = ColdBO(cfg)
    low, width = policy.low, policy.width
    done = {}
    if results_path().exists():
        done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    todo = []
    for d in DESIGNS:
        if d["key"] in done:
            continue
        x = (np.array(d["values"]) - low) / width                    # 设计给的是物理值，换成归一化坐标再取完整参数表
        params = policy.physical(list(x))
        assert all(abs(params[n] - v) < 1e-6 for n, v in zip(ORDER, d["values"])), (params, d["values"])
        todo.append({**d, "params": params})
    if not todo:
        log("没有待仿真的设计")
        return
    WORK.mkdir(parents=True, exist_ok=True)
    source = Path(cfg["cstPath"])
    work = WORK / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "trust_probe", "jobName": "trust_probe", "requireFreshResults": True,
               "parameterPrecision": dict.fromkeys([*policy.names, "slot_z1"], policy.parameter_decimals)}
    log(f"待仿真 {len(todo)} 个（已完成 {len(done)}），工程副本 {work}")
    holder = {}

    def open_project():
        env = DesignEnvironment.new()
        holder["env"] = env
        env.set_quiet_mode(True)
        holder["project"] = env.open_project(str(work))

    def close_project():
        project = holder.get("project")
        if project is not None:
            try:
                project.model3d.abort_solver()
            except Exception:  # noqa: BLE001
                pass
        for key in ("project", "env"):
            resource = holder.pop(key, None)
            if resource is not None:
                try:
                    resource.close()
                except Exception:  # noqa: BLE001
                    pass
        lock = work.with_suffix("") / "Model.lok"
        waited = 0.0
        while lock.exists() and waited < 90.0:
            time.sleep(3.0)
            waited += 3.0
        return waited

    def failed_start(raw):
        return "error" in raw and ("could not be started" in raw["error"] or "未进入求解状态" in raw["error"] or "already running" in raw["error"])

    try:
        open_project()
        for n, it in enumerate(todo, 1):
            raw, seconds = None, 0.0
            for attempt in (1, 2):
                t0 = time.time()
                raw = run_single_simulation(holder["project"], it["params"], list(policy.targets.values()), run_cfg, str(work), holder["env"])
                seconds += time.time() - t0
                if not failed_start(raw):
                    break
                if attempt == 1:
                    waited = close_project()
                    log(f"  {it['key']} 求解器没能启动，关闭工程（等锁 {waited:.0f} s）后重开重试一次")
                    open_project()
            metrics = {key: v for key, v in raw.items() if not key.endswith("_curve")}
            rec = {k: it[k] for k in ("key", "source", "values", "expect")} | {"params": it["params"], "seconds": round(seconds, 1),
                                                                                  "metrics": metrics, "assessed": policy.assess(raw), "error": raw.get("error")}
            done[it["key"]] = rec
            results_path().write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"  [{n}/{len(todo)}] {it['key']}: " + " ".join(f"{name}={v:.4g}" for name, v in zip(ORDER, it["values"])) + " → " + fmt(rec))
            if failed_start(raw):
                log("重试后求解器仍没能启动，停止")
                break
    finally:
        close_project()
    log(f"仿真结束：已完成 {len(done)} 个，结果在 {results_path()}")


def report():
    if not results_path().exists():
        print("还没有仿真结果")
        return
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    print("| 设计 | 腔 | 腔角 | 阴极 | 缝角 | 缝长 | 挡板 | Va kV | 效率 % | 频率 GHz | 功率 GW | 效率波动 | 功率波动 | 杂模比 | 判定 | 事先预期 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for d in DESIGNS:
        r = done.get(d["key"])
        if r is None:
            continue
        m = r["metrics"]
        g = lambda k, n=3: "—" if m.get(k) is None else f"{m[k]:.{n}f}"
        print(f"| {d['key']} | " + " | ".join(f"{v:.2f}" if i < 6 else f"{v / 1e3:.0f}" for i, v in enumerate(d["values"]))
              + f" | {g(E, 1)} | {g(F, 4)} | {g(P)} | {g(EF)} | {g(PF)} | {g(S)} | {'**可行**' if r['assessed']['feasible'] else '不可行'} | {d['expect']} |")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        import numpy as np  # noqa: F401,E402
        run()
        sys.stdout.flush()
        os._exit(0)
    report()
