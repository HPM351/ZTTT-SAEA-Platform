"""设置页“工程副本”的三种取值（12-13）：复制并保留 / 复制、任务成功结束后删除 / 不复制；副本目录填了，所有任务都放那里。
只用临时目录和一份临时设置文件，不启动 CST。任务层面的验证在 test_workflow_bo / test_workflow_tasks / test_workflow_nn。"""
import json
import os
import stat
import sys
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

try:
    import _winapi
except ImportError:               # 非 Windows 上没有目录联接
    _winapi = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import project_config as pc
from engine import job_files


@contextmanager
def copy_settings(folder, **settings):
    """把设置页的取值写进一份临时设置文件（engine/job_files.py 建副本时现读），环境变量不参与。"""
    path = Path(folder) / "app_settings.json"
    path.write_text(json.dumps(settings), encoding="utf-8")
    with patch.object(pc, "get_settings_path", return_value=path), patch.dict(os.environ):
        os.environ.pop("HPM_WORK_DIR", None)
        yield


class ProjectCopyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.source = self.root / "originals" / "tube.cst"
        self.source.parent.mkdir()
        self.source.write_bytes(b"source project")
        # 扫参 / 批次 / 神经网络的副本默认放 PROJECT_ROOT，混合 BO 和普通 BO 放自己的归档目录
        self.jobs, self.archive, self.custom = self.root / "jobs", self.root / "runs", self.root / "elsewhere"
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", self.jobs))
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("HPM_WORK_DIR", None)

    def test_moved_project_keeps_content_id_but_not_other_projects_cached_roles(self):
        from engine import precheck, lawlib
        def keys(path):
            return precheck.staging_folder(path, self.archive), lawlib._vars_key(["radius"], path)

        original = job_files.project_revision(self.source)
        original_keys = keys(self.source)
        moved = self.root / "other-machine" / self.source.name
        moved.parent.mkdir()
        moved.write_bytes(self.source.read_bytes())
        self.assertEqual(job_files.project_revision(moved), original)
        self.source.write_bytes(b"another project")
        self.assertEqual(keys({"cstPath": str(self.source), "projectRevision": original}), original_keys)
        for path in (moved, self.source):
            for old, new in zip(original_keys, keys(path)):
                self.assertNotEqual(old, new)

    def test_same_size_and_mtime_still_require_a_new_project_signature(self):
        info = self.source.stat()
        before = job_files.project_revision(self.source)
        self.source.write_bytes(b"X"*info.st_size)
        os.utime(self.source, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertNotEqual(before, job_files.project_revision(self.source))
        cfg = {"cstPath": str(self.source)}
        with self.assertRaisesRegex(ValueError, "缺少工程摘要"):
            job_files.check_resume_project(cfg, {}, "sim_1")
        with self.assertRaisesRegex(ValueError, "断点不匹配"):
            job_files.check_resume_project({**cfg, "projectRevision": before}, {}, "sim_1")

    def test_cleanup_is_bound_to_the_actual_folder_and_policy_at_launch(self):
        for mode in ("clean", "keep"):
            task, owner = f"sim_{mode}", {}
            with copy_settings(self.root, work_dir=str(self.jobs), project_copy_mode=mode):
                work = Path(job_files.working_project(task, self.source, ownership=owner))
                work.with_suffix("").mkdir()
                (work.with_suffix("") / "live").write_bytes(b"result")
            with copy_settings(self.root, work_dir=str(self.custom), project_copy_mode="clean"):
                backup = job_files.copy_location(task, self.source)
                backup.with_suffix("").mkdir(parents=True)
                backup.write_bytes(b"backup")
                marker = backup.with_suffix("") / "keep"
                marker.write_bytes(b"history")
                self.assertEqual(job_files.remove_working_project(task, self.source, ownership=owner),
                                 mode == "clean")
            self.assertEqual(work.exists(), mode == "keep")
            self.assertEqual(backup.read_bytes(), b"backup")
            self.assertEqual(marker.read_bytes(), b"history")
            self.assertEqual(self.source.read_bytes(), b"source project")

    def test_clean_resume_only_recovers_the_owners_registered_directory(self):
        with copy_settings(self.root, project_copy_mode="clean"):
            owner = {}
            task = "sim_resume"
            work = Path(job_files.working_project(task, self.source, ownership=owner))
            owner_snapshot = {"path": str(work), "directory": list(owner["directory"])}
            recovered = {}
            job_files.working_project(task, self.source, expected_revision=job_files.project_revision(work),
                                      ownership=recovered, previous_owner=owner_snapshot)
            self.assertEqual(owner, recovered)
            work.parent.rename(work.parent.with_name("moved"))
            work.parent.mkdir()
            work.write_bytes(b"other")
            self.assertFalse(job_files.remove_working_project(task, self.source, ownership=recovered))
            self.assertEqual(work.read_bytes(), b"other")
            work.unlink()
            work.with_suffix("").mkdir()
            job_files.working_project(task, self.source, ownership=recovered)
            self.assertFalse(recovered)
            self.assertTrue(work.with_suffix("").is_dir())

    def test_replacement_after_api_validation_is_not_published_as_a_work_copy(self):
        revision = job_files.project_revision(self.source)
        self.source.write_bytes(b"replaced")
        with copy_settings(self.root):
            with self.assertRaisesRegex(ValueError, "准备任务"):
                job_files.working_project("sim_a", self.source, expected_revision=revision)
            self.assertFalse(job_files.copy_location("sim_a", self.source).exists())

    def test_resume_after_copy_mode_change_and_missing_stop_signature(self):
        cfg = {"cstPath": str(self.source), "projectRevision": job_files.project_revision(self.source)}
        self.source.write_bytes(b"saved by solver")
        saved = job_files.project_revision(self.source)
        with copy_settings(self.root):
            self.assertEqual(job_files.check_resume_project(cfg, {"work_revision": saved}, "sim_a"), saved)
            copy = Path(job_files.working_project("sim_a", self.source, expected_revision=saved))
            copy.write_bytes(b"unrelated file after crash")
            with self.assertRaisesRegex(ValueError, "工作副本"):
                job_files.check_resume_project(cfg, {}, "sim_a")

    def test_default_copies_each_task_type_into_its_own_folder(self):
        with copy_settings(self.root):
            self.assertEqual(pc.get_project_copy_mode(), "keep")
            plain = Path(job_files.working_project("sweep_a", self.source))
            bo = Path(job_files.working_project("sim_b", self.source, self.archive))
        self.assertEqual((plain, bo), (self.jobs / "sweep_a" / "tube.cst", self.archive / "sim_b" / "tube.cst"))
        self.assertEqual(plain.read_bytes(), b"source project")
        self.assertEqual(bo.read_bytes(), b"source project")
        self.assertEqual([p.name for p in self.source.parent.iterdir()], ["tube.cst"])

    def test_configured_directory_holds_every_task_type(self):
        for mode in ("keep", "clean", "none"):
            target = self.custom / mode
            with self.subTest(mode=mode), copy_settings(self.root, project_copy_mode=mode, work_dir=str(target)):
                self.assertEqual(pc.get_project_copy_dir(), target)
                plain = Path(job_files.working_project("sweep_a", self.source))
                bo = Path(job_files.working_project("sim_b", self.source, self.archive))
            if mode == "none":
                self.assertEqual((plain, bo), (self.source.resolve(), self.source.resolve()))
                self.assertFalse(target.exists())
            else:
                self.assertEqual((plain, bo), (target / "sweep_a" / "tube.cst", target / "sim_b" / "tube.cst"))

    def test_environment_variable_holds_every_task_type_as_well(self):
        with copy_settings(self.root), patch.dict(os.environ, {"HPM_WORK_DIR": str(self.custom)}):
            self.assertEqual(Path(job_files.working_project("sim_b", self.source, self.archive)),
                             self.custom / "sim_b" / "tube.cst")

    def test_without_a_copy_the_source_project_is_returned_untouched(self):
        with copy_settings(self.root, project_copy_mode="none"):
            self.assertFalse(job_files.copies_enabled())
            for task_id in ("sweep_a", "sim_b"):
                self.assertEqual(Path(job_files.working_project(task_id, self.source, self.archive)), self.source.resolve())
        self.assertEqual((self.jobs.exists(), self.archive.exists()), (False, False))
        self.assertEqual(self.source.read_bytes(), b"source project")

    def test_unknown_mode_falls_back_to_copying(self):
        with copy_settings(self.root, project_copy_mode="whenever"):
            self.assertEqual(pc.get_project_copy_mode(), "keep")
            self.assertEqual(Path(job_files.working_project("sim_b", self.source, self.archive)),
                             self.archive / "sim_b" / "tube.cst")

    def test_an_existing_copy_is_reused_and_never_replaced(self):
        with copy_settings(self.root):
            work = Path(job_files.working_project("sim_b", self.source, self.archive))
            work.write_bytes(b"edited by the task")
            self.source.write_bytes(b"changed since")
            self.assertEqual(job_files.working_project("sim_b", self.source, self.archive), str(work))
        self.assertEqual(work.read_bytes(), b"edited by the task")

    def test_invalid_task_ids_are_rejected_in_every_mode(self):
        for mode in pc.PROJECT_COPY_MODES:
            with self.subTest(mode=mode), copy_settings(self.root, project_copy_mode=mode):
                with self.assertRaises(ValueError):
                    job_files.working_project("../elsewhere", self.source, self.archive)
                self.assertFalse(job_files.remove_working_project("../elsewhere", self.source, self.archive))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["app_settings.json", "originals"])

    def make_copy(self, levels=5):
        """建一份副本，再模仿 CST 在它旁边生成工程文件夹：几层深的结果、只读的缓存。"""
        work = Path(job_files.working_project("sim_b", self.source, self.archive))
        project = work.with_suffix("")
        nested = project / "Result" / "PT PIC Solver" / "1" / "e_"
        for _ in range(levels):
            nested = nested / "field_component_t"
        nested.mkdir(parents=True)
        (nested / "run.bin").write_bytes(b"\0" * 32)
        locked = project / "ModelCache" / "mesh.sdb"
        locked.parent.mkdir()
        locked.write_bytes(b"cache")
        locked.chmod(stat.S_IREAD)
        (work.parent / "summary.json").write_text("{}", encoding="utf-8")
        return work, project, locked, nested

    def test_finished_task_removes_only_its_own_copy(self):
        with copy_settings(self.root):
            work, project, locked, nested = self.make_copy()
            neighbour = job_files.copy_location("sim_other", self.source, self.archive)
            neighbour.parent.mkdir(parents=True)
            neighbour.write_bytes(b"another task")
            with copy_settings(self.root, project_copy_mode="clean"):
                self.assertTrue(job_files.remove_working_project("sim_b", self.source, self.archive))
                self.assertTrue(job_files.remove_working_project("sim_b", self.source, self.archive))
        self.assertEqual((work.exists(), project.exists(), locked.exists(), nested.exists()), (False,) * 4)
        # 归档正文、别的任务的副本、源工程都不碰
        self.assertEqual([p.name for p in work.parent.iterdir()], ["summary.json"])
        self.assertEqual(neighbour.read_bytes(), b"another task")
        self.assertEqual(self.source.read_bytes(), b"source project")

    def test_deep_result_paths_do_not_stop_the_removal(self):
        with copy_settings(self.root):
            _, project, _, nested = self.make_copy()
        deep = nested
        for _ in range(10):
            deep = deep / "field_component_t"
        extended = Path(job_files._LONG_PATH + str(deep))     # 超过 260 个字符的路径要加前缀才建得出来
        self.assertGreater(len(str(deep)), 260)
        extended.mkdir(parents=True)
        (extended / "run.bin").write_bytes(b"\0")
        with copy_settings(self.root, project_copy_mode="clean"):
            self.assertTrue(job_files.remove_working_project("sim_b", self.source, self.archive))
        self.assertFalse(project.exists())

    def test_task_folders_that_only_held_a_copy_are_taken_away(self):
        with copy_settings(self.root):
            work = Path(job_files.working_project("sweep_a", self.source))
            work.with_suffix("").mkdir()
            bo = Path(job_files.working_project("sim_b", self.source, self.archive))
            bo.with_suffix("").mkdir()
            (bo.parent / "summary.json").write_text("{}", encoding="utf-8")
        with copy_settings(self.root, project_copy_mode="clean"):
            self.assertTrue(job_files.remove_working_project("sweep_a", self.source))
            self.assertFalse((self.jobs / "sweep_a").exists())          # 只放副本的那一层空了就收掉
            self.assertTrue(job_files.remove_working_project("sim_b", self.source, self.archive))
            self.assertEqual([p.name for p in (self.archive / "sim_b").iterdir()], ["summary.json"])

    def test_with_a_configured_directory_the_empty_task_folder_is_taken_away_for_bo_too(self):
        with copy_settings(self.root, work_dir=str(self.custom)):
            work = Path(job_files.working_project("sim_b", self.source, self.archive))
            work.with_suffix("").mkdir()
            self.assertEqual(work.parent, self.custom / "sim_b")
            self.assertFalse(self.archive.exists())
        with copy_settings(self.root, project_copy_mode="clean", work_dir=str(self.custom)):
            self.assertTrue(job_files.remove_working_project("sim_b", self.source, self.archive))
        self.assertEqual(list(self.custom.iterdir()), [])           # 这一层只放副本，空了就收掉

    def test_nothing_is_removed_in_the_other_modes(self):
        with copy_settings(self.root):
            work, project, locked, nested = self.make_copy()
        for mode in ("keep", "none"):
            with self.subTest(mode=mode), copy_settings(self.root, project_copy_mode=mode):
                self.assertFalse(job_files.remove_working_project("sim_b", self.source, self.archive))
        self.assertEqual((work.is_file(), project.is_dir(), locked.is_file(), nested.is_dir()), (True,) * 4)

    def test_a_task_that_ran_on_the_source_project_is_left_alone_when_the_setting_changes(self):
        # 开跑时选的是不复制，跑到一半改成“成功后删除”：收尾时没有副本可删，源工程不能被碰
        with copy_settings(self.root, project_copy_mode="none"):
            job_files.working_project("sim_b", self.source, self.archive)
        with copy_settings(self.root, project_copy_mode="clean"):
            job_files.remove_working_project("sim_b", self.source, self.archive)
        self.assertEqual(self.source.read_bytes(), b"source project")
        self.assertFalse(self.archive.exists())

    def test_the_source_project_is_never_removed(self):
        # 源工程自己就在副本位置上（比如有人把源工程放进了副本目录）：认出来就不删
        inside = self.jobs / "sweep_a" / "tube.cst"
        inside.parent.mkdir(parents=True)
        inside.write_bytes(b"source project")
        with copy_settings(self.root, project_copy_mode="clean"):
            self.assertFalse(job_files.remove_working_project("sweep_a", inside))
        self.assertEqual(inside.read_bytes(), b"source project")

    @unittest.skipUnless(_winapi is not None and hasattr(_winapi, "CreateJunction"), "需要 Windows 目录联接")
    def test_a_link_in_the_copy_place_is_not_followed(self):
        inside = self.jobs / "sweep_a" / "tube.cst"
        inside.parent.mkdir(parents=True)
        inside.write_bytes(b"copy")
        link = inside.with_suffix("")
        _winapi.CreateJunction(str(self.source.parent), str(link))
        self.addCleanup(os.rmdir, link)
        with copy_settings(self.root, project_copy_mode="clean"):
            self.assertTrue(job_files.remove_working_project("sweep_a", self.source))
        self.assertTrue(link.exists())                           # 联接本身不动，更不会顺着它删到源工程
        self.assertEqual(self.source.read_bytes(), b"source project")


class ProjectCopySettingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(TemporaryDirectory())) / "app_settings.json"
        stack.enter_context(patch.object(pc, "get_settings_path", return_value=self.path))
        from fastapi.testclient import TestClient
        import main
        from engine import api_settings
        stack.enter_context(patch.object(api_settings, "get_cst_probe", AsyncMock(return_value={})))
        stack.enter_context(patch.object(api_settings, "detect_cst_installations", return_value=[]))
        # 写设置要带会话令牌，页面上是自动带的
        self.client = stack.enter_context(
            TestClient(main.app, headers={"X-HPM-Token": api_settings.get_session_token()}))

    def test_setting_round_trips_and_rejects_unknown_values(self):
        shown = self.client.get("/api/settings").json()
        self.assertEqual((shown["settings"]["project_copy_mode"], shown["runtime"]["project_copy_mode"]), ("keep", "keep"))
        for mode in ("clean", "none", "keep"):
            response = self.client.post("/api/settings", json={"project_copy_mode": mode})
            self.assertEqual(response.status_code, 200, response.text)
            shown = self.client.get("/api/settings").json()
            self.assertEqual((shown["settings"]["project_copy_mode"], shown["runtime"]["project_copy_mode"]), (mode, mode))
        response = self.client.post("/api/settings", json={"project_copy_mode": "sometimes"})
        self.assertEqual(response.status_code, 400)
        shown = self.client.get("/api/settings").json()
        self.assertEqual(shown["settings"]["project_copy_mode"], "keep")      # 认不出的值不写进去


if __name__ == "__main__":
    unittest.main()
