# Wind-Risk Experiment Analysis

- Input rows: 1440
- Primary method: `wind_risk_adaptive`
- Plot status: wrote PNG plots

## Key Checks

- Strong crosswind SR vs wind-aware event: diff 0.152778 (95% bootstrap CI 0.0694444, 0.236111).
- Replan rate vs periodic_h5: diff -0.163471 (lower is better).
- Periodic sweep: `wind_aware_periodic_h10` SR 0.555556, collision -0.261111, replan -0.0691129; `wind_aware_periodic_h20` SR 0.227778, collision -0.172222, replan -0.0217469.
- Planner-only tradeoff: overall SR diff 0.0722222, strong-crosswind SR diff 0.0833333, replan diff 0.0242775 because planner-only has no online replanning.
- TTC baseline: overall SR diff 0.0888889.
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
