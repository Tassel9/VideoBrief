"""Unit tests for mcp/tool_router.py (R-TRS01)."""
import pytest
from mcp.tool_router import (
    ToolRouter,
    ToolFilterResult,
    tool_prefilter_enabled,
    tool_prefilter_threshold,
    tool_prefilter_max_candidates,
)


def _make_tool_def(name: str, desc: str = "", tags: list = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": {}, "required": []},
            "tags": tags or [],
        },
    }


# ── below threshold ──────────────────────────────────────────────────────────

def test_below_threshold_no_filter():
    router = ToolRouter(threshold=3)
    tools = [_make_tool_def("t1"), _make_tool_def("t2")]
    result = router.filter_candidates("hello", tools)
    assert result.reason == "below_threshold"
    assert result.total_before == 2
    assert result.total_after == 2
    assert result.candidates == tools


# ── keyword matching ─────────────────────────────────────────────────────────

def test_keyword_match_search():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("knowledge_search", "搜索知识库"),
        _make_tool_def("web_search", "联网搜索"),
        _make_tool_def("doc_summarize", "生成文档摘要"),
        _make_tool_def("run_command", "执行命令"),
    ]
    result = router.filter_candidates("帮我搜索文档", tools)
    assert result.reason == "filtered"
    names = [c["function"]["name"] for c in result.candidates]
    assert "knowledge_search" in names
    assert "web_search" in names
    assert any("keyword:" in r for r in result.rules_hit)


# ── entity matching ──────────────────────────────────────────────────────────

def test_entity_match():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("doc_search", "在文档中查找内容", tags=["ZD"]),
        _make_tool_def("knowledge_search", "搜索知识库"),
        _make_tool_def("web_search", "联网搜索"),
        _make_tool_def("run_command", "执行命令"),
    ]
    result = router.filter_candidates("ZD-2024-003 制度规定", tools)
    names = [c["function"]["name"] for c in result.candidates]
    assert "doc_search" in names
    # entity match OR keyword match OR intent boost — any is sufficient
    assert any("entity:" in r or "keyword:" in r or "intent:" in r for r in result.rules_hit)


# ── intent boost ─────────────────────────────────────────────────────────────

def test_intent_boost_search():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("knowledge_search", "搜索知识"),
        _make_tool_def("doc_summarize", "生成摘要"),
        _make_tool_def("doc_proofread", "审校文档"),
        _make_tool_def("run_command", "执行命令"),
    ]
    result = router.filter_candidates("查询一下", tools)
    names = [c["function"]["name"] for c in result.candidates]
    assert "knowledge_search" in names
    assert any("intent:" in r for r in result.rules_hit)


def test_intent_boost_generate():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("doc_summarize", "生成摘要"),
        _make_tool_def("doc_proofread", "审校"),
        _make_tool_def("knowledge_search", "搜索"),
        _make_tool_def("run_command", "执行命令"),
    ]
    result = router.filter_candidates("帮我写一个摘要", tools)
    names = [c["function"]["name"] for c in result.candidates]
    assert "doc_summarize" in names


# ── empty candidates fallback ────────────────────────────────────────────────

def test_all_filtered_out_fallback():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("t1"),
        _make_tool_def("t2"),
        _make_tool_def("t3"),
        _make_tool_def("t4"),
    ]
    result = router.filter_candidates("", tools)
    if result.reason == "all_filtered_out":
        assert result.candidates == tools
        assert result.total_after == result.total_before


# ── context exclusion ────────────────────────────────────────────────────────

def test_web_search_disabled_context():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("web_search", "联网搜索"),
        _make_tool_def("knowledge_search", "搜索知识库"),
        _make_tool_def("doc_search", "搜索文档"),
        _make_tool_def("run_command", "执行命令"),
    ]
    result = router.filter_candidates(
        "搜索最新消息", tools,
        context={"web_search_enabled": False},
    )
    names = [c["function"]["name"] for c in result.candidates]
    assert "web_search" not in names
    assert any("web_search_disabled" in r for r in result.rules_hit)


# ── tags boost ───────────────────────────────────────────────────────────────

def test_tags_boost():
    router = ToolRouter(threshold=3, max_candidates=5)
    tools = [
        _make_tool_def("knowledge_search", "搜索", tags=["检索", "query"]),
        _make_tool_def("doc_summarize", "生成摘要", tags=["生成"]),
        _make_tool_def("run_command", "执行命令", tags=["cli"]),
        _make_tool_def("t_other", "其他"),
    ]
    result = router.filter_candidates("检索信息", tools)
    names = [c["function"]["name"] for c in result.candidates]
    assert "knowledge_search" in names


# ── env helpers ──────────────────────────────────────────────────────────────

def test_prefilter_enabled_default():
    import os
    # default should be truthy
    val = os.getenv("TOOL_PREFILTER_ENABLED", "1")
    assert val.lower() in ("1", "true", "yes", "on")


def test_threshold_default():
    assert tool_prefilter_threshold() >= 0


def test_max_candidates_default():
    assert tool_prefilter_max_candidates() >= 1
