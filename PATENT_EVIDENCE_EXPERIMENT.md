# Patent Evidence Experiment

This experiment runner is implemented in `_patent_evidence_experiment.py`.
It builds a paired evidence chain for the patent claim around hierarchical
RL waypoint planning, event-triggered replanning, lower-layer execution, and
wind-aware state augmentation.

## Environment

Use the project Conda environment, not the system `python`, because the system
interpreter may not have PyTorch installed.

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode smoke
```

## Recommended Runs

Smoke check:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode smoke --output-dir results/patent_evidence_smoke
```

Main patent run, S3/S4 only:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode main --output-dir results/patent_evidence
```

Resume a stopped or crashed main run from `full_trials.partial.csv`:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode main --output-dir results/patent_evidence --resume
```

If a long run was started before the latest post-processing outputs were added,
generate the evidence package without rerunning trials:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_postprocess.py --mode main --output-dir results/patent_evidence
```

Full run, including small S1/S2 supplement:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode full --output-dir results/patent_evidence_full
```

S1/S2 simple-scene non-degradation supplement:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_experiment.py --mode full --scenarios 1,2 --simple-pairs 3 --n-seeds 2 --wind-speeds 0,2,4,6 --wind-dirs 90 --output-dir results/patent_evidence_simple --no-sweeps --force-cpu
```

End-to-end completion helper. This waits for the main run to produce
`Done.` in the latest `run_main*.log`, runs post-processing, then runs the
S1/S2 supplement. It also stops if the main error log becomes non-empty or if
the main log has not changed for 120 minutes:

```powershell
.\complete_patent_evidence.ps1
```

Use `-StaleMinutes <N>` to adjust the stale-log guard.
Use `-AutoResumeMain -MaxAutoResumes <N>` if the helper should restart a
stale main run automatically when no matching Python process is still alive.
Use `-BaselineTimeoutSeconds <N>` to cap a pathological baseline planner trial;
the default is 300 seconds and timed-out baselines are recorded as failures.
Use `-SweepWorkers <N>` to parallelize ETC-threshold and periodic-frequency
sweeps. The launcher defaults to CPU-only inference and `8` workers to keep the
desktop usable while the long sweep runs in the background. Pass `-UseCuda` only
for a dedicated run where UI responsiveness does not matter.

If the main run has already finished and only the completion steps are needed:

```powershell
.\complete_patent_evidence.ps1 -NoWait
```

For a smoke directory, pass the matching mode:

```powershell
.\complete_patent_evidence.ps1 -MainMode smoke -MainOutputDir results/patent_evidence_smoke -NoWait -SkipSimple
```

For S1/S2 no-sweep supplement status checks:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_status.py --output-dir results/patent_evidence_simple --no-sweeps-expected
```

Background launch helper:

```powershell
.\run_patent_evidence.ps1 -Mode main -OutputDir results/patent_evidence
.\run_patent_evidence.ps1 -Mode main -OutputDir results/patent_evidence -Resume
```

The launcher writes timestamped logs when resuming or when an earlier log
already exists, so previous progress logs are preserved.

Monitor a long-running background job:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_status.py --output-dir results/patent_evidence
Get-Content results\patent_evidence\run_main.log -Tail 30
Get-Process -Id <PID>
```

Rebuild the evidence package from an existing `full_trials.csv` after a run
finishes, without rerunning trials:

```powershell
& 'E:\anaconda3\envs\my_env\python.exe' _patent_evidence_postprocess.py --mode main --output-dir results/patent_evidence
```

## Outputs

The runner writes these files into the selected output directory:

- `full_trials.csv`: one row per trial.
- `pair_level.csv`: paired aggregation by scenario, pair, variant, wind speed, and wind direction.
- `summary.csv`: aggregate metrics by scenario, variant, wind speed, and wind direction.
- `effect_size.csv`: paired effect deltas for ETC, wind-aware, full combo, and interaction terms.
- `significance.csv` and `significance.md`: paired Wilcoxon summaries plus binary paired tests and bootstrap CI summaries.
- `paired_binary.csv`: exact paired binary success/collision tests.
- `bootstrap_ci.csv`: bootstrap 95% CIs for the main combo and wind-aware comparisons.
- `qa_checklist.csv` and `qa_checklist.md`: matrix completeness, metric schema, executed-geometry, and outcome consistency checks.
- `missing_main_configs.csv` and `duplicate_main_configs.csv`: audit details for incomplete or duplicate trial keys.
- `failure_mode_summary.csv`: failed trials grouped by scenario, variant, wind, and failure mode.
- `claim_to_evidence.md`: one-page claim-to-evidence mapping for patent drafting.
- `threshold_sweep.csv`: distance-trigger threshold sensitivity.
- `periodic_sweep.csv`: fixed-period sensitivity.
- `threshold_sweep_trials.csv` / `threshold_sweep_trials.partial.csv`: trial-level threshold sweep checkpoints.
- `periodic_sweep_trials.csv` / `periodic_sweep_trials.partial.csv`: trial-level periodic sweep checkpoints.
- `fig_pareto_sr_replan.png`
- `fig_wind_speed_success.png`
- `fig_threshold_sensitivity.png`
- `fig_periodic_sensitivity.png`
- `fig_combo_ablation.png`

## Notes

- All wind-disturbed trials evaluate geometry and safety using `executed_path`.
- Non-hierarchical baselines are first planned in calm conditions, then executed
  through the same wind-disturbed kinematic rollout used for fair evidence
  collection.
- `full_trials.partial.csv` is written periodically so a long run can be
  inspected before completion.
