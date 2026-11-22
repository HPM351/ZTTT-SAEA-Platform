import os
import io
import asyncio
import hashlib
import json
import sys
import re
import uuid
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import psutil
from sqlalchemy import desc, func
from database import init_db
import platform # 引入系统判断库
from PIL import Image
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, JSONResponse
from pydantic import BaseModel
from engine.nn_service import nn_router
from engine.api_data_center import router as data_center_router
import tkinter as tk
from tkinter import filedialog
from database import SessionLocal, Task, Generation, Individual, Waveform
from schemas import OptimizationConfig
from engine.task_saea import run_optimization_task
from engine.bo_cold import COLD_BO_TYPES, ColdBO
from engine.task_bo import run_cold_bo_task
from engine.checkpoint_manager import load_checkpoint, delete_checkpoint
from typing import Dict, Any, Optional
from engine.task_sweep import run_sweep_task
from engine.task_runtime import get_running_task_id, task_status_flags
from fastapi import Query
app = FastAPI(title="ZTTT SAEA Backend Engine")
CONFIG_DIR = os.path.join(os.path.dirname(__file__), "configs")
# ==========================================
# 🌐 环境切换开关
# ==========================================
# 开发时设为 False (配合 npm run dev)
# 映射公网/打包部署时设为 True (先运行 npm run build)
IS_PRODUCTION_MODE = False

# ==========================================
# 1. 核心基建与中间件
# ==========================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册业务模块
app.include_router(nn_router)
app.include_router(data_center_router)
@app.on_event("startup")
def on_startup():
    init_db()
    task_status_flags.clear()
    db = SessionLocal()
    try:
        # 进程重启后旧后台线程不可能仍存活，避免数据库遗留永久 running 状态。
        db.query(Task).filter(Task.status == "running").update(
            {"status": "stopped"},
            synchronize_session=False,
        )
        db.commit()
    finally:
        db.close()
    print("📦 数据库与 SAEA 引擎初始化完成")


@app.get("/api/env_info")  # 如果你用的是 router，这里就是 @router.get
async def get_system_env_info():
    try:
        # 1. 侦测 Python 环境
        py_version = sys.version.split(' ')[0]
        is_conda = os.path.exists(os.path.join(sys.prefix, 'conda-meta')) or "conda" in sys.version.lower()
        env_type = "Conda" if is_conda else "Native"

        # 2. 侦测 PyTorch 版本 (修复 CUDA CPU 错误)
        try:
            import torch
            # 严格判断是否真实拥有 CUDA
            if torch.cuda.is_available() and torch.version.cuda:
                torch_info = f"{torch.__version__} (CUDA {torch.version.cuda})"
            else:
                clean_version = torch.__version__.split('+')[0]
                torch_info = f"{clean_version}+cpu (CPU Only)"
        except ImportError:
            torch_info = "Not Installed"

        # 3. 侦测 CST 版本 (改良版：全盘扫描环境变量的 Value 路径)
        cst_info = "CST Studio Suite (Unknown)"
        for key, value in os.environ.items():
            # 只要环境变量的 Key 或 Value 里面包含 CST
            if "CST" in key.upper() or "CST" in value.upper():
                # 用正则去抓取紧跟在后面的 4 位年份数字 (例如 C:\Program Files\CST Studio Suite 2024)
                match = re.search(r'(?:CST Studio Suite|CST).*?(\d{4})', value, re.IGNORECASE)
                if not match:
                    # 如果 Value 里没有，再去 Key 里找找看
                    match = re.search(r'(?:CST Studio Suite|CST).*?(\d{4})', key, re.IGNORECASE)

                if match:
                    cst_info = f"CST Studio Suite {match.group(1)} (AMD64)"
                    break

        return {
            "status": "success",
            "data": {
                "python": f"{py_version} ({env_type})",
                "pytorch": torch_info,
                "cst": cst_info
            }
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
def get_config_filename(cst_path: str, config_type: Optional[str] = None):
    """根据路径生成唯一且固定的配置文件名，并存入专属文件夹"""
    # 如果 configs 文件夹不存在，系统自动帮你建一个
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR)

    if not cst_path:
        return os.path.join(CONFIG_DIR, "conf_unknown.json")

    norm_path = os.path.normpath(cst_path.strip()).lower()
    normalized_type = (config_type or "").strip().lower()
    hash_source = f"{norm_path}|{normalized_type}" if normalized_type else norm_path
    path_hash = hashlib.md5(hash_source.encode('utf-8')).hexdigest()
    pure_name = os.path.splitext(os.path.basename(cst_path))[0]

    # 拼装文件名
    filename = f"conf_{pure_name}_{path_hash[:8]}.json"

    # 返回带 configs 文件夹前缀的绝对路径
    return os.path.join(CONFIG_DIR, filename)

