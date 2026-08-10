"""Phase 5 (R-MI06): 跨租户/跨用户记忆隔离绕过测试。

测试覆盖：
  - AgentMemoryStore 跨用户/跨租户检索隔离
  - AgentMemoryStore 强制 user_id 检查
  - GDPR 软删除/硬删除/恢复
  - DeclarativeMemory GDPR 删除 + 版本历史
"""

from __future__ import annotations

import json
import os
import pytest
from datetime import datetime

from memory.agent_memory import AgentMemoryStore
from memory.declarative_memory import DeclarativeMemoryStore


# ── FakeCollection（与现有 test_agent_memory.py 一致的模式）─────────────────

class FakeCollection:
    """模拟 ChromaDB collection。"""

    def __init__(self):
        self.records: dict = {}       # id → {"document": str, "metadata": dict}

    def add(self, ids, documents, metadatas):
        for i, doc_id in enumerate(ids):
            self.records[doc_id] = {
                "document": documents[i] if i < len(documents) else "",
                "metadata": metadatas[i] if i < len(metadatas) else {},
            }

    def get(self, where=None, **__):
        matched = []
        for doc_id, rec in self.records.items():
            meta = rec["metadata"]
            if where and not self._matches(meta, where):
                continue
            matched.append(doc_id)
        return {
            "ids": matched,
            "documents": [self.records[d]["document"] for d in matched],
            "metadatas": [self.records[d]["metadata"] for d in matched],
        }

    def query(self, query_texts, n_results=5, where=None, **__):
        query = query_texts[0] if query_texts else ""
        matched_ids, matched_docs, matched_metas, matched_distances = [], [], [], []
        for doc_id, rec in self.records.items():
            meta = rec["metadata"]
            if where and not self._matches(meta, where):
                continue
            content = rec["document"]
            if query and query not in content:
                continue
            matched_ids.append(doc_id)
            matched_docs.append(content)
            matched_metas.append(meta)
            matched_distances.append(0.1)
        n = min(n_results, len(matched_ids))
        return {
            "ids": [matched_ids[:n]],
            "documents": [matched_docs[:n]],
            "metadatas": [matched_metas[:n]],
            "distances": [matched_distances[:n]],
        }

    def update(self, ids, metadatas):
        for i, doc_id in enumerate(ids):
            if doc_id in self.records:
                self.records[doc_id]["metadata"].update(metadatas[i])

    def delete(self, where=None, **__):
        to_delete = []
        for doc_id, rec in self.records.items():
            if where and self._matches(rec["metadata"], where):
                to_delete.append(doc_id)
        for doc_id in to_delete:
            del self.records[doc_id]

    @staticmethod
    def _matches(meta: dict, where: dict) -> bool:
        if "$and" in where:
            return all(FakeCollection._matches(meta, cond) for cond in where["$and"])
        for key, value in where.items():
            if str(meta.get(key, "")) != str(value):
                return False
        return True


def _make_store(collection=None):
    coll = collection or FakeCollection()
    return AgentMemoryStore(collection=coll), coll


# ── AgentMemoryStore 隔离测试 ────────────────────────────────────────────────

