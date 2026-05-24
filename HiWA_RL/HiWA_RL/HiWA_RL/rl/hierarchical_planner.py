"""
分层规划器 — Waypoint Planner + 可选 Navigator 细化。

用法:
    planner = HierarchicalPlanner(terrain, scenario_id=1)
    path = planner.plan_single()                        # 单条路径
    paths, objs = planner.plan_multi(n_paths=50)        # Pareto 前沿
    paths, objs = planner.plan_with_refinement(n_paths=50)  # + Navigator
"""
import os
import time
import numpy as np

try:
    import torch
    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False

from config import PlannerConfig, Config
from rl.waypoint_planner_env import WaypointPlannerEnv
from rl.train_planner import load_planner


def _cast_rays(pos, yaw, terrain, n_rays=4, max_dist=60.0, step=2.0):
    """
    从 pos 向 n_rays 个方向水平投射射线，返回各方向最近碰撞距离。

    方向: forward, left, right, back（相对于 yaw）。
    """
    angles = [yaw, yaw + np.pi / 2, yaw - np.pi / 2, yaw + np.pi]
    dists = np.full(n_rays, max_dist)

    for i, ang in enumerate(angles):
        dx = np.cos(ang) * step
        dy = np.sin(ang) * step
        x, y, z = pos[0], pos[1], pos[2]
        d = 0.0
        while d < max_dist:
            x += dx
            y += dy
            d += step
            if terrain.is_collision(x, y, z):
                dists[i] = d
                break
    return dists


# ---------------------------------------------------------------------------
# Phase B 共享执行积分器（_step_kinematics）
# ---------------------------------------------------------------------------
def _step_kinematics(pos, target_wp, wind_vec, dt, cruise_speed_exec, alpha_wind=1.0):
    """单步执行动力学（**两个 planner + Planner-Only 必须调用此 helper**）。

    物理语义（强制定义，B0）：
      - "30 m 步长" 是 **air-relative commanded displacement**。
        v_cmd 永远基于规划方向 × cruise_speed_exec，**不受风影响**。
      - 风只改变 ground-frame displacement：
            p_{t+1} = p_t + v_cmd*dt + alpha_w * v_wind * dt
      - 当 ||target_wp - pos|| < cruise_speed_exec * dt 时，把 v_cmd 截断到刚好命中
        target_wp（避免 overshoot 跨过 capture_radius 后还瞬移）。
      - alpha_wind 是耦合系数（默认 1.0，调试可降低）。

    Args:
        pos:               np.ndarray(3,) 当前位置
        target_wp:         np.ndarray(3,) 当前 target waypoint
        wind_vec:          np.ndarray(3,) v_wind（z=0）；零风传 np.zeros(3)
        dt:                物理时间步长（秒）
        cruise_speed_exec: 巡航速度 m/s（默认对应 STEP_SIZE=30m / 3s = 10 m/s）
        alpha_wind:        风耦合系数

    Returns:
        (p_next, v_cmd) — p_next: 下一时刻位置；v_cmd: 本步指令空速向量（用于 TTC 投影）
    """
    pos = np.asarray(pos, dtype=float)
    target_wp = np.asarray(target_wp, dtype=float)
    wind_vec = np.asarray(wind_vec, dtype=float)

    diff = target_wp - pos
    dist = float(np.linalg.norm(diff))
    if dist < 1e-9:
        v_cmd = np.zeros(3, dtype=float)
    else:
        # 单步空速指令；若 dt*cruise > dist，截断到刚好命中 target
        max_step = cruise_speed_exec * dt
        speed = min(cruise_speed_exec, dist / dt) if dt > 0 else 0.0
        v_cmd = (diff / dist) * speed

    p_next = pos + v_cmd * dt + alpha_wind * wind_vec * dt
    return p_next, v_cmd


def _point_to_polyline_dist(pt, polyline):
    """点到折线（参考走廊）的最近距离（XY 平面，z 忽略）。"""
    pt = np.asarray(pt, dtype=float)[:2]
    if polyline is None or len(polyline) < 2:
        return 0.0
    poly = np.asarray(polyline, dtype=float)[:, :2]
    best = np.inf
    for i in range(len(poly) - 1):
        a, b = poly[i], poly[i + 1]
        ab = b - a
        denom = float(np.dot(ab, ab))
        if denom < 1e-12:
            d = float(np.linalg.norm(pt - a))
        else:
            t = float(np.clip(np.dot(pt - a, ab) / denom, 0.0, 1.0))
            d = float(np.linalg.norm(pt - (a + t * ab)))
        if d < best:
            best = d
    return float(best)


def _predicted_threat_center(thr, dt):
    if getattr(thr, 'frozen', False) or dt <= 0.0:
        return np.asarray(thr.center, dtype=float)
    center = np.asarray(thr.center, dtype=float) + np.asarray(thr.velocity, dtype=float) * dt
    velocity = np.asarray(thr.velocity, dtype=float).copy()
    for i, (lo, hi) in enumerate(getattr(thr, 'bounds', [])):
        if center[i] < lo or center[i] > hi:
            velocity[i] *= -1
            center[i] = np.clip(center[i], lo, hi)
    return center


def _position_in_collision(terrain, pos, dynamic_dt=0.0):
    pos = np.asarray(pos, dtype=float)
    x, y, z = pos
    terrain_h = terrain.get_height(x, y)
    if z < terrain_h + getattr(terrain, 'safety_height', 0.0):
        return True
    uav_margin = 2.0 + float(getattr(terrain, 'uav_radius', 0.0))
    for b in getattr(terrain, 'buildings', []):
        if b.is_inside(x, y, z, margin=uav_margin):
            return True
    for sb in getattr(terrain, 'skybridges', []):
        if sb.is_inside(x, y, z, margin=uav_margin):
            return True
    for nfz in getattr(terrain, 'no_fly_zones', []):
        if nfz.violation(pos) > 0:
            return True
    for thr in getattr(terrain, 'dynamic_threats', []):
        center = _predicted_threat_center(thr, dynamic_dt)
        radius = float(getattr(thr, 'radius', 0.0)) + 3.0
        if np.linalg.norm(pos - center) < radius:
            return True
    return False


def _emergency_climb_path(terrain, pos, tail_path,
                          z_step=5.0, max_climb=45.0):
    pos = np.asarray(pos, dtype=float)
    z_limit = float(PlannerConfig.Z_MAX)
    for dz in np.arange(z_step, max_climb + z_step, z_step):
        cand = pos.copy()
        cand[2] = min(z_limit, pos[2] + float(dz))
        if cand[2] <= pos[2] + 1e-6:
            break
        if _position_in_collision(terrain, cand):
            continue
        tail = np.asarray(tail_path, dtype=float)
        if tail.ndim != 2 or len(tail) == 0:
            return np.vstack([pos.copy(), cand])
        lifted_tail = tail.copy()
        lift_len = min(len(lifted_tail), 6)
        lifted_tail[:lift_len, 2] = np.maximum(lifted_tail[:lift_len, 2], cand[2])
        return np.vstack([pos.copy(), cand, lifted_tail])
    return None


