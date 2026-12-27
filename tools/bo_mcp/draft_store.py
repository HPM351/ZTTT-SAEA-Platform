"""Immutable local BO drafts. The authorized exports directory is the only storage root."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid


_FORMAT = 1
_MAX_BYTES = 2 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{32}")
_STEPS = ("objective", "variables", "constraints", "strategy", "budget")
_RECORD = {"project", "revision", "evidence", "parts", "label", "versions", "history_stamp", "reference"}
_META = {"saved_id", "saved_at", "format_version"}
_VERSIONS = {"app_version", "service_mode", "api_version", "skill_version", "skill_sha256"}
_REFERENCE = {"env", "targets", "bo", "variables"}
_INVALID = "草稿格式不正确、已损坏或不兼容，请检查已保存的草稿。"


def _plain(path, *, folder=False):
    info = path.lstat()
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if reparse or not expected or path.resolve(strict=True) != path:
        raise ValueError("草稿目录或文件不是受支持的本机常规路径。")
    return info


def _folder(directory, create=False):
    if not isinstance(directory, Path) or not directory.is_absolute() or directory.as_posix().startswith("//"):
        raise ValueError("请先授权本机导出目录。")
    _plain(directory, folder=True)
    path = directory / "bo-drafts"
    if create:
        path.mkdir(exist_ok=True, mode=0o700)
    try:
        _plain(path, folder=True)
    except FileNotFoundError:
        if not create:
            return None
        raise
    return path


def _check_json(value, depth=0):
    if depth > 16:
        raise ValueError(_INVALID)
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or len(key) > 1024:
                raise ValueError(_INVALID)
            _check_json(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _check_json(item, depth + 1)
    elif type(value) is str:
        if len(value) > 32768:
            raise ValueError(_INVALID)
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError(_INVALID)
    elif value is not None and type(value) not in (bool, int):
        raise ValueError(_INVALID)


def _validate(record):
    if type(record) is not dict or record.keys() != _RECORD:
        raise ValueError(_INVALID)
    _check_json(record)
    for key in ("project", "revision", "evidence", "history_stamp", "label"):
        text = record[key]
        if key == "history_stamp" and text is None:
            continue
        limit = {"label": 120, "project": 4096}.get(key, 256)
        if (type(text) is not str or len(text) > limit or (key != "label" and not text)
                or any(ord(c) < 32 for c in text)):
            raise ValueError("草稿标识或标签无效。标签限 120 字，不可换行。")
    for key, fields in (("versions", _VERSIONS), ("reference", _REFERENCE)):
        if type(record[key]) is not dict or not record[key].keys() <= fields:
            raise ValueError(_INVALID)
    if any(v is not None and (type(v) not in (int, str) or len(str(v)) > 128)
           for v in record["versions"].values()):
        raise ValueError(_INVALID)
    parts = record["parts"]
    if (type(parts) is not dict or tuple(parts) != _STEPS[:len(parts)]
            or any(type(v) is not dict for v in parts.values())):
        raise ValueError("请按目标、变量、约束、策略、预算的顺序保存连续的草稿步骤。")


def _encode(data):
    return json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def save(directory: Path, record: dict) -> str:
    """Publish a complete new snapshot, never replace an earlier one."""
    try:
        _validate(record)
        key = uuid.uuid4().hex
        body = dict(record, saved_id=key, format_version=_FORMAT,
                    saved_at=datetime.now(timezone.utc).isoformat(timespec="microseconds"))
        payload = _encode(dict(body, checksum=sha256(_encode(body)).hexdigest()))
        if len(payload) > _MAX_BYTES:
            raise ValueError("草稿超过 2 MiB，请减少参考数据。")
        folder = _folder(directory, create=True)
        target = folder / (key + ".bodraft")
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            _plain(temp)
            _plain(folder, folder=True)
            if os.name == "nt":
                # Windows rename fails if the target already exists.
                os.rename(temp, target)
            else:
                os.link(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        return key
    except (OSError, RuntimeError, TypeError, UnicodeError, OverflowError) as exc:
        raise ValueError("无法新建草稿，请检查导出目录、权限和可用空间。") from exc


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError(_INVALID)
    return data


def _read(folder, saved_id):
    if folder is None or not isinstance(saved_id, str) or not _ID.fullmatch(saved_id):
        raise ValueError("未找到草稿，请使用本工程的有效草稿编号。")
    path = folder / (saved_id + ".bodraft")
    before = _plain(path)
    if not 0 < before.st_size <= _MAX_BYTES:
        raise ValueError(_INVALID)
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError(_INVALID)
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) != before.st_size:
        raise ValueError(_INVALID)
    item = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if type(item) is not dict or item.keys() != _RECORD | _META | {"checksum"}:
        raise ValueError(_INVALID)
    checksum = item.pop("checksum")
    if (type(item["format_version"]) is not int or item["format_version"] != _FORMAT
            or item["saved_id"] != saved_id or not isinstance(item["saved_at"], str)
            or datetime.fromisoformat(item["saved_at"]).tzinfo != timezone.utc
            or sha256(_encode(item)).hexdigest() != checksum):
        raise ValueError(_INVALID)
    _validate({k: item[k] for k in _RECORD})
    return item


def load(directory: Path, saved_id: str) -> dict:
    try:
        return _read(_folder(directory), saved_id)
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("草稿不存在、损坏或版本不受支持，请检查当前导出目录。") from exc


def _same_project(left, right):
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def list_records(directory: Path, project: str) -> list[dict]:
    """Only summarize drafts from the selected project, newest first."""
    if not isinstance(project, str) or not project:
        raise ValueError("请先读取工程。")
    try:
        folder = _folder(directory)
        if folder is None:
            return []
        rows = []
        for path in folder.glob("*.bodraft"):
            try:
                record = _read(folder, path.stem)
            except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
                continue
            if _same_project(record["project"], project):
                row = {k: record[k] for k in ("saved_id", "saved_at", "label", "project", "revision", "versions")}
                row["completed"] = list(record["parts"])
                rows.append(row)
        rows.sort(key=lambda row: row["saved_at"], reverse=True)
        return rows[:20]
    except (OSError, RuntimeError, TypeError) as exc:
        raise ValueError("无法列出草稿，请检查导出目录。") from exc


_LABELS = {
    "objective": "主目标", "variables": "变量", "constraints": "约束", "strategy": "策略", "budget": "预算",
    "task_name": "任务名", "name": "指标名", "path": "结果路径", "quantity": "物理量", "basis": "依据",
    "method": "提取方式", "source_unit": "原单位", "output_unit": "显示单位", "deviation_reasons": "偏离理由",
    "high": "上限", "low": "下限", "min": "下限", "max": "上限", "frequency": "频带", "ghz": "中心频率",
    "tolerance_ghz": "允许半宽", "max_diff_ghz": "最大偏差", "max_side_ratio_pct": "带外峰比上限",
    "fluctuation": "波动", "limit": "限值", "enabled": "开关", "mode": "方式", "paired": "双项同限",
    "stable_time": "统计起点", "time_unit": "时间单位", "objective_bounds": "主目标范围",
    "companion": "另一指标", "companion_bounds": "另一指标范围", "companion_fluctuation": "另一指标波动",
    "llm": "内置 LLM", "history": "历史复用", "band": "进带搜索", "pull_in": "拉进带", "rescue": "起振修复",
    "lock": "锁频", "challengers": "挑战者", "challenge_margin_pct": "挑战者门槛", "working_ratio": "工作比",
    "joint_perturbation": "联合扰动", "seed": "种子", "round_to_2": "两位小数", "control": "对照试验",
    "max_calls": "总次数上限", "spread": "铺开", "verify": "历史复验", "confirm": "MAGIC 复核",
}


def _variables(part):
    items = part.get("variables", [])
    if not isinstance(items, list):
        raise ValueError(_INVALID)
    mapped = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or item["name"] in mapped:
            raise ValueError(_INVALID)
        mapped[item["name"]] = item
    return mapped


def compare(left: dict, right: dict) -> dict:
    """Compare recorded intent, without inferring defaults from a different software version."""
    for item in (left, right):
        if type(item) is not dict or not _RECORD <= item.keys():
            raise ValueError(_INVALID)
        _validate({k: item[k] for k in _RECORD})
    if not _same_project(left["project"], right["project"]):
        raise ValueError("只能比较同一路径工程的两个草稿。")
    changes, missing = [], object()
    total = 0

    def walk(path, a, b):
        nonlocal total
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                walk(path + [key], a.get(key, missing), b.get(key, missing))
            return
        if a == b and (isinstance(a, bool) == isinstance(b, bool)):
            return
        total += 1
        if total > 100:
            return
        kind = "added" if a is missing else "removed" if b is missing else "changed"
        labels = [name if path[0] == "variables" and i == 1 else _LABELS.get(name, name)
                  for i, name in enumerate(path)]
        changes.append(dict(section=path[0], field=".".join(path), label=" · ".join(labels), kind=kind,
                            before=None if a is missing else a, after=None if b is missing else b))

    for step in _STEPS:
        a, b = left["parts"].get(step, {}), right["parts"].get(step, {})
        if step == "variables":
            a, b = _variables(a), _variables(b)
            if set(a) == set(b):
                walk([step, "坐标顺序"], list(a), list(b))
        walk([step], a, b)
    return dict(changes=changes, total=total, truncated=total > len(changes),
                same_revision=left["revision"] == right["revision"], same_evidence=left["evidence"] == right["evidence"])
