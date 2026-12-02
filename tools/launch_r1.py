"""对照 R1：宽参数框 + 铺开初始化的普通 BO（纯 GP，无 LLM，无耦合敏感度），预算 46 点。

目的：真实器件上还没有跑过"铺开初始化的普通 BO"，它是新流程的对照基线（见
reports/BO_SURVEY_SYNTHESIS_20261130.md 第 8 节、MATLAB 报告第 18 节）。

做法（不改引擎源码）：
  - 配置沿用上次宽框纯 BO 任务 sim_9130437b5ad1 的参数范围、目标和环境，nGen 改为 24，
    算法类型改为 BO-COLD（只用 GP，不带在线网络），LLM 全关。
  - 初始设计 19 点 = 基准点 + 18 个宽框拉丁超立方点。引擎的初始点列表是内存里的属性
    （ColdBO._initial），init 阶段在本进程里把它换成这 19 个点，再调用引擎自己的
    execute_cold_bo：每点一次 CST，结果由引擎写入任务库和断点。到第 19 点自动停。
  - 之后由后台服务 resume：它新建的 ColdBO 看到断点里已有 19 条记录，直接进入搜索阶段
    （24 点）和复核（3 点）。铺开点没有 axis / pair 标记，所以搜索阶段没有核先验、
    没有方向候选，只有覆盖候选加约束 EI，即普通 BO。

用法:
    .venv/Scripts/python.exe tools/launch_r1.py plan       # 只打印配置和 19 个点，不碰数据库和 CST
    .venv/Scripts/python.exe tools/launch_r1.py prepare    # 建任务（状态 stopped）并备份任务库
    .venv/Scripts/python.exe tools/launch_r1.py init       # 跑前 19 点（约 85 分钟），可中断后续跑
    .venv/Scripts/python.exe tools/launch_r1.py relay      # 后台服务就绪后 resume，等搜索和复核跑完
    .venv/Scripts/python.exe tools/launch_r1.py status     # 打印断点里每个点的结果
"""
import json
import shutil
import sqlite3
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from scipy.stats import qmc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402

SOURCE = "sim_9130437b5ad1"          # 上次宽框纯 BO：paramsList 里是宽框范围
SEED = 21
BUDGET, N_INIT, N_LHS = 46, 19, 18
IDS_FILE = ROOT / "tools" / "r1_task_id.json"
INIT_LOG = ROOT / "tools" / "r1_init.log"
RELAY_LOG = ROOT / "tools" / "r1_relay.log"
STOP_FLAG = ROOT / "tools" / "r1_stop.flag"
ARCHIVE = ROOT / "backups" / "bo_runs"


def log(path, msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def build_config():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (SOURCE,)).fetchone()[0])
    db.close()
    cfg = json.loads(json.dumps(cfg))
    cfg["algo"]["nGen"] = BUDGET - N_INIT - 3                 # 24 个搜索点；复核 3 点
    cfg["algo"]["type"] = "BO-COLD"                           # 只用 GP
    bo = cfg["algo"]["bo"]
    bo["seed"], bo["pauseAfterSensitivity"] = SEED, False
    bo["llmAssist"] = {"enabled": False, "thinking": "disabled", "precheck": False, "spaceAudit": False,
                       "candidates": False, "useKb": False, "policyInterval": None, "report": False}
    bo.pop("lawAssist", None)
    cfg["taskName"] = f"对照R1 宽框铺开初始化普通BO 纯GP seed{SEED}"
    return cfg


def design(policy):
    """基准点 + N_LHS 个宽框拉丁超立方点；与引擎自己的初始点同一数据结构。"""
    sampler = qmc.LatinHypercube(d=len(policy.names), scramble=True, seed=SEED)
    unit = sampler.random(N_LHS)
    points = [policy._point(policy.anchor, "baseline", "基准")]
    for k, u in enumerate(unit, start=1):
        x = policy._snap(np.asarray(u, dtype=float))
        assert np.all(x >= 0) and np.all(x <= 1), "铺开点超出参数框"
        points.append(policy._point(x, "sensitivity", f"铺开初始 {k}"))
    keys = [policy._point_key(p["x"]) for p in points]
    assert len(set(keys)) == N_INIT, "初始点有重复"
    return points


def load_policy(task_id=None):
    cfg = build_config()
    if task_id is None:
        task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
        db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
        cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()[0])
        db.close()
    policy = ColdBO(cfg)
    engine_init = policy.initial                                   # 引擎自己的轴向初始设计，只用来数点数
    assert len(engine_init) == N_INIT and policy.max_calls == BUDGET, \
        f"引擎初始点 {len(engine_init)} 个、预算 {policy.max_calls}，与预期 {N_INIT}/{BUDGET} 不符"
    return policy, cfg


