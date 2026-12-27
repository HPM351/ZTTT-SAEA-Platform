"""Read only, source-labelled MAGIC diagnostics. Never writes BO metrics."""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

import numpy as np

from .magic_frames import ARRAY, blocks, check, index_frames, read_block, read_toc, values
from .magic_paths import local
from .magic_output import log_summary, UNITS as NATIVE_UNITS, NUMBER
from . import magic_table

NAMES = {
    "inputpower": "输入端口功率", "outputpower": "输出截面功率", "meanoutputpower": "输出截面功率（同面别名）",
    "absorbedpower": "吸收区功率", "outputpowerraw": "输出截面瞬时功率", "modeplanepowerraw": "模式面瞬时功率",
    "modeplanepowermean": "模式面平均功率", "etaportinstant": "瞬时端口效率（带有效性掩码）",
    "akvoltage": "阴阳极电压", "inputvoltage": "输入电压", "emissioncurrent": "发射电流",
    "inputvoltagefeedback": "电压反馈", "targetvoltage": "目标电压", "anodeblockcurrent": "阳极收集电流",
    "feedvoltagemean": "馈线平均电压", "feedcurrentmean": "馈线平均电流",
    "feedvoltageraw": "馈线瞬时电压", "feedcurrentraw": "馈线瞬时电流",
    "inputvoltageraw": "瞬时输入电压", "akvoltageraw": "瞬时阴阳极电压", "emissioncurrentraw": "瞬时发射电流",
    "zinmagnitude": "动态阻抗模值", "zinvalid": "阻抗有效标志", "cavityephi": "腔内方位电场",
    "cavm4": "腔场 m = 4", "cavm3cos": "腔场 m = 3 余弦分量", "cavm3sin": "腔场 m = 3 正弦分量",
    "gapvolts": "间隙电压（驱动线）", "refvolts": "间隙电压（CST 参考方向）",
    "driveamps": "驱动电流（J_DRIVER）", "netflux": "出口全截面净功率", "sourcework": "源功率（驱动功）",
    "emitamps": "发射电流", "oute1": "出口径向电场", "oute2": "出口方位电场",
}
UNITS = {"watts": "W", "volts": "V", "amps": "A", "tesla": "T", "diag_zin": "Ω",
         "coul": "C", "coulombs": "C", "coulomb": "C", "joules": "J", "joule": "J",
         "diag_zvalid": "标记", "diag_eta_port": "无量纲", "target_voltage_trace": "V",
         "diag_cavm4": "V/m", "diag_cavm3cos": "V/m", "diag_cavm3sin": "V/m"}
UNITS.update({name: unit for unit, names in NATIVE_UNITS.items() for name in names})
FREQUENCY = {"hz": 1e-9, "khz": 1e-6, "mhz": .001, "ghz": 1.}
TIME = {"s": 1e9, "sec": 1e9, "second": 1e9, "nanosecond": 1., "ns": 1., "ps": .001,
        "picosecond": .001, "us": 1000., "microsecond": 1000.}
DURATION = re.compile(r"(?im)^\s*DURATION\s+(" + NUMBER + r")\s*([a-z]*)\s*;")
CATALOG_VERSION = 3
GENERATED_TARGETS = {
    "gapvolts": ("FIELD_INTEGRAL E.DL @GAPLINE", "V"),
    "refvolts": ("FIELD_INTEGRAL E.DL @GAPREF", "V"),
    "driveamps": ("FIELD_INTEGRAL J_DRIVER.DA @GAPLINE", "A"),
    "sourcework": ("FIELD_POWER E.J_DRIVER.DV @GAPLINE", "W"),
    "netflux": ("FIELD_POWER S.DA @EXITAREA", "W"),
    "emitamps": ("EMITTED ELECTRON CURRENT @EMITTER", "A"),
    "oute1": ("FIELD E1 @RFOUT", "V/m"), "oute2": ("FIELD E2 @RFOUT", "V/m"),
}


