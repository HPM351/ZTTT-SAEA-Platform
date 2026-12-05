"""临时检验（只读）：混合开局里，随机铺开点对“梯度分析”有没有帮助，还是只提供分布信息。

五条宽框真实轨迹（A、B、B′、C、R1，同一根管、同一个参数框、同一种 15 点混合开局）。开局点按离基准点的远近分两类：
  近 = 基准点 + 4 个联合扰动点（离基准 ≤ 0.1）；远 = 铺开点、LLM 开局建议点、物理开局点。
只用起振的点（死点的峰是噪声）。三种训练集各拟合引擎的频率 GP：全部开局点 / 只有近的 / 只有远的。两个检验：
  (1) 两点差：开局点作锚，对本次运行后来实测的、离它不超过 R 的活点，比“预测差”和“实测差”；对照是“预测不变”。
  (2) 斜率方向：以五条轨迹全部活点拟合的 GP 当参照，比各变量梯度的同号率（只看参照里全量程影响 ≥ 0.05 GHz 的变量）。
另外统计远点给出的分布信息：起振率、带内率。
用法: .venv/Scripts/python.exe tools/_opening_slope_test.py
"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np
from sklearn.exceptions import ConvergenceWarning

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.bo_cold import gp, gradient  # noqa: E402

F, P = "频率 (GHz)", "功率 (GW)"
RUNS = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "B′": "sim_5543529085ec", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
NAMES = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]
NEAR, RADII, DISCERNIBLE = 0.1001, (0.15, 0.30), 0.05
warnings.simplefilter("ignore", ConvergenceWarning)


def load(tid):
    recs = [r for r in json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
            if r.get("metrics") and not r.get("error") and (r.get("constraints") or {}).get(F) is not None]
    top = max((r["constraints"].get(P) or 0.0) for r in recs)
    for r in recs:
        r["alive"] = (r["constraints"].get(P) or 0.0) >= 0.05 * top          # 同引擎的活点定义
        r["inband"] = 5.72 <= r["constraints"][F] <= 5.88
    opening = len([r for r in recs if r["phase"] in ("baseline", "sensitivity")])
    anchor = np.array(recs[0]["x"])
    for r in recs:
        r["far"] = float(np.max(np.abs(np.array(r["x"]) - anchor))) > NEAR
    return recs, opening


def distance(a, b):
    return float(np.max(np.abs(np.array(a["x"]) - np.array(b["x"]))))


def main():
    data = {k: load(tid) for k, tid in RUNS.items()}
    pooled, seen = [], set()
    for recs, _ in data.values():
        for r in recs:
            key = tuple(np.round(r["x"], 6))
            if r["alive"] and key not in seen:
                seen.add(key)
                pooled.append(r)
    ref = gp([r["x"] for r in pooled], [r["constraints"][F] for r in pooled])
    ref_all = np.array([gradient(ref, np.array(r["x"])) for r in pooled])
    strong = np.median(np.abs(ref_all), axis=0) >= DISCERNIBLE
    print(f"变量顺序：{' / '.join(NAMES)}（梯度按归一化坐标：一个变量走完整个量程，频率变多少 GHz）")
    print(f"参照 GP：{len(pooled)} 个去重活点；中位斜率 " + "，".join(f"{n} {v:+.2f}" for n, v in zip(NAMES, np.median(ref_all, axis=0))))
    print("参照里可辨的变量：" + "、".join(n for n, ok in zip(NAMES, strong) if ok))
    for name, (recs, opening) in data.items():
        head, later = recs[:opening], [r for r in recs[opening:] if r["alive"]]
        far, near = [r for r in head if r["far"]], [r for r in head if not r["far"]]
        print(f"\n[{name}] 开局 {opening} 点 = 基准 1 + 近 {len(near) - 1} + 远 {len(far)}；"
              f"基准点{'起振' if head[0]['alive'] else '没起振'}；近点起振 {sum(r['alive'] for r in near)}/{len(near)}；"
              f"远点起振 {sum(r['alive'] for r in far)}/{len(far)}，其中带内 {sum(r['alive'] and r['inband'] for r in far)}")
        print(f"   远点的分布信息：电压 {min(r['constraints'] and (390 + 220 * r['x'][6]) for r in far):.0f}–"
              f"{max(390 + 220 * r['x'][6] for r in far):.0f} kV，电压 ≥ 510 kV 的远点 "
              f"{sum(390 + 220 * r['x'][6] >= 510 for r in far)} 个里起振 {sum(390 + 220 * r['x'][6] >= 510 and r['alive'] for r in far)} 个；"
              f"< 510 kV 的 {sum(390 + 220 * r['x'][6] < 510 for r in far)} 个里起振 {sum(390 + 220 * r['x'][6] < 510 and r['alive'] for r in far)} 个")
        for label, train in (("全部开局点", [r for r in head if r["alive"]]),
                             ("只有近的", [r for r in near if r["alive"]]),
                             ("只有远的", [r for r in far if r["alive"]])):
            if len(train) < 3:
                print(f"   {label}：可用的活点只有 {len(train)} 个，拟合不了")
                continue
            model = gp([r["x"] for r in train], [r["constraints"][F] for r in train])
            line = [f"   {label}（{len(train)} 个活点）"]
            for radius in RADII:
                pairs = [(a, t) for a in train for t in later if distance(a, t) <= radius]
                if not pairs:
                    line.append(f"两点差 R≤{radius}：没有可比的点对")
                    continue
                predicted = np.array([float(model.predict([t["x"]])[0]) - float(model.predict([a["x"]])[0]) for a, t in pairs])
                measured = np.array([t["constraints"][F] - a["constraints"][F] for a, t in pairs])
                big = np.abs(measured) >= DISCERNIBLE
                line.append(f"两点差 R≤{radius}：{len(pairs)} 对，误差 {np.mean(np.abs(predicted - measured)):.3f}"
                            f"（预测不变 {np.mean(np.abs(measured)):.3f}）"
                            + (f"，变化 ≥ 0.05 的 {int(big.sum())} 对里方向对 {int((np.sign(predicted[big]) == np.sign(measured[big])).sum())}" if big.any() else ""))
            grads = np.array([gradient(model, np.array(r["x"])) for r in train])
            refg = np.array([gradient(ref, np.array(r["x"])) for r in train])
            agree = np.mean(np.sign(grads[:, strong]) == np.sign(refg[:, strong]), axis=0)
            line.append("斜率方向同号率：" + "，".join(f"{n} {v:.0%}" for n, v in zip((n for n, ok in zip(NAMES, strong) if ok), agree)))
            print("\n   ".join(line))


if __name__ == "__main__":
    main()
