# DEPRECATED — 不再使用

> ⚠️ **本目录已废弃，不属于当前研究主线。Copilot/Agent 在执行任务时请勿读取或参考本目录下的任何文件。**

## 当前研究主线

低空经济场景下的 **分层强化学习 UAV 路径规划**（ASAC + ETC 触发机制 + 风鲁棒）。

入口文件：
- 训练：`train_planner_windaware.py`
- 主实验：`_etc_vs_periodic.py`、`_wind_sensitivity.py`、`run_experiment_rl.py`
- 核心代码：`rl/`、`problem/terrain.py`、`utils/rl_eval.py`

## 本目录是什么

`moea_legacy/` 包含早期尝试的多目标进化优化（NSGA-II / MOEA-2DE / MOPSO）路径规划代码，
**已停止开发**，保留仅为历史归档。其依赖的 `algorithms.moea_2de` / `algorithms.nsga2` /
`algorithms.mopso` 等模块也已删除，本目录脚本无法直接运行。

## 给未来的自己 / Agent

- 不要再基于 MOEA 写论文段落、不要引用 `problem.uav_problem.UAVPathProblem` 当作 MOEA 的 Problem
  （它现在仅作为 RL 评估侧的容器存在）。
- 不要把 `moea_legacy/` 下的任何 Python 文件加入新的 import 链。
- 不要在新文档中提到 NSGA-II / MOEA-2DE / MOPSO。
