"""Regression tests with disposable Git objects, generated IDs and mock database tables."""
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from tools import check_source as guard


class SourceBoundaryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
        clean = patch.dict(os.environ, env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        self.git("init", "-q")
        self.git("config", "core.hooksPath", str(self.root / "no-hooks"))
        self.write("engine/module.py", "answer = 1\n")
        self.git("add", "engine/module.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.PIPE)

    def write(self, name, value):
        file = self.root / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(value, encoding="utf-8")

    def test_index_is_independent_of_checkout_and_findings_omit_key_material(self):
        key = "sk-" + "D4" * 24
        self.write("engine/module.py", "password = " + repr(key))
        self.git("add", "engine/module.py")
        self.write("engine/module.py", "answer = 1\n")
        self.assertEqual(guard.inspect(self.root), (1, []))
        _, errors = guard.inspect(self.root, staged=True)
        self.assertEqual(errors, ["engine/module.py: API credential"])
        self.assertNotIn(key, repr(errors))
        self.assertTrue(guard.inspect(self.root, release=True)[1])

    def test_source_only_clone_cannot_omit_runtime_code(self):
        self.assertEqual(guard.inspect(self.root, release=True)[1], [])
        self.write("engine/new.py", "pass\n")
        self.assertIn("untracked runtime", str(guard.inspect(self.root, release=True)[1]))
        self.write("engine/module.py", "answer = 2\n")
        self.assertIn("Commit the reviewed sources", str(guard.inspect(self.root, release=True)[1]))

    def test_forced_operational_files_are_rejected_even_if_gitignored(self):
        local = ["HPM_Data/settings.json", "project/hpm_data/notes.md", "docs/bo_replay/out/state.json", "configs/conf_demo.json", "logs/a.txt",
                 "docs/CST_TO_MAGIC3D_HANDOFF.md", "a.CST", "input/test.M3D", "work/result.fLd",
                 "saea_data.db", "private.db-wal", "p.sqlite3-shm", "nested/.env.local",
                 "agent-kit/setup.json", ".ordewell/sub/work.md", "key.pfx", "p.pem", "output.zip"]
        for name in local:
            self.write(name, "fixture")
        self.write(".gitignore", "*\n")
        self.git("add", "-f", "--", *local)
        _, issues = guard.inspect(self.root, staged=True)
        self.assertEqual({error.split(":")[0] for error in issues}, set(local))
        self.assertEqual(len(issues), len(local))

    def test_builtin_seed_is_scanned_but_synthetic_tests_are_allowed(self):
        self.write("tools/bo_replay/fixtures/sim_fixture_a/summary.json", "{}")
        self.write("docs/MAGIC_BO_REVIEW.md", "usage")
        self.write(".env.example", "API_KEY=")
        self.write(guard.SEED, "no private data")
        self.git("add", "-A")
        self.assertEqual(guard.inspect(self.root, staged=True)[1], [])
        self.write(guard.SEED, "sim_" + "df" * 6)
        self.git("add", guard.SEED)
        self.assertEqual(guard.inspect(self.root, staged=True)[1],
                         [guard.SEED + ": task identifier"])

    def test_only_current_index_can_be_versioned(self):
        active = "00526a42-ac1d-4768-ba69-ff83124a8de4"
        db = self.root / guard.KB
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE segments(id TEXT,scope TEXT)")
            conn.execute("INSERT INTO segments VALUES (?, 'VECTOR')", (active,))
            conn.commit()
        for name in guard.INDEX:
            self.write("knowledge/kb_data/" + active + "/" + name, "index")
        self.git("add", "knowledge")
        db.write_bytes(b"locally changed after staging")
        self.assertEqual(guard.inspect(self.root, staged=True)[1], [])
        self.write("knowledge/kb_data/old/length.bin", "stale")
        self.git("add", "knowledge/kb_data/old")
        errors = guard.inspect(self.root, staged=True)[1]
        self.assertEqual(len(errors), 1)
        self.assertIn("old/length.bin", errors[0])

    def test_red_flags_and_examples(self):
        for content in [b"wxid_" + b"example1", b"-----BEGIN " + b"PRIVATE KEY-----",
                        b"JWT_SECRET_KEY = " + b"'synthetic-long-placeholder'",
                        ("D:" + r"\Users" + r"\ExampleUser\src").encode("utf-16"),
                        b"ghp_" + b"a" * 36, b"eyJ" + b"a" * 8 + b".eyJ" + b"x" * 8 + b"." + b"a" * 12]:
            self.assertTrue(guard.markers(content))
        self.assertEqual(guard.markers(b"SECRET_KEY = os.environ['JWT_SECRET_KEY']"), [])
