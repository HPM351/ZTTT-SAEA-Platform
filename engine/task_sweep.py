import asyncio
import json
import itertools
import math
import os
import numpy as np
from database import SessionLocal, Task, Individual, Waveform
from .bo_cold import required_number, validate_cst_targets, validate_fluctuation_pair
from .cst_wrapper import run_single_simulation
from .error_packager import ErrorPackager
from .task_runtime import finish_task
from .job_files import remove_working_project, working_project


def sweep_environment(config):
    """Use the saved sweep window, keeping the historical default for older projects."""
    saved = config.get("env")
    if saved is not None and not isinstance(saved, dict):
        raise ValueError("扫参的时间设置必须是一个对象")
    env = {"useStableTime": True, "stableTime": 20.0, **(saved or {})}
    if not isinstance(env["useStableTime"], bool):
        raise ValueError("截取稳态区间必须为开或关")
    if env["useStableTime"]:
        try:
            start = float(env["stableTime"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("请填写有限的稳态起始时间") from exc
        if isinstance(env["stableTime"], bool) or not math.isfinite(start):
            raise ValueError("请填写有限的稳态起始时间")
        env["stableTime"] = start
    return env


def validate_sweep_config(config):
    """在创建任务前核对实际会使用的字段，统一历史配置中的数值字符串。"""
    sweep_environment(config)
    params = config.get("paramsList")
    if not isinstance(params, list) or not all(isinstance(p, dict) for p in params):
        raise ValueError("扫参参数列表格式无效")
    if any(not isinstance(p.get("isSweep", False), bool) for p in params):
        raise ValueError("扫描变量开关必须为开或关")
    if not any(p.get("isSweep") for p in params):
        raise ValueError("请至少选择一个扫描变量")
    names = [p["name"].strip() if isinstance(p.get("name"), str) else "" for p in params]
    if not all(names) or len(names) != len(set(names)):
        raise ValueError("扫参变量名称必须非空且唯一")
    for p, name in zip(params, names):
        if not p.get("isSweep"):
            p["val"] = required_number(p.get("val"), name + " 的固定值")
            continue
        points = required_number(p.get("points", 1), name + " 的扫描点数")
        if not points.is_integer() or not 1 <= points <= 2**53 - 1:
            raise ValueError(f"{name} 的扫描点数必须为正整数，且不能超出网页可精确表示的范围")
        p["points"] = int(points)
        p["min"] = required_number(p.get("min"), name + " 的起点")
        if points > 1:
            p["max"] = required_number(p.get("max"), name + " 的终点")
    targets = config.get("targetsList")
    if not isinstance(targets, list) or not targets:
        raise ValueError("请至少配置一个结果指标")
    validate_cst_targets(targets, require_paths=True)
    validate_fluctuation_pair(targets)


def split_results(result, targets):
    """Keep the requested position and any usable values even if extraction is incomplete."""
    metrics, waves = {}, {}
    if not isinstance(result, dict):
        return metrics, waves, False
    for key, raw in result.items():
        if key == "error":
            continue
        if key.endswith("_curve"):
            if isinstance(raw, dict) and raw.get("x") and raw.get("y"):
                waves[key[:-6]] = raw
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            value = None
        metrics[key] = value if value is not None and math.isfinite(value) else None
    valid = "error" not in result and bool(metrics)
    for target in targets:
        value = metrics.get(target.get("name"))
        if value is None or (target.get("extractMethod") in {"freq_peak", "time_fft"} and value == -1):
            valid = False
    return metrics, waves, valid


def run_sweep_task(task_id: str, config_dict: dict, ws_manager, loop: asyncio.AbstractEventLoop, task_status_flags: dict):
    print(f"[{task_id}] 🚀 网格扫参引擎已启动...")

    cst_env = None
    cst_path = None
    ownership = {}
    valid_count = 0
    try:
        env_cfg = sweep_environment(config_dict)
        env_cfg.update(task_id=task_id, requireFreshResults=True, cancelBeforeStart=True)
        import cst.interface
        cst_env = cst.interface.DesignEnvironment()
        cst_path = working_project(task_id, config_dict['cstPath'], expected_revision=config_dict.get("projectRevision"), ownership=ownership)
        # 1. 动态获取目标列表 (TargetsList)
        targets_list = config_dict.get('targetsList', [])
        params_list = config_dict['paramsList']

        sweep_vars = []
        fixed_params = {}
        for p in params_list:
            if p.get('isSweep'):
                sweep_vars.append(p)
            else:
                fixed_params[p['name']] = p['val']

        var_names = []
        var_spaces = []
        for v in sweep_vars:
            var_names.append(v['name'])
            pts = int(v.get('points', 1))
            if pts > 1:
                space = np.linspace(v['min'], v['max'], pts).tolist()
            else:
                space = [v['min']]
            var_spaces.append(space)

        all_combinations = itertools.product(*var_spaces)
        total_steps = math.prod(len(space) for space in var_spaces)

        print(f"[{task_id}] 📊 计划进行 {total_steps} 次网格扫描...")

        project = cst_env.open_project(cst_path)

        try:
            for idx, combo in enumerate(all_combinations):
                current_step = idx + 1

                if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                    break

                print(f"  -> 正在求解 ID: {current_step}/{total_steps} ...")
                current_params = fixed_params.copy()
                current_params.update(dict(zip(var_names, combo)))

                # 2. 扔给动态 CST Wrapper 提取数据
                try:
                    m = run_single_simulation(project, current_params, targets_list, env_cfg, cst_path)
                except InterruptedError:
                    raise
                except Exception as e:
                    print(f"⚠️ 组合 {current_step} 仿真失败: {e}，跳过该组合")
                    m = {"error": str(e)}
                    # 报错自动打包: 参数快照 + CST 日志 + 项目文件清单
                    try:
                        ErrorPackager(
                            name=f"{task_id}_step{current_step}",
                            cfg={'params': current_params, 'env_cfg': env_cfg},
                            project=os.path.splitext(cst_path)[0],
                        ).capture()
                    except Exception:
                        pass

                # 3. 全自动数据分流：标量入 metrics，波形入 waves
                metrics_json, waves_json, valid = split_results(m, targets_list)
                valid_count += int(valid)

                # 组装返回给前端的数据结构
                result_data = {
                    "params": current_params,
                    "metrics": metrics_json,
                    "waves": waves_json,
                    "is_valid": valid
                }

                # 4. 极简落库：直接把字典存入 SQLite
                db = SessionLocal()
                try:
                    new_individual = Individual(
                        task_id=task_id, gen_index=1, ind_index=current_step,
                        params_json=current_params, score=0.0,
                        metrics_json=metrics_json,
                        is_valid=valid
                    )
                    db.add(new_individual)
                    db.flush()

                    new_wave = Waveform(
                        individual_id=new_individual.id, task_id=task_id, gen_index=1, ind_index=current_step,
                        waves_json=waves_json
                    )
                    db.add(new_wave)
                    db.commit()
                except Exception as db_e:
                    db.rollback()
                    raise RuntimeError(f"组合 {current_step} 未能写入数据库") from db_e
                finally:
                    db.close()

                # --- WebSocket 推送给前端 ---
                payload = {"type": "sweep_progress", "current": current_step, "total": total_steps, "data": result_data}
                asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps(payload), task_id), loop)

        finally:
            project.close()

        # 5. 收尾逻辑保持不变 ...
        if not valid_count and task_status_flags.get(task_id) not in {"stopping", "stopped"}:
            raise RuntimeError(f"扫参 {total_steps} 个组合均求解失败或读数缺失，请检查日志、求解器与结果路径。")
        final_status = (
            "stopped"
            if task_status_flags.get(task_id) in {"stopping", "stopped"}
            else "completed"
        )
        finish_task(SessionLocal, task_id, final_status, task_status_flags)

        if final_status == "completed":
            asyncio.run_coroutine_threadsafe(
                ws_manager.send_to_task(json.dumps({"type": "finish", "message": f"网格扫参结束，{valid_count}/{total_steps} 个组合读数有效。",
                                                   "valid": valid_count, "failed": total_steps - valid_count}), task_id), loop)
        else:
            asyncio.run_coroutine_threadsafe(
                ws_manager.send_to_task(json.dumps({"type": "stopped", "message": "🛑 扫参任务已中断"}), task_id), loop)

    except InterruptedError:
        # 急停指令：扫参任务走 stopped 收尾（与 task_saea/nn_service 对齐）
        finish_task(SessionLocal, task_id, "stopped", task_status_flags)
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "stopped", "message": "扫参任务已被手动终止"}), task_id), loop)
    except Exception as e:
        task_status_flags[task_id] = "error"
        try:
            with SessionLocal.begin() as db:
                db.query(Task).filter_by(id=task_id).update({"status": "error"})
        except Exception as status_error:
            print(f"[{task_id}] 无法写入错误状态: {status_error}", flush=True)
        err_msg = f"引擎异常中断: {str(e)}"
        print(f"[{task_id}] ❌ {err_msg}")
        asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps({"type": "error", "message": err_msg}), task_id), loop)
    finally:
        if cst_env: cst_env.close()
        # 跑完的任务不留工程副本（设置页选了“复制，成功后删除”时）；停下的留着给续跑
        if cst_path and task_status_flags.get(task_id) == "completed" and valid_count == total_steps:
            remove_working_project(task_id, config_dict['cstPath'], ownership=ownership)
