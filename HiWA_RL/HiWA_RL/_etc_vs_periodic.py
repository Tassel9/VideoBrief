"""ETC vs Periodic-Replan 主线对照（论文5.md Section J: 35.6% claim）。

\u672f\u8bed\u51bb\u7ed3\uff08\u4ec5\u9650\u672c\u811a\u672c\uff09\uff1a
- \u8bba\u6587 TTC = Time-Triggered Control = \u4ee3\u7801 `plan_always_replan`\uff08periodic\uff09
- \u4ee3\u7801 `plan_with_ttc_trigger` = Time-to-Collision shield\uff0c\u5c5e ETC \u5bb6\u65cf\uff0c
  \u4e0d\u5728\u672c\u811a\u672c\u5bf9\u6bd4\u8303\u56f4\u5185\uff08\u5c5e\u4e8c\u7ea7\u6d88\u878d\uff09\u3002

\u5bf9\u6bd4\uff1a
- ETC: HierarchicalPlanner.plan_with_event_trigger (\u8ddd\u79bb\u9608\u503c\u4e8b\u4ef6)
- Periodic: HierarchicalPlanner.plan_always_replan(replan_interval=h)

\u573a\u666f\uff1aS3 / S4 \uff08\u52a8\u6001\u5a01\u80c1\uff0cfreeze_dynamic=False\uff09
\u98ce\u573a\uff1aws \u2208 {0, 2, 4}\uff0cwd=90 \u00b0
\u6307\u6807\uff1asuccess / collision / length / min_clearance / trigger_count /
       replan_rate / plan_time_ms / replan_time_ms / total_steps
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


def sample_feasible_pairs(scenario, n_pairs=4, calm_seed=42, rng_seed=0):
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
        hp = HierarchicalPlanner(t)
        np.random.seed(calm_seed); torch.manual_seed(calm_seed)
        path = hp._plan_single_calm(noise_std=0.0,
                                    start=tuple(s), end=tuple(e))
        if path is not None:
            out.append((tuple(s.tolist()), tuple(e.tolist())))
    return out


def run_one(scenario, start, end, seed, method, ws, wd,
            replan_interval=5):
    builder = SC_BUILDERS[scenario]
    t = builder(freeze_dynamic=False)
    if ws > 0:
        t.wind = WindField.constant(ws, wd); t.wind.reset()
    hp = HierarchicalPlanner(t)
    problem = UAVPathProblem(t, np.asarray(start), np.asarray(end),
                             paper_mode=True)
    np.random.seed(seed); torch.manual_seed(seed)
    t0 = time.perf_counter()
    if method == 'event':
        path, info = hp.plan_with_event_trigger(
            noise_std=0.05, start=start, end=end)
    elif method == 'periodic':
        path, info = hp.plan_always_replan(
            noise_std=0.05, replan_interval=replan_interval,
            start=start, end=end)
    else:
        raise ValueError(method)
    elapsed = (time.perf_counter() - t0) * 1000
    info = dict(info or {})
    metrics = evaluate_with_executed_path(path, t, problem,
                                          elapsed_ms=elapsed,
                                          extra_info=info)
    total_steps = int(info.get('total_steps', 0))
    return {
        'scenario': scenario,
        'method': method,
        'replan_interval': replan_interval if method == 'periodic' else None,
        'ws': ws, 'wd': wd, 'seed': seed,
        'success': bool(metrics.get('success', False)),
        'arrived': bool(info.get('arrived', False)),
        'collision': bool(info.get('collision', False)),
        'failure_mode': str(info.get('failure_mode', 'unknown')),
        'trigger_count': int(info.get('trigger_count', 0)),
        'total_steps': total_steps,
        'replan_rate': float(info.get('replan_rate', 0.0)),
        'plan_time_ms': float(info.get('plan_time_ms', 0.0)),
        'replan_time_ms': float(info.get('replan_time_ms', 0.0)),
        'total_time_ms': float(info.get('total_time_ms',
                                        info.get('time_ms', elapsed))),
        'length': float(metrics.get('length', float('nan'))),
        'min_clearance': float(metrics.get('min_clearance', float('nan'))),
        'max_turn': float(metrics.get('max_turn', float('nan'))),
    }


def main():
    out_dir = 'results/etc_vs_periodic'
    os.makedirs(out_dir, exist_ok=True)

    seeds_eval = (42, 123, 456, 789, 1024)
    speeds = (0.0, 2.0, 4.0)
    wind_dir = 90.0
    # Periodic h \u9009 5 \u548c 10 \u4e24\u6863\uff0c\u5141\u8bb8\u8bba\u6587\u8ba8\u8bba "h \u9009\u62e9\u654f\u611f\u6027"
    periodic_intervals = (5, 10)

    rows = []
    for sc in (3, 4):
        print(f'\n=== scenario {sc} ===', flush=True)
        pairs = sample_feasible_pairs(sc, n_pairs=4, rng_seed=sc)
        print(f'  pairs found: {len(pairs)}', flush=True)
        for pid, (s, e) in enumerate(pairs):
            for ws in speeds:
                for sd in seeds_eval:
                    # ETC
                    r = run_one(sc, s, e, sd, 'event', ws, wind_dir)
                    r['pair_id'] = pid; rows.append(r)
                    # Periodic at each interval
                    for h in periodic_intervals:
                        r = run_one(sc, s, e, sd, 'periodic', ws, wind_dir,
                                    replan_interval=h)
                        r['pair_id'] = pid; rows.append(r)
            print(f'  pair[{pid}] done ({len(rows)} rows so far)', flush=True)

    df = pd.DataFrame(rows)
    csv_fp = os.path.join(out_dir, 'etc_vs_periodic_full.csv')
    df.to_csv(csv_fp, index=False)
    print(f'\n[ETC-vs-Periodic] saved -> {csv_fp}  ({len(df)} rows)',
          flush=True)

    # \u8bbe\u7f6e \u5206\u7ec4\u952e\uff1a method+interval
    df['algo'] = df.apply(
        lambda r: f"periodic_h{int(r['replan_interval'])}"
        if r['method'] == 'periodic' else 'event_trigger', axis=1)

    agg = (df.groupby(['scenario', 'algo', 'ws'])
           .agg(SR=('success', 'mean'),
                coll=('collision', 'mean'),
                trig=('trigger_count', 'mean'),
                replan_rate=('replan_rate', 'mean'),
                plan_ms=('plan_time_ms', 'mean'),
                replan_ms=('replan_time_ms', 'mean'),
                length=('length', 'mean'),
                clear=('min_clearance', 'mean'),
                n=('success', 'count'))
           .round(3))
    print('\n=== aggregate (per scenario) ===')
    print(agg.to_string())
    agg.to_csv(os.path.join(out_dir, 'etc_vs_periodic_summary.csv'))

    # \u6c47\u603b\u8de8\u573a\u666f\uff0c\u4e3a\u8bba\u6587 35.6% \u8ba8\u8bba\u63d0\u4f9b decision-freq \u6539\u53d8\u91cf
    overall = (df.groupby(['algo', 'ws'])
               .agg(SR=('success', 'mean'),
                    trig=('trigger_count', 'mean'),
                    replan_rate=('replan_rate', 'mean'),
                    n=('success', 'count'))
               .round(3))
    print('\n=== overall ===')
    print(overall.to_string())

    # \u51b3\u7b56\u9891\u7387\u5bf9\u6bd4\uff1aETC \u76f8\u5bf9 periodic_h5 \u7684\u4e0b\u964d\u767e\u5206\u6bd4
    if 'event_trigger' in set(df['algo']) and 'periodic_h5' in set(df['algo']):
        print('\n=== decision frequency reduction (event vs periodic_h5) ===')
        for ws in speeds:
            ev = df[(df['algo'] == 'event_trigger') & (df['ws'] == ws)]
            pe = df[(df['algo'] == 'periodic_h5') & (df['ws'] == ws)]
            if ev.empty or pe.empty:
                continue
            r_ev = ev['replan_rate'].mean()
            r_pe = pe['replan_rate'].mean()
            drop = (r_pe - r_ev) / r_pe * 100 if r_pe > 0 else float('nan')
            print(f'  ws={ws}: event={r_ev:.4f}  periodic_h5={r_pe:.4f}  '
                  f'reduction={drop:.1f}%')


if __name__ == '__main__':
    main()
