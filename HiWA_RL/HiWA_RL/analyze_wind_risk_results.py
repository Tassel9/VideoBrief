"""Analyze wind-risk experiment CSV outputs.

The runner ``_wind_risk_experiment.py`` writes one long-format CSV row per
trial. This script turns that file into patent-facing evidence tables:

    python analyze_wind_risk_results.py \
        --input results/wind_risk_experiment/wind_risk_full.csv

Outputs are written to ``<input-dir>/analysis`` by default.
"""
from __future__ import annotations

import argparse
import csv
import math
import random
from collections import defaultdict
from pathlib import Path


PRIMARY = 'wind_risk_adaptive'
DEFAULT_BASELINES = (
    'wind_aware_event',
    'wind_blind_event',
    'wind_aware_ttc',
    'wind_aware_periodic_h5',
    'wind_aware_periodic_h10',
    'wind_aware_periodic_h20',
    'wind_aware_planner_only',
)

PAIR_FIELDS = (
    'scenario',
    'pair_id',
    'seed',
    'wind_speed',
    'wind_dir_relative',
)

SUMMARY_METRICS = (
    'success',
    'collision',
    'replan_rate',
    'trigger_count',
    'wind_trigger_count',
    'emergency_climb_count',
    'initial_fallback_used',
    'initial_plan_attempts',
    'total_time_ms',
    'replan_time_ms',
    'min_clearance',
    'length',
    'wind_risk_score_mean',
    'adaptive_threshold_mean',
)

PAIRED_METRICS = (
    'success',
    'collision',
    'replan_rate',
    'total_time_ms',
    'replan_time_ms',
    'min_clearance',
)

LOWER_IS_BETTER = {
    'collision',
    'replan_rate',
    'total_time_ms',
    'replan_time_ms',
}


def _parse_float(value, default=math.nan):
    if value is None:
        return default
    text = str(value).strip()
    if text == '':
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    return text in {'1', 'true', 'yes', 'y'}


def _metric_value(row, metric):
    if metric in {
            'success', 'collision', 'arrived', 'timeout',
            'initial_fallback_used'}:
        return 1.0 if _parse_bool(row.get(metric)) else 0.0
    return _parse_float(row.get(metric))


def _mean(values):
    vals = [float(v) for v in values if math.isfinite(float(v))]
    if not vals:
        return math.nan
    return sum(vals) / len(vals)


def _std(values):
    vals = [float(v) for v in values if math.isfinite(float(v))]
    if len(vals) < 2:
        return math.nan
    m = _mean(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))


def _median(values):
    vals = sorted(float(v) for v in values if math.isfinite(float(v)))
    if not vals:
        return math.nan
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return 0.5 * (vals[mid - 1] + vals[mid])


def _fmt(value, digits=6):
    if value is None or not math.isfinite(float(value)):
        return ''
    return f"{float(value):.{digits}g}"


def _read_rows(path):
    with Path(path).open('r', newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def _write_rows(path, rows, fieldnames):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, '') for k in fieldnames})


def _group_rows(rows, fields):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(f, '') for f in fields)].append(row)
    return groups


def _summarize_rows(rows, group_fields):
    out = []
    for key, group in sorted(_group_rows(rows, group_fields).items()):
        item = {field: key[i] for i, field in enumerate(group_fields)}
        item['n'] = len(group)
        for metric in SUMMARY_METRICS:
            vals = [_metric_value(r, metric) for r in group]
            item[f'{metric}_mean'] = _fmt(_mean(vals))
            item[f'{metric}_std'] = _fmt(_std(vals))
        out.append(item)
    return out


def _paired_index(rows):
    idx = defaultdict(dict)
    for row in rows:
        key = tuple(row.get(f, '') for f in PAIR_FIELDS)
        idx[key][row.get('method', '')] = row
    return idx


def _bootstrap_ci(diffs, reps=2000, alpha=0.05, seed=2026):
    vals = [float(v) for v in diffs if math.isfinite(float(v))]
    if not vals:
        return math.nan, math.nan
    if len(vals) == 1:
        return vals[0], vals[0]
    rng = random.Random(seed)
    n = len(vals)
    boot = []
    for _ in range(reps):
        boot.append(sum(vals[rng.randrange(n)] for _ in range(n)) / n)
    boot.sort()
    lo_i = max(0, min(len(boot) - 1, int((alpha / 2.0) * len(boot))))
    hi_i = max(0, min(len(boot) - 1, int((1.0 - alpha / 2.0) * len(boot)) - 1))
    return boot[lo_i], boot[hi_i]


def _mcnemar_exact_p(b, c):
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    prob = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2.0 * prob)


