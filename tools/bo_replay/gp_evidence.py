"""只核对第 11 项 run6 留下的表和缓存。无数据库、工程包或拟合依赖。"""

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import fmean


def require(test, message):
    if not test:
        raise ValueError(message)


def group(rows, field):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[field]].append(row)
    return grouped


def audit(root):
    """核查旧批次。缺日志、少表、缓存与结果不一致时停止。"""
    folder = root / "out_gp_db"
    report = json.loads((folder / "gp_summary.json").read_text(encoding="utf8"))
    tasks = {row["task"]: row for row in report["inputs"]}
    require(len(tasks) == len(report["inputs"]), "任务标识有重复")
    logs = []
    for tag in ("run5", "run6"):
        log = {}
        for line in (root / (tag + ".log")).read_text(encoding="utf8").splitlines():
            fields = line.split()
            if len(fields) < 5 or fields[3] != "缓存":
                continue
            name, _, count, _, label = fields[:5]
            require(name not in log and name in tasks and
                    int(count) == tasks[name]["points"], "日志记录与任务表不符")
            log[name] = label
        logs.append(log)
    prev, last = logs
    require(last == {k: row["cache"] for k, row in tasks.items()}, "末批缓存标签不符")
    require(set(prev) == {k for k in last if last[k] == "hit"}, "两批任务衔接不符")
    require(all(x in {"hit", "computed"} for x in [*prev.values(), *last.values()]),
            "未知的历史缓存标签")
    for name in ("points", "models", "versions", "outliers", "windows_table", "switches",
                 "domains", "cross_domain", "accuracy", "version_accuracy"):
        short = {"windows_table": "windows", "cross_domain": "cross"}.get(name, name)
        with (folder / f"gp_{short}.csv").open(encoding="utf-8-sig", newline="") as stream:
            counts = Counter(x["task"] for x in csv.DictReader(stream))
        require(counts == Counter(x["task"] for x in report[name]), f"{short} 表行数不符")
        require(set(counts) <= tasks.keys(), "明细表有未知任务")
    cached = {k: group(report[k], "task") for k in
              ("points", "models", "versions", "outliers", "windows_table", "switches")}
    for name in tasks:
        require(Path(name).name == name and name.isascii(), "缓存名无效")
        item = json.loads((folder / "cache" / f"{name}.json").read_text(encoding="utf8"))
        require("compute" not in item, "此复核只接受未带配置的历史缓存")
        for k, rows in cached.items():
            require(rows[name] == item["windows" if k == "windows_table" else k],
                    f"缓存与 {k} 明细不符")
    return report, {
        "before_run5": {k for k, label in prev.items() if label == "hit"},
        "new_run5": {k for k, label in prev.items() if label == "computed"},
        "new_run6": {k for k, label in last.items() if label == "computed"},
    }


def model_stats(rows):
    scored = [x for x in rows if x["predicted"] is not None and x["observed"] is not None]
    errors = [abs(x["predicted"] - x["observed"]) for x in scored]
    require(all(math.isclose(e, x["abs_error"], abs_tol=1e-9)
                for x, e in zip(scored, errors)), "绝对误差不符")
    require(len({x["unit"] for x in rows}) == 1, "不合并不同单位的误差")
    intervals = [x["covered"] for x in scored if x["covered"] is not None]
    tr = [x["training_count"] for x in scored]
    return {
        "unit": rows[0]["unit"], "rows": len(rows), "scored": len(scored),
        "scored_tasks": len(group(scored, "task")), "training_max": max(tr, default=None),
        "missing_prediction": sum(x["predicted"] is None for x in rows),
        "missing_observation": sum(x["observed"] is None for x in rows),
        "training_min": min(tr, default=None), "training_mean": round(fmean(tr), 3) if tr else None,
        "mae": round(fmean(errors), 8) if errors else None,
        "rmse": round(math.sqrt(fmean(e * e for e in errors)), 8) if errors else None,
        "covered": sum(intervals), "intervals": len(intervals),
    }


