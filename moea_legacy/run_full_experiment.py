"""
全量对比实验脚本

析因设计 (Factorial Design):
  算法层: MOEA-2DE / NSGA-II / MOPSO
  RL层: 无RL / ASAC精炼 / ASAC精炼+RL初始化
  场景: 1, 2, 3, 4
  目标: 2-obj
  每配置 ×N_RUNS 次（不同种子）

输出:
  - results/experiment_results.csv          主结果CSV
  - results/ablation_results.csv            消融实验CSV
  - results/summary_tables.txt              汇总表（文本+LaTeX）
  - results/scenario_X/                     各场景可视化

用法:
  python run_full_experiment.py                       # 完整实验(30 runs)
  python run_full_experiment.py --n-runs 5 --quick    # 快速验证(5 runs, 少代数)
  python run_full_experiment.py --ablation            # 仅消融实验
"""
import _path_setup  # noqa: F401
import sys
import os
import time
import csv
import argparse
import numpy as np
from concurrent.futures import ProcessPoolExecutor, as_completed

import matplotlib
matplotlib.use('Agg')

from config import Config
from problem.terrain import (
    create_terrain_scenario_1, create_terrain_scenario_2,
    create_terrain_scenario_3, create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from algorithms.moea_2de import MOEA2DE
from algorithms.nsga2 import NSGA2
from algorithms.mopso import MOPSO
from rl.local_planner import batch_refine
from rl.train_policy import load_asac_policy, load_segment_policy
from utils.metrics import hypervolume, spacing, max_turn_angle, min_clearance, path_smoothness_score
from utils.statistics import wilcoxon_rank_sum, summary_stats, comparative_table, format_latex_table
from utils.visualization import (
    plot_pareto_front, plot_terrain_3d, plot_convergence,
    plot_pareto_shift, plot_coarse_vs_refined, plot_terrain_2d_contour,
)

SCENARIOS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}


# =====================================================================
# 单次运行函数
# =====================================================================

def _make_problem(terrain, num_objectives=2):
    return UAVPathProblem(
        terrain=terrain, start=Config.START, end=Config.END,
        num_waypoints=Config.NUM_WAYPOINTS,
        z_min=Config.Z_MIN, z_max=Config.Z_MAX,
        num_objectives=num_objectives,
        n_trajectory=50,
        paper_mode=True,
    )


def run_moea2de(terrain, seed, max_gen, pop_size, num_objectives=2,
                rl_policy=None, rl_refine_policy=None):
    """
    运行 MOEA-2DE（可选 RL 初始化 + RL 精炼）。

    Returns:
        dict with keys: pareto_obj, hv, sp, time, paths, n_solutions, ...
    """
    problem = _make_problem(terrain, num_objectives)
    algo_kwargs = dict(
        problem=problem, pop_size=pop_size, max_gen=max_gen,
        perturbation_interval=Config.PERTURBATION_INTERVAL, seed=seed,
    )
    if rl_policy is not None:
        algo_kwargs.update(
            rl_policy=rl_policy, rl_terrain=terrain, rl_init_ratio=0.15,
            rl_step_size=Config.RL_STEP_SIZE,
            rl_max_steps=Config.RL_MAX_STEPS,
            rl_max_turn_angle=Config.MAX_TURN_ANGLE,
        )

    algo = MOEA2DE(**algo_kwargs)
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=False)
    moea_time = time.time() - t0

    # B-spline 轨迹 + evaluate_path 统一评估
    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    pareto_obj = np.array([problem.evaluate_path(p)[0] for p in paths])
    rl_time = 0.0
    rl_success_rate = 0.0

    if rl_refine_policy is not None:
        t1 = time.time()
        rpaths, robj, cpaths, sinfos, origins, rstats = batch_refine(
            pareto_pop, pareto_obj, problem, terrain, rl_refine_policy,
            step_size=Config.RL_STEP_SIZE,
            max_steps=Config.RL_MAX_STEPS,
            max_turn_angle=Config.MAX_TURN_ANGLE,
            refine_feasible=True,
        )
        rl_time = time.time() - t1
        paths = rpaths
        pareto_obj = robj
        total_segs = rstats['total_segs']
        rl_ok = rstats['rl_success_segs']
        rl_success_rate = rl_ok / total_segs if total_segs > 0 else 0

    total_time = moea_time + rl_time
    return _compute_metrics(pareto_obj, paths, terrain, total_time, rl_success_rate)


