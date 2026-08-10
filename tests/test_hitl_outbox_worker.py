from __future__ import annotations

import pytest

from agents.hitl.runtime import HITLOutboxWorker
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore


@pytest.mark.asyncio
async def test_outbox_worker_delivers_public_events_once(tmp_path, monkeypatch):
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    service = HumanDecisionService(store)
    service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="test")
    worker = HITLOutboxWorker(service)
    delivered = []

    async def capture(event):
        delivered.append(event["event_id"])

    worker.webhook_url = "https://notify.example.test/hitl"
    monkeypatch.setattr(worker, "_send", capture)
    assert await worker.deliver_once() == 2
    # run_created/run_running are audit events but not notification types.
    assert delivered == []
    assert await worker.deliver_once() == 0
