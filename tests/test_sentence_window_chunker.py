"""Tests for core/sentence_window_chunker.py — Phase S2B-1."""
import pytest
from core.sentence_window_chunker import (
    chunk_to_sentence_windows,
    _is_sentence_boundary,
    _split_sentences,
    _make_hash,
)


class TestMakeHash:
    def test_same_text_same_hash(self):
        assert _make_hash("hello world") == _make_hash("hello world")

    def test_different_text_different_hash(self):
        assert _make_hash("hello") != _make_hash("world")

    def test_hash_length(self):
        assert len(_make_hash("test")) == 12


class TestIsSentenceBoundary:
    def test_chinese_period(self):
        assert _is_sentence_boundary("这是测试。后面", 4) is True

    def test_chinese_question(self):
        assert _is_sentence_boundary("对吗？继续", 2) is True  # ？at pos 2

    def test_english_abbreviation_dr(self):
        # "Dr. Smith" — Dr 后的 . 不是句子边界
        text = "Dr. Smith agrees."
        assert _is_sentence_boundary(text, 2) is False  # "Dr."

    def test_english_period_end_of_sentence(self):
        text = "Hello world. Next sentence"
        # "world." — the . is at pos 11, followed by space + uppercase
        assert _is_sentence_boundary(text, 11) is True

    def test_non_boundary_char(self):
        assert _is_sentence_boundary("hello", 2) is False


class TestSplitSentences:
    def test_empty(self):
        assert _split_sentences("") == [""]

    def test_single_sentence(self):
        result = _split_sentences("这是第一句。")
        assert len(result) == 1
        assert "这是第一句。" in result

    def test_multiple_sentences(self):
        result = _split_sentences("第一句。第二句！第三句？")
        assert len(result) == 3

    def test_no_separator(self):
        result = _split_sentences("这是一段没有标点的文本")
        assert len(result) == 1


class TestChunkToSentenceWindows:
    def test_empty_text(self):
        s, p, m = chunk_to_sentence_windows("")
        assert s == []
        assert p == []
        assert m == {}

    def test_single_short_sentence(self):
        s, p, m = chunk_to_sentence_windows("这是测试。")
        assert len(s) == 1
        assert len(p) == 1
        assert len(m) == 1
        # 句子映射到父块
        sent_hash = _make_hash(s[0])
        assert m.get(sent_hash) == _make_hash(p[0])

    def test_single_paragraph_multiple_sentences(self):
        text = "第一句。第二句。第三句。"
        s, p, m = chunk_to_sentence_windows(text)
        assert len(s) == 3
        assert len(p) == 1  # 短段落，一个父块
        # 所有句子映射到同一个父块
        parent_hash = _make_hash(p[0])
        for sent in s:
            assert m[_make_hash(sent)] == parent_hash

    def test_multiple_paragraphs(self):
        # 段落足够长（各 > 250 chars），各自成为独立父块
        para1 = ("段落一句。" * 60)[:300]
        para2 = ("段落二句。" * 60)[:300]
        text = para1 + "\n" + para2
        s, p, m = chunk_to_sentence_windows(text)
        assert len(s) >= 2
        # 两个长段落（300+300=600 > 500），应拆分
        assert len(p) >= 2

    def test_very_long_paragraph_split_into_multiple_parents(self):
        # 构造超长段落（超过 500 字）
        sentence = "这是一个很长的测试句子。" * 40  # ~480 chars
        long_para = sentence * 3  # ~1440 chars, 远超 500
        text = long_para
        s, p, m = chunk_to_sentence_windows(text, parent_max_chars=500)
        # 应该有多个父块
        assert len(p) > 1
        # 每个父块应在 500 左右
        for parent in p:
            assert len(parent) <= 550  # 允许少量超出
        # 所有句子数量应 >= 父块数量
        assert len(s) >= len(p)

    def test_mixed_short_and_long_paragraphs(self):
        short = "短。" * 3  # ~6 chars
        long_mid = ("长段落句子。" * 60)[:400]  # ~400 chars
        text = short + "\n" + long_mid + "\n" + short
        s, p, m = chunk_to_sentence_windows(text, parent_max_chars=500)
        # 6+400+6+newlines = ~414 < 500，所以合并为一个父块
        # 这是正确的合并行为
        assert len(p) >= 1
        assert len(s) >= 2

    def test_pure_english(self):
        text = "Hello world. This is a test. Dr. Smith agrees."
        s, p, m = chunk_to_sentence_windows(text)
        assert len(s) >= 2
        # "Dr." should not cause false split
        all_text = "".join(s)
        assert "Dr. Smith" in all_text

    def test_whitespace_only(self):
        s, p, m = chunk_to_sentence_windows("   \n  \n  ")
        assert s == []
        assert p == []
        assert m == {}

    def test_idempotent_mapping(self):
        """Mapping should be deterministic."""
        text = "句子一。句子二。句子三。"
        s1, p1, m1 = chunk_to_sentence_windows(text)
        s2, p2, m2 = chunk_to_sentence_windows(text)
        assert m1 == m2
        assert s1 == s2
        assert p1 == p2
