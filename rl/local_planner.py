"""
RL 局部规划器 —— 分层规划架构的桥梁模块 v2

功能：
  1. refine_path(): 接收 MOEA 粗路径（D+2 个航路点），
     对每段相邻航路点用 RL 段策略插入子节点，
     支持段间航向连续性 + RL 实际终点传递（阈值 3m）。
  2. 部分碰撞回退：保留碰撞前有效 RL 点，只对后半段线性插值。
  3. 后处理平滑：移动平均 + 碰撞安全检查。
  4. batch_refine(): 对整个 Pareto 前沿批量细化。
"""
import math
import numpy as np
from scipy.interpolate import CubicSpline

from rl.environment import UAVSegmentEnv
from rl.lightweight_policy import SegmentPolicy
from config import PlannerConfig

# 段间起点偏移阈值：RL 终点与 MOEA waypoint 偏差 < 此值时用 RL 终点
_SEG_START_THRESHOLD = 3.0


def refine_path(coarse_path, terrain, policy, step_size=2.0, max_steps=100, max_turn_angle=18.0):
    """
    对 MOEA 粗路径做段级 RL 细化。

    Parameters:
        coarse_path: (D+2, 3) MOEA 输出的航路点序列 [start, wp1, ..., wpD, end]
        terrain: Terrain 对象
        policy: 训练好的策略网络
        step_size: 固定物理步长（米）
        max_steps: 最大允许步数
        max_turn_angle: 最大转弯角（度）

    Returns:
        refined_path: (K, 3) 细化后的完整路径
        segment_info: list of dict
    """
    env = UAVSegmentEnv(terrain, step_size=step_size, max_steps=max_steps, max_turn_angle=max_turn_angle)
    refined_points = [coarse_path[0].copy()]
    segment_info = []
    prev_heading = None
    # 下一段的实际起点（可能是 RL 实际终点或 MOEA waypoint）
    next_seg_start = None
    # v4: 跟踪段边界索引，用于后续跨段平滑
    seg_boundary_indices = []

    for seg_idx in range(len(coarse_path) - 1):
        # E5: 下一段起点用 RL 实际终点（偏离 < 3m 时）
        if next_seg_start is not None:
            seg_start = next_seg_start
        else:
            seg_start = coarse_path[seg_idx]
        seg_end = coarse_path[seg_idx + 1]

        # 尝试 RL 细化
        method = 'rl'
        sub_path = _rl_refine_segment(env, policy, seg_start, seg_end, prev_heading)

        # 部分碰撞检查：找到第一个碰撞点，保留之前的有效点
        valid_path, has_collision = _partial_collision_check(sub_path, terrain)

        if valid_path is not None and len(valid_path) > 0:
            if has_collision:
                # 部分回退：保留碰撞前有效 RL 点 + 线性插值到 seg_end
                method = 'partial_fallback'
                last_valid = valid_path[-1]
                bridge = _linear_interpolation(last_valid, seg_end, max(2, int(
                    np.linalg.norm(seg_end - last_valid) / step_size)))
                sub_path = valid_path + bridge
                # 部分回退时从线性段末尾推算 heading
                prev_heading = _compute_heading_from_points(sub_path[-2], sub_path[-1])
                next_seg_start = None  # 回退到 MOEA waypoint
            else:
                # RL 完全成功
                sub_path = valid_path
                # 从 sub_path 末端推算 heading（解耦 env 内部状态，重试安全）
                if len(sub_path) >= 2:
                    prev_heading = _compute_heading_from_points(sub_path[-2], sub_path[-1])
                else:
                    prev_heading = _compute_heading_from_points(seg_start, sub_path[-1])
                # 从 sub_path 末端取位置
                rl_end_pos = sub_path[-1].copy() if isinstance(sub_path[-1], np.ndarray) else np.array(sub_path[-1])
                deviation = np.linalg.norm(rl_end_pos - seg_end)
                if deviation < _SEG_START_THRESHOLD:
                    next_seg_start = rl_end_pos
                else:
                    next_seg_start = None
        else:
            # 完全回退到线性插值
            method = 'fallback'
            seg_len = np.linalg.norm(seg_end - seg_start)
            n_interp = max(3, int(seg_len / step_size))
            sub_path = _linear_interpolation(seg_start, seg_end, n_interp)
            prev_heading = _compute_heading_from_points(sub_path[-2] if len(sub_path) >= 2
                                                        else seg_start, seg_end)
            next_seg_start = None

        # v4: 记录段边界索引（当前 refined_points 末尾即为段连接点）
        seg_boundary_indices.append(len(refined_points))

        # 添加子路径点
        for pt in sub_path:
            refined_points.append(pt if isinstance(pt, np.ndarray) else np.array(pt))

        # 段终点保证：确保最后一个点与 seg_end 接近
        last_pt = refined_points[-1]
        dist_to_end = np.linalg.norm(last_pt - seg_end)
        if dist_to_end > 1.5:
            refined_points.append(seg_end.copy())

        success = method == 'rl'
        segment_info.append({'success': success, 'method': method})

    # 确保终点
    final_end = coarse_path[-1]
    if np.linalg.norm(refined_points[-1] - final_end) > 0.5:
        refined_points.append(final_end.copy())

    refined_path = np.array(refined_points)

    # v4: 跨段 cubic 平滑——对每个段边界 ±3 点做局部 cubic 插值
    refined_path = _boundary_cubic_smooth(refined_path, seg_boundary_indices, terrain, radius=3)

    # 后处理平滑
    refined_path = _smooth_path(refined_path, terrain, window=5)

    return refined_path, segment_info