def invalid_generated_traces(catalog):
    """An unambiguous raw trace on the designated object is required for each primary output."""
    invalid = []
    for key, target in GENERATED_TARGETS.items():
        rows = [c for c in catalog["channels"] if c["key"].lower() == key and c["axis"] == "ns"]
        if (len(rows) != 1 or rows[0]["mode"] != "原始" or
                (rows[0]["observable"].upper(), rows[0]["unit"]) != target or
                rows[0]["count"] != catalog["log"].get("steps")):
            invalid.append(key)
    return invalid


def review_with_results(review, catalog):
    """Add measured channel availability to a copy, without changing the submitted manifest."""
    if not review or not review.get("metrics") or not catalog:
        return review
    invalid = set(invalid_generated_traces(catalog))
    metrics = []
    for entry in review["metrics"]:
        missing = [key for key in entry["keys"] if key in invalid]
        metrics.append(dict(entry, missing=missing,
                            status="通道缺失或未核实" if missing else entry["status"]))
    return dict(review, metrics=metrics)


def _unverified_source(item):
    return (item["key"].lower() == "sourcework" and
            (str(item.get("observable", "")).upper(), item.get("unit")) != GENERATED_TARGETS["sourcework"])


def _channel_label(item):
    key = item["key"].lower()
    if key in ("driveamps", "refvolts", "gapvolts", "emitamps", "netflux", "oute1", "oute2") and (
            str(item.get("observable", "")).upper(), item.get("unit")) != GENERATED_TARGETS[key]:
        return f"{key}（对象或单位未核实）"
    return "源功观测（对象或单位未核实）" if _unverified_source(item) else item["label"]


def _commands(text):
    lines = re.sub(r"(?m)!.*$", "", text)
    # Recording interval, scratch file and default options consume no channel numbers.
    return [" ".join(line.split()) for line in re.findall(
        r"(?im)^\s*OBSERVE(?!\s+(?:INTERVAL|FILE|SET_OPTION)\b)\s+[^;]+;", lines)]


def _command_name(cmd):
    parts = cmd.strip(";").upper().split()
    if len(parts) < 4:
        return None
    kind = parts[1]
    if kind in ("FIELD_INTEGRAL", "FIELD_POWER", "FIELD", "FIELD_ENERGY"):
        body = f"{kind} {parts[2]} @{parts[3]}"
    elif (kind in ("EMITTED", "DESTROYED") and len(parts) >= 5 and parts[3] == "ELECTRON"
          and parts[4] in ("CHARGE", "CURRENT", "ENERGY", "POWER", "VOLTAGE")):
        body = f"{kind} ELECTRON {parts[4]} @{parts[2]}"
    elif kind == "RESISTOR" and parts[3] in ("CURRENT", "OHMIC_LOSS"):
        body = f"RESISTOR {parts[3]} @{parts[2]}"
    elif kind == "TRANSFORM":
        body = f"{kind} {parts[2]}"
    else:
        return None
    return body + (",FILTER" if "FILTER" in parts else ",FFT" if "FFT" in parts else "")


