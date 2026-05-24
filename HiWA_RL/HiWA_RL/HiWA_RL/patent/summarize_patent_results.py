"""Generate patent-facing experiment summaries from existing CSV results.

This script intentionally uses only the Python standard library so it can run in
the lightweight project environment used for patent material preparation.
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "patent" / "generated"


def read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def to_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def to_bool(value: str) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def mean(values: Iterable[float]) -> float:
    vals = [v for v in values if not math.isnan(v)]
    return sum(vals) / len(vals) if vals else math.nan


def grouped_mean(
    rows: Sequence[Mapping[str, str]],
    keys: Sequence[str],
    metrics: Mapping[str, str],
) -> List[Tuple[Tuple[str, ...], int, Dict[str, float]]]:
    sums: MutableMapping[Tuple[str, ...], MutableMapping[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    counts: MutableMapping[Tuple[str, ...], MutableMapping[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    ns: MutableMapping[Tuple[str, ...], int] = defaultdict(int)

    for row in rows:
        key = tuple(str(row.get(k, "")) for k in keys)
        ns[key] += 1
        for metric, kind in metrics.items():
            if metric not in row:
                continue
            if kind == "bool":
                value = 1.0 if to_bool(row[metric]) else 0.0
            else:
                value = to_float(row[metric])
            if not math.isnan(value):
                sums[key][metric] += value
                counts[key][metric] += 1

    out = []
    for key in sorted(ns):
        vals = {}
        for metric in metrics:
            c = counts[key][metric]
            vals[metric] = sums[key][metric] / c if c else math.nan
        out.append((key, ns[key], vals))
    return out


def fmt(value: float, digits: int = 3) -> str:
    if math.isnan(value):
        return "NA"
    return f"{value:.{digits}f}"


def pct(value: float, digits: int = 1) -> str:
    if math.isnan(value):
        return "NA"
    return f"{value * 100:.{digits}f}%"


def md_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def load_etc_rows() -> List[Dict[str, str]]:
    path = ROOT / "results" / "etc_vs_periodic" / "etc_vs_periodic_full.csv"
    rows = read_csv(path)
    for row in rows:
        if row.get("method") == "periodic":
            interval = int(float(row.get("replan_interval", "0")))
            row["algo"] = f"periodic_h{interval}"
        else:
            row["algo"] = "event_trigger"
    return rows


def load_wind_rows() -> List[Dict[str, str]]:
    return read_csv(
        ROOT
        / "results"
        / "wind_aware_ablation"
        / "wind_aware_ablation_full.csv"
    )


def build_summary() -> Tuple[str, List[Tuple[str, str]]]:
    etc_rows = load_etc_rows()
    wind_rows = load_wind_rows()

    facts: List[Tuple[str, str]] = []
    facts.append(("etc_trials", str(len(etc_rows))))
    facts.append(("wind_aware_trials", str(len(wind_rows))))

    etc_overall = grouped_mean(
        etc_rows,
        ["algo"],
        {
            "success": "bool",
            "collision": "bool",
            "trigger_count": "num",
            "replan_rate": "num",
            "replan_time_ms": "num",
            "total_time_ms": "num",
        },
    )
    etc_overall_map = {key[0]: vals for key, _, vals in etc_overall}

    etc_by_ws = grouped_mean(
        etc_rows,
        ["ws", "algo"],
        {
            "success": "bool",
            "collision": "bool",
            "trigger_count": "num",
            "replan_rate": "num",
        },
    )
    by_ws_map = {(key[0], key[1]): vals for key, _, vals in etc_by_ws}
    ws_values = sorted({row["ws"] for row in etc_rows}, key=float)
    reductions = []
    reduction_rows = []
    for ws in ws_values:
        ev = by_ws_map[(ws, "event_trigger")]["replan_rate"]
        p5 = by_ws_map[(ws, "periodic_h5")]["replan_rate"]
        reduction = 1.0 - ev / p5 if p5 else math.nan
        reductions.append(reduction)
        reduction_rows.append(
            [
                ws,
                fmt(ev, 4),
                fmt(p5, 4),
                pct(reduction),
                pct(by_ws_map[(ws, "event_trigger")]["success"]),
                pct(by_ws_map[(ws, "periodic_h5")]["success"]),
            ]
        )
    facts.append(("event_vs_periodic_h5_replan_reduction_min", pct(min(reductions))))
    facts.append(("event_vs_periodic_h5_replan_reduction_max", pct(max(reductions))))
    facts.append(
        (
            "event_vs_periodic_h5_overall_sr",
            f"{fmt(etc_overall_map['event_trigger']['success'])} vs "
            f"{fmt(etc_overall_map['periodic_h5']['success'])}",
        )
    )

    wind_by_ws = grouped_mean(
        wind_rows,
        ["ws", "actor"],
        {
            "success": "bool",
            "collision": "bool",
            "trigger_count": "num",
            "replan_rate": "num",
            "cross_track_drift": "num",
            "total_time_ms": "num",
        },
    )
    wind_map = {(key[0], key[1]): vals for key, _, vals in wind_by_ws}
    wind_rows_md = []
    uplift_rows = []
    for ws in sorted({row["ws"] for row in wind_rows}, key=float):
        aware = wind_map[(ws, "wind_aware")]
        blind = wind_map[(ws, "wind_blind")]
        uplift = aware["success"] - blind["success"]
        uplift_rows.append([ws, pct(aware["success"]), pct(blind["success"]), pct(uplift)])
        for actor in ("wind_aware", "wind_blind"):
            vals = wind_map[(ws, actor)]
            wind_rows_md.append(
                [
                    ws,
                    actor,
                    pct(vals["success"]),
                    pct(vals["collision"]),
                    fmt(vals["trigger_count"]),
                    fmt(vals["replan_rate"], 4),
                    fmt(vals["cross_track_drift"]),
                ]
            )
    facts.append(
        (
            "strong_wind_sr_uplift_ws4",
            pct(
                wind_map[("4.0", "wind_aware")]["success"]
                - wind_map[("4.0", "wind_blind")]["success"]
            ),
        )
    )
    facts.append(
        (
            "strong_wind_collision_ws4",
            f"{fmt(wind_map[('4.0', 'wind_aware')]['collision'])} vs "
            f"{fmt(wind_map[('4.0', 'wind_blind')]['collision'])}",
        )
    )

    md_parts = [
        "# 专利交底实验摘要",
        "",
        "本文件由 `patent/summarize_patent_results.py` 从现有 CSV 自动生成。",
        "",
        "## 关键事实",
        "",
        md_table(["指标", "数值"], facts),
        "",
        "## ETC vs Periodic 总体结果",
        "",
        md_table(
            [
                "方法",
                "n",
                "SR",
                "collision",
                "trigger_count",
                "replan_rate",
                "replan_time_ms",
                "total_time_ms",
            ],
            [
                [
                    key[0],
                    str(n),
                    pct(vals["success"]),
                    pct(vals["collision"]),
                    fmt(vals["trigger_count"]),
                    fmt(vals["replan_rate"], 4),
                    fmt(vals["replan_time_ms"]),
                    fmt(vals["total_time_ms"]),
                ]
                for key, n, vals in etc_overall
            ],
        ),
        "",
        "## Event Trigger 相对 Periodic-H5 降频",
        "",
        md_table(
            [
                "风速",
                "event replan_rate",
                "periodic_h5 replan_rate",
                "降频比例",
                "event SR",
                "periodic_h5 SR",
            ],
            reduction_rows,
        ),
        "",
        "## Wind-Aware 消融",
        "",
        md_table(
            [
                "风速",
                "actor",
                "SR",
                "collision",
                "trigger_count",
                "replan_rate",
                "cross_track_drift",
            ],
            wind_rows_md,
        ),
        "",
        "## Wind-Aware 相对 Wind-Blind 成功率提升",
        "",
        md_table(["风速", "wind-aware SR", "wind-blind SR", "提升"], uplift_rows),
        "",
    ]
    return "\n".join(md_parts), facts


def write_outputs(markdown: str, facts: Sequence[Tuple[str, str]]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "experiment_summary.md").write_text(markdown, encoding="utf-8")
    with (OUT_DIR / "key_facts.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        writer.writerows(facts)


def main() -> None:
    markdown, facts = build_summary()
    write_outputs(markdown, facts)
    print(f"Wrote {OUT_DIR / 'experiment_summary.md'}")
    print(f"Wrote {OUT_DIR / 'key_facts.csv'}")


if __name__ == "__main__":
    main()