def _lookahead_path_safe(terrain, pos, path_tail, end, sim_t,
                         dt_step, cruise_speed_exec, alpha_wind,
                         max_steps=90):
    """Short-horizon safety check used to suppress harmful static replans."""
    path = np.asarray(path_tail, dtype=float)
    if path.ndim != 2 or len(path) < 2:
        return False

    env_snap = terrain.snapshot()
    sim_pos = np.asarray(pos, dtype=float).copy()
    wp_idx = 1
    local_t = float(sim_t)
    capture_radius = 0.5 * float(cruise_speed_exec) * float(dt_step)
    arrive_r = PlannerConfig.ARRIVE_RADIUS

    try:
        for _ in range(int(max_steps)):
            if wp_idx >= len(path):
                return True
            target_wp = path[wp_idx]
            if terrain.wind is not None:
                v_wind = terrain.wind.wind_at(sim_pos, local_t)
            else:
                v_wind = np.zeros(3, dtype=float)

            p_next, _ = _step_kinematics(
                sim_pos, target_wp, v_wind, dt_step,
                cruise_speed_exec, alpha_wind)
            if _position_in_collision(terrain, p_next,
                                      dynamic_dt=dt_step):
                return False

            local_t += dt_step
            for thr in getattr(terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if terrain.wind is not None:
                terrain.wind.update(dt_step)

            sim_pos = p_next
            if terrain.is_collision(sim_pos[0], sim_pos[1], sim_pos[2]):
                return False
            for nfz in getattr(terrain, 'no_fly_zones', []):
                if nfz.violation(sim_pos) > 0:
                    return False
            if np.linalg.norm(sim_pos - end) < arrive_r:
                return True
            if np.linalg.norm(sim_pos - target_wp) < capture_radius:
                wp_idx += 1
        return True
    finally:
        terrain.restore(env_snap)


def _wind_body_components(v_wind, yaw):
    """Return along-track and lateral wind components in the current body frame."""
    v_wind = np.asarray(v_wind, dtype=float)
    cy = np.cos(float(yaw))
    sy = np.sin(float(yaw))
    v_along = float(v_wind[0] * cy + v_wind[1] * sy)
    v_lat = float(-v_wind[0] * sy + v_wind[1] * cy)
    return v_along, v_lat


def _wind_risk_terms(v_wind, yaw, dt_step, drift_horizon_s, drift_norm):
    """Compute crosswind drift and normalized wind-risk score for triggering."""
    v_along, v_lat = _wind_body_components(v_wind, yaw)
    horizon = max(float(drift_horizon_s), float(dt_step))
    drift_m = abs(v_lat) * horizon
    drift_norm = max(float(drift_norm), 1e-6)
    lat_norm = min(abs(v_lat) / max(PlannerConfig.WINDAWARE_V_NORM, 1e-6), 2.0)
    drift_score = min(drift_m / drift_norm, 2.0)
    risk_score = min(0.5 * (lat_norm / 2.0) + 0.5 * min(drift_score, 1.0), 1.0)
    return {
        'v_along': v_along,
        'v_lat': v_lat,
        'predicted_drift_m': float(drift_m),
        'lat_norm': float(lat_norm),
        'drift_score': float(drift_score),
        'risk_score': float(risk_score),
    }


def _empty_info(initial_plan_ms, method='unknown'):
    """planner_fail 时返回的 schema-aligned 空 info。"""
    return {
        'trigger_count': 0,
        'cruise_ratio': 1.0,
        'replan_rate': 0.0,
        'plan_time_ms': initial_plan_ms,
        'replan_time_ms': 0.0,
        'total_steps': 0,
        'arrived': False,
        'collision': False,
        'timeout': False,
        'failure_mode': 'planner_fail',
        'replan_success_count': 0,
        'replan_fail_count': 0,
        'executed_path': np.empty((0, 3)),
        'static_trigger_count': 0,
        'dynamic_trigger_count': 0,
        'imminent_guard_count': 0,
        'cooldown_suppressed_count': 0,
        'wind_speed': 0.0,
        'wind_dir_deg': 0.0,
        'wind_along_track': 0.0,
        'wind_cross_track': 0.0,
        'cross_track_drift': 0.0,
        'ttc_trigger_slack_s_mean': float('nan'),
        'ttc_trigger_slack_s_min': float('nan'),
        'wind_risk_score_mean': float('nan'),
        'wind_risk_score_max': float('nan'),
        'adaptive_threshold_mean': float('nan'),
        'adaptive_threshold_max': float('nan'),
        'wind_trigger_count': 0,
        'emergency_climb_count': 0,
        'initial_fallback_used': False,
        'initial_fallback_mode': '',
        'initial_plan_attempts': 0,
        'trigger_overhead_ms': 0.0,
        'trigger_eval_count': 0,
        'avg_trigger_overhead_ms': 0.0,
        'method': method,
    }


def _create_env(terrain, max_steps=None, start=None, end=None,
                wind_aware=False, wind_risk_aware=False, v_norm=6.0):
    max_steps = max_steps or PlannerConfig.MAX_PLANNING_STEPS
    return WaypointPlannerEnv(
        terrain,
        start=start, end=end,
        step_size=PlannerConfig.STEP_SIZE,
        max_theta=PlannerConfig.MAX_THETA,
        max_phi=PlannerConfig.MAX_PHI,
        max_steps=max_steps,
        arrive_radius=PlannerConfig.ARRIVE_RADIUS,
        z_min=PlannerConfig.Z_MIN, z_max=PlannerConfig.Z_MAX,
        hmap_size=PlannerConfig.HEIGHTMAP_SIZE,
        hmap_spacing=PlannerConfig.HEIGHTMAP_SPACING,
        sigma_progress=PlannerConfig.SIGMA_PROGRESS,
        r_arrive=PlannerConfig.R_ARRIVE,
        r_crash=PlannerConfig.R_CRASH,
        r_step=PlannerConfig.R_STEP,
        r_timeout=PlannerConfig.R_TIMEOUT,
        wind_aware=wind_aware,
        wind_risk_aware=wind_risk_aware,
        v_norm=v_norm,
        wind_risk_horizon_s=PlannerConfig.WINDRISK_DRIFT_HORIZON_S,
        wind_risk_drift_norm=PlannerConfig.WINDRISK_DRIFT_NORM,
    )


class HierarchicalPlanner:
    """Bézier Planner → Waypoint Planner 推理接口，支持多路径生成与 Pareto 排序。"""

    def __init__(self, terrain, scenario_id=1, actor=None, model_path=None,
                 wind_aware=False, wind_risk_aware=False):
        self.terrain = terrain
        self.scenario_id = scenario_id
        self._last_end = None          # 记录最近一次 plan_single 的实际终点
        self.wind_risk_aware = bool(wind_risk_aware)
        self.wind_aware = bool(wind_aware) or self.wind_risk_aware

        if actor is not None:
            self.actor = actor
        else:
            if model_path is None:
                if self.wind_risk_aware:
                    fname = PlannerConfig.WINDRISK_MODEL_NAME
                elif self.wind_aware:
                    fname = PlannerConfig.WINDAWARE_MODEL_NAME
                else:
                    fname = 'planner_actor.pth'
                model_path = os.path.join(PlannerConfig.MODEL_DIR, fname)
            self.actor = load_planner(
                model_path,
                wind_aware=self.wind_aware,
                wind_risk_aware=self.wind_risk_aware,
            )

    # ------------------------------------------------------------------
    # 单路径
    # ------------------------------------------------------------------

    def plan_single(self, noise_std=0.0, start=None, end=None):
        """
        生成单条 Waypoint 路径。

        Args:
            noise_std: 动作噪声标准差 (0 = 确定性)
            start: 起点 (x,y,z) 或 None (随机采样)
            end: 终点 (x,y,z) 或 None (随机采样)

        Returns:
            path (K, 3) | None (碰撞/超时)
        """
        env = _create_env(self.terrain, start=start, end=end,
                          wind_aware=self.wind_aware,
                          wind_risk_aware=self.wind_risk_aware,
                          v_norm=PlannerConfig.WINDAWARE_V_NORM)
        state = env.reset()
        self._last_end = env.end.copy()  # 记录实际终点 (可能由 env 随机采样)
        done = False

        while not done:
            action = self.actor.get_action(state, noise_std=noise_std)
            state, _, done, info = env.step(action)

        if info.get('arrived', False):
            raw = env.get_full_path()
            raw = _clean_path(raw, env.end, env.arrive_radius)
            raw = _los_prune(raw, self.terrain)
            return _resample_uniform(raw, spacing=2.0, terrain=self.terrain)
        return None

    def _plan_single_calm(self, noise_std=0.0, start=None, end=None):
        """两段式架构关键：离线 ASAC 规划器在 *静风* 假设下产出参考路径。

        WaypointPlannerEnv.step() 会消耗 terrain.wind（用于在线执行器评估），
        但 ASAC actor 是无风条件下训练的；若初始规划阶段也吃风，actor
        无法补偿、`arrived` 不触发 → 高风格全部 planner_fail。

        L1 (wind-blind) 分支: 临时屏蔽 wind 调用 plan_single，再恢复 wind。
        L2 (wind-aware) 分支: actor 本身吃风，不能强行静风；但规划会
        推进 terrain.wind.total_t 与 dynamic_threats，需用 snapshot/restore 保护。
        """
        if self.wind_aware:
            env_snap = self.terrain.snapshot()
            try:
                return self.plan_single(noise_std=noise_std, start=start, end=end)
            finally:
                self.terrain.restore(env_snap)
        env_snap = self.terrain.snapshot()
        saved_wind = getattr(self.terrain, 'wind', None)
        try:
            self.terrain.wind = None
            return self.plan_single(noise_std=noise_std, start=start, end=end)
        finally:
            self.terrain.restore(env_snap)
            self.terrain.wind = saved_wind

    def _initial_plan_with_fallback(self, noise_std=0.0, start=None, end=None):
        """Initial reference path with conservative fallback for wind-risk mode."""
        np_rng_state = np.random.get_state()
        torch_rng_state = torch.get_rng_state() if TORCH_AVAILABLE else None

        def restore_rng_state():
            np.random.set_state(np_rng_state)
            if TORCH_AVAILABLE and torch_rng_state is not None:
                torch.set_rng_state(torch_rng_state)

        attempts = []
        candidate_noises = [
            ('primary', float(noise_std)),
            ('low_noise', 0.02),
            ('mid_noise', 0.08),
            ('high_noise', 0.10),
            ('deterministic', 0.0),
        ]
        seen_primary_noises = set()
        for label, ns in candidate_noises:
            key = round(ns, 12)
            if key in seen_primary_noises:
                continue
            seen_primary_noises.add(key)
            restore_rng_state()
            env_snap = self.terrain.snapshot()
            try:
                path = self._plan_single_calm(noise_std=ns, start=start, end=end)
            finally:
                self.terrain.restore(env_snap)
            attempts.append((label, ns))
            if path is not None:
                return path, {
                    'initial_fallback_used': False,
                    'initial_fallback_mode': label,
                    'initial_plan_attempts': len(attempts),
                }

        fallback_attempt_count = 0
        if self.wind_risk_aware:
            fallback_actor = load_planner(wind_aware=False)
            fallback = HierarchicalPlanner(
                self.terrain, actor=fallback_actor, wind_aware=False)
            fallback_noises = [float(noise_std), 0.0]
            seen_noises = set()
            for ns in fallback_noises:
                key = round(ns, 12)
                if key in seen_noises:
                    continue
                seen_noises.add(key)
                fallback_attempt_count += 1
                restore_rng_state()
                env_snap = self.terrain.snapshot()
                try:
                    path = fallback._plan_single_calm(
                        noise_std=ns, start=start, end=end)
                    if path is not None:
                        self._last_end = fallback._last_end.copy()
                        return path, {
                            'initial_fallback_used': True,
                            'initial_fallback_mode': 'wind_blind_reference',
                            'initial_plan_attempts': len(attempts) + fallback_attempt_count,
                        }
                finally:
                    self.terrain.restore(env_snap)

        return None, {
            'initial_fallback_used': False,
            'initial_fallback_mode': 'failed',
            'initial_plan_attempts': len(attempts) + fallback_attempt_count,
        }

    # ------------------------------------------------------------------
    # 多路径 Pareto 前沿
    # ------------------------------------------------------------------

    def plan_multi(self, n_paths=50, noise_range=(0.0, 0.3), problem=None):
        """
        通过噪声多样性生成多条路径，Pareto 排序后返回非支配集。

        Args:
            n_paths: 候选路径数
            noise_range: 噪声标准差范围 (均匀分布)
            problem: UAVPathProblem, 用于 evaluate_path(); 若 None 则用路径长度+高度和

        Returns:
            pareto_paths: list of (K, 3)
            pareto_objs:  (M_pareto, num_obj)
        """
        noise_stds = np.linspace(noise_range[0], noise_range[1], n_paths)
        paths = []
        objs = []

        for ns in noise_stds:
            path = self.plan_single(noise_std=float(ns))
            if path is None:
                continue
            if problem is not None:
                obj, cv = problem.evaluate_path(path)
                if cv > 0:
                    continue
                objs.append(obj)
            else:
                obj = self._simple_objectives(path)
                objs.append(obj)
            paths.append(path)

        if len(paths) == 0:
            return [], np.empty((0, 2))

        objs = np.array(objs)
        nd_mask = _non_dominated_mask(objs)
        pareto_paths = [paths[i] for i in range(len(paths)) if nd_mask[i]]
        pareto_objs = objs[nd_mask]

        return pareto_paths, pareto_objs

    # ------------------------------------------------------------------
    # 带 Navigator 细化的多路径
    # ------------------------------------------------------------------

    def plan_with_refinement(self, n_paths=50, noise_range=(0.0, 0.3),
                             problem=None, navigator_policy=None,
                             step_size=2.0, max_steps=150):
        """
        Planner 生成粗路径 → Navigator 段级细化 → Pareto 排序。

        Args:
            navigator_policy: 预训练 Navigator (ASACActor/SegmentPolicy)
            problem: UAVPathProblem (用于 evaluate_path)
        """
        from rl.local_planner import refine_path

        pareto_paths, pareto_objs = self.plan_multi(
            n_paths=n_paths, noise_range=noise_range, problem=problem)

        if len(pareto_paths) == 0 or navigator_policy is None:
            return pareto_paths, pareto_objs

        refined_paths = []
        refined_objs = []

        for coarse_path in pareto_paths:
            try:
                rpath, _ = refine_path(
                    coarse_path, self.terrain, navigator_policy,
                    step_size=step_size, max_steps=max_steps)
                if problem is not None:
                    obj, cv = problem.evaluate_path(rpath)
                    if cv <= 0:
                        refined_paths.append(rpath)
                        refined_objs.append(obj)
                        continue
                else:
                    refined_paths.append(rpath)
                    refined_objs.append(self._simple_objectives(rpath))
                    continue
            except Exception:
                pass
            # 细化失败/不可行: 保留原始粗路径
            refined_paths.append(coarse_path)
            if problem is not None:
                obj, _ = problem.evaluate_path(coarse_path)
                refined_objs.append(obj)
            else:
                refined_objs.append(self._simple_objectives(coarse_path))

        if len(refined_paths) == 0:
            return [], np.empty((0, 2))

        refined_objs = np.array(refined_objs)
        nd_mask = _non_dominated_mask(refined_objs)
        final_paths = [refined_paths[i] for i in range(len(refined_paths))
                       if nd_mask[i]]
        final_objs = refined_objs[nd_mask]

        return final_paths, final_objs

    # ------------------------------------------------------------------
    # 事件触发重规划
    # ------------------------------------------------------------------

    def plan_with_event_trigger(self, noise_std=0.0, trigger_threshold=25.0,
                                max_replans=10, start=None, end=None,
                                debug_trace=False,
                                cruise_speed_exec=10.0, dt_step=0.2):
        """
        沿初始 Waypoint 路径以 waypoint tracking 方式飞行（Phase B：共享 _step_kinematics）。

        触发判据：`min(ray_dists) < trigger_threshold`（**不读风**，与 TTC 端唯一差异）。

        Returns:
            display_path (K,3) | None, info dict
              - info['executed_path']: 由 _step_kinematics 积分得到的真实轨迹
                （非参考路径），所有风扰下评估都必须基于此。
              - info 含 trigger 4 类计数（同 schema）：
                static_trigger_count / dynamic_trigger_count(=0)
                / imminent_guard_count(=0) / cooldown_suppressed_count(=0)
        """
        # Phase A: 统一通过 terrain.snapshot/restore 管理威胁 + 风场状态
        env_snap = self.terrain.snapshot()

        plan_t0 = time.perf_counter()
        path = self._plan_single_calm(noise_std=noise_std, start=start, end=end)
        initial_plan_ms = (time.perf_counter() - plan_t0) * 1000
        if path is None:
            self.terrain.restore(env_snap)
            return None, _empty_info(initial_plan_ms, method='event_distance')

        end = self._last_end.copy()    # 使用 plan_single 确定的实际终点
        arrive_r = PlannerConfig.ARRIVE_RADIUS

        # Phase B: 共享执行积分器
        capture_radius = 0.5 * cruise_speed_exec * dt_step  # ≈1m for 10m/s × 0.2s
        alpha_wind = float(getattr(self.terrain.wind, 'alpha_wind', 1.0)) \
            if self.terrain.wind is not None else 1.0

        pos = path[0].copy()
        flown = [pos.copy()]
        trigger_count = 0
        first_trigger_step = -1      # 首次触发时的 step 索引，未触发为 -1
        replan_success_count = 0
        replan_fail_count = 0
        static_trigger_count = 0     # 同 schema（Distance/TTC 都有此字段）
        dynamic_trigger_count = 0    # Distance 端恒 0
        imminent_guard_count = 0     # Distance 端恒 0
        cooldown_suppressed_count = 0  # Distance 端恒 0
        current_path = path
        wp_idx = 1                   # 当前 target waypoint 索引
        total_steps = 0
        cruise_steps = 0
        replan_time_ms = 0.0
        online_collision = False
        wind_along_track_buf = []
        wind_cross_track_buf = []
        cross_track_drift = 0.0
        ref_corridor = path.copy()

        # debug trace buffers
        trace_positions = []
        trace_min_clearance = []
        trace_min_dyn_dist = []
        trigger_positions = []
        segment_paths = []
        current_segment = [pos.copy()]

        # 起始 wind 采样（trial-level metadata）
        if self.terrain.wind is not None:
            v_wind0 = self.terrain.wind.wind_at(pos, 0.0)
            wind_speed = float(np.linalg.norm(v_wind0[:2]))
            wind_dir_deg = float(np.degrees(np.arctan2(v_wind0[1], v_wind0[0])))
        else:
            wind_speed = 0.0
            wind_dir_deg = 0.0

        sim_t = 0.0
        while total_steps < 5000 and wp_idx < len(current_path):
            # 当前 target waypoint
            target_wp = current_path[wp_idx]

            # 风采样（按物理时间秒查询）
            if self.terrain.wind is not None:
                v_wind = self.terrain.wind.wind_at(pos, sim_t)
            else:
                v_wind = np.zeros(3, dtype=float)

            # 共享执行积分器
            p_next, v_cmd = _step_kinematics(
                pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind)

            # 推进物理时间 + 动态威胁 + 风场
            sim_t += dt_step
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if self.terrain.wind is not None:
                self.terrain.wind.update(dt_step)

            pos = p_next
            flown.append(pos.copy())
            total_steps += 1
            if debug_trace:
                current_segment.append(pos.copy())

            # 风沿轨/侧偏分量（每步标量）
            if wind_speed > 1e-6:
                cmd_speed = float(np.linalg.norm(v_cmd[:2]))
                if cmd_speed > 1e-6:
                    t_hat = v_cmd[:2] / cmd_speed
                    n_hat = np.array([-t_hat[1], t_hat[0]])
                    wind_along_track_buf.append(float(np.dot(v_wind[:2], t_hat)))
                    wind_cross_track_buf.append(float(np.dot(v_wind[:2], n_hat)))

            # cross-track drift vs 参考走廊
            cross_track_drift = max(cross_track_drift,
                                    _point_to_polyline_dist(pos, ref_corridor))

            # 到达判定
            if np.linalg.norm(pos - end) < arrive_r:
                break

            # waypoint 推进
            if np.linalg.norm(pos - target_wp) < capture_radius:
                wp_idx += 1
                if wp_idx >= len(current_path):
                    break

            # 在线碰撞检测（time-consistent）
            if self.terrain.is_collision(pos[0], pos[1], pos[2]):
                online_collision = True
                break
            for nfz in getattr(self.terrain, 'no_fly_zones', []):
                if nfz.violation(pos) > 0:
                    online_collision = True
                    break
            if online_collision:
                break
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                if thr.is_collision(pos[0], pos[1], pos[2]):
                    online_collision = True
                    break
            if online_collision:
                break

            # 前方方向（用于 ray casting yaw）
            if wp_idx + 1 < len(current_path):
                fwd = current_path[wp_idx + 1] - pos
            else:
                fwd = end - pos
            yaw = np.arctan2(fwd[1], fwd[0])

            ray_dists = _cast_rays(pos, yaw, self.terrain)
            min_dyn_d = np.inf
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                d = float(np.linalg.norm(np.array(thr.center) - pos))
                if d < min_dyn_d:
                    min_dyn_d = d

            need_replan = (min(ray_dists) < trigger_threshold)
            trigger_cause_static = need_replan  # Distance 端只有 static 一种 cause

            if debug_trace:
                trace_positions.append(pos.copy())
                trace_min_clearance.append(float(min(ray_dists)))
                trace_min_dyn_dist.append(float(min_dyn_d) if np.isfinite(min_dyn_d) else -1.0)

            if need_replan and trigger_count < max_replans:
                trigger_count += 1
                if first_trigger_step < 0:
                    first_trigger_step = total_steps
                if trigger_cause_static:
                    static_trigger_count += 1
                replan_t0 = time.perf_counter()
                new_path = self._replan_from(pos, noise_std, inherit_yaw=yaw)
                replan_time_ms += (time.perf_counter() - replan_t0) * 1000
                if new_path is not None and len(new_path) > 1:
                    replan_success_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
                        segment_paths.append(np.array(current_segment))
                        current_segment = [pos.copy()]
                    current_path = new_path
                    wp_idx = 1
                    ref_corridor = new_path.copy()
                    continue
                else:
                    replan_fail_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
            else:
                cruise_steps += 1

        executed_path = np.array(flown)
        # display_path: 后处理只用于画图
        display_path = _clean_path(executed_path.copy(), end, arrive_r)
        display_path = _los_prune(display_path, self.terrain)
        display_path = _resample_uniform(display_path, spacing=2.0, terrain=self.terrain)

        arrived = (not online_collision) and np.linalg.norm(executed_path[-1] - end) < arrive_r
        collision = online_collision

        cruise_ratio = cruise_steps / max(total_steps, 1)
        replan_rate = trigger_count / max(total_steps, 1)
        replan_capped = (trigger_count >= max_replans)

        # Phase A: 统一恢复环境（threats + wind 一次调用）
        self.terrain.restore(env_snap)

        info = {
            'trigger_count': trigger_count,
            'replan_capped': replan_capped,
            'cruise_ratio': cruise_ratio,
            'replan_rate': replan_rate,
            'plan_time_ms': initial_plan_ms,
            'replan_time_ms': replan_time_ms,
            'total_steps': total_steps,
            'arrived': arrived,
            'collision': collision,
            'timeout': (not arrived and not collision),
            'failure_mode': 'success' if arrived else ('collision' if collision else 'timeout'),
            'replan_success_count': replan_success_count,
            'replan_fail_count': replan_fail_count,
            'executed_path': executed_path,
            # 同 schema trigger-cause 4 字段
            'static_trigger_count': static_trigger_count,
            'dynamic_trigger_count': dynamic_trigger_count,
            'imminent_guard_count': imminent_guard_count,
            'cooldown_suppressed_count': cooldown_suppressed_count,
            'first_trigger_step': int(first_trigger_step),
            # wind metadata
            'wind_speed': wind_speed,
            'wind_dir_deg': wind_dir_deg,
            'wind_along_track': float(np.mean(wind_along_track_buf)) if wind_along_track_buf else 0.0,
            'wind_cross_track': float(np.mean(wind_cross_track_buf)) if wind_cross_track_buf else 0.0,
            'cross_track_drift': float(cross_track_drift),
            # TTC slack 字段（Distance 端恒 NaN，仅占位以对齐 schema）
            'ttc_trigger_slack_s_mean': float('nan'),
            'ttc_trigger_slack_s_min': float('nan'),
            'method': 'event_distance',
        }
        if debug_trace:
            if len(current_segment) > 1:
                segment_paths.append(np.array(current_segment))
            info['debug_trace'] = {
                'positions': np.array(trace_positions) if trace_positions else np.empty((0, 3)),
                'min_clearance': np.array(trace_min_clearance),
                'min_dyn_dist': np.array(trace_min_dyn_dist),
                'trigger_positions': np.array(trigger_positions) if trigger_positions else np.empty((0, 3)),
                'segment_paths': segment_paths,
            }
        return display_path, info

    # ------------------------------------------------------------------
    # TTC 事件触发（analytical shield + ASAC actor）
    # ------------------------------------------------------------------

    def plan_with_ttc_trigger(self, noise_std=0.0, tau_ttc=2.0, tau_off=2.5,
                              cooldown_steps=3, cruise_speed_exec=10.0,
                              proximity_margin=2.0, dt_step=0.2,
                              max_replans=10, start=None, end=None,
                              static_ray_threshold=25.0,
                              debug_trace=False):
        """
        TTC (Time-to-Collision) 解析护盾（Phase B：共享 _step_kinematics）。

        差异（vs Distance，**唯一允许的差异**）：
          - closing velocity 用 v_eff = v_cmd + alpha_w * v_wind
          - 静态 ray 兜底保留（cooldown 不影响兜底）

        Returns (display_path, info)，info 与 plan_with_event_trigger 同 schema。
        """
        STATIC_RAY_THRESHOLD = float(static_ray_threshold)
        IMMINENT_GUARD = 1.0  # m: d <= r_eff + 此距离时无条件触发

        # Phase A: 统一 snapshot/restore
        env_snap = self.terrain.snapshot()

        plan_t0 = time.perf_counter()
        path = self._plan_single_calm(noise_std=noise_std, start=start, end=end)
        initial_plan_ms = (time.perf_counter() - plan_t0) * 1000
        if path is None:
            self.terrain.restore(env_snap)
            return None, _empty_info(initial_plan_ms, method='event_ttc')

        end = self._last_end.copy()
        arrive_r = PlannerConfig.ARRIVE_RADIUS

        # Phase B: 共享执行积分器 + capture_radius
        capture_radius = 0.5 * cruise_speed_exec * dt_step
        alpha_wind = float(getattr(self.terrain.wind, 'alpha_wind', 1.0)) \
            if self.terrain.wind is not None else 1.0

        pos = path[0].copy()
        flown = [pos.copy()]
        trigger_count = 0
        first_trigger_step = -1
        replan_success_count = 0
        replan_fail_count = 0
        static_trigger_count = 0
        dynamic_trigger_count = 0
        imminent_guard_count = 0
        cooldown_suppressed_count = 0
        current_path = path
        wp_idx = 1
        total_steps = 0
        cruise_steps = 0
        replan_time_ms = 0.0
        online_collision = False

        trigger_overhead_ms = 0.0
        trigger_eval_count = 0
        cooldown_counter = 0

        # Schmitt 滞回
        n_dyn = len(getattr(self.terrain, 'dynamic_threats', []))
        armed = [True] * n_dyn

        wind_along_track_buf = []
        wind_cross_track_buf = []
        cross_track_drift = 0.0
        ttc_slack_buf = []
        ref_corridor = path.copy()

        # debug trace buffers
        trace_positions = []
        trace_min_ttc = []
        trace_min_clearance = []
        trigger_positions = []
        segment_paths = []
        current_segment = [pos.copy()]

        # 起始 wind 采样
        if self.terrain.wind is not None:
            v_wind0 = self.terrain.wind.wind_at(pos, 0.0)
            wind_speed = float(np.linalg.norm(v_wind0[:2]))
            wind_dir_deg = float(np.degrees(np.arctan2(v_wind0[1], v_wind0[0])))
        else:
            wind_speed = 0.0
            wind_dir_deg = 0.0

        sim_t = 0.0
        while total_steps < 5000 and wp_idx < len(current_path):
            target_wp = current_path[wp_idx]

            # 风采样（按物理时间秒）
            if self.terrain.wind is not None:
                v_wind = self.terrain.wind.wind_at(pos, sim_t)
            else:
                v_wind = np.zeros(3, dtype=float)

            # 共享执行积分器
            p_next, v_cmd = _step_kinematics(
                pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind)

            # 推进物理时间 + 威胁 + 风
            sim_t += dt_step
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if self.terrain.wind is not None:
                self.terrain.wind.update(dt_step)

            pos = p_next
            flown.append(pos.copy())
            total_steps += 1
            if debug_trace:
                current_segment.append(pos.copy())

            # wind 沿/侧分量
            if wind_speed > 1e-6:
                cmd_speed = float(np.linalg.norm(v_cmd[:2]))
                if cmd_speed > 1e-6:
                    t_hat = v_cmd[:2] / cmd_speed
                    n_hat = np.array([-t_hat[1], t_hat[0]])
                    wind_along_track_buf.append(float(np.dot(v_wind[:2], t_hat)))
                    wind_cross_track_buf.append(float(np.dot(v_wind[:2], n_hat)))
            cross_track_drift = max(cross_track_drift,
                                    _point_to_polyline_dist(pos, ref_corridor))

            if np.linalg.norm(pos - end) < arrive_r:
                break

            # waypoint 推进
            if np.linalg.norm(pos - target_wp) < capture_radius:
                wp_idx += 1
                if wp_idx >= len(current_path):
                    break

            # 在线碰撞检测
            if self.terrain.is_collision(pos[0], pos[1], pos[2]):
                online_collision = True
                break
            for nfz in getattr(self.terrain, 'no_fly_zones', []):
                if nfz.violation(pos) > 0:
                    online_collision = True
                    break
            if online_collision:
                break
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                if thr.is_collision(pos[0], pos[1], pos[2]):
                    online_collision = True
                    break
            if online_collision:
                break

            # 前方方向估计
            if wp_idx + 1 < len(current_path):
                fwd = current_path[wp_idx + 1] - pos
            else:
                fwd = end - pos
            fwd_norm = np.linalg.norm(fwd)
            if fwd_norm < 1e-6:
                tangent = np.array([1.0, 0.0, 0.0])
            else:
                tangent = fwd / fwd_norm
            yaw = np.arctan2(fwd[1], fwd[0])

            # v_eff = v_cmd + alpha_w * v_wind（TTC 端用风修正 closing velocity）
            v_eff = tangent * cruise_speed_exec + alpha_wind * v_wind

            in_cooldown = cooldown_counter > 0
            if in_cooldown:
                cooldown_counter -= 1

            # -- TTC 判据 + 仪表 --
            t_trig_0 = time.perf_counter()
            trigger_eval_count += 1
            need_replan = False
            cause_static = False
            cause_dynamic = False
            cause_imminent = False
            min_ttc_step = np.inf

            ray_dists = _cast_rays(pos, yaw, self.terrain)
            if min(ray_dists) < STATIC_RAY_THRESHOLD:
                need_replan = True
                cause_static = True

            if not in_cooldown:
                for i, thr in enumerate(self.terrain.dynamic_threats):
                    rel_pos = pos - np.asarray(thr.center, dtype=float)
                    d = np.linalg.norm(rel_pos)
                    r_eff = thr.radius + proximity_margin
                    if d <= r_eff + IMMINENT_GUARD:
                        min_ttc_step = 0.0
                        if armed[i]:
                            need_replan = True
                            cause_imminent = True
                            armed[i] = False
                        continue
                    n_hat = rel_pos / max(d, 1e-9)
                    v_rel = v_eff - np.asarray(thr.velocity, dtype=float)
                    closing = -float(np.dot(n_hat, v_rel))
                    if closing > 1e-3:
                        ttc = (d - r_eff) / closing
                        if ttc < min_ttc_step:
                            min_ttc_step = ttc
                        if 0.0 <= ttc < tau_ttc and armed[i]:
                            need_replan = True
                            cause_dynamic = True
                            armed[i] = False
                            ttc_slack_buf.append(float(tau_ttc - ttc))
                            continue
                        if not armed[i] and ttc >= tau_off:
                            armed[i] = True
                    else:
                        if not armed[i]:
                            armed[i] = True
            else:
                # cooldown 期间动态分支被压制 — 计入 cooldown_suppressed_count
                # 仅当本步存在"应该触发但被压制"的动态条件时才计；这里采取
                # 保守策略：cooldown 期内每步累加（一种 trigger eval 被吞没）
                # 但只有若动态 TTC 低于 tau 时才算"被压制"，因此再走一遍判断
                for i, thr in enumerate(self.terrain.dynamic_threats):
                    rel_pos = pos - np.asarray(thr.center, dtype=float)
                    d = np.linalg.norm(rel_pos)
                    r_eff = thr.radius + proximity_margin
                    if d <= r_eff + IMMINENT_GUARD:
                        cooldown_suppressed_count += 1
                        break
                    n_hat = rel_pos / max(d, 1e-9)
                    v_rel = v_eff - np.asarray(thr.velocity, dtype=float)
                    closing = -float(np.dot(n_hat, v_rel))
                    if closing > 1e-3:
                        ttc = (d - r_eff) / closing
                        if 0.0 <= ttc < tau_ttc and armed[i]:
                            cooldown_suppressed_count += 1
                            break

            trigger_overhead_ms += (time.perf_counter() - t_trig_0) * 1000

            if debug_trace:
                trace_positions.append(pos.copy())
                trace_min_ttc.append(float(min_ttc_step) if np.isfinite(min_ttc_step) else -1.0)
                trace_min_clearance.append(float(min(ray_dists)))

            if need_replan and trigger_count < max_replans:
                trigger_count += 1
                if first_trigger_step < 0:
                    first_trigger_step = total_steps
                if cause_static:
                    static_trigger_count += 1
                if cause_dynamic:
                    dynamic_trigger_count += 1
                if cause_imminent:
                    imminent_guard_count += 1
                replan_t0 = time.perf_counter()
                new_path = self._replan_from(pos, noise_std, inherit_yaw=yaw)
                replan_time_ms += (time.perf_counter() - replan_t0) * 1000
                if new_path is not None and len(new_path) > 1:
                    replan_success_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
                        segment_paths.append(np.array(current_segment))
                        current_segment = [pos.copy()]
                    current_path = new_path
                    wp_idx = 1
                    ref_corridor = new_path.copy()
                    cooldown_counter = cooldown_steps
                    continue
                else:
                    replan_fail_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
            else:
                cruise_steps += 1

        executed_path = np.array(flown)
        display_path = _clean_path(executed_path.copy(), end, arrive_r)
        display_path = _los_prune(display_path, self.terrain)
        display_path = _resample_uniform(display_path, spacing=2.0, terrain=self.terrain)

        arrived = (not online_collision) and np.linalg.norm(executed_path[-1] - end) < arrive_r
        collision = online_collision

        cruise_ratio = cruise_steps / max(total_steps, 1)
        replan_rate = trigger_count / max(total_steps, 1)
        avg_trigger_overhead_ms = trigger_overhead_ms / max(trigger_eval_count, 1)
        replan_capped = (trigger_count >= max_replans)

        # Phase A: 一次 restore 同时恢复 threats + wind
        self.terrain.restore(env_snap)

        info = {
            'trigger_count': trigger_count,
            'replan_capped': replan_capped,
            'cruise_ratio': cruise_ratio,
            'replan_rate': replan_rate,
            'plan_time_ms': initial_plan_ms,
            'replan_time_ms': replan_time_ms,
            'total_steps': total_steps,
            'arrived': arrived,
            'collision': collision,
            'timeout': (not arrived and not collision),
            'failure_mode': 'success' if arrived else ('collision' if collision else 'timeout'),
            'trigger_overhead_ms': trigger_overhead_ms,
            'trigger_eval_count': trigger_eval_count,
            'avg_trigger_overhead_ms': avg_trigger_overhead_ms,
            'replan_success_count': replan_success_count,
            'replan_fail_count': replan_fail_count,
            'executed_path': executed_path,
            # 同 schema trigger-cause 4 字段
            'static_trigger_count': static_trigger_count,
            'dynamic_trigger_count': dynamic_trigger_count,
            'imminent_guard_count': imminent_guard_count,
            'cooldown_suppressed_count': cooldown_suppressed_count,
            'first_trigger_step': int(first_trigger_step),
            # wind metadata
            'wind_speed': wind_speed,
            'wind_dir_deg': wind_dir_deg,
            'wind_along_track': float(np.mean(wind_along_track_buf)) if wind_along_track_buf else 0.0,
            'wind_cross_track': float(np.mean(wind_cross_track_buf)) if wind_cross_track_buf else 0.0,
            'cross_track_drift': float(cross_track_drift),
            'ttc_trigger_slack_s_mean': float(np.mean(ttc_slack_buf)) if ttc_slack_buf else float('nan'),
            'ttc_trigger_slack_s_min': float(np.min(ttc_slack_buf)) if ttc_slack_buf else float('nan'),
            'method': 'event_ttc',
        }
        if debug_trace:
            if len(current_segment) > 1:
                segment_paths.append(np.array(current_segment))
            info['debug_trace'] = {
                'positions': np.array(trace_positions) if trace_positions else np.empty((0, 3)),
                'min_ttc': np.array(trace_min_ttc),
                'min_clearance': np.array(trace_min_clearance),
                'trigger_positions': np.array(trigger_positions) if trigger_positions else np.empty((0, 3)),
                'segment_paths': segment_paths,
            }
        return display_path, info

    def plan_with_wind_risk_trigger(self, noise_std=0.0,
                                    base_threshold=30.0,
                                    max_threshold=40.0,
                                    k_lat=0.2,
                                    k_drift=0.2,
                                    drift_horizon_s=None,
                                    drift_margin=6.0,
                                    observed_drift_margin=5.0,
                                    wind_confirm_steps=3,
                                    wind_risk_on=0.45,
                                    wind_risk_off=0.30,
                                    tau_ttc=2.0,
                                    tau_off=2.5,
                                    cooldown_steps=3,
                                    cruise_speed_exec=10.0,
                                    proximity_margin=2.0,
                                    dt_step=0.2,
                                    max_replans=9, wind_extra_replans=1,
                                    stability_check_after=5,
                                    stability_lookahead_steps=90,
                                    start=None, end=None,
                                    debug_trace=False):
        """Wind-risk adaptive event trigger.

        Compared with the distance trigger, this trigger reads the body-frame
        crosswind at execution time and raises the static clearance threshold
        under strong lateral wind. It also keeps the TTC dynamic shield and adds
        a drift-risk branch:

            threshold = base + k_lat * |v_lateral| + k_drift * drift_pred

        where drift_pred = |v_lateral| * drift_horizon_s.
        """
        drift_horizon_s = (PlannerConfig.WINDRISK_DRIFT_HORIZON_S
                           if drift_horizon_s is None
                           else float(drift_horizon_s))
        drift_norm = PlannerConfig.WINDRISK_DRIFT_NORM
        IMMINENT_GUARD = 1.0

        env_snap = self.terrain.snapshot()

        plan_t0 = time.perf_counter()
        path, initial_meta = self._initial_plan_with_fallback(
            noise_std=noise_std, start=start, end=end)
        initial_plan_ms = (time.perf_counter() - plan_t0) * 1000
        if path is None:
            self.terrain.restore(env_snap)
            info = _empty_info(initial_plan_ms, method='wind_risk_adaptive')
            info.update(initial_meta)
            return None, info

        end = self._last_end.copy()
        arrive_r = PlannerConfig.ARRIVE_RADIUS
        capture_radius = 0.5 * cruise_speed_exec * dt_step
        alpha_wind = float(getattr(self.terrain.wind, 'alpha_wind', 1.0)) \
            if self.terrain.wind is not None else 1.0

        pos = path[0].copy()
        flown = [pos.copy()]
        trigger_count = 0
        first_trigger_step = -1
        replan_success_count = 0
        replan_fail_count = 0
        static_trigger_count = 0
        dynamic_trigger_count = 0
        imminent_guard_count = 0
        wind_trigger_count = 0
        emergency_climb_count = 0
        cooldown_suppressed_count = 0
        current_path = path
        wp_idx = 1
        total_steps = 0
        cruise_steps = 0
        replan_time_ms = 0.0
        online_collision = False

        trigger_overhead_ms = 0.0
        trigger_eval_count = 0
        cooldown_counter = 0

        dyn_threats = list(getattr(self.terrain, 'dynamic_threats', []))
        armed_dyn = [True] * len(dyn_threats)
        wind_armed = True
        wind_risk_streak = 0
        allowed_replans = int(max_replans)

        wind_along_track_buf = []
        wind_cross_track_buf = []
        cross_track_drift = 0.0
        ttc_slack_buf = []
        wind_risk_buf = []
        adaptive_threshold_buf = []
        ref_corridor = path.copy()

        trace_positions = []
        trace_min_ttc = []
        trace_min_clearance = []
        trace_wind_risk = []
        trace_adaptive_threshold = []
        trigger_positions = []
        segment_paths = []
        current_segment = [pos.copy()]

        if self.terrain.wind is not None:
            v_wind0 = self.terrain.wind.wind_at(pos, 0.0)
            wind_speed = float(np.linalg.norm(v_wind0[:2]))
            wind_dir_deg = float(np.degrees(np.arctan2(v_wind0[1], v_wind0[0])))
        else:
            wind_speed = 0.0
            wind_dir_deg = 0.0

        sim_t = 0.0
        while total_steps < 5000 and wp_idx < len(current_path):
            target_wp = current_path[wp_idx]

            if self.terrain.wind is not None:
                v_wind = self.terrain.wind.wind_at(pos, sim_t)
            else:
                v_wind = np.zeros(3, dtype=float)

            p_next, v_cmd = _step_kinematics(
                pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind)

            if _position_in_collision(self.terrain, p_next,
                                      dynamic_dt=dt_step):
                if wp_idx + 1 < len(current_path):
                    fwd_guard = current_path[wp_idx + 1] - pos
                else:
                    fwd_guard = end - pos
                yaw_guard = np.arctan2(fwd_guard[1], fwd_guard[0])
                if trigger_count < allowed_replans:
                    trigger_count += 1
                    if first_trigger_step < 0:
                        first_trigger_step = total_steps
                    static_trigger_count += 1
                    imminent_guard_count += 1
                    replan_t0 = time.perf_counter()
                    new_path = self._replan_from(
                        pos, noise_std, inherit_yaw=yaw_guard)
                    replan_time_ms += (time.perf_counter() - replan_t0) * 1000
                    if new_path is not None and len(new_path) > 1:
                        replan_success_count += 1
                        if debug_trace:
                            trigger_positions.append(pos.copy())
                            segment_paths.append(np.array(current_segment))
                            current_segment = [pos.copy()]
                        current_path = new_path
                        wp_idx = 1
                        ref_corridor = new_path.copy()
                        cooldown_counter = cooldown_steps
                        continue
                    replan_fail_count += 1
                    escape_path = _emergency_climb_path(
                        self.terrain, pos, current_path[wp_idx:])
                    if escape_path is not None and len(escape_path) > 1:
                        emergency_climb_count += 1
                        replan_success_count += 1
                        if debug_trace:
                            trigger_positions.append(pos.copy())
                            segment_paths.append(np.array(current_segment))
                            current_segment = [pos.copy()]
                        current_path = escape_path
                        wp_idx = 1
                        ref_corridor = escape_path.copy()
                        cooldown_counter = cooldown_steps
                        continue

                pos = p_next
                flown.append(pos.copy())
                total_steps += 1
                online_collision = True
                break

            sim_t += dt_step
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if self.terrain.wind is not None:
                self.terrain.wind.update(dt_step)

            pos = p_next
            flown.append(pos.copy())
            total_steps += 1
            if debug_trace:
                current_segment.append(pos.copy())

            if np.linalg.norm(pos - end) < arrive_r:
                break

            if np.linalg.norm(pos - target_wp) < capture_radius:
                wp_idx += 1
                if wp_idx >= len(current_path):
                    break

            if self.terrain.is_collision(pos[0], pos[1], pos[2]):
                online_collision = True
                break
            for nfz in getattr(self.terrain, 'no_fly_zones', []):
                if nfz.violation(pos) > 0:
                    online_collision = True
                    break
            if online_collision:
                break
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                if thr.is_collision(pos[0], pos[1], pos[2]):
                    online_collision = True
                    break
            if online_collision:
                break

            if wp_idx + 1 < len(current_path):
                fwd = current_path[wp_idx + 1] - pos
            else:
                fwd = end - pos
            fwd_norm = np.linalg.norm(fwd)
            tangent = fwd / fwd_norm if fwd_norm >= 1e-6 else np.array([1.0, 0.0, 0.0])
            yaw = np.arctan2(fwd[1], fwd[0])

            cmd_speed = float(np.linalg.norm(v_cmd[:2]))
            if cmd_speed > 1e-6:
                t_hat = v_cmd[:2] / cmd_speed
                n_hat = np.array([-t_hat[1], t_hat[0]])
                wind_along_track_buf.append(float(np.dot(v_wind[:2], t_hat)))
                wind_cross_track_buf.append(float(np.dot(v_wind[:2], n_hat)))

            cross_track_drift = max(cross_track_drift,
                                    _point_to_polyline_dist(pos, ref_corridor))

            v_eff = tangent * cruise_speed_exec + alpha_wind * v_wind
            risk = _wind_risk_terms(v_wind, yaw, dt_step,
                                    drift_horizon_s, drift_norm)
            risk_gate = np.clip(
                (risk['risk_score'] - wind_risk_off)
                / max(wind_risk_on - wind_risk_off, 1e-6),
                0.0,
                1.0,
            )
            adaptive_threshold = float(np.clip(
                base_threshold
                + risk_gate * (
                    k_lat * abs(risk['v_lat'])
                    + k_drift * risk['predicted_drift_m']
                ),
                base_threshold,
                max_threshold,
            ))
            wind_risk_buf.append(risk['risk_score'])
            adaptive_threshold_buf.append(adaptive_threshold)
            if (wind_extra_replans > 0
                    and risk['risk_score'] >= wind_risk_on):
                allowed_replans = max(
                    allowed_replans,
                    int(max_replans) + int(wind_extra_replans),
                )

            in_cooldown = cooldown_counter > 0
            if in_cooldown:
                cooldown_counter -= 1

            t_trig_0 = time.perf_counter()
            trigger_eval_count += 1
            need_replan = False
            cause_static = False
            cause_dynamic = False
            cause_imminent = False
            cause_wind = False
            min_ttc_step = np.inf

            ray_dists = _cast_rays(pos, yaw, self.terrain)
            min_clearance_step = float(min(ray_dists))
            if min_clearance_step < adaptive_threshold:
                need_replan = True
                cause_static = True
                if (min_clearance_step >= base_threshold
                        and adaptive_threshold > base_threshold + 1e-6):
                    cause_wind = True

            wind_raw_condition = (risk['predicted_drift_m'] > drift_margin
                                  and risk['risk_score'] >= wind_risk_on)
            wind_risk_streak = wind_risk_streak + 1 if wind_raw_condition else 0
            wind_condition = (wind_risk_streak >= int(wind_confirm_steps)
                              and cross_track_drift > observed_drift_margin)
            if not wind_armed and risk['risk_score'] <= wind_risk_off:
                wind_armed = True
            if wind_condition and wind_armed and not in_cooldown:
                need_replan = True
                cause_wind = True
                wind_armed = False
            elif wind_condition and in_cooldown:
                cooldown_suppressed_count += 1

            dyn_threats = list(getattr(self.terrain, 'dynamic_threats', []))
            if len(armed_dyn) != len(dyn_threats):
                armed_dyn = [True] * len(dyn_threats)
            if not in_cooldown:
                for i, thr in enumerate(dyn_threats):
                    rel_pos = pos - np.asarray(thr.center, dtype=float)
                    d = np.linalg.norm(rel_pos)
                    r_eff = thr.radius + proximity_margin
                    if d <= r_eff + IMMINENT_GUARD:
                        min_ttc_step = 0.0
                        if armed_dyn[i]:
                            need_replan = True
                            cause_imminent = True
                            armed_dyn[i] = False
                        continue
                    n_hat = rel_pos / max(d, 1e-9)
                    v_rel = v_eff - np.asarray(thr.velocity, dtype=float)
                    closing = -float(np.dot(n_hat, v_rel))
                    if closing > 1e-3:
                        ttc = (d - r_eff) / closing
                        if ttc < min_ttc_step:
                            min_ttc_step = ttc
                        if 0.0 <= ttc < tau_ttc and armed_dyn[i]:
                            need_replan = True
                            cause_dynamic = True
                            armed_dyn[i] = False
                            ttc_slack_buf.append(float(tau_ttc - ttc))
                            continue
                        if not armed_dyn[i] and ttc >= tau_off:
                            armed_dyn[i] = True
                    elif not armed_dyn[i]:
                        armed_dyn[i] = True
            else:
                for i, thr in enumerate(dyn_threats):
                    rel_pos = pos - np.asarray(thr.center, dtype=float)
                    d = np.linalg.norm(rel_pos)
                    r_eff = thr.radius + proximity_margin
                    if d <= r_eff + IMMINENT_GUARD:
                        cooldown_suppressed_count += 1
                        break
                    n_hat = rel_pos / max(d, 1e-9)
                    v_rel = v_eff - np.asarray(thr.velocity, dtype=float)
                    closing = -float(np.dot(n_hat, v_rel))
                    if closing > 1e-3:
                        ttc = (d - r_eff) / closing
                        if 0.0 <= ttc < tau_ttc and armed_dyn[i]:
                            cooldown_suppressed_count += 1
                            break

            trigger_overhead_ms += (time.perf_counter() - t_trig_0) * 1000

            if debug_trace:
                trace_positions.append(pos.copy())
                trace_min_ttc.append(float(min_ttc_step) if np.isfinite(min_ttc_step) else -1.0)
                trace_min_clearance.append(min_clearance_step)
                trace_wind_risk.append(float(risk['risk_score']))
                trace_adaptive_threshold.append(float(adaptive_threshold))

            if (need_replan and cause_static and not cause_dynamic
                    and not cause_imminent
                    and trigger_count >= int(stability_check_after)):
                if wp_idx < len(current_path):
                    tail = np.vstack([pos.copy(), current_path[wp_idx:]])
                else:
                    tail = np.vstack([pos.copy(), end.copy()])
                if _lookahead_path_safe(
                        self.terrain, pos, tail, end, sim_t, dt_step,
                        cruise_speed_exec, alpha_wind,
                        max_steps=stability_lookahead_steps):
                    need_replan = False
                    cooldown_suppressed_count += 1

            if need_replan and trigger_count < allowed_replans:
                trigger_count += 1
                if first_trigger_step < 0:
                    first_trigger_step = total_steps
                if cause_static:
                    static_trigger_count += 1
                if cause_dynamic:
                    dynamic_trigger_count += 1
                if cause_imminent:
                    imminent_guard_count += 1
                if cause_wind:
                    wind_trigger_count += 1
                replan_t0 = time.perf_counter()
                new_path = self._replan_from(pos, noise_std, inherit_yaw=yaw)
                replan_time_ms += (time.perf_counter() - replan_t0) * 1000
                if new_path is not None and len(new_path) > 1:
                    replan_success_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
                        segment_paths.append(np.array(current_segment))
                        current_segment = [pos.copy()]
                    current_path = new_path
                    wp_idx = 1
                    ref_corridor = new_path.copy()
                    cooldown_counter = cooldown_steps
                    continue
                else:
                    replan_fail_count += 1
                    if debug_trace:
                        trigger_positions.append(pos.copy())
            else:
                cruise_steps += 1

        executed_path = np.array(flown)
        display_path = _clean_path(executed_path.copy(), end, arrive_r)
        display_path = _los_prune(display_path, self.terrain)
        display_path = _resample_uniform(display_path, spacing=2.0, terrain=self.terrain)

        arrived = (not online_collision) and np.linalg.norm(executed_path[-1] - end) < arrive_r
        collision = online_collision

        cruise_ratio = cruise_steps / max(total_steps, 1)
        replan_rate = trigger_count / max(total_steps, 1)
        avg_trigger_overhead_ms = trigger_overhead_ms / max(trigger_eval_count, 1)
        replan_capped = (trigger_count >= allowed_replans)

        self.terrain.restore(env_snap)

        info = {
            'trigger_count': trigger_count,
            'replan_capped': replan_capped,
            'cruise_ratio': cruise_ratio,
            'replan_rate': replan_rate,
            'plan_time_ms': initial_plan_ms,
            'replan_time_ms': replan_time_ms,
            'total_steps': total_steps,
            'arrived': arrived,
            'collision': collision,
            'timeout': (not arrived and not collision),
            'failure_mode': 'success' if arrived else ('collision' if collision else 'timeout'),
            'trigger_overhead_ms': trigger_overhead_ms,
            'trigger_eval_count': trigger_eval_count,
            'avg_trigger_overhead_ms': avg_trigger_overhead_ms,
            'replan_success_count': replan_success_count,
            'replan_fail_count': replan_fail_count,
            'executed_path': executed_path,
            'static_trigger_count': static_trigger_count,
            'dynamic_trigger_count': dynamic_trigger_count,
            'imminent_guard_count': imminent_guard_count,
            'wind_trigger_count': wind_trigger_count,
            'emergency_climb_count': emergency_climb_count,
            'cooldown_suppressed_count': cooldown_suppressed_count,
            'first_trigger_step': int(first_trigger_step),
            'wind_speed': wind_speed,
            'wind_dir_deg': wind_dir_deg,
            'wind_along_track': float(np.mean(wind_along_track_buf)) if wind_along_track_buf else 0.0,
            'wind_cross_track': float(np.mean(wind_cross_track_buf)) if wind_cross_track_buf else 0.0,
            'cross_track_drift': float(cross_track_drift),
            'ttc_trigger_slack_s_mean': float(np.mean(ttc_slack_buf)) if ttc_slack_buf else float('nan'),
            'ttc_trigger_slack_s_min': float(np.min(ttc_slack_buf)) if ttc_slack_buf else float('nan'),
            'wind_risk_score_mean': float(np.mean(wind_risk_buf)) if wind_risk_buf else float('nan'),
            'wind_risk_score_max': float(np.max(wind_risk_buf)) if wind_risk_buf else float('nan'),
            'adaptive_threshold_mean': float(np.mean(adaptive_threshold_buf)) if adaptive_threshold_buf else float('nan'),
            'adaptive_threshold_max': float(np.max(adaptive_threshold_buf)) if adaptive_threshold_buf else float('nan'),
            'initial_fallback_used': bool(initial_meta.get('initial_fallback_used', False)),
            'initial_fallback_mode': str(initial_meta.get('initial_fallback_mode', 'primary')),
            'initial_plan_attempts': int(initial_meta.get('initial_plan_attempts', 1)),
            'method': 'wind_risk_adaptive',
        }
        if debug_trace:
            if len(current_segment) > 1:
                segment_paths.append(np.array(current_segment))
            info['debug_trace'] = {
                'positions': np.array(trace_positions) if trace_positions else np.empty((0, 3)),
                'min_ttc': np.array(trace_min_ttc),
                'min_clearance': np.array(trace_min_clearance),
                'wind_risk_score': np.array(trace_wind_risk),
                'adaptive_threshold': np.array(trace_adaptive_threshold),
                'trigger_positions': np.array(trigger_positions) if trigger_positions else np.empty((0, 3)),
                'segment_paths': segment_paths,
            }
        return display_path, info

    def plan_planner_only(self, noise_std=0.0, start=None, end=None,
                          cruise_speed_exec=10.0, dt_step=0.2,
                          debug_trace=False):
        """Phase G: Planner-Only ablation —— 沿初始 plan_single 路径走完，
        **禁用 trigger 重规划**，但**必须使用与 Distance/TTC 完全相同的 _step_kinematics**。
        info schema 与 plan_with_event_trigger / plan_with_ttc_trigger 对齐。
        """
        env_snap = self.terrain.snapshot()
        plan_t0 = time.perf_counter()
        path = self._plan_single_calm(noise_std=noise_std, start=start, end=end)
        initial_plan_ms = (time.perf_counter() - plan_t0) * 1000
        if path is None:
            self.terrain.restore(env_snap)
            return None, _empty_info(initial_plan_ms, method='planner_only')

        end = self._last_end.copy()
        arrive_r = PlannerConfig.ARRIVE_RADIUS
        capture_radius = 0.5 * cruise_speed_exec * dt_step
        alpha_wind = float(getattr(self.terrain.wind, 'alpha_wind', 1.0)) \
            if self.terrain.wind is not None else 1.0

        pos = path[0].copy()
        flown = [pos.copy()]
        wp_idx = 1
        total_steps = 0
        online_collision = False
        wind_along_track_buf = []
        wind_cross_track_buf = []
        cross_track_drift = 0.0
        ref_corridor = path.copy()

        if self.terrain.wind is not None:
            v_wind0 = self.terrain.wind.wind_at(pos, 0.0)
            wind_speed = float(np.linalg.norm(v_wind0[:2]))
            wind_dir_deg = float(np.degrees(np.arctan2(v_wind0[1], v_wind0[0])))
        else:
            wind_speed = 0.0
            wind_dir_deg = 0.0

        sim_t = 0.0
        while total_steps < 5000 and wp_idx < len(path):
            target_wp = path[wp_idx]
            if self.terrain.wind is not None:
                v_wind = self.terrain.wind.wind_at(pos, sim_t)
            else:
                v_wind = np.zeros(3, dtype=float)
            p_next, v_cmd = _step_kinematics(
                pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind)
            sim_t += dt_step
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if self.terrain.wind is not None:
                self.terrain.wind.update(dt_step)
            pos = p_next
            flown.append(pos.copy())
            total_steps += 1

            if wind_speed > 1e-6:
                cmd_speed = float(np.linalg.norm(v_cmd[:2]))
                if cmd_speed > 1e-6:
                    t_hat = v_cmd[:2] / cmd_speed
                    n_hat = np.array([-t_hat[1], t_hat[0]])
                    wind_along_track_buf.append(float(np.dot(v_wind[:2], t_hat)))
                    wind_cross_track_buf.append(float(np.dot(v_wind[:2], n_hat)))
            cross_track_drift = max(cross_track_drift,
                                    _point_to_polyline_dist(pos, ref_corridor))

            if np.linalg.norm(pos - end) < arrive_r:
                break
            if np.linalg.norm(pos - target_wp) < capture_radius:
                wp_idx += 1
                if wp_idx >= len(path):
                    break

            if self.terrain.is_collision(pos[0], pos[1], pos[2]):
                online_collision = True
                break
            for nfz in getattr(self.terrain, 'no_fly_zones', []):
                if nfz.violation(pos) > 0:
                    online_collision = True
                    break
            if online_collision:
                break
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                if thr.is_collision(pos[0], pos[1], pos[2]):
                    online_collision = True
                    break
            if online_collision:
                break

        executed_path = np.array(flown)
        display_path = _clean_path(executed_path.copy(), end, arrive_r)
        display_path = _los_prune(display_path, self.terrain)
        display_path = _resample_uniform(display_path, spacing=2.0, terrain=self.terrain)
        arrived = (not online_collision) and np.linalg.norm(executed_path[-1] - end) < arrive_r
        collision = online_collision
        self.terrain.restore(env_snap)

        info = {
            'trigger_count': 0,
            'cruise_ratio': 1.0,
            'replan_rate': 0.0,
            'plan_time_ms': initial_plan_ms,
            'replan_time_ms': 0.0,
            'total_steps': total_steps,
            'arrived': arrived,
            'collision': collision,
            'timeout': (not arrived and not collision),
            'failure_mode': 'success' if arrived else ('collision' if collision else 'timeout'),
            'replan_success_count': 0,
            'replan_fail_count': 0,
            'executed_path': executed_path,
            'static_trigger_count': 0,
            'dynamic_trigger_count': 0,
            'imminent_guard_count': 0,
            'cooldown_suppressed_count': 0,
            'wind_speed': wind_speed,
            'wind_dir_deg': wind_dir_deg,
            'wind_along_track': float(np.mean(wind_along_track_buf)) if wind_along_track_buf else 0.0,
            'wind_cross_track': float(np.mean(wind_cross_track_buf)) if wind_cross_track_buf else 0.0,
            'cross_track_drift': float(cross_track_drift),
            'ttc_trigger_slack_s_mean': float('nan'),
            'ttc_trigger_slack_s_min': float('nan'),
            'method': 'planner_only',
        }
        return display_path, info

    def plan_always_replan(self, noise_std=0.0, replan_interval=5,
                           start=None, end=None):
        """Legacy 消融：每隔 replan_interval 步强制重规划（无 trigger 判据）。

        Phase B 后端使用共享 _step_kinematics 执行。保留接口供
        run_experiment_rl.py 的 TAP-Periodic baseline 调用。
        """
        env_snap = self.terrain.snapshot()
        plan_t0 = time.perf_counter()
        path = self._plan_single_calm(noise_std=noise_std, start=start, end=end)
        initial_plan_ms = (time.perf_counter() - plan_t0) * 1000
        if path is None:
            self.terrain.restore(env_snap)
            return None, _empty_info(initial_plan_ms, method='periodic')

        end = self._last_end.copy()
        arrive_r = PlannerConfig.ARRIVE_RADIUS
        cruise_speed_exec = 10.0
        dt_step = 0.2
        capture_radius = 0.5 * cruise_speed_exec * dt_step
        alpha_wind = float(getattr(self.terrain.wind, 'alpha_wind', 1.0)) \
            if self.terrain.wind is not None else 1.0

        pos = path[0].copy()
        flown = [pos.copy()]
        trigger_count = 0
        current_path = path
        wp_idx = 1
        total_steps = 0
        replan_time_ms = 0.0
        online_collision = False
        sim_t = 0.0

        while total_steps < 5000 and wp_idx < len(current_path):
            target_wp = current_path[wp_idx]
            if self.terrain.wind is not None:
                v_wind = self.terrain.wind.wind_at(pos, sim_t)
            else:
                v_wind = np.zeros(3, dtype=float)
            p_next, _ = _step_kinematics(
                pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind)
            sim_t += dt_step
            for thr in getattr(self.terrain, 'dynamic_threats', []):
                thr.update(dt_step)
            if self.terrain.wind is not None:
                self.terrain.wind.update(dt_step)
            pos = p_next
            flown.append(pos.copy())
            total_steps += 1

            if np.linalg.norm(pos - end) < arrive_r:
                break
            if np.linalg.norm(pos - target_wp) < capture_radius:
                wp_idx += 1
                if wp_idx >= len(current_path):
                    break

            if self.terrain.is_collision(pos[0], pos[1], pos[2]):
                online_collision = True
                break

            if total_steps % replan_interval == 0:
                trigger_count += 1
                replan_t0 = time.perf_counter()
                new_path = self._replan_from(pos, noise_std)
                replan_time_ms += (time.perf_counter() - replan_t0) * 1000
                if new_path is not None and len(new_path) > 1:
                    current_path = new_path
                    wp_idx = 1
                    continue

        result = np.array(flown)
        result_disp = _clean_path(result.copy(), end, arrive_r)
        result_disp = _los_prune(result_disp, self.terrain)
        result_disp = _resample_uniform(result_disp, spacing=2.0, terrain=self.terrain)
        arrived = (not online_collision) and np.linalg.norm(result[-1] - end) < arrive_r
        collision = online_collision
        cruise_ratio = 1.0 - (trigger_count / max(total_steps, 1))
        replan_rate = trigger_count / max(total_steps, 1)
        self.terrain.restore(env_snap)

        return result_disp, {
            'trigger_count': trigger_count,
            'cruise_ratio': cruise_ratio,
            'replan_rate': replan_rate,
            'plan_time_ms': initial_plan_ms,
            'replan_time_ms': replan_time_ms,
            'total_steps': total_steps,
            'arrived': arrived,
            'collision': collision,
            'timeout': (not arrived and not collision),
            'failure_mode': 'success' if arrived else ('collision' if collision else 'timeout'),
            'executed_path': result,
        }

    def _replan_from(self, pos, noise_std=0.0, inherit_yaw=None):
        """从任意位置重新规划到终点。可继承上段航向避免接缝突变。
        保留当前动态威胁位置（不重置到 t=0）。

        Phase A: 使用 Terrain.snapshot/restore 统一管理环境状态。
        env 内部 reset() 会把威胁推回 t=0；用 snapshot/restore 把它们拨回当前。
        """
        env_snap = self.terrain.snapshot()

        # L1 (wind-blind) 默认行为：env rollout 期间临时屏蔽 wind。
        # L2 (wind-aware) 分支：actor 吃风分量，必须保留 terrain.wind；
        # 由外层 snapshot/restore 保证 total_t 与威胁状态在重规划后回卷。
        saved_wind = getattr(self.terrain, 'wind', None)
        if not self.wind_aware:
            self.terrain.wind = None
        try:
            env = WaypointPlannerEnv(
                self.terrain,
                start=tuple(pos), end=tuple(self._last_end),
                step_size=PlannerConfig.STEP_SIZE,
                max_theta=PlannerConfig.MAX_THETA,
                max_phi=PlannerConfig.MAX_PHI,
                max_steps=PlannerConfig.MAX_PLANNING_STEPS,
                arrive_radius=PlannerConfig.ARRIVE_RADIUS,
                z_min=PlannerConfig.Z_MIN, z_max=PlannerConfig.Z_MAX,
                hmap_size=PlannerConfig.HEIGHTMAP_SIZE,
                hmap_spacing=PlannerConfig.HEIGHTMAP_SPACING,
                sigma_progress=PlannerConfig.SIGMA_PROGRESS,
                r_arrive=PlannerConfig.R_ARRIVE,
                r_crash=PlannerConfig.R_CRASH,
                r_step=PlannerConfig.R_STEP,
                r_timeout=PlannerConfig.R_TIMEOUT,
                wind_aware=self.wind_aware,
                wind_risk_aware=self.wind_risk_aware,
                v_norm=PlannerConfig.WINDAWARE_V_NORM,
                wind_risk_horizon_s=PlannerConfig.WINDRISK_DRIFT_HORIZON_S,
                wind_risk_drift_norm=PlannerConfig.WINDRISK_DRIFT_NORM,
            )
            state = env.reset()
            # 把 env.reset() 重置的威胁/风状态拨回当前
            self.terrain.restore(env_snap)
            state = env._get_state()
            # 继承上段航向，消除 replan 接缝处的航向突变
            if inherit_yaw is not None:
                env.current_yaw = inherit_yaw
                state = env._get_state()
            done = False
            while not done:
                action = self.actor.get_action(state, noise_std=noise_std)
                state, _, done, info = env.step(action)

            if info.get('arrived', False):
                raw = env.get_full_path()
                raw = _clean_path(raw, env.end, env.arrive_radius)
                raw = _los_prune(raw, self.terrain)
                self.terrain.restore(env_snap)
                self.terrain.wind = saved_wind
                return _resample_uniform(raw, spacing=2.0, terrain=self.terrain)
            return None
        finally:
            self.terrain.restore(env_snap)
            self.terrain.wind = saved_wind

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    @staticmethod
    def _simple_objectives(path):
        """轻量目标计算 (不依赖 UAVPathProblem): f1=路径长度, f2=高度和。"""
        diffs = np.diff(path, axis=0)
        f1 = np.sum(np.linalg.norm(diffs, axis=1))
        f2 = np.sum(path[:, 2])
        return np.array([f1, f2])


# ======================================================================
# Non-dominated sorting (minimal)
# ======================================================================

def _non_dominated_mask(objs):
    """返回布尔掩码: True = 非支配解。所有目标最小化。"""
    n = len(objs)
    mask = np.ones(n, dtype=bool)
    for i in range(n):
        if not mask[i]:
            continue
        for j in range(n):
            if i == j or not mask[j]:
                continue
            # j 是否支配 i? (j ≤ i on all, j < i on at least one)
            if np.all(objs[j] <= objs[i]) and np.any(objs[j] < objs[i]):
                mask[i] = False
                break
    return mask


def _los_collision(terrain, p1, p2, step=1.0):
    """线段碰撞检测：地形 + NFZ（不含 ThreatSource 软代价区）。"""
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


def _los_prune(path, terrain, step=1.0):
    """贪心视线拉直：跳过无碰撞的中间路径点（RRT*/PRM 标准后处理）。"""
    path = np.array(path, dtype=float)
    if len(path) < 3:
        return path
    pruned = [path[0]]
    i = 0
    while i < len(path) - 1:
        best_j = i + 1
        for j in range(len(path) - 1, i + 1, -1):
            if not _los_collision(terrain, path[i], path[j], step=step):
                best_j = j
                break
        pruned.append(path[best_j])
        i = best_j
    return np.array(pruned)


def _clean_path(path, end, arrive_radius):
    """
    纯几何后处理：截断终点后的多余拖尾（解决神龙摆尾）。
    不做激进的 loop removal，避免误删合法弯道。
    """
    path = np.array(path, dtype=float)
    end = np.array(end, dtype=float)

    # 终点截断：找首次进入 arrive_radius*2 的点，丢弃后续
    dists = np.linalg.norm(path - end, axis=1)
    threshold = arrive_radius * 2.0
    inside = np.where(dists <= threshold)[0]
    if len(inside) > 0:
        cut = inside[0]
        # 保留截断点之前的路径 + 线性插值到终点（保持平滑）
        if cut + 1 < len(path):
            path = path[:cut + 2]  # 多保留一个点用于方向连续
        # 末尾用短程线性插值吸附到终点
        path[-1] = end

    return path


def _resample_uniform(path, spacing=2.0, terrain=None):
    """等距重采样路径, 消除 Waypoint 段接缝处的方向突变。"""
    # 预处理：合并水平距离极小的连续点（退化 Bézier 段）
    cleaned = [path[0]]
    for i in range(1, len(path)):
        xy_dist = np.linalg.norm(path[i, :2] - cleaned[-1][:2])
        if xy_dist > 0.5:  # 水平距离 > 0.5m 才保留
            cleaned.append(path[i])
    # 确保终点保留
    if np.linalg.norm(cleaned[-1] - path[-1]) > 0.01:
        cleaned.append(path[-1])
    path = np.array(cleaned)

    diffs = np.diff(path, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total_len = cum[-1]
    if total_len < spacing:
        return path

    n_pts = max(3, int(total_len / spacing))
    targets = np.linspace(0.0, total_len, n_pts)
    resampled = np.zeros((n_pts, 3))
    seg_idx = 0
    for i, d in enumerate(targets):
        while seg_idx < len(seg_lens) - 1 and cum[seg_idx + 1] < d:
            seg_idx += 1
        seg_start_d = cum[seg_idx]
        sl = seg_lens[seg_idx]
        t = (d - seg_start_d) / sl if sl > 1e-12 else 0.0
        t = np.clip(t, 0.0, 1.0)
        resampled[i] = path[seg_idx] * (1 - t) + path[seg_idx + 1] * t

    # 确保起终点精确
    resampled[0] = path[0]
    resampled[-1] = path[-1]

    # 5-point moving average × 10 passes (保留首尾)
    smoothed = resampled.copy()
    for _pass in range(10):
        prev = smoothed.copy()
        for i in range(2, len(smoothed) - 2):
            smoothed[i] = (prev[i-2] + prev[i-1] + prev[i] + prev[i+1] + prev[i+2]) / 5.0
        # 边缘点: 3-point
        if len(smoothed) > 2:
            smoothed[1] = (prev[0] + prev[1] + prev[2]) / 3.0
            smoothed[-2] = (prev[-3] + prev[-2] + prev[-1]) / 3.0
        smoothed[0] = resampled[0]
        smoothed[-1] = resampled[-1]

    # z 坐标额外平滑 30 passes
    for _pass in range(30):
        prev_z = smoothed[:, 2].copy()
        for i in range(1, len(smoothed) - 1):
            smoothed[i, 2] = (prev_z[i - 1] + prev_z[i] + prev_z[i + 1]) / 3.0
        smoothed[0, 2] = resampled[0, 2]
        smoothed[-1, 2] = resampled[-1, 2]

    # 最终必须在 evaluate_path 使用的分辨率上消除 pitch 违反
    # evaluate_path 会 resample 到 50 pts，所以我们在这里先模拟该过程并修正
    smoothed = _enforce_pitch_constraint(smoothed, max_delta_deg=38.0)
    # 平滑可能将路径推入障碍物，碰撞复检
    if terrain is not None:
        smoothed = _resample_collision_recheck(smoothed, terrain)
    return smoothed


def _resample_collision_recheck(path, terrain, max_shift=3.0):
    """平滑后碰撞复检：对偏移过大导致碰撞的点回撤到安全位置。"""
    if terrain is None:
        return path
    nfzs = getattr(terrain, 'nfzs', [])
    for i in range(1, len(path) - 1):
        pt = path[i]
        hit = terrain.is_collision(pt[0], pt[1], pt[2])
        if not hit:
            for nfz in nfzs:
                if nfz.contains(pt[0], pt[1]):
                    hit = True
                    break
        if hit:
            # 尝试逐步提升 z 来脱离碰撞
            for dz in np.arange(1.0, max_shift + 1.0, 1.0):
                pt_up = pt.copy()
                pt_up[2] += dz
                safe = not terrain.is_collision(pt_up[0], pt_up[1], pt_up[2])
                if safe:
                    for nfz in nfzs:
                        if nfz.contains(pt_up[0], pt_up[1]):
                            safe = False
                            break
                if safe:
                    path[i] = pt_up
                    break
    return path


def _enforce_pitch_constraint(path, max_delta_deg=38.0, max_iters=50):
    """迭代修正 z 坐标，确保相邻段 pitch 变化 < max_delta_deg。"""
    from problem.uav_problem import _resample_path
    # 在 200-pt 分辨率上修正（原 50-pt 导致路径被粗采样为折线）
    pts = _resample_path(path, 200)
    max_dp = np.deg2rad(max_delta_deg)

    for _it in range(max_iters):
        worst = 0.0
        for i in range(1, len(pts) - 1):
            v1 = pts[i] - pts[i - 1]
            v2 = pts[i + 1] - pts[i]
            h1 = np.linalg.norm(v1[:2])
            h2 = np.linalg.norm(v2[:2])
            if h1 < 1e-12 or h2 < 1e-12:
                continue
            p1 = np.arctan2(v1[2], h1)
            p2 = np.arctan2(v2[2], h2)
            dp = abs(p2 - p1)
            if dp > worst:
                worst = dp
            if dp > max_dp:
                # 将当前点 z 推向邻居的线性插值
                t = h1 / (h1 + h2) if (h1 + h2) > 1e-12 else 0.5
                z_linear = pts[i - 1, 2] * (1 - t) + pts[i + 1, 2] * t
                # 混合系数: 违反越大，越强烈地推向线性插值
                alpha = min(0.8, (dp - max_dp) / dp)
                pts[i, 2] = (1 - alpha) * pts[i, 2] + alpha * z_linear
        if worst <= max_dp:
            break

    # 恢复首尾
    pts[0] = path[0]
    pts[-1] = path[-1]
    return pts
