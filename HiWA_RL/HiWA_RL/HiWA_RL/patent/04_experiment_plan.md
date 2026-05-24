# 补强实验计划

目标：把“算法能跑通”补强为“有可验证技术效果”，用于支撑发明专利的实用性和创造性。

## 1. 已有实验保留

| 实验 | 数据位置 | 用途 |
|---|---|---|
| ETC vs Periodic | `results/etc_vs_periodic/` | 证明事件触发降低重规划频率和计算开销 |
| Wind-Aware 消融 | `results/wind_aware_ablation/` | 证明机体系风感知状态提升强风鲁棒性 |
| TTC sanity/main | `results/_ttc_sanity/` | 证明 distance event、TTC event、periodic 和传统基线的相对表现 |

## 2. 必补实验

### E1：S1/S2 不退化验证

- 场景：S1、S2。
- 方法：event_trigger、periodic_h5、wind_aware、wind_blind。
- 风速：`ws=0`、`ws=2`、`ws=4`。
- 种子：至少 3 个；每个场景不少于 10 对 start/end。
- 目标：证明简单场景中 wind-aware 和 event trigger 不引入明显性能退化。

### E2：风向敏感性验证

- 场景：优先 S3/S4，必要时补 S1/S2。
- 风向：顺风、逆风、横风，建议 `wd=0/90/180/270` 或按路径主方向自动构造。
- 方法：wind_aware vs wind_blind。
- 目标：突出机体系沿航向/横向风分量的必要性。

### E3：触发机制消融

- 方法：distance event、TTC event、periodic_h5、periodic_h10。
- 指标：SR、collision、trigger_count、replan_rate、total_time_ms、replan_time_ms、min_clearance。
- 目标：说明事件触发不是单纯减少计算，而是在风险接近时触发，兼顾安全与效率。

## 3. 统一指标表

所有补强实验应输出下列字段：

```text
scenario,method_or_actor,wind_speed,wind_dir,seed,pair_id,
success,collision,arrived,failure_mode,
trigger_count,replan_rate,total_steps,
plan_time_ms,replan_time_ms,total_time_ms,
length,min_clearance,cross_track_drift
```

## 4. 通过标准

| 目标 | 通过阈值 | 现有支撑 |
|---|---:|---|
| 强风 wind-aware 优于 wind-blind | SR 提升 >= 20pp | 已有 +30pp |
| event 相对 periodic_h5 降频 | replan_rate 降低 >= 60% | 已有 74.5% 到 84.7% |
| 降频不牺牲成功率 | event SR >= periodic_h5 SR | 已有总体 0.483 vs 0.075 |
| 强风安全性改善 | collision 不高于 wind-blind | 已有 0.033 vs 0.133 |

## 5. 结果写法

专利文本中不要只写“性能更好”，建议写成：

- 在 S3/S4 强风环境下，采用机体系风感知状态后，任务成功率由 0.500 提升至 0.800。
- 在 S3/S4 三档风速中，事件触发重规划相对固定 5 步周期重规划的重规划频率降低 74.5% 到 84.7%。
- 在强风环境下，风感知方案的碰撞率由 0.133 降低至 0.033。

## 6. 数据管理要求

- 新增实验结果放入 `results/patent_supplement/`，避免覆盖已有论文结果。
- 每组实验保存 full CSV、summary CSV、运行日志和版本说明。
- 提交代理人前，用 `patent/summarize_patent_results.py` 重新生成关键表，确保交底书数字可复算。

