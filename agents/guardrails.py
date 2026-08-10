"""R-SH09: 护栏框架 — 输入/输出/工具护栏，tripwireTriggered 阻塞机制."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class GuardrailType(Enum):
    INPUT = "input"
    OUTPUT = "output"
    TOOL = "tool"


@dataclass
class GuardrailResult:
    allowed: bool
    tripwire_triggered: bool = False
    reason: str = ""
    output_info: Any = None


@dataclass
class Guardrail:
    name: str
    type: GuardrailType
    check: Callable[..., GuardrailResult]
    run_in_parallel: bool = True
    tool_names: list[str] = field(default_factory=list)


_BUILTIN_GUARDRAILS: list[Guardrail] = []


def register_builtin_guardrails() -> list[Guardrail]:
    """注册内置护栏。"""
    if _BUILTIN_GUARDRAILS:
        return _BUILTIN_GUARDRAILS

    _BUILTIN_GUARDRAILS.append(Guardrail(
        name="write_document_path_safety",
        type=GuardrailType.TOOL,
        tool_names=["write_document", "export_document"],
        run_in_parallel=False,
        check=lambda params, context: GuardrailResult(
            allowed=".." not in str(params.get("filename", "")),
            tripwire_triggered=".." in str(params.get("filename", "")),
            reason="Path traversal detected in filename" if ".." in str(params.get("filename", "")) else "",
        ),
    ))
    _BUILTIN_GUARDRAILS.append(Guardrail(
        name="create_skill_injection_check",
        type=GuardrailType.TOOL,
        tool_names=["create_skill"],
        run_in_parallel=False,
        check=_check_skill_body,
    ))
    return _BUILTIN_GUARDRAILS


def _check_skill_body(params: dict, context: Any = None) -> GuardrailResult:
    """检查 create_skill 的 body 是否包含已知注入模式。"""
    from agents.skill_scanner import _INJECTION_PATTERNS
    body = str(params.get("skill_body") or "")
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(body):
            return GuardrailResult(
                allowed=False,
                tripwire_triggered=True,
                reason=f"Injection pattern detected: {pattern.pattern}",
            )
    return GuardrailResult(allowed=True)


def get_guardrails_for_tool(tool_name: str) -> list[Guardrail]:
    """返回匹配指定工具的所有护栏。"""
    register_builtin_guardrails()
    return [g for g in _BUILTIN_GUARDRAILS if tool_name in g.tool_names]
