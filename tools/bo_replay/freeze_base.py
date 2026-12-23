"""P0 工作底本的冻结与校验。

中午的 P0 改动没有进用户分支，只以本地 Git 对象存在：
stash 提交 3d800f0716bc7cfdc1eb7befd435f62090702c99（第一父 9aa9ade，即 v0.7.5）。
本脚本按固定对象逐文件比对隔离树，必要时原样补入，不改用户分支。

用法（在仓库根目录）：
    python tools/bo_replay/freeze_base.py            # 只校验，打印逐文件结论
    python tools/bo_replay/freeze_base.py --copy     # 缺失或仍是 P0 前旧版时补入
    python tools/bo_replay/freeze_base.py --json 文件  # 把结论写成 JSON

三个原先未跟踪的测试按 SHA-256 与主目录 tests 下的原件核对。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PRE_P0 = "9aa9ade7c6b32e904c4ce59bee60ab5cf8fda5f6"  # v0.7.5，P0 之前
P0 = "3d800f0716bc7cfdc1eb7befd435f62090702c99"       # 中午的 P0（stash 提交）

#: P0 涉及且允许补入的 11 个已跟踪文件，路径 → P0 提交里的 blob 对象号。
#: 排除 .gitignore、desktop/ 与其他无关内容。
P0_FILES = {
    "engine/bo_cold.py": "ead129db81e1f0ab0fdceab59ff73c3b2d86859d",
    "engine/cst_wrapper.py": "93846c3f261613cf08045997cf30f3ba56cc95a8",
    "engine/evaluator.py": "3c1f6287fb09ad20129f2df57da0064cf70078a4",
    "engine/task_bo.py": "205f9b271a313da7bea16fda02ce3406d9cb346d",
    "hpm-frontend/src/components/BoStrategyGuide.vue": "b8f3c8bf1d7c068417e0c84111b5437f2f441ee7",
    "hpm-frontend/src/content/platformManual.js": "3d16fd5f2b77d6abf0c8f06d67dda5ebc6bf98a0",
    "hpm-frontend/src/utils/boPointAnalysis.js": "1fb2332dabd3cf59812c35df459c2f5418743f26",
    "hpm-frontend/src/views/CstOpt.vue": "767084ca08be73ccc17823976ac834ce6797c76b",
    "hpm-frontend/src/views/DataCenter.vue": "98ffc3b1983a209030730c3bb71891ff8e48bb1e",
    "hpm-frontend/tests/point-analysis-and-rules.test.cjs": "c1d186f906611dfc25a4e23cfc40a44c714c8521",
    "hpm-frontend/tests/task-views.test.cjs": "d2ee65b833f3705f5f813c88959aaa828cae9a98",
}

#: 只在主目录可见的 3 个未跟踪测试，路径 → SHA-256（原件摘要，逐字节）。
P0_TESTS = {
    "tests/test_bo_first_feasible.py":
        "ecd1fb90ab5db4105c0aef6a97920c2171a000107eb2c0e7a1722976a3b2009d",
    "tests/test_bo_joint_repair.py":
        "b883bcb0684562ddb3227aa15f1ebaffed21619a533b4c3f733acadee97d5004",
    "tests/test_bo_solver_retry.py":
        "77a030441201e2017248d74d10b8cd0403d514216484e8e016657a36e5da5a8e",
}


def git_blob_sha1(clean: bytes) -> str:
    """Git 的 blob 对象号：clean 形式（LF）内容的 sha1。"""
    return hashlib.sha1(b"blob %d\0" % len(clean) + clean).hexdigest()


def to_clean(data: bytes) -> bytes:
    """工作树 → 索引方向：本机 core.autocrlf=true，CRLF 按 LF 入库。"""
    return data.replace(b"\r\n", b"\n")


def to_worktree(data: bytes) -> bytes:
    """索引 → 工作树方向：检出时 LF 还原成 CRLF（与 git checkout 一致）。"""
    return data if b"\r" in data else data.replace(b"\n", b"\r\n")


def git(args: list[str], root: Path) -> bytes:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, check=True).stdout


def blob(root: Path, revision: str, path: str) -> bytes:
    return git(["cat-file", "blob", f"{revision}:{path}"], root)


def oid(root: Path, revision: str, path: str) -> str:
    return git(["rev-parse", f"{revision}:{path}"], root).decode().strip()


def previous_blob(root: Path, path: str, previous: dict | None) -> str | None:
    """P0 之前那一版的对象号。previous 给定时查表；None 表示用 git 查，查不到就是 None。"""
    if previous is not None:
        return previous.get(path)
    try:
        return oid(root, PRE_P0, path)
    except (subprocess.CalledProcessError, OSError):
        return None


def inspect(root: Path, files: dict | None = None, tests: dict | None = None,
            previous: dict | None = None) -> list[dict]:
    """逐文件结论。state 取值：p0 / pre_p0 / drifted / missing。

      p0       与冻结原件逐字节相同
      pre_p0   还是 P0 之前的旧版，可以安全补入
      drifted  与 P0 原件不同（后续任务改过，或本机没有旧版可比），补入时保留原件
      missing  文件不在

    files / tests / previous 都可以换掉冻结清单，供隔离夹具用：不查 git、不依赖盘符。
    """
    root = Path(root)
    files = P0_FILES if files is None else files
    tests = P0_TESTS if tests is None else tests
    rows = []
    for path, frozen in files.items():
        target = root / path
        row = {"path": path, "frozen_p0_blob": frozen}
        if not target.is_file():
            row.update(state="missing", bytes=0)
            rows.append(row)
            continue
        data = target.read_bytes()
        row["bytes"] = len(data)
        row["worktree_blob"] = git_blob_sha1(to_clean(data))
        old = previous_blob(root, path, previous)
        row["pre_p0_blob"] = old
        if row["worktree_blob"] == frozen:
            row["state"] = "p0"
        elif old is not None and old == row["worktree_blob"]:
            row["state"] = "pre_p0"
        else:
            row["state"] = "drifted"
        rows.append(row)
    for path, digest in tests.items():
        target = root / path
        row = {"path": path, "frozen_p0_sha256": digest}
        if not target.is_file():
            row.update(state="missing", bytes=0)
        else:
            data = target.read_bytes()
            row["bytes"] = len(data)
            row["worktree_sha256"] = hashlib.sha256(data).hexdigest()
            row["state"] = "p0" if row["worktree_sha256"] == digest else "drifted"
        rows.append(row)
    return rows


def strict(root: Path, files: dict | None = None, tests: dict | None = None,
           previous: dict | None = None) -> list[dict]:
    """基线验收：列出所有不是 P0 原件的文件。底本刚补入时返回空表。"""
    return [row for row in inspect(root, files, tests, previous) if row["state"] != "p0"]


def copy_base(root: Path, rows: list[dict], source: Path | None = None,
              blobs: dict | None = None) -> list[str]:
    """补入 missing 与 pre_p0 的文件；drifted 一律保留原件。

    blobs 给出已跟踪文件的原件内容（clean/LF），供隔离夹具用；缺省读固定 Git 对象。
    未跟踪测试不在任何 Git 对象里，只能从 source 指向的目录逐字节复制并核摘要。
    """
    blobs = {} if blobs is None else blobs
    written = []
    for row in rows:
        if row["state"] not in ("missing", "pre_p0"):
            continue
        path = row["path"]
        if "frozen_p0_sha256" in row:
            if source is None:
                raise SystemExit(f"{path} 不在 Git 对象里，补入需要 --from 指向主目录")
            data = (source / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != row["frozen_p0_sha256"]:
                raise SystemExit(f"{path} 与主目录原件摘要不一致，拒绝补入")
        else:
            data = to_worktree(blobs[path]) if path in blobs else blob(root, P0, path)
            if git_blob_sha1(to_clean(data)) != row["frozen_p0_blob"]:
                raise SystemExit(f"{path} 原件对象号与冻结值不一致，拒绝补入")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(path)
    return written


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(REPO), help="隔离工作树根目录")
    parser.add_argument("--copy", action="store_true", help="补入缺失或仍是旧版的文件")
    parser.add_argument("--from", dest="source", default=None,
                        help="原件目录（补入未跟踪测试时必须给出主目录）")
    parser.add_argument("--json", dest="report", default=None, help="把逐文件结论写到该路径")
    parser.add_argument("--strict", action="store_true",
                        help="基线验收：要求 14 个文件都仍是 P0 原件，有后续改动就返回 1")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    source = Path(args.source).resolve() if args.source else None
    rows = inspect(root)
    if args.copy:
        written = copy_base(root, rows, source)
        rows = inspect(root)
        print("补入：", written or "无")
    width = max(len(row["path"]) for row in rows)
    for row in rows:
        print(f"{row['path']:<{width}}  {row['state']:<8} {row.get('bytes', 0):>7} 字节")
    states = [row["state"] for row in rows]
    print(f"P0 文件 {states.count('p0')}/{len(rows)} 已就位；"
          f"missing {states.count('missing')}、pre_p0 {states.count('pre_p0')}、"
          f"drifted {states.count('drifted')}")
    if args.report:
        dest = Path(args.report)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            json.dumps({"pre_p0": PRE_P0, "p0": P0, "files": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("结论已写入", args.report)
    if args.strict:
        # 基线验收：底本刚补入时全表 p0；后续任务改过的文件单独列出，不混进常规回归。
        changed = [row for row in rows if row["state"] != "p0"]
        for row in changed:
            print("非原件：", row["path"], row["state"])
        print(f"严格基线验收 {'通过' if not changed else '未通过'}")
        return int(bool(changed))
    return int(states.count("missing") + states.count("pre_p0"))


if __name__ == "__main__":
    sys.exit(main())
