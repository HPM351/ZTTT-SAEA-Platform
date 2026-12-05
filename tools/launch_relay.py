"""接力验证（12-04，用户批准）：把已有运行的前 N 个点原样装回引擎状态，从中间接着跑，只仿真后面的点，
验证引擎里默认关着的两个信赖域修法（死点不当中心 deadCenters、挑战者 challengers）。

状态怎么装回：原任务跑完后断点已删，只有 backups/bo_runs/<任务>/summary.json 的逐点记录。这里用引擎自己的
observe → score_predictors → train_online 把前 N 个记录按任务运行器的顺序重放一遍（开关全关），每走完一个搜索步，
核对引擎此刻的半径、重启标志和原记录里存着的下一步半径——对不上就中止，不写任何东西。
续跑配置 = 原任务的 config_json + 信赖域开关 + 搜索步封顶（已走的 + 上限）+ 复算 0。

四个测试（源任务 → 装回几个点 → 接着跑几步 → 验证什么）:
    B   sim_063c3f9c85cd  32 → 11  挑战者（已有可行点；原轨迹后半程最佳 1.518 GW）
    C   sim_fb8036800c63  30 → 13  挑战者 + LLM 名额照旧（原轨迹后半程最佳 1.416 GW）
    BP  sim_5543529085ec  15 → 10  死点不当中心（原轨迹 10 个搜索步全死；开局 15 个点里 8 个活着但离带都在 0.14 GHz 以上，
                                 中心是带内噪声频率的死点 #3）
    A   sim_5ed73d56b731  17 →  5  死点不当中心（原轨迹第 3 步起中心是死点 #17，第 3、4 步又死，第 5 步才可行）
窗口由 tools/relay_preview.py 定：在原轨迹上每一步问开关打开的引擎会选什么，窗口从“第一次选不同的点”起。
A 的前两个搜索步开关不改变选择（中心本来就是活点），装回去等于重跑，所以从第 17 点起。
R1 撤掉：整条搜索轨迹上开关打开后的中心步步相同，前 7 步选的点也和原记录相同，接力只是重跑。

12-04 晚加的（每个测试自带开关 bo，下面四个老的照旧是信赖域开关）:
    B20 sim_063c3f9c85cd  20 → 12  模块 1：拉进带 + 救活（还没有可行点；#20 活着、5.708、离下缘 0.012，原轨迹又走了 12 步才首次可行）
    C30 sim_fb8036800c63  30 → 13  模块 2：锁频投影（已有可行点；半径 0.0875 时 516 个候选里 435 个被预测出带），LLM 名额照旧

用法:
    .venv/Scripts/python.exe tools/launch_relay.py check B|C|BP|A|B20|C30       # 只重放并核对，再打印续跑配置，不写任何东西
    .venv/Scripts/python.exe tools/launch_relay.py prepare B|C|BP|A|B20|C30     # 备份任务库、建任务（stopped）和装回的断点
    .venv/Scripts/python.exe tools/launch_relay.py relay B|C|BP|A|B20|C30       # 后台服务就绪后 resume，跑到终态并打印对比
    .venv/Scripts/python.exe tools/launch_relay.py run B|C|BP|A|B20|C30         = prepare（已建则跳过）+ relay
    .venv/Scripts/python.exe tools/launch_relay.py chain B C BP A                # 依次 run，前一个跑到终态才起下一个
    .venv/Scripts/python.exe tools/launch_relay.py report B|C|BP|A|B20|C30      # 新旧轨迹同一区间的对比，追加到 reports/RELAY_STEP1_20261204.md
"""
import copy
import io
import json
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

