import concurrent.futures

import pytest

from agents.coordination.errors import (
    CoordinationNotFoundError,
    CoordinationVersionConflictError,
    StaleLeaseError,
)
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import PrincipalScope, WorkItem, WorkItemStatus


def _ready_item(run_id: str, *, work_item_id: str = "work_item_1") -> WorkItem:
    return WorkItem(
        work_item_id=work_item_id,
        run_id=run_id,
        tenant_id="tenant-a",
        user_id="user-a",
        goal_version=1,
        creation_key=f"create-{work_item_id}",
        goal="analyze",
        acceptance_criteria=("grounded",),
        required_capabilities=("general_analysis",),
        status=WorkItemStatus.READY,
    )


def test_migration_is_additive_and_checksum_guarded(tmp_path):
    path = tmp_path / "coordination.sqlite3"
    first = CoordinationStore(str(path))
    second = CoordinationStore(str(path))
    with second.hitl._connect() as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        migration = conn.execute(
            "SELECT * FROM docflow_schema_migrations WHERE component='coordination' AND version=1"
        ).fetchone()
    assert "agent_work_items" in tables
    assert "agent_event_deliveries" in tables
    assert migration is not None
    del first, second


def test_only_one_concurrent_claim_wins_and_stale_owner_cannot_transition(tmp_path):
    path = tmp_path / "claim.sqlite3"
    store = CoordinationStore(str(path))
    scope = PrincipalScope("tenant-a", "user-a")
    board = store.create_run(scope=scope, request_id="request-1", goal="analyze")
    run_id = board["run"]["run_id"]
    store.create_work_item(_ready_item(run_id), scope=scope, created_by="coordinator")

    def claim(agent_id: str):
        candidate = CoordinationStore(str(path)).get_work_item("work_item_1", scope=scope)
        return CoordinationStore(str(path)).claim_work_item(
            "work_item_1",
            scope=scope,
            agent_id=agent_id,
            agent_version="v1",
            registry_snapshot_hash="registry",
            routing_policy_version="route-v1",
            expected_version=int(candidate["version"]),
            lease_seconds=30,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(claim, f"agent-{index}") for index in range(20)]
    successes = []
    failures = []
    for future in futures:
        try:
            successes.append(future.result())
        except CoordinationVersionConflictError as exc:
            failures.append(exc)
    assert len(successes) == 1
    assert len(failures) == 19
    winner = successes[0]
    with pytest.raises(StaleLeaseError):
        store.transition_work_item(
            "work_item_1",
            scope=scope,
            expected_version=int(winner["version"]),
            target=WorkItemStatus.RUNNING,
            actor_id="not-owner",
            lease_epoch=int(winner["lease_epoch"]),
        )


def test_tenant_boundary_hides_work_items(tmp_path):
    store = CoordinationStore(str(tmp_path / "tenant.sqlite3"))
    owner = PrincipalScope("tenant-a", "user-a")
    board = store.create_run(scope=owner, request_id="request-1", goal="analyze")
    item = store.create_work_item(_ready_item(board["run"]["run_id"]), scope=owner, created_by="coordinator")
    with pytest.raises(CoordinationNotFoundError):
        store.get_work_item(item["work_item_id"], scope=PrincipalScope("tenant-b", "user-b"))


def test_consumer_deliveries_have_independent_ack_fences(tmp_path):
    store = CoordinationStore(str(tmp_path / "delivery.sqlite3"))
    scope = PrincipalScope("tenant-a", "user-a")
    board = store.create_run(scope=scope, request_id="request-1", goal="analyze")
    run_id = board["run"]["run_id"]
    store.replay_delivery(run_id=run_id, consumer_group="audit-a", after_seq=0)
    store.replay_delivery(run_id=run_id, consumer_group="audit-b", after_seq=0)
    first = store.claim_deliveries(consumer_group="audit-a", worker_id="worker-a", lease_seconds=30)[0]
    second = store.claim_deliveries(consumer_group="audit-b", worker_id="worker-b", lease_seconds=30)[0]
    store.ack_delivery(
        first["event_id"], "audit-a", first["claim_epoch"], first["version"], worker_id="worker-a"
    )
    assert store.get_delivery(first["event_id"], "audit-a")["status"] == "processed"
    assert store.get_delivery(second["event_id"], "audit-b")["status"] == "claimed"
    with pytest.raises(StaleLeaseError):
        store.ack_delivery(
            second["event_id"], "audit-b", second["claim_epoch"] - 1, second["version"], worker_id="worker-b"
        )


def test_delivery_claim_can_be_scoped_to_one_run(tmp_path):
    store = CoordinationStore(str(tmp_path / "delivery-scope.sqlite3"))
    scope = PrincipalScope("tenant-a", "user-a")
    run_a = store.create_run(scope=scope, request_id="request-a", goal="a")["run"]["run_id"]
    run_b = store.create_run(scope=scope, request_id="request-b", goal="b")["run"]["run_id"]
    store.replay_delivery(run_id=run_a, consumer_group="reviewer:test")
    store.replay_delivery(run_id=run_b, consumer_group="reviewer:test")

    claimed = store.claim_deliveries(
        consumer_group="reviewer:test",
        worker_id="worker",
        lease_seconds=30,
        run_id=run_b,
    )

    assert claimed
    assert {item["run_id"] for item in claimed} == {run_b}


def test_dead_letter_can_be_explicitly_replayed(tmp_path):
    store = CoordinationStore(str(tmp_path / "dead-letter.sqlite3"))
    scope = PrincipalScope("tenant-a", "user-a")
    run_id = store.create_run(scope=scope, request_id="request", goal="analyze")["run"]["run_id"]
    store.replay_delivery(run_id=run_id, consumer_group="failing-consumer")
    delivery = store.claim_deliveries(
        consumer_group="failing-consumer", worker_id="worker", lease_seconds=30, limit=1
    )[0]
    dead = store.nack_delivery(
        delivery["event_id"],
        "failing-consumer",
        delivery["claim_epoch"],
        delivery["version"],
        worker_id="worker",
        error="injected failure",
        max_retries=1,
        retry_delay_seconds=0,
    )
    assert dead["status"] == "dead_letter"

    store.replay_delivery(run_id=run_id, consumer_group="failing-consumer")
    replayed = store.get_delivery(delivery["event_id"], "failing-consumer")
    assert replayed["status"] == "pending"
    assert replayed["dead_letter_at"] is None
