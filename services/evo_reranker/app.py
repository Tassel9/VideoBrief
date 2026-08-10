"""FastAPI contract for the independently deployed EvoEmbedding service."""
from __future__ import annotations

import asyncio
import hmac
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.evo_reranker import EVO_SCHEMA_VERSION, _estimate_tokens
from services.evo_reranker.backend import EvoBackend, build_backend


class SegmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    segment_id: str = Field(min_length=1, max_length=256)
    order: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=6000)


class GroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stream_id: str = Field(min_length=1, max_length=512)
    segments: List[SegmentInput] = Field(min_length=1, max_length=64)
    candidate_ids: List[str] = Field(min_length=1, max_length=32)
    truncated: bool = False

    @model_validator(mode="after")
    def validate_group(self) -> "GroupInput":
        segment_ids = [segment.segment_id for segment in self.segments]
        if len(segment_ids) != len(set(segment_ids)):
            raise ValueError("segment ids must be unique within a group")
        if len(self.candidate_ids) != len(set(self.candidate_ids)):
            raise ValueError("candidate ids must be unique within a group")
        if not set(self.candidate_ids).issubset(segment_ids):
            raise ValueError("candidate ids must reference group segments")
        orders = [segment.order for segment in self.segments]
        if orders != sorted(orders) or len(orders) != len(set(orders)):
            raise ValueError("segment order must be strictly increasing")
        return self


class RerankRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    schema_version: str
    request_id: str = Field(min_length=1, max_length=128)
    surface: str
    query: str = Field(min_length=1, max_length=12000)
    groups: List[GroupInput] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_request(self) -> "RerankRequest":
        if self.schema_version != EVO_SCHEMA_VERSION:
            raise ValueError("unsupported schema version")
        if self.surface not in {"document", "agent_memory"}:
            raise ValueError("surface must be document or agent_memory")
        candidates = [candidate for group in self.groups for candidate in group.candidate_ids]
        segment_ids = [segment.segment_id for group in self.groups for segment in group.segments]
        if len(candidates) > 32:
            raise ValueError("request has more than 32 candidates")
        if len(candidates) != len(set(candidates)):
            raise ValueError("candidate ids must be unique across groups")
        if len(segment_ids) != len(set(segment_ids)):
            raise ValueError("segment ids must be unique across groups")
        total_tokens = _estimate_tokens(self.query) + sum(
            _estimate_tokens(segment.text)
            for group in self.groups
            for segment in group.segments
        )
        if total_tokens > 12000:
            raise ValueError("request exceeds the 12000 token budget")
        return self


def create_app(backend: Optional[EvoBackend] = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.backend = backend or build_backend()
        app.state.model_lock = asyncio.Lock()
        yield

    app = FastAPI(
        title="DocFlow EvoEmbedding Reranker",
        version=EVO_SCHEMA_VERSION,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    def authorize(authorization: Optional[str] = Header(default=None)) -> None:
        expected = os.getenv("EVO_SERVICE_TOKEN", "").strip()
        if not expected:
            if os.getenv("EVO_ALLOW_UNAUTHENTICATED", "0").strip().lower() in {"1", "true", "yes"}:
                return
            raise HTTPException(status_code=503, detail="service token is not configured")
        prefix = "Bearer "
        supplied = authorization[len(prefix):] if authorization and authorization.startswith(prefix) else ""
        if not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail="invalid service token")

    @app.get("/healthz")
    async def healthz(_: None = Depends(authorize)) -> Dict[str, Any]:
        active = app.state.backend
        return {
            "status": "ok",
            "schema_version": EVO_SCHEMA_VERSION,
            "model_id": active.model_id,
            "model_revision": active.model_revision,
            "model_sha256": active.model_sha256,
            "tokenizer_id": active.tokenizer_id,
            "tokenizer_revision": active.tokenizer_revision,
            "upstream_revision": active.upstream_revision,
            "max_groups": 4,
            "max_segments_per_group": 64,
            "max_total_tokens": 12000,
            "max_candidates": 32,
        }

    @app.post("/v1/rerank")
    async def rerank(body: RerankRequest, _: None = Depends(authorize)) -> Dict[str, Any]:
        started = time.monotonic()
        active = app.state.backend
        results: List[Dict[str, object]] = []
        async with app.state.model_lock:
            for group in body.groups:
                rows = await asyncio.to_thread(
                    active.score_group,
                    query=body.query,
                    segment_ids=[segment.segment_id for segment in group.segments],
                    texts=[segment.text for segment in group.segments],
                    candidate_ids=group.candidate_ids,
                )
                for row in rows:
                    results.append({**row, "stream_id": group.stream_id})
        return {
            "schema_version": EVO_SCHEMA_VERSION,
            "request_id": body.request_id,
            "model_id": active.model_id,
            "model_revision": active.model_revision,
            "model_sha256": active.model_sha256,
            "tokenizer_id": active.tokenizer_id,
            "tokenizer_revision": active.tokenizer_revision,
            "upstream_revision": active.upstream_revision,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "truncated": any(group.truncated for group in body.groups),
            "results": results,
        }

    return app


app = create_app()
