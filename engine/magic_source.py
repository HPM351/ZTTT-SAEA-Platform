"""Read a CST package without running its macros. Restrict conversion to audited model histories."""
import ast
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from .magic_post import dependencies
from .tube_describe import PROJECT_FILES, _packed_entries, ev, split_fields

GENERATOR_VERSION = "magic-review-8"


class Unsupported(ValueError):
    """A source fact is absent, contradictory, or has no supported representation."""


def require(condition, message):
    if not condition:
        raise Unsupported(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def signature(data):
    return sha(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf8"))


def number(value, context):
    require(not isinstance(value, bool), f"{context} 不能用布尔值代替数值")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        raise Unsupported(f"{context} 缺失或不是数值") from None
    require(math.isfinite(result), f"{context} 必须是有限数")
    return result


class Inputs(dict):
    """Remember the actual symbols read while evaluating the supported operations."""

    def __init__(self, data):
        super().__init__(data)
        self.used = set()

    def __getitem__(self, key):
        self.used.add(key)
        return super().__getitem__(key)


def scalar(expression, values, where):
    value = ev(str(expression).strip().lower(), values)
    require(value is not None and math.isfinite(value), f"{where} 无法解析工程表达式 {expression!r}")
    return float(value)


_LITERAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,95}")


def resolve(rows, overrides):
    """Case-insensitive CST names. Never substitute a cached value for an unknown formula."""
    require(isinstance(rows, list) and 0 < len(rows) <= 512, "工程参数表缺失或过长")
    raw, names, given, result, visiting = {}, {}, {}, {}, set()
    for row in rows:
        require(isinstance(row, dict), "参数记录异常")
        name = row.get("name")
        require(isinstance(name, str) and _NAME.fullmatch(name), f"不支持参数名 {name!r}")
        k = name.lower()
        require(k not in raw, f"工程参数重名 {name}")
        names[k] = name
        raw[k] = str(row.get("expr", "")).strip()
    for name, value in overrides.items():
        require(isinstance(name, str), "参数名称必须为字符串")
        k = name.lower()
        require(k in raw and k not in given, f"候选参数不属于当前工程或重复 {name}")
        require(_LITERAL.fullmatch(raw[k]), f"{name} 是派生量，不能覆盖原表达式")
        given[k] = number(value, name)

    def visit(k):
        if k in result:
            return result[k]
        require(k in raw, f"工程引用了未知参数 {k}")
        require(k not in visiting, f"工程参数存在循环依赖 {names[k]}")
        visiting.add(k)
        if k in given:
            value = given[k]
        else:
            text = raw[k].lower()
            require(0 < len(text) <= 1024, f"{names[k]} 表达式无效")
            try:
                tree = ast.parse(text.replace("^", "**"), mode="eval")
            except (SyntaxError, RecursionError, ValueError):
                raise Unsupported(f"无法读取表达式 {names[k]}") from None
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    visit(node.id)
            value = scalar(text, result, names[k])
        visiting.remove(k)
        result[k] = value
        return value

    for key in raw:
        visit(key)
    table = [{"name": names[k], "expression": raw[k], "value": result[k],
              "origin": "candidate" if k in given else "project" if _LITERAL.fullmatch(raw[k]) else "derived"}
             for k in raw]
    return result, table


# These indices identify the *last active* operations, including source edits after boolean merges.
# Only the arguments below may vary in VBA. Everything else, including deletes, axes, units,
# port selection, face IDs, active-source flags and all boolean operations, is fingerprinted.
_ROLES = {
    "a8": dict(port=77, signal=41, excitation=81, magnetic=75, source=151, output=135, solver=159,
               emitter=124, cap=129, feed=131),
    "a12": dict(port=25, signal=26, excitation=34, magnetic=35, source=28, output=33, solver=68,
                  emitter=22, copper=42),
}
_FIELDS = {
    "port": ("voltage",),
    "signal": ("trise", "thold", "ttotal", "tfall"),
    "magnetic": ("bfieldvector",),
    "solver": ("simulationtime", "analyticpredefinedfactor"),
    "source": ("picrisetimeexplosive", "picthresholdfieldexplosive", "picresidualfieldexplosive"),
    "emitter": ("zrange",),
}
# Keyed on the ordered operations, never on a filename, project revision or candidate values.
_PROFILES = {
    "e0b052adc93a02761920f9fc578d681727c4b9ab8cc39bdf45842a0c80c4cdbb": "a8",
    "dc66b047d60149a9855cef74e37b6d67c1fbd990a6e104437154491c6a87be1c": "a12",
    "31eb677ab402b5c93ba030ef2efb75ae60208e7fc033923b32b729ce177498d1": "a12",
}


def family_label(family):
    """Show the current name without rewriting evidence from previous versions."""
    return "A12" if family in ("a12", "ctx12") else family


def history_id(history, family):
    if family == "ctx12":
        family = "a12"
    locations = {idx: role for role, idx in _ROLES[family].items()}
    content = []
    for idx, row in enumerate(history):
        if row.get("hidden") is True:
            continue
        require(row.get("type") == "vba" and isinstance(row.get("code"), list),
                f"不支持的 CST 历史步骤 {idx}")
        lines = [s.strip() for s in row["code"] if s.strip() and not s.lstrip().startswith("'")]
        commands = []
        for line in lines:
            # Numerical StoreParameter entries are reflected in the final parameter table.
            if idx >= (160 if family == "a8" else 70) and re.fullmatch(
                    r'StoreParameter\s*\(\s*"[a-zA-Z_]\w*"\s*,\s*"' + _LITERAL.pattern + r'"\s*\)', line, re.I):
                continue
            field = re.fullmatch(r'\.(\w+)\s+("[^"]*"(?:\s*,\s*"[^"]*")*)', line)
            if field and field[1].lower() in _FIELDS.get(locations.get(idx), ()):
                line = "." + field[1].lower() + " " + str(len(split_fields(field[2])))
            commands.append(line)
        if commands:
            content.append([idx, commands])
    return signature(content)


def identify(history):
    for family in _ROLES:
        key = history_id(history, family)
        if _PROFILES.get(key) == family:
            return family, key
    raise Unsupported("当前建模历史尚未适配，或结构、材料、源面、端口、外场或单位已改变。"
                      "未生成文件，不能按相似的参数名套用其他管型。")


@dataclass
class Model:
    family: str
    history: list
    values: dict
    evidence: dict

    def args(self, idx, command):
        require(not self.history[idx].get("hidden"), f"历史步骤 {idx} 已停用")
        matches = []
        for line in self.history[idx]["code"]:
            m = re.fullmatch(r"\s*\.?" + re.escape(command) + r"\s+(.+?)\s*", line, re.I)
            if m:
                matches.append(split_fields(m[1]))
        require(len(matches) == 1, f"历史步骤 {idx} 的 {command} 缺失或重复")
        return matches[0]

    def numbers(self, idx, command, count):
        args = self.args(idx, command)
        require(len(args) == count, f"历史步骤 {idx} 的 {command} 参数数量不符")
        return [scalar(a, self.values, f"历史 {idx} {command}") for a in args]

    def field(self, idx, command):
        return self.numbers(idx, command, 1)[0]

    @property
    def roles(self):
        return _ROLES[self.family]

    def record_usage(self):
        if not isinstance(self.values, Inputs):
            return
        table = {r["name"].lower(): r for r in self.evidence["parameters"]}
        used = self.values.used.copy()
        pending = list(used)
        while pending:
            row = table[pending.pop()]
            if row["origin"] != "derived":
                continue
            tree = ast.parse(row["expression"].lower().replace("^", "**"), mode="eval")
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id not in used:
                    pending.append(node.id)
                    used.add(node.id)
        for name, item in table.items():
            item["used_in_conversion"] = name in used
        for name in self.evidence["active_variables"]:
            require(name.lower() in used, f"优化变量 {name} 不参与当前有效结构或电参数，不能自动复现")

    def physics(self):
        r = self.roles
        require(self.args(0, "Zmin") == ["electric"], "入口并非已适配的 CST 电壁")
        p, s, e = r["port"], r["signal"], r["source"]
        a = self.args(p, "SetP1")
        b = self.args(p, "SetP2")
        require(a[0].lower() == b[0].lower() == "false", "不支持动态拾取点激励")
        start, end = [[scalar(v, self.values, "离散端口") for v in args[1:]] for args in (a, b)]
        require(start[:2] == end[:2] == [0., 0.] and end[2] > start[2], "仅支持轴线正向离散端口")
        voltage = self.field(p, "Voltage")
        require(voltage > 0, "端口电压必须为正，反向端口需单独核验")
        vector = self.numbers(r["magnetic"], "BFieldVector", 3)
        factor = self.field(r["solver"], "AnalyticPredefinedFactor")
        vector = [v * factor for v in vector]
        require(vector[:2] == [0, 0] and all(math.isfinite(v) for v in vector), "仅支持均匀轴向预置磁场")
        duration = self.field(r["solver"], "SimulationTime")
        pulse = {k: self.field(s, k) for k in ("Trise", "Thold", "Tfall", "Ttotal")}
        require(duration > 0 and pulse["Trise"] >= 0 and pulse["Thold"] >= 0 and pulse["Tfall"] >= 0
                and math.isclose(sum(pulse[k] for k in ("Trise", "Thold", "Tfall")), pulse["Ttotal"], abs_tol=1e-9)
                and duration <= pulse["Ttotal"], "不支持当前时间信号范围或非完整矩形脉冲")
        emission = {"face": self.args(e, "AddFace"), "type": self.args(e, "PICEmissionModel")[0],
                    "species": self.args(e, "ParticleType")[0],
                    "rise_ns": self.field(e, "PICRiseTimeExplosive"),
                    "threshold_V_m": self.field(e, "PICThresholdFieldExplosive"),
                    "residual_V_m": self.field(e, "PICResidualFieldExplosive"),
                    "cutoff": self.field(e, "PICCutoffFactorExplosive")}
        require(emission["rise_ns"] > 0 and emission["threshold_V_m"] >= 0 and emission["residual_V_m"] >= 0,
                "不支持当前发射形成时间或场阈值")
        drive_args = [split_fields(line.strip().split(None, 1)[1]) for line in self.history[r["excitation"]]["code"]
                      if line.strip().lower().startswith(".excitationportmode ") and line.rstrip().endswith('"True"')]
        port = self.args(p, "PortNumber")[0]
        signal = self.args(s, "Name")[0]
        require(len(drive_args) == 1 and drive_args[0] == [port, "1", "1.0", "0.0", signal, "True"]
                and self.args(p, "Type") == ["Voltage"] and self.args(p, "InvertDirection") == ["False"]
                and self.args(s, "SignalType") == ["Rectangular"] and self.args(s, "Periodic") == ["False"]
                and self.args(r["magnetic"], "FieldType") == ["Bconst"]
                and self.args(r["solver"], "ConsiderAnalyticPredefinedField") == ["True"]
                and self.args(r["output"], "PortOnBound") == ["True"]
                and self.args(r["output"], "Orientation") == ["zmax"], "端口、波形或场激活关系不符")
        result = {"port": port, "port_start_mm": start, "port_end_mm": end,
                  "zmin_boundary": "electric",
                  "port_type": "Voltage", "source_radius_mm": self.field(p, "Radius"),
                  "output_number": self.args(r["output"], "LoadContentForModify" if self.family == "a8" else "PortNumber")[0],
                  "output_bound": True, "output_stored_z_mm": self.numbers(r["output"], "Zrange", 2),
                  "output_reference_offset_mm": self.field(r["output"], "ReferencePlaneDistance"),
                  "field_vector_unscaled_T": self.numbers(r["magnetic"], "BFieldVector", 3),
                  "excitation": drive_args[0], "pulse_type": "rectangular",
                  "requested_V": voltage, "pulse_ns": pulse, "duration_ns": duration,
                  "magnetic_T": vector, "magnetic_factor": factor, "emission": emission,
                  "output_modes": self.field(r["output"], "NumberOfModes"),
                  "output_plane": self.args(r["output"], "Orientation")[0],
                  "signal_name": self.args(s, "Name")[0], "history_indices": dict(r)}
        require(result["source_radius_mm"] == 0 and result["output_reference_offset_mm"] == 0,
                "仅支持零半径电压参考线及未平移的输出参考面")
        if "copper" in r:
            values = [scalar(split_fields(l.strip()[6:])[0], self.values, "铜电导率")
                      for l in self.history[r["copper"]]["code"] if l.strip().lower().startswith(".kappa ")]
            require(len(set(values)) == 1 and values[0] > 0, "铜材料电导率不明确")
            result["copper_S_m"] = values[0]
        return result


def source_model(project, overrides=None, *, expected_revision=None, active=()):
    try:
        return bind_source(capture_source(project, expected_revision), overrides, active=active)
    except Unsupported:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError, ArithmeticError) as exc:
        raise Unsupported("工程元数据格式不完整或无法解析，未执行任何工程脚本") from exc


