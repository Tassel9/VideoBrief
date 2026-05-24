"""
性能指标：IGD、HV、Spacing、路径质量指标
"""
import numpy as np


def igd(pareto_front, reference_front):
    """
    反转世代距离 (Inverted Generational Distance)
    衡量参考前沿到算法求出前沿的距离
    
    Parameters:
        pareto_front: (N, M) 算法得到的 Pareto 前沿
        reference_front: (R, M) 真实或参考 Pareto 前沿
    
    Returns:
        igd_value: float，越小越好
    """
    if len(pareto_front) == 0:
        return float('inf')

    distances = []
    for ref_point in reference_front:
        dists = np.linalg.norm(pareto_front - ref_point, axis=1)
        distances.append(np.min(dists))

    return np.mean(distances)


def hypervolume_2d(pareto_front, ref_point):
    """
    二维超体积 (Hypervolume) 计算
    
    Parameters:
        pareto_front: (N, 2) Pareto前沿点（最小化问题）
        ref_point: (2,) 参考点（应大于所有Pareto前沿点）
    
    Returns:
        hv: float，越大越好
    """
    if len(pareto_front) == 0:
        return 0.0

    # 过滤掉被参考点支配的点
    filtered = pareto_front[(pareto_front[:, 0] < ref_point[0]) &
                            (pareto_front[:, 1] < ref_point[1])]
    if len(filtered) == 0:
        return 0.0

    # 使用标准的扫描线 HV 算法
    sorted_front = filtered[filtered[:, 0].argsort()]
    hv = 0.0
    prev_x = ref_point[0]
    # 按 f1 降序扫描
    for i in range(len(sorted_front) - 1, -1, -1):
        width = prev_x - sorted_front[i, 0]
        height = ref_point[1] - sorted_front[i, 1]
        hv += width * max(height, 0)
        prev_x = sorted_front[i, 0]

    return hv


def hypervolume_3d(pareto_front, ref_point):
    """
    三维超体积 (Hypervolume) 的近似计算
    使用蒙特卡洛采样方法

    Parameters:
        pareto_front: (N, 3) Pareto前沿点（最小化问题）
        ref_point: (3,) 参考点
    
    Returns:
        hv: float，越大越好
    """
    if len(pareto_front) == 0:
        return 0.0

    # 过滤掉被参考点支配的点
    mask = np.all(pareto_front < ref_point, axis=1)
    filtered = pareto_front[mask]
    if len(filtered) == 0:
        return 0.0

    # 求理想点（各维最小值）
    ideal = filtered.min(axis=0)

    # 蒙特卡洛采样
    n_samples = 100000
    rng = np.random.default_rng(42)
    samples = np.zeros((n_samples, 3))
    for d in range(3):
        samples[:, d] = rng.uniform(ideal[d], ref_point[d], n_samples)

    # 检查每个采样点是否被至少一个前沿点支配
    volume_box = np.prod(ref_point - ideal)
    dominated_count = 0
    for s in range(n_samples):
        for p in range(len(filtered)):
            if np.all(filtered[p] <= samples[s]):
                dominated_count += 1
                break

    return volume_box * (dominated_count / n_samples)


def hypervolume(pareto_front, ref_point):
    """
    通用超体积接口：根据维度自动选择 2D 精确或 3D 近似
    """
    M = pareto_front.shape[1] if len(pareto_front) > 0 else len(ref_point)
    if M == 2:
        return hypervolume_2d(pareto_front, ref_point)
    elif M == 3:
        return hypervolume_3d(pareto_front, ref_point)
    else:
        # 高维蒙特卡洛
        return hypervolume_3d(pareto_front, ref_point)


def hypervolume_feasible(obj, cv, ref_point):
    """Feasibility-aware HV: 仅对 cv<=0 的子集计算 HV。

    当无可行解时返回 0.0。参考点应从可行子集构造 (见 build_feasible_ref),
    避免被不可行解拖走。
    """
    if len(obj) == 0 or ref_point is None:
        return 0.0
    obj = np.asarray(obj)
    cv = np.asarray(cv)
    feasible_mask = cv <= 0
    if not np.any(feasible_mask):
        return 0.0
    return hypervolume(obj[feasible_mask], ref_point)


def build_feasible_ref(all_objs, all_cvs, padding=1.2, eps=1e-6):
    """从所有 config × run 的可行前沿并集构造统一参考点。

    all_objs/all_cvs: 已 vstack/concatenate 到一起的全集。
    若无可行解则返回 None (上游据此 HV=0)。
    """
    all_objs = np.asarray(all_objs)
    all_cvs = np.asarray(all_cvs)
    if len(all_objs) == 0:
        return None
    mask = all_cvs <= 0
    if not np.any(mask):
        return None
    feas = all_objs[mask]
    M = feas.shape[1]
    return np.array([feas[:, i].max() * padding + eps for i in range(M)])


