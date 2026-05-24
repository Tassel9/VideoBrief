"""
RL 路径规划对比实验主入口。

当前协议以固定测试集为准：
  - 主方法: Planner-only / Event-Trigger
  - 对照: Periodic Replan, Flat ASAC, APF, RRT*, A*-3D

用法:
  python run_experiment_rl.py --pairs 30 --n-seeds 5
  python run_experiment_rl.py --scenarios 3 4 --ablation
  python run_experiment_rl.py --quick
"""
import argparse
import os
import sys
import time

import numpy as np

try:
    import torch
    _TORCH_AVAILABLE = True
except ImportError:
    _TORCH_AVAILABLE = False

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import matplotlib
matplotlib.use('Agg')

from config import Config, PaperConfig, PlannerConfig
from problem.terrain import (
    create_terrain_scenario_1, create_terrain_scenario_2,
    create_terrain_scenario_3, create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from utils.rl_eval import run_n_trials, summarize, format_stat, results_to_latex
from utils.statistics import paired_signed_rank
from utils.test_case_generator import load_test_cases

# S3/S4: wrap at call site with freeze_dynamic=False so dynamic threats actually
# move during evaluation. We do NOT change the defaults in problem/terrain.py,
# because MOEA legacy depends on freeze_dynamic=True.
SCENARIOS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: lambda: create_terrain_scenario_3(freeze_dynamic=False),
    4: lambda: create_terrain_scenario_4(freeze_dynamic=False),
}

DEFAULT_EVAL_SEEDS = [42, 123, 456, 789, 1024]
DEFAULT_N_PAIRS = 30
MAIN_ALGORITHM_ORDER = [
    'TAP (Planner-Only)',
    'TAP (Event-Trigger)',
    'TAP (Event-TTC)',
    'TAP (Periodic Replan)',
    'Flat ASAC',
    'APF',
    'RRT*',
    'A*-3D',
]
ABLATION_ORDER = [
    'TAP (Primary)',
    'Constant-Frequency Replanning',
    'w/o Heightmap',
    'APF Heuristic',
]
DETERMINISTIC_ALGORITHMS = {'A*-3D'}


def _format_value(value, decimals=1):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return '—'
    return f"{value:.{decimals}f}"


def _pick_test_cases(scenario_id, k):
    """从固定测试集取前 k 对 (start, end)。"""
    all_tc = load_test_cases()
    cases = all_tc.get(scenario_id, [])
    if len(cases) < k:
        raise RuntimeError(
            f"scenario {scenario_id} 的 test_cases 只有 {len(cases)} 对, 少于要求的 {k}")
    return [(np.asarray(s, dtype=float), np.asarray(e, dtype=float))
            for s, e in cases[:k]]


def _resolve_eval_seeds(n_seeds):
    if n_seeds <= len(DEFAULT_EVAL_SEEDS):
        return DEFAULT_EVAL_SEEDS[:n_seeds]
    extra = list(range(1000, 1000 + n_seeds - len(DEFAULT_EVAL_SEEDS)))
    return DEFAULT_EVAL_SEEDS + extra


def _algorithm_slug(name):
    return (name.lower()
            .replace(' ', '_')
            .replace('(', '')
            .replace(')', '')
            .replace('*', 'star')
            .replace('/', '_')
            .replace('-', '_'))


def make_tap_plan_fn(terrain, planner_actor, start, end, eval_noise=0.05):
    """TAP Planner-Only 基线（Phase G 公平执行约束）。

    必须使用 hp.plan_planner_only：与 Event-Distance / Event-TTC 完全相同的
    `_step_kinematics` 风扰执行积分器，仅禁用重规划逻辑。**禁止**直接把
    plan_single() 返回的参考路径当执行轨迹（那等于 baseline 占便宜）。
    """
    from rl.hierarchical_planner import HierarchicalPlanner

    hp = HierarchicalPlanner(terrain, actor=planner_actor)

    def plan_fn(seed=0):
        np.random.seed(seed)
        if _TORCH_AVAILABLE:
            torch.manual_seed(seed)
        t0 = time.perf_counter()
        path, info = hp.plan_planner_only(
            noise_std=eval_noise, start=start, end=end)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        if path is None:
            return None, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': False,
                'failure_mode': info.get('failure_mode', 'planner_fail'),
            }
        info['time_ms'] = elapsed_ms
        info['total_time_ms'] = elapsed_ms
        return path, info

    return plan_fn


