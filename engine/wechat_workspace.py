"""Small, typed projections of the live desktop workspace for the WeChat assistant.

The model can select views and bounded selectors, never a connection, SQL predicate, path
or command. Each batch runs inside a fresh SQLite read transaction and releases it before
any model or transport request.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, func, or_
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

import database
from database import (Task, Individual, Generation, Waveform, MagicRun, Checkpoint,
                      LlmCall, TaskChatMessage, NnOnlineLog)
from . import task_runtime, wechat_reports as reports
from .chat_context import rank_samples
from .home_summary import bo_objective
from .result_readings import display_metrics

VIEWS = frozenset(("overview", "tasks", "progress", "time", "best", "params", "trend", "config",
                   "samples", "point", "generations", "waveforms", "checkpoint", "training",
                   "advisor", "history", "magic", "system", "comparison"))
MAGIC_ACTIVE = ("queued", "starting", "running", "cancelling", "indexing")
MAGIC_STATES = {"completed": "已完成", "running": "运行中", "queued": "排队中", "starting": "启动中",
                "ready": "待确认", "prepared": "待确认", "failed": "失败", "cancelled": "已取消",
                "cancelling": "正在取消", "incomplete": "未完整结束", "interrupted": "已中断",
                "indexing": "正在建索引", "quarantined": "已隔离"}
_HIDDEN = re.compile(
    r"(?i)password|passwd|credential|secret|authorization|private.?key|api.?key|access.?key|"
    r"session|cookie|(?:^|_)key$|token(?!s\b)|prompt|reasoning|(?:url|path|file|dir|folder)$|"
    r"^(?:messages|system|response|request|transcript|raw|history|conversation|headers|llm_config)$|"
    r"密钥|令牌|验证码|凭据|密码|口令|绝对路径|微信号|用户目录")
_PRIVATE = re.compile(
    r"(?i)(?:https?://|[a-z]:[\\/]|\\\\|/(?:users|home|var|mnt|tmp)/)[^\n，。；]*|"
    r"(?<![a-z0-9])(?:sk-|gh[pousr]_|wxid_|xox[baprs]-|bearer\s+)[\w./+=-]+|"
    r"(?:api.?key|authorization|password|token|secret|密码|令牌|密钥)\s*[:=：]\s*[^\s，。]+|"
    r"[A-Za-z0-9_=-]{48,}|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_SIMPLE = {"progress", "time", "best", "params", "trend"}


def text(value, limit=160):
    value = _CONTROL.sub(" ", str(value or "")[:max(500, limit * 2)])
    value = re.sub(r"(?is)<(?:think|thinking)>.*?(?:</(?:think|thinking)>|$)", "", value)
    cleaned = _PRIVATE.sub("〔已隐藏〕", value).strip()
    return cleaned[:limit] + ("…" if len(cleaned) > limit else "")


def _number(value):
    return type(value) in (int, float) and -1e120 < value < 1e120 and math.isfinite(value)


def _object(value):
    return value if isinstance(value, dict) else {}


def _select(data, names):
    return {k: data[k] for k in names if k in data and data[k] is not None}


def _clean(value, depth=0):
    if value is None or isinstance(value, bool) or _number(value):
        return value
    if isinstance(value, str):
        return text(value, 380)
    if depth > 5:
        return "…"
    if isinstance(value, dict):
        return {text(k, 70): _clean(v, depth + 1) for k, v in list(value.items())[:80]
                if isinstance(k, str) and not _HIDDEN.search(k)}
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value[:40]]
    return None


def compact(value, limit=3100):
    s = json.dumps(_clean(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return s if len(s) <= limit else s[:limit] + "…（内容已截短，请缩小查询范围）"


@contextmanager
def read_snapshot(db_path, check=lambda: None):
    """The OS-level SQLite handle is read-only even if a future view mistakenly tries a write."""
    check()
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    deadline = time.monotonic() + 5

    def connect():
        db = sqlite3.connect(uri, uri=True, timeout=1.5)
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        return db

    engine = create_engine("sqlite://", creator=connect, poolclass=NullPool)
    try:
        with Session(engine, autoflush=False, expire_on_commit=False) as db:
            database.begin_read_snapshot(db)
            yield db
            check()
    finally:
        engine.dispose()


@dataclass
class Focus:
    task: str = ""
    sample: int | None = None
    listing: tuple = ()
    magic: str = ""

    def select(self, task_id):
        if task_id != self.task:
            self.task, self.sample, self.magic = task_id, None, ""


def valid_call(call):
    if not isinstance(call, dict) or not isinstance(call.get("view"), str) or call["view"] not in VIEWS:
        return False
    for k, v in call.items():
        if k in ("view", "task", "keyword", "run", "status", "section"):
            if not isinstance(v, str) or not v or len(v) > 96 or _CONTROL.search(v):
                return False
        elif k in ("index", "point", "individual", "id", "page", "limit", "display"):
            if k == "display" and call["view"] != "magic":
                return False
            maximum = {"index": 10, "limit": 10, "page": 1000000}.get(k, 2**53 - 1)
            if type(v) is not int or not (0 if k in ("point", "individual") else 1) <= v <= maximum:
                return False
        else:
            return False
    return not ("index" in call and "task" in call)


def _task_header(task, live):
    kind = reports._kind(task)
    if task.status == "imported" or task.id.startswith("cst_"):
        kind, state = "CST 数据集", "已导入"
    elif task.status == "archived_logs":
        kind, state = "历史日志", "已归档"
    else:
        state = reports._state(task, kind, live)
    return f"{text(task.name, 65) or kind} [{text(task.id, 60)}] · {kind} · {state}"


def _page(query, call, default=5):
    size = call.get("limit", default)
    rows = query.offset((call.get("page", 1) - 1) * size).limit(size + 1).all()
    return rows[:size], len(rows) > size


def _stamp(value):
    return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else None


def _configuration(task, section):
    config = _object(task.config_json)
    fields = {"algorithm": ("algo", "bo_total_calls"),
              "parameters": ("paramsList",), "targets": ("targetsList",),
              "environment": ("env",), "network": ("online", "offline", "nn", "network"),
              "reuse": ("bo_reuse_plan", "projectRevision")}
    if section in fields:
        return _select(config, fields[section])
    return {"算法": _object(config.get("algo")).get("type"), "总预算": config.get("bo_total_calls"),
            "优化或扫描变量": [_select(item, ("name", "value", "min", "max", "step", "unit", "opt", "isSweep"))
                       for item in (config.get("paramsList") or [])[:40] if isinstance(item, dict)],
            "目标与约束": config.get("targetsList") or _object(config.get("online")).get("targetsList"),
            "环境": _object(config.get("env")), "算法配置": config.get("algo")}


def _sample(task, row, *, detailed=False):
    metrics = display_metrics(_object(task.config_json), _object(row.metrics_json))
    bo = _object(metrics.pop("_bo", None))
    result = dict(追踪ID=row.id, 点或代=row.gen_index, 个体或组=row.ind_index, 有效=row.is_valid,
                  得分=row.score, 指标={k: v for k, v in metrics.items() if _number(v)})
    if bo:
        result["BO"] = _select(bo, ("phase", "status", "seconds", "error", "strategy", "constraints"))
    if detailed:
        result["参数"] = row.params_json
        result["诊断"] = {k: v for k, v in metrics.items() if not _number(v)}
        result["BO详情"] = bo
    return result


def _waves(row):
    # Summarize only the points already stored in the database. No solver or filesystem access.
    result = []
    for name, channel in list(_object(row.waves_json).items())[:20]:
        c = _object(channel)
        xs, ys = c.get("x"), c.get("y")
        if not isinstance(xs, list) or not isinstance(ys, list) or not xs or len(xs) != len(ys):
            continue
        valid = [(x, y) for x, y in zip(xs, ys) if _number(x) and _number(y)]
        if not valid:
            continue
        top = max(valid, key=lambda p: p[1])
        result.append(dict(通道=name, 有效样点=len(valid), 降采样=bool(c.get("downsampled")),
                           横轴范围=[valid[0][0], valid[-1][0]], 最大值=top[1], 最大值横坐标=top[0],
                           最小值=min(p[1] for p in valid), 单位=c.get("unit")))
    return result


class Reader:
    """One conversation's references. No ORM objects or credentials survive a read."""

    def __init__(self, focus, db_path, *, check=lambda: None, allow_transcripts=False):
        self.focus = focus
        self.db_path = db_path
        self.check = check
        self.allow_transcripts = allow_transcripts

    def batch(self, calls):
        if not 1 <= len(calls) <= 5 or not all(valid_call(c) for c in calls):
            return ["只能选择已开放的只读项目查询。"]
        live = task_runtime.get_running_task_id()
        output = []
        with read_snapshot(self.db_path, self.check) as db:
            for call in calls:
                self.check()
                try:
                    result = self._view(db, call, live)
                except (TypeError, AttributeError, ValueError, KeyError, OverflowError, IndexError):
                    result = "所选记录不完整，无法可靠读取这一项。"
                output.append(text(result, 4500))
        if task_runtime.get_running_task_id() != live:
            self.focus.select("")
            return ["运行中的任务刚刚发生变化，请重新查询。"]
        return output

    @staticmethod
    def _tasks(db, *, all_tasks=False):
        query = db.query(Task)
        if not all_tasks:
            query = query.filter(Task.status.notin_(("archived_logs", "imported")))
        return query.order_by(Task.created_at.desc(), Task.id.desc())

    def _list(self, db, call, live):
        query = self._tasks(db, all_tasks=call.get("section") != "recent")
        needle = call.get("keyword")
        if needle:
            query = query.filter(or_(Task.name.contains(needle, autoescape=True),
                                     Task.id.contains(needle, autoescape=True)))
        if call.get("status"):
            query = query.filter(Task.status == call["status"])
        rows, more = _page(query, call)
        self.focus.listing = tuple(t.id for t in rows)
        if not rows:
            return "没有找到符合条件的任务。" if needle else "本页没有任务。"
        if needle and len(rows) == 1 and not more:
            self.focus.select(rows[0].id)
        lines = [f"{i}. {_task_header(row, live)} · {_stamp(row.created_at)}" for i, row in enumerate(rows, 1)]
        if more:
            lines.append("还有更多记录，可继续翻页或按名称查找。")
        return "\n".join(lines)

    def _choose(self, db, call, live):
        task = call.get("task", "")
        if "index" in call:
            i = call["index"] - 1
            if not self.focus.listing:
                self.focus.listing = tuple(t.id for t in self._tasks(db).limit(5))
            if i >= len(self.focus.listing):
                return None, "没有这个编号，请先发「最近任务」。"
            task = self.focus.listing[i]
        if task == "last":
            query = self._tasks(db).filter(Task.status.in_(tuple(reports._FINISHED)))
            if live:
                query = query.filter(Task.id != live)
            return query.first(), "暂无已结束的任务。"
        if task == "current":
            if not live:
                self.focus.select("")
                return None, "当前没有正在运行的优化或扫参任务。"
            task = live
        elif not task or task == "selected":
            task = self.focus.task or live
        if not task:
            return self._tasks(db).first(), "当前没有正在运行或可查的历史任务。"
        item = db.get(Task, task)
        if item is not None:
            return item, ""
        if task == live:
            return None, "\n".join(reports._report(db, "progress", 0, live, datetime.now()))
        if task == self.focus.task or "index" in call:
            self.focus.select("")
            return None, "之前选中的记录已不在当前库，请重新选择任务。"
        matches = self._tasks(db, all_tasks=True).filter(Task.name == task).limit(2).all()
        if len(matches) == 1:
            return matches[0], ""
        return None, self._list(db, {"keyword": task}, live) + "\n请核对任务名称和编号。"

    def _view(self, db, call, live):
        view = call["view"]
        if view == "system":
            return "\n".join(reports._system())
        if view == "overview":
            totals = db.query(Task.status, func.count(Task.id)).group_by(Task.status).all()
            active = db.query(MagicRun).filter(MagicRun.status.in_(MAGIC_ACTIVE)).count()
            return compact(dict(当前任务=live or "无", 任务统计=dict(totals), 样本数=db.query(Individual).count(),
                                MAGIC总记录=db.query(MagicRun).count(), MAGIC排队或运行=active,
                                当前时间=_stamp(datetime.now())))
        if view == "tasks":
            return self._list(db, call, live)
        if view == "magic" and not (call.get("task") or "index" in call):
            return self._magic(db, call)
        if view in ("point", "samples", "waveforms") and "id" in call and not (
                "task" in call or "index" in call):
            # Tracking IDs are global in this database. A specified task still takes precedence.
            owner = db.query(Individual.task_id).filter(Individual.id == call["id"]).scalar()
            if not owner:
                return "当前库没有这个追踪 ID 的样本。"
            call = {**call, "task": owner}
        task, message = self._choose(db, call, live)
        if task is None:
            return message
        self.focus.select(task.id)
        header = _task_header(task, live)
        if view == "magic":
            return header + "\n" + self._magic(db, call, task)
        if view in _SIMPLE:
            if view in {"best", "params"}:
                self.focus.sample = None
            lines = reports._summary(db, task, view, live, datetime.now(), header,
                                     capture=lambda row: setattr(self.focus, "sample", row.id))
            lines[0] = header
            if view in {"best", "params"} and self.focus.sample is not None:
                lines.append(f"追踪 ID {self.focus.sample}")
                if view == "params":
                    params = db.query(Individual.params_json).filter_by(task_id=task.id, id=self.focus.sample).scalar()
                    lines.append("变量名与原值 " + compact(params, 650))
            return "\n".join(lines)
        return header + "\n" + self._details(db, task, call)

    def _details(self, db, task, call):
        view, section = call["view"], call.get("section")
        if view == "config":
            return compact(_configuration(task, section), 3950)
        if view in ("samples", "point", "waveforms", "comparison"):
            return self._points(db, task, call)
        if view == "checkpoint":
            state = db.query(Checkpoint.algo_type, Checkpoint.gen, Checkpoint.finished,
                             Checkpoint.updated_at).filter_by(task_id=task.id).first()
            if not state:
                return "没有可用断点。"
            return compact(dict(算法=state.algo_type, 代或点=state.gen, 已完成=state.finished,
                                最近写入=_stamp(state.updated_at)))
        if view == "generations":
            query = db.query(Generation).filter_by(task_id=task.id).order_by(Generation.gen_index.desc())
            if "point" in call:
                query = query.filter_by(gen_index=call["point"])
            rows, more = _page(query, call)
            result = [dict(代=r.gen_index, 最佳得分=r.best_score, 指标=r.best_metrics_json) for r in rows]
        elif view == "training":
            query = db.query(NnOnlineLog).filter_by(task_id=task.id).order_by(NnOnlineLog.id.desc())
            if "point" in call:
                query = query.filter_by(gen_index=call["point"])
            rows, more = _page(query, call)
            result = [dict(代=r.gen_index, loss=r.loss, error=r.error, 详情=r.details_json) for r in rows]
        elif view == "advisor":
            query = db.query(LlmCall.id, LlmCall.tag, LlmCall.model, LlmCall.latency_s,
                             LlmCall.fell_back, LlmCall.point_index, LlmCall.usage,
                             LlmCall.explanation, LlmCall.response, LlmCall.error.isnot(None).label("error"))
            query = query.filter(LlmCall.task_id == task.id).order_by(LlmCall.id.desc())
            if "point" in call:
                query = query.filter(LlmCall.point_index == call["point"])
            if section:
                query = query.filter(LlmCall.tag == section)
            rows, more = _page(query, call, 3)
            result = [dict(环节=r.tag, 点=r.point_index, 模型=r.model, 秒=r.latency_s,
                           回退=r.fell_back, 有错误记录=bool(r.error), 用量=r.usage,
                           采用情况=text(r.explanation, 300),
                           回复摘要=text(r.response, 350) if self.allow_transcripts else None) for r in rows]
        elif view == "history":
            if not self.allow_transcripts:
                return "请明确说要查阅该任务的历史对话，再读取摘要。"
            query = db.query(TaskChatMessage.role, TaskChatMessage.content, TaskChatMessage.ts).filter(
                TaskChatMessage.task_id == task.id, TaskChatMessage.role.in_(("user", "ai", "assistant"))
            ).order_by(TaskChatMessage.id.desc())
            rows, more = _page(query, call, 3)
            result = [dict(角色=r.role, 时间=r.ts, 内容片段=text(r.content, 360)) for r in rows]
        else:
            return "不支持此项查询。"
        return compact(dict(记录=result, 还有下一页=more))

    def _points(self, db, task, call):
        view = call["view"]
        query = db.query(Individual).filter_by(task_id=task.id)
        if view == "comparison":
            # Never compare predictions, confirmations or dissimilar objectives as if they were new candidates.
            config = _object(task.config_json)
            objective, minimize = bo_objective(config)
            if not objective:
                return "此任务没有可核实的 BO 主目标，请明确要比较的点和指标。"
            ranked, _ = rank_samples(task, query.all())
            baseline = next(((value, row) for value, row in ranked
                             if _object(_object(row.metrics_json).get("_bo")).get("phase") == "baseline"), None)
            if not baseline:
                return "没有可比的可行基准点，不能把首条样本当作基准计算提升。"
            best, winner = ranked[0]
            initial, start = baseline
            self.focus.sample = winner.id
            return compact(dict(同任务主目标=objective, 优化方向="最小" if minimize else "最大",
                                基准点=start.gen_index, 基准值=initial, 最优点=winner.gen_index, 最优值=best,
                                最优减基准=round(best - initial, 10),
                                相对改善百分比=round((initial - best if minimize else best - initial)
                                               / abs(initial) * 100, 7) if initial else None))
        if "point" in call:
            query = query.filter(Individual.ind_index == call["point"] if task.id.startswith("sweep_")
                                 else Individual.gen_index == call["point"])
        if "individual" in call:
            query = query.filter_by(ind_index=call["individual"])
        if "id" in call:
            query = query.filter_by(id=call["id"])
        latest = False
        if not any(k in call for k in ("point", "id", "individual")) and view != "samples":
            if call.get("section") == "best":
                ranked, _ = rank_samples(task, query.all())
                if not ranked:
                    return "没有可参与排名的样本。"
                query = query.filter_by(id=ranked[0][1].id)
            elif self.focus.sample and call.get("section") != "latest":
                query = query.filter_by(id=self.focus.sample)
            else:
                latest = True
                call = {**call, "limit": 1}
        if call.get("status") in ("valid", "invalid"):
            query = query.filter_by(is_valid=call["status"] == "valid")
        rows, more = _page(query.order_by(Individual.gen_index.desc(), Individual.ind_index.desc(),
                                          Individual.id.desc()), call, 5 if view == "samples" else 2)
        if not rows:
            return "这项任务下未找到指定样本。"
        if latest:
            # Older rows are not ambiguous candidates when the requested position is "latest".
            more = False
        if len(rows) == 1 and not more and view != "samples":
            self.focus.sample = rows[0].id
        if view == "waveforms":
            if more or len(rows) != 1:
                return "该代包含多个个体，请指定追踪 ID 或个体编号。"
            row = rows[0]
            wave = db.query(Waveform).filter_by(task_id=task.id, individual_id=row.id).order_by(
                Waveform.id.desc()).first()
            return compact(dict(追踪ID=row.id, 已保存波形=_waves(wave) if wave else [],
                                口径="只统计入库曲线上的有限样点，降采样数据不代表原始精度。"))
        return compact(dict(样本=[_sample(task, row, detailed=view == "point") for row in rows], 还有下一页=more), 3900)

    def _magic(self, db, call, task=None):
        query = db.query(MagicRun)
        if task:
            query = query.filter_by(task_id=task.id)
        if "id" in call:
            query = query.filter_by(source_individual=call["id"])
        if "point" in call:
            query = query.filter_by(source_index=call["point"])
        if "display" in call:
            query = query.filter_by(display_no=call["display"])
        section = call.get("section")
        if section == "sample":
            if self.focus.sample is None or not task:
                return "请先指定一个 CST 点。"
            query = query.filter_by(source_individual=self.focus.sample)
        if section in ("translation", "standalone", "linked"):
            query = query.filter(MagicRun.detail["mode"].as_string() == section)
        if call.get("keyword"):
            query = query.filter(MagicRun.name.contains(call["keyword"], autoescape=True))
        if call.get("status") == "active":
            query = query.filter(MagicRun.status.in_(MAGIC_ACTIVE))
        elif call.get("status"):
            query = query.filter_by(status=call["status"])
        if call.get("run"):
            rid = self.focus.magic if call["run"] == "selected" else call["run"]
            query = query.filter_by(id=rid)
        rows, more = _page(query.order_by(MagicRun.created_at.desc(), MagicRun.ordinal, MagicRun.id), call)
        if len(rows) == 1 and not more:
            self.focus.magic = rows[0].id
        data = []
        for row in rows:
            detail = _object(row.detail)
            item = dict(编号=row.id, 名称=row.name, 来源=detail.get("mode") or row.origin,
                        状态=MAGIC_STATES.get(row.status, row.status), 任务=row.task_id,
                        时间线编号=row.display_no, CST点=row.source_index,
                        来源时间线编号=detail.get("source_no", row.source_index), 追踪ID=row.source_individual,
                        运行次数编号=row.attempt, 最近更新=_stamp(row.updated_at),
                        进度=detail.get("progress"), 观测数量=detail.get("counts"),
                        说明=text(detail.get("message"), 145))
            if len(rows) == 1 or section == "channels":
                catalog = _object(row.catalog)
                item["观测数量"] = catalog.get("counts") or item["观测数量"]
                item["求解记录"] = _select(_object(catalog.get("log")),
                                      ("complete", "requested_ns", "time_ns", "final_ns", "steps"))
                item["通道"] = [_select(c, ("id", "title", "label", "axis", "unit", "count", "quantity"))
                              for c in (catalog.get("channels") or [])[:30] if isinstance(c, dict)]
                item["文件诊断"] = (catalog.get("warnings") or [])[:4]
                item["建模核对"] = _select(_object(detail.get("review")), ("status", "warnings", "family", "checks"))
            data.append(item)
        if not rows:
            return "没有符合条件的 MAGIC 记录。"
        return ("MAGIC 仅用于对照。手动关联不证明同参数。未指定时域区间，不能推算均值、效率或代用 CST 起振时间。\n"
                + compact(dict(MAGIC记录=data, 还有下一页=more), 3850))
