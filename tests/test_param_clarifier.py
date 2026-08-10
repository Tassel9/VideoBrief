"""Unit tests for param_clarifier.py and soft validation (R-TRS03)."""
import pytest
from mcp.param_clarifier import generate_param_question


# ── generate_param_question ──────────────────────────────────────────────────

def test_knowledge_search_missing_query():
    q = generate_param_question(
        "knowledge_search", ["query"],
        {"properties": {"query": {"description": "搜索关键词"}}},
    )
    assert "搜索" in q


def test_doc_search_missing_doc_id():
    q = generate_param_question(
        "doc_search", ["doc_id"],
        {"properties": {"doc_id": {"description": "文档ID"}}},
    )
    assert "文档" in q


def test_web_search_missing_query():
    q = generate_param_question(
        "web_search", ["query"],
        {"properties": {"query": {"description": "搜索内容"}}},
    )
    assert "搜索" in q


def test_multiple_missing_params():
    q = generate_param_question(
        "knowledge_search", ["query", "top_k"],
        {"properties": {"query": {}, "top_k": {}}},
    )
    assert "搜索" in q
    assert "结果" in q


def test_fallback_to_schema_description():
    q = generate_param_question(
        "unknown_tool", ["param1"],
        {"properties": {"param1": {"description": "必需参数说明"}}},
    )
    assert "必需参数说明" in q


def test_fallback_no_template_no_description():
    q = generate_param_question(
        "unknown_tool", ["param1"],
        {"properties": {}},
    )
    # Falls back to a generic message
    assert len(q) > 0


def test_empty_missing_params():
    q = generate_param_question("knowledge_search", [], {"properties": {}})
    assert "补充" in q or "详细" in q or "需求" in q


# ── doc_proofread ────────────────────────────────────────────────────────────

def test_doc_proofread_missing_doc_id():
    q = generate_param_question(
        "doc_proofread", ["doc_id"],
        {"properties": {"doc_id": {"description": "文档ID"}}},
    )
    assert "审校" in q


# ── agent_memory_search ──────────────────────────────────────────────────────

def test_agent_memory_search_missing_query():
    q = generate_param_question(
        "agent_memory_search", ["query"],
        {"properties": {"query": {"description": "搜索内容"}}},
    )
    assert "历史" in q or "搜索" in q
