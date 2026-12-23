"""本地检索与可引用的陈述分离，供工具复盘和直接复盘共用。

原片段经常截断公式、夹带书目、表格或推荐阅读。只把它们当定位线索。
专题说明与文献范围来自固定版本的原页，与检索分数、片段里的措辞及书签无关。
"""
import re

from .kb_sources import PAPERS

MANUAL = "磁控管设计手册"
TEXTBOOK = "HPM2教材_第7章相对论磁控管"
REVIEW = "Andreev_相对论磁控管综述2019"

# 扫描版 10783958 的目录（PDF 4–12），正文印刷页 = PDF 页序 − 12。
# 旧书签漏掉 7 章，还有第 4 章提前一页的问题。
CHAPTERS = (
    (1, "封面、说明与目录"), (13, "第一章 绪论"), (27, "第二章 基本工作原理"),
    (53, "第三章 互作用空间的设计计算"), (86, "第四章 谐振系统的设计计算"),
    (141, "第五章 能量输出器的设计"), (204, "第六章 阴极及其组件的设计"),
    (241, "第七章 磁路设计"), (261, "第八章 调谐机构的设计"),
    (303, "第九章 冷却系统的设计"), (332, "第十章 冷测"),
    (377, "第十一章 热测及常见现象分析"), (420, "第十二章 连续波磁控管的设计"),
    (464, "第十三章 同轴磁控管的设计"), (512, "第十四章 电压调谐磁控管的设计"),
    (562, "附录及书末资料"),
)


def manual_chapter(page):
    if 1 <= page <= 594:
        return next(title for start, title in reversed(CHAPTERS) if page >= start)
    return ""


def chapter_label(meta):
    """保留自建来源的标签，按已核对的目录修正两本书的显示。"""
    page = str(meta.get("page", ""))
    if re.fullmatch(r"[1-9][0-9]{0,3}", page):
        if meta.get("source") == MANUAL:
            return manual_chapter(int(page))
        if meta.get("source") == TEXTBOOK and 278 <= int(page) <= 339:
            return "Ch7 Relativistic Magnetrons and MILOS"
    return meta.get("chapter", "")


# 独立核对的专题说明。匹配查询或直接命中对应原页时才显示。
# 页序按本地文件计数，DOI 用于定位期刊版本。引用范围只及说明中的物理背景。
_BOOK = "High Power Microwaves 第 2 版"
_REV = "Andreev 等综述 DOI 10.1063/1.5100028"
TOPICS = (
    (r"Hull|截止电压|磁绝缘|截止磁场", REVIEW, (7,),
     _REV + " 式 (1)，PDF 7",
     "零初速、均匀轴向场、光滑同轴圆柱近似下 d_e=(r_a²−r_c²)/(2r_a)，r_a 为阳极内半径，r_c 为阴极半径。"
     "在 SI 制下 B_H=(m_e c/(e d_e))√(γ²−1)，γ=1+e|V|/(m_e c²)，e 取正值。"
     "这是磁绝缘的参考条件，单靠它不能判定起振或峰值效率。"),
    (r"Buneman|Hartree|\bB[-_ ]?H\b|V_BH|工作比|同步条件|工作电压", TEXTBOOK, (291, 292),
     _BOOK + " 式 (7.8)，印刷 273 页，PDF 292。另见 " + _REV + " 式 (2)",
     "Buneman–Hartree 近似假设轴向磁场并忽略轴向几何变化。ωₙ 为对应方位模自身的角频率。"
     "用目标中心频率代入只得名义参考，不可由此辨认工作模或把同一频率套给所有模式。"),
    (r"工作比|占空|duty[ -]?(cycle|factor)|working[ _-]?ratio", MANUAL, (378,),
     "《磁控管设计手册》印刷 366 页，PDF 378",
     "脉冲工作比为脉宽除以重复周期。项目中的名义电压比 |Va|/V_BH 是另行定义的量，"
     "其经验窗口不能引作手册结论。"),
    (r"π[ -]?模|模式竞争|模态|杂模|方位模|相位差|mode competition|side_ratio", TEXTBOOK, (286,),
     _BOOK + " §7.3.1，PDF 286。另见 " + _REV + " PDF 7",
     "耦合腔的不同本征模式具有相应的频率和场型。理想等周期结构的 π 模相邻腔相位差为 π。"
     "单端口峰幅比无法给出该相位关系，须结合场型或相位数据。"),
    (r"效率|提取|轴向漏|efficien|extraction", TEXTBOOK, (319,),
     _BOOK + " §7.5.3 式 (7.21)，PDF 319",
     "从束流到辐射端的效率涉及微波产生、功率提取、可能的模式转换和天线环节。"
     "轴向电流损失会影响微波产生效率。比较前需统一输入电流、输出参考面和时窗。"),
    (r"阴阳极.*比|阴[极-]*阳极直径比|阴极半径|cathode_r|σ|sigma", MANUAL, (56, 57),
     "《磁控管设计手册》印刷 44 页表 3.2 和式 (3.3.2)，PDF 56",
     "阴阳极直径比 σ=r_c/r_a 的近似式 σ≈0.85−3.83/N 是普通磁控管经验参考，N 为腔数。"
     "表中实例范围与经验式须分开，均不能给出相对论磁控管的硬边界。"),
    (r"工作线|波长|阳极直径", MANUAL, (63,),
     "《磁控管设计手册》印刷 51 页式 (3.7.2)，PDF 63",
     "普通磁控管工作线采用厘米、伏、高斯。反解波长可能有多个代数解，"
     "不能代替冷腔本征模求解或热测频率。"),
    (r"同轴腔|内外腔|耦合[隙缝]|缝长|缝宽|slot[_ -]?(z|angle|length|width)", MANUAL, (467, 487),
     "《磁控管设计手册》第十三章印刷 455、475 页，PDF 467、487",
     "同轴磁控管的隙缝与内外腔耦合及隙缝模有关。此说明要求相应的内外腔结构。"
     "不能据此给其他提取结构的频率斜率定号。"),
)


