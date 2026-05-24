# 权利要求到证据映射

| 权利要求特征 | 证据模块 | 指标 | 图表 |
|---|---|---|---|
| 分层闭环导航方法流程 | 技术方案流程图 | 规划、执行、评估、重规划闭环 | 图1 |
| 系统模块结构 | 系统模块图 | 状态获取、风险状态、上层决策、执行、评估、调度 | 图2 |
| 风扰风险状态与当前航迹耦合 | 风状态构建图、wind-aware消融 | 成功率、碰撞率、横向漂移、TTC violation | 图3、图5 |
| 风险驱动高层策略调度 | event vs periodic实验 | replan count、replan rate、成功率、碰撞率 | 图4、图6 |
| 基于实际执行轨迹评估 | executed-path evaluator、保存轨迹文件 | executed clearance、collision、drift | 图8 |
| 以当前真实执行位置重规划 | 闭环重规划流程、轨迹对比 | path safety gap、重规划成功率 | 图4、图8 |
| TTC风险事件 | TTC补强实验 | TTC violation、trigger overhead、安全-调用预算 | 图7 |
| ASAC优选实施例 | 当前模型实施例 | 成功率、碰撞率 | `summary.csv`、训练日志 |
| periodic/always-replan基线 | 非权利要求实验对照 | SR与replan rate权衡 | `periodic_sweep.csv`、future always-replan表 |