def _effect_dz(diffs):
    vals = [float(v) for v in diffs if math.isfinite(float(v))]
    if len(vals) < 2:
        return math.nan
    sd = _std(vals)
    if not math.isfinite(sd) or sd == 0.0:
        return math.nan
    return _mean(vals) / sd


def _paired_stats(rows, baselines, subset_name='all', subset_filter=None,
                  bootstrap_reps=2000):
    if subset_filter is not None:
        rows = [r for r in rows if subset_filter(r)]
    idx = _paired_index(rows)
    out = []
    for baseline in baselines:
        pairs = [methods for methods in idx.values()
                 if PRIMARY in methods and baseline in methods]
        for metric in PAIRED_METRICS:
            primary_vals = [_metric_value(p[PRIMARY], metric) for p in pairs]
            base_vals = [_metric_value(p[baseline], metric) for p in pairs]
            diffs = [a - b for a, b in zip(primary_vals, base_vals)
                     if math.isfinite(a) and math.isfinite(b)]
            diff_mean = _mean(diffs)
            ci_lo, ci_hi = _bootstrap_ci(diffs, reps=bootstrap_reps)
            primary_mean = _mean(primary_vals)
            baseline_mean = _mean(base_vals)
            better = ''
            if math.isfinite(diff_mean):
                if metric in LOWER_IS_BETTER:
                    better = PRIMARY if diff_mean < 0 else baseline
                else:
                    better = PRIMARY if diff_mean > 0 else baseline

            row = {
                'subset': subset_name,
                'primary': PRIMARY,
                'baseline': baseline,
                'metric': metric,
                'n_pairs': len(diffs),
                'primary_mean': _fmt(primary_mean),
                'baseline_mean': _fmt(baseline_mean),
                'paired_diff_mean': _fmt(diff_mean),
                'bootstrap_ci95_low': _fmt(ci_lo),
                'bootstrap_ci95_high': _fmt(ci_hi),
                'paired_diff_median': _fmt(_median(diffs)),
                'effect_dz': _fmt(_effect_dz(diffs)),
                'better_by_mean': better,
                'mcnemar_b': '',
                'mcnemar_c': '',
                'mcnemar_exact_p': '',
            }

            if metric in {'success', 'collision'}:
                b = 0
                c = 0
                for a, base in zip(primary_vals, base_vals):
                    if not (math.isfinite(a) and math.isfinite(base)):
                        continue
                    if int(a) == 1 and int(base) == 0:
                        b += 1
                    elif int(a) == 0 and int(base) == 1:
                        c += 1
                row['mcnemar_b'] = b
                row['mcnemar_c'] = c
                row['mcnemar_exact_p'] = _fmt(_mcnemar_exact_p(b, c))
            out.append(row)
    return out


def _is_strong_crosswind(row):
    return (_parse_float(row.get('wind_speed')) >= 4.0
            and row.get('wind_dir_relative') in {'cross_left', 'cross_right'})


def _is_non_degradation_scope(row):
    scenario = int(_parse_float(row.get('scenario'), -1))
    speed = _parse_float(row.get('wind_speed'))
    return scenario in {1, 2} and speed in {0.0, 2.0}


def _non_degradation(rows, baseline='wind_aware_event', margin=-0.05):
    scope = [r for r in rows if _is_non_degradation_scope(r)]
    idx = _paired_index(scope)
    buckets = defaultdict(list)
    for methods in idx.values():
        if PRIMARY not in methods or baseline not in methods:
            continue
        p = methods[PRIMARY]
        key = (
            p.get('scenario', ''),
            p.get('wind_speed', ''),
            p.get('wind_dir_relative', ''),
        )
        buckets[key].append(methods)

    out = []
    for key, pairs in sorted(buckets.items()):
        p_vals = [_metric_value(x[PRIMARY], 'success') for x in pairs]
        b_vals = [_metric_value(x[baseline], 'success') for x in pairs]
        diff = _mean([a - b for a, b in zip(p_vals, b_vals)])
        out.append({
            'scenario': key[0],
            'wind_speed': key[1],
            'wind_dir_relative': key[2],
            'primary': PRIMARY,
            'baseline': baseline,
            'n_pairs': len(pairs),
            'primary_sr': _fmt(_mean(p_vals)),
            'baseline_sr': _fmt(_mean(b_vals)),
            'sr_diff': _fmt(diff),
            'margin': _fmt(margin),
            'pass_non_degradation': bool(math.isfinite(diff) and diff >= margin),
        })
    return out


