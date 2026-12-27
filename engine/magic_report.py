"""Human-readable views of one immutable independent confirmation record."""
from html import escape
import math
import re

from .magic_source import family_label


def _text(value):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


STATUS = {"cancelled": "已取消", "queued": "排队中", "starting": "启动中", "cancelling": "停止中",
          "indexing": "整理结果", "quarantined": "已隔离", "completed": "观测记录完整", "skipped": "本轮跳过", "blocked": "未启动",
          "incomplete": "记录不完整", "failed": "复核失败", "interrupted": "复核中断",
          "stopped": "已停止", "input_only": "仅静态核对", "preparing": "正在准备", "running": "求解中"}


def _label(target):
    name, unit = target["name"], target.get("outputUnit") or target.get("unit")
    if unit and f"({unit})" not in name and f"（{unit}）" not in name:
        return f"{name} ({unit})"
    return name


def _highlights(report):
    """Keep readings with their solver and state whether each side has evidence."""
    cst = report.get("cst") or {}
    source = report.get("input") or {}
    table = (report.get("magic") or {}).get("table") or {}
    status = STATUS.get(report["status"], report["status"])
    item = f"第 {report.get('source_no') or cst['index']} 点" if cst else "未取得候选"
    verdict = (f"静态反读通过 · {len(source['comparison'])} 项输入对照" if source.get("checked")
               else "未取得完整输入核对")
    def card(heading, detail, rows, fallback):
        body = "".join(f"<dt>{escape(str(label))}</dt><dd>{escape(_text(value))}</dd>" for label, value in rows)
        data = "<dl>"+body+"</dl>" if body else "<p>"+escape(fallback)+"</p>"
        return "<article><strong>"+escape(heading)+"</strong><small>"+escape(detail)+"</small>"+data+"</article>"
    left = card("CST", item+" · 搜索实测", [(_label(t), t.get("value")) for t in cst.get("readouts", [])],
                "无可核对的本轮候选记录")
    observed = []
    for field in table.get("readings", {}).values():
        observed.append((field["label"], _text(field["mean"])+" "+field["unit"]))
        if field.get("peak"):
            observed.append(("该分量局部谱峰", _text(field["peak"]["GHz"])+" GHz"))
    fallback = "无可报告的独立观测值。"+verdict+"。"
    if report.get("workbench"):
        fallback = ("所选区间内没有符合汇总条件的观测，请查看下方原始通道清单。"
                    if table.get("requested_window_ns") else "未选择时间区间，仅列出原始通道和日志。")
    right = card("MAGIC3D", status+(" · 有符号时间均值" if observed else ""), observed, fallback)
    return '<div class="pair">'+("" if report.get("workbench") and not cst else left)+right+'</div>'