def make_tap_event_trigger_plan_fn(terrain, planner_actor, start, end,
                                   eval_noise=0.05, trigger_threshold=25.0):
    """TAP 事件触发重规划（距离阈值）。"""
    from rl.hierarchical_planner import HierarchicalPlanner

    hp = HierarchicalPlanner(terrain, actor=planner_actor)

    def plan_fn(seed=0):
        np.random.seed(seed)
        if _TORCH_AVAILABLE:
            torch.manual_seed(seed)
        t0 = time.perf_counter()
        path, info = hp.plan_with_event_trigger(
            noise_std=eval_noise,
            trigger_threshold=trigger_threshold,
            start=start,
            end=end,
        )
        info['time_ms'] = (time.perf_counter() - t0) * 1000
        info['total_time_ms'] = info['time_ms']
        return path, info

    return plan_fn


def make_tap_event_ttc_plan_fn(terrain, planner_actor, start, end,
                               eval_noise=0.05, tau_ttc=2.0, tau_off=2.5,
                               cooldown_steps=3, cruise_speed_exec=10.0,
                               proximity_margin=2.0):
    """TAP TTC 事件触发（analytical TTC shield + ASAC actor）。"""
    from rl.hierarchical_planner import HierarchicalPlanner

    hp = HierarchicalPlanner(terrain, actor=planner_actor)

    def plan_fn(seed=0):
        np.random.seed(seed)
        if _TORCH_AVAILABLE:
            torch.manual_seed(seed)
        t0 = time.perf_counter()
        path, info = hp.plan_with_ttc_trigger(
            noise_std=eval_noise,
            tau_ttc=tau_ttc,
            tau_off=tau_off,
            cooldown_steps=cooldown_steps,
            cruise_speed_exec=cruise_speed_exec,
            proximity_margin=proximity_margin,
            start=start,
            end=end,
        )
        info['time_ms'] = (time.perf_counter() - t0) * 1000
        info['total_time_ms'] = info['time_ms']
        return path, info

    return plan_fn


def make_tap_periodic_plan_fn(terrain, planner_actor, start, end,
                              eval_noise=0.05, replan_interval=5):
    """固定频率重规划基线。"""
    from rl.hierarchical_planner import HierarchicalPlanner

    hp = HierarchicalPlanner(terrain, actor=planner_actor)

    def plan_fn(seed=0):
        np.random.seed(seed)
        if _TORCH_AVAILABLE:
            torch.manual_seed(seed)
        t0 = time.perf_counter()
        path, info = hp.plan_always_replan(
            noise_std=eval_noise,
            replan_interval=replan_interval,
            start=start,
            end=end,
        )
        info['time_ms'] = (time.perf_counter() - t0) * 1000
        info['total_time_ms'] = info['time_ms']
        return path, info

    return plan_fn


def make_flat_asac_plan_fn(terrain, navigator_policy, start, end, eval_noise=0.05):
    """Flat ASAC 基线。"""
    from algorithms.baselines import flat_asac_plan

    def plan_fn(seed=0):
        path, elapsed_ms = flat_asac_plan(
            terrain,
            navigator_policy,
            start,
            end,
            noise_std=eval_noise,
            seed=seed,
        )
        if path is None:
            return None, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': False,
                'failure_mode': 'timeout',
                'timeout': True,
            }
        return path, {
            'time_ms': elapsed_ms,
            'total_time_ms': elapsed_ms,
            'plan_time_ms': elapsed_ms,
            'replan_time_ms': 0.0,
            'arrived': True,
            'failure_mode': 'success',
        }

    return plan_fn


