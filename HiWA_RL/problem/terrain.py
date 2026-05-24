"""
3D 地形生成与管理
城市建筑群环境：低矮起伏地面 + AABB 建筑物 + 禁飞区 + 动态威胁
"""
import numpy as np


# ---------------------------------------------------------------------------
# Building (AABB 长方体)
# ---------------------------------------------------------------------------
class Building:
    """轴对齐长方体建筑，底面 z=0"""

    def __init__(self, x_range, y_range, height):
        self.x_range = tuple(x_range)
        self.y_range = tuple(y_range)
        self.height = float(height)

    def covers_xy(self, x, y) -> bool:
        return (self.x_range[0] <= x <= self.x_range[1] and
                self.y_range[0] <= y <= self.y_range[1])

    def is_inside(self, x, y, z, margin=2.0) -> bool:
        return (self.x_range[0] - margin <= x <= self.x_range[1] + margin and
                self.y_range[0] - margin <= y <= self.y_range[1] + margin and
                0 <= z <= self.height + margin)

    def get_clearance(self, x, y, z) -> float:
        if not self.covers_xy(x, y):
            dx = max(self.x_range[0] - x, 0.0, x - self.x_range[1])
            dy = max(self.y_range[0] - y, 0.0, y - self.y_range[1])
            return np.sqrt(dx ** 2 + dy ** 2)
        return z - self.height


# ---------------------------------------------------------------------------
# Skybridge (架空连接体 — 只参与碰撞检测, 不影响 get_height)
# ---------------------------------------------------------------------------
class Skybridge:
    """两栋建筑之间的架空连接体 (AABB, z_base > 0)。

    与 Building 的区别:
      - 不参与 get_height() (不抬高地面)
      - is_inside 检测 z_base <= z <= z_top
    """

    def __init__(self, x_range, y_range, z_base, z_top):
        self.x_range = tuple(x_range)
        self.y_range = tuple(y_range)
        self.z_base = float(z_base)
        self.z_top = float(z_top)
        self.height = self.z_top  # 兼容接口

    def covers_xy(self, x, y) -> bool:
        return (self.x_range[0] <= x <= self.x_range[1] and
                self.y_range[0] <= y <= self.y_range[1])

    def is_inside(self, x, y, z, margin=2.0) -> bool:
        return (self.x_range[0] - margin <= x <= self.x_range[1] + margin and
                self.y_range[0] - margin <= y <= self.y_range[1] + margin and
                self.z_base - margin <= z <= self.z_top + margin)

    def get_clearance(self, x, y, z) -> float:
        if not self.covers_xy(x, y):
            dx = max(self.x_range[0] - x, 0.0, x - self.x_range[1])
            dy = max(self.y_range[0] - y, 0.0, y - self.y_range[1])
            return np.sqrt(dx ** 2 + dy ** 2)
        # 在 skybridge XY 范围内: 距离上面或下面
        if z < self.z_base:
            return self.z_base - z
        elif z > self.z_top:
            return z - self.z_top
        else:
            return -min(z - self.z_base, self.z_top - z)  # 内部: 负值


# ---------------------------------------------------------------------------
# DynamicThreat (移动球体)
# ---------------------------------------------------------------------------
class DynamicThreat:
    """在 bounds 内往返的移动球形威胁。

    当 frozen=True 时退化为固定空中球形障碍 (update() 为 no-op),
    用于 Phase 3 静态双目标实验口径统一 (见 session plan v2 Step 1)。
    """

    def __init__(self, center, radius, velocity, bounds, frozen=False):
        self.center = np.array(center, dtype=float)
        self.radius = float(radius)
        self.velocity = np.array(velocity, dtype=float)
        self.bounds = bounds
        self.frozen = bool(frozen)

    def update(self, dt):
        if self.frozen:
            return
        self.center += self.velocity * dt
        for i, (lo, hi) in enumerate(self.bounds):
            if self.center[i] < lo or self.center[i] > hi:
                self.velocity[i] *= -1
                self.center[i] = np.clip(self.center[i], lo, hi)

    def is_collision(self, x, y, z, uav_radius=3.0):
        dist = np.sqrt((x - self.center[0]) ** 2 +
                       (y - self.center[1]) ** 2 +
                       (z - self.center[2]) ** 2)
        return dist < self.radius + uav_radius

    # --- snapshot/restore (Phase A: 由 Terrain 统一调用) ---
    def snapshot(self):
        return {
            'center': self.center.copy(),
            'velocity': self.velocity.copy(),
        }

    def restore(self, state):
        self.center = np.array(state['center'], dtype=float)
        self.velocity = np.array(state['velocity'], dtype=float)


