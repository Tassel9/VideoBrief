# Wind-Risk Experiment Analysis

- Input rows: 1440
- Primary method: `wind_risk_adaptive`
- Plot status: wrote PNG plots

## Key Checks

- Strong crosswind SR vs wind-aware event: diff 0.125 (95% bootstrap CI 0.0277778, 0.222222).
- Replan rate vs periodic_h5: diff -0.164566 (lower is better).
- Periodic sweep: `wind_aware_periodic_h10` SR 0.544444, collision -0.25, replan -0.0702073; `wind_aware_periodic_h20` SR 0.216667, collision -0.161111, replan -0.0228414.
- Planner-only tradeoff: overall SR diff 0.0611111, strong-crosswind SR diff 0.0555556, replan diff 0.0231831 because planner-only has no online replanning.
- TTC baseline: overall SR diff 0.0777778.
- Non-degradation checks passed: 6/6 (margin -5pp SR).
- Validation gates passed: 4/4.

## Output Files

- `summary_by_condition.csv`
- `summary_by_method.csv`
- `strong_crosswind_core.csv`
- `paired_primary_vs_baselines.csv`
- `non_degradation.csv`
- `validation_gates.csv`
- `pareto.csv`
