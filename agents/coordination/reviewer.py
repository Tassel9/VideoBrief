"""Immutable review policy snapshots and fail-closed reviewer adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from agents.coordination.artifacts import ArtifactPublisher
from agents.coordination.errors import CoordinationConfigurationError
from agents.coordination.metrics import REVIEW_DECISIONS
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import (
    PrincipalScope,
    ReviewDecision,
    ReviewDecisionType,
    ReviewIssue,
    canonical_hash,
    new_coordination_id,
)


class ReviewPolicyRegistry:
    def __init__(self, path: str, *, store: CoordinationStore):
        self.path = Path(path)
        self.store = store
        self.version = ""
        self._profiles: dict[str, dict[str, Any]] = {}
        self._hashes: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            raise CoordinationConfigurationError(f"review policy not found: {self.path}")
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        self.version = str(raw.get("version") or "").strip()
        profiles = raw.get("profiles")
        if not self.version or not isinstance(profiles, dict) or not profiles:
            raise CoordinationConfigurationError("review policy requires version and profiles")
        normalized: dict[str, dict[str, Any]] = {}
        hashes: dict[str, str] = {}
        for name, profile in profiles.items():
            if not isinstance(profile, dict):
                raise CoordinationConfigurationError(f"review profile {name} must be an object")
            policy = dict(profile)
            required = policy.get("required_reviewers") or []
            if policy.get("mandatory", False) and not required:
                raise CoordinationConfigurationError(
                    f"mandatory review profile {name} requires reviewer groups"
                )
            digest = self.store.save_review_policy_snapshot(version=self.version, policy=policy)
            if digest != canonical_hash(policy):
                raise CoordinationConfigurationError("review policy snapshot hash mismatch")
            normalized[str(name)] = policy
            hashes[str(name)] = digest
        self._profiles = normalized
        self._hashes = hashes

    def get(self, profile: str = "default") -> tuple[str, str, dict[str, Any]]:
        if profile not in self._profiles:
            raise CoordinationConfigurationError(f"review profile not found: {profile}")
        return self.version, self._hashes[profile], dict(self._profiles[profile])


class ReviewerAdapter:
    """Run deterministic gates first and map legacy Critic fail-open to abstain."""

    def __init__(self, critic: Any | None, *, reviewer_id: str = "review", reviewer_version: str = "v1"):
        self.critic = critic
        self.reviewer_id = reviewer_id
        self.reviewer_version = reviewer_version

    async def review(
        self,
        *,
        artifact: dict[str, Any],
        work_item: dict[str, Any],
        content: Any,
        evidence: list[dict[str, Any]],
        policy: dict[str, Any],
    ) -> ReviewDecision:
        issues = self._rule_issues(artifact=artifact, content=content, evidence=evidence, policy=policy)
        if issues:
            decision_type = ReviewDecisionType.REJECT if any(i.severity == "high" for i in issues) else ReviewDecisionType.REWORK
            return self._decision(artifact, decision_type, issues=issues, evidence=evidence)
        if self.critic is None or getattr(self.critic, "disabled", False):
            return self._decision(
                artifact,
                ReviewDecisionType.ABSTAIN,
                issues=(ReviewIssue("availability", "mandatory reviewer is unavailable", "high"),),
                evidence=evidence,
            )
        try:
            result = await self.critic.review(
                question=str((work_item.get("goal") or {}).get("goal") or ""),
                answer=content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
                evidence_chunks=[f"{item['source_ref']} {item.get('locator', {})}" for item in evidence],
            )
        except Exception as exc:
            return self._decision(
                artifact,
                ReviewDecisionType.ABSTAIN,
                issues=(ReviewIssue("availability", f"review execution failed: {type(exc).__name__}", "high"),),
                evidence=evidence,
            )
        raw = str(getattr(result, "raw_response", ""))
        if raw == "critic_disabled" or raw.startswith("llm_error:") or float(getattr(result, "confidence", 0.0)) <= 0:
            return self._decision(
                artifact,
                ReviewDecisionType.ABSTAIN,
                issues=(ReviewIssue("availability", "critic returned an unavailable or untrusted result", "high"),),
                evidence=evidence,
            )
        mapped = tuple(
            ReviewIssue(str(item.dimension), str(item.detail), str(item.severity))
            for item in getattr(result, "issues", ())
        )
        decision_type = ReviewDecisionType.ACCEPT if bool(getattr(result, "passed", False)) else ReviewDecisionType.REWORK
        return self._decision(artifact, decision_type, issues=mapped, evidence=evidence)

    def _rule_issues(
        self,
        *,
        artifact: dict[str, Any],
        content: Any,
        evidence: list[dict[str, Any]],
        policy: dict[str, Any],
    ) -> tuple[ReviewIssue, ...]:
        issues: list[ReviewIssue] = []
        rules = policy.get("deterministic_rules") or {}
        if rules.get("require_non_empty_content", True) and (content is None or content == ""):
            issues.append(ReviewIssue("schema", "artifact content is empty", "high"))
        if rules.get("require_content_hash", True) and not artifact.get("content_hash"):
            issues.append(ReviewIssue("integrity", "artifact content hash is missing", "high"))
        if rules.get("require_owner_separation", True) and artifact.get("owner_agent_id") == self.reviewer_id:
            issues.append(ReviewIssue("independence", "artifact owner cannot review its own revision", "high"))
        if policy.get("require_evidence_for_fact_artifacts", True) and not evidence:
            provenance = artifact.get("provenance") or {}
            if not provenance.get("inference_only", False):
                issues.append(ReviewIssue("grounding", "fact-bearing artifact has no EvidenceRef", "high"))
        return tuple(issues)

    def _decision(
        self,
        artifact: dict[str, Any],
        decision: ReviewDecisionType,
        *,
        issues: tuple[ReviewIssue, ...],
        evidence: list[dict[str, Any]],
    ) -> ReviewDecision:
        decision_key = canonical_hash(
            {
                "artifact_id": artifact["artifact_id"],
                "artifact_version": artifact["artifact_version"],
                "reviewer_id": self.reviewer_id,
                "reviewer_version": self.reviewer_version,
                "policy_hash": artifact["review_policy_hash"],
            }
        )
        return ReviewDecision(
            review_id=new_coordination_id("review"),
            run_id=artifact["run_id"],
            work_item_id=artifact["work_item_id"],
            artifact_id=artifact["artifact_id"],
            artifact_version=int(artifact["artifact_version"]),
            reviewer_id=self.reviewer_id,
            reviewer_version=self.reviewer_version,
            decision_key=decision_key,
            decision=decision,
            policy_version=artifact["review_policy_version"],
            policy_hash=artifact["review_policy_hash"],
            issues=issues,
            required_changes=tuple(item.detail for item in issues),
            evidence_coverage=1.0 if evidence else 0.0,
        )


class ReviewWorker:
    def __init__(
        self,
        store: CoordinationStore,
        artifacts: ArtifactPublisher,
        reviewer: ReviewerAdapter,
        *,
        worker_id: str,
    ):
        self.store = store
        self.artifacts = artifacts
        self.reviewer = reviewer
        self.worker_id = worker_id

    async def handle_delivery(self, delivery: dict[str, Any]) -> object:
        artifact_id = str(
            delivery["payload"].get("artifact_id")
            or delivery["public_payload"].get("artifact_id")
            or delivery["aggregate_id"]
        )
        run = self.store.hitl.get_run(delivery["run_id"])
        scope = PrincipalScope(run["tenant_id"], run["user_id"])
        artifact = self.store.get_artifact_revision(artifact_id, scope=scope)
        work_item = self.store.get_work_item(artifact["work_item_id"], scope=scope)
        policy = self.store.get_review_policy_snapshot(
            version=artifact["review_policy_version"], policy_hash=artifact["review_policy_hash"]
        )
        evidence = [self.store.get_evidence(value, scope=scope) for value in artifact.get("evidence_refs", [])]
        content = self.artifacts.read(artifact["content_ref"], scope=scope)
        decision = await self.reviewer.review(
            artifact=artifact,
            work_item=work_item,
            content=content,
            evidence=evidence,
            policy=policy,
        )
        self.store.save_review_decision(
            decision,
            scope=scope,
            expected_artifact_version=int(artifact["version"]),
            expected_work_item_version=int(work_item["version"]),
            delivery_claim=(
                delivery["event_id"],
                delivery["consumer_group"],
                int(delivery["claim_epoch"]),
                int(delivery["version"]),
                self.worker_id,
            ),
        )
        REVIEW_DECISIONS.labels(
            decision=decision.decision.value,
            policy=decision.policy_version,
        ).inc()
        from agents.coordination.event_bus import ACKED_IN_HANDLER

        return ACKED_IN_HANDLER
