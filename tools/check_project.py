"""Run the backend, Vue tests, production browser tests and optional Rust tests in isolation."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "hpm-frontend"


def stage(dst, rust=False):
    # Deliberately omit .env, user settings, databases, project configs and model weights.
    for pattern in ("*.py", "VERSION", "engine/*.py", "tools/*.py", "tools/bo_replay/*.py",
                    "tools/bo_mcp/*.py", "tools/bo_mcp/*.json", "tools/bo_mcp/*.txt",
                    "tools/bo_mcp/*.md", "tools/bo_mcp/*.ps1", "tools/bo_mcp/*.cmd",
                    "tools/bo_mcp/skills/**/*.md", "tools/bo_mcp/skills/**/*.yaml",
                    "tools/bo_replay/fixtures/**/*.json", "tools/download_page/*.html",
                    "tests/*.py", "tests/IsolatedRegistryPatchHost.cs",
                    "docs/bo_replay/*.md", "docs/bo_replay/*.json", "docs/bo_replay/out*/summary.json",
                    "docs/bo_replay/out*/search_summary.json", "docs/bo_replay/out*/search_decisions.csv",
                    "docs/bo_replay/out_gp/*.json", "docs/bo_replay/out_state/*.json",
                    "desktop/src-tauri/icons/128x128.png", "desktop/src-tauri/icons/icon.ico",
                    "desktop/updater/Patch.cs", "desktop/src-tauri/update-public-key.txt", "desktop/src-tauri/src/update.rs",
                    "desktop/src-tauri/tauri.conf.json", "desktop/src-tauri/tauri.release.conf.json",
                    "desktop/src-tauri/build.rs", "desktop/src-tauri/src/lib.rs", "desktop/src-tauri/src/backend.rs",
                    "desktop/splash/index.html", "desktop/src-tauri/capabilities/*.json",
                    "desktop/src-tauri/Cargo.*", "desktop/src-tauri/installer.nsi", "desktop/src-tauri/hpm-addons.nsh",
                    "requirements-desktop.txt", "requirements-addons-*.txt", "desktop/build_release.ps1",
                    "knowledge/lawlib.seed.db", "hpm-frontend/src/**/*.vue",
                    "hpm-frontend/src/**/*.js", "hpm-frontend/src/**/*.css",
                    "hpm-frontend/tests/*.cjs", "hpm-frontend/tests/*.mjs"):
        for source in ROOT.glob(pattern):
            if source.name == "auto_gen_deps.py":
                continue
            output = dst / source.relative_to(ROOT)
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
    if rust:
        shutil.copytree(ROOT / "desktop", dst / "desktop", dirs_exist_ok=True, ignore=shutil.ignore_patterns(
            "target", "staging", "gen", "dist", "*.lnk", "*.log", "node_modules", ".env"))


def environment(dst):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ("HPM_", "LLM_", "OPENAI_", "LANGCHAIN_", "LANGSMITH_", "CST_", "MAGIC_", "DB_PATH", "ERRPACK_", "PYTHONPATH"))}
    env.pop("FORCE_COLOR", None)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", NO_COLOR="1",
               HPM_BOOTSTRAP_FILE=str(dst / "bootstrap.json"), HPM_LLM_CONFIG=str(dst / "no_key.json"),
               HPM_TEST_ROOT=str(dst), HPM_TEST_UI=str(UI))
    return env


def counts(report, name):
    """Read unittest JSON, Node's default spec/TAP summary, or Cargo harness totals."""
    if name == "backend":
        path = report / "backend.json"
        if path.is_file():
            info = json.loads(path.read_text(encoding="utf-8"))
            if "passed" in info:
                return info["passed"], len(info["failed"]), len(info["skipped"]), len(info["known_failures"])
        return None
    text = (report / (name + ".log")).read_text(encoding="utf-8", errors="replace")
    if name == "rust":
        totals = re.findall(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored;", text)
        if totals:
            return tuple(sum(map(int, column)) for column in zip(*totals)) + (0,)
        return None
    rows = dict(re.findall(r"^[#ℹ]\s+(pass|fail|skipped|cancelled|todo)\s+(\d+)", text, re.M))
    if len(rows) != 5:
        return None
    return (int(rows["pass"]), int(rows["fail"]) + int(rows["cancelled"]),
            int(rows["skipped"]), int(rows["todo"]))


def summarize(report, phases, failed, strict):
    rows, known, routes, observed, accepted = [], [], set(), set(), set()
    parts = ["# 项目回归检查", "", "严格模式已开启。" if strict else "常规模式。已知问题和跳过项单独计数。", "",
             "| 测试及日志 | 通过 | 异常 | 跳过 | 已知问题 |", "|---|---:|---:|---:|---:|"]
    for name in phases:
        log = report / (name + ".log")
        row = counts(report, name) if log.exists() else None
        if not row or not sum(row) or row[1]:
            if name not in failed:
                failed.append(name)
        if row:
            rows.append(row)
            parts.append(f"| [{name}]({log.name}) | " + " | ".join(map(str, row)) + " |")
        else:
            parts.append(f"| {name} | 无有效统计 | — | — | — |")
        if name == "frontend" and log.exists():
            text = log.read_text(encoding="utf-8", errors="replace")
            known.extend(dict.fromkeys(re.findall(r"^(?:⚠|not ok \d+ -) (.+?) (?:\([\d.]+ms\) )?# (?:TODO )?审阅 .+$",
                                                 text, re.M)))
        if name not in ("backend", "browser"):
            continue
        path = report / (name + ".json")
        if not path.is_file():
            if name not in failed:
                failed.append(name)
            continue
        info = json.loads(path.read_text(encoding="utf-8"))
        routes.update(info["routes"])
        observed.update(info["observed"])
        accepted.update(info["accepted"])
        known.extend(info.get("known_failures", []))
    totals = tuple(map(sum, zip(*rows))) if rows else (0, 0, 0, 0)
    parts.extend(["| 合计 | " + " | ".join(map(str, totals)) + " |", ""])
    print("Tests: %d passed, %d unexpected, %d skipped, %d known" % totals)
    if "browser" in phases:
        status = "失败" if "build" in failed else "成功"
        parts.extend([f"[前端生产构建](build.log) {status}。", ""])
    if routes:
        missing = sorted(routes - accepted)
        coverage = {"total": len(routes), "observed": sorted(observed), "accepted": sorted(accepted),
                    "not_exercised": sorted(routes - observed), "no_2xx_or_ws_accept": missing}
        (report / "routes.json").write_text(json.dumps(coverage, indent=2), encoding="utf-8")
        print(f"Route hits: {len(observed)}/{len(routes)}, HTTP 2xx or WS accepted: {len(accepted)}")
        parts.extend([f"[实际路由记录](routes.json) 覆盖 {len(observed)}/{len(routes)} 个操作，"
                      f"其中 {len(accepted)} 个至少一次收到 HTTP 2xx 或 WebSocket 握手成功。"
                      "命中仅证明请求到达，HTTP 200 也可能包含业务错误。分支、字段和值需要独立断言。", ""])
        if missing:
            parts.extend(["尚无成功响应的操作", "", *["- `" + key + "`" for key in missing], ""])
            if strict and "backend" in phases and "browser" in phases:
                failed.append("routes")
    if known:
        parts.extend(["## 已知问题对应的用例", "", *["- `" + key + "`" for key in known], ""])
    if strict and (totals[2] or totals[3]):
        failed.append("strict")
    outcome = "未通过，检查项为 " + "、".join(failed) if failed else (
        "检查完成，仍有已知问题或跳过项。" if totals[2] or totals[3] else "本次检查通过。")
    if failed == ["strict"]:
        outcome = f"严格检查未通过。{totals[3]} 个用例复现已知问题，{totals[2]} 个跳过。"
    parts[2] += " **" + outcome + "**"
    parts.extend(["使用临时库与合成数据。没有运行真实求解器、调用外部模型或安装升级包。", ""])
    (report / "summary.md").write_text("\n".join(parts), encoding="utf-8")
    print(f"Report: {report / 'summary.md'}")
    return int(bool(failed))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=["backend", "frontend", "browser", "rust"])
    parser.add_argument("--rust", action="store_true", help="Also build the Tauri shell and run its tests")
    parser.add_argument("--strict", action="store_true", help="Fail on known regressions or skipped tests")
    args = parser.parse_args()
    phases = [args.only] if args.only else ["backend", "frontend", "browser"] + (["rust"] if args.rust else [])
    report = ROOT / "reports" / ("checks_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    report.mkdir(parents=True)
    print(f"Logs: {report}", flush=True)
    failed = []
    with tempfile.TemporaryDirectory(prefix="hpm_checks_") as tmp:
        work = Path(tmp)
        stage(work, "rust" in phases)
        env = environment(work)
        env["HPM_TEST_REPORT"] = str(report)
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm") or "npm"

        def run(name, command, cwd, seconds=300):
            log = report / (name + ".log")
            print(f"[{name}] running", flush=True)
            try:
                with log.open("wb") as f:
                    result = subprocess.run(command, cwd=cwd, env=env, stdout=f, stderr=f, timeout=seconds)
                ok = result.returncode == 0
            except (OSError, subprocess.TimeoutExpired) as error:
                with log.open("a", encoding="utf-8") as f:
                    print(error, file=f)
                ok = False
            if not ok:
                failed.append(name)
                lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
                print("\n".join(lines[-20:]))
            print(f"[{name}] {'done' if ok else 'FAIL'}", flush=True)
            return ok

        # Separate processes keep imports, FastAPI singletons and ORM sessions independent.
        if "backend" in phases:
            run("backend", [sys.executable, "tests/check_api.py", "backend"], work, 600)
        if "frontend" in phases:
            run("frontend", [npm, "test"], UI)
        if "browser" in phases and run("build", [npm, "run", "build", "--", "--outDir", str(work / "dist")], UI):
            run("browser", [sys.executable, "tests/check_api.py", "browser"], work)
        if "rust" in phases:
            run("rust", ["cargo", "test", "--locked", "--offline", "-j", "4"], work / "desktop/src-tauri", 900)

    code = summarize(report, phases, failed, args.strict)
    print("Failed phases:", ", ".join(failed) or "none")
    return code


if __name__ == "__main__":
    sys.exit(main())