def make_apf_plan_fn(terrain, start, end):
    """复用 warmup 规则的 APF/heuristic 基线。"""
    from rl.hierarchical_planner import _clean_path, _create_env, _los_prune, _resample_uniform
    from rl.train_planner import _warmup_action

    def plan_fn(seed=0):
        np.random.seed(seed)
        if _TORCH_AVAILABLE:
            torch.manual_seed(seed)
        rng = np.random.default_rng(seed)
        env = _create_env(terrain, start=start, end=end)
        state = env.reset()
        done = False
        info = {}
        t0 = time.perf_counter()

        while not done:
            action = _warmup_action(state, rng)
            state, _, done, info = env.step(action)

        elapsed_ms = (time.perf_counter() - t0) * 1000
        if info.get('arrived', False):
            raw = env.get_full_path()
            raw = _clean_path(raw, env.end, env.arrive_radius)
            raw = _los_prune(raw, terrain)
            path = _resample_uniform(raw, spacing=2.0, terrain=terrain)
            return path, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': True,
                'failure_mode': 'success',
            }

        collision = bool(info.get('collision', False))
        return None, {
            'time_ms': elapsed_ms,
            'total_time_ms': elapsed_ms,
            'plan_time_ms': elapsed_ms,
            'replan_time_ms': 0.0,
            'arrived': False,
            'collision': collision,
            'timeout': not collision,
            'failure_mode': 'collision' if collision else 'timeout',
        }

    return plan_fn


def make_rrt_plan_fn(terrain, start, end):
    """RRT*-3D。"""
    from algorithms.baselines import rrt_star_3d

    def plan_fn(seed=0):
        path, elapsed_ms = rrt_star_3d(
            terrain,
            start,
            end,
            max_iter=5000,
            step_size=5.0,
            goal_radius=10.0,
            seed=seed,
        )
        if path is None:
            return None, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': False,
                'failure_mode': 'timeout',
                'timeout': True,
            }
        return path, {
            'time_ms': elapsed_ms,
            'total_time_ms': elapsed_ms,
            'plan_time_ms': elapsed_ms,
            'replan_time_ms': 0.0,
            'arrived': True,
            'failure_mode': 'success',
        }

    return plan_fn


def make_astar_plan_fn(terrain, start, end):
    """A*-3D (确定性)。"""
    from algorithms.baselines import astar_3d
    cache = {}

    def plan_fn(seed=0):
        _ = seed
        if 'result' not in cache:
            path, elapsed_ms = astar_3d(terrain, start, end, grid_res=2.5, z_levels=8)
            cache['result'] = (path, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': path is not None,
                'failure_mode': 'success' if path is not None else 'timeout',
                'timeout': path is None,
            })
        return cache['result']

    return plan_fn


def load_flat_asac(scenario_id):
    """加载指定场景的 Flat ASAC baseline 权重。"""
    from rl.train_policy import load_asac_policy

    model_path = os.path.join(Config.RL_MODEL_DIR, f'asac_actor_s{scenario_id}.pth')
    if os.path.exists(model_path):
        return load_asac_policy(model_path, state_dim=Config.RL_STATE_DIM)
    return None


def _build_main_algorithms(sid, terrain, planner_actor, start, end):
    primary_name = 'TAP (Event-Trigger)' if sid >= 3 else 'TAP (Planner-Only)'
    algorithms = [(primary_name,
                   make_tap_event_trigger_plan_fn(terrain, planner_actor, start, end)
                   if sid >= 3 else
                   make_tap_plan_fn(terrain, planner_actor, start, end))]

    if sid >= 3:
        algorithms.append(
            ('TAP (Event-TTC)',
             make_tap_event_ttc_plan_fn(terrain, planner_actor, start, end))
        )
        algorithms.append(
            ('TAP (Periodic Replan)',
             make_tap_periodic_plan_fn(terrain, planner_actor, start, end))
        )

    flat_asac = load_flat_asac(sid)
    if flat_asac is not None:
        algorithms.append(('Flat ASAC', make_flat_asac_plan_fn(terrain, flat_asac, start, end)))

    algorithms.extend([
        ('APF', make_apf_plan_fn(terrain, start, end)),
        ('RRT*', make_rrt_plan_fn(terrain, start, end)),
        ('A*-3D', make_astar_plan_fn(terrain, start, end)),
    ])
    return algorithms


def _build_ablation_variants(sid, terrain, planner_actor, start, end):
    primary_name = 'TAP (Primary)'
    variants = [(primary_name,
                 make_tap_event_trigger_plan_fn(terrain, planner_actor, start, end)
                 if sid >= 3 else
                 make_tap_plan_fn(terrain, planner_actor, start, end))]

    if sid >= 3:
        variants.append(
            ('Constant-Frequency Replanning',
             make_tap_periodic_plan_fn(terrain, planner_actor, start, end))
        )

    variants.append(('w/o Heightmap', _make_masked_hmap_plan_fn(terrain, planner_actor, start, end)))
    variants.append(('APF Heuristic', make_apf_plan_fn(terrain, start, end)))
    return variants


