# 分层 RL 工作汇报（导师汇报版）

> 对应仓库：`HiWA_RL`（Hierarchical Wind-Aware RL）
> 配套技术细节：[HIERARCHICAL_RL_STATUS.md](HIERARCHICAL_RL_STATUS.md)

---

## 1. 课题与定位

**课题**：低空动态环境下无人机路径规划。
**核心痛点**：纯全局重规划（periodic / time-triggered）计算开销大、决策冗余；纯局部反应缺乏长期方向感；在风扰动下两者鲁棒性都不足。

**我们的方案（一句话）**：
> 用 **分层 RL** 把规划解耦为「上层学何时重规划 + 朝哪里走」+「下层执行局部避障」，并在状态中显式注入 **风感知** 信息，提高强风下成功率。

---

## 2. 系统架构

```
┌─────────────────────────────────────┐
│ 上层 Global Decision Layer          │
│  - ASAC Waypoint Actor (2D 偏移)    │
│  - 触发器：Event / TTC / Periodic   │
└──────────────┬──────────────────────┘
               │ 子目标 + 重规划时机
┌──────────────▼──────────────────────┐
│ 下层 Local Execution Layer          │
│  - 局部轨迹生成 + 跟踪              │
│  - 碰撞规避 + clearance 检查        │
│  - 触发条件满足 → 回上层重规划      │
└──────────────┬──────────────────────┘
               │ 可执行轨迹点
               ▼
         无人机执行
```

- 上层不输出完整轨迹，仅输出 **「子目标 + 重规划时机」**；
- 下层在两次上层调用之间持续闭环执行；
- 形成 **执行 → 触发 → 重规划 → 再执行** 的闭环。

---

## 3. 已完成的工作

### 3.1 算法与环境实现

| 模块 | 文件 | 说明 |
|---|---|---|
| 上层环境（37D / 39D） | [rl/waypoint_planner_env.py](rl/waypoint_planner_env.py) | 2D 极坐标动作 (Δθ, Δφ)，固定步长 30 m，wind-aware 时状态 +2 维（机体系风分量） |
| 上层训练（ASAC） | [rl/train_planner.py](rl/train_planner.py)，[train_planner_windaware.py](train_planner_windaware.py) | wind-blind / wind-aware 两条训练入口 |
| 分层规划器 | [rl/hierarchical_planner.py](rl/hierarchical_planner.py) | 提供 `plan_with_event_trigger` / `plan_with_ttc_trigger` / `plan_always_replan`，统一执行积分器 `_step_kinematics` |
| 下层执行 | [rl/local_planner.py](rl/local_planner.py)，[rl/environment.py](rl/environment.py) | 局部跟踪 + 避障 |
| 风场 | [problem/terrain.py](problem/terrain.py)（`WindField`） | 推理时支持 snapshot/restore，保证多方法时间一致 |
| 配置 | [config.py](config.py) | 所有超参集中管理 |

### 3.2 训练产物（已固化）

[rl_models/](rl_models/) 中已有：
- 上层规划器：`planner_actor.pth`（wind-blind）、`planner_actor_windaware.pth`、`planner_actor_windaware_final.pth`
- 各场景对照基线：`asac_actor_s{1..4}.pth`、`ppo_actor_s{1..4}.pth`
- 对应 `*_train_log.json` 训练曲线

### 3.3 主线实验①：ETC vs Periodic 重规划

- 脚本：[_etc_vs_periodic.py](_etc_vs_periodic.py)
- 结果：[results/etc_vs_periodic/etc_vs_periodic_summary.csv](results/etc_vs_periodic/etc_vs_periodic_summary.csv)
- 规模：S3 + S4，**360 trials**

**核心结论**：
- 决策频率下降 **74.5% – 84.7%**（event 相对 periodic_h5）；
- 同时成功率显著更高：overall SR event ≈ 0.55 / 0.45 / 0.45，periodic_h5 仅 0.175 / 0.05 / 0.0；
- 说明事件触发并非在“减算力换性能”，而是 **算力↓ + 性能↑** 的双赢点。

