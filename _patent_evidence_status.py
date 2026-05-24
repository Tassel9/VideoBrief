"""Status and quick acceptance checks for patent evidence runs.

This helper is read-only. It inspects the experiment log and whichever CSVs
already exist (`full_trials.partial.csv`, `full_trials.csv`, or final summary
files) so a long background run can be monitored safely.

Example:
    python _patent_evidence_status.py --output-dir results/patent_evidence
"""
from __future__ import annotations

import argparse
from datetime import datetime
import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd


TRIAL_RE = re.compile(r"\[trial\s+(\d+)/(\d+)\]")
COMPLETION_PROGRESS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}).*\[trial\s+(\d+)/(\d+)\]"
)
PHASE_RE = re.compile(r"\[(trial|threshold|periodic)\s+(\d+)/(\d+)\]")
COMPLETION_PHASE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}).*\[(trial|threshold|periodic)\s+(\d+)/(\d+)\]"
)
REQUIRED_FINAL_OUTPUTS = (
    "full_trials.csv",
    "pair_level.csv",
    "summary.csv",
    "effect_size.csv",
    "significance.csv",
    "significance.md",
    "paired_binary.csv",
    "bootstrap_ci.csv",
    "qa_checklist.csv",
    "qa_checklist.md",
    "failure_mode_summary.csv",
    "claim_to_evidence.md",
    "threshold_sweep.csv",
    "periodic_sweep.csv",
    "fig_pareto_sr_replan.png",
    "fig_wind_speed_success.png",
    "fig_threshold_sensitivity.png",
    "fig_periodic_sensitivity.png",
    "fig_combo_ablation.png",
)
SWEEP_OUTPUTS = {
    "threshold_sweep.csv",
    "periodic_sweep.csv",
    "fig_threshold_sensitivity.png",
    "fig_periodic_sensitivity.png",
}


def _read_text_tail(path: Path, n_lines: int = 40) -> list[str]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    return [line.rstrip("\n") for line in lines[-n_lines:]]


def _latest_log(output_dir: Path) -> Path | None:
    logs = sorted(
        [p for p in output_dir.glob("run_*.log") if not p.name.endswith(".err.log")],
        key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        reverse=True,
    )
    return logs[0] if logs else None


