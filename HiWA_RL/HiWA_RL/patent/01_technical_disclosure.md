# 技术交底书：事件触发式风感知分层强化学习无人机路径规划

## 1. 发明名称

一种低空动态风扰环境下无人机事件触发式风感知分层强化学习路径规划方法及系统。

## 1.1 快速递交版定位

本交底书用于中国发明专利首版快速递交。主案应稳定在“机体系风感知状态 + 上层 waypoint 偏移 + 事件触发重规划 + 下层风扰运动学执行与障碍规避 + 连续可执行轨迹输出”的组合技术方案，避免扩展为泛泛的强化学习路径规划或泛泛的分层导航。

申请日前，论文投稿、代码公开、答辩公开材料、海报和线上报告均应暂停；取得申请号后再恢复相关公开动作。

## 2. 技术领域

本发明涉及无人机自主导航、低空路径规划、强化学习控制、动态障碍规避和风扰鲁棒规划，尤其涉及一种在低空动态风扰环境中基于事件触发重规划和风感知状态构建的分层强化学习路径规划方法及系统。

## 3. 背景技术与待解决问题

低空无人机在山地、建筑物、禁飞区和动态障碍并存的环境中飞行时，需要同时满足安全避障、轨迹可执行、计算开销可控和风扰鲁棒性要求。现有方案存在以下问题：

1. 固定周期重规划会产生大量冗余决策。在环境未发生实质风险变化时仍频繁调用上层规划器，增加计算开销，并可能引入不必要的路径振荡。
2. 纯局部避障方法缺乏长期方向感，容易在复杂障碍布局中陷入局部反应。
3. 普通强化学习路径规划若未显式建模风扰，强风或横风条件下易出现航迹漂移、碰撞率升高或到达率下降。
4. 仅使用全局坐标系风速难以直接反映风对当前飞行方向的影响，策略网络难以学习沿航向风和横向风对执行轨迹的差异作用。

本发明要解决的技术问题是：在低空动态风扰环境中，降低固定周期重规划造成的计算冗余，同时提高强风条件下的任务成功率和避障鲁棒性。

## 4. 技术方案概述

本方案将无人机路径规划拆分为上层全局决策和下层局部执行两层：

- 上层全局决策层：基于强化学习策略网络生成 waypoint 偏移，并由事件触发模块决定何时重规划。
- 下层局部执行层：根据上层子目标执行局部轨迹跟踪、风扰运动学积分和障碍规避。
- 风感知状态构建：将环境风速投影到无人机机体系，形成沿航向风分量和横向风分量，并拼接到上层策略状态中。
- 事件触发重规划：当障碍距离、TTC 风险或安全阈值满足触发条件时调用上层策略更新子目标；否则继续由下层执行当前局部轨迹。

该组合形成“状态获取 -> 风感知编码 -> 上层子目标生成 -> 下层执行 -> 事件触发 -> 重规划”的闭环。

## 5. 系统模块

```mermaid
flowchart TD
    A[环境与无人机状态获取] --> B[风感知状态构建模块]
    B --> C[上层强化学习决策模块]
    C --> D[事件触发重规划模块]
    D --> E[下层局部执行与避障模块]
    E --> F[可执行轨迹输出]
    E --> G{触发条件满足?}
    G -- 否 --> E
    G -- 是 --> C
```

模块说明：

| 模块 | 输入 | 输出 | 作用 |
|---|---|---|---|
| 状态获取模块 | 位置、目标、地形、障碍、风场 | 原始状态 | 汇总规划所需环境信息 |
| 风感知状态构建模块 | 风速向量、当前航向、归一化参数 | 机体系风分量 | 表征顺逆风和横风影响 |
| 上层强化学习决策模块 | 37D 或 39D 状态 | waypoint 偏移 | 决定朝哪里走 |
| 事件触发重规划模块 | clearance、TTC、步数、阈值 | 是否重规划 | 决定何时更新上层子目标 |
| 下层局部执行模块 | 当前子目标、风扰、障碍 | 可执行轨迹点 | 执行跟踪、避障和积分 |

## 6. 方法流程

```mermaid
sequenceDiagram
    participant U as 无人机/环境
    participant S as 状态构建
    participant P as 上层策略网络
    participant T as 事件触发器
    participant L as 下层执行器

    U->>S: 获取位置、目标、障碍、风场
    S->>S: 将风速投影到机体系
    S->>P: 输出包含风分量的状态向量
    P->>L: 输出 waypoint 偏移/子目标
    loop 每个执行步
        L->>U: 风扰运动学积分与局部避障
        L->>T: 提交 clearance/TTC/动态障碍状态
        T-->>L: 未触发则继续执行
        T-->>P: 触发则请求重规划
    end
    L->>U: 输出连续可执行轨迹
```

### 6.1 状态构建

