"""
DeclarativeMemoryStore — 陈述性长期记忆（确定性 KV 存储）

Phase B: 为精确事实提供零召回误差的 O(1) 检索路径。
与 ChromaDB 语义检索互补：陈述性记忆走确定性 KV，程序性记忆走语义向量。

Key 命名规范：
  user:{user_id}:pref:{field}        # 用户偏好，如 language, output_style
  user:{user_id}:fact:{field}        # 已确认事实，如 company_name, role
  conv:{conv_id}:fact:{field}        # 会话级事实
  doc:{doc_id}:fact:{field}          # 文档级事实

存储后端：
  - Redis Hash（优先）— 持久化，支持 TTL
  - 进程内存 dict（兜底）— Redis 不可用时自动降级

设计原则：
  - 写入失败不阻塞：所有写操作 catch 异常后静默跳过
  - TTL 惰性过期：读时检查过期时间，过期自动清理
  - 零外部依赖也能跑：Redis 不可用时用纯内存 dict 兜底
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from functools import partial
from typing import Any, Dict, List, Optional

try:
    import redis
except ModuleNotFoundError:
    redis = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ── Key 前缀常量 ────────────────────────────────────────────────────────────

KEY_PREFIX_USER_PREF = "user:{user_id}:pref:{field}"
KEY_PREFIX_USER_FACT = "user:{user_id}:fact:{field}"
KEY_PREFIX_CONV_FACT = "conv:{conv_id}:fact:{field}"
KEY_PREFIX_DOC_FACT  = "doc:{doc_id}:fact:{field}"

# ── TTL 配置 ─────────────────────────────────────────────────────────────────

DEFAULT_TTL_SECONDS = 86400 * 30  # 30 天（陈述性记忆比短期记忆更持久）


# ── 进程内存兜底 ────────────────────────────────────────────────────────────

class _InMemoryHashStore:
    """Redis Hash 的纯 Python 进程内存实现。

    支持 TTL 惰性过期，用于 Redis 不可用时的降级方案。
    """

    def __init__(self):
        self._data: Dict[str, Dict[str, str]] = {}   # key → {field → value}
        self._expiry: Dict[str, float] = {}            # key → expiry timestamp

    def _is_expired(self, key: str) -> bool:
        expiry = self._expiry.get(key)
        if expiry is None:
            return False
        if time.time() > expiry:
            self._data.pop(key, None)
            self._expiry.pop(key, None)
            return True
        return False

    def hset(self, key: str, field: str, value: str) -> int:
        """设置单个 field。返回新增的 field 数（0 或 1）。"""
        self._is_expired(key)
        if key not in self._data:
            self._data[key] = {}
        is_new = 0 if field in self._data[key] else 1
        self._data[key][field] = str(value)
        return is_new

    def hget(self, key: str, field: str) -> Optional[str]:
        """获取单个 field 的值。"""
        self._is_expired(key)
        bucket = self._data.get(key, {})
        return bucket.get(field)

    def hgetall(self, key: str) -> Dict[str, str]:
        """获取整个 Hash 的所有 field-value 对。"""
        self._is_expired(key)
        return dict(self._data.get(key, {}))

    def hdel(self, key: str, *fields: str) -> int:
        """删除一个或多个 field。返回实际删除的 field 数。"""
        self._is_expired(key)
        bucket = self._data.get(key, {})
        deleted = 0
        for field in fields:
            if field in bucket:
                del bucket[field]
                deleted += 1
        if not bucket:
            self._data.pop(key, None)
            self._expiry.pop(key, None)
        return deleted

    def delete(self, key: str) -> int:
        """删除整个 key。返回 1 表示 key 存在，0 表示不存在。"""
        existed = 1 if key in self._data else 0
        self._data.pop(key, None)
        self._expiry.pop(key, None)
        return existed

    def expire(self, key: str, ttl_seconds: int) -> bool:
        """设置 key 的 TTL。key 不存在时返回 False。"""
        if key in self._data:
            self._expiry[key] = time.time() + ttl_seconds
            return True
        return False

    def exists(self, key: str) -> bool:
        """检查 key 是否存在（含过期检查）。"""
        self._is_expired(key)
        return key in self._data


# ── DeclarativeMemoryStore ───────────────────────────────────────────────────

class DeclarativeMemoryStore:
    """陈述性长期记忆的确定性 KV 存储。

    用于用户偏好、已确认事实、实体映射等需要零召回误差的场景。
    O(1) 精确查找，不依赖 embedding 模型。

    使用方式::

        store = DeclarativeMemoryStore(redis_url="redis://localhost:6379/0")
        await store.set_pref("u1", "language", "zh-CN")
        lang = await store.get_pref("u1", "language")  # "zh-CN"
        facts = await store.to_prompt_text("u1")        # "[已知事实]\\n- language: zh-CN"
    """

    def __init__(
        self,
        redis_url: Optional[str] = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ):
        self._ttl = ttl_seconds

        # Redis：优先连接真实服务；不可用时使用进程内存兜底
        self._redis: Any = None
        self._redis_available = False

        if redis is not None and redis_url:
            try:
                candidate = redis.from_url(redis_url, decode_responses=True)
                candidate.ping()
                self._redis = candidate
                self._redis_available = True
                logger.info("DeclarativeMemoryStore: Redis 已连接")
            except Exception as ex:
                logger.warning(
                    "DeclarativeMemoryStore: Redis 不可用（%s），"
                    "降级为进程内存兜底。重启后陈述性记忆将丢失。",
                    ex,
                )

        if self._redis is None:
            self._redis = _InMemoryHashStore()
            self._redis_available = False
            logger.info("DeclarativeMemoryStore: 使用进程内存兜底（无 Redis）")

    # ── 安全清洗 ──────────────────────────────────────────────────────────

    @staticmethod
    def _safe(value: Any) -> str:
        """转成 Redis 可接受的普通 UTF-8 字符串。"""
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")

    # ── Key 构建 ──────────────────────────────────────────────────────────

    @classmethod
    def _pref_key(cls, user_id: str, field: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:user:{cls._safe(user_id)}:pref:{cls._safe(field)}"

    @classmethod
    def _fact_key_user(cls, user_id: str, field: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:user:{cls._safe(user_id)}:fact:{cls._safe(field)}"

    @classmethod
    def _fact_key_conv(cls, conv_id: str, field: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:conv:{cls._safe(conv_id)}:fact:{cls._safe(field)}"

    @classmethod
    def _fact_key_doc(cls, doc_id: str, field: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:doc:{cls._safe(doc_id)}:fact:{cls._safe(field)}"

    @classmethod
    def _pref_pattern(cls, user_id: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:user:{cls._safe(user_id)}:pref:*"

    @classmethod
    def _fact_pattern_user(cls, user_id: str, tenant_id: str = "default") -> str:
        return f"dm:tenant:{cls._safe(tenant_id or 'default')}:user:{cls._safe(user_id)}:fact:*"

    # ── 异步包装 ──────────────────────────────────────────────────────────

    async def _run_async(self, func, *args, **kwargs):
        """在线程池中执行同步 Redis 操作，避免阻塞事件循环。"""
        loop = asyncio.get_running_loop()
        call = partial(func, *args, **kwargs)
        return await loop.run_in_executor(None, call)

    # ── 公开 API：用户偏好 ────────────────────────────────────────────────

    async def set_pref(
        self, user_id: str, field: str, value: str, *, tenant_id: str = "default"
    ) -> None:
        """设置用户偏好。O(1)。同时追加版本历史（仅 Redis 可用时）。

        Args:
            user_id: 用户标识
            field: 偏好字段名（如 language, output_style）
            value: 偏好值
        """
        key = self._pref_key(user_id, field, tenant_id)
        try:
            if self._redis_available:
                await self._run_async(
                    lambda: (
                        self._redis.hset(key, "value", self._safe(value)),
                        self._redis.expire(key, self._ttl),
                    )[1]
                )
            else:
                self._redis.hset(key, "value", self._safe(value))
                self._redis.expire(key, self._ttl)
            # Phase 4 (R-MI04): 追加版本历史（仅 Redis 可用时）
            if self._redis_available:
                history_key = f"{key}:history"
                entry = json.dumps({
                    "value": self._safe(value),
                    "updated_at": datetime.now().isoformat(),
                })
                await self._run_async(self._redis.lpush, history_key, entry)
                await self._run_async(self._redis.ltrim, history_key, 0, 9)
            logger.debug("陈述性偏好已设置: user=%s field=%s", user_id, field)
        except Exception as ex:
            logger.warning("设置陈述性偏好失败（不影响请求）: %s", ex)

    async def get_pref_history(
        self, user_id: str, field: str, *, tenant_id: str = "default"
    ) -> List[Dict[str, str]]:
        """获取用户偏好的变更历史（最近 10 条）。Redis 不可用时返回空列表。

        Returns:
            [{"value": str, "updated_at": str}, ...]
        """
        if not self._redis_available:
            return []
        history_key = f"{self._pref_key(user_id, field, tenant_id)}:history"
        try:
            raw = await self._run_async(self._redis.lrange, history_key, 0, -1)
            return [json.loads(entry) for entry in (raw or [])]
        except Exception as ex:
            logger.warning("获取陈述性偏好历史失败: %s", ex)
            return []

    async def get_pref(
        self, user_id: str, field: str, *, tenant_id: str = "default"
    ) -> Optional[str]:
        """获取用户偏好。O(1)，零召回误差。

        返回 None 表示该偏好未设置（而非调用失败）。
        """
        key = self._pref_key(user_id, field, tenant_id)
        try:
            if self._redis_available:
                result = await self._run_async(self._redis.hget, key, "value")
            else:
                result = self._redis.hget(key, "value")
            # hget 返回 None 表示 field 不存在；返回空字符串表示已设置但值为空
            return result if result is not None else None
        except Exception as ex:
            logger.warning("获取陈述性偏好失败: %s", ex)
            return None

    async def get_all_prefs(
        self, user_id: str, *, tenant_id: str = "default"
    ) -> Dict[str, str]:
        """获取用户的所有偏好。返回 {field: value} 字典。"""
        result: Dict[str, str] = {}
        try:
            if self._redis_available:
                # Redis 模式：用 SCAN 查找匹配的 key
                pattern = self._pref_pattern(user_id, tenant_id)
                cursor = 0
                while True:
                    cursor, keys = await self._run_async(
                        self._redis.scan, cursor, match=pattern, count=20
                    )
                    for k in keys:
                        # Version history is a Redis List under the same prefix,
                        # while preference values are Hashes. Never HGET a history key.
                        if str(k).endswith(":history"):
                            continue
                        val = await self._run_async(self._redis.hget, k, "value")
                        if val:
                            # 从 key 中提取 field 名
                            # key 格式: dm:user:{user_id}:pref:{field}
                            parts = str(k).rsplit(":pref:", 1)
                            if len(parts) == 2:
                                result[parts[1]] = val
                    if cursor == 0:
                        break
            else:
                # 内存模式：遍历所有 key
                pattern_prefix = (
                    f"dm:tenant:{self._safe(tenant_id or 'default')}:"
                    f"user:{self._safe(user_id)}:pref:"
                )
                for k in list(self._redis._data.keys()):
                    if k.startswith(pattern_prefix):
                        val = self._redis.hget(k, "value")
                        if val:
                            parts = k.rsplit(":pref:", 1)
                            if len(parts) == 2:
                                result[parts[1]] = val
            return result
        except Exception as ex:
            logger.warning("获取全部陈述性偏好失败: %s", ex)
            return {}

    # ── 公开 API：事实 ────────────────────────────────────────────────────

    async def set_fact(
        self,
        key_component: str,
        field: str,
        value: str,
        *,
        scope: str = "user",
        tenant_id: str = "default",
    ) -> None:
        """存储一条已确认的事实。O(1)。

        Args:
            key_component: 根据 scope 不同，可以是 user_id / conv_id / doc_id
            field: 事实字段名（如 company_name, role, agreed_format）
            value: 事实值
            scope: 作用域 — "user" / "conv" / "doc"
        """
        scope = self._safe(scope).lower()
        if scope == "conv":
            key = self._fact_key_conv(key_component, field, tenant_id)
        elif scope == "doc":
            key = self._fact_key_doc(key_component, field, tenant_id)
        else:
            key = self._fact_key_user(key_component, field, tenant_id)

        try:
            if self._redis_available:
                await self._run_async(
                    lambda: (
                        self._redis.hset(key, "value", self._safe(value)),
                        self._redis.expire(key, self._ttl),
                    )[1]
                )
            else:
                self._redis.hset(key, "value", self._safe(value))
                self._redis.expire(key, self._ttl)
            logger.debug("陈述性事实已设置: scope=%s key=%s field=%s", scope, key_component, field)
        except Exception as ex:
            logger.warning("设置陈述性事实失败（不影响请求）: %s", ex)

    async def get_fact(
        self,
        key_component: str,
        field: str,
        *,
        scope: str = "user",
        tenant_id: str = "default",
    ) -> Optional[str]:
        """获取一条已确认的事实。O(1)，零召回误差。"""
        scope = self._safe(scope).lower()
        if scope == "conv":
            key = self._fact_key_conv(key_component, field, tenant_id)
        elif scope == "doc":
            key = self._fact_key_doc(key_component, field, tenant_id)
        else:
            key = self._fact_key_user(key_component, field, tenant_id)

        try:
            if self._redis_available:
                result = await self._run_async(self._redis.hget, key, "value")
            else:
                result = self._redis.hget(key, "value")
            return result if result is not None else None
        except Exception as ex:
            logger.warning("获取陈述性事实失败: %s", ex)
            return None

    async def get_all_facts(
        self,
        user_id: str,
        *,
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> Dict[str, str]:
        """获取与用户相关的所有陈述性事实。

        返回 {field: value} 字典，自动去重（后出现的覆盖先出现的）。
        包含用户级、会话级和文档级事实。
        """
        all_facts: Dict[str, str] = {}

        # 1. 用户级事实
        all_facts.update(await self._scan_facts_by_prefix(
            f"dm:tenant:{self._safe(tenant_id or 'default')}:user:{self._safe(user_id)}:fact:"
        ))

        # 2. 会话级事实
        if conv_id:
            all_facts.update(await self._scan_facts_by_prefix(
                f"dm:tenant:{self._safe(tenant_id or 'default')}:conv:{self._safe(conv_id)}:fact:"
            ))

        # 3. 文档级事实
        if doc_id:
            all_facts.update(await self._scan_facts_by_prefix(
                f"dm:tenant:{self._safe(tenant_id or 'default')}:doc:{self._safe(doc_id)}:fact:"
            ))

        return all_facts

    async def _scan_facts_by_prefix(self, prefix: str) -> Dict[str, str]:
        """按前缀扫描事实。"""
        result: Dict[str, str] = {}
        try:
            if self._redis_available:
                cursor = 0
                while True:
                    cursor, keys = await self._run_async(
                        self._redis.scan, cursor, match=prefix + "*", count=20
                    )
                    for k in keys:
                        if str(k).endswith(":history"):
                            continue
                        val = await self._run_async(self._redis.hget, k, "value")
                        if val:
                            parts = str(k).rsplit(":fact:", 1)
                            if len(parts) == 2:
                                result[parts[1]] = val
                    if cursor == 0:
                        break
            else:
                for k in list(self._redis._data.keys()):
                    if k.startswith(prefix):
                        val = self._redis.hget(k, "value")
                        if val:
                            parts = k.rsplit(":fact:", 1)
                            if len(parts) == 2:
                                result[parts[1]] = val
        except Exception as ex:
            logger.warning("扫描陈述性事实失败: %s", ex)
        return result

    # ── Phase 2 (R-MI02): GDPR 批量删除 ──────────────────────────────────

    async def delete_all_for_user(
        self, user_id: str, *, tenant_id: str = "default"
    ) -> Dict[str, int]:
        """删除用户的所有陈述性记忆（偏好 + 事实）。

        Returns:
            {'prefs_deleted': N, 'facts_deleted': N}
        """
        prefs_count = await self._delete_by_pattern(self._pref_pattern(user_id, tenant_id))
        facts_count = await self._delete_by_pattern(self._fact_pattern_user(user_id, tenant_id))
        logger.info(
            "GDPR_DELETE declarative user_id=%s prefs=%d facts=%d",
            self._safe(user_id), prefs_count, facts_count,
        )
        return {'prefs_deleted': prefs_count, 'facts_deleted': facts_count}

    async def _delete_by_pattern(self, pattern: str) -> int:
        """按 Redis key pattern 扫描并删除。"""
        count = 0
        try:
            if self._redis_available:
                cursor = 0
                while True:
                    cursor, keys = await self._run_async(
                        self._redis.scan, cursor, match=pattern, count=50
                    )
                    for k in keys:
                        await self._run_async(self._redis.delete, k)
                        count += 1
                    if cursor == 0:
                        break
            else:
                # 内存模式：遍历删除
                for k in list(self._redis._data.keys()):
                    if k.startswith(pattern.replace("*", "")):
                        self._redis.delete(k)
                        count += 1
        except Exception as ex:
            logger.warning("陈述性记忆批量删除失败: %s", ex)
        return count

    async def get_prefs_and_facts(
        self,
        user_id: str,
        *,
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> Dict[str, str]:
        """获取用户的所有陈述性记忆（偏好 + 事实）合并结果。

        这是 get_context() 集成的主要入口。
        """
        result: Dict[str, str] = {}
        result.update(await self.get_all_prefs(user_id, tenant_id=tenant_id))
        result.update(await self.get_all_facts(
            user_id, conv_id=conv_id, doc_id=doc_id, tenant_id=tenant_id
        ))
        return result

    # ── 公开 API：格式化输出 ─────────────────────────────────────────────

    async def to_prompt_text(
        self,
        user_id: str,
        *,
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> str:
        """将陈述性记忆格式化为 LLM prompt 片段。

        返回格式：
            [已知事实（确定）]
            - language: zh-CN
            - company_name: 某某科技
            - agreed_format: markdown
        """
        facts = await self.get_prefs_and_facts(
            user_id, conv_id=conv_id, doc_id=doc_id, tenant_id=tenant_id
        )
        if not facts:
            return ""

        lines = ["[已知事实（确定）]"]
        for k, v in facts.items():
            lines.append(f"- {k}: {self._safe(v)}")
        return "\n".join(lines)

    # ── 公开 API：删除 ────────────────────────────────────────────────────

    async def delete_pref(
        self, user_id: str, field: str, *, tenant_id: str = "default"
    ) -> bool:
        """删除一条用户偏好。返回 True 表示删除成功。"""
        key = self._pref_key(user_id, field, tenant_id)
        try:
            if self._redis_available:
                deleted = await self._run_async(self._redis.delete, key)
            else:
                deleted = self._redis.delete(key)
            return bool(deleted)
        except Exception as ex:
            logger.warning("删除陈述性偏好失败: %s", ex)
            return False

    async def delete_fact(
        self,
        key_component: str,
        field: str,
        *,
        scope: str = "user",
        tenant_id: str = "default",
    ) -> bool:
        """删除一条事实。返回 True 表示删除成功。"""
        scope = self._safe(scope).lower()
        if scope == "conv":
            key = self._fact_key_conv(key_component, field, tenant_id)
        elif scope == "doc":
            key = self._fact_key_doc(key_component, field, tenant_id)
        else:
            key = self._fact_key_user(key_component, field, tenant_id)

        try:
            if self._redis_available:
                deleted = await self._run_async(self._redis.delete, key)
            else:
                deleted = self._redis.delete(key)
            return bool(deleted)
        except Exception as ex:
            logger.warning("删除陈述性事实失败: %s", ex)
            return False