def run_nsga2(terrain, seed, max_gen, pop_size, num_objectives=2,
              rl_refine_policy=None):
    """运行 NSGA-II（可选 RL 精炼）"""
    problem = _make_problem(terrain, num_objectives)
    algo = NSGA2(problem=problem, pop_size=pop_size, max_gen=max_gen, seed=seed)
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=False)
    moea_time = time.time() - t0

    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    pareto_obj = np.array([problem.evaluate_path(p)[0] for p in paths])
    rl_time = 0.0
    rl_success_rate = 0.0

    if rl_refine_policy is not None:
        t1 = time.time()
        rpaths, robj, cpaths, sinfos, origins, rstats = batch_refine(
            pareto_pop, pareto_obj, problem, terrain, rl_refine_policy,
            step_size=Config.RL_STEP_SIZE,
            max_steps=Config.RL_MAX_STEPS,
            max_turn_angle=Config.MAX_TURN_ANGLE,
            refine_feasible=True,
        )
        rl_time = time.time() - t1
        paths = rpaths
        pareto_obj = robj
        total_segs = rstats['total_segs']
        rl_ok = rstats['rl_success_segs']
        rl_success_rate = rl_ok / total_segs if total_segs > 0 else 0

    total_time = moea_time + rl_time
    return _compute_metrics(pareto_obj, paths, terrain, total_time, rl_success_rate)


def run_mopso(terrain, seed, max_gen, pop_size, num_objectives=2,
              rl_refine_policy=None):
    """运行 MOPSO（可选 RL 精炼）"""
    problem = _make_problem(terrain, num_objectives)
    algo = MOPSO(problem=problem, pop_size=pop_size, max_gen=max_gen, seed=seed)
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=False)
    moea_time = time.time() - t0

    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    pareto_obj = np.array([problem.evaluate_path(p)[0] for p in paths])
    rl_time = 0.0
    rl_success_rate = 0.0

    if rl_refine_policy is not None:
        t1 = time.time()
        rpaths, robj, cpaths, sinfos, origins, rstats = batch_refine(
            pareto_pop, pareto_obj, problem, terrain, rl_refine_policy,
            step_size=Config.RL_STEP_SIZE,
            max_steps=Config.RL_MAX_STEPS,
            max_turn_angle=Config.MAX_TURN_ANGLE,
            refine_feasible=True,
        )
        rl_time = time.time() - t1
        paths = rpaths
        pareto_obj = robj
        total_segs = rstats['total_segs']
        rl_ok = rstats['rl_success_segs']
        rl_success_rate = rl_ok / total_segs if total_segs > 0 else 0

    total_time = moea_time + rl_time
    return _compute_metrics(pareto_obj, paths, terrain, total_time, rl_success_rate)


def _compute_metrics(pareto_obj, paths, terrain, total_time, rl_success_rate):
    """统一计算性能指标"""
    turn_angles = [max_turn_angle(p) for p in paths] if paths else []
    clearances = [min_clearance(p, terrain) for p in paths] if paths else []
    smooth_scores = [path_smoothness_score(p) for p in paths] if paths else []

    return {
        'pareto_obj': pareto_obj,
        'paths': paths,
        'n_solutions': len(pareto_obj),
        'time': total_time,
        'rl_success_rate': rl_success_rate,
        'median_turn_angle': float(np.median(turn_angles)) if turn_angles else 0,
        'median_clearance': float(np.median(clearances)) if clearances else 0,
        'median_smoothness': float(np.median(smooth_scores)) if smooth_scores else 0,
    }


# =====================================================================
# 实验配置定义 (dict-based, 可序列化用于多进程)
# =====================================================================