基础状态包括当前位置、目标相对位置、目标距离、进度、局部高度图、最近禁飞区特征和安全距离特征。风感知实施例在基础状态上增加 2 维机体系风分量：

```text
s_wind = [v_along_body / V_norm, v_lateral_body / V_norm]
state_wind_aware = concat(state_base_37d, s_wind)
```

其中 `v_along_body` 表示沿当前航向的风分量，`v_lateral_body` 表示横向风分量，`V_norm` 为归一化基准速度。

### 6.2 上层动作

上层策略网络输出 2 维极坐标偏移动作：

```text
a = [Delta theta_norm, Delta phi_norm]
waypoint_next = current_pos + fixed_step * direction(a)
```

该动作不直接表示完整轨迹，而表示下一局部参考点或航向偏移。

### 6.3 事件触发

可选触发方式包括：

1. 距离阈值触发：当局部射线探测到的最小安全距离低于阈值时触发重规划。
2. TTC 触发：结合动态障碍相对位置、相对速度和风修正后的有效速度计算碰撞时间，低于阈值时触发重规划。
3. 固定周期触发：作为对照基线，不作为主优选实施例。

### 6.4 下层执行

下层执行器根据当前 waypoint 和风扰向量进行运动学积分，并持续检查地形、静态障碍、动态障碍和禁飞区约束。若触发器未激活，则继续执行当前局部轨迹；若触发器激活，则调用上层策略生成新的子目标。

## 7. 关键伪代码

```text
Input: start, goal, terrain, obstacles, wind_field, actor_policy
Output: executed_path

state <- build_state(start, goal, terrain, obstacles)
wind_body <- project_wind_to_body_frame(wind_field, current_heading)
state <- concat(state, normalize(wind_body))
waypoint <- actor_policy(state)

while not arrived and not timeout:
    wind_vec <- wind_field.wind_at(position, physical_time)
    position <- step_kinematics(position, waypoint, wind_vec)
    executed_path.append(position)

    clearance <- ray_cast_clearance(position, terrain, obstacles)
    ttc <- compute_ttc_if_dynamic_obstacles(position, wind_vec, obstacles)

    if clearance < threshold or ttc < tau_ttc:
        state <- rebuild_state(position, goal, terrain, obstacles, wind_field)
        waypoint <- actor_policy(state)

return executed_path
```

## 8. 实施例与实验效果

现有实验可作为实施例数据：

| 实验 | 规模 | 关键效果 |
|---|---:|---|
| ETC vs Periodic | S3/S4，3 档风速，360 trials | event trigger 相对 periodic_h5 的重规划频率下降 74.5% 到 84.7% |
| Wind-Aware 消融 | S3/S4，3 档风速，180 trials | 强风 `ws=4` 下 SR 从 0.500 提升到 0.800 |
| 强风碰撞率 | S3/S4，`ws=4` | wind-aware 碰撞率 0.033，wind-blind 碰撞率 0.133 |
| 风风险门控分析 | 1440 rows | 强横风 SR 相对 wind-aware event 提升 0.208333；非退化检查 6/6；验证门 4/4 |

建议以 `patent/generated/experiment_summary.md` 中的复算结果为交底书最终数据源。

当前风风险门控分析来源于 `results/wind_risk_gate_p3s3_extended_lookahead/analysis/analysis_report.md`，可作为代理人理解技术效果和后续答复储备，不必阻塞首版递交。

## 9. 有益效果

1. 相比固定周期重规划，本方案显著减少上层策略调用次数和重规划时间。
2. 通过事件触发机制避免无风险阶段的冗余重规划，同时在风险接近时及时更新子目标。
3. 通过机体系风感知状态，使策略能区分顺逆风和横风影响，提高强风环境下的任务成功率。
4. 上层只输出子目标，下层负责可执行轨迹与避障，降低策略输出空间复杂度并增强落地可行性。
5. 风场 snapshot/restore 机制支持多方法在同一风场时间线下公平对比，便于验证技术效果。

## 10. 代码与结果对应关系

| 内容 | 对应文件 |
|---|---|
| 上层状态构建与 37D/39D 状态 | `rl/waypoint_planner_env.py` |
| 分层规划、事件触发、TTC 触发 | `rl/hierarchical_planner.py` |
| 风场接口与时间一致性 | `problem/terrain.py` |
| ETC 对照实验 | `_etc_vs_periodic.py`、`results/etc_vs_periodic/` |
| Wind-Aware 消融 | `_wind_aware_ablation.py`、`results/wind_aware_ablation/` |

## 11. 交底注意事项

- 本文档是技术交底材料，不是最终法律文本。
- 权利要求应绑定无人机路径规划、风扰状态、轨迹执行和避障输出，避免被审查为纯算法抽象。
- 申请日前保持保密，先提交申请再进行论文投稿或代码公开。
- 首版递交不等待补强实验；S1/S2 不退化、风向敏感性和触发机制消融可在取得申请号后继续补强。
