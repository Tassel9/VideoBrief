from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import api.main as main
from mcp.action_audit import ActionAuditLogger
from mcp.tool_manager import MCPToolManager, Tool


class OpenClawActionGovernanceTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self) -> MCPToolManager:
        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}
        manager._cache = {}
        manager._audit_logger = None
        return manager

    async def test_tool_manifest_is_returned_with_skills(self):
        manager = self._manager()

        async def handler(params, context):
            return {"ok": True}

        manager.register(Tool(name="write_document", description="write", handler=handler, schema={}))

        skills = manager.list_skills()

        self.assertEqual(skills[0]["risk_level"], "high")
        self.assertEqual(skills[0]["read_write"], "write")
        self.assertTrue(skills[0]["requires_approval"])
        self.assertTrue(skills[0]["gateway_exposed"])

    async def test_missing_manifest_tool_is_not_gateway_exposed(self):
        manager = self._manager()
        called = False

        async def handler(params, context):
            nonlocal called
            called = True
            return {"ok": True}

        manager.register(Tool(name="unknown_tool", description="unknown", handler=handler, schema={}))

        result = await manager.call(
            "unknown_tool",
            {},
            context={"gateway_entry": True, "channel": "webchat", "permission_level": "default"},
        )

        self.assertFalse(result.success)
        self.assertIn("policy", result.error)
        self.assertFalse(called)

    async def test_missing_manifest_tool_still_works_for_local_non_gateway_call(self):
        manager = self._manager()

        async def handler(params, context):
            return {"ok": True}

        manager.register(Tool(name="unknown_tool", description="unknown", handler=handler, schema={}))

        result = await manager.call("unknown_tool", {}, context={})

        self.assertTrue(result.success)

    async def test_readonly_gateway_context_denies_write_tool(self):
        manager = self._manager()
        called = False

        async def handler(params, context):
            nonlocal called
            called = True
            return {"ok": True}

        manager.register(Tool(name="write_document", description="write", handler=handler, schema={}))

        result = await manager.call(
            "write_document",
            {"path": "report.md", "content": "hello"},
            context={"gateway_entry": True, "channel": "webchat", "permission_level": "readonly"},
        )

        self.assertFalse(result.success)
        self.assertFalse(called)

    async def test_request_context_reaches_tool_context(self):
        manager = self._manager()
        captured = {}

        async def handler(params, context):
            tool_context = context["_tool_context"]
            captured["channel"] = tool_context.channel
            captured["session_key"] = tool_context.session_key
            return {"ok": True}

        manager.register(Tool(name="doc_search", description="search", handler=handler, schema={}))
        request = SimpleNamespace(
            request_id="req-1",
            user_id="user-1",
            conv_id="conv-1",
            doc_id=None,
            channel="webchat",
            account_id="docflow-web",
            sender_id="user-1",
            session_key="conv-1",
            agent_id="general",
            gateway_entry=True,
            permission_level="default",
            web_search_enabled=False,
        )

        result = await manager.call("doc_search", {}, request=request)

        self.assertTrue(result.success)
        self.assertEqual(captured["channel"], "webchat")
        self.assertEqual(captured["session_key"], "conv-1")

    async def test_action_audit_is_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "audit.sqlite3")
            manager = self._manager()
            manager.set_audit_logger(ActionAuditLogger(db_path))

            async def handler(params, context):
                return [{"title": "hit"}]

            manager.register(Tool(name="doc_search", description="search", handler=handler, schema={}))

            result = await manager.call(
                "doc_search",
                {"query": "hello"},
                context={
                    "request_id": "req-1",
                    "trace_id": "trace-1",
                    "user_id": "user-1",
                    "conv_id": "conv-1",
                    "channel": "webchat",
                    "account_id": "docflow-web",
                    "sender_id": "user-1",
                    "agent_id": "general",
                    "gateway_entry": True,
                    "permission_level": "default",
                },
            )

            self.assertTrue(result.success)
            with closing(sqlite3.connect(db_path)) as conn:
                row = conn.execute(
                    "SELECT tool_name, risk_level, status, channel FROM action_audit_logs"
                ).fetchone()

            self.assertEqual(row, ("doc_search", "low", "execute", "webchat"))

    async def test_tools_endpoint_alias_returns_manifest_metadata(self):
        old_tool_manager = main._tool_manager
        manager = self._manager()

        async def handler(params, context):
            return {"ok": True}

        manager.register(Tool(name="doc_search", description="search", handler=handler, schema={}))
        main._tool_manager = manager
        try:
            payload = await main.list_tools()
        finally:
            main._tool_manager = old_tool_manager

        self.assertIn("tools", payload)
        self.assertEqual(payload["tools"][0]["risk_level"], "low")
        self.assertIn("manifest", payload["tools"][0])


if __name__ == "__main__":
    unittest.main()