def _rl_refine_segment(env, policy, seg_start, seg_end, prev_heading=None, max_retries=3):
    """用 RL 策略对单段进行细化，失败时最多重试 max_retries 次（含航向扰动）"""
    try:
        best_path = None
        best_dist = float('inf')

        for attempt in range(max_retries):
            heading = prev_heading
            if attempt > 0 and heading is not None:
                yaw_perturb = (attempt * 15.0 if attempt % 2 == 1 else -attempt * 15.0)
                heading = (heading[0] + np.deg2rad(yaw_perturb), heading[1])

            state = env.reset(seg_start, seg_end, initial_heading=heading)
            done = False
            info = {}
            while not done:
                action = policy.get_action(state, noise_std=0.0)
                state, _, done, info = env.step(action)

            sub_path = env.get_sub_path()
            final_dist = np.linalg.norm(env.current_pos - seg_end)

            if final_dist < best_dist:
                best_dist = final_dist
                best_path = sub_path

            if info.get('reason') == 'success':
                break

        return best_path
    except Exception:
        return None


def _partial_collision_check(sub_path, terrain):
    """
    部分碰撞检查：返回碰撞前的有效点列表。
    Returns:
        (valid_points, has_collision)
        valid_points: list of (3,) 或 None（完全失败）
        has_collision: bool
    """
    if sub_path is None or len(sub_path) == 0:
        return None, True

    valid = []
    for pt in sub_path:
        p = np.asarray(pt)
        depth = terrain.get_collision_depth(p[0], p[1], p[2])
        if depth > 0:
            return valid if len(valid) > 0 else None, True
        valid.append(p)
    return valid, False


def _compute_heading_from_points(p1, p2):
    """从两个相邻点推算航向 (yaw, pitch)"""
    p1 = np.asarray(p1)
    p2 = np.asarray(p2)
    d = p2 - p1
    yaw = np.arctan2(d[1], d[0])
    xy_dist = np.sqrt(d[0]**2 + d[1]**2)
    pitch = np.arctan2(d[2], xy_dist + 1e-8)
    return (yaw, pitch)


def _linear_interpolation(seg_start, seg_end, sub_steps):
    """线性插值回退"""
    seg_start = np.asarray(seg_start)
    seg_end = np.asarray(seg_end)
    points = []
    for i in range(1, sub_steps + 1):
        t = i / (sub_steps + 1)
        pt = seg_start * (1 - t) + seg_end * t
        points.append(pt)
    return points


