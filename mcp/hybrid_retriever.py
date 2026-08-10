"""
混合检索器 — BM25 (词法) + 向量 (语义) → RRF 融合。

实现 §3.1 混合检索引擎:
- RRF (Reciprocal Rank Fusion) 融合两路结果
- 保留 raw_similarity_score 供下游 trim_rag_context 使用
- 支持双路独立调用（lexical_only / semantic_only）

用法:
    from mcp.hybrid_retriever import HybridRetriever
    hr = HybridRetriever(vector_search_fn, bm25_search_fn)
    results = await hr.search("查询文本", top_k=10)
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# RRF 常数
RRF_K = 60  # 经典 RRF k 参数，平衡排名权重

# MM-RAG02: 统一媒体透传字段集
MEDIA_RESULT_FIELDS = (
    "media_id", "extraction_id", "source_type", "modality", "filename",
    "pipeline", "provider", "model", "user_id", "start_ms", "end_ms",
    "timecode", "context_layer", "segment_index",
)


def _media_fields(item: dict) -> dict:
    """从 item（顶层或 metadata）提取媒体字段。BM25 路径的 item 只有 content/metadata/score 三层。"""
    meta = item.get("metadata") or {}
    return {
        field: item.get(field) or meta.get(field)
        for field in MEDIA_RESULT_FIELDS
        if item.get(field) or meta.get(field)
    }


def rrf_fuse(
    lexical_results: List[Dict[str, Any]],
    semantic_results: List[Dict[str, Any]],
    top_k: int = 10,
    k: int = RRF_K,
) -> List[Dict[str, Any]]:
    """RRF 融合词法和语义两路结果。

    策略:
    1. 为每路结果按排名分配 RRF 分: score = 1 / (k + rank)
    2. 同一文档（按 content hash）合并两路 RRF 分
    3. 生成融合项，保留 raw_similarity_score（优先语义分数，否则词法分数）
    4. 按 RRF 分降序返回 top_k

    返回: [{"content": ..., "metadata": ..., "score": rrf_score,
             "raw_similarity_score": ..., "retrieval_mode": "hybrid"}, ...]
    """
    # 构建 doc_id 映射: doc_id = content[:120] hash
    def _doc_id(item: Dict) -> str:
        content = item.get("content", "")
        return str(hash(content[:120]))

    # 计算 RRF 分
    fusion: Dict[str, Dict[str, Any]] = {}

    for rank, item in enumerate(lexical_results):
        did = _doc_id(item)
        rrf_score = 1.0 / (k + rank + 1)
        if did not in fusion:
            fusion[did] = {
                "content": item["content"],
                "metadata": item.get("metadata", {}),
                "rrf_score": rrf_score,
                "lex_score": item.get("score", 0),
                "sem_score": 0.0,
                "raw_similarity_score": item.get("score", 0),
                "retrieval_mode": "lexical",
                **_media_fields(item),
            }
        else:
            fusion[did]["rrf_score"] += rrf_score
            fusion[did]["lex_score"] = max(fusion[did]["lex_score"], item.get("score", 0))
            for field, value in _media_fields(item).items():
                fusion[did].setdefault(field, value)

    for rank, item in enumerate(semantic_results):
        did = _doc_id(item)
        rrf_score = 1.0 / (k + rank + 1)
        raw_sem_score = item.get("score", 0) or item.get("raw_similarity_score", 0)
        if did not in fusion:
            fusion[did] = {
                "content": item["content"],
                "metadata": item.get("metadata", {}),
                "rrf_score": rrf_score,
                "lex_score": 0.0,
                "sem_score": raw_sem_score,
                "raw_similarity_score": raw_sem_score,
                "retrieval_mode": "semantic",
                **_media_fields(item),
            }
        else:
            fusion[did]["rrf_score"] += rrf_score
            fusion[did]["sem_score"] = raw_sem_score
            fusion[did]["raw_similarity_score"] = max(
                fusion[did].get("raw_similarity_score", 0), raw_sem_score
            )
            fusion[did]["retrieval_mode"] = "hybrid"

    # 排序输出
    ranked = sorted(fusion.values(), key=lambda x: x["rrf_score"], reverse=True)[:top_k]

    # 统一 score 字段为 RRF 分，并透传媒体字段
    output = []
    for item in ranked:
        entry = {
            "content": item["content"],
            "metadata": item["metadata"],
            "score": round(item["rrf_score"], 6),
            "raw_similarity_score": round(item["raw_similarity_score"], 6),
            "retrieval_mode": item["retrieval_mode"],
            "_lex_score": round(item["lex_score"], 4),
            "_sem_score": round(item["sem_score"], 4),
        }
        # MM-RAG02: 透传媒体字段到顶层
        for field in MEDIA_RESULT_FIELDS:
            value = item.get(field) or item.get("metadata", {}).get(field)
            if value not in (None, ""):
                entry[field] = value
        output.append(entry)
    return output


class HybridRetriever:
    """混合检索器。

    参数:
        vector_search: async fn(query, top_k) -> List[Dict]  (向量路径)
        bm25_search: fn(query, top_k) -> List[Dict]          (词法路径)
        rrf_k: RRF 常数 k
    """

    def __init__(
        self,
        vector_search: Callable,
        bm25_search: Callable,
        rrf_k: int = RRF_K,
        mode: str = "hybrid",  # hybrid | semantic_only | lexical_only
    ):
        self._vector_search = vector_search
        self._bm25_search = bm25_search
        self._rrf_k = rrf_k
        self._mode = mode

    # ── 检索 ──────────────────────────────────────────────────────────

    async def search(
        self,
        query: str,
        top_k: int = 10,
        mode: Optional[str] = None,
        min_score: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """混合检索。

        当 mode="lexical_only" 时只走 BM25，
        当 mode="semantic_only" 时只走向量，
        默认 "hybrid" 双路融合。
        """
        current_mode = mode or self._mode

        if current_mode == "lexical_only":
            results = self._bm25_search(query, top_k)
            for r in results:
                r.setdefault("raw_similarity_score", r.get("score", 0))
            if min_score > 0:
                results = [r for r in results if r.get("score", 0) >= min_score]
            return results[:top_k]

        if current_mode == "semantic_only":
            results = await self._vector_search(query, top_k)
            for r in results:
                r.setdefault("raw_similarity_score", r.get("score", 0))
            if min_score > 0:
                results = [r for r in results if r.get("score", 0) >= min_score]
            return results[:top_k]

        # hybrid 模式
        lex_results = self._bm25_search(query, top_k) if self._bm25_search else []
        sem_results = await self._vector_search(query, top_k) if self._vector_search else []

        if not lex_results and not sem_results:
            return []

        if not lex_results:
            if min_score > 0:
                sem_results = [r for r in sem_results if r.get("score", 0) >= min_score]
            return sem_results[:top_k]

        if not sem_results:
            if min_score > 0:
                lex_results = [r for r in lex_results if r.get("score", 0) >= min_score]
            return lex_results[:top_k]

        fused = rrf_fuse(lex_results, sem_results, top_k=top_k, k=self._rrf_k)

        if min_score > 0:
            fused = [r for r in fused if r.get("score", 0) >= min_score]

        return fused

    # ── 模式切换 ──────────────────────────────────────────────────────

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in ("hybrid", "semantic_only", "lexical_only"):
            raise ValueError(f"无效检索模式: {mode}")
        self._mode = mode
        logger.info(f"HybridRetriever 模式切换: {mode}")
