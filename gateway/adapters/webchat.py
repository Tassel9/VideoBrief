from __future__ import annotations

from typing import Any

from gateway.types import ChannelMessage


def document_chat_to_channel_message(req: Any, *, request_id: str) -> ChannelMessage:
    raw = req.model_dump(exclude_none=True) if hasattr(req, "model_dump") else dict(getattr(req, "__dict__", {}))
    conv_id = str(raw.get("conv_id") or "").strip()
    session_key = conv_id or f"new:{request_id}"
    return ChannelMessage(
        channel="webchat",
        account_id="docflow-web",
        sender_id=str(raw.get("user_id") or "anonymous"),
        group_id=None,
        session_key=session_key,
        request_id=request_id,
        text=str(raw.get("message") or ""),
        attachments=[],
        raw=raw,
    )
