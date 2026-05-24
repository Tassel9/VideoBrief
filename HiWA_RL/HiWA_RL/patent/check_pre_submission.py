"""Run a lightweight pre-submission consistency check for patent materials."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List


ROOT = Path(__file__).resolve().parents[1]
PATENT_DIR = ROOT / "patent"
GENERATED_DIR = PATENT_DIR / "generated"
REPORT_PATH = GENERATED_DIR / "pre_submission_check.md"


@dataclass
class Check:
    status: str
    item: str
    detail: str


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_key_facts(path: Path) -> Dict[str, str]:
    with path.open(newline="", encoding="utf-8") as f:
        return {row["metric"]: row["value"] for row in csv.DictReader(f)}


def add(checks: List[Check], status: str, item: str, detail: str) -> None:
    checks.append(Check(status=status, item=item, detail=detail))


def require_file(checks: List[Check], path: Path, label: str) -> bool:
    if path.exists():
        add(checks, "PASS", label, str(path.relative_to(ROOT)))
        return True
    add(checks, "FAIL", label, f"Missing: {path.relative_to(ROOT)}")
    return False


def require_contains(
    checks: List[Check],
    text: str,
    phrases: Iterable[str],
    item: str,
    detail_prefix: str,
    fail_status: str = "FAIL",
) -> None:
    missing = [phrase for phrase in phrases if phrase not in text]
    if missing:
        add(checks, fail_status, item, f"{detail_prefix}; missing: {', '.join(missing)}")
    else:
        add(checks, "PASS", item, detail_prefix)


def build_checks() -> List[Check]:
    checks: List[Check] = []

    required_files = {
        "Fast filing package": PATENT_DIR / "00_fast_filing_package.md",
        "Technical disclosure": PATENT_DIR / "01_technical_disclosure.md",
        "Claims draft": PATENT_DIR / "02_claims_draft.md",
        "Prior-art comparison": PATENT_DIR / "03_prior_art_comparison.md",
        "Supplement experiment plan": PATENT_DIR / "04_experiment_plan.md",
        "Submission checklist": PATENT_DIR / "05_submission_checklist.md",
        "Agent transmittal": PATENT_DIR / "06_agent_transmittal.md",
        "Version freeze record": PATENT_DIR / "07_version_freeze_record.md",
        "Experiment summary": GENERATED_DIR / "experiment_summary.md",
        "Key facts CSV": GENERATED_DIR / "key_facts.csv",
        "Wind-risk analysis report": ROOT
        / "results"
        / "wind_risk_gate_p3s3_extended_lookahead"
        / "analysis"
        / "analysis_report.md",
    }
    existing = {label: require_file(checks, path, label) for label, path in required_files.items()}

    if existing["Key facts CSV"]:
        facts = read_key_facts(required_files["Key facts CSV"])
        expected = {
            "etc_trials": "360",
            "wind_aware_trials": "180",
            "event_vs_periodic_h5_replan_reduction_min": "74.5%",
            "event_vs_periodic_h5_replan_reduction_max": "84.7%",
            "event_vs_periodic_h5_overall_sr": "0.483 vs 0.075",
            "strong_wind_sr_uplift_ws4": "30.0%",
            "strong_wind_collision_ws4": "0.033 vs 0.133",
        }
        mismatches = [
            f"{key}: expected {value}, got {facts.get(key, 'MISSING')}"
            for key, value in expected.items()
            if facts.get(key) != value
        ]
        if mismatches:
            add(checks, "FAIL", "Key facts values", "; ".join(mismatches))
        else:
            add(checks, "PASS", "Key facts values", "Generated CSV matches expected patent facts")

    if existing["Experiment summary"]:
        summary = read_text(required_files["Experiment summary"])
        require_contains(
            checks,
            summary,
            ["74.5%", "84.7%", "0.483 vs 0.075", "30.0%", "0.033 vs 0.133"],
            "Experiment summary facts",
            "Core effect numbers are present in generated summary",
        )

    if existing["Technical disclosure"]:
        disclosure = read_text(required_files["Technical disclosure"])
        require_contains(
            checks,
            disclosure,
            ["机体系风感知状态", "事件触发重规划", "下层风扰运动学执行", "连续可执行轨迹输出"],
            "Disclosure core combination",
            "Disclosure states the locked core combination",
        )
        require_contains(
            checks,
            disclosure,
            ["74.5% 到 84.7%", "0.500 提升到 0.800", "0.033", "0.133"],
            "Disclosure experiment facts",
            "Disclosure includes the filing-version experiment facts",
        )

    if existing["Claims draft"]:
        claims = read_text(required_files["Claims draft"])
        require_contains(
            checks,
            claims,
            ["独立权利要求 1：方法", "独立权利要求 2：系统", "独立权利要求 3：电子设备", "独立权利要求 4：存储介质"],
            "Claim categories",
            "Claims draft keeps method, system, device, and medium categories",
        )
        require_contains(
            checks,
            claims,
            ["机体系", "事件触发条件", "下层执行器", "可执行路径", "TTC", "37D 到 39D"],
            "Claim fallback features",
            "Claims draft keeps core and fallback features",
        )

    if existing["Agent transmittal"]:
        transmittal = read_text(required_files["Agent transmittal"])
        require_contains(
            checks,
            transmittal,
            ["机体系沿航向/横向风分量", "事件触发重规划", "下层风扰运动学执行与障碍规避", "无人机连续可执行轨迹输出"],
            "Agent brief core ask",
            "Agent brief tells counsel what must survive drafting",
        )

    if existing["Submission checklist"]:
        checklist = read_text(required_files["Submission checklist"])
        require_contains(
            checks,
            checklist,
            ["D0-D7 快速推进表", "不等待补强实验完成", "申请号取得前暂停"],
            "Fast filing checklist",
            "Checklist reflects rapid filing route",
        )

    if existing["Version freeze record"]:
        freeze = read_text(required_files["Version freeze record"])
        require_contains(
            checks,
            freeze,
            ["发明人名单和排序", "申请人名称", "职务发明归属", "代理机构和代理人"],
            "Freeze record placeholders",
            "Freeze record includes human-owned filing fields",
        )
        if "未填" in freeze or "待定" in freeze:
            add(
                checks,
                "WARN",
                "Human filing fields",
                "Inventor/applicant/agent fields still need team input before final filing",
            )

    if existing["Wind-risk analysis report"]:
        report = read_text(required_files["Wind-risk analysis report"])
        require_contains(
            checks,
            report,
            ["Non-degradation checks passed: 6/6", "Validation gates passed: 4/4"],
            "Wind-risk validation report",
            "Current analysis report records non-degradation and validation gates",
        )

    return checks


def write_report(checks: List[Check]) -> None:
    counts = {status: sum(1 for check in checks if check.status == status) for status in ("PASS", "WARN", "FAIL")}
    lines = [
        "# 递交前一致性检查报告",
        "",
        "本报告由 `patent/check_pre_submission.py` 生成，用于快速递交前的材料一致性检查。",
        "",
        "## Summary",
        "",
        f"- PASS: {counts['PASS']}",
        f"- WARN: {counts['WARN']}",
        f"- FAIL: {counts['FAIL']}",
        "",
        "## Checks",
        "",
        "| Status | Item | Detail |",
        "|---|---|---|",
    ]
    for check in checks:
        detail = check.detail.replace("|", "\\|")
        lines.append(f"| {check.status} | {check.item} | {detail} |")
    lines.append("")
    if counts["FAIL"]:
        lines.append("Result: FAIL. 修正阻塞项后再发送正式递交包。")
    elif counts["WARN"]:
        lines.append("Result: PASS_WITH_WARNINGS. 可继续快速递交，但需人工补齐 WARN 项。")
    else:
        lines.append("Result: PASS.")
    lines.append("")

    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    checks = build_checks()
    write_report(checks)
    counts = {status: sum(1 for check in checks if check.status == status) for status in ("PASS", "WARN", "FAIL")}
    print(f"Wrote {REPORT_PATH}")
    print(f"PASS={counts['PASS']} WARN={counts['WARN']} FAIL={counts['FAIL']}")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