@app.post("/api/save_config")
async def api_save_config(config: Dict[str, Any]):
    """保存优化或扫参页面的动态配置，不丢弃业务专属字段。"""
    try:
        cst_path = str(config.get("cstPath", "")).strip()
        if not cst_path:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "cstPath 不能为空"},
            )

        config_dict = dict(config)
        filename = get_config_filename(cst_path, config_dict.get("configType"))
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(config_dict, f, indent=4, ensure_ascii=False)
        return {"status": "success", "message": f"配置已保存至 {filename}"}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

class LoadConfigRequest(BaseModel):
    cstPath: str
    configType: Optional[str] = None


@app.get("/api/get_task_data/{task_id}")
async def get_task_data(task_id: str, include_waveforms: bool = True):
    """供前端刷新页面时，一键恢复所有历史数据（动态 JSON 版）"""
    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            return {"status": "error", "message": "任务不存在"}

        # 1. 提取所有个体的散点数据 (修复核心：填补缺失的 scatter_data)
        inds = db.query(Individual).filter(Individual.task_id == task_id).all()
        # 历史任务首屏只需要知道哪些个体有波形，不需要读取数百 MB 的波形 JSON。
        if include_waveforms:
            waves = db.query(Waveform).filter(Waveform.task_id == task_id).all()
            wave_individual_ids = {w.individual_id for w in waves if w.individual_id is not None}
            wave_positions = {(w.gen_index, w.ind_index) for w in waves}
        else:
            waves = []
            wave_refs = db.query(
                Waveform.individual_id,
                Waveform.gen_index,
                Waveform.ind_index,
            ).filter(Waveform.task_id == task_id).all()
            wave_individual_ids = {w.individual_id for w in wave_refs if w.individual_id is not None}
            wave_positions = {(w.gen_index, w.ind_index) for w in wave_refs}

        scatter_data = [{
            "id": ind.id,
            "gen": ind.gen_index,
            "ind": ind.ind_index,
            "score": ind.score,
            "metrics": ind.metrics_json or {},
            "params": ind.params_json or {},
            "has_waveform": ind.id in wave_individual_ids
            or (ind.gen_index, ind.ind_index) in wave_positions,
        } for ind in inds]

        #  2. 按需提取波形池数据；轻量历史恢复时保持为空。
        all_data_pool = {}
        params_by_id = {ind.id: ind.params_json or {} for ind in inds}
        params_by_position = {
            (ind.gen_index, ind.ind_index): ind.params_json or {} for ind in inds
        }
        for w in waves:
            g, i = w.gen_index, w.ind_index
            if str(g) not in all_data_pool:
                all_data_pool[str(g)] = {}

            wave_dict = w.waves_json or {}
            # 将参数挂载到波形字典上，供旧版全量恢复接口继续使用。
            wave_dict["params"] = params_by_id.get(
                w.individual_id,
                params_by_position.get((g, i), {}),
            )

            all_data_pool[str(g)][str(i)] = wave_dict

        algo = (task.config_json or {}).get("algo", {})
        cold_bo = algo.get("type") in COLD_BO_TYPES

        # 3. 提取收敛趋势数据 (动态多目标自适应)
        gens = db.query(Generation).filter(Generation.task_id == task_id).order_by(Generation.gen_index).all()
        trend_data = {"axis": [g.gen_index for g in gens]}

        # 根据配置 JSON 动态初始化目标的空列表 (如 "效率": [], "频率": [])
        targets = []
        if task.config_json and "targetsList" in task.config_json:
            targets = [t["name"] for t in task.config_json["targetsList"]]

        for t_name in targets:
            trend_data[t_name] = []

        # 遍历代数，将对应的指标填入
        for g in gens:
            metrics = g.best_metrics_json or {}
            for t_name in targets:
                # 容错处理：如果旧数据没这个指标，就给 0
                trend_data[t_name].append(metrics.get(t_name, None if cold_bo else 0.0))

        # 提取总代数兜底
        total_gen = 50
        if algo:
            total_gen = algo.get("nGen", 50)
        if cold_bo:
            total_gen = len(gens) if task.status == "completed" else task.config_json.get("bo_total_calls", total_gen)

        return {
            "status": "success",
            "config_json": task.config_json,
            "total_gen": getattr(task, "total_gen", total_gen),
            "scatter_data": scatter_data,
            "trend_data": trend_data,
            "all_data_pool": all_data_pool
        }
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"status": "error", "message": f"后端解析数据异常: {str(e)}"}
    finally:
        db.close()