def get_experiment_configs(has_asac, has_reinforce=False, quick=False):
    """
    返回实验配置列表 (dict 格式, 可被 pickle 序列化)。

    每个配置: {
        'label': str,
        'algo': 'moea2de' | 'nsga2' | 'mopso',
        'rl_init': bool,
        'rl_refine': bool,
        'rl_type': 'asac' | 'reinforce' | None,
        'max_gen': int,
        'pop_size': int,
    }
    """
    pop_size = Config.POP_SIZE if not quick else 50
    max_gen = Config.MAX_GEN if not quick else 50
    base = dict(max_gen=max_gen, pop_size=pop_size)

    configs = [
        {**base, 'label': 'A: MOEA-2DE',
         'algo': 'moea2de', 'rl_init': False, 'rl_refine': False, 'rl_type': None},
    ]

    if has_asac:
        configs.append({**base, 'label': 'B: MOEA-2DE+ASAC',
            'algo': 'moea2de', 'rl_init': False, 'rl_refine': True, 'rl_type': 'asac'})
        configs.append({**base, 'label': "B': Full Proposed",
            'algo': 'moea2de', 'rl_init': True, 'rl_refine': True, 'rl_type': 'asac'})

    configs.append({**base, 'label': 'C: NSGA-II',
        'algo': 'nsga2', 'rl_init': False, 'rl_refine': False, 'rl_type': None})

    if has_asac:
        configs.append({**base, 'label': 'D: NSGA-II+ASAC',
            'algo': 'nsga2', 'rl_init': False, 'rl_refine': True, 'rl_type': 'asac'})

    configs.append({**base, 'label': 'E: MOPSO',
        'algo': 'mopso', 'rl_init': False, 'rl_refine': False, 'rl_type': None})

    if has_asac:
        configs.append({**base, 'label': 'F: MOPSO+ASAC',
            'algo': 'mopso', 'rl_init': False, 'rl_refine': True, 'rl_type': 'asac'})

    return configs


def get_ablation_configs(has_asac, has_reinforce=False, quick=False):
    """消融实验配置 (dict 格式)"""
    pop_size = Config.POP_SIZE if not quick else 50
    max_gen = Config.MAX_GEN if not quick else 50
    base = dict(max_gen=max_gen, pop_size=pop_size)

    configs = [
        {**base, 'label': 'Ablation-NoRL',
         'algo': 'moea2de', 'rl_init': False, 'rl_refine': False, 'rl_type': None},
    ]

    if has_asac:
        configs.append({**base, 'label': 'Ablation-ASAC',
            'algo': 'moea2de', 'rl_init': False, 'rl_refine': True, 'rl_type': 'asac'})

    if has_reinforce:
        configs.append({**base, 'label': 'Ablation-REINFORCE',
            'algo': 'moea2de', 'rl_init': False, 'rl_refine': True, 'rl_type': 'reinforce'})

    if has_asac:
        configs.append({**base, 'label': 'Ablation-Full',
            'algo': 'moea2de', 'rl_init': True, 'rl_refine': True, 'rl_type': 'asac'})
        configs.append({**base, 'label': 'Ablation-InitOnly',
            'algo': 'moea2de', 'rl_init': True, 'rl_refine': False, 'rl_type': 'asac'})

    return configs


# =====================================================================
# 多进程 worker (模块级函数, 可 pickle)
# =====================================================================