def _ordered_algorithm_names(names, preferred_order):
    ordered = [name for name in preferred_order if name in names]
    tail = sorted(name for name in names if name not in ordered)
    return ordered + tail


def _summarize_combined(combined, name_column):
    all_results = {}
    for sid in sorted(combined['scenario'].unique()):
        subset_sid = combined[combined['scenario'] == sid]
        for name in sorted(subset_sid[name_column].unique()):
            subset = subset_sid[subset_sid[name_column] == name]
            all_results[(sid, name)] = summarize(subset)
    return all_results


def _aggregate_pair_level(combined, name_column):
    metric_cols = [
        'success', 'arrived', 'collision', 'timeout',
        'length', 'altitude_cost', 'max_turn', 'min_clearance', 'smoothness',
        'time_ms', 'total_time_ms', 'plan_time_ms', 'replan_time_ms',
        'trigger_count', 'replan_rate', 'cruise_ratio',
        'trigger_overhead_ms', 'trigger_eval_count', 'avg_trigger_overhead_ms',
        'replan_success_count', 'replan_fail_count',
        'yaw_rate_mean', 'pitch_rate_mean', 'yaw_accel_mean', 'pitch_accel_mean',
    ]
    agg = {col: 'mean' for col in metric_cols if col in combined.columns}
    if 'deterministic' in combined.columns:
        agg['deterministic'] = 'max'
    pair_df = (combined.groupby(['scenario', 'pair_id', name_column], as_index=False)
               .agg(agg))
    pair_df['success_pct'] = pair_df['success'] * 100.0
    pair_df['collision_pct'] = pair_df['collision'] * 100.0
    pair_df['timeout_pct'] = pair_df['timeout'] * 100.0
    return pair_df


def _primary_algorithm_name(name_column, scenario_id):
    if name_column == 'variant':
        return 'TAP (Primary)'
    return 'TAP (Event-Trigger)' if scenario_id >= 3 else 'TAP (Planner-Only)'


def _paired_significance_rows(pair_df, name_column):
    metric_defs = [
        ('success_pct', True),
        ('total_time_ms', False),
        ('yaw_accel_mean', False),
        ('pitch_accel_mean', False),
    ]
    dynamic_metric_defs = metric_defs + [
        ('trigger_count', False),
        ('replan_rate', False),
        ('avg_trigger_overhead_ms', False),
    ]
    rows = []

    for sid in sorted(pair_df['scenario'].unique()):
        primary = _primary_algorithm_name(name_column, sid)
        scenario_df = pair_df[pair_df['scenario'] == sid]
        base = scenario_df[scenario_df[name_column] == primary]
        if base.empty:
            continue

        metric_defs_sid = dynamic_metric_defs if sid >= 3 else metric_defs
        # filter out metrics not present (e.g. avg_trigger_overhead_ms absent for non-TAP algs)
        metric_defs_sid = [(m, h) for (m, h) in metric_defs_sid if m in scenario_df.columns]
        for name in sorted(scenario_df[name_column].unique()):
            if name == primary:
                continue
            other = scenario_df[scenario_df[name_column] == name]
            merged = base[['pair_id'] + [m for m, _ in metric_defs_sid]].merge(
                other[['pair_id'] + [m for m, _ in metric_defs_sid]],
                on='pair_id', suffixes=('_primary', '_other'))
            if merged.empty:
                continue

            for metric, higher_is_better in metric_defs_sid:
                primary_vals = merged[f'{metric}_primary'].to_numpy(dtype=float)
                other_vals = merged[f'{metric}_other'].to_numpy(dtype=float)
                mask = np.isfinite(primary_vals) & np.isfinite(other_vals)
                if not np.any(mask):
                    test = {'statistic': 0.0, 'p_value': 1.0, 'significant': False,
                            'symbol': '≈', 'better': 'tie', 'n_pairs': 0}
                else:
                    a = primary_vals[mask]
                    b = other_vals[mask]
                    if higher_is_better:
                        a = -a
                        b = -b
                    test = paired_signed_rank(a, b)

                rows.append({
                    'scenario': sid,
                    'primary': primary,
                    'comparison': name,
                    'metric': metric,
                    'n_pairs': int(test['n_pairs']),
                    'p_value': float(test['p_value']),
                    'symbol': test['symbol'],
                    'better': test['better'],
                })
    return rows


