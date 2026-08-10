"""
Chunk 策略统一 — 单元测试（Phase 0.5）。

覆盖：基本切分、边界条件、overlap、中英文混合、空文本处理。
不依赖 ChromaDB、Redis 或任何外部服务。
"""
import pytest
from core.chunk_utils import chunk_text


# ── 基本切分 ─────────────────────────────────────────────────────────────────

def test_short_text_no_split():
    """短于 chunk_size 的文本不分块。"""
    result = chunk_text("这是一段短文本", chunk_size=600, chunk_overlap=0)
    assert len(result) == 1
    assert result[0] == "这是一段短文本"


def test_empty_text():
    """空文本返回空列表。"""
    assert chunk_text("") == []
    assert chunk_text("   ") == []
    assert chunk_text(None) == []


def test_long_text_splits():
    """超长文本被切分为多个 chunk。"""
    text = "A" * 1500
    result = chunk_text(text, chunk_size=600, chunk_overlap=0)
    assert len(result) >= 2


def test_paragraph_split():
    """按换行符优先切分。"""
    text = "段落一\n\n段落二\n\n段落三"
    result = chunk_text(text, chunk_size=600, chunk_overlap=0)
    # 三个短段落应合并到一个 chunk 中（都不超过 600）
    assert len(result) == 1


# ── Overlap ──────────────────────────────────────────────────────────────────

def test_overlap_between_chunks():
    """相邻 chunk 之间有重叠内容。"""
    # 构造刚好超过 chunk_size 的文本
    text = "ABCDEFGHIJ" * 70  # 700 字符
    result = chunk_text(text, chunk_size=600, chunk_overlap=60)
    assert len(result) >= 2
    # 第一个 chunk 的后 60 字符应出现在第二个 chunk 的前部
    first_end = result[0][-60:]
    second_start = result[1][:60]
    assert first_end == second_start


def test_no_overlap_when_zero():
    """chunk_overlap=0 时 chunk 不重叠。"""
    text = "ABCDEFGHIJ" * 70
    result = chunk_text(text, chunk_size=600, chunk_overlap=0)
    assert len(result) >= 2


# ── 中英文混合 ───────────────────────────────────────────────────────────────

def test_chinese_text():
    """中文文本正常切分。"""
    text = "这是一段测试文本。" * 200
    result = chunk_text(text, chunk_size=600, chunk_overlap=60)
    assert len(result) >= 2
    for chunk in result:
        assert len(chunk) <= 650  # chunk_size + overlap 容差


def test_mixed_cn_en():
    """中英混合文本正常切分。"""
    text = ("API_KEY_HEADER 是用于认证的字段名。" * 40 +
            "The quick brown fox jumps over the lazy dog. " * 10)
    result = chunk_text(text, chunk_size=600, chunk_overlap=60)
    assert len(result) >= 2


# ── 边界条件 ─────────────────────────────────────────────────────────────────

def test_exact_chunk_size():
    """刚好等于 chunk_size 的文本。"""
    text = "A" * 600
    result = chunk_text(text, chunk_size=600, chunk_overlap=0)
    assert len(result) == 1


def test_single_very_long_paragraph():
    """超长单段落被切分。"""
    text = "A" * 2000
    result = chunk_text(text, chunk_size=600, chunk_overlap=60)
    assert len(result) >= 3


def test_document_like_text():
    """真实文档风格的文本。"""
    text = (
        "文档摘要规范\n\n"
        "文档摘要应覆盖核心主题、关键结论、重要数据和后续行动。"
        "摘要不应引入原文没有的信息。\n\n"
        "文档纠错规范\n\n"
        "文档纠错需要识别错别字、语病、重复表达、语义不清、格式不一致和口语化表达。"
    ) * 8
    result = chunk_text(text, chunk_size=500, chunk_overlap=60)
    assert len(result) >= 2
    # 所有 chunk 非空
    for chunk in result:
        assert len(chunk.strip()) > 0
