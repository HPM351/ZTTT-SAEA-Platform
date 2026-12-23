import os
import io
import json
from collections import defaultdict

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.sql import func
from sqlalchemy import and_, case, or_, select, text

from database import SessionLocal, Task, Individual, Generation, Waveform, NnOnlineLog, Checkpoint, LlmCall, TaskChatMessage

from schemas import OptimizationConfig
from . import cst_dataset, cst_external, task_chat, task_extend
from .bo_cold import MODEL_CAUSE_LABELS, NOISE_SOURCES, metric_label
from .home_summary import bo_objective
from .task_runtime import ACTIVE_TASK_STATUSES, displayed_task_status, guard_task_start, task_status_flags

router = APIRouter(prefix="/api", tags=["DataCenter"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class CstPath(BaseModel):
    cstPath: str


class DatasetRequest(BaseModel):
    config: OptimizationConfig
    name: str | None = Field(default=None, max_length=160)


class DatasetCommit(DatasetRequest):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/cst_datasets/paths")
def dataset_paths(request: CstPath):
    try:
        return {"status": "success", "paths": cst_external.cst_result_paths(request.cstPath)}
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _read_dataset(request):
    try:
        return cst_dataset.inspect_dataset(request.config.model_dump(), request.name)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/cst_datasets/preview")
def preview_dataset(request: DatasetRequest, db: Session = Depends(get_db)):
    result, _, _data = _read_dataset(request)
    existing = db.get(Task, cst_dataset.dataset_id(result["fingerprint"]))
    return {"status": "success", **result, "existing_id": existing.id if existing else None}


@router.post("/cst_datasets/import")
@guard_task_start
def import_dataset(request: DatasetCommit, db: Session = Depends(get_db)):
    preview, config, data = _read_dataset(request)
    if preview["fingerprint"] != request.fingerprint:
        raise HTTPException(409, "工程、结果或提取配置已改变，请重新预览后再导入")
    try:
        return {"status": "success", **cst_dataset.persist(db, config, data)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(500, "数据集写入失败，已回滚本次导入。请检查数据库是否可写或被占用。") from exc


def task_waveforms(db, task_id, individuals, *, include_payload=False, requested=None):
    """Resolve stored waveforms to individual IDs, including unambiguous legacy positions."""
    positions = defaultdict(list)
    ids = set()
    for row in individuals:
        ids.add(row.id)
        positions[(row.gen_index, row.ind_index)].append(row.id)
    if not ids:
        return {}

    data = Waveform.waves_json
    # ORM-written nonempty objects start with '{"'. Handle legacy whitespace in SQLite
    # without deserializing large waveform arrays into the Python process for a listing.
    has_key = select(1).select_from(func.json_each(data).table_valued("key")).exists()
    nonempty = case(
        (func.substr(data, 1, 2) == '{"', True),
        (func.json_valid(data) == 1, and_(func.json_type(data) == "object", has_key)),
        else_=False,
    )
    query = db.query(Waveform.id, Waveform.individual_id, Waveform.gen_index, Waveform.ind_index)
    if include_payload:
        query = query.add_columns(data)
    query = query.filter(Waveform.task_id == task_id, nonempty)
    if requested is not None:
        query = query.filter(or_(Waveform.individual_id == requested.id,
                                 and_(Waveform.individual_id.is_(None),
                                      Waveform.gen_index == requested.gen_index,
                                      Waveform.ind_index == requested.ind_index)))

    direct, legacy = {}, defaultdict(list)
    for wave in query.order_by(Waveform.id):
        value = wave.waves_json if include_payload else wave.id
        if wave.individual_id in ids:
            direct.setdefault(wave.individual_id, value)
        elif wave.individual_id is None:
            legacy[(wave.gen_index, wave.ind_index)].append(value)
    for position, values in legacy.items():
        owners = positions.get(position, [])
        if len(owners) == 1 and len(values) == 1:
            direct.setdefault(owners[0], values[0])
    return direct


@router.get("/tasks")
def get_tasks(db: Session = Depends(get_db)):
    tasks = db.query(Task).order_by(Task.created_at.desc()).all()
    # 有断点的任务才能续跑；跑完的任务留着的是完成快照（finished），那是追加用的，不算断点
    rows = db.query(Checkpoint.task_id, Checkpoint.finished).all()
    resumable = {row[0] for row in rows if not row[1]}
    result = []
    for t in tasks:
        # 能不能追加按任务逐个算（不算总预算，那条要建策略对象）；原因和数字由
        # GET /api/extend_optimization/{task_id} 给，页面选中任务时再取
        report = task_extend.availability(db, t, totals=False)
        result.append({
            "id": t.id,
            "name": t.name,
            "cst_path": t.cst_path,
            "status": displayed_task_status(t.id, t.status),
            "created_at": str(t.created_at) if t.created_at else None,
            "config_json": t.config_json,
            "has_checkpoint": t.id in resumable,
            # 跑完留没留完成快照、现在能不能追加、按什么单位追加
            "finish_snapshot": report["snapshot"],
            "can_extend": report["extendable"],
            "extend_unit": report["unit"],
        })
    return result


@router.get("/tasks/{task_id}/individuals")
def get_task_individuals(task_id: str, db: Session = Depends(get_db)):
    individuals = db.query(Individual).filter(Individual.task_id == task_id).order_by(Individual.gen_index,
                                                                                      Individual.ind_index).all()
    total_inds = len(individuals)
    max_gen = db.query(func.max(Individual.gen_index)).filter(Individual.task_id == task_id).scalar() or 0
    db_path = db.get_bind().url.database
    db_size_mb = round(os.path.getsize(db_path) / (1024 * 1024), 2) if db_path and os.path.isfile(db_path) else 0
    waves = task_waveforms(db, task_id, individuals)

    return {
        "individuals": [{**jsonable_encoder(row), "has_waveform": row.id in waves} for row in individuals],
        "stats": {"totalGens": max_gen, "totalInds": total_inds, "storage": db_size_mb}
    }


@router.get("/individuals/{individual_id}/waveform")
def get_individual_waveform(individual_id: int, db: Session = Depends(get_db)):
    owner = db.get(Individual, individual_id)
    waves = {}
    if owner is not None:
        neighbors = db.query(Individual.id, Individual.gen_index, Individual.ind_index).filter_by(
            task_id=owner.task_id, gen_index=owner.gen_index, ind_index=owner.ind_index).all()
        waves = task_waveforms(db, owner.task_id, neighbors, include_payload=True, requested=owner)
    if individual_id not in waves:
        raise HTTPException(status_code=404, detail="该个体由于报错等原因，未能生成波形数据")

    return {
        "status": "success",
        "waveforms": waves[individual_id]
    }


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, db: Session = Depends(get_db)):
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status in ACTIVE_TASK_STATUSES or task_status_flags.get(task_id) in ACTIVE_TASK_STATUSES:
        raise HTTPException(status_code=409, detail="运行中的任务不能删除，请先停止任务")

    db.query(Waveform).filter(Waveform.task_id == task_id).delete(synchronize_session=False)
    db.query(Individual).filter(Individual.task_id == task_id).delete(synchronize_session=False)
    db.query(Generation).filter(Generation.task_id == task_id).delete(synchronize_session=False)
    db.query(NnOnlineLog).filter(NnOnlineLog.task_id == task_id).delete(synchronize_session=False)
    db.query(Checkpoint).filter(Checkpoint.task_id == task_id).delete(synchronize_session=False)
    # 大模型调用记录和 AI 面板的对话记录也跟着任务走，不然留下没有任务的行。
    # 只读快照里选了几个任务时，对话是合在一起记的：带这个任务的那些也一起清掉
    stale_chats = task_chat.composite_keys(db, task_id)
    db.query(LlmCall).filter(LlmCall.task_id == task_id).delete(synchronize_session=False)
    db.query(TaskChatMessage).filter(TaskChatMessage.task_id.in_([task_id, *stale_chats])).delete(synchronize_session=False)
    db.delete(task)
    db.commit()
    task_chat.forget(task_id, stale_chats)   # 内存里这个任务的 AI 对话（和合在一起的那些）也丢掉
    # The deletion is already committed. A busy database can postpone compaction.
    try:
        db.execute(text("VACUUM"))
        db.commit()
    except OperationalError:
        db.rollback()
        return {"status": "success", "compacted": False, "message": "归档记录已删除，数据库文件暂未压缩。"}
    return {"status": "success", "compacted": True, "message": "归档记录已删除，数据库文件已压缩。"}


def _admission_note(entry):
    """一个模型在这个点上收了多少点、没收的是什么（导出的一格里说完）。口径同 engine/bo_cold.py。"""
    counts = {}
    for item in entry.get("excluded") or []:
        cause = item.get("cause")
        counts[cause] = counts.get(cause, 0) + 1
    text = f"{metric_label(entry.get('metric') or '')} {entry.get('count')}/{entry.get('total')} 点"
    if counts:
        text += "（" + "、".join(
            f"{MODEL_CAUSE_LABELS.get(cause, cause)} {count}" for cause, count in counts.items()) + "）"
    return text


@router.get("/tasks/{task_id}/export")
def export_to_excel(task_id: str, db: Session = Depends(get_db)):
    inds = db.query(Individual).filter(Individual.task_id == task_id).order_by(Individual.gen_index,
                                                                               Individual.ind_index).all()
    if not inds:
        raise HTTPException(status_code=404, detail="无数据可导出")

    # 混合 BO 没有综合分：只有可行点记主目标的值，最小化目标记的是相反数。表头写“可行点的 + 主目标名”，值换回真实值（同数据库页）
    task = db.get(Task, task_id)
    objective, minimize = bo_objective(task.config_json if task is not None and isinstance(task.config_json, dict) else {})
    score_title = f"可行点的{objective}" if objective else "综合得分"

    data_list = []
    for ind in inds:
        score = ind.score
        row = {
            "代数(Gen)": ind.gen_index, "个体编号(No.)": ind.ind_index,
            score_title: None if score is None else (-score if minimize else score), "是否有效(起振)": ind.is_valid
        }
        if ind.params_json:
            for k, v in ind.params_json.items():
                row[f"参数_{k}"] = v
        for k, v in (ind.metrics_json or {}).items():
            if k == "_bo":
                row["是否满足约束"] = row.pop("是否有效(起振)")
                audit = v if isinstance(v, dict) else {}
                if "run_id" in audit:
                    row["CST Run ID"] = audit["run_id"]
                row.update({"阶段": audit.get("phase"), "试算标签": audit.get("label"), "结果状态": audit.get("status"),
                            "求解错误": audit.get("error"), "仿真耗时(s)": audit.get("seconds"), "选点模型": audit.get("model"),
                            "预测可行概率": audit.get("feasibility"), "目标预测": audit.get("prediction")})
                selection = audit.get("selection_audit") or {}
                gp = selection.get("gp") or {}
                if gp:
                    objective = gp.get("objective") or {}
                    chosen = selection.get("selected_choice") or selection.get("gp_judge") or {}
                    row.update({"主目标名": objective.get("name"), "主目标入模点数": objective.get("count"),
                                "主目标标准化噪声方差比": objective.get("alpha"), "目标预测标准差": objective.get("sd"),
                                "主目标噪声来源": NOISE_SOURCES.get(objective.get("noise_source")),
                                "频率指标名": gp.get("frequency"), "频率预测": chosen.get("predicted_frequency"),
                                "频率GP标准差": gp.get("frequency_sd")})
                    for name, info in gp.get("constraints", {}).items():
                        row[f"约束入模点数_{name}"] = info.get("count")
                        row[f"约束标准化噪声方差比_{name}"] = info.get("alpha")
                        row[f"约束噪声来源_{name}"] = NOISE_SOURCES.get(info.get("noise_source"))
                # 逐模型准入：这个点上每个模型收了多少点、没收的是什么。常规选点记在审计上，名额点记在裁判记录里
                models = selection.get("models") or (selection.get("gp_judge") or {}).get("models") or []
                if models:
                    row["逐模型准入"] = "；".join(_admission_note(entry) for entry in models)
            elif isinstance(v, (dict, list)):
                name = k.removesuffix("_signal")
                row[f"诊断_{name}"] = json.dumps(v, ensure_ascii=False, default=str)
            else:
                row[f"指标_{k}"] = v

        data_list.append(row)

    df = pd.DataFrame(data_list)
    stream = io.BytesIO()
    with pd.ExcelWriter(stream, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='CST_Opt_Data')

    stream.seek(0)
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={'Content-Disposition': f'attachment; filename="SAEA_Task_{task_id}.xlsx"'}
    )

@router.get("/tasks/{task_id}/nn_logs")
def get_nn_logs(task_id: str, db: Session = Depends(get_db)):
    """获取神经网络在线微调曲线数据"""
    logs = db.query(NnOnlineLog).filter(NnOnlineLog.task_id == task_id).order_by(NnOnlineLog.gen_index).all()
    if not logs:
        raise HTTPException(status_code=404, detail="未找到微调日志")
    return [{"gen_index": log.gen_index, "loss": log.loss, "error": log.error} for log in logs]
