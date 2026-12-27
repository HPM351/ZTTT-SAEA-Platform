"""离线回放入口：读存档或库，写出逐点轨迹、分组结果、单位清单和版本标识。

用法（在仓库根目录，只读输入，只写 --out）：

    python tools/bo_replay/replay.py --fixture
    python tools/bo_replay/replay.py --fixture-db --compare pre_p0,p0 --leak-check
    python tools/bo_replay/replay.py --archive-root backups/bo_runs --task <任务编号>
    python tools/bo_replay/replay.py --db <库路径>

产出（默认写 docs/bo_replay/out，可用 --out 改）：
    points.csv    逐点轨迹，列见 trajectory.POINT_COLUMNS
    groups.csv    分组结果，列见 trajectory.GROUP_COLUMNS；--group 选 task/project/design/time
    compare.csv   --compare 时逐点两个版本的 GP 预测
    summary.json  版本标识、输入摘要（含 SHA-256）、计数、单位清单、无泄漏检查结果

不启动求解器、不调外部模型、不写活库。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.bo_replay import fixture_db, trajectory as tr      # noqa: E402
from tools.bo_replay import versions                          # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "mini_bo_runs"
DEFAULT_OUT = Path(__file__).resolve().parents[2] / "docs" / "bo_replay" / "out"


def collect(args) -> tuple[list[dict], object]:
    """读输入。返回值第二项是需要关闭的库连接（没有就是 None）。"""
    if args.fixture:
        return tr.load_archive_root(FIXTURES), None
    if args.fixture_db:
        holder = Path(tempfile.mkdtemp(prefix="bo_replay_fixture_db_"))
        path, connection = fixture_db.write_database(holder / "fixture.db")
        return tr.load_db(path), connection
    if args.db:
        return tr.load_db(Path(args.db)), None
    return tr.load_archive_root(Path(args.archive_root), args.task), None


def prepare(trajectories: list[dict], decimals: int = 6, scope: str = "task") -> dict:
    """去重加前缀派生列。去重按 scope 决定作用域，逐点派生列只使用前缀。"""
    repeats = tr.dedupe_trajectories(trajectories, decimals, scope)
    for traj in trajectories:
        tr.annotate(traj["points"], traj["objective"], tr.declared_direction(traj))
    return {"points": sum(len(traj["points"]) for traj in trajectories), "duplicates": repeats,
            "dedupe_scope": scope, "trajectories": len(trajectories)}


def point_rows(trajectories: list[dict]) -> list[dict]:
    return [point for traj in trajectories for point in traj["points"]]


def totals(trajectories: list[dict]) -> dict:
    """逐任务计数后汇总。first_feasible 取各任务里最早的那个点号，都没有就是 None。"""
    rows = [tr.accounting(traj["points"]) for traj in trajectories]
    keys = ("attempts", "measured", "scored", "feasible", "duplicates", "solve_error",
            "interrupted", "unavailable", "seconds_total")
    summary = {key: round(sum(row[key] for row in rows), 3) for key in keys}
    firsts = [row["first_feasible"] for row in rows if row["first_feasible"] is not None]
    summary["first_feasible"] = min(firsts) if firsts else None
    summary["no_feasible"] = not firsts
    summary["budget"] = sum(int(traj["budget"] or 0) for traj in trajectories)
    summary["trajectories"] = len(trajectories)
    return summary


def gp_prefix(traj: dict, module) -> list[dict]:
    """逐点用该点之前的测量拟合 GP 并预测该点。前缀之外的一律不看。"""
    config = traj.get("config")
    if not config:
        return []
    coords = {point["point"]: tr.normalized_coords(config, point["variables"], point)
              for point in traj["points"]}
    rows = []
    for position, point in enumerate(traj["points"]):
        before = [earlier for earlier in traj["points"][:position]
                  if earlier["scored"] and earlier["objective"] is not None
                  and coords.get(earlier["point"])]
        prediction = None
        if coords.get(point["point"]) and len(before) >= 2:
            model = module.gp([coords[item["point"]] for item in before],
                              [item["objective"] for item in before])
            prediction = float(model.predict([coords[point["point"]]])[0])
        rows.append({"task": traj["task"], "point": point["point"], "trained_on": len(before),
                     "predicted": prediction})
    return rows


def compare(trajectories: list[dict], labels: list[str], root: Path) -> tuple[list[dict], dict]:
    """同一批前缀在两个版本下重算，逐点对照。"""
    rows, summary = [], {}
    for label in labels:
        module = versions.bo_module(label, root)
        for traj in trajectories:
            for row in gp_prefix(traj, module):
                rows.append({"task": row["task"], "point": row["point"], "version": label,
                             "trained_on": row["trained_on"],
                             "predicted": "" if row["predicted"] is None else round(row["predicted"], 9)})
    diffs = {}
    for first, second in zip(labels, labels[1:]):
        by_point = {(row["task"], row["point"]): row for row in rows if row["version"] == first}
        worst, count = 0.0, 0
        for row in [item for item in rows if item["version"] == second]:
            other = by_point.get((row["task"], row["point"]))
            if not other or other["predicted"] == "" or row["predicted"] == "":
                continue
            worst = max(worst, abs(float(other["predicted"]) - float(row["predicted"])))
            count += 1
        diffs[f"{first}->{second}"] = {"points": count, "max_abs_diff": round(worst, 9)}
    return rows, diffs


def leak_check(trajectories: list[dict], label: str, root: Path) -> dict:
    """把轨迹截断到前 k 点重算，前 k 点的预测必须一模一样：改了未来不能影响过去。"""
    module = versions.bo_module(label, root)
    worst, checked = 0.0, 0
    for traj in trajectories:
        if not traj.get("config"):
            continue
        full = {(row["task"], row["point"]): row["predicted"] for row in gp_prefix(traj, module)}
        for cut in range(1, len(traj["points"])):
            head = {"task": traj["task"], "config": traj["config"],
                    "points": traj["points"][:cut]}
            for row in gp_prefix(head, module):
                other = full.get((row["task"], row["point"]))
                if other is None or row["predicted"] is None or other is None:
                    continue
                worst = max(worst, abs(other - row["predicted"]))
                checked += 1
    return {"version": label, "comparisons": checked, "max_abs_diff": round(worst, 12),
            "passed": checked > 0 and worst == 0.0}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", action="store_true", help="跑 tools/bo_replay/fixtures 里的小样例")
    source.add_argument("--fixture-db", action="store_true", help="跑 fixture_db 生成的最小库样例")
    source.add_argument("--archive-root", help="bo_runs 目录")
    source.add_argument("--db", help="SQLite 库路径")
    parser.add_argument("--task", help="只取归档目录下的这一个任务")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录")
    parser.add_argument("--group", default="task", choices=["task", "project", "design", "time"],
                        help="分组方式")
    parser.add_argument("--dedupe-scope", default="task", choices=["task", "project", "all"],
                        help="去重作用域：任务内、同工程内或全局")
    parser.add_argument("--compare", help="逗号分隔的版本标签，如 pre_p0,p0")
    parser.add_argument("--leak-check", action="store_true", help="检查前缀重算不受未来点影响")
    parser.add_argument("--repo", default=str(versions.REPO), help="取旧版源码的 Git 仓库")
    parser.add_argument("--decimals", type=int, default=6, help="按设计去重时保留的小数位")
    args = parser.parse_args()

    trajectories, connection = collect(args)
    try:
        if not trajectories:
            print("没有读到任何轨迹", file=sys.stderr)
            return 2
        return _run(args, trajectories)
    finally:
        if connection is not None:
            connection.close()


def _run(args, trajectories: list[dict]) -> int:
    prepared = prepare(trajectories, args.decimals, args.dedupe_scope)
    out = Path(args.out)
    tr.write_csv(out / "points.csv", point_rows(trajectories), tr.POINT_COLUMNS)
    tr.write_csv(out / "groups.csv", tr.groups(trajectories, args.group), tr.GROUP_COLUMNS)

    summary = {
        "generated_by": "tools/bo_replay/replay.py",
        "group_by": args.group,
        "versions": versions.describe(Path(args.repo)),
        "inputs": [{"task": traj["task"], "origin": traj["origin"], "path": traj["path"],
                    "digest": traj["digest"], "digest_method": traj.get("digest_method"),
                    "objective_mode": tr.declared_direction(traj), "kind": traj["kind"], "status": traj["status"],
                    "version": traj["version"], "project": traj["project"],
                    "points": len(traj["points"]), "budget": traj["budget"],
                    "read_note": traj.get("read_note")} for traj in trajectories],
        "totals": totals(trajectories),
        "prepared": prepared,
        "units": tr.unit_report(trajectories),
        "groups": tr.groups(trajectories, args.group),
    }
    if args.compare:
        labels = [item.strip() for item in args.compare.split(",") if item.strip()]
        rows, diffs = compare(trajectories, labels, Path(args.repo))
        if rows:
            tr.write_csv(out / "compare.csv", rows, ("task", "point", "version", "trained_on", "predicted"))
        summary["compare"] = {"labels": labels, "differences": diffs}
    if args.leak_check:
        label = (args.compare.split(",")[0].strip() if args.compare else versions.WORKTREE)
        summary["leak_check"] = leak_check(trajectories, label, Path(args.repo))
    versions.write_reference(out / "summary.json", summary)

    print(f"输入 {len(trajectories)} 条轨迹、{prepared['points']} 个点、重复设计 {prepared['duplicates']} 个")
    print(f"计数 {json.dumps(summary['totals'], ensure_ascii=False)}")
    print(f"输出 {out / 'points.csv'}、{out / 'groups.csv'}、{out / 'summary.json'}")
    if "leak_check" in summary:
        print(f"无泄漏检查 {json.dumps(summary['leak_check'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
