import unittest

from engine.task_runtime import get_running_task_id, task_status_flags


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        task_status_flags.clear()

    def tearDown(self):
        task_status_flags.clear()

    def test_running_task_blocks_new_work(self):
        task_status_flags["sim_a"] = "running"
        self.assertEqual(get_running_task_id(), "sim_a")

    def test_stopping_task_still_blocks_new_work(self):
        task_status_flags["sweep_a"] = "stopping"
        self.assertEqual(get_running_task_id(), "sweep_a")

    def test_terminal_tasks_do_not_block_new_work(self):
        task_status_flags.update(
            {
                "sim_done": "completed",
                "sim_stopped": "stopped",
                "sim_error": "error",
            }
        )
        self.assertIsNone(get_running_task_id())

    def test_resume_can_exclude_its_own_task(self):
        task_status_flags["sim_resume"] = "stopping"
        self.assertIsNone(get_running_task_id(exclude_task_id="sim_resume"))


if __name__ == "__main__":
    unittest.main()
