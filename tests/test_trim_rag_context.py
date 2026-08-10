"""
测试 trim_rag_context: RAG 上下文压缩 (R-RAG09)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.tool_manager import trim_rag_context
from core.context_optimizer import ContextOptimizer


class TestTrimRagContext:
    """RAG 上下文压缩"""

    def test_empty_results(self):
        """空结果返回空列表"""
        assert trim_rag_context([]) == []

    def test_keeps_all_small_results(self):
        """结果在预算内全部保留"""
        results = [
            {"content": "短文本A", "raw_similarity_score": 0.95, "metadata": {"id": "A"}},
            {"content": "短文本B", "raw_similarity_score": 0.80, "metadata": {"id": "B"}},
        ]
        trimmed = trim_rag_context(results, max_tokens=100, max_chunk_chars=200)
        assert len(trimmed) == 2

    def test_sorts_by_raw_similarity_score_desc(self):
        """按 raw_similarity_score 降序"""
        results = [
            {"content": "低分", "raw_similarity_score": 0.3},
            {"content": "高分", "raw_similarity_score": 0.99},
            {"content": "中分", "raw_similarity_score": 0.5},
        ]
        trimmed = trim_rag_context(results, max_tokens=100)
        assert trimmed[0]["raw_similarity_score"] == 0.99
        assert trimmed[-1]["raw_similarity_score"] == 0.3

    def test_fallback_to_score_field(self):
        """无 raw_similarity_score 时回退到 score"""
        results = [
            {"content": "A", "score": 0.9},
            {"content": "B", "score": 0.7},
        ]
        trimmed = trim_rag_context(results, max_tokens=100)
        assert trimmed[0]["content"] == "A"

    def test_dedup_same_content_hash(self):
        """重复 content[:120] 去重"""
        results = [
            {"content": "相同内容", "raw_similarity_score": 0.9},
            {"content": "相同内容", "raw_similarity_score": 0.8},
        ]
        trimmed = trim_rag_context(results, max_tokens=100)
        assert len(trimmed) == 1
        assert trimmed[0]["raw_similarity_score"] == 0.9

    def test_truncate_long_chunk(self):
        """超 max_chunk_chars 的 chunk 被截断并加 …"""
        results = [
            {"content": "X" * 2000, "raw_similarity_score": 0.9},
        ]
        trimmed = trim_rag_context(results, max_chunk_chars=500, max_tokens=1000)
        assert len(trimmed[0]["content"]) <= 505  # max + "…"
        assert trimmed[0]["content"].endswith("…")

    def test_token_budget_respects_min_keep(self):
        """达到 token 预算时至少保留最少 3 条"""
        results = [
            {"content": chr(65 + i) * 200, "raw_similarity_score": 0.9 + i * 0.01}
            for i in range(10)  # A*200, B*200, C*200, ... 唯一，不会去重
        ]
        # 200 chars = ~100 tokens each, budget 150 → 只能放 1-2 条但最少保留 3
        trimmed = trim_rag_context(results, max_tokens=150, max_chunk_chars=300)
        assert len(trimmed) >= 3

    def test_preserves_metadata_retrieval_mode(self):
        """保留 metadata 和 retrieval_mode"""
        results = [
            {
                "content": "测试",
                "raw_similarity_score": 0.9,
                "metadata": {"source": "doc1"},
                "retrieval_mode": "hybrid",
                "_lex_score": 0.5,
                "_sem_score": 0.8,
            },
        ]
        trimmed = trim_rag_context(results, max_tokens=100)
        assert trimmed[0]["metadata"]["source"] == "doc1"
        assert trimmed[0]["retrieval_mode"] == "hybrid"

    def test_adds_token_est_field(self):
        """添加 _token_est 估算字段"""
        results = [{"content": "Hello World", "raw_similarity_score": 0.9}]
        trimmed = trim_rag_context(results, max_tokens=100)
        assert "_token_est" in trimmed[0]
        assert trimmed[0]["_token_est"] > 0

    def test_large_token_budget_keeps_all(self):
        """大 token 预算全部保留"""
        results = [{"content": f"doc_{i}", "raw_similarity_score": 0.9 - i * 0.05} for i in range(20)]
        trimmed = trim_rag_context(results, max_tokens=10000, max_chunk_chars=200)
        assert len(trimmed) == 20

    def test_headroom_rag_audit_preserves_content_and_metadata(self, monkeypatch):
        monkeypatch.setenv("HEADROOM_ENABLED", "1")
        monkeypatch.setenv("HEADROOM_MODE", "optimize")
        monkeypatch.setenv("HEADROOM_COMPRESS_RAG_RESULTS", "audit")
        monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")
        monkeypatch.setenv("HEADROOM_RAG_PROTECT_TOP", "1")
        monkeypatch.setenv("HEADROOM_TIMEOUT_MS", "0")

        def fake_load(self):
            def fake_compress(messages, **kwargs):
                return {
                    "messages": [{"role": "assistant", "content": "compressed-rag"}],
                    "tokens_before": 100,
                    "tokens_after": 20,
                    "tokens_saved": 80,
                    "compression_ratio": 0.8,
                    "transforms_applied": ["fake"],
                }

            return fake_compress, lambda **kwargs: kwargs

        monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)
        results = [
            {"content": "top evidence " * 20, "raw_similarity_score": 0.9, "metadata": {"id": "top"}},
            {"content": "tail evidence " * 20, "raw_similarity_score": 0.5, "metadata": {"id": "tail"}},
        ]

        trimmed = trim_rag_context(results, max_tokens=10000, max_chunk_chars=1000)

        assert trimmed[0]["content"].startswith("top evidence")
        assert "rag_context_optimization" not in trimmed[0]["metadata"]
        assert trimmed[1]["content"].startswith("tail evidence")
        assert trimmed[1]["metadata"]["id"] == "tail"
        assert trimmed[1]["metadata"]["rag_context_optimization"]["reason"] == "audit"
        assert trimmed[1]["rag_context_optimized"] is False

    def test_headroom_rag_optimize_only_long_tail(self, monkeypatch):
        monkeypatch.setenv("HEADROOM_ENABLED", "1")
        monkeypatch.setenv("HEADROOM_MODE", "optimize")
        monkeypatch.setenv("HEADROOM_COMPRESS_RAG_RESULTS", "optimize")
        monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")
        monkeypatch.setenv("HEADROOM_RAG_PROTECT_TOP", "1")
        monkeypatch.setenv("HEADROOM_TIMEOUT_MS", "0")

        def fake_load(self):
            def fake_compress(messages, **kwargs):
                return {
                    "messages": [{"role": "assistant", "content": "compressed-rag"}],
                    "tokens_before": 100,
                    "tokens_after": 20,
                    "tokens_saved": 80,
                    "compression_ratio": 0.8,
                    "transforms_applied": ["fake"],
                }

            return fake_compress, lambda **kwargs: kwargs

        monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)
        results = [
            {"content": "top evidence " * 20, "raw_similarity_score": 0.9, "metadata": {"id": "top"}},
            {"content": "tail evidence " * 20, "raw_similarity_score": 0.5, "metadata": {"id": "tail"}},
        ]

        trimmed = trim_rag_context(results, max_tokens=10000, max_chunk_chars=1000)

        assert trimmed[0]["content"].startswith("top evidence")
        assert trimmed[1]["content"] == "compressed-rag"
        assert trimmed[1]["rag_context_optimized"] is True
