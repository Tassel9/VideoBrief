"""
UAV 路径规划问题定义
决策变量编码：中间 D 个路径节点的 (x_i, z_i)，y轴均匀分布
目标函数：
  f1=路径长度(最小化)
  f2=飞行高度之和(最小化)  [论文 Eq.(3)]
  f3=路径平滑度(最小化，可选)
约束：路径不得穿越地形（硬约束）+ 禁飞区约束 + 转角约束
"""
import numpy as np
try:
    from scipy.interpolate import make_interp_spline
except ImportError:  # Optional fallback for lightweight smoke environments.
    make_interp_spline = None


def _resample_path(path, n_samples=50):
    """
    沿路径弧长等距重采样为固定 n_samples 个点。
    保证粗细路径在同一技尺下评估 threat_cost / constraint。
    """
    diffs = np.diff(path, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    cum_lens = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total_len = cum_lens[-1]
    if total_len < 1e-12:
        return np.tile(path[0], (n_samples, 1))

    target_dists = np.linspace(0.0, total_len, n_samples)
    resampled = np.zeros((n_samples, 3))
    seg_idx = 0
    for i, d in enumerate(target_dists):
        while seg_idx < len(seg_lens) - 1 and cum_lens[seg_idx + 1] < d:
            seg_idx += 1
        seg_start_d = cum_lens[seg_idx]
        seg_len = seg_lens[seg_idx]
        if seg_len < 1e-12:
            t = 0.0
        else:
            t = (d - seg_start_d) / seg_len
        t = np.clip(t, 0.0, 1.0)
        resampled[i] = path[seg_idx] * (1 - t) + path[seg_idx + 1] * t
    return resampled


def bspline_smooth(waypoints, n_trajectory):
    """
    B-spline 路径平滑 (论文 Eqs.7-10)。
    将 waypoints 平滑为 n_trajectory 个轨迹点。

    Parameters:
        waypoints: (D+2, 3) 含起终点的路径节点
        n_trajectory: int 输出轨迹点数量
    Returns:
        trajectory: (n_trajectory, 3) 平滑轨迹点
    """
    n_pts = len(waypoints)
    if n_pts < 2:
        return np.tile(waypoints[0], (n_trajectory, 1))
    if make_interp_spline is None:
        return _resample_path(waypoints, n_samples=n_trajectory)

    # 参数化：累计弧长
    diffs = np.diff(waypoints, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total = cum[-1]
    if total < 1e-12:
        return np.tile(waypoints[0], (n_trajectory, 1))

    # 归一化参数 t ∈ [0, 1]
    t_knots = cum / total

    # B-spline 阶数: 三次(k=3)，但点数不够时降阶
    k = min(3, n_pts - 1)

    # 对 x, y, z 各自拟合
    trajectory = np.zeros((n_trajectory, 3))
    t_eval = np.linspace(0.0, 1.0, n_trajectory)
    for dim in range(3):
        spl = make_interp_spline(t_knots, waypoints[:, dim], k=k)
        trajectory[:, dim] = spl(t_eval)

    return trajectory


class UAVPathProblem:
    """UAV 3D 路径规划多目标优化问题"""

    def __init__(self, terrain, start, end, num_waypoints=10,
                 z_min=5, z_max=120, threat_weight=1.0,
                 num_objectives=2, n_trajectory=None,
                 paper_mode=False):
        """
        Parameters:
            terrain: Terrain 对象
            start: 起点 (x, y, z)
            end:   终点 (x, y, z)
            num_waypoints: 中间路径节点数 D
            z_min: 飞行高度下限
            z_max: 飞行高度上限
            threat_weight: 威胁代价中的权重系数
            num_objectives: 目标数 (2 或 3)；3 时包含路径平滑度
            n_trajectory: B-spline 轨迹点数 (None=不使用B-spline)
            paper_mode: True时使用论文目标(f2=高度和), False时使用threat_cost
        """
        self.num_objectives = num_objectives
        self.terrain = terrain
        self.start = np.array(start, dtype=float)
        self.end = np.array(end, dtype=float)
        self.D = num_waypoints  # 中间节点数
        self.z_min = z_min
        self.z_max = z_max
        self.threat_weight = threat_weight
        self.n_trajectory = n_trajectory
        self.paper_mode = paper_mode

        # 决策变量维度：每个路径节点有 x 和 z 两个变量
        self.n_var = self.D * 2

        # 决策变量边界（加5%内缩边距防止边界利用）
        # x_i ∈ [x_range[0]+margin, x_range[1]-margin], z_i ∈ [z_min, z_max]
        x_margin = (self.terrain.x_range[1] - self.terrain.x_range[0]) * 0.05
        self.lb = np.zeros(self.n_var)
        self.ub = np.zeros(self.n_var)
        for i in range(self.D):
            self.lb[2 * i] = self.terrain.x_range[0] + x_margin    # x下界
            self.ub[2 * i] = self.terrain.x_range[1] - x_margin    # x上界
            self.lb[2 * i + 1] = self.z_min               # z下界
            self.ub[2 * i + 1] = self.z_max                # z上界

        # y轴均匀分布（固定）
        self.y_waypoints = np.linspace(
            self.start[1], self.end[1], self.D + 2
        )[1:-1]  # 去掉首尾（由start/end提供）

    def decode(self, x):
        """
        将决策变量解码为 3D 路径点序列
        Parameters:
            x: (n_var,) 决策变量
        Returns:
            path: (D+2, 3) 路径点 [start, waypoint1, ..., waypointD, end]
        """
        path = np.zeros((self.D + 2, 3))
        path[0] = self.start
        path[-1] = self.end

        for i in range(self.D):
            path[i + 1, 0] = x[2 * i]         # x
            path[i + 1, 1] = self.y_waypoints[i]  # y (固定)
            path[i + 1, 2] = x[2 * i + 1]     # z
        return path

    def get_trajectory(self, waypoints):
        """
        将 waypoints 通过 B-spline 平滑为轨迹点。
        若 n_trajectory 为 None 则直接返回 waypoints。
        """
        if self.n_trajectory is None:
            return waypoints
        return bspline_smooth(waypoints, self.n_trajectory)

    def path_length(self, path):
        """计算路径总长度（相邻点欧氏距离之和）"""
        diffs = np.diff(path, axis=0)
        segment_lengths = np.linalg.norm(diffs, axis=1)
        return np.sum(segment_lengths)

    def threat_cost(self, path, n_resample=50):
        """
        计算威胁代价（弧长重采样版）。
        无论输入路径有多少点，都先沿弧长重采样为固定 n_resample 个点，
        然后在这些点上计算威胁，保证粗细路径在同一尺度下公平比较。
        """
        pts = _resample_path(path, n_resample)
        total_threat = 0.0
        epsilon = 1.0

        for i in range(len(pts)):
            x, y, z = pts[i]
            terrain_h = self.terrain.get_height(x, y)
            clearance = z - terrain_h
            if clearance > 0:
                total_threat += self.threat_weight / (clearance + epsilon)
            else:
                total_threat += self.threat_weight * 100.0

        # 叠加额外威胁源 (ThreatSource)
        if hasattr(self.terrain, 'threat_sources'):
            for ts in self.terrain.threat_sources:
                for i in range(len(pts)):
                    total_threat += ts.get_threat(pts[i])

        return total_threat

    def path_smoothness(self, path):
        """
        计算路径平滑度代价（相邻段转角之和）
        转角越大 -> 代价越高 -> 对 UAV 机动性要求越高
        """
        total_angle = 0.0
        for i in range(1, len(path) - 1):
            v1 = path[i] - path[i - 1]
            v2 = path[i + 1] - path[i]
            norm1 = np.linalg.norm(v1)
            norm2 = np.linalg.norm(v2)
            if norm1 < 1e-12 or norm2 < 1e-12:
                continue
            cos_angle = np.clip(np.dot(v1, v2) / (norm1 * norm2), -1.0, 1.0)
            total_angle += np.arccos(cos_angle)
        return total_angle

    def energy_cost(self, path):
        """
        能耗模型：水平飞行 + 爬升/下降的额外能耗
        """
        total_energy = 0.0
        climb_weight = 1.5
        descend_weight = 0.8
        for i in range(len(path) - 1):
            dx = path[i + 1, 0] - path[i, 0]
            dy = path[i + 1, 1] - path[i, 1]
            dz = path[i + 1, 2] - path[i, 2]
            horizontal_dist = np.sqrt(dx ** 2 + dy ** 2)
            total_energy += horizontal_dist
            if dz > 0:
                total_energy += abs(dz) * climb_weight
            else:
                total_energy += abs(dz) * descend_weight
        return total_energy

    def constraint_violation(self, path, theta_h_max=60.0, theta_v_max=45.0,
                              dense_points=False):
        """
        计算约束违反度（硬约束）
        包含：地形碰撞、禁飞区、边界缓冲、水平/垂直转角约束
        Parameters:
            dense_points: True 时跳过段中间采样（轨迹点已足够密）
        Returns:
            cv: >= 0，0表示满足所有约束
        """
        total_cv = 0.0

        # 检查路径节点地形碰撞 (depth + is_collision 双重检查)
        for i in range(1, len(path) - 1):
            depth = self.terrain.get_collision_depth(
                path[i, 0], path[i, 1], path[i, 2]
            )
            total_cv += depth
            if depth == 0 and self.terrain.is_collision(
                    path[i, 0], path[i, 1], path[i, 2]):
                total_cv += 1.0  # is_collision 检测到但 depth 漏检

        # 检查线段中间采样点地形碰撞（非密集轨迹点时）
        if not dense_points:
            num_samples = 5
            for i in range(len(path) - 1):
                for t in np.linspace(0, 1, num_samples + 2)[1:-1]:
                    pt = path[i] * (1 - t) + path[i + 1] * t
                    depth = self.terrain.get_collision_depth(pt[0], pt[1], pt[2])
                    total_cv += depth
                    if depth == 0 and self.terrain.is_collision(pt[0], pt[1], pt[2]):
                        total_cv += 1.0

        # 禁飞区约束
        if hasattr(self.terrain, 'no_fly_zones'):
            for nfz in self.terrain.no_fly_zones:
                for i in range(len(path)):
                    total_cv += nfz.violation(path[i])

        # 边界缓冲区约束
        x_range_total = self.terrain.x_range[1] - self.terrain.x_range[0]
        border_margin = x_range_total * 0.05
        for i in range(1, len(path) - 1):
            dist_left = path[i, 0] - self.terrain.x_range[0]
            dist_right = self.terrain.x_range[1] - path[i, 0]
            min_border = min(dist_left, dist_right)
            if min_border < border_margin:
                total_cv += (border_margin - min_border)

        # 转角约束（水平 + 垂直）
        theta_h_rad = np.deg2rad(theta_h_max)
        theta_v_rad = np.deg2rad(theta_v_max)
        for i in range(1, len(path) - 1):
            v1 = path[i] - path[i - 1]
            v2 = path[i + 1] - path[i]
            n1 = np.linalg.norm(v1)
            n2 = np.linalg.norm(v2)
            if n1 < 1e-12 or n2 < 1e-12:
                continue
            # 水平转角
            v1_h = v1[:2]
            v2_h = v2[:2]
            n1_h = np.linalg.norm(v1_h)
            n2_h = np.linalg.norm(v2_h)
            if n1_h > 1e-12 and n2_h > 1e-12:
                cos_h = np.clip(np.dot(v1_h, v2_h) / (n1_h * n2_h), -1.0, 1.0)
                angle_h = np.arccos(cos_h)
                if angle_h > theta_h_rad:
                    total_cv += (angle_h - theta_h_rad)
            # 垂直转角
            pitch1 = np.arctan2(v1[2], np.linalg.norm(v1[:2]) + 1e-12)
            pitch2 = np.arctan2(v2[2], np.linalg.norm(v2[:2]) + 1e-12)
            delta_pitch = abs(pitch2 - pitch1)
            if delta_pitch > theta_v_rad:
                total_cv += (delta_pitch - theta_v_rad)

        return total_cv

    def evaluate(self, x):
        """
        评估一个个体
        Parameters:
            x: (n_var,) 决策变量
        Returns:
            objectives: (M,) 目标值
            cv: float 约束违反度
        """
        waypoints = self.decode(x)
        trajectory = self.get_trajectory(waypoints)
        dense = self.n_trajectory is not None

        f1 = self.path_length(trajectory)
        if self.paper_mode:
            f2 = np.sum(trajectory[:, 2])  # 论文 Eq.(3): f2 = Σ H_i
        else:
            f2 = self.threat_cost(trajectory)
        cv = self.constraint_violation(trajectory, dense_points=dense)

        if self.num_objectives >= 3:
            f3 = self.path_smoothness(trajectory)
            return np.array([f1, f2, f3]), cv

        return np.array([f1, f2]), cv

    def evaluate_path(self, path, n_resample=50):
        """
        直接评估一条路径（任意长度，用于 RL 细化后的重新评估）。
        f2/f3/cv 在弧长重采样后计算，保证与粗路径公平对比。
        """
        f1 = self.path_length(path)  # 用原始点计算精确长度
        resampled = _resample_path(path, n_resample)
        if self.paper_mode:
            f2 = np.sum(resampled[:, 2])  # 论文 Eq.(3)
        else:
            f2 = self.threat_cost(path, n_resample=n_resample)
        cv = self.constraint_violation(resampled, dense_points=True)
        if self.num_objectives >= 3:
            f3 = self.path_smoothness(resampled)
            return np.array([f1, f2, f3]), cv
        return np.array([f1, f2]), cv

    def adjust_constraints(self, individual, rng=None, max_attempts=10):
        """
        对违反约束的个体进行随机修复 (论文 Algorithm 1 第 12 行)。
        修复水平转角违约（x）和地形碰撞（z）。
        """
        if rng is None:
            rng = np.random.default_rng()
        theta_h_rad = np.deg2rad(60.0)
        for _ in range(max_attempts):
            path = self.decode(individual)
            cv = self.constraint_violation(path)
            if cv <= 0:
                break
            # --- 先修 x 转角（z 修复依赖 x 的地形高度）---
            for i in range(self.D):
                k = i + 1  # path index
                v1_h = path[k, :2] - path[k - 1, :2]
                v2_h = path[k + 1, :2] - path[k, :2]
                n1 = np.linalg.norm(v1_h)
                n2 = np.linalg.norm(v2_h)
                if n1 < 1e-12 or n2 < 1e-12:
                    continue
                cos_h = np.clip(np.dot(v1_h, v2_h) / (n1 * n2), -1.0, 1.0)
                angle_h = np.arccos(cos_h)
                if angle_h > theta_h_rad:
                    mid_x = (path[k - 1, 0] + path[k + 1, 0]) / 2.0
                    new_x = 0.4 * path[k, 0] + 0.6 * mid_x
                    individual[2 * i] = new_x
                    path[k, 0] = new_x  # 更新供后续点使用
            # --- 再修 z 碰撞 ---
            for i in range(self.D):
                wp = path[i + 1]
                terrain_h = self.terrain.get_height(wp[0], wp[1])
                min_h = terrain_h + self.terrain.safety_height
                if wp[2] < min_h:
                    individual[2 * i + 1] = min_h + rng.random() * 10.0
            individual[:] = np.clip(individual, self.lb, self.ub)
        return individual

    def evaluate_population(self, pop):
        """
        评估整个种群
        Parameters:
            pop: (N, n_var) 种群
        Returns:
            objectives: (N, M), constraint_violations: (N,)
        """
        N = pop.shape[0]
        M = self.num_objectives
        objectives = np.zeros((N, M))
        cvs = np.zeros(N)
        for i in range(N):
            objectives[i], cvs[i] = self.evaluate(pop[i])
        return objectives, cvs

    def random_individual(self, rng=None):
        """随机生成一个个体"""
        if rng is None:
            rng = np.random.default_rng()
        x = self.lb + rng.random(self.n_var) * (self.ub - self.lb)
        return x

    def random_population(self, N, rng=None):
        """随机生成种群"""
        if rng is None:
            rng = np.random.default_rng()
        pop = self.lb + rng.random((N, self.n_var)) * (self.ub - self.lb)
        return pop

    # =================================================================
    # RL-Guided Population Initialization (Innovation 2)
    # =================================================================

    def encode_path_to_decision(self, path):
        """
        将一条密集 RL 路径反向编码为决策变量 (x,z)×D。
        对每个固定 y_waypoint，找 path 上 y 最近的点，取其 (x, z)。
        """
        x = np.zeros(self.n_var)
        for i in range(self.D):
            target_y = self.y_waypoints[i]
            diffs = np.abs(path[:, 1] - target_y)
            nearest_idx = np.argmin(diffs)
            x[2 * i] = np.clip(path[nearest_idx, 0], self.lb[2 * i], self.ub[2 * i])
            x[2 * i + 1] = np.clip(path[nearest_idx, 2], self.lb[2 * i + 1], self.ub[2 * i + 1])
        return x

    def rl_enhanced_population(self, rl_policy, terrain, N, rl_ratio=0.3,
                               step_size=2.0, max_steps=100, max_turn_angle=15.0,
                               rng=None):
        """
        生成 RL 增强的初始种群：rl_ratio 比例用 RL 策略生成，其余随机。

        流程：
        1. 用 RL Actor 从起点到终点逐段跑，生成密集路径
        2. 不同噪声生成多条变体
        3. 对每条路径反向编码为决策变量
        4. 与随机个体合并

        Parameters:
            rl_policy: 训练好的 ASACActor 或 SegmentPolicy（需有 get_action 方法）
            terrain: Terrain 对象
            N: 种群规模
            rl_ratio: RL 个体占比
            step_size, max_steps, max_turn_angle: 环境参数
            rng: 随机数生成器
        """
        if rng is None:
            rng = np.random.default_rng()

        from rl.environment import UAVSegmentEnv

        n_rl = int(N * rl_ratio)
        n_random = N - n_rl

        env = UAVSegmentEnv(terrain, step_size=step_size, max_steps=max_steps,
                            max_turn_angle=max_turn_angle)

        from utils.metrics import max_turn_angle as calc_max_turn_angle

        rl_individuals = []
        noise_levels = np.linspace(0.0, 0.30, max(n_rl, 1))
        # v4: RL init 转角门控阈值
        init_gate_max_turn = 70.0

        for k in range(n_rl):
            noise_std = noise_levels[k]
            # Run RL from start to end as a single long segment
            state = env.reset(self.start, self.end)
            done = False
            while not done:
                action = rl_policy.get_action(state, noise_std=noise_std)
                state, _, done, _ = env.step(action)
            rl_path = np.array([self.start] + env.get_sub_path() + [self.end])

            # v4: RL 路径转角门控——超过阈值则替换为随机个体
            if calc_max_turn_angle(rl_path) > init_gate_max_turn:
                x = self.random_population(1, rng)[0]
                rl_individuals.append(x)
                continue

            # Reverse-encode to decision variables
            x = self.encode_path_to_decision(rl_path)

            # 对一半 RL 个体做低空 z 变异：保留 RL 的水平位置(x)，
            # 将 z 拉到低空区间，打破 RL 高空偏置
            if k % 2 == 0:
                for d in range(self.D):
                    z_idx = 2 * d + 1
                    z_low = self.lb[z_idx]
                    z_high = z_low + 0.4 * (self.ub[z_idx] - z_low)
                    x[z_idx] = rng.uniform(z_low, z_high)

            rl_individuals.append(x)

        # Combine RL + random individuals
        random_pop = self.random_population(n_random, rng)
        if rl_individuals:
            rl_pop = np.array(rl_individuals)
            pop = np.vstack([rl_pop, random_pop])
        else:
            pop = random_pop

        return pop

    def rl_enhanced_population_v2(self, planner_actor, terrain, N, rl_ratio=0.3,
                                  rng=None):
        """
        v2 RL 增强初始种群：骨架 + refine_path_v2 段级细化。

        生成 n_backbone=7 的线性骨架（start→end 均匀插值），
        z 安全提升到地形高度以上，中间点加空间扰动产生拓扑多样性，
        再用 refine_path_v2 做段级 RL 细化。

        旧版 plan_single 在 S3/S4 固定路径上 0% 成功率（碰撞），
        骨架+分段方案利用 P0 验证的短段 98% 成功率绕过该限制。

        Parameters:
            planner_actor: ASACActor (planner_actor.pth, 37D 状态)
            terrain: Terrain 对象
            N: 种群规模
            rl_ratio: RL 个体占比
            rng: 随机数生成器
        """
        if rng is None:
            rng = np.random.default_rng()

        from rl.local_planner import refine_path_v2
        from utils.metrics import max_turn_angle as calc_max_turn_angle

        n_rl = int(N * rl_ratio)
        n_random = N - n_rl
        n_backbone = 7   # start + 5 中间点 + end → 6 段 × ~122m
        init_gate_max_turn = 70.0

        rl_individuals = []
        for k in range(n_rl):
            # --- 构建骨架 ---
            backbone = np.zeros((n_backbone, 3))
            for j in range(n_backbone):
                t = j / (n_backbone - 1)
                backbone[j] = self.start + t * (self.end - self.start)

            # z 安全提升：确保骨架点在地形 + safety_height + 10m 以上
            for j in range(n_backbone):
                th = terrain.get_height(backbone[j, 0], backbone[j, 1])
                z_safe = th + terrain.safety_height + 10.0
                backbone[j, 2] = max(backbone[j, 2], z_safe)

            # 中间点空间扰动（不动 start/end）产生拓扑多样性
            if k > 0:
                perturb_scale = 40.0 + 80.0 * (k / max(n_rl - 1, 1))
                backbone[1:-1, 0] += rng.normal(0, perturb_scale, n_backbone - 2)
                backbone[1:-1, 1] += rng.normal(0, perturb_scale, n_backbone - 2)
                backbone[1:-1, :2] = np.clip(backbone[1:-1, :2], 10, 990)
                # 扰动后重新检查 z 安全
                for j in range(1, n_backbone - 1):
                    th = terrain.get_height(backbone[j, 0], backbone[j, 1])
                    z_safe = th + terrain.safety_height + 10.0
                    backbone[j, 2] = max(backbone[j, 2], z_safe)

            # --- refine_path_v2 段级 RL 细化 ---
            rl_path, _ = refine_path_v2(backbone, terrain, planner_actor)

            if rl_path is None or len(rl_path) < 3:
                rl_individuals.append(self.random_population(1, rng)[0])
                continue

            if calc_max_turn_angle(rl_path) > init_gate_max_turn:
                rl_individuals.append(self.random_population(1, rng)[0])
                continue

            x = self.encode_path_to_decision(rl_path)

            # 偶数 RL 个体做低空 z 变异：保留 RL 发现的水平避障拓扑，
            # 将高度压到低空区间，打破 RL 高空偏置
            if k % 2 == 0:
                for d in range(self.D):
                    z_idx = 2 * d + 1
                    z_low = self.lb[z_idx]
                    z_high = z_low + 0.4 * (self.ub[z_idx] - z_low)
                    x[z_idx] = rng.uniform(z_low, z_high)

            rl_individuals.append(x)

        random_pop = self.random_population(n_random, rng)
        if rl_individuals:
            rl_pop = np.array(rl_individuals)
            pop = np.vstack([rl_pop, random_pop])
        else:
            pop = random_pop

        return pop
