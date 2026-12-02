"""对照 R2：宽参数框 + 混合优化策略（一次运行），与 R1（宽框、铺开初始化的纯 GP 普通 BO）对比。

混合策略的组成，每一条都来自宽框上代理模型的验证（MATLAB 报告第十九节 19.5 节）：
  1. 开局 15 点 = 基准点 + 10 个铺开点（其中 4 个换成 LLM 的开局建议点）+ 4 个基准点附近的联合扰动点。
     没有轴向点，所以搜索阶段没有核先验和梯度方向，只有联合扰动给出的方向。
  2. 还没有可行点时，电压（归一化）低于 0.4（约 478 kV）的候选分数乘 0.1。来源：归档里可行设计的电压
     都不低于 450–480 kV；这是有界先验，放错时代价很小。
  3. LLM 只在开局前出手一次：结合规律库、基准点的实测响应和归档里基准点处的轴向灵敏度，给出 4 个它认为
     能同时满足全部约束的设计。LLM 不可用、回答解析不了或全部越界时，按纯铺开开局跑。
不放进去的：策略调度、趋势均值、长度尺度下限、用历史运行做先验。

与 R1 相同：宽框范围、目标与约束、算法类型 BO-COLD（纯 GP）、seed 21、预算 46。
不同：R1 的开局是 19 个铺开点（搜索 24 + 复核 3），R2 的开局是 15 点（搜索 28 + 复核 3）。

用法:
    .venv/Scripts/python.exe tools/launch_r2.py plan       # 打印配置、开局设计和给 LLM 的实测信息，不碰数据库
    .venv/Scripts/python.exe tools/launch_r2.py prepare    # 建任务（状态 stopped）和空断点，备份任务库
    .venv/Scripts/python.exe tools/launch_r2.py relay      # 后台服务就绪后 resume，等 46 点跑完
    .venv/Scripts/python.exe tools/launch_r2.py status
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

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402

SOURCE = "sim_9130437b5ad1"          # 上次宽框纯 BO：paramsList 里是宽框范围
SENS_SOURCE = "sim_fa0e460ce7ab"     # 基准点处的 19 点轴向敏感度实验（窄框坐标），只取灵敏度和基准点响应作先验
SEED = 21
BUDGET, N_INIT = 46, 15
IDS_FILE = ROOT / "tools" / "r2_task_id.json"
RELAY_LOG = ROOT / "tools" / "r2_relay.log"
ARCHIVE = ROOT / "backups" / "bo_runs"
FREQ, POWER = "频率 (GHz)", "功率 (GW)"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(RELAY_LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def sensitivity_context():
    """给 LLM 的实测信息：基准点的响应，以及基准点处 ±10% 的轴向灵敏度（每个变量单独变化）。"""
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    old_cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (SENS_SOURCE,)).fetchone()[0])
    db.close()
    old = ColdBO(old_cfg)
    records = json.load(open(ARCHIVE / SENS_SOURCE / "summary.json", encoding="utf-8"))["records"][:19]
    base = records[0]
    lines = [f"基准点（各变量取基准值）实测："
             f"频率 {base['constraints'][FREQ]:.3f} GHz，功率 {base['objective']:.3f} GW，"
             f"效率波动 {base['constraints']['效率 (%)_fluc_rel']:.3f}，功率波动 {base['constraints']['功率 (GW)_fluc_rel']:.3f}。"
             "它在目标带下方。",
             "基准点处的轴向灵敏度（每个变量单独 ±10% 窄框量程，其余变量不动；数值是每单位变化引起的频率和功率变化）："]
    freq_grad, freq_known = old._sensitivities(records, FREQ)
    power_grad, power_known = old._sensitivities(records, POWER)
    anchor = old.physical(old.anchor)
    units = {"anode_cavity_r": ("mm", 1.0), "anode_cavity_angle": ("度", 1.0), "cathode_r": ("mm", 1.0),
             "slot_angle": ("度", 1.0), "slot_z2": ("mm", 1.0), "plug_angle": ("度", 1.0), "Va": ("kV", 1000.0)}
    for i, name in enumerate(old.names):
        unit, factor = units.get(name, ("单位", 1.0))
        per_unit = old.width[i] / factor
        f = f"{freq_grad[i] / per_unit:+.4g} GHz/{unit}" if name in freq_known else "无"
        p = f"{power_grad[i] / per_unit:+.4g} GW/{unit}" if name in power_known else "无"
        lines.append(f"  - {name}（基准 {anchor[name] / factor:g} {unit}）: 频率 {f}，功率 {p}")
    lines.append("这些灵敏度只在基准点附近 ±10% 成立，离基准点越远越不可靠。")
    return "\n".join(lines)


def build_config():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (SOURCE,)).fetchone()[0])
    db.close()
    cfg = json.loads(json.dumps(cfg))
    cfg["algo"]["nGen"] = BUDGET - N_INIT - 3                  # 28 个搜索点；复核 3 点
    cfg["algo"]["type"] = "BO-COLD"                           # 只用 GP
    bo = cfg["algo"]["bo"]
    bo["seed"], bo["pauseAfterSensitivity"] = SEED, False
    bo["initDesign"], bo["hybridRandom"] = "hybrid", N_INIT - 5
    bo["stageAPriors"] = [{"name": "Va", "below": 0.4, "multiplier": 0.1}]
    bo["llmAssist"] = {"enabled": True, "thinking": "enabled", "precheck": False, "spaceAudit": False,
                       "candidates": False, "useKb": False, "policyInterval": None, "report": False,
                       "warmStart": {"count": 4, "thinking": "enabled", "context": sensitivity_context()}}
    bo.pop("lawAssist", None)
    cfg["taskName"] = f"对照R2 宽框混合策略(混合开局+电压先验+LLM开局建议) 纯GP seed{SEED}"
    return cfg


def policy_of(cfg):
    policy = ColdBO(cfg)
    assert len(policy.initial) == N_INIT and policy.max_calls == BUDGET, \
        f"开局 {len(policy.initial)} 点、预算 {policy.max_calls}，与预期 {N_INIT}/{BUDGET} 不符"
    return policy


def plan():
    cfg = build_config()
    policy = policy_of(cfg)
    print(f"任务名: {cfg['taskName']}")
    print(f"算法: {cfg['algo']['type']} | 开局 {len(policy.initial)} 点 | 搜索 {cfg['algo']['nGen']} | 复核 3 | 总预算 {policy.max_calls}")
    print(f"CST: {cfg['cstPath']}")
    print("可行前先验:", cfg["algo"]["bo"]["stageAPriors"], "（Va 归一化 0.4 =",
          f"{policy.low[policy.names.index('Va')] + 0.4 * policy.width[policy.names.index('Va')]:.0f} V）")
    print("开局设计（LLM 建议点在运行时决定，这里显示它们会被替换掉的铺开点）:")
    for k, p in enumerate(policy.initial):
        physical = policy.physical(p["x"])
        print(f"  {k + 1:2d} {p['label']:12s} " + " ".join(f"{n}={physical[n]:.4g}" for n in policy.names))
    print("\n给 LLM 的实测信息:\n" + cfg["algo"]["bo"]["llmAssist"]["warmStart"]["context"])
    from engine.llm_advisor import LLMAdvisor
    advisor = LLMAdvisor()
    print(f"\nLLM 可用: {advisor.available}，模型: {advisor.model}，备用: {advisor.fallback_models}")
    from engine import llm_hooks
    print("\n提示词长度:", len(llm_hooks.warm_start_prompt(policy, cfg["algo"]["bo"]["llmAssist"]["warmStart"])), "字")


def prepare():
    from engine import task_bo
    if IDS_FILE.exists():
        raise SystemExit(f"{IDS_FILE.name} 已存在，不重复建任务；要重建请先处理它")
    cfg = build_config()
    policy = policy_of(cfg)
    backup = ROOT / "backups" / f"saea_data_backup_{time.strftime('%Y%m%d_%H%M')}_before_r2.db"
    shutil.copy2(ROOT / "saea_data.db", backup)
    task_id = f"sim_{uuid.uuid4().hex[:12]}"
    db = sqlite3.connect(str(ROOT / "saea_data.db"))
    db.execute("INSERT INTO tasks (id, name, cst_path, config_json, status) VALUES (?,?,?,?,?)",
               (task_id, cfg["taskName"], cfg["cstPath"], json.dumps(cfg, ensure_ascii=False), "stopped"))
    db.commit()
    db.close()
    task_bo._load_state(task_id, ColdBO(cfg))                 # 空断点：resume 接口要求断点存在
    IDS_FILE.write_text(json.dumps({"task_id": task_id, "seed": SEED, "source": SOURCE}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"任务已创建: {task_id}（状态 stopped，空断点）| 任务库备份: {backup.name}")
    print(f"  预算 {BUDGET} = 开局 {N_INIT}（基准 + 10 铺开（含 4 个 LLM 建议点）+ 4 联合扰动）+ 搜索 {cfg['algo']['nGen']} + 复核 3")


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
    best = None
    rows = []
    for r in state["records"]:
        c = r.get("constraints") or {}
        if r.get("feasible"):
            best = r["objective"] if best is None else max(best, r["objective"])
        power = "" if r.get("objective") is None else "%.3f GW" % r["objective"]
        rows.append("  %2d %-12s %-12s %-10s 功率 %s 频率 %s 最佳 %s %.0fs" % (
            r["index"], r.get("phase", ""), str(r.get("label")), r.get("status", ""), power, c.get(FREQ),
            "" if best is None else "%.3f" % best, r.get("seconds") or 0))
    return chr(10).join(rows)


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3)
        return True
    except Exception:  # noqa: BLE001
        return False


def relay(max_hours=7):
    task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
    if records_of(task_id) is None:
        raise SystemExit("没有断点，先跑 prepare")
    if not backend_up():
        raise SystemExit("后台服务未就绪。启动: .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000")
    log(f"resume {task_id}，从第 {len(records_of(task_id)['records']) + 1} 点继续")
    req = urllib.request.Request(f"http://127.0.0.1:8000/api/resume_optimization/{task_id}", method="POST")
    with urllib.request.urlopen(req, timeout=300) as resp:
        log(f"resume HTTP {resp.status}: {resp.read().decode('utf-8')[:200]}")
    started, next_log = time.time(), time.time()
    while time.time() - started < max_hours * 3600:
        status = task_status(task_id)
        state = records_of(task_id)
        n = 0 if state is None else len(state["records"])
        if status in ("completed", "error", "stopped") and time.time() - started > 120:
            log(f"终态 {status}，共 {n}/{BUDGET} 点")
            break
        if time.time() >= next_log:
            feasible = [r for r in (state or {}).get("records", []) if r.get("feasible")]
            log(f"进行中 {n}/{BUDGET} 点 | 可行点 {len(feasible)} | 最佳 {max((r['objective'] for r in feasible), default=None)}")
            next_log += 1800
        time.sleep(60)
    else:
        log("等待超时")
    summary = ARCHIVE / task_id / "summary.json"
    if summary.exists():
        state = {"records": json.load(open(summary, encoding="utf-8"))["records"]}
        print(describe(state))


def status():
    task_id = json.loads(IDS_FILE.read_text(encoding="utf-8"))["task_id"]
    state = records_of(task_id)
    print(f"任务 {task_id} 状态 {task_status(task_id)}")
    print(describe(state) if state else "无断点")


def warmtest():
    """单独试一次 LLM 开局建议调用（不建任务、不开 CST），确认能拿到可解析的设计。"""
    from engine import llm_hooks
    from engine.llm_advisor import LLMAdvisor
    cfg = build_config()
    policy = ColdBO(cfg)
    warm_cfg = cfg["algo"]["bo"]["llmAssist"]["warmStart"]
    advisor = LLMAdvisor()
    started = time.time()
    result = advisor.ask(llm_hooks.WARM_START_SYSTEM, llm_hooks.warm_start_prompt(policy, warm_cfg),
                         thinking=warm_cfg["thinking"], max_tokens=32768, timeout=300, retries=1,
                         tag="warm_start_test", want_json=True)
    print(f"耗时 {time.time() - started:.0f} s")
    if not result:
        print("调用失败或 JSON 解析失败")
        return
    print("模型:", result["meta"]["model"], "| 用量:", result["meta"]["usage"])
    print("回复:", result["text"][:3000])
    points = llm_hooks.parse_warm_designs(policy, result["json"])
    print(f"可用的开局建议点 {len(points)} 个:")
    for x in points:
        physical = policy.physical(x)
        print("  " + " ".join(f"{n}={physical[n]:.4g}" for n in policy.names))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    {"plan": plan, "prepare": prepare, "relay": relay, "status": status, "warmtest": warmtest}.get(
        mode, lambda: sys.exit(__doc__))()
