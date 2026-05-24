# 专利交底实验摘要

本文件由 `patent/summarize_patent_results.py` 从现有 CSV 自动生成。

## 关键事实

| 指标 | 数值 |
| --- | --- |
| etc_trials | 360 |
| wind_aware_trials | 180 |
| event_vs_periodic_h5_replan_reduction_min | 74.5% |
| event_vs_periodic_h5_replan_reduction_max | 84.7% |
| event_vs_periodic_h5_overall_sr | 0.483 vs 0.075 |
| strong_wind_sr_uplift_ws4 | 30.0% |
| strong_wind_collision_ws4 | 0.033 vs 0.133 |

## ETC vs Periodic 总体结果

| 方法 | n | SR | collision | trigger_count | replan_rate | replan_time_ms | total_time_ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| event_trigger | 120 | 48.3% | 14.2% | 6.217 | 0.0259 | 966.332 | 3792.981 |
| periodic_h10 | 120 | 10.8% | 51.7% | 28.708 | 0.0616 | 2484.940 | 4852.022 |
| periodic_h5 | 120 | 7.5% | 55.0% | 46.750 | 0.1227 | 4383.109 | 6193.415 |

## Event Trigger 相对 Periodic-H5 降频

| 风速 | event replan_rate | periodic_h5 replan_rate | 降频比例 | event SR | periodic_h5 SR |
| --- | --- | --- | --- | --- | --- |
| 0.0 | 0.0189 | 0.1236 | 84.7% | 55.0% | 17.5% |
| 2.0 | 0.0311 | 0.1220 | 74.5% | 45.0% | 5.0% |
| 4.0 | 0.0275 | 0.1224 | 77.5% | 45.0% | 0.0% |

## Wind-Aware 消融

| 风速 | actor | SR | collision | trigger_count | replan_rate | cross_track_drift |
| --- | --- | --- | --- | --- | --- | --- |
| 0.0 | wind_aware | 73.3% | 10.0% | 8.333 | 0.0187 | 0.002 |
| 0.0 | wind_blind | 60.0% | 3.3% | 6.333 | 0.0177 | 0.007 |
| 2.0 | wind_aware | 53.3% | 13.3% | 6.567 | 0.0436 | 0.394 |
| 2.0 | wind_blind | 56.7% | 6.7% | 6.267 | 0.0275 | 0.351 |
| 4.0 | wind_aware | 80.0% | 3.3% | 6.700 | 0.0175 | 0.865 |
| 4.0 | wind_blind | 50.0% | 13.3% | 6.267 | 0.0196 | 0.669 |

## Wind-Aware 相对 Wind-Blind 成功率提升

| 风速 | wind-aware SR | wind-blind SR | 提升 |
| --- | --- | --- | --- |
| 0.0 | 73.3% | 60.0% | 13.3% |
| 2.0 | 53.3% | 56.7% | -3.3% |
| 4.0 | 80.0% | 50.0% | 30.0% |
