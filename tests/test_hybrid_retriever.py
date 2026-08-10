"""
测试 hybrid_retriever.py: RRF 融合、模式切换、边界情况。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

# 添加项目路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.hybrid_retriever import HybridRetriever, rrf_fuse


# ── RRF 融合测试 ──────────────────────────────────────────────────────

class TestRRFFuse:
    """RRF 融合算法"""

    def test_empty_both(self):
        """两路都为空返回空"""
        assert rrf_fuse([], [], top_k=5) == []

    def test_lexical_only(self):
        """只有词法结果时返回词法结果（封装 RRF 字段）"""
        lex = [
            {"content": "doc A", "metadata": {"id": "A"}, "score": 0.9},
            {"content": "doc B", "metadata": {"id": "B"}, "score": 0.7},
        ]
        result = rrf_fuse(lex, [], top_k=5)
        assert len(result) == 2
        assert result[0]["content"] == "doc A"
        assert result[0]["retrieval_mode"] == "lexical"
        assert "score" in result[0]

    def test_semantic_only(self):
        """只有语义结果时返回语义结果（封装 RRF 字段）"""
        sem = [
            {"content": "doc X", "metadata": {"id": "X"}, "score": 0.95},
        ]
        result = rrf_fuse([], sem, top_k=5)
        assert len(result) == 1
        assert result[0]["retrieval_mode"] == "semantic"

    def test_hybrid_merge_unique(self):
        """两路结果无重叠时合并"""
        lex = [{"content": "doc A", "score": 0.9}]
        sem = [{"content": "doc B", "score": 0.8}]
        result = rrf_fuse(lex, sem, top_k=5)
        assert len(result) == 2
        modes = {r["retrieval_mode"] for r in result}
        assert "lexical" in modes
        assert "semantic" in modes

    def test_hybrid_merge_overlap(self):
        """两路结果有重叠时合并 RRF 分"""
        lex = [{"content": "doc A shared", "score": 0.9}]
        sem = [{"content": "doc A shared", "score": 0.8}]
        result = rrf_fuse(lex, sem, top_k=5)
        assert len(result) == 1
        assert result[0]["retrieval_mode"] == "hybrid"

    def test_top_k_truncation(self):
        """结果数不超过 top_k"""
        lex = [{"content": f"doc_{i}", "score": 0.9} for i in range(10)]
        sem = [{"content": f"sem_{i}", "score": 0.8} for i in range(10)]
        result = rrf_fuse(lex, sem, top_k=5)
        assert len(result) <= 5

    def test_preserves_raw_similarity_score(self):
        """保留原始相似度分数"""
        lex = [{"content": "doc A", "score": 0.95}]
        result = rrf_fuse(lex, [], top_k=5)
        assert result[0]["raw_similarity_score"] > 0

    def test_rrf_score_ordering(self):
        """按 RRF 分降序排列"""
        lex = [{"content": "A", "score": 0.9}, {"content": "B", "score": 0.7}]
        sem = [{"content": "C", "score": 0.8}]
        result = rrf_fuse(lex, sem, top_k=5)
        scores = [r["score"] for r in result]
        assert scores == sorted(scores, reverse=True)


# ── HybridRetriever 测试 ──────────────────────────────────────────────

def make_async_vector(returns):
    """构造模拟异步向量搜索函数"""
    async def fn(query, top_k):
        return returns[:top_k]
    return fn


def make_sync_bm25(returns):
    """构造模拟同步 BM25 搜索函数"""
    def fn(query, top_k):
        return returns[:top_k]
    return fn


class TestHybridRetriever:
    """混合检索器"""

    def test_mode_lexical_only(self):
        """词法模式只走 BM25"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.9}]),
            bm25_search=make_sync_bm25([{"content": "bm25", "score": 0.8}]),
            mode="lexical_only",
        )
        results = asyncio.run(hr.search("test"))
        assert len(results) == 1
        assert results[0]["content"] == "bm25"

    def test_mode_semantic_only(self):
        """语义模式只走向量"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.9}]),
            bm25_search=make_sync_bm25([{"content": "bm25", "score": 0.8}]),
            mode="semantic_only",
        )
        results = asyncio.run(hr.search("test"))
        assert len(results) == 1
        assert results[0]["content"] == "vec"

    def test_mode_hybrid(self):
        """混合模式合并两路"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.9}]),
            bm25_search=make_sync_bm25([{"content": "bm25", "score": 0.8}]),
            mode="hybrid",
        )
        results = asyncio.run(hr.search("test"))
        assert len(results) == 2

    def test_empty_all(self):
        """两路都无结果返回空"""
        hr = HybridRetriever(
            vector_search=make_async_vector([]),
            bm25_search=make_sync_bm25([]),
        )
        results = asyncio.run(hr.search("nothing"))
        assert results == []

    def test_lexical_only_no_bm25_results(self):
        """BM25 无结果时 fallback"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.9}]),
            bm25_search=make_sync_bm25([]),
            mode="hybrid",
        )
        results = asyncio.run(hr.search("test"))
        assert len(results) == 1
        assert results[0]["content"] == "vec"

    def test_override_mode_in_search(self):
        """search() 的 mode 参数覆盖默认模式"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.9}]),
            bm25_search=make_sync_bm25([{"content": "bm25", "score": 0.8}]),
            mode="hybrid",
        )
        results = asyncio.run(hr.search("test", mode="lexical_only"))
        assert len(results) == 1
        assert results[0]["content"] == "bm25"

    def test_min_score_filter(self):
        """min_score 过滤低于阈值的结果"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "v", "score": 0.5}]),
            bm25_search=make_sync_bm25([]),
            mode="semantic_only",
        )
        results = asyncio.run(hr.search("test", min_score=0.6))
        assert results == []

    def test_set_mode_invalid(self):
        """无效模式抛异常"""
        hr = HybridRetriever(
            vector_search=make_async_vector([]),
            bm25_search=make_sync_bm25([]),
        )
        with pytest.raises(ValueError):
            hr.set_mode("invalid_mode")

    def test_raw_similarity_score_preserved(self):
        """raw_similarity_score 保留在输出中"""
        hr = HybridRetriever(
            vector_search=make_async_vector([{"content": "vec", "score": 0.92}]),
            bm25_search=make_sync_bm25([]),
            mode="semantic_only",
        )
        results = asyncio.run(hr.search("test"))
        assert "raw_similarity_score" in results[0]
        assert results[0]["raw_similarity_score"] >= 0

    def test_auxiliary_fields_present(self):
        """_lex_score 和 _sem_score 用于调试"""
        lex = [{"content": "doc", "score": 0.9}]
        sem = [{"content": "doc", "score": 0.8}]
        result = rrf_fuse(lex, sem, top_k=5)
        assert result[0]["retrieval_mode"] == "hybrid"
        assert "_lex_score" in result[0]
        assert "_sem_score" in result[0]