def _boundary_cubic_smooth(path, boundary_indices, terrain, radius=3):
    """
    v4: 对段边界 ±radius 点做 cubic 插值平滑，消除段拼接时的航向突变。
    只修改边界邻域内的点，首尾点不动。碰撞点恢复原位。
    """
    if len(path) < 5 or len(boundary_indices) == 0:
        return path

    smoothed = path.copy()

    for bi in boundary_indices:
        lo = max(1, bi - radius)
        hi = min(len(path) - 1, bi + radius + 1)
        if hi - lo < 4:  # cubic 至少需要 4 个控制点
            continue

        # 用边界邻域外的锚点 + 邻域端点做 cubic 拟合
        indices = np.arange(lo, hi)
        t = indices.astype(float)
        try:
            cs_x = CubicSpline(t, path[lo:hi, 0], bc_type='clamped')
            cs_y = CubicSpline(t, path[lo:hi, 1], bc_type='clamped')
            cs_z = CubicSpline(t, path[lo:hi, 2], bc_type='clamped')
            for idx in indices[1:-1]:  # 不动邻域端点
                new_pt = np.array([cs_x(idx), cs_y(idx), cs_z(idx)])
                # 碰撞安全检查
                depth = terrain.get_collision_depth(new_pt[0], new_pt[1], new_pt[2])
                if depth <= 0:
                    smoothed[idx] = new_pt
        except Exception:
            continue  # cubic 拟合失败则跳过该边界

    return smoothed


def _smooth_path(path, terrain, window=5):
    """
    移动平均后处理平滑。首尾点保持不动。
    平滑后重新检查碰撞，碰撞点恢复原位。
    """
    if len(path) <= window:
        return path

    smoothed = path.copy()
    half_w = window // 2

    for i in range(1, len(path) - 1):
        lo = max(1, i - half_w)
        hi = min(len(path) - 1, i + half_w + 1)
        smoothed[i] = np.mean(path[lo:hi], axis=0)

    # 碰撞安全检查：碰撞点恢复原位
    for i in range(1, len(smoothed) - 1):
        depth = terrain.get_collision_depth(smoothed[i, 0], smoothed[i, 1], smoothed[i, 2])
        if depth > 0:
            smoothed[i] = path[i]

    return smoothed


