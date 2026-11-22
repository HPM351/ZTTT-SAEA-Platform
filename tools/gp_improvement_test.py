"""GP 改进离线验证：用历史 5.325 任务数据对比旧版 vs 新版 GP 的预测精度。

三个测试:
1. 逐点留出验证（时间序）：每个搜索点，用之前的数据训练，预测该点，比 MAE
2. 零样本设计的外推精度（旧版误判为不可行的两个设计）
3. 约束（频率）的预测精度
"""
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO, gp as gp_new


def gp_old(x, y):
    """旧版：固定超参、无 ARD、零噪声假设。"""
    return GaussianProcessRegressor(
        kernel=Matern(length_scale=0.3, nu=2.5),
        normalize_y=True, alpha=1e-6, optimizer=None,
    ).fit(np.asarray(x), np.asarray(y))


def main():
    import sqlite3
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute(
        "SELECT config_json FROM tasks WHERE id='sim_fa0e460ce7ab'").fetchone()[0])
    db.close()
    records = json.load(open(
        ROOT / "backups/bo_runs/sim_fa0e460ce7ab/summary.json", encoding="utf-8"))["records"]
    policy = ColdBO(cfg)

    print("=" * 60)
    print("测试 1：逐点留出验证（目标=功率 GW，时间序前向）")
    print("=" * 60)
    rows = [r for r in records if r["objective"] is not None]
    x_all = np.array([r["x"] for r in rows])
    y_all = np.array([r["objective"] for r in rows])
    # 从第 20 行起（前面的敏感度点全量用作训练起点）
    old_errs, new_errs = [], []
    for i in range(20, len(rows)):
        xt, yt = x_all[:i], y_all[:i]
        target_x, target_y = x_all[i], y_all[i]
        old_pred = float(gp_old(xt, yt).predict(target_x[None, :])[0])
        new_pred = float(gp_new(xt, yt).predict(target_x[None, :])[0])
        old_errs.append(abs(old_pred - target_y))
        new_errs.append(abs(new_pred - target_y))
        if i < 30 or i % 5 == 0:
            print(f"  点{i+1}: 实测={target_y:.3f} | 旧GP={old_pred:.3f}(err={abs(old_pred-target_y):.3f})"
                  f" | 新GP={new_pred:.3f}(err={abs(new_pred-target_y):.3f})")
    print(f"\n  MAE(旧)={np.mean(old_errs):.4f}  MAE(新)={np.mean(new_errs):.4f}"
          f"  改善={100*(1-np.mean(new_errs)/np.mean(old_errs)):.1f}%")

    print()
    print("=" * 60)
    print("测试 2：频率约束的预测精度")
    print("=" * 60)
    freq_rows = [r for r in records if r["constraints"].get("频率 (GHz)") is not None]
    fx = np.array([r["x"] for r in freq_rows])
    fy = np.array([r["constraints"]["频率 (GHz)"] for r in freq_rows])
    fold_errs, fnew_errs = [], []
    for i in range(20, len(freq_rows)):
        old_p = float(gp_old(fx[:i], fy[:i]).predict(fx[i][None, :])[0])
        new_p = float(gp_new(fx[:i], fy[:i]).predict(fx[i][None, :])[0])
        fold_errs.append(abs(old_p - fy[i]))
        fnew_errs.append(abs(new_p - fy[i]))
    print(f"  频率 MAE(旧)={np.mean(fold_errs):.4f} GHz  MAE(新)={np.mean(fnew_errs):.4f} GHz"
          f"  改善={100*(1-np.mean(fnew_errs)/np.mean(fold_errs)):.1f}%")

    print()
    print("=" * 60)
    print("测试 3：零样本设计的外推（旧版误判区）")
    print("=" * 60)
    designs = {
        "A零样本": np.array([0.400, 0.296, 0.556, 0.176, 0.650, 0.526, 0.386]),
        "B敏感度后": np.array([0.550, 0.412, 0.712, 0.059, 0.350, 0.250, 0.225]),
    }
    actual = {"A零样本": {"freq": 5.742, "power": 1.009}, "B敏感度后": {"freq": 5.838, "power": 1.248}}
    for name, x_d in designs.items():
        old_freq = float(gp_old(fx, fy).predict(x_d[None, :])[0])
        new_freq = float(gp_new(fx, fy).predict(x_d[None, :])[0])
        old_pow = float(gp_old(x_all, y_all).predict(x_d[None, :])[0])
        new_pow = float(gp_new(x_all, y_all).predict(x_d[None, :])[0])
        act = actual[name]
        print(f"  {name}: 频率 旧={old_freq:.3f} 新={new_freq:.3f} 实测={act['freq']:.3f}"
              f" | 旧误差={abs(old_freq-act['freq']):.3f} 新误差={abs(new_freq-act['freq']):.3f}")
        print(f"         功率 旧={old_pow:.3f} 新={new_pow:.3f} 实测={act['power']:.3f}"
              f" | 旧误差={abs(old_pow-act['power']):.3f} 新误差={abs(new_pow-act['power']):.3f}")

    print()
    print("=" * 60)
    print("测试 4：学到的长度尺度（ARD 是否区分了大旋钮和小旋钮）")
    print("=" * 60)
    # 用全量目标数据训练新 GP，看每个变量的长度尺度
    model = gp_new(x_all, y_all)
    if hasattr(model.kernel_, 'length_scale') and np.isscalar(model.kernel_.length_scale):
        print("  (返回了标量长度尺度——ARD 未生效)")
    else:
        ls = model.kernel_.length_scale
        for n, v in zip(policy.names, ls):
            print(f"  {n:<22} length_scale={v:.3f}")


if __name__ == "__main__":
    main()
