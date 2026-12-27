import os
import json
import random
import asyncio
import traceback
from copy import deepcopy
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi import BackgroundTasks, WebSocketDisconnect
import numpy as np
import pandas as pd
import geatpy as ea
import uuid

from fastapi import APIRouter, HTTPException, WebSocket
from pydantic import BaseModel
from typing import Dict, List

from database import SessionLocal, Task, NnOnlineLog, Individual, Waveform
from engine.bo_cold import FREQUENCY_METHODS, number, validate_cst_targets, validate_fluctuation_pair
from engine.job_files import remove_working_project, working_project
from engine.task_runtime import get_running_task_id, guard_task_start, task_status_flags, run_async_guarded, finish_task
from project_config import (
    APP_ROOT,
    get_models_dir,
    is_addon_enabled,
    is_desktop_mode,
    mount_addon_paths,
)

mount_addon_paths()
try:
    import torch
    import torch.nn as nn
    import torch.optim as optim

    TORCH_AVAILABLE = True
except ImportError:
    torch = None
    nn = None
    optim = None
    TORCH_AVAILABLE = False


def _ensure_torch_loaded() -> bool:
    global torch, nn, optim, TORCH_AVAILABLE
    if TORCH_AVAILABLE and torch is not None:
        return True
    mount_addon_paths()
    try:
        import torch as _torch
        import torch.nn as _nn
        import torch.optim as _optim

        torch, nn, optim = _torch, _nn, _optim
        TORCH_AVAILABLE = True
        return True
    except ImportError:
        return False


def _is_torch_ready() -> bool:
    return _ensure_torch_loaded() and is_addon_enabled("pytorch")


def _require_torch():
    if not _ensure_torch_loaded():
        raise HTTPException(
            status_code=503,
            detail="当前后端无法加载 PyTorch。请在设置页查看扩展目录和组件状态。",
        )
    if not is_addon_enabled("pytorch"):
        raise HTTPException(
            status_code=503,
            detail="PyTorch 可选组件已在设置中禁用，请前往“设置 → 可选功能组件”启用后再试。",
        )


def _active_models_dir() -> Path:
    return get_models_dir()
# ==========================================
# 1. 全局状态与 Pydantic 数据模型
# ==========================================
nn_router = APIRouter(prefix="/api/nn", tags=["Neural Network"])

NN_STATE = {
    "model": None, "scaler_X": None, "scaler_y": None,
    "model_id": None, "config": None, "metadata": None,
    "model_type": "single_head", "input_dim": 4,
    "outputs_config": []
}

_nn_task_metadata = {}


def get_nn_task_metadata(task_id: str) -> dict:
    if task_status_flags.get(task_id) not in {"running", "stopping"}:
        return {}
    return deepcopy(_nn_task_metadata.get(task_id, {}))


def _monitor_config(config):
    keys = ("bounds", "param_names", "pop_size", "n_gen", "pc", "pm", "target_freq",
            "weights", "use_adaptive_mut", "mut_phases")
    online_keys = ("enable", "kSamples", "cstPath", "taskName", "stableTime", "useStableTime")
    online = config.get("online") or {}
    result = {key: config[key] for key in keys if key in config}
    result["online"] = {key: online[key] for key in online_keys if key in online}
    if "targetsList" in online:
        target_keys = ("name", "display", "path", "mode", "extractMethod", "weight",
                       "quantity", "sourceUnit", "outputUnit", "sourceFrequencyUnit",
                       "multiplier", "reference_scale", "target_val", "tolerance")
        constraint_keys = ("enable", "min", "max", "fluc_type", "max_diff", "max_fluc", "max_side_ratio")
        targets = []
        for target in online["targetsList"]:
            value = {key: target[key] for key in target_keys if key in target}
            if "constraints" in target:
                limits = target["constraints"] or {}
                value["constraints"] = {key: limits[key] for key in constraint_keys if key in limits}
            targets.append(value)
        result["online"]["targetsList"] = targets
    return deepcopy(result)


def _classification_output(output):
    name = str(output.get("name", "")).lower()
    return output.get("type") == "classification" or "logit" in name or "class" in name


def _input_names(manifest):
    features = manifest.get("input_features") or []
    if not isinstance(features, list) or any(not isinstance(f, dict) for f in features):
        raise HTTPException(status_code=422, detail="模型输入特征清单格式无效")
    return [item.get("cst_name") or item.get("name") for item in features]


def _head_index(output, position):
    """Both historical index and model_index refer to the original tensor order."""
    return output.get("model_index", output.get("index", position))


def _legacy_efficiency(output):
    return (output.get("name") == "Efficiency" and "%" in (output.get("display") or "")
            and output.get("scale_factor") is None and not output.get("unit"))


def _output_map(outputs):
    by_index = {}
    names = set()
    for position, cfg in enumerate(outputs):
        if not isinstance(cfg, dict):
            raise HTTPException(status_code=422, detail="模型输出清单格式无效")
        name, index = cfg.get("name"), _head_index(cfg, position)
        if (not isinstance(name, str) or not name.strip() or name in names or type(index) is not int
                or index < 0 or index in by_index):
            raise HTTPException(status_code=422, detail="模型输出名称或索引无效，不能重复")
        names.add(name)
        by_index[index] = cfg
    return by_index


def _check_inference_model(model_id):
    if model_id is not None and model_id != NN_STATE.get("model_id"):
        raise HTTPException(status_code=409, detail="当前加载的模型已改变，请重新加载后重试")


