"""Random access reader for MAGIC3D ASCII DMP grids and particle snapshots.

An index contains offsets, never user supplied filenames. Fields are Fortran
arrays (first coordinate varies fastest). PAR pairs are already in plot
coordinates, including X,Y plots in a polar run.
"""
from __future__ import annotations

import hashlib
import math
import mmap
import re
import warnings
from pathlib import Path

import numpy as np

MARK = b"$DMPSTARTBLOCK"
MAX_BLOCK = 192 * 1024**2
ARRAY = re.compile(r"ARRAY_\s*(\d+)_BY_\s*(\d+)_BY_\s*(\d+)")
NO_E = re.compile(rb"(\d\.\d{5,})([+-]\d{3})(?=\s|$)")


def check(ok, issue):
    if not ok:
        raise ValueError(issue)


def blocks(path, kind):
    """Yield a view locator and metadata. Do not retain mapped buffers."""
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        check(re.match(rb"!DMP FORMAT:\s*ASCII\b[^\n]*TYPE:\s*" + path.suffix[1:].upper().encode() + rb"\b",
                       data[:140]), f"{path.name} 需要 MAGIC ASCII 格式")
        at = data.find(MARK)
        check(at >= 0, f"{path.name} 没有记录块")
        count = 0
        while at >= 0:
            start = at + len(MARK)
            at = data.find(MARK, start)
            end = len(data) if at < 0 else at
            header = data[start:min(start + 2048, end)].splitlines()
            check(len(header) >= 2 and header[1].split(), "记录头不完整")
            if header[1].split()[0] != kind:
                continue
            count += 1
            check(count <= 150_000 and 0 < end-start <= MAX_BLOCK, "记录过多或单块超过 192 MiB")
            h = [s.decode("ascii").strip() for s in header[:19]]
            check(len(h) >= 13 and ARRAY.search(h[6]), f"{path.name} 缺少尺寸元数据")
            stamp = float(h[1].split()[1].replace("D", "E")) * 1e9
            check(math.isfinite(stamp), "帧时间无效")
            yield h, data, start, end, stamp


def values(raw, expected):
    text = raw.replace(b"D", b"E").strip()
    # Legacy Fortran G format may write 0.413631282-104 instead of E-104.
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        try:
            a = np.fromstring(text, sep=" ")
        except (ValueError, DeprecationWarning):
            a = ()
        if len(a) != expected:
            try:
                a = np.fromstring(NO_E.sub(rb"\1E\2", text), sep=" ")
            except (ValueError, DeprecationWarning) as exc:
                raise ValueError("记录含无法识别的数值") from exc
    check(len(a) == expected and np.isfinite(a).all(), "数值数目不符或含非有限值")
    return a


def read_block(path, location):
    start, length, digest = location
    check(start >= 0 and 0 < length <= MAX_BLOCK, "记录偏移无效")
    with path.open("rb") as f:
        f.seek(start)
        raw = f.read(length)
    check(len(raw) == length and hashlib.sha256(raw).hexdigest() == digest, "归档记录已改变，请重新导入")
    return raw


def _axis(line):
    bounds = re.search(r"\$\$\$RANGE\(\s*([^,]+),\s*([^,]+),", line)
    check(bounds, "缺少图轴范围")
    limits = [float(x.replace("D", "E")) for x in bounds.groups()]
    check(all(map(math.isfinite, limits)) and limits[0] < limits[1], "图轴范围无效")
    return dict(label=line.split("$$$")[0].strip(), limits=limits)


def read_toc(deck):
    """Read only the ASCII index. Never execute TOC commands."""
    path = deck.with_suffix(".toc")
    if not path.is_file():
        return None
    check(path.stat().st_size <= 64*1024**2, "TOC 文件过大")
    text = path.read_text("latin1")
    for owner in re.findall(r'(?im)^[ \t]*AFILE\s*=\s*"([^"\r\n]+)"', text):
        check(Path(owner.strip().removesuffix(".")).name.casefold() == deck.stem.casefold(),
              "TOC 所属文件与 M3D 不符")
    entries = {"OBSERVE": [], "SOLIDFILL": [], "PHASESPACE": []}
    for m in re.finditer(r"(?im)^[ \t]*DRAW\s+'AFILE'\s+(OBSERVE|SOLIDFILL|PHASESPACE)\s+"
                         r'(\S+)\s+"([^"\r\n]+)"', text):
        kind, stamp, title = m.groups()
        rows = entries[kind.upper()]
        check(len(rows) < 150_000, "TOC 记录过多")
        time = float(stamp.upper().replace("D", "E")) * 1e9
        check(math.isfinite(time), "TOC 帧时间无效")
        rows.append((time, title.strip()))
    return entries


def _grid_identity(data, start, end, nx, ny):
    """Compare actual axes, including nonuniform spacing, within one fixed observation plane."""
    check(nx > 0 and ny > 0 and nx * ny <= 2_000_000, "场网格维度异常")
    size = nx + ny + 2
    # Only scan the grid header here. Parse the complete field when a frame is displayed.
    head = data[start:min(end, start + 2048 + 48 * size)].split(b"\n", 19)
    check(len(head) == 20, "场记录被截断")
    words = head[-1].split(None, size)
    check(len(words) > size, "场坐标或场量缺失")
    vec = values(b" ".join(words[:size]), size)
    check(vec[0] == nx and vec[nx+1] == ny, "场坐标维数不符")
    check((np.diff(vec[1:nx+1]) > 0).all() and (np.diff(vec[nx+2:]) > 0).all(), "非递增网格")
    return hashlib.sha256(vec.tobytes()).hexdigest()


