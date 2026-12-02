"""工作比规律的前瞻性验证：固定几何、只变电压，看效率是不是在 π 模 Buneman-Hartree 阈值上方 1.0–1.1 倍最高、1.3 以上掉下去。

归档是观察数据（高工作比的点恰好也是大阴极的点），这一步用新仿真排除混淆。只用 LLM 无关的 CST 仿真。

- ACO FR：几何取归档里带内 50.8% 那个点（阴极 6.0、in 16.9、out 34.0），其余 13 个参数按 4 月任务的固定值；
  预期频率 2.54 GHz，r_a = 16.9，r_c = 6.0，B = 0.35 T，π模 n = 3。
- 12 腔：几何取带内基准点 B（28.6/16/11/10/33/18），其余固定参数按 R2 任务；预期频率 5.7875 GHz，r_a = 21，r_c = 11，B = 0.54 T，n = 6。
每根管子 Va = 0.8、0.9、1.0、1.1、1.2、1.3、1.4 × V_BH(π)。每次运行拷贝工程到 backups/probes，不碰源工程。

用法:
    .venv/Scripts/python.exe tools/working_ratio_sweep.py plan          # 只打印参数表
    .venv/Scripts/python.exe tools/working_ratio_sweep.py run ACO|C12    # 跑一根管子的七次仿真
"""
import io
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.cst_wrapper import run_single_simulation  # noqa: E402
import aco_fr_transplant as A  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402
import generalization_layer2_12cav as G  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

MULTIPLES = (0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4)
TUBES = {
    "ACO": {"name": "ACO FR", "expected_freq": 2.54, "r_a": 16.9, "r_c": 6.0, "B": 0.35, "n": 3,
            "geometry": {"cathode_r": 6.0, "anode_in_r": 16.9, "anode_out_r": 34.0}, "objective": "效率", "unit_scale": 1.0},
    "C12": {"name": "12 腔", "expected_freq": 5.7875, "r_a": 21.0, "r_c": 11.0, "B": 0.54, "n": 6,
            "geometry": {"anode_cavity_r": 28.6, "anode_cavity_angle": 16.0, "cathode_r": 11.0, "slot_angle": 10.0, "slot_z2": 33.0, "plug_angle": 18.0},
            "objective": "效率 (%)", "unit_scale": 1.0},
}
LOG = ROOT / "tools" / "working_ratio_sweep.log"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def aco_setup():
    cfg, policy = A.aco_policy()
    return cfg, list(policy.targets.values()), {**cfg["env"], "task_id": "wr_aco", "jobName": "wr_aco", "requireFreshResults": True}, policy


def c12_setup():
    """用基准点 B 自己的配置和工程（original_coarse 版，anode_h 50、slot_z1 17）：B 在 500 kV 实测 52%，
    是 1.05 倍那档的参照。R2 用的是 wide_retune 版（48、15），几何不同，不用。"""
    configs = G.S.load_configs()
    cfg = configs[G.S.B]
    policy = ColdBO(cfg)
    return cfg, list(policy.targets.values()), {**cfg["env"], "task_id": "wr_c12", "jobName": "wr_c12", "requireFreshResults": True}, policy


SETUP = {"ACO": aco_setup, "C12": c12_setup}


def design_points(tube):
    """七档设计：完整参数字典 + 按预期频率算的阈值。"""
    cfg, targets, run_cfg, policy = SETUP[tube]()
    spec = TUBES[tube]
    if tube == "ACO":
        params = {**policy.fixed, **spec["geometry"]}
    else:
        params = policy.physical(policy.anchor)                       # B 的全部参数（含固定）
        params.update(spec["geometry"])
    v_bh = D.v_bh(spec["expected_freq"], spec["r_a"], spec["r_c"], spec["B"], spec["n"])
    v_next = D.v_bh(spec["expected_freq"], spec["r_a"], spec["r_c"], spec["B"], spec["n"] - 1)
    points = []
    for m in MULTIPLES:
        va = m * v_bh * 1e3
        va = round(va / 1e3) * 1e3                                    # 取整到 kV
        points.append({"multiple": m, "params": {**params, "Va": va}})
    return cfg, targets, run_cfg, points, v_bh, v_next


