import pytest

from agents.coordination.config import CoordinationConfig
from agents.coordination.errors import CoordinationConfigurationError
from agents.coordination.types import CoordinationMode
from agents.execution_router import ExecutionRouter
from agents.types import Strategy


def _config(mode: CoordinationMode, canary_percent: int = 0) -> CoordinationConfig:
    return CoordinationConfig(
        mode=mode,
        canary_percent=canary_percent,
        event_transport="sqlite_outbox",
        max_rounds=12,
        max_replans=2,
        work_item_lease_seconds=120,
        max_reworks=2,
        review_policy_path="config/coordination/review_policies.yaml",
        registry_path="config/coordination/agent_registry.yaml",
        retention_policy_path="config/coordination/retention.yaml",
        single_host=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "expected", "shadow"),
    [
        (CoordinationMode.DISABLED, Strategy.PLAN_AND_SOLVE, None),
        (CoordinationMode.SHADOW, Strategy.PLAN_AND_SOLVE, Strategy.COLLABORATIVE),
        (CoordinationMode.ENFORCE, Strategy.COLLABORATIVE, None),
    ],
)
async def test_complex_route_respects_coordination_mode(mode, expected, shadow):
    router = ExecutionRouter(client=None, coordination_config=_config(mode))
    decision = await router.route(
        "请对比多个文档并进行全面分析，同时给出独立技术审查结果",
        routing_key="tenant:user:request",
    )
    assert decision.strategy == expected
    assert decision.shadow_strategy == shadow
    assert decision.fallback_strategy == Strategy.PLAN_AND_SOLVE
    assert "quality_review" in decision.required_capabilities


@pytest.mark.asyncio
async def test_simple_request_never_enters_coordination_even_in_enforce():
    router = ExecutionRouter(client=None, coordination_config=_config(CoordinationMode.ENFORCE))
    decision = await router.route("你好", routing_key="same-key")
    assert decision.strategy == Strategy.DIRECT_TOOL
    assert decision.candidate_strategies == (Strategy.DIRECT_TOOL,)


def test_canary_assignment_is_stable():
    config = _config(CoordinationMode.CANARY, canary_percent=30)
    assert config.selected_for_request("tenant:user:task") == config.selected_for_request(
        "tenant:user:task"
    )


def test_enforce_requires_durable_hitl_controls(monkeypatch):
    monkeypatch.setenv("EVIDENCE_BOARD_MODE", "enforce")
    monkeypatch.setenv("DOCFLOW_DEPLOYMENT_TOPOLOGY", "single_host")
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "0")
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "0")
    with pytest.raises(CoordinationConfigurationError, match="HITL"):
        CoordinationConfig.from_env()
