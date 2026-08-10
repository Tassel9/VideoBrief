from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents.base import BaseAgent, Request
from agents.harness import AgentHarness
from agents.permission import PermissionGate, PermissionResult
from agents.types import AgentType
from core.intent_recognizer import IntentCategory
from core.llm_client import LLMResponse, LLMTextBlock
from mcp.document_knowledge_base import DocumentKnowledgeBase
from mcp.knowledge_base import KnowledgeBase
from mcp.tool_manager import MCPToolManager, Tool
from tools.file_tools import write_document


class FakeStats:
    total = 0
    total_ms = 0.0
    monitor_penalty = 0.0

    @property
    def success_rate(self):
        return 1.0

    @property
    def avg_ms(self):
        return 0.0

    def routing_score(self):
        return 1.0


class FakeAgent:
    def __init__(self, client, model):
        self.client = client
        self.model = model
        self.stats = FakeStats()
        self.injected_manager = None

    def inject_tool_manager(self, tool_manager):
        self.injected_manager = tool_manager


class FakeRegistry:
    def __init__(self):
        self.config = SimpleNamespace(
            api_key="test-key",
            base_url="http://localhost",
            model_id="model-id",
        )

    def get(self, name):
        return self.config

    def get_default(self):
        return self.config


class AgentToolchainFoundationTests(unittest.IsolatedAsyncioTestCase):
    def test_lazy_created_agent_receives_tool_manager(self):
        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = FakeRegistry()
        orch._pool = {}
        orch._agent_classes = {AgentType.GENERAL: FakeAgent}
        orch._tool_manager = object()

        agent = orch._get_or_create_agent(AgentType.GENERAL, "default")

        self.assertIs(agent.injected_manager, orch._tool_manager)

    def test_model_registry_empty_pool_routes_to_creatable_agent_type(self):
        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = FakeRegistry()
        orch._pool = {}
        orch._agent_classes = {
            AgentType.GENERAL: FakeAgent,
            AgentType.TECHNICAL: FakeAgent,
            AgentType.REVIEW: FakeAgent,
        }

        self.assertEqual(orch._route(IntentCategory.TECHNICAL, None), AgentType.TECHNICAL)
        self.assertEqual(orch._route(IntentCategory.REVIEW, None), AgentType.REVIEW)

    def test_collaboration_targets_do_not_require_existing_model_pool_entries(self):
        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = FakeRegistry()
        orch._pool = {}
        orch._agent_classes = {
            AgentType.GENERAL: FakeAgent,
            AgentType.TECHNICAL: FakeAgent,
            AgentType.REVIEW: FakeAgent,
        }

        technical_req = Request(
            message="接口字段不一致且存在合同风险",
            user_id="u",
            conv_id="c",
            intent=IntentCategory.TECHNICAL,
        )
        review_req = Request(
            message="帮我分析合同风险条款",
            user_id="u",
            conv_id="c",
            intent=IntentCategory.REVIEW,
        )
        misclassified_risk_req = Request(
            message="帮我分析合同风险条款",
            user_id="u",
            conv_id="c",
            intent=IntentCategory.TECHNICAL,
        )

        self.assertEqual(orch._collaboration_targets(technical_req), [AgentType.TECHNICAL, AgentType.REVIEW])
        self.assertEqual(orch._collaboration_targets(review_req), [AgentType.REVIEW])
        self.assertEqual(orch._collaboration_targets(misclassified_risk_req), [AgentType.REVIEW])

    def test_model_registry_stats_supports_two_dimensional_pool(self):
        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = FakeRegistry()
        orch._pool = {(AgentType.GENERAL, "default"): FakeAgent(None, "model")}

        stats = orch.get_stats()

        self.assertIn("general:default", stats)

    def test_file_tools_are_visible_by_agent_whitelist(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}

        async def handler(params, context):
            return {}

        for name in (
            "write_document",
            "read_document",
            "read_tool_result",
            "edit_document",
            "list_documents",
            "export_document",
        ):
            manager.register(Tool(name=name, description=name, handler=handler, schema={}))

        general = {item["function"]["name"] for item in manager.get_function_definitions_for_agent("general")}
        technical = {item["function"]["name"] for item in manager.get_function_definitions_for_agent("technical")}
        review = {item["function"]["name"] for item in manager.get_function_definitions_for_agent("review")}

        self.assertTrue({"write_document", "read_document", "read_tool_result", "edit_document", "list_documents", "export_document"} <= general)
        self.assertTrue({"read_document", "read_tool_result", "list_documents"} <= technical)
        self.assertTrue({"read_document", "read_tool_result", "edit_document", "list_documents"} <= review)
        self.assertEqual(manager.get_function_definitions_for_agent("escalation"), [])

    async def test_web_search_direct_call_is_denied_when_request_disables_it(self):
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}

        async def handler(params, context):
            return [{"title": "web"}]

        manager.register(Tool(
            name="web_search",
            description="web",
            handler=handler,
            schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        ))

        denied = await manager.call(
            "web_search",
            {"query": "latest"},
            request=SimpleNamespace(web_search_enabled=False),
        )
        allowed = await manager.call(
            "web_search",
            {"query": "latest"},
            request=SimpleNamespace(web_search_enabled=True),
        )

        self.assertFalse(denied.success)
        self.assertIn("disabled", denied.error)
        self.assertTrue(allowed.success)

    def test_base_agent_filters_web_search_per_request_without_mutating_global_tools(self):
        class FakeBaseAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "test"

        agent = FakeBaseAgent(client=SimpleNamespace(), model="test")
        agent._available_tools = [
            {"type": "function", "function": {"name": "knowledge_search"}},
            {"type": "function", "function": {"name": "web_search"}},
        ]

        disabled = agent._tools_for_request(Request(message="x", user_id="u", conv_id="c", web_search_enabled=False))
        enabled = agent._tools_for_request(Request(message="x", user_id="u", conv_id="c", web_search_enabled=True))

        self.assertEqual([item["function"]["name"] for item in disabled], ["knowledge_search"])
        self.assertEqual(len(agent._available_tools), 2)
        self.assertIn("web_search", [item["function"]["name"] for item in enabled])

    def test_permission_gate_stores_replayable_pending_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = PermissionGate(output_dir=tmp)
            result = PermissionResult(
                allowed=True,
                requires_approval=True,
                approval_message="需要审批",
                matched_rule="test",
            )

            approval_id = gate.request_approval(
                result,
                tool_name="write_document",
                params={"path": "report.md", "content": "hello"},
                context={"request_id": "req", "user_id": "user", "conv_id": "conv"},
            )
            pending = gate.pending()[0]
            approved = gate.approve(approval_id)

            self.assertEqual(pending.tool_name, "write_document")
            self.assertEqual(pending.params["path"], "report.md")
            self.assertEqual(pending.request_id, "req")
            self.assertIsNotNone(approved)
            self.assertEqual(approved.status, "approved")
            self.assertEqual(approved.context["conv_id"], "conv")

    async def test_length_finish_reason_retries_with_larger_max_tokens(self):
        class FakeBaseAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "test"

        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
        client.messages.create.side_effect = [
            LLMResponse(content=[LLMTextBlock(text="partial")], raw={}, finish_reason="length"),
            LLMResponse(content=[LLMTextBlock(text="complete")], raw={}, finish_reason="stop"),
        ]
        agent = FakeBaseAgent(client=client, model="test")

        result = await agent._call_llm_with_tools(
            system_prompt="system",
            messages=[{"role": "user", "content": "hello"}],
            tools=[],
            max_tokens=100,
        )

        self.assertEqual(result["content"], "complete")
        first_tokens = client.messages.create.call_args_list[0].kwargs["max_tokens"]
        second_tokens = client.messages.create.call_args_list[1].kwargs["max_tokens"]
        self.assertGreater(second_tokens, first_tokens)

    async def test_direct_llm_length_recovery_records_generation_trace(self):
        class FakeBaseAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "test"

        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
        client.messages.create.side_effect = [
            LLMResponse(content=[LLMTextBlock(text="partial")], raw={}, finish_reason="length"),
            LLMResponse(
                content=[LLMTextBlock(text="complete")],
                raw={},
                usage={"output_tokens": 120},
                finish_reason="stop",
            ),
        ]
        agent = FakeBaseAgent(client=client, model="test")
        req = Request(message="hello", user_id="u", conv_id="c", answer_mode="standard")

        content = await agent._call_llm(req)

        self.assertEqual(content, "complete")
        self.assertEqual(req.route_trace["generation"]["finish_reason"], "stop")
        self.assertTrue(req.route_trace["generation"]["length_recovered"])
        self.assertFalse(req.route_trace["generation"]["truncated"])

    async def test_react_loop_can_trigger_write_document_tool(self):
        class FakeBaseAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "test"

        with tempfile.TemporaryDirectory() as tmp:
            manager = MCPToolManager.__new__(MCPToolManager)
            manager._tools = {}
            manager._cache = {}
            manager.register(Tool(
                name="write_document",
                description="write",
                handler=lambda params, context: write_document(**params),
                schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            ))

            client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
            client.messages.create.side_effect = [
                LLMResponse(
                    content=[LLMTextBlock(
                        text="writing",
                        tool_calls=[{
                            "id": "call-1",
                            "name": "write_document",
                            "arguments": {"path": "report.md", "content": "hello"},
                        }],
                    )],
                    raw={},
                ),
                LLMResponse(content=[LLMTextBlock(text="done")], raw={}),
            ]
            agent = FakeBaseAgent(client=client, model="test")
            agent.inject_tool_manager(manager)

            with patch.dict("os.environ", {"DOCFLOW_OUTPUT_DIR": tmp}):
                response = await agent.handle(Request(
                    message="write report",
                    user_id="u",
                    conv_id="c",
                    permission_level="admin",
                ))

            self.assertTrue(response.success)
            self.assertEqual((Path(tmp) / "report.md").read_text(encoding="utf-8"), "hello")
            self.assertEqual(response.react_traces[0].tool_name, "write_document")


