"""Patent evidence runner for wind-frame ablation.

Compares three wind-state encodings under the same executed-path evaluator:

- none: 37D wind-blind actor, no wind information in policy input
- body: 39D actor using along-heading and lateral wind components
- world: 39D actor using world-frame wx/wy components

The world-frame model is intentionally stored separately as
``rl_models/planner_actor_windworld.pth``. If that model has not been trained,
the runner records explicit ``missing_model`` rows unless ``--strict-models``
is set.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import PlannerConfig
from problem.terrain import (
    WindField,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from rl.hierarchical_planner import HierarchicalPlanner
from utils.rl_eval import evaluate_with_executed_path
from utils.test_case_generator import load_test_cases


SC_BUILDERS = {
    3: lambda: create_terrain_scenario_3(freeze_dynamic=False),
    4: lambda: create_terrain_scenario_4(freeze_dynamic=False),
}

FIELDS = (
    'scenario', 'pair_id', 'seed', 'wind_frame', 'wind_speed',
    'wind_dir_deg', 'start_x', 'start_y', 'start_z', 'end_x', 'end_y',
    'end_z', 'skipped', 'failure_mode', 'success', 'arrived', 'collision',
    'timeout', 'trigger_count', 'replan_rate', 'replan_time_ms',
    'trigger_overhead_ms', 'avg_trigger_overhead_ms', 'total_steps',
    'length', 'min_clearance', 'cross_track_drift', 'max_turn',
)


def _model_path(frame):
    if frame == 'none':
        return Path(PlannerConfig.MODEL_DIR) / 'planner_actor.pth'
    if frame == 'body':
        return Path(PlannerConfig.MODEL_DIR) / PlannerConfig.WINDAWARE_MODEL_NAME
    if frame == 'world':
        return Path(PlannerConfig.MODEL_DIR) / PlannerConfig.WINDWORLD_MODEL_NAME
    raise ValueError(f'unknown wind frame: {frame}')


def _sample_pairs(scenario, n_pairs, seed=0):
    fixed = load_test_cases().get(int(scenario), [])
    if len(fixed) >= n_pairs:
        return [
            (tuple(np.asarray(s, dtype=float).tolist()),
             tuple(np.asarray(e, dtype=float).tolist()))
            for s, e in fixed[:n_pairs]
        ]

    rng = np.random.default_rng(seed)
    out = []
    tries = 0
    while len(out) < n_pairs and tries < n_pairs * 80:
        tries += 1
        s = np.array([rng.uniform(50, 450), rng.uniform(50, 450), 60.0])
        e = np.array([rng.uniform(550, 950), rng.uniform(550, 950), 60.0])
        if np.linalg.norm(e - s) < 600:
            continue
        terrain = SC_BUILDERS[int(scenario)]()
        hp = HierarchicalPlanner(terrain, wind_frame='none')
        np.random.seed(42)
        torch.manual_seed(42)
        path = hp._plan_single_calm(noise_std=0.0, start=tuple(s), end=tuple(e))
        if path is not None:
            out.append((tuple(s.tolist()), tuple(e.tolist())))
    if len(out) < n_pairs:
        raise RuntimeError(f'scenario {scenario}: only found {len(out)} pairs')
    return out


def _skipped_row(scenario, pair_id, seed, frame, wind_speed, wind_dir, start, end):
    row = {
        'scenario': scenario,
        'pair_id': pair_id,
        'seed': seed,
        'wind_frame': frame,
        'wind_speed': wind_speed,
        'wind_dir_deg': wind_dir,
        'start_x': start[0],
        'start_y': start[1],
        'start_z': start[2],
        'end_x': end[0],
        'end_y': end[1],
        'end_z': end[2],
        'skipped': True,
        'failure_mode': 'missing_model',
    }
    return {field: row.get(field, '') for field in FIELDS}


def _run_one(scenario, pair_id, seed, frame, wind_speed, wind_dir, start, end):
    terrain = SC_BUILDERS[int(scenario)]()
    if float(wind_speed) > 0.0:
        terrain.wind = WindField.constant(float(wind_speed), float(wind_dir))
        terrain.wind.reset()

    hp = HierarchicalPlanner(
        terrain,
        wind_aware=(frame != 'none'),
        wind_frame=frame,
    )
    problem = UAVPathProblem(
        terrain, np.asarray(start, dtype=float), np.asarray(end, dtype=float),
        paper_mode=True,
    )

    np.random.seed(int(seed))
    torch.manual_seed(int(seed))
    t0 = time.perf_counter()
    path, info = hp.plan_with_event_trigger(
        noise_std=0.05, start=start, end=end)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    info = dict(info or {})
    metrics = evaluate_with_executed_path(
        path, terrain, problem, elapsed_ms=elapsed_ms, extra_info=info)

    row = {
        'scenario': scenario,
        'pair_id': pair_id,
        'seed': seed,
        'wind_frame': frame,
        'wind_speed': wind_speed,
        'wind_dir_deg': wind_dir,
        'start_x': start[0],
        'start_y': start[1],
        'start_z': start[2],
        'end_x': end[0],
        'end_y': end[1],
        'end_z': end[2],
        'skipped': False,
        'failure_mode': str(info.get('failure_mode', metrics.get('failure_mode', 'unknown'))),
        'success': bool(metrics.get('success', False)),
        'arrived': bool(info.get('arrived', False)),
        'collision': bool(info.get('collision', False)),
        'timeout': bool(info.get('timeout', False)),
        'trigger_count': int(info.get('trigger_count', 0)),
        'replan_rate': float(info.get('replan_rate', 0.0)),
        'replan_time_ms': float(info.get('replan_time_ms', 0.0)),
        'trigger_overhead_ms': float(info.get('trigger_overhead_ms', 0.0)),
        'avg_trigger_overhead_ms': float(info.get('avg_trigger_overhead_ms', 0.0)),
        'total_steps': int(info.get('total_steps', 0)),
        'length': float(metrics.get('length', float('nan'))),
        'min_clearance': float(metrics.get('min_clearance', float('nan'))),
        'cross_track_drift': float(metrics.get('cross_track_drift', float('nan'))),
        'max_turn': float(metrics.get('max_turn', float('nan'))),
    }
    return {field: row.get(field, '') for field in FIELDS}


def _write_summary(full_csv, summary_csv):
    df = pd.read_csv(full_csv)
    valid = df[df['skipped'] == False].copy()  # noqa: E712
    if valid.empty:
        pd.DataFrame().to_csv(summary_csv, index=False)
        return
    summary = (
        valid.groupby(['scenario', 'wind_frame', 'wind_speed', 'wind_dir_deg'])
        .agg(SR=('success', 'mean'),
             collision=('collision', 'mean'),
             trigger_count=('trigger_count', 'mean'),
             replan_rate=('replan_rate', 'mean'),
             trigger_overhead_ms=('trigger_overhead_ms', 'mean'),
             min_clearance=('min_clearance', 'mean'),
             cross_track_drift=('cross_track_drift', 'mean'),
             n=('success', 'count'))
        .reset_index()
    )
    summary.to_csv(summary_csv, index=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--output-dir', default='results/wind_frame_ablation')
    ap.add_argument('--scenarios', nargs='+', type=int, default=[3, 4])
    ap.add_argument('--frames', nargs='+', choices=('none', 'world', 'body'),
                    default=['none', 'world', 'body'])
    ap.add_argument('--speeds', nargs='+', type=float, default=[0.0, 2.0, 4.0, 6.0])
    ap.add_argument('--dirs', nargs='+', type=float, default=[0.0, 90.0, 180.0, 270.0])
    ap.add_argument('--seeds', nargs='+', type=int, default=[42, 123, 456, 789, 1024])
    ap.add_argument('--pairs', type=int, default=5)
    ap.add_argument('--strict-models', action='store_true',
                    help='fail if a requested model file is missing')
    ap.add_argument('--smoke', action='store_true',
                    help='one pair, one seed, one speed, one direction')
    args = ap.parse_args()

    if args.smoke:
        args.scenarios = args.scenarios[:1]
        args.pairs = 1
        args.seeds = args.seeds[:1]
        args.speeds = args.speeds[:1]
        args.dirs = args.dirs[:1]

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    full_csv = out_dir / 'wind_frame_ablation_full.csv'
    summary_csv = out_dir / 'wind_frame_ablation_summary.csv'

    model_ok = {frame: _model_path(frame).exists() for frame in args.frames}
    missing = [frame for frame, ok in model_ok.items() if not ok]
    if missing and args.strict_models:
        raise FileNotFoundError(
            'missing model(s): ' + ', '.join(f'{f}={_model_path(f)}' for f in missing))
    if missing:
        print('[wind-frame] missing model(s), rows will be marked skipped: '
              + ', '.join(f'{f}={_model_path(f)}' for f in missing))

    with full_csv.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for sc in args.scenarios:
            pairs = _sample_pairs(sc, args.pairs, seed=sc)
            for pair_id, (start, end) in enumerate(pairs):
                for ws in args.speeds:
                    for wd in args.dirs:
                        for seed in args.seeds:
                            for frame in args.frames:
                                if not model_ok.get(frame, False):
                                    row = _skipped_row(sc, pair_id, seed, frame, ws, wd, start, end)
                                else:
                                    row = _run_one(sc, pair_id, seed, frame, ws, wd, start, end)
                                writer.writerow(row)
                print(f'[wind-frame] scenario={sc} pair={pair_id} done', flush=True)

    _write_summary(full_csv, summary_csv)
    print(f'[wind-frame] saved -> {full_csv}')
    print(f'[wind-frame] saved -> {summary_csv}')


if __name__ == '__main__':
    main()
