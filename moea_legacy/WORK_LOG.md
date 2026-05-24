# MOEA-2DE + 轻量级 RL 增强 — UAV 3D 路径规划

> 本文档记录了将**轻量级强化学习（RL）实时路径规划方法**与**MOEA-2DE 多目标进化算法**相结合的全部工作内容、创新点和技术细节。

---

## 一、项目背景

### 1.1 原始项目：MOEA-2DE

MOEA-2DE（Multi-Objective Evolutionary Algorithm with Dimensional Exploration and Discrepancy Evolution）是一个面向 UAV 3D 路径规划的多目标进化算法，包含两大核心创新：

- **维度扰动（Dimensional Perturbation）**：周期性地对决策变量进行微扰，通过目标值变化量识别"关键维度"，将搜索资源集中到对目标影响大的维度上。
- **差异性自适应进化（Discrepancy Evolution）**：实时计算种群在决策空间和目标空间的差异度，当种群分散时偏向收敛策略（DE/current-to-best），当种群聚集时偏向多样性策略（DE/rand/1），自适应平衡探索与开发。

原始问题设定：
- **决策变量**：中间 D 个路径节点的 `(x_i, z_i)`，y 轴均匀分布
- **目标函数**：`f1 = 路径长度`（最小化）、`f2 = 威胁代价`（最小化）
- **约束**：路径不穿越地形（地形碰撞 + 安全高度）

### 1.2 融合论文

**"A Lightweight Reinforcement-Learning-Based Real-Time Path-Planning Method for Unmanned Aerial Vehicles"**

论文核心思想：
- 使用极小的 MLP 策略网络（<5K 参数），将复杂 3D 环境压缩为低维状态向量
- 通过 REINFORCE 策略梯度训练，学习局部路径决策
- 强调**实时性**和**轻量化**，适合嵌入其他计算密集型框架中

---

## 二、创新点概述

本次工作实现了 **5 大创新融合**：

| 编号 | 创新点 | 核心思想 |
|------|--------|----------|
| 1 | RL 引导的智能种群初始化 | 用训练好的策略网络生成高质量初始个体，替代部分随机初始化 |
| 2 | RL 引导的第三进化策略 | 在差异度自适应框架中加入 RL 引导策略分支，三策略协同进化 |
| 3 | 三目标优化扩展 | 新增路径平滑度目标 f3，从 2 目标扩展到 3 目标 |
| 4 | 威胁源与禁飞区环境建模 | 引入 ThreatSource 和 NoFlyZone，丰富环境复杂度 |
| 5 | 轻量级策略网络的压缩感知环境表征 | 将复杂 3D 环境压缩为 10 维状态向量 |

---

## 三、详细技术方案

### 3.1 创新 1：RL 引导的智能种群初始化

**问题**：传统进化算法的随机初始化导致早期种群质量低、收敛速度慢。

**方案**：

```
种群 = [RL个体 × N×ratio] + [随机个体 × N×(1-ratio)]
```

1. 在 MOEA-2DE 启动前，先用 REINFORCE 训练一个轻量策略网络
2. 策略网络以不同噪声强度生成 `N × rl_ratio` 个初始个体
3. 噪声从 0.05 递增到 0.30，保证 RL 个体既有质量又有多样性
4. 其余个体仍然随机生成，保持种群多样性

**关键文件**：
- `rl/lightweight_policy.py`：3 层 MLP (10→64→64→2)，Tanh 输出
- `rl/train_policy.py`：REINFORCE + 梯度裁剪 + 递减探索噪声
- `problem/uav_problem.py` → `rl_enhanced_population()`

### 3.2 创新 2：RL 引导的第三进化策略

**原始框架**：差异度 > 阈值 → 收敛策略 / ≤ 阈值 → 多样性策略

**改进框架**：三区间自适应

```
convergence_tendency > 0.6  →  收敛策略 (DE/current-to-best)
0.3 ≤ tendency ≤ 0.6       →  RL 引导策略 (DE/rand + RL微调)
tendency < 0.3              →  多样性策略 (DE/rand)
```

RL 引导策略的工作方式：
1. 先用 DE/rand/1 生成基础变异向量
2. 对每个路径节点构建局部状态向量
3. 调用策略网络获得局部调整建议
4. 以 `strength` 参数控制 RL 建议的影响力度