def _pareto(rows):
    group_fields = ('method', 'wind_speed', 'wind_dir_relative')
    out = []
    for key, group in sorted(_group_rows(rows, group_fields).items()):
        out.append({
            'method': key[0],
            'wind_speed': key[1],
            'wind_dir_relative': key[2],
            'n': len(group),
            'sr': _fmt(_mean(_metric_value(r, 'success') for r in group)),
            'collision_rate': _fmt(_mean(_metric_value(r, 'collision') for r in group)),
            'replan_rate': _fmt(_mean(_metric_value(r, 'replan_rate') for r in group)),
            'total_time_ms': _fmt(_mean(_metric_value(r, 'total_time_ms') for r in group)),
        })
    return out


def _find_paired_row(paired_rows, subset, baseline, metric):
    for row in paired_rows:
        if (row.get('subset') == subset
                and row.get('baseline') == baseline
                and row.get('metric') == metric):
            return row
    return None


def _validation_gates(paired_rows, nondeg_rows):
    gates = []

    row = _find_paired_row(
        paired_rows, 'strong_crosswind', 'wind_aware_event', 'success')
    diff = _parse_float(row.get('paired_diff_mean')) if row else math.nan
    gates.append({
        'gate': 'strong_crosswind_sr_gain_vs_wind_aware_event',
        'value': _fmt(diff),
        'threshold': '>=0.10',
        'pass': bool(math.isfinite(diff) and diff >= 0.10),
        'notes': 'Target +10pp success rate in strong crosswind.',
    })

    row = _find_paired_row(
        paired_rows, 'all', 'wind_aware_periodic_h5', 'replan_rate')
    primary = _parse_float(row.get('primary_mean')) if row else math.nan
    baseline = _parse_float(row.get('baseline_mean')) if row else math.nan
    reduction = ((baseline - primary) / baseline
                 if math.isfinite(baseline) and baseline > 0 else math.nan)
    gates.append({
        'gate': 'replan_rate_reduction_vs_periodic_h5',
        'value': _fmt(reduction),
        'threshold': '>=0.60',
        'pass': bool(math.isfinite(reduction) and reduction >= 0.60),
        'notes': 'Target at least 60% lower replan rate.',
    })

    if nondeg_rows:
        passes = sum(1 for r in nondeg_rows
                     if str(r.get('pass_non_degradation')).lower() == 'true')
        ratio = passes / len(nondeg_rows)
    else:
        passes = 0
        ratio = math.nan
    gates.append({
        'gate': 's1_s2_calm_midwind_non_degradation',
        'value': _fmt(ratio),
        'threshold': '==1.00',
        'pass': bool(nondeg_rows and passes == len(nondeg_rows)),
        'notes': 'All S1/S2 calm and ws=2 checks must stay within -5pp SR.',
    })

    row = _find_paired_row(
        paired_rows, 'strong_crosswind', 'wind_blind_event', 'collision')
    diff = _parse_float(row.get('paired_diff_mean')) if row else math.nan
    gates.append({
        'gate': 'strong_crosswind_collision_not_worse_than_wind_blind',
        'value': _fmt(diff),
        'threshold': '<=0.00',
        'pass': bool(math.isfinite(diff) and diff <= 0.0),
        'notes': 'Collision diff is primary minus baseline; lower is better.',
    })
    return gates


def _try_write_plots(out_dir, pareto_rows, summary_condition_rows):
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover - optional dependency
        return f"matplotlib unavailable; skipped PNG plots ({exc})"

    out_dir = Path(out_dir)

    plt.figure(figsize=(7, 5))
    by_method = defaultdict(list)
    for row in pareto_rows:
        by_method[row['method']].append(row)
    for method, items in sorted(by_method.items()):
        x = [_parse_float(r['replan_rate']) for r in items]
        y = [_parse_float(r['sr']) for r in items]
        plt.scatter(x, y, label=method, s=28)
    plt.xlabel('Replan rate')
    plt.ylabel('Success rate')
    plt.grid(True, alpha=0.25)
    plt.legend(fontsize=7, loc='best')
    plt.tight_layout()
    plt.savefig(out_dir / 'pareto_replan_sr.png', dpi=180)
    plt.close()

    speeds = sorted({_parse_float(r['wind_speed']) for r in pareto_rows
                     if math.isfinite(_parse_float(r['wind_speed']))})
    methods = sorted({r['method'] for r in pareto_rows})
    plt.figure(figsize=(8, 5))
    for method in methods:
        ys = []
        for speed in speeds:
            vals = [_parse_float(r['collision_rate']) for r in pareto_rows
                    if r['method'] == method
                    and _parse_float(r['wind_speed']) == speed]
            ys.append(_mean(vals))
        plt.plot(speeds, ys, marker='o', label=method)
    plt.xlabel('Wind speed')
    plt.ylabel('Collision rate')
    plt.grid(True, alpha=0.25)
    plt.legend(fontsize=7, loc='best')
    plt.tight_layout()
    plt.savefig(out_dir / 'collision_vs_wind_speed.png', dpi=180)
    plt.close()

    dirs = ['tailwind', 'headwind', 'cross_left', 'cross_right']
    plt.figure(figsize=(8, 5))
    for method in methods:
        ys = []
        for rel_dir in dirs:
            vals = []
            for row in summary_condition_rows:
                if (row.get('method') == method
                        and row.get('wind_dir_relative') == rel_dir):
                    vals.append(_parse_float(row.get('success_mean')))
            ys.append(_mean(vals))
        plt.plot(dirs, ys, marker='o', label=method)
    plt.xlabel('Relative wind direction')
    plt.ylabel('Success rate')
    plt.grid(True, alpha=0.25)
    plt.legend(fontsize=7, loc='best')
    plt.tight_layout()
    plt.savefig(out_dir / 'success_by_wind_direction.png', dpi=180)
    plt.close()
    return 'wrote PNG plots'


