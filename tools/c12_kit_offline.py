"""离线验证：用引擎里落实的三件套开局提示词，在 12 腔（宽框，R2 配置）上让 LLM 出设计，不开 CST。

三臂（每组 3 次抽样 × 4 个设计，思考 high）：
  K0  底座：结构描述 + B-H 推导 + 基准点实测 + 要求（无规律库、无方向表）
  K1  底座 + 灵敏度方向表（来自 sim_908fb5b4e621 的归档轴向实验）
  K3  三件套：底座 + 规律库（含 L008 工作比规律）+ 方向表
离线评价：LLM 自报的预期频率/效率；按预期频率算的工作比（r_a 21、B 0.54、n 6）；预期频率是否在带内；
          12 腔归档里最近的已知点是活是死（宽框归一化坐标）。

用法: KIT_ARM=K0 .venv/Scripts/python.exe -u tools/c12_kit_offline.py      # 环境变量指定臂
      .venv/Scripts/python.exe tools/c12_kit_offline.py report               # 汇总三臂
"""
import io
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import llm_hooks, lawlib, tube_describe, archived_slopes  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.llm_advisor import LLMAdvisor, extract_json  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402
import working_ratio_12cav as W  # noqa: E402

ARMS = {"K0": "底座", "K1": "+ 方向表", "K3": "三件套（规律库含 L008 + 方向表）", "K3b": "三件套修后（第 8 条去阴极、σ 范围、方向表实测范围、L006 改范围）"}
SAMPLES = 3
ONLY = int(os.environ.get("KIT_ONLY", "0"))                       # 只跑某一次抽样（并行起三个进程时用）
WORK = ROOT / "backups" / "probes" / "c12_kit_offline_20261202"
WIDE = np.array([25.5, 12, 8, 6, 27, 13, 390000.0]), np.array([32.5, 22, 14, 14, 39, 22, 610000.0])
BAND = (5.72, 5.88)
R_A, B_T, N = 21.0, 0.54, 6


def setup():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_0b7822db30fa'").fetchone()[0])
    db.close()
    policy = ColdBO(cfg)
    slopes = archived_slopes.load_archived_slopes("sim_908fb5b4e621", policy)
    policy.archived_slopes = slopes["slopes"]
    # 基准点实测用引擎的自动版本（12-02 之前手写的字符串把功率写成 2.0 GW，实际 0.47 GW、杂模比 1.0；K0/K1/K3/K3b 用的是手写版）
    found = archived_slopes.find_anchor_record(policy, cfg["cstPath"])
    context = llm_hooks.anchor_context_text(policy, found) if found else ""
    return cfg, policy, slopes, context


def build_prompt(arm, cfg, policy, slopes, context):
    tube = tube_describe.tube_section(cfg["cstPath"], policy)
    kwargs = {"count": 4, "context": context, "tube": tube, "timeout": 1500, "maxTokens": 65536, "effort": "high"}
    if arm in ("K1", "K3", "K3b"):
        kwargs["directions"] = archived_slopes.direction_table_text(slopes, policy)
    prompt = llm_hooks.warm_start_prompt(policy, kwargs)
    if arm not in ("K3", "K3b"):                                 # 去掉规律库那一节（含联合扰动交互分析，开局时为空）
        prompt = re.sub(r"## 已验证物理规律库.*?(?=\n## )", "", prompt, flags=re.S)
    return prompt


def ask(arm):
    WORK.mkdir(parents=True, exist_ok=True)
    cfg, policy, slopes, context = setup()
    prompt = build_prompt(arm, cfg, policy, slopes, context)
    advisor = LLMAdvisor()
    for k in ([ONLY] if ONLY else range(1, SAMPLES + 1)):
        (WORK / f"prompt_{arm}_s{k}.txt").write_text(prompt, encoding="utf-8")   # 每次抽样一份，并行进程互不覆盖
        if (WORK / f"answer_{arm}_s{k}.json").exists():
            print(f"{arm} 第 {k} 次已存在"); continue
        t0 = time.time()
        ans = advisor.ask(llm_hooks.WARM_START_SYSTEM, prompt, thinking="enabled", effort="high", max_tokens=65536,
                          timeout=1500, retries=1, tag=f"c12_kit_{arm}_s{k}", want_json=True)
        if not ans:
            print(f"{arm} 第 {k} 次：LLM 调用失败"); continue
        (WORK / f"answer_{arm}_s{k}.json").write_text(ans["text"], encoding="utf-8")
        (WORK / f"reasoning_{arm}_s{k}.txt").write_text(ans.get("reasoning") or "", encoding="utf-8")
        designs = (ans["json"] or {}).get("designs") or []
        print(f"{arm} 第 {k} 次：{time.time() - t0:.0f} s，{len(designs)} 个设计，模型 {ans['meta'].get('model')}{'（备用）' if ans['meta'].get('fell_back') else ''}")


