# 权利要求到代码映射（内部）

本文件仅供内部和代理人理解代码来源，不建议直接作为申请文件提交。

| 技术特征 | 代码/结果位置 | 说明 |
|---|---|---|
| 37D基础航点规划状态 | `rl/waypoint_planner_env.py`, `_get_state()` | 位置、目标方向、距离、进度、净空、高度图、禁飞区特征。 |
| 39D风感知状态 | `rl/waypoint_planner_env.py`, `wind_frame` | 支持`none/world/body`，body为沿航向/侧风优选实施例。 |
| 上层航点策略 | `rl/train_planner.py`, `load_planner()` | ASAC actor为当前实施例。 |
| 下层执行器 | `rl/hierarchical_planner.py`, `_step_kinematics()` | event、TTC、planner-only、periodic共用执行积分器。 |
| 事件触发 | `rl/hierarchical_planner.py`, `plan_with_event_trigger()` | 基于局部距离/净空风险。 |
| TTC触发 | `rl/hierarchical_planner.py`, `plan_with_ttc_trigger()` | 基于动态障碍物相对运动和风修正有效运动。 |
| 实际执行轨迹评估 | `utils/rl_eval.py`, `evaluate_with_executed_path()` | 优先使用`extra_info['executed_path']`计算安全指标。 |
| 风坐标消融入口 | `_wind_frame_ablation.py` | 输出`wind_frame_ablation_full.csv`和summary。 |
| 现有证据包 | `results/patent_evidence/` | 12800行试验数据及统计输出。 |
