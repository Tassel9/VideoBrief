"""
纯 RL 路径规划评估框架。

提供单路径评估、批量实验运行、统计汇总功能。
"""
import time
import numpy as np

from config import Config, PaperConfig
from utils.metrics import (
    attitude_smoothness_metrics,
    max_turn_angle,
    min_clearance,
    path_smoothness_score,
)


def _numeric_stats(series):
    values = series.dropna()
    if len(values) == 0:
        return {'mean': np.nan, 'std': np.nan, 'p95': np.nan}
    return {
        'mean': float(values.mean()),
        'std': float(values.std()),
        'p95': float(values.quantile(0.95)),
    }


def _resolve_outcome_flags(extra_info, success_by_path):
    arrived = bool(extra_info.get('arrived', success_by_path))
    collision = bool(extra_info.get('collision', False))
    timeout = bool(extra_info.get('timeout', False))
    failure_mode = extra_info.get('failure_mode')

    if arrived:
        collision = False
        timeout = False
        failure_mode = 'success'
    else:
        if failure_mode is None:
            if collision:
                failure_mode = 'collision'
            elif timeout:
                failure_mode = 'timeout'
            else:
                failure_mode = 'timeout'
                timeout = True
        elif failure_mode == 'collision':
            collision = True
            timeout = False
        elif failure_mode == 'timeout':
            timeout = True
            collision = False

    return arrived, collision, timeout, failure_mode


def _shared_eval_fields(path, elapsed_ms, extra_info, success_by_path):
    arrived, collision, timeout, failure_mode = _resolve_outcome_flags(
        extra_info, success_by_path)
    total_time_ms = float(extra_info.get('total_time_ms', extra_info.get('time_ms', elapsed_ms)))
    plan_time_ms = float(extra_info.get('plan_time_ms', total_time_ms))
    replan_time_ms = float(extra_info.get('replan_time_ms', 0.0))
    trigger_count = int(extra_info.get('trigger_count', 0))
    total_steps = int(extra_info.get('total_steps', max((len(path) - 1), 0) if path is not None else 0))
    replan_rate = extra_info.get('replan_rate')
    if replan_rate is None:
        replan_rate = trigger_count / max(total_steps, 1) if total_steps > 0 else 0.0

    return {
        'success': arrived,
        'arrived': arrived,
        'collision': collision,
        'timeout': timeout,
        'failure_mode': failure_mode,
        'time_ms': total_time_ms,
        'total_time_ms': total_time_ms,
        'plan_time_ms': plan_time_ms,
        'replan_time_ms': replan_time_ms,
        'total_steps': total_steps,
        'trigger_count': trigger_count,
        'replan_rate': float(replan_rate),
        'cruise_ratio': float(extra_info.get('cruise_ratio', 1.0)),
        'trigger_overhead_ms': float(extra_info.get('trigger_overhead_ms', 0.0)),
        'trigger_eval_count': int(extra_info.get('trigger_eval_count', 0)),
        'avg_trigger_overhead_ms': float(extra_info.get('avg_trigger_overhead_ms', 0.0)),
        'replan_success_count': int(extra_info.get('replan_success_count', 0)),
        'replan_fail_count': int(extra_info.get('replan_fail_count', 0)),
        # Phase B/D schema 透传 —— 风扰下 trigger 拆账（Distance 端动态/imminent/cooldown 恒 0）
        'static_trigger_count': int(extra_info.get('static_trigger_count', 0)),
        'dynamic_trigger_count': int(extra_info.get('dynamic_trigger_count', 0)),
        'imminent_guard_count': int(extra_info.get('imminent_guard_count', 0)),
        'wind_trigger_count': int(extra_info.get('wind_trigger_count', 0)),
        'cooldown_suppressed_count': int(extra_info.get('cooldown_suppressed_count', 0)),
        'emergency_climb_count': int(extra_info.get('emergency_climb_count', 0)),
        # Phase D schema 透传 —— 风元数据
        'wind_speed': float(extra_info.get('wind_speed', 0.0)),
        'wind_dir_deg': float(extra_info.get('wind_dir_deg', 0.0)),
        'wind_along_track': float(extra_info.get('wind_along_track', 0.0)),
        'wind_cross_track': float(extra_info.get('wind_cross_track', 0.0)),
        'cross_track_drift': float(extra_info.get('cross_track_drift', 0.0)),
        'ttc_trigger_slack_s_mean': float(extra_info.get('ttc_trigger_slack_s_mean', float('nan'))),
        'ttc_trigger_slack_s_min': float(extra_info.get('ttc_trigger_slack_s_min', float('nan'))),
        'replan_capped': bool(extra_info.get('replan_capped', False)),
        'wind_risk_score_mean': float(extra_info.get('wind_risk_score_mean', float('nan'))),
        'wind_risk_score_max': float(extra_info.get('wind_risk_score_max', float('nan'))),
        'adaptive_threshold_mean': float(extra_info.get('adaptive_threshold_mean', float('nan'))),
        'adaptive_threshold_max': float(extra_info.get('adaptive_threshold_max', float('nan'))),
        'initial_fallback_used': bool(extra_info.get('initial_fallback_used', False)),
        'initial_fallback_mode': str(extra_info.get('initial_fallback_mode', '')),
        'initial_plan_attempts': int(extra_info.get('initial_plan_attempts', 0)),
        'method': str(extra_info.get('method', '')),
    }


