import agents.hitl.runtime as hitl_runtime
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import new_id
from core.security import Principal, require_user


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "1")
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "1")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    service = HumanDecisionService(HITLStore(str(tmp_path / "hitl.sqlite3")))
    hitl_runtime._service = service
    run = service.ensure_run(
        tenant_id="tenant-a", user_id="owner", request_id="request-a", entrypoint="test"
    )
    interruption = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id=new_id("execution"),
        tenant_id="tenant-a",
        user_id="owner",
        task_id=None,
        checkpoint_state={"messages": []},
        pending_calls=[
            {"id": "call-a", "name": "write_document", "arguments": {"path": "a.md"}}
        ],
    )
    return service, run, interruption


def test_unified_gate_decision_is_202_and_does_not_replay_tool(tmp_path, monkeypatch):
    service, run, interruption = _setup(tmp_path, monkeypatch)
    from api.main import app
    from fastapi.testclient import TestClient

    app.dependency_overrides[require_user] = lambda: Principal(
        user_id="reviewer", tenant_id="tenant-a", roles=("reviewer",), auth_source="test"
    )
    try:
        client = TestClient(app)
        listed = client.get("/human-gates")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["gate_id"] == interruption.gate_ids[0]
        paged = client.get("/human-gates?limit=1")
        cursor = paged.json()["next_cursor"]
        assert cursor
        assert client.get(f"/human-gates?limit=1&cursor={cursor}").json()["items"] == []
        assert client.get(f"/human-gates?limit=1&cursor={cursor}x").status_code == 400
        response = client.post(
            f"/human-gates/{interruption.gate_ids[0]}/decide",
            json={
                "expected_checkpoint_version": 1,
                "decision_id": new_id("decision"),
                "decision": "approve",
            },
        )
        assert response.status_code == 202
        assert response.json()["resume_status"] == "scheduled"
        assert service.store.get_run(run["run_id"])["status"] == "resuming"
    finally:
        app.dependency_overrides.clear()


def test_run_get_events_replay_and_waiting_run_rejects_plain_resume(tmp_path, monkeypatch):
    _, run, _ = _setup(tmp_path, monkeypatch)
    from api.main import app
    from fastapi.testclient import TestClient

    app.dependency_overrides[require_user] = lambda: Principal(
        user_id="owner", tenant_id="tenant-a", roles=("user",), auth_source="test"
    )
    try:
        client = TestClient(app)
        current = client.get(f"/agent-runs/{run['run_id']}")
        assert current.status_code == 200
        assert current.json()["status"] == "waiting_human"
        assert current.headers["etag"].startswith('W/"run-')
        events = client.get(f"/agent-runs/{run['run_id']}/events?stream=false")
        assert events.status_code == 200
        assert [item["event_seq"] for item in events.json()["items"]] == [1, 2, 3, 4]
        resume = client.post(
            f"/agent-runs/{run['run_id']}/resume",
            json={
                "control_request_id": new_id("control"),
                "expected_run_version": current.json()["run_version"],
            },
        )
        assert resume.status_code == 409
        assert resume.json()["detail"]["code"] == "INVALID_STATE_TRANSITION"
    finally:
        app.dependency_overrides.clear()


def test_retired_approval_routes_are_not_exposed(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    from api.main import app
    from fastapi.testclient import TestClient

    app.dependency_overrides[require_user] = lambda: Principal(
        user_id="reviewer", tenant_id="tenant-a", roles=("reviewer",), auth_source="test"
    )
    try:
        client = TestClient(app)
        openapi_paths = client.get("/openapi.json").json()["paths"]
        retired_prefixes = ("/permissions/", "/approvals/")
        assert not any(path.startswith(retired_prefixes) for path in openapi_paths)
    finally:
        app.dependency_overrides.clear()
