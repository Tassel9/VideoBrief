"""Application service orchestrating the governed knowledge loop."""

from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

from knowledge_evolution.checker import WikiChecker
from knowledge_evolution.evaluator import PairedKnowledgeEvaluator, SearchFn
from knowledge_evolution.extractor import GitDiffKnowledgeExtractor, OutcomeResolver
from knowledge_evolution.models import ExperienceEventInput, KnowledgeEvalCase
from knowledge_evolution.store import KnowledgeEvolutionStore


class KnowledgeEvolutionService:
    MODES = {"disabled", "candidate_only", "demo"}

    def __init__(
        self,
        store: KnowledgeEvolutionStore | None = None,
        *,
        mode: str | None = None,
    ):
        self.store = store or KnowledgeEvolutionStore()
        self.mode = (
            mode
            or os.getenv("AGENT_EVOLUTION_MODE", "").strip()
            or os.getenv("KNOWLEDGE_EVOLUTION_MODE", "disabled").strip()
        ).lower()
        if self.mode not in self.MODES:
            raise ValueError("AGENT_EVOLUTION_MODE must be disabled, candidate_only or demo")
        self.dependencies = {
            "event_collection": self._env_enabled(
                "AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED", default=True
            ),
            "candidate_store": self._env_enabled(
                "AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED", default=True
            ),
            "validation_to_staged": self._env_enabled(
                "AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED", default=True
            ),
        }
        self.outcome_resolver = OutcomeResolver()
        self.extractor = GitDiffKnowledgeExtractor()
        self.checker = WikiChecker(self.store)
        self.evaluator = PairedKnowledgeEvaluator(self.store)

    @staticmethod
    def _env_enabled(name: str, *, default: bool) -> bool:
        raw = os.getenv(name)
        if raw is None:
            return default
        return raw.strip().lower() in {"1", "true", "yes", "on"}

    @property
    def ready(self) -> bool:
        return self.mode != "disabled" and all(self.dependencies.values())

    def _require_ready(self) -> None:
        if self.mode == "disabled":
            raise RuntimeError("knowledge evolution is disabled")
        missing = [name for name, enabled in self.dependencies.items() if not enabled]
        if missing:
            raise RuntimeError(
                "knowledge evolution dependencies are disabled: " + ", ".join(missing)
            )

    def process_git_diff(
        self,
        value: ExperienceEventInput,
        *,
        diff_text: str,
        scope_type: str = "project",
        scope_id: str = "docflow",
    ) -> dict[str, Any]:
        self._require_ready()
        event = self.store.append_event(value)
        resolved = self.outcome_resolver.resolve(event)
        event = self.store.resolve_event(
            str(event["event_id"]),
            outcome=resolved["outcome"],
            outcome_confidence=float(resolved["outcome_confidence"]),
            knowledge_confidence=float(resolved["knowledge_confidence"]),
        )
        drafts = self.extractor.extract(
            diff_text=diff_text,
            event=event,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        candidates: list[dict[str, Any]] = []
        for draft in drafts:
            candidate = self.store.create_candidate(
                tenant_id=value.tenant_id,
                user_id=value.user_id,
                source_event_id=str(event["event_id"]),
                draft=draft,
            )
            report = self.checker.validate(
                str(candidate["candidate_id"]), revision=int(candidate["revision"])
            )
            candidates.append(
                {
                    "candidate": self.store.get_candidate(
                        str(candidate["candidate_id"]), revision=int(candidate["revision"])
                    ),
                    "validation": report.to_dict(),
                }
            )
        return {
            "mode": self.mode,
            "event": event,
            "resolution": resolved,
            "candidates": candidates,
        }

    def stage_candidate(self, candidate_id: str, revision: int, *, tenant_id: str) -> dict[str, Any]:
        self._require_ready()
        candidate = self.store.get_candidate(candidate_id, revision=revision, tenant_id=tenant_id)
        return self.store.stage_candidate(str(candidate["candidate_id"]), int(candidate["revision"]))

    def rollback_page(
        self,
        page_id: str,
        *,
        reason: str,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        return self.store.rollback_wiki_page(
            page_id,
            reason=reason,
            expected_revision=expected_revision,
        )

    def search_wiki(
        self,
        query: str,
        *,
        tenant_id: str,
        scope_type: str | None = None,
        scope_id: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        self._require_ready()
        return self.store.search_wiki(
            query,
            tenant_id=tenant_id,
            scope_type=scope_type,
            scope_id=scope_id,
            top_k=top_k,
        )

    def run_paired_eval(
        self,
        *,
        tenant_id: str,
        candidate_id: str,
        candidate_revision: int,
        cases: Sequence[KnowledgeEvalCase],
        baseline_search: SearchFn,
        candidate_search: SearchFn,
    ) -> dict[str, Any]:
        self._require_ready()
        report = self.evaluator.run(
            tenant_id=tenant_id,
            candidate_id=candidate_id,
            candidate_revision=candidate_revision,
            cases=cases,
            baseline_search=baseline_search,
            candidate_search=candidate_search,
        )
        if report["decision"] == "rollback":
            rolled_back = []
            for revision in self.store.list_wiki_revisions_for_candidate(
                candidate_id,
                candidate_revision,
                release_status="staged",
            ):
                self.rollback_page(
                    str(revision["page_id"]),
                    reason=",".join(report["reason_codes"]) or "paired_eval_regression",
                    expected_revision=int(revision["revision"]),
                )
                rolled_back.append(str(revision["page_id"]))
            report["applied_action"] = "rollback"
            report["affected_page_ids"] = rolled_back
        else:
            report["applied_action"] = "keep_staged"
            report["affected_page_ids"] = []
        return report