def archive():
    rows = W.load_12()
    out = []
    for r in rows:
        x = (np.array([r["p"][v] for v in W.VARS]) - WIDE[0]) / (WIDE[1] - WIDE[0])
        out.append((x, r["eff"], r["freq"]))
    return out


def report():
    _cfg, policy, _slopes, _context = setup()
    arc = archive()
    rows = []
    print("| 组 | 抽样 | 设计 | Va kV | cavity_r | angle | cathode | slot_angle | slot_z2 | plug | 预期 频率/效率 | 工作比（预期频率） | 预期在带内 | 最近 3 个归档点（效率，距离） |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for arm in ARMS:
        for k in range(1, SAMPLES + 1):
            path = WORK / f"answer_{arm}_s{k}.json"
            if not path.exists():
                continue
            payload = extract_json(path.read_text(encoding="utf-8")) or {}
            for j, d in enumerate(payload.get("designs") or []):
                p = d.get("params") or {}
                try:
                    v = np.array([float(p[n_]) for n_ in W.VARS])
                except (KeyError, TypeError, ValueError):
                    continue
                ef, ee = d.get("expected_freq"), d.get("expected_eff")
                ratio = v[6] / 1e3 / v_bh(float(ef), R_A, v[2], B_T, N) if isinstance(ef, (int, float)) and ef > 1 else None   # v[2] 是 cathode_r
                inband = isinstance(ef, (int, float)) and BAND[0] <= ef <= BAND[1]
                dist = np.linalg.norm(((np.array([a[0] for a in arc]) - (v - WIDE[0]) / (WIDE[1] - WIDE[0]))), axis=1)
                near = np.argsort(dist)[:3]
                near_txt = "; ".join(f"{arc[i][1]:.0f}%@{arc[i][2]:.2f}（{dist[i]:.2f}）" for i in near)
                rows.append((arm, k, ratio, inband, ef, ee, d.get("confidence"), [arc[i][1] for i in near], [dist[i] for i in near]))
                print(f"| {arm} | {k} | {j + 1} | {v[6] / 1e3:.0f} | {v[0]:.2f} | {v[1]:.1f} | {v[2]:.2f} | {v[3]:.1f} | {v[4]:.1f} | {v[5]:.1f} | {ef} / {ee} | "
                      f"{None if ratio is None else round(ratio, 2)} | {'是' if inband else '否'} | {near_txt} |")
    print("\n## 汇总\n")
    print("| 组 | 设计数 | 工作比在 0.9–1.3（按预期频率） | 预期在带内 | 最近归档点起振（≥5%）的比例 | 到最近活点（≥20%）的中位距离 | 到最近死点（<2%）的中位距离 | 自评 medium/high |")
    print("|---|---|---|---|---|---|---|---|")
    for arm in ARMS:
        rs = [r for r in rows if r[0] == arm]
        if not rs:
            continue
        win = sum(1 for r in rs if r[2] is not None and 0.9 <= r[2] <= 1.3)
        alive_near = np.mean([np.mean([1 if e >= 5 else 0 for e in r[7]]) for r in rs])
        d_alive = [min((dd for dd, e in zip(r[8], r[7]) if e >= 20), default=np.nan) for r in rs]
        d_dead = [min((dd for dd, e in zip(r[8], r[7]) if e < 2), default=np.nan) for r in rs]
        conf = sum(1 for r in rs if r[6] in ("medium", "high"))
        print(f"| {arm}（{ARMS[arm]}） | {len(rs)} | {win}/{len(rs)} | {sum(1 for r in rs if r[3])}/{len(rs)} | {alive_near:.2f} | {np.nanmedian(d_alive):.2f} | {np.nanmedian(d_dead):.2f} | {conf}/{len(rs)} |")
    print("\n距离是宽框归一化坐标下的欧氏距离；工作比按 LLM 预期的频率算，阈值 r_a 21 mm、B 0.54 T、n 6。没有仿真。")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "report":
        report()
    else:
        arm = os.environ.get("KIT_ARM")
        if arm not in ARMS:
            sys.exit(__doc__)
        ask(arm)


if __name__ == "__main__":
    main()
