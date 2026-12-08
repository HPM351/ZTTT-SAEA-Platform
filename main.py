import os
import io
import asyncio
import hashlib
import json
import logging
import sys
import re
import time
import uuid
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import psutil
from database import init_db
import platform # 引入系统判断库
from PIL import Image
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, JSONResponse
from pydantic import BaseModel
from engine.nn_service import get_nn_task_metadata, nn_router
from engine.api_data_center import router as data_center_router
import tkinter as tk
from tkinter import filedialog
from database import SessionLocal, Task, Generation, Individual
from schemas import OptimizationConfig
from engine.task_saea import run_optimization_task
from engine.bo_cold import COLD_BO_TYPES, ColdBO
from engine.task_bo import ARCHIVE_ROOT, run_cold_bo_task
from engine.checkpoint_manager import load_checkpoint
from engine.precheck import advisor as precheck_advisor, run as run_precheck, with_saved_roles
from engine import home_summary
from typing import Dict, Any, List, Optional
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
    from collections import Counter
    from engine.api_data_center import task_waveforms

    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            return {"status": "error", "message": "任务不存在"}

        # 1. 提取所有个体的散点数据 (修复核心：填补缺失的 scatter_data)
        inds = db.query(Individual).filter(Individual.task_id == task_id).all()
        waves = task_waveforms(db, task_id, inds, include_payload=include_waveforms)

        scatter_data = [{
            "id": ind.id,
            "gen": ind.gen_index,
            "ind": ind.ind_index,
            "score": ind.score,
            "metrics": ind.metrics_json or {},
            "params": ind.params_json or {},
            "has_waveform": ind.id in waves,
        } for ind in inds]

        #  2. 按需提取波形池数据；轻量历史恢复时保持为空。
        all_data_pool = {}
        if include_waveforms:
            counts = Counter((ind.gen_index, ind.ind_index) for ind in inds)
            for ind in inds:
                position = (ind.gen_index, ind.ind_index)
                # Old clients key this pool by position. A duplicated position is only
                # addressable through the individual-ID endpoint.
                if counts[position] == 1:
                    all_data_pool.setdefault(str(ind.gen_index), {})[str(ind.ind_index)] = {
                        **waves.get(ind.id, {}), "params": ind.params_json or {},
                    }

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
            # 任务正停在软暂停上（引擎在点间隙等“继续”）
            "paused": (ARCHIVE_ROOT / task_id / "pause_requested").exists(),
            **get_nn_task_metadata(task_id),
            # 顶栏胶囊显示用的任务名、工程路径和进度：任务自己的页面不在前台时靠它更新
            **_running_task_summary(task_id),
        }
    return {"status": "none"}


def _running_task_summary(task_id: str) -> dict:
    """任务库里记着的任务名、工程路径和进度；读不到（没有记录、数据库出错）就给空的，不影响其余字段。"""
    db = SessionLocal()
    try:
        return home_summary.running_task(db, task_id) or {}
    except Exception as e:
        print(f"读取运行中任务 {task_id} 的信息失败: {e}")
        return {}
    finally:
        db.close()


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
# 暂停标记的路径和引擎里是同一个（engine/task_bo.py 的 ARCHIVE_ROOT）

@app.post("/api/pause_optimization/{task_id}")
async def pause_optimization(task_id: str):
    """请求软暂停：当前 CST 点算完后暂停，等用户在页面上点“继续运行”后恢复。"""
    if task_status_flags.get(task_id) not in ("running", "stopping"):
        return {"status": "error", "message": "任务不在运行中"}
    pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
    pause_file.parent.mkdir(parents=True, exist_ok=True)
    pause_file.write_text("paused", encoding="utf-8")
    return {"status": "success", "message": "暂停指令已发送，当前点算完后进入等待状态"}


@app.post("/api/resume_pause/{task_id}")
async def resume_pause(task_id: str):
    """解除软暂停，优化继续。"""
    pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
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
# CST 探针：真试一次任务启动时要做的那个导入（只导入，不启动工程）。能导入就算在线。
# 放在线程里做、不挡事件循环；结论缓存 CST_PROBE_EVERY 秒，首页每 2.5 秒轮询一次不会每次都试
# （新进程里第一次导入实测 0.03 秒，之后走缓存）。原先的判法是看环境变量里有没有带 CST 的，装过就永远“在线”。
CST_PROBE_EVERY = 5.0
_cst_probe = {"checked_at": -1e9, "alive": None, "detail": "还没检测"}


def _probe_cst():
    try:
        import cst.interface  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return False, f"导入 cst.interface 失败（{type(exc).__name__}: {str(exc)[:60]}）"
    return True, "能调用 cst.interface（任务启动用的是同一个导入）"


