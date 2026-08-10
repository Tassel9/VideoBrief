"""Tests for LightweightTextCompressor."""

import json
import os

import pytest

from core.lightweight_text_compressor import (
    LightweightCompressResult,
    LightweightTextCompressor,
    create_lightweight_compressor,
    lightweight_compress_enabled,
)


def _compressor(**kwargs) -> LightweightTextCompressor:
    defaults = {
        "enabled": True,
        "dedup_lines": True,
        "dedup_threshold": 3,
        "trim_stacktrace": True,
        "stacktrace_head": 3,
        "stacktrace_tail": 3,
        "collapse_blank_lines": True,
        "max_blank_lines": 2,
        "truncate_long_lines": True,
        "long_line_chars": 2000,
        "long_line_head": 500,
        "long_line_tail": 500,
        "fold_repeated_blocks": True,
        "fold_min_repeats": 3,
    }
    defaults.update(kwargs)
    return LightweightTextCompressor(**defaults)


# ── T-LW01: line dedup (5 repeats) ──────────────────────────────────────


def test_line_dedup_5_repeats():
    line = "ERROR: connection timeout\n"
    text = line * 5
    c = _compressor()
    result = c.compress(text)
    assert "line_dedup" in result.strategies_applied
    assert result.compressed_chars < result.original_chars
    assert line in result.text
    assert "重复 5 次" in result.text


# ── T-LW02: line dedup below threshold ──────────────────────────────────


def test_line_dedup_below_threshold():
    line = "INFO: ok\n"
    text = line * 2  # < threshold (3)
    c = _compressor()
    result = c.compress(text)
    assert "line_dedup" not in result.strategies_applied
    assert result.text == text


# ── T-LW03: Python traceback (30 frames) ────────────────────────────────


def test_python_traceback_30_frames():
    frames = []
    for i in range(30):
        frames.append(f'  File "/app/mod{i}.py", line {i+1}, in func{i}\n')
    text = "Traceback (most recent call last):\n" + "".join(frames) + "ValueError: boom\n"
    c = _compressor()
    result = c.compress(text)
    assert "stacktrace_trim" in result.strategies_applied
    # head 3 + tail 3 = 6 frames kept, rest omitted
    assert "frames omitted" in result.text
    assert "ValueError: boom" in result.text


# ── T-LW04: Java exception stack ────────────────────────────────────────


def test_java_exception_stack():
    frames = []
    for i in range(20):
        frames.append(f"\tat com.example.MyClass.method{i}(MyClass.java:{i*10})\n")
    text = "java.lang.RuntimeException: failed\n" + "".join(frames)
    c = _compressor()
    result = c.compress(text)
    assert "stacktrace_trim" in result.strategies_applied
    assert "frames omitted" in result.text


# ── T-LW05: blank collapse ──────────────────────────────────────────────


def test_blank_collapse_5_blanks():
    text = "line1\n\n\n\n\n\nline2\n"
    c = _compressor(max_blank_lines=2)
    result = c.compress(text)
    assert "blank_collapse" in result.strategies_applied
    # should have at most 2 blank lines between content
    blank_count = result.text.count("\n\n\n")  # 3 consecutive newlines = 2 blanks + content
    # After collapse, max 2 blanks → max 3 consecutive \n (blank1, blank2, line_start)
    assert result.text.count("\n\n\n\n") == 0  # no 4 consecutive newlines


# ── T-LW06: long line truncation ────────────────────────────────────────


def test_long_line_truncation():
    long_line = "x" * 3000 + "\n"
    text = "short line\n" + long_line + "another short\n"
    c = _compressor(long_line_chars=2000, long_line_head=500, long_line_tail=500)
    result = c.compress(text)
    assert "long_line_truncate" in result.strategies_applied
    assert "截断" in result.text
    assert "short line" in result.text
    assert "another short" in result.text


# ── T-LW07: JSON repeated fold ──────────────────────────────────────────


def test_json_array_fold():
    items = [{"id": i, "name": f"item_{i}"} for i in range(10)]
    text = json.dumps(items, ensure_ascii=False)
    c = _compressor(fold_min_repeats=3)
    result = c.compress(text)
    assert "fold_repeated" in result.strategies_applied
    assert "more items" in result.text
    assert result.compressed_chars < result.original_chars


# ── T-LW08: mixed strategies ────────────────────────────────────────────


def test_mixed_strategies():
    """Log-like content with repeated lines + blank lines + long line."""
    repeated = "WARN: retry\n" * 5
    blanks = "\n" * 6
    long_line = "y" * 3000 + "\n"
    text = repeated + blanks + long_line
    c = _compressor(long_line_chars=2000)
    result = c.compress(text)
    # at least two strategies should fire
    assert len(result.strategies_applied) >= 2


# ── T-LW09: empty string ────────────────────────────────────────────────


def test_empty_string():
    c = _compressor()
    result = c.compress("")
    assert result.text == ""
    assert result.original_chars == 0
    assert result.strategies_applied == []


# ── T-LW10: disabled ────────────────────────────────────────────────────


def test_disabled():
    c = _compressor(enabled=False)
    result = c.compress("x" * 100)
    assert result.text == "x" * 100
    assert result.strategies_applied == []


# ── T-LW11: no inflation ────────────────────────────────────────────────


def test_no_inflation():
    """Compression should never make text longer."""
    c = _compressor()
    result = c.compress("hello world")
    assert len(result.text) <= len("hello world")
    assert result.strategies_applied == []  # nothing to compress


# ── T-LW12: fail-open on exception ──────────────────────────────────────


def test_fail_open(monkeypatch):
    c = _compressor()

    def bad_compress(text):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(c, "_compress_impl", bad_compress)
    result = c.compress("hello")
    assert result.text == "hello"
    assert result.strategies_applied == []


# ── T-LW13: factory respects env ────────────────────────────────────────


def test_factory_respects_env_disabled(monkeypatch):
    monkeypatch.setenv("HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED", "0")
    assert lightweight_compress_enabled() is False
    c = create_lightweight_compressor()
    assert c._enabled is False


# ── T-LW14: stacktrace disabled ─────────────────────────────────────────


def test_stacktrace_disabled():
    frames = [f'  File "/app/m{i}.py", line {i}, in f\n' for i in range(15)]
    text = "Traceback:\n" + "".join(frames)
    c = _compressor(trim_stacktrace=False)
    result = c.compress(text)
    assert "stacktrace_trim" not in result.strategies_applied


# ── T-LW15: primitive array fold ────────────────────────────────────────


def test_primitive_array_fold():
    text = json.dumps([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    c = _compressor(fold_min_repeats=3)
    result = c.compress(text)
    assert "fold_repeated" in result.strategies_applied
    assert "more items" in result.text
