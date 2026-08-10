"""Fail-closed Wiki candidate checker."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Mapping

from knowledge_evolution.models import (
    CandidateStatus,
    CandidateType,
    VALIDATION_POLICY_VERSION,
    ValidationCheck,
    ValidationReport,
    ValidationStatus,
    new_id,
    normalize_text,
    utc_now,
)
from knowledge_evolution.store import KnowledgeEvolutionStore


class WikiChecker:
    """Validate value, evidence, scope, security, conflict and freshness."""

    SECRET_PATTERNS = (
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(r"(?i)\b(?:api[_-]?key|password|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-/.+]{12,}"),
        re.compile(r"\b(?:sk|ghp|xox[baprs])-[A-Za-z0-9_\-]{16,}\b"),
    )
    ALLOWED_SCOPES = {"user", "project", "document"}
    ALLOWED_EVIDENCE = {
        "human_verified",
        "deterministic_test",
        "tool_verified",
        "evidence_bound",
    }

    def __init__(self, store: KnowledgeEvolutionStore, *, max_age_days: int = 3650):
        self.store = store
        self.max_age_days = max(1, int(max_age_days))

    def validate(self, candidate_id: str, revision: int | None = None) -> ValidationReport:
        candidate = self.store.get_candidate(candidate_id, revision=revision)
        checks = [
            self._schema(candidate),
            self._value(candidate),
            self._evidence(candidate),
            self._scope(candidate),
            self._security(candidate),
            self._dedup(candidate),
            self._conflict(candidate),
            self._freshness(candidate),
        ]
        hard_failures = [check for check in checks if check.hard and not check.passed]
        if any(check.code in {"CONFLICT", "FRESHNESS_INDETERMINATE"} for check in hard_failures):
            status = ValidationStatus.QUARANTINED
        elif hard_failures:
            status = ValidationStatus.FAILED
        else:
            status = ValidationStatus.PASSED
        score = sum(1.0 for check in checks if check.passed) / max(1, len(checks))
        report = ValidationReport(
            validation_id=new_id("validation"),
            candidate_id=str(candidate["candidate_id"]),
            candidate_revision=int(candidate["revision"]),
            candidate_hash=str(candidate["content_hash"]),
            policy_version=VALIDATION_POLICY_VERSION,
            status=status,
            score=round(score, 4),
            checks=tuple(checks),
            created_at=utc_now(),
        )
        self.store.add_validation_report(report)
        target_status = CandidateStatus.VALIDATED if report.passed else CandidateStatus.QUARANTINED
        self.store.set_candidate_status(candidate_id, int(candidate["revision"]), target_status)
        return report

    @staticmethod
    def _check(name: str, passed: bool, code: str, message: str, **details: Any) -> ValidationCheck:
        return ValidationCheck(
            name=name,
            passed=passed,
            hard=True,
            code=code,
            message=message,
            details=details,
        )

    def _schema(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        title = str(candidate.get("title") or "").strip()
        content = str(candidate.get("content") or "").strip()
        valid_type = str(candidate.get("candidate_type")) in {item.value for item in CandidateType}
        passed = bool(title and content and len(title) <= 160 and len(content) <= 8000 and valid_type)
        return self._check(
            "schema",
            passed,
            "SCHEMA_OK" if passed else "SCHEMA_INVALID",
            "candidate schema is valid" if passed else "title/content/type violates the candidate schema",
        )

    def _value(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        content = normalize_text(candidate.get("content"))
        terms = set(re.findall(r"[a-z0-9_\-]{3,}|[\u4e00-\u9fff]{2,}", content))
        generated = str((candidate.get("metadata") or {}).get("path") or "").lower().endswith(
            (".lock", "package-lock.json")
        )
        passed = len(content) >= 20 and len(terms) >= 3 and not generated
        return self._check(
            "knowledge_value",
            passed,
            "VALUE_OK" if passed else "LOW_VALUE",
            "candidate contains reusable information" if passed else "candidate is too small or generated-only",
            distinct_terms=len(terms),
        )

    def _evidence(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        evidence = candidate.get("evidence") or []
        source_refs = candidate.get("source_refs") or []
        accepted = [
            item for item in evidence
            if str(item.get("verified_level") or "") in self.ALLOWED_EVIDENCE and str(item.get("ref") or "")
        ]
        passed = bool(source_refs and accepted)
        return self._check(
            "evidence",
            passed,
            "EVIDENCE_OK" if passed else "EVIDENCE_MISSING",
            "candidate is bound to a verifiable source" if passed else "candidate lacks an accepted evidence reference",
            accepted_evidence=len(accepted),
            source_refs=len(source_refs),
        )

    def _scope(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        scope_type = str(candidate.get("scope_type") or "")
        passed = (
            scope_type in self.ALLOWED_SCOPES
            and bool(str(candidate.get("tenant_id") or ""))
            and bool(str(candidate.get("scope_id") or ""))
        )
        return self._check(
            "scope",
            passed,
            "SCOPE_OK" if passed else "SCOPE_INVALID",
            "candidate scope is explicit" if passed else "tenant/scope is missing or unsupported",
        )

    def _security(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        text = f"{candidate.get('title', '')}\n{candidate.get('content', '')}"
        matches = [pattern.pattern for pattern in self.SECRET_PATTERNS if pattern.search(text)]
        passed = not matches
        return self._check(
            "security",
            passed,
            "SECURITY_OK" if passed else "SECRET_DETECTED",
            "no secret-like value detected" if passed else "candidate contains a secret-like value",
            matched_patterns=matches,
        )

    @staticmethod
    def _dedup(candidate: Mapping[str, Any]) -> ValidationCheck:
        passed = bool(candidate.get("canonical_key") and candidate.get("content_hash"))
        return WikiChecker._check(
            "dedup",
            passed,
            "DEDUP_OK" if passed else "DEDUP_IDENTITY_MISSING",
            "candidate has a canonical identity" if passed else "candidate canonical identity is missing",
        )

    def _conflict(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        page = self.store.find_wiki_page(
            tenant_id=str(candidate["tenant_id"]),
            scope_type=str(candidate["scope_type"]),
            scope_id=str(candidate["scope_id"]),
            title=str(candidate["title"]),
        )
        if page is None:
            return self._check("conflict", True, "CONFLICT_CLEAR", "no page with the same scoped title")
        current = self.store.get_wiki_revision(str(page["page_id"]), int(page["current_revision"]))
        same = str(current["content_hash"]) == str(candidate["content_hash"])
        explicit_revision = str(candidate.get("target_page_id") or "") == str(page["page_id"])
        passed = same or explicit_revision
        return self._check(
            "conflict",
            passed,
            "CONFLICT_CLEAR" if passed else "CONFLICT",
            "candidate is an explicit revision or identical content" if passed else "same-title page differs without an explicit revision target",
            page_id=page["page_id"],
        )

    def _freshness(self, candidate: Mapping[str, Any]) -> ValidationCheck:
        evidence = candidate.get("evidence") or []
        observed_values = [str(item.get("observed_at") or "") for item in evidence if item.get("observed_at")]
        if not observed_values:
            source_types = {str(item.get("type") or "") for item in candidate.get("source_refs") or []}
            versioned = bool(source_types & {"git_diff", "git_commit", "document_chunk", "tool_result"})
            return self._check(
                "freshness",
                versioned,
                "FRESHNESS_VERSIONED" if versioned else "FRESHNESS_INDETERMINATE",
                "versioned source provides replayable freshness" if versioned else "candidate freshness cannot be established",
            )
        newest: datetime | None = None
        invalid = False
        for value in observed_values:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                newest = parsed if newest is None or parsed > newest else newest
            except ValueError:
                invalid = True
        age_days = (datetime.now(timezone.utc) - newest).days if newest else self.max_age_days + 1
        passed = not invalid and age_days <= self.max_age_days
        return self._check(
            "freshness",
            passed,
            "FRESHNESS_OK" if passed else "FRESHNESS_INDETERMINATE",
            "evidence timestamp is within policy" if passed else "evidence timestamp is invalid or stale",
            age_days=age_days,
        )