def batch_refine(pareto_pop, pareto_obj, problem, terrain, policy,
                 step_size=2.0, max_steps=100, max_turn_angle=18.0,
                 n_resample=50, refine_feasible=False,
                 gate_max_turn=80.0, gate_min_clearance_factor=3.0):
    """
    对整个 Pareto 前沿批量细化，逐解 CDP 比较决定是否替换。

    Parameters:
        refine_feasible: 是否对可行解也尝试 RL 细化（默认 False 跳过）。
                         设为 True 可做消融实验，但会增加运行时间。

    Returns:
        final_paths:           N 条路径（coarse/refined 混合）
        final_obj:             对应的目标值 (N, M)
        coarse_paths_aligned:  每条路径对应的原始 coarse 路径
        segment_infos_aligned: 每条路径对应的段信息（coarse 来源的为空列表）
        selected_origins:      来源标记 ('coarse' 或 'refined')
        refine_stats:          细化统计 dict
    """
    from utils.moo_utils import constraint_domination
    from utils.metrics import max_turn_angle as calc_max_turn_angle
    from utils.metrics import min_clearance as calc_min_clearance

    N = pareto_pop.shape[0]
    M = pareto_obj.shape[1]

    final_paths = []
    final_obj = np.zeros((N, M))
    coarse_paths_aligned = []
    segment_infos_aligned = []
    selected_origins = []

    skipped_feasible = 0
    attempted_refine = 0
    n_improved = 0
    feasible_attempted = 0
    feasible_improved = 0
    total_segs = 0
    rl_success_segs = 0
    gate_rejected = 0  # v4: 被质量门控拒绝的计数 (汇总)
    # v5: 诊断计数器 —— 分拆拒绝原因 + ε-支配强制接纳通道
    gate_turn_rejected = 0
    gate_clearance_rejected = 0
    gate_cv_rejected = 0
    domination_fail = 0
    n_forced_accept = 0
    per_solution_log = []

    # v5: 软化门控阈值（覆盖旧的 gate_max_turn / gate_min_clearance_factor）
    soft_clearance_factor = 1.2          # safety_height * 1.2 即可通过
    soft_turn_slack = 5.0                # refined max_turn < coarse max_turn + 5° 即可
    soft_turn_absolute = 40.0            # 或绝对平滑 < 40°
    eps_f = 1.03                         # ε-支配：双目标同 ≤ 1.03×
    eps_turn_gain = 10.0                 # 且 max_turn 至少改善 10°

    for i in range(N):
        coarse_wp = problem.decode(pareto_pop[i])          # 12 航点
        coarse_path = problem.get_trajectory(coarse_wp)     # B-spline 轨迹
        c_obj, c_cv = problem.evaluate_path(coarse_path, n_resample=n_resample)

        is_feasible = c_cv <= 0

        if is_feasible and not refine_feasible:
            # 可行解：跳过 RL 细化
            final_paths.append(coarse_path)
            final_obj[i] = c_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append([])
            selected_origins.append('coarse')
            skipped_feasible += 1
            continue

        # 尝试 RL 细化（用原始航点做段级导航）
        attempted_refine += 1
        if is_feasible:
            feasible_attempted += 1
        rpath, seg_info = refine_path(
            coarse_wp, terrain, policy,
            step_size=step_size, max_steps=max_steps, max_turn_angle=max_turn_angle,
        )
        r_obj, r_cv = problem.evaluate_path(rpath, n_resample=n_resample)

        total_segs += len(seg_info)
        rl_success_segs += sum(s['success'] for s in seg_info)

        # v5: 动力学指标（诊断用）
        c_turn = calc_max_turn_angle(coarse_path)
        r_turn = calc_max_turn_angle(rpath)
        c_clear = calc_min_clearance(coarse_path, terrain)
        r_clear = calc_min_clearance(rpath, terrain)

        # v5: 软化门控（拒绝闸）
        clearance_ok = r_clear > terrain.safety_height * soft_clearance_factor
        turn_ok = (r_turn < c_turn + soft_turn_slack) or (r_turn < soft_turn_absolute)
        cv_ok = r_cv <= c_cv + 1e-6

        def _accept_coarse():
            final_paths.append(coarse_path)
            final_obj[i] = c_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append([])
            selected_origins.append('coarse')

        def _accept_refined(tag):
            final_paths.append(rpath)
            final_obj[i] = r_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append(seg_info)
            selected_origins.append(tag)

        reason = None
        if not clearance_ok:
            gate_clearance_rejected += 1
            gate_rejected += 1
            reason = 'gate_clearance'
            _accept_coarse()
        elif not turn_ok:
            gate_turn_rejected += 1
            gate_rejected += 1
            reason = 'gate_turn'
            _accept_coarse()
        elif not cv_ok:
            gate_cv_rejected += 1
            gate_rejected += 1
            reason = 'gate_cv'
            _accept_coarse()
        elif constraint_domination(r_obj, r_cv, c_obj, c_cv):
            n_improved += 1
            if is_feasible:
                feasible_improved += 1
            reason = 'cdp_accept'
            _accept_refined('refined')
        else:
            # ε-支配强制接纳：双目标同 ≤ 1.03× 且 max_turn 至少改善 10°
            f_ok = bool(np.all(r_obj <= c_obj * eps_f))
            turn_gain_ok = (c_turn - r_turn) > eps_turn_gain
            if f_ok and turn_gain_ok:
                n_forced_accept += 1
                reason = 'eps_accept'
                _accept_refined('refined_eps')
            else:
                domination_fail += 1
                reason = 'domination_fail'
                _accept_coarse()

        per_solution_log.append({
            'i': i, 'reason': reason,
            'c_obj': c_obj.tolist(), 'r_obj': r_obj.tolist(),
            'c_cv': float(c_cv), 'r_cv': float(r_cv),
            'c_turn': float(c_turn), 'r_turn': float(r_turn),
            'c_clear': float(c_clear), 'r_clear': float(r_clear),
        })

    refine_stats = {
        'total_paths': N,
        'skipped_feasible': skipped_feasible,
        'attempted_refine': attempted_refine,
        'n_improved': n_improved,
        'n_forced_accept': n_forced_accept,                # v5
        'feasible_attempted': feasible_attempted,
        'feasible_improved': feasible_improved,
        'total_segs': total_segs,
        'rl_success_segs': rl_success_segs,
        'gate_rejected': gate_rejected,
        'gate_turn_rejected': gate_turn_rejected,          # v5
        'gate_clearance_rejected': gate_clearance_rejected,  # v5
        'gate_cv_rejected': gate_cv_rejected,              # v5
        'domination_fail': domination_fail,                # v5
        'per_solution_log': per_solution_log,              # v5
    }

    return final_paths, final_obj, coarse_paths_aligned, segment_infos_aligned, selected_origins, refine_stats