def sections(report):
    source = report.get("input") or {}
    cst = report.get("cst") or {}
    magic = report.get("magic") or {}
    native = magic.get("log") or {}
    table = magic.get("table") or {}
    window = table.get("actual_window_ns") or [None, None]
    rows = [("任务编号", report["task_id"], "本轮记录 "+report["run_id"]),
            ("复核状态", STATUS.get(report["status"], report["status"]), report["message"]),
            ("候选点号", cst.get("index"), "本轮最优可行点，排除历史复验和此前的复算"),
            ("CST 任务点数", report.get("record_count"), "独立复核不计入 CST 设计点"),
            ("主目标", cst.get("objective"), {"maximize": "最大化", "minimize": "最小化"}.get(cst.get("mode"))),
            ("CST 统计起点 (ns)", cst.get("recorded_window_start_ns"), "频谱结果仍采用原工程的提取口径"),
            ("MAGIC 实际时长 (ns)", native.get("em_run_ns"), "读取本轮日志的 EM run time"),
            ("MAGIC 仿真步数", native.get("steps"), "须核对结束标记、实际时长和步数"),
            ("MAGIC 统计起点 (ns)", window[0], "按任务统计窗内实际采样的时间范围"),
            ("MAGIC 统计终点 (ns)", window[1], "无完整时间窗时不计算汇总值"),
            ("MAGIC 统计样本数", table.get("samples"), "原始观测表见 Observe_Table.txt"),
            ("MAGIC 进程耗时 (s)", magic.get("elapsed") if magic.get("launched") else None, "墙钟时间"),
            ("MAGIC 退出码", magic.get("returncode"), magic.get("error"))]
    if report.get("workbench"):
        rows[2] = ("CST 原始点序号", cst.get("index"), {
            "best": "本轮最优可行点，排除历史复验和此前的复算",
            "manual": "手动选取的本轮实测点，可能未达到原约束",
            "linked": "用户手动关联，未验证与外部输入的物理一致性"
        }.get(report.get("mode"), "未指定原始 CST 任务"))
        rows[5] = ("CST 参考起点 (ns)", cst.get("recorded_window_start_ns"), "沿用 CST 历史读数，不据此裁剪 MAGIC 原始曲线")
        rows[8] = ("MAGIC 实际采样起点 (ns)", window[0], "取手动所选区间内的首个采样点")
        rows[9] = ("MAGIC 实际采样终点 (ns)", window[1], "取手动所选区间内的末个采样点")
        rows[10] = ("MAGIC 统计样本数", table.get("samples"), "按所选时间窗中的完整采样计算")
        if report.get("origin") == "external":
            rows = rows[:11]
        requested = table.get("requested_window_ns")
        if requested:
            rows.insert(8, ("MAGIC 手选区间 (ns)", " – ".join(map(_text, requested)), "仅用于本次报告"))
        else:
            rows[8:11] = [("MAGIC 手选区间 (ns)", None, "在 MAGIC 工作台选择区间后可重新导出统计报告")]
        if not cst:
            kind = "CST 工程独立转译" if report.get("mode") == "translation" else "外部导入"
            rows = [rows[1], ("独立记录编号", report["run_id"], kind), *rows[6:]]
        else:
            rows.insert(2, ("复核显示号", report["display_no"], f"来源 CST #{report['source_no']}"))
    elif not magic.get("launched"):
        rows = rows[:6]
    review = source.get("review")
    if review:
        rows.extend([("生成程序", source["generator"], "按源工程和实际设计参数确定性生成"),
                     ("输入核对", f"{review['angular_checks']} 个角区间", "按 CST 原始旋转参数复核方向"),
                     ("入口电壁 (mm)", review["zmin_mm"], "原平面外侧加导体，原生网格闭合仍需核实"),
                     ("预期写表时序", review["expected_tables"], "输出净功率与局部频谱单列，未换算为 CST 模式效率"),
                     ("驱动功观测", "gapline", "实际响应、极性与理想电压源的差异仍需核实")])
        if sampling := review.get("particle_sampling"):
            cone = review["converter"]
            rows.extend([("锥壁静态检查", f"最薄 {cone['min_layers']} 格", f"相邻截层最少 {cone['min_shared']} 格共面，原生离散待核实"),
                         ("电压反馈", "gapref", "保留原始双向电压、驱动电流和源功"),
                         ("宏粒子采样", f"TIMING {sampling['timing']}", f"发射侧面约 {sampling['side_cells']} 格，采样收敛性待验证")])
        if review.get("axis_radius_mm"):
            rows.append(("轴线驱动有效半径 (mm)", review["axis_radius_mm"], "依据 MAGIC 7.47 双精度极坐标开环核对"))
        control = review.get("voltage_control") or {}
        if control.get("kind") == "axial_gap_voltage_pi":
            rows.append(("间隙电压反馈", control["trace"], f"逐步调节驱动电流，积分时间 {control['steps']} 个电磁步。需核对实际响应"))
        if review.get("end_cut_layers"):
            rows.append(("端部切口", min(review["end_cut_layers"]), "斜面最少轴向网格层数"))
        if (slot := review.get("slot_projection")) and slot["through_z_mm"]:
            lo, hi = slot["through_z_mm"]
            rows.append(("斜槽径向直通窗口", f"{hi-lo:.5g} mm · {slot['through_layers']} 层",
                         f"腔、槽和扇区重叠角度内 z = {lo:.6g} 至 {hi:.6g} mm，实际通道待原生核对"))
        if estimate := review.get("taper_estimate"):
            m = estimate["after"]
            rows.append(("薄锥壁阶梯估算", f"{m['relative_symmetric_diff']:.2%}",
                         f"多算和少算的体积合计占该段金属体积的比例。净偏差 {m['relative_net']:+.2%}。仅估算几何"))
        rows.extend(("输入提醒", None, msg) for msg in review["alerts"])
    if report.get("archive_warning"):
        rows.append(("附件提示", None, report["archive_warning"]))
    rows.extend(("读取提示", None, text) for text in magic.get("issues", []))
    yield "复核概况", ("项目", "记录", "说明"), rows
    if review and review.get("metrics"):
        yield "观测与比较口径", ("项目", "原始通道", "用途", "说明"), [
            (m["label"], "、".join(m["keys"]) or "未提供", m["status"],
             m["note"] + (" 未核实的通道为 " + "、".join(m["missing"]) if m.get("missing") else ""))
            for m in review["metrics"]]
    if cst:
        yield "CST 搜索实测", ("指标", "读数", "结果路径", "提取方式", "倍率", "相对波动原值"), [
            (_label(t), t.get("value"), t.get("path"), t.get("extractMethod"), t.get("multiplier"),
             t.get("fluc_rel")) for t in cst["readouts"]]
    if table.get("readings"):
        title = "MAGIC 独立观测" if report["status"] == "completed" else "MAGIC 部分观测，完整性未确认"
        yield title, ("观测量", "有符号时间均值", "原始列", "单位", "最小", "最大"), [
            (r["label"], r["mean"], r["column"], r["unit"], r["min"], r["max"])
            for r in table["readings"].values()]
        peaks = [(r["label"], r["peak"]["GHz"], r["peak"]["method"], r["peak"]["bin_GHz"])
                 for r in table["readings"].values() if r.get("peak")]
        if peaks:
            yield "MAGIC 局部场谱", ("观测量", "谱峰 (GHz)", "计算口径", "频率间隔 (GHz)"), peaks
    if report.get("native"):
        yield "MAGIC 原始通道清单", ("观测量", "单位", "原始对象", "处理", "横轴", "点数"), [
            (c["label"], c["unit"], c["title"], c["mode"], c["axis"], c["count"])
            for c in report["native"]["channels"]]
        if report["native"]["sequences"]:
            yield "场与粒子", ("组别", "截面", "原始名称", "开始 (ns)", "结束 (ns)", "帧数"), [
                ("场分布" if s["kind"] == "field" else "粒子", s["plane"], s["title"], s["start_ns"],
                 s["end_ns"], s["count"]) for s in report["native"]["sequences"]]
    if source:
        yield "输入核对 · 同单位反读", ("项目", "CST 源工程与候选", "MAGIC 输入反读", "单位"), [
            (r["label"], r["cst"], r["magic"], r["unit"]) for r in source.get("comparison", [])]
        yield "模型与证据", ("项目", "记录", "说明"), [
            ("模型族", family_label(source["source"]["family"]), source["source"]["file"]),
            ("腔数", source["copies"]["cav"], "按源工程的几何阵列计数"),
            ("槽数", source["copies"]["slot"], "跨越角度零点的体在 MAGIC 内会拆分"),
            ("网格单元", source["cells"], "生成文件声明的网格，尚未证明网格收敛"),
            ("工程 SHA-256", None, report["project_revision"]),
            ("参数 SHA-256", None, source["evaluated_parameter_sha256"]),
            ("输入 SHA-256", None, source["deck_sha256"])]
    if cst:
        yield "候选设计参数", ("参数", "实际值", "单位"), [
            (k, v, cst.get("parameter_units", {}).get(k)) for k, v in cst["parameters"].items()]
    notes = [report["note"], "文件数值和建模规则的静态反读不能证明两种软件的物理模型等价。"]
    notes.extend(source.get("limitations", []))
    yield "口径与局限", ("序号", "说明"), list(enumerate(notes, 1))