def _run_one(scenario_id, config_label, algo, rl_init, rl_refine, rl_type,
             seed, max_gen, pop_size):
    """
    执行单次实验。在子进程中独立创建地形 + 加载 RL 模型。
    """
    terrain = SCENARIOS[scenario_id]()

    # ---- 加载 RL 策略 ----
    rl_policy = None
    rl_refine_policy = None
    if rl_init or rl_refine:
        if rl_type == 'asac':
            mpath = os.path.join(Config.RL_MODEL_DIR, f"asac_actor_s{scenario_id}.pth")
            if os.path.exists(mpath):
                policy = load_asac_policy(mpath, state_dim=Config.RL_STATE_DIM)
                if rl_init:
                    rl_policy = policy
                if rl_refine:
                    rl_refine_policy = policy
        elif rl_type == 'reinforce':
            mpath = os.path.join(Config.RL_MODEL_DIR, f"reinforce_policy_s{scenario_id}.pth")
            if not os.path.exists(mpath):
                mpath = os.path.join(Config.RL_MODEL_DIR, f"segment_policy_s{scenario_id}.pth")
            if os.path.exists(mpath):
                policy = load_segment_policy(mpath, state_dim=Config.RL_STATE_DIM)
                if rl_refine:
                    rl_refine_policy = policy

    # ---- 运行算法 ----
    if algo == 'moea2de':
        result = run_moea2de(terrain, seed, max_gen, pop_size,
                             rl_policy=rl_policy, rl_refine_policy=rl_refine_policy)
    elif algo == 'nsga2':
        result = run_nsga2(terrain, seed, max_gen, pop_size,
                           rl_refine_policy=rl_refine_policy)
    elif algo == 'mopso':
        result = run_mopso(terrain, seed, max_gen, pop_size,
                           rl_refine_policy=rl_refine_policy)
    else:
        raise ValueError(f"Unknown algorithm: {algo}")

    # 移除 paths (体积大且后续不再需要), 保留 pareto_obj 用于统一 HV
    result.pop('paths', None)
    result['scenario_id'] = scenario_id
    result['config_label'] = config_label
    result['seed'] = seed
    return result


# =====================================================================
# 主实验循环 (多进程并行)
# =====================================================================

def run_experiment_batch(configs, scenarios, n_runs, results_dir, n_workers=None):
    """
    并行运行一批实验配置，收集结果并保存 CSV。

    Args:
        configs: list of config dicts
        scenarios: list of scenario IDs
        n_runs: 每配置运行次数
        results_dir: 结果输出目录
        n_workers: 并行进程数 (None = auto)

    Returns:
        all_results: {(scenario_id, config_label): [list of result dicts]}
    """
    if n_workers is None:
        n_workers = max(1, (os.cpu_count() or 4) - 2)

    # ---- 构建所有任务 ----
    jobs = []
    for sid in scenarios:
        for cfg in configs:
            for run_idx in range(n_runs):
                seed = 1000 * sid + run_idx
                jobs.append(dict(
                    scenario_id=sid,
                    config_label=cfg['label'],
                    algo=cfg['algo'],
                    rl_init=cfg['rl_init'],
                    rl_refine=cfg['rl_refine'],
                    rl_type=cfg['rl_type'],
                    seed=seed,
                    max_gen=cfg['max_gen'],
                    pop_size=cfg['pop_size'],
                    run_idx=run_idx,
                ))

    total = len(jobs)
    print(f"\n  总任务数: {total}, 并行进程数: {n_workers}")

    # ---- 并行执行 ----
    all_raw = []
    completed = 0

    with ProcessPoolExecutor(max_workers=n_workers) as executor:
        futures = {}
        for job in jobs:
            f = executor.submit(
                _run_one,
                job['scenario_id'], job['config_label'],
                job['algo'], job['rl_init'], job['rl_refine'], job['rl_type'],
                job['seed'], job['max_gen'], job['pop_size'],
            )
            futures[f] = job

        for future in as_completed(futures):
            job = futures[future]
            completed += 1
            try:
                result = future.result()
                all_raw.append(result)
                print(f"  [{completed}/{total}] S{result['scenario_id']} "
                      f"{result['config_label']} seed={result['seed']} "
                      f"done ({result['time']:.1f}s, n={result['n_solutions']})")
            except Exception as e:
                print(f"  [{completed}/{total}] S{job['scenario_id']} "
                      f"{job['config_label']} FAILED: {e}")

    # ---- 按 (scenario, config) 分组 ----
    all_results = {}
    for r in all_raw:
        key = (r['scenario_id'], r['config_label'])
        if key not in all_results:
            all_results[key] = []
        all_results[key].append(r)

    # ---- 统一 HV 参考点 + 写 CSV ----
    csv_path = os.path.join(results_dir, "experiment_results.csv")
    fieldnames = [
        'scenario', 'config', 'run', 'hv', 'sp', 'n_solutions',
        'time', 'rl_success_rate',
        'median_turn_angle', 'median_clearance', 'median_smoothness',
    ]

    with open(csv_path, 'w', newline='', encoding='utf-8') as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()

        for sid in scenarios:
            # 统一参考点
            all_pobj = []
            for key, runs in all_results.items():
                if key[0] != sid:
                    continue
                for r in runs:
                    pobj = np.array(r['pareto_obj'])
                    if len(pobj) > 0:
                        all_pobj.append(pobj)

            if all_pobj:
                combined = np.vstack(all_pobj)
                M = combined.shape[1]
                unified_ref = np.array([combined[:, i].max() * 1.2 + 1e-6 for i in range(M)])
            else:
                unified_ref = np.array([1.0, 1.0])

            # 写 CSV
            for key, runs in sorted(all_results.items()):
                if key[0] != sid:
                    continue
                cfg_label = key[1]
                for run_idx, r in enumerate(runs):
                    pobj = np.array(r['pareto_obj'])
                    hv = hypervolume(pobj, unified_ref) if len(pobj) > 0 else 0.0
                    sp = spacing(pobj) if len(pobj) > 1 else 0.0
                    r['hv'] = hv
                    r['sp'] = sp

                    writer.writerow({
                        'scenario': sid,
                        'config': cfg_label,
                        'run': run_idx,
                        'hv': f"{hv:.6f}",
                        'sp': f"{sp:.6f}",
                        'n_solutions': r['n_solutions'],
                        'time': f"{r['time']:.2f}",
                        'rl_success_rate': f"{r['rl_success_rate']:.4f}",
                        'median_turn_angle': f"{r['median_turn_angle']:.2f}",
                        'median_clearance': f"{r['median_clearance']:.2f}",
                        'median_smoothness': f"{r['median_smoothness']:.6f}",
                    })

    print(f"\n结果已保存到: {csv_path}")
    return all_results


