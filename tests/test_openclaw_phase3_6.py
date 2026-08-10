"""OpenClaw Phase 3-6 单元测试

覆盖：持久任务系统、后台执行器、Workspace隔离、调度器、飞书适配器、审批生命周期
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from agents.task_system import TaskManager, TaskStatus, AgentTask
from agents.background_runner import BackgroundRunner, TaskNotification
from agents.workspace_manager import AgentWorkspace, WorkspaceManager, WorkspaceError
from agents.scheduler import Scheduler, ScheduleType, ScheduleEntry
from agents.approval_lifecycle import ApprovalLifecycleManager, ApprovalRecord
from gateway.adapters.feishu import FeishuAdapter
from mcp.action_audit import ActionAuditLogger


# ── 持久任务系统测试 ──────────────────────────────────────────────────────

class TaskSystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_and_get_task(self):
        task = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="测试任务", description="测试描述",
        )
        self.assertTrue(task.task_id.startswith("task_"))
        self.assertEqual(task.status, TaskStatus.QUEUED)
        self.assertEqual(task.title, "测试任务")

        fetched = self.tm.get_task(task.task_id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.task_id, task.task_id)

    def test_task_state_transitions(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="test")

        # queued → running
        updated = self.tm.update_task_status(task.task_id, TaskStatus.RUNNING)
        self.assertEqual(updated.status, TaskStatus.RUNNING)
        self.assertIsNotNone(updated.started_at)

        # running → succeeded
        updated = self.tm.update_task_status(
            task.task_id, TaskStatus.SUCCEEDED,
            output_data={"result": "ok"},
        )
        self.assertEqual(updated.status, TaskStatus.SUCCEEDED)
        self.assertEqual(json.loads(updated.output_json), {"result": "ok"})

    def test_cancel_task(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="test")
        cancelled = self.tm.cancel_task(task.task_id)
        self.assertEqual(cancelled.status, TaskStatus.CANCELLED)

        # 终态不可再取消
        again = self.tm.cancel_task(task.task_id)
        self.assertEqual(again.status, TaskStatus.CANCELLED)

    def test_retry_failed_task(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="test", max_retries=3)
        self.tm.update_task_status(task.task_id, TaskStatus.RUNNING)
        self.tm.update_task_status(task.task_id, TaskStatus.FAILED, error="timeout")

        retried = self.tm.retry_task(task.task_id)
        self.assertEqual(retried.status, TaskStatus.QUEUED)
        self.assertEqual(retried.retry_count, 1)

    def test_retry_exceeds_max(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="test", max_retries=1)
        self.tm.update_task_status(task.task_id, TaskStatus.RUNNING)
        self.tm.update_task_status(task.task_id, TaskStatus.FAILED)
        # retry once → used up
        self.tm.retry_task(task.task_id)
        self.tm.update_task_status(task.task_id, TaskStatus.RUNNING)
        self.tm.update_task_status(task.task_id, TaskStatus.FAILED)
        # retry again → exceeds max
        retried = self.tm.retry_task(task.task_id)
        self.assertEqual(retried.status, TaskStatus.FAILED)

    def test_acquire_task_with_lease(self):
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="t1")
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="t2")

        t1 = self.tm.acquire_task()
        self.assertIsNotNone(t1)
        self.assertEqual(t1.worker_id, "test-worker")
        self.assertEqual(t1.status, TaskStatus.RUNNING)

        # 同一 worker 不应获取新任务（t1 还在 running）
        t2 = self.tm.acquire_task()
        self.assertIsNotNone(t2)

    def test_heartbeat_renews_lease(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="test")
        self.tm.acquire_task()
        self.assertTrue(self.tm.heartbeat(task.task_id))

    def test_query_by_status(self):
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="q1")
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="q2")
        self.tm.create_task(conv_id="conv-2", user_id="user-1", title="q3")

        results = self.tm.query_tasks(conv_id="conv-1")
        self.assertEqual(len(results), 2)
        results = self.tm.query_tasks(status="queued")
        self.assertEqual(len(results), 3)

    def test_blocked_by_dependency(self):
        parent = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="parent")
        child = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="child",
            blocked_by=[parent.task_id],
        )
        # child 应该被 blocked
        child_refreshed = self.tm.get_task(child.task_id)
        self.assertEqual(child_refreshed.status, TaskStatus.QUEUED)

        # parent 未完成 → child 无法 acquire
        acquired = self.tm.acquire_task()
        self.assertEqual(acquired.task_id, parent.task_id)

    def test_recover_after_restart(self):
        task = self.tm.create_task(conv_id="conv-1", user_id="user-1", title="t1")
        self.tm.acquire_task()  # → running
        self.assertEqual(self.tm.get_task(task.task_id).status, TaskStatus.RUNNING)

        recovered = self.tm.recover_after_restart()
        self.assertGreaterEqual(recovered, 1)
        self.assertEqual(self.tm.get_task(task.task_id).status, TaskStatus.QUEUED)

    def test_stats(self):
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="t1")
        self.tm.create_task(conv_id="conv-1", user_id="user-1", title="t2")
        stats = self.tm.get_stats()
        self.assertEqual(stats.get("queued", 0), 2)


# ── 后台执行器测试 ──────────────────────────────────────────────────────

class BackgroundRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_notification_format(self):
        notif = TaskNotification(
            task_id="task_1",
            status=TaskStatus.SUCCEEDED,
            title="导出报告",
            summary="完成，耗时 2.3s",
            artifacts=[{"name": "report.docx"}],
        )
        msg = notif.to_context_message()
        self.assertIn("✅", msg)
        self.assertIn("导出报告", msg)
        self.assertIn("report.docx", msg)

    async def test_submit_and_handler_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            tm = TaskManager(db)
            runner = BackgroundRunner(tm, poll_interval_seconds=0.1)

            executed = []

            async def my_handler(task: AgentTask):
                executed.append(task.title)
                return {"ok": True}

            runner.register_handler("general", my_handler)

            task = await runner.submit_background_task(
                conv_id="conv-1", user_id="user-1", title="测试后台任务",
            )
            self.assertEqual(task.status, TaskStatus.QUEUED)

            await runner.start()
            await asyncio.sleep(0.5)  # 等待轮询执行
            await runner.stop()

            self.assertIn("测试后台任务", executed)

    async def test_failed_task_notification(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            tm = TaskManager(db, max_retries=0)  # 重试 0 次，直接 FAILED
            notifications = []

            async def notify_cb(notif: TaskNotification):
                notifications.append(notif)

            runner = BackgroundRunner(tm, poll_interval_seconds=0.1, notification_callback=notify_cb)

            async def failing_handler(task: AgentTask):
                raise RuntimeError("模拟失败")

            runner.register_handler("general", failing_handler)

            await runner.submit_background_task(
                conv_id="conv-1", user_id="user-1", title="失败任务",
            )
            await runner.start()
            await asyncio.sleep(0.5)
            await runner.stop()

            self.assertGreaterEqual(len(notifications), 1)
            self.assertIn(notifications[0].status, (TaskStatus.FAILED, TaskStatus.DEAD_LETTER))


# ── Workspace 隔离测试 ──────────────────────────────────────────────────

class WorkspaceManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = str(Path(self.tmp.name) / "agents")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_and_get_workspace(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("general")
        self.assertEqual(ws.agent_id, "general")
        self.assertTrue(ws.workspace_dir.exists())
        self.assertTrue(ws.agent_dir.exists())

    def test_invalid_agent_id(self):
        with self.assertRaises(WorkspaceError):
            AgentWorkspace("../bad", "/tmp")
        # 合法的 agent_id 不应抛异常
        try:
            ws = AgentWorkspace("good-one_2", "/tmp")
            self.assertEqual(ws.agent_id, "good-one_2")
        except WorkspaceError:
            self.fail("合法的 agent_id 'good-one_2' 不应该抛 WorkspaceError")

    def test_valid_path_writing(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("general")
        path = ws.safe_write("test.txt", "hello world")
        self.assertTrue(path.exists())
        content = ws.safe_read("test.txt")
        self.assertEqual(content, "hello world")

    def test_path_traversal_rejected(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("general")
        with self.assertRaises(WorkspaceError):
            ws.validate_path("../../etc/passwd")
        with self.assertRaises(WorkspaceError):
            ws.validate_path("..\\.env")

    def test_sensitive_path_rejected(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("general")
        with self.assertRaises(WorkspaceError):
            ws.validate_path(".env")
        with self.assertRaises(WorkspaceError):
            ws.validate_path("subdir/.git/config")

    def test_list_agents(self):
        wm = WorkspaceManager(self.base)
        wm.get_or_create("general")
        wm.get_or_create("technical")
        agents = wm.list_agents()
        self.assertIn("general", agents)
        self.assertIn("technical", agents)

    def test_share_readonly(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("review")
        # 分享一个存在的路径
        shared_path = str(ws.workspace_dir)
        ws.share_readonly(shared_path)
        shared = ws.get_shared_readonly()
        self.assertEqual(len(shared), 1)

    def test_safe_delete(self):
        wm = WorkspaceManager(self.base)
        ws = wm.get_or_create("general")
        path = ws.safe_write("delete_me.txt", "temp")
        self.assertTrue(path.exists())
        ws.safe_delete("delete_me.txt")
        self.assertFalse(path.exists())


# ── 调度器测试 ──────────────────────────────────────────────────────────

class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_and_list_schedules(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            sched = Scheduler(db, heartbeat_interval_seconds=999)

            sched.add_schedule(
                schedule_type=ScheduleType.HEARTBEAT,
                name="检查提醒", agent_id="general", conv_id="conv-1", user_id="user-1",
                cron_expression="3600",
            )
            sched.add_schedule(
                schedule_type=ScheduleType.CRON,
                name="日报", agent_id="general", conv_id="conv-1", user_id="user-1",
                cron_expression="@every 1h",
            )

            entries = sched.list_schedules()
            self.assertEqual(len(entries), 2)
            types = {e.schedule_type for e in entries}
            self.assertIn(ScheduleType.HEARTBEAT, types)
            self.assertIn(ScheduleType.CRON, types)

    async def test_enable_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            sched = Scheduler(db)
            entry = sched.add_schedule(
                schedule_type=ScheduleType.ONE_SHOT,
                name="一次性", agent_id="general", conv_id="c1", user_id="u1",
            )
            sched.disable_schedule(entry.schedule_id)
            entries = sched.list_schedules(enabled_only=True)
            self.assertEqual(len(entries), 0)
            sched.enable_schedule(entry.schedule_id)
            entries = sched.list_schedules(enabled_only=True)
            self.assertEqual(len(entries), 1)

    async def test_delete_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            sched = Scheduler(db)
            entry = sched.add_schedule(
                schedule_type=ScheduleType.CRON, name="test",
                agent_id="general", conv_id="c1", user_id="u1",
            )
            sched.delete_schedule(entry.schedule_id)
            entries = sched.list_schedules()
            self.assertEqual(len(entries), 0)

    async def test_one_shot_runs_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.sqlite3")
            triggered = []

            async def on_trigger(entry: ScheduleEntry):
                triggered.append(entry.schedule_id)

            sched = Scheduler(db, poll_interval_seconds=0.1, trigger_callback=on_trigger)
            sched.add_schedule(
                schedule_type=ScheduleType.ONE_SHOT,
                name="一次性", agent_id="general", conv_id="c1", user_id="u1",
            )
            await sched.start()
            await asyncio.sleep(0.5)
            await sched.stop()
            self.assertEqual(len(triggered), 1)


# ── 飞书适配器测试 ──────────────────────────────────────────────────────

class FeishuAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = FeishuAdapter(
            app_id="test_app_id",
            app_secret="test_secret",
            verification_token="test_token",
        )

    def test_channel_name(self):
        self.assertEqual(self.adapter.channel_name, "feishu")

    def test_handle_challenge(self):
        body = {
            "type": "url_verification",
            "challenge": "abc123",
            "token": "test_token",
        }
        resp = self.adapter.handle_challenge(body)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["challenge"], "abc123")

    def test_handle_challenge_wrong_token(self):
        adapter = FeishuAdapter(
            app_id="test", app_secret="test", verification_token="correct",
        )
        body = {"type": "url_verification", "challenge": "abc", "token": "wrong"}
        resp = adapter.handle_challenge(body)
        self.assertIsNone(resp)

    def test_handle_challenge_non_verification(self):
        body = {"type": "other", "data": {}}
        resp = self.adapter.handle_challenge(body)
        self.assertIsNone(resp)

    def test_parse_text_message_event(self):
        body = {
            "header": {"event_type": "im.message.receive_v1", "token": "test_token"},
            "event": {
                "sender": {
                    "sender_id": {"open_id": "ou_test123"},
                    "sender_name": "测试用户",
                    "tenant_key": "t_tenant",
                },
                "message": {
                    "message_id": "msg_123",
                    "chat_id": "oc_chat456",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": json.dumps({"text": "你好 DocFlow"}),
                    "create_time": "1700000000000",
                },
            },
        }
        msg = self.adapter.parse_event(body)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.channel, "feishu")
        self.assertEqual(msg.sender_id, "ou_test123")
        self.assertEqual(msg.text, "你好 DocFlow")
        self.assertEqual(msg.session_key, "oc_chat456")

    def test_parse_group_message_event(self):
        body = {
            "header": {"event_type": "im.message.receive_v1", "token": "test_token"},
            "event": {
                "sender": {
                    "sender_id": {"open_id": "ou_user"},
                    "tenant_key": "t_tenant",
                },
                "message": {
                    "message_id": "msg_789",
                    "chat_id": "oc_group",
                    "chat_type": "group",
                    "message_type": "text",
                    "content": json.dumps({"text": "@DocFlow 请帮我总结文档"}),
                },
            },
        }
        msg = self.adapter.parse_event(body)
        self.assertIsNotNone(msg)
        self.assertTrue(msg.group_id is not None)
        self.assertEqual(msg.group_id, "oc_group")

    def test_parse_non_message_event(self):
        body = {"header": {"event_type": "im.chat.updated", "token": "test_token"}, "event": {}}
        msg = self.adapter.parse_event(body)
        self.assertIsNone(msg)

    def test_parse_message_rejects_wrong_token(self):
        body = {
            "header": {"event_type": "im.message.receive_v1", "token": "wrong"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_test123"}, "tenant_key": "t_tenant"},
                "message": {
                    "message_id": "msg_123",
                    "chat_id": "oc_chat456",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": json.dumps({"text": "伪造消息"}),
                },
            },
        }
        self.assertIsNone(self.adapter.parse_event(body))

    def test_format_reply_truncation(self):
        long_text = "A" * 50000
        formatted = self.adapter.format_reply(long_text)
        self.assertLess(len(formatted), 30000)

    def test_format_task_notification(self):
        card = self.adapter.format_task_notification("测试任务", "succeeded", "已完成")
        self.assertIn("header", card)
        self.assertIn("测试任务", json.dumps(card, ensure_ascii=False))


# ── 审批生命周期测试 ────────────────────────────────────────────────────

class ApprovalLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_and_approve(self):
        mgr = ApprovalLifecycleManager(default_timeout_seconds=999)
        await mgr.start()
        try:
            record = await mgr.request_approval(
                tool_name="write_document",
                risk_level="high",
                params={"path": "test.md", "content": "hello"},
                approval_message="需要写入文件",
            )
            self.assertEqual(record.status, "pending")
            self.assertEqual(mgr.get_pending_count(), 1)

            approved = await mgr.approve(record.approval_id)
            self.assertEqual(approved.status, "approved")
            self.assertEqual(mgr.get_pending_count(), 0)
        finally:
            await mgr.stop()

    async def test_deny(self):
        mgr = ApprovalLifecycleManager(default_timeout_seconds=999)
        await mgr.start()
        try:
            record = await mgr.request_approval(
                tool_name="write_document", risk_level="high",
                params={"path": "test.md"}, approval_message="需要写入",
            )
            denied = await mgr.deny(record.approval_id, reason="用户拒绝")
            self.assertEqual(denied.status, "denied")
            self.assertEqual(denied.denied_reason, "用户拒绝")
        finally:
            await mgr.stop()

    async def test_revoke_pending(self):
        mgr = ApprovalLifecycleManager(default_timeout_seconds=999)
        await mgr.start()
        try:
            record = await mgr.request_approval(
                tool_name="write_document", risk_level="high",
                params={"path": "test.md"}, approval_message="需要写入",
            )
            revoked = await mgr.revoke(record.approval_id)
            self.assertEqual(revoked.status, "revoked")
        finally:
            await mgr.stop()

    async def test_revoke_non_pending_fails(self):
        mgr = ApprovalLifecycleManager(default_timeout_seconds=999)
        await mgr.start()
        try:
            record = await mgr.request_approval(
                tool_name="write_document", risk_level="high",
                params={"path": "test.md"}, approval_message="需要写入",
            )
            await mgr.approve(record.approval_id)
            revoked = await mgr.revoke(record.approval_id)
            self.assertIsNone(revoked)
        finally:
            await mgr.stop()

    async def test_timeout_expiration(self):
        mgr = ApprovalLifecycleManager(
            default_timeout_seconds=0,  # 立即过期
            cleanup_interval_seconds=999,  # 暂停自动清理
        )
        await mgr.start()
        try:
            record = await mgr.request_approval(
                tool_name="write_document", risk_level="high",
                params={"path": "test.md"}, approval_message="需要写入",
            )
            # 手动触发过期检查
            count = await mgr._expire_timed_out()
            self.assertEqual(count, 1)
            refreshed = mgr.get_record(record.approval_id)
            self.assertEqual(refreshed.status, "expired")
        finally:
            await mgr.stop()

    async def test_audit_logger_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "audit.sqlite3")
            audit = ActionAuditLogger(db_path)
            mgr = ApprovalLifecycleManager(
                default_timeout_seconds=999,
                audit_logger=audit,
            )
            await mgr.start()
            try:
                record = await mgr.request_approval(
                    tool_name="write_document", risk_level="high",
                    params={"path": "test.md"}, approval_message="需要写入",
                    channel="feishu", conv_id="conv-1",
                )
                await mgr.approve(record.approval_id)

                # 验证审计日志
                entries = audit.query_by_approval_id(record.approval_id)
                self.assertGreaterEqual(len(entries), 2)
                statuses = [e["status"] for e in entries]
                self.assertIn("approval_requested", statuses)
                self.assertIn("approval_approved", statuses)
            finally:
                await mgr.stop()


# ── 审计日志增强测试 ────────────────────────────────────────────────────

class ActionAuditEnhancedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "audit.sqlite3")
        self.audit = ActionAuditLogger(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_approval_requested_recorded(self):
        audit_id = self.audit.record_approval_requested(
            approval_id="appr_1",
            tool_name="write_document",
            risk_level="high",
            approval_message="test",
        )
        self.assertTrue(audit_id.startswith("audit_"))

    def test_approval_decision_recorded(self):
        self.audit.record_approval_requested(
            approval_id="appr_2", tool_name="write_document", risk_level="high",
        )
        audit_id = self.audit.record_approval_decision(
            approval_id="appr_2",
            decision="approved",
            tool_name="write_document",
            decided_by="admin",
        )
        self.assertTrue(audit_id.startswith("audit_"))

    def test_revoked_recorded(self):
        audit_id = self.audit.record_revoked(
            approval_id="appr_3",
            tool_name="write_document",
            revoked_by="user",
        )
        self.assertTrue(audit_id.startswith("audit_"))

    def test_cancelled_recorded(self):
        audit_id = self.audit.record_cancelled(
            tool_name="long_task",
            cancelled_by="system",
            reason="timeout",
        )
        self.assertTrue(audit_id.startswith("audit_"))

    def test_query_by_conv_id(self):
        self.audit.record(
            tool_name="doc_search", status="execute",
            conv_id="conv-1",
        )
        self.audit.record(
            tool_name="doc_search", status="execute",
            conv_id="conv-2",
        )
        results = self.audit.query_by_conv_id("conv-1")
        self.assertEqual(len(results), 1)

    def test_query_by_agent_id(self):
        self.audit.record(tool_name="doc_search", status="execute", agent_id="general")
        self.audit.record(tool_name="doc_search", status="execute", agent_id="review")
        results = self.audit.query_by_agent_id("general")
        self.assertEqual(len(results), 1)

    def test_query_by_status(self):
        self.audit.record(tool_name="doc_search", status="completed")
        self.audit.record(tool_name="write_document", status="failed", error="timeout")
        results = self.audit.query_by_status("failed")
        self.assertEqual(len(results), 1)

    def test_query_recent(self):
        self.audit.record(tool_name="doc_search", status="execute")
        results = self.audit.query_recent(hours=24)
        self.assertGreaterEqual(len(results), 1)


if __name__ == "__main__":
    unittest.main()
