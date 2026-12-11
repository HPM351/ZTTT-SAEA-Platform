import time
import gc
from math import isclose
from pathlib import Path
import sys
import os
import json
import traceback

from project_config import ensure_cst_on_sys_path, get_error_packages_dir

ensure_cst_on_sys_path()

# 从同级目录导入 evaluator
from .evaluator import (analyze_spectrum, analyze_time_spectrum, extract_bandwidth,
                        extract_freq_extremum, extract_freq_point, get_time_domain_metric)
from .error_packager import ErrorPackager
from .task_runtime import task_status_flags

def parse_cst_parameters(cst_path):
    """
    扫描 CST 项目目录,提取数值型变量
    """
    params = {}
    cst_dir = os.path.splitext(cst_path)[0]

    if not os.path.exists(cst_dir):
        return params

    # 策略 A: 读取 Parameters.json
    json_path = os.path.join(cst_dir, "Model", "Parameters.json")
    if os.path.exists(json_path):
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if "parameters" in data:
                for item in data["parameters"]:
                    name = item.get("name")
                    expr_str = item.get("expr")
                    if name and expr_str:
                        try:
                            params[name] = float(expr_str)
                        except ValueError:
                            pass
                if params: return params
        except Exception:
            pass

    # 策略 B: 搜索 Model.par
    par_file_path = None
    for root, dirs, files in os.walk(cst_dir):
        if "Model.par" in files:
            par_file_path = os.path.join(root, "Model.par")
            break

    if par_file_path:
        content = []
        for enc in ['utf-8', 'gbk', 'latin-1']:
            try:
                with open(par_file_path, 'r', encoding=enc) as f:
                    content = f.readlines()
                break
            except:
                continue

        for line in content:
            if "=" in line:
                try:
                    parts = line.split("=", 1)
                    key = parts[0].strip()
                    val_str = parts[1].strip().replace('"', '').replace(';', '')
                    params[key] = float(val_str)
                except:
                    pass
    return params


def _log(message):
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    print(message.encode(encoding, errors="backslashreplace").decode(encoding), flush=True)


def _wait_for_bo_postprocessing(modeler, result_wait):
    # The primary solver can go idle while secondary quantities are still being evaluated.
    time.sleep(max(5.0, result_wait))
    deadline = time.monotonic() + 30.0
    info = modeler.get_solver_run_info()
    while info.get("state") == "RUNNING" and time.monotonic() < deadline:
        time.sleep(1.0)
        info = modeler.get_solver_run_info()
    if info.get("state") == "RUNNING":
        raise RuntimeError("等待 CST 后处理结束超时")
    return info


