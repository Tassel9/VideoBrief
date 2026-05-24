# Wind-Risk Experiment Analysis

- Input rows: 8
- Primary method: `wind_risk_adaptive`
- Plot status: wrote PNG plots

## Key Checks

- Strong crosswind SR vs wind-aware event: diff -1 (95% bootstrap CI -1, -1).
- Replan rate vs periodic_h5: diff -0.199419 (lower is better).
- Validation gates passed: 2/4.

## Output Files

- `summary_by_condition.csv`
- `summary_by_method.csv`
- `strong_crosswind_core.csv`
- `paired_primary_vs_baselines.csv`
- `non_degradation.csv`
- `validation_gates.csv`
- `pareto.csv`