@app.get("/api/health")
async def health_check():
    """健康检查：这个接口能应答就是后台在线；CST 在线指任务启动时要做的那个导入能成。
    cst_alive 是 true / false；还没试出来（第一次导入超过 2 秒）是 null，前端保持上一次的显示。"""
    if time.monotonic() - _cst_probe["checked_at"] > CST_PROBE_EVERY:
        try:
            alive, detail = await asyncio.wait_for(asyncio.to_thread(_probe_cst), timeout=2.0)
        except Exception:  # noqa: BLE001 这次没试出来：沿用上一次的结论，一次卡顿不等于离线
            alive, detail = _cst_probe["alive"], _cst_probe["detail"]
        _cst_probe.update(checked_at=time.monotonic(), alive=alive, detail=detail)
    return {"status": "ok", "cst_alive": _cst_probe["alive"], "cst_detail": _cst_probe["detail"]}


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
def get_recent_tasks(
    task_type: str = Query("all", description="任务类型: all, opt, sweep 或 nn"),
    days: int = Query(0, description="只看最近几天；0 表示不限时间"),
    limit: int = Query(5, description="最多几条；0 表示不限条数"),
):
    """从数据库读取任务及其真实进度。首页要最近 7 天的全部（days=7&limit=0）；别的页面不带参数，还是最新的 5 个。
    时间窗口里一个任务都没有时退回给最新的 5 个，返回里 fallback 为 true。"""
    db = SessionLocal()
    try:
        return {"status": "success", **home_summary.recent_tasks(db, task_type, days, limit)}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.get("/api/tube_records")
def get_tube_records():
    """这根管子的纪录：最近一个任务那根管子上，混合 BO 的达标点里最高的效率和最大的功率（首页用）。"""
    db = SessionLocal()
    try:
        return {"status": "success", **home_summary.tube_records(db)}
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


@app.post("/api/precheck")
def precheck_config(config: OptimizationConfig):
    """开跑前的物理体检（混合 BO、大模型助手开着时，前端在点“启动”之后、建任务之前调）：大模型认参数的物理角色，
    脚本算上下界的次序、电压范围够不够得着工作比窗口、基准值贴不贴边。只报告：不建任务、不仿真、不改配置。
    没跑成时 state 是 unavailable、原因在 reason 里，前端照常启动。"""
    empty = {"state": "unavailable", "roles": [], "findings": [], "notes": []}
    try:
        config_dict = config.model_dump()
        llm_cfg = (config_dict["algo"].get("bo") or {}).get("llmAssist") or {}
        if config.algo.type not in COLD_BO_TYPES:
            return {"status": "success", "precheck": {**empty, "reason": "只有混合 BO 做体检"}}
        if not llm_cfg.get("enabled") or not llm_cfg.get("precheck", True):
            return {"status": "success", "precheck": {**empty, "reason": "大模型助手或开跑前体检没有打开"}}
        report = run_precheck(config_dict, advisor=precheck_advisor(config.cstPath, ARCHIVE_ROOT), run_root=ARCHIVE_ROOT)
        return {"status": "success", "precheck": report}
    except Exception as exc:
        logging.getLogger(__name__).exception("开跑前体检出错")
        return {"status": "success", "precheck": {**empty, "reason": f"体检出错：{exc}"}}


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
                # 这根管子上次体检确认过的角色对应表并进来（页面上手动指定的优先）：开局点数和任务里用的是同一份
                with_saved_roles(config_dict, ARCHIVE_ROOT)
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

        # 逐点选点的 BO 按点号说，按批的 GA / PSO 按代说（断点里记的是已经做完几个，接着跑的是下一个）
        unit = "点" if ckpt["algo_type"] in COLD_BO_TYPES else "代"
        return {
            "status": "success",
            "task_id": task_id,
            "task_name": task_name,
            "resume_gen": ckpt["gen"] + 1,
            "message": f"任务 [{task_name}] 已从第 {ckpt['gen']+1} {unit}恢复运行"
        }
    except Exception as e:
        return Response(status_code=500, content=f"恢复失败: {str(e)}")


# ==========================================
# AI Agent 对话接口（侧栏/命令面板共用）
# ==========================================
class LlmDiscussRequest(BaseModel):
    task_id: str
    message: str
    permission: str = "report_only"  # report_only / confirm_each / auto_adjust

class LlmDiscussResponse(BaseModel):
    reply: str
    actions: List[dict] = []
    history_count: int = 0
    error: bool = False

@app.post("/api/llm/discuss", response_model=LlmDiscussResponse)
def llm_discuss(req: LlmDiscussRequest):
    """Run blocking model I/O in FastAPI's worker pool, with this task's saved facts."""
    from engine.task_chat import discuss
    try:
        with SessionLocal() as db:
            task = db.get(Task, req.task_id)
            if task is None:
                return LlmDiscussResponse(reply="任务不存在。", error=True)
            snapshot = {"任务 ID": task.id, "名称": task.name,
                        "状态": task_status_flags.get(task.id, task.status),
                        "已保存的样本数": db.query(Individual).filter_by(task_id=task.id).count(),
                        "已保存的批次数": db.query(Generation).filter_by(task_id=task.id).count()}
        return LlmDiscussResponse(**discuss(req.task_id, snapshot, req.message))
    except Exception as e:
        return LlmDiscussResponse(reply=f"内部错误: {str(e)}", error=True)


