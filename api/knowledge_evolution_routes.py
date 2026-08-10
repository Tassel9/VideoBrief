"""Authenticated API adapter for the offline/candidate-only knowledge loop."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from core.security import Principal, require_user
from knowledge_evolution.models import EvidenceRef, ExperienceEventInput, OutcomeStatus
from knowledge_evolution.runtime import get_knowledge_evolution_service
from knowledge_evolution.service import KnowledgeEvolutionService


router = APIRouter(prefix="/knowledge-evolution", tags=["Knowledge evolution"])


class EvidenceRefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=64)
    ref: str = Field(min_length=1, max_length=1000)
    verified_level: str = Field(default="evidence_bound", max_length=64)
    observed_at: str = Field(default="", max_length=64)
    metadata: dict[str, Any] = Field(default_factory=dict)


class GitDiffEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diff_text: str = Field(min_length=1, max_length=500_000)
    source_ref: str = Field(min_length=1, max_length=1000)
    evidence: list[EvidenceRefRequest] = Field(min_length=1, max_length=32)
    reported_outcome: OutcomeStatus = OutcomeStatus.SUCCESS
    trace_id: str = Field(default="", max_length=128)
    run_id: str = Field(default="", max_length=128)
    task_id: str = Field(default="", max_length=128)
    scope_type: str = Field(default="project", max_length=32)
    scope_id: str = Field(default="docflow", min_length=1, max_length=128)
    idempotency_key: str = Field(default="", max_length=128)


class StageCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


def _service() -> KnowledgeEvolutionService:
    service = get_knowledge_evolution_service()
    if not service.ready:
        raise HTTPException(
            status_code=503,
            detail={
                "message": "knowledge evolution is disabled or degraded",
                "mode": service.mode,
                "dependencies": service.dependencies,
            },
        )
    return service


@router.post("/git-diff")
def ingest_git_diff(
    body: GitDiffEventRequest,
    principal: Principal = Depends(require_user),
    service: KnowledgeEvolutionService = Depends(_service),
) -> dict[str, Any]:
    event = ExperienceEventInput(
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        event_type="git_diff_completed",
        source_type="git_diff",
        source_ref=body.source_ref,
        payload={"diff_text_sha_only": True, "diff_chars": len(body.diff_text)},
        evidence=tuple(
            EvidenceRef(
                kind=item.kind,
                ref=item.ref,
                verified_level=item.verified_level,
                observed_at=item.observed_at,
                metadata=item.metadata,
            )
            for item in body.evidence
        ),
        trace_id=body.trace_id,
        run_id=body.run_id,
        task_id=body.task_id,
        reported_outcome=body.reported_outcome,
        idempotency_key=body.idempotency_key,
    )
    try:
        return service.process_git_diff(
            event,
            diff_text=body.diff_text,
            scope_type=body.scope_type,
            scope_id=body.scope_id,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/candidates")
def list_candidates(
    candidate_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_user),
    service: KnowledgeEvolutionService = Depends(_service),
) -> dict[str, Any]:
    return {
        "items": service.store.list_candidates(
            tenant_id=principal.tenant_id,
            status=candidate_status,
            limit=limit,
        )
    }


@router.post("/candidates/{candidate_id}/stage")
def stage_candidate(
    candidate_id: str,
    body: StageCandidateRequest,
    principal: Principal = Depends(require_user),
    service: KnowledgeEvolutionService = Depends(_service),
) -> dict[str, Any]:
    try:
        return service.stage_candidate(
            candidate_id,
            body.revision,
            tenant_id=principal.tenant_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/wiki/search")
def search_wiki(
    query: str = Query(min_length=1, max_length=1000),
    scope_type: Optional[str] = Query(default=None, max_length=32),
    scope_id: Optional[str] = Query(default=None, max_length=128),
    top_k: int = Query(default=5, ge=1, le=20),
    principal: Principal = Depends(require_user),
    service: KnowledgeEvolutionService = Depends(_service),
) -> dict[str, Any]:
    return {
        "items": service.search_wiki(
            query,
            tenant_id=principal.tenant_id,
            scope_type=scope_type,
            scope_id=scope_id,
            top_k=top_k,
        )
    }
