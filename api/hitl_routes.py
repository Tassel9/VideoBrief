"""Unified asynchronous HITL HTTP surface."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.runtime import get_hitl_service, unified_api_enabled
from agents.hitl.types import (
    AuthorizationError,
    DecisionConflictError,
    HITLError,
    HumanDecisionType,
    InvalidTransitionError,
    NotFoundError,
    VersionConflictError,
)
from core.security import Principal, require_admin, require_user

router = APIRouter(tags=["Human-in-the-loop"])
logger = logging.getLogger(__name__)

CoordinationResumeHandler = Callable[[str, str, str], Awaitable[Any]]
_coordination_resume_handler: CoordinationResumeHandler | None = None
_coordination_resume_tasks: set[asyncio.Task[Any]] = set()


def set_coordination_resume_handler(handler: CoordinationResumeHandler | None) -> None:
    global _coordination_resume_handler
    _coordination_resume_handler = handler


def _schedule_coordination_resume(run_id: str, tenant_id: str, user_id: str) -> bool:
    if _coordination_resume_handler is None:
        return False
    task = asyncio.create_task(
        _coordination_resume_handler(run_id, tenant_id, user_id),
        name=f"coordination-resume-{run_id}",
    )
    _coordination_resume_tasks.add(task)

    def completed(value: asyncio.Task[Any]) -> None:
        _coordination_resume_tasks.discard(value)
        if value.cancelled():
            return
        error = value.exception()
        if error is not None:
            logger.error(
                "coordination resume failed for %s",
                run_id,
                exc_info=(type(error), error, error.__traceback__),
            )

    task.add_done_callback(completed)
    return True


def _cursor_key() -> bytes:
    value = os.getenv("HITL_CURSOR_SIGNING_KEY", "").strip() or os.getenv(
        "DOCFLOW_DATA_ENCRYPTION_KEY", ""
    ).strip()
    if not value:
        value = "docflow-development-cursor-key"
    return hashlib.sha256(value.encode("utf-8")).digest()


def _encode_cursor(gate: dict[str, Any], filters: dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "created_at": gate["created_at"],
            "gate_id": gate["gate_id"],
            "filters": filters,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.new(_cursor_key(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload + signature).decode("ascii").rstrip("=")


def _decode_cursor(token: str, filters: dict[str, Any]) -> str:
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded)
        payload, signature = raw[:-32], raw[-32:]
        expected = hmac.new(_cursor_key(), payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature mismatch")
        value = json.loads(payload)
        if value.get("filters") != filters:
            raise ValueError("cursor filter mismatch")
        return f"{value['created_at']}\n{value['gate_id']}"
    except Exception as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CURSOR", "message": str(exc)}) from exc


class DecideGateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_checkpoint_version: int = Field(ge=1)
    decision_id: str = Field(min_length=12, max_length=128)
    decision: HumanDecisionType
    reason_code: str = Field(default="", max_length=128)
    reason_text: str = Field(default="", max_length=4000)
    resolution_code: str = Field(default="", max_length=128)
    edited_payload: Optional[dict[str, Any]] = None
    expected_subject_version: Optional[str] = None
    expected_subject_hash: Optional[str] = None

    @model_validator(mode="after")
    def validate_decision_payload(self):
        if self.decision in {
            HumanDecisionType.REJECT,
            HumanDecisionType.MODIFY,
            HumanDecisionType.REPLAN,
        } and (not self.reason_code or not self.reason_text):
            raise ValueError("reject, modify and replan require reason_code and reason_text")
        if self.decision == HumanDecisionType.MODIFY and self.edited_payload is None:
            raise ValueError("modify requires edited_payload")
        if self.decision != HumanDecisionType.MODIFY and self.edited_payload is not None:
            raise ValueError("edited_payload is only valid for modify")
        return self


class RevokeGateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revocation_id: str = Field(min_length=12, max_length=128)
    expected_checkpoint_version: int = Field(ge=1)
    reason_code: str = Field(min_length=1, max_length=128)
    reason_text: str = Field(default="", max_length=4000)


class RunControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control_request_id: str = Field(min_length=12, max_length=128)
    expected_run_version: int = Field(ge=1)
    reason_code: str = Field(default="", max_length=128)
    reason_text: str = Field(default="", max_length=4000)


def _service():
    if not unified_api_enabled():
        raise HTTPException(status_code=503, detail="HITL unified API is disabled")
    service = get_hitl_service(force=True)
    if service is None:
        raise HTTPException(status_code=503, detail="HITL service is unavailable")
    return service


def _reviewer(principal: Principal) -> ReviewerPrincipal:
    return ReviewerPrincipal.from_principal(principal)


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from exc
    if isinstance(exc, AuthorizationError):
        raise HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)}) from exc
    if isinstance(exc, (VersionConflictError, DecisionConflictError, InvalidTransitionError)):
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from exc
    if isinstance(exc, HITLError):
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    raise exc


@router.get("/human-gates")
async def list_human_gates(
    gate_status: Optional[str] = Query(default="pending", alias="status"),
    run_id: Optional[str] = None,
    task_id: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_user),
):
    try:
        filters = {
            "tenant_id": principal.tenant_id,
            "status": gate_status,
            "run_id": run_id,
            "task_id": task_id,
        }
        gates = _service().list_gates(
            _reviewer(principal),
            status=gate_status,
            run_id=run_id,
            task_id=task_id,
            cursor=_decode_cursor(cursor, filters) if cursor else None,
            limit=limit,
        )
        return {
            "items": gates,
            "next_cursor": _encode_cursor(gates[-1], filters) if len(gates) == limit else None,
        }
    except Exception as exc:
        _raise_http(exc)


@router.get("/human-gates/{gate_id}")
async def get_human_gate(gate_id: str, principal: Principal = Depends(require_user)):
    try:
        return _service().get_gate(gate_id, _reviewer(principal))
    except Exception as exc:
        _raise_http(exc)


@router.post("/human-gates/{gate_id}/decide", status_code=status.HTTP_202_ACCEPTED)
async def decide_human_gate(
    gate_id: str,
    body: DecideGateRequest,
    principal: Principal = Depends(require_user),
):
    try:
        gate = _service().decide(
            gate_id,
            _reviewer(principal),
            expected_checkpoint_version=body.expected_checkpoint_version,
            decision_id=body.decision_id,
            decision=body.decision,
            reason_code=body.reason_code,
            reason_text=body.reason_text,
            resolution_code=body.resolution_code,
            edited_payload=body.edited_payload,
            expected_subject_version=body.expected_subject_version,
            expected_subject_hash=body.expected_subject_hash,
        )
        final_stage = gate["review_stage"] >= gate["review_stage_count"]
        coordination_scheduled = False
        if final_stage and gate["gate_type"] == "collaboration_review":
            from agents.coordination.hitl import CoordinationGateService
            from agents.coordination.sqlite_store import CoordinationStore
            from agents.coordination.types import PrincipalScope

            scope = PrincipalScope(gate["tenant_id"], gate["user_id"])
            CoordinationGateService(CoordinationStore()).materialize_resolution(
                gate_id,
                scope=scope,
                principal=_reviewer(principal),
            )
            coordination_scheduled = _schedule_coordination_resume(
                gate["run_id"], gate["tenant_id"], gate["user_id"]
            )
        return {
            "gate": gate,
            "resume_status": (
                "scheduled"
                if final_stage and (gate["gate_type"] != "collaboration_review" or coordination_scheduled)
                else "materialized_no_worker"
                if final_stage
                else "awaiting_next_review"
            ),
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/human-gates/{gate_id}/revoke", status_code=status.HTTP_202_ACCEPTED)
async def revoke_human_gate(
    gate_id: str,
    body: RevokeGateRequest,
    principal: Principal = Depends(require_admin),
):
    try:
        gate = _service().revoke(
            gate_id,
            _reviewer(principal),
            revocation_id=body.revocation_id,
            expected_checkpoint_version=body.expected_checkpoint_version,
            reason_code=body.reason_code,
            reason_text=body.reason_text,
        )
        return {"gate": gate, "resume_status": "not_scheduled"}
    except Exception as exc:
        _raise_http(exc)


def _run_view(run: dict[str, Any], pending_gates: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "run_id": run["run_id"],
        "request_id": run["request_id"],
        "task_id": run.get("task_id"),
        "status": run["status"],
        "run_version": run["run_version"],
        "lease_epoch": run["lease_epoch"],
        "pending_gates": [gate["gate_id"] for gate in pending_gates],
        "result": run.get("result"),
        "result_ref": run.get("result_ref"),
        "error": run.get("error"),
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
        "completed_at": run.get("completed_at"),
    }


@router.get("/agent-runs/{run_id}")
async def get_agent_run(run_id: str, response: Response, principal: Principal = Depends(require_user)):
    try:
        service = _service()
        run = service.store.get_run(run_id, tenant_id=principal.tenant_id)
        if run["user_id"] != principal.user_id and not principal.is_admin:
            raise AuthorizationError("run is not visible to this principal")
        pending = service.store.list_gates(
            tenant_id=principal.tenant_id, status="pending", run_id=run_id, limit=500
        )
        response.headers["ETag"] = f'W/"run-{run["run_version"]}"'
        return _run_view(run, pending)
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/artifacts/{artifact_id}")
async def get_agent_run_artifact(
    run_id: str,
    artifact_id: str,
    principal: Principal = Depends(require_user),
):
    try:
        service = _service()
        run = service.store.get_run(run_id, tenant_id=principal.tenant_id)
        if run["user_id"] != principal.user_id and not principal.is_admin:
            raise AuthorizationError("run artifact is not visible to this principal")
        from agents.hitl.artifact_store import HITLArtifactStore

        artifact = service.store.get_artifact(artifact_id, tenant_id=principal.tenant_id)
        if artifact["run_id"] != run_id:
            raise AuthorizationError("artifact/run binding mismatch")
        value = HITLArtifactStore(service.store).get_json(
            f"artifact:{artifact_id}",
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            is_admin=principal.is_admin,
        )
        return {"artifact_id": artifact_id, "run_id": run_id, "value": value}
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/events")
async def get_agent_run_events(
    run_id: str,
    stream: bool = True,
    last_event_id_header: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    after_seq: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_user),
):
    service = _service()
    try:
        run = service.store.get_run(run_id, tenant_id=principal.tenant_id)
        if run["user_id"] != principal.user_id and not principal.is_admin:
            raise AuthorizationError("run is not visible to this principal")
        cursor = max(after_seq, int(last_event_id_header or 0))
        if not stream:
            return {
                "items": service.store.list_events(
                    run_id=run_id, tenant_id=principal.tenant_id, after_seq=cursor
                )
            }
    except Exception as exc:
        _raise_http(exc)

    async def event_stream():
        cursor = max(after_seq, int(last_event_id_header or 0))
        idle_ticks = 0
        while True:
            events = service.store.list_events(
                run_id=run_id, tenant_id=principal.tenant_id, after_seq=cursor
            )
            for event in events:
                cursor = event["event_seq"]
                payload = event.get("public_payload", {})
                yield (
                    f"id: {cursor}\n"
                    f"event: {event['event_type']}\n"
                    f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
                )
            current = service.store.get_run(run_id, tenant_id=principal.tenant_id)
            if current["status"] in {"succeeded", "failed", "cancelled"} and not events:
                break
            if not events:
                idle_ticks += 1
                if idle_ticks % 15 == 0:
                    yield ": keep-alive\n\n"
            else:
                idle_ticks = 0
            await asyncio.sleep(1)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _control_run(command: str, run_id: str, body: RunControlRequest, principal: Principal):
    try:
        service = _service()
        run = service.store.get_run(run_id, tenant_id=principal.tenant_id)
        if run["user_id"] != principal.user_id and not principal.is_admin:
            raise AuthorizationError("run control is forbidden")
        result = service.store.control_run(
            control_request_id=body.control_request_id,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            command=command,
            expected_run_version=body.expected_run_version,
            requested_by=principal.user_id,
            reason_code=body.reason_code,
            reason_text=body.reason_text,
        )
        return {"run_id": run_id, "status": result["status"], "run_version": result["run_version"]}
    except Exception as exc:
        _raise_http(exc)


@router.post("/agent-runs/{run_id}/pause", status_code=status.HTTP_202_ACCEPTED)
async def pause_agent_run(run_id: str, body: RunControlRequest, principal: Principal = Depends(require_user)):
    return await _control_run("pause", run_id, body, principal)


@router.post("/agent-runs/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_agent_run(run_id: str, body: RunControlRequest, principal: Principal = Depends(require_user)):
    return await _control_run("resume", run_id, body, principal)


@router.post("/agent-runs/{run_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_agent_run(run_id: str, body: RunControlRequest, principal: Principal = Depends(require_user)):
    return await _control_run("cancel", run_id, body, principal)
