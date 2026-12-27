import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import main
except ModuleNotFoundError:
    main = None

from engine.task_runtime import task_status_flags


@unittest.skipIf(main is None, "项目后端依赖未安装")
class MainContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        task_status_flags.clear()

    def tearDown(self):
        task_status_flags.clear()

    async def test_sweep_and_optimization_configs_are_kept_separate(self):
        with tempfile.TemporaryDirectory() as config_dir:
            with patch.object(main, "CONFIG_DIR", config_dir):
                shared_path = r"F:\models\same_project.cst"
                sweep_config = {
                    "configType": "sweep",
                    "cstPath": shared_path,
                    "taskName": "sweep",
                    "paramsList": [{"name": "x", "isSweep": True, "points": 3}],
                    "targetsList": [{"name": "Power"}],
                }
                optimization_config = {
                    "configType": "optimization",
                    "cstPath": shared_path,
                    "taskName": "optimization",
                    "paramsList": [{"name": "x", "opt": True}],
                    "targetsList": [{"name": "Efficiency"}],
                }

                await main.api_save_config(sweep_config)
                await main.api_save_config(optimization_config)

                loaded_sweep = await main.api_load_config(
                    main.LoadConfigRequest(cstPath=shared_path, configType="sweep")
                )
                loaded_optimization = await main.api_load_config(
                    main.LoadConfigRequest(
                        cstPath=shared_path,
                        configType="optimization",
                    )
                )

                self.assertEqual(loaded_sweep["config"]["taskName"], "sweep")
                self.assertEqual(
                    loaded_optimization["config"]["taskName"],
                    "optimization",
                )
                self.assertEqual(len(list(Path(config_dir).glob("*.json"))), 2)

    async def test_stop_enters_stopping_state_until_worker_exits(self):
        task_status_flags["sim_active"] = "running"

        response = await main.stop_optimization("sim_active")

        self.assertEqual(response["status"], "success")
        self.assertEqual(task_status_flags["sim_active"], "stopping")
        # the answer now also looks the task record up; there is none here
        from types import SimpleNamespace

        class NoRecord:
            def query(self, *args):
                return SimpleNamespace(filter=lambda *a, **k: SimpleNamespace(first=lambda: None))

            def close(self):
                pass

        with patch.object(main, "SessionLocal", NoRecord):
            answer = main.get_running_task()
        self.assertEqual((answer["task_id"], answer["task_status"]), ("sim_active", "stopping"))
        self.assertEqual({"task_name", "cst_path", "currentGen", "totalGen"} & set(answer), set())

    async def test_resume_speaks_in_points_for_the_point_by_point_bo_and_in_generations_otherwise(self):
        """12-07：续跑的说法按算法来。逐点选点的 BO 按点号，按批的 GA / PSO 按代。"""
        from types import SimpleNamespace

        from database import Task
        task = Task(id="sim_half", name="half", cst_path="x.cst", config_json="{}", status="stopped")

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def query(self, *args):
                if len(args) == 4:
                    rows = ([(i, {"x": .5}, 1., True) for i in range(1, 5)]
                            if args[0].key == "ind_index" else [])
                    return SimpleNamespace(filter=lambda *a: SimpleNamespace(
                        order_by=lambda *columns: SimpleNamespace(all=lambda: rows)))
                return SimpleNamespace(filter=lambda *a, **k: SimpleNamespace(
                    first=lambda: task, update=lambda values: setattr(task, "status", values["status"]) or 1))

            def commit(self):
                pass

            def close(self):
                pass

        import numpy as np
        from engine.job_files import project_revision
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        source = Path(root.name) / "x.cst"
        source.write_bytes(b"contract")
        for kind, unit in (("BO-COLD", "点"), ("SAEA-GA", "代")):
            task.status = "stopped"
            task.config_json = {
                "algo": {"type": kind, "nGen": 15, "nPop": 4, "bo": {"hybridRandom": 11}},
                "cstPath": str(source), "projectRevision": project_revision(source),
                "paramsList": [{"name": "x", "min": 0, "max": 1, "opt": True, "val": .5}],
                "targetsList": [{"name": "y", "mode": "maximize", "path": "y"}]}
            ckpt = {"algo_type": kind, "gen": 12}
            if kind == "BO-COLD":
                policy = main.ColdBO(task.config_json)
                state = policy.new_state()
                for point in policy.initial:
                    policy.observe(state, point, {"y": 3.0}, 1.)
                ckpt["bo_state"] = state
            else:
                ckpt.update(opt_names=["x"], Chrom=np.full((4, 1), .5), FitnV=np.ones((4, 1)))
            with patch.dict(task_status_flags, {}, clear=True), \
                    patch.object(main, "get_running_task_id", lambda **kwargs: None), \
                    patch.object(main, "load_checkpoint", lambda task_id: ckpt), \
                    patch.object(main, "SessionLocal", Session):
                response = await main.resume_optimization("sim_half", SimpleNamespace(add_task=lambda *a, **k: None))
            self.assertEqual(response["message"], f"任务 [half] 已从第 13 {unit}恢复运行")

    async def test_terminal_message_is_replayed_to_late_websocket(self):
        manager = main.ConnectionManager()
        payload = json.dumps({"type": "error", "message": "CST unavailable"})
        await manager.send_to_task(payload, "sim_fast_failure")

        class FakeWebSocket:
            def __init__(self):
                self.accepted = False
                self.messages = []

            async def accept(self):
                self.accepted = True

            async def send_text(self, message):
                self.messages.append(message)

        websocket = FakeWebSocket()
        await manager.connect(websocket, "sim_fast_failure")

        self.assertTrue(websocket.accepted)
        self.assertEqual(websocket.messages, [payload])
        self.assertNotIn("sim_fast_failure", manager.pending_terminal_messages)

    def test_spa_fallback_is_declared_after_api_and_websocket_routes(self):
        source = Path(main.__file__).read_text(encoding="utf-8")
        fallback_position = source.index('@app.get("/{catchall:path}"')

        self.assertGreater(
            fallback_position,
            source.index('@app.websocket("/ws/progress/{task_id}")'),
        )
        self.assertGreater(
            fallback_position,
            source.index('@app.get("/api/get_model_image")'),
        )


if __name__ == "__main__":
    unittest.main()
