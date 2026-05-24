"""B5: Wind-Aware vs Wind-Blind 上层 Actor 消融。

固定方法：plan_with_event_trigger (ETC, 距离阈值)
对比：
- baseline: HierarchicalPlanner(wind_aware=False) -> rl_models/planner_actor.pth (37D)
- proposed: HierarchicalPlanner(wind_aware=True)  -> rl_models/planner_actor_windaware.pth (39D)

场景：S3 / S4 (freeze_dynamic=False)
风场：ws ∈ {0, 2, 4} m/s, wd=90°
配对：3 pairs/sc，calm-arrival 校验 (用 wind-blind actor 走 _plan_single_calm)
种子：5 个评估种子
总计：2 sc × 3 pair × 3 ws × 5 seed × 2 actor = 180 trials

输出：results/wind_aware_ablation/{full.csv, summary.csv, run_log.txt}
指标：success, collision, trigger_count, replan_rate, length, min_clearance,
      cross_track_drift（若 metrics 提供）, plan_time_ms
"""
from __future__ import annotations
import os, sys, time
import numpy as np
import torch
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from problem.terrain import (create_terrain_scenario_3,
                             create_terrain_scenario_4, WindField)
from problem.uav_problem import UAVPathProblem
from rl.hierarchical_planner import HierarchicalPlanner
from utils.rl_eval import evaluate_with_executed_path

SC_BUILDERS = {3: create_terrain_scenario_3, 4: create_terrain_scenario_4}


def sample_feasible_pairs(scenario, n_pairs=3, calm_seed=42, rng_seed=0):
    """用 wind-blind actor 在无风条件下校验可达，作为公共测试集。"""
    rng = np.random.default_rng(rng_seed)
    builder = SC_BUILDERS[scenario]
    out = []
    tries = 0
    while len(out) < n_pairs and tries < 80:
        tries += 1
        s = np.array([rng.uniform(50, 450), rng.uniform(50, 450), 60.0])
        e = np.array([rng.uniform(550, 950), rng.uniform(550, 950), 60.0])
        if np.linalg.norm(e - s) < 600:
            continue
        t = builder(freeze_dynamic=False)
        hp = HierarchicalPlanner(t, wind_aware=False)
        np.random.seed(calm_seed); torch.manual_seed(calm_seed)
        path = hp._plan_single_calm(noise_std=0.0,
                                    start=tuple(s), end=tuple(e))
        if path is not None:
            out.append((tuple(s.tolist()), tuple(e.tolist())))
    return out


def run_one(scenario, start, end, seed, wind_aware, ws, wd):
    builder = SC_BUILDERS[scenario]
    t = builder(freeze_dynamic=False)
    if ws > 0:
        t.wind = WindField.constant(ws, wd); t.wind.reset()
    hp = HierarchicalPlanner(t, wind_aware=wind_aware)
    problem = UAVPathProblem(t, np.asarray(start), np.asarray(end),
                             paper_mode=True)
    np.random.seed(seed); torch.manual_seed(seed)
    t0 = time.perf_counter()
    path, info = hp.plan_with_event_trigger(
        noise_std=0.05, start=start, end=end)
    elapsed = (time.perf_counter() - t0) * 1000
    info = dict(info or {})
    metrics = evaluate_with_executed_path(path, t, problem,
                                          elapsed_ms=elapsed,
                                          extra_info=info)
    return {
        'scenario': scenario,
        'actor': 'wind_aware' if wind_aware else 'wind_blind',
        'ws': ws, 'wd': wd, 'seed': seed,
        'success': bool(metrics.get('success', False)),
        'arrived': bool(info.get('arrived', False)),
        'collision': bool(info.get('collision', False)),
        'failure_mode': str(info.get('failure_mode', 'unknown')),
        'trigger_count': int(info.get('trigger_count', 0)),
        'total_steps': int(info.get('total_steps', 0)),
        'replan_rate': float(info.get('replan_rate', 0.0)),
        'plan_time_ms': float(info.get('plan_time_ms', 0.0)),
        'replan_time_ms': float(info.get('replan_time_ms', 0.0)),
        'total_time_ms': float(info.get('total_time_ms',
                                        info.get('time_ms', elapsed))),
        'length': float(metrics.get('length', float('nan'))),
        'min_clearance': float(metrics.get('min_clearance', float('nan'))),
        'cross_track_drift': float(metrics.get('cross_track_drift',
                                               float('nan'))),
        'max_turn': float(metrics.get('max_turn', float('nan'))),
    }


def main():
    out_dir = 'results/wind_aware_ablation'
    os.makedirs(out_dir, exist_ok=True)

    seeds_eval = (42, 123, 456, 789, 1024)
    speeds = (0.0, 2.0, 4.0)
    wind_dir = 90.0

    rows = []
    for sc in (3, 4):
        print(f'\n=== scenario {sc} ===', flush=True)
        pairs = sample_feasible_pairs(sc, n_pairs=3, rng_seed=sc)
        print(f'  pairs found: {len(pairs)}', flush=True)
        for pid, (s, e) in enumerate(pairs):
            for ws in speeds:
                for sd in seeds_eval:
                    for wa in (False, True):
                        r = run_one(sc, s, e, sd, wa, ws, wind_dir)
                        r['pair_id'] = pid
                        rows.append(r)
            print(f'  pair[{pid}] done ({len(rows)} rows so far)', flush=True)

    df = pd.DataFrame(rows)
    csv_fp = os.path.join(out_dir, 'wind_aware_ablation_full.csv')
    df.to_csv(csv_fp, index=False)
    print(f'\n[B5] saved -> {csv_fp}  ({len(df)} rows)', flush=True)

    agg = (df.groupby(['scenario', 'actor', 'ws'])
           .agg(SR=('success', 'mean'),
                coll=('collision', 'mean'),
                trig=('trigger_count', 'mean'),
                replan_rate=('replan_rate', 'mean'),
                length=('length', 'mean'),
                clear=('min_clearance', 'mean'),
                drift=('cross_track_drift', 'mean'),
                plan_ms=('plan_time_ms', 'mean'),
                n=('success', 'count'))
           .round(3))
    print('\n=== aggregate (per scenario) ===')
    print(agg.to_string())
    agg.to_csv(os.path.join(out_dir, 'wind_aware_ablation_summary.csv'))

    overall = (df.groupby(['actor', 'ws'])
               .agg(SR=('success', 'mean'),
                    coll=('collision', 'mean'),
                    trig=('trigger_count', 'mean'),
                    replan_rate=('replan_rate', 'mean'),
                    drift=('cross_track_drift', 'mean'),
                    n=('success', 'count'))
               .round(3))
    print('\n=== overall ===')
    print(overall.to_string())

    # 主结论：在 ws>0 下 wind_aware vs wind_blind 的 SR 差
    print('\n=== SR uplift (wind_aware - wind_blind) ===')
    for ws in speeds:
        wa = df[(df['actor'] == 'wind_aware') & (df['ws'] == ws)]
        wb = df[(df['actor'] == 'wind_blind') & (df['ws'] == ws)]
        if wa.empty or wb.empty:
            continue
        print(f'  ws={ws}: wind_aware SR={wa["success"].mean():.3f}  '
              f'wind_blind SR={wb["success"].mean():.3f}  '
              f'Δ={(wa["success"].mean() - wb["success"].mean()):+.3f}')


if __name__ == '__main__':
    main()
