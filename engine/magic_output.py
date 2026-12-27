"""Offline, conservative readout of MAGIC3D LOG and WRITE_TABLE diagnostics.

Only the diagnostics requested in verify.m3d are accepted. Never estimate a
CST modal efficiency or award a design score from net power or peak location.
"""
from array import array
import math
from pathlib import Path
import re

import numpy as np

# The MAGIC manual's Observe_Table example has two tab-delimited header
# records. A title need not contain the MCL SUFFIX, so match the observable
# *and* its object, plus units. Never silently bind by column position.
TIME = {"s": 1e9, "sec": 1e9, "second": 1e9, "seconds": 1e9, "ns": 1., "ps": .001}
UNITS = {"A": {"a", "amp", "amps", "ampere", "amperes"}, "V": {"v", "volt", "volts"},
         "W": {"w", "watt", "watts"},
         "V/m": {"v/m", "volt/m", "volts/m", "volt/meter", "volts/meter", "v/meter"}}
# Match the entire quantity, component and object name. Extra CST probes can
# have the same units and similar names. A filtered trace is not a raw trace.
FIELDS = {
    "gapvolts": ("间隙电压（驱动线）", "V", r"(?:field_integral )?e\.dl (?:at |@)gapline"),
    "refvolts": ("间隙电压（CST 参考方向）", "V", r"(?:field_integral )?e\.dl (?:at |@)gapref"),
    "driveamps": ("驱动电流", "A", r"(?:field_integral )?j_driver\.da (?:at |@)gapline"),
    "sourcework": ("源功率 E·J_driver 积分", "W", r"(?:field_power )?e\.j_driver\.dv (?:at |@)gapline"),
    "netflux": ("出口全截面净功率 S·dA", "W", r"(?:field_power )?s\.da (?:at |@)exitarea"),
    "emitamps": ("阴极发射电流", "A", r"emitted (?:electron )?current (?:on |at |@)emitter"),
    "oute1": ("出口半径中点径向电场", "V/m", r"(?:field )?(?:e1|er|erho) (?:at |@)rfout"),
    "oute2": ("出口半径中点方位电场", "V/m", r"(?:field )?(?:e2|ephi) (?:at |@)rfout"),
}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EDed][+-]?\d+)?"


def _finite(raw):
    normalized = re.sub(r"(\d\.\d{5,})([+-]\d{3})$", r"\1E\2", raw.strip().upper().replace("D", "E"))
    value = float(normalized)
    if not math.isfinite(value):
        raise ValueError("数值溢出或非有限")
    return value


