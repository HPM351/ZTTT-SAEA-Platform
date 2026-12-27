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
from .task_runtime import finish_task
from .job_files import remove_working_project, working_project, remember_work_revision
from .task_extend import INHERIT_NOTES, extension_history, start_message


# 第三版只缓存已经核对过本轮求解来源、且通过有效性判定的读数。
GA_CACHE_VERSION = 3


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


def _batch_parameters(config):
    names, bounds, fixed = [], [], {}
    for item in config["paramsList"]:
        name = item["name"]
        if not isinstance(name, str) or not name or name in names or name in fixed:
            raise ValueError("任务参数名缺失或重复")
        if item["opt"]:
            names.append(name)
            bounds.append([item["min"], item["max"]])
        else:
            fixed[name] = item["val"]
    if any(type(v) not in (int, float) or not np.isfinite(v) for v in fixed.values()):
        raise ValueError("固定参数缺少有效数值")
    if not names or any(not np.isfinite([lo, hi]).all() or lo >= hi for lo, hi in bounds):
        raise ValueError("缺少可用的优化变量或参数上下界")
    return names, bounds, fixed


def injection_vector(text, names, bounds):
    if not text or not text.strip():
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise ValueError("注入初始值的 JSON 无法解析") from exc
    if not isinstance(data, dict) or not data or set(data) - set(names):
        raise ValueError("注入初始值只能包含已选择的优化变量")
    values = []
    for name, (low, high) in zip(names, bounds):
        value = data.get(name, (low + high) / 2)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"注入初值 {name} 必须是 {low} 至 {high} 内的有限数值")
        values.append(float(value))
    return values


def _ga_ranking(scores, valid):
    # 无效点只保留在审计中。先按有效性排序，避免合法的负分落在失败哨兵之后。
    valid = np.asarray(valid, dtype=bool).reshape(-1)
    scores = np.asarray(scores, dtype=float).reshape(-1)
    if not valid.any():
        return np.zeros((len(valid), 1))
    if valid.all():
        if np.all(scores == scores[0]):
            return np.ones((len(scores), 1))
        return ea.ranking(-scores[:, None])
    rank = np.zeros(len(scores))
    rank[valid] = np.unique(scores[valid], return_inverse=True)[1] + 1
    return rank[:, None]


