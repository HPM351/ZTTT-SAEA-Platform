#!/usr/bin/env python3
"""本地 RAG 知识库查询脚本（磁控管设计手册 + 相对论磁控管论文集，向量库在项目内 knowledge/kb_data）。

使用方法（必须用项目虚拟环境的 Python，并设 PYTHONIOENCODING=utf-8）:
    set PYTHONIOENCODING=utf-8
    .venv\\Scripts\\python.exe tools\\kb_search.py "阴极加热功率怎么计算"
    .venv\\Scripts\\python.exe tools\\kb_search.py "模式竞争抑制" --top 3
    .venv\\Scripts\\python.exe tools\\kb_search.py "效率优化" --top 10 --json

系统 Python 的 google.protobuf 过旧，chromadb 导入会失败并静默返回空。2026-12-04 从工作区的 tools/kb_search.py 搬进项目，
库路径和模型路径都跟着项目走。
"""

import argparse
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import json
import time
from pathlib import Path

import chromadb
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.kb_evidence import chapter_label
from engine.rag_local import KB_DIR, MODEL as MODEL_NAME, active_collection, format_evidence


def load_model():
    print(f"Loading model {MODEL_NAME}...", file=sys.stderr)
    t0 = time.time()
    model = SentenceTransformer(MODEL_NAME)
    print(f"Model loaded in {time.time()-t0:.1f}s", file=sys.stderr)
    return model


def search(query: str, top_k: int = 5, output_json: bool = False, evidence: bool = False):
    model = load_model()
    client = chromadb.PersistentClient(path=str(KB_DIR))
    col = client.get_collection(active_collection(KB_DIR))

    t0 = time.time()
    q_emb = model.encode([query], prompt_name="query", normalize_embeddings=True).tolist()
    results = col.query(query_embeddings=q_emb, n_results=top_k)
    elapsed = time.time() - t0

    docs = results["documents"][0]
    metas = results["metadatas"][0]
    dists = results["distances"][0]
    ids = results["ids"][0]

    if evidence:
        print(format_evidence(metas, query) or "无可核对的资料。")
        return
    if output_json:
        out = []
        for i in range(len(docs)):
            out.append({
                "id": ids[i],
                "score": round(1 - dists[i], 4),
                "source": metas[i].get("source", ""),
                "chapter": chapter_label(metas[i]),
                "page": metas[i].get("page", ""),
                "content": docs[i],
            })
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print(f"\n查询: {query}")
    print("以下为检索原文，可能存在转录错误和断行公式。分数仅供排序。--evidence 显示模型可见的资料。")
    print(f"检索耗时: {elapsed*1000:.0f}ms | 返回 {len(docs)} 条\n")
    print("=" * 60)

    for i in range(len(docs)):
        score = 1 - dists[i]
        meta = metas[i]
        src = meta.get("source", "未知来源")
        ch = chapter_label(meta)
        pg = meta.get("page", "")
        header = f"[{i+1}] {src}"
        if ch and ch != "未知章节":
            header += f" | {ch}"
        if pg:
            header += f" | PDF {pg}"
        header += f"  (score={score:.4f})"
        print(header)
        print("-" * 60)
        print(docs[i])
        print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="本地 RAG 知识库查询")
    parser.add_argument("query", help="查询内容")
    parser.add_argument("--top", type=int, default=5, help="返回条数 (default 5)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="原始片段 JSON 格式输出")
    mode.add_argument("--evidence", action="store_true", help="按复盘提示的资料范围输出")
    args = parser.parse_args()
    search(args.query, args.top, args.json, args.evidence)
