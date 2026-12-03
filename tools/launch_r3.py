"""三臂对比（12 腔宽框，seed 21，每臂 46 = 开局 15 + 搜索 28 + 复核 3），先验来源 = 无：三臂都不碰本管归档。

  A  纯 BO     混合开局 15 点（基准 + 10 拉丁超立方 + 4 联合扰动），无先验，无 LLM
  B  物理 BO   A + 可行前先验（常数门槛：Va ≥ 428 kV、阴极 ≥ 10.5 mm）。第一轮设计，降为参照行
  BP 物理混合  A + BO 能直接消费的知识：耦合工作比约束（按候选自己的阴极算，0.9–1.3，全程软惩罚）+ σ 下界（可行前）
               + 物理引导开局点 4 个 + 知识引导探索名额 5 个（每 5 个搜索步 1 个）。无 LLM
  C  完全体    BP 把后两项换成 LLM：LLM 开局 4 个设计 + LLM 名额 5 个（成绩单反馈，3 个候选取 1，不经 GP 裁决）。
               防火墙：只给管型节、三条手册规律、另外两根管的工作比统计、本次运行的基准点实测；不碰本管归档
三臂同种子，拉丁超立方的后 6 个点相同；R1、R2 只作参照。设计与审计见 reports/THREE_ARM_AUDIT_20261203.md、
B′ 的离线验证见 reports/BPRIME_OFFLINE_20261203.md。需要 v0.4.0 的引擎。

用法:
    .venv/Scripts/python.exe tools/launch_r3.py plan A|B|BP|C        # 打印配置和开局设计，不碰数据库
    .venv/Scripts/python.exe tools/launch_r3.py prepare A|B|BP|C     # 建任务（stopped）和空断点，备份任务库
    .venv/Scripts/python.exe tools/launch_r3.py relay A|B|BP|C       # 后台服务就绪后 resume，等 46 点跑完
    .venv/Scripts/python.exe tools/launch_r3.py status A|B|BP|C
"""
import io
import json
import shutil
import sqlite3
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402

SOURCE = "sim_9130437b5ad1"          # 宽框纯 BO 的配置：paramsList 里是宽框范围
SEED = 21
BUDGET, N_INIT = 46, 15
ARCHIVE = ROOT / "backups" / "bo_runs"
FREQ = "频率 (GHz)"
ARMS = ("A", "B", "BP", "C")
N_CAVITIES = 12

# B 臂的可行前先验：常数门槛，按公式和手册算，不用归档
V_BH_PI = v_bh(5.8, 21.0, 11.0, 0.54, 6)                 # kV，π 模（n = 6），基准阴极 11 mm、磁场 0.54 T、目标 5.8 GHz
VA_BELOW = round((0.9 * V_BH_PI * 1e3 - 390e3) / (610e3 - 390e3), 3)   # 宽框 Va [390, 610] kV
CATHODE_BELOW = round((0.50 * 21.0 - 8.0) / (14.0 - 8.0), 3)           # 手册 σ 下限 0.50 × 阳极内半径 21 mm；宽框阴极 [8, 14]
PRIORS = [{"name": "Va", "below": VA_BELOW, "multiplier": 0.1},
          {"name": "cathode_r", "below": CATHODE_BELOW, "multiplier": 0.1}]

# B′、C 的物理先验：工作比窗口 0.9–1.3 来自 10 腔和 ACO FR 的统计，阴极下限 10.5 mm 来自手册表 3.2（σ = 0.50 × 21 mm），
# 阈值公式的输入是固定参数（阳极内半径、磁场）和腔数。数字不按本管归档或今天的轨迹调
WORKING_RATIO = {"rA": 21.0, "b": 0.54, "n": N_CAVITIES, "low": 0.9, "high": 1.3, "multiplier": 0.1, "throughout": True}
PHYSICS = {"BP": {"workingRatio": WORKING_RATIO, "cathodeBelow": 0.50 * 21.0, "initPoints": 4,
                  "quota": {"count": 5, "every": 5, "proposer": "physics"}},
           "C": {"workingRatio": WORKING_RATIO, "cathodeBelow": 0.50 * 21.0, "initPoints": 0,
                 "quota": {"count": 5, "every": 5, "proposer": "llm"}}}

