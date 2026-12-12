import asyncio
import json
import os
import numpy as np
import geatpy as ea
from database import SessionLocal, Task, Generation, Individual, Waveform, Checkpoint
from sqlalchemy import text
# 导入底层驱动和打分系统
from .cst_wrapper import run_single_simulation
from .evaluator import score_and_validity
from .checkpoint_manager import save_checkpoint, load_checkpoint
from .error_packager import ErrorPackager
from .job_files import remove_working_project, working_project


def recorded_batch(task_id, gen, population, names, fixed, planned):
    """Reconcile durable positions before accepting any new rows for this batch."""
    records = {}
    with SessionLocal() as db:
        rows = (db.query(Individual, Waveform)
                .outerjoin(Waveform, Waveform.individual_id == Individual.id)
                .filter(Individual.task_id == task_id, Individual.gen_index == gen)
                .order_by(Individual.ind_index).all())
        for row, wave in rows:
            index = row.ind_index
            if index in records or index is None or not 1 <= index <= len(population):
                raise ValueError(f"第 {gen} 代位置 {index} 有重复或无效历史记录，已保留原数据")
            params = row.params_json or {}
            if (set(params) != set(names).union(fixed)
                    or any(params.get(key) != val for key, val in fixed.items())
                    or row.score is None):
                raise ValueError(f"第 {gen} 代位置 {index} 的历史数据与配置不一致")
            values = [params[key] for key in names]
            if planned and not np.array_equal(population[index - 1], values):
                raise ValueError(f"第 {gen} 代位置 {index} 的断点和历史参数冲突")
            # Old checkpoints contain only the previous completed generation.
            population[index - 1] = values
            saved_waves = (wave.waves_json or {}) if wave is not None else {}
            records[index] = (row.score, row.metrics_json or {}, saved_waves, row.is_valid)
    return records


def eval_pop(Phen, gen_idx, opt_names, fixed_dict, project, targets_cfg, env_cfg, cst_path, ws_manager, task_id, loop,
             task_status_flags, algo_type="SAEA-GA", global_cache=None, recorded=None):
    if global_cache is None:
        global_cache = {}
    recorded = recorded or {}
    n = Phen.shape[0]
    Fit = np.zeros((n, 1))
    current_batch_logs = []
    waves_dict = {}

    for i in range(n):
        if task_status_flags.get(task_id) in {"stopping", "stopped"}:
            raise InterruptedError("User stopped the task manually.")
        index = i + 1
        p = {**{k: float(v) for k, v in zip(opt_names, Phen[i, :])}, **fixed_dict}
        if index in recorded:
            scr, metrics, waves, valid = recorded[index]
        else:
            try:
                param_key = tuple(round(p[k], 5) for k in sorted(p.keys()))
                if param_key in global_cache:
                    print(f"  -> Gen {gen_idx} | 个体 {index}/{n} 🎯 命中缓存！直接读取历史数据，跳过 CST...")
                    m = global_cache[param_key]
                else:
                    print(f"  -> Gen {gen_idx} | 个体 {index}/{n} ⚙️ 启动 CST 求解...")
                    m = run_single_simulation(project, p, targets_cfg, env_cfg, cst_path)
                    if 'error' not in m:
                        global_cache[param_key] = m
                    else:
                        print(f"[{task_id}] 个体 {index} 求解失败: {m['error']}", flush=True)
                score, valid = score_and_validity(m, targets_cfg, algo_type)
                scr = float(score)
                metrics = {k: v for k, v in m.items() if not k.endswith('_curve') and k != 'error'}
                waves = {k: v for k, v in m.items() if k.endswith('_curve')}
            except InterruptedError:
                raise
            except Exception as exc:
                print(f"[{task_id}] 第 {gen_idx} 代个体 {index} 评估出错: {exc}", flush=True)
                scr = -50000.0 if algo_type == "BO" else -1e7
                metrics, waves, valid = {}, {}, False
                try:
                    ErrorPackager(
                        name=f"{task_id}_gen{gen_idx}_ind{index}",
                        cfg={'params': p, 'env_cfg': env_cfg}, project=os.path.splitext(cst_path)[0],
                    ).capture()
                except Exception:
                    pass

            with SessionLocal.begin() as db:
                # SQLite has historic duplicates, so installing a unique index on startup
                # would break existing databases. Reserve the writer before checking.
                db.execute(text("BEGIN IMMEDIATE"))
                if db.query(Individual.id).filter_by(task_id=task_id, gen_index=gen_idx, ind_index=index).first():
                    raise RuntimeError(f"第 {gen_idx} 代位置 {index} 已有记录，已保留原数据")
                row = Individual(task_id=task_id, gen_index=gen_idx, ind_index=index, params_json=p,
                                 score=scr, metrics_json=metrics, is_valid=valid)
                db.add(row)
                db.flush()
                db.add(Waveform(individual_id=row.id, task_id=task_id, gen_index=gen_idx,
                                ind_index=index, waves_json=waves))

        Fit[i, 0] = scr
        current_batch_logs.append({"No": index, "Score": scr, "metrics": metrics, "params": p, "is_valid": valid})
        waves_dict[str(index)] = {**waves, "params": p}
        message = {"type": "individual_progress", "gen": gen_idx, "ind": index, "total_ind": n,
                   "score": scr, "metrics": metrics, "is_valid": valid, "wave_data": waves_dict[str(index)]}
        asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps(message), task_id), loop)
    return Fit, current_batch_logs, waves_dict