class FakeCollection:
    def __init__(self):
        self.rows = []

    def add(self, *, ids, documents, metadatas):
        for chroma_id, document, metadata in zip(ids, documents, metadatas):
            self.rows.append({"id": chroma_id, "document": document, "metadata": metadata})

    def delete(self, **kwargs):
        return None

    def get(self, **kwargs):
        return {
            "ids": [row["id"] for row in self.rows],
            "documents": [row["document"] for row in self.rows],
            "metadatas": [row["metadata"] for row in self.rows],
        }

    def query(self, **kwargs):
        rows = self.rows[: kwargs.get("n_results", 5)]
        return {
            "documents": [[row["document"] for row in rows]],
            "metadatas": [[row["metadata"] for row in rows]],
            "distances": [[0.05 for _ in rows]],
        }

    def count(self):
        return len(self.rows)


class AgenticRAGMetadataContractTests(unittest.TestCase):
    def test_document_knowledge_base_search_preserves_metadata_contract(self):
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeCollection()

        kb.index_document(
            doc_id="doc-1",
            title="Spec",
            file_type="md",
            text="authoritative content",
            status="official",
            source_authority="official",
            user_id="user-1",
            tenant_id="default",
        )
        result = kb.search("content", top_k=1, user_id="user-1", tenant_id="default")[0]

        self.assertIn("metadata", result)
        self.assertEqual(result["metadata"]["status"], "active")
        self.assertEqual(result["metadata"]["source_authority"], "official")
        self.assertEqual(result["source_authority"], "official")
        self.assertIn("raw_similarity_score", result)
        self.assertEqual(result["retrieval_mode"], "vector")

    def test_knowledge_base_search_preserves_metadata_contract(self):
        kb = KnowledgeBase.__new__(KnowledgeBase)
        kb._collection = FakeCollection()

        kb.add_documents([{
            "doc_id": "kb-1",
            "title": "Policy",
            "content": "policy body",
            "status": "draft",
            "source_authority": "draft",
        }])
        result = kb.search("policy", top_k=1)[0]

        self.assertEqual(result["metadata"]["doc_id"], "kb-1")
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["source_authority"], "draft")
        self.assertIn("raw_similarity_score", result)


if __name__ == "__main__":
    unittest.main()