def _write_significance_report(rows, output_path):
    lines = ['# Pair-level Wilcoxon Signed-Rank Report', '']
    if not rows:
        lines.append('No comparable pair-level statistics were generated.')
    else:
        current_sid = None
        for row in rows:
            sid = row['scenario']
            if sid != current_sid:
                if current_sid is not None:
                    lines.append('')
                lines.append(f'## Scenario S{sid}')
                current_sid = sid
            lines.append(
                f"- {row['primary']} vs {row['comparison']} | {row['metric']} | "
                f"n={row['n_pairs']} | p={row['p_value']:.4g} | symbol={row['symbol']} | better={row['better']}"
            )
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def _print_summary_table(all_results, scenario_ids, alg_names):
    header = (
        f"{'Method':<28} {'S':>2} {'SR%':>8} {'L(m)':>12} {'Tmean':>10} "
        f"{'Tp95':>10} {'Trig':>8} {'RRate':>8} {'YawAcc':>10}"
    )
    print(f"\n{'=' * 112}")
    print(header)
    print(f"{'-' * 112}")
    for alg in alg_names:
        for sid in scenario_ids:
            key = (sid, alg)
            if key not in all_results:
                continue
            stats = all_results[key]
            print(f"{alg:<28} {sid:>2} "
                  f"{format_stat(stats['SR']['mean'], stats['SR']['std'], 1):>8} "
                  f"{format_stat(stats['length']['mean'], stats['length']['std'], 1):>12} "
                f"{format_stat(stats['total_time_ms']['mean'], stats['total_time_ms']['std'], 1):>10} "
                f"{_format_value(stats['total_time_ms']['p95'], 1):>10} "
                f"{format_stat(stats['trigger_count']['mean'], stats['trigger_count']['std'], 1):>8} "
                f"{format_stat(stats['replan_rate']['mean'], stats['replan_rate']['std'], 3):>8} "
                f"{format_stat(stats['yaw_accel_mean']['mean'], stats['yaw_accel_mean']['std'], 2):>10}")
    print(f"{'=' * 112}")


def run_main_experiment(scenario_ids, n_pairs, eval_seeds, output_dir, planner_actor):
    """按固定测试集运行主实验。"""
    all_dfs = {}

    for sid in scenario_ids:
        print(f"\n{'=' * 68}")
        print(f" Scenario {sid} | pairs={n_pairs} | seeds={eval_seeds}")
        print(f"{'=' * 68}")

        terrain = SCENARIOS[sid]()
        dyn_n = len(getattr(terrain, 'dynamic_threats', []))
        frozen_flags = [bool(getattr(t, 'frozen', False)) for t in getattr(terrain, 'dynamic_threats', [])]
        print(f"  [protocol] S{sid}: dynamic_threats n={dyn_n} frozen={frozen_flags}")
        test_cases = _pick_test_cases(sid, n_pairs)

        for pair_id, (start, end) in enumerate(test_cases, start=1):
            print(f"  Pair {pair_id:02d}: START=({start[0]:.0f},{start[1]:.0f},{start[2]:.0f}) "
                  f"END=({end[0]:.0f},{end[1]:.0f},{end[2]:.0f})")

            problem = UAVPathProblem(
                terrain=terrain,
                start=tuple(start),
                end=tuple(end),
                num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
                z_min=PaperConfig.Z_MIN,
                z_max=PaperConfig.Z_MAX,
                num_objectives=2,
                paper_mode=True,
            )
            algorithms = _build_main_algorithms(sid, terrain, planner_actor, start, end)

            for alg_name, plan_fn in algorithms:
                is_deterministic = alg_name in DETERMINISTIC_ALGORITHMS
                seeds = [0] if is_deterministic else list(eval_seeds)
                print(f"    [{alg_name}] runs={len(seeds)}")
                path_dir = os.path.join(
                    output_dir,
                    'paths',
                    f's{sid}',
                    f'pair_{pair_id:02d}',
                    _algorithm_slug(alg_name),
                )
                df = run_n_trials(
                    plan_fn,
                    terrain,
                    problem,
                    n=len(seeds),
                    seeds=seeds,
                    verbose=False,
                    path_save_dir=path_dir,
                )
                df['algorithm'] = alg_name
                df['scenario'] = sid
                df['pair_id'] = pair_id
                df['seed_idx'] = df['trial']
                df['deterministic'] = is_deterministic
                df['start_x'] = float(start[0])
                df['start_y'] = float(start[1])
                df['start_z'] = float(start[2])
                df['end_x'] = float(end[0])
                df['end_y'] = float(end[1])
                df['end_z'] = float(end[2])
                all_dfs[(sid, pair_id, alg_name)] = df

    import pandas as pd

    combined = pd.concat(all_dfs.values(), ignore_index=True)
    os.makedirs(output_dir, exist_ok=True)
    csv_path = os.path.join(output_dir, 'main_results.csv')
    combined.to_csv(csv_path, index=False)
    print(f"\n  Results saved → {csv_path}")

    pair_df = _aggregate_pair_level(combined, 'algorithm')
    pair_csv_path = os.path.join(output_dir, 'main_results_pair_level.csv')
    pair_df.to_csv(pair_csv_path, index=False)
    print(f"  Pair-level results → {pair_csv_path}")

    all_results = _summarize_combined(combined, 'algorithm')
    alg_names = _ordered_algorithm_names(combined['algorithm'].unique(), MAIN_ALGORITHM_ORDER)
    _print_summary_table(all_results, scenario_ids, alg_names)

    sig_rows = _paired_significance_rows(pair_df, 'algorithm')
    sig_md_path = os.path.join(output_dir, 'main_significance.md')
    _write_significance_report(sig_rows, sig_md_path)
    sig_df = pd.DataFrame(sig_rows)
    if not sig_df.empty:
        sig_csv_path = os.path.join(output_dir, 'main_significance.csv')
        sig_df.to_csv(sig_csv_path, index=False)
        print(f"  Pair-level significance → {sig_csv_path}")
    print(f"  Significance report → {sig_md_path}")

    latex = results_to_latex(all_results, scenario_ids, alg_names)
    tex_path = os.path.join(output_dir, 'table_main.tex')
    with open(tex_path, 'w', encoding='utf-8') as f:
        f.write(latex)
    print(f"  LaTeX table → {tex_path}")
    return all_results, combined