def evaluate_with_executed_path(path, terrain, problem, elapsed_ms=0.0,
                                extra_info=None):
    """Phase D：风扰实验专用评估器。

    与 evaluate_single_path 的区别：所有几何/安全指标
    （length / altitude_cost / max_turn / min_clearance / smoothness）
    都基于 `extra_info['executed_path']`（_step_kinematics 积分得到的真实
    轨迹），**不是**经过 LOS-prune + 平滑的 display_path。

    若 `extra_info` 不含 executed_path，回退到 evaluate_single_path（保持兼容）。
    旧静态实验 / utils.rl_eval.run_n_trials 默认仍走 evaluate_single_path，
    本函数只供 _wind_sensitivity.py 等风实验入口显式调用。
    """
    extra_info = extra_info or {}
    exec_path = extra_info.get('executed_path')
    if exec_path is None or len(exec_path) < 2:
        # 无 executed_path：回退（兼容静态实验/baselines）
        return evaluate_single_path(path, terrain, problem, elapsed_ms,
                                    extra_info=extra_info)

    obj, cv = problem.evaluate_path(exec_path,
                                    n_resample=PaperConfig.EVAL_RESAMPLE_N)
    success = bool(extra_info.get('arrived', False))
    result = _shared_eval_fields(exec_path, elapsed_ms, extra_info, success)
    result.update(attitude_smoothness_metrics(exec_path))
    result.update({
        'length': float(obj[0]),
        'altitude_cost': float(obj[1]),
        'cv': float(cv),
        'max_turn': float(max_turn_angle(exec_path)),
        'min_clearance': float(min_clearance(exec_path, terrain)),
        'smoothness': float(path_smoothness_score(exec_path)),
        'n_points': len(exec_path),
    })
    return result


def evaluate_single_path(path, terrain, problem, elapsed_ms=0.0, extra_info=None):
    """
    评估单条路径的全部指标。

    Args:
        path: (K, 3) ndarray | None
        terrain: Terrain 对象
        problem: UAVPathProblem (paper_mode=True)
        elapsed_ms: 推理耗时 (ms)
        extra_info: dict with optional trigger_count, cruise_ratio

    Returns:
        dict 包含所有指标
    """
    extra_info = extra_info or {}
    if path is None or len(path) < 2:
        result = _shared_eval_fields(None, elapsed_ms, extra_info, False)
        result.update({
            'length': np.nan,
            'altitude_cost': np.nan,
            'cv': np.nan,
            'max_turn': np.nan,
            'min_clearance': np.nan,
            'smoothness': np.nan,
            'yaw_rate_mean': np.nan,
            'pitch_rate_mean': np.nan,
            'yaw_accel_mean': np.nan,
            'pitch_accel_mean': np.nan,
            'n_points': 0,
        })
        return result

    obj, cv = problem.evaluate_path(path, n_resample=PaperConfig.EVAL_RESAMPLE_N)

    # 到达判定：优先使用 plan_fn 返回的 arrived 标志 (支持随机起终点)，
    # 否则回退到终点距离检查 (< 10m)。
    if 'arrived' in extra_info:
        success = bool(extra_info['arrived'])
    else:
        end_dist = np.linalg.norm(path[-1] - problem.end)
        success = end_dist < 10.0

    result = _shared_eval_fields(path, elapsed_ms, extra_info, success)
    result.update(attitude_smoothness_metrics(path))

    result.update({
        'length': float(obj[0]),
        'altitude_cost': float(obj[1]),
        'cv': float(cv),
        'max_turn': float(max_turn_angle(path)),
        'min_clearance': float(min_clearance(path, terrain)),
        'smoothness': float(path_smoothness_score(path)),
        'n_points': len(path),
    })
    return result


