"""R-SH10: 审批暂停/恢复 — ApprovalInterruption + PausableState."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ApprovalInterruption:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    tool_name: str = ""
    tool_params: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    created_at: float = field(default_factory=time.monotonic)
    status: str = "pending"


@dataclass
class PausableState:
    conversation_id: str = ""
    session_key: str = ""
    agent_type: str = ""
    interruptions: list[ApprovalInterruption] = field(default_factory=list)
    messages_snapshot: list[dict] = field(default_factory=list)
    pending_tool_calls: list[dict] = field(default_factory=list)
    active_skill: Optional[str] = None
    created_at: float = field(default_factory=time.monotonic)

    def approve(self, interruption_id: str) -> bool:
        for i in self.interruptions:
            if i.id == interruption_id:
                i.status = "approved"
                return True
        return False

    def reject(self, interruption_id: str) -> bool:
        for i in self.interruptions:
            if i.id == interruption_id:
                i.status = "rejected"
                return True
        return False

    def to_json(self) -> str:
        return json.dumps(
            {k: v for k, v in self.__dict__.items() if not k.startswith("_")},
            default=str, ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, data: str) -> "PausableState":
        d = json.loads(data)
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
