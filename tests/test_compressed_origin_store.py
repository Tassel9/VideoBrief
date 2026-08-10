"""Tests for CompressedOriginStore."""

import json
import os
import time
from pathlib import Path

import pytest

from core.compressed_origin_store import (
    CompressedOrigin,
    compressed_origin_enabled,
    compressed_origin_store_dir,
    compressed_origin_ttl_sec,
    read_compressed_origin,
    store_compressed_origin,
)


@pytest.fixture(autouse=True)
def _enable_store(monkeypatch, tmp_path):
    """Enable compressed origin store and point to a temp dir for each test."""
    monkeypatch.setenv("COMPRESSED_ORIGIN_ENABLED", "1")
    store_dir = tmp_path / "compressed_origins"
    monkeypatch.setenv("COMPRESSED_ORIGIN_STORE_DIR", str(store_dir))
    monkeypatch.setenv("COMPRESSED_ORIGIN_TTL_SEC", "3600")
    monkeypatch.setenv("COMPRESSED_ORIGIN_MAX_TOTAL_MB", "10")


# ── T-COS01: store message_window and read back ─────────────────────────


def test_store_and_read_message_window():
    messages = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]
    item = store_compressed_origin(
        messages,
        category="message_window",
        request_id="req-1",
        user_id="u1",
        conv_id="c1",
    )
    assert item is not None
    assert item.ref.startswith("compressed://message_window/")

    result = read_compressed_origin(item.ref, user_id="u1", conv_id="c1")
    assert result["success"] is True
    assert json.loads(result["content"]) == messages


# ── T-COS02: store RAG chunks and read back ─────────────────────────────


def test_store_and_read_rag():
    chunks = [{"chunk_id": "c1", "content": "doc text"}]
    item = store_compressed_origin(
        chunks,
        category="rag",
        request_id="req-2",
        user_id="u1",
        conv_id="c2",
    )
    assert item is not None
    assert item.ref.startswith("compressed://rag/")

    result = read_compressed_origin(item.ref, user_id="u1", conv_id="c2")
    assert json.loads(result["content"]) == chunks


# ── T-COS03: sha256 dedup ───────────────────────────────────────────────


def test_dedup_same_content():
    content = {"key": "value"}
    item1 = store_compressed_origin(
        content, category="message_window", request_id="r1", user_id="u", conv_id="c"
    )
    item2 = store_compressed_origin(
        content, category="message_window", request_id="r2", user_id="u", conv_id="c"
    )
    assert item1 is not None and item2 is not None
    assert item1.content_sha256 == item2.content_sha256
    assert item1.ref == item2.ref  # Same ref due to dedup


# ── T-COS04: cross-session read denied ──────────────────────────────────


def test_cross_session_read_denied():
    item = store_compressed_origin(
        ["data"], category="rag", request_id="r1", user_id="alice", conv_id="c1"
    )
    with pytest.raises(PermissionError):
        read_compressed_origin(item.ref, user_id="bob", conv_id="c2")


# ── T-COS05: TTL expiry ─────────────────────────────────────────────────


def test_ttl_expired(monkeypatch):
    monkeypatch.setenv("COMPRESSED_ORIGIN_TTL_SEC", "1")
    item = store_compressed_origin(
        ["old"], category="history", request_id="r1", user_id="u", conv_id="c"
    )
    time.sleep(1.1)
    with pytest.raises(FileNotFoundError, match="expired"):
        read_compressed_origin(item.ref, user_id="u", conv_id="c")


# ── T-COS06: pagination ─────────────────────────────────────────────────


def test_pagination():
    content = "x" * 5000
    item = store_compressed_origin(
        content, category="history", request_id="r1", user_id="u", conv_id="c"
    )
    # Read first 1000 chars
    result = read_compressed_origin(item.ref, offset=0, limit=1000, user_id="u", conv_id="c")
    assert result["offset"] == 0
    assert len(result["content"]) == 1000
    assert result["truncated"] is True
    assert result["next_offset"] == 1000

    # Read next chunk
    result2 = read_compressed_origin(item.ref, offset=1000, limit=1000, user_id="u", conv_id="c")
    assert result2["offset"] == 1000


# ── T-COS07: store failure does not block ───────────────────────────────


def test_store_returns_none_on_failure(monkeypatch):
    monkeypatch.setattr(
        "core.compressed_origin_store.json.dumps",
        lambda *a, **kw: (_ for _ in ()).throw(TypeError("bad")),
    )
    item = store_compressed_origin(
        object(), category="rag", request_id="r", user_id="u", conv_id="c"
    )
    assert item is None


# ── T-COS08: disabled ───────────────────────────────────────────────────


def test_disabled(monkeypatch):
    monkeypatch.setenv("COMPRESSED_ORIGIN_ENABLED", "0")
    item = store_compressed_origin(
        ["data"], category="rag", request_id="r", user_id="u", conv_id="c"
    )
    assert item is None


# ── T-COS09: invalid ref raises ─────────────────────────────────────────


def test_invalid_ref_raises():
    with pytest.raises(ValueError):
        read_compressed_origin("not_a_compressed_ref://x/y")


# ── T-COS10: LRU eviction ───────────────────────────────────────────────


def test_lru_eviction(monkeypatch):
    monkeypatch.setenv("COMPRESSED_ORIGIN_MAX_TOTAL_MB", "1")  # 1 MB limit
    # Write several unique large entries
    items = []
    for i in range(100):
        content = f"entry_{i}_" + "x" * 50000  # ~50KB each, unique per entry
        item = store_compressed_origin(
            content, category="rag", request_id=f"r{i}", user_id="u", conv_id="c"
        )
        if item:
            items.append(item)
    # Oldest entries should have been evicted
    # The first few refs should no longer be readable
    evicted = 0
    for item in items[:20]:
        try:
            read_compressed_origin(item.ref, user_id="u", conv_id="c")
        except (FileNotFoundError, PermissionError):
            evicted += 1
    # At least some oldest entries should be evicted
    assert evicted > 0, "Expected at least some old entries to be evicted by LRU"


# ── T-COS11: invalid category ───────────────────────────────────────────


def test_invalid_category():
    item = store_compressed_origin(
        ["data"], category="invalid", request_id="r", user_id="u", conv_id="c"
    )
    assert item is None
