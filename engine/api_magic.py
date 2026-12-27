"""Authenticated local MAGIC verification API. No endpoints accept executable code."""
import csv
import io
import json
from contextlib import contextmanager
from typing import Optional

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import Individual, MagicRun, Task
from .api_data_center import get_db, task_waveforms
from .api_settings import require_settings_auth
from .bo_cold import COLD_BO_TYPES
from .magic_queue import dispatcher
from . import magic_store as store, magic_results as results, magic_frames as frames
from .task_runtime import guard_task_start

router = APIRouter(prefix="/api/magic", tags=["MAGIC"], dependencies=[Depends(require_settings_auth)])


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Selection(Request):
    view_id: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    indices: list[PositiveInt] = Field(default_factory=list, max_length=5)
    project: Optional[str] = Field(default=None, max_length=1024)


class Submission(Selection):
    digests: list[str] = Field(min_length=1, max_length=5)
    batch: str = Field(pattern=r"^[a-f0-9]{32}$")
    parallel: int = Field(default=1, ge=1, le=5)


class External(Request):
    path: str = Field(min_length=1, max_length=1024)


class Import(External):
    view_id: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    preview_id: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    name: Optional[str] = Field(default=None, max_length=160)
    task_id: Optional[str] = Field(default=None, max_length=128)
    index: Optional[PositiveInt] = None


@contextmanager
def _safe():
    try:
        yield
    except IntegrityError as exc:
        raise HTTPException(409, "批次或点号已提交，请刷新复核列表") from exc
    except (ValueError, OSError, ArithmeticError) as exc:
        raise HTTPException(422, str(exc)[:480] or "缺少可核实的记录") from exc
    except (TypeError, AttributeError, IndexError, KeyError) as exc:
        raise HTTPException(422, "输入或历史记录不完整，无法核实本次操作") from exc


def _row(db, rid, catalog=False):
    row = db.get(MagicRun, rid)
    if not row:
        raise HTTPException(404, "未找到该复核点")
    if catalog and not row.catalog:
        raise HTTPException(409, "该点尚无可用观测")
    return row


def _item(row, kind, key):
    item = next((c for c in row.catalog[kind] if c["id"] == key), None)
    if not item:
        raise HTTPException(404, "此结果没有该通道")
    return item


def _json(value):
    return Response(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    media_type="application/json")


@router.get("/runs")
def listing(task_id: Optional[str] = None, db: Session = Depends(get_db)):
    q = db.query(MagicRun)
    if task_id:
        q = q.filter_by(task_id=task_id)
    return {"runs": [store.public(r) for r in q.order_by(
        MagicRun.display_no if task_id else MagicRun.created_at.desc(), MagicRun.ordinal).all()],
        "solver": store._solver()}


@router.get("/tasks")
def tasks(db: Session = Depends(get_db)):
    return [{"id": t.id, "name": t.name, "created_at": t.created_at,
             "revision": t.config_json.get("projectRevision")} for t in
            db.query(Task).filter_by(status="completed").order_by(Task.created_at.desc()).all()
            if isinstance(t.config_json, dict) and (t.config_json.get("algo") or {}).get("type") in COLD_BO_TYPES]


@router.get("/tasks/{task_id}")
def options(task_id: str, db: Session = Depends(get_db)):
    with _safe():
        return store.options(db, task_id)