def _metadata(title, cmds, axis, unit):
    m = re.fullmatch(r"(.+)-#(\d+)\.(\d+)", title)
    name = m[1] if m else title
    cmd = cmds[int(m[2])-1] if m and 1 <= int(m[2]) <= len(cmds) else ""
    # A suffix is a hint only, never trust the ordinal on its own.
    expected = _command_name(cmd)
    if expected:
        check(expected == name.upper(), f"输入文件与观测对象不一致 · {title}")
    suffix = re.search(r"\bSUFFIX\s+([A-Za-z0-9_$]+)", cmd, re.I) if expected else None
    key = suffix[1] if suffix else title
    fft = ",FFT" in name.upper()
    if fft and axis == "ns":
        key += "_time"
    k = key.lower()
    label = NAMES.get(k, key)
    display_unit = UNITS.get(unit.lower(), unit)
    if name.startswith("FIELD_ENERGY ") and display_unit == "J":
        operand = name.split()[1]
        description = {"EM": "电磁场储能", "ELECTRIC": "电场储能", "MAGNETIC": "磁场储能"}.get(operand)
        if description:
            label = f"{description}（{key}）"
    if name.startswith("EMITTED ELECTRON "):
        if " CHARGE " in name and display_unit == "C":
            label = f"累计发射电荷（{key}）"
        elif " POWER " in name and display_unit == "W":
            label = f"发射功率（{key}）"
        elif " ENERGY " in name and display_unit == "J":
            label = f"累计发射能量（{key}）"
    if re.fullmatch(r"cav\d+ephi", k):
        label = f"第 {int(k[3:-4])} 腔方位电场"
    if axis == "GHz":
        group = "频谱"
    elif fft:
        group = "频谱输入"
    elif k.startswith("zin") or "DIAG_Z" in name:
        group = "动态阻抗"
    elif k.startswith("cavm"):
        group = "模式分析"
    elif k.startswith("cav"):
        group = "腔体电场"
    elif name.startswith("FIELD_ENERGY "):
        group = "其他观测"
    elif name.startswith("FIELD_POWER ") or display_unit == "W" or "eta" in k:
        group = "功率与效率"
    elif name.startswith("FIELD B") or display_unit == "T":
        group = "探针磁场"
    elif name.startswith("FIELD "):
        group = "探针电场"
    elif display_unit in ("V", "A", "C"):
        group = "电压与电流"
    else:
        group = "其他观测"
    mode = "频谱" if axis == "GHz" else "频谱输入" if fft else "滤波" if ",FILTER" in name else (
        "变换" if re.search(r"\b(?:TRANSFORM|DIFFERENTIATE|INTEGRATE)\b", cmd, re.I)
        or name.startswith("TRANSFORM ") else "原始")
    window = re.search(r"\bWINDOW\s+TIME\s+(\S+\s+\S+)", cmd, re.I)
    return dict(title=title, label=label, key=key, group=group, mode=mode, axis=axis, raw_unit=unit,
                unit=display_unit, command=cmd[:800] if expected else "",
                observable=name.split(",")[0], window=window[1] if window else ("全程" if fft else ""))


def _grd_point(header):
    """Keep the solver's rounded component label. No implied sub-cell precision."""
    if len(header) <= 15 or not header[2].upper().startswith("FIELD "):
        return None
    value = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?\s*[A-Za-z]{1,6}"
    m = re.fullmatch(rf"At\s+\(({value}\s*,\s*{value}\s*,\s*{value})\)", header[15].strip(), re.I)
    return m[1] if m else None


def _series(raw):
    h = raw[:2048].decode("ascii").splitlines()
    n, ny, nz = map(int, ARRAY.search(h[6]).groups())
    check(0 < n <= 4_000_000 and ny == nz == 1, "GRD 曲线尺寸异常")
    counts = list(re.finditer(rb"(?m)^[ \t]*"+str(n).encode()+rb"[ \t]*\r*\n(?=[ \t]*[0-9.+-]+\.)", raw[:1600]))
    check(counts, "缺少 GRD 数据起点")
    chunk = raw[counts[-1].end():].split(b"$DMP")[0].strip()
    check(chunk.count(b"\n") == n-1, "GRD 点数与记录头不一致")
    x, y = values(chunk, n*2).reshape(n, 2).T
    check((np.diff(x) > 0).all(), "曲线横坐标不递增")
    domain = re.fullmatch(r"(Time|Frequency)\s*\((\w+)\)", h[8].split("$$$")[0].strip(), re.I)
    check(domain, "GRD 横坐标单位未知")
    time = domain[1].lower() == "time"
    factor = (TIME if time else FREQUENCY).get(domain[2].lower())
    check(factor is not None, "无法换算 GRD 横坐标")
    x = x * factor
    check(np.isfinite(x).all(), "GRD 横坐标溢出")
    return x, y, "ns" if time else "GHz", h[10].split("$$$")[0].strip()