ARCHIVE = ROOT / "backups" / "bo_runs"
REPORT = ROOT / "reports" / "RELAY_STEP1_20261204.md"
FREQ = "频率 (GHz)"
TRUST = {"deadCenters": True, "challengers": True}
TESTS = {
    "B": dict(source="sim_063c3f9c85cd", name="三臂B", after=32, cap=11, what="挑战者", bo={"trust": TRUST}),
    "C": dict(source="sim_fb8036800c63", name="三臂C", after=30, cap=13, what="挑战者，LLM 名额照旧", bo={"trust": TRUST}),
    "BP": dict(source="sim_5543529085ec", name="三臂B′", after=15, cap=10, what="死点不当中心", bo={"trust": TRUST}),
    "A": dict(source="sim_5ed73d56b731", name="三臂A", after=17, cap=5, what="死点不当中心", bo={"trust": TRUST}),
    "B20": dict(source="sim_063c3f9c85cd", name="三臂B", after=20, cap=12, what="模块 1：拉进带 + 救活",
                bo={"band": {"pullIn": True, "rescue": True, "cavities": 12}}),
    "C30": dict(source="sim_fb8036800c63", name="三臂C", after=30, cap=13, what="模块 2：锁频投影，LLM 名额照旧",
                bo={"lock": {"margin": 0.02}}),
}
MARKS = {"feasible": "行", "unstable": "波", "outside": "外", "dead": "·", "error": "×"}


def log(msg):
    print(f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}", flush=True)


def ids_file(key):
    return ROOT / "tools" / f"relay_task_{key}.json"


def connect():
    return sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)


def source_of(key):
    """原任务的配置和归档的逐点记录。"""
    db = connect()
    row = db.execute("SELECT config_json FROM tasks WHERE id=?", (TESTS[key]["source"],)).fetchone()
    db.close()
    summary = json.loads((ARCHIVE / TESTS[key]["source"] / "summary.json").read_text(encoding="utf-8"))
    return json.loads(row[0]), summary


def replay(policy, records, n):
    """把前 n 个记录按任务运行器的顺序走一遍（开关全关），返回 (状态, 核对过的步数, 对不上的列表)。"""
    state = policy.new_state()
    state["warm_done"] = True
    checks, mismatches = 0, []
    for i, r in enumerate(records[:n]):
        raw = {"error": r["error"]} if r.get("error") else dict(r["metrics"])
        policy.observe(state, r, raw, r.get("seconds") or 0.0,
                       "interrupted" if r.get("status") == "interrupted" else None)
        if r["phase"] != "confirmation":
            try:
                policy.score_predictors(state)
            except (ValueError, ArithmeticError, RuntimeError):
                state["predictor_errors"] = []
            try:
                training = policy.train_online(state)
            except (ValueError, ArithmeticError, RuntimeError):
                state["network"] = None
                training = {"status": "训练失败，继续使用 GP"}
            if training:
                state["last_training"] = training
        nxt = records[i + 1] if i + 1 < min(n, len(records)) else None
        if nxt is not None and nxt.get("radius") is not None:
            checks += 1
            if abs(state["radius"] - nxt["radius"]) > 1e-9 or bool(state["restart"]) != bool(nxt.get("restart")):
                mismatches.append((nxt["index"], round(state["radius"], 4), nxt["radius"]))
    return state, checks, mismatches


def continuation_config(cfg, key, n_init):
    t = TESTS[key]
    cfg = json.loads(json.dumps(cfg))
    cfg["algo"]["nGen"] = t["after"] - n_init + t["cap"]
    cfg["algo"]["bo"]["confirmationCount"] = 0
    cfg["algo"]["bo"].update(t.get("bo", {"trust": TRUST}))
    cfg["taskName"] = f"接力{key} {t['name']} 从第{t['after']}点起{t['cap']}步（{t['what']}）"
    return cfg


def build(key):
    """(原配置, 原记录, 续跑配置, 装回的状态, 核对结果)。开关全关地重放，任何对不上都抛错。"""
    cfg, summary = source_of(key)
    records, t = summary["records"], TESTS[key]
    plain = ColdBO(cfg)
    n_init = len(plain.initial)
    if len(records) < t["after"] or t["after"] < n_init:
        raise SystemExit(f"{key}: 源任务 {len(records)} 点，装回 {t['after']} 点、开局 {n_init} 点，对不上")
    state, checks, mismatches = replay(plain, records, t["after"])
    if mismatches:
        raise SystemExit(f"{key}: 重放的半径和原记录对不上（点, 重放, 原记录）{mismatches}")
    state["warm_start"], state["quota_log"] = summary.get("warm_start"), list(summary.get("quota_log") or [])
    same = sum(np.allclose(plain.initial[k]["x"], records[k]["x"]) for k in range(n_init))
    return cfg, records, continuation_config(cfg, key, n_init), state, (checks, same, n_init)