def _file_timestamp(path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _verified_pic_run_id(project, result_dir, previous_writes):
    """Corroborate the generic PIC API error with this run's native artifacts."""
    try:
        for name, before in previous_writes.items():
            after = _file_timestamp(result_dir / name)
            if after is None or (before is not None and after <= before):
                return None

        log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace").lower()
        if "solver finished successfully" not in log or "*** error ***" in log:
            return None
        if "Postprocessing.log" in previous_writes:
            log = (result_dir / "Postprocessing.log").read_text(encoding="utf-8", errors="replace")
            if "Template based post-processing finished at:" not in log:
                return None

        # CST appends a separate JSON document for each saved parametric run.
        decoder = json.JSONDecoder()
        remaining = (result_dir / "simulation_overview.json").read_text(encoding="utf-8-sig").lstrip()
        overview = {}
        while remaining:
            overview, end = decoder.raw_decode(remaining)
            remaining = remaining[end:].lstrip()
        run = overview["solver_runs_and_tasks"]["solver_run"]
        run_id = run["opt_par_run_id"]
        if run["return_code"] != 1 or type(run_id) is not int or run_id <= 0:
            return None
        messages = project.get_messages()
        if any(message["type"] == "ERROR" for message in messages):
            return None
        if not any(message["text"] == "Successfully finished Secondary Quantity Evaluation."
                   for message in messages):
            return None
        return run_id
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def _run_completed(result_dir, previous_writes):
    """PIC 这一轮运行在 CST 自己写的记录里是不是正常算完的（12-11 加，停止指令发出后才用）：
    Model.log 是启动这一轮时重写的，里面要有 “solver finished successfully”、没有出错；simulation_overview.json 是
    追加的，最后一段是这一轮，return_code 得是 1。是返回 True，不是返回 False，读不出来返回 None（不下结论）。"""
    try:
        after = _file_timestamp(result_dir / "Model.log")
        before = previous_writes.get("Model.log")
        if after is None or (before is not None and after <= before):
            return False
        log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace").lower()
        if "solver finished successfully" not in log or "*** error ***" in log:
            return False

        # CST appends a separate JSON document for each saved parametric run.
        decoder = json.JSONDecoder()
        remaining = (result_dir / "simulation_overview.json").read_text(encoding="utf-8-sig").lstrip()
        overview = {}
        while remaining:
            overview, end = decoder.raw_decode(remaining)
            remaining = remaining[end:].lstrip()
        return overview["solver_runs_and_tasks"]["solver_run"]["return_code"] == 1
    except (OSError, ValueError, TypeError, KeyError):
        return None


def run_single_simulation(project, param_dict, targets_list, env_cfg, cst_path, cst_env=None):
    """
    执行单次 CST 仿真,提取特征并返回扁平化的物理量字典。
    支持动态目标列表解析与智能提取分发。
    cst_env: 可选,用于失败时重新打开 project 做重试。
    """
    metrics = {}
    failed_param = None  # 记录 CST 参数写入失败的参数, 随报错包携带
    fresh = env_cfg.get("requireFreshResults", False)

    use_stable_time = env_cfg.get('useStableTime', True)
    stable_time = env_cfg.get('stableTime', 20.0) if use_stable_time else 0.0

    try:
        # 1. 写入参数
        modeler = project.model3d
        # 第一层预防: 写前确认 + 沉降等待
        # 上一轮求解器的后处理(Solver_PP/matrixcalc)可能仍在收尾, 且 is_solver_running 不可靠:
        # 主求解器退出即返回 False, 但 CST 内部后处理仍在占用。先等空闲+沉降, 再放行写入。
        _idle_wait = 0.0
        idle_ok = False
        while _idle_wait < 120.0:
            try:
                if not modeler.is_solver_running():
                    idle_ok = True
                    break
            except Exception:
                pass
            time.sleep(1.0)
            _idle_wait += 1.0
        if not idle_ok:
            raise RuntimeError("CST 求解器仍在运行且 120s 内未退出, 拒绝写入参数(防竞态)")
        param_settle = float(env_cfg.get('paramSettle', 5.0))
        if param_settle > 0:
            time.sleep(param_settle)

        param_str = ', '.join(f'{k}={v}' for k, v in list(param_dict.items())[:3])
        _log(f"  [CST] 写入参数: {param_str}...")
        # 失败重试为可选保险而非主力(模态弹窗环境默认关闭): env paramRetry 设置次数, 每 5s 一次
        param_retries = int(env_cfg.get('paramRetry', 0))
        if fresh:
            # Keep historical CST Run IDs in the private project.
            indices = {modeler.GetParameterName(i): i for i in range(modeler.GetNumberOfParameters())}
            precisions = env_cfg.get("parameterPrecision", {})
            changes = {}
            for name, value in param_dict.items():
                failed_param = f"{name}={value}"
                if name not in indices:
                    raise ValueError(f"CST 项目中不存在参数 {name}")
                index = indices[name]
                if name in precisions:
                    # Keep the editable CST expression in decimal form as well.
                    literal = f"{value:.{precisions[name]}f}"
                    if "." in literal:
                        literal = literal.rstrip("0").rstrip(".")
                    if modeler.GetParameterSValue(index) != literal:
                        changes[name] = literal
                elif not isclose(modeler.GetParameterNValue(index), value, rel_tol=1e-12, abs_tol=1e-12):
                    changes[name] = value
            for name, value in changes.items():
                failed_param = f"{name}={value}"
                if isinstance(value, str):
                    modeler.StoreParameter(name, value)
                else:
                    modeler.StoreDoubleParameter(name, float(value))
            if changes and modeler.RebuildOnParametricChange(False, False) is False:
                raise RuntimeError("CST 参数化重建失败")
            failed_param = None
        for k, v in (() if fresh else param_dict.items()):
            for attempt in range(param_retries + 1):
                try:
                    modeler.add_to_history('StoreParameter', f'StoreParameter("{k}", "{v}")')
                    break
                except Exception as pe:
                    if attempt == param_retries:
                        # CST 参数写入报错(参数名不存在/表达式非法/值域超界/持续冲突等)
                        failed_param = f'{k}={v}'
                        _log(f"  [CST] ❌ 参数 {k}={v} 写入失败: {pe}")
                        raise
                    _log(f"  [CST] ⚠️ 参数 {k}={v} 写入冲突, 5s 后重试 {attempt + 1}/{param_retries}: {pe}")
                    time.sleep(5.0)

        # 2. 非阻塞启动求解器 + 轮询 + 中间态结果刷新
        poll_interval = float(env_cfg.get('pollInterval', 15.0))
        # 看门狗: 求解器最大墙钟时间。CST 参数报错常导致求解器挂死, is_solver_running 永远为 True, 没有上限会无限等下去
        solver_timeout = float(env_cfg.get('solverTimeout', 1800.0))
        _log(f"  [CST] 启动求解器(非阻塞)... 轮询间隔 {poll_interval}s, 看门狗上限 {solver_timeout:.0f}s")
        native_dir = None
        previous_writes = {}
        target_paths = [target["path"] for target in targets_list if target.get("path")]
        if fresh and target_paths and modeler.get_active_solver_name() == "PT PIC":
            native_dir = Path(cst_path).with_suffix("") / "Result"
            names = ["Model.log", "simulation_overview.json"]
            if any(path.startswith("Tables\\") for path in target_paths):
                names.append("Postprocessing.log")
            previous_writes = {name: _file_timestamp(native_dir / name) for name in names}
        # 参数化重建后给前端一点沉降时间: 历史列表长的工程重建慢, 紧接着启动会报 "Simulation could not be started",
        # 且前端卡在"求解器运行中"(没有求解器进程, 工程也关不掉)。没给 rebuildSettle 时按建模历史树的长度算：
        # 每步 0.06 s、下限 3 s、上限 40 s（12-03 实测：12 腔 74 步 3 s 够，ACO FR 128 步要更长，C_260515 556 步要 30 s）
        if env_cfg.get('rebuildSettle') is None:
            try:
                history = Path(cst_path).with_suffix('') / 'Model' / '3D' / 'ModelHistory.json'
                steps = len(json.loads(history.read_text(encoding='utf-8')).get('history') or [])
            except Exception:  # noqa: BLE001 读不到历史树就按原来的默认 3 s
                steps = 50
            rebuild_settle = min(40.0, max(3.0, 0.06 * steps))
        else:
            rebuild_settle = float(env_cfg['rebuildSettle'])
        if rebuild_settle > 0:
            time.sleep(rebuild_settle)
        try:
            modeler.start_solver()
        except InterruptedError:
            raise                      # 停止指令, 不重试
        except Exception as start_exc:
            # 启动失败: CST 前端会留下"求解器运行中"的假状态, 先中止清掉它, 再重试一次
            _log(f"  [CST] 启动求解器失败({start_exc}), 中止后重试一次")
            try:
                modeler.abort_solver()
            except Exception as abort_e:  # noqa: BLE001
                _log(f"  [CST] abort_solver() 失败(仅记录): {abort_e}")
            time.sleep(float(env_cfg.get('restartWait', 8.0)))
            modeler.start_solver()

        # 非阻塞启动后求解器进程可能尚未注册运行态: 先等到它确认真在运行,
        # 避免立即读成 False 而直接进入参数写入, 撞上"运行中写参数"的竞态
        _start_wait = 0.0
        confirmed_running = False
        while _start_wait < 60.0:
            try:
                if modeler.is_solver_running():
                    confirmed_running = True
                    break
            except Exception:
                pass
            time.sleep(1.0)
            _start_wait += 1.0

        if fresh and not confirmed_running:
            raise RuntimeError("CST 未进入求解状态，已拒绝读取该点的结果")

        elapsed = 0.0
        timed_out = False
        stopping = False
        _stop_task_id = env_cfg.get('task_id')
        while modeler.is_solver_running():
            # 停止检查：前端急停指令到达后，无需等待看门狗超时，直接中止求解器。
            # 发出中止后不在这一圈里往上走，等求解器真的停下（12-11）：它刚启动时常常不理会中止、照常把这一点算完，
            # 那样就照常读结果、记进记录；被中止的才算中断。最多等到看门狗上限
            if not stopping and _stop_task_id and task_status_flags.get(_stop_task_id) in {"stopping", "stopped"}:
                stopping = True
                _log(f"  [CST] 收到停止指令({_stop_task_id})，中止求解器")
                try:
                    modeler.abort_solver()
                except Exception as abort_e:  # noqa: BLE001
                    _log(f"  [CST] abort_solver() 失败(仅记录): {abort_e}")
            time.sleep(poll_interval)
            elapsed += poll_interval
            # Keep legacy live updates. Cold BO reads results after post-processing.
            if not fresh:
                modeler.add_to_history('ResultTree', 'ResultTree.UpdateTree()')
            if elapsed > solver_timeout:
                # 疑似卡死: 中止求解器, 转成可捕获异常(自动触发报错打包+判死区)
                timed_out = True
                _log(f"  [CST] ⚠️ 求解器运行 {elapsed:.0f}s 仍未结束, 判定疑似卡死, 中止求解器")
                try:
                    modeler.abort_solver()
                except Exception as abort_e:  # noqa: BLE001
                    _log(f"  [CST] abort_solver() 失败(仅记录): {abort_e}")
                break

        if timed_out:
            if stopping:
                raise InterruptedError("User stopped the task manually.")
            raise RuntimeError(f"CST 求解器疑似卡死(超过 {solver_timeout:.0f}s 未结束), 已中止")
        if stopping and not fresh:
            raise InterruptedError("User stopped the task manually.")

        result_wait = float(env_cfg.get('resultWaitTime', 3.0))
        try:
            run_info = _wait_for_bo_postprocessing(modeler, result_wait) if fresh else {}
        except RuntimeError:
            if stopping:                 # 停止之后后处理没等到头：和以前一样按中断算，不记成求解失败
                raise InterruptedError("User stopped the task manually.") from None
            raise
        _log(f"  [CST] 求解器结束 (耗时 {elapsed:.0f}s)，保存项目...")
        project.save()
        solver_state = run_info.get("state")
        solver_message = run_info.get("message") or f"CST 求解状态为 {solver_state}"
        verify_pic = (native_dir is not None and solver_state == "ERROR"
                      and solver_message.strip() == "Terminated on unknown error")
        failed = solver_state in {"ERROR", "FAILED", "ABORTED", "CANCELLED"} and not verify_pic
        if stopping and (failed or (native_dir is not None and _run_completed(native_dir, previous_writes) is False)):
            # 中止生效了（接口报的是中止，或者 CST 自己的记录里没有这一轮算完的痕迹）：这一点算中断
            raise InterruptedError("User stopped the task manually.")
        if failed:
            raise RuntimeError(solver_message)
        if stopping:
            _log(f"  [CST] 停止指令到达后求解器没有理会中止、照常把这一点算完了（耗时 {elapsed:.0f}s），照常读结果")

        # 3. 等待 CST 将结果写入磁盘
        _log(f"  [CST] 等待 {result_wait}s 让结果写入磁盘...")
        time.sleep(result_wait)

        verified_run_id = _verified_pic_run_id(project, native_dir, previous_writes) if verify_pic else None
        if verify_pic and verified_run_id is None:
            raise RuntimeError(solver_message)

        # 4. 校验结果文件
        import cst.results
        cst_dir = os.path.splitext(cst_path)[0]
        # CST 结果通常在 .results 目录下
        results_dir = cst_dir + '.results'
        if os.path.exists(results_dir):
            result_files = os.listdir(results_dir)
            total_size = sum(os.path.getsize(os.path.join(results_dir, f)) for f in result_files if os.path.isfile(os.path.join(results_dir, f)))
            _log(f"  [CST] 结果目录: {len(result_files)} 个文件, 总大小 {total_size / 1024:.1f} KB")
        elif not fresh:
            _log(f"  [CST] ⚠️ 结果目录不存在: {results_dir}")

        # 5. 打开结果文件（带重试）
        res = None
        for attempt in range(3):
            try:
                res = cst.results.ProjectFile(cst_path, allow_interactive=True)
                break
            except Exception as open_e:
                _log(f"  [CST] ⚠️ 打开结果文件失败 (尝试 {attempt+1}/3): {open_e}")
                if attempt < 2:
                    time.sleep(2.0)

        if res is None:
            raise RuntimeError(f"无法打开 CST 结果文件 (已重试 3 次): {cst_path}")
        if fresh:
            tree = res.get_3d()
            checked_runs = [0] if param_dict else []
            if verified_run_id is not None and param_dict:
                checked_runs.append(verified_run_id)
            for run_id in checked_runs:
                current = tree.get_parameter_combination(run_id)
                mismatched = [name for name, value in param_dict.items()
                              if name not in current or not isclose(current[name], value, rel_tol=1e-10, abs_tol=1e-9)]
                if mismatched:
                    label = "当前 Run" if run_id == 0 else f"Run ID {run_id}"
                    raise RuntimeError(f"CST {label} 的参数与本次提交不一致：{', '.join(mismatched)}")
            if verified_run_id is not None:
                for path in target_paths:
                    if not {0, verified_run_id}.issubset(tree.get_run_ids(path)):
                        raise RuntimeError(f"CST Run ID {verified_run_id} 缺少本轮结果路径 {path}")
                _log(f"  [CST] 接口报告通用错误，已核对本轮 PIC 完成记录、Run ID {verified_run_id} 和输出路径")

        # 6.核心:遍历前端传来的动态目标列表进行数据抓取
        for t_cfg in targets_list:
            t_name = t_cfg.get('name', 'Unknown')
            t_path = t_cfg.get('path', '')
            t_mode = t_cfg.get('mode', 'maximize')
            extract_method = t_cfg.get('extractMethod', 'time_mean')
            multiplier = float(t_cfg.get('multiplier', 1.0))

            if not t_path:
                continue

            try:
                # 规则 A:频域找主峰
                if extract_method in {'freq_peak', 'time_fft'}:
                    target_val = t_cfg.get('target_val') if t_mode == 'target' else None
                    blind_gap = (t_cfg.get('constraints') or {}).get('max_diff')
                    if fresh or extract_method == 'time_fft':
                        target_val = float(target_val) / multiplier if target_val is not None else None
                        blind_gap = float(blind_gap) / multiplier if blind_gap is not None else None
                    if extract_method == 'time_fft':
                        f_val, side_ratio, fft_curve = analyze_time_spectrum(res, t_path, stable_time, target_val, blind_gap)
                    else:
                        f_val, side_ratio, fft_curve = analyze_spectrum(res, t_path, target_val, blind_gap)

                    metrics[t_name] = f_val * multiplier if f_val != -1 else f_val
                    metrics[f'{t_name}_curve'] = fft_curve

                    if side_ratio is not None:
                        metrics[f'{t_name}_side_ratio'] = side_ratio

                # 规则 B:直接读取单值标量 (例如驻波比、损耗等 0D 结果)
                elif extract_method == '0d_scalar':
                    item = res.get_3d().get_result_item(t_path)
                    values = item.get_ydata()
                    try:
                        val = float(values)
                    except (TypeError, ValueError):
                        val = float(values[0])
                    metrics[t_name] = val * multiplier

                # 规则 C:带宽提取
                elif extract_method == 'bandwidth':
                    threshold = t_cfg.get('bw_threshold', -10.0)
                    compare = t_cfg.get('bw_compare', 'less')
                    freq_range = t_cfg.get('bw_freq_range', None)
                    data = extract_bandwidth(res, t_path, threshold, compare, freq_range)
                    val = data.get('value', 0.0) if not fresh or data['valid'] else None
                    metrics[t_name] = val * multiplier if val is not None else None
                    metrics[f'{t_name}_start_freq'] = data.get('start_freq', 0.0)
                    metrics[f'{t_name}_end_freq'] = data.get('end_freq', 0.0)
                    metrics[f'{t_name}_center_freq'] = data.get('center_freq', 0.0)
                    metrics[f'{t_name}_curve'] = data.get('curve')

                # 规则 D:指定频率点读取
                elif extract_method == 'freq_point':
                    target_freq = t_cfg.get('target_freq', 0.0)
                    use_interp = t_cfg.get('freq_interp', True)
                    require_extremum = t_cfg.get('require_extremum', False)
                    extremum_type = t_cfg.get('extremum_type', 'min')

                    data = extract_freq_point(res, t_path, target_freq, use_interp)
                    val = data.get('value') if data.get('valid', False) else None
                    metrics[t_name] = val * multiplier if val is not None else None
                    metrics[f'{t_name}_actual_freq'] = data.get('actual_freq', 0.0)
                    metrics[f'{t_name}_curve'] = data.get('curve')

                    # 如果要求该点为极值点,额外提取极值信息用于约束检查
                    if require_extremum:
                        extremum_data = extract_freq_extremum(res, t_path, extremum_type)
                        extremum_val = extremum_data.get('value', 0.0)
                        extremum_freq = extremum_data.get('freq', 0.0)
                        metrics[f'{t_name}_extremum_val'] = extremum_val * multiplier
                        metrics[f'{t_name}_extremum_freq'] = extremum_freq
                        # 检查指定频率点是否是极值点(允许0.1GHz的容差)
                        if extremum_data.get('valid', False):
                            is_extremum = abs(target_freq - extremum_freq) < 0.1
                            metrics[f'{t_name}_is_extremum'] = 1.0 if is_extremum else 0.0
                        else:
                            metrics[f'{t_name}_is_extremum'] = None

                # 规则 E:时域稳态求平均 (默认兜底)
                else:
                    data = get_time_domain_metric(res, t_path, stable_time)
                    val = data.get('mean') if data.get('valid', False) else None
                    metrics[t_name] = val * multiplier if val is not None else None
                    metrics[f'{t_name}_curve'] = data.get('curve')
                    # 提取双轨波动率,且绝对波动必须同频乘以用户的量纲!
                    metrics[f'{t_name}_fluc_rel'] = data.get('fluc_rel', 0.0)
                    metrics[f'{t_name}_fluc_abs'] = data.get('fluc_abs', 0.0) * (abs(multiplier) if fresh else multiplier)

            except Exception as inner_e:
                # 容错拦截：如果这个特定的指标没提出来（比如路径错了，或者 CST 没出这个图）
                # 记录警告，并给予默认的死区数值，但绝不中断整个个体的打分！
                _log(f"⚠️ 指标 [{t_name}] 提取失败，记录为缺失。原因: {inner_e}")

                # 给一个兜底的数值,防止后续计分器因为找不到 Key 报错
                metrics[t_name] = None

                # 如果这个指标前端需要画曲线,塞一个空的曲线数据进去,防止前端 ECharts 渲染崩溃
                if extract_method in ['freq_peak', 'time_mean', 'bandwidth', 'freq_point', '0d_scalar']:
                    metrics[f'{t_name}_curve'] = {'x': [], 'y': []}

    except InterruptedError:
        # 急停指令：直接穿透，交由任务层做 stopped 收尾，不判死区、不打包报错
        raise
    except Exception as e:
        # 外层的 try-except 现在只负责捕捉"致命错误"
        # 例如:CST 软件卡死、求解器彻底报错没跑完、文件读写权限被拒等
        metrics['error'] = str(e)
        _log(f"❌ CST 致命仿真失败: {e}")
        _log(f"   完整堆栈:\n{traceback.format_exc()}")
        # 报错自动打包: 参数快照 + CST 日志 + 项目文件清单, 供带回本地分析
        try:
            ErrorPackager(
                name=env_cfg.get('jobName', 'cst_run'),
                out=str(get_error_packages_dir()),
                cfg={'params': param_dict, 'env_cfg': env_cfg},
                project=os.path.splitext(cst_path)[0],
                extra={'cst_path': cst_path, 'failed_param': failed_param},
            ).capture()
        except Exception as pack_e:
            _log(f"⚠️ 报错打包失败(不影响主流程): {pack_e}")
    finally:
        try:
            del res
        except:
            pass
        gc.collect()

    return metrics
