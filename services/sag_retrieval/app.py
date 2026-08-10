"""FastAPI application for the private DocFlow SAG boundary."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Response, status

from .auth import require_service_token
from .config import SagServiceSettings
from .protocol import SagRuntimeProtocol
from .runtime import SagRuntime
from .schemas import (
    DeleteResponse,
    IndexRequest,
    IndexResponse,
    SearchRequest,
    SearchResponse,
)
from .scope import scope_fingerprint


def create_app(
    settings: SagServiceSettings | None = None,
    runtime: SagRuntimeProtocol | None = None,
) -> FastAPI:
    selected_settings = settings or SagServiceSettings.from_env()
    selected_runtime = runtime or SagRuntime(selected_settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await selected_runtime.start()
        try:
            yield
        finally:
            await selected_runtime.close()

    app = FastAPI(title="DocFlow SAG Retrieval", version="0.1.0", lifespan=lifespan)
    app.state.settings = selected_settings
    app.state.runtime = selected_runtime

    def authenticate(authorization: str | None = Header(default=None)) -> None:
        require_service_token(selected_settings.service_token, authorization)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(response: Response) -> dict[str, Any]:
        is_ready = await selected_runtime.ready()
        if not is_ready:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"ready": is_ready, "config": selected_settings.public_dict()}

    @app.post(
        "/internal/v1/search",
        response_model=SearchResponse,
        dependencies=[Depends(authenticate)],
    )
    async def search(
        request: SearchRequest,
        scope_header: str = Header(default="", alias="X-DocFlow-Scope-Fingerprint"),
    ) -> SearchResponse:
        fingerprint = scope_fingerprint(request.scope)
        if not scope_header or scope_header != fingerprint:
            raise HTTPException(status_code=400, detail="scope fingerprint mismatch")
        strategy = request.strategy
        if strategy == "auto":
            strategy = selected_settings.default_strategy
        results = await selected_runtime.search(request)
        return SearchResponse(results=results, strategy=strategy, scope_fingerprint=fingerprint)

    @app.post(
        "/internal/v1/index/chunks",
        response_model=IndexResponse,
        dependencies=[Depends(authenticate)],
    )
    async def index_chunks(request: IndexRequest) -> IndexResponse:
        result = await selected_runtime.index_document(request)
        return IndexResponse(**result)

    @app.delete(
        "/internal/v1/documents/{tenant_id}/{doc_id}",
        response_model=DeleteResponse,
        dependencies=[Depends(authenticate)],
    )
    async def delete_document(tenant_id: str, doc_id: str) -> DeleteResponse:
        deleted = await selected_runtime.delete_document(tenant_id, doc_id)
        return DeleteResponse(tenant_id=tenant_id, doc_id=doc_id, deleted=deleted)

    return app


def app_factory() -> FastAPI:
    """Uvicorn factory; environment validation happens at process startup."""
    return create_app()