# ---------------------------------------------------------------------------
# WindField (Phase A: 风扰统一接口)
# ---------------------------------------------------------------------------
class WindField:
    """统一风扰接口：常向均匀风 / 分段常值动态风。

    物理语义（**强制**，B0 docstring 同步）：
      - `wind_at(pos, t)` 中 `t` 是**物理时间（秒）**，不是 step index
      - 返回 `np.ndarray(3,)`，z 分量恒为 0
      - 仅 ego 受风；分段常值，不引入 Dryden/湍流
      - `alpha_wind` 是耦合系数，默认 1.0；调试或弱耦合可降为 <1.0

    Segments：`List[(direction_xy: (dx,dy), speed: float, duration: float)]`
      - direction_xy 为水平方向向量（无需归一化，内部归一化）
      - speed 单位 m/s
      - duration 单位 秒；若 total_t 超过所有段总时长，则停留在最后一段
    """

    def __init__(self, segments, alpha_wind=1.0, wind_type='constant'):
        if not segments:
            raise ValueError("WindField requires at least one segment")
        self.segments = []
        for seg in segments:
            d, s, dur = seg
            d = np.asarray(d, dtype=float)
            n = np.linalg.norm(d)
            if n < 1e-12:
                d_unit = np.array([1.0, 0.0])
            else:
                d_unit = (d / n)[:2]
            self.segments.append((d_unit, float(s), float(dur)))
        self.alpha_wind = float(alpha_wind)
        self.wind_type = str(wind_type)
        self.total_t = 0.0  # accumulated physical time (s)

    def _segment_at(self, t):
        """根据物理时间 t 找当前 segment（最后一段为兜底）。"""
        acc = 0.0
        for seg in self.segments:
            acc += seg[2]
            if t < acc:
                return seg
        return self.segments[-1]

    def wind_at(self, pos, t):
        """返回时刻 t 处的风速向量 v_wind ∈ R^3 (z=0)。

        Args:
            pos: (x,y,z) 当前位置（v1 不依赖位置；保留接口便于 future spatial wind）
            t:   物理时间（秒）
        """
        d_unit, speed, _ = self._segment_at(float(t))
        v = np.zeros(3, dtype=float)
        v[0] = d_unit[0] * speed
        v[1] = d_unit[1] * speed
        return v

    def update(self, dt):
        """推进物理时间。WindField 本身仅累计 total_t；wind_at 用绝对 t 查询。"""
        self.total_t += float(dt)

    # --- snapshot / restore ---
    def snapshot(self):
        return {
            'total_t': float(self.total_t),
            'alpha_wind': float(self.alpha_wind),
        }

    def restore(self, state):
        self.total_t = float(state['total_t'])
        self.alpha_wind = float(state.get('alpha_wind', self.alpha_wind))

    def reset(self, seed=None):
        """重置物理时间到 0。seed 保留为接口（v1 风场无随机性）。"""
        self.total_t = 0.0

    # 便利构造
    @classmethod
    def constant(cls, speed, dir_deg=0.0, alpha_wind=1.0, total_duration=1e6):
        """常向均匀风（单 segment 覆盖全程）。dir_deg=0 -> +x。"""
        rad = np.deg2rad(float(dir_deg))
        d = (np.cos(rad), np.sin(rad))
        return cls(segments=[(d, float(speed), float(total_duration))],
                   alpha_wind=alpha_wind, wind_type='constant')

    @classmethod
    def piecewise_constant(cls, speeds, dirs_deg, durations, alpha_wind=1.0):
        """K 段分段常值风。三组列表等长。"""
        K = len(speeds)
        assert len(dirs_deg) == K and len(durations) == K
        segs = []
        for s, dd, dur in zip(speeds, dirs_deg, durations):
            rad = np.deg2rad(float(dd))
            segs.append(((np.cos(rad), np.sin(rad)), float(s), float(dur)))
        return cls(segments=segs, alpha_wind=alpha_wind,
                   wind_type='piecewise_constant')


