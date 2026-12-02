"""工作比前瞻性扫描的结果汇总：读 tools/working_ratio_sweep.py 的 result.json，按电压倍数列表，并按实测频率重算工作比。

用法: .venv/Scripts/python.exe tools/working_ratio_sweep_report.py
"""
import io
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import aco_fr_local_derivation as D  # noqa: E402
from working_ratio_sweep import MULTIPLES, TUBES  # noqa: E402


def latest(tube):
    folders = sorted((ROOT / "backups" / "probes").glob(f"working_ratio_{tube}_*/result.json"))
    return folders[-1] if folders else None


def main():
    out = ["# 工作比前瞻性扫描结果（固定几何、只变电压）", ""]
    for tube in ("ACO", "C12"):
        path = latest(tube)
        spec = TUBES[tube]
        if path is None:
            out += [f"## {spec['name']}: 还没有结果", ""]
            continue
        rows = json.loads(path.read_text(encoding="utf-8"))
        v_bh = D.v_bh(spec["expected_freq"], spec["r_a"], spec["r_c"], spec["B"], spec["n"])
        v_next = D.v_bh(spec["expected_freq"], spec["r_a"], spec["r_c"], spec["B"], spec["n"] - 1)
        out += [f"## {spec['name']}（{path.parent.name}）",
                f"几何固定；预期频率 {spec['expected_freq']} GHz，π 模阈值 {v_bh:.1f} kV，相邻模式阈值 {v_next:.1f} kV（{v_next / v_bh:.2f} 倍）。", "",
                "| 倍数 | Va kV | 效率 % | 频率 GHz | 功率 | 效率波动 | 实测工作比（按实测频率） | 起振且稳定 |",
                "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            eff, freq, fluc, power = r.get("eff"), r.get("freq"), r.get("fluc"), r.get("power")
            alive = eff is not None and eff >= 2
            stable = alive and fluc is not None and fluc <= 0.1
            ratio = (r["Va"] / 1e3 / D.v_bh(freq, spec["r_a"], spec["r_c"], spec["B"], spec["n"])) if alive else None
            pw = f"{power / 1e3:.2f} GW" if tube == "ACO" and power else (f"{power:.3f} GW" if power else "—")
            out.append(f"| {r['multiple']:.1f} | {r['Va'] / 1e3:.0f} | {None if eff is None else round(eff, 1)} | {None if freq is None else round(freq, 4)} | {pw} | "
                       f"{None if fluc is None else round(fluc, 3)} | {None if ratio is None else round(ratio, 2)} | {'是' if stable else ('起振但不稳' if alive else '否')} |")
        alive = [r for r in rows if r.get("eff") is not None and r["eff"] >= 2]
        if alive:
            best = max(alive, key=lambda r: r["eff"])
            out += ["", f"起振 {len(alive)}/{len(rows)} 档；效率最高在 {best['multiple']:.1f} 倍（{best['eff']:.1f}%，{best['freq']:.3f} GHz）。"]
        out.append("")
    text = "\n".join(out)
    print(text)
    (ROOT / "backups" / "probes" / "working_ratio_sweep_report.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
