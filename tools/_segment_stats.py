import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
F = "频率 (GHz)"
def show(name, tid, lo, hi):
    recs = [r for r in json.load(open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"] if r.get("metrics")]
    seg = [r for r in recs if lo <= r["index"] <= hi]
    first = next((r["index"] for r in seg if r.get("feasible")), None)
    inband = sum(1 for r in seg if r["constraints"].get(F) is not None and 5.72 <= r["constraints"][F] <= 5.88)
    feas = sum(1 for r in seg if r.get("feasible"))
    power = [r["constraints"].get("功率 (GW)") for r in seg]
    alive = sum(1 for p in power if p is not None and p >= 0.05 * max([q for q in power if q is not None] or [0]))
    print(f"{name} #{lo}-#{hi}: {len(seg)} 步，带内 {inband}，可行 {feas}，活着 {alive}，段内首次可行 #{first}，最佳可行 "
          f"{max((r['objective'] for r in seg if r.get('feasible')), default=None)}")
    for r in seg:
        c = r["constraints"]
        print(f"   #{r['index']:2d} {r.get('label', '')[:8]:8s} 峰 {c.get(F)} 功率 {None if c.get('功率 (GW)') is None else round(c['功率 (GW)'], 3)} "
              f"{'可行' if r.get('feasible') else ''}")
show("B", "sim_063c3f9c85cd", 21, 32)
show("A", "sim_5ed73d56b731", 18, 25)
show("C", "sim_fb8036800c63", 31, 43)
show("R1", "sim_51929fc1a9c2", 24, 31)
