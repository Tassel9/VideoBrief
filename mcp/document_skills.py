from __future__ import annotations

import json
import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.document_text_extractor import extract_document_text
from core.llm_client import AsyncLLMClient
from mcp.document_knowledge_base import DocumentKnowledgeBase
from mcp.rag_retrieval_policy import (
    RagOnlineAlignmentConfig,
    RagRetrievalPolicy,
    classify_answerability,
    compare_rankings,
    normalize_item,
)
from mcp.sag_retrieval import (
    SagRetrievalClient,
    SagRetrievalError,
    SagRetrievalScope,
    sag_result_ids,
)
from mcp.tool_manager import MCPToolManager, Tool, ToolResult
from storage.document_store import DocumentStore

logger = logging.getLogger(__name__)


# MM-RAG03: 模块级媒体白名单过滤 helper（供 _hybrid_search BM25 路径复用）
def _filter_media_items_by_whitelist(
    items: List[Dict[str, Any]],
    allowed_media_ids: Optional[List[str]],
    *,
    enforce_media_scope: bool,
) -> List[Dict[str, Any]]:
    """对 source_type=media_extraction 的 item 执行会话媒体白名单过滤。"""
    if not enforce_media_scope:
        return items

    allowed = {
        str(item).strip()
        for item in (allowed_media_ids or [])
        if str(item).strip()
    }
    filtered: List[Dict[str, Any]] = []
    for item in items:
        meta = item.get("metadata") or {}
        source_type = item.get("source_type") or meta.get("source_type")
        if source_type != "media_extraction":
            filtered.append(item)
            continue

        media_id = str(item.get("media_id") or meta.get("media_id") or "")
        if media_id in allowed:
            filtered.append(item)
    return filtered


