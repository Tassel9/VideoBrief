"""Unit tests for MM-RAG01~04 multi-modal RAG foundation improvements.

Tests cover:
- MM-RAG01: Media chunk context anchoring
- MM-RAG02: Media field passthrough in hybrid/doc_id paths
- MM-RAG03: doc_id retrieval with media whitelist filtering
- MM-RAG04: Media query keyword expansion
"""
from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch
from typing import Any, Dict, List


# ── MM-RAG01: Context anchoring ─────────────────────────────────────────────

class TestMediaContextAnchor:
    """Tests for deterministic media chunk prefix generation."""

    def test_prefix_under_300_chars(self):
        """Prefix should never exceed 300 characters for normal metadata."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        kb = _make_kb()
        meta = {
            "document_title": "2025年第三季度财务报告",
            "modality": "image",
            "pipeline": "ocr_caption",
            "provider": "qwen",
            "filename": "report_page3.png",
            "created_at": "2025-09-15T14:30:00",
        }
        prefix = kb._build_media_chunk_prefix(meta, 1, 3)
        assert len(prefix) <= 300, f"Prefix too long: {len(prefix)} chars"
        assert "2025年第三季度财务报告" in prefix
        assert "media_extraction" in prefix
        assert "image" in prefix
        assert "qwen" in prefix
        assert "[chunk 1/3]" in prefix

    def test_prefix_long_filename_truncated(self):
        """Long filenames should be truncated to keep prefix within limit."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        kb = _make_kb()
        long_name = "非常长的文件名_" * 20 + ".mp4"
        meta = {
            "document_title": long_name,
            "modality": "video",
            "pipeline": "frame_extraction",
            "provider": "ffmpeg",
            "filename": long_name,
            "created_at": "",
        }
        prefix = kb._build_media_chunk_prefix(meta, 2, 5)
        assert len(prefix) <= 300, f"Prefix too long with long filename: {len(prefix)} chars"
        assert "[chunk 2/5]" in prefix

    def test_prefix_includes_document_title(self):
        """Document title should be present in the prefix."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        kb = _make_kb()
        meta = {
            "document_title": "2025年度审计报告",
            "modality": "audio",
            "pipeline": "asr",
            "provider": "qwen",
            "filename": "meeting_recording.wav",
            "created_at": "2025-06-01",
        }
        prefix = kb._build_media_chunk_prefix(meta, 1, 1)
        assert "审计报告" in prefix

    def test_prefix_fallback_to_filename(self):
        """When document_title is empty, fallback to filename."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        kb = _make_kb()
        meta = {
            "document_title": "",
            "title": "",
            "filename": "recording_001.mp3",
            "modality": "audio",
            "pipeline": "asr",
            "provider": "qwen",
            "created_at": "",
        }
        prefix = kb._build_media_chunk_prefix(meta, 1, 1)
        # Fallback chain: document_title → title → filename → "未知文档"
        assert "recording_001.mp3" in prefix or "未知文档" in prefix

    def test_video_context_is_indexed_as_timestamp_addressable_segments(self):
        kb = _make_kb()

        class Collection:
            def __init__(self):
                self.added = None

            def delete(self, **kwargs):
                return None

            def add(self, **kwargs):
                self.added = kwargs

        kb._collection = Collection()
        records = kb.index_video_context(
            media_id="media-1",
            extraction_id="ext-1",
            doc_id=None,
            user_id="user-1",
            tenant_id="tenant-1",
            pipeline="audio_asr_frame_ocr_caption",
            provider="composite_video",
            model="",
            filename="demo.mp4",
            context={
                "pipeline_version": "video-context-v1",
                "duration_ms": 120000,
                "summary": "全局摘要",
                "segments": [
                    {
                        "start_ms": 60000,
                        "end_ms": 120000,
                        "transcript": "第二分钟讨论预算",
                        "ocr_texts": ["预算 100 万"],
                        "captions": ["投影中的财务表"],
                        "frame_refs": ["minio://bucket/frame.jpg"],
                    }
                ],
            },
        )
        assert len(records) == 2
        assert records[0]["timecode"] == "summary"
        assert records[1]["timecode"] == "01:00-02:00"
        assert kb._collection.added["metadatas"][1]["start_ms"] == 60000
        assert "[ASR] 第二分钟讨论预算" in kb._collection.added["documents"][1]
        assert "[OCR] 预算 100 万" in kb._collection.added["documents"][1]


