"""经逐条核对的项目规律。仅描述观测范围，不提供可直接套用的方向约束。

旧库仅在 ID、变量和已发布原文都匹配时使用新文本。保留自定义内容及退役状态。
alpha/beta 是旧版排序记分，只用于兼容既有选择门槛。
"""
from dataclasses import dataclass
from hashlib import sha256
import json


# 同一条目的早期 seed / integrate 两种措辞。用文本摘要识别历史数据，避免重放旧结论。
_EARLY = {
    "L001": ("48d7099cdae0c3a7", "b475e4c5fdcb27dd"),
    "L002": ("3d19ca73dcf48247", "7722b658be3b4e22"),
    "L003": ("4736deae9f852e3b", "544ff1d3a105552f"),
    "L004": ("02d56ce0c7b3888b", "f2e983a3a5dce85a"),
    "L005": ("c3b7348c244c9c31", "951e567b4b255eb6"),
    "L006": ("8585b85f7fe232b2", "ae2a1cab6d647a7c"),
    "L007": ("fe946b522a162d42",),
    "L008": ("e3fde7b2f36cfa47",),
}


@dataclass(frozen=True)
class Law:
    variables: tuple[str, ...]
    metric: str
    status: str
    source_ref: str
    statement: str
    legacy: str
    alpha: float
    beta: float
    source: str = "simulation"

    def matches(self, row):
        try:
            variables = json.loads(row["vars"])
        except (ValueError, TypeError):
            return False
        if variables != list(self.variables):
            return False
        text = row["statement"]
        if not isinstance(text, str):
            return False
        fingerprint = sha256(text.encode("utf-8")).hexdigest()[:16]
        return text == self.statement or fingerprint in (self.legacy, *_EARLY.get(row["law_id"], ()))


_AXIS = "12 腔 CST 仿真 sim_fa0e460ce7ab 与 sim_908fb5b4e621"
_SWEEPS = "2026-12-02 固定几何 CST 扫压 working_ratio_C12、working_ratio_ACO，各 7 点"

CATALOG = {
    "L001": Law(("Va", "cathode_r"), "效率与功率", "candidate", _AXIS + "，点 1、7、15、19",
                "电压与阴极半径的联合效应取决于工作点。基准主峰 5.325 GHz 时联合增加后效率读数约降 1 个百分点，"
                "5.7875 GHz 时约降 16 个百分点，后者效率相对波动约 48%。两组电压步长不同，且含不稳定点。"
                "不能假定联合改动保持效率，也不能把功率变化归因于单一变量。", "066e31cd72c71291", 3, 2.5),
    "L002": Law(("anode_cavity_r", "slot_angle"), "效率", "candidate", _AXIS + "，点 1、2、8、16",
                "减小腔半径与缝角的四点效率差分含不稳定读数。两组条件下差分分别约为 +40.35、−0.06 个百分点。"
                "不能据此认定普遍的补偿效应、显著性或场分布变化。", "db55eedd09eafd31", 2, 3),
    "L003": Law(("slot_z2",), "输出主峰频率", "active", _AXIS + "，点 10、11",
                "两个工作点均对称移动耦合缝两端，slot_z2 增加时 slot_z1 等量减小。"
                "对 slot_z2 坐标的局部差分约为 −0.234、−0.245 GHz/mm。若以全缝长 slot_z2−slot_z1 为横轴，"
                "斜率应减半。单端移动、换结构或换模时须重验，不能推定全域单调。", "d4df7411c46d6b14", 4, 1),
    "L004": Law(("anode_cavity_r",), "输出主峰频率", "active", _AXIS + "，点 2、3",
                "阳极腔半径在各基准值两侧各扰动 0.2 mm，主峰局部差分约为 −0.240、−0.406 GHz/mm。"
                "只描述这两组主峰，不等同于冷腔本征频率。换管、换模或改用阳极内半径时不得照搬。", "508a0a29d54409ec", 4, 1),
    "L005": Law(("Va", "Bz"), "电压与效率", "active", _SWEEPS,
                "每组磁场和几何固定，离散扫压中最高效率读数分别在 475 kV、209 kV。"
                "有限采样不能证明连续单峰，也没有隔离磁场效应。效率峰值与功率峰值需分别核查。", "d447b628c7a8f11f", 4, 1),
    "L006": Law(("cathode_r",), "输出功率", "candidate", "12 腔 CST 仿真 sim_908fb5b4e621，点 6、1、7",
                "阴极半径 10.8、11.0、11.2 mm 对应功率约 0.82、1.43、1.12 GW，最后一点效率相对波动约 63%。"
                "这些读数不支持单调增功率或固定死区。发射面积的变化不足以单独解释微波输出。", "aa5aaa2404d18afb", 1, 1),
    "L007": Law(("slot_angle", "slot_z2"), "同轴腔耦合与谱峰", "candidate",
                "《磁控管设计手册》第十三章，印刷 455、475 页（PDF 467、487）",
                "同轴磁控管的耦合隙缝会影响内外腔耦合和隙缝模。仅在有相应结构时可作机制假设。"
                "盲区外峰幅比不能识别模式或证明模式竞争，需场型、相位或独立模态证据。", "91c6eab37a820c9c", 3, 1,
                source="handbook"),
    "L008": Law(("Va", "cathode_r"), "名义电压比与效率", "active", _SWEEPS,
                "此处电压比是 |Va|/V_BH，按预设频率和本几何的 π 模估算。两组名义比 1.0 时效率约 53.86%、55.59%，"
                "1.3 时约 0.02%、0.34%。各仅一种几何。名义比与实测频率回算值、脉冲占空比须分开。"
                "0.9–1.3 是经验参考，不能判定起振、跳模或用作普适边界。", "593680fc2df60299", 55, 7),
}


def reviewed(row):
    """以原有状态为上限，已退役的条目不会因更新文案而重新启用。"""
    law = CATALOG.get(row["law_id"])
    if not law or not law.matches(row):
        return None
    status = law.status if row["status"] == "active" else row["status"]
    return dict(source=law.source, source_ref=law.source_ref, statement=law.statement,
                status=status, metric=law.metric, relation="conditional", sign_params="{}")
