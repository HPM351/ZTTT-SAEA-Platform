import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TaskEngineContractTests(unittest.TestCase):
    def test_checkpoint_state_is_initialized_before_it_is_loaded(self):
        source = (PROJECT_ROOT / "engine" / "task_saea.py").read_text(
            encoding="utf-8"
        )
        initialization = source.index("Chrom, FitnV = None, None")
        checkpoint_load = source.index("ckpt_state = load_checkpoint(task_id)")

        self.assertLess(initialization, checkpoint_load)
        self.assertNotIn(
            "Chrom, FitnV = None, None",
            source[checkpoint_load:],
        )

    def test_sweep_does_not_materialize_the_cartesian_product(self):
        source = (PROJECT_ROOT / "engine" / "task_sweep.py").read_text(
            encoding="utf-8"
        )

        self.assertIn(
            "all_combinations = itertools.product(*var_spaces)",
            source,
        )
        self.assertNotIn(
            "list(itertools.product(*var_spaces))",
            source,
        )


if __name__ == "__main__":
    unittest.main()