@app.post("/api/load_config")
async def api_load_config(req: LoadConfigRequest):
    """优先加载业务类型专属配置，并兼容旧版仅按路径保存的文件。"""
    filenames = [get_config_filename(req.cstPath, req.configType)]
    if req.configType:
        filenames.append(get_config_filename(req.cstPath))

    for filename in filenames:
        if not os.path.exists(filename):
            continue
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                saved_config = json.load(f)
            return {"status": "success", "config": saved_config}
        except Exception as e:
            return {"status": "error", "message": f"读取损坏: {str(e)}"}
    return {"status": "not_found", "message": "未找到历史配置"}
# ==========================================
# 2. WebSocket 连接管理器 (实时通信枢纽)
# ==========================================
class ConnectionManager:
    def __init__(self):
        # 字典结构: {"sim_12345": [ws1, ws2], "sim_67890": [ws3]}
        self.active_connections: dict[str, list[WebSocket]] = {}
        self.pending_terminal_messages: dict[str, str] = {}

    async def connect(self, websocket: WebSocket, task_id: str):
        await websocket.accept()
        if task_id not in self.active_connections:
            self.active_connections[task_id] = []
        self.active_connections[task_id].append(websocket)
        pending_message = self.pending_terminal_messages.pop(task_id, None)
        if pending_message:
            await websocket.send_text(pending_message)

    def disconnect(self, websocket: WebSocket, task_id: str):
        if task_id in self.active_connections:
            if websocket in self.active_connections[task_id]:
                self.active_connections[task_id].remove(websocket)
            # 如果房间里没前端了，就把房间销毁防内存泄漏
            if not self.active_connections[task_id]:
                del self.active_connections[task_id]

    async def send_to_task(self, message: str, task_id: str):
        """精准推送：只发给订阅了当前 task_id 的浏览器网页"""
        delivered = False
        if task_id in self.active_connections:
            disconnected = []
            for connection in list(self.active_connections[task_id]):
                try:
                    await connection.send_text(message)
                    delivered = True
                except Exception as e:
                    disconnected.append(connection)
                    print(f"WS 发送异常 [任务 {task_id}]: {e}")
            for connection in disconnected:
                self.disconnect(connection, task_id)

        if not delivered:
            try:
                message_type = json.loads(message).get("type")
            except (TypeError, ValueError, AttributeError):
                message_type = None
            if message_type in {"error", "finish", "stopped"}:
                self.pending_terminal_messages[task_id] = message