def plan():
    policy, cfg = load_policy(task_id="plan")
    points = design(policy)
    names = policy.names
    print(f"任务名: {cfg['taskName']}")
    print(f"算法: {cfg['algo']['type']} | 搜索 {cfg['algo']['nGen']} 点 | 复核 {policy.confirm_calls} 点 | 总预算 {policy.max_calls}")
    print(f"CST: {cfg['cstPath']}")
    print("变量范围（宽框）与基准点（归一化）:")
    for i, name in enumerate(names):
        print(f"  {name:20s} [{policy.low[i]:g}, {policy.high[i]:g}]  基准 {policy.anchor[i]:.4f}")
    print("约束:")
    for b in policy.limits:
        print(f"  {b.metric:28s} [{b.low}, {b.high}]  必需={getattr(b, 'required_for_objective', None)}")
    print("初始设计 19 点（物理值）:")
    for k, p in enumerate(points):
        physical = policy.physical(p["x"])
        row = " ".join(f"{name}={physical[name]:g}" for name in names)
        print(f"  {k + 1:2d} {p['label']:10s} x={np.round(p['x'], 3).tolist()} | {row}")
    # 搜索阶段会不会带出方向候选：用哑数据走一遍引擎的方向函数和核先验函数
    dummy = [{**p, "feasible": False, "objective": None, "metrics": {name: 0.5 for name in policy.targets},
              "constraints": {b.metric: 0.5 for b in policy.limits}} for p in points]
    print("用铺开点时引擎的搜索方向数:", len(policy._directions(dummy)), "| 核先验:", policy._kernel_prior(dummy))
    spread = np.array([p["x"] for p in points[1:]])
    print(f"铺开点每一维的最小值 {np.round(spread.min(axis=0), 3).tolist()}，最大值 {np.round(spread.max(axis=0), 3).tolist()}")


def prepare():
    if IDS_FILE.exists():
        raise SystemExit(f"{IDS_FILE.name} 已存在，不重复建任务；要重建请先处理它")
    policy, cfg = load_policy(task_id="plan")
    design(policy)
    backup = ROOT / "backups" / f"saea_data_backup_{time.strftime('%Y%m%d_%H%M')}_before_r1.db"
    shutil.copy2(ROOT / "saea_data.db", backup)
    task_id = f"sim_{uuid.uuid4().hex[:12]}"
    db = sqlite3.connect(str(ROOT / "saea_data.db"))
    db.execute("INSERT INTO tasks (id, name, cst_path, config_json, status) VALUES (?,?,?,?,?)",
               (task_id, cfg["taskName"], cfg["cstPath"], json.dumps(cfg, ensure_ascii=False), "stopped"))
    db.commit()
    db.close()
    IDS_FILE.write_text(json.dumps({"task_id": task_id, "seed": SEED, "source": SOURCE}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"任务已创建: {task_id}（状态 stopped）| 任务库备份: {backup.name}")
    print(f"  预算 {BUDGET} 点 = 初始 {N_INIT}（基准 + {N_LHS} 拉丁超立方）+ 搜索 {cfg['algo']['nGen']} + 复核 3")


def set_status(task_id, status):
    db = sqlite3.connect(str(ROOT / "saea_data.db"))
    db.execute("UPDATE tasks SET status=? WHERE id=?", (status, task_id))
    db.commit()
    db.close()


def connect():
    return sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)


def task_status(task_id):
    db = connect()
    row = db.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    db.close()
    return row[0] if row else "missing"


def records_of(task_id):
    db = connect()
    row = db.execute("SELECT state_json FROM checkpoints WHERE task_id=?", (task_id,)).fetchone()
    db.close()
    return json.loads(row[0])["bo_state"] if row else None


def describe(state):
    rows = []
    for r in state["records"]:
        c = r.get("constraints") or {}
        power = r.get("objective")
        rows.append(f"  {r['index']:2d} {r.get('phase', ''):12s} {r.get('label', ''):10s} {r.get('status', ''):10s} "
                    f"功率 {'' if power is None else f'{power:.3f} GW'} 频率 {c.get('频率 (GHz)')} "
                    f"可行={r.get('feasible')} {r.get('seconds', 0):.0f}s")
    return "\n".join(rows)


