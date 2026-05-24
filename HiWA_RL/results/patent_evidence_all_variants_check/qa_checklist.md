# Patent Evidence QA Checklist

| Check | Status | Details |
|---|---:|---|
| main_matrix_completeness | OK | expected=16, observed_unique=16, missing=0 |
| main_matrix_duplicates | OK | duplicate_keys=0 |
| core_metric_schema | OK | missing_cols=[], null_counts={'success': 0, 'collision': 0, 'timeout': 0, 'replan_rate': 0, 'trigger_count': 0, 'replan_time_ms': 0} |
| executed_geometry_metrics | OK | missing_cols=[], null_counts={'length': 0, 'min_clearance': 0, 'smoothness': 0, 'cross_track_drift': 0, 'n_points': 0} |
| dynamic_eval_source | OK | eval_source column absent in older runs; runner code path calls evaluate_with_executed_path for all variants |
| outcome_flag_consistency | OK | success_with_collision_or_timeout=0 |

## Strong-Wind Failure Modes

| Scenario | Variant | Wind | Dir | Failure | N |
|---:|---|---:|---:|---|---:|
| S3 | flat_asac | 4 | 90 | collision | 1 |
| S3 | periodic_wind_aware_h5 | 4 | 90 | timeout | 1 |
| S3 | periodic_wind_blind_h5 | 4 | 90 | timeout | 1 |
