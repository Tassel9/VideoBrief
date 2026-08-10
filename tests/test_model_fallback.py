"""Model fallback execution tests."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from agents.base import AgentResponse, Request
from agents.harness import AgentHarness
from agents.types import AgentType
from core.model_registry import ModelRegistry


def make_registry() -> ModelRegistry:
    env = {
        "MODELS": (
            "primary:p1:primary-model:0.1:chat:4096,"
            "secondary:p2:secondary-model:0.2:chat:32000"
        ),
        "P1_API_KEY": "k1",
        "P2_API_KEY": "k2",
    }
    with patch.dict(os.environ, env, clear=True):
        return ModelRegistry()


def make_orchestrator(registry: ModelRegistry) -> AgentHarness:
    orch = AgentHarness.__new__(AgentHarness)
    orch._model_registry = registry
    return orch


def make_request() -> Request:
    return Request(
        message="test",
        user_id="u1",
        conv_id="c1",
        route_trace={
            "model_route": {
                "model_name": "primary",
                "fallback_chain": ["secondary"],
            }
        },
    )


class ModelFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_switches_to_next_model(self):
        registry = make_registry()
        orch = make_orchestrator(registry)
        req = make_request()
        seen = []

        async def fake_execute_once(request, agent_type, model_name):
            seen.append(model_name)
            if model_name == "primary":
                return AgentResponse(
                    agent_type=AgentType.GENERAL,
                    content="timeout",
                    success=False,
                    error="ReadTimeout",
                )
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="ok",
                success=True,
            )

        orch._execute_once = fake_execute_once

        response = await orch._execute_with_fallback(req, AgentType.GENERAL, "primary")

        self.assertTrue(response.success)
        self.assertEqual(response.content, "ok")
        self.assertEqual(seen, ["primary", "secondary"])
        self.assertEqual(req.route_trace["model_used"], "secondary")
        self.assertEqual(req.route_trace["model_fallback"]["from"], "primary")
        self.assertEqual(req.route_trace["model_fallback"]["to"], "secondary")
        self.assertEqual(req.route_trace["model_fallback"]["reason"], "timeout")

    async def test_auth_error_switches_to_next_model(self):
        registry = make_registry()
        orch = make_orchestrator(registry)
        req = make_request()
        seen = []

        async def fake_execute_once(request, agent_type, model_name):
            seen.append(model_name)
            if model_name == "primary":
                return AgentResponse(
                    agent_type=AgentType.GENERAL,
                    content="auth failed",
                    success=False,
                    error="401 unauthorized api key",
                )
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="ok",
                success=True,
            )

        orch._execute_once = fake_execute_once

        response = await orch._execute_with_fallback(req, AgentType.GENERAL, "primary")

        self.assertTrue(response.success)
        self.assertEqual(response.content, "ok")
        self.assertEqual(seen, ["primary", "secondary"])
        self.assertEqual(req.route_trace["model_fallback"]["from"], "primary")
        self.assertEqual(req.route_trace["model_fallback"]["to"], "secondary")
        self.assertEqual(req.route_trace["model_fallback"]["reason"], "auth")
        self.assertEqual(req.route_trace["last_model_error_type"], "auth")

    async def test_open_circuit_candidate_is_skipped(self):
        registry = make_registry()
        for _ in range(3):
            registry.record_failure("primary", "timeout")
        orch = make_orchestrator(registry)
        req = make_request()
        seen = []

        async def fake_execute_once(request, agent_type, model_name):
            seen.append(model_name)
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="ok",
                success=True,
            )

        orch._execute_once = fake_execute_once

        response = await orch._execute_with_fallback(req, AgentType.GENERAL, "primary")

        self.assertTrue(response.success)
        self.assertEqual(seen, ["secondary"])
        self.assertEqual(req.route_trace["model_fallback"]["to"], "secondary")

    async def test_manual_model_selection_does_not_use_fallback_chain(self):
        registry = make_registry()
        orch = make_orchestrator(registry)
        req = make_request()
        req.allow_model_fallback = False
        seen = []

        async def fake_execute_once(request, agent_type, model_name):
            seen.append(model_name)
            if model_name == "primary":
                return AgentResponse(
                    agent_type=AgentType.GENERAL,
                    content="timeout",
                    success=False,
                    error="ReadTimeout",
                )
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="unexpected fallback",
                success=True,
            )

        orch._execute_once = fake_execute_once

        response = await orch._execute_with_fallback(req, AgentType.GENERAL, "primary")

        self.assertFalse(response.success)
        self.assertEqual(seen, ["primary"])
        self.assertNotIn("model_fallback", req.route_trace)
        self.assertEqual(req.route_trace["last_model_error_type"], "timeout")

    async def test_manual_model_selection_attempts_open_circuit_model(self):
        registry = make_registry()
        for _ in range(3):
            registry.record_failure("primary", "timeout")
        orch = make_orchestrator(registry)
        req = make_request()
        req.allow_model_fallback = False
        seen = []

        async def fake_execute_once(request, agent_type, model_name):
            seen.append(model_name)
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="ok",
                success=True,
            )

        orch._execute_once = fake_execute_once

        response = await orch._execute_with_fallback(req, AgentType.GENERAL, "primary")

        self.assertTrue(response.success)
        self.assertEqual(response.content, "ok")
        self.assertEqual(seen, ["primary"])
        self.assertNotIn("model_fallback", req.route_trace)


if __name__ == "__main__":
    unittest.main()