# 实例化全局管理器
manager = ConnectionManager()

class CstPathRequest(BaseModel):
    cstPath: str

@app.get("/api/get_running_task")
def get_running_task():
    """新增：供前端刷新重连使用，检查是否有正在运行的后台任务"""
    task_id = get_running_task_id()
    if task_id:
        return {
            "status": "success",
            "task_id": task_id,
            "task_status": task_status_flags.get(task_id),
        }
    return {"status": "none"}


@app.post("/api/stop_optimization/{task_id}")
async def stop_optimization(task_id: str):
    """前端调用此接口强制停止指定任务"""
    if task_status_flags.get(task_id) == "running":
        # stopping 仍属于占用态，直到后台线程完成当前 CST 点并确认退出。
        task_status_flags[task_id] = "stopping"
        return {"status": "success", "message": "已发送终止指令，引擎将在当前个体算完后安全退出"}
    if task_status_flags.get(task_id) == "stopping":
        return {"status": "success", "message": "终止指令已发送，正在等待底层安全退出"}
    # 任务不在运行队列（可能已完成/已停止/后端重启清理）：不返回 404，
    # 与旧版行为对齐，避免前端把"任务已结束"误报成"后端连接异常"
    return {"status": "success", "message": "任务不在运行队列，可能已结束或已被清理"}


# ==========================================
# 软暂停（点间隙等待，CST 保持打开，Agent 可实时调参）
# ==========================================
from pathlib import Path as _Path

@app.post("/api/pause_optimization/{task_id}")
async def pause_optimization(task_id: str):
    """请求软暂停：当前 CST 点算完后暂停，等待用户/Agent 指令后恢复。
    暂停期间可通过 /api/llm/discuss 让 Agent 调整信赖域等参数。"""
    if task_status_flags.get(task_id) not in ("running", "stopping"):
        return {"status": "error", "message": "任务不在运行中"}
    pause_file = _Path(f"backups/bo_runs/{task_id}/pause_requested")
    pause_file.parent.mkdir(parents=True, exist_ok=True)
    pause_file.write_text("paused", encoding="utf-8")
    return {"status": "success", "message": "暂停指令已发送，当前点算完后进入等待状态"}


@app.post("/api/resume_pause/{task_id}")
async def resume_pause(task_id: str):
    """解除软暂停，优化继续。"""
    pause_file = _Path(f"backups/bo_runs/{task_id}/pause_requested")
    if pause_file.exists():
        pause_file.unlink()
        return {"status": "success", "message": "已恢复优化"}
    return {"status": "success", "message": "当前没有暂停请求"}

@app.post("/api/parse_cst_params")
async def api_parse_cst_params(req: CstPathRequest):
    """供前端调用的提取变量接口"""
    from engine.cst_wrapper import parse_cst_parameters
    params = parse_cst_parameters(req.cstPath)
    if params:
        return {"status": "success", "params": params}
    else:
        return {"status": "error", "message": "未找到有效变量或目录不存在"}


@app.get("/api/browse_cst")
def browse_cst_file():
    """
    唤起 Windows 原生资源管理器，获取绝对路径
    """
    try:
        # === 核心修复：强制开启 Windows 高 DPI 适配 ===
        if platform.system() == 'Windows':
            import ctypes
            try:
                # 针对 Windows 8.1 及以上版本
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                try:
                    # 针对旧版 Windows
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass
        # =================================================

        # 初始化隐藏窗口
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)

        file_path = filedialog.askopenfilename(
            title="请选择 CST 项目文件",
            filetypes=[("CST Studio Files", "*.cst"), ("All Files", "*.*")]
        )

        root.destroy()

        if file_path:
            norm_path = os.path.normpath(file_path)
            return {"status": "success", "path": norm_path}
        else:
            return {"status": "cancelled", "message": "用户取消了选择"}

    except Exception as e:
        return {"status": "error", "message": f"弹窗失败: {str(e)}"}
