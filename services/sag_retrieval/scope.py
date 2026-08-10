"""Stable tenant/document identity and scope-fingerprint helpers."""
from __future__ import annotations

import hashlib
import uuid

from .schemas import SearchScope


_NAMESPACE = uuid.UUID("7c578810-d930-4b71-b951-415dd1e38f87")


def source_config_id_for_tenant(tenant_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"tenant:{tenant_id.strip()}"))


def article_id_for_document(tenant_id: str, doc_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"tenant:{tenant_id.strip()}:document:{doc_id.strip()}"))


def sag_chunk_id(source_chunk_id: str) -> str:
    clean = source_chunk_id.strip()
    try:
        parsed = uuid.UUID(clean)
    except (ValueError, AttributeError):
        return str(uuid.uuid5(_NAMESPACE, f"chunk:{clean}"))
    return str(parsed)


def scope_fingerprint(scope: SearchScope) -> str:
    material = "\x1f".join(
        (
            scope.tenant_id,
            scope.user_id,
            scope.conv_id,
            scope.explicit_doc_id,
            *scope.allowed_doc_ids,
            "\x1e",
            *scope.allowed_media_ids,
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
