"""Read native tab-separated WRITE_TABLE results in bounded chunks.

When GRD is also present the table corroborates existing channels, it never
creates a second copy of them. Suffixes are matched to physical operands.
"""
import hashlib
import re

import numpy as np

from .magic_frames import check, values
from .magic_output import TIME


def _head(raw):
    return [q.strip().strip('"').strip() for q in raw.decode("utf-8-sig", "replace").strip().split("\t")]


def _key(name):
    name = re.sub(" (AT|ON) ", " ", name.upper().replace("()", ""))
    name = name.split(",")[0].replace(" @", " ")
    # Some versions omit the operation prefix in the TXT header. Only
    # normalize a recognized operand and preserve the complete object name.
    name = re.sub(r"^FIELD_POWER (?=S[.]DA |E[.]J_DRIVER[.]DV )", "", name)
    name = re.sub(r"^FIELD_INTEGRAL (?=E[.]DL |H[.]DL(?:OOP)? |J_DRIVER[.]DA )", "", name)
    name = re.sub(r"^EMITTED ELECTRON (?=(?:CHARGE|CURRENT|ENERGY|POWER|VOLTAGE) )", "EMITTED ", name)
    name = re.sub(r"^FIELD (?=E(?:RHO|R|PHI|Z|[123]) )", "", name)
    name = re.sub(r"^ER ", "ERHO ", name)
    for before, after in ((" E1 ", " ERHO "), (" E2 ", " EPHI "), (" E3 ", " EZ ")):
        name = name.replace(before, after)
    name = re.sub(r"^E([123]) ", lambda m: {"1":"ERHO ", "2":"EPHI ", "3":"EZ "}[m[1]], name)
    return " ".join(name.split())


def read_table(path):
    check(path.stat().st_size <= 512*1024**2, "观测表超过 512 MiB，未直接载入")
    digest = hashlib.sha256()
    with path.open("rb") as f:
        a, b = f.readline(32768), f.readline(32768)
        digest.update(a)
        digest.update(b)
        titles, units = _head(a), _head(b)
        check(1 < len(titles) == len(units) <= 256 and titles[0].lower() == "time",
              "WRITE_TABLE 标题、单位或时间列不符")
        scale = TIME.get(re.sub(r"[\s()\[\]]", "", units[0].lower()).removeprefix("time"))
        check(scale, "观测表时间单位未知")
        chunks, total = [], 0
        while True:
            lines = f.readlines(4*1024**2)
            if not lines:
                break
            check(all(len(line) < 65536 and line.strip().count(b"\t") == len(titles)-1 for line in lines),
                  "观测表行不完整")
            block = b"".join(lines)
            digest.update(block)
            total += len(lines)
            check(total <= 4_000_000 and total*len(titles) <= 24_000_000, "观测表过大")
            chunks.append(values(block, len(lines)*len(titles)).reshape(-1, len(titles)))
    check(total > 1, "观测表没有足够的采样点")
    data = np.concatenate(chunks, axis=0)
    data[:, 0] *= scale
    check(np.all(np.diff(data[:, 0]) > 0) and data[0, 0] >= 0 and np.isfinite(data[:, 0]).all(),
          "观测表的时间轴无效")
    return titles, units, data, digest.hexdigest()


def parse_table(deck, cmds, log):
    from .magic_results import _command_name, _metadata, trace_extent
    path = deck.parent/"Observe_Table.txt"
    titles, units, data, digest = read_table(path)
    observed = [(i, c) for i, c in enumerate(cmds, 1) if re.search(r"\bWRITE_TABLE\b", c, re.I)]
    check(len(observed) == len(titles)-1, "写表命令与实际表头列数不符")
    x = data[:, 0]
    if log.get("em_run_ns") and log.get("step_ns"):
        check(x[-1] <= log["em_run_ns"]+1.2*log["step_ns"], "观测表时间超过本次日志")
    out = []
    for column, (index, cmd) in enumerate(observed, 1):
        expected = _command_name(cmd)
        check(expected and _key(titles[column]) == _key(expected),
              f"观测表与输入中的第 {index} 条观测命令不符")
        title = f"{expected}-#{index}.1"
        item = _metadata(title, cmds, "ns", units[column])
        item.update(trace_extent(x), id="t"+str(column), table_column=column,
                    table_hash=digest, source="TXT")
        out.append(item)
    return out, data


def corroborate(items, data, trace_by_id):
    for item in items:
        pair = trace_by_id.get(item["title"])
        check(pair is not None, "观测表通道与 GRD 不符")
        x, y = pair
        column = item["table_column"]
        check(len(x) == len(data) and np.allclose(x, data[:, 0], rtol=6e-9, atol=0)
              and np.allclose(y, data[:, column], rtol=6e-9, atol=0),
              "观测表与 GRD 的对应采样不符 · " + item["key"])