# ==========================================
# 3. HTTP 路由: 任务控制与状态
# ==========================================
@app.get("/api/health")
async def health_check():
    """健康检查：检测 FastAPI 可用性与 CST 环境。"""

    # 1. CST 探针：检测环境变量或默认路径
    cst_alive = False
    try:
        for key, value in os.environ.items():
            if "CST" in key.upper() or "CST" in value.upper():
                cst_alive = True
                break

        if not cst_alive:
            env_cst_path = os.getenv("CST_PYTHON_PATH", "")
            common_paths = [
                env_cst_path,  # 优先探测配置文件或终端引导填写的路径
                r"C:\Program Files (x86)\CST Studio Suite 2024",
                r"C:\Program Files (x86)\CST Studio Suite 2023",
                r"C:\Program Files\CST Studio Suite 2024"
            ]
            for p in common_paths:
                if p and os.path.exists(p):
                    cst_alive = True
                    break
    except Exception:
        cst_alive = False

    return {
        "status": "ok",
        "cst_alive": cst_alive
    }


@app.get("/api/system_status")
def get_system_status():
    """实时读取当前服务器硬件占用 (真实探针)"""
    try:
        # interval=0.1 防止第一次获取为0，用极短的阻塞换取真实的瞬时 CPU 负载
        return {
            "status": "success",
            "cpu": psutil.cpu_percent(interval=0.1),
            "ram": psutil.virtual_memory().percent
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/api/recent_tasks")
def get_recent_tasks(task_type: str = Query("all", description="任务类型: all, opt, sweep 或 nn")):
    """从数据库读取最近的 5 次历史任务及其真实进度 (智能兼容全类型)"""
    db = SessionLocal()
    try:
        query = db.query(Task)
        # 根据请求隔离类型，如果是 all 则全盘扫描
        if task_type == "sweep":
            query = query.filter(Task.id.like("sweep_%"))
        elif task_type == "opt":
            query = query.filter(Task.id.like("sim_%"))
        elif task_type == "nn":
            query = query.filter(Task.id.like("nn_%"))

        tasks = query.order_by(desc(Task.created_at)).limit(5).all()

        result = []
        for t in tasks:
            is_sweep = t.id.startswith("sweep_")
            is_nn = t.id.startswith("nn_")

            # 1. 动态界定当前任务属于哪条业务线
            task_category = "sweep" if is_sweep else ("nn" if is_nn else "opt")

            # 2. 智能提取当前进度 (Current Progress)
            if is_sweep:
                # 扫参任务没有 Generation，进度等于跑完的个体数 (ind_index)
                current_progress = db.query(func.max(Individual.ind_index)).filter(
                    Individual.task_id == t.id).scalar() or 0
                max_score = None  # 扫参无冠军分数
            else:
                # 优化与在线学习，进度看已完成的代数 (gen_index)
                current_progress = db.query(func.max(Generation.gen_index)).filter(
                    Generation.task_id == t.id).scalar() or 0
                max_score = db.query(func.max(Generation.best_score)).filter(Generation.task_id == t.id).scalar()

            # 3. 智能计算总任务量 (Total Progress)
            total_progress = 50
            if t.config_json:
                if is_sweep:
                    sweep_vars = [v for v in t.config_json.get('paramsList', []) if v.get('isSweep')]
                    total_progress = 1
                    for v in sweep_vars:
                        total_progress *= int(v.get('points', 1))
                elif 'algo' in t.config_json:
                    total_progress = t.config_json['algo'].get('nGen', 50)
                    if t.config_json['algo'].get('type') in COLD_BO_TYPES:
                        total_progress = current_progress if t.status == "completed" else t.config_json.get("bo_total_calls", total_progress)

            result.append({
                "id": t.id,
                "name": t.name,
                "status": t.status,
                "type": task_category,  # 告诉前端这是什么任务
                "currentGen": current_progress,
                "totalGen": total_progress,
                "bestEff": f"Score: {max_score:.2e}" if max_score is not None else "--"
            })
        return {"status": "success", "tasks": result}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.post("/api/start_sweep")
async def start_sweep(config: Dict[str, Any], background_tasks: BackgroundTasks):
    """
    接收前端发来的配置，准备启动网格化扫参引擎
    """
    try:
        if not str(config.get("cstPath", "")).strip():
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "CST 项目路径不能为空"},
            )
        params_list = config.get("paramsList") or []
        if not any(param.get("isSweep") for param in params_list):
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "请至少选择一个扫描变量"},
            )
        if not config.get("targetsList"):
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "请至少配置一个结果指标"},
            )

        running_task_id = get_running_task_id()
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        # 获取当前事件循环
        loop = asyncio.get_running_loop()

        # 生成唯一的扫参任务 ID
        task_id = f"sweep_{uuid.uuid4().hex[:12]}"

        # 提前在数据库中建立 Task 档案
        db = SessionLocal()
        try:
            new_task = Task(
                id=task_id,
                name=config.get('taskName', 'Unnamed_Sweep'),
                cst_path=config.get('cstPath', ''),
                config_json={**config, "task_type": "sweep"},  # 打上 sweep 烙印
                status="running"
            )
            db.add(new_task)
            db.commit()
        except Exception as db_e:
            db.rollback()
            print(f"创建扫参任务记录失败: {db_e}")
            return Response(status_code=500, content=f"Database error: {str(db_e)}")
        finally:
            db.close()

        # 更新全局状态字典
        task_status_flags[task_id] = "running"
        print(f"收到扫参任务: {config.get('taskName')} | 分配 ID: {task_id}")

        # 投递到后台异步执行，绝不阻塞当前 HTTP 响应
        background_tasks.add_task(run_sweep_task, task_id, config, manager, loop, task_status_flags)

        return {"status": "success", "task_id": task_id, "message": "网格扫参引擎已成功启动..."}
    except Exception as e:
        return Response(status_code=500, content=f"Failed to start sweep task: {str(e)}")