def mark(policy, records, r):
    """一个记录的结果记号：行 可行；波 带内不稳；外 活着但带外；· 死点；× 求解失败。"""
    if r.get("error"):
        return "error"
    if r.get("feasible"):
        return "feasible"
    if policy._value(r) is None or r not in policy._alive(records):
        return "dead"
    band = next((b for b in policy.limits if b.metric == policy.frequency), None)
    frequency = (r.get("constraints") or {}).get(policy.frequency)
    if band is not None and frequency is not None and band.violation(frequency) == 0:
        return "unstable"
    return "outside"


def sequence(policy, records, part=None):
    """结果记号串。活点的门槛按整条轨迹算（records 是全部记录），part 是要显示的那一段。"""
    return "".join(MARKS[mark(policy, records, r)] for r in (records if part is None else part))


def line(policy, best, r):
    c = r.get("constraints") or {}
    power = "" if r.get("objective") is None else "%.3f GW" % r["objective"]
    tags = ("挑战者" if r.get("challenger") else "") + ("名额" if r.get("quota") else "") + ("进带" if r.get("band") else "")
    return "  %2d %s %-16s %-10s 功率 %-9s 频率 %-7s 最佳 %s 半径 %s%s" % (
        r["index"], r.get("phase", "")[:6], str(r.get("label"))[:16], r.get("status", ""), power, c.get(FREQ),
        "" if best is None else "%.3f" % best, r.get("radius"), ("  " + tags) if tags else "")


def did(band):
    """进带模块的一步改了什么。"""
    if band["kind"] == "pullIn":
        return f"把 {band['variable']} 改到 {band['position']:g}"
    return f"阴极 {band['cathode_r']:g} mm、电压 {band['Va'] / 1e3:g} kV"


def describe(policy, records, start=0):
    """逐点一行。最佳值从整条轨迹（含装回的点）算起，只显示第 start 个以后的点。"""
    best = max((r["objective"] for r in records[:start + 1] if r.get("feasible")), default=None)
    rows = []
    for r in records[start:]:
        if r.get("feasible"):
            best = r["objective"] if best is None else max(best, r["objective"])
        rows.append(line(policy, best, r))
    return "\n".join(rows)


def stats(policy, records, part=None):
    part = records if part is None else part
    feasible = [r for r in part if r.get("feasible")]
    return {"n": len(part), "feasible": len(feasible),
            "best": max((r["objective"] for r in feasible), default=None),
            "best_at": max(feasible, key=lambda r: r["objective"])["index"] if feasible else None,
            "alive": sum(mark(policy, records, r) in ("feasible", "unstable", "outside") for r in part)}


