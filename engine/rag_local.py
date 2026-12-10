"""本地磁控管知识库（RAG）封装：零侵入查询，任何失败降级为空结果。

2026-11-22 重灌后配置：
- 数据源: chromadb magnetron_handbook（62 来源 / ~3500 chunks：设计手册带章节标签
  + 相对论磁控管论文集 F:\\本地文献知识库 + HPM2 教材第7章 + Andreev 综述）
- 向量模型: Qwen3-Embedding-0.6B（1024 维，中英跨语言），文档侧 passage / 查询侧 query 提示
- 旧 6333 服务（bge-large-zh）与库向量空间不兼容，已停用
- 2026-12-04 起向量库放在项目内 knowledge/kb_data（原件留在 C:\\Users\\11363\\.zcode\\openclaw-workspace\\kb_data 当第二份；
  手册文本只有这个库是载体，勿清库），路径随项目走
"""

import json
from pathlib import Path

from project_config import get_rag_kb_dir, get_rag_model_dir, is_addon_enabled, mount_addon_paths

KB_DIR = get_rag_kb_dir()
COLLECTION = "magnetron_handbook"
MODEL = str(get_rag_model_dir())

_MODEL = None
_MODEL_PATH = None


def collection_pointer(directory):
    return Path(directory) / f"{COLLECTION}.active.json"


def active_collection(directory):
    try:
        return json.loads(collection_pointer(directory).read_text(encoding="utf-8"))["active"]
    except FileNotFoundError:
        return COLLECTION


def _get_model():
    global _MODEL, _MODEL_PATH
    model_path = str(get_rag_model_dir())
    if _MODEL is None or _MODEL_PATH != model_path:
        mount_addon_paths()
        import torch
        from sentence_transformers import SentenceTransformer  # 懒加载，失败由 search 降级兜底
        _MODEL = SentenceTransformer(model_path, model_kwargs={"dtype": torch.float32})
        _MODEL_PATH = model_path
    return _MODEL


def search(query, top_k=4):
    """语义检索手册/论文片段。返回 [{content, source, chapter, page, score}]；任何失败返回 []。"""
    if not is_addon_enabled("embedding"):
        return []
    try:
        mount_addon_paths()
        import chromadb
        kb_dir = get_rag_kb_dir()
        if not kb_dir.exists():
            return []
        vec = _get_model().encode([query], prompt_name="query",
                                  normalize_embeddings=True).tolist()[0]
        client = chromadb.PersistentClient(path=str(kb_dir))
        col = client.get_collection(active_collection(kb_dir))
        results = col.query(query_embeddings=[vec], n_results=top_k)
        docs = (results.get("documents") or [[]])[0]
        metas = (results.get("metadatas") or [[]])[0]
        dists = (results.get("distances") or [[]])[0]
        return [{"content": d,
                 "source": (m or {}).get("source", ""),
                 "chapter": (m or {}).get("chapter", ""),
                 "page": (m or {}).get("page", ""),
                 "score": round(1 - dist, 4)}
                for d, m, dist in zip(docs, metas, dists)]
    except Exception:  # noqa: BLE001 红线：RAG 不可用时静默降级
        return []
