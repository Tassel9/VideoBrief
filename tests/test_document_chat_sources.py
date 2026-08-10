from __future__ import annotations

import unittest
import os
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import httpx

import api.main as main
from agents.react_executor import ReActExecutionResult, ToolTrace
from storage.document_store import DocumentStore


class FakeMemoryContext:
    short_term_messages = []

    def to_prompt_text(self):
        return ""


class FakeMemory:
    async def get_context(self, user_id, conv_id, query=""):
        return FakeMemoryContext()

    async def add_message(self, *args, **kwargs):
        return None


class FakeOrchestrator:
    def __init__(self):
        self.last_req = None

    async def run(self, req):
        self.last_req = req
        return SimpleNamespace(
            response="The invoice media says the total is 128 dollars.",
            agent_type=SimpleNamespace(value="document"),
            latency_ms=5.0,
            agent_outputs=[],
            request_id=req.request_id,
        )


class FakeRequest:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class FakeDocSearchToolManager:
    def __init__(self, data):
        self.data = data
        self.calls = []

    async def call(self, name, params, **kwargs):
        self.calls.append({"name": name, "params": params, **kwargs})
        return SimpleNamespace(
            success=True,
            data=self.data,
            error=None,
            cached=False,
            reranked=False,
        )


class DocumentChatSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_orchestrator = main._orchestrator
        self.old_memory = main._memory
        self.old_tool_manager = main._tool_manager
        self.old_agent_memory = main._agent_memory
        self.old_archive_queue = main._archive_queue
        self.old_document_store = main._document_store
        self.tmp = tempfile.TemporaryDirectory()
        self.store = DocumentStore(db_path=str(Path(self.tmp.name) / "docflow.sqlite3"))
        self.env_patch = patch.dict(os.environ, {"DOCFLOW_DEV_USER_ID": "user-1", "DOCFLOW_DEV_TENANT_ID": "default"}, clear=False)
        self.env_patch.start()
        main._orchestrator = FakeOrchestrator()
        main._memory = FakeMemory()
        main._tool_manager = object()
        main._agent_memory = None
        main._archive_queue = None
        main._document_store = self.store

    async def asyncTearDown(self):
        main._orchestrator = self.old_orchestrator
        main._memory = self.old_memory
        main._tool_manager = self.old_tool_manager
        main._agent_memory = self.old_agent_memory
        main._archive_queue = self.old_archive_queue
        main._document_store = self.old_document_store
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_preloaded_evidence_ends_with_scope_aware_minimal_answer_contract(self):
        chunks = main._evidence_chunks_from_items([
            {
                "content": "责任部门：质量管理部",
                "doc_id": "doc-1",
                "locator": {
                    "block_id": "paragraph-3",
                    "document_scope_id": "doc:doc-1",
                    "structure_scope_id": "doc:doc-1",
                },
            },
            {
                "content": "区域：华东",
                "doc_id": "doc-1",
                "locator": {
                    "block_id": "table-1-row-5",
                    "document_scope_id": "doc:doc-1",
                    "structure_scope_id": "doc:doc-1:table:1",
                },
            },
        ])

        context = main._inject_document_evidence_context("", chunks, require_evidence=True)

        assert "document_scope=doc:doc-1" in context
        assert "structure_scope=doc:doc-1:table:1" in context
        assert context.rfind("[Final answer contract]") > context.rfind("区域：华东")
        assert "do not refuse merely because the fields are separated" in context
        assert "Do not mention unrelated retrieved fields" in context
        assert "name both endpoint values" in context
        assert "begin with an explicit refusal" in context

    def test_response_answerability_promotes_explicit_evidence_conflict(self):
        evidence = [
            {"content_preview": "字段 (A9): 正文状态 | 值 (B9): 生效"},
            {"content_preview": "字段 (A10): 附录状态 | 值 (B10): 暂停"},
        ]

        answerability = main._response_answerability(
            {"rag_retrieval": {"answerability": "sufficient"}},
            [],
            evidence,
            query="该规则当前唯一状态是什么？",
        )

        assert answerability == "conflict"

    def test_conflict_guard_replaces_unique_value_answer_that_ignores_conflict(self):
        answer, guarded = main._apply_conflict_answerability_guard(
            "该规则的状态为：生效。",
            answerability="conflict",
            query="该规则当前唯一状态是什么？",
        )

        assert guarded is True
        assert answer.startswith("无法确定唯一状态")

    def test_conflict_guard_keeps_explicit_refusal(self):
        original = "无法确定唯一状态：正文状态为生效，附录状态为暂停，两者冲突。"

        answer, guarded = main._apply_conflict_answerability_guard(
            original,
            answerability="conflict",
            query="该规则当前唯一状态是什么？",
        )

        assert guarded is False
        assert answer == original

    def _add_ready_document(self, doc_id: str) -> None:
        self.store.create_document(
            doc_id=doc_id,
            title=f"{doc_id}.docx",
            original_filename=f"{doc_id}.docx",
            file_type="docx",
            file_path=str(Path(self.tmp.name) / f"{doc_id}.docx"),
            status="ready",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )

    async def test_document_chat_sources_preserve_media_extraction_metadata(self):
        doc_id = "doc-mm-1"
        self._add_ready_document(doc_id)
        media_item = {
            "source_type": "media_extraction",
            "doc_id": doc_id,
            "media_id": "media-1",
            "extraction_id": "ext-1",
            "user_id": "user-1",
            "modality": "image",
            "pipeline": "ocr_caption",
            "provider": "composite_image",
            "model": "qwen-vl",
            "filename": "invoice.png",
            "title": "invoice.png",
            "chunk": 0,
            "score": 0.96,
            "content": "invoice total is 128 dollars",
        }

        tool_manager = FakeDocSearchToolManager([media_item])
        main._tool_manager = tool_manager

        transport = httpx.ASGITransport(app=main.app)
        fake_memory_module = ModuleType("memory.conversation_memory")
        fake_memory_module.MsgRole = SimpleNamespace(USER="user", ASSISTANT="assistant")
        with patch.dict(
            "sys.modules",
            {
                "memory.conversation_memory": fake_memory_module,
            },
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/chat",
                    json={
                        "message": "What is the invoice total?",
                        "user_id": "user-1",
                        "conv_id": "conv-1",
                        "doc_id": doc_id,
                        "top_k": 4,
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(tool_manager.calls[0]["name"], "doc_search")
        self.assertEqual(tool_manager.calls[0]["params"]["doc_id"], doc_id)
        source = response.json()["sources"][0]
        self.assertEqual(source["source_type"], "media_extraction")
        self.assertEqual(source["doc_id"], doc_id)
        self.assertEqual(source["media_id"], "media-1")
        self.assertEqual(source["extraction_id"], "ext-1")
        self.assertEqual(source["pipeline"], "ocr_caption")
        self.assertEqual(source["provider"], "composite_image")
        self.assertEqual(source["filename"], "invoice.png")

    async def test_document_chat_preloads_doc_search_when_react_enabled_and_doc_id_present(self):
        doc_id = "doc-ready-1"
        self._add_ready_document(doc_id)
        calls = []
        document_item = {
            "source_type": "tool_result",
            "doc_id": doc_id,
            "title": "patent.docx",
            "chunk": 3,
            "score": 0.91,
            "content": "The specification includes wind risk replanning content.",
        }

        tool_manager = FakeDocSearchToolManager([document_item])
        main._tool_manager = tool_manager

        transport = httpx.ASGITransport(app=main.app)
        fake_memory_module = ModuleType("memory.conversation_memory")
        fake_memory_module.MsgRole = SimpleNamespace(USER="user", ASSISTANT="assistant")
        with patch.dict(
            "sys.modules",
            {
                "memory.conversation_memory": fake_memory_module,
            },
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/chat",
                    json={
                        "message": "Review this patent document",
                        "user_id": "user-1",
                        "conv_id": "conv-1",
                        "doc_id": doc_id,
                        "top_k": 4,
                        "show_trace": True,
                    },
                )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(tool_manager.calls[0]["params"]["doc_id"], doc_id)
        self.assertEqual(tool_manager.calls[0]["params"]["query"], "Review this patent document")
        self.assertEqual(body["sources"][0]["doc_id"], doc_id)
        self.assertEqual(body["tool_traces"][0]["tool_name"], "doc_search")
        self.assertEqual(body["trace_summary"]["source_count"], 1)
        self.assertIn("[Authoritative document evidence]", main._orchestrator.last_req.context)
        self.assertIn("wind risk replanning content", main._orchestrator.last_req.context)

    async def test_media_only_session_preloads_doc_search_without_doc_id(self):
        media_item = {
            "source_type": "media_extraction",
            "media_id": "media-only-1",
            "title": "photo.png",
            "content": "photo evidence",
        }
        tool_manager = FakeDocSearchToolManager([media_item])
        main._tool_manager = tool_manager
        with patch.object(
            main,
            "_document_tool_context",
            return_value={
                "request_id": "req-1",
                "user_id": "user-1",
                "tenant_id": "default",
                "conv_id": "conv-media",
                "doc_id": None,
                "session_doc_ids": [],
                "session_media_ids": ["media-only-1"],
            },
        ):
            _, evidence = await main._preload_document_evidence(
                query="What is in the photo?",
                top_k=5,
                doc_id=None,
                user_id="user-1",
                tenant_id="default",
                conv_id="conv-media",
                request_id="req-1",
            )
        self.assertNotIn("doc_id", tool_manager.calls[0]["params"])
        self.assertEqual(tool_manager.calls[0]["context"]["session_media_ids"], ["media-only-1"])
        self.assertEqual(evidence[0]["media_id"], "media-only-1")

    async def test_evaluation_preload_disables_tool_cache(self):
        tool_manager = FakeDocSearchToolManager([{
            "source_type": "document_chunk",
            "doc_id": "doc-eval-1",
            "content": "grounded evidence",
        }])
        main._tool_manager = tool_manager
        with patch.dict(os.environ, {"DOCFLOW_EVALUATION_MODE": "1"}, clear=False), patch.object(
            main,
            "_document_tool_context",
            return_value={
                "request_id": "req-eval",
                "user_id": "user-1",
                "tenant_id": "default",
                "conv_id": "conv-eval",
                "doc_id": "doc-eval-1",
                "session_doc_ids": ["doc-eval-1"],
                "session_media_ids": [],
            },
        ):
            _, evidence = await main._preload_document_evidence(
                query="What is the evidence?",
                top_k=5,
                doc_id="doc-eval-1",
                user_id="user-1",
                tenant_id="default",
                conv_id="conv-eval",
                request_id="req-eval",
            )

        self.assertFalse(tool_manager.calls[0]["use_cache"])
        self.assertEqual(tool_manager.calls[0]["params"]["retrieval_mode"], "hybrid")
        self.assertEqual(evidence[0]["doc_id"], "doc-eval-1")

    async def test_document_chat_uses_execution_router_when_enabled(self):
        doc_id = "doc-router-1"
        self._add_ready_document(doc_id)
        document_item = {
            "source_type": "tool_result",
            "doc_id": doc_id,
            "title": "contract.docx",
            "chunk": 1,
            "score": 0.9,
            "content": "合同第 5 条包含违约责任。",
        }

        class RouterOrchestrator:
            _router_enabled = True

            def __init__(self):
                self.evidence_chunks = None

            async def run_with_router(self, req, evidence_chunks=None):
                self.evidence_chunks = evidence_chunks
                req.route_trace["execution_route"] = {
                    "strategy": "boundedReAct",
                    "source": "unit-test",
                    "allow_parallel": False,
                }
                return SimpleNamespace(
                    response="router answer",
                    agent_type=SimpleNamespace(value="review"),
                    latency_ms=5.0,
                    agent_outputs=[],
                    react_traces=[],
                    request_id=req.request_id,
                )

            async def run(self, req):
                raise AssertionError("run() should not be used when router is enabled")

        orch = RouterOrchestrator()
        main._orchestrator = orch
        main._tool_manager = FakeDocSearchToolManager([document_item])

        transport = httpx.ASGITransport(app=main.app)
        fake_memory_module = ModuleType("memory.conversation_memory")
        fake_memory_module.MsgRole = SimpleNamespace(USER="user", ASSISTANT="assistant")
        with patch.dict(
            "sys.modules",
            {
                "memory.conversation_memory": fake_memory_module,
            },
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/chat",
                    json={
                        "message": "帮我分析合同风险条款",
                        "user_id": "user-1",
                        "conv_id": "conv-1",
                        "doc_id": doc_id,
                        "top_k": 4,
                    },
                )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["execution_route"]["strategy"], "boundedReAct")
        self.assertTrue(orch.evidence_chunks)
        self.assertIn("违约责任", orch.evidence_chunks[0])

    async def test_document_chat_returns_evidence_fallback_when_agent_fails(self):
        doc_id = "doc-fallback-1"
        self._add_ready_document(doc_id)
        document_item = {
            "source_type": "tool_result",
            "doc_id": doc_id,
            "title": "review.docx",
            "chunk": 2,
            "score": 0.88,
            "content": "本文系统梳理了多模态 RAG 与长视频理解领域的研究现状、核心挑战和未来方向。",
        }

        class FailedOrchestrator:
            async def run(self, req):
                return SimpleNamespace(
                    response="抱歉，处理您的请求时出现问题，请稍后重试。",
                    agent_type=SimpleNamespace(value="general"),
                    latency_ms=7.0,
                    agent_outputs=[SimpleNamespace(success=False)],
                    request_id=req.request_id,
                )

        main._orchestrator = FailedOrchestrator()
        main._tool_manager = FakeDocSearchToolManager([document_item])
        transport = httpx.ASGITransport(app=main.app)
        fake_memory_module = ModuleType("memory.conversation_memory")
        fake_memory_module.MsgRole = SimpleNamespace(USER="user", ASSISTANT="assistant")
        with patch.dict(
            "sys.modules",
            {
                "memory.conversation_memory": fake_memory_module,
            },
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/chat",
                    json={
                        "message": "请总结当前文档",
                        "user_id": "user-1",
                        "conv_id": "conv-1",
                        "doc_id": doc_id,
                        "top_k": 4,
                    },
                )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("提取式摘要", body["response"])
        self.assertIn("多模态 RAG", body["response"])
        self.assertEqual(body["sources"][0]["doc_id"], doc_id)

    async def test_document_chat_rejects_doc_id_from_other_conversation(self):
        doc_id = "doc-other-conv"
        self.store.create_document(
            doc_id=doc_id,
            title="other.docx",
            original_filename="other.docx",
            file_type="docx",
            file_path=str(Path(self.tmp.name) / "other.docx"),
            status="ready",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-a",
        )
        main._tool_manager = FakeDocSearchToolManager([])

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/documents/chat",
                json={
                    "message": "Review this document",
                    "user_id": "user-1",
                    "conv_id": "conv-b",
                    "doc_id": doc_id,
                },
            )

        self.assertEqual(response.status_code, 403)

    async def test_document_chat_enqueues_archive_when_agent_memory_enabled(self):
        doc_id = "doc-archive-1"
        self._add_ready_document(doc_id)
        main._tool_manager = FakeDocSearchToolManager([{
            "source_type": "tool_result",
            "doc_id": doc_id,
            "chunk": 0,
            "content": "archive evidence",
        }])
        queued = []

        class FakeArchiveQueue:
            async def enqueue(self, user_id, conv_id, queued_doc_id=""):
                queued.append((user_id, conv_id, queued_doc_id))

        main._agent_memory = object()
        main._archive_queue = FakeArchiveQueue()
        transport = httpx.ASGITransport(app=main.app)
        fake_memory_module = ModuleType("memory.conversation_memory")
        fake_memory_module.MsgRole = SimpleNamespace(USER="user", ASSISTANT="assistant")
        with patch.dict(
            "sys.modules",
            {
                "memory.conversation_memory": fake_memory_module,
            },
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/chat",
                    json={
                        "message": "What is in the document?",
                        "user_id": "user-1",
                        "conv_id": "conv-1",
                        "doc_id": doc_id,
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(queued, [("user-1", "conv-1", doc_id)])


def test_enforce_mode_refuses_when_no_document_or_structured_evidence(monkeypatch):
    monkeypatch.setenv("RAG_ONLINE_ALIGNMENT_MODE", "enforce")
    result = SimpleNamespace(react_traces=[])

    response, refused = main._apply_no_evidence_refusal(
        "ungrounded model answer",
        doc_id="doc-1",
        evidence_items=[],
        result=result,
    )

    assert refused is True
    assert "未检索到足够相关的证据" in response


def test_enforce_mode_keeps_answer_when_structured_spreadsheet_query_matches(monkeypatch):
    monkeypatch.setenv("RAG_ONLINE_ALIGNMENT_MODE", "enforce")
    result = SimpleNamespace(react_traces=[SimpleNamespace(
        success=True,
        tool_name="doc_table_query",
        result_data={"matched": True, "rows": [{"cell_range": "A2:B2"}]},
    )])

    response, refused = main._apply_no_evidence_refusal(
        "grounded table answer",
        doc_id="doc-1",
        evidence_items=[],
        result=result,
    )

    assert refused is False
    assert response == "grounded table answer"


if __name__ == "__main__":
    unittest.main()
