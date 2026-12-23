"""三个版本的标识与比较方式。

  pre_p0    9aa9ade7c6b32e904c4ce59bee60ab5cf8fda5f6  v0.7.5，P0 之前的旧版
  p0        3d800f0716bc7cfdc1eb7befd435f62090702c99  中午的 P0（stash 提交，第一父是 pre_p0）
  worktree  隔离树里的活文件，后续 P1 的改动落在这里

P0 不在任何分支上，只以本地 Git 对象存在，所以按固定对象号取，不按可变化的 stash 序号取。

比较方式（三条，按代价从低到高）：
  1. 轨迹与分组结果与版本无关：都来自存档或库，三个版本读到的是同一份实物，直接可比。
  2. 要重算的量（GP 预测、选点）用 bo_module(label) 取对应版本的 engine/bo_cold.py 现算，
     不复制整套旧源码，也不检出或回滚用户分支。
  3. 对象不在本机、或要求逐字节可复现时，用 reference(path) 读冻结的参考结果对照。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ENGINE_FILE = "engine/bo_cold.py"

PRE_P0 = "9aa9ade7c6b32e904c4ce59bee60ab5cf8fda5f6"
P0 = "3d800f0716bc7cfdc1eb7befd435f62090702c99"
WORKTREE = "worktree"

#: 标签 → 版本。顺序就是比较顺序：旧 → P0 → 活文件。
LABELS = {"pre_p0": PRE_P0, "p0": P0, "worktree": WORKTREE}
ORDER = ("pre_p0", "p0", "worktree")

_cache: dict[tuple, types.ModuleType] = {}


def revision(label: str) -> str:
    if label not in LABELS:
        raise KeyError(f"未知版本 {label}，可用 {', '.join(ORDER)}")
    return LABELS[label]


def git(args: list[str], root: Path) -> bytes:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, check=True).stdout


def available(label: str, root: Path = REPO) -> bool:
    """该版本的实物在不在本机：活文件看文件，其余看 Git 对象。"""
    if label == WORKTREE:
        return (Path(root) / ENGINE_FILE).is_file()
    try:
        git(["cat-file", "-t", revision(label)], Path(root))
    except (subprocess.CalledProcessError, OSError):
        return False
    return True


def source(label: str, root: Path = REPO) -> bytes:
    """该版本的 engine/bo_cold.py 源码。"""
    root = Path(root)
    if label == WORKTREE:
        return (root / ENGINE_FILE).read_bytes()
    return git(["show", f"{revision(label)}:{ENGINE_FILE}"], root)


def bo_module(label: str, root: Path = REPO) -> types.ModuleType:
    """把某版本的 bo_cold.py 装进独立模块对象，同一进程里可以并存多个版本。"""
    key = (label, str(Path(root).resolve()))
    if key not in _cache:
        holder = types.ModuleType(f"bo_cold_{label.replace('.', '_')}")
        holder.__file__ = f"<{label}>:{ENGINE_FILE}"
        # 给父包，bo_cold 里的相对导入（例如 .signal_diagnosis）才能在没有包上下文时解析。
        holder.__package__ = "engine"
        sys.modules[holder.__name__] = holder      # dataclass 要按模块名找回 globals
        exec(compile(source(label, root), holder.__file__, "exec"), holder.__dict__)
        _cache[key] = holder
    return _cache[key]


def describe(root: Path = REPO) -> dict:
    """三个版本的标识快照，写进回放结果，事后能对回是拿哪个版本算的。"""
    rows = {}
    for label in ORDER:
        row = {"label": label, "revision": revision(label), "file": ENGINE_FILE,
               "available": available(label, root)}
        if row["available"] and label != WORKTREE:
            row["subject"] = git(["log", "-1", "--format=%s", revision(label)], root).decode().strip()
        rows[label] = row
    return rows


def reference(path: Path):
    """冻结的参考结果。对象不在本机时用它对照，不重算。"""
    def restore(node):
        if set(node) == {"$bound"} and node["$bound"] in ("-inf", "+inf"):
            return float(node["$bound"])
        return node
    return json.loads(Path(path).read_text(encoding="utf-8"), object_hook=restore)


def project_key(source):
    """按原始分组键稳定映射，保留不同工程的分母。"""
    if not source or source == "unknown":
        return source
    source = str(source)
    if re.fullmatch(r"project-[0-9a-f]{16}", source):
        return source
    return "project-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def export_value(value):
    """统一结果导出，计算时仍使用内部完整配置和未裁剪数值。"""
    if isinstance(value, float):
        if math.isinf(value):
            return {"$bound": "-inf" if value < 0 else "+inf"}
        if math.isnan(value):
            raise ValueError("结果中有未定义的 NaN，请先明确缺失口径")
    if isinstance(value, (list, tuple)):
        return [export_value(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key == "project" or (key == "group" and value.get("group_by") == "project"):
                item = project_key(item)
            elif key == "cst" and value.get("project_id"):
                item = value["project_id"]
            elif key == "path" and item and "task" in value and "origin" in value:
                item = "database" if value["origin"] == "db" else f"archives/{value['task']}/summary.json"
            elif ((key == "reason" and value.get("cause") == "failed") or key == "failed") and isinstance(item, str):
                # 求解器错误文本可能包含工程路径、临时文件名和调用栈。
                item = "历史尝试失败，未导出原始日志"
            result[key] = export_value(item)
        return result
    if isinstance(value, str) and re.search(r"(?i)(?:[a-z]:[\\/]|\\\\[^\\]+\\|(?:^|\s)/(?:home|tmp|Users)/)", value):
        return "[本机路径已隐藏]"
    return value


def write_reference(path: Path, payload: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(export_value(payload), ensure_ascii=False, allow_nan=False, indent=2),
                    encoding="utf-8")
    return path


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    print(json.dumps(describe(), ensure_ascii=False, indent=2))
