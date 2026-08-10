"""PII 假名化映射表的加密存储。

映射表格式: {placeholder: original_text}
使用 AES-256-GCM 加密后存入 Redis。
TTL: 24 小时（可配置）。
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional

from .encryption import encrypt_aes_gcm, decrypt_aes_gcm
from .pii_patterns import PIIEntity

logger = logging.getLogger(__name__)

# Redis 依赖（可选）
try:
    import redis as _redis
    _HAS_REDIS = True
except ImportError:
    _HAS_REDIS = False


class PIIMappingStore:
    """PII 假名化映射表的加密存储。

    用法::

        store = PIIMappingStore()
        mapping_id = store.save(entities)       # 保存映射表
        mapping = store.load(mapping_id)         # 加载并解密
        store.delete(mapping_id)                 # 删除单条
        store.delete_by_pattern("*")             # GDPR 联动批量删除
    """

    def __init__(
        self,
        redis_url: str = "",
        encryption_key: str = "",
        ttl_seconds: int = 0,
    ):
        self._redis_url = redis_url or os.getenv(
            "REDIS_URL", "redis://localhost:6379/0"
        )
        self._encryption_key = (
            encryption_key or os.getenv("PII_MAPPING_ENCRYPTION_KEY", "")
        ).encode()
        if len(self._encryption_key) < 32:
            import hashlib
            self._encryption_key = hashlib.sha256(self._encryption_key).digest()
        self._ttl = ttl_seconds or int(
            os.getenv("PII_MAPPING_TTL_SECONDS", "86400")
        )
        self._redis: Any = None
        self._available = False
        self._memory_fallback: Dict[str, str] = {}  # 进程内存兜底
        self._init_redis()

    def _init_redis(self) -> None:
        if not _HAS_REDIS:
            logger.warning("PIIMappingStore: redis 库不可用，映射表仅内存保存")
            return
        try:
            self._redis = _redis.from_url(self._redis_url, decode_responses=True)
            self._redis.ping()
            self._available = True
            logger.info("PIIMappingStore: Redis 已连接")
        except Exception as ex:
            logger.warning("PIIMappingStore: Redis 不可用（%s），映射表仅内存保存", ex)

    # ── 公开 API ──────────────────────────────────────────────────────────

    def save(self, entities: List[PIIEntity]) -> str:
        """保存映射表，返回 mapping_id。

        映射表以 AES-256-GCM 加密后存入 Redis，TTL 默认 24 小时。
        Redis 不可用时静默跳过持久化（映射表仅存在于当前进程内存）。
        """
        mapping_id = f"pii_map_{uuid.uuid4().hex[:16]}"
        mapping: Dict[str, str] = {
            entity.placeholder: entity.original_text
            for entity in entities
            if entity.placeholder
        }
        if not mapping:
            return mapping_id

        plaintext = json.dumps(mapping, ensure_ascii=False)
        try:
            ciphertext = encrypt_aes_gcm(
                plaintext, key=self._encryption_key
            )
        except Exception as ex:
            logger.warning("PIIMappingStore: 加密失败: %s", ex)
            return mapping_id

        key = f"pii_map:{mapping_id}"
        if self._available and self._redis:
            try:
                self._redis.setex(key, self._ttl, ciphertext)
            except Exception as ex:
                logger.warning("PIIMappingStore: Redis 写入失败: %s", ex)
                self._memory_fallback[mapping_id] = ciphertext
        else:
            # Redis 不可用 → 进程内存兜底
            self._memory_fallback[mapping_id] = ciphertext
            logger.debug("PIIMappingStore: 映射表存入内存兜底（Redis 不可用）")

        return mapping_id

    def load(self, mapping_id: str) -> Optional[Dict[str, str]]:
        """加载并解密映射表。过期或不存在返回 None。"""
        if not self._available or not self._redis:
            # Redis 不可用 → 尝试内存兜底
            ciphertext = self._memory_fallback.get(mapping_id)
            if not ciphertext:
                return None
        else:
            key = f"pii_map:{mapping_id}"
            try:
                ciphertext = self._redis.get(key)
            except Exception as ex:
                logger.warning("PIIMappingStore: Redis 读取失败: %s", ex)
                # fall through to memory
                ciphertext = self._memory_fallback.get(mapping_id)

        if not ciphertext:
            return None

        try:
            plaintext = decrypt_aes_gcm(
                ciphertext, key=self._encryption_key
            )
            return json.loads(plaintext)
        except Exception as ex:
            logger.warning("PIIMappingStore: 解密失败: %s", ex)
            return None

    def delete(self, mapping_id: str) -> bool:
        """删除单条映射表。"""
        self._memory_fallback.pop(mapping_id, None)
        if not self._available or not self._redis:
            return True
        key = f"pii_map:{mapping_id}"
        try:
            return bool(self._redis.delete(key))
        except Exception as ex:
            logger.warning("PIIMappingStore: 删除失败: %s", ex)
            return False

    def delete_by_pattern(self, pattern: str) -> int:
        """按模式批量删除映射表（用于 GDPR 删除联动）。

        Args:
            pattern: Redis key 匹配模式，如 "*" 删除全部

        Returns:
            删除的 key 数量
        """
        if not self._available or not self._redis:
            return 0
        try:
            keys = list(
                self._redis.scan_iter(match=f"pii_map:{pattern}", count=100)
            )
            if keys:
                return self._redis.delete(*keys)
        except Exception as ex:
            logger.warning("PIIMappingStore: 批量删除失败: %s", ex)
        return 0