def _restore_batch(db, task_id, algo_type, opt_names, n_pop, *, expected=None, fixed=None, bounds=None):
    """按代号和个体号重建。只有无记录的新任务可以从第一代开始。"""
    if algo_type not in INHERIT_NOTES or type(n_pop) is not int or n_pop < 1 or not opt_names:
        raise ValueError("任务算法或种群配置无效")
    rows = (db.query(Individual.gen_index, Individual.ind_index, Individual.params_json, Individual.score, Individual.is_valid)
            .filter(Individual.task_id == task_id)
            .order_by(Individual.gen_index, Individual.ind_index).all())
    if not rows and expected is None:
        return None
    last, remainder = divmod(len(rows), n_pop)
    if not last or remainder or (expected is not None and last != expected):
        raise ValueError("记录与已完成代数、种群数量不符，无法安全重建种群")
    if expected is not None:
        summaries = [g for g, in db.query(Generation.gen_index).filter_by(task_id=task_id)
                     .order_by(Generation.gen_index)]
        # 早期任务可能没有任何汇总。存在汇总时，不能有重复、缺代或未来的代号。
        if summaries and (len(summaries) != last or any(g != i for i, g in enumerate(summaries, 1))):
            raise ValueError("已保存的代汇总与个体记录不一致，无法安全追加")
    positions = np.empty((len(rows), len(opt_names)), dtype=float)
    scores = np.empty(len(rows), dtype=float)
    keys = set(opt_names).union(fixed or {})
    valid = np.zeros(len(rows), dtype=bool)
    for offset, (gen, index, params, score, usable) in enumerate(rows):
        valid[offset] = bool(usable)
        g, i = divmod(offset, n_pop)
        if (gen, index) != (g + 1, i + 1):
            raise ValueError(f"第 {g + 1} 代个体号重复或缺失，无法安全重建种群")
        if (not isinstance(params, dict) or not isinstance(score, (int, float)) or not np.isfinite(score)
                or any(type(params.get(name)) not in (int, float) for name in opt_names)
                or (fixed is not None and (set(params) != keys or any(params[k] != v for k, v in fixed.items())))):
            raise ValueError(f"第 {gen} 代个体 {index} 参数或得分与任务不符")
        positions[offset] = [params[name] for name in opt_names]
        scores[offset] = score
    if not np.isfinite(positions).all():
        raise ValueError("历史参数存在非有限数值")
    if bounds is not None:
        lower, upper = np.asarray(bounds).T
        if np.any(positions < lower) or np.any(positions > upper):
            raise ValueError("历史参数超出任务的优化范围")

    if algo_type == 'SAEA-GA':
        if n_pop < 2:
            raise ValueError("遗传算法至少需要两个个体才能重建适应度排名")
        ranking = _ga_ranking(scores[-n_pop:], valid[-n_pop:])
        if ranking.shape != (n_pop, 1) or not np.isfinite(ranking).all():
            raise ValueError("末代适应度排名无效，无法安全追加")
        state = {"Chrom": positions[-n_pop:].copy(), "FitnV": ranking}
    elif algo_type == 'PSO':
        # 各粒子末代位置和历史最优位置是两份不同的状态，速度未保存，恢复时置零。
        scores[~valid] = -np.inf
        ids = np.argmax(scores.reshape(last, n_pop), axis=0) * n_pop + np.arange(n_pop)
        best = int(np.argmax(scores))
        state = {"Chrom": positions[-n_pop:].copy(), "pbest_X": positions[ids],
                 "pbest_Fit": scores[ids, None], "gbest_X": positions[best].copy() if valid.any() else None,
                 "gbest_Fit": float(scores[best])}
    else:
        state = {"X": positions[valid].tolist(), "Y": (-scores[valid]).tolist()}
    return last + 1, state, INHERIT_NOTES[algo_type]


def inherit_batch_state(task_id, algo_type, opt_names, n_pop):
    """离线报告兼容入口。不可重建时报告 None，运行器直接调用严格版本。"""
    with SessionLocal() as db:
        try:
            return _restore_batch(db, task_id, algo_type, opt_names, n_pop)
        except (TypeError, ValueError, OverflowError):
            return None


def _check_partial_generation(db, task_id, ckpt, names, fixed, bounds):
    """检查已落盘的下一代，后续仍由 recorded_batch 在提交前复核。"""
    gen, chrom = ckpt["gen"], ckpt["Chrom"]
    rows = (db.query(Individual.gen_index, Individual.ind_index, Individual.params_json, Individual.score)
            .filter(Individual.task_id == task_id, Individual.gen_index > gen)
            .order_by(Individual.gen_index, Individual.ind_index).all())
    for index, (g, position, params, score) in enumerate(rows, 1):
        if (g != gen + 1 or position != index or index > len(chrom) or not isinstance(params, dict)
                or set(params) != set(names).union(fixed)
                or any(type(v) not in (float, int) for v in params.values())
                or any(params[k] != v for k, v in fixed.items())
                or any(not lo <= params[k] <= hi for k, (lo, hi) in zip(names, bounds))
                or type(score) not in (float, int) or not np.isfinite(score)):
            raise ValueError("未完成代的个体记录与任务不一致，已保留原数据")
        if ckpt.get("pending_gen") is not None and not np.array_equal(
                chrom[index - 1], [params[k] for k in names]):
            raise ValueError("待处理批次与已记录参数冲突")
    return len(rows)


