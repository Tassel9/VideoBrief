from types import SimpleNamespace

import pytest

from agents.coordination.artifacts import ArtifactPublisher
from agents.coordination.config import CoordinationConfig
from agents.coordination.errors import InvalidCoordinationTransitionError
from agents.coordination.finalizer import CoordinationFinalizer
from agents.coordination.progress import RuleBasedProgressAssessor
from agents.coordination.registry import AgentRegistry
from agents.coordination.reviewer import ReviewPolicyRegistry, ReviewerAdapter, ReviewWorker
from agents.coordination.runtime import EvidenceBoardApplication
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import ArtifactDraft, CoordinationMode, PrincipalScope
from agents.coordination.worker import SpecialistWorker
from agents.coordinator_agent import CoordinatorAgent


class FakeSpecialist:
    def __init__(self, agent_id: str, capability: str):
        self.agent_id = agent_id
        self.agent_version = "v1"
        self.capabilities = frozenset(
            {capability, "citation"} | ({"synthesis"} if agent_id == "general" else set())
        )

    async def execute(self, packet):
        assert packet.scope.tenant_id == "tenant-a"
        assert packet.work_item.run_id == packet.goal.run_id
        assert packet.work_item.goal_version == packet.goal.goal_version
        assert packet.work_item.required_capabilities[0] in self.capabilities
        synthesis = "synthesis" in packet.work_item.required_capabilities
        content = (
            "synthesis: " + " | ".join(str(value) for value in packet.artifact_contents.values())
            if synthesis
            else f"{self.agent_id} result for {packet.goal.goal}"
        )
        return ArtifactDraft(
            artifact_type="synthesis" if synthesis else f"{self.agent_id}_analysis",
            media_type="text/markdown",
            content=content,
            provenance={"agent_id": self.agent_id, "agent_version": self.agent_version},
            inference_only=True,
        )


class AcceptingCritic:
    disabled = False

    async def review(self, **kwargs):
        return SimpleNamespace(passed=True, issues=[], confidence=0.95, raw_response='{"passed":true}')


class DisabledCritic:
    disabled = True