def key(row):
    return row["task"], row["point"], row["model"]


def compare(versions, models, repeats):
    tables = {v: {key(x): x for x in rows} for v, rows in group(versions, "version").items()}
    work = tables["worktree"]
    require(len(versions) == 3 * len(work) and set(tables) == {"worktree", "p0", "pre_p0"}
            and all(v.keys() == work.keys() for v in tables.values()), "三版本行未对齐")
    common = [k for k in work if all(v[k]["predicted"] is not None and
              v[k]["observed"] is not None for v in tables.values())]
    for k in common:
        require(len({(v[k]["observed"], v[k]["unit"]) for v in tables.values()}) == 1,
                "三版本参照不一致")
    active = {key(x): x for x in models}
    require(len(active) == len(models) and work.keys() <= active.keys(), "版本与模型表无法对齐")
    return {
        "slots_per_version": len(work), "paired": len(common),
        "paired_tasks": len({k[0] for k in common}),
        "paired_at_repeat": sum(k[:2] in repeats for k in common),
        "different_training_from_models": sum(work[k]["training_count"] !=
                                               active[k]["training_count"] for k in work),
        "identical_predictions": {v: sum(work[k]["predicted"] == tables[v][k]["predicted"]
                                         for k in common) for v in ("pre_p0", "p0")},
        "worktree": {m: model_stats(r) for m, r in group(work.values(), "model").items()},
    }


def windows(rows):
    def index(x):
        return x["task"], x["point"], x["metric"]

    by_window = group(rows, "window")
    user = {index(x): x for x in by_window["user"]}
    result = {}
    for label, data in by_window.items():
        require(len(data) == len(user) and {index(x) for x in data} == user.keys(),
                "窗口与用户窗未对齐")
        statuses = {(x["task"], x["point"], x["status"]) for x in data}
        require(len(statuses) == len({k[:2] for k in user}), "同一点状态冲突")
        result[label] = {
            "status_by_point": Counter(x[-1] for x in statuses),
            "steady_rows": sum(x["drift_verdict"] == "steady" for x in data),
            "changed_rows": sum(x["changed"] is True for x in data),
            "missing_frequency_field": sum(x["frequency"] is None for x in data),
        }
        for metric in ("功率", "频率"):
            pairs = [(x["mean"], user[index(x)]["mean"]) for x in data
                     if x["metric"].split()[0] == metric]
            values = [(a, b) for a, b in pairs if a is not None and b is not None]
            result[label][metric] = {"compared_means": len(values),
                                     "changed_means": sum(a != b for a, b in values)}
    return result


def switch_contrasts(rows):
    """每个任务单独做平衡二水平对比，不把同一验证点的 16 个格视作独立样本。"""
    factors = ("confidence", "power", "outlier", "window")
    contrasts = {}
    require(all(x["unit"] == "GHz" and x["outcome"] == "frequency_error" for x in rows),
            "历史开关结果不是单一频率指标")
    for data in group(rows, "task").values():
        require(len(data) == len({tuple(x[k] for k in factors) for x in data}) == 16,
                "开关格不全")
    for size in (1, 2):
        for terms in combinations(factors, size):
            values = [fmean(2 * x["mae"] * math.prod(1 if x[k] else -1 for k in terms)
                            for x in data) for data in group(rows, "task").values()]
            contrasts[" × ".join(terms)] = [round(a, 8) for a in sorted(values)]
    return contrasts