# ---------------------------------------------------------------------------
# ThreatSource / NoFlyZone (保留原有接口)
# ---------------------------------------------------------------------------
class ThreatSource:
    """威胁源（雷达/防空阵地等），UAV 靠近时威胁代价增大"""

    def __init__(self, center, radius, intensity=1.0):
        self.center = np.array(center, dtype=float)
        self.radius = float(radius)
        self.intensity = float(intensity)

    def get_threat(self, point):
        dist = np.linalg.norm(np.array(point) - self.center)
        if dist >= self.radius:
            return 0.0
        return self.intensity * np.exp(-0.5 * (dist / (self.radius * 0.4)) ** 2)


class NoFlyZone:
    """圆柱形禁飞区"""

    def __init__(self, center_xy, radius, z_range=(0, 200)):
        self.center_xy = np.array(center_xy, dtype=float)
        self.radius = float(radius)
        self.z_range = z_range

    def violation(self, point):
        dx = point[0] - self.center_xy[0]
        dy = point[1] - self.center_xy[1]
        dist_xy = np.sqrt(dx ** 2 + dy ** 2)
        if dist_xy >= self.radius:
            return 0.0
        if point[2] < self.z_range[0] or point[2] > self.z_range[1]:
            return 0.0
        return self.radius - dist_xy


