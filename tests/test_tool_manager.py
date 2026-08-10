from __future__ import annotations

import unittest

from mcp.tool_manager import MCPToolManager, Tool


class MCPToolManagerCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_cached_retrieval_result_still_applies_rerank(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}

        calls = []

        async def handler(params, context):
            calls.append((params, context))
            return [
                {"kind": "document", "content": "long document chunk"},
                {"kind": "media", "content": "audio transcript"},
            ]

        async def fake_rerank(query, items, top_k):
            return [item for item in items if item["kind"] == "media"][:top_k]

        manager._rerank = fake_rerank
        manager.register(Tool(
            name="doc_search",
            description="search",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}, "top_k": {"type": "integer"}}},
            output_schema={"type": "array"},
            cache_ttl=60,
            supports_rerank=True,
        ))

        params = {"query": "audio content", "top_k": 1}
        first = await manager.call("doc_search", params, use_cache=True, rerank_top_k=1)
        second = await manager.call("doc_search", params, use_cache=True, rerank_top_k=1)

        self.assertFalse(first.cached)
        self.assertTrue(first.reranked)
        self.assertEqual(first.data, [{"kind": "media", "content": "audio transcript"}])
        self.assertTrue(second.cached)
        self.assertTrue(second.reranked)
        self.assertEqual(second.data, [{"kind": "media", "content": "audio transcript"}])
        self.assertEqual(len(calls), 1)

    async def test_doc_search_cache_is_scoped_by_user_and_conversation(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}

        calls = []

        async def handler(params, context):
            calls.append((params, context))
            return [{"owner": context["user_id"], "conv": context["conv_id"]}]

        manager.register(Tool(
            name="doc_search",
            description="search",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}, "top_k": {"type": "integer"}}},
            output_schema={"type": "array"},
            cache_ttl=60,
            supports_rerank=False,
        ))

        params = {"query": "same query", "top_k": 1}
        first = await manager.call(
            "doc_search",
            params,
            context={"user_id": "user-a", "tenant_id": "default", "conv_id": "conv-a"},
            use_cache=True,
        )
        second = await manager.call(
            "doc_search",
            params,
            context={"user_id": "user-b", "tenant_id": "default", "conv_id": "conv-b"},
            use_cache=True,
        )

        self.assertFalse(first.cached)
        self.assertFalse(second.cached)
        self.assertEqual(first.data, [{"owner": "user-a", "conv": "conv-a"}])
        self.assertEqual(second.data, [{"owner": "user-b", "conv": "conv-b"}])
        self.assertEqual(len(calls), 2)

    async def test_agent_memory_search_cache_is_scoped_by_user_and_document(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}

        calls = []

        async def handler(params, context):
            calls.append((params, context))
            return [{"owner": context["user_id"], "doc": context["doc_id"]}]

        manager.register(Tool(
            name="agent_memory_search",
            description="memory",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}}},
            output_schema={"type": "array"},
            cache_ttl=60,
        ))

        params = {"query": "same query"}
        first = await manager.call(
            "agent_memory_search",
            params,
            context={"user_id": "user-a", "tenant_id": "default", "conv_id": "conv-a", "doc_id": "doc-a"},
            use_cache=True,
        )
        second = await manager.call(
            "agent_memory_search",
            params,
            context={"user_id": "user-a", "tenant_id": "default", "conv_id": "conv-a", "doc_id": "doc-b"},
            use_cache=True,
        )

        self.assertFalse(first.cached)
        self.assertFalse(second.cached)
        self.assertEqual(first.data, [{"owner": "user-a", "doc": "doc-a"}])
        self.assertEqual(second.data, [{"owner": "user-a", "doc": "doc-b"}])
        self.assertEqual(len(calls), 2)

    async def test_doc_search_cache_varies_by_policy_index_and_session_allowlists(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}
        calls = []
        identity = {"_rag_policy_version": "v1", "_rag_index_version": "i1"}

        async def handler(params, context):
            calls.append((dict(identity), list(context.get("session_doc_ids") or [])))
            return [{"doc_id": (context.get("session_doc_ids") or [""])[0]}]

        manager.register(Tool(
            name="doc_search",
            description="search",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}}},
            cache_ttl=60,
            cache_vary=lambda: dict(identity),
        ))
        params = {"query": "same query"}
        base_context = {
            "user_id": "u1", "tenant_id": "t1", "conv_id": "c1",
            "session_doc_ids": ["doc-a"],
        }

        first = await manager.call("doc_search", params, context=base_context, use_cache=True)
        cached = await manager.call("doc_search", params, context=base_context, use_cache=True)
        identity["_rag_policy_version"] = "v2"
        policy_changed = await manager.call("doc_search", params, context=base_context, use_cache=True)
        identity["_rag_index_version"] = "i2"
        index_changed = await manager.call("doc_search", params, context=base_context, use_cache=True)
        allowlist_changed = await manager.call(
            "doc_search",
            params,
            context={**base_context, "session_doc_ids": ["doc-b"]},
            use_cache=True,
        )

        self.assertFalse(first.cached)
        self.assertTrue(cached.cached)
        self.assertFalse(policy_changed.cached)
        self.assertFalse(index_changed.cached)
        self.assertFalse(allowlist_changed.cached)
        self.assertEqual(len(calls), 4)

    async def test_doc_table_query_cache_is_partitioned_by_tenant(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}
        calls = []

        async def handler(params, context):
            calls.append(context["tenant_id"])
            return {"tenant_id": context["tenant_id"]}

        manager.register(Tool(
            name="doc_table_query",
            description="table",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}}},
            cache_ttl=60,
        ))
        first = await manager.call(
            "doc_table_query", {"query": "same"}, context={"tenant_id": "tenant-a"}, use_cache=True
        )
        second = await manager.call(
            "doc_table_query", {"query": "same"}, context={"tenant_id": "tenant-b"}, use_cache=True
        )

        self.assertFalse(first.cached)
        self.assertFalse(second.cached)
        self.assertEqual(calls, ["tenant-a", "tenant-b"])


if __name__ == "__main__":
    unittest.main()
