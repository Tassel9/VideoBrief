"""R-LT01~LT03: 跨天长任务 — 步骤持久化、断点恢复、幂等检查 单元测试

覆盖：
  - agent_task_steps 表的 CRUD 操作
  - 断点恢复上下文 (ResumeContext)
  - 步骤级幂等检查 (IdempotencyResult)
  - TaskManager pause/resume
  - BackgroundRunner 断点恢复逻辑
  - BaseAgent step persistence hooks
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from agents.task_system import (
    TaskManager, TaskStatus, AgentTask, AgentTaskStep,
    ResumeContext, IdempotencyResult, TERMINAL_STATUSES,
)
from agents.background_runner import BackgroundRunner, TaskNotification


# ── Schema migration regression ───────────────────────────────────────────

class TaskSchemaMigrationTests(unittest.TestCase):
    def test_legacy_task_table_adds_tenant_before_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "legacy.sqlite3")
            with closing(sqlite3.connect(db_path)) as conn:
                with conn:
                    conn.execute(
                        """
                        CREATE TABLE agent_tasks (
                            task_id TEXT PRIMARY KEY,
                            parent_task_id TEXT,
                            conv_id TEXT NOT NULL,
                            status TEXT NOT NULL DEFAULT 'queued',
                            worker_id TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )

            manager = TaskManager.__new__(TaskManager)
            manager._db_path = db_path
            manager._init_db()

            with closing(sqlite3.connect(db_path)) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_tasks)")}
                indexes = {row[1] for row in conn.execute("PRAGMA index_list(agent_tasks)")}

            self.assertIn("tenant_id", columns)
            self.assertIn("idx_tasks_tenant_id", indexes, indexes)


# ── 步骤 CRUD 测试 ─────────────────────────────────────────────────────────

class StepCRUDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")
        self.task = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="测试任务",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_and_get_step(self):
        step = self.tm.create_step(
            task_id=self.task.task_id,
            step_index=1,
            thought="需要检索文档",
            tool_name="doc_search",
            tool_params={"query": "test"},
            status="running",
        )
        self.assertTrue(step.step_id.startswith("step_"))
        self.assertEqual(step.step_index, 1)
        self.assertEqual(step.tool_name, "doc_search")
        self.assertEqual(step.status, "running")
        self.assertNotEqual(step.tool_params_hash, "")
        self.assertIsNotNone(step.started_at)

        fetched = self.tm.get_step(step.step_id)
        self.assertEqual(fetched.step_id, step.step_id)

    def test_create_step_without_tool(self):
        """纯文本步骤（最终答案）无 tool_name 时 params_hash 为空。"""
        step = self.tm.create_step(
            task_id=self.task.task_id,
            step_index=2,
            thought="最终回答内容...",
            status="running",
        )
        self.assertEqual(step.tool_name, "")
        self.assertEqual(step.tool_params_hash, "")

    def test_update_step(self):
        step = self.tm.create_step(
            task_id=self.task.task_id, step_index=1,
            thought="initial", status="pending",
        )
        updated = self.tm.update_step(
            step.step_id,
            status="succeeded",
            thought="updated thought",
            observation="文档检索成功",
            finished_at=time.time(),
        )
        self.assertEqual(updated.status, "succeeded")
        self.assertEqual(updated.thought, "updated thought")
        self.assertEqual(updated.observation, "文档检索成功")
        self.assertIsNotNone(updated.finished_at)

    def test_update_step_params_hash(self):
        """更新 tool_params 应自动重新计算 params_hash。"""
        step = self.tm.create_step(
            task_id=self.task.task_id, step_index=1, status="pending",
        )
        updated = self.tm.update_step(
            step.step_id,
            tool_name="doc_search",
            tool_params=json.dumps({"query": "hello"}),
        )
        self.assertNotEqual(updated.tool_params_hash, "")

    def test_get_steps_by_task(self):
        for i in range(1, 4):
            self.tm.create_step(
                task_id=self.task.task_id, step_index=i,
                thought=f"step {i}", status="succeeded" if i < 3 else "running",
            )
        steps = self.tm.get_steps_by_task(self.task.task_id)
        self.assertEqual(len(steps), 3)
        self.assertEqual([s.step_index for s in steps], [1, 2, 3])

    def test_get_step_by_task_and_index(self):
        self.tm.create_step(task_id=self.task.task_id, step_index=1, status="succeeded")
        step = self.tm.get_step_by_task_and_index(self.task.task_id, 1)
        self.assertIsNotNone(step)
        self.assertEqual(step.step_index, 1)
        missing = self.tm.get_step_by_task_and_index(self.task.task_id, 99)
        self.assertIsNone(missing)

    def test_get_last_succeeded_step(self):
        self.tm.create_step(task_id=self.task.task_id, step_index=1, status="succeeded")
        self.tm.create_step(task_id=self.task.task_id, step_index=2, status="succeeded")
        self.tm.create_step(task_id=self.task.task_id, step_index=3, status="failed")
        last = self.tm.get_last_succeeded_step(self.task.task_id)
        self.assertEqual(last.step_index, 2)

    def test_get_last_succeeded_step_none(self):
        """任务无成功步骤时返回 None。"""
        last = self.tm.get_last_succeeded_step(self.task.task_id)
        self.assertIsNone(last)

    def test_unique_constraint(self):
        """同一 task_id + step_index 不能重复创建。"""
        self.tm.create_step(task_id=self.task.task_id, step_index=1, status="pending")
        with self.assertRaises(Exception):
            self.tm.create_step(task_id=self.task.task_id, step_index=1, status="pending")

    def test_step_to_dict(self):
        step = self.tm.create_step(
            task_id=self.task.task_id, step_index=1,
            thought="test", tool_name="doc_search",
        )
        d = step.to_dict()
        self.assertEqual(d["step_id"], step.step_id)
        self.assertEqual(d["task_id"], self.task.task_id)
        self.assertEqual(d["step_index"], 1)
        self.assertEqual(d["tool_name"], "doc_search")