# C 臂的规律：只有手册的方向，不带任何实测数（本管归档的 L001–L008 一条都不给）
FIREWALL_LAWS = [
    ["H1", "耦合缝纵向长度增加 → 谐振频率下降【磁控管设计手册 p455】。幅度随腔体尺寸和工作点变，只能用方向，不能搬别处的幅度。"],
    ["H2", "阳极谐振腔尺寸加大（腔容增大）→ 谐振频率下降【磁控管设计手册 p.88】。小腔的每毫米斜率大、大腔的小，只能用方向。"],
    ["H3", "耦合缝几何决定隙缝模位置与模式间隔【磁控管设计手册第十二章 p455/p487】：缝参数不当引发模式竞争/边带；频谱 side_ratio 可作观测量。没有定量验证。"],
]
LLM_C = {"enabled": True, "thinking": "enabled", "precheck": False, "spaceAudit": False,
         "candidates": False, "useKb": False, "policyInterval": None, "report": False, "lawWriteback": False,
         "quota": {"effort": "high", "maxTokens": 65536, "timeout": 900},
         "warmStart": {"count": 4, "structure": "geometry", "archive": False, "afterBaseline": True,
                       "windowTubes": ["c10", "aco_fr"], "laws": json.loads(json.dumps(FIREWALL_LAWS))}}
NAMES = {"A": "三臂A 纯BO(混合开局,无先验,无LLM)", "B": "三臂B 物理BO(常数门槛先验,无LLM)",
         "BP": "三臂B′ 物理混合BO(工作比窗口+σ下限+物理开局点+知识名额,无LLM)",
         "C": "三臂C 完全体(B′+LLM开局+LLM名额,防火墙)"}


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)


def build_config(arm):
    if arm not in ARMS:
        raise SystemExit(f"臂只能是 {ARMS}")
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (SOURCE,)).fetchone()[0])
    db.close()
    cfg = json.loads(json.dumps(cfg))
    cfg["algo"]["nGen"] = BUDGET - N_INIT - 3                  # 28 个搜索点；复核 3 点
    cfg["algo"]["type"] = "BO-COLD"                           # 只用 GP
    bo = cfg["algo"]["bo"]
    bo["seed"], bo["pauseAfterSensitivity"] = SEED, False
    bo["initDesign"], bo["hybridRandom"] = "hybrid", N_INIT - 5
    bo.pop("lawAssist", None)
    bo.pop("stageAPriors", None)
    bo.pop("physics", None)
    bo["llmAssist"] = {"enabled": False, "lawWriteback": False}     # 对照试验期间不让任何一臂改写规律库
    if arm == "B":
        bo["stageAPriors"] = json.loads(json.dumps(PRIORS))
    if arm in PHYSICS:
        bo["physics"] = json.loads(json.dumps(PHYSICS[arm]))
    if arm == "C":
        bo["llmAssist"] = json.loads(json.dumps(LLM_C))
    cfg["taskName"] = f"{NAMES[arm]} 宽框 seed{SEED} 46次"
    return cfg


def policy_of(cfg):
    policy = ColdBO(cfg)
    assert len(policy.initial) == N_INIT and policy.max_calls == BUDGET, \
        f"开局 {len(policy.initial)} 点、预算 {policy.max_calls}，与预期 {N_INIT}/{BUDGET} 不符"
    return policy


def plan(arm):
    cfg = build_config(arm)
    policy = policy_of(cfg)
    physics, quota = policy.physics, policy.quota
    print(f"臂 {arm} | 任务名: {cfg['taskName']}")
    print(f"算法: {cfg['algo']['type']} | 开局 {len(policy.initial)} 点 | 搜索 {cfg['algo']['nGen']} | 复核 3 | 总预算 {policy.max_calls} | seed {SEED}")
    print(f"CST: {cfg['cstPath']}")
    if physics:
        wr = physics.get("workingRatio")
        print("工作比约束:", wr and {k: wr[k] for k in ("rA", "b", "n", "f0", "low", "high", "multiplier", "throughout")},
              "| σ 下界:", physics.get("cathodeBelow"), "| 物理开局点:", physics.get("initPoints"), "| 名额:", quota)
    print("可行前先验:", cfg["algo"]["bo"].get("stageAPriors"))
    print("LLM:", {k: v for k, v in cfg["algo"]["bo"]["llmAssist"].items() if k != "warmStart"},
          "| warmStart:", {k: (v if k != "laws" else [l[0] for l in v]) for k, v in cfg["algo"]["bo"]["llmAssist"].get("warmStart", {}).items()})
    if quota:
        print("名额步（搜索步序号 / 总序号）:", [f"{k * quota['every']}/{len(policy.initial) + k * quota['every']}" for k in range(1, quota["count"] + 1)])
    print("开局设计（C 臂的前 4 个铺开点运行时会被 LLM 设计顶替）:")
    for k, p in enumerate(policy.initial):
        physical = policy.physical(p["x"])
        mark = ""
        if physics.get("workingRatio"):
            mark = f"工作比 {policy.working_ratio_at(p['x']):.2f}{'，物理可行区' if policy.in_physics_region(p['x']) else ''}"
        print(f"  {k + 1:2d} {p['label']:14s} " + " ".join(f"{n}={physical[n]:.4g}" for n in policy.names) + (f" | {mark}" if mark else ""))


