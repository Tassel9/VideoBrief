"""
经典路径规划基线算法：RRT*-3D, A*-3D, Flat ASAC。

用于与 TAP (Terrain-Aware Planner) 做对比实验。
"""
import heapq
import time
import numpy as np

from config import Config


# =====================================================================
# 通用碰撞检测
# =====================================================================

def is_collision_full(terrain, x, y, z):
    """统一碰撞检测：地形 + NFZ + 高度界。"""
    if terrain.is_collision(x, y, z):
        return True
    for nfz in getattr(terrain, 'no_fly_zones', []):
        if nfz.violation(np.array([x, y, z])) > 0:
            return True
    if z < Config.Z_MIN or z > Config.Z_MAX:
        return True
    return False


def _segment_collision(terrain, p1, p2, step=1.0):
    """检测线段 p1→p2 是否碰撞（沿线段等间距采样）。"""
    d = np.linalg.norm(p2 - p1)
    if d < 1e-8:
        return is_collision_full(terrain, *p1)
    n = max(int(np.ceil(d / step)), 2)
    for i in range(n + 1):
        t = i / n
        pt = p1 + t * (p2 - p1)
        if is_collision_full(terrain, pt[0], pt[1], pt[2]):
            return True
    return False


def _smooth_path(path, terrain, passes=3, window=3):
    """移动平均平滑（保留首尾），碰撞点跳过。"""
    pts = np.array(path, dtype=float)
    half = window // 2
    for _ in range(passes):
        smoothed = pts.copy()
        for i in range(1, len(pts) - 1):
            lo = max(0, i - half)
            hi = min(len(pts), i + half + 1)
            candidate = pts[lo:hi].mean(axis=0)
            if not is_collision_full(terrain, *candidate):
                smoothed[i] = candidate
        pts = smoothed
    return pts


# =====================================================================
# RRT*-3D
# =====================================================================

class _RRTNode:
    __slots__ = ('pos', 'parent', 'cost')

    def __init__(self, pos, parent=None, cost=0.0):
        self.pos = np.array(pos, dtype=float)
        self.parent = parent
        self.cost = cost


def rrt_star_3d(terrain, start, end, max_iter=5000, step_size=5.0,
                goal_radius=10.0, rewire_radius=15.0, seed=None):
    """
    RRT*-3D 路径规划。

    Returns:
        path: (K, 3) ndarray | None
        elapsed_ms: float
    """
    rng = np.random.default_rng(seed)
    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)

    x_lo, x_hi = terrain.x_range
    y_lo, y_hi = terrain.y_range
    z_lo, z_hi = Config.Z_MIN + 3.0, Config.Z_MAX - 5.0  # 留安全边界

    t0 = time.perf_counter()
    root = _RRTNode(start)
    nodes = [root]
    goal_node = None

    for _ in range(max_iter):
        # 10% 概率采样终点附近
        if rng.random() < 0.1:
            sample = end + rng.normal(0, goal_radius * 0.3, 3)
        else:
            sample = np.array([
                rng.uniform(x_lo, x_hi),
                rng.uniform(y_lo, y_hi),
                rng.uniform(z_lo, z_hi),
            ])
        sample[2] = np.clip(sample[2], z_lo, z_hi)

        if is_collision_full(terrain, *sample):
            continue

        # 找最近节点
        dists = np.array([np.linalg.norm(n.pos - sample) for n in nodes])
        nearest_idx = int(np.argmin(dists))
        nearest = nodes[nearest_idx]

        # 步进
        direction = sample - nearest.pos
        dist = np.linalg.norm(direction)
        if dist < 1e-8:
            continue
        if dist > step_size:
            new_pos = nearest.pos + direction / dist * step_size
        else:
            new_pos = sample.copy()

        if is_collision_full(terrain, *new_pos):
            continue
        if _segment_collision(terrain, nearest.pos, new_pos):
            continue

        # 在 rewire 半径内找更优父节点
        new_cost = nearest.cost + np.linalg.norm(new_pos - nearest.pos)
        best_parent = nearest
        best_cost = new_cost

        nearby_idx = np.where(dists < rewire_radius)[0]
        for ni in nearby_idx:
            n = nodes[ni]
            c = n.cost + np.linalg.norm(new_pos - n.pos)
            if c < best_cost and not _segment_collision(terrain, n.pos, new_pos):
                best_parent = n
                best_cost = c

        new_node = _RRTNode(new_pos, parent=best_parent, cost=best_cost)
        nodes.append(new_node)

        # Rewire 现有节点
        for ni in nearby_idx:
            n = nodes[ni]
            c_via_new = best_cost + np.linalg.norm(n.pos - new_pos)
            if c_via_new < n.cost and not _segment_collision(terrain, new_pos, n.pos):
                n.parent = new_node
                n.cost = c_via_new

        # 到达判定
        if np.linalg.norm(new_pos - end) < goal_radius:
            if goal_node is None or best_cost < goal_node.cost:
                goal_node = new_node

    elapsed_ms = (time.perf_counter() - t0) * 1000

    if goal_node is None:
        return None, elapsed_ms

    # 回溯路径
    path = []
    node = goal_node
    while node is not None:
        path.append(node.pos)
        node = node.parent
    path.reverse()
    path.append(end.copy())  # 确保精确到终点

    path = np.array(path)
    path = _smooth_path(path, terrain, passes=3)
    return path, elapsed_ms