def summarize(root):
    s, batches = audit(root)
    live = {x["task"] for x in s["inputs"] if x["origin"] == "live_db"}
    fixtures = {x["task"] for x in s["inputs"] if x["origin"] == "fixture"}
    require(len(live) + len(fixtures) == len(s["inputs"]), "未知来源")

    def select(name, group_ids=live):
        return [x for x in s[name] if x["task"] in group_ids]

    def totals(ids):
        pts, mods = select("points", ids), select("models", ids)
        return {
            "tasks": len(ids), "points": len(pts),
            "with_curves_tasks": len({x["task"] for x in pts if x["curves"]}),
            "with_curves_points": sum(bool(x["curves"]) for x in pts),
            "positions": sum(len(x["positions"]) for x in select("inputs", ids)),
            "status": Counter(x["status"] for x in pts),
            "models": len(mods), "scored": sum(x["abs_error"] is not None for x in mods),
            "pred_missing": sum(x["predicted"] is None for x in mods),
            "obs_missing": sum(x["observed"] is None for x in mods),
            "covered": sum(x["covered"] is True for x in mods),
            "intervals": sum(x["covered"] is not None for x in mods),
            "outlier_rows": len(select("outliers", ids)),
            "switch_rows": len(select("switches", ids)),
            "window_rows": len(select("windows_table", ids)),
        }

    pts, mods, outs = select("points"), select("models"), select("outliers")
    repeats = {(x["task"], x["point"]) for x in pts if x["duplicates_of"] is not None}
    domains = select("domains")
    project = {r["task"]: r["project"] for r in domains}
    cross = [x for x in select("cross_domain") if x["holdout_error"] is not None]
    def contains_same_project(x):
        return any(y["points"] > 0 and project[y["task"]] == project[x["task"]]
                   for y in json.loads(x["pool_from"]))
    units = [v for k, v in s["unit_checks"].items() if k in live]
    switches, wins = select("switches"), select("windows_table")
    ready = Counter(x["tube"] for x in domains if any(
        v.get("slope_ready") for k, v in json.loads(x["trainable_alone"]).items()
        if k.startswith("objective:")))
    return {
        "objective_slope_ready": ready,
        "history": totals(live), "fixtures": totals(fixtures),
        "history_batches": {k: totals(v & live) for k, v in batches.items()},
        "fixture_batches": {k: len(v & fixtures) for k, v in batches.items()},
        "original_skipped_rows": len(s["skipped"]),
        "small_fixture_status": Counter(x["status"] for x in select("points", fixtures)
                                        if x["task"] == "fixture_small_sample"),
        "tubes": Counter(x["tube"] for x in domains), "projects": len(set(project.values())),
        "holdout_with_errors": len(cross),
        "holdout_includes_same_project": sum(contains_same_project(x) for x in cross),
        "unit_passed": sum(v["passed"] is True for v in units),
        "unit_verdicts": sum(v.get("verdicts_checked", 0) for v in units),
        "unit_disagreements": sum(v.get("verdicts_disagree", 0) for v in units),
        "unit_prediction_checks": sum(bool(v.get("prediction")) for v in units),
        "repeats": len(repeats),
        "scores_at_repeats": sum(key(x)[:2] in repeats and x["abs_error"] is not None for x in mods),
        "models": {m: model_stats(data) for m, data in group(mods, "model").items()},
        "versions": compare(select("versions"), mods, repeats),
        "signals": Counter(x["kind"] for x in outs),
        "not_admitted": Counter(x["cause"] for x in outs if not x["admitted"]),
        "drift": Counter(x["drift_verdict"] or "unknown" for x in outs),
        "switch_tasks": len(group(switches, "task")),
        "switch_scored_per_cell": sorted({x["scored"] for x in switches}),
        "switch_mae_contrasts_GHz": switch_contrasts(switches),
        "window_tasks": len(group(wins, "task")),
        "window_points": len({(x["task"], x["point"]) for x in wins}),
        "windows": windows(wins),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path, help="含 run5.log、run6.log 和 out_gp_db/ 的原批次目录")
    parser.add_argument("--check", type=Path, help="与已有聚合文件做逐字段比对")
    args = parser.parse_args()
    result = summarize(args.scratch)
    if args.check:
        require(json.loads(args.check.read_text(encoding="utf-8-sig")) == result, "聚合结果不一致")
        print("已通过原批次重算核对")
    else:
        print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))
