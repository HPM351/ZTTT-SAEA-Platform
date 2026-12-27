import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import MagicMock, patch

import torch
from fastapi import BackgroundTasks

from engine import nn_service as nn
from engine import job_files


@contextmanager
def chdir(directory):
    previous = Path.cwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


class NnPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_finetuned_bundle_is_listed_and_loads_after_restart(self):
        with TemporaryDirectory() as directory, patch.dict(
            os.environ, {"HPM_MODELS_DIR": str(Path(directory) / "models")}
        ), patch.dict(nn.NN_STATE):
            # Only test storage and lookup using a synthetic single-layer model.
            model = torch.jit.trace(torch.nn.Linear(1, 1), torch.zeros(1, 1))
            manifest = {"model_id": "test", "display_name": "Test", "input_features": [{"name": "x"}],
                        "outputs": [{"name": "y"}], "meta": {"topology": "single_head"}}
            from sklearn.preprocessing import StandardScaler
            scaler = StandardScaler().fit([[1.0],[2.0]])
            version = nn._save_finetuned_model(model, manifest, {"scaler_X": scaler})["model_id"]
            models = (await nn.get_models_list())["models"]
            self.assertEqual([entry["model_id"] for entry in models], [version])
            self.assertEqual(manifest["model_id"], "test")
            await nn.load_model(nn.LoadModelRequest(model_name=version))
            self.assertEqual(nn.NN_STATE["model_id"], version)
            self.assertEqual(nn.NN_STATE["scaler_X"].n_features_in_, 1)
            sample = torch.ones(1, 1)
            torch.testing.assert_close(nn.NN_STATE["model"](sample), model(sample))

    async def test_publication_failure_cleans_up_unlisted_version(self):
        with TemporaryDirectory() as directory:
            models = Path(directory)
            replace = Path.replace
            def fail_manifest(source, destination):
                if Path(destination).suffix == ".json":
                    raise OSError("manifest write failed")
                return replace(source, destination)

            model = torch.jit.trace(torch.nn.Linear(1, 1), torch.zeros(1, 1))
            with patch.object(Path, "replace", fail_manifest), self.assertRaises(OSError):
                nn._save_finetuned_model(model, {"model_id": "test"}, {}, models)
            self.assertEqual(list(models.iterdir()), [])

    async def test_monitor_handles_offline_tasks_and_stopping(self):
        cfg = {"bounds": [[0, 1]], "param_names": ["x"], "pop_size": 1, "n_gen": 1,
               "online": {"enable": False, "unknown": "omit"}, "private": "omit"}
        with patch.dict(nn.task_status_flags, clear=True), patch.dict(nn.NN_STATE, {
                "model": object(), "scaler_X": object(), "model_id": "example"}):
            bg = BackgroundTasks()
            task_id = (await nn.start_nn_evolve(cfg, bg))["task_id"]
            self.assertEqual(nn.get_nn_task_metadata(task_id)["model_id"], "example")
            nn.task_status_flags[task_id] = "stopping"
            snapshot = nn.get_nn_task_metadata(task_id)["nn_config"]
            self.assertNotIn("private", snapshot)
            self.assertEqual(snapshot["online"], {"enable": False})
            snapshot["bounds"].clear()
            self.assertEqual(nn.get_nn_task_metadata(task_id)["nn_config"]["bounds"], [[0, 1]])
            with patch.object(nn.ea, "crtfld", side_effect=InterruptedError):
                await bg()
            self.assertEqual(nn.task_status_flags[task_id], "stopped")
            self.assertNotIn(task_id, nn._nn_task_metadata)
            self.assertEqual(nn.get_nn_task_metadata(task_id), {})
            nn.nn_ws_manager.pending_messages.pop(task_id, None)

    async def test_online_project_keeps_source_intact(self):
        package, interface = ModuleType("cst"), ModuleType("cst.interface")
        package.interface = interface
        env = MagicMock()
        interface.DesignEnvironment = lambda: env
        db = MagicMock()
        task_id = "nn_synthetic_copy"
        initial = torch.jit.trace(torch.nn.Linear(1, 1), torch.ones(1, 1))
        original_weight = initial.weight.detach().clone()

        def interrupt(parameters, lr):
            with torch.no_grad():
                next(iter(parameters)).add_(2)
            raise InterruptedError

        with TemporaryDirectory() as directory, patch.dict(sys.modules, {"cst": package, "cst.interface": interface}):
            folder = Path(directory)
            original = folder / "example.cst"
            original.write_bytes(b"synthetic fixture")
            cfg = {"bounds": [[0, 1]], "online": {"enable": True, "cstPath": str(original)}}
            with (patch.object(job_files, "PROJECT_ROOT", folder / "jobs"),
                  patch.object(nn, "SessionLocal", return_value=db),
                  patch.object(nn.ea, "crtfld"), patch.object(nn.ea, "crtpc"),
                  patch.object(nn.optim, "Adam", side_effect=interrupt),
                  patch.dict(nn.NN_STATE, model=initial), patch.dict(nn.task_status_flags)):
                await nn.run_nn_evolution_background(task_id, cfg)
                self.assertEqual(nn.task_status_flags[task_id], "stopped")
            copy = Path(env.open_project.call_args.args[0])
            self.assertEqual(copy, folder / "jobs" / task_id / original.name)
            self.assertEqual(copy.read_bytes(), original.read_bytes())
            self.assertEqual(db.add.call_args.args[0].cst_path, str(original))
            torch.testing.assert_close(initial.weight, original_weight)
            nn.nn_ws_manager.pending_messages.pop(task_id, None)