@app.post("/api/start_optimization")
async def start_optimization(config: OptimizationConfig, background_tasks: BackgroundTasks):
    """
    接收前端发来的配置，准备启动 SAEA 算法引擎
    """
    try:
        if not config.cstPath.strip():
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "CST 项目路径不能为空"},
            )
        if not any(param.opt for param in config.paramsList):
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "请至少选择一个优化变量"},
            )
        if not config.targetsList:
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "请至少配置一个优化目标"},
            )
        if config.algo.nPop < 1 or config.algo.nGen < 1:
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "种群数量和迭代代数必须大于 0"},
            )

        running_task_id = get_running_task_id()
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        # 获取当前事件循环
        loop = asyncio.get_running_loop()

        # 将 Pydantic 对象转换为字典
        config_dict = config.model_dump()
        cold_bo = config.algo.type in COLD_BO_TYPES
        if cold_bo:
            try:
                if not os.path.isfile(config.cstPath) or not config.cstPath.lower().endswith(".cst"):
                    raise ValueError("请选择存在的 .cst 项目文件")
                config_dict["bo_total_calls"] = ColdBO(config_dict).max_calls
            except (TypeError, ValueError) as exc:
                return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})
        runner = run_cold_bo_task if cold_bo else run_optimization_task

        # 生成唯一任务 ID
        task_id = f"sim_{uuid.uuid4().hex[:12]}"

        # 核心修复：必须在此处提前建立 Task 档案！
        db = SessionLocal()
        try:
            new_task = Task(
                id=task_id,
                name=config.taskName,
                cst_path=config.cstPath,
                config_json=config_dict,
                status="running"
            )
            db.add(new_task)
            db.commit()
        except Exception as db_e:
            db.rollback()
            print(f"创建任务记录失败: {db_e}")
            return Response(status_code=500, content=f"Database error: {str(db_e)}")
        finally:
            db.close()

        task_status_flags[task_id] = "running"
        print(f"收到优化任务: {config.taskName} | 分配 ID: {task_id}")

        # 将核心计算任务扔给后台执行
        background_tasks.add_task(runner, task_id, config_dict, manager, loop, task_status_flags)

        return {"status": "success", "task_id": task_id, "message": "引擎指令已下发...",
                "total_gen": config_dict.get("bo_total_calls", config.algo.nGen)}
    except Exception as e:
        return Response(status_code=500, content=f"Failed to start task: {str(e)}")