### 3.4 主线实验②：Wind-Aware 状态消融

- 脚本：[_wind_aware_ablation.py](_wind_aware_ablation.py)
- 结果：[results/wind_aware_ablation/wind_aware_ablation_summary.csv](results/wind_aware_ablation/wind_aware_ablation_summary.csv)
- 规模：S3 + S4，**180 trials**

**核心结论**：
- ws = 4（强风）：wind-aware SR = **0.800**，wind-blind SR = **0.500**，**+30 pp**；
- ws = 2（中等风）：两者近似持平；
- 说明风感知收益主要在 **中高风速** 下显化，弱风条件下不会带来负担。

### 3.5 工程闭环

- 状态扩展 37D → 39D 已贯穿训练 + 推理；
- 推理阶段 **风场时间一致性**（snapshot/restore）问题已修复，确保 event/periodic 等多方法在同一 wind trace 上比较；
- 配套绘图脚本：[draw_replanning_comparison.py](draw_replanning_comparison.py)、[draw_training_curves.py](draw_training_curves.py)、[draw_los_pruning.py](draw_los_pruning.py)、[draw_obstacle_types.py](draw_obstacle_types.py)、[draw_scenario_topviews.py](draw_scenario_topviews.py)、[draw_system_overview.py](draw_system_overview.py) 等。

---

## 4. 主要贡献点（对论文）

1. **分层结构**：把规划任务拆分为 **战略层（何时 + 朝哪儿）** 与 **战术层（如何执行）**，用 RL 学战略层。
2. **ETC 重规划**：在 ETC 家族里用 **事件触发** 替代 **time-triggered（periodic）**，在 S3/S4 上同时降低 ~75–85% 决策频率并提升成功率。
3. **Wind-Aware 状态扩展**：仅增加 2 维机体系风分量，强风下成功率 +30 pp，几乎零代价。
4. **可复现实验闭环**：训练入口、模型权重、对照脚本、评估指标、绘图脚本均已落库。

---

## 5. 当前状态总览

| 项目 | 状态 |
|---|---|
| 上层 ASAC（wind-blind） | ✅ 已训练并固化 |
| 上层 ASAC（wind-aware, 39D） | ✅ 已训练并固化 |
| 下层执行器 | ✅ 完成 |
| 三种触发器（event / TTC / periodic） | ✅ 全部接入并可对照 |
| 主线实验①（ETC vs Periodic） | ✅ 已跑完，结论显著 |
| 主线实验②（Wind-Aware 消融） | ✅ 已跑完，结论显著 |
| 风场时间一致性 | ✅ 已修复 |
| 论文绘图脚本 | ✅ 主要图齐备 |

---

## 6. 下一步计划

- **A1**：用上面两组实测数字替换论文里旧的占位结果。
- **A2**：补一张 Pareto 图（x = `replan_rate`, y = `SR`, hue = `ws`, facet = `actor`），把 “降频 + 提升 SR” 的双赢区可视化。
- **A3**：把论文里 “Distance vs TTC” 的措辞统一改为 **「ETC 家族内事件函数消融」**（distance event / TTC shield / periodic baseline），避免与 time-triggered 的 TTC 缩写冲突。
- **A4（可选）**：在 S1/S2 上补一组小规模复跑，证明结论在简单场景下也成立（不退化）。

---

## 7. 一句话汇报口径

> 我们做了一个 **分层 RL + 风感知** 的低空路径规划器：上层学“什么时候重规划、往哪儿偏”，下层负责实时避障；**事件触发** 让决策频率下降约 75–85% 的同时成功率反而更高，**风感知状态** 在强风下把成功率再提 30 个百分点。整套训练-推理-对照-绘图链路已闭环，结果可直接写入论文。