# =====================================================================
# v2: WaypointPlannerEnv + planner_actor (37D/30m)
# =====================================================================

def refine_path_v2(coarse_path, terrain, actor, max_steps_factor=2.5):
    """
    用 WaypointPlannerEnv + planner_actor 对 MOEA 粗路径做段级 RL 细化。

    与 refine_path() 的关键区别:
      - 底层环境: WaypointPlannerEnv (37D, step=30m) 替代 UAVSegmentEnv (10D, step=2m)
      - 策略网络: ASACActor (planner_actor.pth) 替代 SegmentPolicy
      - 动态 max_steps: max(5, ceil(factor × seg_dist / step_size)), 防止短段绕路
      - 后处理: _los_prune + _resample_uniform 替代 cubic_smooth + moving_avg

    Parameters:
        coarse_path: (D+2, 3) MOEA 输出的航路点序列 [start, wp1, ..., wpD, end]
        terrain: Terrain 对象
        actor: 训练好的 ASACActor (需有 get_action 方法)
        max_steps_factor: 动态步数系数 (默认 2.5)

    Returns:
        refined_path: (K, 3) 细化后的完整路径
        segment_info: list of dict
    """
    from rl.hierarchical_planner import _create_env, _resample_uniform, _clean_path

    step_size = PlannerConfig.STEP_SIZE  # 30m
    arrive_radius = PlannerConfig.ARRIVE_RADIUS  # 10m

    refined_points = [coarse_path[0].copy()]
    segment_info = []
    next_seg_start = None

    for seg_idx in range(len(coarse_path) - 1):
        if next_seg_start is not None:
            seg_start = next_seg_start
        else:
            seg_start = coarse_path[seg_idx]
        seg_end = coarse_path[seg_idx + 1]
        seg_dist = float(np.linalg.norm(seg_end - seg_start))

        # 动态 max_steps: 防止短段绕路 (P0 发现 S1 Seg9: 74m→858m)
        dyn_max_steps = max(5, math.ceil(max_steps_factor * seg_dist / step_size))

        env = _create_env(terrain, max_steps=dyn_max_steps,
                          start=tuple(seg_start), end=tuple(seg_end))
        state = env.reset()
        done = False
        info = {}
        while not done:
            action = actor.get_action(state, noise_std=0.0)
            state, _, done, info = env.step(action)

        arrived = info.get('arrived', False)
        collision = info.get('collision', False)

        if arrived:
            sub_path = env.get_full_path()  # (K, 3)
            # 截断终点后多余点
            sub_path = _clean_path(sub_path, seg_end, arrive_radius)
            method = 'rl'
            # 段间起点传递
            rl_end_pos = sub_path[-1].copy()
            deviation = float(np.linalg.norm(rl_end_pos - seg_end))
            next_seg_start = rl_end_pos if deviation < _SEG_START_THRESHOLD else None
        else:
            # collision / timeout → 线性插值回退
            method = 'fallback'
            n_interp = max(3, int(seg_dist / step_size))
            sub_path = np.array(
                _linear_interpolation(seg_start, seg_end, n_interp))
            next_seg_start = None

        # 拼接 (跳过第一个点, 避免与上一段末尾重复)
        refined_points.extend(sub_path[1:].tolist() if isinstance(sub_path, np.ndarray)
                              else sub_path[1:])

        segment_info.append({
            'success': arrived,
            'method': method,
            'seg_dist': seg_dist,
            'steps': env.step_count,
            'collision': collision,
            'dyn_max_steps': dyn_max_steps,
        })

    # 确保终点
    final_end = coarse_path[-1]
    refined_arr = np.array(refined_points)
    if np.linalg.norm(refined_arr[-1] - final_end) > 0.5:
        refined_arr = np.vstack([refined_arr, final_end.copy()])

    # 后处理: 视线拉直 + 等距重采样 (含 MA 平滑 + pitch 约束 + 碰撞复检)
    refined_arr = _los_prune_v2(refined_arr, terrain)
    refined_arr = _resample_uniform(refined_arr, spacing=2.0, terrain=terrain)

    return refined_arr, segment_info


