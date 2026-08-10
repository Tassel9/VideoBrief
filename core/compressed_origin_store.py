from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _flag_enabled(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes", "on")


def compressed_origin_enabled() -> bool:
    return _flag_enabled("COMPRESSED_ORIGIN_ENABLED", "0")


def compressed_origin_store_dir() -> Path:
    return Path(os.getenv("COMPRESSED_ORIGIN_STORE_DIR", "data/compressed_origins"))


def compressed_origin_ttl_sec() -> int:
    return _env_int("COMPRESSED_ORIGIN_TTL_SEC", 3600)


def compressed_origin_max_total_mb() -> int:
    return _env_int("COMPRESSED_ORIGIN_MAX_TOTAL_MB", 500)


def compressed_origin_default_chars() -> int:
    return _env_int("COMPRESSED_ORIGIN_DEFAULT_CHARS", 6000)


def compressed_origin_max_chars() -> int:
    return _env_int("COMPRESSED_ORIGIN_MAX_CHARS", 8000)


_VALID_CATEGORIES = frozenset({"message_window", "rag", "history"})


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def _load_metadata(ref: str) -> Dict[str, Any]:
    if not ref.startswith("compressed://"):
        raise ValueError("invalid compressed origin ref")
    token = ref.rsplit("/", 1)[-1]
    if not token or len(token) > 64:
        raise ValueError("invalid compressed origin ref")
    # Simple token validation: hex chars only
    if any(ch not in "0123456789abcdef" for ch in token.lower()):
        raise ValueError("invalid compressed origin ref")
    meta_path = compressed_origin_store_dir() / "refs" / f"{token}.json"
    if not meta_path.exists():
        raise FileNotFoundError("compressed origin ref not found")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def _authorized(metadata: Dict[str, Any], user_id: str, conv_id: str, session_key: str = "", tenant_id: str = "") -> bool:
    if not metadata:
        return False
    return (
        (not user_id or metadata.get("user_id") == user_id)
        and (not conv_id or metadata.get("conv_id") == conv_id)
        and (not session_key or metadata.get("session_key") == session_key or not metadata.get("session_key"))
        and (not tenant_id or metadata.get("tenant_id") == tenant_id or not metadata.get("tenant_id"))
    )


@dataclass
class CompressedOrigin:
    ref: str
    category: str
    content_json: str
    size_chars: int
    size_bytes: int
    content_sha256: str
    created_at: float
    request_id: str
    user_id: str
    conv_id: str
    session_key: str = ""
    tenant_id: str = "default"  # Phase 5: tenant isolation


def store_compressed_origin(
    content: Any,
    *,
    category: str,
    request_id: str = "",
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
    tenant_id: str = "",
) -> Optional[CompressedOrigin]:
    if not compressed_origin_enabled():
        return None
    if category not in _VALID_CATEGORIES:
        logger.warning("compressed_origin.invalid_category category=%s", category)
        return None

    try:
        content_json = json.dumps(content, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as ex:
        logger.warning("compressed_origin.serialize_failed category=%s reason=%s", category, ex)
        return None

    content_bytes = content_json.encode("utf-8")
    content_sha = hashlib.sha256(content_bytes).hexdigest()
    token = content_sha[:16]
    ref = f"compressed://{category}/{token}"

    base = compressed_origin_store_dir()
    content_path = base / "content" / f"{content_sha}.txt"
    meta_path = base / "refs" / f"{token}.json"

    # Capacity check before writing
    _enforce_capacity(base)

    # Sha256 dedup: only write content if not already present
    if not content_path.exists():
        _atomic_write_text(content_path, content_json)

    item = CompressedOrigin(
        ref=ref,
        category=category,
        content_json=content_json,
        size_chars=len(content_json),
        size_bytes=len(content_bytes),
        content_sha256=content_sha,
        created_at=time.time(),
        request_id=request_id,
        user_id=user_id,
        conv_id=conv_id,
        session_key=session_key,
    )

    metadata: Dict[str, Any] = {
        "ref": ref,
        "category": category,
        "size_chars": item.size_chars,
        "size_bytes": item.size_bytes,
        "content_sha256": content_sha,
        "created_at": item.created_at,
        "request_id": request_id,
        "user_id": user_id,
        "conv_id": conv_id,
        "session_key": session_key,
        "tenant_id": tenant_id,
        "path": str(content_path),
    }
    _atomic_write_text(meta_path, json.dumps(metadata, ensure_ascii=False, default=str))
    logger.info(
        "compressed_origin.stored ref=%s category=%s chars=%s",
        ref, category, item.size_chars,
    )
    return item


def read_compressed_origin(
    ref: str,
    *,
    offset: int = 0,
    limit: Optional[int] = None,
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
) -> Dict[str, Any]:
    metadata = _load_metadata(ref)
    if not _authorized(metadata, user_id, conv_id, session_key):
        logger.info("compressed_origin.read_denied ref=%s reason=scope_mismatch", ref)
        raise PermissionError("compressed origin ref is not available in this request scope")

    # TTL check
    created_at = float(metadata.get("created_at") or 0)
    ttl = compressed_origin_ttl_sec()
    if ttl > 0 and (time.time() - created_at) > ttl:
        raise FileNotFoundError("compressed origin ref expired")

    path = Path(str(metadata.get("path") or ""))
    if not path.exists():
        raise FileNotFoundError("compressed origin content not found")

    text = path.read_text(encoding="utf-8")
    safe_offset = max(0, int(offset or 0))
    safe_limit = max(1, min(
        int(limit or compressed_origin_default_chars()),
        compressed_origin_max_chars(),
    ))
    chunk = text[safe_offset : safe_offset + safe_limit]
    next_offset = safe_offset + len(chunk)
    truncated = next_offset < len(text)

    logger.info(
        "compressed_origin.read ref=%s offset=%s limit=%s",
        ref, safe_offset, safe_limit,
    )
    return {
        "success": True,
        "ref": ref,
        "offset": safe_offset,
        "limit": safe_limit,
        "next_offset": next_offset if truncated else None,
        "content": chunk,
        "truncated": truncated,
        "size_chars": len(text),
        "size_bytes": len(text.encode("utf-8")),
    }


def _enforce_capacity(base: Path) -> None:
    """LRU eviction when total content size exceeds limit."""
    max_bytes = compressed_origin_max_total_mb() * 1024 * 1024
    if max_bytes <= 0:
        return
    content_dir = base / "content"
    if not content_dir.exists():
        return

    total = sum(
        f.stat().st_size for f in content_dir.iterdir()
        if f.is_file() and f.suffix == ".txt"
    )
    if total <= max_bytes:
        return

    # Sort meta files by created_at, delete oldest
    refs_dir = base / "refs"
    if not refs_dir.exists():
        return

    metas = []
    for f in refs_dir.iterdir():
        if f.suffix != ".json":
            continue
        try:
            meta = json.loads(f.read_text(encoding="utf-8"))
            metas.append((float(meta.get("created_at") or 0), f, meta))
        except (json.JSONDecodeError, KeyError, ValueError):
            continue

    metas.sort(key=lambda x: x[0])  # oldest first

    for _created, meta_file, meta in metas:
        if total <= max_bytes * 0.8:  # stop at 80% of limit
            break
        # Remove content file
        content_path = Path(str(meta.get("path") or ""))
        if content_path.exists():
            total -= content_path.stat().st_size
            content_path.unlink(missing_ok=True)
        # Remove ref metadata
        meta_file.unlink(missing_ok=True)
        logger.info("compressed_origin.evicted ref=%s", meta.get("ref", "unknown"))
