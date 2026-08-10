"""Principal-bound EvidenceBoard inspection, control and public event stream."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.coordination.errors import (
    CoordinationAuthorizationError,
    CoordinationError,
    CoordinationNotFoundError,
    CoordinationVersionConflictError,
)
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import PrincipalScope
from agents.hitl.runtime import get_hitl_service
from core.security import Principal, require_user

router = APIRouter(tags=["EvidenceBoard"])


class CoordinationControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(pattern="^cancel$")
    expected_run_version: int = Field(ge=1)
    reason: str = Field(default="", max_length=1000)


def _store() -> CoordinationStore:
    return CoordinationStore()


def _scope(principal: Principal) -> PrincipalScope:
    return PrincipalScope(
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        is_admin=principal.is_admin,
    )


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, CoordinationNotFoundError):
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": "run not found"}) from exc
    if isinstance(exc, CoordinationAuthorizationError):
        raise HTTPException(status_code=404, detail={"code": "COORDINATION_NOT_FOUND", "message": "run not found"}) from exc
    if isinstance(exc, CoordinationVersionConflictError):
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from exc
    if isinstance(exc, CoordinationError):
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    raise exc


def _cursor_key() -> bytes:
    secret = os.getenv("HITL_CURSOR_SIGNING_KEY", "").strip() or os.getenv(
        "DOCFLOW_DATA_ENCRYPTION_KEY", ""
    ).strip()
    return hashlib.sha256((secret or "docflow-development-cursor-key").encode()).digest()


def _encode_cursor(*, principal: Principal, run_id: str, event_seq: int) -> str:
    payload = json.dumps(
        {
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
            "run_id": run_id,
            "event_seq": event_seq,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    signature = hmac.new(_cursor_key(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload + signature).decode().rstrip("=")


def _decode_cursor(token: str, *, principal: Principal, run_id: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        payload, signature = raw[:-32], raw[-32:]
        if not hmac.compare_digest(signature, hmac.new(_cursor_key(), payload, hashlib.sha256).digest()):
            raise ValueError("signature mismatch")
        decoded = json.loads(payload)
        if set(decoded) != {"tenant_id", "user_id", "run_id", "event_seq"}:
            raise ValueError("cursor shape mismatch")
        if (
            decoded["tenant_id"] != principal.tenant_id
            or decoded["user_id"] != principal.user_id
            or decoded["run_id"] != run_id
        ):
            raise ValueError("cursor principal or run mismatch")
        return max(int(decoded["event_seq"]), 0)
    except Exception as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CURSOR", "message": str(exc)}) from exc


def _public_artifact(row: dict[str, Any]) -> dict[str, Any]:
    denied = {
        "storage_key",
        "content_ref",
        "storage_artifact_id",
        "encryption_key_id",
        "provenance_json",
    }
    return {key: value for key, value in row.items() if key not in denied}


def _public_event(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": row["event_id"],
        "run_id": row["run_id"],
        "event_seq": row["event_seq"],
        "event_type": row["event_type"],
        "public_payload": row.get("public_payload", {}),
        "created_at": row["created_at"],
    }


def _event_rows(
    run_id: str,
    *,
    principal: Principal,
    after_seq: int,
) -> list[dict[str, Any]]:
    """Read the shared Run event log for legacy HITL or EvidenceBoard Runs."""

    hitl = get_hitl_service()
    if hitl is not None:
        try:
            run = hitl.store.get_run(run_id, tenant_id=principal.tenant_id)
            if run["user_id"] != principal.user_id and not principal.is_admin:
                raise CoordinationAuthorizationError("run is not visible to this principal")
            return hitl.store.list_events(
                run_id=run_id,
                tenant_id=principal.tenant_id,
                after_seq=after_seq,
            )
        except CoordinationAuthorizationError:
            raise
        except Exception:
            pass
    store = _store()
    scope = _scope(principal)
    store.get_run(run_id, scope=scope)
    return store.list_events(run_id, scope=scope, after_seq=after_seq)


@router.get("/agent-runs/{run_id}/board")
async def get_board(run_id: str, principal: Principal = Depends(require_user)):
    try:
        board = _store().get_board_snapshot(run_id, scope=_scope(principal))
        board["artifacts"] = [_public_artifact(value) for value in board["artifacts"]]
        board["evidence"] = [
            {
                "evidence_id": value["evidence_id"],
                "source_type": value["source_type"],
                "trust_level": value["trust_level"],
                "captured_at": value["captured_at"],
            }
            for value in board.get("evidence", ())
        ]
        return board
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/work-items")
async def get_work_items(
    run_id: str,
    limit: int = Query(default=500, ge=1, le=1000),
    principal: Principal = Depends(require_user),
):
    try:
        return {"items": _store().list_work_items(run_id, scope=_scope(principal), limit=limit)}
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/artifacts")
async def get_artifacts(run_id: str, principal: Principal = Depends(require_user)):
    try:
        rows = _store().list_artifact_revisions(run_id, scope=_scope(principal))
        return {"items": [_public_artifact(value) for value in rows]}
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/reviews")
async def get_reviews(run_id: str, principal: Principal = Depends(require_user)):
    try:
        return {"items": _store().list_review_decisions(run_id, scope=_scope(principal))}
    except Exception as exc:
        _raise_http(exc)


@router.get("/agent-runs/{run_id}/events")
async def get_events(
    run_id: str,
    cursor: str | None = None,
    stream: bool = False,
    accept: str = Header(default=""),
    principal: Principal = Depends(require_user),
):
    start = _decode_cursor(cursor, principal=principal, run_id=run_id) if cursor else 0
    try:
        _event_rows(run_id, principal=principal, after_seq=start)
    except Exception as exc:
        _raise_http(exc)
    if stream or "text/event-stream" in accept:
        async def generate():
            after = start
            idle = 0
            while idle < 60:
                events = _event_rows(run_id, principal=principal, after_seq=after)
                if events:
                    idle = 0
                    for row in events:
                        after = int(row["event_seq"])
                        payload = {
                            **_public_event(row),
                            "cursor": _encode_cursor(
                                principal=principal, run_id=run_id, event_seq=after
                            ),
                        }
                        yield f"id: {after}\nevent: {row['event_type']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                else:
                    idle += 1
                    yield ": keepalive\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(generate(), media_type="text/event-stream")
    rows = _event_rows(run_id, principal=principal, after_seq=start)
    last = int(rows[-1]["event_seq"]) if rows else start
    return {
        "items": [_public_event(row) for row in rows],
        "next_cursor": _encode_cursor(principal=principal, run_id=run_id, event_seq=last),
    }


@router.post("/agent-runs/{run_id}/control")
async def control_run(
    run_id: str,
    body: CoordinationControlRequest,
    principal: Principal = Depends(require_user),
):
    try:
        return _store().cancel_run(
            run_id,
            scope=_scope(principal),
            expected_run_version=body.expected_run_version,
            actor_id=principal.user_id,
        )
    except Exception as exc:
        _raise_http(exc)
