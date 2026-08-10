"""Scoped SAG retrieval client used by the DocFlow document RAG path.

The public ``zleap-sag`` engine scopes searches by ``source_config_id``.  DocFlow
has a stricter contract: the authenticated tenant scope is narrowed further by
the documents and media linked to the current conversation.  This module keeps
that contract explicit at the process boundary and rejects any result that is
not inside the server-derived scope.

The client is deliberately transport-only.  Parsing, evidence hydration,
reranking, refusal and citation rendering remain owned by DocFlow.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence
from urllib.parse import quote

import httpx


SAG_RAG_MODES = {"disabled", "shadow", "enforce"}
SAG_STRATEGIES = {"auto", "vector", "multi"}


class SagRetrievalError(RuntimeError):
    """Base error for a SAG retrieval request."""


class SagScopeViolation(SagRetrievalError):
    """Raised when SAG returns evidence outside the authorized DocFlow scope."""


def _clean_ids(values: Optional[Iterable[Any]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value).strip() for value in (values or ()) if str(value).strip()))


@dataclass(frozen=True)
class SagRetrievalScope:
    """Server-derived authorization scope passed to every SAG retrieval stage."""

    tenant_id: str
    user_id: str = ""
    conv_id: str = ""
    explicit_doc_id: str = ""
    allowed_doc_ids: tuple[str, ...] = ()
    allowed_media_ids: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        *,
        tenant_id: Optional[str],
        user_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        explicit_doc_id: Optional[str] = None,
        allowed_doc_ids: Optional[Iterable[Any]] = None,
        allowed_media_ids: Optional[Iterable[Any]] = None,
    ) -> "SagRetrievalScope":
        clean_tenant = str(tenant_id or "").strip()
        if not clean_tenant:
            raise SagScopeViolation("tenant_id is required for SAG retrieval")
        clean_doc = str(explicit_doc_id or "").strip()
        docs = _clean_ids(allowed_doc_ids)
        if clean_doc:
            docs = (clean_doc,)
        return cls(
            tenant_id=clean_tenant,
            user_id=str(user_id or "").strip(),
            conv_id=str(conv_id or "").strip(),
            explicit_doc_id=clean_doc,
            allowed_doc_ids=docs,
            allowed_media_ids=_clean_ids(allowed_media_ids),
        )

    @property
    def is_conversation_empty(self) -> bool:
        return bool(self.conv_id and not self.allowed_doc_ids and not self.allowed_media_ids)

    def to_payload(self) -> Dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "conv_id": self.conv_id,
            "explicit_doc_id": self.explicit_doc_id,
            "allowed_doc_ids": list(self.allowed_doc_ids),
            "allowed_media_ids": list(self.allowed_media_ids),
        }

    def fingerprint(self) -> str:
        material = "\x1f".join(
            (
                self.tenant_id,
                self.user_id,
                self.conv_id,
                self.explicit_doc_id,
                *self.allowed_doc_ids,
                "\x1e",
                *self.allowed_media_ids,
            )
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    def allows_metadata(self, metadata: Mapping[str, Any]) -> bool:
        tenant_id = str(metadata.get("tenant_id") or "").strip()
        if tenant_id != self.tenant_id:
            return False
        user_id = str(metadata.get("user_id") or "").strip()
        if self.user_id and user_id != self.user_id:
            return False

        doc_id = str(metadata.get("doc_id") or metadata.get("source_doc_id") or "").strip()
        media_id = str(metadata.get("media_id") or "").strip()
        if self.explicit_doc_id and doc_id != self.explicit_doc_id:
            return False
        if self.allowed_doc_ids or self.allowed_media_ids:
            if doc_id and doc_id in self.allowed_doc_ids:
                return True
            if media_id and media_id in self.allowed_media_ids:
                return True
            return False
        return True


@dataclass(frozen=True)
class SagRetrievalConfig:
    mode: str = "disabled"
    base_url: str = ""
    service_token: str = ""
    timeout_seconds: float = 12.0
    default_strategy: str = "auto"
    fallback_to_legacy: bool = True

    @classmethod
    def from_env(cls) -> "SagRetrievalConfig":
        mode = os.getenv("SAG_RAG_MODE", "disabled").strip().lower()
        strategy = os.getenv("SAG_RAG_STRATEGY", "auto").strip().lower()
        if mode not in SAG_RAG_MODES:
            raise ValueError("SAG_RAG_MODE must be disabled, shadow or enforce")
        if strategy not in SAG_STRATEGIES:
            raise ValueError("SAG_RAG_STRATEGY must be auto, vector or multi")
        base_url = os.getenv("SAG_RAG_URL", "").strip().rstrip("/")
        if mode != "disabled" and not base_url:
            raise ValueError("SAG_RAG_URL is required when SAG_RAG_MODE is enabled")
        timeout = float(os.getenv("SAG_RAG_TIMEOUT_SECONDS", "12"))
        if timeout <= 0:
            raise ValueError("SAG_RAG_TIMEOUT_SECONDS must be positive")
        return cls(
            mode=mode,
            base_url=base_url,
            service_token=os.getenv("SAG_RAG_SERVICE_TOKEN", "").strip(),
            timeout_seconds=timeout,
            default_strategy=strategy,
            fallback_to_legacy=os.getenv("SAG_RAG_FALLBACK_TO_LEGACY", "1").strip().lower()
            not in {"0", "false", "no", "off"},
        )

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "base_url_configured": bool(self.base_url),
            "service_token_configured": bool(self.service_token),
            "timeout_seconds": self.timeout_seconds,
            "default_strategy": self.default_strategy,
            "fallback_to_legacy": self.fallback_to_legacy,
        }


class SagRetrievalClient:
    """HTTP client for the isolated SAG retrieval service."""

    def __init__(
        self,
        config: SagRetrievalConfig,
        *,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.config = config
        self._client = client

    @classmethod
    def from_env(cls) -> "SagRetrievalClient":
        return cls(SagRetrievalConfig.from_env())

    async def search(
        self,
        *,
        query: str,
        scope: SagRetrievalScope,
        top_k: int,
        strategy: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if self.config.mode == "disabled":
            raise SagRetrievalError("SAG retrieval is disabled")
        if scope.is_conversation_empty:
            return []
        clean_query = str(query or "").strip()
        if not clean_query:
            return []
        selected_strategy = str(strategy or self.config.default_strategy).strip().lower()
        if selected_strategy not in SAG_STRATEGIES:
            raise SagRetrievalError(f"unsupported SAG strategy: {selected_strategy}")

        payload = {
            "query": clean_query,
            "top_k": max(1, int(top_k)),
            "strategy": selected_strategy,
            "scope": scope.to_payload(),
        }
        headers = {"X-DocFlow-Scope-Fingerprint": scope.fingerprint()}
        if self.config.service_token:
            headers["Authorization"] = f"Bearer {self.config.service_token}"

        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.config.timeout_seconds)
        try:
            response = await client.post(
                f"{self.config.base_url}/internal/v1/search",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise SagRetrievalError(f"SAG request failed: {type(exc).__name__}") from exc
        finally:
            if owns_client:
                await client.aclose()

        raw_items: Sequence[Any]
        if isinstance(body, list):
            raw_items = body
        elif isinstance(body, dict):
            raw_items = body.get("results") or body.get("items") or body.get("sections") or []
        else:
            raise SagRetrievalError("SAG response must be an object or list")

        normalized: List[Dict[str, Any]] = []
        violations: List[str] = []
        for raw in raw_items:
            if not isinstance(raw, Mapping):
                continue
            metadata = dict(raw.get("metadata") or {})
            for key in (
                "tenant_id",
                "user_id",
                "doc_id",
                "source_doc_id",
                "media_id",
                "source_chunk_id",
                "chunk_id",
                "title",
                "source_type",
            ):
                if key in raw and key not in metadata:
                    metadata[key] = raw.get(key)
            source_chunk_id = str(
                raw.get("source_chunk_id")
                or metadata.get("source_chunk_id")
                or raw.get("chunk_id")
                or metadata.get("chunk_id")
                or ""
            ).strip()
            if not source_chunk_id:
                raise SagRetrievalError("SAG result is missing source_chunk_id")
            metadata["source_chunk_id"] = source_chunk_id
            metadata.setdefault("retrieval_provider", "sag")
            metadata.setdefault("retrieval_mode", f"sag_{selected_strategy}")
            effective_mode = str(metadata.get("retrieval_mode") or f"sag_{selected_strategy}")
            if not scope.allows_metadata(metadata):
                violations.append(source_chunk_id)
                continue
            try:
                score = float(raw.get("score", raw.get("relevance_score", 0.0)) or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            normalized.append(
                {
                    "content": str(raw.get("content") or raw.get("text") or ""),
                    "metadata": metadata,
                    "score": score,
                    "raw_similarity_score": score,
                    # The service may fall back from ``multi`` to scoped vector
                    # retrieval when graph events are unavailable.  Preserve
                    # that effective mode instead of labelling the fallback as
                    # a successful multi-hop result.
                    "retrieval_mode": effective_mode,
                }
            )

        if violations:
            raise SagScopeViolation(
                f"SAG returned {len(violations)} result(s) outside the authorized scope"
            )
        return normalized[: max(1, int(top_k))]

    async def index_document(
        self,
        *,
        tenant_id: str,
        user_id: str,
        doc_id: str,
        title: str,
        file_type: str,
        chunks: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        """Publish DocFlow-owned chunks without asking SAG to parse them again."""
        if self.config.mode == "disabled":
            return {"disabled": True, "chunk_count": 0}
        payload = {
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "doc_id": str(doc_id),
            "title": str(title),
            "file_type": str(file_type),
            "chunks": [dict(chunk) for chunk in chunks],
        }
        body = await self._request_json(
            "POST",
            "/internal/v1/index/chunks",
            json_payload=payload,
        )
        if not isinstance(body, dict):
            raise SagRetrievalError("SAG index response must be an object")
        return dict(body)

    async def delete_document(self, *, tenant_id: str, doc_id: str) -> bool:
        """Delete every SAG derivative before the canonical document is removed."""
        if self.config.mode == "disabled":
            return False
        body = await self._request_json(
            "DELETE",
            f"/internal/v1/documents/{quote(str(tenant_id), safe='')}/{quote(str(doc_id), safe='')}",
        )
        if not isinstance(body, dict):
            raise SagRetrievalError("SAG delete response must be an object")
        return bool(body.get("deleted"))

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_payload: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        headers: Dict[str, str] = {}
        if self.config.service_token:
            headers["Authorization"] = f"Bearer {self.config.service_token}"
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.config.timeout_seconds)
        try:
            response = await client.request(
                method,
                f"{self.config.base_url}{path}",
                json=dict(json_payload) if json_payload is not None else None,
                headers=headers,
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise SagRetrievalError(f"SAG request failed: {type(exc).__name__}") from exc
        finally:
            if owns_client:
                await client.aclose()


def sag_result_ids(items: Sequence[Mapping[str, Any]]) -> List[str]:
    """Return stable source chunk identifiers without exposing result text."""
    result: List[str] = []
    for item in items:
        metadata = item.get("metadata") or {}
        value = str(
            item.get("source_chunk_id")
            or metadata.get("source_chunk_id")
            or item.get("chunk_id")
            or metadata.get("chunk_id")
            or ""
        ).strip()
        if value:
            result.append(value)
    return result
