# Wind-Risk Experiment Analysis

- Input rows: 320
- Primary method: `wind_risk_adaptive`
- Plot status: wrote PNG plots

## Key Checks

- Strong crosswind SR vs wind-aware event: diff 0.15625 (95% bootstrap CI 0.0625, 0.3125).
- Replan rate vs periodic_h5: diff -0.183784 (lower is better).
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
