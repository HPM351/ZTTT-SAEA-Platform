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
        self.assertEqual(main.get_running_task()["task_id"], "sim_active")
        self.assertEqual(
            main.get_running_task()["task_status"],
            "stopping",
        )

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
