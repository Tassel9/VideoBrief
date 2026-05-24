"""
WaypointPlannerEnv — 上层 Waypoint Planner 环境。

Planner 每步输出 2D 动作 (Δθ, Δφ) 极坐标增量，
以固定步长 30m 生成一个航点，直线碰撞检测，计算 reward。
替代 BezierPlannerEnv，解决 Bézier 凸包 + 固定 50m 步长的穿隙硬约束。

State (37D / 39D / 42D):
  [0-2]  pos_xyz / domain_range
  [3-4]  goal_direction_body (forward, lateral)
  [5]    goal_altitude_diff / z_range
  [6]    dist_to_goal / diagonal
  [7]    planning_progress
  [8]    current_clearance / z_range
  [9-33] 5×5 axis-aligned heightmap (terrain_h - uav_z) / z_range
  [34]   nfz_forward (body-frame)
  [35]   nfz_lateral (body-frame)
  [36]   nfz_proximity
  [37-38] optional body-frame wind components
  [39-41] optional wind-risk features

Action (2D, body frame):
  Δθ_norm ∈ [-1, 1]  →  Δθ = Δθ_norm × MAX_THETA  (水平偏转)
  Δφ_norm ∈ [-1, 1]  →  Δφ = Δφ_norm × MAX_PHI    (俯仰角)
"""

import numpy as np

_EPS = 1e-8