# ---------------------------------------------------------------------------
# Terrain
# ---------------------------------------------------------------------------
class Terrain:
    """3D 地形环境（城市建筑群）"""

    def __init__(self, x_range=(0, 1000), y_range=(0, 1000), resolution=200,
                 peaks=None, safety_height=2.0, buildings=None, uav_radius=None):
        from config import Config
        self.x_range = x_range
        self.y_range = y_range
        self.resolution = resolution
        self.safety_height = safety_height
        self.uav_radius = uav_radius if uav_radius is not None else getattr(Config, 'UAV_RADIUS', 0.0)
        self.buildings = buildings if buildings is not None else []

        if peaks is None:
            peaks = self._default_peaks()
        self.peaks = peaks

        self.x_grid = np.linspace(x_range[0], x_range[1], resolution)
        self.y_grid = np.linspace(y_range[0], y_range[1], resolution)
        self.X, self.Y = np.meshgrid(self.x_grid, self.y_grid)
        self.Z = self._compute_terrain(self.X, self.Y)
        self.z_max = np.max(self.Z)

        # Phase A: 风场（默认 None=零风，向后兼容）
        self.wind = None  # type: ignore[assignment]
        # 默认空容器，城市场景工厂会覆盖
        self.dynamic_threats = []
        self.skybridges = []

    def _default_peaks(self):
        """默认地形：0~3m 微起伏地面（城市场景）"""
        return [
            (250, 500, 2.0, 160, 160),
            (750, 250, 3.0, 200, 120),
            (500, 800, 2.5, 180, 180),
            (800, 700, 1.5, 140, 140),
            (200, 200, 2.0, 120, 120),
        ]

    def _compute_terrain(self, X, Y):
        Z = np.zeros_like(X)
        for cx, cy, h, sx, sy in self.peaks:
            Z += h * np.exp(-((X - cx) ** 2 / (2 * sx ** 2) +
                              (Y - cy) ** 2 / (2 * sy ** 2)))
        return Z

    def get_height(self, x, y):
        """返回 (x, y) 处最高障碍面高度（地面 + 建筑物）"""
        x = np.clip(x, self.x_range[0], self.x_range[1])
        y = np.clip(y, self.y_range[0], self.y_range[1])

        xi = (x - self.x_range[0]) / (self.x_range[1] - self.x_range[0]) * (self.resolution - 1)
        yi = (y - self.y_range[0]) / (self.y_range[1] - self.y_range[0]) * (self.resolution - 1)

        xi0 = np.clip(np.floor(xi).astype(int), 0, self.resolution - 2)
        yi0 = np.clip(np.floor(yi).astype(int), 0, self.resolution - 2)
        xi1 = xi0 + 1
        yi1 = yi0 + 1

        xd = xi - xi0
        yd = yi - yi0

        z00 = self.Z[yi0, xi0]
        z01 = self.Z[yi1, xi0]
        z10 = self.Z[yi0, xi1]
        z11 = self.Z[yi1, xi1]

        ground_height = (z00 * (1 - xd) * (1 - yd) + z10 * xd * (1 - yd) +
                         z01 * (1 - xd) * yd + z11 * xd * yd)

        building_h = max((b.height for b in self.buildings if b.covers_xy(x, y)), default=0)

        # Skybridge 不参与 get_height() — 它是架空结构，下方可通行。
        # 碰撞检测由 is_collision() 中的 sb.is_inside() 单独处理。

        return max(ground_height, building_h)

    def is_collision(self, x, y, z):
        """地形/建筑物/Skybridge 碰撞检测（含无人机碰撞半径）"""
        terrain_h = self.get_height(x, y)
        if z < terrain_h + self.safety_height:
            return True
        uav_margin = 2.0 + self.uav_radius  # 安全裕量 + 无人机半径
        for b in self.buildings:
            if b.is_inside(x, y, z, margin=uav_margin):
                return True
        for sb in getattr(self, 'skybridges', []):
            if sb.is_inside(x, y, z, margin=uav_margin):
                return True
        # 动态威胁碰撞检测
        for thr in getattr(self, 'dynamic_threats', []):
            if thr.is_collision(x, y, z):
                return True
        return False

    def get_collision_depth(self, x, y, z):
        terrain_h = self.get_height(x, y)
        depth = (terrain_h + self.safety_height) - z
        return np.maximum(depth, 0.0)

    # ---- Phase A: 统一 snapshot / restore（threat + wind 一次调用） ----
    def snapshot(self):
        """快照所有时变环境状态（dynamic_threats + wind）。

        planner 端禁止再单独 snapshot 任一组件——必须走 Terrain.snapshot/restore。
        """
        threat_states = [thr.snapshot() for thr in getattr(self, 'dynamic_threats', [])]
        wind_state = self.wind.snapshot() if self.wind is not None else None
        return {
            'threats': threat_states,
            'wind': wind_state,
        }

    def restore(self, state):
        for thr, s in zip(getattr(self, 'dynamic_threats', []), state.get('threats', [])):
            thr.restore(s)
        if self.wind is not None and state.get('wind') is not None:
            self.wind.restore(state['wind'])


# ---------------------------------------------------------------------------
# 共用微起伏地面
# ---------------------------------------------------------------------------
def _urban_ground_peaks():
    return [
        (250, 500, 2.0, 160, 160),
        (750, 250, 3.0, 200, 120),
        (500, 800, 2.5, 180, 180),
        (800, 700, 1.5, 140, 140),
        (200, 200, 2.0, 120, 120),
    ]


