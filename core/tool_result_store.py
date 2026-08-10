from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from core.context_optimizer import ContextOptimizer, ContextOptimizationResult, headroom_tool_outputs_enabled

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _flag_enabled(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes", "on")


def max_tool_result_chars() -> int:
    return _env_int("MAX_TOOL_RESULT_CHARS", 8000)


def tool_result_preview_chars() -> int:
    return _env_int("TOOL_RESULT_PREVIEW_CHARS", 2000)


def trace_result_max_chars() -> int:
    return _env_int("TRACE_RESULT_MAX_CHARS", 8000)


def read_tool_result_default_chars() -> int:
    return min(_env_int("READ_TOOL_RESULT_DEFAULT_CHARS", 6000), max_tool_result_chars())


def read_tool_result_max_chars() -> int:
    return min(_env_int("READ_TOOL_RESULT_MAX_CHARS", 8000), max_tool_result_chars())


def tool_result_store_dir() -> Path:
    return Path(os.getenv("TOOL_RESULT_STORE_DIR", "data/tool_results"))


def tool_result_persist_enabled() -> bool:
    return _flag_enabled("TOOL_RESULT_PERSIST_ENABLED", "0")


def normalize_tool_result_text(data: Any) -> str:
    if isinstance(data, str):
        return data
    return json.dumps(data, ensure_ascii=False, default=str)


def safe_json_truncate(text: str, max_chars: int) -> str:
    if max_chars >= len(text):
        return text
    try:
        data = json.loads(text)
        if isinstance(data, list):
            result = []
            for item in data:
                candidate = json.dumps(result + [item], ensure_ascii=False, default=str)
                if len(candidate) > max_chars:
                    break
                result.append(item)
            return json.dumps(result, ensure_ascii=False, default=str)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    return text[:max_chars]


def _sanitize_ref_part(value: str, fallback: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(value or ""))
    clean = clean.strip("_")
    return clean[:80] or fallback


def _ref_token(ref: str) -> str:
    if not isinstance(ref, str) or not ref.startswith("tool_result://"):
        raise ValueError("invalid tool result ref")
    token = ref.rsplit("/", 1)[-1]
    if not token or any(ch not in "0123456789abcdef" for ch in token.lower()) or len(token) > 64:
        raise ValueError("invalid tool result ref")
    return token


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


@dataclass
class PersistedToolResult:
    ref: str
    path: Path
    size_chars: int
    size_bytes: int
    content_sha256: str
    preview: str
    tool_name: str = ""
    tool_call_id: str = ""

    def trace_metadata(self) -> Dict[str, Any]:
        return {
            "persisted": True,
            "ref": self.ref,
            "tool_name": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "size_chars": self.size_chars,
            "size_bytes": self.size_bytes,
            "content_sha256": self.content_sha256,
        }


@dataclass
class FormattedToolObservation:
    content: str
    trace_data: Any
    persisted: bool = False
    ref: str = ""


def _has_required_context(context: Dict[str, Any]) -> bool:
    return bool(context.get("request_id") and context.get("user_id") and context.get("conv_id"))


def persist_tool_result(
    text: str,
    *,
    tool_name: str,
    tool_call_id: str,
    request_id: str,
    user_id: str,
    conv_id: str,
    session_key: str = "",
    tenant_id: str = "",
    preview_chars: Optional[int] = None,
) -> PersistedToolResult:
    if not request_id or not user_id or not conv_id:
        raise PermissionError("tool result persistence requires request_id, user_id, and conv_id")

    base = tool_result_store_dir()
    token = uuid.uuid4().hex
    safe_request = _sanitize_ref_part(request_id, "request")
    safe_call = _sanitize_ref_part(tool_call_id, "tool_call")
    ref = f"tool_result://{safe_request}/{safe_call}/{token}"
    content_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    content_path = base / "content" / f"{content_sha}.txt"
    metadata_path = base / "refs" / f"{token}.json"

    if not content_path.exists():
        _atomic_write_text(content_path, text)

    preview_len = preview_chars if preview_chars is not None else tool_result_preview_chars()
    item = PersistedToolResult(
        ref=ref,
        path=content_path,
        size_chars=len(text),
        size_bytes=len(text.encode("utf-8")),
        content_sha256=content_sha,
        preview=safe_json_truncate(text, preview_len),
        tool_name=tool_name,
        tool_call_id=tool_call_id,
    )
    metadata = {
        **item.trace_metadata(),
        "request_id": request_id,
        "user_id": user_id,
        "conv_id": conv_id,
        "session_key": session_key or "",
        "tenant_id": tenant_id or "",
        "created_at": time.time(),
        "path": str(content_path),
    }
    _atomic_write_text(metadata_path, json.dumps(metadata, ensure_ascii=False, default=str))
    logger.info(
        "tool_result.persisted ref=%s tool=%s chars=%s bytes=%s request_id=%s",
        ref,
        tool_name,
        item.size_chars,
        item.size_bytes,
        request_id,
    )
    return item


def format_persisted_output(
    item: PersistedToolResult,
    *,
    read_limit: Optional[int] = None,
    preview: Optional[str] = None,
) -> str:
    limit = read_limit if read_limit is not None else read_tool_result_default_chars()
    preview_text = item.preview if preview is None else preview
    return (
        f'<persisted-output ref="{item.ref}" tool="{item.tool_name}" '
        f'chars="{item.size_chars}" bytes="{item.size_bytes}">\n'
        f'Full output persisted. Use read_tool_result(ref="{item.ref}", offset=0, limit={limit}) '
        "to read it in chunks.\n"
        "Preview:\n"
        f"{preview_text}\n"
        "</persisted-output>"
    )


def _load_metadata(ref: str) -> Dict[str, Any]:
    token = _ref_token(ref)
    path = tool_result_store_dir() / "refs" / f"{token}.json"
    if not path.exists():
        raise FileNotFoundError("tool result ref not found")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if data.get("ref") != ref:
        raise ValueError("tool result ref metadata mismatch")
    return data


def _authorized(metadata: Dict[str, Any], user_id: str, conv_id: str, session_key: str = "", tenant_id: str = "") -> bool:
    if metadata.get("user_id") != user_id or metadata.get("conv_id") != conv_id:
        return False
    # Phase 5: Tenant isolation — cross-tenant reads denied by default
    stored_tenant = str(metadata.get("tenant_id") or "")
    request_tenant = str(tenant_id or "")
    if stored_tenant and request_tenant and stored_tenant != request_tenant:
        return False
    stored_session = str(metadata.get("session_key") or "")
    request_session = str(session_key or "")
    if stored_session or request_session:
        return stored_session == request_session
    return True


def read_tool_result_ref(
    ref: str,
    *,
    offset: int = 0,
    limit: int = 6000,
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
    admin_debug: bool = False,
) -> Dict[str, Any]:
    metadata = _load_metadata(ref)
    if not admin_debug and not _authorized(metadata, user_id, conv_id, session_key):
        logger.info("tool_result.read_denied ref=%s reason=scope_mismatch", ref)
        raise PermissionError("tool result ref is not available in this request scope")

    path = Path(str(metadata.get("path") or ""))
    if not path.exists():
        raise FileNotFoundError("tool result content not found")
    text = path.read_text(encoding="utf-8")
    safe_offset = max(0, int(offset or 0))
    safe_limit = max(1, min(int(limit or read_tool_result_default_chars()), read_tool_result_max_chars()))
    chunk = text[safe_offset : safe_offset + safe_limit]
    next_offset = safe_offset + len(chunk)
    truncated = next_offset < len(text)
    logger.info(
        "tool_result.read ref=%s offset=%s limit=%s allowed=true",
        ref,
        safe_offset,
        safe_limit,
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


def _trim_trace_data(data: Any, text: str) -> Any:
    limit = trace_result_max_chars()
    if len(text) <= limit:
        return data
    return {
        "truncated": True,
        "size_chars": len(text),
        "size_bytes": len(text.encode("utf-8")),
        "preview": safe_json_truncate(text, min(limit, tool_result_preview_chars())),
    }


def _trace_data_summary(text: str) -> Dict[str, Any]:
    limit = min(trace_result_max_chars(), tool_result_preview_chars())
    if text and len(text) <= limit:
        limit = max(1, len(text) // 2)
    return {
        "truncated": True,
        "size_chars": len(text),
        "size_bytes": len(text.encode("utf-8")),
        "preview": safe_json_truncate(text, limit),
    }


def _merge_context_optimization_trace(
    data: Any,
    result: ContextOptimizationResult,
    *,
    source_text: str = "",
) -> Any:
    if not result.enabled and result.reason == "disabled":
        return data
    metrics = result.trace_metadata()
    if source_text and result.enabled and not (isinstance(data, dict) and data.get("persisted") is True):
        merged = _trace_data_summary(source_text)
    elif isinstance(data, dict):
        merged = dict(data)
    elif data is None:
        merged = {}
    else:
        merged = {"raw_trace_data": data}
    merged["context_optimization"] = metrics
    return merged


def _maybe_optimize_tool_prompt(
    text: str,
    *,
    tool_name: str,
    tool_call_id: str,
    request_context: Dict[str, Any],
    persisted: bool = False,
) -> ContextOptimizationResult:
    optimizer = ContextOptimizer()
    if tool_name == "read_tool_result" or not headroom_tool_outputs_enabled():
        return optimizer._result(  # noqa: SLF001 - shared no-op construction for trace consistency
            text,
            text,
            used=False,
            reason="disabled" if not headroom_tool_outputs_enabled() else "protected_tool",
            metadata={
                "object_type": "tool",
                "tool_name": tool_name,
                "tool_call_id": tool_call_id,
                "persisted": persisted,
            },
        )
    return optimizer.optimize_text(
        text,
        object_type="tool",
        role="assistant",
        model=str(request_context.get("model") or ""),
        protect_recent=0,
        metadata={
            "tool_name": tool_name,
            "tool_call_id": tool_call_id,
            "persisted": persisted,
        },
    )


def format_tool_observation(
    result: Any,
    *,
    tool_name: str = "",
    tool_call_id: str = "",
    request_context: Optional[Dict[str, Any]] = None,
) -> FormattedToolObservation:
    context = dict(request_context or {})
    if not getattr(result, "success", False):
        # R-TRE03: 优先使用结构化错误路径
        structured = getattr(result, "structured_error", None)
        if structured is not None:
            content = structured.to_observation()
            return FormattedToolObservation(
                content=content,
                trace_data={
                    "success": False,
                    "error_type": structured.error_type,
                    "error_code": structured.error_code,
                    "retryable": structured.retryable,
                    "suggested_action": structured.suggested_action.value,
                    "tool_name": tool_name,
                },
            )
        # 回退：旧格式
        error = str(getattr(result, "error", "未知错误"))
        return FormattedToolObservation(
            content=f"[工具调用失败] {error}",
            trace_data={"success": False, "error": error, "tool_name": tool_name},
        )

    data = getattr(result, "data", None)
    if data is None:
        return FormattedToolObservation(
            content="[工具返回空结果]",
            trace_data=None,
        )

    prefix = "[cached] " if getattr(result, "cached", False) else ""
    text = normalize_tool_result_text(data)
    threshold = max_tool_result_chars()
    no_recursive_persist = tool_name == "read_tool_result"

    if (
        len(text) > threshold
        and tool_result_persist_enabled()
        and not no_recursive_persist
        and _has_required_context(context)
    ):
        try:
            item = persist_tool_result(
                text,
                tool_name=tool_name or getattr(result, "tool_name", ""),
                tool_call_id=tool_call_id or str(context.get("trace_id") or ""),
                request_id=str(context.get("request_id") or ""),
                user_id=str(context.get("user_id") or ""),
                conv_id=str(context.get("conv_id") or ""),
                session_key=str(context.get("session_key") or ""),
                preview_chars=tool_result_preview_chars(),
            )
            optimized = _maybe_optimize_tool_prompt(
                item.preview,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                request_context=context,
                persisted=True,
            )
            content = format_persisted_output(
                item,
                preview=optimized.optimized_text if optimized.used_compressed else item.preview,
            )
            return FormattedToolObservation(
                content=f"{prefix}{content}",
                trace_data=_merge_context_optimization_trace(
                    item.trace_metadata(),
                    optimized,
                    source_text=item.preview,
                ),
                persisted=True,
                ref=item.ref,
            )
        except Exception as ex:
            logger.warning("tool_result.persist_failed tool=%s reason=%s", tool_name, ex)

    if len(text) > threshold and not no_recursive_persist:
        preview = safe_json_truncate(text, tool_result_preview_chars())
        optimized = _maybe_optimize_tool_prompt(
            preview,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            request_context=context,
            persisted=False,
        )
        prompt_preview = optimized.optimized_text if optimized.used_compressed else preview
        content = (
            f"[工具结果超出限制（{len(text)}/{threshold} 字符），"
            f"以下为前 {tool_result_preview_chars()} 字符预览]\n{prompt_preview}..."
        )
        return FormattedToolObservation(
            content=f"{prefix}{content}",
            trace_data=_merge_context_optimization_trace(
                _trim_trace_data(data, text),
                optimized,
                source_text=preview,
            ),
        )

    optimized = _maybe_optimize_tool_prompt(
        text,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        request_context=context,
        persisted=False,
    )
    prompt_text = optimized.optimized_text if optimized.used_compressed else text
    return FormattedToolObservation(
        content=f"{prefix}{prompt_text}",
        trace_data=_merge_context_optimization_trace(
            _trim_trace_data(data, text),
            optimized,
            source_text=text,
        ),
    )


def cleanup_tool_results(now: Optional[float] = None) -> int:
    base = tool_result_store_dir()
    refs_dir = base / "refs"
    if not refs_dir.exists():
        return 0
    current = now or time.time()
    ttl_seconds = max(0, _env_int("TOOL_RESULT_TTL_HOURS", 72)) * 3600
    removed = 0
    for metadata_path in list(refs_dir.glob("*.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            created = float(metadata.get("created_at") or 0)
        except Exception:
            continue
        if ttl_seconds and current - created > ttl_seconds:
            try:
                metadata_path.unlink(missing_ok=True)
                removed += 1
            except Exception:
                logger.warning("tool_result.cleanup_failed path=%s", metadata_path.name)
    return removed