# =====================================================================
# A*-3D
# =====================================================================

def astar_3d(terrain, start, end, grid_res=2.5, z_levels=8, seed=None,
             max_time_s=None):
    """
    3D 网格 A* 路径规划。

    确定性算法（seed 参数仅为接口统一，不使用）。

    Returns:
        path: (K, 3) ndarray | None
        elapsed_ms: float
    """
    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)

    x_lo, x_hi = terrain.x_range
    y_lo, y_hi = terrain.y_range
    z_lo, z_hi = Config.Z_MIN + 3.0, Config.Z_MAX - 5.0

    # 构建网格
    xs = np.arange(x_lo, x_hi + grid_res, grid_res)
    ys = np.arange(y_lo, y_hi + grid_res, grid_res)
    zs = np.linspace(z_lo, z_hi, z_levels)
    nx, ny, nz = len(xs), len(ys), len(zs)

    def pos_to_idx(pos):
        ix = int(np.clip(np.round((pos[0] - x_lo) / grid_res), 0, nx - 1))
        iy = int(np.clip(np.round((pos[1] - y_lo) / grid_res), 0, ny - 1))
        iz = int(np.clip(np.argmin(np.abs(zs - pos[2])), 0, nz - 1))
        return (ix, iy, iz)

    def idx_to_pos(idx):
        return np.array([xs[idx[0]], ys[idx[1]], zs[idx[2]]])

    t0 = time.perf_counter()

    def timed_out():
        return max_time_s is not None and (time.perf_counter() - t0) > float(max_time_s)

    start_idx = pos_to_idx(start)
    end_idx = pos_to_idx(end)

    # 预计算碰撞网格
    collision_grid = np.zeros((nx, ny, nz), dtype=bool)
    for ix in range(nx):
        for iy in range(ny):
            for iz in range(nz):
                if timed_out():
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    return None, elapsed_ms
                collision_grid[ix, iy, iz] = is_collision_full(
                    terrain, xs[ix], ys[iy], zs[iz])

    # A* 搜索
    open_set = []
    h0 = np.linalg.norm(idx_to_pos(start_idx) - idx_to_pos(end_idx))
    heapq.heappush(open_set, (h0, 0, start_idx))
    g_cost = {start_idx: 0.0}
    came_from = {}
    counter = 1

    # 26-连通邻居偏移
    offsets = []
    for dx in [-1, 0, 1]:
        for dy in [-1, 0, 1]:
            for dz in [-1, 0, 1]:
                if dx == 0 and dy == 0 and dz == 0:
                    continue
                offsets.append((dx, dy, dz))

    found = False
    while open_set:
        if timed_out():
            elapsed_ms = (time.perf_counter() - t0) * 1000
            return None, elapsed_ms
        _, _, current = heapq.heappop(open_set)

        if current == end_idx:
            found = True
            break

        cx, cy, cz = current
        for dx, dy, dz in offsets:
            nx2, ny2, nz2 = cx + dx, cy + dy, cz + dz
            if not (0 <= nx2 < nx and 0 <= ny2 < ny and 0 <= nz2 < nz):
                continue
            nidx = (nx2, ny2, nz2)
            if collision_grid[nx2, ny2, nz2]:
                continue

            # 移动代价（真实 3D 距离）
            move_cost = np.linalg.norm(
                idx_to_pos(nidx) - idx_to_pos(current))
            new_g = g_cost[current] + move_cost

            if nidx not in g_cost or new_g < g_cost[nidx]:
                g_cost[nidx] = new_g
                h = np.linalg.norm(idx_to_pos(nidx) - idx_to_pos(end_idx))
                f = new_g + h
                heapq.heappush(open_set, (f, counter, nidx))
                counter += 1
                came_from[nidx] = current

    elapsed_ms = (time.perf_counter() - t0) * 1000

    if not found:
        return None, elapsed_ms

    # 回溯
    path_idx = []
    node = end_idx
    while node != start_idx:
        path_idx.append(node)
        node = came_from[node]
    path_idx.append(start_idx)
    path_idx.reverse()

    path = np.array([idx_to_pos(idx) for idx in path_idx])
    # 替换首尾为精确坐标
    path[0] = start.copy()
    path[-1] = end.copy()

    # 贪心跳点简化
    path = _shortcut(path, terrain)
    path = _smooth_path(path, terrain, passes=3)

    return path, elapsed_ms


