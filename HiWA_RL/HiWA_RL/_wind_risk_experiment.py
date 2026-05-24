"""Patent-strength wind-risk experiment runner.

This script evaluates relative wind directions across S1-S4 and writes a
long-format CSV that can be consumed by ``analyze_wind_risk_results.py``.

Recommended full run after training the L3 actor:

    python train_planner_windrisk.py --episodes 20000 --seed 42
    python _wind_risk_experiment.py --pairs 5 --seeds 42 123 456 789 1024

Smoke run:

    python _wind_risk_experiment.py --smoke --allow-untrained-windrisk
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import PlannerConfig
from problem.terrain import (
    WindField,
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from rl.hierarchical_planner import HierarchicalPlanner
from rl.train_planner import load_planner
from utils.rl_eval import evaluate_with_executed_path
from utils.test_case_generator import load_test_cases


SC_BUILDERS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: lambda: create_terrain_scenario_3(freeze_dynamic=False),
    4: lambda: create_terrain_scenario_4(freeze_dynamic=False),
}

REL_DIR_TO_DEG = {
    'tailwind': 0.0,
    'headwind': 180.0,
    'cross_left': 90.0,
    'cross_right': -90.0,
}

DEFAULT_METHODS = (
    'wind_blind_event',
    'wind_aware_event',
    'wind_aware_ttc',
    'wind_risk_adaptive',
    'wind_aware_periodic_h5',
    'wind_aware_periodic_h10',
    'wind_aware_periodic_h20',
    'wind_aware_planner_only',
)

OUTPUT_FIELDS = (
    'scenario', 'pair_id', 'seed', 'method',
    'wind_speed', 'wind_dir_relative', 'wind_dir_deg',
    'start_x', 'start_y', 'start_z', 'end_x', 'end_y', 'end_z',
    'success', 'arrived', 'collision', 'timeout', 'failure_mode',
    'trigger_count', 'static_trigger_count', 'dynamic_trigger_count',
    'imminent_guard_count', 'wind_trigger_count', 'emergency_climb_count',
    'cooldown_suppressed_count', 'replan_capped',
    'total_steps', 'replan_rate', 'cruise_ratio',
    'plan_time_ms', 'replan_time_ms', 'total_time_ms',
    'trigger_overhead_ms', 'avg_trigger_overhead_ms',
    'wind_along_track', 'wind_cross_track', 'cross_track_drift',
    'wind_risk_score_mean', 'wind_risk_score_max',
    'adaptive_threshold_mean', 'adaptive_threshold_max',
    'initial_fallback_used', 'initial_fallback_mode', 'initial_plan_attempts',
    'length', 'altitude_cost', 'cv', 'max_turn', 'min_clearance',
    'smoothness', 'yaw_rate_mean', 'pitch_rate_mean',
    'yaw_accel_mean', 'pitch_accel_mean', 'n_points',
)


def _heading_deg(start, end):
    v = np.asarray(end, dtype=float) - np.asarray(start, dtype=float)
    return float(np.degrees(np.arctan2(v[1], v[0])))


def _wind_dir_for_pair(start, end, rel_name):
    if rel_name == 'calm':
        return 0.0
    return float((_heading_deg(start, end) + REL_DIR_TO_DEG[rel_name]) % 360.0)


def _make_terrain(scenario, wind_speed=0.0, wind_dir_deg=0.0):
    terrain = SC_BUILDERS[int(scenario)]()
    if wind_speed > 0.0:
        terrain.wind = WindField.constant(wind_speed, wind_dir_deg)
        terrain.wind.reset()
    return terrain


def _sample_pairs(scenario, n_pairs, seed=0, calm_seed=42):
    fixed_cases = load_test_cases().get(int(scenario), [])
    if len(fixed_cases) >= n_pairs:
        return [
            (tuple(np.asarray(s, dtype=float).tolist()),
             tuple(np.asarray(e, dtype=float).tolist()))
            for s, e in fixed_cases[:n_pairs]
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
        terrain = _make_terrain(scenario)
        hp = HierarchicalPlanner(terrain, wind_aware=False)
        np.random.seed(calm_seed)
        torch.manual_seed(calm_seed)
        path = hp._plan_single_calm(noise_std=0.0,
                                    start=tuple(s), end=tuple(e))
        if path is not None:
            out.append((tuple(s.tolist()), tuple(e.tolist())))
    if len(out) < n_pairs:
        raise RuntimeError(f"scenario {scenario}: only found {len(out)} pairs")
    return out


def _load_actor_cache(methods, windrisk_model_path=None):
    actors = {}
    methods = set(methods)
    if 'wind_blind_event' in methods:
        actors['wind_blind'] = load_planner(wind_aware=False)
    if any(m in methods for m in (
            'wind_aware_event',
            'wind_aware_ttc',
            'wind_aware_planner_only',
        )) or any(m.startswith('wind_aware_periodic_h') for m in methods):
        actors['wind_aware'] = load_planner(wind_aware=True)
    if 'wind_risk_adaptive' in methods:
        actors['wind_risk'] = load_planner(
            path=windrisk_model_path,
            wind_risk_aware=True,
        )
    return actors


def _run_method(method, terrain, start, end, seed, actors=None):
    np.random.seed(seed)
    torch.manual_seed(seed)
    actors = actors or {}
    if method == 'wind_blind_event':
        hp = HierarchicalPlanner(
            terrain, wind_aware=False, actor=actors.get('wind_blind'))
        return hp.plan_with_event_trigger(noise_std=0.05, start=start, end=end)
    if method == 'wind_aware_event':
        hp = HierarchicalPlanner(
            terrain, wind_aware=True, actor=actors.get('wind_aware'))
        return hp.plan_with_event_trigger(noise_std=0.05, start=start, end=end)
    if method == 'wind_aware_ttc':
        hp = HierarchicalPlanner(
            terrain, wind_aware=True, actor=actors.get('wind_aware'))
        return hp.plan_with_ttc_trigger(noise_std=0.05, start=start, end=end)
    if method == 'wind_risk_adaptive':
        hp = HierarchicalPlanner(
            terrain, wind_risk_aware=True, actor=actors.get('wind_risk'))
        return hp.plan_with_wind_risk_trigger(noise_std=0.05, start=start, end=end)
    if method.startswith('wind_aware_periodic_h'):
        interval = int(method.rsplit('h', 1)[1])
        hp = HierarchicalPlanner(
            terrain, wind_aware=True, actor=actors.get('wind_aware'))
        return hp.plan_always_replan(
            noise_std=0.05, replan_interval=interval, start=start, end=end)
    if method == 'wind_aware_planner_only':
        hp = HierarchicalPlanner(
            terrain, wind_aware=True, actor=actors.get('wind_aware'))
        return hp.plan_planner_only(noise_std=0.05, start=start, end=end)
    raise ValueError(f"unknown method: {method}")


def _row_from_metrics(metrics, scenario, pair_id, seed, method,
                      wind_speed, rel_dir, wind_dir_deg, start, end):
    row = {
        'scenario': scenario,
        'pair_id': pair_id,
        'seed': seed,
        'method': method,
        'wind_speed': wind_speed,
        'wind_dir_relative': rel_dir,
        'wind_dir_deg': wind_dir_deg,
        'start_x': start[0],
        'start_y': start[1],
        'start_z': start[2],
        'end_x': end[0],
        'end_y': end[1],
        'end_z': end[2],
    }
    for field in OUTPUT_FIELDS:
        if field not in row:
            row[field] = metrics.get(field, '')
    return row


def _append_row(path, row, write_header):
    with path.open('a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow({k: row.get(k, '') for k in OUTPUT_FIELDS})


def _trial_key(scenario, pair_id, seed, method, wind_speed, rel_dir):
    return (
        int(scenario),
        int(pair_id),
        int(seed),
        str(method),
        f"{float(wind_speed):.6g}",
        str(rel_dir),
    )


def _load_completed_keys(path):
    if not path.exists():
        return set()
    with path.open('r', newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        out = set()
        for row in reader:
            if not row:
                continue
            try:
                out.add(_trial_key(
                    row.get('scenario', 0),
                    row.get('pair_id', 0),
                    row.get('seed', 0),
                    row.get('method', ''),
                    row.get('wind_speed', 0.0),
                    row.get('wind_dir_relative', ''),
                ))
            except (TypeError, ValueError):
                continue
        return out


def run(args):
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    full_csv = out_dir / 'wind_risk_full.csv'
    if full_csv.exists() and not args.resume:
        full_csv.unlink()
    completed = _load_completed_keys(full_csv) if args.resume else set()

    windrisk_path = (Path(args.windrisk_model)
                     if args.windrisk_model
                     else Path(PlannerConfig.MODEL_DIR) / PlannerConfig.WINDRISK_MODEL_NAME)
    if ('wind_risk_adaptive' in args.methods and not windrisk_path.exists()
            and not args.allow_untrained_windrisk):
        raise FileNotFoundError(
            f"{windrisk_path} not found. Train with train_planner_windrisk.py "
            "or pass --allow-untrained-windrisk for smoke/debug only."
        )

    actors = _load_actor_cache(args.methods, windrisk_model_path=str(windrisk_path))

    first_write = not full_csv.exists() or full_csv.stat().st_size == 0
    total = len(completed)
    written = 0
    for scenario in args.scenarios:
        pairs = _sample_pairs(scenario, args.pairs,
                              seed=args.pair_seed + int(scenario))
        print(f"\n=== scenario {scenario}: pairs={len(pairs)} ===", flush=True)
        for pair_id, (start, end) in enumerate(pairs):
            rel_dirs = ['calm'] if args.speeds == [0.0] else args.rel_dirs
            for wind_speed in args.speeds:
                dirs_this_speed = ['calm'] if wind_speed == 0.0 else rel_dirs
                for rel_dir in dirs_this_speed:
                    wind_dir_deg = _wind_dir_for_pair(start, end, rel_dir)
                    for seed in args.seeds:
                        for method in args.methods:
                            key = _trial_key(
                                scenario, pair_id, seed, method,
                                wind_speed, rel_dir)
                            if key in completed:
                                continue
                            terrain = _make_terrain(scenario, wind_speed,
                                                    wind_dir_deg)
                            problem = UAVPathProblem(
                                terrain, np.asarray(start), np.asarray(end),
                                paper_mode=True)
                            t0 = time.perf_counter()
                            path, info = _run_method(
                                method, terrain, start, end, seed,
                                actors=actors)
                            elapsed = (time.perf_counter() - t0) * 1000
                            info = dict(info or {})
                            metrics = evaluate_with_executed_path(
                                path, terrain, problem,
                                elapsed_ms=elapsed, extra_info=info)
                            row = _row_from_metrics(
                                metrics, scenario, pair_id, seed, method,
                                wind_speed, rel_dir, wind_dir_deg, start, end)
                            _append_row(full_csv, row, first_write)
                            first_write = False
                            completed.add(key)
                            total += 1
                            written += 1
                            if args.max_new_rows and written >= args.max_new_rows:
                                print(f"\nSaved -> {full_csv} "
                                      f"({total} rows, +{written} new)")
                                return
            print(f"  pair[{pair_id}] done, rows={total}", flush=True)
    print(f"\nSaved -> {full_csv} ({total} rows, +{written} new)")


def parse_args():
    ap = argparse.ArgumentParser()
    default_output_dir = 'results/wind_risk_experiment'
    ap.add_argument('--output-dir', default=default_output_dir)
    ap.add_argument('--scenarios', type=int, nargs='+', default=[1, 2, 3, 4])
    ap.add_argument('--pairs', type=int, default=5)
    ap.add_argument('--pair-seed', type=int, default=2026)
    ap.add_argument('--seeds', type=int, nargs='+',
                    default=[42, 123, 456, 789, 1024])
    ap.add_argument('--speeds', type=float, nargs='+',
                    default=[0.0, 2.0, 4.0])
    ap.add_argument('--rel-dirs', nargs='+',
                    default=['tailwind', 'headwind', 'cross_left', 'cross_right'],
                    choices=['tailwind', 'headwind', 'cross_left', 'cross_right'])
    ap.add_argument('--methods', nargs='+', default=list(DEFAULT_METHODS))
    ap.add_argument('--windrisk-model', default='',
                    help='path to the 42D wind-risk actor; defaults to PlannerConfig.WINDRISK_MODEL_NAME')
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--max-new-rows', type=int, default=0,
                    help='optional cap for new rows written in this run')
    ap.add_argument('--allow-untrained-windrisk', action='store_true')
    ap.add_argument('--smoke', action='store_true')
    args = ap.parse_args()
    if args.smoke:
        if args.output_dir == default_output_dir:
            args.output_dir = 'results/wind_risk_smoke'
        args.scenarios = [3]
        args.pairs = 1
        args.seeds = [42]
        args.speeds = [0.0, 4.0]
        args.rel_dirs = ['cross_left']
        args.methods = [
            'wind_blind_event',
            'wind_aware_event',
            'wind_risk_adaptive',
            'wind_aware_periodic_h5',
        ]
    return args


if __name__ == '__main__':
    run(parse_args())
