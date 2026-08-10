"""Typed lifecycle middleware for the canonical AgentHarness runtime."""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)

MiddlewareHandler = Callable[..., Any]


class LifecycleEvent(str, Enum):
    ON_RUN_START = "on_run_start"
    PRE_TOOL = "pre_tool"
    POST_TOOL = "post_tool"
    PRE_FINALIZE = "pre_finalize"
    ON_RUN_END = "on_run_end"
    PRE_CONTEXT = "pre_context"
    PRE_MODEL = "pre_model"
    POST_MODEL = "post_model"
    PRE_CHECKPOINT = "pre_checkpoint"
    ON_INTERRUPT = "on_interrupt"
    ON_RESUME = "on_resume"


class FailurePolicy(str, Enum):
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True)
class MiddlewareSpec:
    event: LifecycleEvent
    handler: MiddlewareHandler
    priority: int
    order: int
    timeout_seconds: float
    failure_policy: FailurePolicy
    name: str


@dataclass(frozen=True)
class MiddlewareDecision:
    allowed: bool
    denied_reason: str = ""
    code: str = ""


class MiddlewarePipeline:
    """Stable, timeout-bounded lifecycle middleware pipeline.

    Security-sensitive ``PRE_TOOL`` handlers fail closed by default. Observer
    events fail open by default but their gaps are logged explicitly.
    """

    def __init__(self) -> None:
        self._handlers: Dict[LifecycleEvent, List[MiddlewareSpec]] = {
            event: [] for event in LifecycleEvent
        }
        self._registration_order = 0

    @staticmethod
    def _event(value: LifecycleEvent | str) -> LifecycleEvent:
        if isinstance(value, LifecycleEvent):
            return value
        try:
            return LifecycleEvent(str(value))
        except ValueError as exc:
            raise ValueError(f"unknown lifecycle event: {value}") from exc

    @staticmethod
    def _default_policy(event: LifecycleEvent) -> FailurePolicy:
        return (
            FailurePolicy.CLOSED
            if event in {LifecycleEvent.PRE_TOOL, LifecycleEvent.PRE_CHECKPOINT}
            else FailurePolicy.OPEN
        )

    def register(
        self,
        event: LifecycleEvent | str,
        handler: MiddlewareHandler,
        *,
        priority: int = 100,
        timeout_seconds: float = 5.0,
        failure_policy: FailurePolicy | str | None = None,
        name: str | None = None,
    ) -> None:
        lifecycle_event = self._event(event)
        if timeout_seconds <= 0:
            raise ValueError("middleware timeout_seconds must be positive")
        policy = (
            self._default_policy(lifecycle_event)
            if failure_policy is None
            else FailurePolicy(str(getattr(failure_policy, "value", failure_policy)))
        )
        self._registration_order += 1
        spec = MiddlewareSpec(
            event=lifecycle_event,
            handler=handler,
            priority=int(priority),
            order=self._registration_order,
            timeout_seconds=float(timeout_seconds),
            failure_policy=policy,
            name=name or getattr(handler, "__name__", handler.__class__.__name__),
        )
        self._handlers[lifecycle_event].append(spec)
        self._handlers[lifecycle_event].sort(key=lambda item: (item.priority, item.order))

    def unregister(self, event: LifecycleEvent | str, handler: MiddlewareHandler) -> bool:
        lifecycle_event = self._event(event)
        handlers = self._handlers[lifecycle_event]
        for index, spec in enumerate(handlers):
            if spec.handler is handler:
                handlers.pop(index)
                return True
        return False

    async def _invoke(self, spec: MiddlewareSpec, kwargs: Dict[str, Any]) -> Any:
        result = spec.handler(**kwargs)
        if inspect.isawaitable(result):
            return await asyncio.wait_for(result, timeout=spec.timeout_seconds)
        return result

    async def dispatch(self, event: LifecycleEvent | str, **kwargs: Any) -> Any:
        lifecycle_event = self._event(event)
        injected_parts: List[str] = []

        for spec in tuple(self._handlers[lifecycle_event]):
            try:
                result = await self._invoke(spec, kwargs)
            except Exception as exc:
                logger.error(
                    "middleware failed event=%s handler=%s policy=%s error=%s",
                    lifecycle_event.value,
                    spec.name,
                    spec.failure_policy.value,
                    exc,
                    exc_info=True,
                )
                if spec.failure_policy is FailurePolicy.CLOSED:
                    return MiddlewareDecision(
                        allowed=False,
                        denied_reason=f"middleware {spec.name} failed closed",
                        code="MIDDLEWARE_FAILED_CLOSED",
                    )
                continue

            if lifecycle_event in {LifecycleEvent.ON_RUN_START, LifecycleEvent.PRE_CONTEXT}:
                if isinstance(result, str) and result.strip():
                    injected_parts.append(result.strip())
                continue
            if lifecycle_event is LifecycleEvent.PRE_FINALIZE:
                if isinstance(result, str) and result.strip():
                    return result.strip()
                continue
            if lifecycle_event in {
                LifecycleEvent.POST_TOOL,
                LifecycleEvent.ON_RUN_END,
                LifecycleEvent.POST_MODEL,
                LifecycleEvent.ON_INTERRUPT,
                LifecycleEvent.ON_RESUME,
            }:
                continue
            if result is False:
                return MiddlewareDecision(
                    allowed=False,
                    denied_reason=f"middleware {spec.name} blocked execution",
                    code="MIDDLEWARE_BLOCKED",
                )
            if hasattr(result, "allowed") and not getattr(result, "allowed", True):
                return result

        if lifecycle_event in {LifecycleEvent.ON_RUN_START, LifecycleEvent.PRE_CONTEXT} and injected_parts:
            return "\n\n".join(injected_parts)
        return None

    @property
    def handler_count(self) -> int:
        return sum(len(handlers) for handlers in self._handlers.values())

    def list_handlers(self) -> Dict[str, List[str]]:
        return {
            event.value: [spec.name for spec in handlers]
            for event, handlers in self._handlers.items()
            if handlers
        }
