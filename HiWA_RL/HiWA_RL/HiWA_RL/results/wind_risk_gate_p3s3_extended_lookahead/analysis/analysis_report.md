# Wind-Risk Experiment Analysis

- Input rows: 1440
- Primary method: `wind_risk_adaptive`
- Plot status: wrote PNG plots

## Key Checks

- Strong crosswind SR vs wind-aware event: diff 0.208333 (95% bootstrap CI 0.125, 0.305556).
- Replan rate vs periodic_h5: diff -0.173857 (lower is better).
- Periodic sweep: `wind_aware_periodic_h10` SR 0.583333, collision -0.288889, replan -0.0794983; `wind_aware_periodic_h20` SR 0.255556, collision -0.2, replan -0.0321323.
- Planner-only tradeoff: overall SR diff 0.1, strong-crosswind SR diff 0.138889, replan diff 0.0138921 because planner-only has no online replanning.
- TTC baseline: overall SR diff 0.116667.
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