@router.get("/tasks/{task_id}/cst/{index}")
def original(task_id: str, index: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    owner = db.query(Individual).filter_by(task_id=task_id, gen_index=index, ind_index=1).first()
    if not owner or not task:
        raise HTTPException(404, "原始 CST 点不存在")
    waves = task_waveforms(db, task_id, [owner], include_payload=True, requested=owner)
    cfg = task.config_json or {}
    targets = cfg.get("targetsList") or []
    readings = [{**target, "value": (owner.metrics_json or {}).get(target.get("name"))} for target in targets]
    return dict(index=index, individual=owner.id, task=task.name, params=owner.params_json, targets=readings,
                env=cfg.get("env") or {}, waves=waves.get(owner.id, {}), feasible=owner.is_valid)


@router.post("/tasks/{task_id}/inspect")
def inspect(task_id: str, req: Selection, db: Session = Depends(get_db)):
    with _safe():
        return store.inspect_inputs(db, task_id, req.indices, req.project, req.view_id)


@router.post("/tasks/{task_id}/inputs")
def inputs(task_id: str, req: Selection, db: Session = Depends(get_db)):
    with _safe():
        payload = store.bundle_bytes(db, task_id, req.indices, req.project, req.view_id)
        return Response(payload, media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="MAGIC-inputs.zip"'})


@router.post("/tasks/{task_id}/runs")
@guard_task_start
def submit(task_id: str, req: Submission, db: Session = Depends(get_db)):
    with _safe():
        rows = store.submit(db, task_id, req.indices, req.project, req.batch, req.parallel, req.digests, req.view_id)
        dispatcher.start()
        return {"runs": rows}


@router.post("/preview")
def preview(req: External):
    with _safe():
        return store.import_preview(req.path)


@router.post("/import")
@guard_task_start
def import_observations(req: Import, db: Session = Depends(get_db)):
    with _safe():
        return store.import_result(db, req.path, req.name, req.task_id, req.index, req.view_id, req.preview_id)


@router.get("/runs/{rid}")
def detail(rid: str, db: Session = Depends(get_db)):
    row = _row(db, rid)
    return {**store.public(row), "candidate": row.detail.get("candidate"),
            "review": results.review_with_results(row.detail.get("review"), row.catalog),
            "attempts": row.detail.get("attempts", []), "hashes": row.detail.get("hashes", {}),
            "catalog": results.public_catalog(row.catalog) if row.catalog else None}


@router.post("/runs/{rid}/cancel")
def cancel(rid: str, db: Session = Depends(get_db)):
    row = _row(db, rid)
    if row.status in store.ACTIVE:
        db.query(MagicRun).filter(MagicRun.id == rid, MagicRun.status.in_(store.ACTIVE)).update(
            {"cancel": True}, synchronize_session=False)
        db.commit()
        db.refresh(row)
        dispatcher.start()
    return store.public(row)


@router.post("/runs/{rid}/acknowledge")
@guard_task_start
def acknowledge(rid: str, db: Session = Depends(get_db)):
    row = _row(db, rid)
    if row.status != "quarantined":
        raise HTTPException(409, "记录没有待确认的文件冲突")
    row.status = "failed"
    row.detail = {**row.detail, "message": "已确认文件冲突，异常输出继续隔离。原因为 " +
                  row.detail.get("message", "").split("。已隔离")[0]}
    db.commit()
    dispatcher.start()
    return store.public(row)


@router.post("/runs/{rid}/retry")
@guard_task_start
def retry(rid: str, db: Session = Depends(get_db)):
    with _safe():
        result = store.retry(db, _row(db, rid))
        dispatcher.start()
        return result


@router.get("/runs/{rid}/report")
def report(rid: str, left: Optional[float] = Query(None, ge=0, allow_inf_nan=False),
           right: Optional[float] = Query(None, gt=0, allow_inf_nan=False), db: Session = Depends(get_db)):
    with _safe():
        payload = store.report_zip(_row(db, rid, True), left, right)
        return Response(payload, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="MAGIC-report-{rid[:8]}.zip"'})


@router.get("/runs/{rid}/download")
def download(rid: str, inputs: bool = False, attempt: Optional[int] = None, db: Session = Depends(get_db)):
    with _safe():
        fp = store.package(_row(db, rid), inputs=inputs, attempt=attempt)

    def chunks():
        with fp:
            yield from iter(lambda: fp.read(1024*1024), b"")
    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="MAGIC-{rid[:8]}.zip"'})


@router.get("/runs/{rid}/curve/{key}")
def curve(rid: str, key: str, limit: int = Query(2400, ge=64, le=20000),
          left: Optional[float] = Query(None, allow_inf_nan=False),
          right: Optional[float] = Query(None, allow_inf_nan=False), db: Session = Depends(get_db)):
    with _safe():
        row = _row(db, rid, True)
        return _json(results.curve(store.deck_path(row), _item(row, "channels", key), limit, left, right))


@router.get("/runs/{rid}/export/{key}")
def export(rid: str, key: str, db: Session = Depends(get_db)):
    with _safe():
        row = _row(db, rid, True)
        item = _item(row, "channels", key)
        x, y = results.select_trace(store.deck_path(row), item)

    def chunks():
        header = io.StringIO()
        csv.writer(header).writerow([item["axis"], "value_"+item["unit"]])
        yield header.getvalue().encode("utf-8-sig")
        for i in range(0, len(x), 8192):
            buf = io.StringIO()
            np.savetxt(buf, np.column_stack((x[i:i+8192], y[i:i+8192])), fmt="%.17g", delimiter=",")
            yield buf.getvalue().encode()

    return StreamingResponse(chunks(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="MAGIC-{rid[:8]}-{key}.csv"'})


@router.get("/runs/{rid}/spectrum/{key}")
def spectrum(rid: str, key: str, left: float = Query(..., ge=0, allow_inf_nan=False),
             right: float = Query(..., gt=0, allow_inf_nan=False), db: Session = Depends(get_db)):
    with _safe():
        row = _row(db, rid, True)
        return _json(results.field_spectrum(store.deck_path(row), _item(row, "channels", key), left, right))


@router.get("/runs/{rid}/stats")
def statistics(rid: str, left: float = Query(..., ge=0, allow_inf_nan=False),
               right: float = Query(..., gt=0, allow_inf_nan=False), db: Session = Depends(get_db)):
    with _safe():
        row = _row(db, rid, True)
        return _json(results.window_statistics(store.deck_path(row), row.catalog, left, right))


@router.get("/runs/{rid}/frame/{key}/{pos}")
def frame(rid: str, key: str, pos: int, db: Session = Depends(get_db)):
    with _safe():
        row = _row(db, rid, True)
        series = _item(row, "sequences", key)
        ext = ".fld" if series["kind"] == "field" else ".par"
        return _json(frames.frame(store.local(store.deck_path(row).with_suffix(ext)), series, pos))
