"""
MOEA-2DE 参数配置
"""


class Config:
    # === 算法参数 ===
    POP_SIZE = 100          # 种群规模
    MAX_GEN = 200           # 最大迭代代数
    SEED = 42               # 随机种子（None 为不固定）

    # === 维度扰动参数 ===
    PERTURBATION_INTERVAL = 10   # 每隔多少代执行维度扰动
    PERTURBATION_DELTA = 0.01    # 扰动比例
    PERTURBATION_SAMPLE_RATIO = 0.3  # 采样比例

    # === UAV 路径问题参数 ===
    NUM_WAYPOINTS = 10      # 中间路径节点数
    Z_MIN = 5               # 飞行高度下限
    Z_MAX = 120             # 飞行高度上限（城市低空限高）
    SAFETY_HEIGHT = 2.0     # 安全高度余量
    UAV_RADIUS = 3.0        # 无人机碰撞半径 (m)

    # === 起点终点 ===
    START = None              # 随机生成 (每 episode 在空闲区域采样)
    END = None                # 随机生成

    # === 地形参数 ===
    TERRAIN_X_RANGE = (0, 1000)
    TERRAIN_Y_RANGE = (0, 1000)
    TERRAIN_RESOLUTION = 200

    # === 可视化 ===
    SAVE_FIGURES = True
    RESULTS_DIR = "results"

    # === 目标数 ===
    NUM_OBJECTIVES = 2      # 2: (路径长度, 威胁代价)  3: 加入路径平滑度

    # === 转角约束参数 ===
    THETA_H_MAX = 60.0       # 水平最大转角（度）
    THETA_V_MAX = 45.0       # 垂直最大转角（度）

    # === 路径评估参数 ===
    THREAT_RESAMPLE_N = 50   # threat_cost 弧长重采样点数

    # === RL 分层规划参数 ===
    RL_ENABLED = True        # 是否启用 RL 段平滑
    RL_EPISODES = 20000      # RL 段训练回合数
    RL_LR = 3e-4             # RL 学习率
    RL_MODEL_DIR = "rl_models"  # RL 模型保存目录
    RL_STEP_SIZE = 2.0       # 固定物理步长（米）
    RL_MAX_STEPS = 150       # 最大允许步数
    RL_STATE_DIM = 10        # RL 状态维度（5D基础 + 4D雷达 + 1D垂直净空）
    MAX_TURN_ANGLE = 18      # 最大转弯角度（度）
    RL_CAPTURE_RADIUS = 4.0  # RL 成功捕获半径（米）


class PaperConfig:
    """论文 MOEA-2DE 参数 (基于 Table 3, N 调整为 50 以支持 RL 初始化)"""
    POP_SIZE = 50
    MAX_GEN = 200           # 10,000 evaluations (50 × 200)
    SEED = 42

    # 维度扰动 (只执行一次)
    PERTURBATION_DELTA = 0.01
    PERTURBATION_SAMPLE_RATIO = 0.3

    # Peak 地形参数
    PEAK_WAYPOINTS = 50
    PEAK_TRAJECTORY = 200
    H_SAFE_PEAK = 200

    # Rugged 地形参数
    RUGGED_WAYPOINTS = 10
    RUGGED_TRAJECTORY = 50
    H_SAFE_RUGGED = 2

    # MOEA-2DE 专有参数
    ETA_C = 0.9             # 交叉概率
    ETA_M = 0.1             # 变异概率
    SD = 0.3                # 非关键维度随机替换概率

    # 评估重采样点数 (f2/cv 统一在此密度下计算)
    EVAL_RESAMPLE_N = 50

    # 起点终点 (固定对角路线，穿越全部建筑网格)
    START = (240.0, 240.0, 60.0)
    END   = (760.0, 760.0, 60.0)

    # 飞行高度
    Z_MIN = 5
    Z_MAX = 120

    RESULTS_DIR = "results"
    NUM_OBJECTIVES = 2