def init():
    import shutil as _shutil
    from engine import task_bo
    from engine.task_bo import ARCHIVE_ROOT, _load_state, execute_cold_bo
    from engine.cst_wrapper import run_single_simulation

    task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
    policy, cfg = load_policy(task_id)
    policy._initial = design(policy)                             # 本进程内的初始设计换成铺开设计
    state = _load_state(task_id, policy)
    done = len(state["records"])
    if task_status(task_id) == "running":
        raise SystemExit("任务状态是 running：先确认没有别的进程在跑它")
    if done >= N_INIT:
        print(f"初始阶段已完成（{done} 点），不用再跑")
        print(describe(state))
        return
    log(INIT_LOG, f"初始阶段开始: {task_id} | 已有 {done} 点，本次跑 {N_INIT - done} 点 | seed {SEED}")

    from cst.interface import DesignEnvironment
    source = Path(cfg["cstPath"])
    folder = ARCHIVE_ROOT / task_id
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / source.name
    if not work.exists():
        partial = work.with_suffix(".copying")
        _shutil.copy2(source, partial)
        partial.replace(work)
    env = DesignEnvironment.new()
    env.set_quiet_mode(True)
    project = env.open_project(str(work))
    run_cfg = {**cfg["env"], "task_id": task_id, "jobName": task_id, "requireFreshResults": True}
    if policy.parameter_decimals is not None:
        names = [*policy.names, "slot_z1"] if policy.centered_slot else policy.names
        run_cfg["parameterPrecision"] = dict.fromkeys(names, policy.parameter_decimals)

    def evaluate(parameters):
        return run_single_simulation(project, parameters, list(policy.targets.values()), run_cfg, str(work), env)

    def emit(payload):
        if payload.get("type") == "progress":
            metrics = (payload.get("batch_logs") or [{}])[0].get("metrics") or {}
            power = metrics.get("功率 (GW)")
            freq = metrics.get("频率 (GHz)")
            log(INIT_LOG, f"{payload['message']} | 功率 {power} 频率 {freq} | 耗时 {payload['telemetry'].get('仿真耗时 (s)')} s")

    def is_stopping():
        return STOP_FLAG.exists() or len(state["records"]) >= N_INIT

    set_status(task_id, "running")
    status, error = "stopped", None
    try:
        execute_cold_bo(task_id, policy, state, evaluate, emit, is_stopping)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        log(INIT_LOG, f"初始阶段中断: {error}")
        status = "error" if "CST 连续两次求解失败" in str(exc) else "stopped"
    finally:
        for resource in (project, env):
            try:
                resource.close()
            except Exception:  # noqa: BLE001
                pass
        set_status(task_id, status)
    final = records_of(task_id)
    log(INIT_LOG, f"初始阶段结束: 状态 {status}，断点 {len(final['records'])} 点" + (f" | 错误 {error}" if error else ""))
    print(describe(final))


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3)
        return True
    except Exception:  # noqa: BLE001
        return False


def relay(max_hours=6):
    task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
    state = records_of(task_id)
    if state is None or len(state["records"]) < N_INIT:
        raise SystemExit(f"初始阶段还没完成（{0 if state is None else len(state['records'])}/{N_INIT}），先跑 init")
    if not backend_up():
        raise SystemExit("后台服务未就绪。启动: .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000")
    log(RELAY_LOG, f"resume {task_id}，从第 {len(state['records']) + 1} 点继续")
    req = urllib.request.Request(f"http://127.0.0.1:8000/api/resume_optimization/{task_id}", method="POST")
    with urllib.request.urlopen(req, timeout=300) as resp:
        log(RELAY_LOG, f"resume HTTP {resp.status}: {resp.read().decode('utf-8')[:200]}")
    started, next_log = time.time(), time.time()
    while time.time() - started < max_hours * 3600:
        status = task_status(task_id)
        n = len(records_of(task_id)["records"])
        if status in ("completed", "error", "stopped"):
            log(RELAY_LOG, f"终态 {status}，共 {n}/{BUDGET} 点")
            break
        if time.time() >= next_log:
            state = records_of(task_id)
            feasible = [r for r in state["records"] if r.get("feasible")]
            best = max((r["objective"] for r in feasible), default=None)
            log(RELAY_LOG, f"进行中 {n}/{BUDGET} 点 | 可行点 {len(feasible)} | 最佳 {best}")
            next_log += 1800
        time.sleep(60)
    else:
        log(RELAY_LOG, "等待超时")
    print(describe(records_of(task_id)))


def status():
    task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
    state = records_of(task_id)
    print(f"任务 {task_id} 状态 {task_status(task_id)}")
    print(describe(state) if state else "无断点")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode == "plan":
        plan()
    elif mode == "prepare":
        prepare()
    elif mode == "init":
        init()
    elif mode == "relay":
        relay()
    elif mode == "status":
        status()
    else:
        sys.exit(__doc__)
