import pytest

import agents.hitl.runtime as hitl_runtime
from agents.background_runner import BackgroundRunner
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.task_system import TaskManager


class Manifest:
    idempotent = False


class ToolManager:
    def get_manifest(self, tool_name):
        return Manifest()


@pytest.mark.asyncio
async def test_first_step_unknown_write_creates_recovery_gate_and_stops_handler(tmp_path, monkeypatch):
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "1")
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "1")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    db = str(tmp_path / "hitl.sqlite3")
    manager = TaskManager(db)
    service = HumanDecisionService(HITLStore(db))
    hitl_runtime._service = service
    task = manager.create_task(
        conv_id="c",
        user_id="u",
        tenant_id="t",
        agent_id="general",
        title="write",
        description="write a file",
    )
    acquired = manager.acquire_task()
    assert acquired is not None
    manager.create_step(
        task_id=task.task_id,
        step_index=1,
        tool_name="write_document",
        tool_params={"path": "a.md"},
        status="running",
    )
    runner = BackgroundRunner(manager)
    runner.set_tool_manager(ToolManager())
    called = False

    async def handler(_task):
        nonlocal called
        called = True
        return {}

    runner.register_handler("general", handler)
    await runner._execute_task(acquired)

    assert called is False
    recovered = manager.get_task(task.task_id)
    assert recovered.status.value == "waiting_human"
    assert recovered.run_id.startswith("run_")
    gates = service.store.list_gates(tenant_id="t", run_id=recovered.run_id)
    assert gates[0]["gate_type"] == "recovery_confirmation"