def run_n_trials(plan_fn, terrain, problem, n=100, seeds=None, verbose=False,
                 path_save_dir=None, use_executed_path=False):
    """
    对单个算法运行 N 次并收集结果。

    Args:
        plan_fn: callable(seed) → (path, elapsed_ms) 或 (path, info_dict)
        terrain: Terrain 对象
        problem: UAVPathProblem
        n: 试验次数
        seeds: 随机种子列表（默认 0..n-1）
        verbose: 是否打印进度
        path_save_dir: 若指定，保存每条成功路径为 .npy 文件
        use_executed_path: Phase D 风扰实验开关。True 时：
            - 评估调 evaluate_with_executed_path（基于 executed_path 算几何/安全）
            - 路径落盘为 path_NNNN_exec.npy + path_NNNN_disp.npy 双份
            False（默认）保持旧静态实验行为不变。
    """
    if seeds is None:
        seeds = list(range(n))

    if path_save_dir is not None:
        import os
        os.makedirs(path_save_dir, exist_ok=True)

    rows = []
    for i, seed in enumerate(seeds[:n]):
        ret = plan_fn(seed=seed)
        if isinstance(ret[1], dict):
            path, info = ret
            elapsed_ms = info.get('time_ms', 0.0)
            extra_info = info
        else:
            path, elapsed_ms = ret
            extra_info = {}
        if use_executed_path:
            result = evaluate_with_executed_path(
                path, terrain, problem, elapsed_ms, extra_info=extra_info)
        else:
            result = evaluate_single_path(
                path, terrain, problem, elapsed_ms, extra_info=extra_info)
        result['seed'] = seed
        result['trial'] = i

        if path_save_dir is not None and result['success']:
            import os
            if use_executed_path:
                exec_path = extra_info.get('executed_path')
                if exec_path is not None and len(exec_path) > 1:
                    fp_exec = os.path.join(path_save_dir, f"path_{i:04d}_exec.npy")
                    np.save(fp_exec, exec_path)
                    result['path_file_exec'] = fp_exec
                if path is not None and len(path) > 1:
                    fp_disp = os.path.join(path_save_dir, f"path_{i:04d}_disp.npy")
                    np.save(fp_disp, path)
                    result['path_file_disp'] = fp_disp
            elif path is not None:
                fpath = os.path.join(path_save_dir, f"path_{i:04d}.npy")
                np.save(fpath, path)
                result['path_file'] = fpath

        rows.append(result)

        if verbose and (i + 1) % 20 == 0:
            sr = np.mean([r['success'] for r in rows])
            print(f"    trial {i+1}/{n}, SR={sr:.0%}")

    import pandas as pd
    return pd.DataFrame(rows)