def spacing(pareto_front):
    """
    间距指标 (Spacing): 衡量Pareto解集分布的均匀性
    
    Returns:
        sp: float，越小越均匀
    """
    if len(pareto_front) <= 1:
        return 0.0

    n = len(pareto_front)
    min_dists = []
    for i in range(n):
        dists = [np.linalg.norm(pareto_front[i] - pareto_front[j])
                 for j in range(n) if j != i]
        min_dists.append(min(dists))

    d_mean = np.mean(min_dists)
    sp = np.sqrt(np.sum((np.array(min_dists) - d_mean) ** 2) / n)
    return sp


def max_turn_angle(path):
    """
    路径最大转弯角（度）
    Parameters:
        path: (K, 3) 路径点
    Returns:
        angle_deg: float，最大转弯角度
    """
    max_angle = 0.0
    for i in range(1, len(path) - 1):
        v1 = path[i] - path[i - 1]
        v2 = path[i + 1] - path[i]
        n1 = np.linalg.norm(v1)
        n2 = np.linalg.norm(v2)
        if n1 < 1e-12 or n2 < 1e-12:
            continue
        cos_a = np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0)
        angle = np.degrees(np.arccos(cos_a))
        if angle > max_angle:
            max_angle = angle
    return max_angle


def min_clearance(path, terrain):
    """路径最小地形净空 (terrain clearance only).

    注意: 此指标**仅**度量路径点到 terrain.get_height(x, y) 的垂直净空,
    **不包含** Building / Skybridge / DynamicThreat 的障碍净空。因此在有
    skybridge 或 (frozen) 动态威胁的场景下, 该值会高估真实可用净空,
    实际碰撞由 terrain.is_collision() 统一判定。建议在论文/表格中使用
    "terrain clearance" 字段名以免误读。

    Parameters:
        path: (K, 3) 路径点
        terrain: Terrain 对象
    Returns:
        clearance: float，最小净空高度 (m)
    """
    min_c = float('inf')
    for pt in path:
        th = terrain.get_height(pt[0], pt[1])
        c = pt[2] - th
        if c < min_c:
            min_c = c
    return min_c


def attitude_smoothness_metrics(path):
    """估计路径的航向/俯仰变化与二阶差分平滑度指标（度）。

    路径已是近似等间距采样时，这些量可视为离散化的角速度/角加速度
    统计。指标越小，说明姿态变化越平缓。
    """
    path = np.asarray(path, dtype=float)
    zero = {
        'yaw_rate_mean': 0.0,
        'pitch_rate_mean': 0.0,
        'yaw_accel_mean': 0.0,
        'pitch_accel_mean': 0.0,
    }
    if len(path) < 3:
        return zero

    segments = np.diff(path, axis=0)
    seg_norm = np.linalg.norm(segments, axis=1)
    valid = seg_norm > 1e-9
    segments = segments[valid]
    if len(segments) < 2:
        return zero

    yaw = np.unwrap(np.arctan2(segments[:, 1], segments[:, 0]))
    horiz = np.linalg.norm(segments[:, :2], axis=1)
    pitch = np.unwrap(np.arctan2(segments[:, 2], np.maximum(horiz, 1e-9)))

    yaw_rate = np.diff(yaw)
    pitch_rate = np.diff(pitch)
    yaw_accel = np.diff(yaw_rate)
    pitch_accel = np.diff(pitch_rate)

    def _abs_mean_deg(values):
        if len(values) == 0:
            return 0.0
        return float(np.mean(np.abs(np.degrees(values))))

    return {
        'yaw_rate_mean': _abs_mean_deg(yaw_rate),
        'pitch_rate_mean': _abs_mean_deg(pitch_rate),
        'yaw_accel_mean': _abs_mean_deg(yaw_accel),
        'pitch_accel_mean': _abs_mean_deg(pitch_accel),
    }


def path_smoothness_score(path):
    """
    路径平滑度分数（转角方差，越小越平滑）
    Parameters:
        path: (K, 3) 路径点
    Returns:
        score: float
    """
    angles = []
    for i in range(1, len(path) - 1):
        v1 = path[i] - path[i - 1]
        v2 = path[i + 1] - path[i]
        n1 = np.linalg.norm(v1)
        n2 = np.linalg.norm(v2)
        if n1 < 1e-12 or n2 < 1e-12:
            continue
        cos_a = np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0)
        angles.append(np.arccos(cos_a))
    if not angles:
        return 0.0
    # v5.2 P1-NEW-D: 返回转角的标准差 (度), 而非方差弧度;
    # 使得 median_smoothness 与 CSV 中的 median_turn_angle 同量纲, 便于论文解读。
    return float(np.degrees(np.sqrt(np.var(angles))))
