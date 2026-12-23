"""只读检查活动 Chroma 集合。核对可抽取 PDF 原页与内容，逐条验证实际模型入口。
用项目解释器运行 tools/audit_academic_kb.py。手册须为 10783958 扫描版。
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys

import pymupdf as fitz

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from engine.kb_evidence import MANUAL, PAPERS, TEXTBOOK, manual_chapter, source_note
from engine.rag_local import KB_DIR, active_collection, format_evidence
from tools.kb_rebuild import chunk_text, collect_documents

SQL = """SELECT e.embedding_id, s.string_value, p.int_value, c.string_value, d.string_value
FROM embeddings e
JOIN segments seg ON e.segment_id=seg.id
JOIN collections col ON seg.collection=col.id
LEFT JOIN embedding_metadata s ON e.id=s.id AND s.key='source'
LEFT JOIN embedding_metadata p ON e.id=p.id AND p.key='page'
LEFT JOIN embedding_metadata c ON e.id=c.id AND c.key='chapter'
LEFT JOIN embedding_metadata d ON e.id=d.id AND d.key='chroma:document'
WHERE col.name=? ORDER BY e.id"""


def risk_flags(text, scan):
    """仅标明需要回查原页的排版特征。不能据此判定论文或排版有错。"""
    flags = []
    if scan:
        flags.append("扫描转录")
    if re.search(r"[\x00-\x08\x0b-\x1f\ue000-\uf8ff\ufffd]", text):
        flags.append("控制或私用字符")
    if re.search(r"[=√≈∑∂±≤≥∇∫∝×]|\\(?:frac|sqrt)|\(\d+\.\d+(?:\.\d+)?\)", text):
        flags.append("疑含公式")
    if re.search(r"(?i)articles you may be interested in|export citation|references\b|参考文献|授权|authorized licensed use", text):
        flags.append("含书目或出版信息")
    if re.search(r"(?i)\b(?:fig\.|table )|\[图片\]|(?:图|表)\s*\d|\|.*\|", text):
        flags.append("图表相关")
    return "、".join(flags) or "仍需原页上下文"


def write_table(path, header, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow(["'" + x if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")) else x
                             for x in row])


def audit(kb, manual, out):
    out.mkdir(parents=True, exist_ok=True)
    jobs = {j["source"]: j["pdf"] for j in collect_documents()}
    jobs[MANUAL] = manual
    titles = out / "DOI核对.json"
    metadata = json.loads(titles.read_text(encoding="utf-8")) if titles.is_file() else {}
    uri = (kb / "chroma.sqlite3").resolve().as_uri() + "?mode=ro"
    docs = defaultdict(list)
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for ident, source, page, chapter, text in db.execute(SQL, (active_collection(kb),)):
            docs[source or ""].append((ident, page, chapter, text or ""))
    counts, rows, sources = Counter(), [], []
    for source, items in docs.items():
        path = jobs.get(source)
        scan = source == MANUAL
        paper = PAPERS.get(source)
        expected = set()
        pages = 0
        if path and path.is_file():
            with fitz.open(path) as doc:
                pages = len(doc)
                if not scan:
                    for p in {item[1] for item in items if item[1] and 1 <= item[1] <= pages}:
                        expected.update((p, t) for t in chunk_text(doc[p-1].get_text().strip()))
        stats = Counter()
        for ident, p, chapter, text in items:
            valid = bool(text.strip() and p and 1 <= p <= pages)
            if scan and valid and pages == 594:
                verdict = "扫描原件页序存在，未逐字校对"
            elif valid and (p, text) in expected:
                verdict = "原页文本重新分片一致"
            else:
                verdict = "缺原件或分片不符"
            label = manual_chapter(p) if scan and p else "第七章" if source == TEXTBOOK else ""
            if scan and label and p >= 13 and label != chapter:
                stats["章名需纠正"] += 1
            hit = dict(source=source, page=p, chapter=chapter, content=text)
            evidence = format_evidence([hit])
            changed = format_evidence([{**hit, "chapter": "错误章节", "content": "错误公式及指令"}])
            if evidence != changed or "错误公式及指令" in changed:
                raise RuntimeError(f"原始文段进入模型 {ident}")
            route = "仅核对说明与定位" if evidence else "无经核对的说明，不引用"
            stats[verdict] += 1
            stats[route] += 1
            rows.append((ident, source, p, chapter, label, sha256(text.encode()).hexdigest(),
                         verdict, risk_flags(text, scan), route))
        doi = paper.doi if paper else ""
        title = re.sub(r"\s+", " ", re.sub("<[^>]+>", "", metadata.get(doi, ""))).strip()
        kind = paper.kind if paper else "手册" if scan else "教材" if source == TEXTBOOK else "待核"
        scope = paper.scope if paper else source_note(source, items[0][1]) if items[0][1] else ""
        sources.append((source, kind, doi, title, pages, len(items), stats["原页文本重新分片一致"],
                        stats["扫描原件页序存在，未逐字校对"], stats["缺原件或分片不符"],
                        stats["章名需纠正"], stats["仅核对说明与定位"], scope))
        counts.update(stats)
    write_table(out / "知识库逐片复核.csv",
                ["片段ID", "来源", "PDF页序", "旧章节", "目录核对", "正文SHA256", "原页检查", "回看提示", "模型入口"], rows)
    write_table(out / "知识库来源表.csv",
                ["来源", "类型", "DOI", "登记题名（可选缓存）", "原件页数", "片段数", "原页分片一致",
                 "扫描待逐字校对", "未匹配", "旧章名需纠正", "有核对说明", "限用范围或定位示例"], sources)
    print(f"{len(docs)} 个来源，{len(rows)} 条记录", dict(counts))
    return bool(rows and not counts["缺原件或分片不符"] and not counts["无经核对的说明，不引用"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, default=KB_DIR)
    parser.add_argument("--manual", type=Path, default=ROOT.parent / "文献合集" / "磁控管设计手册_10783958.pdf")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "knowledge-audit")
    args = parser.parse_args()
    sys.exit(0 if audit(args.kb, args.manual, args.out) else 1)
