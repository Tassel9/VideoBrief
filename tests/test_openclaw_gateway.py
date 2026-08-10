from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gateway.adapters.webchat import document_chat_to_channel_message
from gateway.router import ChannelGateway, GatewayRejected
from gateway.types import ChannelMessage


class OpenClawGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_webchat_request_converts_to_channel_message(self):
        req = SimpleNamespace(
            model_dump=lambda exclude_none=True: {
                "message": "hello",
                "user_id": "user-1",
                "conv_id": "conv-1",
                "permission_level": "default",
            }
        )

        message = document_chat_to_channel_message(req, request_id="req-1")

        self.assertEqual(message.channel, "webchat")
        self.assertEqual(message.account_id, "docflow-web")
        self.assertEqual(message.sender_id, "user-1")
        self.assertEqual(message.session_key, "conv-1")
        self.assertEqual(message.request_id, "req-1")
        self.assertEqual(message.text, "hello")

    async def test_same_session_messages_are_serialized(self):
        gateway = ChannelGateway(db_path=None)
        events: list[str] = []

        async def handler(session):
            events.append(f"start:{session.conv_id}")
            await asyncio.sleep(0.01)
            events.append(f"end:{session.conv_id}")
            return {"response": "ok", "request_id": "trace"}

        msg1 = ChannelMessage(
            channel="webchat",
            account_id="docflow-web",
            sender_id="user-1",
            group_id=None,
            session_key="conv-1",
            request_id="req-1",
            text="one",
            raw={"conv_id": "conv-1"},
        )
        msg2 = ChannelMessage(
            channel="webchat",
            account_id="docflow-web",
            sender_id="user-1",
            group_id=None,
            session_key="conv-1",
            request_id="req-2",
            text="two",
            raw={"conv_id": "conv-1"},
        )

        await asyncio.gather(gateway.handle(msg1, handler), gateway.handle(msg2, handler))

        self.assertEqual(events, ["start:conv-1", "end:conv-1", "start:conv-1", "end:conv-1"])

    async def test_duplicate_request_id_is_rejected(self):
        gateway = ChannelGateway(db_path=None)
        message = ChannelMessage(
            channel="webchat",
            account_id="docflow-web",
            sender_id="user-1",
            group_id=None,
            session_key="conv-1",
            request_id="dup",
            text="hello",
            raw={"conv_id": "conv-1"},
        )

        async def handler(session):
            return {"response": "ok"}

        await gateway.handle(message, handler)
        with self.assertRaises(GatewayRejected) as ctx:
            await gateway.handle(message, handler)

        self.assertEqual(ctx.exception.status_code, 409)

    async def test_unauthorized_sender_is_rejected(self):
        gateway = ChannelGateway(
            db_path=None,
            authorized_senders={("webchat", "allowed-user")},
        )
        message = ChannelMessage(
            channel="webchat",
            account_id="docflow-web",
            sender_id="blocked-user",
            group_id=None,
            session_key="conv-1",
            request_id="req-1",
            text="hello",
        )

        with self.assertRaises(GatewayRejected) as ctx:
            await gateway.handle(message, lambda session: asyncio.sleep(0))

        self.assertEqual(ctx.exception.status_code, 403)

    async def test_oversized_attachment_is_rejected(self):
        gateway = ChannelGateway(db_path=None, max_attachment_bytes=10)
        message = ChannelMessage(
            channel="webchat",
            account_id="docflow-web",
            sender_id="user-1",
            group_id=None,
            session_key="conv-1",
            request_id="req-1",
            text="hello",
            attachments=[{"filename": "big.bin", "size_bytes": 11}],
        )

        with self.assertRaises(GatewayRejected) as ctx:
            await gateway.handle(message, lambda session: asyncio.sleep(0))

        self.assertEqual(ctx.exception.status_code, 413)

    async def test_sqlite_binding_resolves_stable_conv_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "gateway.sqlite3")
            gateway = ChannelGateway(db_path=db_path)

            async def handler(session):
                return {"response": session.conv_id}

            base = dict(
                channel="webchat",
                account_id="docflow-web",
                sender_id="user-1",
                group_id=None,
                session_key="default",
                text="hello",
            )
            first = await gateway.handle(ChannelMessage(**base, request_id="req-1"), handler)
            second = await gateway.handle(ChannelMessage(**base, request_id="req-2"), handler)

            self.assertEqual(first.text, second.text)
            self.assertTrue(first.text.startswith("gw_"))


if __name__ == "__main__":
    unittest.main()
