import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from engine import rag_local
from tools import kb_rebuild as kb


class KnowledgeBaseRebuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.old = Mock()
        self.old.count.return_value = 2
        self.old.get.return_value = {
            "ids": ["a", "b"], "documents": ["original text", "archived text"],
            "metadatas": [{"source": "current"}, {"source": "archived", "chapter": "example"}]}
        self.client = Mock()
        self.client.get_collection.return_value = self.old
        self.new = self.client.create_collection.return_value
        self.new.count.return_value = 2
        self.chunks = [{"text": "new text", "source": "current", "chapter": "example", "page": 1}]
        self.model = Mock()
        self.model.encode.side_effect = lambda texts, **kwargs: np.ones((len(texts), 2))

    def test_preserves_archived_sources_and_publishes_readable_version(self):
        kb.rebuild(self.client, self.directory, self.model, self.chunks)
        published = self.client.create_collection.call_args.args[0]
        self.assertEqual(rag_local.active_collection(self.directory), published)
        staged = self.new.add.call_args.kwargs
        self.assertEqual(staged["documents"], ["new text", "archived text"])
        self.assertEqual(staged["metadatas"][1]["chapter"], "example")
        kb.rollback(self.client, self.directory)
        self.assertEqual(rag_local.active_collection(self.directory), kb.COLLECTION)
        self.client.delete_collection.assert_not_called()

    def test_failures_leave_previous_pointer_and_remove_only_staging(self):
        for failure in ("encode", "count", "publish"):
            with self.subTest(failure=failure):
                self.new.count.return_value = 0 if failure == "count" else 2
                if failure == "encode":
                    self.model.encode.side_effect = RuntimeError("dummy encoder unavailable")
                else:
                    self.model.encode.side_effect = lambda texts, **kw: np.ones((len(texts), 2))
                with patch.object(kb, "publish", side_effect=OSError("directory read-only")), self.assertRaises(
                        (OSError, RuntimeError, ValueError)):
                    kb.rebuild(self.client, self.directory, self.model, self.chunks)
                self.assertEqual(kb.active_collection(self.directory), kb.COLLECTION)
                staging_name = self.client.create_collection.call_args.args[0]
                self.client.delete_collection.assert_called_with(staging_name)
                self.assertNotEqual(staging_name, kb.COLLECTION)

    def test_rejects_missing_and_empty_source_before_preparing_index(self):
        path = self.directory / "source.pdf"
        job = {"source": "input", "pdf": path, "page_range": None}
        with self.assertRaises(FileNotFoundError):
            kb.read_chunks([job])
        path.touch()
        with patch.object(kb, "load_pages", return_value=[]), self.assertRaises(ValueError):
            kb.read_chunks([job])
        self.assertFalse(kb.collection_pointer(self.directory).exists())