# ── 断点恢复测试 ────────────────────────────────────────────────────────────

class ResumeContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")
        self.task = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="恢复测试",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_resume_from_scratch(self):
        """新任务无任何步骤 → last_succeeded=0。"""
        ctx = self.tm.get_resume_context(self.task.task_id)
        self.assertEqual(ctx.last_succeeded_step_index, 0)
        self.assertEqual(len(ctx.completed_steps), 0)
        self.assertIsNone(ctx.pending_step)

    def test_resume_after_successful_steps(self):
        """有 3 步成功 → last_succeeded=3。"""
        for i in range(1, 4):
            self.tm.create_step(
                task_id=self.task.task_id, step_index=i,
                status="succeeded",
            )
        ctx = self.tm.get_resume_context(self.task.task_id)
        self.assertEqual(ctx.last_succeeded_step_index, 3)
        self.assertEqual(len(ctx.completed_steps), 3)

    def test_resume_with_crash_pending_step(self):
        """第 3 步在 running 状态崩溃 → pending_step 非空。"""
        for i in range(1, 3):
            self.tm.create_step(task_id=self.task.task_id, step_index=i, status="succeeded")
        pending = self.tm.create_step(
            task_id=self.task.task_id, step_index=3,
            tool_name="write_file", status="running",
        )
        ctx = self.tm.get_resume_context(self.task.task_id)
        self.assertEqual(ctx.last_succeeded_step_index, 2)
        self.assertIsNotNone(ctx.pending_step)
        self.assertEqual(ctx.pending_step.step_index, 3)
        self.assertEqual(ctx.pending_step.status, "running")

    def test_resume_skips_failed_steps(self):
        """已失败的步骤不计入 last_succeeded。"""
        self.tm.create_step(task_id=self.task.task_id, step_index=1, status="succeeded")
        self.tm.create_step(task_id=self.task.task_id, step_index=2, status="failed")
        self.tm.create_step(task_id=self.task.task_id, step_index=3, status="succeeded")
        ctx = self.tm.get_resume_context(self.task.task_id)
        self.assertEqual(ctx.last_succeeded_step_index, 3)
        self.assertEqual(len(ctx.completed_steps), 2)


# ── 幂等检查测试 ────────────────────────────────────────────────────────────

class IdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")
        self.task = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="幂等测试",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_params_hash_detected(self):
        """相同 tool_params 产生相同 hash。"""
        s1 = self.tm.create_step(
            task_id=self.task.task_id, step_index=1,
            tool_name="doc_search", tool_params={"query": "hello"},
        )
        s2 = self.tm.create_step(
            task_id=self.task.task_id, step_index=2,
            tool_name="doc_search", tool_params={"query": "hello"},
        )
        self.assertEqual(s1.tool_params_hash, s2.tool_params_hash)

    def test_different_params_hash_differ(self):
        """不同 tool_params 产生不同 hash。"""
        s1 = self.tm.create_step(
            task_id=self.task.task_id, step_index=1,
            tool_name="doc_search", tool_params={"query": "hello"},
        )
        s2 = self.tm.create_step(
            task_id=self.task.task_id, step_index=2,
            tool_name="doc_search", tool_params={"query": "world"},
        )
        self.assertNotEqual(s1.tool_params_hash, s2.tool_params_hash)

    def test_idempotency_enum_values(self):
        """IdempotencyResult 枚举值正确。"""
        self.assertEqual(IdempotencyResult.SAFE_TO_EXECUTE.value, "safe_to_execute")
        self.assertEqual(IdempotencyResult.ALREADY_COMPLETED.value, "already_completed")
        self.assertEqual(IdempotencyResult.NEEDS_CONFIRMATION.value, "needs_confirmation")


# ── TaskManager pause/resume 测试 ──────────────────────────────────────────

class PauseResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")
        self.task = self.tm.create_task(
            conv_id="conv-1", user_id="user-1", title="暂停测试",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_pause_task(self):
        """运行中任务可暂停。"""
        acquired = self.tm.acquire_task()
        self.assertEqual(acquired.status, TaskStatus.RUNNING)
        paused = self.tm.pause_task(self.task.task_id, at_step=5)
        self.assertEqual(paused.status, TaskStatus.PAUSED)
        self.assertEqual(paused.paused_at_step, 5)

    def test_resume_paused_task(self):
        """暂停任务可恢复。"""
        self.tm.acquire_task()
        self.tm.pause_task(self.task.task_id, at_step=3)
        resumed = self.tm.resume_task(self.task.task_id)
        self.assertEqual(resumed.status, TaskStatus.QUEUED)

    def test_pause_only_running(self):
        """只能暂停 running 状态任务。"""
        result = self.tm.pause_task(self.task.task_id, at_step=1)
        self.assertEqual(result.status, TaskStatus.QUEUED)  # 未改变

    def test_resume_only_paused(self):
        """只能恢复 paused 状态任务。"""
        result = self.tm.resume_task(self.task.task_id)
        self.assertEqual(result.status, TaskStatus.QUEUED)  # 未改变

    def test_paused_not_acquired(self):
        """paused 任务不会被 acquire_task 拾取。"""
        self.tm.acquire_task()
        self.tm.pause_task(self.task.task_id, at_step=2)
        # 尝试 acquire — 应该返回 None（没有 queued 任务）
        acquired = self.tm.acquire_task()
        self.assertIsNone(acquired)

    def test_paused_status_in_enum(self):
        """PAUSED 是 TaskStatus 枚举的合法值。"""
        self.assertEqual(TaskStatus.PAUSED.value, "paused")
        self.assertNotIn(TaskStatus.PAUSED, TERMINAL_STATUSES)


# ── BackgroundRunner 断点恢复测试 ───────────────────────────────────────────

class BackgroundRunnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")
        self.runner = BackgroundRunner(self.tm, poll_interval_seconds=0.1)

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_resume_messages_empty(self):
        """无步骤时返回空字符串。"""
        task = self.tm.create_task(conv_id="c1", user_id="u1", title="test")
        result = self.runner.build_resume_messages(task)
        self.assertEqual(result, "")

    def test_build_resume_messages_with_steps(self):
        """有步骤时生成恢复摘要。"""
        task = self.tm.create_task(conv_id="c1", user_id="u1", title="test")
        s1 = self.tm.create_step(
            task_id=task.task_id, step_index=1,
            thought="检索文档", tool_name="doc_search",
            status="succeeded",
        )
        self.tm.update_step(s1.step_id, observation="找到3条结果", finished_at=time.time())
        s2 = self.tm.create_step(
            task_id=task.task_id, step_index=2,
            thought="分析结果", tool_name="doc_summarize",
            status="succeeded",
        )
        self.tm.update_step(s2.step_id, observation="摘要完成", finished_at=time.time())
        result = self.runner.build_resume_messages(task)
        self.assertIn("任务恢复", result)
        self.assertIn("doc_search", result)
        self.assertIn("doc_summarize", result)

    def test_inject_task_manager_to_agent(self):
        """注入 TaskManager 到支持 inject_task_manager 的 agent。"""
        class MockAgent:
            def __init__(self):
                self.tm = None
            def inject_task_manager(self, tm):
                self.tm = tm

        agent = MockAgent()
        self.runner.inject_task_manager_to_agent(agent)
        self.assertIs(agent.tm, self.tm)

    def test_inject_to_unsupported_agent_no_error(self):
        """不支持 inject_task_manager 的 agent 不会报错。"""
        agent = object()
        self.runner.inject_task_manager_to_agent(agent)  # 不应抛异常


# ── TaskManager 重启恢复测试 ────────────────────────────────────────────────

class RecoverAfterRestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite3")
        self.tm = TaskManager(self.db, worker_id="test-worker")

    def tearDown(self):
        self.tmp.cleanup()

    def test_recover_running_to_queued(self):
        """重启后 running 任务重置为 queued。"""
        task = self.tm.create_task(conv_id="c1", user_id="u1", title="test")
        self.tm.acquire_task()  # running
        recovered = self.tm.recover_after_restart()
        self.assertGreaterEqual(recovered, 1)
        fetched = self.tm.get_task(task.task_id)
        self.assertEqual(fetched.status, TaskStatus.QUEUED)

    def test_paused_kept_on_restart(self):
        """重启后 paused 任务保持 paused，不自动恢复。"""
        task = self.tm.create_task(conv_id="c1", user_id="u1", title="test")
        self.tm.acquire_task()
        self.tm.pause_task(task.task_id, at_step=3)
        self.tm.recover_after_restart()
        fetched = self.tm.get_task(task.task_id)
        self.assertEqual(fetched.status, TaskStatus.PAUSED)


# ── TaskStatus 兼容性测试 ───────────────────────────────────────────────────

class TaskStatusCompatibilityTests(unittest.TestCase):
    """确保新增 paused 状态不影响现有代码。"""

    def test_terminals_exclude_paused(self):
        """paused 不在 TERMINAL_STATUSES 中。"""
        self.assertNotIn("paused", TERMINAL_STATUSES)
        self.assertNotIn(TaskStatus.PAUSED, TERMINAL_STATUSES)

    def test_existing_statuses_unchanged(self):
        """已有状态值不变。"""
        self.assertEqual(TaskStatus.QUEUED.value, "queued")
        self.assertEqual(TaskStatus.RUNNING.value, "running")
        self.assertEqual(TaskStatus.SUCCEEDED.value, "succeeded")
        self.assertEqual(TaskStatus.FAILED.value, "failed")

    def test_to_dict_includes_paused_at_step(self):
        """AgentTask.to_dict() 包含 paused_at_step 字段。"""
        tm = TaskManager.__new__(TaskManager)  # skip __init__
        task = AgentTask(
            task_id="t1", parent_task_id=None, conv_id="c1", user_id="u1",
            agent_id="general", channel="", session_key="", title="t",
            description="", status=TaskStatus.QUEUED, blocked_by=[],
            created_at=0.0, updated_at=0.0, started_at=None, finished_at=None,
            input_json="{}", output_json="{}", error="", trace_ids=[],
            worker_id="", lease_expires_at=0.0, retry_count=0, max_retries=3,
            priority=0,
        )
        d = task.to_dict()
        self.assertIn("paused_at_step", d)
        self.assertEqual(d["paused_at_step"], 0)


if __name__ == "__main__":
    unittest.main()
