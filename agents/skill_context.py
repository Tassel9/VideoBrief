"""R-SH02: Skill 执行期工具动态约束 — ActiveSkillContext 数据结构."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ActiveSkillContext:
    """跟踪当前会话已加载的 Skill 及其允许的工具集。

    用法：
        ctx = ActiveSkillContext()
        ctx.activate("doc_summarize", {"doc_summarize"})
        # ... Agent 执行 ...
        ctx.clear()
    """

    skill_name: Optional[str] = None
    allowed_tools: set[str] = field(default_factory=set)
    loaded_at: float = 0.0
    load_count: int = 0  # R-SH03: 单会话加载计数

    def activate(self, name: str, tools: set[str]) -> None:
        self.skill_name = name
        self.allowed_tools = tools
        self.loaded_at = time.monotonic()
        self.load_count += 1

    def clear(self) -> None:
        self.skill_name = None
        self.allowed_tools = set()
        self.loaded_at = 0.0

    @property
    def is_active(self) -> bool:
        return self.skill_name is not None
