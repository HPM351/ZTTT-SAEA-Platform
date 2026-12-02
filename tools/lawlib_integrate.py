"""规律库整合（12-02）：按这两天测过的结果重写条目，并新增工作比规律 L008。

改动原则：每条带“学习条件”（在哪根管子、什么范围测得），用相对量；换管时可能翻转的方向写明；
工作比规律来自两根管子的归档 + 前瞻性扫描 + 设计对照，证据计数如实写进 alpha/beta。
运行前备份：knowledge/lawlib.db → backups/lawlib_backup_<日期>.db（已做）。

用法: .venv/Scripts/python.exe tools/lawlib_integrate.py [--dry]
"""
import io
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DB = ROOT / "knowledge" / "lawlib.db"
NOW = time.strftime("%Y-%m-%dT%H:%M:%S")

UPDATES = {
    "L001": ("阴极半径与电压需联合调整维持 B-H 同步【12 腔窄框 Va 450–540 kV、cathode_r 10–12 mm 处的 19 点实验】："
             "单独升压效率降（实测 −17%），升压同时加大阴极半径几乎无损（−1%）且功率超线性。"
             "换管或换工作区时方向可能翻转：ACO FR 大阴极区（8.4–9 mm）升压效率降，小阴极区从阈值下方升压效率反而升。"
             "判断方法：按 π 模 Buneman-Hartree 阈值算工作比，窗口内（约 0.9–1.3）升压效率降，阈值下方升压效率升（见 L008）。"),
    "L002": ("阳极腔半径与耦合缝角联合调整时效率交互显著【12 腔窄框 anode_cavity_r 27.5–29.5、slot_angle 8.5–10.8 处测得】："
             "同减方向的交互实测 +40，符号翻转（单独扰动的预测 −35%，联合实测 +5.4%），涉及场分布重塑。"
             "幅度只在该窄框内有效；别的工作区未验证。"),
    "L003": ("耦合缝纵向长度增加 → 谐振频率下降【手册 p455 与 12 腔实测一致，12 腔窄框里是梯度最强的变量（−0.24 GHz/mm）】。"
             "幅度随腔体尺寸变，换管只能用方向。"),
    "L004": ("阳极谐振腔尺寸加大（腔容增大）→ 谐振频率下降【手册 p88；12 腔 −0.41 GHz/mm，ACO FR 腔深 −0.07 到 −0.08 GHz/mm，"
             "归档天然对照 41/45 对一致】。小腔的每毫米斜率大，大腔的小，幅度不能跨管搬。"),
    "L005": ("同步窗内效率对电压单峰，窗的位置由 π 模 Buneman-Hartree 阈值决定而不是绝对电压：峰值在阈值的 1.0–1.2 倍，"
             "1.3 倍以上不起振或跳模（见 L008）。12 腔窄框实测 450 kV→1.58 GW、499→2.19、509→1.76（工作比约 0.95–1.07），"
             "固定几何的电压扫描 475/523/570/618 kV → 54/51/45/0%（工作比 1.0/1.1/1.2/1.3）。"),
    "L006": ("阴极半径加大（发射面积增大）→ 输出功率上升【12 腔 cathode_r 8–14 mm；ACO FR 基准点附近（8.4 mm）反向：阴极加大功率降，"
             "稳定度 0.93；效率对阴极半径在两根管子上都为负（12 腔 −80 %/mm、ACO FR −10 %/mm）】。只在 12 腔的范围内可信，换管先查方向。"),
    "L007": ("耦合缝几何决定隙缝模位置与模式间隔【手册第十二章 p455/p487】：缝参数不当引发模式竞争/边带；"
             "频谱 side_ratio 可作观测量。12 腔上未做定量验证。"),
}
STATUS = {"L005": ("active", 4.0, 1.0), "L006": ("candidate", 1.0, 1.0)}   # L005 的单峰形状已被两根管子的扫描证实
L008 = {
    "law_id": "L008", "created_at": NOW, "source": "measured",
    "source_ref": ("两根管子归档（12 腔 200 点、ACO FR 161 点）+ 前瞻性电压扫描（working_ratio_sweep.py，12-02）"
                   "+ LLM 设计对照（aco_design_ab.py，48 次）+ 手册 p44/p45 + HPM 教材 p298；报告 reports/WORKING_RATIO_20261201.md"),
    "vars": '["Va", "cathode_r"]', "relation": "unimodal", "metric": "效率/起振",
    "statement": ("工作电压窗口（工作比 = Va ÷ π 模 Buneman-Hartree 阈值，阈值按实际频率和阴极半径算）："
                  "低于约 0.9 不起振或很弱；高效区紧贴阈值上方，1.0–1.1 倍效率最高（12 腔固定几何扫描 54%、ACO FR 56%）；"
                  "1.2 倍仍可用（45–51%）；约 1.25–1.3 倍以上突然不起振或跳模（两根管子 1.3 倍处全死）。"
                  "归档里 12 腔起振点工作比 0.86–1.30、无超过 1.3 的起振点，ACO FR 稳定点 0.87–1.3（大阴极低效点可到 1.6）。"
                  "机制：下边界是 π 模同步阈值，上边界与相邻模式的阈值有关（不精确）。给 LLM 的话给统计数比只给物理表述有效。"),
    "sign_params": ('{"shape": "window", "window": [0.9, 1.3], "peak": [1.0, 1.2], '
                    '"evidence": {"sweep_c12": "475/523/570/618/665 kV -> 54/51/45/0/0 %", '
                    '"sweep_aco": "209/230/251/272/292 kV -> 56/54/51/0.3/0.2 %", '
                    '"design_ab": "alive 36: 29 in window; dead 12: all outside; 7 alive-outside are large-cathode low-efficiency points", '
                    '"consistent": 55, "inconsistent": 7}}'),
    "status": "active", "alpha": 55.0, "beta": 7.0,
}


def main():
    dry = "--dry" in sys.argv
    db = sqlite3.connect(DB)
    before = {r[0]: r[1] for r in db.execute("SELECT law_id, statement FROM laws")}
    for law_id, statement in UPDATES.items():
        if dry:
            print(f"[{law_id}] {statement}\n")
            continue
        db.execute("UPDATE laws SET statement=?, source_ref=source_ref || '；12-02 按跨管测试补学习条件' WHERE law_id=?", (statement, law_id))
    for law_id, (status, a, b) in STATUS.items():
        if not dry:
            db.execute("UPDATE laws SET status=?, alpha=?, beta=? WHERE law_id=?", (status, a, b, law_id))
    exists = db.execute("SELECT 1 FROM laws WHERE law_id='L008'").fetchone()
    if not dry and not exists:
        db.execute("INSERT INTO laws (law_id, created_at, source, source_ref, vars, relation, metric, statement, sign_params, status, alpha, beta) "
                   "VALUES (:law_id, :created_at, :source, :source_ref, :vars, :relation, :metric, :statement, :sign_params, :status, :alpha, :beta)", L008)
    if not dry:
        db.commit()
    print("== 整合后：")
    for r in db.execute("SELECT law_id, vars, relation, metric, status, alpha, beta, statement FROM laws ORDER BY law_id"):
        cred = r[5] / max(r[5] + r[6], 1e-9)
        print(f"[{r[0]} {cred:.0%}{'' if r[4] == 'active' else '|候选'}] {r[7]}")
        print(f"      vars={r[1]} {r[2]} {r[3]}")
    db.close()
    print(("\n（试运行，未写库）" if dry else "\n已写库；备份在 backups/lawlib_backup_20261202.db"))


if __name__ == "__main__":
    main()
