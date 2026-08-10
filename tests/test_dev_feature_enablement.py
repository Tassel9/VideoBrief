import base64
import asyncio
import json

from agents.harness import AgentHarness
from core.version import DOCFLOW_NAME, DOCFLOW_VERSION
from mcp.mcp_client import MCPToolDef
from mcp.mcp_registry import MCPServerConfig, MCPServerRegistry
from mcp.tool_manager import MCPToolManager


class _Registry(MCPServerRegistry):
    def __init__(self, servers):
        self._servers = servers


def test_agent_cards_include_four_base_cards_before_lazy_loading():
    orchestrator = AgentHarness.__new__(AgentHarness)
    orchestrator._tool_manager = None
    orchestrator._model_registry = None
    orchestrator._pool = {}
    orchestrator._critic_enabled = False
    orchestrator._supervisor_enabled = False
    orchestrator._router_enabled = False
    orchestrator._cost_tracker_enabled = False
    orchestrator._pipeline = None
    orchestrator._prompt_registry = None

    cards = orchestrator.collect_cards()

    assert {"general", "technical", "review", "_harness"} <= set(cards)
    assert cards["_harness"]["name"] == "DocFlow AgentHarness"
    assert {card["version"] for key, card in cards.items() if key != "_harness"} == {DOCFLOW_VERSION}
    assert cards["_harness"]["version"] == DOCFLOW_VERSION


def test_runtime_capabilities_report_effective_dev_dependencies(monkeypatch, tmp_path):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        import api.main as main
    finally:
        asyncio.set_event_loop(None)
        loop.close()

    keyring = tmp_path / "keyring.json"
    keyring.write_text("{}", encoding="utf-8")
    settings = {
        "DOCFLOW_ENV": "dev",
        "HITL_RISK_MODE": "enforce",
        "HITL_CHECKPOINT_ENABLED": "1",
        "HITL_UNIFIED_API_ENABLED": "1",
        "HITL_CURSOR_SIGNING_KEY": "test-signing-key",
        "DOCFLOW_DATA_ENCRYPTION_KEYS_PATH": str(keyring),
        "PARALLEL_AGENT_CONTEXT_FORK_ENABLED": "1",
        "CONTEXT_PACKAGE_ENABLED": "1",
        "AGENT_HARNESS_DAG_EXECUTION_MODE": "isolated",
        "MEMORY_SCOPE_POLICY_ENABLED": "1",
        "REQUIRE_SESSION_LINK_STRICT": "1",
        "DEAD_LOOP_DETECTION_ENABLED": "1",
        "RAG_ONLINE_ALIGNMENT_MODE": "enforce",
        "AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED": "1",
        "AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED": "1",
        "AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED": "1",
        "AGENT_EVOLUTION_MODE": "candidate_only",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)

    class _ToolManager:
        def get_mcp_runtime_status(self):
            return {
                "enabled": True,
                "status": "enabled",
                "connected": ["filesystem"],
                "startup": {"filesystem": {"status": "connected", "tool_count": 2, "error": ""}},
                "registry_path": "config/mcp_servers.dev.json",
            }

    monkeypatch.setattr(main, "_tool_manager", _ToolManager())
    monkeypatch.setattr(main, "_document_skill_service", object())

    snapshot = main.runtime_capabilities_snapshot()

    assert snapshot["name"] == DOCFLOW_NAME
    assert snapshot["version"] == DOCFLOW_VERSION
    assert set(snapshot["capabilities"]) == {
        "evidence_board", "hitl", "context_fork", "context_package", "dead_loop_detector",
        "knowledge_evolution", "mcp", "rag_online_alignment"
    }
    assert all(
        capability["status"] == "enabled"
        for name, capability in snapshot["capabilities"].items()
        if name != "evidence_board"
    )
    assert snapshot["capabilities"]["evidence_board"]["status"] == "disabled"
    assert snapshot["capabilities"]["mcp"]["registry"] == "config/mcp_servers.dev.json"
    assert any(route.path == "/admin/runtime-capabilities" for route in main.app.routes)

    monkeypatch.setenv("REQUIRE_SESSION_LINK_STRICT", "0")
    degraded = main.runtime_capabilities_snapshot()
    assert degraded["capabilities"]["context_package"]["status"] == "degraded"
    assert degraded["capabilities"]["context_package"]["effective_mode"] == "disabled"


def test_mcp_registry_flags_and_unknown_tool_policy_fail_closed(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text(
        '{"servers":{"disabled":{"enabled":false,"auto_connect":true,"command":"npx"}}}',
        encoding="utf-8",
    )
    registry = MCPServerRegistry(path=str(path))
    registry.reload()
    entry = registry.get("disabled")
    assert entry is not None
    assert entry.enabled is False
    assert entry.auto_connect is True

    manager = MCPToolManager.__new__(MCPToolManager)
    manifest = manager._manifest_for_mcp_tool(
        MCPServerConfig(name="external", trusted=False),
        MCPToolDef(name="undeclared", annotations={"readOnlyHint": True}),
        "mcp__external__undeclared",
    )
    assert manifest.read_write == "write"
    assert manifest.risk_level == "high"
    assert manifest.requires_approval is True


def test_mysql_toolbox_registry_has_explicit_read_and_write_policies():
    registry = MCPServerRegistry(path="config/mcp_servers.dev.json")
    registry.reload()
    entry = registry.get("toolbox-mysql")
    assert entry is not None
    assert "@toolbox-sdk/server@1.6.0" in entry.args
    assert entry.tool_policy["list_tables"].read_write == "read"
    assert entry.tool_policy["list_tables"].requires_approval is False
    assert entry.tool_policy["execute_sql"].read_write == "write"
    assert entry.tool_policy["execute_sql"].requires_approval is True


def test_dev_secret_bootstrap_is_idempotent_and_generates_aes256(monkeypatch, tmp_path):
    import scripts.bootstrap_dev_features as bootstrap

    secret_dir = tmp_path / ".dev-secrets"
    keyring_path = secret_dir / "hitl-keyring.json"
    env_path = tmp_path / ".env.dev.local"
    monkeypatch.setattr(bootstrap, "SECRET_DIR", secret_dir)
    monkeypatch.setattr(bootstrap, "KEYRING_PATH", keyring_path)
    monkeypatch.setattr(bootstrap, "ENV_PATH", env_path)

    bootstrap.bootstrap()
    first_keyring = keyring_path.read_text(encoding="utf-8")
    first_env = env_path.read_text(encoding="utf-8")
    bootstrap.bootstrap()

    assert keyring_path.read_text(encoding="utf-8") == first_keyring
    assert env_path.read_text(encoding="utf-8") == first_env
    key = json.loads(first_keyring)[bootstrap.ACTIVE_KEY_ID]
    assert len(base64.b64decode(key)) == 32
