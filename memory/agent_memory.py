from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timedelta
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from core.evo_reranker import EvoMemoryReranker
from memory.config import MemoryConfig
from memory.lifecycle import (
    MemoryStatus,
    is_active,
    is_truthy,
    superseded_metadata,
)
from memory.scope_policy import (
    MemoryScopePolicy,
    MemoryScopeRequest,
    POLICY_VERSION,
    env_int,
    infer_visibility_scope,
    memory_scope_policy_enabled,
    normalize_scope_list,
)

logger = logging.getLogger(__name__)

# ── Phase 1 (R-MI01): 存储层强制隔离 sentinel ─────────────────────────
_REQUIRED = object()  # sentinel：principal scope 未传时触发强制检查


def _strict_isolation_enabled() -> bool:
    """MEMORY_STRICT_ISOLATION 默认开启；仅显式设 0 时关闭。"""
    return os.getenv("MEMORY_STRICT_ISOLATION", "1").strip() not in ("0", "false", "no", "off")


# ── 记忆可信度分级（P1.2 Memory 可信治理）────────────────────────────
# 替代原 bool verified 字段，支持四级可信度标记
class VerifiedLevel:
    """记忆可信度分级。"""
    UNVERIFIED_MODEL_OUTPUT = "unverified_model_output"  # 模型直接生成，未经任何验证
    EVIDENCE_BOUND = "evidence_bound"                      # 有文档证据锚定（grounding 通过）
    TOOL_VERIFIED = "tool_verified"                        # 经工具/API 调用交叉验证
    HUMAN_VERIFIED = "human_verified"                      # 经人工确认

    LEVELS = (UNVERIFIED_MODEL_OUTPUT, EVIDENCE_BOUND, TOOL_VERIFIED, HUMAN_VERIFIED)

    @classmethod
    def from_verified_bool(cls, verified: bool, has_evidence: bool = False) -> str:
        """从旧的 bool verified 字段迁移到新分级。"""
        if not verified:
            return cls.UNVERIFIED_MODEL_OUTPUT
        return cls.EVIDENCE_BOUND if has_evidence else cls.UNVERIFIED_MODEL_OUTPUT