class PlannerConfig:
    """上层 Waypoint Planner 参数 (v2: Bézier→Waypoint 重构)"""
    # 状态空间
    STATE_DIM = 37          # 3(pos) + 2(goal_body) + 1(goal_dz) + 1(dist) + 1(progress) + 1(clearance) + 25(hmap) + 3(NFZ)
    ACTION_DIM = 2          # 2D 极坐标增量 (Δθ_norm, Δφ_norm)

    # Waypoint 几何
    STEP_SIZE = 30.0        # 固定步长 (m)
    MAX_THETA = 0.7853981633974483   # π/4, 最大水平偏转 ±45°
    MAX_PHI = 0.2617993877991494    # π/12, 最大俯仰角 ±15°

    # DEPRECATED: Bézier 遗留参数 (仅供旧代码兼容)
    BEZIER_RANGE = 50.0     # DEPRECATED
    BEZIER_SAMPLES = 20     # DEPRECATED
    MAX_DH = 15.0           # DEPRECATED

    # Episode
    MAX_PLANNING_STEPS = 50 # 最大规划步数 (30m × 50 = 1500m > 1414m 对角线)
    ARRIVE_RADIUS = 10.0    # 到达终点判定半径 (m)

    # 高度图
    HEIGHTMAP_SIZE = 5      # K×K 网格
    HEIGHTMAP_SPACING = 25.0 # 网格间距 (m) [前方视野(4-2)×25=50m]

    # Reward 系数 (4 项: progress + step + crash/arrive)
    SIGMA_PROGRESS = 8.0    # 主驱动力
    SIGMA_SAFE = 2.0        # DEPRECATED
    SIGMA_SMOOTH = -0.3     # DEPRECATED (Waypoint 无曲率项)
    SIGMA_HEIGHT = -1.5     # DEPRECATED
    R_ARRIVE = 50.0         # 到达终端奖励 (需 >> MAX_STEPS*R_STEP, 使成功 ep reward 显著为正)
    R_CRASH = -100.0        # 碰撞终端惩罚 (必须远超超时, 杜绝早撞止损)
    R_STEP = -0.5           # 每步固定代价 (超时≈-30 vs 碰撞=-100)
    R_TIMEOUT = -5.0        # 超时系数 (距离加权)
    SAFETY_THRESHOLD = 5.0  # DEPRECATED

    # 训练
    HIDDEN_DIM = 128
    EPISODES = 20_000
    LR = 3e-4
    BUFFER_CAPACITY = 200_000
    BATCH_SIZE = 256
    WARMUP_STEPS = 3000     # [1500→3000: 配合扩展视野, APF 正样本更多]
    GAMMA = 0.99
    TAU = 0.005

    # 复用
    START = Config.START
    END = Config.END
    Z_MIN = PaperConfig.Z_MIN
    Z_MAX = PaperConfig.Z_MAX
    MODEL_DIR = Config.RL_MODEL_DIR

    # === Wind-aware ASAC (L2) ===
    # 不覆盖原 37D 模型；wind-aware 走独立 state_dim + 独立 .pth 文件名
    STATE_DIM_WINDAWARE = 39                  # 37 + 2 (v_along_body, v_lateral_body)/V_NORM
    WINDAWARE_MODEL_NAME = 'planner_actor_windaware.pth'
    WINDAWARE_LOG_NAME = 'planner_train_log_windaware.json'
    WINDAWARE_V_NORM = 6.0                    # 风分量归一化基准 (m/s); training 上限同

    # === Wind-risk ASAC (L3) ===
    # 39 + 3 (abs_lateral_wind, predicted_drift, wind_risk_score)
    STATE_DIM_WINDRISK = 42
    WINDRISK_MODEL_NAME = 'planner_actor_windrisk.pth'
    WINDRISK_LOG_NAME = 'planner_train_log_windrisk.json'
    WINDRISK_DRIFT_HORIZON_S = 2.0
    WINDRISK_DRIFT_NORM = 12.0


class WindConfig:
    """Phase A: 风扰场默认参数。

    物理语义（强制）：
      - `wind_at(pos, t)` 中 t 是物理时间（秒），不是 step index
      - WaypointPlannerEnv 内部按 dt=2.0s 查询；HierarchicalPlanner 外层按 dt=0.2s 查询
      - 两层各按自己 `dt` 取样，分段常值风按 total_t 推进 segment
      - 仅 ego 受风；30m 步长是 air-relative commanded displacement
    """
    SPEED_LEVELS = (0.0, 5.0, 10.0, 15.0)   # m/s
    DEFAULT_DIR_DEG = 0.0                    # 0° = +x 方向
    DEFAULT_ALPHA_WIND = 1.0                 # 风耦合系数
    PIECEWISE_NUM_SEGMENTS = 5               # K 段
    PIECEWISE_SEG_DURATION = 2.0             # 每段 2 秒
    DEFAULT_TOTAL_DURATION = 1.0e6           # 常风 segment 兜底时长（秒）

    # === Wind sampling for ASAC training (L2 wind-aware) ===
    # 各 phase 的 (calm_prob, constant_prob, dynamic_prob, max_speed) 元组
    # phase A: 多 calm + 低风 constant；phase B: 中风 + 少 dynamic；phase C: full mix
    TRAIN_WIND_PHASE_A = (0.60, 0.35, 0.05, 3.0)
    TRAIN_WIND_PHASE_B = (0.40, 0.40, 0.20, 5.0)
    TRAIN_WIND_PHASE_C = (0.30, 0.35, 0.35, 6.0)
    # 动态风段长 (秒)；下界 ≥ 2.0s = WaypointPlannerEnv.flight_time_per_step
    TRAIN_DYN_NUM_SEGMENTS = 4
    TRAIN_DYN_SEG_DUR_RANGE = (2.0, 6.0)
