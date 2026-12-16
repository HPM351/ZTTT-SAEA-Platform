"""知识库全量重灌：Qwen3-Embedding-0.6B + 书签章节标签 + 论文全量 + 教材抽章。

用法: .venv/Scripts/python.exe tools/kb_rebuild.py [--dry-run | --rollback]
"""
import argparse
import hashlib
import json
import os
import re
import sys
from tempfile import mkstemp
import uuid
from pathlib import Path

from filelock import FileLock

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.rag_local import KB_DIR, COLLECTION, MODEL, active_collection, collection_pointer

ROOT = Path(__file__).resolve().parents[1]
LIT_DIR = Path(os.environ.get("HPM_LITERATURE_DIR") or ROOT.parent / "本地文献知识库")
ANDEEV = Path(os.environ.get("HPM_REVIEW_PDF") or
              ROOT / "experiments" / "llm_replay" / "out" / "kb_sizing" / "Andreev_RM_Review_2019.pdf")
HPM2 = LIT_DIR / "HPM2.pdf"
CHUNK_SIZE, OVERLAP = 640, 80  # Qwen3 长 ctx 下放宽块长度，减少公式被腰斩


def file_hash(path):
    return hashlib.md5(Path(path).read_bytes()[:1 << 20]).hexdigest()[:12]


def toc_chapter_map(doc):
    """书签 -> {页码: 章节名}，取顶级书签（level 1）。"""
    pages = {}
    toc = doc.get_toc()
    for level, title, page in toc:
        if level == 1:
            pages[page] = re.sub(r"\s+", " ", title.strip())[:40]
    return pages


def chapter_for_page(chapter_starts, page):
    name = "未知章节"
    for start in sorted(chapter_starts):
        if start <= page:
            name = chapter_starts[start]
        else:
            break
    return name


def chunk_text(text, size=CHUNK_SIZE, overlap=OVERLAP):
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        chunk = text[start:end]
        if end < len(text):
            last_break = max(chunk.rfind("。"), chunk.rfind(". "), chunk.rfind("\n"))
            if last_break > size * 0.3:
                chunk, end = chunk[:last_break + 1], start + last_break + 1
        chunk = chunk.strip()
        if len(chunk) > 30:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = end - overlap
    return chunks


def load_pages(pdf_path, page_range=None, chapter_override=None):
    import pymupdf as fitz
    doc = fitz.open(str(pdf_path))
    if page_range and doc.page_count < page_range[1]:
        doc.close()
        raise ValueError(f"文档未覆盖指定页码: {pdf_path}")
    chapters = toc_chapter_map(doc)
    pages = []
    for i, page in enumerate(doc, start=1):
        if page_range and not (page_range[0] <= i <= page_range[1]):
            continue
        text = page.get_text("text").strip()
        if len(text) > 60:
            chapter = chapter_override or chapter_for_page(chapters, i)
            pages.append({"page": i, "text": text, "chapter": chapter})
    doc.close()
    return pages


# HPM2 无书签；第 7 章 Relativistic Magnetrons and MILOS = PDF 278-339（第 8 章起于 340，已实测）
HPM2_RANGE = (278, 339)


def collect_documents():
    """返回 [{source, pdf, page_range, chapter}] 待灌清单。"""
    jobs = [{"source": "Andreev_相对论磁控管综述2019", "pdf": ANDEEV, "page_range": None,
             "chapter": "全文"}]
    # 扫描手册依赖原库中已转录的正文。重建会保留缺少替代输入的原有来源。
    jobs.append({"source": "HPM2教材_第7章相对论磁控管", "pdf": HPM2, "page_range": HPM2_RANGE,
                 "chapter": "Ch7 Relativistic Magnetrons and MILOS"})
    skip = {HPM2.name.lower()}
    for pdf in sorted(LIT_DIR.glob("*.pdf")):
        if pdf.name.lower() in skip or pdf.name.endswith(" .pdf"):
            continue
        jobs.append({"source": pdf.stem, "pdf": pdf, "page_range": None, "chapter": "全文"})
    return jobs