class WaypointPlannerEnv:
    """上层 Waypoint 路径规划环境 (2D 动作 + 固定步长)。"""

    def __init__(self, terrain, start=None, end=None,
                 step_size=30.0,
                 max_theta=np.pi / 4, max_phi=np.pi / 12,
                 max_steps=35, arrive_radius=10.0,
                 z_min=5.0, z_max=120.0,
                 hmap_size=5, hmap_spacing=25.0,
                 sigma_progress=8.0,
                 r_arrive=10.0, r_crash=-10.0, r_step=-0.3,
                 r_timeout=-5.0,
                 cruise_speed=15.0,
                 wind_aware=False,
                 wind_risk_aware=False,
                 v_norm=6.0,
                 wind_risk_horizon_s=2.0,
                 wind_risk_drift_norm=12.0):

        # L2 wind-aware: state_dim 37→39 by appending body-frame wind components.
        # L3 wind-risk: 39→42 by appending crosswind risk features.
        self.wind_risk_aware = bool(wind_risk_aware)
        self.wind_aware = bool(wind_aware) or self.wind_risk_aware
        self.v_norm = float(v_norm)
        self.wind_risk_horizon_s = float(wind_risk_horizon_s)
        self.wind_risk_drift_norm = max(float(wind_risk_drift_norm), 1e-6)

        self.terrain = terrain
        self._start_cfg = start   # None → 每 episode 随机采样
        self._end_cfg = end
        self.start = np.array(start, dtype=float) if start is not None else None
        self.end = np.array(end, dtype=float) if end is not None else None

        self.step_size = step_size
        self.max_theta = max_theta
        self.max_phi = max_phi
        self.max_steps = max_steps
        self.arrive_radius = arrive_radius
        self.z_min = z_min
        self.z_max = z_max
        self.z_range = z_max - z_min

        self.hmap_size = hmap_size
        self.hmap_spacing = hmap_spacing

        # Reward coefficients
        self.sigma_progress = sigma_progress
        self.r_arrive = r_arrive
        self.r_crash = r_crash
        self.r_step = r_step
        self.r_timeout = r_timeout

        # 动态威胁时间推进
        self.cruise_speed = cruise_speed
        self.flight_time_per_step = step_size / cruise_speed  # 2.0s @30m/15m/s

        # 观测 margin 与碰撞检测一致 (2.0 + uav_radius)
        self._obs_margin = 2.0 + getattr(terrain, 'uav_radius', 3.0)

        # Domain info
        self.x_range = terrain.x_range
        self.y_range = terrain.y_range
        self.domain_diag = np.sqrt(
            (self.x_range[1] - self.x_range[0]) ** 2 +
            (self.y_range[1] - self.y_range[0]) ** 2 +
            self.z_range ** 2
        )

        # Episode state
        self.current_pos = None
        self.current_yaw = 0.0
        self.current_pitch = 0.0
        self.step_count = 0
        self.dist_initial = 0.0
        self.accumulated_path = []

        # 持久 RNG (保证每 episode 采样不同, 跨 episode 不重复)
        self._rng = np.random.default_rng()

    # ------------------------------------------------------------------
    # Random start/end sampling
    # ------------------------------------------------------------------

    def _sample_free_point(self):
        """在域内随机采样一个无碰撞点 (z 在 z_min+10 ~ z_max-10 之间)。"""
        margin = (self.x_range[1] - self.x_range[0]) * 0.02
        for _ in range(500):
            x = self._rng.uniform(self.x_range[0] + margin, self.x_range[1] - margin)
            y = self._rng.uniform(self.y_range[0] + margin, self.y_range[1] - margin)
            z = self._rng.uniform(self.z_min + 10, self.z_max - 10)
            if not self.terrain.is_collision(x, y, z):
                return np.array([x, y, z], dtype=float)
        # fallback: 域中心高空
        return np.array([(self.x_range[0] + self.x_range[1]) / 2,
                         (self.y_range[0] + self.y_range[1]) / 2,
                         self.z_max - 10], dtype=float)

    def _has_obstacle_between(self, p1, p2, n_check=30):
        """检查 p1→p2 直线上是否至少有一个碰撞点 (即中间有障碍物)。"""
        for i in range(1, n_check):
            t = i / n_check
            pt = p1 * (1 - t) + p2 * t
            if self.terrain.is_collision(pt[0], pt[1], pt[2]):
                return True
        return False

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def state_dim(self):
        # 9 + 25(hmap) + 3(NFZ) + wind tail = 37 / 39 / 42
        wind_tail = 2 if self.wind_aware else 0
        risk_tail = 3 if self.wind_risk_aware else 0
        return 9 + self.hmap_size ** 2 + 3 + wind_tail + risk_tail

    @property
    def action_dim(self):
        return 2

    # ------------------------------------------------------------------
    # Reset / Step
    # ------------------------------------------------------------------

    def reset(self, start=None, end=None):
        """重置 episode。start/end=None 且构造时也为 None 时随机采样。

        随机模式保证:
          1. 每 episode 采样不同 (持久 RNG, 无固定种子)
          2. 起终点距离 > 域对角线 30%
          3. 起终点直线之间至少穿过一个障碍物
        """
        if start is not None:
            self.start = np.array(start, dtype=float)
        elif self._start_cfg is None:
            self.start = self._sample_free_point()
        if end is not None:
            self.end = np.array(end, dtype=float)
        elif self._end_cfg is None:
            min_dist = 0.3 * np.sqrt(
                (self.x_range[1] - self.x_range[0]) ** 2 +
                (self.y_range[1] - self.y_range[0]) ** 2)
            for _ in range(300):
                pt = self._sample_free_point()
                if np.linalg.norm(pt - self.start) < min_dist:
                    continue
                if not self._has_obstacle_between(self.start, pt):
                    continue
                self.end = pt
                break
            else:
                # fallback: 仅保证距离, 放宽障碍物约束
                for _ in range(100):
                    pt = self._sample_free_point()
                    if np.linalg.norm(pt - self.start) >= min_dist:
                        self.end = pt
                        break
                else:
                    self.end = self._sample_free_point()

        # 还原动态威胁初始位置 (防止跨 episode 漂移)
        dyn_threats = getattr(self.terrain, 'dynamic_threats', [])
        if not hasattr(self.terrain, '_initial_threat_state'):
            self.terrain._initial_threat_state = [
                (thr.center.copy(), thr.velocity.copy()) for thr in dyn_threats
            ]
        else:
            for thr, (c0, v0) in zip(dyn_threats,
                                     self.terrain._initial_threat_state):
                thr.center[:] = c0
                thr.velocity[:] = v0

        self.current_pos = self.start.copy()
        delta = self.end - self.start
        self.current_yaw = np.arctan2(delta[1], delta[0])
        self.current_pitch = 0.0
        self.step_count = 0
        self.dist_initial = np.linalg.norm(delta)
        self.accumulated_path = [self.start.copy()]
        return self._get_state()

    def step(self, action):
        """
        执行一步 Waypoint 规划。

        action: (2,) → [Δθ_norm, Δφ_norm] ∈ [-1, 1]
        Returns: (state, reward, done, info)
        """
        action = np.clip(np.asarray(action, dtype=float), -1.0, 1.0)
        self.step_count += 1

        dist_before = np.linalg.norm(self.end - self.current_pos)

        # 1. 解码动作 → 下一个航点
        d_theta = action[0] * self.max_theta
        d_phi = action[1] * self.max_phi

        new_yaw = self.current_yaw + d_theta
        new_pitch = np.clip(self.current_pitch + d_phi,
                            -self.max_phi, self.max_phi)

        # 运动学: 球坐标增量
        dx = self.step_size * np.cos(new_pitch) * np.cos(new_yaw)
        dy = self.step_size * np.cos(new_pitch) * np.sin(new_yaw)
        dz = self.step_size * np.sin(new_pitch)

        next_pos = self.current_pos + np.array([dx, dy, dz])

        # 1.5 风扰：air-relative commanded displacement 已通过 (dx,dy,dz) 给出，
        #         风只改变 ground-frame 位移。env.t 用 step_count*dt（dt=flight_time_per_step）。
        #         ASAC 状态保持 wind-blind（不进 state），仅执行层吃风。
        if getattr(self.terrain, 'wind', None) is not None:
            dt = self.flight_time_per_step
            env_t = (self.step_count - 1) * dt
            v_wind = self.terrain.wind.wind_at(self.current_pos, env_t)
            alpha_w = float(getattr(self.terrain.wind, 'alpha_wind', 1.0))
            next_pos = next_pos + alpha_w * v_wind * dt
            self.terrain.wind.update(dt)

        # Z 裁剪
        next_pos[2] = np.clip(next_pos[2], self.z_min, self.z_max)

        # XY 裁剪 (留 1% margin)
        x_margin = (self.x_range[1] - self.x_range[0]) * 0.01
        y_margin = (self.y_range[1] - self.y_range[0]) * 0.01
        next_pos[0] = np.clip(next_pos[0],
                              self.x_range[0] + x_margin,
                              self.x_range[1] - x_margin)
        next_pos[1] = np.clip(next_pos[1],
                              self.y_range[0] + y_margin,
                              self.y_range[1] - y_margin)

        # 2. 碰撞检测: cur→next 直线采样
        n_samples = max(15, int(self.step_size / 1.5))
        collision = False
        safe_pos = self.current_pos.copy()

        nfz_list = getattr(self.terrain, 'no_fly_zones', [])
        dyn_threats = getattr(self.terrain, 'dynamic_threats', [])
        dt_per_sample = self.flight_time_per_step / max(n_samples, 1)

        for i in range(1, n_samples + 1):
            t = i / n_samples
            pt = self.current_pos * (1 - t) + next_pos * t

            # 动态威胁时间推进
            for thr in dyn_threats:
                thr.update(dt_per_sample)

            # 地形+建筑碰撞
            if self.terrain.is_collision(pt[0], pt[1], pt[2]):
                collision = True
                break

            # NFZ 碰撞
            for nfz in nfz_list:
                if nfz.violation(pt) > 0:
                    collision = True
                    break
            if collision:
                break

            # 动态威胁碰撞
            for thr in dyn_threats:
                if thr.is_collision(pt[0], pt[1], pt[2]):
                    collision = True
                    break
            if collision:
                break

            safe_pos = pt.copy()

        # 3. 更新位置和航向
        if collision:
            self.current_pos = safe_pos.copy()
        else:
            self.current_pos = next_pos.copy()

        self.current_yaw = new_yaw
        self.current_pitch = new_pitch

        self.accumulated_path.append(self.current_pos.copy())

        # 4. 距离计算
        dist_after = np.linalg.norm(self.end - self.current_pos)

        # 5. 到达判定 (检查移动路径上的所有采样点)
        arrived = dist_after < self.arrive_radius
        if not arrived:
            # 检查路径上是否有采样点经过终点附近
            for i in range(1, n_samples + 1):
                t = i / n_samples
                pt = (self.accumulated_path[-2] * (1 - t) +
                      self.current_pos * t)
                if np.linalg.norm(pt - self.end) < self.arrive_radius:
                    arrived = True
                    self.current_pos = pt.copy()
                    dist_after = np.linalg.norm(pt - self.end)
                    # 替换最后一个路径点为实际到达位置
                    self.accumulated_path[-1] = pt.copy()
                    break

        # 6. 计算 reward
        reward, reward_info = self._compute_reward(
            dist_before, dist_after, collision, arrived)

        # 7. 终止条件
        done = collision or arrived or self.step_count >= self.max_steps

        # 超时终端惩罚
        if not collision and not arrived and self.step_count >= self.max_steps:
            ratio = dist_after / (self.dist_initial + _EPS)
            r_timeout = self.r_timeout * ratio
            r_proximity = 5.0 * np.exp(-dist_after ** 2 / (2 * 100.0 ** 2))
            reward += r_timeout + r_proximity
            reward_info['r_timeout'] = r_timeout
            reward_info['r_proximity'] = r_proximity

        info = {
            'collision': collision,
            'arrived': arrived,
            'dist_to_goal': dist_after,
            'step': self.step_count,
            **reward_info,
        }

        return self._get_state(), reward, done, info

    def get_full_path(self):
        """返回累计完整路径 (K, 3)。"""
        return np.array(self.accumulated_path)

    # ------------------------------------------------------------------
    # Reward
    # ------------------------------------------------------------------

    def _compute_reward(self, dist_before, dist_after, collision, arrived):
        """计算当前步 reward (4 项: progress + step + crash/arrive)。"""
        info = {}
        reward = 0.0

        # 1. 进度奖励
        r_progress = self.sigma_progress * (dist_before - dist_after) / (
            self.dist_initial + _EPS)
        info['r_progress'] = r_progress

        # 2. 步数代价
        r_step = self.r_step
        info['r_step'] = r_step

        # 3. 碰撞: 纯惩罚，不保留 progress/step 梯度（避免早期碰撞 < 超时的自杀激励）
        if collision:
            info['r_crash'] = self.r_crash
            return self.r_crash, info

        # 4. 到达
        if arrived:
            reward += self.r_arrive
            info['r_arrive'] = self.r_arrive

        reward += r_progress + r_step

        return reward, info

    # ------------------------------------------------------------------
    # State (与 BezierPlannerEnv 完全相同的 37D)
    # ------------------------------------------------------------------

    def _get_state(self):
        """构建 37D 状态向量 (body frame)。"""
        pos = self.current_pos
        goal = self.end

        # [0-2] 归一化位置
        s_pos = np.array([
            (pos[0] - self.x_range[0]) / (self.x_range[1] - self.x_range[0]),
            (pos[1] - self.y_range[0]) / (self.y_range[1] - self.y_range[0]),
            (pos[2] - self.z_min) / (self.z_range + _EPS),
        ])

        # [3-4] goal direction in body frame
        dx = goal[0] - pos[0]
        dy = goal[1] - pos[1]
        dist_2d = np.sqrt(dx ** 2 + dy ** 2) + _EPS
        cos_yaw = np.cos(self.current_yaw)
        sin_yaw = np.sin(self.current_yaw)
        forward = (dx * cos_yaw + dy * sin_yaw) / dist_2d
        lateral = (-dx * sin_yaw + dy * cos_yaw) / dist_2d
        s_goal_body = np.array([forward, lateral])

        # [5] goal altitude difference
        dz = goal[2] - pos[2]
        s_goal_dz = np.clip(dz / (self.z_range + _EPS), -1.0, 1.0)

        # [6] normalized distance to goal
        dist_3d = np.linalg.norm(goal - pos)
        s_dist = np.clip(dist_3d / self.domain_diag, 0.0, 1.0)

        # [7] planning progress
        s_progress = self.step_count / self.max_steps

        # [8] current clearance
        obstacle_h = self.terrain.get_height(pos[0], pos[1])
        m = self._obs_margin
        for b in self.terrain.buildings:
            if (b.x_range[0] - m <= pos[0] <= b.x_range[1] + m and
                    b.y_range[0] - m <= pos[1] <= b.y_range[1] + m):
                obstacle_h = max(obstacle_h, b.height)
        for sb in getattr(self.terrain, 'skybridges', []):
            if (sb.x_range[0] - m <= pos[0] <= sb.x_range[1] + m and
                    sb.y_range[0] - m <= pos[1] <= sb.y_range[1] + m and
                    pos[2] >= sb.z_base - m):
                obstacle_h = max(obstacle_h, sb.z_top)
        clearance = pos[2] - obstacle_h
        s_clearance = np.clip(clearance / (self.z_range + _EPS), 0.0, 1.0)

        # [9-33] 5×5 body-frame heightmap
        hmap = self._sample_heightmap(pos)

        # [34-36] 最近 NFZ 特征
        s_nfz = self._get_nfz_features(pos)

        # [37-38] body-frame wind components (wind_aware only)
        # [39-41] wind-risk features (wind_risk_aware only):
        #   abs_lateral_wind, predicted_crosswind_drift, risk_score
        if self.wind_aware:
            v_wind_body = np.zeros(2, dtype=np.float32)
            v_lat_mps = 0.0
            if getattr(self.terrain, 'wind', None) is not None:
                env_t = self.step_count * self.flight_time_per_step
                w3 = self.terrain.wind.wind_at(self.current_pos, env_t)
                cy = np.cos(self.current_yaw)
                sy = np.sin(self.current_yaw)
                vn = max(self.v_norm, 1e-6)
                v_along = (w3[0] * cy + w3[1] * sy) / vn
                v_lat_mps = float(-w3[0] * sy + w3[1] * cy)
                v_lat = v_lat_mps / vn
                v_wind_body[:] = (np.clip(v_along, -2.0, 2.0),
                                  np.clip(v_lat, -2.0, 2.0))
            tail = [v_wind_body]
            if self.wind_risk_aware:
                abs_lat = np.clip(abs(v_wind_body[1]) / 2.0, 0.0, 1.0)
                pred_drift_m = abs(v_lat_mps) * self.wind_risk_horizon_s
                pred_drift = np.clip(pred_drift_m / self.wind_risk_drift_norm,
                                     0.0, 1.0)
                risk_score = np.clip(0.5 * abs_lat + 0.5 * pred_drift,
                                     0.0, 1.0)
                tail.append(np.array([abs_lat, pred_drift, risk_score],
                                     dtype=np.float32))
        else:
            tail = []

        state = np.concatenate([
            s_pos,          # 3
            s_goal_body,    # 2
            [s_goal_dz],    # 1
            [s_dist],       # 1
            [s_progress],   # 1
            [s_clearance],  # 1
            hmap,           # 25
            s_nfz,          # 3
            *tail,          # 0 or 2
        ])  # total = 37 or 39
        return state.astype(np.float32)

    def _sample_heightmap(self, pos):
        """
        Body-frame 5×5 高度图。
        返回 (25,) 数组: (obstacle_h - uav_z) / z_range。
        """
        K = self.hmap_size
        sp = self.hmap_spacing
        hmap = np.zeros(K * K, dtype=np.float32)
        half = K // 2

        cos_yaw = np.cos(self.current_yaw)
        sin_yaw = np.sin(self.current_yaw)

        skybridges = getattr(self.terrain, 'skybridges', [])

        for i in range(K):
            for j in range(K):
                di = (i - half) * sp
                dj = (j - half) * sp
                wx = pos[0] + di * cos_yaw - dj * sin_yaw
                wy = pos[1] + di * sin_yaw + dj * cos_yaw
                wx = np.clip(wx, self.x_range[0], self.x_range[1])
                wy = np.clip(wy, self.y_range[0], self.y_range[1])

                th = self.terrain.get_height(wx, wy)
                for b in self.terrain.buildings:
                    if (b.x_range[0] - self._obs_margin <= wx <= b.x_range[1] + self._obs_margin and
                            b.y_range[0] - self._obs_margin <= wy <= b.y_range[1] + self._obs_margin):
                        th = max(th, b.height)

                for sb in skybridges:
                    if (sb.x_range[0] - self._obs_margin <= wx <= sb.x_range[1] + self._obs_margin and
                            sb.y_range[0] - self._obs_margin <= wy <= sb.y_range[1] + self._obs_margin and
                            pos[2] >= sb.z_base - self._obs_margin):
                        th = max(th, sb.z_top)

                hmap[i * K + j] = (th - pos[2]) / (self.z_range + _EPS)

        return np.clip(hmap, -1.0, 1.0)

    def _get_nfz_features(self, pos):
        """最近 NFZ 的 body-frame 特征 (3D)。"""
        nfz_list = getattr(self.terrain, 'no_fly_zones', [])
        if not nfz_list:
            return np.zeros(3, dtype=np.float32)

        best_dist = float('inf')
        best_nfz = None
        for nfz in nfz_list:
            d = np.sqrt((pos[0] - nfz.center_xy[0]) ** 2 +
                        (pos[1] - nfz.center_xy[1]) ** 2) - nfz.radius
            if d < best_dist:
                best_dist = d
                best_nfz = nfz

        dx = best_nfz.center_xy[0] - pos[0]
        dy = best_nfz.center_xy[1] - pos[1]
        d2d = np.sqrt(dx ** 2 + dy ** 2) + _EPS

        cos_yaw = np.cos(self.current_yaw)
        sin_yaw = np.sin(self.current_yaw)
        nfz_fwd = (dx * cos_yaw + dy * sin_yaw) / d2d
        nfz_lat = (-dx * sin_yaw + dy * cos_yaw) / d2d

        proximity = np.clip(1.0 - best_dist / 100.0, 0.0, 1.0)

        return np.array([nfz_fwd, nfz_lat, proximity], dtype=np.float32)