def _latest_err_log(output_dir: Path) -> Path | None:
    logs = sorted(
        output_dir.glob("run_*.err.log"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        reverse=True,
    )
    return logs[0] if logs else None


def _latest_completion_log(output_dir: Path) -> Path | None:
    logs = sorted(
        output_dir.glob("complete_*.log"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        reverse=True,
    )
    return logs[0] if logs else None


def _process_matches() -> tuple[list[dict], list[dict]]:
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                (
                    "Get-CimInstance Win32_Process | "
                    "Where-Object { $_.CommandLine -like '*_patent_evidence_experiment.py*' "
                    "-or $_.CommandLine -like '*complete_patent_evidence.ps1*' } | "
                    "Select-Object ProcessId,Name,CreationDate,CommandLine | ConvertTo-Json -Compress"
                ),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return [], []
    text = (completed.stdout or "").strip()
    if not text:
        return [], []
    try:
        import json

        data = json.loads(text)
    except Exception:
        return [], []
    if isinstance(data, dict):
        data = [data]
    main = []
    helpers = []
    for item in data:
        cmd = str(item.get("CommandLine", ""))
        if "ConvertTo-Json" in cmd or "Get-CimInstance" in cmd or "_patent_evidence_status.py" in cmd:
            continue
        rec = {
            "pid": item.get("ProcessId"),
            "name": item.get("Name"),
            "created": item.get("CreationDate"),
            "command": cmd,
        }
        if "_patent_evidence_experiment.py" in cmd:
            main.append(rec)
        if "complete_patent_evidence.ps1" in cmd:
            helpers.append(rec)
    return main, helpers


def _age_minutes(path: Path | None) -> float | None:
    if path is None or not path.exists():
        return None
    return (datetime.now() - datetime.fromtimestamp(path.stat().st_mtime)).total_seconds() / 60.0


def _latest_trial(log_path: Path | None) -> tuple[int | None, int | None]:
    if log_path is None:
        return None, None
    current = None
    total = None
    for line in _read_text_tail(log_path, n_lines=500):
        m = TRIAL_RE.search(line)
        if m:
            current = int(m.group(1))
            total = int(m.group(2))
    return current, total


def _latest_phase(log_path: Path | None) -> tuple[str | None, int | None, int | None]:
    if log_path is None:
        return None, None, None
    phase = None
    by_phase: dict[str, tuple[int, int]] = {}
    for line in _read_text_tail(log_path, n_lines=1000):
        m = PHASE_RE.search(line)
        if m:
            phase = m.group(1)
            current = int(m.group(2))
            total = int(m.group(3))
            prev = by_phase.get(phase)
            if prev is None or current > prev[0]:
                by_phase[phase] = (current, total)
    if phase is None:
        return None, None, None
    current, total = by_phase.get(phase, (None, None))
    return phase, current, total


def _completion_rate(log_path: Path | None) -> tuple[str | None, float | None, float | None]:
    if log_path is None:
        return None, None, None
    points = []
    for line in _read_text_tail(log_path, n_lines=500):
        m = COMPLETION_PHASE_RE.search(line)
        if not m:
            continue
        try:
            ts = pd.to_datetime(m.group(1))
        except Exception:
            continue
        points.append((ts, m.group(2), int(m.group(3)), int(m.group(4))))
    if len(points) < 2:
        return None, None, None
    latest_phase = points[-1][1]
    phase_points = [p for p in points if p[1] == latest_phase]
    if len(phase_points) < 2:
        return latest_phase, None, None
    max_points = []
    best = -1
    for ts, phase, n, total in phase_points:
        if n > best:
            best = n
        max_points.append((ts, phase, best, total))
    t0, _, n0, _ = max_points[0]
    t1, _, n1, total = max_points[-1]
    elapsed_min = (t1 - t0).total_seconds() / 60.0
    if elapsed_min <= 0 or n1 <= n0:
        return latest_phase, None, None
    rate = (n1 - n0) / elapsed_min
    eta_hours = (total - n1) / rate / 60.0 if rate > 0 else np.nan
    return latest_phase, float(rate), float(eta_hours)


def _load_best_trials(output_dir: Path) -> tuple[pd.DataFrame | None, str | None]:
    for name in ("full_trials.csv", "full_trials.partial.csv"):
        path = output_dir / name
        if path.exists() and path.stat().st_size > 0:
            try:
                return pd.read_csv(path), name
            except Exception:
                return None, name
    return None, None


def _aggregate(df: pd.DataFrame) -> pd.DataFrame:
    group_cols = ["scenario", "variant", "wind_speed", "wind_dir_deg"]
    metrics = {
        "SR": ("success", "mean"),
        "collision_rate": ("collision", "mean"),
        "timeout_rate": ("timeout", "mean"),
        "replan_rate": ("replan_rate", "mean"),
        "trigger_count": ("trigger_count", "mean"),
        "replan_time_ms": ("replan_time_ms", "mean"),
        "n": ("success", "count"),
    }
    present = {k: v for k, v in metrics.items() if v[0] in df.columns}
    return df.groupby(group_cols, as_index=False).agg(**present)


def _mean_metric(summary: pd.DataFrame, variant: str, metric: str, *, min_ws=None, wind_dir=None):
    sub = summary[summary["variant"] == variant]
    if min_ws is not None:
        sub = sub[sub["wind_speed"] >= float(min_ws)]
    if wind_dir is not None:
        sub = sub[np.isclose(sub["wind_dir_deg"], float(wind_dir))]
    if sub.empty or metric not in sub:
        return np.nan
    return float(sub[metric].mean())


def _check_acceptance(summary: pd.DataFrame, primary_wind_dir: float) -> list[str]:
    lines: list[str] = []
    if summary.empty:
        return ["No summary rows available yet."]

    ew_a = _mean_metric(summary, "event_wind_aware", "SR", min_ws=4, wind_dir=primary_wind_dir)
    ew_b = _mean_metric(summary, "event_wind_blind", "SR", min_ws=4, wind_dir=primary_wind_dir)
    if np.isfinite(ew_a) and np.isfinite(ew_b):
        ok = ew_a >= ew_b
        lines.append(
            f"[{'OK' if ok else 'WAIT'}] strong-wind SR event_wind_aware >= event_wind_blind: "
            f"{ew_a:.3f} vs {ew_b:.3f}"
        )

    event_vals = [
        _mean_metric(summary, "event_wind_aware", "replan_rate", wind_dir=primary_wind_dir),
        _mean_metric(summary, "event_wind_blind", "replan_rate", wind_dir=primary_wind_dir),
    ]
    periodic_vals = [
        _mean_metric(summary, "periodic_wind_aware_h5", "replan_rate", wind_dir=primary_wind_dir),
        _mean_metric(summary, "periodic_wind_blind_h5", "replan_rate", wind_dir=primary_wind_dir),
    ]
    event_vals = [v for v in event_vals if np.isfinite(v)]
    periodic_vals = [v for v in periodic_vals if np.isfinite(v)]
    event_rr = float(np.mean(event_vals)) if event_vals else np.nan
    periodic_rr = float(np.mean(periodic_vals)) if periodic_vals else np.nan
    if np.isfinite(event_rr) and np.isfinite(periodic_rr):
        ok = event_rr < periodic_rr
        drop = (periodic_rr - event_rr) / periodic_rr * 100.0 if periodic_rr > 0 else np.nan
        lines.append(
            f"[{'OK' if ok else 'WAIT'}] event replan_rate < periodic replan_rate: "
            f"{event_rr:.4f} vs {periodic_rr:.4f} ({drop:.1f}% lower)"
        )

    combo_sr = _mean_metric(summary, "event_wind_aware", "SR", wind_dir=primary_wind_dir)
    combo_rr = _mean_metric(summary, "event_wind_aware", "replan_rate", wind_dir=primary_wind_dir)
    if np.isfinite(combo_sr) and np.isfinite(combo_rr):
        lines.append(
            f"[INFO] event_wind_aware Pareto point at wd={primary_wind_dir:.0f}: "
            f"SR={combo_sr:.3f}, replan_rate={combo_rr:.4f}"
        )
    return lines or ["Not enough rows for acceptance checks yet."]


def _threshold_status(output_dir: Path, no_sweeps_expected: bool = False) -> list[str]:
    if no_sweeps_expected:
        return ["[INFO] threshold_sweep.csv not expected for this no-sweep run."]
    path = output_dir / "threshold_sweep.csv"
    if not path.exists() or path.stat().st_size == 0:
        return ["[INFO] threshold_sweep.csv not available yet."]
    df = pd.read_csv(path)
    needed = {20.0, 25.0, 30.0}
    if "threshold" not in df.columns:
        return ["[WAIT] threshold_sweep.csv exists but has no threshold column."]
    found = {float(x) for x in df["threshold"].dropna().unique()}
    ok = needed.issubset(found)
    return [f"[{'OK' if ok else 'WAIT'}] thresholds 20/25/30 present: {sorted(found)}"]


def _periodic_status(output_dir: Path, no_sweeps_expected: bool = False) -> list[str]:
    if no_sweeps_expected:
        return ["[INFO] periodic_sweep.csv not expected for this no-sweep run."]
    path = output_dir / "periodic_sweep.csv"
    if not path.exists() or path.stat().st_size == 0:
        return ["[INFO] periodic_sweep.csv not available yet."]
    df = pd.read_csv(path)
    if "periodic_interval_sweep" not in df.columns:
        return ["[WAIT] periodic_sweep.csv exists but has no periodic_interval_sweep column."]
    needed = {3, 5, 10, 20}
    found = {int(x) for x in df["periodic_interval_sweep"].dropna().unique()}
    ok = needed.issubset(found)
    return [f"[{'OK' if ok else 'WAIT'}] periodic intervals 3/5/10/20 present: {sorted(found)}"]


def _artifact_status(output_dir: Path, no_sweeps_expected: bool = False) -> list[str]:
    missing = [
        name for name in REQUIRED_FINAL_OUTPUTS
        if not (no_sweeps_expected and name in SWEEP_OUTPUTS)
        and not (output_dir / name).exists()
    ]
    if not missing:
        return ["[OK] all final evidence artifacts are present."]
    preview = ", ".join(missing[:8])
    suffix = "" if len(missing) <= 8 else f", ... +{len(missing) - 8} more"
    return [f"[WAIT] final evidence artifacts missing ({len(missing)}): {preview}{suffix}"]


def _qa_status(output_dir: Path) -> list[str]:
    path = output_dir / "qa_checklist.csv"
    if not path.exists() or path.stat().st_size == 0:
        return ["[INFO] qa_checklist.csv not available yet."]
    df = pd.read_csv(path)
    if {"check", "status"}.issubset(df.columns):
        bad = df[~df["status"].isin(["OK"])]
        if bad.empty:
            return ["[OK] QA checklist all OK."]
        compact = ", ".join(f"{r.check}={r.status}" for r in bad.itertuples(index=False))
        return [f"[WAIT] QA checklist has non-OK entries: {compact}"]
    return ["[WAIT] qa_checklist.csv exists but schema is incomplete."]


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect patent evidence experiment status")
    parser.add_argument("--output-dir", default="results/patent_evidence")
    parser.add_argument("--primary-wind-dir", type=float, default=90.0)
    parser.add_argument("--no-sweeps-expected", action="store_true")
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    log_path = _latest_log(output_dir)
    err_path = _latest_err_log(output_dir)
    completion_log_path = _latest_completion_log(output_dir)
    main_procs, helper_procs = _process_matches()

    current, total = _latest_trial(log_path)
    phase, phase_current, phase_total = _latest_phase(log_path)
    print(f"Output dir: {output_dir}")
    print(f"Latest log: {log_path.name if log_path is not None else 'unavailable'}")
    log_age = _age_minutes(log_path)
    if log_age is not None:
        print(f"Latest log age: {log_age:.1f} min")
    if current is not None and total is not None:
        pct = current / max(total, 1) * 100.0
        print(f"Progress from log: {current}/{total} ({pct:.2f}%)")
    else:
        print("Progress from log: unavailable")
    if phase is not None and phase_current is not None and phase_total is not None:
        phase_pct = phase_current / max(phase_total, 1) * 100.0
        print(f"Current phase: {phase} {phase_current}/{phase_total} ({phase_pct:.2f}%)")

    if main_procs:
        print("Main process PIDs: " + ", ".join(str(p["pid"]) for p in main_procs))
    else:
        print("Main process PIDs: none detected")
    if helper_procs:
        print("Completion helper PIDs: " + ", ".join(str(p["pid"]) for p in helper_procs))
    else:
        print("Completion helper PIDs: none detected")

    rate_phase, rate, eta_hours = _completion_rate(completion_log_path)
    if rate is not None and eta_hours is not None:
        print(
            f"Completion-helper rate: {rate:.2f} {rate_phase}/min, "
            f"ETA to current phase end: {eta_hours:.2f} h "
            f"({completion_log_path.name})"
        )

    err_size = err_path.stat().st_size if err_path is not None and err_path.exists() else 0
    print(f"Error log bytes: {err_size}")
    if err_size:
        print(f"Latest error log: {err_path.name}")
        print("Error log tail:")
        for line in _read_text_tail(err_path, n_lines=20):
            print(f"  {line}")

    df, source = _load_best_trials(output_dir)
    if df is None:
        print("Trial CSV: unavailable")
        return

    print(f"Trial CSV: {source} ({len(df)} rows)")
    trial_path = output_dir / source
    trial_age = _age_minutes(trial_path)
    if trial_age is not None:
        print(f"Trial CSV age: {trial_age:.1f} min")
    if {"scenario", "pair_id", "variant", "wind_speed", "wind_dir_deg"}.issubset(df.columns):
        print(f"Scenarios seen: {sorted(df['scenario'].dropna().unique().tolist())}")
        print(f"Pairs seen: {int(df[['scenario', 'pair_id']].drop_duplicates().shape[0])}")
        print(f"Variants seen: {sorted(df['variant'].dropna().unique().tolist())}")
        print(f"Wind speeds seen: {sorted(df['wind_speed'].dropna().unique().tolist())}")
        print(f"Wind dirs seen: {sorted(df['wind_dir_deg'].dropna().unique().tolist())}")

    summary = _aggregate(df)
    print("\nAcceptance snapshot:")
    for line in _check_acceptance(summary, args.primary_wind_dir):
        print(line)
    for line in _threshold_status(output_dir, args.no_sweeps_expected):
        print(line)
    for line in _periodic_status(output_dir, args.no_sweeps_expected):
        print(line)
    for line in _qa_status(output_dir):
        print(line)
    for line in _artifact_status(output_dir, args.no_sweeps_expected):
        print(line)


if __name__ == "__main__":
    main()
