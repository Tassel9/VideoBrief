"""Server-owned, tenant-partitioned paths for document originals."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


def _scope_key(value: str, length: int) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def document_original_path(
    *,
    tenant_id: str,
    doc_id: str,
    file_type: str,
    root: str | Path | None = None,
) -> Path:
    base = Path(root or os.getenv("DOCFLOW_UPLOAD_DIR", "./data/uploads"))
    tenant_key = _scope_key(str(tenant_id or "default"), 24)
    doc_key = _scope_key(str(doc_id), 32)
    safe_type = "".join(ch for ch in str(file_type).lower() if ch.isalnum()) or "bin"
    return base / tenant_key / doc_key / f"original.{safe_type}"


def legacy_document_original_path(
    *, doc_id: str, file_type: str, root: str | Path | None = None
) -> Path:
    """Return the pre-v2 service path, for safe migration-time deletion only."""
    base = Path(root or os.getenv("DOCFLOW_UPLOAD_DIR", "./data/uploads"))
    safe_type = "".join(ch for ch in str(file_type).lower() if ch.isalnum()) or "bin"
    return base / str(doc_id) / f"original.{safe_type}"