def _shortcut(path, terrain):
    """贪心跳点简化——尝试跳过中间节点。"""
    if len(path) <= 2:
        return path
    simplified = [path[0]]
    i = 0
    while i < len(path) - 1:
        j = len(path) - 1
        while j > i + 1:
            if not _segment_collision(terrain, path[i], path[j], step=1.5):
                break
            j -= 1
        simplified.append(path[j])
        i = j
    return np.array(simplified)


# =====================================================================
# Flat ASAC baseline
# =====================================================================

def flat_asac_plan(terrain, policy, start, end, noise_std=0.0,
                   num_waypoints=10, seed=None):
    """
    Flat ASAC baseline: 线性插值粗航点 → 逐段 UAVSegmentEnv 导航。

    复用已有 Navigator (asac_actor_s{1-4}.pth)，不使用 Bézier Planner。
    航路点 z 坐标提升到沿途建筑上方，确保 Navigator 从可行位置出发。

    Returns:
        path: (K, 3) ndarray | None
        elapsed_ms: float
    """
    from rl.environment import UAVSegmentEnv

    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)

    # 线性插值粗航点
    waypoints = np.zeros((num_waypoints + 2, 3))
    waypoints[0] = start
    waypoints[-1] = end
    for i in range(num_waypoints):
        t = (i + 1) / (num_waypoints + 1)
        waypoints[i + 1] = start * (1 - t) + end * t

    # 提升航路点 z: 确保不在建筑内部 (safety_margin = 10m)
    safety_margin = 10.0
    for i in range(1, len(waypoints) - 1):
        wp = waypoints[i]
        terrain_h = terrain.get_height(wp[0], wp[1])
        waypoints[i, 2] = max(wp[2], terrain_h + safety_margin)

    t0 = time.perf_counter()

    env = UAVSegmentEnv(terrain, step_size=Config.RL_STEP_SIZE,
                        max_steps=Config.RL_MAX_STEPS,
                        max_turn_angle=Config.MAX_TURN_ANGLE)
    full_path = [start.copy()]

    for seg_idx in range(len(waypoints) - 1):
        state = env.reset(waypoints[seg_idx], waypoints[seg_idx + 1])
        done = False
        seg_info = {}
        while not done:
            action = policy.get_action(state, noise_std=noise_std)
            state, _, done, seg_info = env.step(action)
        sub = env.get_sub_path()
        # 过滤碰撞点: step() 先更新位置再检测碰撞, 碰撞点已在 path 中
        if seg_info.get('reason') == 'collision' and len(sub) > 0:
            sub = sub[:-1]  # 丢弃最后的碰撞点
        for pt in sub:
            full_path.append(pt)

    full_path.append(end.copy())
    elapsed_ms = (time.perf_counter() - t0) * 1000

    path = np.array(full_path)

    # 检查到达：终点距离 < ARRIVE_RADIUS
    from config import PlannerConfig
    if np.linalg.norm(path[-2] - end) > PlannerConfig.ARRIVE_RADIUS:
        return None, elapsed_ms

    return path, elapsed_ms
