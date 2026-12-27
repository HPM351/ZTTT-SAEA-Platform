"""Pure CST translation, explicit execution, and archive relocation in disposable workspaces."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import database
import project_config as pc
import test_magic_confirmation as workbench
import test_workflow_workspace as workspace
from engine import api_settings, magic_installation as install, magic_queue as queue, magic_store as store
from engine.magic_source import fingerprint


binary = workbench.binary


class ScanTests(unittest.TestCase):
    def test_scan_and_verify_are_static_and_prefer_double(self):
        with tempfile.TemporaryDirectory() as root, patch("subprocess.Popen") as process:
            folder = Path(root)
            for name in ("magic2d_Dbl.exe", "Review_dbl.exe", "magic3d_Sng.exe", "magic3d_Dbl.exe"):
                binary(folder / name)
            (folder/"magic3d.exe").write_bytes(b"not an executable")
            self.assertEqual([r["precision"] for r in install.scan([folder])], ["双精度", "单精度"])
            self.assertEqual(install.verify(str(folder))["path"], str(folder/"magic3d_Dbl.exe"))
            for bad in ("magic2d_Dbl.exe", "magic3d.exe", "notthere.exe"):
                with self.assertRaises(ValueError):
                    install.verify(str(folder/bad))
            process.assert_not_called()


class TranslationTests(unittest.TestCase):
    request = workbench.MagicWorkflowTests.request
    variable = staticmethod(workbench.MagicWorkflowTests.variable)
    write_outputs = workbench.MagicWorkflowTests.write_outputs
    run_one = workbench.MagicWorkflowTests.run_one

    def setUp(self):
        workbench.MagicWorkflowTests.setUp(self)
        env = patch.dict(os.environ, {"HPM_DATA_DIR": str(self.source.parent),
                                    "HPM_SETTINGS_FILE": str(self.source.parent / "user-settings.json"),
                                    "HPM_BOOTSTRAP_FILE": str(self.source.parent / "boot.json")})
        env.start()
        self.addCleanup(env.stop)
        self.payload = {"batch": "1"*32, "path": str(self.source), "name": "独立转译"}
        self.base = "/api/magic/translations"

    def spawn(self, row, here, exe):
        self.assertEqual(exe, self.exe)
        self.assertIsNone(row.task_id)
        self.write_outputs(here)
        code = 2 if self.scenario == "error" else 0
        return Mock(returncode=code, poll=Mock(return_value=code)), {"pid": 0}

    def translate(self):
        row = self.request("POST", "magic/translations", json=self.payload)
        self.url = f"magic/runs/{row['id']}"
        self.endpoint = "/api/" + self.url
        self.review = self.request("GET", self.url + "/translation")
        self.approval = {"receipt": self.review["receipt"], "confirmed": True}
        return row

    def launch_once(self):
        return self.request("POST", self.url + "/start", json=self.approval)

    def test_stored_before_execution_no_solver_no_optimization_no_duplicate(self):
        self.config["exe"] = ""
        row = self.translate()
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["mode"], "translation")
        self.assertIsNone(row["source_index"])
        self.assertEqual(self.translate()["id"], row["id"])
        self.assertEqual(row["revision"], self.orig)
        self.assertEqual(self.review["family"], "ctx12")
        self.assertTrue(self.review["parameters"] and self.review["comparisons"])
        path = Path(row["archive"])
        self.assertEqual((path/"verify.m3d").read_bytes(), self.review["deck"].encode("ascii"))
        self.assertIsNone(json.loads((path/"mapping.json").read_text("utf8"))["candidate"])
        self.assertFalse(store.busy())
        self.assertFalse(queue.Dispatcher()._dispatch())
        self.assertEqual(self.client.post(self.endpoint+"/start", json=self.approval).status_code, 422)
        self.assertEqual(self.client.post(self.endpoint+"/retry").status_code, 422)
        self.assertEqual(self.client.post(self.base, json={**self.payload, "run": True}).status_code, 422)
        self.assertEqual(self.client.post(self.base, json={**self.payload, "name": "different"}).status_code, 422)
        for kind in ("m3d", "inputs"):
            info = self.request("POST", self.url+"/export", json={"kind": kind})
            exported = Path(info["path"])
            self.assertEqual(exported.parent, store.root() / "exports")
            if kind == "m3d":
                self.assertEqual(fingerprint(exported), self.review["digest"])
            else:
                with ZipFile(exported) as f:
                    self.assertEqual(f.read("verify.m3d"), self.review["deck"].encode("ascii"))
        self.environment.open_project.assert_not_called()
        self.solver.assert_not_called()
        self.launch.assert_not_called()
        with self.sessions() as session:
            self.assertIsNone(session.query(database.Task).first())
            self.assertEqual(session.query(database.MagicRun).count(), 1)

    def test_submit_once_store_original_observations_and_export_without_bo(self):
        row = self.translate()
        self.assertEqual(self.launch_once()["status"], "queued")
        self.assertEqual(self.client.post(self.endpoint+"/start", json=self.approval).status_code, 422)
        self.assertEqual(self.client.post("/api/settings", json={"magic_runs_dir": str(self.source.parent/"new")}).status_code, 409)
        result = self.run_one(row)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["catalog"]["channels"])
        self.launch.assert_called_once()
        self.solver.assert_not_called()
        self.assertEqual(fingerprint(self.source), self.orig)
        self.assertFalse(result["candidate"])
        report = json.loads((Path(result["archive"])/"report.json").read_text("utf-8"))
        self.assertIsNone(report["task_id"])
        self.assertIsNone(report["cst"])
        self.assertIsNone(report["magic"]["table"]["requested_window_ns"])
        self.assertEqual(report["mode"], "translation")
        for fields in [{"kind":"curve", "key":result["catalog"]["channels"][0]["id"]},
                       {"kind":"report", "left":1., "right":17.}, {"kind":"archive"}]:
            info = self.request("POST", self.url+"/export", json=fields)
            self.assertGreater(Path(info["path"]).stat().st_size, 0)
            if fields["kind"] == "report":
                with ZipFile(info["path"]) as f:
                    self.assertNotIn("外部导入", f.read("comparison.html").decode("utf8"))
                    self.assertEqual(json.loads(f.read("report.json"))["magic"]["table"]["requested_window_ns"], [1.,17.])
        self.assertEqual(self.client.post(self.endpoint+"/start", json=self.approval).status_code, 422)
        with self.sessions() as session:
            for table in (database.Task, database.Individual, database.Checkpoint):
                self.assertEqual(session.query(table).count(), 0)

    def test_explicit_confirmation_is_bound_to_input_and_original_project(self):
        row = self.translate()
        for fields in ({}, {"confirmed": False}, {"confirmed": 1}, {"receipt": "f"*64}, {"run": True}):
            if not fields:
                fields = {"confirmed": None}
            self.assertEqual(self.client.post(self.endpoint+"/start", json={**self.approval, **fields}).status_code, 422)
        raw = self.source.read_bytes()
        self.source.write_bytes(b"new revision")
        self.assertEqual(self.client.post(self.endpoint+"/start", json=self.approval).status_code, 422)
        self.assertEqual(self.client.post(self.base, json={**self.payload, "batch":"6"*32}).status_code, 422)
        self.source.write_bytes(raw)
        deck = Path(row["archive"])/"verify.m3d"
        deck.write_bytes(b"edited")
        self.assertEqual(self.client.post(self.endpoint+"/start", json=self.approval).status_code, 422)
        self.assertEqual(self.client.get(self.endpoint+"/translation").status_code, 422)
        self.assertEqual(self.request("GET", self.url)["status"], "ready")
        self.launch.assert_not_called()

    def test_retry_is_manual_and_preserves_the_first_attempt(self):
        row = self.translate()
        self.scenario = "error"
        self.launch_once()
        self.assertEqual(self.run_one(row)["status"], "failed")
        again = self.request("POST", self.url+"/retry")
        self.assertEqual((again["attempt"],again["mode"]), (2, "translation"))
        self.assertEqual(again["source_path"], str(self.source))
        self.assertTrue((Path(row["archive"])/"verify.log").exists())
        self.scenario = "ok"
        self.assertEqual(self.run_one(again)["status"], "completed")
        self.assertEqual(self.launch.call_count, 2)
        for n in (1, 2):
            listing = self.request("GET",f"magic/storage/files?run_id={row['id']}&attempt={n}")
            self.assertEqual(listing["solver"],str(self.exe))

    def test_browser_input_follows_relocation_and_survives_manual_retry(self):
        endpoint = self.base+"/file"
        original = self.source.read_bytes()
        params = dict(batch="3"*32, filename="测试工程.cst")
        for name, data in (("../file.cst",original), ("verify.m3d",original), ("file.cst",b""),
                           ("new.cst",b"invalid"), ("nul.cst",original)):
            res = self.client.post(endpoint, params={**params, "filename":name}, content=data)
            self.assertEqual(res.status_code,422,(name,res.text[:140]))
        row = self.client.post(endpoint, params=params, content=original).json()
        self.assertTrue(row.get("uploaded"), str(row)[:160])
        self.assertEqual(self.client.post(endpoint, params=params, content=original).json()["id"],row["id"])
        self.assertFalse(list(store.root().glob(".translation-*")))
        self.url = "magic/runs/" + row["id"]
        self.approval = dict(receipt=self.request("GET",self.url+"/translation")["receipt"], confirmed=True)
        target = self.source.parent / "new-root"
        payload = {"magic_runs_dir":str(target)}
        def move():
            plan = self.request("POST","magic/storage/plan",json={"path":str(target)})
            return self.client.post("/api/settings", json={**payload,"magic_plan_id":plan["plan_id"]})
        snapshot = Path(row["source_path"])
        snapshot.write_bytes(b"corrupt")
        self.assertEqual(move().status_code,400)
        self.assertFalse(any(p.is_file() for p in target.rglob("*")))
        snapshot.write_bytes(original)
        self.assertEqual(move().status_code,200)
        snapshot.unlink()
        reopened = self.request("GET",self.url)
        self.assertEqual(Path(reopened["source_path"]),target/row["id"]/"attempt-001"/"source"/params["filename"])
        self.assertEqual(Path(reopened["source_path"]).read_bytes(), original)
        self.scenario = "error"
        self.assertEqual(self.run_one(self.launch_once())["status"],"failed")
        self.scenario = "ok"
        retried = self.request("POST", self.url+"/retry")
        self.assertEqual(retried["source_path"],reopened["source_path"])
        self.assertEqual(self.run_one(retried)["status"], "completed")

    def test_import_keeps_known_companions_only_and_exports_original_bytes(self):
        deck = Path(self.translate()["archive"])/"verify.m3d"
        self.write_outputs(deck.parent)
        extras = {".OBI":b"", ".OBR":b"index", ".tlg":b"log"}
        for ext,raw in extras.items():
            deck.with_suffix(ext).write_bytes(raw)
        deck.with_suffix(".exe").write_bytes(b"ignored")
        preview = self.request("POST","magic/preview",json={"path":str(deck)})
        files = [f["name"] for f in preview["files"]]
        self.assertNotIn("verify.exe", files)
        for ext in extras:
            self.assertIn("verify"+ext,files)
        imported = self.request("POST","magic/import",json={"path":str(deck),"preview_id":preview["preview_id"]})
        rid = imported["id"]
        saved = self.request("POST", f"magic/runs/{rid}/export",json={"kind":"archive"})
        with ZipFile(saved["path"]) as z:
            self.assertEqual(set(z.namelist()),set(files))
            for ext,raw in extras.items():
                self.assertEqual(z.read("verify"+ext),raw)
        (Path(imported["archive"])/"verify.OBR").write_bytes(b"changed")
        res = self.client.post(f"/api/magic/runs/{rid}/export",json={"kind":"archive"})
        self.assertEqual(res.status_code,422)
        self.assertEqual(list((store.root()/"exports").iterdir()),[Path(saved["path"])])
        self.launch.assert_not_called()

    def test_solver_is_checked_again_at_start(self):
        self.translate()
        self.exe.write_bytes(b"wrong")
        self.assertFalse(self.request("GET","magic/runs")["solver"]["available"])
        self.assertEqual(self.client.post(self.endpoint+"/start",json=self.approval).status_code,422)
        self.launch.assert_not_called()

    def test_inventory_reveal_and_bo_snapshot_scope(self):
        row = self.translate()
        rid = row["id"]
        listed = self.request("GET",f"magic/storage/files?run_id={rid}")
        self.assertIn("submitted/verify.m3d", [f["name"] for f in listed["files"]])
        self.assertEqual(listed["total"],sum(p.stat().st_size for p in Path(row["archive"]).rglob("*") if p.is_file()))
        with patch.object(os,"startfile",create=True) as opening:
            for arg in ({"kind":"archive","path":str(self.source.parent)}, {"kind":"attempt","run_id":"b"*32},
                        {"kind":"attempt","run_id":rid,"attempt":2},{"kind":"invalid"}):
                self.assertEqual(self.client.post("/api/magic/storage/reveal",json=arg).status_code,422)
            opening.assert_not_called()
            if os.name=="nt":
                self.request("POST","magic/storage/reveal",json={"kind":"attempt","run_id":rid})
                opening.assert_called_once_with(row["archive"])
        base = self.source.parent/"test-bo"
        folder = base/"sim_example"/"magic_review"
        folder.mkdir(parents=True)
        path = folder/("origin-"+"2"*64+".json")
        path.write_bytes(b"{}")
        (folder/"config.json").write_bytes(b"{}")
        with patch.object(pc,"get_bo_runs_dir",return_value=base):
            result = self.request("GET","magic/storage/files?snapshots=true")
            self.assertEqual([f["name"] for f in result["files"]],[path.relative_to(base).as_posix()])
        self.assertEqual(self.client.get(f"/api/magic/storage/files?run_id={rid}&snapshots=true").status_code,422)

    def test_migrate_and_reopen_ready_input_then_run_in_selected_folder(self):
        row = self.translate()
        target = self.source.parent / "MAGIC 归档"
        self.request("POST", self.url+"/export", json={"kind":"inputs"})
        payload = {"magic_runs_dir": str(target)}
        plan = self.request("POST","magic/storage/plan", json={"path": str(target)})
        self.assertEqual((plan["records"], plan["exports"]), (1,1))
        self.assertEqual(self.client.post("/api/settings", json=payload).status_code, 400)
        saved = self.request("POST","settings", json={**payload,"magic_plan_id":plan["plan_id"]})
        self.assertFalse(saved["restart_required"])
        self.assertEqual(store.root(), target)
        self.assertTrue((Path(row["archive"])/"verify.m3d").exists())
        self.assertEqual(len(list((target/"exports").glob("*.zip"))), 1)
        info = self.request("GET","magic/storage")
        self.assertTrue(info["records"][0]["present"])
        self.assertEqual([item["path"] for item in info["previous"]], [plan["source"]])
        self.assertEqual(info["records"][0]["archive"], info["records"][0]["recorded"])
        self.assertEqual(self.request("GET",self.url+"/translation"), self.review)
        done = self.run_one(self.launch_once())
        self.assertEqual(done["status"],"completed")
        self.assertTrue((target/row["id"]/"attempt-001"/"report.json").exists())


class DirectoryTests(unittest.TestCase):
    setUp = workspace.WorkspaceWorkflowTests.setUp
    make_magic_source = workspace.WorkspaceWorkflowTests.make_magic_source
    make_source = workspace.WorkspaceWorkflowTests.make_source
    sample = staticmethod(workspace.WorkspaceWorkflowTests.sample)
    migrate = workspace.WorkspaceWorkflowTests.migrate
    get = workspace.WorkspaceWorkflowTests.get
    post = workspace.WorkspaceWorkflowTests.post

    def plan(self, target):
        res = self.client.post("/api/magic/storage/plan", json={"path":str(target)})
        self.assertEqual(res.status_code, 200, res.text)
        return {"magic_plan_id":res.json()["plan_id"],"magic_runs_dir":str(target)}

    def test_custom_workspace_import_and_clearing_to_default(self):
        root = self.target.parent/"archive"
        self.make_magic_source()
        solver = binary(self.target / "magic3d_Dbl.exe")
        self.post("settings",magic_runs_dir=str(root),magic_exe_path=str(solver.parent))
        self.assertEqual(pc.get_magic_config()["exe"],str(solver))
        self.assertEqual(self.get("settings")["runtime"]["magic_runs_dir"],str(root))
        self.assertEqual(self.migrate(True)["target_magic_runs"],str(root))
        self.migrate()
        default = self.target/"magic_runs"
        payload = self.plan(default)
        self.post("settings", **{**payload, "magic_runs_dir":""})
        self.assertEqual(store.root(),default)
        for parent in (root,default):
            for attempt in [1,2]:
                self.assertEqual((parent/("a"*32)/f"attempt-{attempt:03d}"/"data.par").read_bytes(),b"particles")
        self.assertEqual(self.get("magic/storage")["records"][0]["recorded"],str(default/("a"*32)/"attempt-002"))

    def test_collision_rollback_and_stale_plans(self):
        self.make_magic_source()
        self.migrate()
        root = store.root()
        target = self.target.parent/"custom"
        payload = self.plan(target)
        conflict = target / ("a"*32) / "attempt-001" / "data.m3d"
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(b"oops")
        self.assertEqual(self.client.post("/api/settings",json=payload).status_code,400)
        self.assertEqual(self.client.post("/api/settings",json=self.plan(target)).status_code,400)
        self.assertEqual(conflict.read_bytes(),b"oops")
        conflict.unlink()
        extra = conflict.with_name("extra.grd")
        extra.write_bytes(b"unrelated")
        self.assertEqual(self.client.post("/api/magic/storage/plan",json={"path":str(target)}).status_code,422)
        self.assertEqual(extra.read_bytes(), b"unrelated")
        extra.unlink()
        payload = self.plan(target)
        with patch.object(api_settings,"write_settings",side_effect=OSError("simulated failure")):
            self.assertEqual(self.client.post("/api/settings",json=payload).status_code,400)
        self.assertFalse(conflict.exists())
        self.assertEqual(self.get("magic/storage")["previous"],[])
        self.assertEqual(store.root(),root)
        self.assertEqual(self.get("magic/storage")["records"][0]["recorded"],str(root/("a"*32)/"attempt-002"))
        self.assertTrue((root/("a"*32)/"attempt-002"/"data.grd").is_file())

    def test_invalid_directory_insufficient_space_and_executable(self):
        for value in ("relative", str(self.target), str(self.target/"magic_runs"/"bad"), str(self.target_db)):
            self.assertEqual(self.client.post("/api/settings", json={"magic_runs_dir":value}).status_code,400)
        self.assertEqual(self.client.post("/api/settings",json={"magic_exe_path":str(self.target_db)}).status_code,400)
        with patch("engine.magic_storage.shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            self.assertEqual(self.client.post("/api/settings",json={"magic_runs_dir":str(self.target/"large")}).status_code,400)
        self.assertEqual(store.root(), self.target / "magic_runs")
