"""飞书（Lark）Channel Adapter (OA5-1)

将飞书消息转换为 DocFlow ChannelMessage，通过 Gateway 处理。

飞书接入模型：
  - 应用凭证：App ID + App Secret → tenant_access_token
  - 事件订阅：URL 验证（challenge）+ im.message.receive_v1 事件
  - 发送消息：Open API (发送文本/卡片消息)
  - 群聊 @提及 触发
  - 加密策略：AES-256-CBC 解密 + 响应加密

参考：https://open.feishu.cn/document/
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import struct
import time
import uuid
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

try:
    from Crypto.Cipher import AES
except ImportError:  # pragma: no cover - exercised when optional dependency is absent
    AES = None  # type: ignore

from gateway.types import ChannelMessage

logger = logging.getLogger(__name__)


def _require_aes():
    if AES is None:
        raise RuntimeError("Feishu encrypted events require pycryptodome")
    return AES


class FeishuAdapter:
    """飞书 → DocFlow Gateway 适配器。

    用法：
        adapter = FeishuAdapter(app_id="...", app_secret="...")
        # 1. 事件订阅 URL 验证
        challenge = adapter.handle_challenge(body)
        # 2. 接收消息事件
        msg = adapter.parse_event(body)
        # 3. 发送回复
        adapter.send_message(receive_id_type="chat_id", receive_id="oc_xxx", content="...")
    """

    # ── 初始化 ──────────────────────────────────────────────────────────

    def __init__(
        self,
        *,
        app_id: Optional[str] = None,
        app_secret: Optional[str] = None,
        verification_token: Optional[str] = None,
        encrypt_key: Optional[str] = None,
        max_attachment_bytes: int = 20 * 1024 * 1024,
        allowed_message_types: Optional[List[str]] = None,
    ):
        self._app_id = app_id or os.getenv("FEISHU_APP_ID", "")
        self._app_secret = app_secret or os.getenv("FEISHU_APP_SECRET", "")
        self._verification_token = verification_token or os.getenv("FEISHU_VERIFICATION_TOKEN", "")
        self._encrypt_key = encrypt_key or os.getenv("FEISHU_ENCRYPT_KEY", "")
        self._max_attachment_bytes = max_attachment_bytes
        self._allowed_message_types = allowed_message_types or [
            "text", "post", "file", "image", "media",
        ]
        # 缓存 tenant_access_token
        self._access_token: str = ""
        self._token_expires_at: float = 0.0
        # 缓存 AES key（SHA256 of encrypt_key）
        self._aes_key: Optional[bytes] = None
        if self._encrypt_key:
            self._aes_key = hashlib.sha256(self._encrypt_key.encode("utf-8")).digest()

    @property
    def channel_name(self) -> str:
        return "feishu"

    @property
    def app_id(self) -> str:
        return self._app_id

    # ── 加解密 ──────────────────────────────────────────────────────────

    def _is_encrypted(self, body: Dict[str, Any]) -> bool:
        """判断请求体是否加密（飞书加密格式：{"encrypt": "..."})。"""
        return "encrypt" in body

    def _decrypt_event(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """解密飞书加密事件体。

        AES-256-CBC 解密流程：
        1. Base64 解码 encrypt 字段得到 ciphertext
        2. ciphertext 格式：[16 bytes IV][encrypted_data]
        3. AES key = SHA256(encrypt_key)
        4. 解密后格式：[16 bytes random][4 bytes msg_length big-endian][msg_json]

        Returns:
            解密后的事件 JSON dict。
        """
        if not self._aes_key:
            raise ValueError("飞书 Encrypt Key 未配置，无法解密")

        encrypt_b64 = body.get("encrypt", "")
        if not encrypt_b64:
            raise ValueError("加密请求体中缺少 encrypt 字段")

        try:
            ciphertext = base64.b64decode(encrypt_b64)
        except Exception as e:
            raise ValueError(f"Base64 解码失败: {e}") from e

        if len(ciphertext) < 16:
            raise ValueError(f"密文长度不足: {len(ciphertext)} bytes")

        iv = ciphertext[:16]
        encrypted_data = ciphertext[16:]

        aes = _require_aes()
        cipher = aes.new(self._aes_key, aes.MODE_CBC, iv)
        decrypted = cipher.decrypt(encrypted_data)

        # 去除 PKCS7 padding
        pad_len = decrypted[-1]
        if pad_len > 32:
            raise ValueError(f"PKCS7 padding 异常: pad_len={pad_len}")
        decrypted = decrypted[:-pad_len]

        # 解析：[16 bytes random][4 bytes msg_length][msg_json]
        if len(decrypted) < 20:
            raise ValueError(f"解密后数据长度不足: {len(decrypted)}")

        msg_length_bytes = decrypted[16:20]
        msg_length = struct.unpack("!I", msg_length_bytes)[0]
        msg_json_bytes = decrypted[20:20 + msg_length]
        msg_json_str = msg_json_bytes.decode("utf-8")

        logger.debug("飞书事件解密成功 msg_length=%d", msg_length)
        return json.loads(msg_json_str)

    def _encrypt_response(self, plaintext: Dict[str, Any]) -> Dict[str, Any]:
        """加密响应体（用于 URL 验证 challenge 响应等）。

        AES-256-CBC 加密流程：
        1. 生成 16 字节随机数 + 4 字节长度 + JSON
        2. PKCS7 填充
        3. 随机 IV + AES 加密
        4. Base64 编码

        Returns:
            {"encrypt": "<base64>"} 格式的响应体。
        """
        if not self._aes_key:
            raise ValueError("飞书 Encrypt Key 未配置，无法加密响应")

        msg_json_str = json.dumps(plaintext, ensure_ascii=False)
        msg_bytes = msg_json_str.encode("utf-8")

        # 构造：[16 bytes random][4 bytes msg_length][msg_json]
        random_bytes = os.urandom(16)
        msg_length_bytes = struct.pack("!I", len(msg_bytes))
        raw = random_bytes + msg_length_bytes + msg_bytes

        # PKCS7 填充
        block_size = 16
        pad_len = block_size - (len(raw) % block_size)
        raw += bytes([pad_len] * pad_len)

        # AES-256-CBC 加密
        iv = os.urandom(16)
        aes = _require_aes()
        cipher = aes.new(self._aes_key, aes.MODE_CBC, iv)
        encrypted = iv + cipher.encrypt(raw)

        encrypt_b64 = base64.b64encode(encrypted).decode("ascii")
        return {"encrypt": encrypt_b64}

    def _decrypt_body_if_needed(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """如果请求体加密，先解密；否则直接返回。"""
        if self._is_encrypted(body):
            return self._decrypt_event(body)
        return body

    def _event_token(self, body: Dict[str, Any]) -> str:
        header = body.get("header") if isinstance(body.get("header"), dict) else {}
        return str(header.get("token") or body.get("token") or "")

    def _is_verified_event(self, original_body: Dict[str, Any], decrypted: Dict[str, Any]) -> bool:
        """Return True when a non-challenge event has a trusted Feishu source."""
        if self._verification_token:
            return self._event_token(decrypted) == self._verification_token
        if self._is_encrypted(original_body) and self._encrypt_key:
            return True
        return False

    # ── 事件订阅 ────────────────────────────────────────────────────────

    def handle_challenge(self, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """处理飞书事件订阅 URL 验证（challenge）。

        支持明文和加密两种模式：
        - 明文模式：直接返回 {"challenge": challenge}
        - 加密模式：解密后验证 token，加密返回 {"challenge": challenge}

        Args:
            body: 飞书 POST 过来的 JSON body（可能加密）

        Returns:
            challenge 响应字典（加密模式下返回 {"encrypt": "..."})，或 None。
        """
        # 先解密（如果需要）
        decrypted = self._decrypt_body_if_needed(body)

        if decrypted.get("type") == "url_verification":
            challenge = decrypted.get("challenge", "")
            token = decrypted.get("token", "")
            # 验证 verification_token
            if self._verification_token and token != self._verification_token:
                logger.warning("飞书 URL 验证 token 不匹配")
                return None
            logger.info("飞书 URL 验证通过 challenge=%s", challenge[:16])
            response = {"challenge": challenge}
            # 如果原始请求是加密的，响应也要加密
            if self._is_encrypted(body):
                return self._encrypt_response(response)
            return response
        return None

    def parse_event(self, body: Dict[str, Any]) -> Optional[ChannelMessage]:
        """解析飞书事件推送，提取 im.message.receive_v1 事件。

        支持明文和加密两种模式。

        Args:
            body: 飞书事件推送 JSON body（可能加密）

        Returns:
            ChannelMessage 或 None（非消息事件）。
        """
        # 先解密（如果需要）
        decrypted = self._decrypt_body_if_needed(body)

        # 非 challenge
        if decrypted.get("type") == "url_verification":
            return None

        if not self._is_verified_event(body, decrypted):
            logger.warning("飞书事件来源校验失败，已忽略")
            return None

        event = decrypted.get("event", {})
        event_type = decrypted.get("header", {}).get("event_type", "")
        if not event:
            # 兼容旧版事件格式（无 header 包裹）
            event = decrypted
            event_type = event.get("type", "")

        if event_type != "im.message.receive_v1":
            return None

        return self._parse_message_event(event)

    def _parse_message_event(self, event: Dict[str, Any]) -> Optional[ChannelMessage]:
        """解析 im.message.receive_v1 事件为 ChannelMessage。"""
        message = event.get("message", {})
        sender = event.get("sender", {})
        if not message or not sender:
            return None

        # 消息基础信息
        message_id = message.get("message_id", str(uuid.uuid4()))
        chat_id = message.get("chat_id", "")
        msg_type = message.get("message_type", "text")
        content_str = message.get("content", "{}")
        root_id = message.get("root_id", "")

        # 发送者
        sender_id = sender.get("sender_id", {})
        sender_open_id = sender_id.get("open_id", "") if isinstance(sender_id, dict) else str(sender_id)
        sender_tenant_key = sender.get("tenant_key", "")

        try:
            content = json.loads(content_str) if isinstance(content_str, str) else content_str
        except json.JSONDecodeError:
            content = {"text": content_str}

        # 提取文本
        text = self._extract_text(msg_type, content)

        # 群聊/单聊识别
        chat_type = message.get("chat_type", "p2p")  # p2p / group
        group_id = chat_id if chat_type == "group" else None

        # 提取附件
        attachments = self._extract_attachments(msg_type, content, message)

        # @提及处理：飞书文本中 @_user_1 格式
        if chat_type == "group" and text:
            text = self._strip_at_mentions(text)

        # 过滤空消息
        if not text and not attachments:
            return None

        session_key = chat_id if chat_id else f"feishu_{sender_open_id}"
        request_id = f"feishu_{message_id}"

        return ChannelMessage(
            channel=self.channel_name,
            account_id=sender_tenant_key or f"feishu_tenant",
            sender_id=sender_open_id,
            group_id=group_id,
            session_key=session_key,
            request_id=request_id,
            text=text,
            attachments=attachments,
            raw={
                "chat_type": chat_type,
                "chat_id": chat_id,
                "msg_type": msg_type,
                "message_id": message_id,
                "root_id": root_id,
                "sender_name": sender.get("sender_name", ""),
                "tenant_key": sender_tenant_key,
            },
            timestamp=float(message.get("create_time", 0) or 0) / 1000.0,
        )

    # ── 文本提取 ────────────────────────────────────────────────────────

    @staticmethod
    def _extract_text(msg_type: str, content: Dict[str, Any]) -> str:
        """从飞书消息 content 中提取纯文本。"""
        if msg_type == "text":
            return content.get("text", "").strip()
        elif msg_type == "post":
            # 富文本：提取所有 text 元素拼接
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
            image_key = content.get("image_key", "")
            return f"[图片消息: {image_key[:12]}...]"
        elif msg_type == "file":
            file_name = content.get("file_name", "unknown")
            return f"[文件消息: {file_name}]"
        elif msg_type == "media":
            return content.get("text", "").strip() or "[富媒体消息]"
        else:
            return str(content).strip()

    @staticmethod
    def _strip_at_mentions(text: str) -> str:
        """去除飞书 @_user_1 @_all 等提及格式。"""
        import re
        # 飞书 @ 格式: @_user_1 或 @所有人
        text = re.sub(r"@_user_\w+", "", text)
        text = re.sub(r"@所有人", "", text)
        text = re.sub(r"@All", "", text, flags=re.IGNORECASE)
        return text.strip()

    # ── 附件提取 ────────────────────────────────────────────────────────

    def _extract_attachments(
        self,
        msg_type: str,
        content: Dict[str, Any],
        message: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """从飞书消息提取附件信息。"""
        attachments: List[Dict[str, Any]] = []

        if msg_type == "file":
            file_name = content.get("file_name", "unknown_file")
            file_size = int(content.get("file_size", 0))
            if file_size <= self._max_attachment_bytes:
                attachments.append({
                    "filename": file_name,
                    "mime_type": content.get("file_extension", "application/octet-stream"),
                    "size_bytes": file_size,
                    "file_key": content.get("file_key", ""),
                    "source": "feishu",
                })
            else:
                logger.warning("飞书附件过大: %d bytes (file_key=%s)", file_size, content.get("file_key"))

        elif msg_type == "image":
            image_key = content.get("image_key", "")
            attachments.append({
                "filename": f"feishu_image_{image_key[:12]}.png",
                "mime_type": "image/png",
                "size_bytes": 0,
                "image_key": image_key,
                "source": "feishu",
            })

        elif msg_type == "media":
            media_files = content.get("files", [])
            for f in media_files:
                attachments.append({
                    "filename": f.get("file_name", "media_file"),
                    "mime_type": f.get("mime_type", "application/octet-stream"),
                    "size_bytes": int(f.get("file_size", 0)),
                    "file_key": f.get("file_key", ""),
                    "source": "feishu",
                })

        return attachments

    # ── 发送消息 ────────────────────────────────────────────────────────

    async def send_message(
        self,
        *,
        receive_id_type: str = "chat_id",  # chat_id / open_id / user_id
        receive_id: str,
        content: str,
        msg_type: str = "text",
    ) -> Optional[str]:
        """发送飞书消息。

        Args:
            receive_id_type: 接收者类型 (chat_id/open_id/user_id)
            receive_id: 接收者 ID
            content: 消息内容
            msg_type: 消息类型 (text/interactive/post)

        Returns:
            飞书 message_id，失败返回 None。
        """
        token = await self._get_access_token()
        if not token:
            logger.error("飞书 access_token 获取失败，无法发送消息")
            return None

        import aiohttp

        # 飞书消息长度限制：文本 30K 字符，卡片 30K JSON
        if msg_type == "text" and len(content) > 30000:
            content = content[:29950] + "\n...(已截断)"

        body = {
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": json.dumps({"text": content}) if msg_type == "text" else content,
        }

        url = "https://open.feishu.cn/open-apis/im/v1/messages"
        params = {"receive_id_type": receive_id_type}
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url, params=params, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    data = await resp.json()
                    if data.get("code") == 0:
                        message_id = data.get("data", {}).get("message_id", "")
                        logger.info("飞书消息已发送 message_id=%s", message_id)
                        return message_id
                    else:
                        logger.error(
                            "飞书发送消息失败 code=%s msg=%s",
                            data.get("code"), data.get("msg"),
                        )
                        return None
        except Exception as e:
            logger.error("飞书发送消息异常: %s", e)
            return None

    async def send_card(
        self,
        *,
        receive_id_type: str = "chat_id",
        receive_id: str,
        card_json: Dict[str, Any],
    ) -> Optional[str]:
        """发送飞书卡片消息。

        Args:
            receive_id_type: 接收者类型
            receive_id: 接收者 ID
            card_json: 飞书消息卡片 JSON

        Returns:
            飞书 message_id，失败返回 None。
        """
        return await self.send_message(
            receive_id_type=receive_id_type,
            receive_id=receive_id,
            content=json.dumps(card_json, ensure_ascii=False),
            msg_type="interactive",
        )

    def format_reply(self, text: str) -> str:
        """格式化回复文本（飞书文本消息）。"""
        # 飞书支持 Markdown-like 格式
        if len(text) > 29000:
            text = text[:28950] + "\n_(已截断)_"
        return text

    def format_task_notification(self, title: str, status: str, summary: str) -> Dict[str, Any]:
        """格式化任务通知为飞书卡片消息。

        Returns:
            飞书消息卡片 JSON。
        """
        emoji = {"succeeded": "✅", "failed": "❌", "cancelled": "⏹️", "timed_out": "⏰"}
        color = {"succeeded": "green", "failed": "red", "cancelled": "grey", "timed_out": "orange"}
        em = emoji.get(status, "📋")
        clr = color.get(status, "blue")

        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": f"{em} {title}"},
                "template": clr,
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"**状态**: {status}"}},
                {"tag": "div", "text": {"tag": "lark_md", "content": summary}},
                {"tag": "hr"},
                {"tag": "note", "elements": [
                    {"tag": "plain_text", "content": f"DocFlow · {time.strftime('%Y-%m-%d %H:%M')}"}
                ]},
            ],
        }

    # ── Access Token 管理 ───────────────────────────────────────────────

    async def _get_access_token(self) -> str:
        """获取/刷新 tenant_access_token。"""
        now = time.time()
        if self._access_token and now < self._token_expires_at - 60:
            return self._access_token
        return await self._refresh_token()

    async def _refresh_token(self) -> str:
        """刷新 tenant_access_token。"""
        if not self._app_id or not self._app_secret:
            logger.error("飞书 App ID / App Secret 未配置")
            return ""

        import aiohttp
        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        body = {
            "app_id": self._app_id,
            "app_secret": self._app_secret,
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url, json=body, timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    data = await resp.json()
                    if data.get("code") == 0:
                        self._access_token = data.get("tenant_access_token", "")
                        expire = int(data.get("expire", 7200))
                        self._token_expires_at = time.time() + expire
                        logger.info("飞书 access_token 已刷新 expires_in=%ds", expire)
                        return self._access_token
                    else:
                        logger.error("飞书 access_token 获取失败 code=%s msg=%s", data.get("code"), data.get("msg"))
                        return ""
        except Exception as e:
            logger.error("飞书 access_token 刷新异常: %s", e)
            return ""

    # ── 下载文件 ────────────────────────────────────────────────────────

    async def download_file(self, file_key: str) -> Optional[bytes]:
        """下载飞书文件/图片。

        Args:
            file_key: 飞书消息中的 file_key / image_key

        Returns:
            文件字节数据，失败返回 None。
        """
        token = await self._get_access_token()
        if not token:
            return None

        import aiohttp
        url = f"https://open.feishu.cn/open-apis/im/v1/messages/{file_key}/file"
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url, headers=headers, timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    if resp.status == 200:
                        return await resp.read()
                    logger.error("飞书文件下载失败 status=%s", resp.status)
                    return None
        except Exception as e:
            logger.error("飞书文件下载异常: %s", e)
            return None


def feishu_adapter_from_env() -> FeishuAdapter:
    """从环境变量创建 FeishuAdapter。"""
    return FeishuAdapter(
        app_id=os.getenv("FEISHU_APP_ID", ""),
        app_secret=os.getenv("FEISHU_APP_SECRET", ""),
        verification_token=os.getenv("FEISHU_VERIFICATION_TOKEN", ""),
        encrypt_key=os.getenv("FEISHU_ENCRYPT_KEY", ""),
        max_attachment_bytes=int(os.getenv("FEISHU_MAX_ATTACHMENT_BYTES", str(20 * 1024 * 1024))),
    )