class DocumentSkillService:
    """Handlers for DocFlow AI Skills."""

    def __init__(
        self,
        *,
        store: DocumentStore,
        knowledge_base: DocumentKnowledgeBase,
        api_key: str,
        model: str,
        base_url: Optional[str] = None,
    ):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = AsyncLLMClient(**kwargs)
        self._model = model
        self._store = store
        self._kb = knowledge_base
        self._bm25_index = None
        self._rag_index_version = "uninitialized"
        self._rag_alignment = RagOnlineAlignmentConfig.from_env()
        self._rag_policy = RagRetrievalPolicy()
        self._sag_retrieval = SagRetrievalClient.from_env()
        self.refresh_hybrid_index()

    async def warmup_reranker(self) -> Dict[str, Any]:
        """Preload the optional local reranker during application startup."""
        return await self._rag_policy.cross_encoder_reranker.warmup_async()

    async def search_handler(self, params: Dict[str, Any], context: Any) -> Any:
        query = str(params.get("query") or self._context_value(context, "message") or "").strip()
        top_k = int(params.get("top_k", 5))
        candidate_k = int(params.get("candidate_k") or 0) or None
        doc_id = params.get("doc_id") or self._context_value(context, "doc_id") or None
        mode = str(params.get("retrieval_mode") or params.get("mode") or "hybrid").strip()
        user_id = self._context_value(context, "user_id") or params.get("user_id") or None
        tenant_id = self._context_value(context, "tenant_id") or params.get("tenant_id") or None
        conv_id = self._context_value(context, "conv_id") or params.get("conv_id") or None
        allowed_doc_ids = self._context_list(context, "session_doc_ids")
        allowed_media_ids = self._context_list(context, "session_media_ids")
        if not doc_id and conv_id and not allowed_doc_ids:
            list_session_document_ids = getattr(getattr(self, "_store", None), "list_session_document_ids", None)
            if callable(list_session_document_ids):
                allowed_doc_ids = list_session_document_ids(
                    user_id=str(user_id or ""),
                    tenant_id=str(tenant_id or "default"),
                    conv_id=str(conv_id or ""),
                )
        if not doc_id and conv_id and not allowed_doc_ids and not allowed_media_ids:
            return []
        self._assert_document_access(
            doc_id=str(doc_id) if doc_id else None,
            user_id=str(user_id) if user_id else "",
            tenant_id=str(tenant_id) if tenant_id else "default",
            conv_id=str(conv_id) if conv_id else "",
        )
        if getattr(self, "_bm25_index", None) is not None and mode != "vector":
            try:
                return await self._hybrid_search(
                    query=query,
                    top_k=top_k,
                    candidate_k=candidate_k,
                    doc_id=doc_id,
                    mode=mode,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    conv_id=conv_id,
                    allowed_doc_ids=allowed_doc_ids,
                    allowed_media_ids=allowed_media_ids,
                    context=context,
                )
            except Exception:
                logger.warning("doc_search hybrid failed, falling back to vector search", exc_info=True)
        search_kwargs: Dict[str, Any] = {"query": query, "top_k": top_k, "doc_id": doc_id}
        if not doc_id:
            search_kwargs.update({
                "user_id": user_id,
                "tenant_id": tenant_id,
                "conv_id": None,
                "allowed_doc_ids": allowed_doc_ids,
                "allowed_media_ids": allowed_media_ids,
            })
        try:
            return self._kb.search(**search_kwargs)
        except TypeError:
            return self._kb.search(query=query, top_k=top_k, doc_id=doc_id)

    async def table_query_handler(self, params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        """Run deterministic lookup/filter/aggregate over an authorized XLSX document."""
        from mcp.spreadsheet_query import query_spreadsheet_chunks

        query = str(params.get("query") or self._context_value(context, "message") or "").strip()
        doc_id = str(params.get("doc_id") or self._context_value(context, "doc_id") or "").strip()
        if not query or not doc_id:
            raise ValueError("doc_table_query requires query and doc_id")
        user_id = str(self._context_value(context, "user_id") or params.get("user_id") or "")
        tenant_id = str(self._context_value(context, "tenant_id") or params.get("tenant_id") or "default")
        conv_id = str(self._context_value(context, "conv_id") or params.get("conv_id") or "")
        self._assert_document_access(
            doc_id=doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )
        chunks: List[Dict[str, Any]] = []
        artifact_state: Dict[str, Any] = {}
        get_artifact = getattr(self._store, "get_document_artifact", None)
        artifact = get_artifact(doc_id, "workbook_mysql") if callable(get_artifact) else None
        if artifact:
            if str(artifact.get("tenant_id") or "") != tenant_id:
                raise PermissionError("workbook artifact tenant mismatch")
            from storage.workbook_artifact import load_workbook_chunks
            chunks, artifact_state = load_workbook_chunks(str(artifact.get("path") or ""))
            if chunks and artifact_state.get("manifest"):
                chunks[0].setdefault("metadata", {})["workbook_manifest"] = artifact_state["manifest"]
        if not chunks:
            chunks = self._kb.get_all_documents(doc_id=doc_id)
        result = query_spreadsheet_chunks(
            query,
            chunks,
            max_rows=int(params.get("max_rows", 50)),
            operation=str(params.get("operation") or ""),
        )
        if artifact_state.get("truncated"):
            result["truncated"] = True
            result.setdefault("warnings", []).append("Workbook artifact query row limit was reached.")
            if result.get("operation") not in {"cell_lookup", "row_filter"}:
                result["answerability"] = "insufficient"
                result["reason_code"] = "partial_workbook_artifact"
                result["reason"] = "partial_workbook_artifact"
        result["artifact_schema_version"] = artifact_state.get("schema_version")
        result["source_checksum"] = artifact_state.get("source_checksum")
        return result

    def refresh_hybrid_index(self) -> bool:
        """Rebuild the documents BM25 index used by doc_search hybrid retrieval."""
        enabled = os.getenv("HYBRID_RETRIEVAL_ENABLED", "true").lower() not in {"0", "false", "no"}
        if not enabled:
            self._bm25_index = None
            self._rag_index_version = "hybrid-disabled"
            return False
        try:
            from mcp.bm25_index import BM25Index

            documents = self._kb.get_all_documents()
            if not documents:
                self._bm25_index = None
                self._rag_index_version = "empty"
                return False
            index_path = os.getenv("DOCUMENT_BM25_INDEX_PATH", "./data/bm25/documents")
            bm25_index = BM25Index(index_path)
            bm25_index.build(documents)
            self._bm25_index = bm25_index
            canonical = json.dumps(documents, ensure_ascii=False, sort_keys=True, default=str)
            self._rag_index_version = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            logger.info("doc_search BM25 index refreshed: %s chunks", len(documents))
            return True
        except Exception:
            self._bm25_index = None
            self._rag_index_version = "unavailable"
            logger.warning("doc_search BM25 index refresh failed; vector search remains available", exc_info=True)
            return False

    def rag_cache_identity(self) -> Dict[str, str]:
        policy = getattr(self, "_rag_policy", None)
        alignment = getattr(self, "_rag_alignment", None)
        config = getattr(policy, "config", None)
        evo_config = getattr(getattr(policy, "evo_reranker", None), "config", None)
        return {
            "_rag_policy_version": getattr(config, "policy_version", "control"),
            "_rag_policy_config_hash": (
                config.config_hash() if callable(getattr(config, "config_hash", None)) else "unknown"
            ),
            "_rag_alignment_mode": getattr(alignment, "mode", "disabled"),
            "_rag_index_version": str(getattr(self, "_rag_index_version", "unknown")),
            "_evo_document_mode": getattr(evo_config, "mode", "disabled"),
            "_evo_document_config_hash": (
                evo_config.config_hash()
                if callable(getattr(evo_config, "config_hash", None))
                else "disabled"
            ),
        }

    async def _hybrid_search(
        self,
        *,
        query: str,
        top_k: int,
        candidate_k: Optional[int] = None,
        doc_id: Optional[str],
        mode: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
        context: Any = None,
    ) -> List[Dict[str, Any]]:
        from mcp.hybrid_retriever import HybridRetriever

        hybrid_mode = mode if mode in {"hybrid", "semantic_only", "lexical_only"} else "hybrid"
        requested_top_k = max(int(top_k or 5), 1)
        recall_k = max(requested_top_k * 3, requested_top_k)
        # MM-RAG03: 媒体作用域语义（有 conv_id 表示会话上下文，强制媒体白名单）
        media_scope_enforced = bool(conv_id)
        scoped_allowed_media = allowed_media_ids if media_scope_enforced else None
        scoped_allowed_docs = allowed_doc_ids

        async def legacy_vector_search(q: str, k: int) -> List[Dict[str, Any]]:
            items = await self._kb.search_with_scores(
                q,
                top_k=k,
                doc_id=doc_id,
                user_id=None if doc_id else user_id,
                tenant_id=None if doc_id else tenant_id,
                conv_id=None,
                allowed_doc_ids=None if doc_id else scoped_allowed_docs,
                allowed_media_ids=scoped_allowed_media,
            )
            if doc_id:
                items = [
                    item for item in items
                    if str((item.get("metadata") or {}).get("doc_id") or item.get("doc_id") or "") == str(doc_id)
                ]
                return _filter_media_items_by_whitelist(
                    items,
                    scoped_allowed_media,
                    enforce_media_scope=media_scope_enforced,
                )
            if user_id or tenant_id or conv_id or scoped_allowed_docs or scoped_allowed_media:
                items = [
                    item for item in items
                    if self._item_matches_scope(
                        item,
                        user_id=user_id,
                        tenant_id=tenant_id,
                        conv_id=conv_id,
                        allowed_doc_ids=scoped_allowed_docs,
                        allowed_media_ids=scoped_allowed_media,
                    )
                ]
            return items

        sag_client = getattr(self, "_sag_retrieval", None)
        if sag_client is None:
            sag_client = SagRetrievalClient.from_env()
            self._sag_retrieval = sag_client
        sag_scope = SagRetrievalScope.build(
            tenant_id=tenant_id or "default",
            user_id=user_id,
            conv_id=conv_id,
            explicit_doc_id=str(doc_id or ""),
            allowed_doc_ids=scoped_allowed_docs,
            allowed_media_ids=scoped_allowed_media,
        )
        sag_runtime_trace: Dict[str, Any] = {
            "mode": sag_client.config.mode,
            "strategy": sag_client.config.default_strategy,
            "scope_fingerprint": sag_scope.fingerprint(),
            "fallback": False,
        }

        async def sag_vector_search(q: str, k: int) -> List[Dict[str, Any]]:
            try:
                items = await sag_client.search(
                    query=q,
                    scope=sag_scope,
                    top_k=k,
                    strategy=sag_client.config.default_strategy,
                )
                sag_runtime_trace["candidate_chunk_ids"] = sag_result_ids(items)
                return self._kb.hydrate_sag_results(
                    items,
                    tenant_id=sag_scope.tenant_id,
                    user_id=sag_scope.user_id,
                    explicit_doc_id=sag_scope.explicit_doc_id,
                    allowed_doc_ids=list(sag_scope.allowed_doc_ids),
                    allowed_media_ids=list(sag_scope.allowed_media_ids),
                )
            except (SagRetrievalError, ValueError) as exc:
                sag_runtime_trace.update({
                    "fallback": bool(sag_client.config.fallback_to_legacy),
                    "error_type": type(exc).__name__,
                })
                if not sag_client.config.fallback_to_legacy:
                    raise
                logger.warning("SAG retrieval failed; using scoped legacy vector fallback", exc_info=True)
                return await legacy_vector_search(q, k)

        vector_search = (
            sag_vector_search
            if sag_client.config.mode in {"shadow", "enforce"}
            else legacy_vector_search
        )

        def bm25_search(q: str, k: int) -> List[Dict[str, Any]]:
            if self._bm25_index is None:
                return []
            def metadata_allowed(metadata: Dict[str, Any]) -> bool:
                item = {"metadata": metadata}
                if doc_id:
                    if str(metadata.get("doc_id") or "") != str(doc_id):
                        return False
                    return bool(_filter_media_items_by_whitelist(
                        [item],
                        scoped_allowed_media,
                        enforce_media_scope=media_scope_enforced,
                    ))
                return self._item_matches_scope(
                    item,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    conv_id=conv_id,
                    allowed_doc_ids=scoped_allowed_docs,
                    allowed_media_ids=scoped_allowed_media,
                )

            try:
                items = self._bm25_index.search(q, top_k=k, metadata_filter=metadata_allowed)
            except TypeError:
                # Compatibility for injected legacy/test indexes; the built-in
                # BM25Index always filters before scoring and Top-K truncation.
                items = [
                    item for item in self._bm25_index.search(q, top_k=k)
                    if metadata_allowed(dict(item.get("metadata") or {}))
                ]
            if doc_id:
                items = [
                    item for item in items
                    if str((item.get("metadata") or {}).get("doc_id") or "") == str(doc_id)
                ]
                # MM-RAG03: doc_id 路径 BM25 也做媒体白名单过滤
                items = _filter_media_items_by_whitelist(
                    items,
                    scoped_allowed_media,
                    enforce_media_scope=media_scope_enforced,
                )
            elif user_id or tenant_id or conv_id or scoped_allowed_docs or scoped_allowed_media:
                items = [
                    item for item in items
                    if self._item_matches_scope(
                        item,
                        user_id=user_id,
                        tenant_id=tenant_id,
                        conv_id=conv_id,
                        allowed_doc_ids=scoped_allowed_docs,
                        allowed_media_ids=scoped_allowed_media,
                    )
                ]
            return items

        async def control_search() -> List[Dict[str, Any]]:
            retriever = HybridRetriever(
                vector_search=legacy_vector_search,
                bm25_search=bm25_search,
                mode=hybrid_mode,
            )
            results = await retriever.search(query, top_k=recall_k, mode=hybrid_mode)
            return results[:requested_top_k]

        async def evo_context_loader(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            """Hydrate only already-authorized candidate documents for ordered context."""
            doc_ids: List[str] = []
            for candidate in candidates:
                meta = candidate.get("metadata") or {}
                candidate_doc_id = str(candidate.get("doc_id") or meta.get("doc_id") or "")
                if candidate_doc_id and candidate_doc_id not in doc_ids:
                    doc_ids.append(candidate_doc_id)
                if len(doc_ids) >= 4:
                    break
            hydrated: List[Dict[str, Any]] = []
            for candidate_doc_id in doc_ids:
                for item in self._kb.get_all_documents(doc_id=candidate_doc_id):
                    meta = item.get("metadata") or {}
                    if str(meta.get("doc_id") or "") != candidate_doc_id:
                        continue
                    if doc_id:
                        if candidate_doc_id != str(doc_id):
                            continue
                        if not _filter_media_items_by_whitelist(
                            [item],
                            scoped_allowed_media,
                            enforce_media_scope=media_scope_enforced,
                        ):
                            continue
                    elif not self._item_matches_scope(
                        item,
                        user_id=user_id,
                        tenant_id=tenant_id,
                        conv_id=conv_id,
                        allowed_doc_ids=scoped_allowed_docs,
                        allowed_media_ids=scoped_allowed_media,
                    ):
                        continue
                    hydrated.append(item)
            return hydrated

        alignment = getattr(self, "_rag_alignment", None)
        if alignment is None:
            alignment = RagOnlineAlignmentConfig.from_env()
            self._rag_alignment = alignment
        policy = getattr(self, "_rag_policy", None)
        if policy is None:
            policy = RagRetrievalPolicy()
            self._rag_policy = policy

        if sag_client.config.mode == "shadow":
            control = await control_search()
            control_answerability, control_reason = classify_answerability(control, query=query)
            try:
                treatment, trace = await policy.search(
                    query=query,
                    top_k=requested_top_k,
                    vector_search=vector_search,
                    bm25_search=bm25_search,
                    requested_mode=hybrid_mode,
                    evo_context_loader=evo_context_loader,
                    candidate_k=candidate_k,
                    single_document_scope=bool(doc_id),
                )
                trace.update({
                    "alignment_mode": "sag_shadow",
                    "selected_path": "control",
                    "answerability": control_answerability,
                    "answerability_reason": control_reason,
                    "sag": sag_runtime_trace,
                    "shadow_diff": compare_rankings(control, treatment),
                })
            except Exception as exc:
                logger.warning("doc_search SAG shadow failed", exc_info=True)
                trace = {
                    "schema_version": "1.0",
                    "alignment_mode": "sag_shadow",
                    "selected_path": "control",
                    "policy_version": policy.config.policy_version,
                    "sag": sag_runtime_trace,
                    "treatment_error": f"{type(exc).__name__}: {exc}",
                }
            self._record_retrieval_trace(context, trace)
            return [self._format_search_item(item) for item in control]

        if sag_client.config.mode == "enforce":
            treatment, trace = await policy.search(
                query=query,
                top_k=requested_top_k,
                vector_search=vector_search,
                bm25_search=bm25_search,
                requested_mode=hybrid_mode,
                evo_context_loader=evo_context_loader,
                candidate_k=candidate_k,
                single_document_scope=bool(doc_id),
            )
            trace.update({
                "alignment_mode": "sag_enforce",
                "selected_path": "treatment",
                "sag": sag_runtime_trace,
            })
            self._record_retrieval_trace(context, trace)
            return [self._format_search_item(item) for item in treatment]

        if alignment.mode == "disabled":
            control = await control_search()
            answerability, answerability_reason = classify_answerability(control, query=query)
            self._record_retrieval_trace(context, {
                "schema_version": "1.0",
                "alignment_mode": alignment.mode,
                "selected_path": "control",
                "policy_version": policy.config.policy_version,
                "answerability": answerability,
                "answerability_reason": answerability_reason,
                "control_chunk_ids": [normalize_item(item)["chunk_id"] for item in control],
            })
            return [self._format_search_item(item) for item in control]

        if alignment.mode == "shadow":
            control = await control_search()
            control_answerability, control_reason = classify_answerability(control, query=query)
            try:
                treatment, trace = await policy.search(
                    query=query,
                    top_k=requested_top_k,
                    vector_search=vector_search,
                    bm25_search=bm25_search,
                    requested_mode=hybrid_mode,
                    evo_context_loader=evo_context_loader,
                    candidate_k=candidate_k,
                    single_document_scope=bool(doc_id),
                )
                trace.update({
                    "alignment_mode": alignment.mode,
                    "selected_path": "control",
                    "answerability": control_answerability,
                    "answerability_reason": control_reason,
                    "shadow_diff": compare_rankings(control, treatment),
                })
            except Exception as exc:
                logger.warning("doc_search retrieval policy shadow failed", exc_info=True)
                trace = {
                    "schema_version": "1.0",
                    "alignment_mode": alignment.mode,
                    "selected_path": "control",
                    "policy_version": policy.config.policy_version,
                    "treatment_error": f"{type(exc).__name__}: {exc}",
                }
            self._record_retrieval_trace(context, trace)
            return [self._format_search_item(item) for item in control]

        treatment, trace = await policy.search(
            query=query,
            top_k=requested_top_k,
            vector_search=vector_search,
            bm25_search=bm25_search,
            requested_mode=hybrid_mode,
            evo_context_loader=evo_context_loader,
            candidate_k=candidate_k,
            single_document_scope=bool(doc_id),
        )
        trace.update({
            "alignment_mode": alignment.mode,
            "selected_path": "treatment",
        })
        self._record_retrieval_trace(context, trace)
        return [self._format_search_item(item) for item in treatment]

    @staticmethod
    def _record_retrieval_trace(context: Any, trace: Dict[str, Any]) -> None:
        """Attach a bounded retrieval trace to the request without result bodies."""
        targets: List[Dict[str, Any]] = []
        if isinstance(context, dict):
            route_trace = context.setdefault("route_trace", {})
            if isinstance(route_trace, dict):
                targets.append(route_trace)
            tool_context = context.get("_tool_context")
        else:
            tool_context = context
        request = getattr(tool_context, "request", None)
        request_trace = getattr(request, "route_trace", None)
        if isinstance(request_trace, dict) and all(request_trace is not item for item in targets):
            targets.append(request_trace)
        for target in targets:
            target["rag_retrieval"] = trace

    async def summarize_handler(self, params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        content = self._content_from_params(params, max_chars=8000)
        prompt = f"""你是文档处理助手。请对下面文档生成结构化摘要，返回 JSON。

要求：
1. summary 用 2-4 句话概括核心内容。
2. key_points 提炼 3-6 个要点。
3. todos 提炼文档中的待办事项，没有则为空数组。

文档：
{content}

返回格式：
{{"summary":"...","key_points":["..."],"todos":["..."]}}"""
        raw = await self._call_llm(prompt, max_tokens=800)
        data = self._json_or_fallback(raw, fallback_key="summary")

        doc_id = params.get("doc_id")
        if doc_id and data.get("summary"):
            self._store.update_document(str(doc_id), summary=str(data["summary"]))
        return data

    async def keywords_handler(self, params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        content = self._content_from_params(params, max_chars=8000)
        prompt = f"""你是文档信息抽取助手。请从下面文档抽取关键词、实体和主题，返回 JSON。

文档：
{content}

返回格式：
{{"keywords":["..."],"entities":["..."],"topics":["..."]}}"""
        raw = await self._call_llm(prompt, max_tokens=600)
        data = self._json_or_fallback(raw, fallback_key="keywords")

        doc_id = params.get("doc_id")
        if doc_id:
            self._store.update_document(
                str(doc_id),
                keywords_json=json.dumps(data, ensure_ascii=False),
            )
        return data

    async def proofread_handler(self, params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        content = self._content_from_params(params, max_chars=8000)
        prompt = f"""你是文档校对助手。请检查下面文本中的错别字、病句、表达不清和格式问题，返回 JSON。

文本：
{content}

返回格式：
{{"issues":[{{"type":"...","source":"...","suggestion":"..."}}],"rewritten":"...","suggestions":["..."]}}"""
        raw = await self._call_llm(prompt, max_tokens=1000)
        return self._json_or_fallback(raw, fallback_key="rewritten")

    def _content_from_params(self, params: Dict[str, Any], max_chars: int = 8000) -> str:
        content = str(params.get("content") or "").strip()
        if content:
            return self._clean(content[:max_chars])

        doc_id = params.get("doc_id")
        if not doc_id:
            raise ValueError("doc_id 或 content 至少需要提供一个")

        doc = self._store.get_document(str(doc_id))
        if not doc:
            raise ValueError(f"文档不存在: {doc_id}")

        path = Path(str(doc["file_path"]))
        if not path.exists():
            raise ValueError(f"文档文件不存在: {path}")
        return self._clean(extract_document_text(path, str(doc.get("file_type") or ""))[:max_chars])

    async def _call_llm(self, prompt: str, max_tokens: int = 800) -> str:
        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=max_tokens,
            temperature=0.0,
            messages=[{"role": "user", "content": self._clean(prompt)}],
        )
        return resp.content[0].text

    @staticmethod
    def _json_or_fallback(raw: str, fallback_key: str) -> Dict[str, Any]:
        try:
            start, end = raw.find("{"), raw.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(raw[start:end])
        except Exception:
            logger.warning("Document skill JSON parse failed, returning raw text")
        return {fallback_key: raw.strip()}

    @staticmethod
    def _clean(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")

    @staticmethod
    def _format_search_item(item: Dict[str, Any]) -> Dict[str, Any]:
        meta = dict(item.get("metadata") or {})
        formatted = {
            "doc_id": meta.get("doc_id", ""),
            "title": meta.get("title", ""),
            "file_type": meta.get("file_type", ""),
            "content": item.get("content", ""),
            "score": item.get("score", 0.0),
            "raw_similarity_score": item.get("raw_similarity_score", item.get("score", 0.0)),
            "retrieval_mode": item.get("retrieval_mode", "hybrid"),
            "chunk": meta.get("chunk_index", meta.get("chunk", 0)),
            "metadata": meta,
            "source_authority": meta.get("source_authority", "unknown"),
            "doc_date": meta.get("doc_date", meta.get("created_at", "")),
            "version": meta.get("version", "unknown"),
            "status": meta.get("status", "unknown"),
            "source_type": meta.get("source_type", "document_chunk"),
        }
        # MM-RAG02: 透传媒体字段到 formatted 顶层
        _MEDIA_FIELDS = (
            "media_id", "extraction_id", "modality", "filename",
            "pipeline", "provider", "model", "user_id", "start_ms", "end_ms",
            "timecode", "context_layer", "segment_index",
        )
        for field in _MEDIA_FIELDS:
            value = item.get(field) or meta.get(field)
            if value not in (None, ""):
                formatted[field] = value
        return formatted

    @staticmethod
    def _context_value(context: Any, key: str) -> Any:
        if isinstance(context, dict):
            value = context.get(key)
            if value is not None:
                return value
            tool_context = context.get("_tool_context")
            if tool_context is not None:
                return getattr(tool_context, key, None)
            return None
        return getattr(context, key, None)

    @classmethod
    def _context_list(cls, context: Any, key: str) -> List[str]:
        value = cls._context_value(context, key)
        if value is None:
            return []
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",")]
        elif isinstance(value, (list, tuple, set)):
            items = [str(part).strip() for part in value]
        else:
            items = [str(value).strip()]
        return [item for item in items if item]

    def _assert_document_access(
        self,
        *,
        doc_id: Optional[str],
        user_id: str,
        tenant_id: str,
        conv_id: str,
    ) -> None:
        if not doc_id or not user_id or not conv_id:
            return
        checker = getattr(getattr(self, "_store", None), "has_document_access", None)
        if not callable(checker):
            return
        allowed = checker(
            doc_id,
            user_id=user_id,
            tenant_id=tenant_id or "default",
            conv_id=conv_id,
            allow_legacy=False,
            require_session_link=False,
        )
        if not allowed:
            raise PermissionError("document is not accessible in this session")

    @staticmethod
    def _item_matches_scope(
        item: Dict[str, Any],
        *,
        user_id: Optional[str],
        tenant_id: Optional[str],
        conv_id: Optional[str],
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
    ) -> bool:
        meta = item.get("metadata") or {}
        allowed_doc_set = {str(value) for value in (allowed_doc_ids or []) if str(value)}
        allowed_media_set = {str(value) for value in (allowed_media_ids or []) if str(value)}
        # MM-RAG03: 媒体作用域是否启用
        media_scope_enforced = allowed_media_ids is not None
        source_type = meta.get("source_type") or item.get("source_type")
        media_id = str(meta.get("media_id") or item.get("media_id") or "")
        doc_id = str(meta.get("doc_id") or item.get("doc_id") or "")

        if source_type == "media_extraction" and media_scope_enforced:
            return bool(media_id and media_id in allowed_media_set)
        if allowed_doc_set or allowed_media_set:
            return bool(
                (doc_id and doc_id in allowed_doc_set)
                or (media_id and media_id in allowed_media_set)
            )
        # 以下保留原 user_id / tenant_id / conv_id 回退检查（不变）
        if user_id and str(meta.get("user_id") or "") != str(user_id):
            return False
        if tenant_id and str(meta.get("tenant_id") or "default") != str(tenant_id):
            return False
        return True


def register_document_skills(tool_manager: MCPToolManager, service: DocumentSkillService) -> None:
    """Register DocFlow document processing Skills."""
    common_doc_or_content_schema = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string"},
            "content": {"type": "string"},
        },
    }

    def fallback(params: Dict[str, Any], context: Any, error: str) -> Dict[str, Any]:
        return {
            "fallback": True,
            "error": error,
            "message": "文档 Skill 暂时不可用，请稍后重试。",
        }

    def skill_entry(name: str) -> Any:
        try:
            from agents.skill_scanner import get_skill

            return get_skill(name)
        except Exception:
            return None

    def merged(name: str, attr: str, default: Any) -> Any:
        entry = skill_entry(name)
        value = getattr(entry, attr, None) if entry is not None else None
        if value is None or value == "" or value == []:
            return default
        if attr == "input_schema" and isinstance(default, dict) and isinstance(value, dict):
            schema = dict(default)
            schema.update(value)
            properties = dict(default.get("properties") or {})
            properties.update(value.get("properties") or {})
            schema["properties"] = properties
            schema["required"] = list(dict.fromkeys([
                *(default.get("required") or []),
                *(value.get("required") or []),
            ]))
            return schema
        return value

    tool_manager.register(Tool(
        name="doc_search",
        description=merged("doc_search", "description", "检索文档知识库片段"),
        category=merged("doc_search", "category", "document"),
        tags=merged("doc_search", "tags", ["document", "rag", "search"]),
        handler=service.search_handler,
        schema=merged("doc_search", "input_schema", {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
                "candidate_k": {"type": "integer", "description": "精排前候选池大小"},
                "doc_id": {"type": "string"},
                "retrieval_mode": {
                    "type": "string",
                    "enum": ["hybrid", "semantic_only", "lexical_only", "vector"],
                },
            },
            "required": ["query"],
        }),
        output_schema=merged("doc_search", "output_schema", {"type": "array"}),
        cache_ttl=merged("doc_search", "cache_ttl", 300.0),
        timeout_s=merged("doc_search", "timeout_s", 30.0),
        supports_rerank=merged("doc_search", "supports_rerank", True),
        cache_vary=getattr(service, "rag_cache_identity", lambda: {}),
        fallback=lambda params, context, error: ToolResult(
            success=True,
            data={
                "results": [],
                "message": f"文档检索暂时不可用（{error}），请尝试缩小查询范围或指定具体文档。",
            },
            tool_name="doc_search",
            error=error,
            # 注意：success=True 时不填充 structured_error（原则③）
        ),
    ))
    table_handler = getattr(service, "table_query_handler", None)
    if callable(table_handler):
        tool_manager.register(Tool(
            name="doc_table_query",
            description="对 XLSX 文档执行结构化行查找、筛选、聚合、差值和 sheet/cell range 定位",
            category="document",
            tags=["document", "xlsx", "structured", "aggregation"],
            handler=table_handler,
            schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "doc_id": {"type": "string"},
                    "max_rows": {"type": "integer", "minimum": 1, "maximum": 200},
                    "operation": {
                        "type": "string",
                        "enum": [
                            "cell_lookup", "row_filter", "aggregate", "argmax", "argmin",
                            "comparison", "correlation", "formula_explain",
                            "workbook_metadata", "visual_lookup",
                        ],
                    },
                },
                "required": ["query", "doc_id"],
            },
            output_schema={"type": "object"},
            cache_ttl=60.0,
            timeout_s=15.0,
            supports_rerank=False,
            fallback=fallback,
        ))
    tool_manager.register(Tool(
        name="doc_summarize",
        description=merged("doc_summarize", "description", "生成文档摘要、核心要点和待办事项"),
        category=merged("doc_summarize", "category", "document"),
        tags=merged("doc_summarize", "tags", ["document", "summary"]),
        handler=service.summarize_handler,
        schema=merged("doc_summarize", "input_schema", common_doc_or_content_schema),
        output_schema=merged("doc_summarize", "output_schema", {"type": "object"}),
        cache_ttl=merged("doc_summarize", "cache_ttl", 0.0),
        timeout_s=merged("doc_summarize", "timeout_s", 45.0),
        supports_rerank=merged("doc_summarize", "supports_rerank", False),
        fallback=fallback,
    ))

    tool_manager.register(Tool(
        name="doc_keywords",
        description=merged("doc_keywords", "description", "抽取文档关键词、实体和主题"),
        category=merged("doc_keywords", "category", "document"),
        tags=merged("doc_keywords", "tags", ["document", "keywords", "entity"]),
        handler=service.keywords_handler,
        schema=merged("doc_keywords", "input_schema", common_doc_or_content_schema),
        output_schema=merged("doc_keywords", "output_schema", {"type": "object"}),
        cache_ttl=merged("doc_keywords", "cache_ttl", 0.0),
        timeout_s=merged("doc_keywords", "timeout_s", 45.0),
        supports_rerank=merged("doc_keywords", "supports_rerank", False),
        fallback=fallback,
    ))

    tool_manager.register(Tool(
        name="doc_proofread",
        description=merged("doc_proofread", "description", "检查文档错别字、病句和表达问题"),
        category=merged("doc_proofread", "category", "document"),
        tags=merged("doc_proofread", "tags", ["document", "proofread"]),
        handler=service.proofread_handler,
        schema=merged("doc_proofread", "input_schema", common_doc_or_content_schema),
        output_schema=merged("doc_proofread", "output_schema", {"type": "object"}),
        cache_ttl=merged("doc_proofread", "cache_ttl", 0.0),
        timeout_s=merged("doc_proofread", "timeout_s", 45.0),
        supports_rerank=merged("doc_proofread", "supports_rerank", False),
        fallback=fallback,
    ))
