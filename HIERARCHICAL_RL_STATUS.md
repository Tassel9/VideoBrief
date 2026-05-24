# 分层 RL 工作总结（按“全局-局部分层”口径）

你指出得非常对：我们当前这条线不是“空间分层”或“多智能体分层”，本质是典型的规划任务分层。

---

# 一、我们的分层本质是什么？

一句话总结：

> 把路径规划拆成两层：上层负责“何时以及向哪里重规划”，下层负责“如何安全执行局部轨迹”。

---

# 二、架构整体结构（核心）

当前系统结构（对应代码实现）如下：

```text
				┌──────────────────────────────┐
				│   Global Decision Layer      │  ← 上层（全局决策）
				│  ASAC Waypoint + Trigger     │
				│  (Event/TTC/Periodic)        │
				└───────────┬──────────────────┘
										↓ 子目标/重规划时机
				┌──────────────────────────────┐
				│   Local Execution Layer      │  ← 下层（局部执行）
				│  Local Planner + Obstacle    │
				│  Avoidance / Tracking        │
				└───────────┬──────────────────┘
										↓
								 连续轨迹执行
```

关键点：
不是两个并行模块，而是强依赖关系：上层给策略信号，下层实时落地执行。

---

# 三、上层（Global Decision Layer）在做什么？

### 1) 生成全局引导动作（Waypoint 偏移）

- 由 ASAC actor 输出 2D 偏移动作，用于更新高层参考点。
- 状态有两种口径：
	- wind-blind：37D
	- wind-aware：39D（增加机体系风分量 2 维）

作用：
- 决定“往哪里走”
- 在复杂障碍布局中提供长期导向

### 2) 决定何时重规划（触发策略）

我们已经实现三类触发器：

- Event Trigger（主线）：按距离阈值触发
- TTC Trigger：ETC 家族内的另一种触发函数
- Periodic：固定间隔重规划（time-triggered 基线）

作用：
- 决定“什么时候需要重新做高层决策”
- 直接影响计算负载和决策频率

### 3) 上层输出什么？

不是完整轨迹，而是：

```text
重规划时机 + 当前高层子目标（局部参考点）
```

---

# 四、下层（Local Execution Layer）在做什么？

### 输入信息

来自三部分：

```text
1. 当前环境与障碍几何（terrain + 动态障碍）
2. 上层给出的当前参考目标/航向意图
3. 执行器自身运动学与碰撞约束
```

### 核心机制

1. 局部轨迹生成与跟踪
- 将上层意图转成可执行路径段。

2. 碰撞规避与安全检查
- 执行过程中持续检查障碍和清障距离。

3. 在触发条件满足时请求上层重规划
- 形成闭环：执行 → 触发 → 更新子目标 → 再执行。

### 输出

```text
一步步可执行的轨迹点序列（并最终到达目标）
```

---

# 五、分层之间的真正关系

不是：
- 上层算一次，然后下层完全独立跑完。

而是：

```text
上层持续提供“目标与触发规则”
↓
下层按当前局部状态执行
↓
一旦触发条件成立，回到上层更新决策
```

也就是：
上层负责长期方向与决策节奏，下层负责实时控制与安全落地。

---

# 六、为什么采用这种分层？

我们的问题设定是低空动态环境：

- 只做高频全局重规划：计算开销高，决策冗余明显
- 只做局部反应：容易缺乏长期导向

分层后的收益：

| 层级 | 解决的问题 |
|---|---|
| 上层 | 提供全局方向，并控制重规划频率 |
| 下层 | 在动态障碍中做实时避障和轨迹执行 |

组合效果：

```text
更低决策频率 + 不下降（甚至提升）的任务成功率
```

---

# 七、我们的“本质抽象”

当前系统可抽象为：

```text
战略层：何时重规划 + 往哪里偏移（上层 ASAC + Trigger）
		↓
战术层：局部轨迹生成与避障执行（下层执行器）
		↓
执行层：无人机按轨迹推进
```

---

# 八、当前已完成工作（结果导向）

### 1) 主线贡献①：ETC 对比 Periodic 已跑完

- 脚本：[ _etc_vs_periodic.py ](_etc_vs_periodic.py)
- 输出：[ results/etc_vs_periodic/etc_vs_periodic_summary.csv ](results/etc_vs_periodic/etc_vs_periodic_summary.csv)
- 规模：S3+S4，360 trials

核心结论：
- 决策频率下降 74.5% 到 84.7%（event 对比 periodic_h5）
- 同时成功率更高（overall：event 0.55/0.45/0.45，明显优于 periodic_h5 0.175/0.05/0.0）

### 2) 主线贡献②：wind-aware 消融已跑完

- 脚本：[ _wind_aware_ablation.py ](_wind_aware_ablation.py)
- 输出：[ results/wind_aware_ablation/wind_aware_ablation_summary.csv ](results/wind_aware_ablation/wind_aware_ablation_summary.csv)
- 规模：S3+S4，180 trials

核心结论：
- ws=4 强风下，wind-aware SR=0.800，wind-blind SR=0.500，提升 +30 个百分点
- ws=2 近似持平，说明风状态增益主要体现在中高风速

### 3) 工程实现已闭环

- 风感知状态扩展（37D → 39D）已接入训练和推理
- 训练入口和权重管理已完成
- 推理阶段风场时间一致性（snapshot/restore）问题已处理

关键实现文件：
- [ config.py ](config.py)
- [ rl/waypoint_planner_env.py ](rl/waypoint_planner_env.py)
- [ rl/train_planner.py ](rl/train_planner.py)
- [ rl/hierarchical_planner.py ](rl/hierarchical_planner.py)
- [ train_planner_windaware.py ](train_planner_windaware.py)

---

# 九、最终一句话总结

我们目前这条分层 RL 主线的本质是：

> 用上层策略学习“何时重规划、朝哪里走”，用下层执行器在动态环境中实时避障落地；在此基础上，ETC 显著降低决策频率，wind-aware 状态在强风下显著提升鲁棒性，形成了可复现实验闭环。

---

## 下一步（可直接写入论文）

- A1：将论文中的旧占位数字替换为当前实测结论（ETC 74.5% 到 84.7% 降频 + 强风下 +30pp SR）
- A2：绘制 Pareto 图（x: replan_rate, y: SR, hue: ws, facet: actor）
- A3：把“Distance vs TTC”改写为“ETC 家族内事件函数消融”，避免术语混淆
