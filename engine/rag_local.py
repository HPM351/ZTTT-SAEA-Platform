"""本地磁控管知识库（RAG）封装：零侵入查询，任何失败降级为空结果。

- 数据源: chromadb magnetron_handbook，含手册、论文集、HPM2 教材第 7 章和综述。
- search 保留原始检索结果。发给模型时必须经 format_evidence，避免直接使用断行公式和 OCR。
- 向量模型: Qwen3-Embedding-0.6B（1024 维，中英跨语言），文档侧 passage / 查询侧 query 提示
- 旧 6333 服务（bge-large-zh）与库向量空间不兼容，已停用
- 2026-12-04 起向量库放在项目内 knowledge/kb_data（项目外另有一份原件；手册文本只有这个库是载体，勿清库），路径随项目走
"""

import gc
import json
import sys
import threading
import time
from pathlib import Path

from project_config import get_rag_kb_dir, get_rag_model_dir, is_addon_enabled, mount_addon_paths
from engine.kb_evidence import chapter_label, format_evidence as format_evidence

KB_DIR = get_rag_kb_dir()
COLLECTION = "magnetron_handbook"
MODEL = str(get_rag_model_dir())

_MODEL = None
_MODEL_PATH = None
_MODEL_LOCK = threading.Lock()
_SEARCH_LOCK = threading.Lock()
_LAST_SEARCH = {}


def last_search(model_dir, kb_dir):
    """Report prior local searches only. Never open an index or load a model here."""
    with _SEARCH_LOCK:
        return dict(_LAST_SEARCH.get((str(model_dir), str(kb_dir)), {"state": "untested"}))


def _record_search(key, state, count=0, reason=""):
    with _SEARCH_LOCK:
        _LAST_SEARCH[key] = {"state": state, "count": count, "reason": reason, "at": time.time()}


def collection_pointer(directory):
    return Path(directory) / f"{COLLECTION}.active.json"


def active_collection(directory):
    try:
        return json.loads(collection_pointer(directory).read_text(encoding="utf-8"))["active"]
    except FileNotFoundError:
        return COLLECTION


def _get_model(model_path=None):
    global _MODEL, _MODEL_PATH
    model_path = str(model_path or get_rag_model_dir())
    if _MODEL is None or _MODEL_PATH != model_path:
        with _MODEL_LOCK:
            # 判两次：收尾复盘的 agent 会在几个线程里同时查知识库，都看到模型是空的就各加载一份（12-11 实测 4 份约 10 GB）
            if _MODEL is None or _MODEL_PATH != model_path:
                mount_addon_paths()
                import torch
                from sentence_transformers import SentenceTransformer  # 懒加载，失败由 search 降级兜底
                _MODEL = SentenceTransformer(model_path, model_kwargs={"dtype": torch.float32})
                _MODEL_PATH = model_path
    return _MODEL


def _trim_working_set():
    """清一次进程的工作集（Windows）：让进程里不再用的页退出物理内存。"""
    if sys.platform != "win32":
        return
    import ctypes
    ctypes.WinDLL("psapi").EmptyWorkingSet(ctypes.c_void_p(-1))


def unload_model():
    """用完把向量模型卸掉（一份约 2.7 GB，只有收尾复盘查知识库时用）。没加载过就什么都不做。
    卸完要清工作集（12-11 实测）：这个解释器的进程堆是段堆，释放后的中等块留在进程里不还给系统，
    只卸不清的话这些页还占着物理内存，下一个任务的 CST 求解器会报内存紧张。"""
    global _MODEL, _MODEL_PATH
    with _MODEL_LOCK:
        if _MODEL is None:
            return
        _MODEL = None
        _MODEL_PATH = None
    gc.collect()
    try:
        _trim_working_set()
    except Exception:  # noqa: BLE001 清不出来只是内存回得慢，不影响别的
        pass


def search(query, top_k=4):
    """语义检索手册/论文片段。返回 [{content, source, chapter, page, score}]；任何失败返回 []。"""
    key = None
    stage = "读取配置"
    try:
        if not is_addon_enabled("embedding"):
            return []
        model_path, kb_dir = str(get_rag_model_dir()), Path(get_rag_kb_dir())
        key = (model_path, str(kb_dir))
        stage = "读取向量库目录"
        if not kb_dir.is_dir():
            _record_search(key, "degraded", reason="找不到向量库目录")
            return []
        stage = "加载本地检索运行库"
        mount_addon_paths()
        import chromadb
        stage = "加载模型或生成向量"
        vec = _get_model(model_path).encode([query], prompt_name="query",
                                            normalize_embeddings=True).tolist()[0]
        stage = "打开本地向量库"
        client = chromadb.PersistentClient(path=str(kb_dir))
        col = client.get_collection(active_collection(kb_dir))
        stage = "查询向量库"
        results = col.query(query_embeddings=[vec], n_results=top_k)
        docs = (results.get("documents") or [[]])[0]
        metas = (results.get("metadatas") or [[]])[0]
        dists = (results.get("distances") or [[]])[0]
        hits = [{"content": d,
                 "source": (m or {}).get("source", ""),
                 "chapter": chapter_label(m or {}),
                 "page": (m or {}).get("page", ""),
                 "score": round(1 - dist, 4)}
                for d, m, dist in zip(docs, metas, dists)]
        _record_search(key, "success" if hits else "empty", len(hits))
        return hits
    except Exception:  # noqa: BLE001 检索失败不影响调用方，也不记录问题、文档或异常正文
        if key is not None:
            _record_search(key, "degraded", reason=stage + "失败")
        return []