def html(report):
    """Static and portable. No scripts, remote assets, template paths or external URLs."""
    def cell(tag, value):
        text = escape(_text(value))
        return f"<{tag}>{text}</{tag}>"

    blocks = []
    for title, headers, rows in sections(report):
        table = ["<section><h2>"+escape(title)+"</h2><div><table><thead><tr>",
                 "".join(cell("th", h) for h in headers), "</tr></thead><tbody>"]
        table.extend("<tr>"+"".join(cell("td", item) for item in row)+"</tr>" for row in rows)
        blocks.append("".join(table)+"</tbody></table></div></section>")
    title = "MAGIC 独立观测" if report.get("workbench") and not report.get("cst") else "CST 与 MAGIC 独立复核"
    head = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>CST 与 MAGIC 独立复核</title><style>
body{font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;max-width:1120px;margin:auto;
padding:30px 4vw 60px;color:#14243e;background:#f2f5f8;overflow-wrap:anywhere}h1{margin:0;font-size:clamp(22px,4vw,31px)}
h2{font-size:18px;color:#114c6b}section,article{background:white;border:1px solid #dce5ec;border-radius:14px;
padding:5px 20px 20px}section{margin:20px 0}body>p{border-left:4px solid #007668;padding-left:14px}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(302px,100%),1fr));gap:16px;margin:18px 0}
article{padding:16px 20px;border-top:3px solid #2260ac}article:last-child{border-top-color:#007668}
strong{font-size:20px;line-height:1.1}small{margin-left:12px;color:#36526b;font-weight:500;font-size:14px}
dl{display:grid;grid-template-columns:1fr minmax(0,auto);gap:4px 16px;margin:12px 0 0}
dd{margin:0;text-align:right;font-variant-numeric:tabular-nums;font-weight:700}dt,article p{color:#36526b}
article p{margin:12px 0 0}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;text-align:left;font-size:14px}
section>div{overflow:auto}td,th{border-bottom:1px solid #e3eaf1;vertical-align:top;padding:8px 12px;
min-width:4em;max-width:32em;overflow-wrap:anywhere}th{background:#eef6fc}td:first-child{font-weight:600}
@media print{body{background:white;padding:0}section{padding:0;border:0}tr,h2,article{break-inside:avoid}
table{font-size:10pt}td,th{min-width:0;padding:4px}section>div{overflow:visible}h2{break-after:avoid}}
</style><body>"""
    head = head.replace("<title>CST 与 MAGIC 独立复核</title>", "<title>"+title+"</title>")
    return (head+"<h1>"+title+"</h1><p>"+escape(report["message"])+"</p>"+
            _highlights(report)+escape(report["note"])+"".join(blocks)+"</body></html>").encode("utf-8")


def add_worksheet(book, report):
    """Append a separate sheet. Strings from the project/solver are always data."""
    write_sections(book, "MAGIC独立复核", sections(report))


def write_sections(book, name, groups):
    from openpyxl.styles import Alignment, Font, PatternFill
    sheet = book.create_sheet(name)
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B2"
    widths = (30, 24, 68, 22, 20, 20)
    for key, width in zip("ABCDEF", widths):
        sheet.column_dimensions[key].width = width

    def put(i, j, value, bg, fg, bold=False):
        cell = sheet.cell(i, j)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            cell.value = value
        else:
            cell.value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", _text(value))[:32000]
            cell.data_type = "s"
        cell.font = Font(name="Microsoft YaHei", size=10, color=fg, bold=bold)
        cell.fill = PatternFill("solid", fgColor=bg)
        cell.alignment = Alignment(vertical="center", wrap_text=True)

    i = 1
    for title, headers, data in groups:
        sheet.merge_cells(start_row=i, start_column=1, end_row=i, end_column=6)
        put(i, 1, title, "174461", "FFFFFF", True)
        sheet.row_dimensions[i].height = 27
        i += 1
        for n, row in enumerate([headers, *data]):
            height = 24
            if len(headers) == 2:
                sheet.merge_cells(start_row=i, end_row=i, start_column=2, end_column=6)
            for j, item in enumerate(row, 1):
                put(i, j, item, "E3F1F7" if n == 0 else ("F3F8FA" if n % 2 else "FFFFFF"), "18334A", n == 0)
                width = sum(widths[1:]) if j == 2 and len(headers) == 2 else widths[j-1]
                length = sum(2 if ord(c) > 127 else 1 for c in _text(item))
                height = max(height, 17*math.ceil(length/(width-3))+6)
            sheet.row_dimensions[i].height = min(405, height)
            i += 1
        i += 1
