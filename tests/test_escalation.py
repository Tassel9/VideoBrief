"""测试 EscalationManager 人工接管升级路径（R-DL03）"""
import pytest
import uuid
from agents.escalation import (
    EscalationManager,
    EscalationRequest,
    EscalationStatus,
)


class TestEscalationRequest:
    def test_create_request(self):
        req = EscalationRequest(
            escalation_id=str(uuid.uuid4()),
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
            original_message="test message",
            failure_reason="tool_failure",
            suggested_action="manual review needed",
        )
        assert req.status == EscalationStatus.PENDING
        assert req.user_id == "user-1"

    def test_default_status_is_pending(self):
        req = EscalationRequest(
            escalation_id=str(uuid.uuid4()),
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
        )
        assert req.status == EscalationStatus.PENDING


class TestEscalationManager:
    def test_escalate_and_list(self):
        mgr = EscalationManager()
        req = EscalationRequest(
            escalation_id="esc-001",
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
        )
        mgr.escalate(req)
        pending = mgr.list_pending()
        assert len(pending) == 1
        assert pending[0].escalation_id == "esc-001"

    def test_list_filter_by_user(self):
        mgr = EscalationManager()
        req1 = EscalationRequest(
            escalation_id="esc-001",
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
        )
        req2 = EscalationRequest(
            escalation_id="esc-002",
            request_id="req-002",
            user_id="user-2",
            conv_id="conv-2",
            created_at="2026-07-03T00:00:00Z",
        )
        mgr.escalate(req1)
        mgr.escalate(req2)
        assert len(mgr.list_pending(user_id="user-1")) == 1
        assert len(mgr.list_pending(user_id="user-2")) == 1

    def test_acknowledge(self):
        mgr = EscalationManager()
        req = EscalationRequest(
            escalation_id="esc-001",
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
        )
        mgr.escalate(req)
        assert mgr.acknowledge("esc-001") is True
        assert req.status == EscalationStatus.ACKNOWLEDGED

    def test_acknowledge_nonexistent(self):
        mgr = EscalationManager()
        assert mgr.acknowledge("nonexistent") is False

    def test_resolve(self):
        mgr = EscalationManager()
        req = EscalationRequest(
            escalation_id="esc-001",
            request_id="req-001",
            user_id="user-1",
            conv_id="conv-1",
            created_at="2026-07-03T00:00:00Z",
        )
        mgr.escalate(req)
        assert mgr.resolve("esc-001") is True

    def test_max_queue_size(self):
        mgr = EscalationManager(max_queue_size=2)
        for i in range(3):
            mgr.escalate(EscalationRequest(
                escalation_id=f"esc-{i:03d}",
                request_id=f"req-{i:03d}",
                user_id="user-1",
                conv_id="conv-1",
                created_at="2026-07-03T00:00:00Z",
            ))
        pending = mgr.list_pending()
        assert len(pending) == 2
        # Oldest should be evicted
        assert pending[0].escalation_id == "esc-001"