# =====================================================================
# 统计分析 + 可视化
# =====================================================================

def analyze_results(all_results, results_dir, reference_config=None):
    """
    对实验结果进行统计分析和可视化。
    """
    scenarios = sorted(set(k[0] for k in all_results.keys()))
    config_labels = sorted(set(k[1] for k in all_results.keys()))

    if reference_config is None:
        reference_config = config_labels[0]

    # ---- 1. 汇总表 ----
    summary_path = os.path.join(results_dir, "summary_tables.txt")
    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("=" * 120 + "\n")
        f.write("  全量对比实验结果汇总\n")
        f.write("=" * 120 + "\n\n")

        for sid in scenarios:
            f.write(f"\n--- 场景 {sid} ---\n")
            header = f"{'配置':<30} | {'HV':>22} | {'SP':>22} | {'解数':>8} | {'耗时s':>10} | {'RL成功率':>10}"
            f.write(header + "\n")
            f.write("-" * 120 + "\n")

            for cfg in config_labels:
                key = (sid, cfg)
                if key not in all_results:
                    continue
                runs = all_results[key]
                hvs = [r['hv'] for r in runs]
                sps = [r['sp'] for r in runs]
                ns = [r['n_solutions'] for r in runs]
                ts = [r['time'] for r in runs]
                rls = [r['rl_success_rate'] for r in runs]

                hv_s = summary_stats(hvs)
                sp_s = summary_stats(sps)

                # Significance vs reference
                ref_key = (sid, reference_config)
                if ref_key in all_results and cfg != reference_config:
                    ref_hvs = [r['hv'] for r in all_results[ref_key]]
                    wt = wilcoxon_rank_sum(hvs, ref_hvs)
                    sig = f" {wt['symbol']}"
                else:
                    sig = ""

                line = (f"{cfg:<30} | {hv_s['text']:>20}{sig:>2} | "
                        f"{sp_s['text']:>22} | {np.mean(ns):>8.1f} | "
                        f"{np.mean(ts):>10.1f} | {np.mean(rls):>10.2%}")
                f.write(line + "\n")

            f.write("\n")

        # ---- 2. LaTeX 表格 ----
        f.write("\n\n" + "=" * 80 + "\n")
        f.write("  LaTeX 表格\n")
        f.write("=" * 80 + "\n\n")

        for sid in scenarios:
            hv_dict = {}
            sp_dict = {}
            for cfg in config_labels:
                key = (sid, cfg)
                if key not in all_results:
                    continue
                runs = all_results[key]
                hv_dict[cfg] = [r['hv'] for r in runs]
                sp_dict[cfg] = [r['sp'] for r in runs]

            hv_rows = comparative_table(hv_dict, 'HV', reference_key=reference_config)
            sp_rows = comparative_table(sp_dict, 'SP', reference_key=reference_config)

            latex = format_latex_table(
                {'HV': hv_rows, 'SP': sp_rows},
                caption=f"Scenario {sid}: Multi-algorithm comparison",
                label=f"tab:scenario{sid}",
            )
            f.write(f"% Scenario {sid}\n")
            f.write(latex + "\n\n")

    print(f"汇总表已保存到: {summary_path}")

    # ---- 3. 可视化 ----
    # 3a. 多算法 HV 箱线图 (每场景一张)
    for sid in scenarios:
        _plot_hv_boxplot(all_results, sid, config_labels, results_dir)

    # 3b. 代表性 Pareto 前沿对比 (最后一次 run)
    for sid in scenarios:
        _plot_pareto_comparison(all_results, sid, config_labels, results_dir)


