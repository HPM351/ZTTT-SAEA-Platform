"""Synthetic model snapshots. No CST installation or real database required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.job_files import project_revision
from engine.project_evidence import compare_evidence, current_evidence, record_evidence


class ProjectEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "工程.1.cst"
        self.project.write_bytes(b"before")
        model = self.project.with_suffix("") / "Model"
        (model / "3D").mkdir(parents=True)
        self.table = model / "Parameters.json"
        self.tree = model / "3D" / "ModelHistory.json"
        self.define(x="0.5", old="x*2")
        self.tree.write_text('{"history":[{"code":["PRIVATE"]}]}', encoding="utf8")

    def define(self, **values):
        rows = [{"name": k, "expr": v} for k, v in values.items()]
        self.table.write_text(json.dumps({"parameters": rows}), encoding="utf8")

    def test_differences_keep_only_digests_and_never_infer_model_equivalence(self):
        config = {"cstPath": str(self.project), "projectRevision": project_revision(self.project)}
        record_evidence(config)
        old = config["projectEvidence"]
        self.assertNotIn("PRIVATE", str(old))
        self.assertNotIn("x*2", str(old))
        self.project.write_bytes(b"new-package")
        unchanged = compare_evidence(old, current_evidence(self.project))
        self.assertEqual(unchanged["parameters"]["status"], "unchanged")
        self.assertEqual(unchanged["history"]["status"], "unchanged")
        with self.assertRaisesRegex(ValueError, "重新读取"):
            record_evidence(config)
        self.assertIs(config["projectEvidence"], old)
        self.define(x="0.7", new="x*3")
        self.tree.write_text('{"history":[{"code":["changed"]}]}', encoding="utf8")
        changed = compare_evidence(old, current_evidence(self.project))
        self.assertEqual(changed["parameters"], {"status": "changed", "removed": ["old"],
                                                  "added": ["new"], "changed": ["x"]})
        self.assertEqual(changed["history"], {"status": "changed", "previous_count": 1, "current_count": 1})

    def test_missing_and_malformed_tables_are_not_interpreted_as_removals(self):
        old = current_evidence(self.project)
        self.table.write_text('{"parameters":[{"expr":5}]}', encoding="utf8")
        partial = compare_evidence(old, current_evidence(self.project))
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["parameters"]["status"], "unavailable")
        self.assertNotIn("removed", partial["parameters"])
        self.tree.write_text("not json", encoding="utf8")
        self.assertEqual(compare_evidence(old, current_evidence(self.project))["status"], "unavailable")
        self.assertEqual(compare_evidence(None, old)["status"], "unavailable")
        damaged = {"version": 1, "parameters": {"x": True}, "history": {"digest": "x", "count": 1}}
        self.assertEqual(compare_evidence(damaged, old)["status"], "unavailable")

    def test_old_sidecar_does_not_fill_a_partial_package_but_changes_are_detected(self):
        packed = {"Model/3D/ModelHistory.json": '{"history":[]}'}
        with (patch("engine.job_files.copies_enabled", return_value=True),
              patch("engine.tube_describe._packed_entries", return_value=packed)):
            old = current_evidence(self.project)
            self.assertNotIn("parameters", old)
            self.assertEqual(old["history"]["count"], 0)
            self.define(x="0.2")
            new = current_evidence(self.project)
            self.assertNotEqual(old["directory"], new["directory"])
            self.assertEqual(old["history"], new["history"])