def run_optimization_task(task_id: str, config_dict: dict, ws_manager, loop: asyncio.AbstractEventLoop,
                          task_status_flags: dict):
    """
    后台任务的主控枢纽：完美融合 SAEA-GA, PSO, BO 三大引擎
    """
    print(f"[{task_id}] 🚀 多擎联合仿真核心已启动...")

    cst_env = None
    cst_path = None

    try:
        import cst.interface
        cst_env = cst.interface.DesignEnvironment()
        # === 1. 解析前端全量配置 ===
        cst_path = working_project(task_id, config_dict['cstPath'])
        algo_cfg = config_dict['algo']

        targets_cfg = config_dict.get('targetsList', [])
        env_cfg = dict(config_dict.get('env', {}))
        env_cfg['task_id'] = task_id

        algo_type = algo_cfg.get('type', 'SAEA-GA')
        n_pop = algo_cfg['nPop']
        n_gen = algo_cfg['nGen']

        opt_names, opt_bounds = [], []
        fixed_dict = {}
        for item in config_dict['paramsList']:
            if item['opt']:
                opt_names.append(item['name'])
                opt_bounds.append([item['min'], item['max']])
            else:
                fixed_dict[item['name']] = item['val']

        ranges = np.array(opt_bounds).T

        # === 2. 提取并准备“基因注入 (先验知识)” ===
        inject_json_str = algo_cfg.get('injectJson', '')
        injection_vec = None
        if inject_json_str and inject_json_str.strip() and algo_type != 'BO':
            try:
                inject_dict = json.loads(inject_json_str)
                injection_vec = []
                for i, name in enumerate(opt_names):
                    injection_vec.append(float(inject_dict.get(name, (opt_bounds[i][0] + opt_bounds[i][1]) / 2.0)))
                print(f"[{task_id}] 💉 准备注入先验参数组合")
            except Exception as e:
                print(f"[{task_id}] ⚠️ 基因注入解析失败: {e}")

        global_simulation_cache = {}
        Chrom, FitnV = None, None
        print(f"[{task_id}] 全局仿真记忆字典已挂载")

        # === 2.5. Checkpoint 断点恢复 (仅 SAEA-GA) ===
        start_gen = 1
        pending_batch = None
        if algo_type == 'SAEA-GA':
            ckpt_state = load_checkpoint(task_id)
            if ckpt_state:
                start_gen = ckpt_state["gen"] + 1
                Chrom = ckpt_state["Chrom"]
                FitnV = ckpt_state["FitnV"]
                if (ckpt_state.get("algo_type") != algo_type or ckpt_state.get("opt_names") != opt_names
                        or Chrom.shape != (n_pop, len(opt_names)) or not 1 <= start_gen <= n_gen + 1):
                    raise ValueError("断点与任务配置不一致，已保留历史记录")
                pending_batch = ckpt_state.get("pending_gen")
                if pending_batch is not None:
                    if pending_batch != start_gen or pending_batch > n_gen:
                        raise ValueError("断点中的待处理批次无效")
                elif FitnV is None or FitnV.shape != (n_pop, 1):
                    raise ValueError("已完成批次的断点数据不完整")
                global_simulation_cache = ckpt_state["cache"]
                asyncio.run_coroutine_threadsafe(
                    ws_manager.send_to_task(json.dumps({"type": "info", "message": f"已读取第 {start_gen - 1} 代断点"}), task_id),
                    loop)

        # === 3. 初始化各算法的独立大脑 ===
        FieldD = ea.crtfld('RI', np.zeros(len(opt_names)), ranges, np.ones((2, len(opt_names))))

        pso_cfg = algo_cfg.get('pso') or {}
        p_w, p_c1, p_c2 = pso_cfg.get('w', 0.8), pso_cfg.get('c1', 1.5), pso_cfg.get('c2', 1.5)
        pso_V, pbest_X, pbest_Fit, gbest_X, gbest_Fit = None, None, None, None, -np.inf

        bo_opt = None
        bo_X_history = []
        bo_Y_history = []
        current_bo_acq = 'LCB'
        if algo_type == 'BO':
            try:
                from skopt import Optimizer
                from skopt.space import Real
                bo_cfg = algo_cfg.get('bo', {})
                use_auto_acq = bo_cfg.get('useAutoAcq', False)

                acq_func = 'LCB' if use_auto_acq else bo_cfg.get('acqFunc', 'EI')
                kappa, xi = bo_cfg.get('kappa', 2.5), bo_cfg.get('xi', 0.01)
                current_bo_acq = acq_func

                bo_space = [Real(b[0], b[1], name=name) for name, b, in zip(opt_names, opt_bounds)]
                bo_opt = Optimizer(bo_space, base_estimator="GP", acq_func=acq_func,
                                   acq_func_kwargs={"kappa": kappa, "xi": xi})

                if injection_vec is not None:
                    asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(
                        json.dumps({"type": "info", "message": "🧠 贝叶斯代理模型正在吸收先验经验..."}), task_id), loop)
            except ImportError:
                raise RuntimeError(
                    "缺失 scikit-optimize 库。请在后端运行: pip install scikit-optimize"
                )

        # ========================================================
        # 4. 进化/迭代 主循环 (策略模式)
        # ========================================================
        for gen in range(start_gen, n_gen + 1):
            if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                raise InterruptedError("User stopped the task manually.")

            print(f"\n--- 🧬 开始第 {gen} 代 / 批次 | 引擎: {algo_type} ---")
            project = cst_env.open_project(cst_path)

            try:
                if algo_type == 'PSO':
                    if gen == 1:
                        Chrom = np.random.uniform(ranges[0], ranges[1], (n_pop, len(opt_names)))
                        if injection_vec is not None: Chrom[0, :] = injection_vec
                        pso_V = np.zeros_like(Chrom)
                        pbest_X = np.copy(Chrom)
                        pbest_Fit = np.full((n_pop, 1), -np.inf)
                    else:
                        r1, r2 = np.random.rand(n_pop, 1), np.random.rand(n_pop, 1)
                        pso_V = p_w * pso_V + p_c1 * r1 * (pbest_X - Chrom) + p_c2 * r2 * (gbest_X - Chrom)
                        Chrom = Chrom + pso_V
                        Chrom = np.clip(Chrom, ranges[0], ranges[1])

                elif algo_type == 'BO':
                    use_auto_acq = algo_cfg.get('bo', {}).get('useAutoAcq', False)
                    if use_auto_acq:
                        progress_ratio = gen / n_gen
                        target_acq = 'LCB' if progress_ratio <= 0.5 else 'EI'

                        if target_acq != current_bo_acq:
                            print(
                                f"[{task_id}] 🧠 BO 策略自适应切换: 测绘完成，从 {current_bo_acq} 切换为 {target_acq} 极限收敛！")
                            bo_cfg = algo_cfg.get('bo', {})
                            kappa, xi = bo_cfg.get('kappa', 2.5), bo_cfg.get('xi', 0.01)
                            bo_opt = Optimizer(bo_space, base_estimator="GP", acq_func=target_acq,
                                               acq_func_kwargs={"kappa": kappa, "xi": xi})

                            if len(bo_X_history) > 0:
                                bo_opt.tell(bo_X_history, bo_Y_history)
                            current_bo_acq = target_acq

                    if gen == 1 and injection_vec is not None:
                        bo_batch = bo_opt.ask(n_points=n_pop - 1)
                        bo_batch.insert(0, injection_vec)
                    else:
                        bo_batch = bo_opt.ask(n_points=n_pop)
                    Chrom = np.array(bo_batch)

                elif pending_batch != gen:  # SAEA-GA, fresh batch
                    if gen == 1:
                        Chrom = ea.crtpc('RI', n_pop, FieldD)
                        if injection_vec is not None: Chrom[0, :] = injection_vec
                    else:
                        rec_code, pc, mut_code, pm = algo_cfg['ga']['recCode'], algo_cfg['ga']['pc'], algo_cfg['ga'][
                            'mutCode'], algo_cfg['ga']['pm']
                        use_auto_mut = algo_cfg['ga'].get('useAutoMut', False)
                        if use_auto_mut:
                            r_low, r_high = algo_cfg['ga']['autoMutRange'][0] / 100.0, algo_cfg['ga']['autoMutRange'][
                                1] / 100.0
                            mut_code = 'mutuni' if gen / n_gen <= r_low else (
                                'mutgau' if gen / n_gen <= r_high else 'mutbga')

                        Sel = Chrom[ea.selecting('rws', FitnV, n_pop - 1), :]
                        Sel = ea.mutate(mut_code, 'RI', ea.recombin(rec_code, Sel, pc), FieldD, pm)
                        best_idx = np.argmax(FitnV)
                        Chrom = np.vstack([Chrom[best_idx, :], Sel])  # 精英 + n_pop-1 个后代 = n_pop，无需裁剪

                existing = {}
                if algo_type == 'SAEA-GA':
                    existing = recorded_batch(task_id, gen, Chrom, opt_names, fixed_dict, pending_batch == gen)
                    if pending_batch != gen and not save_checkpoint(
                            task_id, algo_type, gen - 1, Chrom, None, opt_names, global_simulation_cache,
                            extra={"pending_gen": gen}):
                        raise RuntimeError(f"第 {gen} 代计划未能保存到断点")
                    pending_batch = None

                Fit, batch_logs, waves_dict = eval_pop(Chrom, gen, opt_names, fixed_dict, project, targets_cfg, env_cfg,
                                                       cst_path, ws_manager, task_id, loop, task_status_flags,
                                                       algo_type, global_simulation_cache, recorded=existing)

                if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                    raise InterruptedError("User stopped the task manually.")

                if algo_type == 'PSO':
                    mask = Fit > pbest_Fit
                    pbest_X[mask.flatten()] = Chrom[mask.flatten()]
                    pbest_Fit[mask] = Fit[mask]
                    max_idx = np.argmax(pbest_Fit)
                    if pbest_Fit[max_idx, 0] > gbest_Fit:
                        gbest_Fit = pbest_Fit[max_idx, 0]
                        gbest_X = pbest_X[max_idx, :].copy()

                elif algo_type == 'BO':
                    bo_opt.tell(bo_batch, (-Fit).flatten().tolist())
                    bo_X_history.extend(bo_batch)
                    bo_Y_history.extend((-Fit).flatten().tolist())

                else:  # SAEA-GA
                    FitnV = ea.ranking(Fit * -1.0)  # 最大化排名：取反后按最小化排序，-1e7 惩罚值天然排最后

                best_ind = max((row for row in batch_logs if row["is_valid"]),
                               key=lambda row: row["Score"], default=None)
                best_score = float(best_ind["Score"]) if best_ind else None
                best_metrics = best_ind["metrics"] if best_ind else {}

                with SessionLocal.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    rows = db.query(Generation).filter_by(task_id=task_id, gen_index=gen).all()
                    if rows:
                        if (len(rows) != 1 or rows[0].best_score != best_score
                                or rows[0].best_metrics_json != best_metrics):
                            raise ValueError(f"第 {gen} 代汇总与历史记录冲突，已保留原数据")
                    else:
                        db.add(Generation(task_id=task_id, gen_index=gen, best_score=best_score,
                                          best_metrics_json=best_metrics))
                    if gen == 1:
                        db.query(Task).filter_by(id=task_id).update({"name": config_dict.get('taskName', 'Unnamed_Task')})
                    if algo_type == 'SAEA-GA' and not save_checkpoint(
                            task_id, algo_type, gen, Chrom, FitnV, opt_names, global_simulation_cache, session=db):
                        raise RuntimeError(f"第 {gen} 代结果和断点未能写入数据库")

                telemetry_data = {}
                try:
                    if algo_type == 'SAEA-GA':
                        # GA遥测：种群多样性(基因标准差) 与 当前变异策略
                        diversity = np.mean(np.std(Chrom, axis=0))
                        current_pm = algo_cfg['ga']['pm']
                        if algo_cfg['ga'].get('useAutoMut', False):
                            r_low = algo_cfg['ga']['autoMutRange'][0] / 100.0
                            r_high = algo_cfg['ga']['autoMutRange'][1] / 100.0
                            if gen / n_gen <= r_low:
                                current_pm = f"探索期(均匀变异)"
                            elif gen / n_gen <= r_high:
                                current_pm = f"收敛期(高斯变异)"
                            else:
                                current_pm = f"微调期(布列德变异)"
                        telemetry_data = {
                            "种群多样性 (Diversity)": f"{diversity:.4f}",
                            "当前变异状态": str(current_pm)
                        }

                    elif algo_type == 'PSO':
                        # PSO遥测：粒子群平均飞行速度 与 全局极值
                        avg_vel = np.mean(np.abs(pso_V)) if pso_V is not None else 0.0
                        telemetry_data = {
                            "群平均速度 (Velocity)": f"{avg_vel:.4f}",
                            "当前全局极值 (gBest)": f"{gbest_Fit:.2f}" if gbest_Fit != -np.inf else "N/A"
                        }

                    elif algo_type == 'BO':
                        # BO遥测：当前采集函数 与 代理模型对新样本的预测不确定度(方差)
                        model_uncertainty = "评估中..."
                        if bo_opt and len(bo_opt.models) > 0:
                            try:
                                # 让高斯过程模型输出刚刚预测的这一批点的标准差(不确定度)
                                _, std = bo_opt.models[-1].predict(bo_opt.space.transform(bo_batch), return_std=True)
                                model_uncertainty = f"{np.mean(std):.4f}"
                            except:
                                pass
                        telemetry_data = {
                            "当前采集策略 (Acq)": current_bo_acq,
                            "模型不确定度 (Std)": model_uncertainty
                        }
                except Exception as tele_e:
                    print(f"[{task_id}] ⚠️ 遥测数据提取失败: {tele_e}")

                progress_data = {
                    "type": "progress", "gen": gen, "total_gen": n_gen,
                    "best_metrics": best_metrics,
                    "message": (f"第 {gen} 批次计算完成！{algo_type} 本轮最高得分: {best_score:.2e}"
                                if best_ind else f"第 {gen} 批次计算完成，本轮没有有效样本"),
                    "batch_logs": batch_logs, "waves_dict": waves_dict,
                    "telemetry": telemetry_data
                }
                asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps(progress_data), task_id), loop)

            finally:
                # 项目可能已被 CST 关闭/失效, close 失败绝不能掩盖真实异常
                try:
                    project.close()
                except Exception as close_e:
                    print(f"[{task_id}] ⚠️ project.close() 失败(忽略, 防掩盖真实错误): {close_e}", flush=True)

        with SessionLocal.begin() as db:
            db.query(Task).filter(Task.id == task_id).update({"status": "completed"})
            db.query(Checkpoint).filter_by(task_id=task_id).delete()
        if task_id in task_status_flags: task_status_flags[task_id] = "completed"
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "finish", "message": "✅ CST 联合优化全部完成！"}), task_id),
            loop)

    except InterruptedError:
        print(f"[{task_id}] 任务已安全手动终止。")
        db = SessionLocal()
        db.query(Task).filter(Task.id == task_id).update({"status": "stopped"})
        db.commit()
        db.close()
        if task_id in task_status_flags: task_status_flags[task_id] = "stopped"
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "stopped", "message": "🛑 任务已被手动终止"}), task_id),
            loop)

    except Exception as e:
        task_status_flags[task_id] = "error"
        try:
            with SessionLocal.begin() as db:
                db.query(Task).filter_by(id=task_id).update({"status": "error"})
        except Exception as status_error:
            print(f"[{task_id}] 无法写入错误状态: {status_error}", flush=True)
        # error 状态保留 checkpoint，方便用户手动恢复
        # 任务级致命异常自动打包
        try:
            ErrorPackager(
                name=task_id,
                cfg={'config': config_dict},
                project=os.path.splitext(cst_path)[0] if cst_path else None,
            ).capture()
        except Exception:
            pass
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "error", "message": f"引擎异常中断: {str(e)}"}), task_id), loop)
    finally:
        if cst_env:
            try:
                cst_env.close()
            except Exception as ce:
                print(f"[{task_id}] ⚠️ cst_env.close() 失败(忽略): {ce}", flush=True)
        # 跑完的任务不留工程副本（设置页选了“复制，成功后删除”时）；停下的留着给续跑
        if cst_path and task_status_flags.get(task_id) == "completed":
            remove_working_project(task_id, config_dict['cstPath'])