@app.post("/api/resume_optimization/{task_id}")
async def resume_optimization(task_id: str, background_tasks: BackgroundTasks):
    """
    断点续跑入口：用原始 task_id 重新拉起优化，自动从 checkpoint 恢复
    """
    try:
        running_task_id = get_running_task_id(exclude_task_id=task_id)
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        loop = asyncio.get_running_loop()

        # 1. 校验 checkpoint 是否存在
        ckpt = load_checkpoint(task_id)
        if not ckpt:
            return Response(status_code=404, content="无可恢复的断点")

        # 2. 从 DB 读回原始任务
        db = SessionLocal()
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            db.close()
            return Response(status_code=404, content="任务不存在")

        # 3. 重置状态
        if task.status == "running":
            db.close()
            return Response(status_code=409, content="该任务正在运行中，无需恢复")

        config_dict = task.config_json
        task_name = task.name
        db.query(Task).filter(Task.id == task_id).update({"status": "running"})
        db.commit()
        db.close()

        # 4. 用同一个 task_id 重新拉起（load_checkpoint 会匹配）
        task_status_flags[task_id] = "running"
        print(f"恢复优化任务: {task_name} | ID: {task_id} | 从 gen={ckpt['gen']+1} 继续")

        runner = run_cold_bo_task if ckpt["algo_type"] in COLD_BO_TYPES else run_optimization_task
        background_tasks.add_task(runner, task_id, config_dict, manager, loop, task_status_flags)

        return {
            "status": "success",
            "task_id": task_id,
            "task_name": task_name,
            "resume_gen": ckpt["gen"] + 1,
            "message": f"任务 [{task_name}] 已从第 {ckpt['gen']+1} 代恢复运行"
        }
    except Exception as e:
        return Response(status_code=500, content=f"恢复失败: {str(e)}")


# ==========================================
# AI Agent 对话接口（侧栏/命令面板共用）
# ==========================================
from pydantic import BaseModel as PydanticBaseModel
from typing import List as TypingList, Optional as TypingOptional

class LlmDiscussRequest(PydanticBaseModel):
    task_id: str
    message: str
    permission: str = "report_only"  # report_only / confirm_each / auto_adjust

class LlmDiscussResponse(PydanticBaseModel):
    reply: str
    actions: TypingList[dict] = []
    history_count: int = 0
    error: bool = False

@app.post("/api/llm/discuss", response_model=LlmDiscussResponse)
async def llm_discuss(req: LlmDiscussRequest):
    """AI 优化助手的对话入口。同一 task_id 共享对话上下文（LangGraph 记忆）。"""
    try:
        from engine.optimization_agent import run_agent, get_conversation_history, get_agent
        if get_agent()[0] is None:
            return LlmDiscussResponse(reply="AI 助手不可用（LangChain 未初始化或配置缺失）", error=True)

        # 查找活跃任务的 policy/state（如果任务在跑就注入实时状态，否则只有对话历史）
        policy = state = None
        from engine.task_bo import _load_state
        from engine.bo_cold import ColdBO
        import sqlite3 as _sq
        db = SessionLocal()
        try:
            task = db.query(Task).filter(Task.id == req.task_id).first()
            if task and task.config_json:
                cfg = task.config_json
                if cfg.get("algo", {}).get("type") in ("BO-COLD", "BO-ONLINE"):
                    policy = ColdBO(cfg)
                    state = _load_state(req.task_id, policy)
        except Exception:
            pass  # 任务不在跑或不是 BO 任务，只用对话历史
        finally:
            db.close()

        result = run_agent(req.task_id, policy, state, req.message, req.permission)
        if result is None:
            return LlmDiscussResponse(reply="Agent 调用失败", error=True)

        history = get_conversation_history(req.task_id)
        return LlmDiscussResponse(
            reply=result["reply"],
            actions=result.get("actions", []),
            history_count=len(history),
            error=result.get("error", False))
    except Exception as e:
        return LlmDiscussResponse(reply=f"内部错误: {str(e)}", error=True)


