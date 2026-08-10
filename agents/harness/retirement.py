"""Negative verification for retired Agent runtime assets."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Iterable, List, Sequence


RETIRED_PATHS = (
    "agents/orchestrator.py",
    "agents/agent_orchestrator.py",
    "agents/hooks.py",
    "agents/default_hooks.py",
    "agents/permission_hooks.py",
)

RETIRED_TOKENS = (
    "agents.orchestrator",
    "agents.agent_orchestrator",
    "AgentOrchestrator",
    "HookRegistry",
    "HITL_LEGACY_APPROVAL_ADAPTER_ENABLED",
    "EVIDENCE_BOARD_FALLBACK_POLICY",
    "SUBAGENT_DAG_EXECUTION_MODE",
    "SUPERVISOR_ENABLED",
    '"/permissions/',
    '"/approvals/',
)

SCAN_ROOTS = (
    "agents",
    "api",
    "config",
    "core",
    "evaluation",
    "gateway",
    "mcp",
    "memory",
    "scripts",
    "services",
    "tests",
    "workers",
)

ROOT_FILES = (
    ".env.example",
    "docker-compose.yml",
    "docker-compose.dev.yml",
    "docker-compose.evaluation.yml",
)

RETIRED_CONFIG_NAMES = RETIRED_TOKENS[4:8]


@dataclass(frozen=True)
class RetirementViolation:
    kind: str
    path: str
    detail: str


def reject_retired_config() -> None:
    configured = sorted(name for name in RETIRED_CONFIG_NAMES if name in os.environ)
    if configured:
        raise RuntimeError(
            "retired Agent runtime configuration is not accepted: " + ", ".join(configured)
        )


def _text_files(root: Path) -> Iterable[Path]:
    suffixes = {".py", ".json", ".yaml", ".yml", ".toml", ".ini"}
    for relative in SCAN_ROOTS:
        base = root / relative
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.suffix.lower() in suffixes:
                rel = path.relative_to(root).as_posix()
                if rel in {
                    "agents/harness/retirement.py",
                    "scripts/verify_harness_retirement.py",
                    "tests/test_harness_retirement.py",
                    "tests/test_hitl_api.py",
                }:
                    continue
                yield path
    for relative in ROOT_FILES:
        path = root / relative
        if path.is_file():
            yield path


def verify_retirement(
    root: Path,
    *,
    retired_paths: Sequence[str] = RETIRED_PATHS,
    retired_tokens: Sequence[str] = RETIRED_TOKENS,
) -> List[RetirementViolation]:
    violations: List[RetirementViolation] = []
    for relative in retired_paths:
        if (root / relative).exists():
            violations.append(RetirementViolation("path", relative, "retired path still exists"))
    for path in _text_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        relative = path.relative_to(root).as_posix()
        for token in retired_tokens:
            if token in text:
                violations.append(RetirementViolation("token", relative, token))
    return violations