def plan():
    for tube in ("ACO", "C12"):
        cfg, _targets, _run_cfg, points, v_bh, v_next = design_points(tube)
        spec = TUBES[tube]
        print(f"== {spec['name']}：工程 {cfg['cstPath']}")
        print(f"   预期频率 {spec['expected_freq']} GHz，r_a {spec['r_a']}，r_c {spec['r_c']}，B {spec['B']} T，n {spec['n']}"
              f" → π 模阈值 {v_bh:.1f} kV；相邻模式（n-1）阈值 {v_next:.1f} kV，是 π 模的 {v_next / v_bh:.2f} 倍")
        print("   | 倍数 | Va kV |")
        for p in points:
            print(f"   | {p['multiple']:.1f} | {p['params']['Va'] / 1e3:.0f} |")
        print("   固定/几何参数:", {k: (round(v, 4) if isinstance(v, float) else v) for k, v in points[0]["params"].items()})


def run(tube):
    from cst.interface import DesignEnvironment
    cfg, targets, run_cfg, points, v_bh, v_next = design_points(tube)
    spec = TUBES[tube]
    out = ROOT / "backups" / "probes" / f"working_ratio_{tube}_{time.strftime('%Y%m%d_%H%M')}"
    out.mkdir(parents=True, exist_ok=True)
    source = Path(cfg["cstPath"])
    work = out / source.name
    shutil.copy2(source, work)
    log(f"{spec['name']}：阈值 {v_bh:.1f} kV，七档 {[round(p['params']['Va'] / 1e3) for p in points]} kV，副本 {work}")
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
        return "error" in raw and ("could not be started" in raw["error"] or "未进入求解状态" in raw["error"])

    def metric(raw, key):
        return next((v for k, v in raw.items() if k == key or k.startswith(key) or k.lower().startswith(key.lower())), None)

    results = []
    try:
        open_project()
        for k, point in enumerate(points):
            raw, seconds = None, 0.0
            for attempt in (1, 2):
                t0 = time.time()
                raw = run_single_simulation(holder["project"], point["params"], targets, run_cfg, str(work), holder["env"])
                seconds += time.time() - t0
                if not failed_start(raw):
                    break
                if attempt == 1:
                    waited = close_project()
                    log(f"  {point['params']['Va'] / 1e3:.0f} kV 求解器没能启动，关闭工程（等锁 {waited:.0f} s）后重开重试一次")
                    open_project()
            metrics = {key: v for key, v in raw.items() if not key.endswith("_curve")}
            eff = metric(raw, spec["objective"]) if "error" not in raw else None
            freq = metric(raw, "频率" if tube == "C12" else "频率") if "error" not in raw else None
            fluc = next((v for key, v in raw.items() if "效率" in key and "fluc_rel" in key), None)
            power = next((v for key, v in raw.items() if key.startswith("功率")), None)
            ratio_meas = (point["params"]["Va"] / 1e3 / D.v_bh(freq, spec["r_a"], spec["r_c"], spec["B"], spec["n"])) if (freq and eff is not None and eff >= 2) else None
            item = {"multiple": point["multiple"], "Va": point["params"]["Va"], "params": point["params"], "seconds": round(seconds, 1),
                    "metrics": metrics, "eff": eff, "freq": freq, "fluc": fluc, "power": power, "ratio_expected": point["multiple"],
                    "ratio_measured": ratio_meas, "error": raw.get("error")}
            results.append(item)
            with open(out / "result.json", "w", encoding="utf-8") as handle:
                json.dump(results, handle, ensure_ascii=False, indent=1)
            log(f"  {point['multiple']:.1f} 倍（{point['params']['Va'] / 1e3:.0f} kV）: 效率 {None if eff is None else round(eff, 2)}%，频率 {None if freq is None else round(freq, 4)} GHz，"
                f"功率 {None if power is None else round(power, 3)}，效率波动 {None if fluc is None else round(fluc, 3)}，"
                f"实测工作比 {None if ratio_meas is None else round(ratio_meas, 2)}，{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，本管停止")
                break
    finally:
        close_project()
    log(f"{spec['name']} 结束：{len(results)} 次，结果在 {out}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode == "plan":
        plan()
    elif mode == "run" and len(sys.argv) > 2 and sys.argv[2] in TUBES:
        run(sys.argv[2])
    else:
        sys.exit(__doc__)
    sys.stdout.flush()
    os._exit(0) if mode == "run" else None


if __name__ == "__main__":
    import os  # noqa: E402
    main()
