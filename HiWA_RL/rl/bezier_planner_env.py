"""
BezierPlannerEnv — 上层 Bézier Planner 环境。

Planner 每步输出 6D 动作 (3 个控制点的 body-frame 柱坐标)，
生成三次 Bézier 曲线并采样路径点，直接检测碰撞和计算 reward。
训练时不运行下层 Navigator，推理时可选叠加段级细化。

State (37D):
  [0-2]  pos_xyz / domain_range
  [3-4]  goal_direction_body (forward, lateral)
  [5]    goal_altitude_diff / z_range
  [6]    dist_to_goal / diagonal
  [7]    planning_progress
  [8]    current_clearance / z_range
  [9-33] 5×5 axis-aligned heightmap (terrain_h - uav_z) / z_range
  [34]   nfz_forward (body-frame, 最近 NFZ 前方分量)
  [35]   nfz_lateral (body-frame, 最近 NFZ 侧向分量)
  [36]   nfz_proximity (接近度, 0=远 1=贴边)

Action (6D, body frame):
  For n=1,2,3:
    θ_n = action[2n-2] * π       body-frame 水平偏转角
    Δh_n = action[2n-1] * MAX_DH 高度偏移
"""

import numpy as np

_EPS = 1e-8


class BezierPlannerEnv:
    """上层 Bézier 路径规划环境。"""

    def __init__(self, terrain, start=None, end=None,
                 bezier_range=60.0, bezier_samples=20, max_dh=15.0,
                 max_steps=15, arrive_radius=10.0,
                 z_min=5.0, z_max=120.0,
                 hmap_size=5, hmap_spacing=15.0,
                 sigma_progress=1.0, sigma_safe=2.0,
                 sigma_smooth=-0.3, sigma_height=-0.4,
                 r_arrive=50.0, r_crash=-50.0, r_step=-0.2,
                 r_timeout=-15.0,
                 safety_threshold=5.0):

        self.terrain = terrain
        self.start = np.array(start or (10, 10, 40), dtype=float)
        self.end = np.array(end or (490, 490, 40), dtype=float)

        self.bezier_range = bezier_range
        self.bezier_samples = bezier_samples
        self.max_dh = max_dh
        self.max_steps = max_steps
        self.arrive_radius = arrive_radius
        self.z_min = z_min
        self.z_max = z_max
        self.z_range = z_max - z_min

        self.hmap_size = hmap_size
        self.hmap_spacing = hmap_spacing

        # Reward coefficients
        self.sigma_progress = sigma_progress
        self.sigma_safe = sigma_safe
        self.sigma_smooth = sigma_smooth
        self.sigma_height = sigma_height
        self.r_arrive = r_arrive
        self.r_crash = r_crash
        self.r_step = r_step
        self.r_timeout = r_timeout
        self.safety_threshold = safety_threshold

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
        self.step_count = 0
        self.dist_initial = 0.0
        self.accumulated_path = []
        self.accumulated_length = 0.0  # 跟踪累计弧长

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def state_dim(self):
        return 9 + self.hmap_size ** 2 + 3  # 9 + 25 + 3(NFZ) = 37

    @property
    def action_dim(self):
        return 6

    # ------------------------------------------------------------------
    # Reset / Step
    # ------------------------------------------------------------------

    def reset(self, start=None, end=None):
        """重置 episode。"""
        if start is not None:
            self.start = np.array(start, dtype=float)
        if end is not None:
            self.end = np.array(end, dtype=float)

        # 还原动态威胁初始位置 (防止跨 episode 漂移)
        # 快照存在 terrain 对象上，保证跨 env 实例持久化
        dyn_threats = getattr(self.terrain, 'dynamic_threats', [])
        if not hasattr(self.terrain, '_initial_threat_state'):
            # 首次 reset: 记录初始快照到 terrain
            self.terrain._initial_threat_state = [
                (thr.center.copy(), thr.velocity.copy()) for thr in dyn_threats
            ]
        else:
            for thr, (c0, v0) in zip(dyn_threats, self.terrain._initial_threat_state):
                thr.center[:] = c0
                thr.velocity[:] = v0

        self.current_pos = self.start.copy()
        delta = self.end - self.start
        self.current_yaw = np.arctan2(delta[1], delta[0])
        self.step_count = 0
        self.dist_initial = np.linalg.norm(delta)
        self.accumulated_path = [self.start.copy()]
        self.accumulated_length = 0.0
        return self._get_state()

    def step(self, action):
        """
        执行一步 Bézier 规划。

        Returns: (state, reward, done, info)
        """
        action = np.clip(np.asarray(action, dtype=float), -1.0, 1.0)
        self.step_count += 1

        dist_before = np.linalg.norm(self.end - self.current_pos)

        # 1. 解码动作 → 世界坐标控制点
        ctrl_pts = self._decode_action(action)

        # 2. 生成 Bézier 曲线采样点
        path_pts = self._bezier_curve(self.current_pos, ctrl_pts,
                                      self.bezier_samples)
        path_pts = self._clip_path_z(path_pts)  # 消除 z 浮点溢出

        # 3. 碰撞检测（逐点：地形 + NFZ + 动态威胁 + 高度界）
        collision = False
        safe_idx = len(path_pts) - 1
        nfz_list = getattr(self.terrain, 'no_fly_zones', [])
        dyn_threats = getattr(self.terrain, 'dynamic_threats', [])
        # 动态威胁时间步进（Bézier 段约 ~3s 飞行时间，等分到采样点）
        dt_per_sample = 3.0 / max(len(path_pts), 1)
        for i, pt in enumerate(path_pts):
            # 先推进动态威胁位置
            for thr in dyn_threats:
                thr.update(dt_per_sample)
            if self.terrain.is_collision(pt[0], pt[1], pt[2]):
                collision = True
                safe_idx = max(0, i - 1)
                break
            # 禁飞区碰撞
            for nfz in nfz_list:
                if nfz.violation(pt) > 0:
                    collision = True
                    break
            if collision:
                safe_idx = max(0, i - 1)
                break
            # 动态威胁碰撞
            for thr in dyn_threats:
                if thr.is_collision(pt[0], pt[1], pt[2]):
                    collision = True
                    break
            if collision:
                safe_idx = max(0, i - 1)
                break

        # 截断到最后一个安全点
        valid_pts = path_pts[:safe_idx + 1]
        if len(valid_pts) < 2:
            valid_pts = np.array([self.current_pos.copy()])

        # 4. 更新位置和航向
        endpoint = valid_pts[-1]
        if len(valid_pts) >= 2:
            seg = valid_pts[-1] - valid_pts[-2]
            self.current_yaw = np.arctan2(seg[1], seg[0])
        self.current_pos = endpoint.copy()

        # 追加路径点（跳过第一个，避免与上段终点重复）
        for pt in valid_pts[1:]:
            self.accumulated_path.append(pt.copy())

        # 累加弧长
        if len(valid_pts) >= 2:
            seg_arclength = np.sum(np.linalg.norm(
                np.diff(valid_pts, axis=0), axis=1))
            self.accumulated_length += seg_arclength

        # 5. 计算到终点距离
        dist_after = np.linalg.norm(self.end - self.current_pos)

        # 6. 到达判定 (检查曲线上所有采样点, 解决 60m 固定步长越过目标的问题)
        arrived = dist_after < self.arrive_radius
        if not arrived and len(valid_pts) >= 2:
            dists_to_goal = np.linalg.norm(valid_pts - self.end, axis=1)
            min_dist_idx = int(dists_to_goal.argmin())
            min_dist = dists_to_goal[min_dist_idx]
            if min_dist < self.arrive_radius:
                arrived = True
                # 将 agent 吸附到曲线上最接近目标的点
                self.current_pos = valid_pts[min_dist_idx].copy()
                dist_after = min_dist
                # 截断路径到吸附点 (不多走)
                self.accumulated_path = self.accumulated_path[:-(len(valid_pts) - 1 - min_dist_idx) or None]

        # 7. 如果到达, 记录实际终点位置（不传送到 END）
        if arrived:
            # 追加当前实际位置作为路径终点, 不跳过碰撞检测
            pass

        # 8. 计算 reward (精简版: progress + smooth + crash/arrive)
        reward, reward_info = self._compute_reward(
            valid_pts, dist_before, dist_after, collision, arrived)

        # 9. 终止条件
        done = collision or arrived or self.step_count >= self.max_steps

        # 超时终端: 距离加权惩罚 + Gaussian proximity bonus (Markov-safe)
        if not collision and not arrived and self.step_count >= self.max_steps:
            ratio = dist_after / (self.dist_initial + _EPS)
            r_timeout = self.r_timeout * ratio                              # 没前进→-5; 到了90%→-0.5
            r_proximity = 5.0 * np.exp(-dist_after**2 / (2 * 100.0**2))    # σ=100m
            reward += r_timeout + r_proximity
            reward_info['r_timeout'] = r_timeout
            reward_info['r_proximity'] = r_proximity

        info = {
            'collision': collision,
            'arrived': arrived,
            'dist_to_goal': dist_after,
            'path_segment': valid_pts,
            'step': self.step_count,
            **reward_info,
        }

        return self._get_state(), reward, done, info

    def get_full_path(self):
        """返回累计完整路径 (K, 3)。"""
        return np.array(self.accumulated_path)

    # ------------------------------------------------------------------
    # Action decoding
    # ------------------------------------------------------------------

    def _decode_action(self, action):
        """6D body-frame 动作 → 3 个世界坐标控制点 (3, 3)。"""
        ctrl_pts = np.zeros((3, 3))
        max_theta = np.pi / 4.0   # ±45° 前向锥体，抑制蛇形振荡
        for n in range(3):
            theta_body = action[2 * n] * max_theta  # body-frame 水平偏转
            dh = action[2 * n + 1] * self.max_dh     # 高度偏移

            r_n = (n + 1) / 3.0 * self.bezier_range  # 固定径向间距
            world_angle = self.current_yaw + theta_body

            ctrl_pts[n, 0] = self.current_pos[0] + r_n * np.cos(world_angle)
            ctrl_pts[n, 1] = self.current_pos[1] + r_n * np.sin(world_angle)
            ctrl_pts[n, 2] = np.clip(self.current_pos[2] + dh,
                                     self.z_min, self.z_max)

        # 裁剪 XY 到地形边界（留 1% margin）
        x_margin = (self.x_range[1] - self.x_range[0]) * 0.01
        y_margin = (self.y_range[1] - self.y_range[0]) * 0.01
        ctrl_pts[:, 0] = np.clip(ctrl_pts[:, 0],
                                 self.x_range[0] + x_margin,
                                 self.x_range[1] - x_margin)
        ctrl_pts[:, 1] = np.clip(ctrl_pts[:, 1],
                                 self.y_range[0] + y_margin,
                                 self.y_range[1] - y_margin)
        return ctrl_pts

    # ------------------------------------------------------------------
    # Bézier curve
    # ------------------------------------------------------------------

    @staticmethod
    def _bezier_curve(origin, ctrl_pts, n_samples):
        """
        三次 Bézier 曲线: B(t) = (1-t)³O + 3(1-t)²t·P1 + 3(1-t)t²·P2 + t³·P3
        Returns: (n_samples, 3) 路径点 (不含 origin)。
        """
        P0 = origin
        P1, P2, P3 = ctrl_pts[0], ctrl_pts[1], ctrl_pts[2]

        ts = np.linspace(0, 1, n_samples + 1)[1:]  # 排除 t=0 (= origin)
        t = ts[:, None]  # (n_samples, 1)
        omt = 1.0 - t

        pts = (omt ** 3) * P0 + 3 * (omt ** 2) * t * P1 + \
              3 * omt * (t ** 2) * P2 + (t ** 3) * P3
        return pts  # (n_samples, 3)

    def _clip_path_z(self, pts):
        """将 Bézier 采样点的 z 坐标 clip 到 [z_min, z_max], 消除浮点溢出。"""
        pts[:, 2] = np.clip(pts[:, 2], self.z_min, self.z_max)
        return pts

    # ------------------------------------------------------------------
    # Reward
    # ------------------------------------------------------------------

    def _compute_reward(self, valid_pts, dist_before, dist_after,
                        collision, arrived):
        """计算当前步 reward (5 项: progress + step + crash/arrive + smooth)。"""
        info = {}
        reward = 0.0

        # --- 1. 进度奖励 (potential-based shaping, 主驱动力) ---
        r_progress = self.sigma_progress * (dist_before - dist_after) / (
            self.dist_initial + _EPS)
        info['r_progress'] = r_progress

        # --- 2. 步数代价 (驱动短路径, 区分 L 形 vs 穿隙) ---
        r_step = self.r_step
        info['r_step'] = r_step

        # --- 3. 碰撞: 叠加 progress + step 保留方向性梯度 ---
        if collision:
            info['r_crash'] = self.r_crash
            return r_progress + r_step + self.r_crash, info

        # --- 4. 到达 ---
        if arrived:
            reward += self.r_arrive
            info['r_arrive'] = self.r_arrive

        reward += r_progress + r_step

        # --- 5. 路径平滑度 (Bézier 曲率) ---
        if len(valid_pts) >= 3:
            curvature = self._mean_curvature(valid_pts)
            r_smooth = self.sigma_smooth * curvature
            reward += r_smooth
            info['r_smooth'] = r_smooth

        return reward, info

    @staticmethod
    def _mean_curvature(pts):
        """计算路径平均曲率 (转角之和 / 段数)。"""
        if len(pts) < 3:
            return 0.0
        total = 0.0
        count = 0
        for i in range(len(pts) - 2):
            v1 = pts[i + 1] - pts[i]
            v2 = pts[i + 2] - pts[i + 1]
            n1 = np.linalg.norm(v1)
            n2 = np.linalg.norm(v2)
            if n1 > _EPS and n2 > _EPS:
                cos_a = np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0)
                total += np.arccos(cos_a)
                count += 1
        return total / max(count, 1)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _get_state(self):
        """构建 34D 状态向量 (body frame)。"""
        pos = self.current_pos
        goal = self.end

        # [0-2] 归一化位置
        s_pos = np.array([
            (pos[0] - self.x_range[0]) / (self.x_range[1] - self.x_range[0]),
            (pos[1] - self.y_range[0]) / (self.y_range[1] - self.y_range[0]),
            (pos[2] - self.z_min) / (self.z_range + _EPS),
        ])

        # [3-4] goal direction in body frame (forward, lateral)
        dx = goal[0] - pos[0]
        dy = goal[1] - pos[1]
        dist_2d = np.sqrt(dx ** 2 + dy ** 2) + _EPS
        # 旋转到 body frame
        cos_yaw = np.cos(self.current_yaw)
        sin_yaw = np.sin(self.current_yaw)
        forward = (dx * cos_yaw + dy * sin_yaw) / dist_2d   # 前方分量
        lateral = (-dx * sin_yaw + dy * cos_yaw) / dist_2d  # 侧向分量
        s_goal_body = np.array([forward, lateral])

        # [5] goal altitude difference
        dz = goal[2] - pos[2]
        s_goal_dz = np.clip(dz / (self.z_range + _EPS), -1.0, 1.0)

        # [6] normalized distance to goal
        dist_3d = np.linalg.norm(goal - pos)
        s_dist = np.clip(dist_3d / self.domain_diag, 0.0, 1.0)

        # [7] planning progress
        s_progress = self.step_count / self.max_steps

        # [8] current clearance (建筑 + 天桥, 含 2m margin)
        obstacle_h = self.terrain.get_height(pos[0], pos[1])
        for b in self.terrain.buildings:
            if (b.x_range[0] - 2 <= pos[0] <= b.x_range[1] + 2 and
                b.y_range[0] - 2 <= pos[1] <= b.y_range[1] + 2):
                obstacle_h = max(obstacle_h, b.height)
        for sb in getattr(self.terrain, 'skybridges', []):
            if (sb.x_range[0] - 2 <= pos[0] <= sb.x_range[1] + 2 and
                sb.y_range[0] - 2 <= pos[1] <= sb.y_range[1] + 2):
                obstacle_h = max(obstacle_h, sb.z_top)
        clearance = pos[2] - obstacle_h
        s_clearance = np.clip(clearance / (self.z_range + _EPS), 0.0, 1.0)

        # [9-33] 5×5 body-frame heightmap
        hmap = self._sample_heightmap(pos)

        # [34-36] 最近 NFZ 特征 (body frame)
        s_nfz = self._get_nfz_features(pos)

        state = np.concatenate([
            s_pos,          # 3
            s_goal_body,    # 2
            [s_goal_dz],    # 1
            [s_dist],       # 1
            [s_progress],   # 1
            [s_clearance],  # 1
            hmap,           # 25
            s_nfz,          # 3  (NFZ: forward, lateral, proximity)
        ])  # total = 37
        return state.astype(np.float32)

    def _sample_heightmap(self, pos):
        """
        Body-frame 5×5 高度图 (以机头方向为 +i 轴)。
        返回 (25,) 数组: (obstacle_h - uav_z) / z_range，归一化到约 [-1, 1]。
        正值 → 障碍高于 UAV（危险），负值 → 障碍低于 UAV（安全）。

        网格坐标 (i, j) 先旋转到世界坐标系再采样，
        使 Agent 的观测始终相对于自身航向，与 body-frame 动作一致。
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
                # body-frame 偏移: i → 前方, j → 左侧 (标准数学旋转)
                # j=0,1 → 机体右侧, j=3,4 → 机体左侧
                di = (i - half) * sp   # forward
                dj = (j - half) * sp   # lateral (j+ = left)
                # 旋转到世界坐标系
                wx = pos[0] + di * cos_yaw - dj * sin_yaw
                wy = pos[1] + di * sin_yaw + dj * cos_yaw
                # 裁剪到地形边界
                wx = np.clip(wx, self.x_range[0], self.x_range[1])
                wy = np.clip(wy, self.y_range[0], self.y_range[1])

                # 地面 + 建筑高度 (含 2m 碰撞 margin, 与 is_collision 一致)
                th = self.terrain.get_height(wx, wy)
                for b in self.terrain.buildings:
                    if (b.x_range[0] - 2 <= wx <= b.x_range[1] + 2 and
                        b.y_range[0] - 2 <= wy <= b.y_range[1] + 2):
                        th = max(th, b.height)

                # 天桥高度 (get_height 已不包含天桥，需单独感知)
                for sb in skybridges:
                    if (sb.x_range[0] - 2 <= wx <= sb.x_range[1] + 2 and
                        sb.y_range[0] - 2 <= wy <= sb.y_range[1] + 2):
                        th = max(th, sb.z_top)

                hmap[i * K + j] = (th - pos[2]) / (self.z_range + _EPS)

        return np.clip(hmap, -1.0, 1.0)

    def _get_nfz_features(self, pos):
        """
        最近 NFZ 的 body-frame 特征 (3D)。

        [0] nfz_forward:  NFZ 方向在 body-frame 的前方分量 [-1, 1]
        [1] nfz_lateral:  NFZ 方向在 body-frame 的侧向分量 [-1, 1]
        [2] nfz_proximity: 归一化接近度 [0, 1]，0=远/无NFZ，1=在边界上
        """
        nfz_list = getattr(self.terrain, 'no_fly_zones', [])
        if not nfz_list:
            return np.zeros(3, dtype=np.float32)

        # 找最近 NFZ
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

        # 旋转到 body frame
        cos_yaw = np.cos(self.current_yaw)
        sin_yaw = np.sin(self.current_yaw)
        nfz_fwd = (dx * cos_yaw + dy * sin_yaw) / d2d
        nfz_lat = (-dx * sin_yaw + dy * cos_yaw) / d2d

        # 接近度: 用 sigmoid-like 映射, 感知范围 ~150m
        sense_range = 150.0
        gap = max(best_dist, 0.0)
        proximity = np.clip(1.0 - gap / sense_range, 0.0, 1.0)

        return np.array([nfz_fwd, nfz_lat, proximity], dtype=np.float32)