def log_summary(path, requested_ns):
    """The success banner also occurs in one-step or short initialization runs."""
    info = dict(success_marker=False, error_marker=False, full_duration=False,
                requested_ns=requested_ns, em_run_ns=None, step_ns=None, steps=None)
    checks = (("step_ns", r"EM\s+Time\s+step"), ("em_run_ns", r"EM\s+run\s+time"),
              ("steps", r"Number\s+of\s+time\s+steps"))
    patterns = [(k, re.compile(r"^\s*"+key+r"\s*=\s*("+NUMBER+r")\s*$", re.I)) for k, key in checks]
    with Path(path).open("r", encoding="ascii", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            if re.search(r"\*+\s*(?:fatal\s+)?error\s*\*+|^\s*(?:fatal error|abnormal termination|"
                          r"execution terminated by abort|\*+\s*(?:abort|error in routine|error is|failure using|"
                          r"contiguous perimeter violation))\b",
                         line, re.I):
                info["error_marker"] = True
                info.setdefault("error_line", line.strip()[:200])
                if re.search(r"\b(?:Expand_Groups|allocating groups|dynamic area cannot be reserved)\b", line, re.I):
                    info["failure"] = ("MAGIC 分配宏粒子存储空间失败，求解已中止。请检查 LOG 中的 "
                                       "Expand_Groups、发射采样和求解器地址空间。")
                elif re.match(r"^\s*\*+\s*Contiguous perimeter violation\b", line, re.I):
                    info["failure"] = ("MAGIC 未通过计算区域边界检查（Contiguous perimeter violation）。"
                                       "请核对外边界是否闭合，以及计算区域是否被导体完全填满。")
                elif "failure" not in info:
                    info["failure"] = "MAGIC 日志报告异常终止 · " + info["error_line"]
            if re.fullmatch(r"[\s*]*Simulation completed successfully\.?[\s*]*", line, re.I):
                info["success_marker"] = True
            for key, pattern in patterns:
                match = pattern.match(line)
                if match:
                    number = _finite(match[1])
                    if key == "steps":
                        if not number.is_integer() or not 0 < number <= 2**63:
                            raise ValueError("日志步数无效")
                        info[key] = int(number)
                    else:
                        info[key] = _finite(str(number * 1e9))
    dt, actual, steps = info["step_ns"], info["em_run_ns"], info["steps"]
    if dt and dt > 0 and actual and steps and steps > 1 and requested_ns > 0:
        info["full_duration"] = (abs(actual-requested_ns) <= dt*1.05 + requested_ns*1e-7 and
                                 math.isclose(dt * steps, actual, rel_tol=2e-6))
    return info


def _row(line):
    return [cell.strip().strip('"').strip() for cell in line.strip().split("\t")]


def _headers(titles, units):
    if len(titles) != len(units) or len(titles) < 2 or len(titles) > 64:
        raise ValueError("列标题、单位数量不一致或没有制表符")
    unit = re.sub(r"[\s()\[\]{}]", "", units[0].lower()).removeprefix("time")
    if titles[0].lower() != "time" or unit not in TIME:
        raise ValueError("时间轴或时间单位无法核实")
    selected, ignored = {}, []
    for i, (title, raw_unit) in enumerate(zip(titles[1:], units[1:]), 1):
        norm = re.sub(r"\s+", " ", title.lower())
        norm = re.sub(r"\s*@\s*", " @", norm)
        norm = re.sub(r"-#\d+\.\d+$", "", norm)
        u = re.sub(r"[\s()\[\]{}]", "", raw_unit.lower())
        matches = [key for key, (_, _, pattern) in FIELDS.items()
                   if norm in (key, "obs$"+key) or re.fullmatch(pattern, norm)]
        if not matches:
            ignored.append(title[:100])
            continue
        key = matches[0]
        if len(matches) > 1 or key in selected:
            raise ValueError("有重复或歧义列 " + title[:80])
        if u not in UNITS[FIELDS[key][1]]:
            raise ValueError("列单位不符 " + title[:80]+" "+raw_unit[:40])
        selected[key] = i
    if not selected:
        raise ValueError("未找到可核验的诊断列")
    return TIME[unit], selected, ignored


def _peak(t, y):
    """Diagnostic only. Never run FFT on power, never identify a port mode."""
    if len(t) < 32 or np.ptp(y) == 0:
        return None
    dt = float((t[-1]-t[0])/(len(t)-1))
    if not np.allclose(np.diff(t), dt, rtol=.02, atol=1e-12):
        return None
    freq = np.fft.rfftfreq(len(y), d=dt)
    mag = np.abs(np.fft.rfft((y-np.mean(y))*np.hanning(len(y))))
    index = int(np.argmax(mag[1:]))+1
    if index < 2 or index == len(mag)-1 or not mag[index] > 0:
        return None
    return {"GHz": float(freq[index]), "bin_GHz": float(freq[1]), "samples": len(t),
            "method": "去均值、Hann 窗、单边 FFT 最大谱线。只代表此处的场分量。"}


def table_summary(path, start_ns, duration_ns):
    """Bound memory and carry the actual sampled time range even for a partial table."""
    time = array("d")
    with Path(path).open("r", encoding="utf-8-sig", errors="replace") as f:
        lines = (s for s in f if s.strip())
        titles, units = _row(next(lines, "")), _row(next(lines, ""))
        scale, indices, ignored = _headers(titles, units)
        columns = {k: array("d") for k in indices}
        for n, line in enumerate(lines, 3):
            if n > 4_000_002 or len(line) > 16384:
                raise ValueError("观测表超过自动读取上限，原始文件已保留")
            row = _row(line)
            if len(row) != len(titles):
                raise ValueError(f"观测表第 {n} 行不完整")
            try:
                t = _finite(row[0]) * scale
                if not math.isfinite(t) or t < 0 or (time and t <= time[-1]):
                    raise ValueError("时间轴无效或非递增")
                time.append(t)
                for key, i in indices.items():
                    columns[key].append(_finite(row[i]))
            except ValueError as exc:
                raise ValueError(f"观测表第 {n} 行数据无效") from exc
    if len(time) < 2:
        raise ValueError("缺少有效时间序列")
    t = np.frombuffer(time, dtype="d")
    dt = np.diff(t)
    stride = float(np.median(dt))
    start = 0. if start_ns is None else float(start_ns)
    # Keep older six-column diagnostic tables readable. Generated runs are
    # always checked against the full set in invalid_generated_traces().
    extra = {"refvolts", "driveamps"}
    required = [k for k in FIELDS if k not in extra or extra.intersection(indices)]
    info = dict(rows=len(t), start_ns=time[0], end_ns=time[-1], step_ns=stride,
                requested_window_ns=[start, duration_ns], ignored_columns=ignored, readings={},
                missing=[k for k in required if k not in indices], window_covered=False)
    # Permit at most one sample of endpoint rounding. Do not extrapolate or
    # silently shorten the configured window to fit a truncated simulation.
    if (not 0 <= start < duration_ns or time[0] > start+1.05*stride or
            abs(time[-1]-duration_ns) > 1.05*stride+duration_ns*1e-7 or
            np.max(dt) > stride*1.6):
        return info
    lo = int(np.searchsorted(t, start))
    hi = int(np.searchsorted(t, duration_ns, side="right"))
    x = t[lo:hi]
    if len(x) < 2:
        return info
    info.update(window_covered=True, samples=len(x), actual_window_ns=[float(x[0]), float(x[-1])])
    delta = np.diff(x)
    with np.errstate(over="raise", invalid="raise"):
        for key, values in columns.items():
            label, unit, _ = FIELDS[key]
            y = np.frombuffer(values, dtype="d")[lo:hi]
            avg = float(np.sum(delta*(y[1:]+y[:-1])*.5)/(x[-1]-x[0]))
            row = dict(label=label, column=titles[indices[key]][:100], unit=unit, mean=avg,
                       min=float(np.min(y)), max=float(np.max(y)))
            if key in ("oute1", "oute2"):
                row["peak"] = _peak(x, y)
            info["readings"][key] = row
    return info


def collect(folder, start_ns, requested_ns):
    """Read only known files from this attempt. Partial evidence is useful but labelled."""
    result = {"log": None, "table": None, "issues": []}
    issues = result["issues"]
    for key, filename in (("log", "verify.log"), ("table", "Observe_Table.txt")):
        path = Path(folder)/filename
        if path.is_symlink() or not path.is_file():
            issues.append("缺少本次 "+filename)
            continue
        try:
            if key == "log":
                log = result[key] = log_summary(path, requested_ns)
                if not log["success_marker"] or log["error_marker"]:
                    issues.append("MAGIC 日志报错或缺少正常结束标记")
                if not log["full_duration"]:
                    issues.append("无法证实完整的仿真时长和步数")
            else:
                table = result[key] = table_summary(path, start_ns, requested_ns)
                if not table["window_covered"]:
                    issues.append("观测表未覆盖任务统计窗或存在时间缺口，未计算汇总值")
                if table["missing"]:
                    issues.append("缺少诊断列 " + "、".join(table["missing"]))
        except (ArithmeticError, OSError, ValueError) as exc:
            issues.append(f"{filename} 无法可靠读取，{str(exc)[:180]}")
    log, table = result["log"], result["table"]
    if log and table and table["window_covered"] and log["em_run_ns"] is not None:
        # The last stored sample can be one sampling interval before the final step.
        # Do not combine a truncated solver run with a full table from another run.
        dt = max(log["step_ns"] or 0., 0.)
        end, actual = table["end_ns"], log["em_run_ns"]
        slack = max(1e-7*requested_ns, 1e-12)
        if (end > actual + dt*1.05 + slack or actual-end > table["step_ns"]*1.05 + slack
                or (dt and table["step_ns"] < dt*.98)):
            for key in ("actual_window_ns", "samples"):
                table.pop(key, None)
            table.update(window_covered=False, readings={}, time_conflict=True)
            issues.append("观测表的时间范围或采样间隔与本次日志冲突，已保留原表并撤去汇总值")
    return result
