"""飞书（Lark）长连接 WebSocket 客户端 (OA5-1-WS)

使用 lark-oapi SDK 的长连接模式接收事件，无需公网 URL、无需隧道。
替代原有的 HTTP Webhook 模式。

用法：
    client = FeishuWSClient(app_id="...", app_secret="...")
    client.start()   # 阻塞式启动，建议在后台线程中运行
    client.stop()    # 优雅关闭

消息处理流程：
    飞书 WS 事件 → P2ImMessageReceiveV1 → ChannelMessage → ChannelGateway → Agent → 回复
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, Optional

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from gateway.types import ChannelMessage

logger = logging.getLogger(__name__)


class FeishuWSClient:
    """飞书长连接 WebSocket 客户端。

    使用飞书 SDK 的长连接模式建立 WebSocket 通道，
    接收 im.message.receive_v1 事件并转换为 DocFlow ChannelMessage。

    特性：
    - SDK 自动处理鉴权、token 刷新、重连
    - 无需公网 URL 和内网穿透
    - 支持加密策略
    """

    def __init__(
        self,
        *,
        app_id: Optional[str] = None,
        app_secret: Optional[str] = None,
        encrypt_key: Optional[str] = None,
        verification_token: Optional[str] = None,
        on_message: Optional[Callable[[ChannelMessage], Awaitable[None]]] = None,
        log_level: lark.LogLevel = lark.LogLevel.INFO,
    ):
        self._app_id = app_id or os.getenv("FEISHU_APP_ID", "")
        self._app_secret = app_secret or os.getenv("FEISHU_APP_SECRET", "")
        self._encrypt_key = encrypt_key or os.getenv("FEISHU_ENCRYPT_KEY", "")
        self._verification_token = verification_token or os.getenv("FEISHU_VERIFICATION_TOKEN", "")

        if not self._app_id or not self._app_secret:
            logger.warning("飞书 App ID / App Secret 未配置，长连接客户端将不可用")

        self._on_message = on_message
        self._log_level = log_level

        # 发送回复用的 HTTP 适配器（懒加载）
        self._http_adapter = None

        # 线程控制
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._ws_client: Optional[lark.ws.Client] = None

        # 事件处理器
        self._event_handler = self._build_event_handler()

    # ── 事件处理器构建 ──────────────────────────────────────────────────

    def _build_event_handler(self):
        """构建飞书 SDK 事件处理器，注册 im.message.receive_v1。"""
        builder = lark.EventDispatcherHandler.builder(
            self._encrypt_key,
            self._verification_token,
        )

        # 注册 v2.0 版本接收消息事件
        builder.register_p2_im_message_receive_v1(self._handle_message_v2)

        # 兼容 v1.0 版本事件（历史版本）
        builder.register_p1_customized_event("message", self._handle_message_v1)

        return builder.build()

    # ── 事件处理 ────────────────────────────────────────────────────────

    def _handle_message_v2(self, data: P2ImMessageReceiveV1) -> None:
        """处理 v2.0 版本接收消息事件。"""
        try:
            event = data.event
            if not event or not event.message:
                return

            msg = event.message
            msg_id = msg.message_id or str(uuid.uuid4())
            chat_id = msg.chat_id or ""
            msg_type = msg.message_type or "text"
            content_str = msg.content or "{}"

            # 解析消息内容
            try:
                content = json.loads(content_str) if isinstance(content_str, str) else content_str
            except json.JSONDecodeError:
                content = {"text": content_str}

            # 提取文本
            text = self._extract_text(msg_type, content)

            # 发送者信息
            sender = event.sender
            sender_id = ""
            if sender and sender.sender_id:
                sid = sender.sender_id
                sender_id = sid.open_id or sid.user_id or sid.union_id or ""

            # 群聊/单聊
            chat_type = msg.chat_type or "p2p"
            group_id = chat_id if chat_type == "group" else None

            # @提及处理
            if chat_type == "group" and text:
                text = self._strip_at_mentions(text)

            # 过滤空消息
            if not text:
                return

            session_key = chat_id if chat_id else f"feishu_{sender_id}"
            request_id = f"feishu_{msg_id}"

            channel_msg = ChannelMessage(
                channel="feishu",
                account_id=sender_id or "feishu_tenant",
                sender_id=sender_id or "",
                group_id=group_id,
                session_key=session_key,
                request_id=request_id,
                text=text,
                attachments=[],
                raw={
                    "chat_type": chat_type,
                    "chat_id": chat_id,
                    "msg_type": msg_type,
                    "message_id": msg_id,
                    "root_id": msg.root_id or "",
                    "tenant_key": event.tenant_key or "",
                },
                timestamp=float(msg.create_time or 0) / 1000.0 if msg.create_time else None,
            )

            logger.info(
                "飞书 WS 收到消息 msg_id=%s chat_type=%s text=%s",
                msg_id, chat_type, text[:50],
            )

            # 提交到主事件循环处理（WS 回调在子线程中）
            if self._on_message:
                self._submit_to_loop(channel_msg)

        except Exception:
            logger.exception("飞书 WS 消息处理异常")

    def _handle_message_v1(self, data: lark.CustomizedEvent) -> None:
        """处理 v1.0 版本接收消息事件（兼容历史版本）。"""
        logger.debug("飞书 WS 收到 v1.0 消息事件: %s", lark.JSON.marshal(data))

    # ── 文本提取 ────────────────────────────────────────────────────────

    @staticmethod
    def _extract_text(msg_type: str, content: Dict[str, Any]) -> str:
        """从飞书消息 content 中提取纯文本。"""
        if msg_type == "text":
            return content.get("text", "").strip()
        elif msg_type == "post":
            parts = []
            post = content.get("post", {})
            post_zh = post.get("zh_cn", post.get("en_us", {}))
            paragraphs = post_zh.get("title", []) + post_zh.get("content", [])
            for para in (paragraphs or []):
                for elem in para if isinstance(para, list) else [para]:
                    if isinstance(elem, dict):
                        parts.append(elem.get("text", ""))
            return " ".join(parts).strip()
        elif msg_type == "image":
            return "[图片消息]"
        elif msg_type == "file":
            return content.get("file_name", "[文件消息]")
        else:
            return content.get("text", "").strip()

    @staticmethod
    def _strip_at_mentions(text: str) -> str:
        """去除飞书 @提及格式。"""
        import re
        text = re.sub(r"@_user_\w+", "", text)
        text = re.sub(r"@所有人", "", text)
        text = re.sub(r"@All", "", text, flags=re.IGNORECASE)
        return text.strip()

    # ── 事件循环桥接 ────────────────────────────────────────────────────

    _main_loop: Optional[asyncio.AbstractEventLoop] = None

    @classmethod
    def set_event_loop(cls, loop: asyncio.AbstractEventLoop):
        """设置主事件循环引用（在 FastAPI 启动时调用）。"""
        cls._main_loop = loop

    def _submit_to_loop(self, msg: ChannelMessage):
        """将消息处理提交到主事件循环（线程安全）。"""
        if self._main_loop and self._main_loop.is_running() and self._on_message:
            asyncio.run_coroutine_threadsafe(self._on_message(msg), self._main_loop)
        else:
            logger.warning("飞书 WS: 无法提交消息到事件循环（loop 不可用）")

    # ── 生命周期管理 ────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def configured(self) -> bool:
        return bool(self._app_id and self._app_secret)

    def start(self):
        """在后台线程中启动 WebSocket 客户端。"""
        if not self.configured:
            logger.warning("飞书 WS 客户端未配置，跳过启动")
            return

        if self._running:
            logger.warning("飞书 WS 客户端已在运行")
            return

        self._running = True
        self._thread = threading.Thread(
            target=self._run_ws_client,
            daemon=True,
            name="feishu-ws-client",
        )
        self._thread.start()
        logger.info("飞书 WebSocket 客户端已启动（后台线程）")

    def stop(self):
        """停止 WebSocket 客户端。"""
        self._running = False
        logger.info("飞书 WebSocket 客户端已停止")

    def _run_ws_client(self):
        """在后台线程中运行 WebSocket 客户端（阻塞）。

        lark-oapi SDK 在模块导入时将 loop = asyncio.get_event_loop()
        写死在模块作用域中。在 FastAPI/uvicorn 环境下，导入时事件循环
        已经在运行，导致后续 run_until_complete 失败。

        解决方案：在子线程中创建新的事件循环并覆盖 SDK 的模块级 loop。
        """
        # 为此线程创建独立的事件循环
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        # 覆盖 SDK 模块级 loop 变量（SDK 在导入时已将其绑定到主循环）
        import lark_oapi.ws.client as _ws_client_module
        _ws_client_module.loop = loop

        logger.info(
            "飞书 WebSocket 客户端连接中... app_id=%s",
            self._app_id[:8] + "***" if self._app_id else "未配置",
        )

        self._ws_client = lark.ws.Client(
            self._app_id,
            self._app_secret,
            event_handler=self._event_handler,
            log_level=self._log_level,
        )

        try:
            self._ws_client.start()
        except Exception:
            logger.exception("飞书 WebSocket 客户端异常退出")
        finally:
            logger.info("飞书 WebSocket 客户端已断开")
            self._running = False
            loop.close()


def feishu_ws_client_from_env(
    on_message: Optional[Callable[[ChannelMessage], Awaitable[None]]] = None,
    log_level: lark.LogLevel = lark.LogLevel.INFO,
) -> FeishuWSClient:
    """从环境变量创建 FeishuWSClient。"""
    return FeishuWSClient(
        app_id=os.getenv("FEISHU_APP_ID", ""),
        app_secret=os.getenv("FEISHU_APP_SECRET", ""),
        encrypt_key=os.getenv("FEISHU_ENCRYPT_KEY", ""),
        verification_token=os.getenv("FEISHU_VERIFICATION_TOKEN", ""),
        on_message=on_message,
        log_level=log_level,
    )
