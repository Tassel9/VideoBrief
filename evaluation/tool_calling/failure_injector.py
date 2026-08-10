from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from .models import FailureInjection


@dataclass(frozen=True)
class InjectedFailure:
    error_type: str
    message: str
    status: str = "error"
    result: object = None


_FAILURE_MESSAGES = {
    "timeout": "mock tool execution timed out",
    "500": "mock upstream returned HTTP 500",
    "429": "mock upstream rate limit exceeded",
    "empty_result": "mock tool returned an empty result",
    "invalid_result": "mock tool returned an invalid result",
    "permission_denied": "mock tool permission denied",
    "resource_not_found": "mock tool resource not found",
}


class FailureInjector:
    """Deterministically inject configured failures on a specific tool attempt."""

    def __init__(self, rules: Iterable[FailureInjection] = ()) -> None:
        self._rules = tuple(rules)

    def before_execute(self, tool: str, attempt: int) -> Optional[InjectedFailure]:
        for rule in self._rules:
            if rule.tool != tool or rule.attempt != attempt:
                continue
            if rule.error == "empty_result":
                return InjectedFailure(
                    error_type=rule.error,
                    message=_FAILURE_MESSAGES[rule.error],
                    status="empty",
                    result=[],
                )
            if rule.error == "invalid_result":
                return InjectedFailure(
                    error_type=rule.error,
                    message=_FAILURE_MESSAGES[rule.error],
                    status="invalid",
                    result={"unexpected": object().__class__.__name__},
                )
            return InjectedFailure(
                error_type=rule.error,
                message=_FAILURE_MESSAGES[rule.error],
            )
        return None