# ── MM-RAG02: Media field passthrough ────────────────────────────────────────

class TestMediaFieldPassthrough:
    """Tests for media field passthrough in hybrid and format paths."""

    def test_format_search_item_passes_media_fields(self):
        """_format_search_item should pass media fields from metadata to top level."""
        from mcp.document_skills import DocumentSkillService

        item = {
            "content": "test content",
            "score": 0.85,
            "raw_similarity_score": 0.9,
            "retrieval_mode": "hybrid",
            "metadata": {
                "doc_id": "doc1",
                "source_type": "media_extraction",
                "media_id": "media_001",
                "extraction_id": "ext_001",
                "modality": "image",
                "filename": "photo.jpg",
                "pipeline": "ocr_caption",
                "provider": "qwen",
                "model": "qwen-vl",
                "user_id": "user1",
            },
        }
        result = DocumentSkillService._format_search_item(item)
        assert result["media_id"] == "media_001"
        assert result["extraction_id"] == "ext_001"
        assert result["modality"] == "image"
        assert result["filename"] == "photo.jpg"
        assert result["pipeline"] == "ocr_caption"
        assert result["provider"] == "qwen"
        assert result["source_type"] == "media_extraction"

    def test_format_search_item_no_media_fields_for_document_chunk(self):
        """Non-media chunks should not have media fields at top level."""
        from mcp.document_skills import DocumentSkillService

        item = {
            "content": "test content",
            "score": 0.85,
            "metadata": {
                "doc_id": "doc1",
                "source_type": "document_chunk",
            },
        }
        result = DocumentSkillService._format_search_item(item)
        assert "media_id" not in result
        assert "extraction_id" not in result

    def test_rrf_fuse_preserves_media_fields(self):
        """RRF fusion output should contain media fields when inputs have them."""
        from mcp.hybrid_retriever import rrf_fuse, MEDIA_RESULT_FIELDS

        lexical = [{
            "content": "content 1",
            "score": 0.9,
            "metadata": {
                "source_type": "media_extraction",
                "media_id": "media_001",
                "modality": "image",
                "filename": "test.png",
            },
        }]
        semantic = [{
            "content": "content 1",
            "score": 0.85,
            "raw_similarity_score": 0.85,
            "metadata": {
                "source_type": "media_extraction",
                "media_id": "media_001",
                "modality": "image",
                "filename": "test.png",
            },
        }]
        results = rrf_fuse(lexical, semantic, top_k=5)
        assert len(results) == 1
        assert results[0]["media_id"] == "media_001"
        assert results[0]["modality"] == "image"

    def test_rrf_fuse_media_fields_from_metadata_only(self):
        """BM25 path items have media fields only in metadata."""
        from mcp.hybrid_retriever import rrf_fuse

        lexical = [{
            "content": "bm25 content",
            "score": 0.7,
            "metadata": {
                "source_type": "media_extraction",
                "media_id": "media_bm25",
                "modality": "audio",
            },
        }]
        semantic = [{
            "content": "other content",
            "score": 0.5,
            "raw_similarity_score": 0.5,
            "metadata": {"source_type": "document_chunk"},
        }]
        results = rrf_fuse(lexical, semantic, top_k=5)
        bm25_result = [r for r in results if r["content"] == "bm25 content"]
        assert len(bm25_result) == 1
        assert bm25_result[0].get("media_id") == "media_bm25"
        assert bm25_result[0].get("modality") == "audio"


# ── MM-RAG03: Media whitelist filtering ──────────────────────────────────────

