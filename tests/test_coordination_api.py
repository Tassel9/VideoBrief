import httpx
import pytest
from types import SimpleNamespace

from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import PrincipalScope
from api import main


@pytest.fixture(autouse=True)
def api_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_AUTH_MODE", "legacy")
    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "tenant-a")
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-a")
    monkeypatch.setenv("DOCFLOW_DB_PATH", str(tmp_path / "coordination-api.sqlite3"))


def test_mapping_interruption_preserves_coordination_run_projection():
    payload = main._hitl_result_payload(
        SimpleNamespace(
            interrupted={"run_id": "run-coordination", "status": "waiting_human"},
            agent_outputs=[],
        )
    )
    assert payload == {
        "status": "waiting_human",
        "run_id": "run-coordination",
        "execution_id": None,
        "gate_ids": [],
        "checkpoint_id": None,
        "checkpoint_version": None,
    }


@pytest.mark.asyncio
async def test_board_and_events_are_principal_bound_and_public_only(monkeypatch):
    store = CoordinationStore()
    scope = PrincipalScope("tenant-a", "user-a")
    board = store.create_run(scope=scope, request_id="request-api", goal="analyze")
    run_id = board["run"]["run_id"]
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/agent-runs/{run_id}/board")
        events = await client.get(f"/agent-runs/{run_id}/events")
    assert response.status_code == 200
    assert response.json()["run"]["run_id"] == run_id
    assert events.status_code == 200
    assert events.json()["items"]
    assert "payload" not in events.json()["items"][0]
    assert events.json()["items"][0]["public_payload"]["run_id"] == run_id

    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "tenant-b")
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-b")
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        hidden = await client.get(f"/agent-runs/{run_id}/board")
    assert hidden.status_code == 404


@pytest.mark.asyncio
async def test_control_uses_run_version_cas():
    store = CoordinationStore()
    scope = PrincipalScope("tenant-a", "user-a")
    board = store.create_run(scope=scope, request_id="request-cancel", goal="analyze")
    run = board["run"]
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        conflict = await client.post(
            f"/agent-runs/{run['run_id']}/control",
            json={"command": "cancel", "expected_run_version": run["run_version"] + 1},
        )
        cancelled = await client.post(
            f"/agent-runs/{run['run_id']}/control",
            json={"command": "cancel", "expected_run_version": run["run_version"]},
        )
    assert conflict.status_code == 409
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
