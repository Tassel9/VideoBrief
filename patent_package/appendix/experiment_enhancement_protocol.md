# 实验补强方案

本文件记录可选验证方式，用于补强创造性论证，不构成独立权利要求的必要限定。

## 一、body-frame vs world-frame

目的：证明风场需要转换为与当前航迹耦合的风险状态，同时保留主权利要求的宽保护范围。

实验变体：

- `wind_frame=none`
- `wind_frame=world`
- `wind_frame=body`

实现入口：

- 训练body模型：`python train_planner_windaware.py --wind-frame body`
- 训练world模型：`python train_planner_windaware.py --wind-frame world`
- 评估：`python _wind_frame_ablation.py --frames none world body`

指标：成功率、碰撞率、横向漂移、最小净空、TTC violation、trigger count、replan rate。

## 二、planned vs executed

目的：证明规划路径安全与实际执行轨迹安全存在失配，并证明事件/TTC闭环重规划能够缓解失配。

需要展示：规划路径、无重规划执行轨迹、event/TTC重规划后的执行轨迹、风险区域和重规划点。

## 三、TTC trigger evidence

目的：证明TTC触发不是距离阈值的简单替换，也不是“重规划越多越好”。

对照：`planner_only`、`distance_event`、`event_ttc`、`periodic_h3/h5/h10/h20`、`always_replan`。

指标：成功率、碰撞率、TTC violation、replan count、replan rate、trigger overhead。