@dataclass
class StructuredAgentMemory:
    finding: str = ""
    risks: List[str] = field(default_factory=list)
    todos: List[str] = field(default_factory=list)
    decision: str = ""

    def to_text(self) -> str:
        parts = []
        if self.finding:
            parts.append(f"finding: {self.finding}")
        if self.risks:
            parts.append("risks:\n" + "\n".join(f"- {item}" for item in self.risks))
        if self.todos:
            parts.append("todos:\n" + "\n".join(f"- {item}" for item in self.todos))
        if self.decision:
            parts.append(f"decision: {self.decision}")
        return "\n".join(parts).strip()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AgentMemorySummarizer:
    """Deterministic first-pass memory card extractor.

    It avoids an LLM dependency while still preventing raw long agent replies
    from being stored as unstructured memory.
    """

    RISK_KEYWORDS = ("风险", "不清", "缺少", "不一致", "冲突", "错误", "失败", "risk", "unclear", "missing")
    TODO_KEYWORDS = ("建议", "需要", "应当", "必须", "下一步", "todo", "should", "must")
    DECISION_KEYWORDS = ("结论", "因此", "综上", "建议", "decision", "therefore")

    def summarize(self, question: str, answer: str) -> StructuredAgentMemory:
        sentences = self._sentences(answer)
        if not sentences:
            return StructuredAgentMemory(finding=self._clean(question)[:300])

        risks = self._pick(sentences, self.RISK_KEYWORDS, limit=3)
        todos = self._pick(sentences, self.TODO_KEYWORDS, limit=3)
        decision = self._first(sentences, self.DECISION_KEYWORDS) or sentences[-1]
        finding = self._first(sentences, self.RISK_KEYWORDS + self.TODO_KEYWORDS) or sentences[0]

        return StructuredAgentMemory(
            finding=finding[:500],
            risks=[item[:360] for item in risks],
            todos=[item[:360] for item in todos],
            decision=decision[:500],
        )

    @classmethod
    def _pick(cls, sentences: List[str], keywords: tuple[str, ...], limit: int) -> List[str]:
        picked = []
        for sentence in sentences:
            lower = sentence.lower()
            if any(keyword.lower() in lower for keyword in keywords):
                picked.append(sentence)
            if len(picked) >= limit:
                break
        return picked

    @classmethod
    def _first(cls, sentences: List[str], keywords: tuple[str, ...]) -> str:
        picked = cls._pick(sentences, keywords, limit=1)
        return picked[0] if picked else ""

    @classmethod
    def _sentences(cls, text: str) -> List[str]:
        clean = cls._clean(text).replace("\r\n", "\n")
        for sep in ("。", "！", "？", "；", "\n", ".", "!", "?"):
            clean = clean.replace(sep, "|")
        return [part.strip(" -\t") for part in clean.split("|") if part.strip(" -\t")]

    @staticmethod
    def _clean(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")


class ReflectionExtractor:
    """LLM 驱动的反思提取器。对应八股文「反思机制（Reflection）」。

    Phase S6 (R-S07): 从完整 Agent 交互中提取通用洞察、错误教训和行为模式。
    与 AgentMemorySummarizer 的区别：
      - AgentMemorySummarizer：规则驱动，实时写入 agent_output（每次 Agent 输出都调用）
      - ReflectionExtractor：LLM 驱动，会话结束时调用，提取可复用的抽象知识
    """

    def __init__(self, client: Any = None, model: str = ""):
        self._client = client
        self._model = model

    async def extract(
        self,
        messages_text: str,
        agent_outputs: str,
    ) -> Dict[str, Any]:
        """从完整 Agent 交互中提取通用洞察。

        Args:
            messages_text: 格式化后的对话历史文本
            agent_outputs: Agent 输出摘要

        Returns:
            {"insights": [...], "mistakes": [...], "patterns": [...]}
        """
        if not self._client:
            return {"insights": [], "mistakes": [], "patterns": []}

        prompt = (
            "从以下 Agent 对话历史中提取通用洞察和教训。\n\n"
            f"对话历史：\n{messages_text[-3000:]}\n\n"
            f"Agent 输出摘要：\n{agent_outputs[-2000:]}\n\n"
            "返回 JSON：\n"
            '{"insights": ["通用洞察1", "通用洞察2"],'
            '"mistakes": ["错误1"],'
            '"patterns": ["行为模式1"]}\n\n'
            "规则：\n"
            "- insights 必须是抽象的、可复用的，不能是'本案中…'的具体描述\n"
            "- mistakes 必须是本次发生的，不是假设的\n"
            "- patterns 必须是跨场景适用的行为规律\n"
        )
        try:
            import json as _json
            resp = await self._client.messages.create(
                model=self._model or "deepseek-v4-flash",
                max_tokens=512,
                temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("{"), raw.rfind("}") + 1
            if s >= 0 and e > s:
                return _json.loads(raw[s:e])
        except Exception as ex:
            logger.warning("reflection_extract failed: %s", ex)
        return {"insights": [], "mistakes": [], "patterns": []}


class AgentMemoryStore:
    """ChromaDB-backed semantic memory for agent collaboration outputs."""

    COLLECTION_NAME = "agent_memory"
    MAX_CONTENT_CHARS = 2200

    def __init__(
        self,
        chroma_host: str = "localhost",
        chroma_port: int = 8000,
        chroma_path: str = "./data/chroma",
        collection: Any = None,
    ):
        self._evo_memory_reranker = EvoMemoryReranker()
        if collection is not None:
            self._collection = collection
            self._summarizer = AgentMemorySummarizer()
            return

        import chromadb

        try:
            self._client = chromadb.HttpClient(host=chroma_host, port=chroma_port)
            self._client.heartbeat()
            logger.info("Agent memory ChromaDB connected: %s:%s", chroma_host, chroma_port)
        except Exception:
            logger.info("Agent memory ChromaDB service unavailable, using local path: %s", chroma_path)
            self._client = chromadb.PersistentClient(
                path=chroma_path,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )

        from memory.namespace import collection_name
        self._collection = self._client.get_or_create_collection(
            name=collection_name(self.COLLECTION_NAME),
            metadata={"description": "DocFlow multi-agent collaboration memory"},
        )
        self._summarizer = AgentMemorySummarizer()

    def add_agent_output(
        self,
        *,
        trace_id: str,
        user_id: str,
        conv_id: str,
        question: str,
        agent_type: str,
        answer: str,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
        entity_id: Optional[str] = None,
        confidence: float = 1.0,
        evidence: Optional[List[Dict[str, Any]]] = None,
        tool_trace_ids: Optional[List[str]] = None,
    ) -> Optional[str]:
        structured = self._summarizer.summarize(question, answer)
        content = (
            f"User question: {self._clean(question)}\n"
            f"Agent type: {self._clean(agent_type)}\n"
            f"Structured memory:\n{structured.to_text()}\n"
            f"Original answer preview:\n{self._clean(answer)[:700]}"
        )
        return self.add_record(
            trace_id=trace_id,
            user_id=user_id,
            conv_id=conv_id,
            doc_id=doc_id,
            tenant_id=tenant_id,
            entity_id=entity_id,
            agent_type=agent_type,
            memory_type="agent_output",
            source_type="agent_conclusion",
            content=content,
            confidence=confidence,
            structured=structured.to_dict(),
            evidence=evidence or [],
            tool_trace_ids=tool_trace_ids or [],
            verified=bool(evidence),
        )

    def add_record(
        self,
        *,
        trace_id: str,
        user_id: str,
        conv_id: str,
        agent_type: str,
        memory_type: str,
        source_type: str,
        content: str,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
        entity_id: Optional[str] = None,
        visibility_scope: Optional[str] = None,
        sensitivity: str = "normal",
        confidence: float = 1.0,
        created_at: Optional[str] = None,
        memory_id: Optional[str] = None,
        structured: Optional[Dict[str, Any]] = None,
        evidence: Optional[List[Dict[str, Any]]] = None,
        tool_trace_ids: Optional[List[str]] = None,
        verified: bool = False,
        verified_level: Optional[str] = None,
        source_priority: Optional[int] = None,
        importance: float = 0.5,
        manual_confirmed: bool = False,
        legal_hold: bool = False,
        expires_at: Optional[str] = None,
        valid_from: Optional[str] = None,
    ) -> Optional[str]:
        clean_content = self._clean(content).strip()
        if len(clean_content) < 8:
            return None

        created = created_at or datetime.now().isoformat()
        config = MemoryConfig.from_env()
        ttl_hours = config.agent_memory_ttl_hours
        effective_expires_at = (
            self._clean(expires_at)
            if expires_at is not None
            else ((datetime.now() + timedelta(hours=ttl_hours)).isoformat() if ttl_hours > 0 else "")
        )
        source_doc_id = self._clean(doc_id or "")
        source_conv_id = self._clean(conv_id)
        clean_tenant = self._clean(tenant_id or "default")
        clean_user = self._clean(user_id)
        clean_entity = self._clean(entity_id or "")
        scope = self._clean(visibility_scope or infer_visibility_scope(
            memory_type=memory_type,
            source_type=source_type,
            doc_id=source_doc_id,
        ))
        effective_verified_level = self._clean(
            verified_level or VerifiedLevel.from_verified_bool(verified, bool(evidence))
        )
        effective_source_priority = (
            int(source_priority)
            if source_priority is not None
            else (1 if evidence else 0)
        )

        memory_id = memory_id or self._make_id(
            trace_id=trace_id,
            user_id=user_id,
            conv_id=conv_id,
            doc_id=doc_id or "",
            agent_type=agent_type,
            memory_type=memory_type,
            content=clean_content,
            created_at=created,
        )
        version = 1
        supersedes_id = ""
        active_entity_records: List[Dict[str, Any]] = []
        if clean_entity:
            entity_records = self._get_scoped_records(
                tenant_id=clean_tenant,
                user_id=clean_user,
                visibility_scope=scope,
                memory_type=self._clean(memory_type),
                entity_id=clean_entity,
                doc_id=source_doc_id,
            )
            for record in entity_records:
                record_meta = record["metadata"]
                try:
                    version = max(version, int(record_meta.get("version", 1) or 1) + 1)
                except (TypeError, ValueError):
                    version = max(version, 2)
                if is_active(record_meta, importance_threshold=config.importance_threshold):
                    if self._clean(record.get("document")) == clean_content[: self.MAX_CONTENT_CHARS]:
                        merged = self._merge_existing_metadata(record_meta, {
                            **record_meta,
                            "trace_id": self._clean(trace_id),
                            "confidence": float(confidence),
                            "importance": float(importance),
                            "updated_at": created,
                            "last_seen_at": created,
                        })
                        self._collection.update(
                            ids=[record["storage_id"]],
                            documents=[clean_content[: self.MAX_CONTENT_CHARS]],
                            metadatas=[merged],
                        )
                        return str(record["storage_id"])
                    active_entity_records.append(record)
            if active_entity_records:
                latest = max(
                    active_entity_records,
                    key=lambda item: int(item["metadata"].get("version", 1) or 1),
                )
                supersedes_id = str(
                    latest["metadata"].get("memory_id") or latest["storage_id"]
                )

        # Exact dedup keys include the complete principal/fact scope. Entity
        # versions include their monotonically increasing version so a later
        # reversion never collides with a historical record.
        canonical_key = self._make_canonical_key(
            tenant_id=clean_tenant,
            user_id=clean_user,
            visibility_scope=scope,
            entity_id=clean_entity,
            doc_id=source_doc_id,
            agent_type=agent_type,
            memory_type=memory_type,
            version=version,
            content=clean_content,
        )
        metadata = {
            "memory_id": memory_id,
            "trace_id": self._clean(trace_id),
            "user_id": clean_user,
            "tenant_id": clean_tenant,
            "conv_id": self._clean(conv_id),
            "doc_id": self._clean(doc_id or ""),
            "source_conv_id": source_conv_id,
            "source_doc_id": source_doc_id,
            "entity_id": clean_entity,
            "agent_type": self._clean(agent_type),
            "memory_type": self._clean(memory_type),
            "source_type": self._clean(source_type),
            "visibility_scope": scope,
            "sensitivity": self._clean(sensitivity or "normal"),
            "policy_version": POLICY_VERSION,
            "confidence": float(confidence),
            "created_at": created,
            "updated_at": created,
            "valid_from": self._clean(valid_from or created),
            "valid_to": "",
            "expires_at": effective_expires_at,
            "version": int(version),
            "supersedes_id": supersedes_id,
            "superseded_by": "",
            "status": MemoryStatus.ACTIVE,
            "importance": float(importance),
            "manual_confirmed": bool(
                manual_confirmed
                or effective_verified_level == VerifiedLevel.HUMAN_VERIFIED
                or self._clean(source_type) == "human_confirmed"
            ),
            "legal_hold": bool(legal_hold),
            "verified": bool(verified),
            "verified_level": effective_verified_level,
            "source_priority": effective_source_priority,  # 0=默认, 1=文档证据, 2=工具验证, 3=人工确认
            "structured_json": json.dumps(structured or {}, ensure_ascii=False, default=str),
            "evidence_json": json.dumps(evidence or [], ensure_ascii=False, default=str),
            "tool_trace_ids_json": json.dumps(tool_trace_ids or [], ensure_ascii=False, default=str),
            "sources_json": json.dumps([
                {
                    "trace_id": self._clean(trace_id),
                    "source_conv_id": source_conv_id,
                    "source_doc_id": source_doc_id,
                    "created_at": created,
                }
            ], ensure_ascii=False, default=str),
            # ── Phase S4 (R-S04): 语义去重与已废弃标记 ──
            "is_deprecated": "false",
            "is_deleted": "false",
            "evicted_at": "",
            "deprecated_reason": "",
        }

        try:
            # ── Phase S4 (R-S04): 语义去重 ──
            semantic_threshold = float(os.getenv("SIMILARITY_CONFLICT_THRESHOLD", "0.85"))
            if not clean_entity and 0 < semantic_threshold < 1.0:
                try:
                    dedup_where = self._build_identity_where(
                        tenant_id=clean_tenant,
                        user_id=clean_user,
                        visibility_scope=scope,
                        memory_type=self._clean(memory_type),
                        entity_id="",
                        doc_id=source_doc_id,
                    )
                    similar = self._collection.query(
                        query_texts=[clean_content],
                        n_results=3,
                        where=dedup_where,
                    )
                    similar_docs = self._first(similar.get("documents"))
                    similar_ids = self._first(similar.get("ids"))
                    similar_distances = self._first(similar.get("distances"))
                    if similar_docs and similar_ids and similar_distances:
                        for s_doc, s_id, s_dist in zip(similar_docs, similar_ids, similar_distances):
                            sim_score = 1.0 - float(s_dist) if isinstance(s_dist, (int, float)) else 0
                            if sim_score > semantic_threshold:
                                # 语义相似度高 → 合并而非新增
                                existing_meta = {}
                                existing_data = self._collection.get(ids=[s_id])
                                if existing_data and existing_data.get("metadatas"):
                                    first_meta = existing_data["metadatas"][0]
                                    if isinstance(first_meta, dict):
                                        existing_meta = first_meta
                                if not self._matches_identity(
                                    existing_meta,
                                    tenant_id=clean_tenant,
                                    user_id=clean_user,
                                    visibility_scope=scope,
                                    memory_type=self._clean(memory_type),
                                    entity_id="",
                                    doc_id=source_doc_id,
                                ) or not is_active(
                                    existing_meta,
                                    importance_threshold=config.importance_threshold,
                                ):
                                    continue
                                merged = self._merge_existing_metadata(existing_meta, metadata)
                                self._collection.update(
                                    ids=[s_id],
                                    documents=[clean_content[:self.MAX_CONTENT_CHARS]],
                                    metadatas=[merged],
                                )
                                logger.debug(
                                    "agent_memory.semantic_dedup merged score=%.3f threshold=%.2f",
                                    sim_score, semantic_threshold,
                                )
                                return s_id
                except Exception as ex:
                    logger.debug("agent_memory semantic dedup skipped: %s", ex)

            # ── 精确去重（canonical_key）──
            existing = self._collection.get(ids=[canonical_key])
            if existing and existing["documents"]:
                existing_meta = {}
                if existing.get("metadatas"):
                    first_meta = existing["metadatas"][0]
                    if isinstance(first_meta, dict):
                        existing_meta = first_meta
                if is_active(
                    existing_meta,
                    importance_threshold=config.importance_threshold,
                ):
                    merged_metadata = self._merge_existing_metadata(existing_meta, metadata)
                    self._collection.update(
                        ids=[canonical_key],
                        documents=[clean_content[:self.MAX_CONTENT_CHARS]],
                        metadatas=[merged_metadata],
                    )
                    return canonical_key
                canonical_key = (
                    f"{canonical_key}_"
                    f"{hashlib.md5(f'{memory_id}:{created}'.encode()).hexdigest()[:8]}"
                )
        except Exception:
            pass  # 首次写入或查询失败，走正常 add 流程

        # Only after the new record is ready do we retire the previous active
        # versions. This keeps the current fact queryable if add() fails.
        self._collection.add(
            ids=[canonical_key],
            documents=[clean_content[: self.MAX_CONTENT_CHARS]],
            metadatas=[metadata],
        )
        if active_entity_records:
            try:
                self._collection.update(
                    ids=[record["storage_id"] for record in active_entity_records],
                    metadatas=[
                        superseded_metadata(superseded_by=memory_id)
                        for _ in active_entity_records
                    ],
                )
            except Exception:
                # Roll back the uncommitted new version so retrieval cannot
                # expose two active facts after a partial update failure.
                self._collection.delete(ids=[canonical_key])
                raise
        return canonical_key

    async def search_handler(self, params: Dict[str, Any], context: Any = None) -> List[Dict[str, Any]]:
        params = params or {}
        context_map = context if isinstance(context, dict) else {}
        tool_context = context_map.get("_tool_context")

        def _ctx_value(key: str) -> str:
            value = context_map.get(key)
            if value in (None, "") and tool_context is not None:
                value = getattr(tool_context, key, None)
            return self._clean(value or "")

        context_user_id = _ctx_value("user_id")
        context_tenant_id = _ctx_value("tenant_id") or "default"
        context_conv_id = _ctx_value("conv_id")
        context_doc_id = _ctx_value("doc_id")

        param_user_id = self._clean(params.get("user_id") or "")
        param_tenant_id = self._clean(params.get("tenant_id") or "")
        if context_user_id and param_user_id and param_user_id != context_user_id:
            raise PermissionError("agent_memory_search user_id cannot override request principal")
        if context_tenant_id and param_tenant_id and param_tenant_id != context_tenant_id:
            raise PermissionError("agent_memory_search tenant_id cannot override request principal")

        effective_user_id = context_user_id or param_user_id
        effective_tenant_id = context_tenant_id or param_tenant_id or "default"
        if not effective_user_id:
            raise PermissionError("agent_memory_search requires an authenticated user context")

        effective_conv_id = context_conv_id or self._clean(params.get("conv_id") or "")
        effective_doc_id = context_doc_id or self._clean(params.get("doc_id") or "")
        query = str(params.get("query", ""))
        top_k = int(params.get("top_k", 5))

        if memory_scope_policy_enabled():
            request = MemoryScopeRequest(
                user_id=effective_user_id,
                tenant_id=effective_tenant_id,
                conv_id=effective_conv_id,
                doc_id=effective_doc_id or None,
                explicit_history=bool(params.get("explicit_history", False)),
                allowed_doc_ids=[effective_doc_id] if effective_doc_id else None,
            )
            return await self.search_by_policy_async(
                query=query,
                top_k=top_k,
                scope_request=request,
                include_scopes=params.get("include_scopes"),
                agent_type=params.get("agent_type") or None,
                memory_type=params.get("memory_type") or None,
            )

        return self.search(
            query=query,
            top_k=top_k,
            user_id=effective_user_id,
            tenant_id=effective_tenant_id,
            conv_id=effective_conv_id or None,
            doc_id=effective_doc_id or None,
            agent_type=params.get("agent_type") or None,
            memory_type=params.get("memory_type") or None,
        )

    def search(
        self,
        *,
        query: str,
        top_k: int = 5,
        user_id: Any = _REQUIRED,  # Phase 1 (R-MI01): sentinel 强制必填
        tenant_id: str = "default",
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        agent_type: Optional[str] = None,
        memory_type: Optional[str] = None,
        visibility_scope: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        # Phase 1 (R-MI01): 强制 user_id 检查
        if user_id is _REQUIRED:
            if _strict_isolation_enabled():
                raise ValueError("user_id is required for memory search")
            user_id = None  # 向后兼容：宽松模式下允许不传
        query_text = self._clean(query).strip()
        if not query_text:
            return []

        kwargs: Dict[str, Any] = {
            "query_texts": [query_text],
            "n_results": max(1, int(top_k)),
        }
        where = self._build_where(
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
            doc_id=doc_id,
            agent_type=agent_type,
            memory_type=memory_type,
            visibility_scope=visibility_scope,
        )
        if where:
            kwargs["where"] = where

        results = self._collection.query(**kwargs)
        docs = self._first(results.get("documents"))
        metas = self._first(results.get("metadatas"))
        distances = self._first(results.get("distances"))
        ids = self._first(results.get("ids"))

        items: List[Dict[str, Any]] = []
        now = datetime.now().isoformat()
        config = MemoryConfig.from_env()
        clean_user = self._clean(user_id)
        clean_tenant = self._clean(tenant_id or "default")
        for i, doc in enumerate(docs):
            meta = metas[i] if i < len(metas) and isinstance(metas[i], dict) else {}
            # Defense in depth: never trust a vector backend as the only
            # principal or lifecycle boundary.
            if self._clean(meta.get("user_id")) != clean_user:
                continue
            if self._clean(meta.get("tenant_id") or "default") != clean_tenant:
                continue
            if not is_active(
                meta,
                now=now,
                importance_threshold=config.importance_threshold,
            ):
                continue
            dist = distances[i] if i < len(distances) else None
            score = round(1.0 - float(dist), 4) if isinstance(dist, (int, float)) else None
            memory_id = meta.get("memory_id") or (ids[i] if i < len(ids) else "")
            visibility_scope = meta.get("visibility_scope") or infer_visibility_scope(
                memory_type=str(meta.get("memory_type") or ""),
                source_type=str(meta.get("source_type") or ""),
                doc_id=str(meta.get("source_doc_id") or meta.get("doc_id") or ""),
            )
            items.append({
                "memory_id": memory_id,
                "content": self._clean(doc),
                "score": score,
                "trace_id": meta.get("trace_id", ""),
                "user_id": meta.get("user_id", ""),
                "tenant_id": meta.get("tenant_id", ""),
                "conv_id": meta.get("conv_id", ""),
                "doc_id": meta.get("doc_id", ""),
                "source_conv_id": meta.get("source_conv_id") or meta.get("conv_id", ""),
                "source_doc_id": meta.get("source_doc_id") or meta.get("doc_id", ""),
                "agent_type": meta.get("agent_type", ""),
                "memory_type": meta.get("memory_type", ""),
                "source_type": meta.get("source_type", ""),
                "visibility_scope": visibility_scope,
                "sensitivity": meta.get("sensitivity", ""),
                "policy_version": meta.get("policy_version", ""),
                "confidence": meta.get("confidence", 0.0),
                "importance": meta.get("importance", 0.5),
                "created_at": meta.get("created_at", ""),
                "updated_at": meta.get("updated_at", ""),
                "entity_id": meta.get("entity_id", ""),
                "version": int(self._float(meta.get("version"), 1)),
                "supersedes_id": meta.get("supersedes_id", ""),
                "status": meta.get("status", MemoryStatus.ACTIVE),
                "valid_from": meta.get("valid_from", ""),
                "valid_to": meta.get("valid_to", ""),
                "verified": bool(meta.get("verified", False)),
                "verified_level": meta.get("verified_level", VerifiedLevel.UNVERIFIED_MODEL_OUTPUT),
                "source_priority": meta.get("source_priority", 0),
                "structured": self._loads(meta.get("structured_json", "{}"), {}),
                "evidence": self._loads(meta.get("evidence_json", "[]"), []),
                "tool_trace_ids": self._loads(meta.get("tool_trace_ids_json", "[]"), []),
                "sources": self._loads(meta.get("sources_json", "[]"), []),
                "metadata": dict(meta),
            })
            if len(items) >= max(1, int(top_k)):
                break
        return items

    def search_by_policy(
        self,
        *,
        query: str,
        top_k: int = 5,
        scope_request: MemoryScopeRequest,
        include_scopes: Optional[List[str]] = None,
        agent_type: Optional[str] = None,
        memory_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        allowed = self._policy_ranked_candidates(
            query=query,
            top_k=top_k,
            scope_request=scope_request,
            include_scopes=include_scopes,
            agent_type=agent_type,
            memory_type=memory_type,
        )
        return self._apply_scope_budgets(allowed, top_k=top_k)

    async def search_by_policy_async(
        self,
        *,
        query: str,
        top_k: int = 5,
        scope_request: MemoryScopeRequest,
        include_scopes: Optional[List[str]] = None,
        agent_type: Optional[str] = None,
        memory_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Policy-safe asynchronous search with optional Evo reranking."""
        allowed = self._policy_ranked_candidates(
            query=query,
            top_k=top_k,
            scope_request=scope_request,
            include_scopes=include_scopes,
            agent_type=agent_type,
            memory_type=memory_type,
        )
        try:
            reranked, evo_trace = await self._evo_memory_reranker.rerank(
                query=query,
                items=allowed,
                return_budget=top_k,
            )
        except TypeError as exc:
            # Compatibility for older injected reranker implementations used
            # by extensions/tests. The built-in V3 reranker always accepts
            # return_budget; only retry when the new keyword is unsupported.
            if "return_budget" not in str(exc):
                raise
            reranked, evo_trace = await self._evo_memory_reranker.rerank(
                query=query,
                items=allowed,
            )
        score_rows = {
            str(row.get("segment_id") or ""): row
            for row in evo_trace.get("candidate_scores") or []
        }
        for item in reranked:
            row = score_rows.get(str(item.get("memory_id") or ""), {})
            item["evo_mode"] = self._evo_memory_reranker.config.mode
            item["evo_status"] = evo_trace.get("status", "disabled")
            item["evo_model_id"] = evo_trace.get("model_id", "")
            item["evo_model_revision"] = evo_trace.get("model_revision", "")
            item["evo_model_sha256"] = evo_trace.get("model_sha256", "")
            item["evo_upstream_revision"] = evo_trace.get("upstream_revision", "")
            item["evo_request_hash"] = evo_trace.get("request_hash", "")
            item["evo_duration_ms"] = evo_trace.get("client_duration_ms", 0.0)
            if row:
                item.setdefault("evo_relevance", row.get("score"))
                item.setdefault("evo_rank", row.get("rank"))
            if evo_trace.get("failure_type"):
                item["evo_failure_type"] = evo_trace["failure_type"]
        return self._apply_scope_budgets(reranked, top_k=top_k)

    def _policy_ranked_candidates(
        self,
        *,
        query: str,
        top_k: int,
        scope_request: MemoryScopeRequest,
        include_scopes: Optional[List[str]],
        agent_type: Optional[str],
        memory_type: Optional[str],
    ) -> List[Dict[str, Any]]:
        query_text = self._clean(query).strip()
        if not query_text:
            return []
        policy = MemoryScopePolicy()
        scopes = normalize_scope_list(include_scopes)
        candidate_top_k = max(1, int(top_k)) * max(1, env_int("MEMORY_SCOPE_CANDIDATE_MULTIPLIER", 4))
        candidates = self.search(
            query=query_text,
            top_k=candidate_top_k,
            user_id=scope_request.user_id,
            tenant_id=scope_request.tenant_id,
            agent_type=agent_type,
            memory_type=memory_type,
        )
        allowed: List[Dict[str, Any]] = []
        for item in candidates:
            # Defense in depth: even if a vector backend ignores/partially
            # applies the metadata filter, no cross-principal body may reach
            # the contextual reranker.
            if str(item.get("user_id") or "") != str(scope_request.user_id or ""):
                continue
            if str(item.get("tenant_id") or "default") != str(scope_request.tenant_id or "default"):
                continue
            scope = str(item.get("visibility_scope") or "")
            if scopes is not None and scope not in scopes:
                continue
            if not policy.allow(item, scope_request):
                continue
            ranked = dict(item)
            ranked["rank_score"] = policy.rank(ranked, scope_request)
            ranked["inject_reason"] = policy.inject_reason(ranked, scope_request)
            allowed.append(ranked)
        allowed.sort(key=lambda item: item.get("rank_score", 0.0), reverse=True)
        return allowed

    @staticmethod
    def _apply_scope_budgets(allowed: List[Dict[str, Any]], *, top_k: int) -> List[Dict[str, Any]]:
        budgets = {
            "conversation": max(1, int(top_k)),
            "document": max(0, env_int("MEMORY_DOCUMENT_SCOPE_MAX_ITEMS", 2)),
            "user": max(0, env_int("MEMORY_USER_SCOPE_MAX_ITEMS", 1)),
            "project": max(0, env_int("MEMORY_PROJECT_SCOPE_MAX_ITEMS", 1)),
            "global_template": max(0, env_int("MEMORY_GLOBAL_TEMPLATE_MAX_ITEMS", 1)),
        }
        selected: List[Dict[str, Any]] = []
        counts: Dict[str, int] = {}
        for item in allowed:
            scope = str(item.get("visibility_scope") or "conversation")
            if counts.get(scope, 0) >= budgets.get(scope, 0):
                continue
            selected.append(item)
            counts[scope] = counts.get(scope, 0) + 1
            if len(selected) >= max(1, int(top_k)):
                break
        return selected

    @staticmethod
    def format_context(items: List[Dict[str, Any]], top_k: int = 3) -> str:
        if not items:
            return ""
        parts = ["[Agent memory RAG]"]
        for i, item in enumerate(items[:top_k], start=1):
            content = str(item.get("content", "")).strip()
            if not content:
                continue
            parts.append(
                f"{i}. agent={item.get('agent_type', '')} "
                f"type={item.get('memory_type', '')} "
                f"scope={item.get('visibility_scope', '')} "
                f"source_conv={item.get('source_conv_id', '')} "
                f"source_doc={item.get('source_doc_id', '')} "
                f"verified={item.get('verified_level', '')} "
                f"source={item.get('source_type', '')} "
                f"score={item.get('score', '')}\n"
                f"   {content[:700]}"
            )
        if len(parts) == 1:
            return ""
        parts.append(
            "Use these agent memories as auxiliary context only; prefer document chunks and tool results as primary evidence."
        )
        return "\n".join(parts)

    @classmethod
    def _build_where(
        cls,
        *,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        agent_type: Optional[str] = None,
        memory_type: Optional[str] = None,
        visibility_scope: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        filters: List[Dict[str, Any]] = []
        # Phase 1 (R-MI01): user_id 始终加入过滤（含空字符串以精确匹配 legacy 数据）
        filters.append({"user_id": cls._clean(user_id)})
        filters.append({"tenant_id": cls._clean(tenant_id or "default")})
        for key, value in {
            "conv_id": conv_id,
            "doc_id": doc_id,
            "agent_type": agent_type,
            "memory_type": memory_type,
            "visibility_scope": visibility_scope,
        }.items():
            clean = cls._clean(value).strip()
            if clean:
                filters.append({key: clean})
        return {"$and": filters}

    @staticmethod
    def _make_canonical_key(
        user_id: str,
        visibility_scope: str,
        doc_id: str,
        agent_type: str,
        memory_type: str,
        content: str,
        *,
        tenant_id: str = "default",
        entity_id: str = "",
        version: int = 1,
    ) -> str:
        """生成去重用的 canonical key。"""
        scope_doc = doc_id if doc_id else ""
        fingerprint = hashlib.md5(
            (
                f"{tenant_id}:{user_id}:{visibility_scope}:{memory_type}:"
                f"{entity_id}:{scope_doc}:{agent_type}:{version}:{content[:100]}"
            ).encode()
        ).hexdigest()[:16]
        return f"canon_{fingerprint}"

    @classmethod
    def _build_identity_where(
        cls,
        *,
        tenant_id: str,
        user_id: str,
        visibility_scope: str,
        memory_type: str,
        entity_id: str,
        doc_id: str,
    ) -> Dict[str, Any]:
        filters: List[Dict[str, Any]] = [
            {"tenant_id": cls._clean(tenant_id or "default")},
            {"user_id": cls._clean(user_id)},
            {"visibility_scope": cls._clean(visibility_scope)},
            {"memory_type": cls._clean(memory_type)},
        ]
        if entity_id:
            filters.append({"entity_id": cls._clean(entity_id)})
        else:
            filters.append({"source_doc_id": cls._clean(doc_id)})
        return {"$and": filters}

    @classmethod
    def _matches_identity(
        cls,
        metadata: Dict[str, Any],
        *,
        tenant_id: str,
        user_id: str,
        visibility_scope: str,
        memory_type: str,
        entity_id: str,
        doc_id: str,
    ) -> bool:
        expected = {
            "tenant_id": cls._clean(tenant_id or "default"),
            "user_id": cls._clean(user_id),
            "visibility_scope": cls._clean(visibility_scope),
            "memory_type": cls._clean(memory_type),
        }
        if entity_id:
            expected["entity_id"] = cls._clean(entity_id)
        else:
            expected["source_doc_id"] = cls._clean(doc_id)
        return all(cls._clean(metadata.get(key)) == value for key, value in expected.items())

    def _get_scoped_records(
        self,
        *,
        tenant_id: str,
        user_id: str,
        visibility_scope: str,
        memory_type: str,
        entity_id: str,
        doc_id: str,
    ) -> List[Dict[str, Any]]:
        where = self._build_identity_where(
            tenant_id=tenant_id,
            user_id=user_id,
            visibility_scope=visibility_scope,
            memory_type=memory_type,
            entity_id=entity_id,
            doc_id=doc_id,
        )
        try:
            data = self._collection.get(where=where)
        except TypeError:
            data = self._collection.get()
        ids = list((data or {}).get("ids") or [])
        documents = list((data or {}).get("documents") or [])
        metadatas = list((data or {}).get("metadatas") or [])
        records: List[Dict[str, Any]] = []
        for index, storage_id in enumerate(ids):
            metadata = metadatas[index] if index < len(metadatas) and isinstance(metadatas[index], dict) else {}
            if not self._matches_identity(
                metadata,
                tenant_id=tenant_id,
                user_id=user_id,
                visibility_scope=visibility_scope,
                memory_type=memory_type,
                entity_id=entity_id,
                doc_id=doc_id,
            ):
                continue
            records.append({
                "storage_id": str(storage_id),
                "document": documents[index] if index < len(documents) else "",
                "metadata": metadata,
            })
        return records

    @classmethod
    def _merge_existing_metadata(
        cls,
        existing: Dict[str, Any],
        new: Dict[str, Any],
    ) -> Dict[str, Any]:
        if not existing:
            return new
        merged = dict(new)
        for key in (
            "memory_id",
            "user_id",
            "tenant_id",
            "source_conv_id",
            "source_doc_id",
            "visibility_scope",
            "sensitivity",
            "policy_version",
            "created_at",
        ):
            value = existing.get(key)
            if value not in (None, ""):
                merged[key] = value
        merged["confidence"] = max(
            cls._float(existing.get("confidence"), 0.0),
            cls._float(new.get("confidence"), 0.0),
        )
        merged["importance"] = min(
            1.0,
            max(cls._float(existing.get("importance"), 0.5), cls._float(new.get("importance"), 0.5)) + 0.05,
        )
        merged["source_priority"] = max(
            int(cls._float(existing.get("source_priority"), 0)),
            int(cls._float(new.get("source_priority"), 0)),
        )
        merged["verified_level"] = cls._max_verified_level(
            str(existing.get("verified_level") or ""),
            str(new.get("verified_level") or ""),
        )
        merged["verified"] = bool(existing.get("verified")) or bool(new.get("verified"))
        merged["last_seen_at"] = new.get("created_at", "")
        merged["sources_json"] = json.dumps(
            cls._merge_sources(existing.get("sources_json"), new.get("sources_json")),
            ensure_ascii=False,
            default=str,
        )
        return merged

    @classmethod
    def _merge_sources(cls, existing_json: Any, new_json: Any) -> List[Dict[str, Any]]:
        sources: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for raw in (existing_json, new_json):
            loaded = cls._loads(raw, [])
            if isinstance(loaded, dict):
                loaded = [loaded]
            if not isinstance(loaded, list):
                continue
            for item in loaded:
                if not isinstance(item, dict):
                    continue
                key = "|".join([
                    str(item.get("trace_id") or ""),
                    str(item.get("source_conv_id") or ""),
                    str(item.get("source_doc_id") or ""),
                    str(item.get("created_at") or ""),
                ])
                if key in seen:
                    continue
                seen.add(key)
                sources.append(item)
        return sources[-10:]

    @staticmethod
    def _max_verified_level(left: str, right: str) -> str:
        order = {
            VerifiedLevel.UNVERIFIED_MODEL_OUTPUT: 0,
            VerifiedLevel.EVIDENCE_BOUND: 1,
            VerifiedLevel.TOOL_VERIFIED: 2,
            VerifiedLevel.HUMAN_VERIFIED: 3,
        }
        return left if order.get(left, 0) >= order.get(right, 0) else right

    @staticmethod
    def _float(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def cleanup_expired(self) -> int:
        """Deprecated compatibility shim; stores do not decide deletion.

        Call ``MemoryManager.run_eviction_cycle`` (normally through
        ``MemoryMaintenanceWorker``) so protection and retention policy are
        applied before any physical deletion.
        """
        logger.warning(
            "AgentMemoryStore.cleanup_expired ignored; use MemoryMaintenanceWorker"
        )
        return 0

    def mark_deprecated(self, memory_id: str, reason: str = "") -> bool:
        """标记记忆为废弃（不物理删除）。

        Phase S4 (R-S04): 用户反馈错误信息或手动纠正时调用。
        被标记的记录在 search() 中自动过滤，但仍可通过 get() 获取。

        Args:
            memory_id: 要标记的记忆 ID
            reason: 废弃原因（如"用户反馈城市信息错误"）

        Returns:
            True 如果标记成功
        """
        try:
            now = datetime.now().isoformat()
            self._collection.update(
                ids=[memory_id],
                metadatas=[{
                    "status": MemoryStatus.DEPRECATED,
                    "is_deprecated": "true",
                    "deprecated_reason": self._clean(reason),
                    "deprecated_at": now,
                    "valid_to": now,
                    "updated_at": now,
                }],
            )
            logger.info("agent_memory marked deprecated: id=%s reason=%s", memory_id, reason[:100])
            return True
        except Exception as ex:
            logger.warning("agent_memory mark_deprecated failed: id=%s error=%s", memory_id, ex)
            return False

    # ── Phase 2 (R-MI02): GDPR 批量删除 ──────────────────────────────────

    def delete_by_user_id(self, user_id: str, *,
                          tenant_id: str = "default",
                          hard: bool = False,
                          audit_user: str = "") -> Dict[str, int]:
        """按 user_id 删除所有记忆。

        Args:
            user_id: 要删除的用户 ID
            hard: True=物理删除，False=软删除（标记 is_deleted=true）
            audit_user: 执行删除操作的管理员 ID

        Returns:
            {'marked': N, 'deleted': N}
        """
        clean_user = self._clean(user_id)
        clean_tenant = self._clean(tenant_id or "default")
        where = {"$and": [{"tenant_id": clean_tenant}, {"user_id": clean_user}]}
        if hard:
            self._collection.delete(where=where)
            logger.info(
                "GDPR_DELETE tenant_id=%s user_id=%s hard=true audit_user=%s count=unknown",
                clean_tenant, clean_user, audit_user,
            )
            return {'marked': 0, 'deleted': -1}
        else:
            results = self._collection.get(where=where)
            ids = results.get("ids", []) if results else []
            if ids:
                now = datetime.now().isoformat()
                self._collection.update(
                    ids=ids,
                    metadatas=[{
                        "is_deleted": "true",
                        "status": MemoryStatus.SOFT_DELETED,
                        "deleted_at": now,
                        "deleted_by": self._clean(audit_user),
                        "updated_at": now,
                    }] * len(ids),
                )
            logger.info(
                "GDPR_DELETE user_id=%s hard=false audit_user=%s marked=%d",
                clean_user, audit_user, len(ids),
            )
            return {'marked': len(ids), 'deleted': 0}

    def delete_by_tenant_id(self, tenant_id: str, *,
                            hard: bool = False,
                            audit_user: str = "") -> Dict[str, int]:
        """按 tenant_id 删除所有记忆。与 delete_by_user_id 逻辑一致。"""
        clean_tenant = self._clean(tenant_id)
        if hard:
            self._collection.delete(where={"tenant_id": clean_tenant})
            logger.info("GDPR_DELETE tenant_id=%s hard=true audit_user=%s count=unknown", clean_tenant, audit_user)
            return {'marked': 0, 'deleted': -1}
        else:
            results = self._collection.get(where={"tenant_id": clean_tenant})
            ids = results.get("ids", []) if results else []
            if ids:
                now = datetime.now().isoformat()
                self._collection.update(
                    ids=ids,
                    metadatas=[{
                        "is_deleted": "true",
                        "deleted_at": now,
                        "deleted_by": self._clean(audit_user),
                    }] * len(ids),
                )
            logger.info(
                "GDPR_DELETE tenant_id=%s hard=false audit_user=%s marked=%d",
                clean_tenant, audit_user, len(ids),
            )
            return {'marked': len(ids), 'deleted': 0}

    def restore_by_user_id(self, user_id: str, *, tenant_id: str = "default") -> int:
        """恢复软删除的用户记忆（清除 is_deleted 标记）。返回恢复条数。"""
        clean_user = self._clean(user_id)
        clean_tenant = self._clean(tenant_id or "default")
        results = self._collection.get(where={"$and": [
            {"tenant_id": clean_tenant},
            {"user_id": clean_user},
            {"is_deleted": "true"},
        ]})
        ids = results.get("ids", []) if results else []
        if ids:
            self._collection.update(
                ids=ids,
                metadatas=[{
                    "is_deleted": "false",
                    "status": MemoryStatus.ACTIVE,
                    "deleted_at": "",
                    "deleted_by": "",
                    "updated_at": datetime.now().isoformat(),
                }] * len(ids),
            )
        logger.info("GDPR_RESTORE user_id=%s restored=%d", clean_user, len(ids))
        return len(ids)

    @staticmethod
    def _first(value: Any) -> List[Any]:
        if isinstance(value, list) and value and isinstance(value[0], list):
            return value[0]
        return []

    @staticmethod
    def _make_id(
        *,
        trace_id: str,
        user_id: str,
        conv_id: str,
        doc_id: str,
        agent_type: str,
        memory_type: str,
        content: str,
        created_at: str,
    ) -> str:
        raw = "|".join([
            trace_id,
            user_id,
            conv_id,
            doc_id,
            agent_type,
            memory_type,
            content[:240],
            created_at,
        ])
        return f"agentmem_{hashlib.md5(raw.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _loads(value: Any, fallback: Any) -> Any:
        if not isinstance(value, str) or not value:
            return fallback
        try:
            return json.loads(value)
        except Exception:
            return fallback

    @staticmethod
    def _clean(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")