# ---------------------------------------------------------------------------
# 4 个城市场景 (500m × 500m × 200m)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 辅助函数: 街区网格建筑生成
# ---------------------------------------------------------------------------
def _grid_buildings(rows, cols, origin_x, origin_y, spacing, base_w, base_d,
                    h_range, rng, jitter=15, domain=(0, 1000)):
    """在网格上生成带随机扰动的建筑群。

    Args:
        rows, cols: 网格行列数
        origin_x, origin_y: 左下角起始坐标
        spacing: 网格中心距
        base_w, base_d: 基准建筑 宽/深 (m)
        h_range: (h_min, h_max) 建筑高度范围
        rng: np.random.Generator
        jitter: 中心随机偏移量 (m)
        domain: (lo, hi) 域边界, 边缘建筑延伸至此
    """
    buildings = []
    for i in range(rows):
        for j in range(cols):
            cx = origin_x + j * spacing + rng.uniform(-jitter, jitter)
            cy = origin_y + i * spacing + rng.uniform(-jitter, jitter)
            w = base_w + rng.uniform(-10, 10)
            d = base_d + rng.uniform(-10, 10)
            h = rng.uniform(*h_range)
            x_lo, x_hi = cx - w / 2, cx + w / 2
            y_lo, y_hi = cy - d / 2, cy + d / 2
            # 边缘建筑紧贴域边界
            if j == 0:
                x_lo = domain[0]
            if j == cols - 1:
                x_hi = domain[1]
            if i == 0:
                y_lo = domain[0]
            if i == rows - 1:
                y_hi = domain[1]
            buildings.append(Building(
                x_range=(x_lo, x_hi),
                y_range=(y_lo, y_hi),
                height=h,
            ))
    return buildings


def create_terrain_scenario_1():
    """S1: 中等密度街区 (3×3 网格), 无动态威胁

    建筑网格覆盖 ~[0, 1000], 边缘紧贴边界, 迫使路径穿越间隙。
    """
    rng = np.random.default_rng(seed=42)
    buildings = _grid_buildings(
        rows=3, cols=3, origin_x=110, origin_y=110,
        spacing=380, base_w=110, base_d=110,
        h_range=(55, 90), rng=rng, jitter=16,
    )
    terrain = Terrain(peaks=_urban_ground_peaks(), buildings=buildings)
    terrain.skybridges = []
    terrain.threat_sources = [
        ThreatSource(center=(400, 400, 40), radius=60, intensity=2.0),
        ThreatSource(center=(700, 560, 35), radius=50, intensity=1.5),
    ]
    terrain.no_fly_zones = [
        NoFlyZone(center_xy=(680, 680), radius=50, z_range=(0, 120)),
    ]
    terrain.dynamic_threats = []
    return terrain


def create_terrain_scenario_2():
    """S2: 高密度街区 (4×4 网格) + 1 skybridge

    建筑网格覆盖 ~[0, 1000], gap≈150m.
    """
    rng = np.random.default_rng(seed=43)
    buildings = _grid_buildings(
        rows=4, cols=4, origin_x=110, origin_y=110,
        spacing=260, base_w=110, base_d=110,
        h_range=(60, 100), rng=rng, jitter=16,
    )
    terrain = Terrain(peaks=_urban_ground_peaks(), buildings=buildings)
    # Skybridge: col1→col2
    terrain.skybridges = [
        Skybridge(x_range=(370, 630), y_range=(360, 380), z_base=50, z_top=60),
    ]
    terrain.threat_sources = [
        ThreatSource(center=(240, 500, 50), radius=60, intensity=2.5),
        ThreatSource(center=(500, 240, 45), radius=50, intensity=2.0),
    ]
    terrain.no_fly_zones = [
        NoFlyZone(center_xy=(500, 760), radius=40, z_range=(0, 120)),
    ]
    terrain.dynamic_threats = []
    return terrain