def index_frames(path: Path, polar: bool, *, toc=None, log=None):
    field = path.suffix.lower() == ".fld"
    kind = "SOLIDFILL" if field else "PHASESPACE"
    expected = toc[kind] if toc is not None else None
    stop = (log or {}).get("em_run_ns") or (log or {}).get("requested_ns")
    tolerance = max(((log or {}).get("step_ns") or 0)*1.05, 1e-6)
    out = {}
    count = 0
    for h, data, start, end, time in blocks(path, kind.encode()):
        check(time >= 0 and (not stop or time <= stop+tolerance), "帧时间超出日志范围")
        if expected is not None:
            check(count < len(expected), "帧数超过 TOC 清单")
            stamp, label = expected[count]
            check(math.isclose(stamp, time, rel_tol=2e-9, abs_tol=1e-9)
                  and label.split() == h[2].split(), f"第 {count+1} 帧的时间、对象或截面与 TOC 不符")
        count += 1
        title = re.sub(r"-#\d+$", "", h[2].split("$$$")[0].strip())
        plane = h[2].partition("$$$")[2].strip()
        note = next((s for s in h[13:18] if s.startswith(("Plane ", "Window "))), "")
        x, y = _axis(h[8]), _axis(h[10])
        unit = re.search(r"\(([^()]+)\)\s+at\s", h[12], re.I) if field else None
        key = (title, plane, note, x["label"], y["label"])
        nx, ny, nz = map(int, ARRAY.search(h[6]).groups())
        if field:
            check(nz == 1, "仅支持二维场分布")
            grid = _grid_identity(data, start, end, nx, ny)
        else:
            check(ny == nz == 1 and nx <= 3_000_000, "粒子维度异常")
        if key not in out:
            check(len(out) < 512, "不同截面过多")
            out[key] = dict(id=("f" if field else "p")+str(len(out)),
                            kind="field" if field else "particles", title=title, plane=plane, note=note,
                            x=x, y=y, unit=unit[1] if unit else "",
                            polar=bool(field and polar and "X1_AND_X2" in plane), frames=[])
            if field:
                out[key].update(grid_sha256=grid, shape=[nx, ny])
        item = out[key]
        if field:
            check(item["grid_sha256"] == grid and item["unit"] == (unit[1] if unit else ""),
                  "同一截面的场网格或单位发生变化")
        for axis, meta in (("x", x), ("y", y)):
            low, high = item[axis]["limits"]
            item[axis]["limits"] = [min(low, meta["limits"][0]), max(high, meta["limits"][1])]
        digest = hashlib.sha256(memoryview(data)[start:end]).hexdigest()
        item["frames"].append([time, start, end-start, digest])
    check(count > 0 and (expected is None or count == len(expected)), "帧数与 TOC 不符或缺少可读取的帧")
    for item in out.values():
        frames = item["frames"]
        frames.sort(key=lambda f: f[0])
        item.update(count=len(frames), start_ns=frames[0][0], end_ns=frames[-1][0])
    return list(out.values())


def frame(path, series, pos, limit=30000):
    check(0 <= pos < len(series["frames"]), "帧序号超出范围")
    time, *loc = series["frames"][pos]
    raw = read_block(path, loc).split(b"$DMP")[0]
    h = raw[:2048].decode("ascii").splitlines()
    nx, ny, nz = map(int, ARRAY.search(h[6]).groups())
    result = dict(id=series["id"], frame=pos, time_ns=time, title=h[2].strip())
    if series["kind"] == "field":
        check(1 <= nx*ny <= 2_000_000 and nz == 1, "仅支持二维场分布")
        body = raw.split(b"\n", 19)
        check(len(body) == 20, "场记录被截断")
        vec = values(body[-1], 2+nx+ny+nx*ny)
        check(vec[0] == nx and vec[nx+1] == ny, "场坐标维数不符")
        x, y = vec[1:nx+1], vec[nx+2:nx+ny+2]
        z = vec[nx+ny+2:]
        check((np.diff(x) > 0).all() and (np.diff(y) > 0).all(), "非递增网格")
        result.update(x=x.tolist(), y=y.tolist(), z=z.tolist(), lo=float(z.min()), hi=float(z.max()),
                      count=int(z.size), polar=series["polar"])
    else:
        check(ny == nz == 1 and nx <= 3_000_000, "粒子维度异常")
        body = raw.split(b"\n", 13)[-1]
        pairs = re.findall(rb"(?m)^[ \t]*([0-9.DEde+-]+[ \t]+[0-9.DEde+-]+)[ \t]*\r?$", body)
        check(len(pairs) == nx, "粒子计数与记录头不符")
        points = values(b"\n".join(pairs), 2*nx).reshape(-1, 2) if nx else np.empty((0, 2))
        if nx > limit:
            points = points[np.linspace(0, nx-1, limit, dtype=int)]
        result.update(x=points[:, 0].tolist(), y=points[:, 1].tolist(), count=nx, shown=len(points))
    return result
