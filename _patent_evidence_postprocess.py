"""Post-process patent evidence results without rerunning trials.

Use this after a long background run has produced `full_trials.csv`, or during
a run to audit `full_trials.partial.csv`.

Example:
    python _patent_evidence_postprocess.py --mode main --output-dir results/patent_evidence
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

import pandas as pd

from _patent_evidence_experiment import (
    DEFAULT_SEEDS,
    _aggregate_summary,
    _build_pairs_by_scenario,
    _compute_effect_sizes,
    _compute_significance,
    _mode_defaults,
    _pair_level,
    _parse_csv_floats,
    _parse_csv_ints,
    _parse_csv_strings,
    _save_csv,
    write_evidence_package,
)


def _load_trials(output_dir: Path) -> tuple[pd.DataFrame, str]:
    for name in ("full_trials.csv", "full_trials.partial.csv"):
        path = output_dir / name
        if path.exists() and path.stat().st_size > 0:
            return pd.read_csv(path), name
    raise FileNotFoundError(f"No full_trials.csv or full_trials.partial.csv in {output_dir}")


def _read_optional_csv(output_dir: Path, name: str) -> pd.DataFrame:
    path = output_dir / name
    if path.exists() and path.stat().st_size > 0:
        return pd.read_csv(path)
    return pd.DataFrame()


def main() -> None:
    parser = argparse.ArgumentParser(description="Post-process patent evidence result files")
    parser.add_argument("--mode", choices=("smoke", "main", "full"), default="main")
    parser.add_argument("--output-dir", default="results/patent_evidence")
    parser.add_argument("--scenarios", type=lambda s: tuple(int(x) for x in s.split(",") if x.strip()), default=None)
    parser.add_argument("--pairs", type=int, default=None)
    parser.add_argument("--simple-pairs", type=int, default=None)
    parser.add_argument("--n-seeds", type=int, default=None)
    parser.add_argument("--wind-speeds", type=_parse_csv_floats, default=None)
    parser.add_argument("--wind-dirs", type=_parse_csv_floats, default=None)
    parser.add_argument("--primary-wind-dir", type=float, default=90.0)
    parser.add_argument("--variants", type=_parse_csv_strings, default=None)
    parser.add_argument("--thresholds", type=_parse_csv_floats, default=None)
    parser.add_argument("--periodic-intervals", type=_parse_csv_ints, default=None)
    parser.add_argument("--sweep-pairs", type=int, default=None)
    parser.add_argument("--no-plots", action="store_true")
    parser.add_argument("--no-sweeps-expected", action="store_true")
    args = _mode_defaults(parser.parse_args())

    output_dir = Path(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    full_df, source_name = _load_trials(output_dir)
    print(f"[load] {output_dir / source_name} ({len(full_df)} rows)", flush=True)

    pair_df = _pair_level(full_df)
    _save_csv(pair_df, str(output_dir / "pair_level.csv"))

    summary = _aggregate_summary(
        full_df,
        ["scenario", "variant", "wind_speed", "wind_dir_deg"],
    )
    _save_csv(summary, str(output_dir / "summary.csv"))

    effect_size = _compute_effect_sizes(pair_df)
    _save_csv(effect_size, str(output_dir / "effect_size.csv"))

    significance = _compute_significance(pair_df)
    _save_csv(significance, str(output_dir / "significance.csv"))

    threshold_summary = _read_optional_csv(output_dir, "threshold_sweep.csv")
    periodic_summary = _read_optional_csv(output_dir, "periodic_sweep.csv")
    pairs_by_scenario = _build_pairs_by_scenario(args)
    seeds = DEFAULT_SEEDS[: int(args.n_seeds)]

    write_evidence_package(
        full_df,
        pair_df,
        summary,
        effect_size,
        significance,
        threshold_summary,
        periodic_summary,
        str(output_dir),
        args.scenarios,
        pairs_by_scenario,
        seeds,
        args.wind_speeds,
        args.wind_dirs,
        args.variants,
        args.primary_wind_dir,
        make_plots=not args.no_plots,
        sweeps_expected=not args.no_sweeps_expected,
    )
    print("Done.", flush=True)


if __name__ == "__main__":
    main()
