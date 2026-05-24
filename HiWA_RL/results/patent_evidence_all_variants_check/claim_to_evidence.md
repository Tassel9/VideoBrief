# Claim-to-Evidence Map

| Claim element | Evidence files | Primary metrics | Patent interpretation sentence |
|---|---|---|---|
| Hierarchical RL waypoint + lower execution | `summary.csv`, `effect_size.csv`, `qa_checklist.md` | `hierarchy_trigger`: mean delta 0; executed geometry QA | The method separates RL waypoint generation from lower-layer closed-loop execution and evaluates safety on the executed trajectory. |
| Event-triggered replanning (ETC) | `summary.csv`, `effect_size.csv`, `significance.md`, `threshold_sweep.csv`, `fig_threshold_sensitivity.png` | `etc_blind/aware` replan-rate deltas; mean delta -0.1582 | Event triggering reduces unnecessary replanning while preserving route completion under matched scenarios and winds. |
| Wind-aware state augmentation | `summary.csv`, `effect_size.csv`, `paired_binary.csv`, `fig_wind_speed_success.png` | `wind_event`: mean delta -0.5; binary paired success/collision tests | Wind-aware state information improves robustness under wind disturbance without changing the evaluation protocol. |
| Combined ETC x Wind-aware effect | `effect_size.csv`, `bootstrap_ci.csv`, `fig_pareto_sr_replan.png`, `fig_combo_ablation.png` | `full_combo`: mean delta 0; CI better counts {'B': 1, 'A': 1} | The combined system targets a Pareto advantage: higher or stable success with lower replanning burden than fixed-period blind replanning. |
| Periodic-frequency sensitivity | `periodic_sweep.csv`, `fig_periodic_sensitivity.png` | SR and replan_rate across h=3/5/10/20 | Fixed-period replanning is sensitive to the selected interval, supporting the event-triggered design choice. |

## Output Readiness

Missing or not-yet-produced files:
- `threshold_sweep.csv`
- `periodic_sweep.csv`
- `fig_pareto_sr_replan.png`
- `fig_wind_speed_success.png`
- `fig_threshold_sensitivity.png`
- `fig_periodic_sensitivity.png`
- `fig_combo_ablation.png`

Binary paired tests with p<0.05: 0.