def downsample(x, y, limit):
    """Min/max per bucket with endpoints. Statistics always use native samples."""
    if len(x) <= limit:
        return np.arange(len(x))
    edges = np.linspace(1, len(x)-1, (limit-2)//2+1, dtype=int)
    idx = [0, len(x)-1]
    for a, b in zip(edges, edges[1:]):
        idx.extend((a + int(y[a:b].argmin()), a + int(y[a:b].argmax())))
    return np.unique(np.asarray(idx, dtype=int))


def trace_extent(x):
    """Index only the abscissa and record count, never time-domain statistics."""
    return dict(count=len(x), xmin=float(x[0]), xmax=float(x[-1]))


def validate_window(left, right):
    check(left is not None and right is not None and math.isfinite(left) and
          math.isfinite(right) and 0 <= left < right,
          "请手动选择完整的时间区间，起点不能小于 0，终点须大于起点。")


def summary(x, y, axis):
    """Native spectrum, or a complete, explicitly selected time window."""
    result = dict(trace_extent(x), min=float(y.min()), max=float(y.max()))
    if axis == "GHz":
        peak = int(np.argmax(np.abs(y)))
        if y[peak] != 0:
            result["peak_ghz"] = float(x[peak])
            result["edge_peak"] = peak in (0, len(y)-1)
    elif len(x) >= 2:
        result.update(mean=float(np.dot(np.diff(x)/(x[-1]-x[0]), (y[:-1]*.5 + y[1:]*.5))))
    return result


def _index_grd(deck, cmds, log, table=None, *, toc=None):
    path = deck.with_suffix(".grd")
    with path.open("rb") as fp:
        head = fp.read(1000).decode("latin1")
    match = re.search(r"(?im)^\s*File:\s*([^\r\n]+)", head)
    check(match and Path(match[1].strip()).name.casefold() == deck.name.casefold(), "GRD 与 M3D 文件名不符")
    channels, windows = [], {}
    columns = {t["title"]: t for t in table[0]} if table else {}
    for h, data, start, end, _ in blocks(path, b"OBSERVE"):
        check(len(channels) < 1024, "观测通道过多")
        raw = data[start:end]
        x, y, axis, unit = _series(raw)
        item = _metadata(h[2], cmds, axis, unit)
        item.update(source="GRD")
        if position := _grd_point(h):
            item["grd_location"] = position
        other = columns.pop(h[2], None)
        if other is not None:
            check(other["unit"] == item["unit"], "GRD 与观测表的列单位不同")
            magic_table.corroborate([other], table[1], {h[2]: (x, y)})
            item["corroborated"] = True
        item.update(trace_extent(x) if axis == "ns" else summary(x, y, axis), id="c"+str(len(channels)),
                    loc=[start, end-start, hashlib.sha256(raw).hexdigest()])
        if axis == "ns" and log.get("em_run_ns"):
            step = log.get("step_ns") or 0
            check(x[-1] <= log["em_run_ns"]+max(step*1.2, 1e-6), "GRD 时间超出日志时长")
            if item["mode"] != "频谱输入" and log.get("steps") == len(x):
                check(abs(x[-1]-log["em_run_ns"]) < max(step*1.2, 1e-6), "GRD 与日志结束时间不符")
        if item["mode"] == "频谱输入":
            windows[item["observable"]] = [float(x[0]), float(x[-1])]
        if axis == "GHz":
            item["window_ns"] = windows.get(item["observable"])
        channels.append(item)
    check(not columns, "GRD 缺少观测表中的记录")
    check(channels, "GRD 中未找到可读取的 OBSERVE 曲线")
    if toc is not None and toc["OBSERVE"]:
        check([title for _, title in toc["OBSERVE"]] == [c["title"] for c in channels],
              "TOC 观测清单与 GRD 不符")
    return channels


def _log(deck, text, requested_ns):
    # The native DURATION argument is in seconds when no unit suffix is given.
    durations = DURATION.findall(re.sub(r"(?m)!.*$", "", text))
    if len(durations) == 1:
        value, unit = durations[0]
        stated = float(value.upper().replace("D", "E")) * TIME.get(unit.lower() or "s", 0)
        if requested_ns and stated:
            check(math.isclose(requested_ns, stated, rel_tol=1e-9), "M3D 与提交时长不符")
        elif not requested_ns:
            requested_ns = stated
    check(math.isfinite(requested_ns or 0) and (requested_ns or 0) >= 0, "时长无效")
    log = deck.with_suffix(".log")
    check(log.is_file() and log.stat().st_size <= 256*1024**2, "缺少与输入同名的日志或日志过大")
    with log.open("rb") as f:
        header = f.read(65536).decode("latin1")
    filename = re.search(r"(?im)^\s*Input File:\s*([^\n\r]+)", header)
    check(filename and Path(filename[1].strip()).name.casefold() == deck.name.casefold(), "LOG 与 M3D 文件名不符")
    info = log_summary(log, requested_ns or 0.)
    info["complete"] = bool(info["success_marker"] and not info["error_marker"] and info["full_duration"])
    return info


def build_catalog(deck, requested_ns=None, *, submitted=False):
    deck = Path(deck)
    check(deck.is_file() and 0 < deck.stat().st_size <= 32*1024**2, "缺少 M3D 输入或文件过大")
    text = deck.read_text("latin1")
    log = _log(deck, text, requested_ns)
    warnings = []
    if log.get("failure"):
        if submitted:
            # A 7.47 abort can exit with code 0 and leave an empty GRD.
            # Report the solver error before attempting to index that file.
            raise ValueError(log["failure"])
        warnings.append(log["failure"])
    if not log["complete"]:
        warnings.append("日志未能证实完整时长及正常结束，仅显示已读到的观测，不作为完整复核。")
    commands = _commands(text)
    try:
        toc = read_toc(deck)
        table = None
        grd = deck.with_suffix(".grd")
        if (deck.parent/"Observe_Table.txt").is_file():
            table = magic_table.parse_table(deck, commands, log)
        if grd.is_file():
            channels = _index_grd(deck, commands, log, table, toc=toc)
        else:
            check(table, "缺少 ASCII GRD 或可核对的 Observe_Table.txt")
            channels = table[0]
            warnings.append("仅找到 WRITE_TABLE 时序，未补造原生频谱或缺失通道。")
    except (ValueError, OSError, IndexError, OverflowError) as exc:
        # External imports may keep usable partial traces. If there are none,
        # do not hide the original solver abort behind a truncated-file error.
        if log.get("failure"):
            raise ValueError(f"{log['failure']} 观测文件读取失败 · {str(exc)[:180]}") from exc
        raise
    if log.get("steps") and any(c["axis"] == "ns" and c["mode"] != "频谱输入"
                                and c["count"] < log["steps"] for c in channels):
        warnings.append("部分时序的采样点少于日志步数，请核实采样间隔与有效时间。")
    if any(c["key"].lower() == "meanoutputpower" for c in channels):
        warnings.append("同一输出截面的 OutputPower 与 MeanOutputPower 分开保留，不能相加。")
    polar = bool(re.search(r"(?im)^\s*SYSTEM\s+POLAR\s*;", text))
    seq, conflicts = [], []
    for ext, kind in ((".fld", "SOLIDFILL"), (".par", "PHASESPACE")):
        path = deck.with_suffix(ext)
        if not path.is_file():
            if toc and toc[kind]:
                warnings.append(f"未随附 {ext}，TOC 记录了 {len(toc[kind])} 帧。")
            continue
        try:
            seq.extend(index_frames(path, polar, toc=toc, log=log))
        except (ValueError, IndexError, OverflowError, OSError) as exc:
            conflicts.append(ext)
            warnings.append(f"{ext} 核对失败，已隔离该附件，不显示其中的帧。原文件保留。{str(exc)[:140]}")
    if seq and toc is None:
        warnings.append("缺少 TOC，无法逐帧核实观测对象和归属。帧仅供查看。")
    counts = dict(time=sum(c["axis"] == "ns" for c in channels),
                  frequency=sum(c["axis"] == "GHz" for c in channels),
                  field=sum(s["count"] for s in seq if s["kind"] == "field"),
                  particles=sum(s["count"] for s in seq if s["kind"] == "particles"))
    return dict(version=CATALOG_VERSION, deck=deck.name, polar=polar, log=log, counts=counts, warnings=warnings,
                frame_conflicts=conflicts, has_toc=toc is not None,
                channels=channels, sequences=seq)


def public_catalog(catalog):
    # Pre-selection archives may carry automatically computed full-trace values.
    # Filter a copy for both the workbench and exports. Never rewrite the source.
    def channel(item):
        hidden = {"loc"}
        if item["axis"] == "ns":
            hidden.update(("min", "max", "mean"))
        return {k: v for k, v in item.items() if k not in hidden}

    warnings = list(catalog.get("warnings", []))
    if catalog.get("version", 1) < 2 and catalog["sequences"]:
        warnings.append("旧索引未逐帧核对 TOC，场与粒子附件归属待核实。外部记录可重新导入同一套原文件以复查。")
    if any(_unverified_source(item) for item in catalog["channels"]):
        warnings.append("sourcework 未匹配 gapline 驱动观测及单位，保留原始曲线，不据此汇总驱动功率。")
    return {**catalog, "warnings": warnings,
            "channels": [dict(channel(item), label=_channel_label(item)) for item in catalog["channels"]],
            "sequences": [{k: v for k, v in item.items() if k != "frames"}
                          for item in catalog["sequences"]]}


def select_trace(deck, item, left=None, right=None, *, table=None, trace_metadata=None):
    if item.get("source") == "TXT":
        _, _, data, digest = table if table is not None else magic_table.read_table(local(deck.parent/"Observe_Table.txt"))
        check(digest == item["table_hash"], "观测表在导入后发生变化")
        x, y = data[:, 0], data[:, item["table_column"]]
    else:
        raw = read_block(local(deck.with_suffix(".grd")), item["loc"])
        x, y, _, _ = _series(raw)
        if trace_metadata is not None:
            # Pre-v3 catalogues can recover this label on demand from the same
            # hash-checked record as the curve, without reimporting or writing.
            h = [v.strip() for v in raw[:2048].decode("ascii").splitlines()[:19]]
            position = _grd_point(h)
            if position:
                trace_metadata["grd_location"] = position
    a = 0 if left is None else int(np.searchsorted(x, left))
    b = len(x) if right is None else int(np.searchsorted(x, right, side="right"))
    check(b > a, "所选区间内没有记录")
    return x[a:b], y[a:b]


def curve(deck, item, limit, left=None, right=None):
    requested = left is not None or right is not None
    if item["axis"] == "ns" and requested:
        validate_window(left, right)
    metadata = {}
    x, y = select_trace(deck, item, left, right, trace_metadata=metadata)
    idx = downsample(x, y, limit)
    result = dict(id=item["id"], x=x[idx].tolist(), y=y[idx].tolist(), **trace_extent(x), **metadata)
    if item["axis"] == "GHz":
        result.update(summary(x, y, "GHz"))
    elif requested:
        result.update(requested_window_ns=[left, right], covered=_coverage(x, left, right))
        if result["covered"]:
            result.update(summary(x, y, "ns"))
    return result


def _coverage(x, left, right):
    if len(x) < 2:
        return False
    dt = float(np.median(np.diff(x)))
    return bool(abs(x[0]-left) <= 1.1*dt and abs(x[-1]-right) <= 1.1*dt and np.max(np.diff(x)) < dt*1.6)


def field_spectrum(deck, item, left=None, right=None, limit=2400):
    """Local FFT of a named time-domain E-field probe, never of power or impedance."""
    validate_window(left, right)
    check(item["axis"] == "ns" and item["unit"] == "V/m" and
          re.match(r"^FIELD E[123] @", item["observable"], re.I) and item["mode"] == "原始",
          "仅支持原始电场探针时序")
    x, y = select_trace(deck, item, left, right)
    check(len(x) >= 32 and _coverage(x, left, right), "时间窗覆盖不足或少于 32 个样本")
    dt = float((x[-1]-x[0])/(len(x)-1))
    check(np.allclose(np.diff(x), dt, rtol=.02, atol=1e-12), "采样时间不均匀，无法直接做 FFT")
    check(np.ptp(y) > 0, "电场恒定，没有可报告的频谱")
    # x in ns -> frequency in GHz. Coherent-gain correction gives single-sided
    # amplitude in V/m, not the solver's native spectral-density units.
    win = np.hanning(len(y))
    amp = np.abs(np.fft.rfft((y - np.mean(y))*win))/win.sum()
    amp[1:None if len(y) % 2 else -1] *= 2.
    check(np.isfinite(amp).all(), "频谱值溢出")
    freq = np.fft.rfftfreq(len(y), d=dt)
    k = int(np.argmax(amp[1:]))+1
    peak = float(freq[k]) if 1 < k < len(freq)-1 and amp[k] > 0 else None
    idx = downsample(freq, amp, limit)
    return dict(x=freq[idx].tolist(), y=amp[idx].tolist(), samples=len(y), bin_ghz=float(freq[1]),
                start_ns=float(x[0]), end_ns=float(x[-1]), peak_ghz=peak,
                amplitude=float(amp[k]) if peak is not None else None)


def window_statistics(deck, catalog, left=None, right=None):
    """Compute interval port balance only with matched raw sample grids.

    Never conflate E.J_DRIVER.DV with incident power, subtract another
    surface, average masked instantaneous efficiencies or infer a CST score.
    """
    validate_window(left, right)
    rows, pair, table = [], {}, None
    for item in catalog["channels"]:
        if item["axis"] != "ns" or item["unit"] != "W" or item["group"] != "功率与效率":
            continue
        if left > item["xmax"] or right < item["xmin"]:
            continue
        if item.get("source") == "TXT" and table is None:
            table = magic_table.read_table(local(deck.parent/"Observe_Table.txt"))
        x, y = select_trace(deck, item, left, right, table=table)
        if len(x) < 2:
            continue
        covered = _coverage(x, left, right)
        val = summary(x, y, "ns") if covered else trace_extent(x)
        # Same peak deviation convention as the CST metric, reported separately
        # from the integral average. Zero mean has no relative deviation.
        if covered and len(x) > 10:
            sample_mean = float(np.mean(y))
            deviation = float(np.max(np.abs(y-sample_mean)))
            fraction = deviation / abs(sample_mean) if sample_mean else None
            if math.isfinite(deviation) and math.isfinite(sample_mean):
                val.update(fluc_abs=deviation, sample_mean=sample_mean,
                           fluc_rel=fraction if fraction is not None and math.isfinite(fraction) else None)
        rows.append(dict(id=item["id"], label=_channel_label(item), name=item["key"],
                         covered=bool(covered), **val))
        k = item["key"].lower()
        if covered and item["mode"] == "滤波" and (k, item["observable"].upper()) in {
                ("inputpower", "FIELD_POWER S.DA @LEFTPORT"),
                ("outputpower", "FIELD_POWER S.DA @OUTPUT_PLANE")}:
            # A sign-changing input can integrate to a residual of only a few
            # floating-point units. Compare to the integral of |P|, never to a
            # fixed power threshold that would suppress small valid signals.
            scale = summary(x, np.abs(y), "ns")["mean"] if k == "inputpower" else 0.
            pair.setdefault(k, []).append((x, val["mean"], scale, re.search(
                r"\bFILTER\s+STEP\s+(\S+)", item["command"].upper())))
    ratio = None
    if all(len(pair.get(key, [])) == 1 for key in ("inputpower", "outputpower")):
        a, pin, scale, fa = pair["inputpower"][0]
        b, pout, _, fb = pair["outputpower"][0]
        if (catalog["log"]["complete"] and pin > 32*np.finfo(float).eps*scale
                and fa and fb and fa[1] == fb[1] and np.array_equal(a, b)):
            value = 100*pout/pin
            if math.isfinite(value):
                ratio = dict(percent=value, start_ns=float(a[0]), end_ns=float(a[-1]), samples=len(a))
    check(rows, "该时间窗没有足够的功率采样")
    return dict(rows=rows, port_ratio=ratio, complete=catalog["log"]["complete"],
                requested_window_ns=[left, right])