def check(key):
    cfg, records, cont, state, (checks, same, n_init) = build(key)
    t, policy = TESTS[key], ColdBO(cont)
    print(f"接力 {key} | 源 {t['source']}（{len(records)} 点）| 装回前 {t['after']} 点 = 开局 {n_init} + 搜索 {t['after'] - n_init}"
          f" | 接着跑 {t['cap']} 步 → 搜索封顶 {cont['algo']['nGen']}，总预算 {policy.max_calls} | 验证：{t['what']}")
    print(f"半径核对：{checks} 步全部与原记录一致" if checks else "半径核对：源记录里没有存半径")
    print(f"开局点坐标与原记录一致 {same}/{n_init}" + ("（LLM 开局点不在配置里，属预期）" if same < n_init else ""))
    print(f"装回的状态：半径 {state['radius']:.4f}、连续成功 {state['successes']}、连续失败 {state['failures']}、"
          f"重启标志 {state['restart']}、在线网络 {'有' if state['network'] else '无'}、记录 {len(state['records'])} 条")
    flags_off = ColdBO(cfg)
    print(f"下一步的信赖域中心：关闭开关时是第 {self_index(flags_off, state)} 点，开启后是第 {self_index(policy, state)} 点")
    blocked = policy.blocked_high_value(state["records"])
    for r, b in blocked[:6]:
        print(f"  被挡的高价值点 #{r['index']}：{policy._value(r):.3f} GW，频率 {(r.get('constraints') or {}).get(FREQ)}，"
              f"挡住它的 {[x.metric for x in b]}")
    print("续跑配置的信赖域开关:", policy.trust, "| 复算", policy.confirm_calls)
    if policy.band["pullIn"] or policy.band["rescue"]:
        step = policy._band_step(copy.deepcopy(state))
        print("进带模块的第一步:", "没有可拉、可救的点" if step is None else f"{step['label']}：{step['band']}")
    first = policy.propose(copy.deepcopy(state))
    audit = first.get("selection_audit") or {}
    chosen = audit.get("selected_choice") or {}
    print(f"开关打开时常规选点的第一步：{first['label']}（预测频率 {chosen.get('predicted_frequency')}，"
          f"候选池 覆盖 {audit.get('coverage_count')} 其他 {audit.get('sensitivity_count')}）")
    part = records[t["after"]:t["after"] + t["cap"]]
    print("原轨迹同一区间的结果:", sequence(policy, records, part), stats(policy, records, part))


def self_index(policy, state):
    center = policy._center(state["records"])
    if center is None:
        return "?"
    hit = [r["index"] for r in state["records"] if np.allclose(r["x"], center)]
    return hit[0] if hit else "锚点"


def prepare(key):
    from database import SessionLocal, Task
    from engine import task_bo
    if ids_file(key).exists():
        raise SystemExit(f"{ids_file(key).name} 已存在，不重复建任务；要重建请先处理它")
    cfg, records, cont, state, _ = build(key)
    policy = ColdBO(cont)
    backup = ROOT / "backups" / f"saea_data_backup_{time.strftime('%Y%m%d_%H%M%S')}_before_relay{key}.db"
    src, dst = sqlite3.connect(str(ROOT / "saea_data.db")), sqlite3.connect(str(backup))
    src.backup(dst)
    dst.close()
    src.close()
    task_id = f"sim_{uuid.uuid4().hex[:12]}"
    with SessionLocal.begin() as db:
        db.add(Task(id=task_id, name=cont["taskName"], cst_path=cont["cstPath"], config_json=cont, status="stopped"))
        db.flush()
        task_bo._write_checkpoint(db, task_id, policy, state)
    ids_file(key).write_text(json.dumps({"task_id": task_id, "key": key, "source": TESTS[key]["source"],
                                         "after": TESTS[key]["after"], "cap": TESTS[key]["cap"]},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"接力 {key} 任务已创建: {task_id}（状态 stopped，断点 {len(state['records'])} 点）| 任务库备份 {backup.name}")


def task_status(task_id):
    db = connect()
    row = db.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    db.close()
    return row[0] if row else "missing"


def checkpoint_state(task_id):
    db = connect()
    row = db.execute("SELECT state_json FROM checkpoints WHERE task_id=?", (task_id,)).fetchone()
    db.close()
    return json.loads(row[0])["bo_state"] if row else None


def backend_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3)
        return True
    except Exception:  # noqa: BLE001
        return False


