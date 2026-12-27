"""Compact evidence for the manual verification workflow.

A report is allowed to contain only measurements that can be traced to the
source record or to a known native MAGIC channel. It never adds BO samples.
"""
from __future__ import annotations

import json

import numpy as np

from . import magic_confirmation, magic_output, magic_report, magic_results

NO_SELECTION = "未手动选择 MAGIC 时间区间，未计算时域统计或局部场谱。"


def linked_candidate(task, point):
    """Manual associations preserve a copy of the readings, not a model identity."""
    cfg = task["config_json"]
    targets = cfg.get("targetsList") or []
    metrics = point.get("metrics_json") or {}
    env = cfg.get("env") or {}
    start = env.get("stableTime") if env.get("useStableTime", True) else None
    return {"index": point["gen_index"], "selection": "linked",
            "parameters": point.get("params_json") or {},
            "recorded_window_start_ns": start if type(start) in (float, int) and start >= 0 else None,
            "parameter_units": {p["name"]: p["unit"] for p in cfg.get("paramsList", []) if p.get("unit")},
            "readouts": [{**t, "value": metrics.get(t["name"]), "fluc_rel": metrics.get(t["name"]+"_fluc_rel")}
                         for t in targets if isinstance(t, dict) and isinstance(t.get("name"), str)]}


def summarize(deck, catalog, start, end, *, generated):
    """Calculate on demand only. The caller must supply both MAGIC endpoints."""
    magic_results.validate_window(start, end)
    result = {"readings": {}, "issues": [], "requested_window_ns": [start, end]}
    if not catalog["log"]["complete"]:
        result["issues"].append("日志不完整，保留原始通道，未生成指定窗口的汇总值。")
        return result
    # Whitelist native objects. An external SUFFIX is not enough to identify a
    # power surface or to infer the physics of an unrelated source.
    targets = {
        **magic_results.GENERATED_TARGETS,
        "inputpower": ("FIELD_POWER S.DA @LEFTPORT", "W"),
        "outputpower": ("FIELD_POWER S.DA @OUTPUT_PLANE", "W"),
        "inputvoltage": ("FIELD_INTEGRAL E.DL @LEFTPORT_LINE", "V"),
        "emissioncurrent": ("EMITTED ELECTRON CURRENT @SOLID_EMITTER", "A"),
    }
    modes = ("原始",) if generated else ("原始", "滤波")
    items = [c for c in catalog["channels"] if c["axis"] == "ns" and c["mode"] in modes
             and targets.get(c["key"].lower()) == (c["observable"].upper(), c["unit"])]
    grid = None
    table = None
    for item in items:
        key = item["key"].lower()
        if generated and key not in magic_output.FIELDS:
            continue
        if sum(c["key"].lower() == key for c in items) != 1:
            result["issues"].append("同名通道不唯一，未汇总 "+key)
            continue
        try:
            if item.get("source") == "TXT" and table is None:
                from .magic_store import local
                table = magic_results.magic_table.read_table(local(deck.parent/"Observe_Table.txt"))
            x, y = magic_results.select_trace(deck, item, start, end, table=table)
            if len(x) < 2 or not magic_results._coverage(x, start, end):
                result["issues"].append(item["label"]+" 未覆盖指定时间窗")
                continue
            if grid is not None and not np.array_equal(x, grid):
                result["issues"].append(item["label"]+" 与首个观测的采样时间不同，请单独查看")
                continue
            if grid is None:
                grid = x
                result.update(samples=len(x), actual_window_ns=[float(x[0]), float(x[-1])])
            info = magic_results.summary(x, y, "ns")
            reading = {"label": item["label"], "column": item["title"], "unit": item["unit"],
                       "mode": item["mode"], "mean": info["mean"], "min": info["min"], "max": info["max"]}
            if key in ("oute1", "oute2"):
                reading["peak"] = magic_output._peak(x, y)
            result["readings"][key] = reading
        except (ValueError, ArithmeticError, OSError) as exc:
            result["issues"].append(item["label"]+" 统计未完成 · "+str(exc)[:160])
    return result