@app.get("/api/llm/history/{task_id}")
async def llm_history(task_id: str):
    """获取某个任务的 AI 对话历史（供前端侧栏恢复）。"""
    try:
        from engine.optimization_agent import get_conversation_history
        messages = get_conversation_history(task_id)
        return {"status": "success", "messages": messages, "count": len(messages)}
    except Exception as e:
        return {"status": "error", "message": str(e), "messages": []}


@app.get("/api/get_model_image")
async def get_model_image(cst_path: str):
    """
    提取 CST 结构预览图
    """
    try:
        cst_dir = os.path.dirname(cst_path)
        pure_name = os.path.splitext(os.path.basename(cst_path))[0]
        dib_path = os.path.join(cst_dir, pure_name, "Model", "3D", "Model.dib")

        if os.path.exists(dib_path):
            img = Image.open(dib_path)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            return StreamingResponse(buf, media_type="image/png")
        else:
            return Response(status_code=404, content="Model.dib not found")
    except Exception as e:
        return Response(status_code=500, content=f"Image parse error: {str(e)}")


# ==========================================
# 4. WebSocket 路由: 实时日志与图表数据流
# ==========================================
@app.websocket("/ws/progress/{task_id}")
async def websocket_endpoint(websocket: WebSocket, task_id: str):
    """前端通过传入专属的 task_id 建立连接"""
    await manager.connect(websocket, task_id)
    print(f"🟢 前端已连入专属频道: {task_id}")
    try:
        while True:
            # 保持连接不断开，等待前端可能发来的指令（例如中断任务）
            data = await websocket.receive_text()
            print(f"📩 收到频道 {task_id} 消息: {data}")
    except WebSocketDisconnect:
        manager.disconnect(websocket, task_id)
        print(f"🔴 前端断开频道连接: {task_id}")


# ==========================================
# 5. 生产环境静态文件托管
# 必须最后注册，避免 SPA fallback 抢先匹配 /api 的 GET 路由。
# ==========================================
if IS_PRODUCTION_MODE:
    dist_path = os.path.join(os.path.dirname(__file__), "dist")

    if os.path.exists(dist_path):
        app.mount(
            "/assets",
            StaticFiles(directory=os.path.join(dist_path, "assets")),
            name="assets",
        )

        @app.get("/{catchall:path}", include_in_schema=False)
        async def serve_vue_app(catchall: str):
            dist_real_path = os.path.realpath(dist_path)
            full_path = os.path.realpath(os.path.join(dist_real_path, catchall))
            try:
                is_inside_dist = os.path.commonpath(
                    [dist_real_path, full_path]
                ) == dist_real_path
            except ValueError:
                is_inside_dist = False
            if not is_inside_dist:
                return FileResponse(os.path.join(dist_path, "index.html"))
            if os.path.exists(full_path) and os.path.isfile(full_path):
                return FileResponse(full_path)
            return FileResponse(os.path.join(dist_path, "index.html"))
    else:
        print("⚠️ 警告: 未找到 dist 文件夹，请先执行 npm run build")



if __name__ == "__main__":
    import uvicorn
    # 生产模式下关闭 reload 以提高性能并防止 CST 频繁写文件导致进程重启
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=not IS_PRODUCTION_MODE
    )
