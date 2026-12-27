"""Prepare an A8 native-check copy. Offline only, never starts CST or MAGIC."""
import argparse
import json
from pathlib import Path
import re

from engine.magic_rebuild import build_bundle
from engine.magic_source import GENERATOR_VERSION, require, sha, source_model
from tools.magic_native_check import load_input


def _cap(deck, limit):
    text = deck.decode("ascii")
    match = re.search(r"(?m)^DURATION ([0-9.Ee+-]+);\r?\nSTART;\r?\nSTOP;\s*\Z", text)
    require(match and 0 < limit <= .5001 and limit*1.e-9 < float(match[1]), "只允许缩短现有输入时间")
    active = " ".join(s.split("!", 1)[0] for s in text.splitlines())
    commands = [q.split()[0].upper() for q in active.split(";") if q.strip()]
    require(all(commands.count(key) == 1 for key in ("DURATION", "START", "STOP"))
            and not {"RESTART", "CONTINUE", "RESUME", "SHELL", "SYSTEM_COMMAND", "INCLUDE_FILE"}.intersection(commands),
            "不支持额外的执行、恢复或时长指令")
    text = text[:match.start(1)]+f"{limit*1.e-9:.16E}"+text[match.end(1):]
    text, n = re.subn(r"(?m)^! Requested gap voltage ([^\r\n]*?)Duration [\d.]+ ns\.",
                      lambda m: m[0].split("Duration ")[0]+f"original duration not run. Smoke {limit:g} ns.", text)
    require(n == 1, "缺少原输入时间说明")
    return text.encode("ascii")


def prepare(project, bundle, directory, stage="grid"):
    """Regenerate from the source document. Never execute or extract arbitrary ZIP contents."""
    limits = {"grid": .00025, "rise": .5001}
    require(stage in limits, "只支持网格启动或上升沿短测")
    report, source = (json.loads(bundle[k]) for k in ("mapping.json", "source.json"))
    point = report.get("candidate") or {}
    require(report.get("generator") == GENERATOR_VERSION and source.get("family") == "a8"
            and type(point.get("index")) is int and point["index"] > 0, "请选择本版生成的 A8 单点包")
    model = source_model(project, point["parameters"], active=source["active_variables"])
    ref = build_bundle(model)
    parsed = json.loads(ref["mapping.json"])
    require(model.family == "a8" and all(bundle[k] == ref[k] for k in ("source.json", "verify.m3d"))
            and all(parsed[k] == report[k] for k in ("source", "source_json_sha256", "evaluated_parameter_sha256",
                                                       "physics", "operations", "geometry", "numerics", "readback")),
            "当前源文件、参数或重建内容与输入包不符")
    short = _cap(ref["verify.m3d"], limits[stage])
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=False)
    plan = dict(stage=stage, candidate_index=point["index"], generator=GENERATOR_VERSION,
                source=source["sha256"], reference=sha(ref["verify.m3d"]), smoke=sha(short),
                max_ns=limits[stage], original_ns=parsed["physics"]["duration_ns"],
                reference_only=True, eligible_for_optimization=False)
    with (path/"smoke-plan.json").open("x", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2, allow_nan=False)
    with (path/"verify.m3d").open("xb") as f:
        f.write(short)
    return plan


def main(argv=None):
    p = argparse.ArgumentParser(description="仅创建独立的 MAGIC 冒烟副本，不启动求解器，不写工作库。")
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--bundle", type=Path, required=True, help="本版 A8 单点 ZIP")
    p.add_argument("--output", type=Path, required=True, help="必须是新目录")
    p.add_argument("--stage", choices=("grid", "rise"), default="grid",
                   help="grid 只检查启动网格，rise 只检查最初 0.5001 ns")
    args = p.parse_args(argv)
    result = prepare(args.project, load_input(args.bundle), args.output, args.stage)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