**关键文件**：
- `operators/discrepancy_evolution.py`：`adaptive_parameters()` 新增 `rl_guided` 策略分支
- `operators/rl_local_search.py`：`rl_guided_perturbation()` 实现逐节点 RL 微调

### 3.3 创新 3：三目标优化扩展

新增第三目标 **路径平滑度**（Path Smoothness）：

$$f_3 = \sum_{i=1}^{N-2} \arccos\left(\frac{\vec{v}_i \cdot \vec{v}_{i+1}}{|\vec{v}_i||\vec{v}_{i+1}|}\right)$$

其中 $\vec{v}_i = P_{i+1} - P_i$ 是相邻路径段的方向向量。

同时新增辅助的能耗模型：
$$E = \sum_{i} d_{h,i} + \alpha_{climb} |\Delta z^+| + \alpha_{descend} |\Delta z^-|$$

**影响**：
- `UAVPathProblem` 通过 `num_objectives` 参数支持 2 目标或 3 目标
- 环境选择（NSGA-II 风格）自动适应目标维度
- 超体积计算扩展为 3D Monte-Carlo 近似

### 3.4 创新 4：威胁源与禁飞区

**ThreatSource**：
- 位于 (x, y, z) 的威胁源，有效半径 `radius`，强度 `intensity`
- 威胁值高斯衰减：$T(d) = I \cdot \exp(-0.5 (d / 0.4r)^2)$，$d < r$ 时有效

**NoFlyZone**：
- 圆柱形禁飞区，中心 (x, y)，水平半径 r，高度范围 [z_min, z_max]
- 约束违反度 = max(0, r - 水平距离)

4 个地形场景的威胁配置：

| 场景 | 特点 | 威胁源数 | 禁飞区数 |
|------|------|----------|----------|
| 1 | 中等难度 | 2 | 1 |
| 2 | 密集障碍+山谷 | 3 | 2 |
| 3 | 开阔+多威胁 | 4 | 1 |
| 4 | 峡谷+密集禁飞 | 2 | 3 |

### 3.5 创新 5：压缩感知环境表征

RL 环境的状态向量仅 **10 维**，包含：

| 维度 | 含义 | 取值范围 |
|------|------|----------|
| 0-2 | 相对目标方向（归一化） | [-1, 1] |
| 3 | 离地净空高度（归一化） | [-1, 1] |
| 4-5 | 前方地形 x/y 梯度 | [-∞, +∞] |
| 6 | 到最近山峰的归一化距离 | [0, 1] |
| 7 | 剩余步数比例 | [0, 1] |
| 8 | 当前归一化飞行高度 | [0, 1] |
| 9 | 前进完成比例 | [0, 1] |

这种设计参考了论文中的核心思想：不直接暴露完整地形网格，而是通过局部感知提取最关键的信息。

---

## 四、代码架构

### 4.1 新增文件

```
rl/
├── __init__.py              # RL 模块包
├── environment.py           # UAVPathEnv: Gym 风格环境
├── lightweight_policy.py    # LightweightPolicy: 3层MLP策略网络
└── train_policy.py          # REINFORCE 训练 + 模型保存/加载

operators/
└── rl_local_search.py       # rl_guided_perturbation: RL引导的逐节点微调

main_experiment.py           # 对比实验入口（4场景 × 4配置）
```

### 4.2 修改的文件

| 文件 | 修改内容 |
|------|----------|
| `problem/uav_problem.py` | 新增 `path_smoothness()`、`energy_cost()`、`rl_enhanced_population()`；支持 `num_objectives` 参数；评估函数支持 2/3 目标 |
| `problem/terrain.py` | 新增 `ThreatSource`、`NoFlyZone` 类；场景 1-2 增加威胁；新增场景 3、4 |
| `config.py` | 新增 `NUM_OBJECTIVES`、`RL_ENABLED`、`RL_EPISODES`、`RL_LR`、`RL_INIT_RATIO`、`RL_MODEL_DIR` |
| `operators/discrepancy_evolution.py` | `adaptive_parameters()` 新增 `rl_guided` 策略；`generate_offspring_adaptive()` 接受并使用 RL 策略 |
| `algorithms/moea_2de.py` | 构造函数接受 `rl_policy/rl_env`；初始化使用 RL 增强种群；历史记录支持 `best_f3` |
| `utils/metrics.py` | 新增 `hypervolume_3d()`（Monte-Carlo）和通用 `hypervolume()` 接口 |
| `utils/visualization.py` | 新增威胁源/禁飞区 3D 渲染；`plot_pareto_front_3d()`、`plot_parallel_coordinates()` |
| `requirements.txt` | 新增 `torch>=2.0` |