def run_ablation(scenario_ids, n_pairs, eval_seeds, output_dir, planner_actor):
    """按固定测试集运行消融实验。"""
    all_dfs = {}

    for sid in scenario_ids:
        print(f"\n{'=' * 68}")
        print(f" Ablation Scenario {sid} | pairs={n_pairs} | seeds={eval_seeds}")
        print(f"{'=' * 68}")

        terrain = SCENARIOS[sid]()
        test_cases = _pick_test_cases(sid, n_pairs)

        for pair_id, (start, end) in enumerate(test_cases, start=1):
            problem = UAVPathProblem(
                terrain=terrain,
                start=tuple(start),
                end=tuple(end),
                num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
                z_min=PaperConfig.Z_MIN,
                z_max=PaperConfig.Z_MAX,
                num_objectives=2,
                paper_mode=True,
            )
            variants = _build_ablation_variants(sid, terrain, planner_actor, start, end)

            for name, plan_fn in variants:
                seeds = [0] if name == 'A*-3D' else list(eval_seeds)
                print(f"    Pair {pair_id:02d} [{name}] runs={len(seeds)}")
                df = run_n_trials(plan_fn, terrain, problem, n=len(seeds), seeds=seeds, verbose=False)
                df['variant'] = name
                df['scenario'] = sid
                df['pair_id'] = pair_id
                df['seed_idx'] = df['trial']
                df['start_x'] = float(start[0])
                df['start_y'] = float(start[1])
                df['start_z'] = float(start[2])
                df['end_x'] = float(end[0])
                df['end_y'] = float(end[1])
                df['end_z'] = float(end[2])
                all_dfs[(sid, pair_id, name)] = df

    import pandas as pd

    combined = pd.concat(all_dfs.values(), ignore_index=True)
    os.makedirs(output_dir, exist_ok=True)
    csv_path = os.path.join(output_dir, 'ablation_results.csv')
    combined.to_csv(csv_path, index=False)
    print(f"\n  Ablation results saved → {csv_path}")

    pair_df = _aggregate_pair_level(combined, 'variant')
    pair_csv_path = os.path.join(output_dir, 'ablation_results_pair_level.csv')
    pair_df.to_csv(pair_csv_path, index=False)
    print(f"  Ablation pair-level results → {pair_csv_path}")

    all_results = _summarize_combined(combined, 'variant')
    names = _ordered_algorithm_names(combined['variant'].unique(), ABLATION_ORDER)
    _print_summary_table(all_results, scenario_ids, names)

    sig_rows = _paired_significance_rows(pair_df, 'variant')
    sig_md_path = os.path.join(output_dir, 'ablation_significance.md')
    _write_significance_report(sig_rows, sig_md_path)
    sig_df = pd.DataFrame(sig_rows)
    if not sig_df.empty:
        sig_csv_path = os.path.join(output_dir, 'ablation_significance.csv')
        sig_df.to_csv(sig_csv_path, index=False)
        print(f"  Ablation significance → {sig_csv_path}")
    print(f"  Ablation significance report → {sig_md_path}")
    return all_results, combined


