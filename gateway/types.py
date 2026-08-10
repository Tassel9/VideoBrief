from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class ChannelMessage:
    channel: str
    account_id: str
    sender_id: str
    group_id: Optional[str]
    session_key: str
    request_id: str
    text: str
    attachments: List[Dict[str, Any]] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)
    timestamp: Optional[float] = None


@dataclass(frozen=True)
class ChannelReply:
    channel: str
    session_key: str
    text: str
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    trace_id: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChannelSession:
    binding_id: str
    channel: str
    account_id: str
    sender_id: str
    group_id: Optional[str]
    session_key: str
    agent_id: str
    conv_id: str
    permission_level: str = "default"


@dataclass(frozen=True)
class ChannelBinding:
    binding_id: str
    channel: str
    account_id: str
    sender_id: str
    group_id: Optional[str]
    session_key: str
    agent_id: str
    conv_id: str
    permission_level: str = "default"
