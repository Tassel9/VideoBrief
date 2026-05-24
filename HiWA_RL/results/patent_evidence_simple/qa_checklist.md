# Patent Evidence QA Checklist

| Check | Status | Details |
|---|---:|---|
| main_matrix_completeness | OK | expected=384, observed_unique=384, missing=0 |
| main_matrix_duplicates | OK | duplicate_keys=0 |
| core_metric_schema | OK | missing_cols=[], null_counts={'success': 0, 'collision': 0, 'timeout': 0, 'replan_rate': 0, 'trigger_count': 0, 'replan_time_ms': 0} |
| executed_geometry_metrics | OK | missing_cols=[], null_counts={'length': 30, 'min_clearance': 30, 'smoothness': 30, 'cross_track_drift': 0, 'n_points': 0} |
| dynamic_eval_source | OK | eval_source_counts={'executed_path': 376, 'path_fallback': 8}, legacy_unmarked=0, acceptable_path_fallback=8, bad_path_fallback=0, unexpected_sources=[] |
| outcome_flag_consistency | OK | success_with_collision_or_timeout=0 |

## Strong-Wind Failure Modes

| Scenario | Variant | Wind | Dir | Failure | N |
|---:|---|---:|---:|---|---:|
| S2 | rrtstar | 6 | 90 | timeout | 6 |
| S1 | event_wind_blind | 6 | 90 | timeout | 6 |
| S2 | astar_3d | 4 | 90 | collision | 6 |
| S1 | rrtstar | 6 | 90 | timeout | 6 |
| S1 | planner_only_wind_blind | 6 | 90 | timeout | 6 |
| S2 | periodic_wind_aware_h5 | 6 | 90 | timeout | 6 |
| S1 | flat_asac | 6 | 90 | timeout | 6 |
| S1 | periodic_wind_blind_h5 | 6 | 90 | timeout | 6 |
| S1 | periodic_wind_aware_h5 | 4 | 90 | timeout | 6 |
| S1 | flat_asac | 4 | 90 | collision | 6 |
| S2 | periodic_wind_blind_h5 | 4 | 90 | collision | 5 |
| S2 | rrtstar | 4 | 90 | collision | 5 |
| S2 | planner_only_wind_blind | 6 | 90 | timeout | 5 |
| S2 | flat_asac | 6 | 90 | timeout | 4 |
| S1 | event_wind_aware | 6 | 90 | timeout | 4 |
| S2 | periodic_wind_aware_h5 | 4 | 90 | collision | 4 |
| S2 | event_wind_aware | 6 | 90 | timeout | 4 |
| S2 | flat_asac | 4 | 90 | collision | 4 |
| S2 | astar_3d | 6 | 90 | collision | 4 |
| S1 | periodic_wind_aware_h5 | 6 | 90 | timeout | 4 |
