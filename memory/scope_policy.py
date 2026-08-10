from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, Optional


FALSE_VALUES = {"0", "false", "no", "off"}
TRUE_VALUES = {"1", "true", "yes", "on"}
POLICY_VERSION = "msp_v1"


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def memory_scope_policy_enabled() -> bool:
    return env_flag("MEMORY_SCOPE_POLICY_ENABLED", default=False)


def infer_visibility_scope(
    *,
    memory_type: str = "",
    source_type: str = "",
    doc_id: Optional[str] = None,
) -> str:
    memory_type = str(memory_type or "").strip()
    source_type = str(source_type or "").strip()
    has_doc = bool(str(doc_id or "").strip())
    if memory_type in {"tool_output", "request_trace"}:
        return "request"
    if memory_type in {"user_preference", "profile_preference"}:
        return "user"
    if has_doc and source_type in {"agent_conclusion", "auto_archive"}:
        return "document"
    if memory_type in {"session_archive", "risk_archive"} and not has_doc:
        return "conversation"
    return "conversation"


@dataclass(frozen=True)
class MemoryScopeRequest:
    user_id: str
    conv_id: str
    doc_id: Optional[str] = None
    tenant_id: str = "default"
    explicit_history: bool = False
    allowed_doc_ids: Optional[list[str]] = None

    def allows_doc(self, doc_id: str) -> bool:
        clean = str(doc_id or "").strip()
        if not clean:
            return False
        if self.allowed_doc_ids is not None:
            return clean in {str(item).strip() for item in self.allowed_doc_ids if str(item).strip()}
        return clean == str(self.doc_id or "").strip()


class MemoryScopePolicy:
    """Authorization and ranking policy for long-lived agent memories."""

    _SCOPE_PRIORITY = {
        "conversation": 1.00,
        "document": 0.82,
        "user": 0.58,
        "project": 0.42,
        "global_template": 0.20,
        "request": -1.0,
    }
    _VERIFIED_WEIGHT = {
        "human_verified": 0.22,
        "tool_verified": 0.18,
        "evidence_bound": 0.12,
        "unverified_model_output": 0.0,
    }

    def allow(self, metadata: Dict[str, Any], req: MemoryScopeRequest) -> bool:
        # Phase 3 (R-MI03): user_id / tenant_id 硬过滤已下沉到 _build_where() 存储层，
        # 此处不再重复检查，仅负责 visibility_scope 跨会话复用策略。
        scope = self.scope(metadata)
        source_conv = self.source_conv_id(metadata)
        source_doc = self.source_doc_id(metadata)

        if scope == "request":
            return False
        if scope == "conversation":
            return source_conv == req.conv_id or bool(req.explicit_history)
        if scope == "document":
            return (
                env_flag("MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED", default=True)
                and bool(req.doc_id)
                and req.allows_doc(source_doc)
            )
        if scope == "user":
            return env_flag("MEMORY_USER_SCOPE_INJECT_ENABLED", default=True)
        if scope == "project":
            return env_flag("MEMORY_PROJECT_SCOPE_INJECT_ENABLED", default=False)
        if scope == "global_template":
            return env_flag("MEMORY_GLOBAL_TEMPLATE_INJECT_ENABLED", default=False)
        return False

    def rank(self, item: Dict[str, Any], req: MemoryScopeRequest) -> float:
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else item
        scope = self.scope(metadata)
        semantic = self._float(item.get("score"), 0.0)
        confidence = self._float(item.get("confidence"), 0.0)
        importance = self._float(item.get("importance"), 0.5)
        source_priority = self._float(item.get("source_priority"), 0.0)
        verified = str(item.get("verified_level") or metadata.get("verified_level") or "")

        rank = semantic
        rank += self._SCOPE_PRIORITY.get(scope, 0.0)
        rank += self._VERIFIED_WEIGHT.get(verified, 0.0)
        rank += min(max(source_priority, 0.0), 3.0) * 0.03
        rank += min(max(importance, 0.0), 1.0) * 0.08
        rank += min(max(confidence, 0.0), 1.0) * 0.04
        rank += self._freshness_bonus(item.get("created_at") or metadata.get("created_at"))
        if scope == "conversation" and self.source_conv_id(metadata) == req.conv_id:
            rank += 0.25
        if scope == "document" and self.source_doc_id(metadata) == str(req.doc_id or ""):
            rank += 0.18
        return round(rank, 6)

    def inject_reason(self, metadata: Dict[str, Any], req: MemoryScopeRequest) -> str:
        scope = self.scope(metadata)
        if scope == "conversation":
            return "current_conversation" if self.source_conv_id(metadata) == req.conv_id else "explicit_history"
        if scope == "document":
            return "same_document_authorized"
        if scope == "user":
            return "user_preference"
        if scope == "project":
            return "project_scope_enabled"
        if scope == "global_template":
            return "global_template_enabled"
        return scope

    @staticmethod
    def scope(metadata: Dict[str, Any]) -> str:
        scope = str(metadata.get("visibility_scope") or "").strip()
        if scope:
            return scope
        return infer_visibility_scope(
            memory_type=str(metadata.get("memory_type") or ""),
            source_type=str(metadata.get("source_type") or ""),
            doc_id=str(metadata.get("source_doc_id") or metadata.get("doc_id") or ""),
        )

    @staticmethod
    def source_conv_id(metadata: Dict[str, Any]) -> str:
        return str(metadata.get("source_conv_id") or metadata.get("conv_id") or "")

    @staticmethod
    def source_doc_id(metadata: Dict[str, Any]) -> str:
        return str(metadata.get("source_doc_id") or metadata.get("doc_id") or "")

    @staticmethod
    def _float(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _freshness_bonus(value: Any) -> float:
        if not value:
            return 0.0
        try:
            created = datetime.fromisoformat(str(value))
        except ValueError:
            return 0.0
        age_days = max((datetime.now() - created).total_seconds() / 86400.0, 0.0)
        if age_days <= 1:
            return 0.08
        if age_days <= 7:
            return 0.04
        if age_days <= 30:
            return 0.02
        return 0.0


def normalize_scope_list(values: Optional[Iterable[str]]) -> Optional[set[str]]:
    if values is None:
        return None
    if isinstance(values, str):
        values = [item.strip() for item in values.split(",")]
    return {str(item).strip() for item in values if str(item).strip()}
