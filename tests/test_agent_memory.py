from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from memory.agent_memory import AgentMemoryStore
from memory.scope_policy import MemoryScopeRequest


class FakeCollection:
    def __init__(self):
        self.added = []
        self.updated = []
        self.last_query = None
        self.rows = {}
        self.query_result = {
            "ids": [["memory-1"]],
            "documents": [["Agent found an unclear approval boundary."]],
            "metadatas": [[{
                "memory_id": "memory-1",
                "trace_id": "trace-1",
                "user_id": "user-1",
                "conv_id": "conv-1",
                "doc_id": "doc-1",
                "source_conv_id": "conv-1",
                "source_doc_id": "doc-1",
                "agent_type": "technical",
                "memory_type": "agent_output",
                "source_type": "agent_conclusion",
                "visibility_scope": "document",
                "verified_level": "evidence_bound",
                "source_priority": 1,
                "importance": 0.7,
                "confidence": 0.8,
                "created_at": "2026-06-06T00:00:00",
            }]],
            "distances": [[0.25]],
        }

    def add(self, ids, documents, metadatas):
        self.added.append({
            "ids": ids,
            "documents": documents,
            "metadatas": metadatas,
        })
        for idx, item_id in enumerate(ids):
            self.rows[item_id] = {
                "document": documents[idx],
                "metadata": metadatas[idx],
            }

    def update(self, ids, documents=None, metadatas=None):
        self.updated.append({
            "ids": ids,
            "documents": documents,
            "metadatas": metadatas,
        })
        for idx, item_id in enumerate(ids):
            existing = self.rows.get(item_id, {"document": "", "metadata": {}})
            self.rows[item_id] = {
                "document": documents[idx] if documents is not None else existing["document"],
                "metadata": {
                    **existing["metadata"],
                    **(metadatas[idx] if metadatas is not None else {}),
                },
            }

    def get(self, ids=None, **kwargs):
        if ids:
            hits = [(item_id, self.rows[item_id]) for item_id in ids if item_id in self.rows]
            return {
                "ids": [item_id for item_id, _ in hits],
                "documents": [row["document"] for _, row in hits],
                "metadatas": [row["metadata"] for _, row in hits],
            }
        return {
            "ids": list(self.rows),
            "documents": [row["document"] for row in self.rows.values()],
            "metadatas": [row["metadata"] for row in self.rows.values()],
        }

    def query(self, **kwargs):
        self.last_query = kwargs
        where = kwargs.get("where")
        if self.rows:
            rows = []
            for item_id, row in self.rows.items():
                if where and not self._matches_where(row["metadata"], where):
                    continue
                rows.append((item_id, row))
            limit = kwargs.get("n_results", len(rows))
            rows = rows[:limit]
            return {
                "ids": [[item_id for item_id, _ in rows]],
                "documents": [[row["document"] for _, row in rows]],
                "metadatas": [[row["metadata"] for _, row in rows]],
                "distances": [[0.2 for _ in rows]],
            }
        return self.query_result

    @classmethod
    def _matches_where(cls, metadata, where):
        if "$and" in where:
            return all(cls._matches_where(metadata, item) for item in where["$and"])
        return all(metadata.get(key) == value for key, value in where.items())


