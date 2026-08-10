from pathlib import Path

from scripts.run_hitl_risk_eval import evaluate


def test_labelled_hitl_risk_baseline_is_reproducible():
    root = Path(__file__).resolve().parents[1]
    report = evaluate(
        root / "config" / "eval" / "hitl_risk_cases.json",
        root / "config" / "hitl_risk_policy.yaml",
    )
    assert report["passed"] is True
    assert report["accuracy"] == 1.0
