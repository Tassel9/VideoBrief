"""Fail-closed development-set model and fusion-weight selection."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple


def report_eligible(report: Mapping[str, Any]) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    control_recall = (report.get("control") or {}).get("recall_at_5")
    candidate_recall = (report.get("candidate") or {}).get("recall_at_5")
    if control_recall is None or candidate_recall is None:
        reasons.append("missing_recall")
    elif float(candidate_recall) < max(float(control_recall) - 0.01, 0.97):
        reasons.append("recall_gate")
    if int(report.get("fallback_count") or 0) != 0:
        reasons.append("fallbacks")
    if float((report.get("client_latency_ms") or {}).get("p95") or float("inf")) > 3000.0:
        reasons.append("p95_gate")
    if float(report.get("top5_jaccard") or 0.0) < 0.95:
        reasons.append("stability_gate")
    if not bool(report.get("development_only")):
        reasons.append("not_development_set")
    model = report.get("model") or {}
    model_id = str(model.get("model_id") or "")
    if model_id not in {"MiG-NJU/EvoEmbedding-0.8B", "MiG-NJU/EvoEmbedding-4B"}:
        reasons.append("unlocked_or_test_model")
    return not reasons, reasons


def _tier(report: Mapping[str, Any]) -> str:
    model_id = str((report.get("model") or {}).get("model_id") or "")
    return "4B" if model_id.endswith("4B") else "0.8B"


def _quality(report: Mapping[str, Any]) -> float:
    return float((report.get("macro_average") or {}).get("candidate") or 0.0)


def select_parameters(reports: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    eligible: Dict[str, List[Mapping[str, Any]]] = {"0.8B": [], "4B": []}
    rejected: List[Dict[str, Any]] = []
    for report in reports:
        passed, reasons = report_eligible(report)
        if passed:
            eligible[_tier(report)].append(report)
        else:
            rejected.append({
                "model_id": str((report.get("model") or {}).get("model_id") or ""),
                "parameters": dict(report.get("parameters") or {}),
                "reasons": reasons,
            })

    def best(rows: List[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
        if not rows:
            return None
        return sorted(
            rows,
            key=lambda row: (
                -_quality(row),
                float((row.get("parameters") or {}).get("document_weight") or 1.0),
                float((row.get("parameters") or {}).get("memory_weight") or 1.0),
            ),
        )[0]

    best_small, best_large = best(eligible["0.8B"]), best(eligible["4B"])
    if best_small and best_large:
        selected = best_large if _quality(best_large) - _quality(best_small) >= 0.02 - 1e-12 else best_small
        reason = "4b_quality_gain_at_least_2pp" if selected is best_large else "prefer_0.8b_below_2pp_gain"
    elif best_small:
        selected, reason = best_small, "only_0.8b_passed_development_gates"
    elif best_large:
        selected, reason = best_large, "only_4b_passed_development_gates"
    else:
        return {"status": "blocked", "reason": "no_candidate_passed_development_gates", "rejected": rejected}
    return {
        "status": "frozen_for_release_evaluation",
        "selected_tier": _tier(selected),
        "selected_model": dict(selected.get("model") or {}),
        "parameters": dict(selected.get("parameters") or {}),
        "quality_macro": _quality(selected),
        "selection_reason": reason,
        "dataset_sha256": selected.get("dataset_sha256"),
        "code_version": selected.get("code_version"),
        "rejected": rejected,
    }


def load_reports(paths: Iterable[Path]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    reports, hashes = [], {}
    for path in paths:
        payload = path.read_bytes()
        reports.append(json.loads(payload.decode("utf-8")))
        hashes[path.as_posix()] = hashlib.sha256(payload).hexdigest()
    return reports, hashes