def _history_samples(path, config, rejected=None):
    """Only reuse data with its source model and ordered training schema attached."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    expected = config.get("model_snapshot") or {}
    if (not isinstance(data, dict) or not config.get("model_id") or data.get("model_id") != config["model_id"]
            or not expected.get("input_features") or not expected.get("outputs")
            or data.get("model_snapshot") != expected):
        raise ValueError("缺少匹配的 model_id 或 model_snapshot，无法确认历史数据的模型、字段顺序及单位")
    x = np.asarray(data.get("X"), dtype=float)
    y = np.asarray(data.get("Y", data.get("Y_power")), dtype=float)
    width = len(expected["outputs"])
    if width == 1 and y.ndim == 1:
        y = y[:, None]
    if (x.ndim != 2 or not len(x) or x.shape[1] != len(expected["input_features"])
            or y.shape != (len(x), width) or not np.isfinite(x).all() or not np.isfinite(y).all()):
        raise ValueError("历史数据的样本数、输入输出维数或数值无效")
    # 历史数据只检查标签本身的有效性，不能用今天的目标频带或波动偏好筛旧测量。
    frequency_names = {t["name"] for t in (config.get("online") or {}).get("targetsList", [])
                       if t.get("extractMethod") in {"freq_peak", "time_fft"}}
    accepted = np.ones(len(y), dtype=bool)
    for index, head in enumerate(expected["outputs"]):
        name = head["name"]
        if (name in frequency_names or head.get("quantity") == "frequency"
                or "freq" in name.lower() or "频率" in name):
            valid = y[:, index] > 0
        elif _classification_output(head):
            valid = y[:, index] > 0
        else:
            continue
        dropped = int(np.count_nonzero(accepted & ~valid))
        if dropped and rejected is not None:
            rejected[name] = dropped
        accepted &= valid
    return x[accepted].tolist(), y[accepted].tolist()


def _verified_reading(metrics, targets, outputs):
    """A valid low score can still be useful training data. Check display-only labels too."""
    from engine.evaluator import exceeds, score_and_validity

    score, valid = score_and_validity(metrics, targets, algo_type="SAEA-GA")
    for target in targets:
        limits = target.get("constraints") or {}
        if not limits.get("enable") or limits.get("max_fluc") is None:
            continue
        relative = limits.get("fluc_type", "relative") == "relative"
        actual = number(metrics.get(target["name"] + ("_fluc_rel" if relative else "_fluc_abs")))
        limit = number(limits.get("max_fluc"))
        if (actual is None or actual < 0 or limit is None
                or exceeds(actual, limit / 100 if relative else limit)):
            return score, False
    frequencies = {t["name"] for t in targets if t.get("extractMethod") in {"freq_peak", "time_fft"}}
    for out in outputs:
        if _classification_output(out):
            continue
        value = metrics.get(out["name"])
        if (not isinstance(value, (int, float, np.number)) or not np.isfinite(value)
                or (out["name"] in frequencies and value <= 0)):
            return score, False
    return score, valid


def _bind_model_config(config):
    """以实际加载的模型为准，保留历史回放需要的列定义。分类标签来自校验状态。"""
    model_id = NN_STATE["model_id"]
    if config.get("model_id") and config["model_id"] != model_id:
        raise HTTPException(status_code=409, detail="当前加载的模型已改变，请重新加载后启动任务")
    manifest = NN_STATE.get("config") or {}
    inputs = manifest.get("input_features") or []
    outputs = NN_STATE.get("outputs_config") or []
    names = _input_names(manifest)
    if names and all(names) and names != config["param_names"]:
        raise HTTPException(status_code=422, detail="输入参数与当前模型的名称或顺序不一致，请重新加载模型")
    config = {**config, "model_id": model_id, "model_snapshot": {
        "input_features": deepcopy(inputs), "outputs": deepcopy(outputs),
        "version": manifest.get("version", (manifest.get("meta") or {}).get("version")),
        "display_name": manifest.get("display_name"),
    }}
    config.pop("saved_model_id", None)
    online = config.get("online") or {}
    targets = online.get("targetsList") or []
    if not isinstance(targets, list) or any(not isinstance(t, dict) for t in targets):
        raise HTTPException(status_code=422, detail="测量项格式无效")
    labels = {out["name"] for out in outputs if _classification_output(out)}
    if any(not isinstance(t.get("name"), str) for t in targets):
        raise HTTPException(status_code=422, detail="测量名称必须是文本")
    targets = [t for t in targets if t.get("name") not in labels]
    try:
        validate_fluctuation_pair(targets)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    required = [out["name"] for out in outputs if not _classification_output(out)]
    selected = [t.get("name") for t in targets]
    if (any(not isinstance(n, str) or not n.strip() for n in selected)
            or len(set(selected)) != len(selected) or (outputs and set(selected) - set(required))):
        raise HTTPException(status_code=422, detail="测量名称重复或与当前模型的回归输出不一致")
    for target in targets:
        multiplier = number(target.get("multiplier", 1))
        scale = number(target.get("reference_scale", 1))
        method = target.get("extractMethod", "time_mean")
        if (not isinstance(method, str) or not multiplier or scale is None or scale <= 0
                or (method in FREQUENCY_METHODS and multiplier < 0)):
            raise HTTPException(status_code=422, detail=f"{target['name']} 的提取方式、量纲乘数或基准尺无效")
        if number(target.get("weight", 1)) is None or not isinstance(target.get("constraints") or {}, dict):
            raise HTTPException(status_code=422, detail=f"{target['name']} 的权重或约束无效")
        limits = target.get("constraints") or {}
        if online.get("enable") and limits.get("enable") and limits.get("max_fluc") is not None:
            cap = number(limits.get("max_fluc"))
            if (method != "time_mean" or cap is None or cap < 0
                    or limits.get("fluc_type", "relative") not in {"relative", "absolute"}):
                raise HTTPException(status_code=422, detail=f"{target['name']} 的波动限制只适用于时域均值，需要非负上限")
        if target.get("mode") == "target":
            value = target.get("target_val")
            if (not isinstance(value, (int, float)) or number(value) is None
                    or (method in FREQUENCY_METHODS and value <= 0)):
                raise HTTPException(status_code=422, detail=f"{target.get('name')} 需要有效的目标值")
    if not online.get("enable"):
        return config
    if not required:
        raise HTTPException(status_code=422, detail="当前模型没有可用于在线微调的回归输出")
    paths = {t.get("name"): str(t.get("path") or "").strip() for t in targets}
    missing = [name for name in required if not paths.get(name)]
    if missing:
        raise HTTPException(status_code=422, detail="请配置在线测量路径：" + "、".join(missing))
    try:
        validate_cst_targets(targets, require_paths=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    config["online"] = {**online, "targetsList": targets}
    return config


def _save_finetuned_model(model, config, metadata, models_dir=None, *, record_version=None):
    _require_torch()
    if models_dir is None:
        models_dir = _active_models_dir()
    models_dir = Path(models_dir)
    model_id = f"Finetuned_{uuid.uuid4().hex}"
    manifest = dict(config, model_id=model_id,
                    display_name=f"{config.get('display_name') or config['model_id']} · {model_id}")
    meta = dict(config.get("meta") or {})
    previous = {k: meta.pop(k) for k in ("train_loss", "metric_value", "metric_name", "r2", "R2", "auc") if k in meta}
    if previous:
        manifest["pretraining_evaluation"] = {"model_id": config["model_id"], **previous}
    manifest["meta"] = {**meta, "evaluation_status": "not_evaluated", "parent_model_id": config["model_id"]}
    models_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=models_dir) as folder:
        stage = Path(folder)
        weights = stage / f"{model_id}_traced.pt"
        meta = stage / f"{model_id}_meta.pth"
        descriptor = stage / f"{model_id}.json"
        model.eval()
        torch.jit.save(model, str(weights))
        torch.save(metadata, meta)
        descriptor.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        published = []
        try:
            # The model list discovers JSON manifests. Publish the manifest last.
            for source in (weights, meta, descriptor):
                destination = models_dir / source.name
                source.replace(destination)
                published.append(destination)
            if record_version is not None:
                record_version(model_id)
        except Exception:
            for path in published:
                path.unlink(missing_ok=True)
            raise
    return manifest


CST_EXECUTOR = ThreadPoolExecutor(max_workers=1)
class LoadModelRequest(BaseModel):
    model_name: str


class PredictRequest(BaseModel):
    features: List[float]
    target_index: int = -1
    model_id: str | None = None
    param_names: List[str] | None = None


class ScanRequest(BaseModel):
    scan_x: str
    scan_y: str
    base_params: Dict[str, float]
    x_min: float
    x_max: float
    y_min: float
    y_max: float
    grid_size: int = 30

    model_id: str | None = None
    target_index: int | None = None  # 目标在 PyTorch 输出张量中的索引
    target_name: str = ""  # 目标名称 (如 "Power")
    needs_inverse: bool = False  # 是否需要用 scaler_y 进行反归一化


# ==========================================
# 2. API 接口实现
# ==========================================
@nn_router.get("/status")
async def get_nn_addon_status():
    installed = _ensure_torch_loaded()
    enabled = is_addon_enabled("pytorch")
    version = ""
    cuda = False
    if installed and torch is not None:
        version = str(getattr(torch, "__version__", ""))
        cuda = bool(torch.cuda.is_available() and getattr(torch.version, "cuda", None))
    return {
        "status": "success",
        "available": bool(installed and enabled),
        "installed": installed,
        "enabled": enabled,
        "version": version,
        "cuda": cuda,
        "models_dir": str(_active_models_dir()),
    }


def _model_catalog():
    """List complete local bundles in load precedence order, keyed by their public ID."""
    models_dir = _active_models_dir()
    catalog = {}
    search_dirs = [models_dir]
    if is_desktop_mode():
        bundled = APP_ROOT / "models"
        if bundled != models_dir and bundled.is_dir():
            search_dirs.append(bundled)

    for folder in search_dirs:
        if not folder.exists():
            continue
        for filepath in sorted(folder.glob("*.json")):
            weights = filepath.with_name(f"{filepath.stem}_traced.pt")
            metadata = filepath.with_name(f"{filepath.stem}_meta.pth")
            if not weights.is_file() or not metadata.is_file():
                continue
            try:
                model_config = json.loads(filepath.read_text(encoding="utf-8-sig"))
                model_id = model_config.get("model_id") or filepath.stem
                model_config["model_id"] = model_id
                catalog.setdefault(model_id, (model_config, weights, metadata))
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                print(f"读取模型清单 {filepath.name} 失败: {exc}")
    return catalog


@nn_router.get("/models_list")
async def get_models_list():
    available_models = [manifest for manifest, _, _ in _model_catalog().values()]

    return {
        "status": "success",
        "count": len(available_models),
        "models": available_models,
        "torch_available": _is_torch_ready(),
        "torch_installed": _ensure_torch_loaded(),
        "torch_enabled": is_addon_enabled("pytorch"),
    }


class NNConnectionManager:
    # Chart-only replay for the most recent job; the original live payload stays intact.
    REPLAY_BYTES = 8 * 1024 * 1024
    REPLAY_GENERATIONS = 128

    def __init__(self):
        self.active_connections: Dict[str, WebSocket] = {}
        self.pending_messages: Dict[str, List[dict]] = {}
        self._sending: Dict[str, WebSocket] = {}
        self._replay_task = None
        self._replay = []
        self._replay_size = 0
        self._latest_gen = 0
        self._terminal = None

    async def connect(self, websocket: WebSocket, task_id: str, after: int | None = None):
        await websocket.accept()
        if after is not None:
            queued = self.pending_messages.get(task_id, [])
            queued = [item for item in queued if "gen" not in item or item["gen"] > after]
            if self._replay_task == task_id:
                available = {item["gen"] for item in queued if "gen" in item}
                replay = []
                for gen, frame in self._replay:
                    if gen > after and gen not in available:
                        replay.append(json.loads(frame))
                        available.add(gen)
                missing = self._latest_gen - after - len(available)
                if missing > 0:
                    replay.insert(0, {"type": "info", "missing_generations": missing,
                                      "message": f"有 {missing} 代预测图表已超出回放范围。下图按实际代号显示可恢复的数据。"})
                queued = replay + queued
                if self._terminal and not any(self._is_terminal(item) for item in queued):
                    queued.append(self._terminal)
            if queued:
                self.pending_messages[task_id] = queued
            else:
                self.pending_messages.pop(task_id, None)
        self.active_connections[task_id] = websocket
        await self._flush(task_id)

    def disconnect(self, task_id: str, websocket: WebSocket):
        # 断开时必须核对 WebSocket 实例的内存地址！
        # 防止旧连接的延迟断开把用户刚刚接管的新连接给误杀了
        if self.active_connections.get(task_id) is websocket:
            del self.active_connections[task_id]

    @staticmethod
    def _is_terminal(data: dict):
        return data.get("type") == "error" or data.get("status") in {"stopped", "complete"}

    async def send_json(self, task_id: str, data: dict):
        if self._replay_task != task_id:
            self._replay_task = task_id
            self._replay.clear()
            self._replay_size = 0
            self._latest_gen = 0
            self._terminal = None
        if self._is_terminal(data):
            self._terminal = {key: str(data[key])[:4096] for key in ("type", "status", "message", "model_id") if key in data}
        if "gen" in data and "boxplot_data" in data:
            self._latest_gen = data["gen"]
            # Waveforms are not consumed by the NN monitor. Store encoded chart frames
            # so a large population is charged by its actual serialized size.
            try:
                frame = json.dumps({**data, "waves_dict": {}}, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError, OverflowError):
                frame = None
            if frame is not None:
                self._replay.append((self._latest_gen, frame))
                self._replay_size += len(frame)
                while self._replay_size > self.REPLAY_BYTES or len(self._replay) > self.REPLAY_GENERATIONS:
                    self._replay_size -= len(self._replay.pop(0)[1])
        queue = self.pending_messages.setdefault(task_id, [])
        queue.append(data)
        await self._flush(task_id)

    async def _flush(self, task_id: str):
        queue = self.pending_messages.get(task_id)
        if not queue:
            return
        connection = self.active_connections.get(task_id)
        if connection is None:
            del queue[:-500]
            return
        if self._sending.get(task_id) is connection:
            return
        # A replacement immediately takes over the queue, even if an old send is blocked.
        self._sending[task_id] = connection
        try:
            while queue and self.active_connections.get(task_id) is connection:
                await connection.send_json(queue[0])
                if self.active_connections.get(task_id) is connection:
                    queue.pop(0)
        except asyncio.CancelledError:
            self.disconnect(task_id, connection)
            raise
        except Exception as exc:
            print(f"WS发送失败 [{task_id}]: {exc}")
            self.disconnect(task_id, connection)
        finally:
            if self._sending.get(task_id) is connection:
                del self._sending[task_id]
                if not queue:
                    self.pending_messages.pop(task_id, None)
                elif task_id not in self.active_connections:
                    del queue[:-500]


nn_ws_manager = NNConnectionManager()

@nn_router.websocket("/ws/monitor/{task_id}")
async def nn_monitor_ws(websocket: WebSocket, task_id: str, after: int | None = None):
    await nn_ws_manager.connect(websocket, task_id, after)
    try:
        while True:
            # 纯净监听挂起，维持心跳即可，不承担任何计算逻辑
            await websocket.receive_text()
    except WebSocketDisconnect:
        nn_ws_manager.disconnect(task_id, websocket)
    except Exception as e:
        nn_ws_manager.disconnect(task_id, websocket)
# ==========================================
# 新增：独立的 POST 启动接口 (外壳)
# ==========================================
@nn_router.post("/start_evolve")
@guard_task_start
async def start_nn_evolve(config: dict, background_tasks: BackgroundTasks):
    _require_torch()
    if NN_STATE["model"] is None or NN_STATE["scaler_X"] is None:
        raise HTTPException(status_code=409, detail="请先加载代理模型")
    bounds, names = config.get("bounds"), config.get("param_names")
    if (not isinstance(bounds, list) or not bounds or not isinstance(names, list) or not names
            or any(not isinstance(name, str) or not name.strip() for name in names)):
        raise HTTPException(status_code=422, detail="参数边界或参数名称不能为空")
    if len(bounds) != len(names):
        raise HTTPException(status_code=422, detail="参数边界与参数名称数量不一致")
    if any(not isinstance(bound, list) or len(bound) != 2
           or any(not isinstance(v, (int, float)) or number(v) is None for v in bound)
           or bound[0] > bound[1] for bound in bounds):
        raise HTTPException(status_code=422, detail="参数边界格式无效")
    if any(type(config.get(key)) is not int or config[key] < 1 for key in ("pop_size", "n_gen")):
        raise HTTPException(status_code=422, detail="种群数量和迭代代数必须为正整数")
    for key in ("pc", "pm"):
        if key in config and (not isinstance(config[key], (int, float)) or number(config[key]) is None
                              or not 0 <= config[key] <= 1):
            raise HTTPException(status_code=422, detail="交叉率和变异率必须在 0 到 1 之间")
    online_config = config.get("online", {})
    if not isinstance(online_config, dict) or not isinstance(online_config.get("enable", False), bool):
        raise HTTPException(status_code=422, detail="在线学习配置无效")
    if online_config.get("enable"):
        path = online_config.get("cstPath")
        if not isinstance(path, str) or not path.strip():
            raise HTTPException(status_code=422, detail="在线学习模式必须配置 CST 项目路径")
        count = online_config.get("kSamples", min(5, config["pop_size"]))
        if type(count) is not int or not 1 <= count <= config["pop_size"]:
            raise HTTPException(status_code=422, detail="每代验证样本数须为正整数且不超过种群数量")
        online_config["kSamples"] = count
        enabled = online_config.get("useStableTime", True)
        start = number(online_config.get("stableTime", 20.0))
        if not isinstance(enabled, bool) or (enabled and (start is None or start < 0)):
            raise HTTPException(status_code=422, detail="请按 CST 时间轴原单位填写有效的非负稳态起始时间")

    running_task_id = get_running_task_id()
    if running_task_id:
        raise HTTPException(
            status_code=409,
            detail=f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
        )

    config = _bind_model_config(config)
    task_id = f"nn_{uuid.uuid4().hex[:12]}"
    _nn_task_metadata[task_id] = {"model_id": NN_STATE["model_id"], "nn_config": _monitor_config(config),
                                  "currentGen": 0, "totalGen": int(config["n_gen"])}
    task_status_flags[task_id] = "running"
    background_tasks.add_task(run_async_guarded, run_nn_evolution_background, task_id, config)

    return {"status": "success", "task_id": task_id, "message": "后台演化线程已就绪"}
def _validate_bundle(model, manifest, metadata):
    """整包试推理通过才允许替换已加载状态。"""
    try:
        width = len(_input_names(manifest))
        if width < 1:
            raise ValueError("输入清单为空")
        heads = _output_map(manifest.get("outputs") or [])
        scaler = metadata.get("scaler_X")
        sample = np.asarray(scaler.transform(np.zeros((2, width))), dtype=float)
        if sample.shape != (2, width) or not np.isfinite(sample).all():
            raise ValueError("输入缩放器与模型维度不匹配")
        with torch.no_grad():
            result = model(torch.FloatTensor(sample))
        multi = isinstance(result, tuple)
        tensors = result if multi else (result,)
        if not heads or set(heads) != set(range(len(tensors))):
            raise ValueError("输出清单与模型通道不一致")
        inverse = metadata.get("pout_scaler", metadata.get("scaler_y"))
        for i, output in enumerate(tensors):
            if tuple(output.shape) != (2, 1) or not torch.isfinite(output).all():
                raise ValueError("输出维度或试预测数值无效")
            if heads[i].get("needs_inverse", not multi and inverse is not None):
                if inverse is None:
                    raise ValueError("缺少输出缩放器")
                y = inverse.inverse_transform(output.numpy())
                recovered = inverse.transform(y)
                if (np.shape(y) != (2, 1) or not np.isfinite(y).all() or np.shape(recovered) != (2, 1)
                        or not np.isfinite(recovered).all()):
                    raise ValueError("输出缩放器与模型维度不匹配")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"模型包不完整或不匹配，请检查输入和输出缩放器、通道及维度。{exc}") from exc


@nn_router.post("/load")
async def load_model(req: LoadModelRequest):
    """终极进化版：JSON 确立配置主权，TorchScript 免解耦加载"""
    _require_torch()
    running_task_id = get_running_task_id()
    if running_task_id and running_task_id.startswith("nn_"):
        raise HTTPException(
            status_code=409,
            detail=f"神经网络任务 {running_task_id} 正在运行，暂不能切换代理模型",
        )

    bundle = _model_catalog().get(req.model_name)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"找不到配套的模型(.pt)、元数据(.pth)或配置文件(.json)！")
    model_config, model_path, meta_path = bundle
    _output_map(model_config.get("outputs") or [])
    names = _input_names(model_config)
    if (any(not isinstance(n, str) or not n.strip() for n in names) or len(set(names)) != len(names)):
        raise HTTPException(status_code=422, detail="模型输入参数名称必须非空且唯一")
    try:
        # 1. 加载“环境工具箱”（仅用于读取安全的 scikit-learn Scaler 对象）
        # 注意: weights_only=False 是必须的，因为 meta.pth 包含 sklearn StandardScaler 对象
        # 若改为 True 会拒绝加载。安全风险可控（仅加载自托管模型文件）。
        meta_data = torch.load(meta_path, map_location='cpu', weights_only=False)

        # 2. 加载“黑盒模型”（彻底摆脱 class 类依赖）
        model = torch.jit.load(model_path, map_location='cpu')
        model.eval()  # 确保处于预测模式

        # 3. 极简挂载到全局状态
        _validate_bundle(model, model_config, meta_data)
        NN_STATE.update(
            model=model, model_id=model_config["model_id"],
            config=model_config, metadata=meta_data,
            scaler_X=meta_data.get('scaler_X'),
            scaler_y=meta_data.get('pout_scaler', meta_data.get('scaler_y')),
            model_type=model_config.get('meta', {}).get('topology', 'single_head'),
            input_dim=len(model_config.get('input_features', [])),
            outputs_config=model_config.get('outputs', []),
        )

        return {
            "status": "success",
            "message": f"成功载入 {req.model_name} ({NN_STATE['input_dim']} 维)",
            "input_dim": NN_STATE['input_dim'],
            "manifest": model_config,
        }

    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()  # 在控制台打印完整报错
        raise HTTPException(status_code=500, detail=f"模型智能装载失败: {str(e)}")


@nn_router.post("/predict")
async def predict_single(data: PredictRequest):
    """多维正向推演 (完全动态版)"""
    _require_torch()
    if NN_STATE["model"] is None: raise HTTPException(status_code=400, detail="请先加载模型")
    _check_inference_model(data.model_id)
    names = _input_names(NN_STATE.get("config") or {})
    if names and (len(names) != len(data.features) or (data.param_names is not None and data.param_names != names)):
        raise HTTPException(status_code=422, detail="预测输入字段或顺序与模型不一致")
    heads = _output_map(NN_STATE.get("outputs_config") or [])
    if heads and data.target_index >= 0 and data.target_index not in heads:
        raise HTTPException(status_code=422, detail="预测输出通道与模型不一致")

    try:
        input_arr = np.array([data.features])
        input_scaled = NN_STATE["scaler_X"].transform(input_arr)
        input_tensor = torch.FloatTensor(input_scaled)

        with torch.no_grad():
            model_out = NN_STATE["model"](input_tensor)

            if isinstance(model_out, tuple):
                raw_predictions = []
                outputs_cfg = NN_STATE.get("outputs_config", [])

                if not outputs_cfg:
                    # 兼容旧版本硬编码（防崩兜底，万一你加载了没写配置的老模型）
                    cls_val = float(model_out[0].numpy()[0][0])
                    pout_scaled = model_out[1].numpy()
                    pout_real = float(NN_STATE["scaler_y"].inverse_transform(pout_scaled)[0][0]) if NN_STATE[
                        "scaler_y"] else float(pout_scaled[0][0])
                    freq_real = float(model_out[2].numpy()[0][0])
                    raw_predictions = [cls_val, pout_real, freq_real]
                else:
                    #全新动态解析逻辑：遍历模型所有的输出头
                    for i, out_tensor in enumerate(model_out):
                        val_scaled = out_tensor.numpy()
                        # 查找当前 tensor 对应的配置字典 (通过 index 对齐)
                        cfg = heads.get(i, {})

                        # 如果配置中明确要求 needs_inverse，才进行反归一化
                        if cfg.get('needs_inverse', False) and NN_STATE["scaler_y"] is not None:
                            val_real = NN_STATE["scaler_y"].inverse_transform(val_scaled)[0][0]
                        else:
                            val_real = val_scaled[0][0]

                        # 保证严格按元组原始顺序塞入列表返回给前端
                        raw_predictions.append(float(val_real))
            else:
                # 兼容旧的单头模型
                pred_scaled = model_out.numpy()
                inverse = heads.get(0, {}).get("needs_inverse", NN_STATE["scaler_y"] is not None)
                raw_pred = (NN_STATE["scaler_y"].inverse_transform(pred_scaled) if inverse else pred_scaled)[0]
                raw_predictions = [float(x) for x in raw_pred]

            input_tensor_grad = torch.FloatTensor(input_scaled)
            input_tensor_grad.requires_grad = True

            with torch.enable_grad():
                grad_out = NN_STATE["model"](input_tensor_grad)

                #核心修复 1：动态识别求导目标
                target_idx = 0
                if isinstance(grad_out, tuple):
                    if data.target_index >= 0:
                        target_idx = data.target_index
                    else:
                        # 兜底：如果没有指定，自动寻找第一个非分类头
                        for c_idx, cfg in enumerate(NN_STATE.get("outputs_config", [])):
                            if not _classification_output(cfg):
                                target_idx = _head_index(cfg, c_idx)
                                break
                    target_obj = grad_out[target_idx].sum()
                else:
                    target_obj = grad_out.sum()

                target_obj.backward()

                # 直接使用归一化空间的梯度，它完美代表了当前状态下参数的推移敏感度
                grads = input_tensor_grad.grad[0].numpy()

                # 将“按最大值固定放缩到20”改为“按绝对值总和计算相对贡献百分比 (%)”
                sum_abs_grads = np.sum(np.abs(grads)) + 1e-6

                # 这样所有参数的柱子绝对值加起来刚好是 100%，更加直观合理
                local_shap = [round(float(v / sum_abs_grads * 100.0), 2) for v in grads]

            return {
                "status": "success",
                "raw_predictions": raw_predictions,
                "local_shap": local_shap
            }
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"预测计算出错: {str(e)}")


@nn_router.post("/scan3d")
async def generate_3d_scan(data: ScanRequest):
    """自适应 3D 地形矩阵生成"""
    _require_torch()
    if NN_STATE["model"] is None: raise HTTPException(status_code=400, detail="请先加载模型")

    _check_inference_model(data.model_id)
    param_map = _input_names(NN_STATE.get("config") or {})
    if (not param_map or set(param_map) != set(data.base_params) or data.scan_x == data.scan_y
            or data.scan_x not in param_map or data.scan_y not in param_map):
        raise HTTPException(status_code=422, detail="扫描变量必须匹配当前模型输入，且 X/Y 轴不能重复")
    heads = _output_map(NN_STATE.get("outputs_config") or [])
    # A named scan resolves the selected output against the loaded manifest,
    # even when an older client supplied a hard-coded channel number.
    idx = data.target_index if data.target_index is not None else 0
    if data.target_name and heads:
        idx = next((i for i, cfg in heads.items() if cfg["name"] == data.target_name), -1)
    if idx < 0 or (heads and (idx not in heads or _classification_output(heads[idx]))):
        raise HTTPException(status_code=422, detail="扫描目标与当前模型的回归输出不一致")
    head = heads.get(idx, {})
    try:
        x_idx = param_map.index(data.scan_x)
        y_idx = param_map.index(data.scan_y)

        base_vector = [data.base_params[p] for p in param_map]

        x_linspace = np.linspace(data.x_min, data.x_max, data.grid_size)
        y_linspace = np.linspace(data.y_min, data.y_max, data.grid_size)
        X_grid, Y_grid = np.meshgrid(x_linspace, y_linspace)
        X_flat, Y_grid_flat = X_grid.ravel(), Y_grid.ravel()

        batch_input = np.tile(base_vector, (len(X_flat), 1))
        batch_input[:, x_idx] = X_flat
        batch_input[:, y_idx] = Y_grid_flat

        batch_scaled = NN_STATE["scaler_X"].transform(batch_input)
        with torch.no_grad():
            model_out = NN_STATE["model"](torch.FloatTensor(batch_scaled))

            if isinstance(model_out, tuple):
                if idx >= len(model_out):
                    raise HTTPException(status_code=422, detail="扫描通道超出了模型输出范围")
                val_scaled = model_out[idx].numpy()
                inverse = head.get("needs_inverse", False) if heads else data.needs_inverse
            else:
                if idx != 0:
                    raise HTTPException(status_code=422, detail="单头模型没有指定的输出通道")
                val_scaled = model_out.numpy()
                inverse = head.get("needs_inverse", NN_STATE["scaler_y"] is not None)
            if inverse:
                if NN_STATE["scaler_y"] is None:
                    raise HTTPException(status_code=422, detail="模型缺少所需的输出缩放器")
                val_scaled = NN_STATE["scaler_y"].inverse_transform(val_scaled)
            z_values = val_scaled.ravel()
            if z_values.size != len(X_flat) or not np.isfinite(z_values).all():
                raise HTTPException(status_code=422, detail="扫描输出维数或数值无效")
            # Legacy efficiency bundles declare percent in the display name.
            # Explicit display factors are applied once, by the client.
            if _legacy_efficiency(head):
                z_values = z_values * 100

        surface_data = [[float(X_flat[i]), float(Y_grid_flat[i]), float(z_values[i])] for i in range(len(X_flat))]
        return {"status": "success", "surface_data": surface_data}
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"矩阵计算失败: {str(e)}")

# ==========================================
# 新增：完全解耦的后台演化核心逻辑 (保留了全部原逻辑)
# ==========================================
def _check_nn_stop(task_id):
    if task_status_flags.get(task_id) in {"stopping", "stopped"}:
        raise InterruptedError("User stopped the neural-network task.")


async def run_nn_evolution_background(task_id: str, config: dict):
    """从 WebSocket 剥离出来的纯后台演化线程"""
    cst_env = project = None
    saved_model_id = None
    try:
        # 1. 提取基础遗传参数
        bounds = config.get("bounds", [])
        pop_size = config.get("pop_size", 100)
        n_gen = config.get("n_gen", 50)
        pc, pm = config.get("pc", 0.7), config.get("pm", 0.2)

        # 补上自适应变异的参数提取
        use_adaptive_mut = config.get("use_adaptive_mut", False)
        mut_phases = config.get("mut_phases", [0.3, 0.7])

        # 提取参数名映射，用于发给 CST
        param_names = config.get("param_names", [])

        # 2. 提取在线学习配置
        online_cfg = config.get("online", {})
        is_online = online_cfg.get("enable", False)
        k_samples = online_cfg.get("kSamples", 5)  # 默认 Top-5
        source_path = online_cfg.get("cstPath", "")

        # 注意：此处 task_id 由外部传入，故不再重新生成

        # 3. 如果开启了在线微调，提前拉起 CST 引擎并发送通知
        if is_online:
            if not os.path.isfile(source_path):
                raise ValueError("在线验证失败: CST 项目路径不存在")

            # 任务初始化入库
            db = SessionLocal()
            try:
                # 优先使用用户输入的名称，若为空则自动生成
                custom_name = config.get('online', {}).get('taskName', '').strip()
                display_name = custom_name if custom_name else f"在线微调_{datetime.now().strftime('%m%d_%H%M')}"

                new_task = Task(
                    id=task_id,
                    name=display_name,
                    cst_path=source_path,
                    status="running",
                    config_json=config
                )
                db.add(new_task)
                db.commit()
            except Exception as e:
                db.rollback()
                raise RuntimeError(f"在线学习任务入库失败: {e}") from e
            finally:
                db.close()

            await nn_ws_manager.send_json(task_id, {"type": "info", "message": "⚙️ 正在后台唤醒 CST 引擎，请稍候..."})
            import cst.interface
            loop = asyncio.get_running_loop()  # 获取当前事件循环

            ownership = {}
            cst_path = await loop.run_in_executor(
                CST_EXECUTOR, lambda: working_project(task_id, source_path, ownership=ownership))
            # 改用 loop.run_in_executor 强绑定到单线程池
            cst_env = await loop.run_in_executor(CST_EXECUTOR, cst.interface.DesignEnvironment)
            project = await loop.run_in_executor(CST_EXECUTOR, cst_env.open_project, cst_path)
            await nn_ws_manager.send_json(task_id,
                                          {"type": "info", "message": "✅ CST 引擎连接成功，准备开始在线联合演化！"})

        n_params = len(bounds)
        lows, highs = np.array([b[0] for b in bounds]), np.array([b[1] for b in bounds])
        FieldD = ea.crtfld('RI', np.zeros(n_params), np.vstack([lows, highs]), np.ones((2, n_params)))
        pop = ea.crtpc('RI', pop_size, FieldD)
        FitnV, best_global_eff = None, 0.0

        # 新增：用于严谨追踪全局最高综合得分个体的各项指标
        global_best_score = -np.inf
        normalization = {}  # 离线以首个有效种群固定每个目标的范围，跨代使用同一把尺。
        global_best_metrics = {"power": None, "eff": None, "freq": None, "params": None}

        optimizer = None
        criterion = None
        history_X = []
        history_Y = []

        model = NN_STATE["model"]
        if is_online and model is not None:
            # Keep the registered version intact if the update is stopped or saving fails.
            with torch.no_grad():
                model = deepcopy(model)

            # 1. 强制解锁 TorchScript 模型的梯度
            for param in model.parameters():
                param.requires_grad = True

            # 2. 定义微调优化器
            optimizer = optim.Adam(model.parameters(), lr=1e-3)
            criterion = nn.MSELoss()

            # 3. 读取历史训练集
            dataset_path = _active_models_dir() / "dataset.json"
            try:
                if dataset_path.is_file():
                    rejected = {}
                    history_X, history_Y = _history_samples(dataset_path, config, rejected)
                    if rejected:
                        summary = "、".join(f"{k} {v} 条" for k, v in rejected.items())
                        await nn_ws_manager.send_json(task_id, {"type": "info",
                            "message": f"历史集跳过 {sum(rejected.values())} 条缺峰或分类无效的样本（{summary}）"})

                    await nn_ws_manager.send_json(task_id, {
                        "type": "info",
                        "message": f"📦 成功读取 {len(history_X)} 条历史数据进入防遗忘记忆池"
                    })
                else:
                    await nn_ws_manager.send_json(task_id,
                                                  {"type": "info",
                                                   "message": "⚠️ 未找到历史数据集，本次微调将仅依赖新探索数据"})
            except Exception as e:
                await nn_ws_manager.send_json(task_id, {"type": "info", "message": f"⚠️ 已跳过历史训练集，仅使用新样本。{e}"})

        # 仅统计已完成微调且训练日志写入成功的样本。
        trained_samples = 0

        for gen in range(n_gen):
            if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                raise InterruptedError("User stopped the neural-network task.")

            # 核心引擎：自适应变异策略动态调度
            current_pm = pm
            mut_oper = 'mutuni'

            if use_adaptive_mut:
                progress = gen / n_gen
                if progress < mut_phases[0]:
                    mut_oper = 'mutuni'
                    current_pm = min(1.0, pm * 1.2)
                elif progress < mut_phases[1]:
                    mut_oper = 'mutbga'
                    current_pm = pm
                else:
                    mut_oper = 'mutbga'
                    current_pm = pm * 0.3

            if gen > 0 and FitnV is not None:
                SelCh = pop[ea.selecting('rws', FitnV, pop_size - 1), :]
                SelCh = ea.mutate(mut_oper, 'RI', ea.recombin('xovdp', SelCh, pc), FieldD, current_pm)
                BestInd = pop[np.argmax(FitnV), :]
                pop = np.vstack([BestInd, SelCh])
                for k in range(n_params): pop[:, k] = np.clip(pop[:, k], lows[k], highs[k])

            if len(pop.shape) == 1:
                pop = pop.reshape(1, -1)

            if pop.shape[1] != n_params:
                print(f"⚠️ 警告: Geatpy 维度异常 {pop.shape}，已强制修复")
                pop = np.tile(BestInd, (pop_size, 1))

            pop_scaled = NN_STATE["scaler_X"].transform(pop)
            with torch.no_grad():
                model_out = model(torch.FloatTensor(pop_scaled))

                # ========================================================
                #第一步：动态解析多头模型输出
                # ========================================================
                outputs_cfg = NN_STATE.get("outputs_config", [])
                head_cache = {}
                logit_val = np.ones(pop_size)

                targets_list = online_cfg.get("targetsList", [])

                if isinstance(model_out, tuple):
                    if outputs_cfg:
                        for c_idx, cfg in enumerate(outputs_cfg):
                            name = cfg.get('name', f'Out_{c_idx}')
                            val_batch = model_out[_head_index(cfg, c_idx)].numpy()

                            if cfg.get('needs_inverse', False) and NN_STATE["scaler_y"] is not None:
                                val_batch = NN_STATE["scaler_y"].inverse_transform(val_batch)

                            if _classification_output(cfg):
                                logit_val = val_batch[:, 0]
                            else:
                                t_cfg = next((t for t in targets_list if t.get('name') == name), {})
                                multiplier = float(t_cfg.get("multiplier", 1.0))
                                head_cache[name] = val_batch[:, 0] * multiplier
                    else:
                        logit_val = model_out[0].numpy()[:, 0]
                        pout_scaled = model_out[1].numpy()
                        if NN_STATE["scaler_y"] is not None:
                            head_cache["Power"] = NN_STATE["scaler_y"].inverse_transform(pout_scaled)[:, 0]
                        else:
                            head_cache["Power"] = pout_scaled[:, 0]

                        if len(model_out) > 2:
                            head_cache["Frequency"] = model_out[2].numpy()[:, 0]
                else:
                    cfg = outputs_cfg[0] if outputs_cfg else {"name": "Efficiency", "display": "%"}
                    name = cfg["name"]
                    raw_pred = model_out.numpy()
                    if cfg.get("needs_inverse", NN_STATE["scaler_y"] is not None):
                        raw_pred = NN_STATE["scaler_y"].inverse_transform(raw_pred)
                    t_cfg = next((t for t in targets_list if t.get("name") == name), {})
                    multiplier = float(t_cfg.get("multiplier", 1.0 if outputs_cfg else 100.0))
                    values = np.clip(raw_pred[:, 0], 0, 1) if _legacy_efficiency(cfg) else raw_pred[:, 0]
                    head_cache[name] = values * multiplier

                # ========================================================
                # 第二步：离线打分 (纯数值宽容引导)
                # ========================================================
                targets_list = online_cfg.get("targetsList", [])
                dead_mask = ~np.isfinite(logit_val) | (logit_val < 0)
                for values in head_cache.values():
                    dead_mask |= ~np.isfinite(values)
                fitness_score = np.zeros(pop_size)

                for t_cfg in targets_list:
                    t_name = t_cfg.get('name')
                    if t_name not in head_cache:
                        continue

                    pred_vals = head_cache[t_name]
                    mode = t_cfg.get('mode', 'maximize')
                    weight = float(t_cfg.get('weight', 1.0))
                    scale = float(t_cfg.get('reference_scale', 1.0))

                    if mode not in ("maximize", "minimize", "target"):
                        continue
                    values = np.abs(pred_vals - float(t_cfg["target_val"])) if mode == "target" else pred_vals
                    direction = {"maximize": 1.0, "minimize": -1.0, "target": -10.0}[mode]
                    if scale == 1.0:
                        current = values[~dead_mask]
                        if current.size:
                            lo, hi = float(current.min()), float(current.max())
                            width = hi - lo if hi - lo > 1e-5 else max(abs(lo), 1.0)
                            offset, scale = (lo, width) if is_online else normalization.setdefault(t_name, (lo, width))
                            values = values - offset
                    fitness_score += direction * values / scale * weight

                fitness_score *= 100.0

                dead_mask |= ~np.isfinite(fitness_score)
                fitness_score[dead_mask] = -np.inf

                for k in head_cache.keys():
                    head_cache[k][dead_mask] = 0.0

                # ========================================================
                # 第三步：在线物理验证与网络微调
                # ========================================================
                current_online_metrics = None

                if is_online:
                    sorted_indices = np.argsort(fitness_score)
                    exploit_k = k_samples if k_samples == pop_size else max(1, k_samples - 1)
                    explore_k = k_samples - exploit_k

                    exploit_indices = sorted_indices[-exploit_k:].tolist()
                    pool_for_explore = sorted_indices[:-exploit_k].tolist()

                    if pool_for_explore and explore_k > 0:
                        explore_indices = random.sample(pool_for_explore, explore_k)
                    else:
                        explore_indices = []

                    top_k_indices = np.array(exploit_indices + explore_indices)

                    original_topk_scores = fitness_score[top_k_indices].copy()
                    original_topk_preds = {}
                    for k, v_arr in head_cache.items():
                        original_topk_preds[k] = v_arr[top_k_indices].copy()

                    await nn_ws_manager.send_json(task_id, {
                        "type": "info",
                        "message": f"🔍 Gen {gen + 1}: 送入 CST 校验 {k_samples} 点，按预测排名选 {exploit_k} 点，随机探索 {explore_k} 点。"
                    })

                    from engine.cst_wrapper import run_single_simulation

                    targets_list = online_cfg.get("targetsList", [])

                    real_X = []
                    real_Y_all = []
                    valid_indices = []
                    waves_dict_for_ui = {}

                    stable_time = float(online_cfg.get("stableTime", 20.0)) if online_cfg.get("useStableTime", True) else 0.0

                    for idx in top_k_indices:
                        if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                            raise InterruptedError("User stopped the neural-network task.")

                        p_dict = {param_names[j]: float(pop[idx][j]) for j in range(len(param_names))}
                        env_cfg = {"useStableTime": online_cfg.get("useStableTime", True),
                                   "stableTime": stable_time, "task_id": task_id,
                                   "requireFreshResults": True, "cancelBeforeStart": True}

                        m = await loop.run_in_executor(
                            CST_EXECUTOR,
                            run_single_simulation, project, p_dict, targets_list, env_cfg, cst_path
                        )

                        _check_nn_stop(task_id)
                        if 'error' not in m:
                            real_score, usable = _verified_reading(m, targets_list, outputs_cfg)
                            is_dead_zone = not usable

                            fitness_score[idx] = -np.inf if is_dead_zone else real_score
                            dead_mask[idx] = is_dead_zone

                            # 真机数据持久化与波形挂载
                            current_metrics = {k: v for k, v in m.items() if not k.endswith('_curve') and k != 'error'}
                            current_waves = {k: v for k, v in m.items() if
                                             k.endswith('_curve') or k == 'main_mode_curve'}

                            current_metrics["_nn_selection"] = "random" if idx in explore_indices else "ranked"
                            waves_dict_for_ui[str(idx + 1)] = {**current_waves, "params": p_dict}

                            db_ind = SessionLocal()
                            try:
                                new_ind = Individual(
                                    task_id=task_id,
                                    gen_index=gen + 1,
                                    ind_index=int(idx) + 1,
                                    params_json=p_dict,
                                    score=float(real_score) if not is_dead_zone else -1e7,
                                    metrics_json=current_metrics,
                                    is_valid=not is_dead_zone
                                )
                                db_ind.add(new_ind)
                                db_ind.flush()

                                new_wave = Waveform(
                                    individual_id=new_ind.id,
                                    task_id=task_id,
                                    gen_index=gen + 1,
                                    ind_index=int(idx) + 1,
                                    waves_json=current_waves
                                )
                                db_ind.add(new_wave)
                                db_ind.commit()
                            except Exception as db_e:
                                db_ind.rollback()
                                raise RuntimeError(f"第 {gen + 1} 代样本或波形写入失败，已停止微调。") from db_e
                            finally:
                                db_ind.close()

                            if is_dead_zone:
                                for values in head_cache.values():
                                    values[idx] = 0.0
                                await nn_ws_manager.send_json(task_id, {
                                    "type": "info", "message": "测量值缺失、无效或波动超限，已跳过此样本的训练。"
                                })
                                continue

                            # 构建微调数据集
                            real_y_vec = []
                            for cfg in outputs_cfg:
                                name = cfg["name"]
                                if _classification_output(cfg):
                                    real_y_vec.append(1.0)
                                else:
                                    t_cfg = next(t for t in targets_list if t["name"] == name)
                                    # CST values have already been scaled at extraction time.
                                    real_y_vec.append(m[name] / float(t_cfg.get("multiplier", 1.0)))

                            valid_indices.append(idx)
                            real_X.append(pop[idx].tolist())
                            real_Y_all.append(real_y_vec)

                            for k, v in m.items():
                                if k in head_cache:
                                    head_cache[k][idx] = v

                            msg_str = f"   -> 校验完毕: 得分修正为 {fitness_score[idx]:.2f}"
                            await nn_ws_manager.send_json(task_id, {"type": "info", "message": msg_str})
                        else:
                            fitness_score[idx] = -np.inf
                            dead_mask[idx] = True
                            await nn_ws_manager.send_json(task_id, {"type": "info",
                                                                    "message": f"   -> 校验失败: CST 引擎计算异常"})

                    # 执行神经网络全头微调
                    if is_online and len(real_X) > 0:
                        _check_nn_stop(task_id)
                        batch_X = list(real_X)
                        batch_Y = list(real_Y_all)

                        sample_size = min(len(history_X), len(real_X) * 5)
                        if sample_size > 0:
                            indices = random.sample(range(len(history_X)), sample_size)
                            batch_X.extend(history_X[i] for i in indices)
                            batch_Y.extend(history_Y[i] for i in indices)

                        X_tensor = torch.FloatTensor(NN_STATE["scaler_X"].transform(batch_X))
                        Y_arr = np.array(batch_Y)

                        Y_scaled_list = []
                        for c_idx, cfg in enumerate(outputs_cfg):
                            col_data = Y_arr[:, c_idx].reshape(-1, 1)
                            if cfg.get("needs_inverse", not isinstance(model_out, tuple)) and NN_STATE["scaler_y"] is not None:
                                col_data = NN_STATE["scaler_y"].transform(col_data)
                            Y_scaled_list.append(col_data[:, 0])
                        Y_tensor = torch.FloatTensor(np.column_stack(Y_scaled_list))

                        model.train()
                        with torch.enable_grad():
                            for epoch in range(15):
                                await asyncio.sleep(0)
                                _check_nn_stop(task_id)
                                optimizer.zero_grad()
                                preds = model(X_tensor)

                                loss = 0
                                for c_idx, cfg in enumerate(outputs_cfg):
                                    name = cfg.get('name', '')

                                    if _classification_output(cfg):
                                        continue

                                    if isinstance(preds, tuple):
                                        pred_tensor = preds[_head_index(cfg, c_idx)].squeeze()
                                    else:
                                        pred_tensor = preds.squeeze()

                                    if pred_tensor.dim() == 0:
                                        pred_tensor = pred_tensor.unsqueeze(0)

                                    target_tensor = Y_tensor[:, c_idx]
                                    loss += criterion(pred_tensor, target_tensor)

                                if isinstance(loss, torch.Tensor):
                                    if not torch.isfinite(loss):
                                        raise ValueError("训练损失无效，已取消模型发布")
                                    loss.backward()
                                    optimizer.step()

                        model.eval()
                        loss_val = loss.item()

                        all_errors = []
                        absolute_errors = {}
                        for head_name, pred_vals in original_topk_preds.items():
                            real_vals = head_cache[head_name][top_k_indices]
                            valid_mask = np.isin(top_k_indices, valid_indices)
                            if np.any(valid_mask):
                                head_mae = np.mean(np.abs(pred_vals[valid_mask] - real_vals[valid_mask]))
                                absolute_errors[head_name] = float(head_mae)
                                if head_name.lower() in {"efficiency", "ratio", "效率"}:
                                    all_errors.append(head_mae)
                                else:
                                    mean_val = np.mean(np.abs(real_vals[valid_mask]))
                                    if mean_val:
                                        all_errors.append((head_mae / mean_val) * 100)

                        pred_error = float(np.mean(all_errors)) if all_errors else None
                        details = {"absolute_errors": absolute_errors, "error_heads": len(all_errors), "samples": len(real_X)}
                        current_online_metrics = {"loss": round(loss_val, 4), **details,
                                                  "error": None if pred_error is None else round(pred_error, 4)}
                        error_text = "分母为零，见分项绝对误差" if pred_error is None else f"{pred_error:.2f}"

                        db = SessionLocal()
                        try:
                            new_log = NnOnlineLog(
                                task_id=task_id,
                                gen_index=gen + 1,
                                loss=current_online_metrics['loss'],
                                error=current_online_metrics['error'], details_json=details
                            )
                            db.add(new_log)
                            db.commit()
                        except Exception as e:
                            db.rollback()
                            raise RuntimeError(f"第 {gen + 1} 代训练日志写入失败，未发布新模型。") from e
                        finally:
                            db.close()

                        trained_samples += len(real_X)
                        await nn_ws_manager.send_json(task_id, {
                            "type": "info",
                            "message": f"🧠 代理模型自适应微调完成 (Loss: {loss_val:.4f}, 预测误差: {error_text})"
                        })

            # ========================================================
            # 第四步：图表数据下发整理
            # ========================================================
            if is_online:
                if not valid_indices:
                    for i in range(pop_size):
                        if i not in top_k_indices:
                            fitness_score[i] = -np.inf
                            for k in head_cache.keys():
                                head_cache[k][i] = 0.0
                else:
                    max_real_score = max(fitness_score[i] for i in valid_indices)
                    max_pred_score = max(original_topk_scores[list(top_k_indices).index(i)] for i in valid_indices)

                    if max_pred_score > max_real_score:
                        hallucination_gap = max_pred_score - max_real_score
                        for i in range(pop_size):
                            if i not in top_k_indices:
                                fitness_score[i] -= hallucination_gap
                                if fitness_score[i] >= max_real_score:
                                    fitness_score[i] = max_real_score - abs(max_real_score * 0.01) - 1.0

            # 无效项永远排在有效项之后，即使有效得分为很大的负值。
            _, ranks = np.unique(fitness_score, return_inverse=True)
            FitnV = ea.ranking(-ranks.astype(float).reshape(-1, 1))
            if not np.isfinite(fitness_score).any():
                FitnV = None
                if gen + 1 < n_gen:
                    next_pop = ea.crtpc('RI', pop_size, FieldD)

            best_idx_gen = None
            if is_online:
                if valid_indices:
                    best_idx_gen = max(valid_indices, key=lambda i: fitness_score[i])
            elif np.isfinite(fitness_score).any():
                best_idx_gen = int(np.argmax(fitness_score))

            if best_idx_gen is not None and fitness_score[best_idx_gen] > global_best_score:
                global_best_score = float(fitness_score[best_idx_gen])
                global_best_metrics = {
                    "params": {param_names[j]: float(pop[best_idx_gen][j]) for j in range(len(param_names))}
                }

                for k, v_arr in head_cache.items():
                    key_lower = k.lower()
                    if 'eff' in key_lower or '效率' in key_lower:
                        global_best_metrics['eff'] = float(v_arr[best_idx_gen])
                    elif 'power' in key_lower or '功率' in key_lower:
                        global_best_metrics['power'] = float(v_arr[best_idx_gen])
                    elif 'freq' in key_lower or '频率' in key_lower:
                        global_best_metrics['freq'] = float(v_arr[best_idx_gen])
                    else:
                        global_best_metrics[k] = float(v_arr[best_idx_gen])

                best_global_eff = global_best_metrics.get('eff', global_best_metrics.get('power', 0.0))

            parallel_data, pareto_data = [], []
            opt_names_list = list(head_cache.keys())

            primary_name = opt_names_list[0] if len(opt_names_list) > 0 else None
            secondary_name = opt_names_list[1] if len(opt_names_list) > 1 else primary_name

            for i in range(pop_size):
                pareto_dict = {"Gen": gen + 1}
                for k, v_arr in head_cache.items():
                    pareto_dict[k] = float(v_arr[i])
                pareto_data.append(pareto_dict)

                display_params = [float(val) for val in pop[i]]
                if primary_name:
                    p1 = float(head_cache[primary_name][i])
                    p2 = float(head_cache[secondary_name][i])
                    display_params.extend([p2, p1])
                parallel_data.append(display_params)

            boxplot_dict = {}
            for k, v_arr in head_cache.items():
                sorted_arr = np.sort(v_arr)
                boxplot_dict[k] = [
                    float(sorted_arr[0]), float(np.percentile(sorted_arr, 25)),
                    float(np.median(sorted_arr)), float(np.percentile(sorted_arr, 75)), float(sorted_arr[-1])
                ]

            heatmap_data = []
            # 行和列的顺序：输入参数 + 模型的输出头。前端按它写坐标轴上的名字
            heatmap_cols = param_names + list(head_cache.keys())
            if pop.shape[0] > 1:
                all_cols = heatmap_cols
                all_vals = np.hstack([pop] + [head_cache[k].reshape(-1, 1) for k in head_cache.keys()])
                df_corr = pd.DataFrame(all_vals, columns=all_cols)
                corr_matrix = df_corr.corr().fillna(0).values.tolist()

                for r_idx in range(len(all_cols)):
                    for c_idx in range(len(all_cols)):
                        heatmap_data.append([r_idx, c_idx, round(float(corr_matrix[r_idx][c_idx]), 2)])

            ws_payload = {
                "gen": gen + 1,
                "best_global_eff": float(best_global_eff),
                "best_global_metrics": global_best_metrics,
                "parallel_data": parallel_data,
                "pareto_data": pareto_data,
                "boxplot_data": boxplot_dict,
                "heatmap_data": heatmap_data,
                "heatmap_cols": heatmap_cols,
                "waves_dict": waves_dict_for_ui if is_online else {}
            }
            if is_online and current_online_metrics:
                ws_payload["online_metrics"] = current_online_metrics

            if task_id in _nn_task_metadata:
                _nn_task_metadata[task_id]["currentGen"] = gen + 1
            _check_nn_stop(task_id)
            await nn_ws_manager.send_json(task_id, ws_payload)
            if FitnV is None and gen + 1 < n_gen:
                pop = next_pop
            await asyncio.sleep(0.15)

        _check_nn_stop(task_id)
        if not is_online and global_best_metrics["params"] is None:
            raise RuntimeError("各代均没有通过分类或数值检查的候选，无法推荐最优参数。")
        if is_online:
            if not trained_samples:
                raise RuntimeError("本次在线校验没有有效训练样本，未发布新模型。请核对测量路径和有效性条件。")

            def record_version(model_id):
                # 任务状态和新版本号一起落库。提交失败时由发布函数撤回刚创建的文件。
                with SessionLocal.begin() as db:
                    task = db.get(Task, task_id)
                    if task is None:
                        raise RuntimeError("无法关联在线微调任务")
                    task.status = "completed"
                    task.config_json = {**config, "saved_model_id": model_id}

            _check_nn_stop(task_id)
            task_status_flags[task_id] = "publishing"
            try:
                saved_config = _save_finetuned_model(model, NN_STATE["config"], NN_STATE["metadata"],
                                                     record_version=record_version)
                saved_model_id = saved_config["model_id"]
            except Exception as e:
                raise RuntimeError(f"新模型保存失败: {e}") from e

            NN_STATE.update(model=model, model_id=saved_model_id, config=saved_config)
            task_status_flags[task_id] = "completed"
            await nn_ws_manager.send_json(task_id, {
                "type": "info",
                "message": f"已用 {trained_samples} 个有效样本完成训练，新模型已保存为: {saved_model_id}"
            })

        task_status_flags[task_id] = "completed"
        completion = {"status": "complete"}
        if saved_model_id:
            completion["model_id"] = saved_model_id
        await nn_ws_manager.send_json(task_id, completion)

    except InterruptedError:
        if 'is_online' in locals() and is_online:
            finish_task(SessionLocal, task_id, "stopped", task_status_flags)
        task_status_flags[task_id] = "stopped"
        await nn_ws_manager.send_json(
            task_id,
            {"status": "stopped", "message": "神经网络演化任务已安全停止"},
        )
    except Exception as e:
        traceback.print_exc()
        task_status_flags[task_id] = "error"
        message = f"后台演化线程异常: {e}"
        if 'is_online' in locals() and is_online:
            try:
                with SessionLocal.begin() as db:
                    db.query(Task).filter(Task.id == task_id).update({"status": "error"})
            except Exception as update_error:
                message += f"。任务异常状态未能写入数据库：{update_error}"
        await nn_ws_manager.send_json(task_id, {"type": "error", "message": message})
    finally:
        _nn_task_metadata.pop(task_id, None)
        if project is not None:
            try:
                project.close()
            except:
                pass
        if cst_env is not None:
            try:
                cst_env.close()
            except:
                pass
        # 在线微调跑完不留工程副本（设置页选了“复制，成功后删除”时）；停下的留着
        if task_status_flags.get(task_id) == "completed" and locals().get("cst_path"):
            remove_working_project(task_id, locals()["source_path"], ownership=ownership)

@nn_router.get("/global_importance")
async def get_global_importance():
    """使用 PyTorch Autograd 计算全局参数敏感度 (Global Sensitivity)"""
    _require_torch()
    if NN_STATE["model"] is None:
        raise HTTPException(status_code=400, detail="请先加载模型")

    try:
        model = NN_STATE["model"]
        dim = NN_STATE["input_dim"]

        # 1. 模拟一个覆盖全空间的大 Batch (如 500 个样本)
        # 假设输入已经被 MinMaxScaler 缩放到 [0, 1] 附近
        bg_tensor = torch.rand(500, dim, requires_grad=True)

        # 2. 前向传播
        model_out = model(bg_tensor)

        # 3. 聚合所有目标头的输出以计算总梯度
        heads = model_out if isinstance(model_out, tuple) else (model_out,)
        configs = _output_map(NN_STATE.get("outputs_config") or [])
        per_head, informative = {}, []
        for index, output in enumerate(heads):
            grad = (torch.autograd.grad(output.sum(), bg_tensor, retain_graph=True, allow_unused=True)[0]
                    if output.requires_grad else None)
            strength = grad.abs().mean(dim=0).numpy() if grad is not None else np.zeros(dim)
            total = float(strength.sum())
            if not np.isfinite(total):
                raise ValueError("梯度出现非有限值")
            shares = 100.0 * strength / total if total else np.zeros(dim)
            if total:
                informative.append(shares)
            per_head[configs.get(index, {}).get("name", f"输出 {index + 1}")] = shares.tolist()
        importance = np.mean(informative, axis=0) if informative else np.zeros(dim)
        return {"status": "success", "importance": importance.tolist(), "heads": per_head,
                "informative_heads": len(informative), "model_id": NN_STATE.get("model_id")}
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"敏感度矩阵计算失败: {str(e)}")