@app.get("/api/llm/history/{task_id}")
async def llm_history(task_id: str):
    """获取某个任务的 AI 对话历史（供前端侧栏恢复）。"""
    try:
        from engine.task_chat import history
        messages = history(task_id)
        return {"status": "success", "messages": messages, "count": len(messages)}
    except Exception as e:
        return {"status": "error", "message": str(e), "messages": []}


def _llm_folder(task_id: str):
    """任务归档里放 LLM 调用记录的目录。任务编号只允许字母、数字、下划线，不能带着路径。"""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", task_id):
        return None
    return ARCHIVE_ROOT / task_id / "llm"


def _read_review(path):
    """复盘报告文件：旧路径存的是报告 JSON；代理路径存的是 {agent_reply, tool_calls}，只留回复和用过的工具名。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None, ""
    if isinstance(data, dict) and "agent_reply" in data:
        tools = [str(call.get("tool")) for call in data.get("tool_calls") or [] if isinstance(call, dict)]
        text = str(data.get("agent_reply") or "")
        return {"复盘报告": text, "用过的工具": tools}, text
    summary = str(data.get("summary") or "") if isinstance(data, dict) else ""
    return data, summary


@app.get("/api/llm/options")
def llm_options():
    """后端配置里的大模型名字（不带密钥），名额的“模型”“思考强度”下拉框用。
    思考强度只列接口认的三档：z.ai 文档里 GLM-5.4、GLM-5.3 系列只支持 low / high / max。"""
    from engine.llm_advisor import LLMAdvisor
    advisor = LLMAdvisor()
    return {"available": advisor.available, "model": advisor.model, "fallback": advisor.fallback_models,
            "efforts": ["low", "high", "max"]}


@app.get("/api/llm/records/{task_id}")
def llm_records(task_id: str):
    """某个任务归档里大模型的调用记录（开局设计、体检、名额建议、复盘）。这里只给目录，正文按条取。"""
    folder = _llm_folder(task_id)
    if folder is None:
        return {"status": "error", "message": "任务编号不合法", "records": []}
    records = []
    log = folder / "llm_log.jsonl"
    if log.is_file():
        for index, line in enumerate(log.read_text(encoding="utf-8").splitlines()):
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # 任务还在跑时最后一行可能没写完
            if isinstance(entry, dict):
                response = str(entry.get("response") or "")
                usage = entry.get("usage") or {}
                records.append({
                    "id": f"log-{index}", "source": "log", "tag": entry.get("tag"), "ts": entry.get("ts"),
                    "model": entry.get("model"), "thinking": entry.get("thinking"),
                    "latency_s": entry.get("latency_s"), "fell_back": entry.get("fell_back"),
                    "tokens": usage.get("total_tokens"), "preview": response[:160].strip(),
                    "has_reasoning": bool(entry.get("reasoning")),
                })
    review = folder / "review.json"
    if review.is_file():
        _, preview = _read_review(review)
        records.append({
            "id": "review", "source": "review", "tag": "review_file", "ts": review.stat().st_mtime,
            "model": None, "thinking": None, "latency_s": None, "fell_back": None, "tokens": None,
            "preview": preview[:160].strip(), "has_reasoning": False,
        })
    return {"status": "success", "task_id": task_id, "records": records}


@app.get("/api/llm/records/{task_id}/{record_id}")
def llm_record(task_id: str, record_id: str):
    """取一条记录的正文：回复、推理过程（有的话）、提示词。"""
    folder = _llm_folder(task_id)
    if folder is None:
        return JSONResponse(status_code=404, content={"status": "error", "message": "任务编号不合法"})
    if record_id == "review":
        path = folder / "review.json"
        if not path.is_file():
            return JSONResponse(status_code=404, content={"status": "error", "message": "这个任务没有复盘报告"})
        payload, _ = _read_review(path)
        if payload is None:
            return JSONResponse(status_code=404, content={"status": "error", "message": "复盘报告文件读不出来"})
        return {"status": "success", "id": record_id, "tag": "review_file", "model": None,
                "response": json.dumps(payload, ensure_ascii=False, indent=2), "reasoning": "", "prompt": ""}
    match = re.fullmatch(r"log-(\d+)", record_id)
    log = folder / "llm_log.jsonl"
    entry = None
    if match and log.is_file():
        try:
            entry = json.loads(log.read_text(encoding="utf-8").splitlines()[int(match.group(1))])
        except (ValueError, IndexError):
            entry = None
    if not isinstance(entry, dict):
        return JSONResponse(status_code=404, content={"status": "error", "message": "没有这条记录"})
    return {"status": "success", "id": record_id, "tag": entry.get("tag"), "model": entry.get("model"),
            "response": str(entry.get("response") or ""), "reasoning": str(entry.get("reasoning") or ""),
            "prompt": str(entry.get("prompt") or "")}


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
