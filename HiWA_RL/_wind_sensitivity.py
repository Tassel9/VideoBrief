"""Phase D: wind-sensitivity pilot + full sweep.

两档运行模式：

* ``--mode pilot`` （默认）：12-trial mini grid，用来筛 pair 与风向工作点，**不出论文结果**。
    自动从 calm-success pair 中挑横风夹角 60°~120° 的，跑 2 pair × 2 method × 3 wind × 1 seed。
    输出 long-format CSV + 控制台 summary，不接入 ``run_experiment_rl`` pair-level 聚合。

* ``--mode full``：等 pilot 通过后再放大。本文件预留参数化入口，正式 sweep 配置在调用处指定。

用法（pilot）::

    & E:\\anaconda3\\envs\\my_env\\python.exe _wind_sensitivity.py --mode pilot --scenario 3

输出列固定为：
    scenario, pair_id, seed, method, wind_speed, wind_dir_deg,
    wind_along_track, wind_cross_track,
    success, arrived, collision, trigger_count,
    static_trigger_count, dynamic_trigger_count,
    imminent_guard_count, cooldown_suppressed_count,
    replan_capped, cross_track_drift, length, min_clearance,
    failure_mode, time_ms.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import warnings

import numpy as np
import pandas as pd
import torch

warnings.filterwarnings('ignore')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from problem.terrain import (  # noqa: E402
    create_terrain_scenario_3,
    create_terrain_scenario_4,
    WindField,
)
from problem.uav_problem import UAVPathProblem  # noqa: E402
from rl.hierarchical_planner import HierarchicalPlanner  # noqa: E402
from utils.test_case_generator import load_test_cases  # noqa: E402
from utils.rl_eval import evaluate_with_executed_path  # noqa: E402

SCENARIO_BUILDERS = {
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}

METHOD_FNS = {
    'event_distance': 'plan_with_event_trigger',
    'event_ttc': 'plan_with_ttc_trigger',
}

OUTPUT_COLS = [
    'scenario', 'pair_id', 'seed', 'method',
    'wind_speed', 'wind_dir_deg', 'wind_along_track', 'wind_cross_track',
    'success', 'arrived', 'collision',
    'trigger_count', 'static_trigger_count', 'dynamic_trigger_count',
    'imminent_guard_count', 'cooldown_suppressed_count',
    'first_trigger_step',
    'replan_capped', 'cross_track_drift',
    'length', 'min_clearance', 'max_turn', 'smoothness', 'cv',
    'failure_mode', 'time_ms',
]


# ----------------------------------------------------------------------
# Auto pair selection
# ----------------------------------------------------------------------

def _heading_deg(start, end):
    """起终点连线在 xy 平面上的方位角 (deg, 0=+x, 逆时针)."""
    v = np.asarray(end) - np.asarray(start)
    return float(np.degrees(np.arctan2(v[1], v[0])))


def _angle_diff_deg(a, b):
    """两个方位角夹角，结果在 [0, 180]."""
    d = abs(a - b) % 360
    if d > 180:
        d = 360 - d
    return d


def _min_dist_to_dynamic(executed_path, terrain):
    """executed_path 上每点到所有动态威胁中心的最小距离（仅返回最小值）.

    用作 pair 选择的"动态交互"代理：若 < 阈值则认为该 pair 与动态威胁有真实
    遭遇，是后面看 trigger 差异的可比工作点。
    """
    threats = list(getattr(terrain, 'dynamic_threats', []))
    if not threats or executed_path is None or len(executed_path) < 2:
        return float('inf')
    best = float('inf')
    for thr in threats:
        c = np.asarray(thr.center, dtype=float)
        d = np.linalg.norm(executed_path - c[None, :], axis=1).min()
        if d < best:
            best = float(d)
    return best


def _probe_pair(scenario, pair, seed=42, noise_std=0.05,
                method='event_distance', wind_speed=0.0, wind_dir_deg=0.0,
                wind_aware=False):
    """轻量 probe：返回 (arrived, info, executed_path, terrain)."""
    builder = SCENARIO_BUILDERS[scenario]
    t = builder(freeze_dynamic=False)
    if wind_speed > 0:
        t.wind = WindField.constant(wind_speed, wind_dir_deg)
    hp = HierarchicalPlanner(t, wind_aware=wind_aware)
    start, end = pair
    np.random.seed(seed)
    torch.manual_seed(seed)
    fn = getattr(hp, METHOD_FNS[method])
    _, info = fn(noise_std=noise_std, start=start, end=end)
    return bool(info.get('arrived', False)), info, info.get('executed_path'), t


def _all_seeds_calm_ok(scenario, pair, seeds, noise_std=0.05):
    """v3: calm 下所有 seed 都必须成功，避免把"半生半死"工作点带进 pilot."""
    for sd in seeds:
        try:
            arrived, _, _, _ = _probe_pair(scenario, pair, seed=sd,
                                           noise_std=noise_std,
                                           method='event_distance',
                                           wind_speed=0.0)
        except Exception:
            arrived = False
        if not arrived:
            return False
    return True


def _paths_close(p_a, p_b, atol=1e-3):
    if p_a is None or p_b is None:
        return False
    if len(p_a) != len(p_b):
        return False
    return bool(np.allclose(np.asarray(p_a), np.asarray(p_b), atol=atol))


def _behavior_separation_probe(scenario, pair, seeds,
                               probe_wind_speed=2.0, wind_dir_deg=90.0,
                               noise_std=0.05,
                               max_replans_assumed=10):
    """v3: 在低风速下分别跑 Distance / TTC，要求至少一个 seed 上两方法行为分离.

    "行为分离"定义为以下任一不同：
        executed_path / first_trigger_step / trigger_count / failure_mode /
        replan_capped / min_clearance.

    同时执行"反静态饱和"过滤：若两方法在所有 seed 上都满足
    static_trigger_count == trigger_count == max_replans，则 reject —
    说明这个工作点被静态触发饱和占满，TTC 的动态分支没有差异化空间。
    """
    sep_witness = []
    saturated_seeds = 0
    for sd in seeds:
        try:
            _, info_d, _, t_d = _probe_pair(
                scenario, pair, seed=sd, noise_std=noise_std,
                method='event_distance',
                wind_speed=probe_wind_speed, wind_dir_deg=wind_dir_deg)
            _, info_t, _, _ = _probe_pair(
                scenario, pair, seed=sd, noise_std=noise_std,
                method='event_ttc',
                wind_speed=probe_wind_speed, wind_dir_deg=wind_dir_deg)
        except Exception as exc:
            return False, {'reason': f'probe_exc:{exc}'}

        # 静态饱和：两方法都把 static 触发次数顶满 max_replans
        d_sat = (info_d.get('static_trigger_count', 0)
                 == info_d.get('trigger_count', 0)
                 == max_replans_assumed)
        t_sat = (info_t.get('static_trigger_count', 0)
                 == info_t.get('trigger_count', 0)
                 == max_replans_assumed)
        if d_sat and t_sat:
            saturated_seeds += 1

        # 行为分离：六个维度任一不同
        diffs = {}
        if not _paths_close(info_d.get('executed_path'),
                            info_t.get('executed_path')):
            diffs['executed_path'] = True
        if info_d.get('first_trigger_step', -1) != \
                info_t.get('first_trigger_step', -1):
            diffs['first_trigger_step'] = (info_d.get('first_trigger_step'),
                                           info_t.get('first_trigger_step'))
        if info_d.get('trigger_count', 0) != info_t.get('trigger_count', 0):
            diffs['trigger_count'] = (info_d.get('trigger_count'),
                                      info_t.get('trigger_count'))
        if info_d.get('failure_mode') != info_t.get('failure_mode'):
            diffs['failure_mode'] = (info_d.get('failure_mode'),
                                     info_t.get('failure_mode'))
        if info_d.get('replan_capped') != info_t.get('replan_capped'):
            diffs['replan_capped'] = (info_d.get('replan_capped'),
                                      info_t.get('replan_capped'))
        if diffs:
            sep_witness.append({'seed': sd, 'diffs': list(diffs.keys())})

    if saturated_seeds == len(seeds):
        return False, {'reason': 'static_saturated_both', 'n_seeds': len(seeds)}
    if not sep_witness:
        return False, {'reason': 'no_behavior_separation',
                       'saturated_seeds': saturated_seeds}
    return True, {'witnesses': sep_witness,
                  'saturated_seeds': saturated_seeds}


def _calm_success_test(scenario, pair, seed=42, noise_std=0.05,
                       method='event_distance'):
    """legacy single-seed calm probe; pilot-v3 改用 _all_seeds_calm_ok."""
    arrived, _, _, _ = _probe_pair(scenario, pair, seed=seed,
                                   noise_std=noise_std,
                                   method=method, wind_speed=0.0)
    return arrived


def _dynamic_interaction_test(scenario, pair, seed=42, noise_std=0.05,
                              probe_wind_speed=2.0, wind_dir_deg=90.0,
                              dyn_dist_threshold=20.0):
    """legacy v2 probe; pilot-v3 改用 _behavior_separation_probe."""
    arrived, info, exec_path, terrain = _probe_pair(
        scenario, pair, seed=seed, noise_std=noise_std,
        method='event_ttc',
        wind_speed=probe_wind_speed, wind_dir_deg=wind_dir_deg)
    if not arrived:
        return False, {'reason': 'probe_fail', 'min_dyn_dist': float('inf')}
    dyn_trig = int(info.get('dynamic_trigger_count', 0))
    min_dyn_dist = _min_dist_to_dynamic(exec_path, terrain)
    has_interaction = (dyn_trig > 0) or (min_dyn_dist < dyn_dist_threshold)
    return has_interaction, {
        'reason': 'ok' if has_interaction else 'no_dynamic_interaction',
        'dyn_trig': dyn_trig,
        'min_dyn_dist': float(min_dyn_dist),
    }



def auto_select_crosswind_pairs(scenario, n_pairs=2, wind_dir_deg=90.0,
                                cross_low=30.0, cross_high=150.0,
                                seed=42, probe_wind_speed=2.0,
                                dyn_dist_threshold=40.0,
                                require_dynamic_interaction=True,
                                # v3 参数
                                use_v3_filter=True,
                                calm_seeds=(42, 123),
                                separation_seeds=(42, 123),
                                max_replans_assumed=10):
    """v3 pair 选择：

    Stage 1 (geometric, recall only):
        起终点航向与 ``wind_dir_deg`` 的夹角落入 ``[cross_low, cross_high]``
        的优先级更高，但 *不再* 作硬门槛 — 只是排序偏好。

    Stage 2 (all-seed calm stability):
        ``_all_seeds_calm_ok``：calm 下 ``calm_seeds`` 全部成功。

    Stage 3 (behavioral separation + anti-saturation):
        ``_behavior_separation_probe``：在 ``probe_wind_speed`` 下
        Distance/TTC 至少在一个 seed 上行为分离（执行路径 / 首触发步 /
        触发计数 / 失败模式 / replan_capped 任一不同），且不被静态触发饱和.

    若 ``use_v3_filter=False`` 则退回 v2（calm-success + dynamic-interaction）。
    """
    cases = load_test_cases()[scenario]
    candidates = []
    for pid, (s, e) in enumerate(cases):
        heading = _heading_deg(s, e)
        angle = _angle_diff_deg(heading, wind_dir_deg)
        candidates.append((pid, s, e, heading, angle))

    in_band = [c for c in candidates if cross_low <= c[4] <= cross_high]
    in_band.sort(key=lambda c: abs(c[4] - 90.0))
    out_band = [c for c in candidates if not (cross_low <= c[4] <= cross_high)]
    out_band.sort(key=lambda c: abs(c[4] - 90.0))
    ordered = in_band + out_band

    selected = []
    rejected = []
    for pid, s, e, heading, angle in ordered:
        if len(selected) >= n_pairs:
            break

        if use_v3_filter:
            # v3 stage 2: 全 seed calm
            if not _all_seeds_calm_ok(scenario, (s, e),
                                      seeds=list(calm_seeds)):
                rejected.append((pid, 'calm_any_seed_fail'))
                continue
            # v3 stage 3: 行为分离 + 反静态饱和
            try:
                sep_ok, sep_diag = _behavior_separation_probe(
                    scenario, (s, e),
                    seeds=list(separation_seeds),
                    probe_wind_speed=probe_wind_speed,
                    wind_dir_deg=wind_dir_deg,
                    max_replans_assumed=max_replans_assumed)
            except Exception as exc:
                sep_ok, sep_diag = False, {'reason': f'probe_exc:{exc}'}
            if not sep_ok:
                rejected.append((pid, sep_diag.get('reason', 'no_sep')))
                continue
            selected.append({'pair_id': pid, 'start': s, 'end': e,
                             'heading_deg': heading,
                             'cross_angle_deg': angle,
                             'probe_diag': sep_diag})
            continue

        # legacy v2 path
        try:
            calm_ok = _calm_success_test(scenario, (s, e), seed=seed,
                                         method='event_distance')
        except Exception:
            calm_ok = False
        if not calm_ok:
            rejected.append((pid, 'calm_fail'))
            continue
        if require_dynamic_interaction:
            try:
                dyn_ok, dyn_diag = _dynamic_interaction_test(
                    scenario, (s, e), seed=seed,
                    probe_wind_speed=probe_wind_speed,
                    wind_dir_deg=wind_dir_deg,
                    dyn_dist_threshold=dyn_dist_threshold)
            except Exception as exc:
                dyn_ok, dyn_diag = False, {'reason': f'probe_exc:{exc}'}
            if not dyn_ok:
                rejected.append((pid, dyn_diag.get('reason', 'no_dyn')))
                continue
        else:
            dyn_diag = {}
        selected.append({'pair_id': pid, 'start': s, 'end': e,
                         'heading_deg': heading, 'cross_angle_deg': angle,
                         'probe_diag': dyn_diag})

    if rejected:
        print(f"[pair-filter] rejected {len(rejected)} pairs: "
              f"{rejected[:8]}{' ...' if len(rejected) > 8 else ''}")
    return selected


# ----------------------------------------------------------------------
# Single-trial runner
# ----------------------------------------------------------------------

def run_trial(scenario, pair_id, start, end, seed, method,
              wind_speed, wind_dir_deg, noise_std=0.05, wind_aware=False):
    """跑一个 trial，返回 OUTPUT_COLS 一行 dict.

    评估口径直接复用 utils.rl_eval.evaluate_with_executed_path（基于
    executed_path），与主实验链路保持一致；不再手写 length/min_clearance.
    """
    builder = SCENARIO_BUILDERS[scenario]
    t = builder(freeze_dynamic=False)
    if wind_speed > 0:
        t.wind = WindField.constant(wind_speed, wind_dir_deg)
        if hasattr(t.wind, 'reset'):
            try:
                t.wind.reset(int(seed))
            except Exception:
                pass

    hp = HierarchicalPlanner(t, wind_aware=wind_aware)
    problem = UAVPathProblem(t, np.asarray(start), np.asarray(end), paper_mode=True)
    np.random.seed(seed)
    torch.manual_seed(seed)
    fn = getattr(hp, METHOD_FNS[method])
    t0 = time.perf_counter()
    path, info = fn(noise_std=noise_std, start=start, end=end)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    info = dict(info or {})
    info['method'] = method

    metrics = evaluate_with_executed_path(path, t, problem,
                                          elapsed_ms=elapsed_ms,
                                          extra_info=info)

    row = {
        'scenario': scenario,
        'pair_id': pair_id,
        'seed': int(seed),
        'method': method,
        'wind_speed': float(wind_speed),
        'wind_dir_deg': float(wind_dir_deg),
        'wind_along_track': float(info.get('wind_along_track', 0.0)),
        'wind_cross_track': float(info.get('wind_cross_track', 0.0)),
        'success': bool(metrics.get('success', False)),
        'arrived': bool(info.get('arrived', False)),
        'collision': bool(info.get('collision', False)),
        'trigger_count': int(info.get('trigger_count', 0)),
        'static_trigger_count': int(info.get('static_trigger_count', 0)),
        'dynamic_trigger_count': int(info.get('dynamic_trigger_count', 0)),
        'imminent_guard_count': int(info.get('imminent_guard_count', 0)),
        'cooldown_suppressed_count': int(info.get('cooldown_suppressed_count', 0)),
        'first_trigger_step': int(info.get('first_trigger_step', -1)),
        'replan_capped': bool(info.get('replan_capped', False)),
        'cross_track_drift': float(info.get('cross_track_drift', 0.0)),
        'length': float(metrics.get('length', float('nan'))),
        'min_clearance': float(metrics.get('min_clearance', float('nan'))),
        'max_turn': float(metrics.get('max_turn', float('nan'))),
        'smoothness': float(metrics.get('smoothness', float('nan'))),
        'cv': float(metrics.get('cv', float('nan'))),
        'failure_mode': str(info.get('failure_mode', 'unknown')),
        'time_ms': float(elapsed_ms),
    }
    return row


# ----------------------------------------------------------------------
# Pilot mode
# ----------------------------------------------------------------------

def run_pilot(scenario=3, n_pairs=2, n_seeds=1,
              wind_speeds=(0.0, 2.0, 3.0), wind_dir_deg=90.0,
              noise_std=0.05, out_dir='results/wind_pilot',
              probe_wind_speed=2.0, dyn_dist_threshold=40.0,
              calm_seeds=(42, 123), separation_seeds=(42, 123),
              use_v3_filter=True, wind_aware=False):
    """pilot-v3: 12-trial mini grid，准入 = 全 seed calm 成功 + 低风速行为分离.

    pair 选择走 v3 三段式：几何召回 → 全 seed calm → 行为分离 + 反静态饱和.
    """
    print(f"[pilot] scenario={scenario}, wind_dir={wind_dir_deg}, "
          f"speeds={wind_speeds}, n_pairs={n_pairs}, n_seeds={n_seeds}, "
          f"v3_filter={use_v3_filter}")
    pairs = auto_select_crosswind_pairs(
        scenario, n_pairs=n_pairs, wind_dir_deg=wind_dir_deg,
        probe_wind_speed=probe_wind_speed,
        dyn_dist_threshold=dyn_dist_threshold,
        require_dynamic_interaction=True,
        use_v3_filter=use_v3_filter,
        calm_seeds=calm_seeds,
        separation_seeds=separation_seeds)
    if len(pairs) < n_pairs:
        print(f"[pilot] WARN: 仅找到 {len(pairs)} 个可用 pair（calm+separation）")
    print("[pilot] selected pairs:")
    for p in pairs:
        diag = p.get('probe_diag', {})
        witness_summary = ''
        if 'witnesses' in diag:
            wits = diag['witnesses']
            keys = sorted({k for w in wits for k in w['diffs']})
            witness_summary = f" sep_dims={keys} sat_seeds={diag.get('saturated_seeds')}"
        else:
            witness_summary = (f" min_dyn_dist={diag.get('min_dyn_dist', float('inf')):.1f}m "
                               f"dyn_trig={diag.get('dyn_trig', 0)}")
        print(f"  pair_id={p['pair_id']} heading={p['heading_deg']:.1f}deg "
              f"cross_angle={p['cross_angle_deg']:.1f}deg{witness_summary}")

    seeds = [42, 123][:n_seeds] if n_seeds <= 2 else list(range(42, 42 + n_seeds))
    methods = ['event_distance', 'event_ttc']

    rows = []
    total = len(pairs) * len(methods) * len(wind_speeds) * len(seeds)
    i = 0
    for p in pairs:
        for method in methods:
            for ws in wind_speeds:
                for sd in seeds:
                    i += 1
                    print(f"  [{i}/{total}] pair={p['pair_id']} method={method} "
                          f"ws={ws} seed={sd}", end=' ')
                    row = run_trial(scenario, p['pair_id'],
                                    p['start'], p['end'],
                                    seed=sd, method=method,
                                    wind_speed=ws, wind_dir_deg=wind_dir_deg,
                                    noise_std=noise_std)
                    rows.append(row)
                    print(f"-> succ={row['success']} trig={row['trigger_count']} "
                          f"dyn={row['dynamic_trigger_count']} "
                          f"drift={row['cross_track_drift']:.2f} "
                          f"len={row['length']:.1f}")

    df = pd.DataFrame(rows, columns=OUTPUT_COLS)
    os.makedirs(out_dir, exist_ok=True)
    suffix = '_windaware' if wind_aware else ''
    csv_fp = os.path.join(out_dir,
                          f'pilot_s{scenario}_dir{int(wind_dir_deg)}{suffix}.csv')
    df.to_csv(csv_fp, index=False)
    print(f"\n[pilot] long-format CSV -> {csv_fp}")

    print_pilot_summary(df)
    return df


def _cross_method_separation(df, wind_speeds):
    """检查非零风速下 Distance 和 TTC 是否在 trigger 或 length 上有区别.

    返回 (passed, detail_dict).
    """
    nonzero_ws = [w for w in wind_speeds if w > 0]
    if not nonzero_ws or 'event_distance' not in set(df['method']) \
            or 'event_ttc' not in set(df['method']):
        return False, {'reason': 'missing_method_or_wind'}
    diffs = []
    for ws in nonzero_ws:
        a = df[(df['method'] == 'event_distance') & (df['wind_speed'] == ws)]
        b = df[(df['method'] == 'event_ttc') & (df['wind_speed'] == ws)]
        if len(a) == 0 or len(b) == 0:
            continue
        # 比较 trigger_count 和 length 任一字段是否分离
        trig_diff = abs(a['trigger_count'].mean() - b['trigger_count'].mean())
        len_diff = abs(a['length'].mean() - b['length'].mean()) \
            if not (a['length'].isna().all() or b['length'].isna().all()) else 0.0
        diffs.append({'ws': ws, 'trig_diff': float(trig_diff),
                      'len_diff': float(len_diff)})
    if not diffs:
        return False, {'reason': 'no_paired_data'}
    any_separation = any(d['trig_diff'] >= 1.0 or d['len_diff'] >= 5.0
                         for d in diffs)
    return any_separation, {'diffs': diffs}


def _early_death_check(df, calm_ratio_floor=0.4):
    """非零风速档 median executed length 不应低于 calm 的 calm_ratio_floor.

    避免 review gate 把"早死工作点"当成正常梯度处理。
    """
    if len(df) == 0:
        return False, {'reason': 'empty'}
    calm = df[df['wind_speed'] == 0.0]
    if len(calm) == 0 or calm['length'].isna().all():
        return False, {'reason': 'no_calm_baseline'}
    calm_med = float(calm['length'].median())
    if calm_med <= 0:
        return False, {'reason': 'calm_zero_length'}
    detail = []
    ok = True
    for ws in sorted(df['wind_speed'].unique()):
        if ws == 0.0:
            continue
        sub = df[df['wind_speed'] == ws]
        med = float(sub['length'].median()) if not sub['length'].isna().all() else 0.0
        ratio = med / calm_med
        detail.append({'ws': float(ws), 'len_med': med, 'ratio': round(ratio, 2)})
        if ratio < calm_ratio_floor:
            ok = False
    return ok, {'calm_med': calm_med, 'detail': detail,
                'floor': calm_ratio_floor}


def print_pilot_summary(df: pd.DataFrame) -> None:
    """打印控制台 summary：按 (method, wind_speed) 聚合关键指标。"""
    if len(df) == 0:
        print("[pilot] empty df, nothing to summarize")
        return
    agg = df.groupby(['method', 'wind_speed']).agg(
        n=('success', 'size'),
        succ_rate=('success', 'mean'),
        coll_rate=('collision', 'mean'),
        trig_mean=('trigger_count', 'mean'),
        static_mean=('static_trigger_count', 'mean'),
        dyn_mean=('dynamic_trigger_count', 'mean'),
        imm_mean=('imminent_guard_count', 'mean'),
        capped_rate=('replan_capped', 'mean'),
        drift_mean=('cross_track_drift', 'mean'),
        len_mean=('length', 'mean'),
        clr_mean=('min_clearance', 'mean'),
    ).round(3)
    print("\n[pilot] summary (group by method, wind_speed):")
    print(agg.to_string())

    print("\n[pilot] gate check:")
    wind_speeds = sorted(df['wind_speed'].unique())
    per_method_pass = {}
    for method in df['method'].unique():
        sub = df[df['method'] == method]
        sr_per_ws = sub.groupby('wind_speed')['success'].mean().to_dict()
        drift_per_ws = sub.groupby('wind_speed')['cross_track_drift'].mean().to_dict()
        dyn_per_ws = sub.groupby('wind_speed')['dynamic_trigger_count'].mean().to_dict()
        all_succ = all(v == 1.0 for v in sr_per_ws.values())
        all_fail = all(v == 0.0 for v in sr_per_ws.values())
        ws_sorted = sorted(drift_per_ws.keys())
        drifts_sorted = [drift_per_ws[w] for w in ws_sorted]
        dyns_sorted = [dyn_per_ws[w] for w in ws_sorted]
        drift_mono = all(drifts_sorted[i] <= drifts_sorted[i + 1] + 1e-6
                         for i in range(len(drifts_sorted) - 1))
        dyn_mono = all(dyns_sorted[i] <= dyns_sorted[i + 1] + 1e-6
                       for i in range(len(dyns_sorted) - 1))
        method_ok = (not all_succ) and (not all_fail) and drift_mono and dyn_mono
        per_method_pass[method] = method_ok
        print(f"  {method}: SR={sr_per_ws}, drift_monotone={drift_mono}, "
              f"dyn_monotone={dyn_mono} -> {'PASS' if method_ok else 'review'}")

    # 跨方法分离
    sep_ok, sep_detail = _cross_method_separation(df, wind_speeds)
    print(f"  cross_method_separation -> {'PASS' if sep_ok else 'review'} "
          f"({sep_detail})")

    # 早死检测
    early_ok, early_detail = _early_death_check(df)
    print(f"  early_death_filter -> {'PASS' if early_ok else 'review'} "
          f"({early_detail})")

    # 总体判定
    overall = all(per_method_pass.values()) and sep_ok and early_ok
    print(f"\n[pilot] OVERALL GATE -> {'PASS' if overall else 'REVIEW'}")


# ----------------------------------------------------------------------
# Full mode (placeholder)
# ----------------------------------------------------------------------

def run_full(scenario=3, n_pairs=5, n_seeds=3,
             wind_speeds=(0.0, 3.0, 5.0, 8.0), wind_dir_deg=90.0,
             noise_std=0.05, out_dir='results/wind_full'):
    """正式 sweep；按 pilot 通过后调用。结构与 pilot 相同，只是规模放大。"""
    print(f"[full] scenario={scenario}, wind_dir={wind_dir_deg}, "
          f"speeds={wind_speeds}, n_pairs={n_pairs}, n_seeds={n_seeds}")
    pairs = auto_select_crosswind_pairs(scenario, n_pairs=n_pairs,
                                        wind_dir_deg=wind_dir_deg)
    seeds = list(range(42, 42 + n_seeds))
    methods = ['event_distance', 'event_ttc']
    rows = []
    total = len(pairs) * len(methods) * len(wind_speeds) * len(seeds)
    i = 0
    for p in pairs:
        for method in methods:
            for ws in wind_speeds:
                for sd in seeds:
                    i += 1
                    print(f"  [{i}/{total}] pair={p['pair_id']} method={method} "
                          f"ws={ws} seed={sd}")
                    row = run_trial(scenario, p['pair_id'],
                                    p['start'], p['end'],
                                    seed=sd, method=method,
                                    wind_speed=ws, wind_dir_deg=wind_dir_deg,
                                    noise_std=noise_std)
                    rows.append(row)
    df = pd.DataFrame(rows, columns=OUTPUT_COLS)
    os.makedirs(out_dir, exist_ok=True)
    csv_fp = os.path.join(out_dir, f'full_s{scenario}_dir{int(wind_dir_deg)}.csv')
    df.to_csv(csv_fp, index=False)
    print(f"[full] long-format CSV -> {csv_fp}")
    return df


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['pilot', 'full'], default='pilot')
    parser.add_argument('--scenario', type=str, default='3',
                        help='场景号，逗号分隔可多选 (e.g. "3" / "3,4")')
    parser.add_argument('--n-pairs', type=int, default=2)
    parser.add_argument('--n-seeds', type=int, default=1)
    parser.add_argument('--wind-dir', type=float, default=90.0)
    parser.add_argument('--wind-speeds', type=str, default='0,2,3',
                        help='逗号分隔的风速列表 m/s')
    parser.add_argument('--noise-std', type=float, default=0.05)
    parser.add_argument('--out-dir', type=str, default=None)
    parser.add_argument('--wind-aware', action='store_true',
                        help='Use 39D wind-aware ASAC actor (planner_actor_windaware.pth)')
    args = parser.parse_args()

    speeds = tuple(float(x) for x in args.wind_speeds.split(',') if x.strip())
    scenarios = [int(x) for x in str(args.scenario).split(',') if x.strip()]

    for sc in scenarios:
        if sc not in SCENARIO_BUILDERS:
            raise ValueError(f'unsupported scenario={sc}')
        if args.mode == 'pilot':
            out_dir = args.out_dir or 'results/wind_pilot'
            run_pilot(scenario=sc, n_pairs=args.n_pairs,
                      n_seeds=args.n_seeds, wind_speeds=speeds,
                      wind_dir_deg=args.wind_dir, noise_std=args.noise_std,
                      out_dir=out_dir, wind_aware=args.wind_aware)
        else:
            out_dir = args.out_dir or 'results/wind_full'
            run_full(scenario=sc, n_pairs=args.n_pairs,
                     n_seeds=args.n_seeds, wind_speeds=speeds,
                     wind_dir_deg=args.wind_dir, noise_std=args.noise_std,
                     out_dir=out_dir)


if __name__ == '__main__':
    main()