def _verified_ga_fitness(db, task_id, ckpt, names, fixed, *, partial=0):
    """旧版可能给失败点更好的排名。仅当末代参数及旧排名都能核实时才允许按新规则重排。"""
    gen = ckpt["gen"]
    chrom = np.asarray(ckpt["Chrom"])
    rows = (db.query(Individual.ind_index, Individual.params_json, Individual.score, Individual.is_valid)
            .filter(Individual.task_id == task_id, Individual.gen_index == gen)
            .order_by(Individual.ind_index).all())
    if not rows and gen >= 1 and partial and "cache_key_version" not in ckpt:
        # 最早的断点只留父代种群和部分已完成子代。保留这些位置，不按无法核实的旧分数偏选。
        return np.ones((len(chrom), 1))
    if gen < 1 or len(rows) != len(chrom):
        raise ValueError("断点缺少末代个体记录，无法核对适应度")
    scores, valid = [], []
    for index, (position, params, score, usable) in enumerate(rows, 1):
        if (position != index or not isinstance(params, dict)
                or set(params) != set(names).union(fixed)
                or any(type(v) not in (float, int) for v in params.values())
                or any(params[k] != v for k, v in fixed.items())
                or not np.array_equal(chrom[index - 1], [params[k] for k in names])
                or type(score) not in (float, int) or not np.isfinite(score)):
            raise ValueError("断点与末代个体的参数或得分不一致")
        scores.append(score)
        valid.append(bool(usable))
    ranking = _ga_ranking(scores, valid)
    if not np.array_equal(ckpt["FitnV"], ranking):
        if (ckpt.get("cache_key_version") not in (None, 1, 2)
                or not np.array_equal(ckpt["FitnV"], ea.ranking(-np.asarray(scores)[:, None]))):
            raise ValueError("断点与末代个体的适应度排名不符")
    return ranking


def validate_ga_checkpoint(config, ckpt, db, task_id):
    names, bounds, fixed = _batch_parameters(config)
    algo = config["algo"]
    history = extension_history(config)
    completed = history[-1].get("completed") if history else None
    size = algo["nPop"]
    chrom, fitness = ckpt.get("Chrom"), ckpt.get("FitnV")
    gen = ckpt.get("gen")
    pending = ckpt.get("pending_gen")
    if (size < 2 or ckpt.get("algo_type") != "SAEA-GA" or ckpt.get("opt_names") != names
            or type(gen) is not int or not 0 <= gen <= algo["nGen"]
            or (completed is not None and gen < completed)
            or not isinstance(chrom, np.ndarray) or chrom.shape != (size, len(names))
            or not np.isfinite(chrom).all()
            or np.any(chrom < np.array(bounds)[:, 0]) or np.any(chrom > np.array(bounds)[:, 1])):
        raise ValueError("断点与任务变量、范围或进度不一致，已保留历史记录")
    partial = _check_partial_generation(db, task_id, ckpt, names, fixed, bounds)
    if partial and (gen >= algo["nGen"] or pending is None and ckpt.get("cache_key_version") is not None):
        raise ValueError("个体记录超过已保存的代数，无法核对未完成批次")
    if pending is not None:
        if type(pending) is not int or pending != gen + 1 or pending > algo["nGen"]:
            raise ValueError("断点中的待处理批次无效")
    elif not isinstance(fitness, np.ndarray) or fitness.shape != (size, 1) or not np.isfinite(fitness).all():
        raise ValueError("已完成批次的断点数据不完整")
    else:
        return _verified_ga_fitness(db, task_id, ckpt, names, fixed, partial=partial)