def summarize(df):
    """
    从 trial DataFrame 计算 mean±std 统计量。

    Returns:
        dict: {metric_name: {'mean': float, 'std': float}, ...}
    """
    stats = {}
    stats['SR'] = {
        'mean': df['success'].mean() * 100,
        'std': df['success'].std() * 100,
        'p95': np.nan,
    }
    stats['collision_rate'] = {
        'mean': df['collision'].mean() * 100,
        'std': df['collision'].std() * 100,
        'p95': np.nan,
    }
    stats['timeout_rate'] = {
        'mean': df['timeout'].mean() * 100,
        'std': df['timeout'].std() * 100,
        'p95': np.nan,
    }
    stats['failure_counts'] = {
        str(k): int(v) for k, v in df['failure_mode'].value_counts(dropna=False).items()
    }

    # 对成功路径计算质量指标
    ok = df[df['success']]
    for col in ['length', 'altitude_cost', 'max_turn', 'min_clearance',
                'smoothness', 'yaw_rate_mean', 'pitch_rate_mean',
                'yaw_accel_mean', 'pitch_accel_mean']:
        if len(ok) > 0:
            stats[col] = _numeric_stats(ok[col])
        else:
            stats[col] = {'mean': np.nan, 'std': np.nan, 'p95': np.nan}

    # 推理耗时、重规划和触发统计对全部 trial 统计（含失败）
    for col in ['time_ms', 'total_time_ms', 'plan_time_ms', 'replan_time_ms',
                'trigger_count', 'replan_rate', 'cruise_ratio']:
        stats[col] = _numeric_stats(df[col])

    # Phase D：trigger-cause 拆账 + 风元数据（旧静态实验 df 中可能不含这些列，
    # 用 getattr 风格的兼容判断）
    optional_cols = [
        'static_trigger_count', 'dynamic_trigger_count',
        'imminent_guard_count', 'wind_trigger_count',
        'cooldown_suppressed_count', 'emergency_climb_count',
        'wind_speed', 'wind_dir_deg',
        'wind_along_track', 'wind_cross_track',
        'cross_track_drift',
        'ttc_trigger_slack_s_mean', 'ttc_trigger_slack_s_min',
        'wind_risk_score_mean', 'wind_risk_score_max',
        'adaptive_threshold_mean', 'adaptive_threshold_max',
    ]
    for col in optional_cols:
        if col in df.columns:
            stats[col] = _numeric_stats(df[col])
    return stats


def format_stat(mean, std, decimals=1):
    """格式化 mean±std 字符串。"""
    if np.isnan(mean):
        return "—"
    if np.isnan(std) or std == 0:
        return f"{mean:.{decimals}f}"
    return f"{mean:.{decimals}f}±{std:.{decimals}f}"


def _format_stat_latex(mean, std, decimals=1):
    """格式化 mean±std 为 LaTeX 格式。"""
    if np.isnan(mean):
        return "---"
    if np.isnan(std) or std == 0:
        return f"{mean:.{decimals}f}"
    return f"{mean:.{decimals}f}$\\pm${std:.{decimals}f}"


def results_to_latex(all_results, scenario_ids, algorithm_names):
    """
    将结果转为 LaTeX 表格字符串。

    Args:
        all_results: dict[(scenario_id, alg_name)] → summarize() output
        scenario_ids: list of int
        algorithm_names: list of str

    Returns:
        str — LaTeX 表格
    """
    metric_cols = [
        ('SR', 'SR(\\%)', 1),
        ('length', '$L$(m)', 1),
        ('altitude_cost', '$H_{sum}$', 0),
        ('smoothness', 'Smooth', 4),
        ('yaw_accel_mean', 'YawAcc($^\\circ$)', 2),
        ('pitch_accel_mean', 'PitchAcc($^\\circ$)', 2),
        ('max_turn', 'MaxTurn($^\\circ$)', 1),
        ('min_clearance', 'MinClear(m)', 1),
        ('total_time_ms', 'Time(ms)', 1),
    ]

    lines = []
    header = "Method & Scenario & " + " & ".join(h for _, h, _ in metric_cols) + " \\\\"
    lines.append("\\begin{tabular}{ll" + "r" * len(metric_cols) + "}")
    lines.append("\\toprule")
    lines.append(header)
    lines.append("\\midrule")

    for alg in algorithm_names:
        for sid in scenario_ids:
            key = (sid, alg)
            if key not in all_results:
                continue
            s = all_results[key]
            cells = [alg, f"S{sid}"]
            for col, _, dec in metric_cols:
                cells.append(_format_stat_latex(s[col]['mean'], s[col]['std'], dec))
            lines.append(" & ".join(cells) + " \\\\")

    lines.append("\\bottomrule")
    lines.append("\\end{tabular}")
    return "\n".join(lines)