def capture_source(project, expected_revision=None):
    path = Path(project).resolve()
    require(path.suffix.lower() == ".cst" and path.is_file(), "必须提供实际的 .cst 工程文件")
    revision = fingerprint(path)
    if expected_revision is not None:
        require(isinstance(expected_revision, str) and expected_revision.lower() == revision,
                "工程版本与任务绑定的源文件不符，未使用当前路径的其他模型")
    limit = 8*1024*1024
    packed = _packed_entries(path, PROJECT_FILES, verified_limit=limit)
    require(all(key in packed for key in PROJECT_FILES), "CST 包内没有完整的参数表和建模历史")
    data = {}
    other = []
    for key in PROJECT_FILES:
        data[key] = json.loads(packed[key])
        loose = path.with_suffix("") / key
        if loose.is_file():
            require(loose.stat().st_size <= limit, "展开的工程元数据文件过大")
            require(json.loads(loose.read_text(encoding="utf-8-sig")) == data[key],
                    f"工程包与展开目录的 {key} 不一致，需核实源工程版本")
            other.append(key)
    postprocessing = dependencies(path)
    require(fingerprint(path) == revision, "读取期间工程已发生变化")
    return {"file": path.name, "sha256": revision, "data": data, "matched_sidecars": other,
            "postprocessing": postprocessing}