def _make_masked_hmap_plan_fn(terrain, planner_actor, start, end):
    """w/o Heightmap: 推理时将高度图与 NFZ 特征置零。"""
    from rl.hierarchical_planner import _create_env, _resample_uniform

    env = _create_env(terrain, start=start, end=end)

    def plan_fn(seed=0):
        _ = seed
        state = env.reset()
        done = False
        t0 = time.perf_counter()

        while not done:
            s_masked = state.copy()
            s_masked[9:] = 0.0
            action = planner_actor.get_action(s_masked, noise_std=0.0)
            state, _, done, info = env.step(action)

        elapsed_ms = (time.perf_counter() - t0) * 1000
        if info.get('arrived', False):
            raw = env.get_full_path()
            path = _resample_uniform(raw, spacing=2.0, terrain=terrain)
            return path, {
                'time_ms': elapsed_ms,
                'total_time_ms': elapsed_ms,
                'plan_time_ms': elapsed_ms,
                'replan_time_ms': 0.0,
                'arrived': True,
                'failure_mode': 'success',
            }
        return None, {
            'time_ms': elapsed_ms,
            'total_time_ms': elapsed_ms,
            'plan_time_ms': elapsed_ms,
            'replan_time_ms': 0.0,
            'arrived': False,
            'timeout': True,
            'failure_mode': 'timeout',
        }

    return plan_fn


def prepare_planner(train_episodes=None):
    """加载或训练 Planner。"""
    from rl.train_planner import load_planner, train_planner

    model_path = os.path.join(PlannerConfig.MODEL_DIR, 'planner_actor.pth')
    if os.path.exists(model_path) and train_episodes is None:
        print(f"  [Planner] Loading: {model_path}")
        return load_planner(model_path)

    print(f"  [Planner] Training {train_episodes or PlannerConfig.EPISODES} episodes ...")
    terrains = {sid: fn() for sid, fn in SCENARIOS.items()}
    return train_planner(terrains, episodes=train_episodes)


def main():
    parser = argparse.ArgumentParser(description='RL Path Planning Experiment')
    parser.add_argument('--scenarios', nargs='+', type=int, default=[1, 2, 3, 4])
    parser.add_argument('--pairs', type=int, default=DEFAULT_N_PAIRS)
    parser.add_argument('--n-seeds', type=int, default=len(DEFAULT_EVAL_SEEDS))
    parser.add_argument('--n-runs', dest='n_seeds', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--output-dir', type=str, default='results/rl_experiment')
    parser.add_argument('--train-episodes', type=int, default=None,
                        help='Force re-train Planner with N episodes')
    parser.add_argument('--ablation', action='store_true',
                        help='Run ablation study')
    parser.add_argument('--quick', action='store_true',
                        help='Quick test: S1 only, 1 pair, 1 seed')
    args = parser.parse_args()

    if args.quick:
        args.scenarios = [1]
        args.pairs = 1
        args.n_seeds = 1

    eval_seeds = _resolve_eval_seeds(args.n_seeds)

    print('=' * 72)
    print(' RL Path Planning Experiment')
    print(f' Scenarios: {args.scenarios}')
    print(f' Pairs per scenario: {args.pairs}')
    print(f' Eval seeds: {eval_seeds}')
    print(f' Output: {args.output_dir}')
    print('=' * 72)

    planner_actor = prepare_planner(args.train_episodes)

    if args.ablation:
        run_ablation(args.scenarios, args.pairs, eval_seeds, args.output_dir, planner_actor)
    else:
        run_main_experiment(args.scenarios, args.pairs, eval_seeds, args.output_dir, planner_actor)

    print('\nDone.')


if __name__ == '__main__':
    main()
