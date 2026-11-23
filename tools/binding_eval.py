"""语义绑定评估：在真实 CST 器件（不同命名风格）上测规则层、agent 层与验收闸的表现。

只读 CST 参数表（tools/cst_param_survey.json），在规律库副本上操作，不污染真实库。
用法: .venv/Scripts/python.exe tools/binding_eval.py
"""
import json
import logging
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import lawlib  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402

# 拦截日志：把闸的判定收集起来，评估时按器件归因
GATE_LOG = []


class _Catch(logging.Handler):
    def emit(self, record):
        try:
            GATE_LOG.append(record.getMessage())
        except Exception:  # noqa: BLE001
            pass


logging.getLogger("engine.lawlib").addHandler(_Catch())
logging.getLogger("engine.lawlib").setLevel(logging.INFO)

tmp = Path(tempfile.mkdtemp()) / "lawlib_test.db"
shutil.copy(ROOT / "knowledge" / "lawlib.db", tmp)
lawlib.DB_PATH = tmp

d = json.load(open(ROOT / "tools" / "cst_param_survey.json", encoding="utf-8"))


def find(*subs):
    hits = [k for k in d if all(s in k for s in subs) and ".bak" not in k and "Cache" not in k and d[k]]
    return hits[0] if hits else None


CASES = {
    "CTX-12cav(baseline)": find("5.8-12cavity_with cold.cst"),
    "XBRM-8cav": find("XBRM8cavitiesV4Sector"),
    "RisingSun": find("rising sun"),
    "L-band": find("LBand", "L_band.cst"),
    "ACO-RM-PIC": find("ACO_RM_PIC"),
}
ALL_LAWS = {f"L00{i}" for i in range(1, 8)}
advisor = LLMAdvisor(task_id="binding_eval", run_root=None)
print(f"agent 模型: {advisor.model} | 通道可用: {advisor.available}")
results = {}
for label, k in CASES.items():
    if k is None:
        print(f"\n===== {label}: 文件未找到 =====")
        continue
    values = d[k]
    vars_ = sorted(values)
    GATE_LOG.clear()
    lawlib.agent_bind(vars_, advisor, values=values)
    # 闸前：所有能形成映射的规律（绕过闸，仅统计用）
    db = sqlite3.connect(str(tmp))
    rows = db.execute("SELECT law_id, vars FROM laws WHERE status != 'falsified'").fetchall()
    key = lawlib._vars_key(vars_)
    binds = {r[0]: {"law_id": r[0], "mapping": r[1], "confidence": r[2]} for r in db.execute(
        "SELECT law_id, mapping, confidence FROM law_bindings WHERE vars_key=?", (key,))}
    pre_gate = {}
    for law_id, vs in rows:
        m, via = lawlib._mapping_for(json.loads(vs), vars_, binds.get(law_id))
        if m:
            conf = binds[law_id]["confidence"] if via else "rule"
            pre_gate[law_id] = (m, via, conf)
    db.close()
    full = {l["law_id"]: l for l in lawlib.load_laws(vars_, values=values)}
    gated = sorted(set(pre_gate) - set(full))
    pairs = lawlib.suggest_pairs(vars_, values=values)
    print(f"\n===== {label} ({len(vars_)} 参) =====")
    for law_id in sorted(pre_gate):
        m, via, conf = pre_gate[law_id]
        flag = "采用" if law_id in full else "【闸拦】"
        src = f"agent({conf})" if via else "rule"
        shown = {a: f"{b}={values[b]:g}" for a, b in m.items()}
        print(f"  {law_id} {flag:6s} [{src:13s}] {shown}")
    print("  未匹配:", sorted(ALL_LAWS - set(pre_gate)), "| 闸拦:", gated)
    for msg in GATE_LOG:
        print("   闸:", msg)
    print("  配对建议:", [(a, b) for a, b in pairs])
    results[label] = {"file": k, "n_vars": len(vars_),
                      "mapping": {k2: v[0] for k2, v in pre_gate.items()},
                      "via_agent": {k2: v[1] for k2, v in pre_gate.items()},
                      "adopted": sorted(full), "gated": gated, "pairs": pairs,
                      "gate_log": list(GATE_LOG)}

json.dump(results, open(ROOT / "tools" / "binding_eval.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("\n结果 -> tools/binding_eval.json")
