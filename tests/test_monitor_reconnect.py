import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import main
from engine.nn_service import NNConnectionManager
from main import ConnectionManager


class Socket:
    def __init__(self, send_hook=None):
        self.received = []
        self.send_hook = send_hook

    async def accept(self):
        pass

    async def send_text(self, message):
        if self.send_hook:
            await self.send_hook(message)
        self.received.append(message)

    send_json = send_text


class MonitorReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_endpoint_binds_the_new_worker_only_after_accepting_the_resume(self):
        manager = ConnectionManager()
        old = manager.begin_run("same")
        stopped = json.dumps({"type": "stopped"})
        await old.send_to_task(stopped, "same")
        config = {"algo": {"type": "BO-COLD", "nGen": 2, "bo": {"hybridRandom": 1}},
                  "cstPath": "demo.cst",
                  "paramsList": [{"name": "gap", "min": 0, "max": 1, "opt": True, "val": .25}],
                  "targetsList": [{"name": "P", "mode": "maximize", "path": "signal"}]}
        task = SimpleNamespace(status="completed", name="demo", config_json=config)
        policy = main.ColdBO(config)
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"P": 1.0}, .1)
        database = MagicMock()
        database.query.return_value.filter.return_value.first.return_value = task
        start = MagicMock()
        with (patch.object(main, "manager", manager),
              patch.object(main, "get_running_task_id", return_value=None),
              patch.object(main, "check_resume_project", return_value="verified_for_socket_test"),
              patch.object(main, "load_checkpoint", return_value={"algo_type": "BO-COLD", "gen": 2, "bo_state": state}),
              patch.object(main, "SessionLocal", return_value=database),
              patch.dict(main.task_status_flags, {}, clear=True)):
            refused = await main.resume_optimization("same", start)
            self.assertEqual(refused.status_code, 409)
            self.assertEqual(manager.pending_terminal_messages["same"], stopped)
            task.status = "stopped"
            update = database.query.return_value.filter.return_value.update
            update.return_value = 0
            conflict = await main.resume_optimization("same", start)
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(manager.pending_terminal_messages["same"], stopped)
            start.add_task.assert_not_called()
            database.rollback.assert_called_once()
            update.return_value = 1
            accepted = await main.resume_optimization("same", start)
        self.assertEqual(accepted["status"], "success")
        worker = start.add_task.call_args.args[3]
        await old.send_to_task(stopped, "same")
        socket = Socket()
        await manager.connect(socket, "same")
        self.assertEqual(socket.received, [])
        await worker.send_to_task("fresh", "same")
        self.assertEqual(socket.received, ["fresh"])

    async def test_new_run_drops_cached_and_late_terminal_from_previous_run(self):
        manager = ConnectionManager()
        old = manager.begin_run("same")
        stopped = json.dumps({"type": "stopped"})
        done = json.dumps({"type": "finish"})
        await old.send_to_task(stopped, "same")
        delayed = old.send_to_task(stopped, "same")
        current = manager.begin_run("same")
        await delayed
        socket = Socket()
        await manager.connect(socket, "same")
        self.assertEqual(socket.received, [])
        await current.send_to_task(done, "same")
        await old.send_to_task(stopped, "same")
        self.assertEqual(socket.received, [done])

    async def test_nn_cursor_replays_only_unseen_chart_data_and_terminal(self):
        manager = NNConnectionManager()
        old = Socket()
        await manager.connect(old, "nn")
        def frame(gen):
            return {"gen": gen, "boxplot_data": {}, "waves_dict": {"raw": [1, 2]}}
        await manager.send_json("nn", frame(1))
        await manager.send_json("nn", frame(2))
        self.assertEqual(old.received[-1]["waves_dict"], {"raw": [1, 2]})
        manager.disconnect("nn", old)
        await manager.send_json("nn", frame(3))
        terminal = {"status": "complete", "model_id": "fixture"}
        await manager.send_json("nn", terminal)
        replacement = Socket()
        await manager.connect(replacement, "nn", after=1)
        self.assertEqual([row.get("gen") for row in replacement.received], [2, 3, None])
        self.assertEqual(replacement.received[0]["waves_dict"], {})
        self.assertEqual(replacement.received[-1], terminal)
        viewer = Socket()
        await manager.connect(viewer, "nn", after=3)
        self.assertEqual(viewer.received, [terminal])
        legacy = Socket()
        await manager.connect(legacy, "nn")
        self.assertEqual(legacy.received, [])

    async def test_nn_replay_reports_eviction_by_count_and_serialized_bytes(self):
        manager = NNConnectionManager()
        manager.REPLAY_GENERATIONS = 2
        manager.REPLAY_BYTES = 200
        await manager.connect(Socket(), "nn")
        for gen in range(1, 4):
            await manager.send_json("nn", {"gen": gen, "boxplot_data": {}})
        by_count = Socket()
        await manager.connect(by_count, "nn", after=0)
        self.assertEqual(by_count.received[0]["missing_generations"], 1)
        self.assertEqual([m["gen"] for m in by_count.received[1:]], [2, 3])
        await manager.send_json("nn", {"gen": 4, "boxplot_data": {"large": "x" * 300}})
        await manager.send_json("nn", {"gen": 5, "boxplot_data": {}})
        by_bytes = Socket()
        await manager.connect(by_bytes, "nn", after=3)
        self.assertEqual(by_bytes.received[0]["missing_generations"], 1)
        self.assertEqual([m["gen"] for m in by_bytes.received[1:]], [5])
        self.assertLessEqual(manager._replay_size, manager.REPLAY_BYTES)

    async def test_nn_replacement_receives_inflight_and_new_messages_in_order(self):
        for old_fails in (True, False):
            with self.subTest(old_fails=old_fails):
                manager = NNConnectionManager()
                started, release = asyncio.Event(), asyncio.Event()

                async def slow_send(_message):
                    started.set()
                    await release.wait()
                    if old_fails:
                        raise ConnectionError("old socket closed")

                old, new = Socket(slow_send), Socket()
                first, second = {"type": "info"}, {"type": "finish"}
                await manager.connect(old, "a")
                sending = asyncio.create_task(manager.send_json("a", first))
                await started.wait()
                await manager.connect(new, "a")
                await manager.send_json("a", second)
                self.assertEqual(new.received, [first, second])
                release.set()
                await sending
                manager.disconnect("a", old)
                self.assertIs(manager.active_connections["a"], new)
                self.assertEqual(new.received, [first, second])
                self.assertNotIn("a", manager.pending_messages)

    async def test_failed_nn_replay_keeps_only_the_unsent_suffix(self):
        manager = NNConnectionManager()
        first, second, last = ({"index": n} for n in range(3))
        for item in (first, second, last):
            await manager.send_json("a", item)

        async def fail_on_second(item):
            if item == second:
                raise ConnectionError("replay interrupted")

        failed, replacement = Socket(fail_on_second), Socket()
        await manager.connect(failed, "a")
        self.assertEqual(failed.received, [first])
        self.assertNotIn("a", manager.active_connections)
        await manager.connect(replacement, "a")
        self.assertEqual(replacement.received, [second, last])

    async def test_cancelled_old_sender_leaves_replay_with_the_replacement(self):
        manager = NNConnectionManager()
        started = asyncio.Event()
        delivered = asyncio.Event()

        async def wait_for_disconnect(_message):
            started.set()
            await asyncio.Future()

        async def mark_delivered(_message):
            delivered.set()

        original, replacement = Socket(wait_for_disconnect), Socket(mark_delivered)
        await manager.connect(original, "a")
        payload = {"type": "finish"}
        sending = asyncio.create_task(manager.send_json("a", payload))
        await started.wait()
        await manager.connect(replacement, "a")
        sending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await sending
        await asyncio.wait_for(delivered.wait(), 2)
        self.assertEqual(replacement.received, [payload])

    async def test_nn_offline_buffer_keeps_its_existing_limit(self):
        manager = NNConnectionManager()
        for index in range(510):
            await manager.send_json("a", {"index": index})
        late = Socket()
        await manager.connect(late, "a")
        self.assertEqual([item["index"] for item in late.received], list(range(10, 510)))

    async def test_main_monitor_hands_inflight_message_to_new_subscriber_once(self):
        manager = ConnectionManager()
        event = json.dumps({"type": "finish"})
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_send(_message):
            started.set()
            await release.wait()
            raise ConnectionError("old socket closed")

        old, new, peer = Socket(slow_send), Socket(), Socket()
        await manager.connect(old, "a")
        await manager.connect(peer, "a")
        sending = asyncio.create_task(manager.send_to_task(event, "a"))
        await started.wait()
        await manager.connect(new, "a")
        self.assertEqual(new.received, [event])
        release.set()
        await sending
        self.assertEqual(new.received, [event])
        self.assertEqual(peer.received, [event])
        self.assertNotIn(old, manager.active_connections["a"])
        self.assertNotIn("a", manager.pending_terminal_messages)

    async def test_failed_main_replay_remains_available_to_next_connection(self):
        manager = ConnectionManager()
        event = json.dumps({"type": "error"})

        async def fail(_message):
            raise ConnectionError("connection lost before replay")

        await manager.send_to_task(event, "a")
        with self.assertRaises(ConnectionError):
            await manager.connect(Socket(fail), "a")
        self.assertNotIn("a", manager.active_connections)
        self.assertEqual(manager.pending_terminal_messages["a"], event)
        replacement = Socket()
        await manager.connect(replacement, "a")
        self.assertEqual(replacement.received, [event])
        self.assertNotIn("a", manager.pending_terminal_messages)