def report(row, deck, catalog, *, status=None, code=None, mapping=None, left=None, right=None):
    data = row.detail
    candidate = data.get("candidate")
    generated = row.origin == "generated"
    if left is None and right is None:
        table = {"readings": {}, "requested_window_ns": None, "issues": [NO_SELECTION]}
    else:
        table = summarize(deck, catalog, left, right, generated=generated)
    source = magic_confirmation._input(mapping) if mapping else None
    if source:
        source["review"] = magic_results.review_with_results(source.get("review"), catalog)
    translated = data.get("mode") == "translation"
    origin = ("独立转译 · CST 工程存档参数" if translated else "固定程序生成" if generated else "外部手动关联，未核验模型一致性" if candidate else
              "外部独立观测，未关联 CST")
    identity = (f"MAGIC #{row.display_no} · 来源 CST #{data.get('source_no')}" if row.display_no else row.name)
    if row.display_no and not generated:
        identity += " · " + row.name
    native = magic_results.public_catalog(catalog)
    out = dict(workbench=True, status=status or row.status, task_id=data.get("source_task"),
               run_id=row.id, attempt=row.attempt, origin=row.origin, display_no=row.display_no,
               source_no=data.get("source_no"), mode=data.get("mode"), record_count=row.after_gen,
               message=f"{identity} · {origin} · 第 {row.attempt} 次", cst=candidate, input=source,
               project_revision=data.get("revision"), physical_equivalence_verified=False,
               note=("按 CST 存档参数独立转译，未执行 CST 求解或优化。仅报告 MAGIC 原生观测。" if translated else
                     magic_confirmation.NOTE if candidate else "此文件只报告 MAGIC 原生观测，未认定其对应任何 CST 设计点。"),
               native=native,
               magic=dict(launched=generated, log=catalog["log"], table=table,
                          returncode=data.get("exit_code") if code is None else code,
                           issues=list(dict.fromkeys([*native["warnings"], *table.get("issues", [])]))))
    return out


def documents(data):
    return {"comparison.html": magic_report.html(data),
            "report.json": json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf8")}


def worksheets(book, rows):
    """Task exports have no manual MAGIC window. Ignore old automatic summaries."""
    overview, readings = [], []
    for row in rows:
        d = row.detail
        num = row.display_no
        cst = d.get("candidate") or {}
        overview.append((num, d.get("source_no"), row.source_index,
                         "生成" if row.origin == "generated" else "手动关联",
                         magic_report.STATUS.get(row.status, row.status), row.attempt))
        for field in cst.get("readouts", []):
            readings.append((num, "CST", magic_report._label(field), field.get("value"),
                             field.get("extractMethod"), field.get("path")))
        if row.catalog:
            readings.append((num, "MAGIC", row.name, None, "未选区间", "请在 MAGIC 工作台选区后下载报告"))
    details = [(r.display_no, r.id, (r.detail.get("log") or {}).get("em_run_ns"),
                (r.detail.get("candidate") or {}).get("recorded_window_start_ns"),
                r.detail.get("message")) for r in rows]
    sections = [
        ("MAGIC 复核记录 · 独立于优化评分与训练",
         ("复核显示号", "CST 显示号", "CST 原始点序号", "来源", "状态", "尝试次数"), overview),
        ("日志和参考时间", ("复核显示号", "记录编号", "仿真时长 (ns)", "CST 参考起点 (ns)", "说明"), details),
        ("CST 历史读数及 MAGIC 记录",
         ("复核显示号", "求解器", "观测量", "读数", "提取方式", "路径或原生通道"), readings),
        ("口径说明", ("序号", "说明"), [(1, NO_SELECTION), (2, "CST 统计起点仅供参考，不用于截断 MAGIC 曲线。"),
                                     (3, "手动关联仅记录用户选择，未自动验证模型或工况一致。")])
    ]
    magic_report.write_sections(book, "MAGIC复核记录", sections)
