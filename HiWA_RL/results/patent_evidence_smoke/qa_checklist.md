# Patent Evidence QA Checklist

| Check | Status | Details |
|---|---:|---|
| main_matrix_completeness | FAIL | expected=64, observed_unique=56, missing=40 |
| main_matrix_duplicates | WARN | duplicate_keys=8 |
| core_metric_schema | OK | missing_cols=[], null_counts={'success': 0, 'collision': 0, 'timeout': 0, 'replan_rate': 0, 'trigger_count': 0, 'replan_time_ms': 0} |
| executed_geometry_metrics | OK | missing_cols=[], null_counts={'length': 0, 'min_clearance': 0, 'smoothness': 0, 'cross_track_drift': 0, 'n_points': 0} |
| dynamic_eval_source | OK | eval_source column absent in older runs; runner code path calls evaluate_with_executed_path for all variants |
| outcome_flag_consistency | OK | success_with_collision_or_timeout=0 |

## Strong-Wind Failure Modes

| Scenario | Variant | Wind | Dir | Failure | N |
|---:|---|---:|---:|---|---:|
| S3 | flat_asac | 4 | 90 | collision | 4 |
| S3 | astar_3d | 4 | 90 | collision | 2 |
| S3 | event_wind_blind | 4 | 90 | collision | 2 |
| S3 | rrtstar | 4 | 90 | collision | 2 |
| S3 | event_wind_aware | 4 | 90 | collision | 1 |
| S3 | planner_only_wind_blind | 4 | 90 | collision | 1 |
