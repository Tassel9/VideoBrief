"""
工具结果溢出保护 — 单元测试（Phase 5 §7.3）。

覆盖：safe_tool_result 正常/超限/落盘/兜底，_safe_json_truncate JSON数组/普通文本。
不依赖 LLM、ChromaDB 或任何外部服务。
"""
import json
import pytest
from unittest.mock import MagicMock
from mcp.tool_manager import (
    safe_tool_result,
    _safe_json_truncate,
    MAX_TOOL_RESULT_CHARS,
    TOOL_RESULT_PREVIEW_CHARS,
)
from mcp.tool_manager import logger as tool_logger


# ── 辅助 ─────────────────────────────────────────────────────────────────────

def _make_context(with_request: bool = True, with_scratchpad: bool = True):
    """构造模拟的 tool context。"""
    ctx = {}
    if with_request:
        req = MagicMock()
        req.scratchpad = {} if with_scratchpad else {}
        tc = MagicMock()
        tc.request = req
        ctx["_tool_context"] = tc
    return ctx


# ── safe_tool_result ─────────────────────────────────────────────────────────

def test_small_result_unchanged():
    """正常大小的结果原样返回。"""
    data = {"key": "value", "count": 5}
    result = safe_tool_result(data, "doc_search", {})
    parsed = json.loads(result)
    assert parsed == data


def test_overflow_with_scratchpad():
    """超限结果：有 scratchpad → 落盘 + 预览。"""
    # 构造一个刚好超过 MAX_TOOL_RESULT_CHARS 的数组
    long_data = [{"index": i, "text": "x" * 100} for i in range(200)]
    ctx = _make_context(with_request=True, with_scratchpad=True)
    result = safe_tool_result(long_data, "doc_search", ctx)

    # 检查落盘
    tc = ctx["_tool_context"]
    sp = tc.request.scratchpad
    assert any("tool_result_overflow_doc_search" in k for k in sp)

    # 检查 preview 标记
    assert "[工具结果完整保存" in result
    assert "预览]" in result
    assert len(result) <= TOOL_RESULT_PREVIEW_CHARS + 200  # 标记头 + 预览


def test_overflow_without_scratchpad():
    """超限结果：无 scratchpad → 仅预览 + warning。"""
    long_data = [{"index": i, "text": "x" * 100} for i in range(200)]
    ctx = _make_context(with_request=False)  # 无 request
    result = safe_tool_result(long_data, "doc_search", ctx)

    assert "[工具结果超出限制" in result
    assert "预览]" in result


def test_overflow_scratchpad_write_fails():
    """scratchpad 写入异常 → 降级到仅预览。"""
    long_data = [{"index": i, "text": "x" * 100} for i in range(200)]
    ctx = _make_context(with_request=True, with_scratchpad=True)
    # 模拟写入时抛出异常
    tc = ctx["_tool_context"]
    tc.request.scratchpad = None  # 模拟异常场景：scratchpad 为 None
    result = safe_tool_result(long_data, "doc_search", ctx)

    assert "[工具结果超出限制" in result


def test_overflow_none_context():
    """context 为 None → 仅预览。"""
    long_data = [{"index": i, "text": "x" * 100} for i in range(200)]
    result = safe_tool_result(long_data, "doc_search", None)

    assert "[工具结果超出限制" in result


# ── _safe_json_truncate ──────────────────────────────────────────────────────

def test_truncate_short_text_unchanged():
    """不超限文本原样返回。"""
    text = '{"key": "value"}'
    result = _safe_json_truncate(text, 500)
    assert result == text


def test_truncate_json_array_preserves_whole_items():
    """JSON 数组：保留前 N 个完整元素。"""
    items = [{"id": i, "name": f"item_{i}"} for i in range(100)]
    text = json.dumps(items)
    result = _safe_json_truncate(text, 500)

    parsed = json.loads(result)
    assert isinstance(parsed, list)
    assert len(parsed) < 100
    # 所有保留的元素都是完整的
    for original, truncated in zip(items[:len(parsed)], parsed):
        assert original == truncated


def test_truncate_plain_text():
    """非 JSON 文本：直接字符截断。"""
    text = "A" * 1000
    result = _safe_json_truncate(text, 200)
    assert len(result) == 200
    assert result == "A" * 200


def test_truncate_invalid_json():
    """无效 JSON：直接字符截断。"""
    text = "{broken json [][]"
    result = _safe_json_truncate(text, 10)
    assert len(result) == 10
    assert result == text[:10]


def test_truncate_json_dict():
    """JSON 对象：直接字符截断（不做特殊处理）。"""
    data = {"key": "v" * 500}
    text = json.dumps(data)
    result = _safe_json_truncate(text, 50)
    assert len(result) == 50


def test_truncate_exactly_max_chars():
    """刚好等于最大长度的不截。"""
    text = "B" * 200
    result = _safe_json_truncate(text, 200)
    assert result == text