### 4.3 整体运行流程

```
main_experiment.py
    │
    ├── 对每个场景 (1-4):
    │     │
    │     ├── 创建地形 + 威胁源 + 禁飞区
    │     │
    │     ├── (可选) REINFORCE 训练策略网络
    │     │         ↓
    │     │   rl/train_policy.py → LightweightPolicy
    │     │
    │     ├── [A] MOEA-2DE (原始 2obj)     ─→ Pareto前沿 + 指标
    │     ├── [B] MOEA-2DE+RL (2obj)       ─→ Pareto前沿 + 指标
    │     ├── [C] MOEA-2DE (3obj)          ─→ Pareto前沿 + 指标
    │     └── [D] MOEA-2DE+RL (3obj)       ─→ Pareto前沿 + 指标
    │
    └── 汇总表 + 可视化
```

---

## 五、实验配置

```python
# config.py 默认参数
POP_SIZE = 100
MAX_GEN = 200
NUM_WAYPOINTS = 10
SEED = 42

# RL 参数
RL_ENABLED = True
RL_EPISODES = 300
RL_LR = 3e-4
RL_INIT_RATIO = 0.5
```

### 运行方式

```bash
# 安装依赖
pip install -r requirements.txt

# 运行对比实验
python main_experiment.py

# 或运行原始实验
python main.py
```

---

## 六、预期效果与分析

### 6.1 RL 增强初始化优势

| 指标 | 预期改进 | 原因 |
|------|----------|------|
| 早期 HV | 显著提升 | RL 生成的初始个体质量远优于随机个体 |
| 收敛速度 | 加快 30-50% | 起始种群即包含可行且优质的路径 |
| 最终解质量 | 小幅提升 | 好的初始化避免陷入局部最优 |

### 6.2 三策略协同进化优势

- **收敛策略**（高差异度区）：快速聚拢到 Pareto 前沿附近
- **RL 引导策略**（中等差异度区）：利用学习到的地形知识进行智能局部搜索
- **多样性策略**（低差异度区）：防止过早收敛，扩展 Pareto 前沿

### 6.3 三目标优化优势

路径平滑度作为第三目标，直接关系到 UAV 的：
- 实际可执行性（转弯半径限制）
- 飞行安全性（急转弯时姿态不稳定）
- 实际能耗（频繁转向增加能量消耗）

---

## 七、PyTorch 不可用时的回退机制

当系统未安装 PyTorch 时：
1. `LightweightPolicy` 自动切换为基于规则的启发式策略
2. 启发式规则：朝目标方向飞行 + 根据净空高度调整高度 + 避开地形梯度
3. 所有 RL 相关功能继续工作，只是初始化质量退化为启发式水平
4. MOEA-2DE 的核心进化机制不受影响

---

## 八、文件清单

```
MOEA/
├── config.py                  # [已修改] 配置参数
├── main.py                    # [未修改] 原始实验入口
├── main_experiment.py         # [新增]   对比实验入口
├── requirements.txt           # [已修改] 依赖列表
├── WORK_LOG.md                # [新增]   本文档
│
├── algorithms/
│   └── moea_2de.py            # [已修改] MOEA-2DE 主算法
│
├── operators/
│   ├── crossover.py           # [未修改]
│   ├── dimensional_perturbation.py  # [未修改]
│   ├── discrepancy_evolution.py     # [已修改] 三策略自适应进化
│   ├── mutation.py            # [未修改]
│   └── rl_local_search.py     # [新增]   RL引导局部搜索
│
├── problem/
│   ├── terrain.py             # [已修改] 威胁源/禁飞区/新场景
│   └── uav_problem.py         # [已修改] 三目标 + RL初始化
│
├── rl/
│   ├── __init__.py            # [新增]   RL模块
│   ├── environment.py         # [新增]   Gym风格环境
│   ├── lightweight_policy.py  # [新增]   轻量策略网络
│   └── train_policy.py        # [新增]   REINFORCE训练
│
├── utils/
│   ├── metrics.py             # [已修改] 3D超体积
│   ├── moo_utils.py           # [未修改]
│   └── visualization.py       # [已修改] 威胁可视化/3D Pareto/平行坐标
│
└── results/                   # 实验结果输出目录
```