def read_chunks(jobs):
    print(f"待灌来源 {len(jobs)} 个")
    all_chunks = []
    for j in jobs:
        if not Path(j["pdf"]).is_file():
            raise FileNotFoundError(j["pdf"])
        pages = load_pages(j["pdf"], j["page_range"], chapter_override=j.get("chapter"))
        n = 0
        for p in pages:
            for c in chunk_text(p["text"]):
                all_chunks.append({"source": j["source"], "chapter": p["chapter"], "page": p["page"], "text": c})
                n += 1
        if n == 0:
            raise ValueError(f"来源没有可入库的正文: {j['source']}")
        rng = f"p{j['page_range'][0]}-{j['page_range'][1]}" if j["page_range"] else "全文"
        print(f"  {j['source']}: {len(pages)}页 {n} chunks ({rng})")
    print(f"\n总 chunks: {len(all_chunks)}")
    if not all_chunks:
        raise ValueError("重建输入为空")
    return all_chunks


def previous_documents(collection, replaced_sources):
    """Retain original text and metadata for sources with no new input."""
    count = collection.count()
    for offset in range(0, count, 256):
        page = collection.get(limit=256, offset=offset, include=["documents", "metadatas"])
        expected = min(256, count - offset)
        if any(len(page[field]) != expected for field in ("ids", "documents", "metadatas")):
            raise ValueError("旧索引读取不完整")
        for document, meta in zip(page["documents"], page["metadatas"]):
            if not document or not meta or not meta.get("source"):
                raise ValueError("旧索引存在缺失正文或来源的记录")
            if meta["source"] not in replaced_sources:
                yield document, meta


def publish(directory, active, previous):
    pointer = collection_pointer(directory)
    fd, filename = mkstemp(dir=directory)
    tmp = Path(filename)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump({"active": active, "previous": previous}, fp)
            fp.flush()
            os.fsync(fp.fileno())
        tmp.replace(pointer)
    finally:
        tmp.unlink(missing_ok=True)


def rebuild(client, directory, model, chunks):
    from chromadb.errors import NotFoundError

    if not chunks:
        raise ValueError("重建输入为空")
    documents = [(c["text"], {k: c[k] for k in ("source", "chapter", "page")}) for c in chunks]
    with FileLock(str(collection_pointer(directory)) + ".lock", timeout=0):
        old_name = active_collection(directory)
        try:
            old = client.get_collection(old_name)
        except NotFoundError:
            if collection_pointer(directory).exists():
                raise
            old = None
        if old is not None:
            sources = {c["source"] for c in chunks}
            documents.extend(previous_documents(old, sources))
        name = f"{COLLECTION}_{uuid.uuid4().hex}"
        col = client.create_collection(name)
        try:
            for i in range(0, len(documents), 32):
                batch = documents[i:i + 32]
                texts, metadata = zip(*batch)
                vectors = model.encode(list(texts), prompt_name="document",
                                       normalize_embeddings=True, show_progress_bar=False).tolist()
                col.add(ids=[f"q3_{i + k}" for k in range(len(batch))],
                        documents=list(texts), metadatas=list(metadata), embeddings=vectors)
            if col.count() != len(documents):
                raise ValueError("新索引条数不一致，原索引仍在使用")
            publish(directory, name, old_name if old is not None else None)
        except Exception:
            if active_collection(directory) != name:
                client.delete_collection(name)
            raise
        print(f"入库完成: {len(documents)} 条，已切换到 {name}")


def rollback(client, directory):
    with FileLock(str(collection_pointer(directory)) + ".lock", timeout=0):
        state = json.loads(collection_pointer(directory).read_text(encoding="utf-8"))
        previous = state.get("previous")
        if not previous:
            raise ValueError("没有可回退的旧索引")
        client.get_collection(previous)
        publish(directory, previous, state["active"])


def main(dry=False, undo=False):
    if not undo:
        chunks = read_chunks(collect_documents())
        if dry:
            return
    import chromadb
    client = chromadb.PersistentClient(path=str(KB_DIR))
    if undo:
        rollback(client, KB_DIR)
        return
    import torch
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL, model_kwargs={"dtype": torch.float32})
    rebuild(client, KB_DIR, model, chunks)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--rollback", action="store_true", help="切回上一次使用的索引")
    args = ap.parse_args()
    main(args.dry_run, args.rollback)