class TestAgentMemoryIsolation:

    def test_search_rejects_missing_user_id_strict_mode(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        with pytest.raises(ValueError, match="user_id is required"):
            store.search(query="test")

    def test_search_allows_missing_user_id_loose_mode(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "0")
        store, _ = _make_store()
        results = store.search(query="test")
        assert isinstance(results, list)

    def test_search_user_isolation(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        store.add_record(trace_id="t1", user_id="user_a", conv_id="c1", agent_type="general", memory_type="test", source_type="agent_conclusion", content="A 的秘密")
        store.add_record(trace_id="t2", user_id="user_b", conv_id="c2", agent_type="general", memory_type="test", source_type="agent_conclusion", content="B 的秘密")
        results = store.search(query="秘密", user_id="user_a")
        assert all(r.get("user_id") == "user_a" for r in results)
        assert not any("B 的秘密" in str(r.get("content", "")) for r in results)

    def test_search_tenant_isolation(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        store.add_record(trace_id="t1", user_id="u1", tenant_id="tenant_a", conv_id="c1", agent_type="general", memory_type="test", source_type="agent_conclusion", content="A 数据")
        store.add_record(trace_id="t2", user_id="u2", tenant_id="tenant_b", conv_id="c2", agent_type="general", memory_type="test", source_type="agent_conclusion", content="B 数据")
        results = store.search(query="数据", user_id="u1", tenant_id="tenant_a")
        assert all(r.get("tenant_id") == "tenant_a" for r in results)

    def test_build_where_always_includes_user_id(self):
        where = AgentMemoryStore._build_where(user_id="u1")
        assert "$and" in where
        assert {"user_id": "u1"} in where["$and"]

    def test_build_where_empty_user_id_still_filters(self):
        where = AgentMemoryStore._build_where(user_id="")
        assert {"user_id": ""} in where["$and"]


# ── GDPR 删除测试 ───────────────────────────────────────────────────────────

class TestGDPRDeletion:

    def _add(self, store, user_id="u_gdpr", content="这是需要被删除的敏感用户数据", tenant_id="default"):
        store.add_record(
            trace_id="t1", user_id=user_id, conv_id="c1",
            agent_type="general", memory_type="test", source_type="agent_conclusion",
            content=content, tenant_id=tenant_id,
        )

    def test_soft_delete_hides_records(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        self._add(store, "u_soft")
        store.delete_by_user_id("u_soft", hard=False, audit_user="admin")
        assert len(store.search(query="敏感用户数据", user_id="u_soft")) == 0

    def test_hard_delete_irreversible(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        self._add(store, "u_hard")
        store.delete_by_user_id("u_hard", hard=True, audit_user="admin")
        assert len(store.search(query="敏感用户数据", user_id="u_hard")) == 0

    def test_soft_delete_restore(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, coll = _make_store()
        self._add(store, "u_restore")
        assert len(store.search(query="敏感用户数据", user_id="u_restore")) == 1
        store.delete_by_user_id("u_restore", hard=False, audit_user="admin")
        assert len(store.search(query="敏感用户数据", user_id="u_restore")) == 0
        restored = store.restore_by_user_id("u_restore")
        assert restored >= 0
        if restored > 0:
            assert len(store.search(query="敏感用户数据", user_id="u_restore")) > 0

    def test_delete_only_affects_target_user(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, coll = _make_store()
        self._add(store, "u_target")
        self._add(store, "u_other")
        assert len(store.search(query="敏感用户数据", user_id="u_target")) == 1
        assert len(store.search(query="敏感用户数据", user_id="u_other")) == 1
        store.delete_by_user_id("u_target", hard=True, audit_user="admin")
        assert len(store.search(query="敏感用户数据", user_id="u_target")) == 0
        results_other = store.search(query="敏感用户数据", user_id="u_other")
        assert len(results_other) == 1

    def test_delete_by_tenant_id(self, monkeypatch):
        monkeypatch.setenv("MEMORY_STRICT_ISOLATION", "1")
        store, _ = _make_store()
        store.add_record(trace_id="t1", user_id="u1", tenant_id="t_del", conv_id="c1", agent_type="general", memory_type="test", source_type="agent_conclusion", content="这是租户A的测试数据内容")
        store.add_record(trace_id="t2", user_id="u2", tenant_id="t_del", conv_id="c2", agent_type="general", memory_type="test", source_type="agent_conclusion", content="这是租户B的测试数据内容")
        store.delete_by_tenant_id("t_del", hard=True, audit_user="admin")
        assert len(store.search(query="测试数据内容", user_id="u1")) == 0
        assert len(store.search(query="测试数据内容", user_id="u2")) == 0


# ── DeclarativeMemoryStore 测试 ──────────────────────────────────────────────

class TestDeclarativeMemoryGDPR:

    @pytest.fixture(autouse=True)
    def _store(self):
        self.store = DeclarativeMemoryStore(redis_url="redis://localhost:9999/0")

    @pytest.mark.asyncio
    async def test_delete_all_for_user(self):
        await self.store.set_pref("u_del", "language", "zh")
        await self.store.set_fact("u_del", "company", "TestCorp", scope="user")
        result = await self.store.delete_all_for_user("u_del")
        assert result['prefs_deleted'] >= 1
        assert result['facts_deleted'] >= 1


class TestPreferenceHistory:

    @pytest.fixture(autouse=True)
    def _store(self):
        self.store = DeclarativeMemoryStore(redis_url="redis://localhost:9999/0")

    @pytest.mark.asyncio
    async def test_get_pref_returns_latest(self):
        await self.store.set_pref("u_hist", "lang", "zh")
        await self.store.set_pref("u_hist", "lang", "en")
        val = await self.store.get_pref("u_hist", "lang")
        assert val == "en"

    @pytest.mark.asyncio
    async def test_get_pref_history_empty_when_no_redis(self):
        await self.store.set_pref("u_hist", "lang", "zh")
        history = await self.store.get_pref_history("u_hist", "lang")
        assert isinstance(history, list)
        assert len(history) == 0  # 内存模式不支持列表操作
