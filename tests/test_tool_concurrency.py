"""
工具并发执行 — 单元测试（Phase 3 §5.7）。

覆盖：partition_tool_calls 分批逻辑、空输入、全安全工具、全非安全工具、混合。
不依赖 LLM、ChromaDB 或任何外部服务。
"""
import pytest
from agents.base import partition_tool_calls, CONCURRENCY_SAFE_TOOLS


# ── 批量构造工具调用的辅助函数 ──────────────────────────────────────────────

def _tc(name: str) -> dict:
    return {"name": name, "arguments": {}, "id": f"call_{name}"}


# ── partition_tool_calls ─────────────────────────────────────────────────────

def test_empty_tool_calls():
    assert partition_tool_calls([]) == []


def test_none_input():
    assert partition_tool_calls(None) == []


def test_single_safe_tool():
    """单个并发安全工具 → 单 batch。"""
    batches = partition_tool_calls([_tc("doc_search")])
    assert len(batches) == 1
    assert len(batches[0]) == 1
    assert batches[0][0]["name"] == "doc_search"


def test_single_unsafe_tool():
    """单个非安全工具 → 独立 batch。"""
    batches = partition_tool_calls([_tc("doc_proofread")])
    assert len(batches) == 1
    assert len(batches[0]) == 1


def test_all_safe_tools_same_batch():
    """全部并发安全 → 一个 batch。"""
    calls = [_tc("knowledge_search"), _tc("doc_search"), _tc("agent_memory_search")]
    batches = partition_tool_calls(calls)
    assert len(batches) == 1
    assert len(batches[0]) == 3


def test_all_unsafe_tools_separate_batches():
    """全部非安全 → 每个单独 batch。"""
    calls = [_tc("doc_proofread"), _tc("some_writer")]
    batches = partition_tool_calls(calls)
    assert len(batches) == 2
    for b in batches:
        assert len(b) == 1


def test_mixed_split_by_unsafe():
    """混合工具：非安全工具作为 barrier 分隔 batch。"""
    calls = [
        _tc("knowledge_search"),   # batch1 start
        _tc("doc_search"),         # batch1
        _tc("doc_proofread"),      # batch2 (barrier)
        _tc("knowledge_search"),   # batch3 start
    ]
    batches = partition_tool_calls(calls)
    assert len(batches) == 3
    # batch1: 2 safe tools
    assert len(batches[0]) == 2
    assert batches[0][0]["name"] == "knowledge_search"
    assert batches[0][1]["name"] == "doc_search"
    # batch2: 1 unsafe tool
    assert len(batches[1]) == 1
    assert batches[1][0]["name"] == "doc_proofread"
    # batch3: 1 safe tool (after barrier)
    assert len(batches[2]) == 1
    assert batches[2][0]["name"] == "knowledge_search"


def test_mixed_unsafe_at_start():
    """非安全工具在开头 → 第一个 batch 是它。"""
    calls = [
        _tc("doc_proofread"),
        _tc("doc_search"),
        _tc("knowledge_search"),
    ]
    batches = partition_tool_calls(calls)
    assert len(batches) == 2
    assert batches[0][0]["name"] == "doc_proofread"
    assert len(batches[1]) == 2  # safe tools merged


def test_mixed_unsafe_at_end():
    """非安全工具在结尾 → 最后一个 batch 是它。"""
    calls = [
        _tc("doc_search"),
        _tc("doc_proofread"),
    ]
    batches = partition_tool_calls(calls)
    assert len(batches) == 2
    assert batches[1][0]["name"] == "doc_proofread"


def test_doc_summarize_is_safe():
    """doc_summarize 读操作应为并发安全。"""
    assert "doc_summarize" in CONCURRENCY_SAFE_TOOLS


def test_doc_keywords_is_safe():
    """doc_keywords 读操作应为并发安全。"""
    assert "doc_keywords" in CONCURRENCY_SAFE_TOOLS


def test_read_tool_result_is_safe():
    """read_tool_result 是分页只读操作，可安全并发。"""
    assert "read_tool_result" in CONCURRENCY_SAFE_TOOLS


def test_load_skill_is_planning_barrier_not_concurrency_safe():
    """load_skill 只读，但语义上是规划屏障，不能进入并发安全集合。"""
    assert "load_skill" not in CONCURRENCY_SAFE_TOOLS
    batches = partition_tool_calls([
        _tc("doc_search"),
        _tc("load_skill"),
        _tc("doc_summarize"),
    ])
    assert [[tc["name"] for tc in batch] for batch in batches] == [
        ["doc_search"],
        ["load_skill"],
        ["doc_summarize"],
    ]


def test_concurrent_safe_tools_are_frozenset():
    """CONCURRENCY_SAFE_TOOLS 不可变，防止误修改。"""
    assert isinstance(CONCURRENCY_SAFE_TOOLS, frozenset)
