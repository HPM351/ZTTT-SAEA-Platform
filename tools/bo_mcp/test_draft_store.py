"""Independent temporary directories only. No installed clients or solver session."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import draft_store as store  # noqa: E402


class DraftStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "导出 目录"
        self.out.mkdir()
        self.folder = self.out / "bo-drafts"
        self.record = dict(project=str(self.root / "项目.cst"), revision="rev", evidence="stamp",
                           parts={"objective": {"task_name": "样管", "objective": {"quantity": "power"}}},
                           label="一个方案", versions={"app_version": "0.9.3", "api_version": 3},
                           history_stamp=None, reference={})

    def test_empty_and_partial_drafts_survive_process_boundary(self):
        self.assertEqual(store.list_records(self.out, self.record["project"]), [])
        self.assertFalse(self.folder.exists())
        empty = store.save(self.out, dict(self.record, parts={}))
        self.assertEqual(store.load(self.out, empty)["parts"], {})
        saved = store.save(self.out, self.record)
        code = ("import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                "import draft_store;print(json.dumps(draft_store.load(Path(sys.argv[2]),sys.argv[3])))")
        child = subprocess.check_output([sys.executable, "-I", "-B", "-c", code, str(HERE), str(self.out), saved])
        loaded = json.loads(child)
        self.assertEqual(loaded["saved_id"], saved)
        self.assertEqual({k: loaded[k] for k in self.record}, self.record)
        self.assertFalse(list(self.out.rglob("*.json")))

    def test_only_current_project_recent_twenty_without_raw_decisions(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda i: store.save(self.out, dict(self.record, label=str(i))), range(24)))
        self.assertEqual(len(set(ids)), 24)
        other = str(self.root / "other" / "项目.cst")
        other_id = store.save(self.out, dict(self.record, project=other))
        latest = store.save(self.out, dict(self.record, revision="new"))
        rows = store.list_records(self.out, self.record["project"])
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]["saved_id"], latest)
        self.assertEqual(rows[0]["completed"], ["objective"])
        self.assertNotIn("parts", rows[0])
        self.assertNotIn("history_stamp", rows[0])
        self.assertNotIn(other_id, [r["saved_id"] for r in rows])
        self.assertEqual(len(store.list_records(self.out, other)), 1)
        self.assertEqual(len(list(self.folder.iterdir())), 26)

    def test_collision_and_write_failures_leave_original_intact(self):
        key = store.save(self.out, self.record)
        with patch.object(store.uuid, "uuid4", return_value=store.uuid.UUID(hex=key)):
            with self.assertRaises(ValueError):
                store.save(self.out, dict(self.record, label="不可覆盖"))
        with patch.object(store.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(ValueError):
                store.save(self.out, self.record)
        self.assertEqual(store.load(self.out, key)["label"], self.record["label"])
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_ids_paths_hardlinks_and_wrong_extensions(self):
        key = store.save(self.out, self.record)
        for invalid in (None, 1, "../" + key, key + ".bodraft", key + "\n", key + ":data", "x" * 32):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                store.load(self.out, invalid)
        for invalid in (Path("relative"), self.root / "missing", self.out / ".."):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                store.save(invalid, self.record)
        file = self.folder / (key + ".bodraft")
        os.link(file, self.root / "second")
        with self.assertRaises(ValueError):
            store.load(self.out, key)
        self.assertEqual(store.list_records(self.out, self.record["project"]), [])

    def test_symlink_or_junction_is_refused(self):
        elsewhere = self.root / "outside"
        elsewhere.mkdir()
        if os.name == "nt":
            # Python's Windows tests use the same junction primitive, without elevation.
            import _winapi
            _winapi.CreateJunction(str(elsewhere), str(self.folder))
        else:
            self.folder.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(ValueError):
            store.save(self.out, self.record)
        with self.assertRaises(ValueError):
            store.list_records(self.out, self.record["project"])
        self.assertFalse(list(elsewhere.iterdir()))

    def test_invalid_records_are_rejected_before_creating_storage(self):
        for changes in (dict(ticket="x"), dict(versions={"token": "x"}), dict(reference={"config": {}}),
                        dict(parts={"budget": {}}), dict(label="a\nb"), dict(label="x" * 121),
                        dict(parts={"objective": {"value": float("nan")}}),
                        dict(parts={"objective": {"value": ["x" * 1024] * 2048}})):
            with self.subTest(keys=list(changes)), self.assertRaises(ValueError):
                store.save(self.out, dict(self.record, **changes))
        self.assertFalse(self.folder.exists())

    def test_corruption_renamed_files_duplicate_keys_and_nonfinite_numbers(self):
        key = store.save(self.out, self.record)
        file = self.folder / (key + ".bodraft")
        raw = file.read_bytes()
        renamed = self.folder / ("0" * 32 + ".bodraft")
        renamed.write_bytes(raw)
        with self.assertRaises(ValueError):
            store.load(self.out, renamed.stem)
        for payload in (raw[:-1], raw.replace(b"power", b"efficiency"),
                        raw.replace(b'"revision":', b'"revision":"rev","revision":'),
                        raw.replace(b'"power"', b"1e999"), raw.replace(b'"power"', b"NaN"),
                        b"[" * 4096, b" " * (store._MAX_BYTES + 1), b"\xff"):
            file.write_bytes(payload)
            with self.assertRaises(ValueError):
                store.load(self.out, key)
            self.assertEqual(store.list_records(self.out, self.record["project"]), [])

    def test_compare_by_name_instead_of_position_and_keep_reasons(self):
        first = self.record
        first["parts"].update(
            variables={"variables": [dict(name="ra", low=1, high=3, basis="A"), dict(name="rb", low=1, high=2)]},
            constraints={"frequency": None}, strategy={"challengers": True, "basis": "A"},
            budget={"max_calls": 30})
        second = deepcopy(first)
        parts = second["parts"]
        parts["variables"]["variables"].reverse()
        self.assertEqual(store.compare(first, second)["total"], 1)
        self.assertEqual(store.compare(first, second)["changes"][0]["field"], "variables.坐标顺序")
        parts["variables"]["variables"][1].update(low=0.5, high=4, basis="B")
        parts["variables"]["variables"][0]["name"] = "rc"
        parts["objective"]["objective"]["quantity"] = "efficiency"
        parts["constraints"]["frequency"] = {"ghz": 3.1}
        parts["strategy"].update(challengers=False, basis="B")
        parts["budget"]["max_calls"] = 100
        changes = store.compare(first, second)
        by_name = {v["field"]: v for v in changes["changes"]}
        self.assertEqual(by_name["variables.ra.low"]["after"], 0.5)
        self.assertEqual(by_name["variables.ra.high"]["before"], 3)
        self.assertEqual(by_name["variables.ra.basis"]["after"], "B")
        self.assertEqual(by_name["variables.rb"]["kind"], "removed")
        self.assertEqual(by_name["variables.rc"]["kind"], "added")
        self.assertEqual(by_name["strategy.basis"]["before"], "A")
        self.assertFalse(by_name["strategy.challengers"]["after"])
        self.assertEqual(by_name["objective.objective.quantity"]["after"], "efficiency")
        self.assertEqual(by_name["constraints.frequency"]["kind"], "changed")
        self.assertEqual(by_name["budget.max_calls"]["after"], 100)
        self.assertFalse(changes["truncated"])
        self.assertFalse(store.compare(first, dict(second, revision="new"))["same_revision"])
        with self.assertRaises(ValueError):
            store.compare(first, dict(second, project="other.cst"))


if __name__ == "__main__":
    unittest.main()