def relay(key, max_hours=6):
    info = json.loads(ids_file(key).read_text(encoding="utf-8"))
    task_id = info["task_id"]
    state = checkpoint_state(task_id)
    if state is None:
        raise SystemExit("没有断点，先跑 prepare")
    if not backend_up():
        raise SystemExit("后台服务未就绪。启动: .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000")
    log(f"[接力 {key}] resume {task_id}，从第 {len(state['records']) + 1} 点继续，最多 {info['cap']} 步")
    req = urllib.request.Request(f"http://127.0.0.1:8000/api/resume_optimization/{task_id}", method="POST")
    with urllib.request.urlopen(req, timeout=300) as resp:
        log(f"[接力 {key}] resume HTTP {resp.status}: {resp.read().decode('utf-8')[:200]}")
    started, next_log = time.time(), time.time()
    while time.time() - started < max_hours * 3600:
        status, state = task_status(task_id), checkpoint_state(task_id)
        if state is None and (ARCHIVE / task_id / "summary.json").exists():
            state = json.loads((ARCHIVE / task_id / "summary.json").read_text(encoding="utf-8"))
        n = 0 if state is None else len(state["records"])
        if status in ("completed", "error", "stopped") and time.time() - started > 120:
            log(f"[接力 {key}] 终态 {status}，共 {n} 点（装回 {info['after']} + 新跑 {n - info['after']}）")
            break
        if time.time() >= next_log:
            feasible = [r for r in (state or {}).get("records", [])[info["after"]:] if r.get("feasible")]
            log(f"[接力 {key}] 进行中 {n - info['after']}/{info['cap']} 步 | 新增可行点 {len(feasible)}"
                f" | 最佳 {max((r['objective'] for r in feasible), default=None)}")
            next_log += 900
        time.sleep(60)
    else:
        log(f"[接力 {key}] 等待超时")
    report(key)


def report(key, write=True):
    info, t = json.loads(ids_file(key).read_text(encoding="utf-8")), TESTS[key]
    task_id = info["task_id"]
    old = source_of(key)[1]["records"]
    db = connect()
    cont = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (task_id,)).fetchone()[0])
    db.close()
    policy = ColdBO(cont)
    folder = ARCHIVE / task_id / "summary.json"
    new = (json.loads(folder.read_text(encoding="utf-8"))["records"] if folder.exists()
           else (checkpoint_state(task_id) or {}).get("records", []))
    old_part, new_part = old[t["after"]:t["after"] + t["cap"]], new[t["after"]:]
    rows = [f"## 接力 {key}（{t['name']}，从第 {t['after']} 点起，验证：{t['what']}）", "",
            f"- 任务 {task_id}，状态 {task_status(task_id)}；源任务 {t['source']}",
            f"- 原轨迹同一区间（{len(old_part)} 步）：`{sequence(policy, old, old_part)}`  {stats(policy, old, old_part)}",
            f"- 接力新轨迹（{len(new_part)} 步）：`{sequence(policy, new, new_part)}`  {stats(policy, new, new_part)}"]
    challengers = [r for r in new_part if r.get("challenger")]
    if challengers:
        rows.append(f"- 挑战者会话的步：{[r['index'] for r in challengers]}，"
                    f"结果 {[MARKS[mark(policy, new, r)] for r in challengers]}")
    steps = [r for r in new_part if r.get("band")]
    if steps:
        rows.append("- 进带模块的步：" + "；".join(f"#{r['index']} {r['label']}（从 #{r['band']['from']} 出发，{did(r['band'])}）"
                                              f"→ {MARKS[mark(policy, new, r)]}" for r in steps))
    rows += ["", "```", describe(policy, new, t["after"]) or "  （还没有新点）", "```", ""]
    text = "\n".join(rows)
    print(text, flush=True)
    if write and new_part:
        header = "" if REPORT.exists() else "# 接力验证（12-04）\n\n"
        with open(REPORT, "a", encoding="utf-8") as fh:
            fh.write(header + text)


def run(key):
    if not ids_file(key).exists():
        prepare(key)
    relay(key)


def chain(keys):
    for key in keys:
        run(key)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    key = sys.argv[2].upper() if len(sys.argv) > 2 else "B"
    if mode != "chain" and key not in TESTS:
        raise SystemExit(f"测试只能是 {tuple(TESTS)}")
    modes = {"check": check, "prepare": prepare, "relay": relay, "run": run, "report": report}
    if mode == "chain":
        chain([k.upper() for k in sys.argv[2:]] or ["B", "C", "BP", "A"])
    else:
        modes.get(mode, lambda *_: sys.exit(__doc__))(key)
