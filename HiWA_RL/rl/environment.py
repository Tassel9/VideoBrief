"""
UAV 路径段平滑环境 (Segment-Level) —— 运动学动作空间版本 v2
分层规划架构：RL 只负责在 MOEA 生成的相邻航路点之间插入子步，
使段内路径满足可行性（避碰、避边界、运动学约束），不优化目标函数。

动作空间（运动学模型）：
  action[0] → Δyaw   ∈ [-1, 1]，映射到 [-max_turn, +max_turn]
  action[1] → Δpitch ∈ [-1, 1]，映射到 [-8°, +8°]
  RL 每步沿当前航向前进固定步长，天然生成弧线轨迹。

状态表征 10 维：
  [0]    到段终点距离（动态归一化 dist/seg_len）
  [1]    yaw 误差 sin
  [2]    yaw 误差 cos
  [3]    高度差归一化
  [4]    当前 pitch 归一化
  [5:9]  4 方向雷达地形感知 (前/后/左/右 归一化距离)
"""
import numpy as np


class UAVSegmentEnv:
    """
    段级 RL 环境 —— 从 waypoint_A 飞到 waypoint_B，插入 sub_steps 个子节点。
    奖励仅基于可行性（碰撞、边界、平滑、到达），不含多目标加权。
    """

    def __init__(self, terrain, step_size=2.0, max_steps=100, max_turn_angle=18.0, capture_radius=4.0):
        self.terrain = terrain
        self.step_size = step_size
        self.max_steps = max_steps
        self.sub_steps = 0
        self.capture_radius = capture_radius
        self.clearance_threshold = 8.0
        self.radar_threshold = 5.0
        self._cached_radar = None
        self.z_clip_min = 8.0
        self.z_clip_max = 120.0
        self.max_yaw_rad = np.deg2rad(max_turn_angle)
        self.max_pitch_rad = np.deg2rad(8.0)
        self.abs_pitch_limit = np.deg2rad(45.0)

        # 段端点（每次 reset 时设置）
        self.seg_start = None
        self.seg_end = None
        self.seg_len = 1.0  # 缓存段长度，用于动态归一化
        self.current_pos = None
        self.step_count = 0
        self.path = []

        # 运动学状态
        self.current_yaw = 0.0
        self.current_pitch = 0.0

        # 动作记忆（用于平滑度惩罚）
        self.prev_delta_yaw = 0.0

        # 累计曲率追踪（v4: 抑制段内绕弯）
        self.cumulative_yaw_change = 0.0

    @property
    def state_dim(self):
        return 10  # 5D 基础 + 4D 雷达 + 1D 垂直净空

    @property
    def action_dim(self):
        return 2

    def reset(self, seg_start, seg_end, initial_heading=None):
        """
        重置到新的段，初始化运动学状态
        """
        self.seg_start = np.array(seg_start, dtype=float)
        self.seg_end = np.array(seg_end, dtype=float)
        self.current_pos = self.seg_start.copy()
        self.step_count = 0
        self.path = [self.seg_start.copy()]

        delta = self.seg_end - self.seg_start
        seg_len_3d = np.linalg.norm(delta)
        self.seg_len = max(seg_len_3d, 1e-6)  # 缓存段长度

        # 动态步数：3倍冗余
        self.sub_steps = int(seg_len_3d / self.step_size) * 3
        self.sub_steps = max(self.sub_steps, 10)
        self.sub_steps = min(self.sub_steps, 200)

        if initial_heading is not None:
            self.current_yaw = initial_heading[0]
            self.current_pitch = np.clip(initial_heading[1],
                                         np.deg2rad(-8.0),
                                         np.deg2rad(8.0))
        else:
            # 默认对准终点方向
            seg_len_2d = np.sqrt(delta[0] ** 2 + delta[1] ** 2)
            self.current_yaw = np.arctan2(delta[1], delta[0])
            self.current_pitch = np.arctan2(delta[2], seg_len_2d + 1e-8)
            self.current_pitch = np.clip(self.current_pitch,
                                         np.deg2rad(-8.0),
                                         np.deg2rad(8.0))

        self.prev_delta_yaw = 0.0
        self.cumulative_yaw_change = 0.0
        self._cached_radar = None
        return self._get_state()

    # ---- 辅助函数 ----
    @staticmethod
    def wrap_angle(angle):
        return (angle + np.pi) % (2 * np.pi) - np.pi

    # ---- 雷达感知 ----
    def _radar_sensing(self, pos, num_dirs=4, max_range=30.0):
        """
        4 方向水平雷达：前/后/左/右（agent 坐标系）。
        返回归一化距离 [0, 1]，0=紧贴地形，1=无障碍。
        """
        cos_y = np.cos(self.current_yaw)
        sin_y = np.sin(self.current_yaw)
        directions = np.array([
            [ cos_y,  sin_y, 0],   # 前（agent 朝向）
            [-cos_y, -sin_y, 0],   # 后
            [-sin_y,  cos_y, 0],   # 左
            [ sin_y, -cos_y, 0],   # 右
        ], dtype=float)
        radar = np.ones(num_dirs)
        probe_step = 2.0
        n_samples = int(max_range / probe_step)
        skybridges = getattr(self.terrain, 'skybridges', [])
        for d_idx, d_vec in enumerate(directions):
            for s in range(1, n_samples + 1):
                probe = pos + d_vec * probe_step * s
                px = np.clip(probe[0], self.terrain.x_range[0], self.terrain.x_range[1])
                py = np.clip(probe[1], self.terrain.y_range[0], self.terrain.y_range[1])
                th = self.terrain.get_height(px, py)
                # skybridge 补偿：如果 probe 水平落入 skybridge 且 UAV 在其高度范围内
                for sb in skybridges:
                    if (sb.x_range[0] <= px <= sb.x_range[1] and
                            sb.y_range[0] <= py <= sb.y_range[1] and
                            sb.z_base <= pos[2] <= sb.z_top):
                        th = max(th, sb.z_top)
                if pos[2] - th < self.radar_threshold:
                    radar[d_idx] = (s * probe_step) / max_range
                    break
        return radar

    def _get_state(self):
        """10维归一化状态：5D基础 + 4D雷达 + 1D垂直净空"""
        vec = self.seg_end - self.current_pos
        dist = np.linalg.norm(vec)

        target_yaw = np.arctan2(vec[1], vec[0])
        xy_dist = np.sqrt(vec[0]**2 + vec[1]**2)
        target_pitch = np.arctan2(vec[2], xy_dist + 1e-8)

        yaw_error = self.wrap_angle(target_yaw - self.current_yaw)

        # 4方向雷达（优先使用缓存）
        radar = self._cached_radar if self._cached_radar is not None else self._radar_sensing(self.current_pos)

        # 垂直净空（F1）— skybridge 补偿
        terrain_h = self.terrain.get_height(self.current_pos[0], self.current_pos[1])
        obstacle_h = terrain_h
        for sb in getattr(self.terrain, 'skybridges', []):
            if (sb.x_range[0] <= self.current_pos[0] <= sb.x_range[1] and
                    sb.y_range[0] <= self.current_pos[1] <= sb.y_range[1] and
                    sb.z_base <= self.current_pos[2]):
                obstacle_h = max(obstacle_h, sb.z_top)
        clearance = self.current_pos[2] - obstacle_h
        norm_clearance = np.clip(clearance / 30.0, 0.0, 1.0)

        return np.array([
            np.clip(dist / self.seg_len, 0.0, 2.0) / 2.0,  # [0] 动态归一化距离 [0,1]
            np.sin(yaw_error),                                # [1] yaw误差sin
            np.cos(yaw_error),                                # [2] yaw误差cos
            np.clip(vec[2] / 50.0, -1.0, 1.0),              # [3] 高度差
            self.current_pitch / (np.pi / 4),                 # [4] pitch归一化
            radar[0],                                         # [5] 雷达-前
            radar[1],                                         # [6] 雷达-后
            radar[2],                                         # [7] 雷达-左
            radar[3],                                         # [8] 雷达-右
            norm_clearance,                                   # [9] 垂直净空
        ], dtype=np.float32)

    def step(self, action):
        """
        执行一步运动学移动。
        """
        self.step_count += 1
        action = np.clip(action, -1.0, 1.0)

        previous_distance = np.linalg.norm(self.seg_end - self.current_pos)
        prev_yaw = self.current_yaw

        # 运动学：单步最大 18° yaw, 8° pitch
        max_yaw_step = self.max_yaw_rad     # 18°
        max_pitch_step = self.max_pitch_rad  # 8°

        delta_yaw = np.clip(action[0] * max_yaw_step, -max_yaw_step, max_yaw_step)
        delta_pitch = np.clip(action[1] * max_pitch_step, -max_pitch_step, max_pitch_step)

        new_yaw = self.wrap_angle(self.current_yaw + delta_yaw)
        new_pitch = np.clip(self.current_pitch + delta_pitch,
                            -np.deg2rad(20.0), np.deg2rad(20.0))

        cos_p = np.cos(new_pitch)
        sin_p = np.sin(new_pitch)
        cos_y = np.cos(new_yaw)
        sin_y = np.sin(new_yaw)

        move_vec = np.array([
            self.step_size * cos_p * cos_y,
            self.step_size * cos_p * sin_y,
            self.step_size * sin_p,
        ])

        new_pos = self.current_pos + move_vec

        # 边界裁剪（XYZ 统一，Z 与检测对齐消除死亡陷阱 D6）
        x_range_size = self.terrain.x_range[1] - self.terrain.x_range[0]
        x_margin = x_range_size * 0.05
        y_range_size = self.terrain.y_range[1] - self.terrain.y_range[0]
        y_margin = y_range_size * 0.05
        new_pos[0] = np.clip(new_pos[0],
                             self.terrain.x_range[0] + x_margin,
                             self.terrain.x_range[1] - x_margin)
        new_pos[1] = np.clip(new_pos[1],
                             self.terrain.y_range[0] + y_margin,
                             self.terrain.y_range[1] - y_margin)
        new_pos[2] = np.clip(new_pos[2], self.z_clip_min, self.z_clip_max)

        # 更新运动学状态
        self.current_yaw = new_yaw
        self.current_pitch = new_pitch
        self.current_pos = new_pos
        self.path.append(self.current_pos.copy())

        # 缓存雷达感知结果（供 _get_state 和 Z 引导复用）
        self._cached_radar = self._radar_sensing(self.current_pos)

        # ============ 奖励计算 ============
        reward = 0.0
        done = False

        current_distance = np.linalg.norm(self.seg_end - self.current_pos)
        rel_pos = self.seg_end - self.current_pos
        target_yaw = np.arctan2(rel_pos[1], rel_pos[0])
        yaw_error = self.wrap_angle(target_yaw - self.current_yaw)

        # --- 安全检查（必须在成功判定之前！）---

        # 碰撞检测（完整版：地形 + 建筑侧面 + skybridge）
        if self.terrain.is_collision(self.current_pos[0], self.current_pos[1], self.current_pos[2]):
            done = True
            return self._get_state(), reward - 50.0, done, {'reason': 'collision'}

        # clearance 独立计算，用于净空惩罚和状态向量
        terrain_h = self.terrain.get_height(self.current_pos[0], self.current_pos[1])
        clearance = self.current_pos[2] - terrain_h

        # 净空连续惩罚（碰撞前的梯度信号）
        if clearance < self.clearance_threshold:
            reward -= (self.clearance_threshold - clearance) * 0.5

        # 背对目标（>150°）
        if abs(yaw_error) > np.deg2rad(150.0):
            done = True
            return self._get_state(), reward - 50.0, done, {'reason': 'wrong_direction'}

        # --- 成功到达判定 ---
        if current_distance < self.capture_radius:
            reward += 100.0
            done = True
            return self._get_state(), reward, done, {'reason': 'success'}

        # --- 过程奖励（6 项精简版 v5）---

        # 1. 进度奖励（seg_len 归一化，主驱动力）
        progress = previous_distance - current_distance
        reward += (progress / self.seg_len) * 10.0

        # 2. 对齐奖励：cos(yaw_error)
        reward += np.cos(yaw_error) * 1.0

        # 3. Jerk 惩罚（仅抑制急转，系数削弱）
        if self.step_count > 1:
            smoothness_penalty = abs(delta_yaw - self.prev_delta_yaw) * 1.0
            reward -= smoothness_penalty

        self.cumulative_yaw_change += abs(delta_yaw)

        self.prev_delta_yaw = delta_yaw

        step_reward = np.clip(reward, -100.0, 200.0)

        # --- 超时终止 + 终端奖励（seg_len 归一化）---
        if self.step_count >= self.sub_steps:
            done = True
            dist_to_end = np.linalg.norm(self.seg_end - self.current_pos)
            terminal_reward = 100.0 * np.exp(-dist_to_end / (self.seg_len * 0.15))
            return self._get_state(), step_reward + terminal_reward, done, {
                'reason': 'max_steps', 'dist_to_end': dist_to_end}

        return self._get_state(), step_reward, done, {}

    def get_sub_path(self):
        """返回段内生成的子路径点（不含段起点）"""
        return [p.copy() for p in self.path[1:]]