def _write_report(out_dir, n_rows, paired_rows, nondeg_rows, gate_rows,
                  plot_status):
    def paired_lookup(subset, baseline, metric):
        for row in paired_rows:
            if (row.get('subset') == subset
                    and row.get('baseline') == baseline
                    and row.get('metric') == metric):
                return row
        return None

    lines = [
        '# Wind-Risk Experiment Analysis',
        '',
        f'- Input rows: {n_rows}',
        f'- Primary method: `{PRIMARY}`',
        f'- Plot status: {plot_status}',
        '',
        '## Key Checks',
        '',
    ]

    core = [r for r in paired_rows
            if r['subset'] == 'strong_crosswind'
            and r['baseline'] == 'wind_aware_event'
            and r['metric'] == 'success']
    if core:
        r = core[0]
        lines.append(
            f"- Strong crosswind SR vs wind-aware event: diff "
            f"{r['paired_diff_mean']} (95% bootstrap CI "
            f"{r['bootstrap_ci95_low']}, {r['bootstrap_ci95_high']})."
        )
    h5 = [r for r in paired_rows
          if r['subset'] == 'all'
          and r['baseline'] == 'wind_aware_periodic_h5'
          and r['metric'] == 'replan_rate']
    if h5:
        r = h5[0]
        lines.append(
            f"- Replan rate vs periodic_h5: diff {r['paired_diff_mean']} "
            f"(lower is better)."
        )
    periodic_bits = []
    for baseline in ('wind_aware_periodic_h10',
                     'wind_aware_periodic_h20'):
        sr = paired_lookup('all', baseline, 'success')
        col = paired_lookup('all', baseline, 'collision')
        rp = paired_lookup('all', baseline, 'replan_rate')
        if sr and col and rp:
            periodic_bits.append(
                f"`{baseline}` SR {sr['paired_diff_mean']}, "
                f"collision {col['paired_diff_mean']}, "
                f"replan {rp['paired_diff_mean']}"
            )
    if periodic_bits:
        lines.append("- Periodic sweep: " + "; ".join(periodic_bits) + ".")

    planner_sr = paired_lookup('all', 'wind_aware_planner_only', 'success')
    planner_rp = paired_lookup('all', 'wind_aware_planner_only', 'replan_rate')
    strong_planner_sr = paired_lookup(
        'strong_crosswind', 'wind_aware_planner_only', 'success')
    if planner_sr and planner_rp and strong_planner_sr:
        lines.append(
            "- Planner-only tradeoff: overall SR diff "
            f"{planner_sr['paired_diff_mean']}, strong-crosswind SR diff "
            f"{strong_planner_sr['paired_diff_mean']}, replan diff "
            f"{planner_rp['paired_diff_mean']} because planner-only has no "
            "online replanning."
        )

    ttc_sr = paired_lookup('all', 'wind_aware_ttc', 'success')
    if ttc_sr:
        lines.append(
            f"- TTC baseline: overall SR diff {ttc_sr['paired_diff_mean']}."
        )
    if nondeg_rows:
        passes = sum(1 for r in nondeg_rows
                     if str(r['pass_non_degradation']).lower() == 'true')
        lines.append(
            f"- Non-degradation checks passed: {passes}/{len(nondeg_rows)} "
            f"(margin -5pp SR)."
        )
    if gate_rows:
        gate_passes = sum(1 for r in gate_rows
                          if str(r.get('pass')).lower() == 'true')
        lines.append(
            f"- Validation gates passed: {gate_passes}/{len(gate_rows)}."
        )

    lines.extend([
        '',
        '## Output Files',
        '',
        '- `summary_by_condition.csv`',
        '- `summary_by_method.csv`',
        '- `strong_crosswind_core.csv`',
        '- `paired_primary_vs_baselines.csv`',
        '- `non_degradation.csv`',
        '- `validation_gates.csv`',
        '- `pareto.csv`',
    ])
    Path(out_dir, 'analysis_report.md').write_text(
        '\n'.join(lines) + '\n', encoding='utf-8')


