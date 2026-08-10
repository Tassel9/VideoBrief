"""Canonical DocFlow Agent Harness runtime and contracts."""

from typing import Any

from agents.harness.contracts import (
    CapabilitySnapshot,
    HarnessInspection,
    HarnessRunStatus,
)

__all__ = [
    "AgentHarness",
    "CapabilitySnapshot",
    "HarnessInspection",
    "HarnessRunStatus",
]


def __getattr__(name: str) -> Any:
    if name == "AgentHarness":
        from agents.harness.runtime import AgentHarness

        return AgentHarness
    raise AttributeError(name)
