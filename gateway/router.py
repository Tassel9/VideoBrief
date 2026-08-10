from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterable, Optional, Tuple

from core.relational_db import (
    connect as relational_connect,
    integrity_errors,
    relational_hint_path,
)

from gateway.queue import SessionQueue
from gateway.types import ChannelMessage, ChannelReply, ChannelSession


class GatewayRejected(Exception):
    def __init__(self, reason: str, status_code: int = 403):
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


class ChannelGateway:
    """Resolve channel messages into sessions and serialize session runs."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        *,
        allowed_channels: Optional[Iterable[str]] = None,
        authorized_senders: Optional[Iterable[Tuple[str, str]]] = None,
        max_attachments: int = 8,
        max_attachment_bytes: int = 25 * 1024 * 1024,
        max_age_seconds: int = 300,
        max_messages_per_minute: int = 30,
    ) -> None:
        self._db_path = db_path
        self._allowed_channels = set(allowed_channels or {"webchat"})
        self._authorized_senders = set(authorized_senders or [])
        self._max_attachments = max_attachments
        self._max_attachment_bytes = max_attachment_bytes
        self._max_age_seconds = max_age_seconds
        self._max_messages_per_minute = max_messages_per_minute
        self._queue = SessionQueue()
        self._recent: Dict[Tuple[str, str], list[float]] = {}
        self._memory_request_ids: set[str] = set()
        if db_path:
            self._init_db()

    async def handle(
        self,
        message: ChannelMessage,
        handler: Callable[[ChannelSession], Awaitable[Dict]],
    ) -> ChannelReply:
        self._validate_security(message)
        if not self._mark_request_started(message):
            raise GatewayRejected("duplicate request_id", status_code=409)

        session = self.resolve_session(message)

        async def _run() -> ChannelReply:
            try:
                raw = await handler(session)
                reply = ChannelReply(
                    channel=message.channel,
                    session_key=session.session_key,
                    text=str(raw.get("response") or ""),
                    artifacts=list(raw.get("artifacts") or []),
                    trace_id=str(raw.get("request_id") or message.request_id),
                    raw=raw,
                )
                self._mark_request_finished(message.request_id, "completed", "")
                return reply
            except Exception as ex:
                self._mark_request_finished(message.request_id, "failed", str(ex))
                raise

        return await self._queue.run(session.conv_id, _run)

    def resolve_session(self, message: ChannelMessage) -> ChannelSession:
        key = self._binding_key(message)
        row = self._get_binding(key)
        if row is None:
            binding_id = f"bind_{uuid.uuid4().hex[:12]}"
            conv_id = self._initial_conv_id(message)
            agent_id = str(message.raw.get("agent_id") or "general")
            permission_level = str(message.raw.get("permission_level") or "default")
            row = {
                "binding_id": binding_id,
                "channel": key[0],
                "account_id": key[1],
                "sender_id": key[2],
                "group_id": key[3] or None,
                "session_key": key[4],
                "agent_id": agent_id,
                "conv_id": conv_id,
                "permission_level": permission_level,
            }
            self._insert_binding(row)

        return ChannelSession(**row)

    def _validate_security(self, message: ChannelMessage) -> None:
        if message.channel not in self._allowed_channels:
            raise GatewayRejected(f"channel not allowed: {message.channel}", status_code=403)
        if self._authorized_senders and (message.channel, message.sender_id) not in self._authorized_senders:
            raise GatewayRejected("sender not authorized", status_code=403)
        if message.timestamp is not None and abs(time.time() - message.timestamp) > self._max_age_seconds:
            raise GatewayRejected("message timestamp expired", status_code=408)
        if len(message.attachments) > self._max_attachments:
            raise GatewayRejected("too many attachments", status_code=413)
        for attachment in message.attachments:
            size = int(attachment.get("size_bytes") or attachment.get("size") or 0)
            if size > self._max_attachment_bytes:
                raise GatewayRejected("attachment too large", status_code=413)
        self._check_rate_limit(message)

    def _check_rate_limit(self, message: ChannelMessage) -> None:
        now = time.time()
        key = (message.channel, message.sender_id)
        recent = [ts for ts in self._recent.get(key, []) if now - ts < 60]
        if len(recent) >= self._max_messages_per_minute:
            raise GatewayRejected("rate limit exceeded", status_code=429)
        recent.append(now)
        self._recent[key] = recent

    @staticmethod
    def _binding_key(message: ChannelMessage) -> Tuple[str, str, str, str, str]:
        return (
            message.channel,
            message.account_id,
            message.sender_id,
            message.group_id or "",
            message.session_key,
        )

    @staticmethod
    def _initial_conv_id(message: ChannelMessage) -> str:
        existing = str(message.raw.get("conv_id") or "").strip()
        if existing:
            return existing
        digest = hashlib.sha1(
            "|".join(ChannelGateway._binding_key(message)).encode("utf-8")
        ).hexdigest()[:16]
        return f"gw_{digest}"

    def _connect(self) -> sqlite3.Connection:
        if not self._db_path:
            raise RuntimeError("persistent gateway store is not configured")
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = relational_connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS channel_bindings (
                        binding_id TEXT PRIMARY KEY,
                        channel TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        sender_id TEXT NOT NULL,
                        group_id TEXT NOT NULL DEFAULT '',
                        session_key TEXT NOT NULL,
                        agent_id TEXT NOT NULL,
                        conv_id TEXT NOT NULL,
                        permission_level TEXT NOT NULL DEFAULT 'default',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        UNIQUE(channel, account_id, sender_id, group_id, session_key)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS gateway_message_log (
                        request_id TEXT PRIMARY KEY,
                        channel TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        sender_id TEXT NOT NULL,
                        session_key TEXT NOT NULL,
                        status TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )

    def _get_binding(self, key: Tuple[str, str, str, str, str]) -> Optional[dict]:
        if not self._db_path:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                    """
                    SELECT binding_id, channel, account_id, sender_id, group_id,
                           session_key, agent_id, conv_id, permission_level
                    FROM channel_bindings
                    WHERE channel=? AND account_id=? AND sender_id=? AND group_id=? AND session_key=?
                    """,
                    key,
                ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["group_id"] = data.get("group_id") or None
        return data

    def _insert_binding(self, row: dict) -> None:
        if not self._db_path:
            return
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO channel_bindings
                    (binding_id, channel, account_id, sender_id, group_id, session_key,
                     agent_id, conv_id, permission_level, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["binding_id"],
                        row["channel"],
                        row["account_id"],
                        row["sender_id"],
                        row.get("group_id") or "",
                        row["session_key"],
                        row["agent_id"],
                        row["conv_id"],
                        row["permission_level"],
                        now,
                        now,
                    ),
                )

    def _mark_request_started(self, message: ChannelMessage) -> bool:
        if not self._db_path:
            if message.request_id in self._memory_request_ids:
                return False
            self._memory_request_ids.add(message.request_id)
            return True
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO gateway_message_log
                        (request_id, channel, account_id, sender_id, session_key,
                         status, reason, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, 'started', '', ?, ?)
                        """,
                        (
                            message.request_id,
                            message.channel,
                            message.account_id,
                            message.sender_id,
                            message.session_key,
                            now,
                            now,
                        ),
                    )
            return True
        except integrity_errors():
            return False

    def _mark_request_finished(self, request_id: str, status: str, reason: str) -> None:
        if not self._db_path:
            return
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE gateway_message_log
                    SET status=?, reason=?, updated_at=?
                    WHERE request_id=?
                    """,
                    (status, reason[:500], time.time(), request_id),
                )


def gateway_from_env() -> ChannelGateway:
    return ChannelGateway(
        db_path=relational_hint_path(),
        max_attachments=int(os.getenv("GATEWAY_MAX_ATTACHMENTS", "8")),
        max_attachment_bytes=int(os.getenv("GATEWAY_MAX_ATTACHMENT_BYTES", str(25 * 1024 * 1024))),
        max_age_seconds=int(os.getenv("GATEWAY_MAX_AGE_SECONDS", "300")),
        max_messages_per_minute=int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "30")),
    )