def _plot_hv_boxplot(all_results, scenario_id, config_labels, results_dir):
    """多算法 HV 箱线图"""
    import matplotlib.pyplot as plt

    data = []
    labels = []
    for cfg in config_labels:
        key = (scenario_id, cfg)
        if key not in all_results:
            continue
        runs = all_results[key]
        hvs = [r['hv'] for r in runs]
        data.append(hvs)
        # Shorten label for display
        short = cfg.split(':')[-1].strip() if ':' in cfg else cfg
        labels.append(short)

    if not data:
        return

    fig, ax = plt.subplots(figsize=(10, 6))
    bp = ax.boxplot(data, labels=labels, patch_artist=True)
    colors = plt.cm.Set3(np.linspace(0, 1, len(data)))
    for patch, c in zip(bp['boxes'], colors):
        patch.set_facecolor(c)
    ax.set_ylabel('Hypervolume (HV)')
    ax.set_title(f'Scenario {scenario_id}: HV Distribution Across Algorithms')
    ax.tick_params(axis='x', rotation=30)
    fig.tight_layout()

    save_path = os.path.join(results_dir, f"scenario_{scenario_id}", f"hv_boxplot_s{scenario_id}.png")
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    fig.savefig(save_path, dpi=150)
    plt.close(fig)
    print(f"  HV boxplot saved: {save_path}")


def _plot_pareto_comparison(all_results, scenario_id, config_labels, results_dir):
    """多算法 Pareto 前沿对比"""
    obj_list = []
    lbl_list = []
    for cfg in config_labels:
        key = (scenario_id, cfg)
        if key not in all_results:
            continue
        runs = all_results[key]
        # 取最后一次 run 的 Pareto 前沿
        last_obj = np.array(runs[-1]['pareto_obj'])
        if len(last_obj) > 0:
            obj_list.append(last_obj)
            short = cfg.split(':')[-1].strip() if ':' in cfg else cfg
            lbl_list.append(short)

    if len(obj_list) < 2:
        return

    save_path = os.path.join(results_dir, f"scenario_{scenario_id}", f"pareto_compare_s{scenario_id}.png")
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    plot_pareto_front(
        obj_list, labels=lbl_list,
        title=f"Scenario {scenario_id}: Pareto Front Comparison",
        save_path=save_path,
    )
    print(f"  Pareto comparison saved: {save_path}")


# =====================================================================
# 加载模型
# =====================================================================

