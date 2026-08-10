from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

import api.main as main
from agents import skill_scanner
from agents.base import BaseAgent, Request
from agents.skill_scanner import SkillEntry
from agents.types import AgentType
from mcp.document_skills import register_document_skills
from mcp.tool_manager import MCPToolManager
from mcp.tool_manager import ToolResult


class FakeAgent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "You are a test agent."


class FakeToolManager:
    def __init__(self):
        self.calls: list[str] = []

    def get_function_definitions_for_agent(self, agent_type, context=None):
        return [
            {
                "type": "function",
                "function": {
                    "name": "load_skill",
                    "description": "load",
                    "parameters": {"type": "object", "properties": {"name": {"type": "string"}}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "doc_summarize",
                    "description": "summarize",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

    async def call(self, name, params, context=None, request=None, **kwargs):
        self.calls.append(name)
        assert "available_tools" in (context or {})
        return ToolResult(
            success=True,
            data="# doc_summarize\n\nFull skill body",
            tool_name=name,
            latency_ms=1.0,
        )


class FakeAPIManager:
    def list_skills(self):
        return [{"name": "doc_summarize", "stats": {"total": 0}}]

    def get_function_definitions_for_agent(self, agent_type):
        names = {
            "general": ["load_skill", "doc_summarize"],
            "review": ["load_skill", "doc_proofread"],
        }.get(agent_type, [])
        return [
            {
                "type": "function",
                "function": {"name": name, "description": name, "parameters": {"type": "object"}},
            }
            for name in names
        ]


class FakeDocumentSkillService:
    async def search_handler(self, params, context):
        return []

    async def summarize_handler(self, params, context):
        return {}

    async def keywords_handler(self, params, context):
        return {}

    async def proofread_handler(self, params, context):
        return {}


def _write_skill(root: Path, name: str, allowed_tool: str, allowed_agent: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    skill_dir.joinpath("SKILL.md").write_text(
        "\n".join(
            [
                "---",
                f"name: {name}",
                f"display_name: {name}",
                f"description: {name} description",
                f"when_to_use: use {name}",
                f"allowed_tools: [{allowed_tool}]",
                f"allowed_agents: [{allowed_agent}]",
                'paths: ["**/*.pdf", "**/*.docx"]',
                "---",
                f"# {name}",
                "Full body.",
            ]
        ),
        encoding="utf-8",
    )


def setup_function():
    skill_scanner.SKILL_REGISTRY.clear()


def teardown_function():
    skill_scanner.SKILL_REGISTRY.clear()


def test_system_prompt_injects_filtered_l1_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_LOADING_ENABLED", "1")
    _write_skill(tmp_path, "doc_summarize", "doc_summarize", "general")
    _write_skill(tmp_path, "doc_proofread", "doc_proofread", "review")
    skill_scanner.scan_skills(tmp_path)

    agent = FakeAgent(client=object(), model="test")
    prompt = agent._build_system_prompt(
        "standard",
        available_tools=["load_skill", "doc_summarize"],
    )

    assert "可用 Skill 指引" in prompt
    assert "doc_summarize" in prompt
    assert "doc_proofread" not in prompt


def test_system_prompt_does_not_inject_when_load_skill_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_LOADING_ENABLED", "1")
    _write_skill(tmp_path, "doc_summarize", "doc_summarize", "general")
    skill_scanner.scan_skills(tmp_path)

    agent = FakeAgent(client=object(), model="test")
    prompt = agent._build_system_prompt(
        "standard",
        available_tools=["doc_summarize"],
    )

    assert "可用 Skill 指引" not in prompt


def test_register_document_skills_uses_registry_metadata_and_legacy_fallback():
    manager = MCPToolManager.__new__(MCPToolManager)
    manager._tools = {}
    skill_scanner.SKILL_REGISTRY["doc_search"] = SkillEntry(
        name="doc_search",
        display_name="文档检索",
        description="registry search description",
        when_to_use="search",
        allowed_tools=["doc_search"],
        category="document",
        tags=["registry", "search"],
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        cache_ttl=300.0,
        supports_rerank=True,
    )

    register_document_skills(manager, FakeDocumentSkillService())

    doc_search = manager._tools["doc_search"]
    assert doc_search.description == "registry search description"
    assert doc_search.tags == ["registry", "search"]
    assert doc_search.cache_ttl == 300.0
    assert doc_search.supports_rerank is True
    assert doc_search.schema["properties"]["query"] == {"type": "string"}
    assert doc_search.schema["properties"]["retrieval_mode"]["enum"] == [
        "hybrid",
        "semantic_only",
        "lexical_only",
        "vector",
    ]
    assert manager._tools["doc_summarize"].timeout_s == 45.0


@pytest.mark.asyncio
async def test_load_skill_is_react_planning_barrier(monkeypatch):
    monkeypatch.setenv("SKILL_LOADING_ENABLED", "1")
    agent = FakeAgent(client=object(), model="test")
    manager = FakeToolManager()
    agent.inject_tool_manager(manager)
    agent._call_llm_with_tools = AsyncMock(
        side_effect=[
            {
                "content": "Need the skill first.",
                "tool_calls": [
                    {"id": "call_skill", "name": "load_skill", "arguments": {"name": "doc_summarize"}},
                    {"id": "call_summary", "name": "doc_summarize", "arguments": {"content": "x"}},
                ],
                "generation": {},
            },
            {"content": "Done", "tool_calls": None, "generation": {}},
        ]
    )

    response = await agent._handle_react(Request(message="summarize", user_id="u1", conv_id="c1"))

    assert response.content == "Done"
    assert manager.calls == ["load_skill"]
    assert response.react_traces[0].decision_reason == "skill_loading_barrier"
    second_messages = agent._call_llm_with_tools.call_args_list[1].kwargs["messages"]
    assert any("# doc_summarize" in str(message.get("content")) for message in second_messages)


@pytest.mark.asyncio
async def test_skills_api_preserves_default_and_supports_registry(tmp_path, monkeypatch):
    _write_skill(tmp_path, "doc_summarize", "doc_summarize", "general")
    _write_skill(tmp_path, "doc_proofread", "doc_proofread", "review")
    skill_scanner.scan_skills(tmp_path)
    old_manager = main._tool_manager
    main._tool_manager = FakeAPIManager()
    try:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            default_response = await client.get("/skills")
            registry_response = await client.get("/skills?source=registry&agent_type=general")
    finally:
        main._tool_manager = old_manager

    assert default_response.status_code == 200
    assert default_response.json()["skills"] == [{"name": "doc_summarize", "stats": {"total": 0}}]
    registry_names = {item["name"] for item in registry_response.json()["skills"]}
    # 测试用 tmp_path 仅创建了 doc_summarize 和 doc_proofread
    # doc_proofread 仅限 review agent，agent_type=general 时被过滤
    assert registry_names == {"doc_summarize"}
