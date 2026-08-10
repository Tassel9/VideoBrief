"""后台执行器 (OA3-4)

从 agent_tasks 拉取 queued 任务，在后台执行，完成后注入通知到会话上下文。

特性：
  - 长任务（预估 > 30s）自动后台化
  - 支持手动指定后台执行
  - 任务完成/失败后生成通知注入会话
  - 支持重试和死信
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from agents.task_system import TaskManager, TaskStatus, AgentTask

logger = logging.getLogger(__name__)


class TaskNotification:
    """任务完成/失败通知。"""

    def __init__(
        self,
        task_id: str,
        status: TaskStatus,
        title: str,
        summary: str = "",
        error: str = "",
        artifacts: Optional[List[Dict[str, Any]]] = None,
        timestamp: Optional[float] = None,
    ):
        self.task_id = task_id
        self.status = status
        self.title = title
        self.summary = summary
        self.error = error
        self.artifacts = artifacts or []
        self.timestamp = timestamp or time.time()

    def to_context_message(self) -> str:
        """将通知格式化为可注入会话上下文的文本。"""
        status_emoji = {
            TaskStatus.SUCCEEDED: "✅",
            TaskStatus.FAILED: "❌",
            TaskStatus.CANCELLED: "⏹️",
            TaskStatus.TIMED_OUT: "⏰",
            TaskStatus.DEAD_LETTER: "☠️",
        }
        emoji = status_emoji.get(self.status, "📋")
        lines = [
            f"{emoji} 后台任务完成: **{self.title}**",
            f"状态: {self.status.value}",
        ]
        if self.summary:
            lines.append(f"摘要: {self.summary}")
        if self.error:
            lines.append(f"错误: {self.error}")
        if self.artifacts:
            lines.append("输出文件:")
            for a in self.artifacts:
                lines.append(f"  - {a.get('name', a.get('path', 'unknown'))}")
        return "\n".join(lines)


class BackgroundRunner:
    """后台任务执行器。

    工作循环：
      1. 从 TaskManager 拉取 queued 任务
      2. 通过 lease 获取任务
      3. 定期 heartbeat 续租
      4. 执行 handler(task)
      5. 更新任务状态
      6. 生成通知
    """

    def __init__(
        self,
        task_manager: TaskManager,
        *,
        poll_interval_seconds: float = 2.0,
        long_task_threshold_seconds: float = 30.0,
        notification_callback: Optional[Callable[[TaskNotification], Awaitable[None]]] = None,
    ):
        self._tm = task_manager
        self._poll_interval = poll_interval_seconds
        self._long_task_threshold = long_task_threshold_seconds
        self._notification_callback = notification_callback
        self._handlers: Dict[str, Callable[[AgentTask], Awaitable[Dict[str, Any]]]] = {}
        self._running = False
        self._task: Optional[asyncio.Task] = None

    def register_handler(
        self,
        task_type: str,
        handler: Callable[[AgentTask], Awaitable[Dict[str, Any]]],
    ) -> None:
        """注册任务类型处理器。task_type 对应 agent_id 或自定义标签。"""
        self._handlers[task_type] = handler
        logger.info("后台任务处理器已注册 task_type=%s", task_type)

    async def start(self) -> None:
        """启动后台轮询循环。"""
        if self._running:
            return
        self._running = True
        self._tm.recover_after_restart()
        self._task = asyncio.create_task(self._poll_loop())
        logger.info("后台执行器已启动 poll_interval=%.1fs", self._poll_interval)

    async def stop(self) -> None:
        """停止后台轮询循环。"""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("后台执行器已停止")

    async def _poll_loop(self) -> None:
        while self._running:
            try:
                task = self._tm.acquire_task()
                if task is not None:
                    asyncio.create_task(self._execute_task(task))
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("后台轮询异常: %s", e)
                await asyncio.sleep(self._poll_interval)

    async def _execute_task(self, task: AgentTask) -> None:
        """执行单个任务：heartbeat 循环 + handler + 通知。
        
        R-LT02: 支持断点恢复——从最后成功步骤之后继续执行。
        """
        task_id = task.task_id
        logger.info("开始执行后台任务 task_id=%s title=%s", task_id, task.title)

        # R-LT02: 检查断点恢复上下文
        resume_ctx = self._tm.get_resume_context(task_id)
        if resume_ctx.last_succeeded_step_index > 0:
            logger.info("task_id=%s 从步骤 %d 恢复",
                task_id, resume_ctx.last_succeeded_step_index + 1)
        # The first step may itself be the crashed step, so this check must not
        # depend on last_succeeded_step_index being positive.
        if resume_ctx.pending_step:
            pending = resume_ctx.pending_step
            tm = self._tm
            manifest = None
            if hasattr(self, '_tool_manager') and self._tool_manager:
                try:
                    manifest = self._tool_manager.get_manifest(pending.tool_name)
                except Exception:
                    pass
            is_idempotent = getattr(manifest, 'idempotent', False) if manifest else False
            if pending.tool_name and not is_idempotent:
                logger.warning(
                    "task_id=%s step=%d has unknown write outcome; creating recovery gate",
                    task_id,
                    pending.step_index,
                )
                from agents.hitl.runtime import get_hitl_service
                from agents.hitl.types import GateType, new_id

                service = get_hitl_service()
                if service is not None:
                    run = service.ensure_run(
                        tenant_id=task.tenant_id,
                        user_id=task.user_id,
                        request_id=task.task_id,
                        entrypoint=task.agent_id,
                        run_id=task.run_id or None,
                        task_id=task.task_id,
                    )
                    if not task.run_id:
                        self._tm.bind_run(task_id, run["run_id"])
                    try:
                        params = json.loads(pending.tool_params or "{}")
                    except json.JSONDecodeError:
                        params = {}
                    service.interrupt_tool_calls(
                        run_id=run["run_id"],
                        execution_id=new_id("execution"),
                        tenant_id=task.tenant_id,
                        user_id=task.user_id,
                        task_id=task_id,
                        checkpoint_state={
                            "entrypoint": {"agent_type": task.agent_id},
                            "request_snapshot": {"message": task.description, "conv_id": task.conv_id},
                            "messages": [],
                            "scratchpad": {},
                            "pending_tool_calls": [{
                                "id": pending.step_id,
                                "name": pending.tool_name,
                                "arguments": params,
                                "step_id": pending.step_id,
                            }],
                        },
                        pending_calls=[{
                            "id": pending.step_id,
                            "name": pending.tool_name,
                            "arguments": params,
                            "gate_type": GateType.RECOVERY_CONFIRMATION.value,
                            "summary": "A previous worker crashed after entering a non-idempotent step.",
                        }],
                    )
                    tm.update_task_status(task_id, TaskStatus.WAITING_HUMAN)
                else:
                    tm.update_task_status(
                        task_id,
                        TaskStatus.FAILED,
                        error="unknown write outcome requires recovery confirmation",
                    )
                tm.release_task(task_id)
                return
            if pending.tool_name and is_idempotent:
                logger.info(
                    "task_id=%s step=%d read tool=%s will be retried safely",
                    task_id,
                    pending.step_index,
                    pending.tool_name,
                )
                tm.update_step(
                    pending.step_id,
                    status="failed",
                    error="previous worker crashed; safe idempotent retry",
                )

        # 启动 heartbeat
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(task_id))

        try:
            start_time = time.time()
            handler = self._handlers.get(task.agent_id)
            if handler is None:
                # 默认：查找 generic handler
                handler = self._handlers.get("default")

            if handler is None:
                raise RuntimeError(f"未找到任务处理器 agent_id={task.agent_id}")

            result = await asyncio.wait_for(
                handler(task),
                timeout=self._long_task_threshold * 10,  # 硬超时
            )

            elapsed = time.time() - start_time
            self._tm.update_task_status(
                task_id,
                TaskStatus.SUCCEEDED,
                output_data=result,
            )
            self._tm.release_task(task_id)

            await self._notify(TaskNotification(
                task_id=task_id,
                status=TaskStatus.SUCCEEDED,
                title=task.title,
                summary=f"完成，耗时 {elapsed:.1f}s",
                artifacts=result.get("artifacts", []),
            ))

        except asyncio.TimeoutError:
            self._tm.update_task_status(
                task_id, TaskStatus.TIMED_OUT,
                error=f"任务超时 (>{self._long_task_threshold * 10}s)",
            )
            self._tm.release_task(task_id)
            await self._notify(TaskNotification(
                task_id=task_id,
                status=TaskStatus.TIMED_OUT,
                title=task.title,
                error="任务超时",
            ))

        except asyncio.CancelledError:
            self._tm.update_task_status(task_id, TaskStatus.CANCELLED)
            self._tm.release_task(task_id)
            await self._notify(TaskNotification(
                task_id=task_id,
                status=TaskStatus.CANCELLED,
                title=task.title,
                error="任务被取消",
            ))

        except Exception as e:
            logger.error("后台任务执行失败 task_id=%s: %s", task_id, e)

            # 判断是否需要重试
            task_refreshed = self._tm.get_task(task_id)
            if task_refreshed and task_refreshed.retry_count < task_refreshed.max_retries:
                self._tm.update_task_status(task_id, TaskStatus.FAILED, error=str(e))
                self._tm.release_task(task_id)
                self._tm.retry_task(task_id)
                logger.info("任务已排入重试 task_id=%s retry=%d", task_id, task_refreshed.retry_count + 1)
            else:
                status = TaskStatus.DEAD_LETTER if task_refreshed and task_refreshed.retry_count >= task_refreshed.max_retries else TaskStatus.FAILED
                self._tm.update_task_status(task_id, status, error=str(e))
                self._tm.release_task(task_id)
                await self._notify(TaskNotification(
                    task_id=task_id,
                    status=status,
                    title=task.title,
                    error=str(e)[:500],
                ))

        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass

    async def _heartbeat_loop(self, task_id: str) -> None:
        """定期续租，防止被其他 worker 抢占。"""
        while True:
            await asyncio.sleep(self._tm._heartbeat_interval)
            ok = self._tm.heartbeat(task_id)
            if not ok:
                logger.warning("任务续租失败 task_id=%s（可能已被其他 worker 接管）", task_id)
                break

    async def _notify(self, notification: TaskNotification) -> None:
        """发送任务通知。"""
        if self._notification_callback:
            try:
                await self._notification_callback(notification)
            except Exception as e:
                logger.error("通知回调异常: %s", e)
        logger.info(
            "后台任务通知 task_id=%s status=%s title=%s",
            notification.task_id,
            notification.status.value,
            notification.title,
        )

    async def submit_background_task(
        self,
        *,
        conv_id: str,
        user_id: str,
        agent_id: str = "general",
        channel: str = "",
        session_key: str = "",
        title: str,
        description: str = "",
        input_data: Optional[Dict[str, Any]] = None,
        priority: int = 0,
    ) -> AgentTask:
        """提交任务到后台队列。"""
        task = self._tm.create_task(
            conv_id=conv_id,
            user_id=user_id,
            agent_id=agent_id,
            channel=channel,
            session_key=session_key,
            title=title,
            description=description,
            input_data=input_data,
            priority=priority,
        )
        logger.info("后台任务已提交 task_id=%s title=%s", task.task_id, title)
        return task

    # ── R-LT02: 步骤持久化辅助 ──────────────────────────────────────────

    def inject_task_manager_to_agent(self, agent: Any) -> None:
        """R-LT01: 注入 TaskManager 到 Agent，使能步骤持久化。
        
        调用 agent.inject_task_manager(self._tm) 如果 agent 支持该方法。
        """
        if hasattr(agent, 'inject_task_manager'):
            agent.inject_task_manager(self._tm)

    def build_resume_messages(
        self,
        task: AgentTask,
        *,
        hot_window_steps: int = 5,
    ) -> str:
        """R-LT02: 构建断点恢复时的上下文摘要。
        
        返回可注入到 LLM 上下文的文本，包含已完成步骤的摘要。
        
        Args:
            task: 任务记录
            hot_window_steps: 热窗口中保留完整上下文的步骤数
        
        Returns:
            恢复上下文字符串，如果没有步骤可恢复则返回空字符串
        """
        steps = self._tm.get_steps_by_task(task.task_id)
        if not steps:
            return ""
        succeeded = [s for s in steps if s.status == "succeeded"]
        if not succeeded:
            return ""
        
        lines = ["[任务恢复 — 已完成步骤摘要]"]
        # 热窗口：最近 hot_window_steps 步展示摘要
        recent = succeeded[-hot_window_steps:]
        for s in recent:
            tool_info = f" → {s.tool_name}" if s.tool_name else ""
            obs = s.observation[:200] if s.observation else ""
            lines.append(
                f"Step {s.step_index}: {s.thought[:120]}{tool_info}"
            )
            if obs:
                lines.append(f"  结果: {obs}")
        
        # 温窗口：更早的步骤合并为摘要
        older = succeeded[:-hot_window_steps]
        if older:
            tools_used = list(set(s.tool_name for s in older if s.tool_name))
            lines.append(
                f"前 {len(older)} 步已完成，使用工具: {', '.join(tools_used[:10])}"
            )
        
        return "\n".join(lines)

    def set_tool_manager(self, tool_manager: Any) -> None:
        """R-LT03: 注入 ToolManager 用于幂等检查。"""
        self._tool_manager = tool_manager


def background_runner_from_env(task_manager: TaskManager) -> BackgroundRunner:
    """从环境变量创建 BackgroundRunner。"""
    return BackgroundRunner(
        task_manager=task_manager,
        poll_interval_seconds=float(os.getenv("BACKGROUND_POLL_INTERVAL", "2.0")),
        long_task_threshold_seconds=float(os.getenv("LONG_TASK_THRESHOLD", "30.0")),
    )
