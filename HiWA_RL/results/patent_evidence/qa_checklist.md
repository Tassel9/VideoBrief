# Patent Evidence QA Checklist

| Check | Status | Details |
|---|---:|---|
| main_matrix_completeness | OK | expected=12800, observed_unique=12800, missing=0 |
| main_matrix_duplicates | OK | duplicate_keys=0 |
| core_metric_schema | OK | missing_cols=[], null_counts={'success': 0, 'collision': 0, 'timeout': 0, 'replan_rate': 0, 'trigger_count': 0, 'replan_time_ms': 0} |
| executed_geometry_metrics | OK | missing_cols=[], null_counts={'length': 1112, 'min_clearance': 1112, 'smoothness': 1112, 'cross_track_drift': 0, 'n_points': 0} |
| dynamic_eval_source | OK | eval_source_counts={'missing': 9700, 'executed_path': 3100}, legacy_unmarked=9700, acceptable_path_fallback=0, bad_path_fallback=0, unexpected_sources=[] |
| outcome_flag_consistency | OK | success_with_collision_or_timeout=0 |

## Strong-Wind Failure Modes

| Scenario | Variant | Wind | Dir | Failure | N |
|---:|---|---:|---:|---|---:|
| S3 | astar_3d | 4 | 270 | collision | 50 |
| S4 | astar_3d | 4 | 270 | collision | 50 |
| S4 | periodic_wind_blind_h5 | 6 | 90 | collision | 46 |
| S4 | flat_asac | 4 | 0 | collision | 45 |
| S3 | astar_3d | 6 | 270 | collision | 45 |
| S4 | astar_3d | 4 | 0 | collision | 45 |
| S3 | astar_3d | 6 | 90 | collision | 45 |
| S4 | astar_3d | 4 | 90 | collision | 45 |
| S4 | flat_asac | 4 | 90 | collision | 45 |
| S4 | astar_3d | 4 | 180 | collision | 45 |
| S4 | flat_asac | 4 | 180 | collision | 45 |
| S4 | flat_asac | 4 | 270 | collision | 45 |
| S3 | periodic_wind_blind_h5 | 6 | 90 | collision | 43 |
| S3 | periodic_wind_blind_h5 | 6 | 180 | collision | 43 |
| S4 | periodic_wind_blind_h5 | 6 | 0 | collision | 42 |
| S4 | periodic_wind_blind_h5 | 4 | 270 | collision | 42 |
| S4 | periodic_wind_blind_h5 | 6 | 180 | collision | 41 |
| S4 | periodic_wind_blind_h5 | 6 | 270 | collision | 41 |
| S3 | periodic_wind_blind_h5 | 4 | 180 | collision | 40 |
| S3 | astar_3d | 4 | 180 | collision | 40 |
