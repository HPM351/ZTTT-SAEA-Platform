"""规律库审查后的最终文本（12-02 审查，报告 reports/LAWLIB_AUDIT_20261202.md）。

lawlib.db 不入库（.gitignore 的 *.db），由脚本再生：先跑 lawlib_seed.py（7 条规律）和 lawlib_integrate.py（L008 与 12-02 的
L006 等修订），再跑本脚本把审查后的文字和状态写进去。只改 statement 和 status，不动 alpha/beta（使用记录属于数据库）；
规律不存在时按审查时的快照插入。幂等，可以重复跑。

用法: .venv/Scripts/python.exe tools/lawlib_audit_apply.py [--dry]
"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "knowledge" / "lawlib.db"
# 审查后的快照：law_id -> (status, alpha, beta, vars, metric, statement)。数值依据见报告第 4 节。
LAWS = {
    'L001': {
        "status": 'candidate', "alpha": 3.0, "beta": 2.5, "vars": '["Va", "cathode_r"]', "metric": '效率/功率',
        "source": "measured", "source_ref": "sim_fa0e460ce7ab 19点交互 + Andreev_X-band_RM p2(B-H式含 ra²−rc²)；12-02 按跨管测试补学习条件",
        "sign_params": "{\"interaction_sign\": {\"(+,+)\": \"positive\", \"(-,-)\": \"negative\"}, \"evidence\": {\"eff_interact\": [16.3, -32.1], \"power_interact\": [0.299, -0.285]}}",
        "statement": "电压与阴极半径对效率和功率的作用取决于工作区，两次 19 点轴向实验结论不同【12 腔窄框】。带外弱工作点（5.325 GHz，0.48 GW，杂模比 1，自身没起稳）：单独升压 10 kV 效率 −17 点、功率 0.48 → 0.36 GW；升压 10 kV 同时加大阴极 0.2 mm 效率只 −1 点、功率 1.16 GW（+145%），但同一工作点单独升压 49 kV 也有 61.5% / 1.12 GW——功率是电压带来的，不是“联合调整”的功劳。带内工作点（5.787 GHz，52% / 1.43 GW，稳定）：升压 8 kV 效率持平、功率 +11%；升压同时加大阴极 0.2 mm 效率 −16 点（那个点效率波动 0.48，没起稳）。能跨工作区用的只有：功率随电压上升（带内 +8 kV +11%，可行簇回归 +0.49 个标准差；带外弱点 ±10 kV 反而降，不作数）；功率随阴极半径上升只是大范围成立（10.8 → 12.3 mm，±0.2 mm 内不单调）；效率随阴极半径下降在带内工作点和可行簇成立（−80 %/mm），带外弱点上持平。“联合调整几乎无损”不是规律，不要据此推高电压；电压位置按工作比窗口判断（L008）。ACO FR 上大阴极区升压效率降、小阴极区从阈值下方升压效率升。",
    },
    'L002': {
        "status": 'candidate', "alpha": 2.0, "beta": 3.0, "vars": '["anode_cavity_r", "slot_angle"]', "metric": '效率',
        "source": "measured", "source_ref": "sim_fa0e460ce7ab 19点交互 + 磁控管设计手册第十二章p455(耦合缝-模式结构)；12-02 按跨管测试补学习条件",
        "sign_params": "{\"interaction_sign\": {\"(-,-)\": \"positive\"}, \"evidence\": {\"eff_interact\": 40.3, \"ratio\": 1.16}}",
        "statement": "阳极腔半径与耦合缝角的'强交互'只在带外工作点的一次实验里出现（5.325 GHz：腔半径 −0.2 mm 那个点效率 27.6%、波动 0.5、功率 0.14 GW，是没起稳，由它算出交互 +40）；在带内工作点（5.787 GHz）同一套实验的交互 ≈ 0（腔 −0.2 与缝角 −0.23 联合 53.7%，两个单独效应之和 53.7%）。不能当规律用。两次实验一致的是腔半径减小频率上升。",
    },
    'L003': {
        "status": 'active', "alpha": 4.0, "beta": 1.0, "vars": '["slot_z2"]', "metric": '频率',
        "source": "measured", "source_ref": "手册p455(隙缝加长频率下降) + sim_fa0e460ce7ab OAT梯度-2.813(七变量最强)；12-02 按跨管测试补学习条件",
        "sign_params": "{\"sign\": \"negative\", \"evidence\": {\"oat_grad\": -2.813}}",
        "statement": "耦合缝纵向长度增加 → 谐振频率下降【手册 p455；12 腔两次轴向实验都是 −0.25 GHz/mm 左右（带内工作点 −0.245、带外 −0.24），两次实验里它都是按轴向步长算频率效应最大的变量（±0.4 mm → 约 ∓0.1 GHz）；按每毫米算，带内工作点上腔半径更大（−0.41，见 L004）】。幅度随腔体尺寸变，换管只能用方向。",
    },
    'L004': {
        "status": 'active', "alpha": 4.0, "beta": 1.0, "vars": '["anode_cavity_r"]', "metric": '频率',
        "source": "measured", "source_ref": "手册p88(腔尺寸决定波长) + sim_fa0e460ce7ab OAT梯度-1.677；12-02 按跨管测试补学习条件",
        "sign_params": "{\"sign\": \"negative\", \"evidence\": {\"oat_grad\": -1.677}}",
        "statement": "阳极谐振腔尺寸加大（腔容增大）→ 谐振频率下降【手册 p.88；12 腔带内工作点 −0.41、带外工作点 −0.24 GHz/mm，ACO FR 腔深 −0.07 到 −0.08 GHz/mm，归档天然对照 41/45 对一致】。斜率随工作点和腔体尺寸变，小腔的每毫米斜率大，大腔的小，幅度不能跨管也不能跨工作区搬。",
    },
    'L005': {
        "status": 'active', "alpha": 4.0, "beta": 1.0, "vars": '["Va", "Bz"]', "metric": '效率',
        "source": "handbook", "source_ref": "HPM2教材第7章p292(B过高电子过慢失谐) + sim_fa0e460ce7ab 电压微扫450/489/499/509kV；12-02 按跨管测试补学习条件",
        "sign_params": "{\"shape\": \"unimodal\", \"evidence\": {\"vscan_gw\": [1.583, 1.995, 2.193, 1.758]}}",
        "statement": "同步窗内效率对电压单峰，窗的位置由 π 模 Buneman-Hartree 阈值决定而不是绝对电压：效率峰值在阈值的 0.9–1.1 倍（功率到 1.25–1.3 还在涨，但起振率掉到一半），1.3 倍以上基本不起振或跳模（见 L008）。12 腔窄框实测 450 kV→1.58 GW、499→2.19、509→1.76（工作比约 0.95–1.07），固定几何的电压扫描 475/523/570/618 kV → 54/51/45/0%（工作比 1.0/1.1/1.2/1.3）。",
    },
    'L006': {
        "status": 'candidate', "alpha": 1.0, "beta": 1.0, "vars": '["cathode_r"]', "metric": '功率',
        "source": "handbook", "source_ref": "手册第三章p60(互作用空间尺寸-伏安特性) + OAT梯度+6.153；12-02 按跨管测试补学习条件",
        "sign_params": "{\"sign\": \"positive\", \"evidence\": {\"oat_grad\": 6.153}}",
        "statement": "阴极半径加大（发射面积增大）→ 输出功率上升【12 腔 cathode_r 轴向实验 10.8–11.2 mm；带内工作点上局部不单调：10.8 → 0.82、11.0 → 1.43、11.2 → 1.12 GW（11.2 那个点效率波动 0.63，没起稳），大范围 10.8 → 12.3 mm 功率上升成立（可行簇回归里它是功率最强的因素）；ACO FR 基准点附近（8.4 mm）反向：阴极加大功率降，稳定度 0.93；效率对阴极半径在两根管子上都为负（12 腔 −80 %/mm，其中 +0.2 的点不稳、ACO FR −10 %/mm）】。范围（12 腔 519 个独立实测点）：阴极 < 9.5 mm（σ = r_c/r_a < 0.45）4 个点只有 1 个起振、最高 2.3%，是死区；9.5–12.2 mm（σ 0.45–0.58）都能工作，各段效率 ≥ 20% 的占 62–69%，最高 69–80%；≥ 12.2 mm（σ > 0.58）27 个点只有 11 个起振（41%），起振的功率高（最高 2.58 GW）。手册表 3.2 的 N = 12 设计范围 0.50–0.58 偏保守，实测下限在 0.45。ACO FR 腔数少，高效点反而在 σ 0.30–0.40。方向只在实测范围内可信，换管先算 σ 查表。",
    },
    'L007': {
        "status": 'candidate', "alpha": 3.0, "beta": 1.0, "vars": '["slot_angle", "slot_z2"]', "metric": '模式竞争',
        "source": "handbook", "source_ref": "手册第十二章p455/p487(隙缝模-耦合缝长度-模式间隔)；12-02 按跨管测试补学习条件",
        "sign_params": "{}",
        "statement": "耦合缝几何决定隙缝模位置与模式间隔【手册第十二章 p455/p487】：缝参数不当引发模式竞争/边带；频谱 side_ratio 可作观测量。12 腔上未做定量验证。",
    },
    'L008': {
        "status": 'active', "alpha": 55.0, "beta": 7.0, "vars": '["Va", "cathode_r"]', "metric": '效率/起振',
        "source": "measured", "source_ref": "两根管子归档（12 腔 200 点、ACO FR 161 点）+ 前瞻性电压扫描（working_ratio_sweep.py，12-02）+ LLM 设计对照（aco_design_ab.py，48 次）+ 手册 p44/p45 + HPM 教材 p298；报告 reports/WORKING_RATIO_20261201.md",
        "sign_params": "{\"shape\": \"window\", \"window\": [0.9, 1.3], \"peak\": [1.0, 1.2], \"evidence\": {\"sweep_c12\": \"475/523/570/618/665 kV -> 54/51/45/0/0 %\", \"sweep_aco\": \"209/230/251/272/292 kV -> 56/54/51/0.3/0.2 %\", \"design_ab\": \"alive 36: 29 in window; dead 12: all outside; 7 alive-outside are large-cathode low-efficiency points\", \"consistent\": 55, \"inconsistent\": 7}}",
        "statement": "工作电压窗口（工作比 = Va ÷ π 模 Buneman-Hartree 阈值，阈值按实际频率和阴极半径算）。12 腔 519 个独立实测点按工作比分档：低于 0.9 不起振或很弱（36 个点 23 个起振，起振的功率都不超过 0.19 GW）；效率峰值紧贴阈值上方，0.9–1.0 和 1.0–1.1 的效率中位都是 53%、起振率 89% / 87%（固定几何扫描 1.0 倍 54%、ACO FR 56%）；1.1–1.2 中位 44%、起振率 76%；1.2–1.25 中位 33%、起振率 52%；1.25–1.3 中位 33%、起振率 50%；1.3 以上 11 个点只有 1 个 4.7%（两根管子 1.3 倍处全死）。功率的走向不同：起振者的功率中位 0.9–1.0 为 0.28 GW、1.0–1.1 为 0.70、1.1–1.2 为 1.71、1.2–1.25 为 1.99、1.25–1.3 为 2.38 GW（最高 2.79）——要高功率就得往 1.1–1.3 走，代价是起振率从 89% 掉到 50%、效率下降、波动变大；约 1.17–1.25 是硬币区（同参数复算有时起振有时不起，≤ 1.13 的点复算一致）。机制：下边界是 π 模同步阈值，上边界与相邻模式的阈值有关（不精确）。给 LLM 的话给统计数比只给物理表述有效。",
    },
}


def apply(dry=False):
    db = sqlite3.connect(DB)
    for law_id, law in LAWS.items():
        exists = db.execute("SELECT 1 FROM laws WHERE law_id=?", (law_id,)).fetchone()
        if exists:
            db.execute("UPDATE laws SET status=?, statement=? WHERE law_id=?", (law["status"], law["statement"], law_id))
            print(f"{law_id}: status={law['status']}")
        else:
            db.execute("INSERT INTO laws (law_id, source, source_ref, vars, relation, metric, statement, sign_params, status, alpha, beta) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (law_id, law["source"], law["source_ref"], law["vars"], "", law["metric"], law["statement"], law["sign_params"],
                        law["status"], law["alpha"], law["beta"]))
            print(f"{law_id}: 不存在，按快照插入")
    if dry:
        db.rollback()
        print("（试运行，未写库）")
    else:
        db.commit()
        print("已写库。改之前先备份：copy knowledge\lawlib.db backups\lawlib_backup_<日期>.db")
    db.close()


if __name__ == "__main__":
    apply(dry="--dry" in sys.argv)
