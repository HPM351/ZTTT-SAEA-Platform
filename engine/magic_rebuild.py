"""Create a review bundle from a saved CST model or a completed BO task. No solver dependencies."""
import io
import json
import math
import re
import zipfile

from .magic_deck import prepare, render
from .magic_geometry import assembly
from .magic_post import trace
from .magic_readback import verify
from .magic_source import GENERATOR_VERSION, Unsupported, family_label, number, require, sha, signature, source_model


def _json(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode("utf8")


def _review(numeric, readback):
    """Facts visible before launching. Never estimate wall time from a cell count."""
    mesh = numeric["mesh"]
    sampling = numeric["particle_sampling"]
    driver = numeric["driver"]
    skipped = [i for i, p in enumerate(numeric["probes"]) if p["status"] != "field"]
    alerts = []
    if sampling["zero_threshold"]:
        alerts.append("发射阈值为 0，极弱电流也可能生成大量宏粒子。宏粒子数量不代表发射电流，"
                      "旧版求解器可能耗尽地址空间。请先做短程检查。")
    if skipped:
        alerts.append(f"{len(skipped)} 个 CST 探针不在已确认的真空区，缺少 {3*len(skipped)} 条原位置场曲线。"
                      "出口观测点不能替代原探针。")
    loop = numeric.get("cst_current_loop")
    if numeric["identity"]["family"] == "a8":
        projected = mesh.get("slot_projection")
        if not projected:
            alerts.append("斜槽使用原分段网格，未做逐层等体积划分。需核对内外槽口与实际贯通区间。")
        if mesh.get("slot_no_axial_overlap"):
            alerts.append("腔、斜槽和扇区没有共同的轴向直通区间。需另行核对斜向连通。")
        elif projected and projected["through_layers"] < 4:
            alerts.append("斜槽径向直通区间不足 4 个轴向网格层。保留原边界，请单独核对窄缝。")
    if loop and loop["status"] == "inside_pec":
        alerts.append(f"CST 电流环 {loop['name']}（半径 {loop['radius_mm']:g} mm，"
                      f"z = {loop['center_mm'][2]:g} mm）位于金属内部。请用端口电流核对驱动，电流环读数单独保留。")
    axes = []
    for axis in mesh["axes"]:
        value = axis["min_interval"]
        unit = "°" if axis["axis"] == "X2" else "mm"
        axes.append(dict(axis=axis["axis"], cells=axis["cells"], minimum=value, unit=unit))
        if value < .1 or axis["min_to_median"] < .01:
            alerts.append(f"{axis['axis']} 最小间隔 {value:.6g} {unit}，可能限制时间步长。保留原边界，建议核对网格。")
    metrics = [
        dict(label="间隙电压", keys=["refvolts", "gapvolts"], status="核对响应",
             note="两条原生 E·dl 曲线，单位 V。反馈取 P2 → P1 的参考线，另存 P1 → P2 驱动线。"
                  "两者应互为相反数，均需与设定波形分开核对。"),
        dict(label="驱动电流", keys=["driveamps"], status="独立观测",
             note="驱动线上的 J_DRIVER·dA，单位 A。保留原符号，和发射电流分列。"),
        dict(label="驱动功率", keys=["sourcework"], status="独立观测",
             note="gapline 上的 E·J_driver 积分，单位 W。保留符号，不代替束流功率。"),
        dict(label="出口功率", keys=["netflux"], status="仅供对照",
             note="原出口全截面 S·dA 净通量，单位 W。未做 CST 端口模式分解。"),
        dict(label="发射电流", keys=["emitamps"], status="独立观测",
             note="发射体电子电流，单位 A。需另核对发射区域、符号和滤波。"),
        dict(label="频率", keys=["oute1", "oute2"], status="仅供对照",
             note="出口半径中点的 E1、E2，单位 V/m。手选时间窗后可取局部谱峰，不能据此确认端口模式。"),
        dict(label="CST 模式效率", keys=[], status="无同口径结果",
             note="缺少同定义的模式功率和输入功率，不用出口净通量与驱动功率相除来补值。"),
    ]
    return dict(axes=axes, metrics=metrics, omitted_probes=skipped, alerts=alerts,
                expected_tables=readback["table_count"], converter=mesh["converter"], particle_sampling=sampling,
                taper_estimate=mesh.get("taper_estimate"), slot_projection=mesh.get("slot_projection"),
                cst_current_loop=loop,
                end_cut_layers=mesh["end_cut_layers"], axis_radius_mm=driver["effective_radius_mm"],
                axis_radius_fraction=driver["axis_radius_fraction"],
                voltage_control=dict(kind=driver["kind"], steps=driver["integral_steps"],
                                     trace=driver["feedback_voltage"]),
                angular_checks=sum(x["checked_intervals"] for x in readback["directions"]),
                zmin_mm=numeric["zmin_wall"]["inner_face_mm"], absorber_mm=mesh["absorber_mm"],
                half_wavelength_ghz=mesh["half_free_space_wavelength_min_Hz"]/1e9,
                native_grid_verified=False, drive_response_verified=False, cst_modal_equivalence_verified=False)


def _warnings(m, geo, numeric):
    result = [
        "静态反读只核对文件内容。未调用 MAGIC 解析器，未求解，未验证跨软件电磁等价性。",
        "入口电壁由 CST 的 Zmin 平面外侧整层导体实现。已核对输入端面和间隙位置，原生网格闭合情况仍需检查。",
        "保持 CST 的轴向间隙及电压目标。MAGIC 根据每步电压偏差及其积分调节轴线电流，近似理想电压源。"
        "需要核对原始间隙电压、极性和带载响应。不能将目标波形当成实测值。",
        "轴线驱动面积按 MAGIC3D 7.47 双精度极坐标网格校核。其他版本须复核首个径向采样位置与开环电流。",
        "原出口的 S·dA 是全截面净功率。吸收延长段不能代替 CST 各波导模的端口匹配和模态分解。"
        "不得将该读数直接代入 CST 指定模式的效率或 BO 得分。",
        "爆炸发射的阈值、残余场和形成时间取自工程。截止因子、微粒数、时序、侧面选择和等离子体模型未证等价。",
        "极坐标网格按几何分段，未复刻 CST 的 PBA 离散。需检查网格收敛、单元数限制和吸收段相对导波波长。",
        "输出双向间隙电压、驱动电流、源功、出口净功率、发射电流及场探针。出口半径中点的横向场用于观测局部频谱。未迁移全部后处理、热耦合和粒子监视器。",
    ]
    if m.family == "a8":
        result.append("宏粒子采样参照 A8 示例，使用 NUMBER 1、TIMING 30。MAGIC 按采样间隔加权，"
                      "可能影响瞬态和频谱。采样收敛性待验证。")
        result.append("CST 的波导端口跟随 zmax，历史中的固定坐标可能过时。出口取最后一段波导的实际末端。")
        result.append("端部插入切口按 PEC 背景保留。阴极圆角按原工程及参考文件确定，先前直圆柱在真空体中的切口另保留。")
    else:
        result.append("铜的电导率保留为材料参数。未指定单一趋肤频率，未开启 SURFACE_LOSS。"
                      "CONDUCTOR 当前按理想导体处理，铜损和温升不可直接比较。")
    skipped = [str(i) for i, p in enumerate(numeric["probes"]) if p["status"] != "field"]
    if skipped:
        result.append("原始电场探针 " + "、".join(skipped) + " 不在已确认的同轴真空区内，保留坐标记录，不移动、不输出这些探针。")
    return result


def _literal(value):
    return "`"+" ".join(str(value).split()).replace("`", "ˋ")+"`"


def _note(mapping):
    p, g, setup = mapping["physics"], mapping["geometry"], mapping["numerics"]
    emission, domain = g["emitter"], g["domain_mm"]
    cone, sample = setup["mesh"]["converter"], setup["particle_sampling"]
    candidate = mapping["candidate"]
    src = mapping["source"]
    origin = "工程存档参数"
    if candidate:
        role = "手选对照点" if candidate.get("selection") == "manual" else "本次复核前最优可行点"
        origin = f"BO 任务 {_literal(candidate['task_id'])}，{role} #{candidate['index']}"
    rows = [
        "# CST → MAGIC3D 输入核对单", "", "**仅生成了输入。未启动求解器，尚未验证物理等价性。**", "",
        f"- 来源为 {_literal(src['file'])}，模型族 {family_label(src['family'])}，{origin}。",
        f"- 原始工程 SHA-256 为 {src['sha256']}。",
        f"- 发射圆柱半径 {emission['radius_mm']:.10g} mm，轴向范围 {emission['z_mm'][0]:.10g} 至 "
        f"{emission['z_mm'][1]:.10g} mm。仅选择圆柱侧面，理论面积 {emission['surface_mm2']:.10g} mm²。",
        f"- 目标电压 {p['requested_V']:.12g} V，上升 {p['pulse_ns']['Trise']:g} ns。轴向静磁场 "
        f"{p['magnetic_T'][2]:.12g} T。输入文件设置时长 {p['duration_ns']:g} ns。",
        f"- 几何从 z = {domain['z_min']:g} 到 {domain['z_max']:g} mm。功率面在原出口。额外 "
        f"{setup['mesh']['absorber_mm']:g} mm 是数值吸收段。",
        f"- 输入文件含 {setup['mesh']['cells']:,} 个极坐标网格单元。尺寸、旋转与材料顺序已做静态反读。",
        f"- 原入口平面外加 {setup['zmin_wall']['thickness_mm']:g} mm 数值导体端盖。"
        "电流驱动与源功沿 gapline，电压反馈取反向的 gapref。两方向原始电压均保留。",
        f"- 锥壁静态核对覆盖 {cone['slices']} 个轴向截层。每层至少 {cone['min_layers']} 个径向金属单元，"
        f"相邻截层最少共享 {cone['min_shared']} 个径向单元。尚需核对原生离散。",
        f"- 发射侧面按输入网格估计 {sample['side_cells']:,} 格，每 {sample['timing']} 个粒子步加权采样一次。"
        "该采样设置属于 MAGIC 数值选项，未改变发射阈值或等离子体形成时间。",
        f"- 对照源历史检查了 {mapping['review']['angular_checks']} 个角区间。"
        f"预计写入 {mapping['review']['expected_tables']} 条时序，实际通道以求解结果为准。",
        "- 最小网格间隔为 " + "、".join(f"{v['axis']} {v['minimum']:.7g} {v['unit']}"
                                    for v in mapping["review"]["axes"]) + "。",
        f"- 轴线驱动的有效半径取 {setup['driver']['effective_radius_mm']:.10g} mm，"
        f"即首格宽度的 {setup['driver']['axis_radius_fraction']:.10g} 倍。此系数来自 7.47 双精度极坐标开环核对。"
        "此半径用于核对轴线电流。控制器用实际电磁步长和间隙长度计算电流密度，积分时间为 4 个电磁步。",
        *([f"- 斜槽按 {p['slope_layers']} 个轴向切片逐层保持体积。"
           f"在腔、槽和扇区重叠的角度内，径向直通窗口为 z = {p['through_z_mm'][0]:.6g} 至 "
           f"{p['through_z_mm'][1]:.6g} mm，共 {p['through_layers']} 层。实际通道需核对原生材料网格。"]
          if (p := setup["mesh"].get("slot_projection")) and p["through_z_mm"] else []),
        *([f"- 两端切口斜面各至少 {min(setup['mesh']['end_cut_layers'])} 层轴向网格。"]
          if setup['mesh']['end_cut_layers'] else []),
        *([f"- 薄锥壁局部阶梯估算　多算与少算的金属体积合计约占该段的 "
           f"{setup['mesh']['taper_estimate']['after']['relative_symmetric_diff']:.2%}，"
           f"净体积偏差 {setup['mesh']['taper_estimate']['after']['relative_net']:+.2%}。"
           "仅描述该段网格的几何近似。场解、频率和功率需另行核实。"]
          if setup["mesh"].get("taper_estimate") else []),
        "", "## 文件", "",
        "- verify.m3d 是 ASCII 输入。截面坐标单位为米和弧度，时间单位为秒。",
        "- source.json 记录原工程、参数表达式、全精度值及生效的建模历史编号。",
        "- mapping.json 记录几何、源、适配方式、网格以及静态核对。lo 和 hi 依次为半径 mm、角度 °、轴向 mm。",
        "- sections.html 可在本地查看截面。它按写出前的几何定义绘制，不是 MAGIC 网格或场图。",
        "", "## 仍需核对", "",
    ]
    rows.extend("- "+item for item in [*mapping["review"]["alerts"], *mapping["limitations"]])
    rows.extend(["", "## 计划观测与比较口径", ""])
    for item in mapping["review"]["metrics"]:
        names = "、".join(item["keys"]) or "未提供"
        rows.append(f"- {item['label']}（{names}，{item['status']}）　{item['note']}")
    if candidate:
        rows.extend(["", "## CST 目标的读取依据", ""])
        start = candidate["recorded_window_start_ns"]
        if start is not None:
            rows.append(f"CST 任务设定的统计起点为 {start:g} ns，仅作对照。原工程已变换的频谱和 MAGIC 原始曲线均不按此时间裁剪。"
                        "请在 MAGIC 工作台手动选择统计区间。")
        for target in candidate["readouts"]:
            chain = target["dependency"]
            signals = "、".join(_literal(v) for v in chain.get("signals", [])) or "未识别"
            label = _literal(target["name"])
            rows.append(f"- {label} 的提取方式为 {_literal(target['extractMethod'])}。工程中追溯到的信号为 {signals}。")
            if chain["status"] != "traced":
                rows.append("  此项仍有未核实的后处理依赖。")
        rows.extend(["", "公式和滤波设置详见 source.json 的 postprocessing。这里只追溯依赖，未执行 CST 后处理。"])
    return ("\n".join(rows)+"\n").encode("utf-8")


def build_bundle(m, candidate=None):
    from .magic_sections import sections
    physics = m.physics()
    parts, geo = assembly(m, physics)
    all_parts, numeric = prepare(m, parts, geo, physics)
    m.record_usage()
    if candidate:
        candidate = dict(candidate, readouts=[
            dict(target, dependency=trace(m.evidence["postprocessing"], target["path"]))
            for target in candidate["readouts"]])
    data = render(m, all_parts, geo, physics, numeric)
    readback = verify(data, all_parts, geo, physics, numeric)
    source = _json(m.evidence)
    mapping = {
        "format": "hpm-magic-review-v1", "generator": GENERATOR_VERSION, "status": "static_checks_only",
        "source": {k: m.evidence[k] for k in ("file", "sha256", "family", "history_profile")},
        "source_json_sha256": sha(source), "evaluated_parameter_sha256": signature(dict(m.values)),
        "candidate": candidate, "physics": physics,
        "geometry": geo, "numerics": numeric, "operations": [s.data() for s in all_parts],
        "shape_keys": {"box": [], "cone": ["inner_start", "inner_end", "outer_start", "outer_end"],
                       "round": ["fillet_radius", "rounded_ends"], "notch": ["z_tip", "z_knee", "r_tip"],
                       "slot": ["lower_z_at_inner_radius", "lower_z_at_outer_radius"]},
        "readback": readback, "review": _review(numeric, readback), "physical_equivalence_verified": False,
        "limitations": _warnings(m, geo, numeric),
    }
    return {"verify.m3d": data, "source.json": source, "mapping.json": _json(mapping),
            "README.md": _note(mapping), "sections.html": sections(mapping)}


def zipped(bundle):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in bundle.items():
            entry = zipfile.ZipInfo(name)
            archive.writestr(entry, payload, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def export_project(path):
    return build_bundle(source_model(path))


def _dict(value):
    if isinstance(value, str):
        value = json.loads(value)
    require(isinstance(value, dict), "任务记录不完整，无法核实参数来源")
    return value


def _verified_history(task, checkpoint, individuals, *, closing=False):
    """Follow the same candidate policy as the pre-confirmation BO summary.
    Both SQLAlchemy and sqlite3 adapters pass plain dictionaries. Never select
    the last point, the highest score of a confirmation, or an imported record.
    """
    from .bo_cold import ColdBO, COLD_BO_TYPES
    cfg = _dict(task["config_json"])
    task_id, path = task["id"], cfg.get("cstPath")
    algo = _dict(cfg.get("algo")).get("type")
    if closing:
        require(algo in COLD_BO_TYPES and task["status"] == "running" and
                (cfg["algo"].get("bo") or {}).get("confirmationMode") == "magic",
                "仅在本次 BO 结束搜索后才能进行自动复核")
    else:
        require(algo in COLD_BO_TYPES and task["status"] == "completed", "仅支持已完成的混合或普通 BO 任务")
    revision = cfg.get("projectRevision")
    require(path and isinstance(revision, str) and re.fullmatch(r"[0-9a-fA-F]{64}", revision),
            "任务没有源工程版本摘要，不能确认同路径文件仍是原工程。可单独导出当前工程，不会标为任务最优点。")
    require(checkpoint and checkpoint.get("finished") == (not closing) and checkpoint.get("task_id") == task_id and
            checkpoint.get("algo_type") == algo, "缺失已完成的 BO 断点，不能核实候选")
    envelope = _dict(checkpoint["state_json"])
    bind = _dict(envelope.get("bo_binding"))
    require(all(k in bind and bind[k] == cfg.get(ck) for k, ck in (
        ("source", "cstPath"), ("projectRevision", "projectRevision"), ("parameters", "paramsList"),
        ("targets", "targetsList"), ("env", "env"))) and envelope.get("algo_type") == algo,
        "断点与任务的工程版本、参数或目标不一致")
    state = _dict(envelope.get("bo_state"))
    records = state.get("records")
    require(isinstance(records, list) and len(records) == checkpoint.get("gen") == envelope.get("gen")
            == len(individuals) > 0 and state.get("pending") is None, "任务点数、断点进度或完成状态不一致")
    policy = ColdBO(cfg)
    require(policy.objective == bind.get("objective"), "目标定义与断点不符")
    if closing:
        require((bind.get("options") or {}).get("confirmationMode") == "magic" and
                bind.get("search_calls") == policy.search_calls and not state.get("baseline_review"),
                "复核方式、计划或基准核验状态不符")
    for i, (row, rec) in enumerate(zip(individuals, records), 1):
        require(row["task_id"] == task_id and rec["index"] == row["gen_index"] == i and row["ind_index"] == 1,
                "候选编号与任务不符")
        metrics = _dict(row["metrics_json"])
        audit = _dict(metrics.get("_bo"))
        require(type(rec.get("feasible")) is bool and bool(row["is_valid"]) == rec["feasible"]
                and audit.get("phase") == rec["phase"] and audit.get("status") == rec["status"]
                and bool(audit.get("reuse")) == (rec.get("origin") == "reuse"),
                f"第 {i} 点的评估状态或来源不一致")
        if rec["feasible"]:
            obj = number(rec.get("objective"), "实测目标")
            require(rec["status"] == "feasible" and number(metrics.get(policy.objective), "数据库目标") == obj
                    and number(row["score"], "数据库评分") == policy.sign * obj
                    and {k: v for k, v in metrics.items() if k != "_bo"} == rec.get("metrics"),
                    f"第 {i} 点的目标值与断点不一致")
    own = [r for r in policy.own_records(state)
           if r.get("origin") in (None, "own") and r["phase"] not in ("reuse", "confirmation")
           and r["status"] in ("feasible", "infeasible") and not r.get("metrics", {}).get("error")]
    return policy, own, policy.best(own)


def _point(policy, individuals, best, *, manual=False):
    cfg = policy.config
    row = individuals[best["index"]-1]
    task_id = row["task_id"]
    metrics = _dict(row["metrics_json"])
    require({k: v for k, v in metrics.items() if k != "_bo"} == best.get("metrics"),
            "实测值与断点不一致，未生成复核输入")
    physical = _dict(row["params_json"])
    x = best["x"]
    require(len(x) == len(policy.names) and all(0 <= number(v, "坐标") <= 1 for v in x),
            "候选坐标不在设计范围内")
    actual = policy.physical(x)
    require(physical.keys() == actual.keys() and
            all(math.isclose(number(physical[k], k), v, rel_tol=1e-13, abs_tol=1e-14) for k, v in actual.items()),
            "候选实际参数与 BO 断点不符，未采用舍入值或默认值")
    judged = policy.assess(best["metrics"])
    require((judged["feasible"] or manual) and judged["status"] == best["status"]
            and judged["feasible"] == best["feasible"] and judged["objective"] == best["objective"]
            and judged["constraints"] == best["constraints"], "候选现有指标不能复核为可行，已停止导出")
    require(all(k in t and isinstance(t[k], str) for t in cfg["targetsList"] for k in ("name", "path")),
            "任务缺少目标名或源结果路径")
    env = cfg.get("env") or {}
    window = env.get("stableTime") if env.get("useStableTime", True) else None
    candidate = {"task_id": task_id, "index": best["index"], "phase": best["phase"],
                 "selection": "manual" if manual else "pre_confirmation_candidate",
                 "feasible": judged["feasible"], "objective": policy.objective,
                 "mode": "maximize" if policy.sign > 0 else "minimize",
                 "measured_value": best["objective"], "constraints": best["constraints"],
                 "parameters": physical,
                 "parameter_units": {p["name"]: p["unit"] for p in cfg["paramsList"] if p.get("unit")},
                 "recorded_window_start_ns": number(window, "统计起点") if window is not None else None,
                 "readouts": [{**{key: t.get(key) for key in ("name", "path", "mode", "extractMethod",
                                                               "multiplier", "sourceFrequencyUnit", "sourceUnit",
                                                               "outputUnit", "unit", "quantity")},
                               "value": best["metrics"].get(t["name"]),
                               "fluc_rel": best["metrics"].get(t["name"]+"_fluc_rel"),
                               "fluc_abs": best["metrics"].get(t["name"]+"_fluc_abs")}
                              for t in cfg["targetsList"]]}
    return candidate


def task_candidate(task, checkpoint, individuals, *, closing=False):
    policy, _, best = _verified_history(task, checkpoint, individuals, closing=closing)
    require(best is not None, "本次任务没有可以独立复现的可行设计点，未用历史点或复核点代替")
    cfg = policy.config
    return cfg["cstPath"], cfg["projectRevision"], policy.names, _point(policy, individuals, best)


def review_points(task, checkpoint, individuals, indices=()):
    """Return verified selectable points or the requested points in click order."""
    policy, own, best = _verified_history(task, checkpoint, individuals)
    lookup = {r["index"]: r for r in own}
    require(len(indices) <= 5 and len(set(indices)) == len(indices), "请选择至多 5 个不同的 CST 点")
    require(all(i in lookup for i in indices), "仅可选择本次实际完成的 CST 设计点，不能选复用、失败或复算点")
    points = [_point(policy, individuals, lookup[i], manual=True) for i in (indices or lookup)]
    if indices:
        require(len({signature(c["parameters"]) for c in points}) == len(points), "选中的点含重复参数，请保留一份")
    return policy, points, best["index"] if best is not None else None


def export_task(task, checkpoint, individuals, project=None):
    try:
        path, revision, active, candidate = task_candidate(task, checkpoint, individuals)
        m = source_model(project or path, candidate["parameters"], expected_revision=revision, active=active)
        return build_bundle(m, candidate)
    except Unsupported:
        raise
    except (KeyError, IndexError, TypeError, AttributeError, ArithmeticError, ValueError) as exc:
        raise Unsupported("工程或 BO 存档结构异常，未能核实最优设计点") from exc