def ids_file(arm):
    return ROOT / "tools" / f"r3_task_{arm}.json"


def prepare(arm):
    from engine import task_bo
    if ids_file(arm).exists():
        raise SystemExit(f"{ids_file(arm).name} 已存在，不重复建任务；要重建请先处理它")
    cfg = build_config(arm)
    policy_of(cfg)
    backup = ROOT / "backups" / f"saea_data_backup_{time.strftime('%Y%m%d_%H%M')}_before_r3{arm}.db"
    shutil.copy2(ROOT / "saea_data.db", backup)
    task_id = f"sim_{uuid.uuid4().hex[:12]}"
    db = sqlite3.connect(str(ROOT / "saea_data.db"))
    db.execute("INSERT INTO tasks (id, name, cst_path, config_json, status) VALUES (?,?,?,?,?)",
               (task_id, cfg["taskName"], cfg["cstPath"], json.dumps(cfg, ensure_ascii=False), "stopped"))
    db.commit()
    db.close()
    task_bo._load_state(task_id, ColdBO(cfg))                 # 空断点：resume 接口要求断点存在
    ids_file(arm).write_text(json.dumps({"task_id": task_id, "arm": arm, "seed": SEED, "source": SOURCE},
                                         ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"臂 {arm} 任务已创建: {task_id}（状态 stopped，空断点）| 任务库备份: {backup.name}")
    print(f"  预算 {BUDGET} = 开局 {N_INIT} + 搜索 {cfg['algo']['nGen']} + 复核 3")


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
    best, rows = None, []
    for r in state["records"]:
        c = r.get("constraints") or {}
        if r.get("feasible"):
            best = r["objective"] if best is None else max(best, r["objective"])
        power = "" if r.get("objective") is None else "%.3f GW" % r["objective"]
        quota = " 名额" if r.get("quota") else ""
        rows.append("  %2d %-12s %-14s %-10s 功率 %s 频率 %s 最佳 %s %.0fs%s" % (
            r["index"], r.get("phase", ""), str(r.get("label")), r.get("status", ""), power, c.get(FREQ),
            "" if best is None else "%.3f" % best, r.get("seconds") or 0, quota))
    return chr(10).join(rows)


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3)
        return True
    except Exception:  # noqa: BLE001
        return False


def relay(arm, max_hours=8):
    info = json.loads(ids_file(arm).read_text(encoding="utf-8"))
    task_id = info["task_id"]
    if records_of(task_id) is None:
        raise SystemExit("没有断点，先跑 prepare")
    if not backend_up():
        raise SystemExit("后台服务未就绪。启动: .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000")
    log(f"[臂 {arm}] resume {task_id}，从第 {len(records_of(task_id)['records']) + 1} 点继续")
    req = urllib.request.Request(f"http://127.0.0.1:8000/api/resume_optimization/{task_id}", method="POST")
    with urllib.request.urlopen(req, timeout=300) as resp:
        log(f"[臂 {arm}] resume HTTP {resp.status}: {resp.read().decode('utf-8')[:200]}")
    started, next_log = time.time(), time.time()
    while time.time() - started < max_hours * 3600:
        status = task_status(task_id)
        state = records_of(task_id)
        n = 0 if state is None else len(state["records"])
        if status in ("completed", "error", "stopped") and time.time() - started > 120:
            log(f"[臂 {arm}] 终态 {status}，共 {n}/{BUDGET} 点")
            break
        if time.time() >= next_log:
            feasible = [r for r in (state or {}).get("records", []) if r.get("feasible")]
            log(f"[臂 {arm}] 进行中 {n}/{BUDGET} 点 | 可行点 {len(feasible)} | 最佳 {max((r['objective'] for r in feasible), default=None)}")
            next_log += 1800
        time.sleep(60)
    else:
        log(f"[臂 {arm}] 等待超时")
    summary = ARCHIVE / task_id / "summary.json"
    if summary.exists():
        print(describe({"records": json.load(open(summary, encoding="utf-8"))["records"]}))


def status(arm):
    task_id = json.loads(ids_file(arm).read_text(encoding="utf-8"))["task_id"]
    state = records_of(task_id)
    print(f"臂 {arm} 任务 {task_id} 状态 {task_status(task_id)}")
    print(describe(state) if state else "无断点")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    arm = sys.argv[2].upper() if len(sys.argv) > 2 else "A"
    {"plan": plan, "prepare": prepare, "relay": relay, "status": status}.get(mode, lambda *_: sys.exit(__doc__))(arm)