def source_note(source, page):
    """提供出处的研究范围，定位页不等于论据所在页。未知或越界记录不提供内容。"""
    if source == MANUAL:
        chapter = manual_chapter(page)
        if chapter:
            return f"《磁控管设计手册》{chapter}，PDF {page}。扫描件定位，勿引用 OCR 数值或公式。"
    if source == TEXTBOOK and 278 <= page <= 339:
        return (f"{_BOOK} 第 7 章，PDF {page}。含相对论磁控管、磁绝缘线振荡器与正交场放大器，"
                "移用前先区分器件。")
    paper = PAPERS.get(source)
    if paper and 1 <= page <= paper.last_page:
        note = f"{paper.kind} DOI {paper.doi}（据题名和摘要）。{paper.scope}"
        if paper.kind in ("其他器件", "传输部件", "耦合部件"):
            note += "仅供对应器件或部件背景，不支持磁控管整管性能结论。"
        return note
    return ""


def format_evidence(hits, query=""):
    """模型唯一的知识库呈现入口。检索结果只选取独立说明，外部文段不能写入提示。"""
    sources, pages = {}, set()
    for hit in hits or ():
        if not isinstance(hit, dict) or not isinstance(hit.get("source"), str):
            continue
        source = hit["source"]
        raw = str(hit.get("page", ""))
        if not re.fullmatch(r"[1-9][0-9]{0,3}", raw):
            continue
        page = int(raw)
        note = source_note(source, page)
        if note:
            pages.add((source, page))
            sources.setdefault(note, None)
    if not sources:
        return ""
    out = ["仅引用与问题相符的内容。检索相似度不代表可信度。以下均为资料概述与适用性提示，"
           "不能替代本次仿真、证明因果或推定最优参数。"]
    topics = [f"- {ref}。{note}" for pattern, source, loc, ref, note in TOPICS
              if re.search(pattern, str(query), flags=re.I) or any((source, p) in pages for p in loc)]
    if topics:
        out.extend(["经核对的专题说明与出处（独立于命中页）", *topics])
    out.append("相关来源（论文仅可引用题名与摘要支持的研究范围，书籍命中页仅供定位，勿据此补写数值或公式）")
    out.extend(f"- {note}" for note in sources)
    return "\n".join(out)
