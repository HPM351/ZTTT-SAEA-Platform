"""收尾复盘查知识库用的向量模型（12-11 后端涨到 10 GB 的教训）：
并发首次加载只加载一份；复盘做完卸掉并清工作集；卸载出任何问题都不影响任务收尾。"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import rag_local, task_bo  # noqa: E402


def fake_sentence_transformers(built, seconds=0.0):
    class FakeModel:
        def __init__(self, path, model_kwargs=None):
            time.sleep(seconds)                      # 加载要几秒：四个线程都会撞进构造函数，除非加载是排队的
            built.append((path, model_kwargs))

    return SimpleNamespace(SentenceTransformer=FakeModel)


class ModelLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.built = []
        self.addCleanup(setattr, rag_local, "_MODEL", None)
        self.addCleanup(setattr, rag_local, "_MODEL_PATH", None)
        stack = [
            patch.object(rag_local, "mount_addon_paths"),
            patch.dict(sys.modules, {"torch": SimpleNamespace(float32="float32"),
                                     "sentence_transformers": fake_sentence_transformers(self.built, seconds=0.2)}),
        ]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        rag_local._MODEL = None
        rag_local._MODEL_PATH = None

    def test_concurrent_first_loads_build_one_model(self):
        gate = threading.Barrier(4)
        results = []

        def worker():
            gate.wait(timeout=5)
            results.append(rag_local._get_model())

        workers = [threading.Thread(target=worker) for _ in range(4)]
        for item in workers:
            item.start()
        for item in workers:
            item.join(timeout=10)

        self.assertEqual(len(self.built), 1)
        self.assertEqual(self.built[0][1], {"dtype": "float32"})
        self.assertEqual(len({id(item) for item in results}), 1)
        self.assertIs(rag_local._get_model(), results[0])      # 之后再查沿用这一份

    def test_unload_drops_the_model_and_trims_the_working_set(self):
        rag_local._MODEL, rag_local._MODEL_PATH = object(), "模型目录"
        with patch.object(rag_local.gc, "collect") as collect, patch.object(rag_local, "_trim_working_set") as trim:
            rag_local.unload_model()
        self.assertIsNone(rag_local._MODEL)
        self.assertIsNone(rag_local._MODEL_PATH)
        collect.assert_called_once_with()
        trim.assert_called_once_with()

    def test_unload_without_a_loaded_model_does_nothing(self):
        with patch.object(rag_local.gc, "collect") as collect, patch.object(rag_local, "_trim_working_set") as trim:
            rag_local.unload_model()
        collect.assert_not_called()
        trim.assert_not_called()

    def test_a_failing_trim_does_not_raise(self):
        rag_local._MODEL = object()
        with patch.object(rag_local.gc, "collect"), \
                patch.object(rag_local, "_trim_working_set", side_effect=OSError("清不了")):
            rag_local.unload_model()
        self.assertIsNone(rag_local._MODEL)


class SearchStatusTests(unittest.TestCase):
    def test_settings_distinguishes_unchanged_empty_and_failed_local_queries(self):
        from engine import api_settings

        with tempfile.TemporaryDirectory() as tmp, patch.dict(rag_local._LAST_SEARCH, clear=True), \
                patch.object(rag_local, "get_rag_model_dir", return_value="model"), \
                patch.object(rag_local, "get_rag_kb_dir", return_value=Path(tmp)), \
                patch.object(rag_local, "is_addon_enabled", return_value=True) as enabled, \
                patch.object(rag_local, "mount_addon_paths"), patch.object(rag_local, "_get_model") as load, \
                patch.dict(sys.modules, {"chromadb": Mock()}) as modules, \
                patch.object(api_settings, "get_addons_status", return_value={
                    "embedding": {"ready": True, "model_dir": "model", "kb_dir": tmp}
                }):
            def status():
                return api_settings._addons_status()["embedding"]["last_search"]

            load.return_value.encode.return_value.tolist.return_value = [[0.5]]
            query = modules["chromadb"].PersistentClient.return_value.get_collection.return_value.query
            self.assertEqual(status()["state"], "untested")
            load.assert_not_called()
            query.return_value = {"documents": [["match"]], "metadatas": [[{}]], "distances": [[0.3]]}
            self.assertEqual(rag_local.search("private query")[0]["content"], "match")
            self.assertEqual((status()["state"], status()["count"]), ("success", 1))
            self.assertEqual(rag_local.last_search("another model", tmp)["state"], "untested")
            self.assertEqual(rag_local.last_search("model", Path(tmp) / "other")["state"], "untested")
            query.return_value = {"documents": [[]], "metadatas": [[]], "distances": [[]]}
            self.assertEqual(rag_local.search("private query"), [])
            self.assertEqual(status()["state"], "empty")
            query.side_effect = RuntimeError("private error")
            self.assertEqual(rag_local.search("private query"), [])
            self.assertEqual(status()["state"], "degraded")
            self.assertNotIn("private", str(status()))
            enabled.return_value = False
            self.assertEqual(rag_local.search("skipped"), [])
            self.assertEqual(query.call_count, 3)
            self.assertEqual(load.call_count, 3)


class ClosingReviewReleasesModelTests(unittest.TestCase):
    def test_model_is_released_after_a_normal_review(self):
        with patch.object(task_bo, "_closing_review") as review, patch.object(task_bo, "release_rag_model") as release:
            task_bo.closing_review("sim_x", None, None, None, {}, None, None)
        review.assert_called_once_with("sim_x", None, None, None, {}, None, None)
        release.assert_called_once_with()

    def test_model_is_released_even_if_the_review_fails(self):
        with patch.object(task_bo, "_closing_review", side_effect=RuntimeError("复盘出错")), \
                patch.object(task_bo, "release_rag_model") as release:
            with self.assertRaises(RuntimeError):
                task_bo.closing_review("sim_x", None, None, None, {}, None, None)
        release.assert_called_once_with()

    def test_a_failing_release_is_logged_not_raised(self):
        with patch.object(rag_local, "unload_model", side_effect=OSError("卸不掉")), \
                patch.object(task_bo.logger, "exception") as logged:
            task_bo.release_rag_model()
        logged.assert_called_once()


if __name__ == "__main__":
    unittest.main()