class TestMediaWhitelistFiltering:
    """Tests for doc_id retrieval with media whitelist filtering."""

    def test_filter_allows_whitelisted_media(self):
        """Media item with media_id in whitelist should pass."""
        from mcp.document_skills import _filter_media_items_by_whitelist

        items = [{
            "content": "test",
            "source_type": "media_extraction",
            "media_id": "media_001",
            "metadata": {"source_type": "media_extraction", "media_id": "media_001"},
        }]
        result = _filter_media_items_by_whitelist(
            items, ["media_001"], enforce_media_scope=True
        )
        assert len(result) == 1

    def test_filter_blocks_non_whitelisted_media(self):
        """Media item not in whitelist should be filtered out."""
        from mcp.document_skills import _filter_media_items_by_whitelist

        items = [{
            "content": "test",
            "source_type": "media_extraction",
            "media_id": "media_002",
            "metadata": {"source_type": "media_extraction", "media_id": "media_002"},
        }]
        result = _filter_media_items_by_whitelist(
            items, ["media_001"], enforce_media_scope=True
        )
        assert len(result) == 0

    def test_filter_passes_document_chunks(self):
        """Document chunks should always pass whitelist filter."""
        from mcp.document_skills import _filter_media_items_by_whitelist

        items = [
            {
                "content": "doc content",
                "source_type": "document_chunk",
                "doc_id": "doc1",
                "metadata": {"source_type": "document_chunk", "doc_id": "doc1"},
            },
            {
                "content": "media content",
                "source_type": "media_extraction",
                "media_id": "media_003",
                "metadata": {"source_type": "media_extraction", "media_id": "media_003"},
            },
        ]
        result = _filter_media_items_by_whitelist(
            items, [], enforce_media_scope=True
        )
        assert len(result) == 1
        assert result[0]["source_type"] == "document_chunk"

    def test_filter_empty_whitelist_blocks_all_media(self):
        """Empty whitelist with enforced scope should block all media items."""
        from mcp.document_skills import _filter_media_items_by_whitelist

        items = [{
            "content": "test",
            "source_type": "media_extraction",
            "media_id": "media_001",
            "metadata": {"source_type": "media_extraction", "media_id": "media_001"},
        }]
        result = _filter_media_items_by_whitelist(
            items, [], enforce_media_scope=True
        )
        assert len(result) == 0

    def test_filter_no_enforcement_passes_all(self):
        """When enforce_media_scope=False, all items pass through."""
        from mcp.document_skills import _filter_media_items_by_whitelist

        items = [{
            "content": "test",
            "source_type": "media_extraction",
            "media_id": "media_001",
            "metadata": {"source_type": "media_extraction", "media_id": "media_001"},
        }]
        result = _filter_media_items_by_whitelist(
            items, [], enforce_media_scope=False
        )
        assert len(result) == 1

    def test_item_matches_scope_media_with_enforcement(self):
        """_item_matches_scope should require media_id in whitelist for media items."""
        from mcp.document_skills import DocumentSkillService

        item = {
            "content": "media content",
            "source_type": "media_extraction",
            "media_id": "media_001",
            "doc_id": "doc1",
            "metadata": {
                "source_type": "media_extraction",
                "media_id": "media_001",
                "doc_id": "doc1",
            },
        }
        # Media item with media_id in whitelist → pass
        assert DocumentSkillService._item_matches_scope(
            item,
            user_id=None,
            tenant_id=None,
            conv_id=None,
            allowed_doc_ids=["doc1"],
            allowed_media_ids=["media_001"],
        )

        # Media item with media_id NOT in whitelist → fail
        assert not DocumentSkillService._item_matches_scope(
            item,
            user_id=None,
            tenant_id=None,
            conv_id=None,
            allowed_doc_ids=["doc1"],
            allowed_media_ids=["media_002"],
        )

    def test_item_matches_scope_doc_chunk_not_affected(self):
        """Document chunks should not be affected by media whitelist enforcement."""
        from mcp.document_skills import DocumentSkillService

        item = {
            "content": "doc content",
            "source_type": "document_chunk",
            "doc_id": "doc1",
            "metadata": {"source_type": "document_chunk", "doc_id": "doc1"},
        }
        # Doc chunk should pass even with empty media whitelist
        assert DocumentSkillService._item_matches_scope(
            item,
            user_id=None,
            tenant_id=None,
            conv_id=None,
            allowed_doc_ids=["doc1"],
            allowed_media_ids=[],
        )

    def test_item_matches_scope_media_no_enforcement_falls_through(self):
        """When media_scope is not enforced (allowed_media_ids=None), media items use doc_id path."""
        from mcp.document_skills import DocumentSkillService

        item = {
            "content": "media content",
            "source_type": "media_extraction",
            "media_id": "media_001",
            "doc_id": "doc1",
            "metadata": {
                "source_type": "media_extraction",
                "media_id": "media_001",
                "doc_id": "doc1",
            },
        }
        # allowed_media_ids=None → no enforcement, checks doc_id only
        assert DocumentSkillService._item_matches_scope(
            item,
            user_id=None,
            tenant_id=None,
            conv_id=None,
            allowed_doc_ids=["doc1"],
            allowed_media_ids=None,
        )