def create_terrain_scenario_3(freeze_dynamic=True, wind_config=None):
    """S3: 高密度街区 (4×4) + 2 skybridges + 1 球形空中障碍

    建筑网格覆盖 ~[0, 1000], gap≈150m.

    freeze_dynamic: 默认 True — 原 dynamic_threat 冻结为固定空中球形障碍,
        与 UAVPathProblem 的静态评估口径保持一致 (Phase 3 静态双目标实验)。
        设为 False 可恢复原动态时序行为 (planner rollout 会推进威胁)。
    wind_config: Optional WindField instance (Phase A)。默认 None=零风。
    """
    rng = np.random.default_rng(seed=44)
    buildings = _grid_buildings(
        rows=4, cols=4, origin_x=110, origin_y=110,
        spacing=260, base_w=110, base_d=110,
        h_range=(55, 95), rng=rng, jitter=16,
    )
    terrain = Terrain(peaks=_urban_ground_peaks(), buildings=buildings)
    # Skybridge 1: col1→col2 水平桥;  Skybridge 2: col2 row2→row3 垂直桥
    terrain.skybridges = [
        Skybridge(x_range=(370, 630), y_range=(360, 380), z_base=45, z_top=55),
        Skybridge(x_range=(620, 640), y_range=(630, 890), z_base=55, z_top=65),
    ]
    terrain.threat_sources = [
        ThreatSource(center=(500, 240, 40), radius=60, intensity=2.5),
        ThreatSource(center=(760, 500, 35), radius=50, intensity=2.0),
    ]
    terrain.no_fly_zones = [
        NoFlyZone(center_xy=(760, 240), radius=50, z_range=(0, 120)),
    ]
    terrain.dynamic_threats = [
        DynamicThreat(center=(500, 500, 50), radius=36,
                      velocity=(5, 3, 0),
                      bounds=((100, 900), (100, 900), (30, 120)),
                      frozen=freeze_dynamic),
    ]
    terrain.wind = wind_config
    return terrain


def create_terrain_scenario_4(freeze_dynamic=True, wind_config=None):
    """S4: 最高密度 (4×4 大型建筑) + 3 skybridges + 2 球形空中障碍

    建筑网格覆盖 ~[0, 1000], gap≈140m.

    freeze_dynamic: 默认 True — 原 dynamic_threats 冻结为固定空中球形障碍
        (见 create_terrain_scenario_3 的说明)。
    """
    rng = np.random.default_rng(seed=45)
    buildings = _grid_buildings(
        rows=4, cols=4, origin_x=110, origin_y=110,
        spacing=260, base_w=110, base_d=120,
        h_range=(65, 100), rng=rng, jitter=16,
    )
    terrain = Terrain(peaks=_urban_ground_peaks(), buildings=buildings)
    # Skybridge 1: col0→col1 水平桥; 2: col2 row1→row2 垂直桥; 3: col2→col3 水平桥
    terrain.skybridges = [
        Skybridge(x_range=(110, 370), y_range=(230, 250), z_base=50, z_top=60),
        Skybridge(x_range=(620, 640), y_range=(370, 630), z_base=55, z_top=65),
        Skybridge(x_range=(630, 890), y_range=(620, 640), z_base=45, z_top=55),
    ]
    terrain.threat_sources = [
        ThreatSource(center=(240, 500, 50), radius=56, intensity=3.0),
        ThreatSource(center=(500, 240, 45), radius=48, intensity=2.5),
    ]
    terrain.no_fly_zones = [
        NoFlyZone(center_xy=(500, 500), radius=44, z_range=(0, 120)),
        NoFlyZone(center_xy=(760, 240), radius=36, z_range=(0, 120)),
    ]
    terrain.dynamic_threats = [
        DynamicThreat(center=(240, 240, 55), radius=36,
                      velocity=(4, 5, 0),
                      bounds=((100, 900), (100, 900), (30, 120)),
                      frozen=freeze_dynamic),
        DynamicThreat(center=(760, 500, 45), radius=32,
                      velocity=(-3, 4, 2),
                      bounds=((100, 900), (100, 900), (30, 120)),
                      frozen=freeze_dynamic),
    ]
    terrain.wind = wind_config
    return terrain
