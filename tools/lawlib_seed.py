"""规律库初始化与种子数据：knowledge/lawlib.db

来源分三档：
- measured: 本平台实测（19 点交互项/电压微扫），alpha 已累积极证据
- handbook: 设计手册/教材锚定（KB 检索出处），candidate 状态待用户审
- paper:    文献锚定
退役双轨制（2026-11-23 与用户定稿）：
- 失活 dormant: >=5 次使用 0 confirmed 且无 violated（平庸）
- 证伪 falsified: >=2 个不同任务各自显著反号（|交互|>0.3x|主效应和|），注记失效范围，不删除
"""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "knowledge" / "lawlib.db"

LAWS = [
    # ---- measured：实测补偿律（活跃）----
    dict(law_id="L001", source="measured", source_ref="sim_fa0e460ce7ab 19点交互 + Andreev_X-band_RM p2(B-H式含 ra²−rc²)",
         vars=["Va", "cathode_r"], relation="compensating", metric="效率/功率",
         statement="阴极几何与电压需联合调整维持 B-H 同步：Va+ 单独抬压效率骤降(实测-17%)，与 cathode_r+ 联合几乎无损(实测-1%)且功率超线性(+0.69 vs OAT预测+0.39)",
         sign_params={"interaction_sign": {"(+,+)": "positive", "(-,-)": "negative"},
                      "evidence": {"eff_interact": [16.3, -32.1], "power_interact": [0.299, -0.285]}},
         status="active", alpha=3.0, beta=1.0),
    dict(law_id="L002", source="measured", source_ref="sim_fa0e460ce7ab 19点交互 + 磁控管设计手册第十二章p455(耦合缝-模式结构)",
         vars=["anode_cavity_r", "slot_angle"], relation="compensating", metric="效率",
         statement="腔半径与耦合缝角联合调整时效率交互显著(实测-/-方向交互+40，符号翻转：OAT预测-35%，联合实测+5.4%)，涉及场分布重塑",
         sign_params={"interaction_sign": {"(-,-)": "positive"},
                      "evidence": {"eff_interact": 40.3, "ratio": 1.16}},
         status="active", alpha=3.0, beta=1.0),
    # ---- handbook/实测双重锚定的单调律 ----
    dict(law_id="L003", source="measured", source_ref="手册p455(隙缝加长频率下降) + sim_fa0e460ce7ab OAT梯度-2.813(七变量最强)",
         vars=["slot_z2"], relation="monotone", metric="频率",
         statement="耦合缝纵向长度增加 -> 谐振频率下降（文献与实测符号一致，本机梯度最强）",
         sign_params={"sign": "negative", "evidence": {"oat_grad": -2.813}},
         status="active", alpha=2.0, beta=1.0),
    dict(law_id="L004", source="measured", source_ref="手册p88(腔尺寸决定波长) + sim_fa0e460ce7ab OAT梯度-1.677",
         vars=["anode_cavity_r"], relation="monotone", metric="频率",
         statement="阳极谐振腔半径增加（腔容增大）-> 谐振频率下降",
         sign_params={"sign": "negative", "evidence": {"oat_grad": -1.677}},
         status="active", alpha=2.0, beta=1.0),
    # ---- candidate：文献锚定待审 ----
    dict(law_id="L005", source="handbook", source_ref="HPM2教材第7章p292(B过高电子过慢失谐) + sim_fa0e460ce7ab 电压微扫450/489/499/509kV",
         vars=["Va", "Bz"], relation="unimodal", metric="效率",
         statement="同步窗内效率对电压单峰：实测冠军结构 450kV->1.58GW, 499kV->2.19GW, 509kV->1.76GW；窗位置随几何漂移（补偿见L001）",
         sign_params={"shape": "unimodal", "evidence": {"vscan_gw": [1.583, 1.995, 2.193, 1.758]}},
         status="candidate", alpha=1.0, beta=1.0),
    dict(law_id="L006", source="handbook", source_ref="手册第三章p60(互作用空间尺寸-伏安特性) + OAT梯度+6.153",
         vars=["cathode_r"], relation="monotone", metric="功率",
         statement="阴极半径增加(发射面积增大) -> 输出功率上升；窄框最优与宽框#56均贴 cathode_r 高值区(12.0-12.14)",
         sign_params={"sign": "positive", "evidence": {"oat_grad": 6.153}},
         status="candidate", alpha=1.0, beta=1.0),
    dict(law_id="L007", source="handbook", source_ref="手册第十二章p455/p487(隙缝模-耦合缝长度-模式间隔)",
         vars=["slot_angle", "slot_z2"], relation="qualitative", metric="模式竞争",
         statement="耦合缝几何决定隙缝模位置与模式间隔：缝参数不当引发模式竞争/边带；频谱 side_ratio 可作观测量",
         sign_params={},
         status="candidate", alpha=1.0, beta=1.0),
]


def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DB))
    db.executescript("""
    CREATE TABLE IF NOT EXISTS laws (
      law_id TEXT PRIMARY KEY, created_at TEXT,
      source TEXT, source_ref TEXT,
      vars TEXT, relation TEXT, metric TEXT,
      statement TEXT, sign_params TEXT,
      status TEXT, alpha REAL, beta REAL);
    CREATE TABLE IF NOT EXISTS law_usage (
      usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
      law_id TEXT, ts TEXT, task_id TEXT,
      binding TEXT, applied_as TEXT,
      outcome TEXT DEFAULT 'no_data', evidence TEXT);
    """)
    now = datetime.now().isoformat(timespec="seconds")
    for law in LAWS:
        db.execute("INSERT OR REPLACE INTO laws VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (law["law_id"], now, law["source"], law["source_ref"],
                    json.dumps(law["vars"], ensure_ascii=False), law["relation"], law["metric"],
                    law["statement"], json.dumps(law["sign_params"], ensure_ascii=False),
                    law["status"], law["alpha"], law["beta"]))
    db.commit()
    n = db.execute("SELECT COUNT(*) FROM laws").fetchone()[0]
    db.close()
    print(f"lawlib.db 初始化完成: {n} 条规律 -> {DB}")


if __name__ == "__main__":
    init()