# ── MM-RAG04: Media query keyword expansion ──────────────────────────────────

class TestMediaQueryKeywords:
    """Tests for expanded media query keyword detection."""

    def test_is_media_query_architecture_diagram(self):
        """'白板上的架构图' should trigger media query."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        assert DocumentKnowledgeBase._is_media_query("白板上的架构图")
        assert DocumentKnowledgeBase._is_media_query("审批流程图中第三步")
        assert DocumentKnowledgeBase._is_media_query("扫描件表格里的金额")

    def test_is_media_query_flowchart(self):
        """'流程图' should trigger media query."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        assert DocumentKnowledgeBase._is_media_query("这个流程图怎么理解")
        assert DocumentKnowledgeBase._is_media_query("示意图里的箭头方向")

    def test_is_media_query_legacy_audio(self):
        """Original audio keywords should still work."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        assert DocumentKnowledgeBase._is_media_query("会议录音说了什么")
        assert DocumentKnowledgeBase._is_media_query("音频转写结果")

    def test_is_media_query_plain_text_not_triggered(self):
        """Pure text query about documents should NOT trigger media query."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        assert not DocumentKnowledgeBase._is_media_query("这个制度文件的要求是什么")
        assert not DocumentKnowledgeBase._is_media_query("第三季度营收是多少")

    def test_react_executor_is_media_query_synced(self):
        """ReActExecutionResult._is_media_query should also recognize new keywords."""
        from agents.react_executor import ReActExecutionResult

        assert ReActExecutionResult._is_media_query("白板上的架构图")
        assert ReActExecutionResult._is_media_query("流程图步骤")
        assert ReActExecutionResult._is_media_query("会议录音")
        assert not ReActExecutionResult._is_media_query("制度文件第三章")

    def test_react_executor_has_modality_keywords(self):
        """ReActExecutionResult should have MODALITY_QUERY_KEYWORDS attribute."""
        from agents.react_executor import ReActExecutionResult

        assert hasattr(ReActExecutionResult, "MODALITY_QUERY_KEYWORDS")
        kw = ReActExecutionResult.MODALITY_QUERY_KEYWORDS
        assert "image" in kw
        assert "audio" in kw
        assert "video" in kw
        assert "架构图" in kw["image"]
        assert "流程图" in kw["image"]
        assert "扫描件表格" in kw["image"]

    def test_plain_table_not_trigger_media(self):
        """'表格' alone (without visual context) should NOT trigger media query."""
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        # "表格" alone is not in keywords (only "扫描件表格" and "图片表格")
        assert not DocumentKnowledgeBase._is_media_query("这个表格怎么填")
        assert not DocumentKnowledgeBase._is_media_query("表格第三列")


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_kb():
    """Create a minimal DocumentKnowledgeBase for testing prefix generation."""
    from mcp.document_knowledge_base import DocumentKnowledgeBase

    kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
    return kb
