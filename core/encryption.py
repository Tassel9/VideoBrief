"""AES-256-GCM 加密工具。

供 PIIMappingStore（Phase 1）和落盘加密（Phase 4）共用。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)


def _get_encryption_key() -> bytes:
    """从环境变量获取加密密钥。未设置时抛出明确错误。"""
    key = os.getenv("DOCFLOW_DATA_ENCRYPTION_KEY", "").strip()
    if not key:
        raise ValueError("DOCFLOW_DATA_ENCRYPTION_KEY 未设置，无法执行加密操作")
    key_bytes = key.encode("utf-8")
    if len(key_bytes) < 32:
        key_bytes = hashlib.sha256(key_bytes).digest()
    return key_bytes[:32]


def encryption_enabled() -> bool:
    """检查落盘加密是否启用。"""
    return os.getenv("DOCFLOW_ENCRYPTION_ENABLED", "0").lower() in ("1", "true", "yes")


def encrypt_aes_gcm(plaintext: str, key: Optional[bytes] = None) -> str:
    """AES-256-GCM 加密，返回 Base64 编码的密文（含 nonce）。

    格式: base64(nonce(12B) + ciphertext + tag(16B))

    Args:
        plaintext: 明文字符串
        key: 32 字节 AES 密钥。为 None 时从 DOCFLOW_DATA_ENCRYPTION_KEY 环境变量获取
    """
    if key is None:
        key = _get_encryption_key()

    nonce = os.urandom(12)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_aes_gcm(encoded: str, key: Optional[bytes] = None) -> str:
    """AES-256-GCM 解密。

    Args:
        encoded: Base64 编码的密文（由 encrypt_aes_gcm 生成）
        key: 32 字节 AES 密钥。为 None 时从 DOCFLOW_DATA_ENCRYPTION_KEY 环境变量获取
    """
    if key is None:
        key = _get_encryption_key()

    raw = base64.b64decode(encoded)
    nonce, ciphertext = raw[:12], raw[12:]
    aesgcm = AESGCM(key)
    plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    return plaintext.decode("utf-8")