def _segment_collision_check(terrain, p1, p2, step=1.0):
    """线段碰撞检测: 地形 + NFZ."""
    d = np.linalg.norm(p2 - p1)
    if d < 1e-8:
        return terrain.is_collision(p1[0], p1[1], p1[2])
    n = max(int(np.ceil(d / step)), 2)
    for i in range(n + 1):
        t = i / n
        pt = p1 + t * (p2 - p1)
        if terrain.is_collision(pt[0], pt[1], pt[2]):
            return True
        for nfz in getattr(terrain, 'no_fly_zones', []):
            if nfz.violation(pt) > 0:
                return True
    return False


def _los_prune_v2(path, terrain, step=1.0):
    """贪心视线拉直: 跳过无碰撞的中间路径点 (RRT*/PRM 标准后处理)."""
    path = np.array(path, dtype=float)
    if len(path) < 3:
        return path
    pruned = [path[0]]
    i = 0
    while i < len(path) - 1:
        best_j = i + 1
        for j in range(len(path) - 1, i + 1, -1):
            if not _segment_collision_check(terrain, path[i], path[j], step=step):
                best_j = j
                break
        pruned.append(path[best_j])
        i = best_j
    return np.array(pruned)


def batch_refine_v2(pareto_pop, pareto_obj, problem, terrain, actor,
                    n_resample=50, refine_feasible=False,
                    gate_max_turn=80.0, gate_min_clearance_factor=3.0,
                    max_steps_factor=2.5, **_kwargs):
    """
    v2 批量细化: 使用 refine_path_v2 (WaypointPlannerEnv + planner_actor).

    签名与 batch_refine() 返回值完全一致, 可直接替换.
    多余的 step_size/max_steps/max_turn_angle 关键字参数通过 **_kwargs 静默吸收.

    Returns:
        final_paths, final_obj, coarse_paths_aligned,
        segment_infos_aligned, selected_origins, refine_stats
    """
    from utils.moo_utils import constraint_domination
    from utils.metrics import max_turn_angle as calc_max_turn_angle
    from utils.metrics import min_clearance as calc_min_clearance

    N = pareto_pop.shape[0]
    M = pareto_obj.shape[1]

    final_paths = []
    final_obj = np.zeros((N, M))
    coarse_paths_aligned = []
    segment_infos_aligned = []
    selected_origins = []

    skipped_feasible = 0
    attempted_refine = 0
    n_improved = 0
    feasible_attempted = 0
    feasible_improved = 0
    total_segs = 0
    rl_success_segs = 0
    gate_rejected = 0
    gate_turn_rejected = 0
    gate_clearance_rejected = 0
    gate_cv_rejected = 0
    domination_fail = 0
    n_forced_accept = 0
    per_solution_log = []

    # v5: 软化门控阈值（与 batch_refine v1 保持一致）
    soft_clearance_factor = 1.2
    soft_turn_slack = 5.0
    soft_turn_absolute = 40.0
    eps_f = 1.03
    eps_turn_gain = 10.0

    for i in range(N):
        coarse_wp = problem.decode(pareto_pop[i])           # (D+2, 3)
        coarse_path = problem.get_trajectory(coarse_wp)     # B-spline 轨迹
        c_obj, c_cv = problem.evaluate_path(coarse_path, n_resample=n_resample)

        is_feasible = c_cv <= 0

        if is_feasible and not refine_feasible:
            final_paths.append(coarse_path)
            final_obj[i] = c_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append([])
            selected_origins.append('coarse')
            skipped_feasible += 1
            continue

        attempted_refine += 1
        if is_feasible:
            feasible_attempted += 1

        rpath, seg_info = refine_path_v2(
            coarse_wp, terrain, actor, max_steps_factor=max_steps_factor)
        r_obj, r_cv = problem.evaluate_path(rpath, n_resample=n_resample)

        total_segs += len(seg_info)
        rl_success_segs += sum(s['success'] for s in seg_info)

        # v5: 动力学指标
        c_turn = calc_max_turn_angle(coarse_path)
        r_turn = calc_max_turn_angle(rpath)
        c_clear = calc_min_clearance(coarse_path, terrain)
        r_clear = calc_min_clearance(rpath, terrain)

        # v5: 软化门控（拒绝闸）
        clearance_ok = r_clear > terrain.safety_height * soft_clearance_factor
        turn_ok = (r_turn < c_turn + soft_turn_slack) or (r_turn < soft_turn_absolute)
        cv_ok = r_cv <= c_cv + 1e-6

        def _accept_coarse():
            final_paths.append(coarse_path)
            final_obj[i] = c_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append([])
            selected_origins.append('coarse')

        def _accept_refined(tag):
            final_paths.append(rpath)
            final_obj[i] = r_obj
            coarse_paths_aligned.append(coarse_path.copy())
            segment_infos_aligned.append(seg_info)
            selected_origins.append(tag)

        reason = None
        if not clearance_ok:
            gate_clearance_rejected += 1
            gate_rejected += 1
            reason = 'gate_clearance'
            _accept_coarse()
        elif not turn_ok:
            gate_turn_rejected += 1
            gate_rejected += 1
            reason = 'gate_turn'
            _accept_coarse()
        elif not cv_ok:
            gate_cv_rejected += 1
            gate_rejected += 1
            reason = 'gate_cv'
            _accept_coarse()
        elif constraint_domination(r_obj, r_cv, c_obj, c_cv):
            n_improved += 1
            if is_feasible:
                feasible_improved += 1
            reason = 'cdp_accept'
            _accept_refined('refined')
        else:
            f_ok = bool(np.all(r_obj <= c_obj * eps_f))
            turn_gain_ok = (c_turn - r_turn) > eps_turn_gain
            if f_ok and turn_gain_ok:
                n_forced_accept += 1
                reason = 'eps_accept'
                _accept_refined('refined_eps')
            else:
                domination_fail += 1
                reason = 'domination_fail'
                _accept_coarse()

        per_solution_log.append({
            'i': i, 'reason': reason,
            'c_obj': c_obj.tolist(), 'r_obj': r_obj.tolist(),
            'c_cv': float(c_cv), 'r_cv': float(r_cv),
            'c_turn': float(c_turn), 'r_turn': float(r_turn),
            'c_clear': float(c_clear), 'r_clear': float(r_clear),
        })

    refine_stats = {
        'total_paths': N,
        'skipped_feasible': skipped_feasible,
        'attempted_refine': attempted_refine,
        'n_improved': n_improved,
        'n_forced_accept': n_forced_accept,
        'feasible_attempted': feasible_attempted,
        'feasible_improved': feasible_improved,
        'total_segs': total_segs,
        'rl_success_segs': rl_success_segs,
        'gate_rejected': gate_rejected,
        'gate_turn_rejected': gate_turn_rejected,
        'gate_clearance_rejected': gate_clearance_rejected,
        'gate_cv_rejected': gate_cv_rejected,
        'domination_fail': domination_fail,
        'per_solution_log': per_solution_log,
    }

    return final_paths, final_obj, coarse_paths_aligned, segment_infos_aligned, selected_origins, refine_stats