def validate_batch_resume(db, task_id, config, checkpoint=None):
    """在同一读事务中验证已完成任务能否追加，不写库或启动求解器。"""
    try:
        algo = config["algo"]
        kind, completed = algo["type"], algo["nGen"]
        if type(completed) is not int or completed < 1:
            raise ValueError("任务代数无效")
        names, bounds, fixed = _batch_parameters(config)
        _, saved, _ = _restore_batch(db, task_id, kind, names, algo["nPop"],
                                     expected=completed, fixed=fixed, bounds=bounds)
        if checkpoint is None:
            return
        state = checkpoint.state_json
        if (kind != "SAEA-GA" or checkpoint.task_id != task_id or checkpoint.algo_type != kind
                or checkpoint.gen != completed or not isinstance(state, dict)
                or state.get("algo_type") != kind or state.get("opt_names") != names
                or type(state.get("gen")) is not int or state["gen"] != completed
                or state.get("pending_gen") is not None
                or not np.array_equal(state.get("Chrom"), saved["Chrom"])
                or state.get("FitnV") is None):
            raise ValueError("按代任务快照与配置、代数或末代记录不符，无法安全追加")
        if not np.array_equal(state["FitnV"], saved["FitnV"]):
            _verified_ga_fitness(db, task_id, state, names, fixed)
        cache = state.get("cache", [])
        if not isinstance(cache, list) or any(
                not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], list)
                or len(pair[0]) != len(names) + len(fixed)
                or any(type(v) not in (int, float) or not np.isfinite(v) for v in pair[0])
                or not isinstance(pair[1], dict) for pair in cache):
            raise ValueError("按代任务快照的仿真缓存损坏")
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("按代任务配置或历史数据不完整，无法安全重建种群") from exc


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
            # 待结算批次的断点保存于求解前。补回已提交的有效读数，勿缓存失败结果。
            if valid and metrics:
                global_cache.setdefault(tuple(float(p[k]) for k in sorted(p)), {**metrics, **waves})
        else:
            try:
                param_key = tuple(float(p[k]) for k in sorted(p))
                if param_key in global_cache:
                    print(f"  -> Gen {gen_idx} | 个体 {index}/{n} 🎯 命中缓存！直接读取历史数据，跳过 CST...")
                    m = global_cache[param_key]
                else:
                    print(f"  -> Gen {gen_idx} | 个体 {index}/{n} ⚙️ 启动 CST 求解...")
                    m = run_single_simulation(project, p, targets_cfg, env_cfg, cst_path)
                    if 'error' in m:
                        print(f"[{task_id}] 个体 {index} 求解失败: {m['error']}", flush=True)
                score, valid = score_and_validity(m, targets_cfg, algo_type)
                scr = float(score)
                if valid:
                    global_cache[param_key] = m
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
                if algo_type == "SAEA-GA":
                    remember_work_revision(db.get(Checkpoint, task_id), cst_path)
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
                          task_status_flags: dict, *, resume_revision=None, previous_owner=None):
    """
    后台任务的主控枢纽：完美融合 SAEA-GA, PSO, BO 三大引擎
    """
    print(f"[{task_id}] 🚀 多擎联合仿真核心已启动...")

    cst_env = None
    cst_path = None
    ownership = {}

    try:
        # === 1. 解析前端全量配置 ===
        algo_cfg = config_dict['algo']

        targets_cfg = config_dict.get('targetsList', [])
        env_cfg = dict(config_dict.get('env', {}))
        env_cfg.update(task_id=task_id, requireFreshResults=True, cancelBeforeStart=True)

        algo_type = algo_cfg.get('type', 'SAEA-GA')
        n_pop = algo_cfg['nPop']
        n_gen = algo_cfg['nGen']

        opt_names, opt_bounds, fixed_dict = _batch_parameters(config_dict)
        ranges = np.array(opt_bounds).T

        # === 2. 提取并准备“基因注入 (先验知识)” ===
        injection_vec = (injection_vector(algo_cfg.get("injectJson"), opt_names, opt_bounds)
                         if algo_type in ("PSO", "SAEA-GA") else None)

        global_simulation_cache = {}
        Chrom, FitnV = None, None
        print(f"[{task_id}] 全局仿真记忆字典已挂载")

        # === 2.5. Checkpoint 断点恢复 (仅 SAEA-GA) ===
        start_gen = 1
        pending_batch = None
        inherited = None                  # 没有断点时从已保存的记录里核实出来的状态说明
        ckpt_state = None
        additions = extension_history(config_dict)
        completed = additions[-1].get("completed") if additions else None
        if additions and (type(completed) is not int or not 0 < completed < n_gen):
            raise ValueError("追加记录缺少已完成代数，无法安全继续")
        if algo_type == 'SAEA-GA':
            ckpt_state = load_checkpoint(task_id)
            if ckpt_state is not None:
                with SessionLocal() as db:
                    FitnV = validate_ga_checkpoint(config_dict, ckpt_state, db, task_id)
                start_gen = ckpt_state["gen"] + 1
                Chrom = ckpt_state["Chrom"]
                pending_batch = ckpt_state.get("pending_gen")
                if ckpt_state.get("cache_key_version") == GA_CACHE_VERSION:
                    global_simulation_cache = ckpt_state["cache"]
                asyncio.run_coroutine_threadsafe(
                    ws_manager.send_to_task(json.dumps({"type": "info", "message": f"已读取第 {start_gen - 1} 代断点"}), task_id),
                    loop)

        # === 2.6. 追加：没有断点（旧任务）时，从已保存的逐代记录里核实上一代的状态 ===
        # gen=0、pending_gen=1 也是有效断点。即使整代个体已写入，仍须补齐汇总和缓存。
        if ckpt_state is None:
            with SessionLocal() as db:
                recovered = _restore_batch(db, task_id, algo_type, opt_names, n_pop,
                                           expected=completed, fixed=fixed_dict, bounds=opt_bounds)
            if recovered:
                start_gen, inherited = recovered[0], recovered[1]
                if start_gen > n_gen + 1:
                    raise ValueError("历史代数超出任务预算，已保留原记录")
                asyncio.run_coroutine_threadsafe(
                    ws_manager.send_to_task(json.dumps(
                        {"type": "info", "message": f"已按任务库记录接着算：从第 {start_gen} 代继续（{recovered[2]}）"}),
                        task_id), loop)
        appended = start_message(config_dict, start_gen - 1)
        if appended:
            asyncio.run_coroutine_threadsafe(
                ws_manager.send_to_task(json.dumps({"type": "info", "message": appended}), task_id), loop)

        # === 3. 初始化各算法的独立大脑 ===
        FieldD = ea.crtfld('RI', np.zeros(len(opt_names)), ranges, np.ones((2, len(opt_names))))

        pso_cfg = algo_cfg.get('pso') or {}
        p_w, p_c1, p_c2 = pso_cfg.get('w', 0.8), pso_cfg.get('c1', 1.5), pso_cfg.get('c2', 1.5)
        pso_V, pbest_X, pbest_Fit, gbest_X, gbest_Fit = None, None, None, None, -np.inf

        bo_opt = None
        bo_X_history = []
        bo_Y_history = []
        current_bo_acq = 'LCB'
        if inherited and algo_type == 'SAEA-GA':
            Chrom, FitnV = inherited["Chrom"], inherited["FitnV"]
        elif inherited and algo_type == 'PSO':
            Chrom = inherited["Chrom"]
            pbest_X, pbest_Fit = inherited["pbest_X"], inherited["pbest_Fit"]
            gbest_X, gbest_Fit = inherited["gbest_X"], inherited["gbest_Fit"]
            # 速度没有存下来：按 0 速度继续，页面与日志上照实说
            pso_V = np.zeros_like(pbest_X)
        if algo_type == 'BO':
            try:
                from skopt import Optimizer
                from skopt.space import Real
                bo_cfg = algo_cfg.get('bo') or {}
                use_auto_acq = bo_cfg.get('useAutoAcq', False)

                acq_func = 'LCB' if use_auto_acq else bo_cfg.get('acqFunc', 'EI')
                kappa, xi = bo_cfg.get('kappa', 2.5), bo_cfg.get('xi', 0.01)
                current_bo_acq = acq_func

                bo_space = [Real(b[0], b[1], name=name) for name, b, in zip(opt_names, opt_bounds)]
                imported = config_dict.get("bo_imports") or []
                # skopt 缺省先随机问 10 次。已有实测点时第一次 ask 就让 GP 看见历史。
                initial = min(10, len(imported)) if imported else min(10, max(1, n_pop * max(1, n_gen // 3)))
                if n_gen == 1 and not imported:
                    initial = max(n_pop, initial)
                bo_opt = Optimizer(bo_space, base_estimator="GP", acq_func=acq_func,
                                   n_initial_points=initial,
                                   acq_func_kwargs={"kappa": kappa, "xi": xi})
                if inherited:
                    # 追加：把已保存的全部历史 tell 回去，代理模型才认得之前量过的点
                    bo_X_history = [[float(value) for value in point] for point in inherited["X"]]
                    bo_Y_history = [float(value) for value in inherited["Y"]]
                if imported:
                    before = len(bo_X_history)
                    existing = set(map(tuple, bo_X_history))
                    for sample in imported:
                        if tuple(sample["x"]) not in existing:
                            bo_X_history.append(sample["x"])
                            bo_Y_history.append(sample["y"])
                    msg = f"普通 BO 已读取 {len(bo_X_history) - before} 条 CST 数据集观测，不占用新仿真预算"
                    asyncio.run_coroutine_threadsafe(
                        ws_manager.send_to_task(json.dumps({"type": "info", "message": msg}), task_id), loop)
                if bo_X_history:
                    bo_opt.tell(bo_X_history, bo_Y_history)

            except ImportError:
                raise RuntimeError(
                    "缺失 scikit-optimize 库。请在后端运行: pip install scikit-optimize"
                )

        # ========================================================
        # 4. 进化/迭代 主循环 (策略模式)
        # ========================================================
        import cst.interface
        cst_env = cst.interface.DesignEnvironment()
        cst_path = working_project(task_id, config_dict['cstPath'],
                                   expected_revision=resume_revision or config_dict.get("projectRevision"),
                                   ownership=ownership, previous_owner=previous_owner)
        for gen in range(start_gen, n_gen + 1):
            if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                raise InterruptedError("User stopped the task manually.")

            print(f"\n--- 🧬 开始第 {gen} 代 / 批次 | 引擎: {algo_type} ---")
            project = cst_env.open_project(cst_path)

            try:
                if algo_type == 'PSO':
                    if gen == 1 or gbest_X is None:
                        Chrom = np.random.uniform(ranges[0], ranges[1], (n_pop, len(opt_names)))
                        if gen == 1 and injection_vec is not None: Chrom[0, :] = injection_vec
                        pso_V = np.zeros_like(Chrom)
                        pbest_X = np.copy(Chrom)
                        pbest_Fit = np.full((n_pop, 1), -np.inf)
                    else:
                        r1, r2 = np.random.rand(n_pop, 1), np.random.rand(n_pop, 1)
                        personal = np.where(np.isfinite(pbest_Fit), pbest_X - Chrom, 0.)
                        pso_V = p_w * pso_V + p_c1 * r1 * personal + p_c2 * r2 * (gbest_X - Chrom)
                        Chrom = Chrom + pso_V
                        Chrom = np.clip(Chrom, ranges[0], ranges[1])

                elif algo_type == 'BO':
                    if use_auto_acq:
                        opening_batches = 0 if imported else (initial + n_pop - 1) // n_pop
                        progress_ratio = (gen - opening_batches) / max(1, n_gen - opening_batches)
                        target_acq = 'LCB' if progress_ratio <= 0.5 else 'EI'

                        if target_acq != current_bo_acq:
                            print(
                                f"[{task_id}] 🧠 BO 策略自适应切换: 测绘完成，从 {current_bo_acq} 切换为 {target_acq} 极限收敛！")
                            bo_opt = Optimizer(bo_space, base_estimator="GP", acq_func=target_acq,
                                               n_initial_points=initial,
                                               acq_func_kwargs={"kappa": kappa, "xi": xi})

                            if len(bo_X_history) > 0:
                                bo_opt.tell(bo_X_history, bo_Y_history)
                            current_bo_acq = target_acq

                    strategy_used = current_bo_acq if bo_opt.models else f"随机初始化（有效 {len(bo_X_history)}/{initial}）"
                    if not bo_opt.models and len(bo_X_history) + n_pop > initial:
                        strategy_used = "随机初始化与 " + current_bo_acq
                    bo_batch = bo_opt.ask(n_points=n_pop)
                    Chrom = np.array(bo_batch)

                elif pending_batch != gen:  # SAEA-GA, fresh batch
                    if gen == 1 or not np.any(FitnV):
                        Chrom = ea.crtpc('RI', n_pop, FieldD)
                        if gen == 1 and injection_vec is not None: Chrom[0, :] = injection_vec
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
                            extra={"pending_gen": gen, "cache_key_version": GA_CACHE_VERSION}):
                        raise RuntimeError(f"第 {gen} 代计划未能保存到断点")
                    pending_batch = None

                Fit, batch_logs, waves_dict = eval_pop(Chrom, gen, opt_names, fixed_dict, project, targets_cfg, env_cfg,
                                                       cst_path, ws_manager, task_id, loop, task_status_flags,
                                                       algo_type, global_simulation_cache, recorded=existing)

                if task_status_flags.get(task_id) in {"stopping", "stopped"}:
                    raise InterruptedError("User stopped the task manually.")

                valid = np.asarray([row['is_valid'] for row in batch_logs], dtype=bool)
                if algo_type == 'PSO':
                    mask = valid[:, None] & (Fit > pbest_Fit)
                    pbest_X[mask.flatten()] = Chrom[mask.flatten()]
                    pbest_Fit[mask] = Fit[mask]
                    max_idx = np.argmax(pbest_Fit)
                    if pbest_Fit[max_idx, 0] > gbest_Fit:
                        gbest_Fit = pbest_Fit[max_idx, 0]
                        gbest_X = pbest_X[max_idx, :].copy()

                elif algo_type == 'BO':
                    usable_x = [x for x, ok in zip(bo_batch, valid) if ok]
                    usable_y = (-Fit[valid]).flatten().tolist()
                    if usable_x:
                        bo_opt.tell(usable_x, usable_y)
                        bo_X_history.extend(usable_x)
                        bo_Y_history.extend(usable_y)
                    else:
                        # tell 没有推进，下一批不能重复 ask 的缓存候选。
                        bo_opt.cache_ = {}
                        bo_opt = bo_opt.copy(random_state=np.random.randint(0, 2**31 - 1))
                else:
                    FitnV = _ga_ranking(Fit, valid)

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
                            task_id, algo_type, gen, Chrom, FitnV, opt_names, global_simulation_cache,
                            extra={"cache_key_version": GA_CACHE_VERSION}, session=db):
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
                            "当前采集策略 (Acq)": strategy_used,
                            "有效训练点": len(bo_X_history),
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

        finish_task(SessionLocal, task_id, "completed", task_status_flags,
                    lambda row: remember_work_revision(row, cst_path, ownership))
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "finish", "message": "✅ CST 联合优化全部完成！"}), task_id),
            loop)

    except InterruptedError:
        print(f"[{task_id}] 任务已安全手动终止。")
        finish_task(SessionLocal, task_id, "stopped", task_status_flags,
                    lambda row: remember_work_revision(row, cst_path, ownership))
        asyncio.run_coroutine_threadsafe(
            ws_manager.send_to_task(json.dumps({"type": "stopped", "message": "🛑 任务已被手动终止"}), task_id),
            loop)

    except Exception as e:
        task_status_flags[task_id] = "error"
        try:
            with SessionLocal.begin() as db:
                db.query(Task).filter_by(id=task_id).update({"status": "error"})
                row = db.get(Checkpoint, task_id)
                if row is not None:
                    row.finished = False
                    remember_work_revision(row, cst_path, ownership)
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
            remove_working_project(task_id, config_dict['cstPath'], ownership=ownership)
