# 递交前一致性检查报告

本报告由 `patent/check_pre_submission.py` 生成，用于快速递交前的材料一致性检查。

## Summary

- PASS: 21
- WARN: 1
- FAIL: 0

## Checks

| Status | Item | Detail |
|---|---|---|
| PASS | Fast filing package | patent\00_fast_filing_package.md |
| PASS | Technical disclosure | patent\01_technical_disclosure.md |
| PASS | Claims draft | patent\02_claims_draft.md |
| PASS | Prior-art comparison | patent\03_prior_art_comparison.md |
| PASS | Supplement experiment plan | patent\04_experiment_plan.md |
| PASS | Submission checklist | patent\05_submission_checklist.md |
| PASS | Agent transmittal | patent\06_agent_transmittal.md |
| PASS | Version freeze record | patent\07_version_freeze_record.md |
| PASS | Experiment summary | patent\generated\experiment_summary.md |
| PASS | Key facts CSV | patent\generated\key_facts.csv |
| PASS | Wind-risk analysis report | results\wind_risk_gate_p3s3_extended_lookahead\analysis\analysis_report.md |
| PASS | Key facts values | Generated CSV matches expected patent facts |
| PASS | Experiment summary facts | Core effect numbers are present in generated summary |
| PASS | Disclosure core combination | Disclosure states the locked core combination |
| PASS | Disclosure experiment facts | Disclosure includes the filing-version experiment facts |
| PASS | Claim categories | Claims draft keeps method, system, device, and medium categories |
| PASS | Claim fallback features | Claims draft keeps core and fallback features |
| PASS | Agent brief core ask | Agent brief tells counsel what must survive drafting |
| PASS | Fast filing checklist | Checklist reflects rapid filing route |
| PASS | Freeze record placeholders | Freeze record includes human-owned filing fields |
| WARN | Human filing fields | Inventor/applicant/agent fields still need team input before final filing |
| PASS | Wind-risk validation report | Current analysis report records non-degradation and validation gates |

Result: PASS_WITH_WARNINGS. 可继续快速递交，但需人工补齐 WARN 项。