def run(args):
    rows = _read_rows(args.input)
    out_dir = Path(args.output_dir) if args.output_dir else Path(args.input).parent / 'analysis'
    out_dir.mkdir(parents=True, exist_ok=True)

    baselines = tuple(args.baselines)
    summary_condition = _summarize_rows(
        rows, ('scenario', 'method', 'wind_speed', 'wind_dir_relative'))
    summary_method = _summarize_rows(rows, ('method',))
    strong_core = _summarize_rows(
        [r for r in rows if _is_strong_crosswind(r)],
        ('scenario', 'method', 'wind_speed', 'wind_dir_relative'))
    paired_all = _paired_stats(rows, baselines, 'all',
                               bootstrap_reps=args.bootstrap_reps)
    paired_core = _paired_stats(rows, baselines, 'strong_crosswind',
                                subset_filter=_is_strong_crosswind,
                                bootstrap_reps=args.bootstrap_reps)
    paired_rows = paired_all + paired_core
    nondeg_rows = _non_degradation(rows, baseline=args.nondeg_baseline)
    pareto_rows = _pareto(rows)
    gate_rows = _validation_gates(paired_rows, nondeg_rows)

    summary_fields = (
        'scenario', 'method', 'wind_speed', 'wind_dir_relative', 'n',
        *[f'{m}_{s}' for m in SUMMARY_METRICS for s in ('mean', 'std')],
    )
    method_fields = (
        'method', 'n',
        *[f'{m}_{s}' for m in SUMMARY_METRICS for s in ('mean', 'std')],
    )
    paired_fields = (
        'subset', 'primary', 'baseline', 'metric', 'n_pairs',
        'primary_mean', 'baseline_mean', 'paired_diff_mean',
        'bootstrap_ci95_low', 'bootstrap_ci95_high', 'paired_diff_median',
        'effect_dz', 'better_by_mean',
        'mcnemar_b', 'mcnemar_c', 'mcnemar_exact_p',
    )
    nondeg_fields = (
        'scenario', 'wind_speed', 'wind_dir_relative', 'primary', 'baseline',
        'n_pairs', 'primary_sr', 'baseline_sr', 'sr_diff', 'margin',
        'pass_non_degradation',
    )
    pareto_fields = (
        'method', 'wind_speed', 'wind_dir_relative', 'n',
        'sr', 'collision_rate', 'replan_rate', 'total_time_ms',
    )
    gate_fields = ('gate', 'value', 'threshold', 'pass', 'notes')

    _write_rows(out_dir / 'summary_by_condition.csv',
                summary_condition, summary_fields)
    _write_rows(out_dir / 'summary_by_method.csv',
                summary_method, method_fields)
    _write_rows(out_dir / 'strong_crosswind_core.csv',
                strong_core, summary_fields)
    _write_rows(out_dir / 'paired_primary_vs_baselines.csv',
                paired_rows, paired_fields)
    _write_rows(out_dir / 'non_degradation.csv',
                nondeg_rows, nondeg_fields)
    _write_rows(out_dir / 'validation_gates.csv',
                gate_rows, gate_fields)
    _write_rows(out_dir / 'pareto.csv', pareto_rows, pareto_fields)

    plot_status = _try_write_plots(out_dir, pareto_rows, summary_condition)
    _write_report(out_dir, len(rows), paired_rows, nondeg_rows, gate_rows,
                  plot_status)
    print(f"Analyzed {len(rows)} rows -> {out_dir}")
    print(plot_status)


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', default='results/wind_risk_experiment/wind_risk_full.csv')
    ap.add_argument('--output-dir', default='')
    ap.add_argument('--baselines', nargs='+', default=list(DEFAULT_BASELINES))
    ap.add_argument('--nondeg-baseline', default='wind_aware_event')
    ap.add_argument('--bootstrap-reps', type=int, default=2000)
    return ap.parse_args()


if __name__ == '__main__':
    run(parse_args())
