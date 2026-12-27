"""Human-readable companion for a validated JSON. No arbitrary paths or active Markdown."""

from html import escape
import re

from advice import LABELS


def show(value):
    if value is None:
        return "未知"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    text = " ".join(str(value).split())
    return re.sub(r"([\\\x60|*_\[\]#!~])", r"\\\1", escape(text, quote=False))


def markdown(result, parts, observations, versions):
    cfg, report = result["config"], result["report"]
    s, c = parts["strategy"], parts["constraints"]
    budget = report["budget"]
    trial, performance = observations.get("simulate"), observations.get("performance")
    lines = [
        "# " + show(cfg["taskName"]) + " · 混合 BO 优化方案",
        "",
        "**待首次仿真验证。请保留完整 JSON，尚未核实路径和读数。**"
        if result["status"] == "pending_baseline" else "**已通过配置预检，供导入审阅。**",
        "",
        f"- 工程 {show(cfg['cstPath'])}",
        f"- 工程摘要 {show(cfg['projectRevision'])}",
        f"- {'源码版' if versions['service_mode'] == 'source' else '桌面版'} {show(versions['app_version'])} · MCP 接口 {versions['api_version']} · "
        f"Skill {show(versions['skill_version'])} · 资料摘要 {versions['skill_sha256'][:12]}",
        "",
        "## 目标和约束", "",
        f"主目标为提高{show(cfg['algo']['bo']['objective'])}，从 {show(c.stable_time)} {show(c.time_unit)} 开始统计。",
        "",
        "| 指标 | 路径 | 换算倍率 | 要求 |", "|---|---|---|---|",
    ]
    for target in cfg["targetsList"]:
        bounds, items = target["constraints"], []
        if target["mode"] == "target":
            width = min(target["tolerance"], bounds["max_diff"] or target["tolerance"])
            items.append(f"{target['target_val']} ± {width} GHz")
        if bounds.get("max_side_ratio") is not None:
            items.append(f"带外峰比 ≤ {bounds['max_side_ratio']}%，统计半宽 {bounds['max_diff'] or target['tolerance']} GHz")
        for key, sign in (("min", "≥"), ("max", "≤")):
            if bounds.get(key) is not None:
                items.append(sign + " " + show(bounds[key]))
        if bounds.get("max_fluc") is not None:
            relative = bounds["fluc_type"] == "relative"
            items.append(("相对波动" if relative else "绝对波动") + " ≤ " + show(bounds["max_fluc"]) + ("%" if relative else ""))
        lines.append(f"| {show(target['name'])} | {show(target['path'])} | {show(target['multiplier'])} | "
                     f"{'，'.join(items) or '无额外限制'} |")
    lines.append("")
    for reading in (parts["objective"].objective, c.companion, c.frequency):
        if reading:
            lines.append(f"- {show(reading.name)}　{show(reading.basis)}")
    if c.basis:
        lines.append("- " + show(c.basis))
    lines.extend(["", "## 参数范围", "", "| 参数 | 工程基准 | 允许范围 | 依据 |", "|---|---|---|---|"])
    values = {p["name"]: p["val"] for p in cfg["paramsList"]}
    for v in parts["variables"].variables:
        lines.append(f"| {show(v.name)} | {show(values[v.name])} | {show(v.low)} 至 {show(v.high)} | {show(v.basis)} |")
    fixed = [show(p["name"]) for p in cfg["paramsList"] if not p["opt"]]
    lines.extend(["", "未独立搜索的参数为" + "、".join(fixed) + "。" if fixed else "全部参数参与搜索。"])
    if s.centered_slot:
        lines.append("耦合缝起点随终点联动。")
    lines.extend(["", "## 制定策略时的样本证据", ""])
    if performance and performance["status"] == "ok":
        match = "参数与当前基准一致" if performance["matches_baseline"] else "参数与当前基准不同，不能代表当前基准"
        outcome = {"feasible": "满足本次约束", "infeasible": "未满足全部约束"}.get(performance["assessment"], "达标情况待核实")
        lines.append(f"抽查 Run {show(performance['sample_run_id'])}，{match}。该样本{outcome}。")
        if c.frequency:
            reliable = {True: "主峰可信", False: "主峰可信度不足"}.get(performance["frequency_reliable"], "主峰可信度未知")
            location = {True: "位于目标频带内", False: "位于目标频带外"}.get(performance["frequency_in_band"], "频带判定未知")
            lines.append(f"{reliable}，{location}。")
        lines.append("")
        for name, m in performance["metrics"].items():
            suffix = (f"，相对波动 {m['relative_fluctuation_pct']:.4g}%"
                      if m.get("relative_fluctuation_pct") is not None else "")
            lines.append(f"- {show(name)}　{m['value']:.6g} {show(m['unit'])}{suffix}")
        failures = [show(row["metric"]) for row in performance["constraints"] if row["passed"] is not True]
        if failures:
            lines.append("- 需核对的约束包括" + "、".join(failures) + "。")
    else:
        lines.append(show((performance or {}).get("reason", "未分析已有读数，基准表现未知。")))
    lines.extend(["", "## 历史数据与预算", ""])
    if trial:
        lines.append(f"按试算时的数据，库内可复用点数为 {show((trial.get('current') or {}).get('usable'))}，"
                     f"导入后预计新增点数为 {show(trial.get('added_usable'))}。试算本身不写入数据库。")
        ds = trial.get("dataset", {})
        if ds.get("status") == "ok":
            lines.append(f"已保存结果可入库 {ds['accepted']} 条，跳过 {ds['skipped']} 条。")
            if ds.get("duplicate"):
                lines.append("相同数据集已入库。")
            if ds.get("skip_examples"):
                lines.append("跳过原因包括" + "、".join(map(show, ds["skip_examples"])) + "。")
        elif ds.get("reason"):
            lines.append(show(ds["reason"]))
    history = report.get("history", {})
    if report.get("cold_start"):
        reclaimed = report["cold_start"].get("requested_verify", 0)
        lines.append("核验确认可复用点为零，本次关闭历史复用。" + (f"将 {reclaimed} 次复验名额归还搜索。" if reclaimed else ""))
    elif history.get("status") == "ok":
        lines.append(f"核验可复用 {show(history.get('usable'))} 点，其中达标 {show(history.get('feasible'))} 点。")
    else:
        lines.append("本次未使用已核实的历史数据。")
    spread = budget.get("spread_actual", min(parts["budget"].spread, budget["opening"] - 1))
    extra = budget.get("joint_actual", budget["opening"] - 1 - spread)
    opening = f"基准 1 次、铺开 {spread} 次" + (f"、联合扰动 {extra} 次" if extra > 0 else "")
    lines.extend(["", f"总上限 {budget['limit']} 次，开局 {budget['opening']} 次（{opening}），"
                  f"历史复验预留 {budget['verify_requested']} 次，实际可安排 {budget['verify_used']} 次，"
                  f"搜索 {budget['search']} 次。搜索结束即停止，可在历史记录中手动发起 MAGIC 复核。",
                  "", show(parts["budget"].basis)])
    if report.get("duration"):
        estimate = report["duration"]
        lines.append(f"按 {estimate['samples']} 次历史耗时估算，求解至少需约 {estimate['seconds']} 秒，仅计 CST。")
    lines.extend(["", "## 策略与决策依据", "", show(s.basis), "",
                  "| 功能 | 网页默认 | 本次选择 | 调整依据 |", "|---|---|---|---|"])
    for row in result["strategy_changes"]:
        lines.append(f"| {LABELS[row['field']]} | {show(row['default'])} | {show(row['selected'])} | {show(row['reason'])} |")
    if not result["strategy_changes"]:
        lines.append("| 已核对的策略项 | — | 沿用默认值 | — |")
    lines.extend(["", "## 核验边界", "", "本次未执行新仿真。导入时请比较变量、角色、数据变化和预算，预检不保证几何可行或优化收敛。", ""])
    lines.extend("- " + show(w) for w in report.get("warnings", []))
    return "\n".join(lines).rstrip() + "\n"


def write(directory, json_path, text):
    if directory.resolve(strict=True) != directory or json_path.parent != directory:
        raise ValueError("授权导出目录已变更。")
    path = json_path.with_suffix(".md")
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    return str(path)