class AgentMemoryStoreTests(unittest.TestCase):
    def test_add_agent_output_writes_structured_memory(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        memory_id = store.add_agent_output(
            trace_id="trace-1",
            user_id="user-1",
            conv_id="conv-1",
            doc_id="doc-1",
            question="What are the risks?",
            agent_type="technical",
            answer="发现审批负责人不清晰。建议补充验收负责人。",
            confidence=0.7,
            evidence=[{"tool_name": "doc_search", "doc_id": "doc-1", "chunk": 0}],
            tool_trace_ids=["react-1"],
        )

        self.assertIsNotNone(memory_id)
        self.assertEqual(len(collection.added), 1)
        row = collection.added[0]
        self.assertEqual(row["ids"], [memory_id])
        self.assertIn("User question: What are the risks?", row["documents"][0])
        self.assertIn("Structured memory:", row["documents"][0])
        self.assertEqual(row["metadatas"][0]["agent_type"], "technical")
        self.assertEqual(row["metadatas"][0]["doc_id"], "doc-1")
        self.assertEqual(row["metadatas"][0]["source_doc_id"], "doc-1")
        self.assertEqual(row["metadatas"][0]["source_conv_id"], "conv-1")
        self.assertEqual(row["metadatas"][0]["visibility_scope"], "document")
        self.assertEqual(row["metadatas"][0]["tenant_id"], "default")
        self.assertEqual(row["metadatas"][0]["verified_level"], "evidence_bound")
        self.assertEqual(row["metadatas"][0]["source_type"], "agent_conclusion")
        self.assertIn("审批负责人不清晰", row["metadatas"][0]["structured_json"])
        self.assertIn("doc_search", row["metadatas"][0]["evidence_json"])
        self.assertIn("react-1", row["metadatas"][0]["tool_trace_ids_json"])

    def test_search_uses_filters_and_returns_scores(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        items = store.search(
            query="approval risk",
            top_k=3,
            user_id="user-1",
            doc_id="doc-1",
        )

        self.assertEqual(collection.last_query["query_texts"], ["approval risk"])
        self.assertEqual(collection.last_query["n_results"], 3)
        self.assertEqual(
            collection.last_query["where"],
            {"$and": [
                {"user_id": "user-1"},
                {"tenant_id": "default"},
                {"doc_id": "doc-1"},
            ]},
        )
        self.assertEqual(items[0]["memory_id"], "memory-1")
        self.assertEqual(items[0]["score"], 0.75)
        self.assertEqual(items[0]["agent_type"], "technical")
        self.assertEqual(items[0]["visibility_scope"], "document")
        self.assertEqual(items[0]["source_doc_id"], "doc-1")

    def test_search_handler_and_context_format(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        with patch.dict("os.environ", {"MEMORY_SCOPE_POLICY_ENABLED": "0"}):
            items = asyncio.run(store.search_handler({
                "query": "approval risk",
                "top_k": 2,
                "user_id": "user-1",
                "memory_type": "agent_output",
            }))
        context = store.format_context(items)

        self.assertIn("[Agent memory RAG]", context)
        self.assertIn("agent=technical", context)
        self.assertIn("auxiliary context", context)
        self.assertEqual(
            collection.last_query["where"],
            {"$and": [
                {"user_id": "user-1"},
                {"tenant_id": "default"},
                {"memory_type": "agent_output"},
            ]},
        )

    def test_search_handler_rejects_user_spoofing_when_context_bound(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        with self.assertRaises(PermissionError):
            asyncio.run(store.search_handler(
                {"query": "approval", "user_id": "user-2"},
                context={"user_id": "user-1", "tenant_id": "default", "conv_id": "conv-1"},
            ))

    def test_search_handler_uses_context_identity(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        asyncio.run(store.search_handler(
            {"query": "approval", "user_id": "user-1"},
            context={"user_id": "user-1", "tenant_id": "default", "conv_id": "conv-1"},
        ))

        self.assertEqual(collection.last_query["where"]["$and"][0], {"user_id": "user-1"})

    def test_search_by_policy_allows_same_document_cross_conversation(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)
        store.add_record(
            trace_id="trace-old",
            user_id="user-1",
            conv_id="conv-old",
            doc_id="doc-1",
            agent_type="review",
            memory_type="agent_output",
            source_type="agent_conclusion",
            content="合同第 5 条有审批风险，需要复核责任人。",
            verified=True,
            evidence=[{"doc_id": "doc-1"}],
        )

        items = store.search_by_policy(
            query="审批风险",
            top_k=3,
            scope_request=MemoryScopeRequest(
                user_id="user-1",
                tenant_id="default",
                conv_id="conv-new",
                doc_id="doc-1",
                allowed_doc_ids=["doc-1"],
            ),
        )

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["visibility_scope"], "document")
        self.assertEqual(items[0]["source_conv_id"], "conv-old")
        self.assertEqual(items[0]["inject_reason"], "same_document_authorized")

    def test_search_by_policy_blocks_document_memory_without_current_doc(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)
        store.add_record(
            trace_id="trace-old",
            user_id="user-1",
            conv_id="conv-old",
            doc_id="doc-1",
            agent_type="review",
            memory_type="agent_output",
            source_type="agent_conclusion",
            content="合同第 5 条有审批风险，需要复核责任人。",
        )

        items = store.search_by_policy(
            query="审批风险",
            top_k=3,
            scope_request=MemoryScopeRequest(user_id="user-1", tenant_id="default", conv_id="conv-new"),
        )

        self.assertEqual(items, [])

    def test_search_by_policy_limits_user_scope_to_one_by_default(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)
        for idx in range(3):
            store.add_record(
                trace_id=f"pref-{idx}",
                user_id="user-1",
                conv_id=f"conv-{idx}",
                agent_type="profile",
                memory_type="user_preference",
                source_type="human_confirmed",
                content=f"用户偏好输出第 {idx} 条使用简洁中文说明。",
            )

        items = store.search_by_policy(
            query="输出偏好",
            top_k=3,
            scope_request=MemoryScopeRequest(user_id="user-1", tenant_id="default", conv_id="conv-new"),
        )

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["visibility_scope"], "user")

    def test_duplicate_update_preserves_original_scope_source(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)
        first_id = store.add_record(
            trace_id="trace-1",
            user_id="user-1",
            conv_id="conv-1",
            doc_id="doc-1",
            agent_type="review",
            memory_type="agent_output",
            source_type="agent_conclusion",
            content="合同审批责任人缺失，需要补充。",
        )
        second_id = store.add_record(
            trace_id="trace-2",
            user_id="user-1",
            conv_id="conv-2",
            doc_id="doc-1",
            agent_type="review",
            memory_type="agent_output",
            source_type="agent_conclusion",
            content="合同审批责任人缺失，需要补充。",
        )

        self.assertEqual(first_id, second_id)
        self.assertEqual(len(collection.updated), 1)
        metadata = collection.updated[0]["metadatas"][0]
        self.assertEqual(metadata["source_conv_id"], "conv-1")
        self.assertEqual(metadata["visibility_scope"], "document")
        self.assertIn("trace-2", metadata["sources_json"])

    def test_semantic_dedup_never_crosses_tenant_scope(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        with patch.dict("os.environ", {"SIMILARITY_CONFLICT_THRESHOLD": "0.75"}):
            store.add_record(
                trace_id="tenant-a",
                memory_id="budget-a",
                tenant_id="tenant-a",
                user_id="shared-user",
                conv_id="conv-a",
                agent_type="review",
                memory_type="session_archive",
                source_type="auto_archive",
                content="项目预算已经确认并记录为一百万元。",
            )
            store.add_record(
                trace_id="tenant-b",
                memory_id="budget-b",
                tenant_id="tenant-b",
                user_id="shared-user",
                conv_id="conv-b",
                agent_type="review",
                memory_type="session_archive",
                source_type="auto_archive",
                content="项目预算已经确认并记录为五百万元。",
            )

        self.assertEqual(len(collection.rows), 2)
        items = store.search(
            query="项目预算是多少",
            user_id="shared-user",
            tenant_id="tenant-b",
        )
        self.assertEqual([item["memory_id"] for item in items], ["budget-b"])

    def test_entity_update_creates_version_and_suppresses_stale_memory(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        with patch.dict("os.environ", {"SIMILARITY_CONFLICT_THRESHOLD": "1.0"}):
            store.add_record(
                trace_id="city-v1",
                memory_id="city-shanghai",
                tenant_id="tenant-a",
                user_id="user-1",
                conv_id="conv-1",
                entity_id="current_city",
                agent_type="profile",
                memory_type="user_preference",
                source_type="human_confirmed",
                content="用户当前长期居住城市已经确认是上海。",
            )
            store.add_record(
                trace_id="city-v2",
                memory_id="city-hangzhou",
                tenant_id="tenant-a",
                user_id="user-1",
                conv_id="conv-2",
                entity_id="current_city",
                agent_type="profile",
                memory_type="user_preference",
                source_type="human_confirmed",
                content="用户当前长期居住城市已经更新为杭州。",
            )

        rows = list(collection.rows.values())
        old = next(row for row in rows if row["metadata"]["memory_id"] == "city-shanghai")
        new = next(row for row in rows if row["metadata"]["memory_id"] == "city-hangzhou")
        self.assertEqual(old["metadata"]["status"], "superseded")
        self.assertEqual(old["metadata"]["superseded_by"], "city-hangzhou")
        self.assertEqual(new["metadata"]["version"], 2)
        self.assertEqual(new["metadata"]["supersedes_id"], "city-shanghai")

        items = store.search(
            query="当前长期居住城市",
            user_id="user-1",
            tenant_id="tenant-a",
        )
        self.assertEqual([item["memory_id"] for item in items], ["city-hangzhou"])

    def test_empty_content_is_not_stored(self):
        collection = FakeCollection()
        store = AgentMemoryStore(collection=collection)

        memory_id = store.add_record(
            trace_id="trace-1",
            user_id="user-1",
            conv_id="conv-1",
            agent_type="technical",
            memory_type="agent_output",
            source_type="agent_conclusion",
            content="short",
        )

        self.assertIsNone(memory_id)
        self.assertEqual(collection.added, [])


if __name__ == "__main__":
    unittest.main()