def bind_source(spec, overrides=None, *, active=()):
    """Re-evaluate the exact captured construction history with the final BO coordinates."""
    data = spec["data"]
    hist = data[PROJECT_FILES[1]]
    general, steps = hist.get("general", {}), hist.get("history")
    require(general.get("length") == "mm" and general.get("time") == "ns"
            and general.get("frequency", {}).get("unit") == "GHz", "当前仅支持 mm / ns / GHz 工程")
    require(isinstance(steps, list) and steps, "缺失 CST 建模历史")
    family, identity = identify(steps)
    rows = data[PROJECT_FILES[0]]["parameters"]
    original, _ = resolve(rows, {})
    for row in rows:
        key = row["name"].lower()
        if "value" in row:
            require(math.isclose(number(row["value"], key), original[key], rel_tol=1e-10, abs_tol=1e-12),
                    f"原工程的参数缓存与表达式不符 {key}")
    vals, ledger = resolve(rows, overrides or {})
    for name in active:
        require(name.lower() in vals, f"优化变量 {name} 不在工程的参数表中")
    return Model(family, steps, Inputs(vals), {
        "file": spec["file"], "sha256": spec["sha256"], "family": family, "history_profile": identity,
        "units": {"length": "mm", "time": "ns", "frequency": "GHz", "voltage": "V", "magnetic": "T"},
        "active_variables": list(active), "parameters": ledger, "matched_sidecars": spec["matched_sidecars"],
        "history": [{"index": i, "label": h.get("caption", ""), "hidden": bool(h.get("hidden"))}
                    for i, h in enumerate(steps)],
        "inputs": {k: signature(v) for k, v in data.items()},
        "postprocessing": spec["postprocessing"],
        "cst_version": general.get("version"), "frequency_range": general.get("frequency"),
    })
