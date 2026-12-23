"""P1 与离线 P2 的报告汇总索引。

只读 `docs/bo_replay` 下已交付的证据文件，**重算**分母，再把报告里引用的数字
与它们逐项对照。不跑求解器、不读原库、不写除输出文件以外的任何地方。

命令行（仓库根目录）：

    python -X utf8 tools/bo_replay/report_index.py                 # 写 docs/bo_replay/report_index.json
    python -X utf8 tools/bo_replay/report_index.py --check         # 只核对已有索引，不写
    python -X utf8 tools/bo_replay/report_index.py --out <目录>     # 换输出位置

退出码 0 表示全部核对通过，1 表示索引漂移、核对失败或断链，2 表示缺料或索引不可读。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

DELIVERY = "docs/bo_replay"
REPORTS = ("SEARCH_REPORT.md", "GP_WINDOW.md", "STATE_REPORT.md", "README.md", "UNIFIED_REPORT.md")

# 每份证据在索引里的身份。`kind` 决定用哪个提取器。
SOURCES = (
    {"path": "out_search/search_summary.json", "role": "搜索回放主结果（38 份存档）", "kind": "search"},
    {"path": "out_search_versions/search_summary.json", "role": "搜索回放补查（两条任务）", "kind": "search"},
    {"path": "out_search/search_decisions.csv", "role": "主结果决策明细（独立重算分母）", "kind": "decisions"},
    {"path": "out_search_versions/search_decisions.csv", "role": "补查决策明细（独立重算分母）", "kind": "decisions"},
    {"path": "out_gp/gp_evidence.json", "role": "GP 精度与窗口汇总（去标识）", "kind": "gp"},
    {"path": "out_state/state_evidence.json", "role": "复用与续跑一致性汇总（去标识）", "kind": "state"},
    {"path": "out/summary.json", "role": "单条存档回放", "kind": "replay"},
    {"path": "out_archives/summary.json", "role": "38 份存档回放（按任务分组）", "kind": "replay"},
    {"path": "out_archives_projects/summary.json", "role": "同上（按工程分组去重）", "kind": "replay"},
    {"path": "out_fixture/summary.json", "role": "合成夹具回放", "kind": "replay"},
    {"path": "out_fixture_db/summary.json", "role": "最小库回放（版本对照与无泄漏）", "kind": "replay"},
    {"path": "base_freeze.json", "role": "P0 底本冻结状态", "kind": "freeze"},
    *({"path": name, "role": "报告正文与相对链接", "kind": "report"} for name in REPORTS),
)

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def source_digest(path: Path) -> dict:
    # 同一份文本在 Windows 和 Linux 检出时可能有不同换行，其余空格、内容仍参与核对。
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return {"bytes_lf": len(data), "sha256_lf": hashlib.sha256(data).hexdigest()}


def _invalid_number(value):
    raise ValueError("JSON 含非标准数值 " + value)


def read_json(path: Path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle, parse_constant=_invalid_number)


def read_csv_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


# --------------------------------------------------------------------------- 提取器


def search_numbers(payload: dict) -> dict:
    totals = payload.get("totals") or {}
    decisions = totals.get("decisions") or {}
    out = {
        "trajectories": totals.get("trajectories"),
        "points": totals.get("points"),
        "measured": totals.get("measured"),
        "scored": totals.get("scored"),
        "feasible": totals.get("feasible"),
        "budget_total": totals.get("budget_total"),
        "censored": totals.get("censored"),
        "no_feasible": totals.get("no_feasible"),
        "decision_rows": decisions.get("rows"),
        "decision_usable": decisions.get("usable"),
        "decision_attributable": decisions.get("attributable"),
        "decision_hit_grid": decisions.get("record_hit_grid"),
        "decision_hit_loose": decisions.get("record_hit_loose"),
        "decision_recorded_in_pool": decisions.get("recorded_in_pool"),
        "decision_pool_rows": decisions.get("pool_rows"),
        "decision_final_pool_rows": decisions.get("final_pool_rows"),
        "decision_recorded_in_final_pool": decisions.get("recorded_in_final_pool"),
        "pairs_rows": (totals.get("pairs") or {}).get("rows"),
        "pairs_matched": (totals.get("pairs") or {}).get("matched"),
        "perturbations": totals.get("perturbations"),
        "repair_comparisons": totals.get("repair_comparisons"),
        "switch_rows": (totals.get("switch_table") or {}).get("rows"),
        "switch_changed": (totals.get("switch_table") or {}).get("changed"),
        "switch_evidence": totals.get("switch_table"),
        "leak_rows": (totals.get("leak") or {}).get("rows"),
        "leak_identical": (totals.get("leak") or {}).get("identical"),
        "leak_label_matches": (totals.get("leak") or {}).get("label_matches"),
        "strict_checked": (totals.get("leak") or {}).get("strict_checked"),
        "unit_invariance_passed": (totals.get("unit_invariance") or {}).get("passed"),
        "unit_invariance_total": (totals.get("unit_invariance") or {}).get("total"),
        "rescore": totals.get("rescore"),
    }
    if "points" in payload and "summaries" in payload:
        groups = {}
        for point in payload["points"]:
            groups.setdefault(point["task"], []).append(point)
        by_task = {row["task"]: row for row in payload["summaries"]}
        events = mismatches = stopped_without_event = 0
        attempts, effective = [], []
        for task, points in groups.items():
            summary = by_task.get(task, {})
            first = next((i for i, row in enumerate(points, 1) if row["feasible_recorded"]), None)
            measured = sum(row["measured"] for row in points[:first]) if first else None
            if first:
                events += 1
                attempts.append(first)
                effective.append(measured)
            elif summary.get("completion_status") == "stopped":
                stopped_without_event += 1
            if (summary.get("attempts_to_first_feasible"), summary.get("effective_to_first_feasible"),
                    summary.get("censored")) != (first, measured, first is None):
                mismatches += 1
        out["first_event"] = {"trajectories": len(groups), "observed": events,
                              "censored": len(groups) - events, "stopped_without_event": stopped_without_event,
                              "attempts": sorted(attempts), "effective": sorted(effective),
                              "summary_mismatches": mismatches + len(set(by_task) - set(groups))}
    comparison = {}
    for key, node in (payload.get("version_comparison") or {}).items():
        comparison[key] = {
            "points": node.get("points"),
            "same_label": node.get("same_label"),
            "record_hit_grid": node.get("record_hit_grid"),
            "differences": len(node.get("differences") or []),
        }
    out["version_comparison"] = comparison
    # 每条轨迹的假定种子：只数形状，不记任务号。
    seeds = {}
    for node in (payload.get("reconstruction") or {}).values():
        assumed = ((node or {}).get("reconstruction") or {}).get("assumed") or {}
        mark = assumed.get("seed_source") or ("archived" if assumed.get("seed_archived") else "assumed")
        key = "%s/%s" % (assumed.get("seed"), mark)
        seeds[key] = seeds.get(key, 0) + 1
    out["reconstruction_seeds"] = dict(sorted(seeds.items()))
    return out


def decision_numbers(rows: list) -> dict:
    """按 (任务, 点号) 去重的真实分母，不从汇总里抄。"""
    keys = {(row.get("task"), row.get("point")) for row in rows}
    versions = {row.get("version") for row in rows}
    tasks = {row[0] for row in keys}
    return {
        "rows": len(rows),
        "positions": len(keys),
        "tasks": len(tasks),
        "versions": len(versions),
        "hit_grid": sum(int(row.get("hit_grid") or 0) for row in rows),
        "hit_loose": sum(int(row.get("hit_loose") or 0) for row in rows),
        "recorded_in_pool": sum(int(row.get("recorded_in_pool") or 0) for row in rows),
        "row_keys": {(row.get("task"), row.get("point"), row.get("version")): row for row in rows},
    }


def gp_numbers(payload: dict) -> dict:
    def slim(node):
        return {key: node.get(key) for key in
                ("tasks", "points", "positions", "models", "scored", "intervals", "covered",
                 "pred_missing", "obs_missing", "switch_rows", "window_rows", "status")}
    out = {"history": slim(payload.get("history") or {}),
           "fixtures": slim(payload.get("fixtures") or {})}
    out["history_batches"] = {name: slim(node) for name, node in (payload.get("history_batches") or {}).items()}
    out["signals"] = payload.get("signals")
    out["not_admitted"] = payload.get("not_admitted")
    out["tubes"] = payload.get("tubes")
    out["projects"] = payload.get("projects")
    out["objective_slope_ready"] = payload.get("objective_slope_ready")
    out["unit_passed"] = payload.get("unit_passed")
    out["unit_verdicts"] = payload.get("unit_verdicts")
    out["unit_disagreements"] = payload.get("unit_disagreements")
    out["unit_prediction_checks"] = payload.get("unit_prediction_checks")
    out["holdout_with_errors"] = payload.get("holdout_with_errors")
    out["holdout_includes_same_project"] = payload.get("holdout_includes_same_project")
    out["repeats"] = payload.get("repeats")
    out["scores_at_repeats"] = payload.get("scores_at_repeats")
    out["window_tasks"] = payload.get("window_tasks")
    out["window_points"] = payload.get("window_points")
    out["switch_tasks"] = payload.get("switch_tasks")
    out["switch_scored_per_cell"] = payload.get("switch_scored_per_cell")
    out["original_skipped_rows"] = payload.get("original_skipped_rows")
    versions = payload.get("versions") or {}
    out["versions"] = {key: versions.get(key) for key in
                       ("slots_per_version", "paired_tasks", "paired", "paired_at_repeat",
                        "different_training_from_models", "identical_predictions")}
    models = {}
    for name, node in (payload.get("models") or {}).items():
        models[name] = {key: node.get(key) for key in
                        ("rows", "scored", "covered", "mae", "rmse", "unit",
                         "missing_prediction", "missing_observation", "scored_tasks",
                         "training_min", "training_mean", "training_max")}
    out["models"] = models
    return out


def state_numbers(payload: dict) -> dict:
    out = {
        "seed": payload.get("seed"),
        "cband": payload.get("cband"),
        "history": payload.get("history"),
        "identity_gate": payload.get("identity_gate"),
        "inherit": payload.get("inherit"),
        "switch": [{"case": row.get("case"), "candidates": row.get("candidates"),
                    "budget_total": row.get("budget_total")} for row in (payload.get("switch") or [])],
        "fixtures": len(payload.get("fixtures") or {}),
        "continuation": [
            {"engine": row.get("engine"), "label": row.get("label"), "n": row.get("n"),
             "extends": row.get("extends"), "equal_records": row.get("equal_records"),
             "first_design_difference": row.get("first_design_difference"),
             "same_fields": row.get("same_fields"),
             "oneshot_records": (row.get("oneshot") or {}).get("records"),
             "split_records": (row.get("split") or {}).get("records")}
            for row in (payload.get("continuation") or [])],
    }
    return out


def replay_numbers(payload: dict) -> dict:
    return {"totals": payload.get("totals"), "group_by": payload.get("group_by"),
            "trajectories_inputs": len(payload.get("inputs") or []),
            "compare": payload.get("compare"), "leak_check": payload.get("leak_check")}


def freeze_numbers(payload: dict) -> dict:
    states = {}
    files = payload.get("files")
    if isinstance(files, dict):
        items = files.values()
    else:
        items = files or []
    for node in items:
        state = node.get("state") if isinstance(node, dict) else None
        states[state] = states.get(state, 0) + 1
    return {"files": dict(sorted((str(k), v) for k, v in states.items())),
            "pre_p0": payload.get("pre_p0"), "p0": payload.get("p0")}


EXTRACTORS = {"search": search_numbers, "decisions": decision_numbers, "gp": gp_numbers,
              "state": state_numbers, "replay": replay_numbers, "freeze": freeze_numbers}


# --------------------------------------------------------------------------- 汇总


def build(root: Path, delivery: str = DELIVERY) -> dict:
    base = root / delivery
    sources, values, missing = [], {}, []
    for spec in SOURCES:
        path = base / spec["path"]
        entry = dict(spec)
        entry["path"] = spec["path"]
        if path.is_file():
            entry.update(present=True, **source_digest(path))
            try:
                if spec["kind"] != "report":
                    values[spec["path"]] = EXTRACTORS[spec["kind"]](
                        read_json(path) if spec["path"].endswith(".json") else read_csv_rows(path))
            except (ValueError, KeyError, TypeError) as error:
                entry.update(present=True, error=str(error))
                missing.append(spec["path"])
        else:
            entry.update(present=False)
            missing.append(spec["path"])
        sources.append(entry)

    decisions = {"out_search/search_decisions.csv": values.get("out_search/search_decisions.csv"),
                 "out_search_versions/search_decisions.csv": values.get("out_search_versions/search_decisions.csv")}
    merged = merge_decisions(decisions)

    index = {
        "generated_by": "tools/bo_replay/report_index.py",
        "delivery": delivery,
        "sources": sources,
        "missing_sources": missing,
        "decisions": merged,
        "denominators": {"search_main": values.get("out_search/search_summary.json"),
                         "search_versions": values.get("out_search_versions/search_summary.json"),
                         "gp": values.get("out_gp/gp_evidence.json"),
                         "state": values.get("out_state/state_evidence.json"),
                         "replay": {name: values.get(name) for name in
                                    ("out/summary.json", "out_archives/summary.json",
                                     "out_archives_projects/summary.json", "out_fixture/summary.json",
                                     "out_fixture_db/summary.json")},
                         "freeze": values.get("base_freeze.json")},
        "checks": run_checks(base, values, merged, decisions),
        "links": report_links(base),
        "pending": PENDING,
    }
    index["summary"] = summarize(index)
    return index


def merge_decisions(decisions: dict) -> dict:
    """两批决策明细按 (任务, 点号) 去重，并按 (任务, 点号, 版本) 逐列比对重叠部分。"""
    per_batch = {}
    for name, numbers in decisions.items():
        if not numbers:
            continue
        by_pair = {}
        for (task, point, version), row in numbers["row_keys"].items():
            by_pair.setdefault((task, point), {})[version] = row
        per_batch[name] = by_pair

    union = {}
    for by_pair in per_batch.values():
        for pair in by_pair:
            union[pair] = union.get(pair, 0) + 1
    shared = {pair: [by_pair[pair] for by_pair in per_batch.values() if pair in by_pair]
              for pair, count in union.items() if count > 1}
    overlap_rows, differing_rows = 0, 0
    for rows in shared.values():
        versions = set.intersection(*[set(entry) for entry in rows])
        for version in sorted(versions):
            picked = [entry[version] for entry in rows if version in entry]
            columns = set.intersection(*[set(row) for row in picked])
            overlap_rows += 1
            if len({tuple((column, row.get(column)) for column in sorted(columns)) for row in picked}) > 1:
                differing_rows += 1
    out = {}
    for name, by_pair in per_batch.items():
        numbers = decisions[name]
        out[name] = {"rows": numbers["rows"], "positions": numbers["positions"],
                     "tasks": numbers["tasks"], "versions": numbers["versions"],
                     "hit_grid": numbers["hit_grid"], "hit_loose": numbers["hit_loose"],
                     "recorded_in_pool": numbers["recorded_in_pool"]}
    return {
        "batches": out,
        "union_positions": len(union),
        "union_tasks": len({pair[0] for pair in union}),
        "overlap_positions": len(shared),
        "overlap_rows": overlap_rows,
        "overlap_differing_rows": differing_rows,
        "overlap_identical": differing_rows == 0,
    }


def run_checks(base: Path, values: dict, merged: dict, decisions: dict) -> list:
    checks = []

    def check(name, actual, expected):
        checks.append({"name": name, "ok": actual == expected, "actual": actual, "expected": expected})

    main_csv = decisions.get("out_search/search_decisions.csv")
    extra_csv = decisions.get("out_search_versions/search_decisions.csv")
    main_summary = values.get("out_search/search_summary.json") or {}
    extra_summary = values.get("out_search_versions/search_summary.json") or {}
    for label, summary in (("主批", main_summary), ("补查", extra_summary)):
        event = summary.get("first_event")
        if event:
            check(label + "首事件轨迹分母", event["trajectories"], summary["trajectories"])
            check(label + "首事件删失数", event["censored"], summary["censored"])
            check(label + "首事件尝试、有效评估与删失标志不符的轨迹数", event["summary_mismatches"], 0)
    if main_csv and main_summary:
        check("主批决策行数＝明细行数", main_summary.get("decision_rows"), main_csv["rows"])
        check("主批命中数由明细重算", main_summary.get("decision_hit_grid"), main_csv["hit_grid"])
        check("主批宽松命中由明细重算", main_summary.get("decision_hit_loose"), main_csv["hit_loose"])
        check("主批入池数由明细重算", main_summary.get("decision_recorded_in_pool"), main_csv["recorded_in_pool"])
        check("主批每个位置都评了全部版本", main_csv["rows"], main_csv["positions"] * main_csv["versions"])
    if extra_csv and extra_summary:
        check("补查决策行数＝明细行数", extra_summary.get("decision_rows"), extra_csv["rows"])
        check("补查命中数由明细重算", extra_summary.get("decision_hit_grid"), extra_csv["hit_grid"])
        check("补查入池数由明细重算", extra_summary.get("decision_recorded_in_pool"),
              extra_csv["recorded_in_pool"])
        check("补查每个位置都评了全部版本", extra_csv["rows"], extra_csv["positions"] * extra_csv["versions"])
    if merged:
        check("两批去重后的位置数＝主批＋补查－重叠",
              merged["union_positions"],
              sum(entry["positions"] for entry in merged["batches"].values()) - merged["overlap_positions"])
        check("重叠部分逐列相同", merged["overlap_identical"], True)

    gp = values.get("out_gp/gp_evidence.json") or {}
    history = gp.get("history") or {}
    batches = gp.get("history_batches") or {}
    if history and batches:
        for field in ("tasks", "points", "positions", "models", "scored", "switch_rows", "window_rows"):
            check("GP 历史%s＝各批之和" % field, history.get(field),
                  sum((node or {}).get(field) or 0 for node in batches.values()))
        status = history.get("status") or {}
        if status:
            check("GP 历史状态分类之和＝点数", history.get("points"), sum(status.values()))
        fixtures = gp.get("fixtures") or {}
        before = batches.get("before_run5") or {}
        check("GP 开关行只来自带开关的那一批", history.get("switch_rows"), before.get("switch_rows"))
        check("GP 窗口行只来自带窗口的那一批", history.get("window_rows"), before.get("window_rows"))
        for label, node in (("历史", history), ("夹具", fixtures)):
            check("GP %s：抽样位置不多于点" % label, (node.get("positions") or 0) <= (node.get("points") or 0), True)
            check("GP %s：可计误差行不多于模型行" % label, (node.get("scored") or 0) <= (node.get("models") or 0), True)
            check("GP %s：区间覆盖不多于可计误差行" % label, (node.get("covered") or 0) <= (node.get("scored") or 0), True)
    state = values.get("out_state/state_evidence.json") or {}
    history_state = state.get("history") or {}
    if history_state.get("denominators"):
        node = history_state["denominators"]
        check("复用候选比例＝候选/观测",
              round(history_state.get("reuse_rate") or 0, 6),
              round(node["candidates"] / node["observations"], 6))
        check("复用排除数＝重复＋失败",
              node.get("excluded"), (history_state.get("causes") or {}).get("duplicate", 0)
              + (history_state.get("causes") or {}).get("failed", 0))
    for row in state.get("continuation") or []:
        check("追加对照「%s」逐位置一致数＝设计向量一致数" % row.get("label"),
              (row.get("same_fields") or {}).get("x"), row.get("equal_records"))

    archives = (values.get("out_archives/summary.json") or {}).get("totals") or {}
    if archives:
        check("存档回放：可行点不多于有读数的点", archives["feasible"] <= archives["measured"], True)
        check("存档回放：有读数的点不多于尝试数", archives["measured"] <= archives["attempts"], True)
        if main_summary:
            check("搜索回放与轨迹回放的点数一致", main_summary.get("points"), archives.get("attempts"))
            check("搜索回放与轨迹回放的预算一致", main_summary.get("budget_total"), archives.get("budget"))
            check("搜索回放与轨迹回放的可行点数一致", main_summary.get("feasible"), archives.get("feasible"))
    fixture_db = (values.get("out_fixture_db/summary.json") or {}).get("leak_check") or {}
    if fixture_db:
        check("最小库无泄漏检查通过", fixture_db.get("passed"), True)

    for name, pattern in (("SEARCH_REPORT.md", r"45 个位置"),
                          ("GP_WINDOW.md", r"3,052"),
                          ("STATE_REPORT.md", r"266/288")):
        path = base / name
        if path.is_file():
            check("%s 引用的分母与索引一致" % name, bool(re.search(pattern, path.read_text(encoding="utf-8"))), True)
    return checks


def report_links(base: Path) -> dict:
    """报告里的相对链接是否指得到实物。"""
    links, broken = [], []
    for name in REPORTS:
        path = base / name
        if not path.is_file():
            continue
        for target in LINK_RE.findall(path.read_text(encoding="utf-8")):
            target = target.split("#")[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (path.parent / target).exists()
            links.append({"report": name, "target": target, "resolved": resolved})
            if not resolved:
                broken.append("%s → %s" % (name, target))
    return {"checked": len(links), "broken": broken, "rows": links}


def summarize(index: dict) -> dict:
    checks = index["checks"]
    failed = [row["name"] for row in checks if not row["ok"]]
    return {"checks": len(checks), "failed": len(failed), "failed_names": failed,
            "missing_sources": len(index["missing_sources"]),
            "broken_links": len(index["links"]["broken"])}


PENDING = [
    "本索引仅核对已交付的离线证据，整包回归与各阶段执行情况见单独的终验记录",
    "通用 replay.py --db 只核过合成夹具，缺少指定的 10 腔两任务原库",
    "搜索和 GP 沿用历史批次。状态筛选用只读事务取数，路径分组仅为对照。索引只读交付证据。",
]


def problems(index: dict) -> list[str]:
    failures = ["缺料或不可读 " + name for name in index["missing_sources"]]
    failures.extend("断链 " + item for item in index["links"]["broken"])
    failures.extend("核对未通过 " + item for item in index["summary"]["failed_names"])
    return failures


def differences(previous: dict, current: dict) -> list[str]:
    result = []
    for key in sorted(previous.keys() | current.keys()):
        if key in previous and key in current and previous[key] == current[key]:
            continue
        field = {"sources": "path", "checks": "name"}.get(key)
        if field and isinstance(previous.get(key), list):
            before = {item[field]: item for item in previous[key] if isinstance(item, dict) and field in item}
            names = [item[field] for item in current[key] if item != before.get(item[field])]
            if names:
                result.append(key + " 不一致 " + "、".join(names))
                continue
        result.append(key + " 不一致")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="离线报告汇总索引")
    parser.add_argument("--root", default=None, help="仓库根目录，缺省按本文件位置推")
    parser.add_argument("--out", default=None, help="输出文件，缺省 docs/bo_replay/report_index.json")
    parser.add_argument("--check", action="store_true", help="只核对已有索引，不写")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    index = build(root)
    target = Path(args.out) if args.out else root / DELIVERY / "report_index.json"
    failures = problems(index)
    result = 2 if index["missing_sources"] else int(bool(failures))
    for problem in failures:
        print(problem)
    if args.check:
        try:
            previous = read_json(target)
            if not isinstance(previous, dict):
                raise ValueError("根节点必须是对象")
        except (OSError, ValueError) as error:
            print("缺少或无法读取索引", error)
            return 2
        changed = differences(previous, index)
        for item in changed:
            print(item)
        if not changed and not failures:
            print("索引一致，核对全部通过")
        return result or int(bool(changed))
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(index, handle, ensure_ascii=False, allow_nan=False, indent=1, sort_keys=True)
        handle.write("\n")
    summary = index["summary"]
    print("写出 %s" % (target.relative_to(root) if root in target.parents else target))
    print("核对 %d 项，未通过 %d 项；缺料 %d 份；断链 %d 条" %
          (summary["checks"], summary["failed"], summary["missing_sources"], summary["broken_links"]))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