@pytest.fixture
def coordination(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("HITL_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    store = CoordinationStore(str(tmp_path / "coordination.sqlite3"))
    publisher = ArtifactPublisher(store)
    policies = ReviewPolicyRegistry("config/coordination/review_policies.yaml", store=store)
    registry = AgentRegistry("config/coordination/agent_registry.yaml", store=store)
    return store, publisher, policies, registry


def _config(mode: CoordinationMode) -> CoordinationConfig:
    return CoordinationConfig(
        mode=mode,
        canary_percent=0,
        event_transport="sqlite_outbox",
        max_rounds=12,
        max_replans=2,
        work_item_lease_seconds=30,
        max_reworks=2,
        review_policy_path="config/coordination/review_policies.yaml",
        registry_path="config/coordination/agent_registry.yaml",
        retention_policy_path="config/coordination/retention.yaml",
        single_host=True,
    )


@pytest.mark.asyncio
async def test_dynamic_board_claim_review_and_explicit_adoption(coordination):
    store, publisher, policies, registry = coordination
    scope = PrincipalScope("tenant-a", "user-a", session_id="session-a")
    coordinator = CoordinatorAgent(
        store,
        RuleBasedProgressAssessor(),
        CoordinationFinalizer(store, publisher),
    )
    board = await coordinator.start(
        scope=scope,
        request_id="request-1",
        goal="compare the documents",
        completion_criteria=("return independent grounded analyses",),
    )
    assert len(board["work_items"]) == 2
    assert {item["status"] for item in board["work_items"]} == {"ready"}

    general = SpecialistWorker(
        store,
        registry,
        policies,
        publisher,
        FakeSpecialist("general", "general_analysis"),
        scope=scope,
        poll_seconds=0.01,
    )
    technical = SpecialistWorker(
        store,
        registry,
        policies,
        publisher,
        FakeSpecialist("technical", "technical_analysis"),
        scope=scope,
        poll_seconds=0.01,
    )
    assert await general.run_once()
    assert await technical.run_once()

    deliveries = store.claim_deliveries(
        consumer_group="reviewer:review", worker_id="review-worker", lease_seconds=30, limit=10
    )
    reviewer = ReviewWorker(
        store,
        publisher,
        ReviewerAdapter(AcceptingCritic()),
        worker_id="review-worker",
    )
    assert len(deliveries) == 2
    for delivery in deliveries:
        await reviewer.handle_delivery(delivery)

    interim = store.get_board_snapshot(board["run"]["run_id"], scope=scope)
    assert {item["status"] for item in interim["work_items"]} == {"accepted"}
    assert {item["review_state"] for item in interim["artifacts"]} == {"accepted"}
    assert {item["adoption_state"] for item in interim["artifacts"]} == {"pending"}

    await coordinator.step(board["run"]["run_id"], scope=scope)
    synthesis_board = store.get_board_snapshot(board["run"]["run_id"], scope=scope)
    synthesis_item = next(
        item for item in synthesis_board["work_items"]
        if "synthesis" in item["required_capabilities"]
    )
    assert synthesis_item["status"] == "ready"
    assert await general.run_once()
    synthesis_delivery = store.claim_deliveries(
        consumer_group="reviewer:review", worker_id="review-worker", lease_seconds=30, limit=1
    )[0]
    await reviewer.handle_delivery(synthesis_delivery)
    await coordinator.step(board["run"]["run_id"], scope=scope)
    completed = store.get_board_snapshot(board["run"]["run_id"], scope=scope)
    assert completed["run"]["status"] == "succeeded"
    assert {item["adoption_state"] for item in completed["artifacts"]} == {"adopted", "not_adopted"}
    assert [item["artifact_type"] for item in completed["artifacts"] if item["adoption_state"] == "adopted"] == ["synthesis"]
    assert "general result" in completed["run"]["result"]["content"]
    assert "technical result" in completed["run"]["result"]["content"]


@pytest.mark.asyncio
async def test_mandatory_review_disabled_is_fail_closed(coordination):
    store, publisher, policies, registry = coordination
    scope = PrincipalScope("tenant-a", "user-a")
    coordinator = CoordinatorAgent(
        store,
        RuleBasedProgressAssessor(),
        CoordinationFinalizer(store, publisher),
    )
    board = await coordinator.start(scope=scope, request_id="request-2", goal="analyze")
    worker = SpecialistWorker(
        store,
        registry,
        policies,
        publisher,
        FakeSpecialist("general", "general_analysis"),
        scope=scope,
    )
    assert await worker.run_once()
    delivery = store.claim_deliveries(
        consumer_group="reviewer:review", worker_id="review-worker", lease_seconds=30, limit=1
    )[0]
    review_worker = ReviewWorker(
        store,
        publisher,
        ReviewerAdapter(DisabledCritic()),
        worker_id="review-worker",
    )
    await review_worker.handle_delivery(delivery)
    current = store.get_board_snapshot(board["run"]["run_id"], scope=scope)
    assert current["reviews"][0]["decision"] == "abstain"
    assert current["artifacts"][0]["review_state"] == "pending"
    reviewed_work_item_id = current["artifacts"][0]["work_item_id"]
    reviewed_work_item = next(
        value for value in current["work_items"] if value["work_item_id"] == reviewed_work_item_id
    )
    assert reviewed_work_item["status"] == "reviewing"


@pytest.mark.asyncio
async def test_application_executes_dynamic_board_without_prebuilt_graph(coordination):
    store, _, _, _ = coordination
    app = EvidenceBoardApplication(
        store=store,
        config=_config(CoordinationMode.ENFORCE),
        specialists={
            "general": FakeSpecialist("general", "general_analysis"),
            "technical": FakeSpecialist("technical", "technical_analysis"),
        },
        reviewers={"review": ReviewerAdapter(AcceptingCritic())},
    )

    result = await app.execute(
        request_id="request-runtime",
        goal="compare two documents and review the technical details",
        scope=PrincipalScope("tenant-a", "user-a"),
    )

    assert result.status == "succeeded"
    assert {item["status"] for item in result.board["work_items"]} == {"accepted"}
    assert {item["adoption_state"] for item in result.board["artifacts"]} == {"adopted", "not_adopted"}
    assert len(result.board["work_items"]) == 3
    assert "general result" in result.response
    assert "technical result" in result.response
    assert not any("dag" in event["event_type"] for event in store.list_events(
        result.run_id, scope=PrincipalScope("tenant-a", "user-a")
    ))


@pytest.mark.asyncio
async def test_shadow_records_plan_but_never_claims_or_publishes(coordination):
    store, _, _, _ = coordination
    app = EvidenceBoardApplication(
        store=store,
        config=_config(CoordinationMode.SHADOW),
        specialists={"general": FakeSpecialist("general", "general_analysis")},
        reviewers={"review": ReviewerAdapter(AcceptingCritic())},
    )

    result = await app.execute(
        request_id="request-shadow",
        goal="compare documents",
        scope=PrincipalScope("tenant-a", "user-a"),
    )

    assert result.status == "shadow_planned"
    assert result.shadow is True
    assert result.board["work_items"]
    assert {item["status"] for item in result.board["work_items"]} == {"ready"}
    assert result.board["artifacts"] == []
    assert all(item["owner_agent_id"] is None for item in result.board["work_items"])
    assert store.list_claimable_work_items(
        scope=PrincipalScope("tenant-a", "user-a"),
        capabilities=("general_analysis", "technical_analysis", "citation"),
    ) == []
    shadow_item = result.board["work_items"][0]
    with pytest.raises(InvalidCoordinationTransitionError, match="shadow"):
        store.claim_work_item(
            shadow_item["work_item_id"],
            scope=PrincipalScope("tenant-a", "user-a"),
            agent_id="general",
            agent_version="v1",
            registry_snapshot_hash="registry",
            routing_policy_version="route-v1",
            expected_version=int(shadow_item["version"]),
            lease_seconds=30,
        )