def load_policies(scenario_id):
    """加载训练好的 ASAC 和 REINFORCE 策略"""
    asac_path = os.path.join(Config.RL_MODEL_DIR, f"asac_actor_s{scenario_id}.pth")
    reinforce_path = os.path.join(Config.RL_MODEL_DIR, f"reinforce_policy_s{scenario_id}.pth")
    # Fallback to old naming
    old_path = os.path.join(Config.RL_MODEL_DIR, f"segment_policy_s{scenario_id}.pth")

    asac_policy = None
    reinforce_policy = None

    if os.path.exists(asac_path):
        print(f"  加载 ASAC: {asac_path}")
        asac_policy = load_asac_policy(asac_path, state_dim=Config.RL_STATE_DIM)

    if os.path.exists(reinforce_path):
        print(f"  加载 REINFORCE: {reinforce_path}")
        reinforce_policy = load_segment_policy(reinforce_path, state_dim=Config.RL_STATE_DIM)
    elif os.path.exists(old_path):
        print(f"  加载 REINFORCE (旧命名): {old_path}")
        reinforce_policy = load_segment_policy(old_path, state_dim=Config.RL_STATE_DIM)

    return asac_policy, reinforce_policy


# =====================================================================
# Main
# =====================================================================

def main():
    parser = argparse.ArgumentParser(description="全量对比实验")
    parser.add_argument('--n-runs', type=int, default=30,
                        help='每配置运行次数 (默认30)')
    parser.add_argument('--scenarios', nargs='+', type=int, default=[1, 2, 3, 4],
                        help='场景 ID')
    parser.add_argument('--quick', action='store_true',
                        help='Quick mode: smaller pop/gen for validation')
    parser.add_argument('--ablation', action='store_true',
                        help='仅运行消融实验')
    parser.add_argument('--no-analyze', action='store_true',
                        help='仅跑实验不做分析')
    parser.add_argument('--workers', type=int, default=None,
                        help='并行进程数 (默认=CPU核心数-2)')
    args = parser.parse_args()

    results_dir = Config.RESULTS_DIR
    os.makedirs(results_dir, exist_ok=True)

    n_workers = args.workers or max(1, (os.cpu_count() or 4) - 2)

    print("=" * 60)
    print(f"  全量对比实验 — {args.n_runs} runs, 场景: {args.scenarios}")
    print(f"  并行进程数: {n_workers}")
    if args.quick:
        print("  ** QUICK MODE: pop=50, gen=50 **")
    print("=" * 60)

    # 检查模型可用性
    has_asac = all(
        os.path.exists(os.path.join(Config.RL_MODEL_DIR, f"asac_actor_s{s}.pth"))
        for s in args.scenarios
    )
    has_reinforce = all(
        os.path.exists(os.path.join(Config.RL_MODEL_DIR, f"reinforce_policy_s{s}.pth"))
        or os.path.exists(os.path.join(Config.RL_MODEL_DIR, f"segment_policy_s{s}.pth"))
        for s in args.scenarios
    )

    print(f"  ASAC 模型: {'✓' if has_asac else '✗'}")
    print(f"  REINFORCE 模型: {'✓' if has_reinforce else '✗'}")

    if args.ablation:
        configs = get_ablation_configs(has_asac, has_reinforce, quick=args.quick)
    else:
        configs = get_experiment_configs(has_asac, has_reinforce, quick=args.quick)

    print(f"  实验配置 ({len(configs)}): {[c['label'] for c in configs]}")

    # 所有场景 × 配置 × runs 一次性并行
    all_results = run_experiment_batch(
        configs, args.scenarios, args.n_runs, results_dir,
        n_workers=n_workers,
    )

    # Analysis
    if not args.no_analyze:
        ref_key = "B': Full Proposed" if not args.ablation else 'Ablation-Full'
        config_labels = sorted(set(k[1] for k in all_results.keys()))
        if ref_key not in config_labels:
            ref_key = config_labels[0]

        analyze_results(all_results, results_dir, reference_config=ref_key)

    print("\n" + "=" * 60)
    print("  实验全部完成！")
    print("=" * 60)


if __name__ == '__main__':
    main()
