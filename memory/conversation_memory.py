"""
亮点：多轮对话记忆管理

四层记忆架构：
  1. 短期记忆-热缓存（Redis）—— 当前会话的最近 N 条消息，毫秒级读写。
     设计原则：Redis 仅作为热缓存层，TTL 过期后数据可丢失。
     权威存储为 MySQL session_message_log（由 memory/session_log.py 管理）。
  2. 短期记忆-权威存储（MySQL）—— 每轮消息的可靠持久化，不依赖 Redis TTL。
  3. 长期记忆-情景（ChromaDB）—— 跨会话的结构化情景记忆卡片，按语义相似度检索。
  4. 长期记忆-画像（ChromaDB）—— 从对话中提炼的长期偏好和实体。

关键设计：
  - Redis = 热缓存（可丢失），MySQL = 权威存储，ChromaDB = 语义检索（可重建）
  - 上下文构建时多层记忆融合，按确定性→语义→时效性排序
  - 短期记忆超过阈值时自动压缩（LLM 摘要），防止 context 爆炸
  - Embedding 服务缺失时使用本地轻量向量兜底，避免记忆链路中断
  - 术语定义见 doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md
"""
import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

try:
    import chromadb
except ModuleNotFoundError:
    chromadb = None  # type: ignore[assignment]

try:
    import redis
except ModuleNotFoundError:
    redis = None  # type: ignore[assignment]

from core.llm_client import AsyncLLMClient
from core.context_optimizer import ContextOptimizer, headroom_history_enabled
from memory.config import MemoryConfig
from memory.lifecycle import MemoryStatus, is_active
from memory.scope_policy import MemoryScopeRequest, env_flag, memory_scope_policy_enabled

logger = logging.getLogger(__name__)


class _InMemoryCollection:
    def __init__(self):
        self._rows: Dict[str, Dict[str, Any]] = {}

    def add(self, *, ids, documents, metadatas=None):
        for idx, doc_id in enumerate(ids):
            self._rows[str(doc_id)] = {
                "document": documents[idx],
                "metadata": (metadatas or [{}])[idx],
            }

    def delete(self, *, ids=None, where=None):
        if ids:
            for doc_id in ids:
                self._rows.pop(str(doc_id), None)
            return
        if where:
            to_delete = [
                doc_id for doc_id, row in self._rows.items()
                if self._matches_where(row["metadata"], where)
            ]
            for doc_id in to_delete:
                self._rows.pop(doc_id, None)

    def get(self, *, where=None, limit=None):
        rows = []
        for row_id, row in self._rows.items():
            metadata = row["metadata"]
            if where and not self._matches_where(metadata, where):
                continue
            rows.append((row_id, row))
            if limit and len(rows) >= limit:
                break
        return {
            "ids": [row_id for row_id, _ in rows],
            "documents": [row["document"] for _, row in rows],
            "metadatas": [row["metadata"] for _, row in rows],
        }

    def query(self, *, query_texts, n_results=5, where=None):
        query = str((query_texts or [""])[0]).lower()
        rows = []
        for row_id, row in self._rows.items():
            metadata = row["metadata"]
            if where and not self._matches_where(metadata, where):
                continue
            rows.append((row_id, row))
        rows.sort(key=lambda item: 0 if query in str(item[1]["document"]).lower() else 1)
        rows = rows[:n_results]
        return {
            "ids": [[row_id for row_id, _ in rows]],
            "documents": [[row["document"] for _, row in rows]],
            "metadatas": [[row["metadata"] for _, row in rows]],
        }

    def update(self, *, ids, metadatas=None, documents=None):
        for index, row_id in enumerate(ids):
            row = self._rows.get(str(row_id))
            if row is None:
                continue
            if documents is not None:
                row["document"] = documents[index]
            if metadatas is not None:
                row["metadata"].update(dict(metadatas[index] or {}))

    @classmethod
    def _matches_where(cls, metadata: Dict[str, Any], where: Dict[str, Any]) -> bool:
        if "$and" in where:
            return all(cls._matches_where(metadata, item) for item in where.get("$and") or [])
        return all(metadata.get(key) == value for key, value in where.items())


class _InMemoryChromaClient:
    def __init__(self):
        self._collections: Dict[str, _InMemoryCollection] = {}

    def get_or_create_collection(self, name: str):
        if name not in self._collections:
            self._collections[name] = _InMemoryCollection()
        return self._collections[name]


class _InMemoryRedis:
    """Redis 不可用时的进程内存兜底方案。

    实现 MemoryManager 所需的 list / string 操作子集，
    支持 TTL 惰性过期，无外部依赖。
    """

    def __init__(self):
        self._lists: Dict[str, List[str]] = defaultdict(list)
        self._strings: Dict[str, str] = {}
        self._expiry: Dict[str, float] = {}

    def _is_expired(self, key: str) -> bool:
        expiry = self._expiry.get(key)
        if expiry is None:
            return False
        if time.time() > expiry:
            self._strings.pop(key, None)
            self._lists.pop(key, None)
            self._expiry.pop(key, None)
            return True
        return False

    def lpush(self, key: str, value: str) -> int:
        self._is_expired(key)
        self._lists[key].insert(0, value)
        return len(self._lists[key])

    def lrange(self, key: str, start: int, end: int) -> List[str]:
        self._is_expired(key)
        lst = self._lists.get(key, [])
        return lst[start:end + 1 if end >= 0 else None]

    def llen(self, key: str) -> int:
        self._is_expired(key)
        return len(self._lists.get(key, []))

    def delete(self, key: str) -> int:
        existed = 1 if (key in self._lists or key in self._strings) else 0
        self._lists.pop(key, None)
        self._strings.pop(key, None)
        self._expiry.pop(key, None)
        return existed

    def get(self, key: str) -> Optional[str]:
        self._is_expired(key)
        return self._strings.get(key)

    def setex(self, key: str, ttl_seconds: int, value: str) -> bool:
        self._strings[key] = value
        self._expiry[key] = time.time() + ttl_seconds
        return True

    def expire(self, key: str, ttl_seconds: int) -> bool:
        if key in self._lists or key in self._strings:
            self._expiry[key] = time.time() + ttl_seconds
            return True
        return False


class MsgRole(Enum):
    USER      = "user"
    ASSISTANT = "assistant"
    SYSTEM    = "system"


@dataclass
class Message:
    role:       MsgRole
    content:    str
    timestamp:  datetime = field(default_factory=datetime.now)
    metadata:   Dict[str, Any] = field(default_factory=dict)


# 上下文源优先级（数值越小越优先）
# 注：此字典当前仅作设计参考，未被代码引用；实际注入顺序见 MemoryContext.to_prompt_text()
CONTEXT_PRIORITY = {
    "declarative_fact": 1,
    "agent_memory_verified": 2,
    "agent_memory": 3,
    "summary": 4,
    "episodic": 5,
    "user_profile": 6,
    "short_term_memory": 7,
}


@dataclass
class MemoryContext:
    """传给 Agent 的完整上下文。"""
    short_term_messages: List[Message]                              # 短期记忆：当前 session 最近消息
    declarative_facts:    Dict[str, str] = field(default_factory=dict)   # 陈述性长期记忆（KV 精确事实）
    episodic_history:     List[str] = field(default_factory=list)        # 程序性长期记忆-情景（语义检索）
    user_profile:         Dict[str, Any] = field(default_factory=dict)   # 程序性长期记忆-画像（语义检索）
    agent_memories:       List[str] = field(default_factory=list)        # Agent 协作记忆
    summary:              str = ""                                        # 会话摘要
    agent_memory_trace:   List[Dict[str, Any]] = field(default_factory=list)  # Agent Memory 检索溯源

    @staticmethod
    def _clean(text: str) -> str:
        """移除 Unicode 代理字符，防止编码错误。"""
        return text.encode("utf-8", errors="ignore").decode("utf-8")

    def to_prompt_text(self) -> str:
        """将记忆上下文格式化为 LLM 可用的文本，含去重和优先级排序。"""
        parts: List[str] = []
        seen: set = set()

        def _add_section(label: str, items: List[str], max_items: int = 3) -> None:
            added = 0
            for item in items:
                prefix = self._clean(item)[:80]
                if prefix in seen:
                    continue
                seen.add(prefix)
                if added == 0:
                    parts.append(f"[{label}]")
                parts.append(f"- {self._clean(item)}")
                added += 1
                if added >= max_items:
                    break

        # 按优先级：declarative_facts（确定性） > agent_memory > summary > episodic > user_profile > short_term
        if self.declarative_facts:
            _add_section("已知事实（确定）", [
                f"{k}: {v}" for k, v in self.declarative_facts.items()
            ], max_items=10)
        _add_section("相关分析结论", self.agent_memories, max_items=3)
        if self.summary:
            _add_section("会话摘要", [self.summary], max_items=1)
        _add_section("相关历史", self.episodic_history, max_items=3)
        if self.user_profile:
            _add_section("用户画像", [json.dumps(self.user_profile, ensure_ascii=True)], max_items=1)
        _add_section("最近对话", [
            f"{m.role.value}: {self._clean(m.content)}" for m in self.short_term_messages
        ], max_items=5)

        # Phase S5 (R-S05): 注入统计日志
        logger.debug(
            "memory_context_inject declarative=%d agent=%d episodic=%d profile=%d stm=%d",
            len(self.declarative_facts), len(self.agent_memories),
            len(self.episodic_history), 1 if self.user_profile else 0,
            len(self.short_term_messages),
        )

        return "\n\n".join(parts)


# ── EpisodicCard（Phase H: R-MDQ04 ChromaDB 情景记忆卡片化）──────────────

@dataclass
class EpisodicCard:
    """情景记忆卡片 —— ChromaDB episodic memory 的存储单元。

    设计原则：
    - documents 字段只存语义内容（summary + key_points），不含原文噪音
    - 原文通过 source_message_range 从关系型权威日志按需回查
    - metadata 保留完整结构化信息供过滤和排序
    """
    user_id: str
    conv_id: str
    summary: str
    key_points: List[str] = field(default_factory=list)
    entities: List[str] = field(default_factory=list)
    source_message_range: str = ""
    message_count: int = 0
    importance: float = 0.5
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    doc_id: str = ""
    tenant_id: str = "default"

    def to_document_text(self) -> str:
        """生成 ChromaDB documents 字段文本（纯语义内容）。"""
        parts = [self.summary]
        if self.key_points:
            parts.append("关键点：" + "；".join(self.key_points))
        return " ".join(parts)

    def to_metadata(self) -> Dict[str, Any]:
        """生成 ChromaDB metadata 字典。"""
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "conv_id": self.conv_id,
            "doc_id": self.doc_id,
            "card_type": "session_card",
            "key_points": json.dumps(self.key_points, ensure_ascii=False),
            "entities": json.dumps(self.entities, ensure_ascii=False),
            "source_message_range": self.source_message_range,
            "message_count": self.message_count,
            "importance": self.importance,
            "ts": self.created_at,
            "created_at": self.created_at,
            "updated_at": self.created_at,
            "status": MemoryStatus.ACTIVE,
            "is_deleted": "false",
            "is_deprecated": "false",
            "evicted_at": "",
        }


# ── 显式话题切换信号（R-MT01 硬匹配）────────────────────────────────────
_EXPLICIT_SWITCH_PATTERNS = [
    re.compile(r'换(?:个|一[下个])?话题'),
    re.compile(r'不说这个了'),
    re.compile(r'聊点别的'),
    re.compile(r'新话题'),
    re.compile(r'换个问题'),
    re.compile(r'先不[谈说聊]'),
]

# ── 无归档价值会话模式（R-MDQ02 规则过滤）────────────────────────────────
_TRIVIAL_PATTERNS = [
    "你好", "您好", "hi", "hello", "hey",
    "谢谢", "感谢", "thanks", "thank you",
    "再见", "拜拜", "bye", "goodbye",
    "你是谁", "你是什么", "what are you",
    "好的", "ok", "okay", "明白了", "知道了",
    "在吗", "在不在", "are you there",
]


class MemoryManager:
    """
    多级记忆管理器。

    设计原则：
      - Redis 仅作为热缓存层，存储最近 N 条消息供快速读取。
        所有消息同时写入 MySQL session_message_log 作为权威存储。
        Redis 数据可丢失（TTL 过期/重启/内存淘汰），不影响数据完整性。
      - ChromaDB 存储结构化情景记忆卡片（EpisodicCard），
        用于跨会话语义检索。原文通过 source_message_range 从关系型权威日志回查。
      - 归档任务通过 ArchiveQueue 可靠队列执行，不依赖 fire-and-forget。
    """

    SHORT_TERM_MAX = 20    # 短期记忆最大条数，超过则触发压缩
    STM_COMPRESS_AT = 12   # 达到此条数时触发滚动压缩（原15→12，R-MDQ03）
    HISTORY_TOP_K = 5     # 情景记忆检索返回条数

    @staticmethod
    def _mt_enabled() -> bool:
        """Backward-compatible multi-turn feature switch used by topic routing."""
        return os.getenv("MULTI_TURN_MEMORY_ENABLED", "1").strip().lower() not in {
            "0", "false", "no", "off",
        }

    def __init__(
        self,
        redis_url:    str = "redis://localhost:6379/0",
        chroma_host:  str = "localhost",
        chroma_port:  int = 8000,
        chroma_path:  str = "./data/chroma",
        api_key:      str = "",
        base_url:     Optional[str] = None,
        model:        str = "deepseek-v4-flash",
        agent_memory_store: Any = None,
        session_log:  Any = None,
        declarative_store: Any = None,
        memory_config: Optional[MemoryConfig] = None,
    ):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = AsyncLLMClient(**kwargs)
        self._model  = model
        self._agent_memory_store = agent_memory_store
        self._session_log = session_log
        self._declarative_store = declarative_store
        self.config = memory_config or MemoryConfig.from_env()
        self._message_index: Dict[str, int] = {}  # key: f"{user_id}:{conv_id}"

        # ── 多轮记忆增强（R-MT）──────────────────────────────────────────
        self._entity_cache: Dict[str, Dict[str, Any]] = {}
        self._reference_stack: Dict[str, List[str]] = {}
        self._topic_embedding: Dict[str, List[float]] = {}
        self._embedding_fn = None  # 惰性初始化

        # Redis：优先连接真实服务；不可用时使用进程内存兜底，保证系统不依赖外部 Redis
        self._redis = None
        self._redis_available = False
        if redis is not None:
            try:
                candidate = redis.from_url(redis_url, decode_responses=True)
                candidate.ping()
                self._redis = candidate
                self._redis_available = True
                logger.info("Redis 已连接，短期记忆使用 Redis 存储")
            except Exception as ex:
                logger.warning(
                    "Redis 不可用（%s），短期记忆降级为进程内存兜底。"
                    "重启后对话历史将丢失。",
                    ex,
                )
        if self._redis is None:
            self._redis = _InMemoryRedis()
            self._redis_available = False
            logger.info("短期记忆使用进程内存兜底（无 Redis）")

        # ChromaDB：优先连接独立服务；包缺失时使用内存兜底，保证本地单元测试可运行。
        if chromadb is None:
            logger.warning("ChromaDB 包不可用，MemoryManager 使用内存兜底集合")
            chroma = _InMemoryChromaClient()
        else:
            try:
                chroma = chromadb.HttpClient(host=chroma_host, port=chroma_port)
                chroma.heartbeat()  # 测试连接
                logger.info(f"ChromaDB 已连接: {chroma_host}:{chroma_port}")
            except Exception:
                logger.info(f"ChromaDB 服务不可用，使用本地嵌入式模式: {chroma_path}")
                chroma = chromadb.PersistentClient(
                    path=chroma_path,
                    settings=chromadb.Settings(anonymized_telemetry=False),
                )

        # 情景记忆：存储历史对话片段
        from memory.namespace import collection_name
        self._episodic = chroma.get_or_create_collection(collection_name("episodic"))
        # 用户画像：存储提炼出的偏好和实体
        self._profile  = chroma.get_or_create_collection(collection_name("user_profile"))

        # ── 统一压缩管线（Phase S2: R-S02）──────────────────────────────
        from memory.compaction_pipeline import CompactionPipeline
        self._pipeline = CompactionPipeline(memory_manager=self, config=self.config)

        # ── 分区淘汰策略（Phase S3: R-S03）───────────────────────────────
        from memory.eviction_policy import EvictionConfig, EvictionPolicy
        self._eviction = EvictionPolicy(
            config=EvictionConfig.from_memory_config(self.config),
            episodic_collection=self._episodic,
            profile_collection=self._profile,
            agent_memory_store=self._agent_memory_store,
        )

    # ── 写入 ──────────────────────────────────────────────────────────────────

    async def add_message(
        self,
        user_id: str,
        conv_id: str,
        role:    MsgRole,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """将一条消息写入短期记忆，超阈值时自动压缩。"""
        user_id = self._safe_text(user_id)
        conv_id = self._safe_text(conv_id)
        clean_metadata = {
            self._safe_text(k): self._safe_metadata_value(v)
            for k, v in (metadata or {}).items()
        }
        msg = Message(role=role, content=self._safe_text(content), metadata=clean_metadata)
        key = self._stm_key(user_id, conv_id)

        # 1. Redis 热缓存（毫秒级读写，可丢失，不承担长期保存责任）
        self._redis.lpush(key, json.dumps({
            "role":      msg.role.value,
            "content":   msg.content,
            "ts":        msg.timestamp.isoformat(),
            "metadata":  msg.metadata,
        }))
        self._redis.expire(key, 86400)  # 24h TTL

        # ── MySQL 权威存储（Phase D: 短期记忆持久化兜底）──
        if self._session_log:
            idx_key = f"{user_id}:{conv_id}"
            msg_idx = self._message_index.get(idx_key, 0)
            try:
                await self._session_log.insert_message(
                    user_id, conv_id, msg.role.value, msg.content, msg_idx
                )
                self._message_index[idx_key] = msg_idx + 1
            except Exception as ex:
                logger.warning("session_log 写入失败（不影响请求）: %s", ex)

        # ── Level A 回合摘要（Phase G: 两级压缩，消息数 >= 8 触发）──
        await self._maybe_generate_turn_summary(user_id, conv_id)

        # ── 多轮记忆增强：话题切换检测（仅对用户消息，R-MT01）──
        if role == MsgRole.USER:
            topic_switched = self._detect_topic_switch(conv_id, msg.content)
            if topic_switched:
                await self._handle_topic_switch(user_id, conv_id, msg.content)

        # ── 多轮记忆增强：L1 实体提取（话题切换之后，R-MT02）──
        self._update_entity_cache(user_id, conv_id, msg.content)

        # ── 统一压缩管线（Phase S2: R-S02）──────────────────────────────
        msg_count = self._redis.llen(key)
        # Level A: 消息窗口滑动（消息数 > 12 时触发，纯规则操作）
        if msg_count > self.config.summary_target_messages:
            await self._pipeline.run_level_a(user_id, conv_id, msg_count)
        # Level B: LLM 摘要压缩（消息数 >= 15 时触发）
        if msg_count >= self.config.stm_compress_at:
            await self._pipeline.run_level_b(user_id, conv_id)

    async def update_profile(
        self,
        user_id: str,
        conv_id: str,
        *,
        tenant_id: str = "default",
    ) -> None:
        """
        从当前短期记忆中提炼用户偏好，更新用户画像。
        用 LLM 提炼偏好，然后存入 ChromaDB（ChromaDB 内置 embedding，不依赖外部 API）。
        """
        user_id = self._safe_text(user_id)
        conv_id = self._safe_text(conv_id)
        tenant_id = self._safe_text(tenant_id or "default")
        messages = await self.get_short_term_messages(user_id, conv_id)
        if not messages:
            return

        text = self._safe_text("\n".join(f"{m.role.value}: {m.content}" for m in messages[-10:]))
        prompt = f"""从以下对话中提炼用户偏好和关键实体，返回 JSON。
对话:
{text}

返回格式: {{"preferences": ["..."], "entities": {{"产品": [], "问题类型": []}}}}"""
        prompt = self._safe_text(prompt)

        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=512, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("{"), raw.rfind("}") + 1
            profile_data = json.loads(raw[s:e])

            doc_id = hashlib.md5(f"{tenant_id}:{user_id}:{conv_id}:profile".encode()).hexdigest()
            doc_text = self._safe_text(json.dumps(profile_data, ensure_ascii=False))

            try:
                self._profile.delete(ids=[doc_id])
            except Exception:
                pass

            # 直接传 documents，让 ChromaDB 内置模型生成 embedding（不依赖 Voyage API）
            self._profile.add(
                ids=[doc_id],
                documents=[doc_text],
                metadatas=[{
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "conv_id": conv_id,
                    "ts": datetime.now().isoformat(),
                    "status": MemoryStatus.ACTIVE,
                    "is_deleted": "false",
                    "is_deprecated": "false",
                    "evicted_at": "",
                }],
            )
            logger.info(f"用户画像已更新: {user_id}")
        except Exception as ex:
            logger.warning(f"更新用户画像失败: {ex}")

    # ── 读取 ──────────────────────────────────────────────────────────────────

    async def get_context(
        self,
        user_id: str,
        conv_id: str,
        query: str = "",
        doc_id: Optional[str] = None,
        include_history: Optional[bool] = None,
        tenant_id: str = "default",
        allowed_doc_ids: Optional[List[str]] = None,
    ) -> MemoryContext:
        """
        构建完整的记忆上下文。

        query 用于从情景记忆中检索语义相关的历史片段。
        """
        # 1. 短期记忆：Redis → MySQL → ChromaDB 三级 fallback
        user_id = self._safe_text(user_id)
        conv_id = self._safe_text(conv_id)
        tenant_id = self._safe_text(tenant_id or "default")
        query = self._safe_text(query)
        doc_id = self._safe_text(doc_id or "")

        recent = await self._get_short_term_with_fallback(
            user_id, conv_id, tenant_id=tenant_id
        )

        # 1.5. 陈述性长期记忆（确定性 KV，零召回误差）
        declarative_facts: Dict[str, str] = {}
        if self._declarative_store:
            try:
                declarative_facts = await self._declarative_store.get_prefs_and_facts(
                    user_id, conv_id=conv_id, doc_id=doc_id or None, tenant_id=tenant_id,
                )
            except Exception as ex:
                logger.debug("陈述性记忆查询跳过: %s", ex)

        # 2. 情景记忆：默认不跨会话注入；只有明确历史意图才检索。
        history_requested = self._history_requested(query) if include_history is None else bool(include_history)
        history = []
        if history_requested:
            history = await self._search_episodic(
                user_id,
                query or (recent[-1].content if recent else ""),
                conv_id=None if not doc_id else conv_id,
                doc_id=doc_id or None,
                tenant_id=tenant_id,
            )

        # 3. 用户画像
        profile = await self._get_profile(user_id, tenant_id=tenant_id)

        # 4. 会话摘要（Redis 滚动摘要 + MySQL 回合摘要，Phase G）──
        summary = self._redis.get(self._summary_key(user_id, conv_id)) or ""

        # 4.1 回合摘要（Phase G: session_cards，短对话兜底）
        if self._session_log:
            try:
                turn_summaries = await self._session_log.get_latest_turn_summaries(
                    user_id, conv_id, limit=3
                )
                if turn_summaries:
                    turn_text = "；".join(
                        ts.get("summary", "") for ts in turn_summaries
                    )
                    if summary:
                        summary = f"{summary}\n[回合摘要] {turn_text}"
                    else:
                        summary = f"[回合摘要] {turn_text}"
            except Exception as ex:
                logger.debug("回合摘要加载跳过: %s", ex)

        # 5. Agent Memory 自动检索（如果配置了 store）
        agent_mems: List[str] = []
        agent_memory_trace: List[Dict[str, Any]] = []
        if self._agent_memory_store and os.getenv("AGENT_MEMORY_AUTO_INJECT", "1") not in ("0", "false", "no"):
            try:
                top_k = int(os.getenv("AGENT_MEMORY_INJECT_TOP_K", "3"))
                if memory_scope_policy_enabled() and hasattr(self._agent_memory_store, "search_by_policy"):
                    scope_request = MemoryScopeRequest(
                        user_id=user_id,
                        tenant_id=tenant_id,
                        conv_id=conv_id,
                        doc_id=doc_id or None,
                        explicit_history=history_requested,
                        allowed_doc_ids=allowed_doc_ids,
                    )
                    async_search = getattr(self._agent_memory_store, "search_by_policy_async", None)
                    if inspect.iscoroutinefunction(async_search):
                        results = await async_search(
                            query=query,
                            top_k=top_k,
                            scope_request=scope_request,
                        )
                    else:
                        results = self._agent_memory_store.search_by_policy(
                            query=query,
                            top_k=top_k,
                            scope_request=scope_request,
                        )
                else:
                    results = self._agent_memory_store.search(
                        query=query,
                        top_k=top_k,
                        user_id=user_id,
                        tenant_id=tenant_id,
                        conv_id=conv_id,
                        doc_id=doc_id or None,
                    )
                    if not doc_id:
                        results = [r for r in results if not r.get("doc_id")]
                agent_mems = [
                    self._format_agent_memory_for_prompt(r)
                    for r in results
                    if r.get("content") and (r.get("score") or 0) >= float(os.getenv("AGENT_MEMORY_INJECT_MIN_SCORE", "0.75"))
                ]
                if agent_mems and len(agent_mems) < len(results):
                    logger.debug(
                        "agent_memory_inject_filtered total=%d injected=%d min_score=%s",
                        len(results), len(agent_mems), os.getenv("AGENT_MEMORY_INJECT_MIN_SCORE", "0.75"),
                    )
                if env_flag("MEMORY_SCOPE_TRACE_ENABLED", default=True):
                    agent_memory_trace = [
                        {
                            "memory_id": r.get("memory_id", ""),
                            "visibility_scope": r.get("visibility_scope", ""),
                            "source_conv_id": r.get("source_conv_id", r.get("conv_id", "")),
                            "source_doc_id": r.get("source_doc_id", r.get("doc_id", "")),
                            "score": r.get("score"),
                            "rank_score": r.get("rank_score"),
                            "verified_level": r.get("verified_level", ""),
                            "inject_reason": r.get("inject_reason", ""),
                            "evo_mode": r.get("evo_mode", "disabled"),
                            "evo_status": r.get("evo_status", "disabled"),
                            "evo_relevance": r.get("evo_relevance"),
                            "evo_rank": r.get("evo_rank"),
                            "evo_model_id": r.get("evo_model_id", ""),
                            "evo_model_revision": r.get("evo_model_revision", ""),
                            "evo_model_sha256": r.get("evo_model_sha256", ""),
                            "evo_upstream_revision": r.get("evo_upstream_revision", ""),
                            "evo_request_hash": r.get("evo_request_hash", ""),
                            "evo_duration_ms": r.get("evo_duration_ms", 0.0),
                            "evo_failure_type": r.get("evo_failure_type", ""),
                        }
                        for r in results
                    ]
                if agent_mems:
                    logger.debug(f"Agent Memory 自动注入: {len(agent_mems)} 条命中 (user={user_id})")
            except Exception as ex:
                logger.debug(f"Agent memory 自动检索跳过: {ex}")

        return MemoryContext(
            short_term_messages=recent,
            declarative_facts=declarative_facts,
            episodic_history=history,
            user_profile=profile,
            summary=summary,
            agent_memories=agent_mems,
            agent_memory_trace=agent_memory_trace,
        )

    @staticmethod
    def _format_agent_memory_for_prompt(item: Dict[str, Any]) -> str:
        """格式化 Agent Memory 为 prompt 紧凑标签。

        Phase S5 (R-S05): 精简标签格式，约 60 字符 vs 旧版约 200 字符。
        仅保留 type（visibility_scope 映射）和 verified 标记。
        trace 信息（source_conv, source_doc, agent_type 等）仅在 MEMORY_SCOPE_TRACE 中展示。
        """
        scope = str(item.get("visibility_scope") or "conversation")
        scope_map = {"user": "user_preference", "conversation": "analysis", "document": "doc_conclusion"}
        type_label = scope_map.get(scope, scope)
        verified = str(item.get("verified_level") or "")
        verified_prefix = "[✓] " if verified in ("human_verified", "tool_verified") else ""
        content = str(item.get("content") or "")[:200]
        return f"[记忆 type={type_label}] {verified_prefix}{content}（仅辅助，以当前文档证据为准）"

    # ── 压缩（防止 context 爆炸）─────────────────────────────────────────────

    # ── Phase F: 归档价值判断辅助方法 ───────────────────────────────────

    @staticmethod
    def _is_trivial_session(messages: List) -> bool:
        """判定会话是否无归档价值（纯问候/确认/告别）。

        规则（全部满足才判定为 trivial）：
        1. 所有用户消息均匹配 _TRIVIAL_PATTERNS 之一
        2. 无任何用户消息长度 >= 20 字符
        3. 所有 assistant 回复长度 < 50 字符
        """
        user_msgs = [m for m in messages if str(m.get("role", "")) == "user"]
        assistant_msgs = [m for m in messages if str(m.get("role", "")) == "assistant"]

        if not user_msgs:
            return True

        for m in user_msgs:
            content = str(m.get("content", "")).strip()
            if len(content) >= 20:
                return False
            if not any(p in content.lower() for p in _TRIVIAL_PATTERNS):
                return False

        for m in assistant_msgs:
            if len(str(m.get("content", "")).strip()) >= 50:
                return False

        return True

    async def _score_memory_value(self, messages: List) -> float:
        """用 LLM 评估会话的记忆价值，返回 0.0~1.0。

        LLM 不可用或超时 → 降级返回 0.5（中性值，保守归档）。
        """
        text = "\n".join(
            f"{m.get('role', '?')}: {str(m.get('content', ''))[:200]}"
            for m in messages[-20:]
        )
        prompt = (
            "评估以下对话的记忆价值（0.0~1.0），返回纯数字。\n"
            "评分标准：\n"
            "- 0.0~0.2：纯闲聊/问候/测试\n"
            "- 0.3~0.5：一般问答，无长期价值\n"
            "- 0.6~0.8：包含项目决策、用户偏好、文档结论\n"
            "- 0.9~1.0：包含重要决策、关键发现、待办事项\n\n"
            f"对话：\n{text}\n\n"
            "只返回一个浮点数，如 0.75。"
        )
        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=16, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text.strip()
            score = float(raw)
            return max(0.0, min(1.0, score))
        except Exception as ex:
            logger.warning("记忆价值评分失败，降级为中性值 0.5: %s", ex)
            return 0.5

    async def _already_archived(self, user_id: str, conv_id: str) -> bool:
        """检查会话是否已归档成功（通过 session_message_log 的 archived_status 字段）。"""
        if not self._session_log:
            return False
        try:
            count = await self._session_log.get_archived_count(user_id, conv_id)
            return count > 0
        except Exception:
            return False

    async def _mark_archived_success(self, user_id: str, conv_id: str) -> None:
        """标记会话所有消息归档成功。"""
        if self._session_log:
            try:
                await self._session_log.mark_archived_bulk(user_id, conv_id, "SUCCESS")
            except Exception as ex:
                logger.warning("标记归档成功失败: %s", ex)

    async def _mark_archived_skipped(self, user_id: str, conv_id: str, reason: str) -> None:
        """标记会话所有消息跳过归档。"""
        if self._session_log:
            try:
                await self._session_log.mark_archived_bulk(user_id, conv_id, "SKIPPED")
            except Exception as ex:
                logger.warning("标记归档跳过失败: %s", ex)

    # ── Phase G: 两级压缩 — 回合摘要（R-MDQ03）────────────────────────

    @staticmethod
    def _generate_turn_summary(messages: List[Message]) -> str:
        """纯规则提取回合摘要，不调 LLM。

        提取维度：用户问题数、主要内容（前3个截断到80字符）、助手角色。
        """
        user_msgs = [m for m in messages if m.role == MsgRole.USER]
        assistant_msgs = [m for m in messages if m.role == MsgRole.ASSISTANT]

        user_questions = [m.content[:80] for m in user_msgs[-4:]]
        agent_types = list(set(
            str(m.metadata.get("agent_type", ""))
            for m in assistant_msgs
            if m.metadata.get("agent_type")
        ))

        parts = [f"用户询问了 {len(user_msgs)} 个问题"]
        if user_questions:
            parts.append(f"主要内容：{'；'.join(user_questions[:3])}")
        if agent_types:
            parts.append(f"助手角色：{', '.join(agent_types)}")

        return "。".join(parts) + "。"

    async def _maybe_generate_turn_summary(
        self, user_id: str, conv_id: str
    ) -> None:
        """条件触发回合摘要（Level A 压缩）。

        触发条件：消息数达到 TURN_SUMMARY_AT（默认 8）。
        闲置超时触发暂缓实施。
        """
        if not self._session_log:
            return

        messages = await self.get_short_term_messages(user_id, conv_id)
        threshold = int(os.getenv("TURN_SUMMARY_AT", "8"))

        if len(messages) < threshold:
            return

        msg_count = len(messages)
        if await self._session_log.has_turn_summary(user_id, conv_id, msg_count):
            return

        summary = self._generate_turn_summary(messages)
        try:
            await self._session_log.insert_turn_summary(
                user_id, conv_id,
                summary=summary,
                message_count=msg_count,
                source_message_range=f"0-{msg_count - 1}",
            )
            logger.debug(
                "回合摘要生成: user=%s conv=%s messages=%d",
                user_id, conv_id, msg_count,
            )
        except Exception as ex:
            logger.warning("回合摘要写入失败: %s", ex)

    @staticmethod
    def _extract_key_points_from_summary(summary: str, max_points: int = 5) -> List[str]:
        """从 LLM 生成的摘要文本中提取关键点（纯规则，不调 LLM）。

        策略：按句号/分号/换行分割，取包含关键动词的句子。
        """
        KEY_VERBS = [
            "决定", "发现", "需要", "缺少", "存在", "确认", "修改", "优化",
            "建议", "应该", "必须", "不能", "问题", "风险", "结论",
        ]
        sentences = re.split(r'[。；;\n]', summary)
        points = []
        for s in sentences:
            s = s.strip()
            if len(s) < 10:
                continue
            if any(v in s for v in KEY_VERBS):
                points.append(s[:120])
            if len(points) >= max_points:
                break
        return points

    async def _get_full_session_messages(self, user_id: str, conv_id: str) -> List[Dict]:
        """从 MySQL 权威日志读取全量会话消息（优先），Redis fallback。"""
        if self._session_log:
            try:
                rows = await self._session_log.get_messages(user_id, conv_id, limit=200)
                if rows:
                    return [dict(r) for r in rows]
            except Exception as ex:
                logger.warning("关系型权威日志读取全量消息失败，降级到 Redis: %s", ex)

        msgs = await self.get_short_term_messages(user_id, conv_id)
        return [
            {"role": m.role.value, "content": m.content, "metadata": m.metadata}
            for m in msgs
        ]

    async def archive_session_to_agent_memory(
        self,
        agent_memory_store: Any,
        user_id: str,
        conv_id: str,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> None:
        """将当前会话的关键结论归档到 Agent Memory（价值驱动 + 幂等）。

        Phase F (R-MDQ02): 4 层归档判断 ——
          第1层：规则过滤（trivial 会话跳过）
          第2层：幂等检查（已归档跳过）
          第3层：LLM 价值评分（低价值跳过）
          第4层：LLM 提取关键结论并写入 Agent Memory
        """
        # 0. 从 MySQL 权威日志读取全量消息
        messages = await self._get_full_session_messages(user_id, conv_id)

        # 第1层：规则过滤（零成本，不调 LLM）
        if self._is_trivial_session(messages):
            logger.debug("会话判定为 trivial，跳过归档: user=%s conv=%s", user_id, conv_id)
            await self._mark_archived_skipped(user_id, conv_id, "trivial")
            return

        # 第2层：幂等检查
        if await self._already_archived(user_id, conv_id):
            logger.debug("会话已归档，跳过: user=%s conv=%s", user_id, conv_id)
            return

        # 第3层：LLM 价值评分
        memory_score = await self._score_memory_value(messages)
        min_score = float(os.getenv("SESSION_ARCHIVE_MIN_SCORE", "0.3"))
        if memory_score < min_score:
            logger.debug(
                "会话记忆价值过低 (%.2f < %.2f)，跳过归档: user=%s conv=%s",
                memory_score, min_score, user_id, conv_id,
            )
            await self._mark_archived_skipped(
                user_id, conv_id, f"low_value({memory_score:.2f})"
            )
            return

        # 第4层：执行归档（LLM 提取关键结论）
        messages_text = "\n".join(
            f"{m.get('role', '?')}: {str(m.get('content', ''))}"
            for m in messages[-30:]
        )
        prompt = (
            "从以下对话中提取关键结论和发现（JSON 格式）。\n"
            f"对话:\n{messages_text}\n\n"
            '返回格式: {"findings": ["结论1", "结论2"], "risks": ["风险1"], "decisions": ["决策1"]}'
        )

        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=512, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("{"), raw.rfind("}") + 1
            if s >= 0 and e > s:
                data = json.loads(raw[s:e])
                for finding in data.get("findings", []):
                    agent_memory_store.add_record(
                        trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                        doc_id=doc_id, tenant_id=tenant_id,
                        agent_type="archiver", memory_type="session_archive",
                        source_type="auto_archive", content=finding,
                    )
                for decision in data.get("decisions", []):
                    agent_memory_store.add_record(
                        trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                        doc_id=doc_id, tenant_id=tenant_id,
                        agent_type="archiver", memory_type="decision_archive",
                        source_type="auto_archive", content=decision,
                    )
                for risk in data.get("risks", []):
                    agent_memory_store.add_record(
                        trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                        doc_id=doc_id, tenant_id=tenant_id,
                        agent_type="archiver", memory_type="risk_archive",
                        source_type="auto_archive", content=risk,
                    )
                await self._mark_archived_success(user_id, conv_id)
                logger.info(
                    "会话归档完成: user=%s conv=%s score=%.2f findings=%d decisions=%d risks=%d",
                    user_id, conv_id, memory_score,
                    len(data.get("findings", [])),
                    len(data.get("decisions", [])),
                    len(data.get("risks", [])),
                )
        except Exception as ex:
            logger.warning("会话归档失败: user=%s conv=%s error=%s", user_id, conv_id, ex)
            raise  # 让 ArchiveQueue 捕获并重试

    async def _compress(self, user_id: str, conv_id: str) -> None:
        """短期记忆压缩（委托给 CompactionPipeline Level B）。"""
        await self._pipeline.run_level_b(user_id, conv_id)

    def _maybe_optimize_history_summary_text(self, text: str) -> str:
        if not text or not headroom_history_enabled():
            return text
        result = ContextOptimizer().optimize_text(
            text,
            object_type="history",
            role="assistant",
            protect_recent=0,
            model=self._model,
            metadata={"scope": "memory_summary_input"},
        )
        if result.enabled:
            logger.info(
                "memory.headroom_optimization mode=%s used=%s saved_tokens=%s reason=%s duration_ms=%s",
                result.mode,
                result.used_compressed,
                result.saved_tokens,
                result.reason,
                result.duration_ms,
            )
        return result.optimized_text if result.used_compressed else text

    # ── 淘汰策略（Phase S3: R-S03）────────────────────────────────────────

    async def run_eviction_cycle(self) -> Dict[str, int]:
        """后台定时任务调用。不阻塞请求路径。

        执行顺序：
          1. TTL 过期清理（所有 collection）
          2. LRU 淘汰（按活跃用户分批执行）
          3. 物理清理（超过保留期的已淘汰记录）

        Returns:
            {'ttl': N, 'lru': N, 'cleanup': N}
        """
        ttl_result = await self._eviction.evict_by_ttl()
        ttl_total = sum(ttl_result.values())

        # 按活跃用户分批执行 LRU 淘汰
        lru_total = 0
        active_principals = self._get_active_principals()
        for tenant_id, user_id in active_principals:
            lru_result = await self._eviction.evict_by_lru(user_id, tenant_id=tenant_id)
            lru_total += sum(lru_result.values())

        cleanup_total = await self._eviction.cleanup_expired()

        if ttl_total or lru_total or cleanup_total:
            logger.info(
                "eviction_cycle ttl=%d lru=%d cleanup=%d",
                ttl_total, lru_total, cleanup_total,
            )
        return {"ttl": ttl_total, "lru": lru_total, "cleanup": cleanup_total}

    # ── Phase 2 (R-MI02): GDPR 统一删除入口 ──────────────────────────────

    async def delete_all_for_user(self, user_id: str, *,
                                   tenant_id: str = "default",
                                   hard: bool = False,
                                   audit_user: str = "") -> Dict[str, Any]:
        """协调删除用户的所有记忆（短期 + 长期 + 陈述性）。

        删除范围：
          - Redis 短期记忆 (stm:{user_id}:*)
          - MySQL session_log (按 user_id)
          - ChromaDB episodic + user_profile
          - AgentMemoryStore (agent_memory)
          - DeclarativeMemoryStore (偏好 + 事实)
        """
        clean_user = self._safe_text(user_id)
        result: Dict[str, Any] = {}

        # 1. Redis 短期记忆
        try:
            from memory.namespace import redis_pattern
            stm_pattern = redis_pattern(f"wm:{clean_user}:*")
            if hasattr(self._redis, 'scan_iter'):
                keys = list(self._redis.scan_iter(match=stm_pattern, count=100))
            elif hasattr(self._redis, 'keys'):
                keys = self._redis.keys(stm_pattern)
            else:
                keys = []
            for k in keys:
                self._redis.delete(k)
            result['stm_keys_deleted'] = len(keys)
            summary_keys = [k for k in keys if 'summary' in str(k).lower()]
            for k in summary_keys:
                self._redis.delete(k)
        except Exception as ex:
            logger.warning("GDPR delete stm failed: %s", ex)
            result['stm_keys_deleted'] = -1

        # 2. MySQL session_log
        if self._session_log:
            try:
                deleted = await self._session_log.delete_by_user_id(clean_user)
                result['session_log_deleted'] = deleted
            except Exception as ex:
                logger.warning("GDPR delete session_log failed: %s", ex)
                result['session_log_deleted'] = -1

        # 3. ChromaDB episodic + user_profile
        try:
            principal_where = {"$and": [
                {"tenant_id": self._safe_text(tenant_id or "default")},
                {"user_id": clean_user},
            ]}
            self._episodic.delete(where=principal_where)
            self._profile.delete(where=principal_where)
            result['chroma_episodic_profile_deleted'] = True
        except Exception as ex:
            logger.warning("GDPR delete chroma episodic failed: %s", ex)
            result['chroma_episodic_profile_deleted'] = False

        # 4. AgentMemoryStore
        if self._agent_memory_store:
            try:
                agent_result = self._agent_memory_store.delete_by_user_id(
                    clean_user, hard=hard, audit_user=audit_user,
                    tenant_id=tenant_id,
                )
                result['agent_memory'] = agent_result
            except Exception as ex:
                logger.warning("GDPR delete agent_memory failed: %s", ex)
                result['agent_memory'] = {'error': str(ex)}

        # 5. DeclarativeMemoryStore
        if self._declarative_store:
            try:
                decl_result = await self._declarative_store.delete_all_for_user(
                    clean_user, tenant_id=tenant_id
                )
                result['declarative'] = decl_result
            except Exception as ex:
                logger.warning("GDPR delete declarative failed: %s", ex)
                result['declarative'] = {'error': str(ex)}

        # 6. 审计日志
        logger.info(
            "GDPR_DELETE user_id=%s hard=%s audit_user=%s result=%s",
            clean_user, hard, audit_user, json.dumps(result, default=str),
        )
        return result

    def _get_active_user_ids(self) -> List[str]:
        """从 Redis key 模式中提取活跃用户列表。

        扫描 stm:{user_id}:* 有数据的用户。如果 Redis 不可用，
        降级为空列表（不影响主线，LRU 淘汰在下次 Redis 可用时执行）。
        """
        try:
            if not self._redis_available:
                return []
            keys = []
            if hasattr(self._redis, 'keys'):
                from memory.namespace import redis_pattern
                keys = self._redis.keys(redis_pattern("wm:*") )
            elif hasattr(self._redis, 'scan_iter'):
                from memory.namespace import redis_pattern
                keys = list(self._redis.scan_iter(match=redis_pattern("wm:*"), count=100))
            user_ids = set()
            for key in keys:
                parts = key.split(":")
                if len(parts) >= 3:
                    user_ids.add(parts[2])
            return list(user_ids)[:100]  # 单次最多处理 100 个用户
        except Exception as ex:
            logger.debug("get_active_user_ids failed (non-critical): %s", ex)
            return []

    def _get_active_principals(self) -> List[tuple[str, str]]:
        """Return tenant/user pairs for LRU without crossing tenant boundaries."""
        principals = {("default", user_id) for user_id in self._get_active_user_ids()}
        try:
            data = self._episodic.get()
            for metadata in (data or {}).get("metadatas") or []:
                if not isinstance(metadata, dict):
                    continue
                user_id = self._safe_text(metadata.get("user_id"))
                if not user_id:
                    continue
                principals.add((
                    self._safe_text(metadata.get("tenant_id") or "default"),
                    user_id,
                ))
        except Exception:
            pass
        return sorted(principals)

    # Phase S6 (R-S06): _mt_enabled() 已移除，L1 实体提取无条件执行

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        """从环境变量读取整数配置，失败时返回默认值。"""
        try:
            return int(os.getenv(name, str(default)))
        except (ValueError, TypeError):
            return default

    def _update_entity_cache(self, user_id: str, conv_id: str, text: str) -> None:
        """L1 同步提取实体并更新缓存（add_message 中调用）。

        Phase S6 (R-S06): 无条件执行，L1 规则提取开销极低，无需开关。
        """
        from core.entity_extractor import extract_entities_l1
        entities = extract_entities_l1(text)
        cache = self._entity_cache.setdefault(conv_id, {})

        for rec in entities:
            if rec.name in cache:
                cache[rec.name].last_referenced_at = rec.last_referenced_at
                cache[rec.name].occurrence_count += 1
                for alias in rec.aliases:
                    if alias not in cache[rec.name].aliases:
                        cache[rec.name].aliases.append(alias)
            else:
                if len(cache) >= self._env_int("ENTITY_CACHE_MAX_SIZE", 50):
                    self._evict_lru_entity(conv_id)
                cache[rec.name] = rec
            # 推入引用栈（为 A2 指代消解预置）
            self._push_reference(conv_id, rec.name)

        logger.debug(
            "entity_cache_update conv=%s added=%d total=%d",
            conv_id, len(entities), len(cache),
        )

    def resolve_entity(self, conv_id: str, mention: str) -> Optional[Any]:
        """O(1) 查找实体（先精确匹配 name，再匹配 aliases）。"""
        cache = self._entity_cache.get(conv_id, {})
        if mention in cache:
            return cache[mention]
        for rec in cache.values():
            if mention in getattr(rec, 'aliases', []):
                return rec
        return None

    def _push_reference(self, conv_id: str, entity_name: str) -> None:
        """将实体推入引用栈（R-MT04 依赖）。"""
        stack = self._reference_stack.setdefault(conv_id, [])
        max_depth = self._env_int("REFERENCE_STACK_MAX_DEPTH", 10)
        if entity_name in stack:
            stack.remove(entity_name)
        stack.append(entity_name)
        if len(stack) > max_depth:
            stack.pop(0)

    def _evict_lru_entity(self, conv_id: str) -> None:
        """淘汰最久未引用的实体。"""
        cache = self._entity_cache.get(conv_id, {})
        if not cache:
            return
        lru = min(cache.values(), key=lambda r: getattr(r, 'last_referenced_at', 0.0))
        cache.pop(lru.name, None)

    # ── 多轮记忆增强：话题切换检测（R-MT01）───────────────────────────────

    def _get_embedding_fn(self):
        """惰性获取 embedding function，复用现有工厂。"""
        if self._embedding_fn is None:
            from core.embedding_factory import create_embedding_function
            self._embedding_fn = create_embedding_function()
        return self._embedding_fn

    def _compute_embedding(self, text: str) -> List[float]:
        """计算单条文本的 embedding 向量。延迟目标 < 10ms。"""
        ef = self._get_embedding_fn()
        if ef is None:
            return []
        try:
            result = ef([text])
            if isinstance(result, list) and len(result) > 0:
                vec = result[0]
                if hasattr(vec, 'tolist'):
                    return vec.tolist()
                return list(vec) if isinstance(vec, (list, tuple)) else []
        except Exception as ex:
            logger.warning("topic_embedding_compute_failed reason=%s", ex)
        return []

    @staticmethod
    def _cosine_similarity(a: List[float], b: List[float]) -> float:
        """纯 Python 余弦相似度（不依赖 numpy）。"""
        if not a or not b or len(a) != len(b):
            return 1.0
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = sum(x * x for x in a) ** 0.5
        norm_b = sum(x * x for x in b) ** 0.5
        if norm_a == 0.0 or norm_b == 0.0:
            return 1.0
        return dot / (norm_a * norm_b)

    def _detect_topic_switch(self, conv_id: str, text: str) -> bool:
        """检测话题是否切换。首次调用返回 False。

        检测策略（两级，短路求值）：
          1. 硬匹配：显式切换信号 → 直接返回 True
          2. 软匹配：embedding 余弦相似度 < 阈值 → 返回 True
        """
        if os.getenv("TOPIC_SWITCH_ENABLED", "1") in ("0", "false", "no"):
            return False

        # 级别 1：显式话题切换信号
        for pattern in _EXPLICIT_SWITCH_PATTERNS:
            if pattern.search(text):
                logger.info(
                    "topic_switch_explicit conv=%s pattern=%s",
                    conv_id, pattern.pattern,
                )
                return True

        # 级别 2：embedding 余弦相似度
        current_topic = self._topic_embedding.get(conv_id)
        if current_topic is None:
            new_vec = self._compute_embedding(text)
            if new_vec:
                self._topic_embedding[conv_id] = new_vec
            return False

        new_vec = self._compute_embedding(text)
        if not new_vec:
            return False

        similarity = self._cosine_similarity(current_topic, new_vec)
        threshold = float(os.getenv("TOPIC_SIMILARITY_THRESHOLD", "0.5"))

        if similarity < threshold:
            logger.info(
                "topic_switch_detected conv=%s similarity=%.4f threshold=%.2f",
                conv_id, similarity, threshold,
            )
            return True

        self._topic_embedding[conv_id] = new_vec
        return False

    async def _handle_topic_switch(
        self, user_id: str, conv_id: str, current_text: str
    ) -> None:
        """话题切换时：归档旧意图 + 清空实体缓存 + 重建 topic embedding。"""
        # 1. 主动压缩归档旧意图
        try:
            await self._compress(user_id, conv_id)
        except Exception as ex:
            logger.warning("topic_switch_compress_failed reason=%s", ex)

        # 2. 清空实体缓存和引用栈
        self._entity_cache.pop(conv_id, None)
        self._reference_stack.pop(conv_id, None)

        # 3. 用当前消息 embedding 立即建立新 topic
        new_vec = self._compute_embedding(current_text)
        if new_vec:
            self._topic_embedding[conv_id] = new_vec
        else:
            self._topic_embedding.pop(conv_id, None)

        logger.info("topic_switch_handled conv=%s user=%s", conv_id, user_id)

    # ── 内部辅助 ──────────────────────────────────────────────────────────────

    async def get_short_term_messages(self, user_id: str, conv_id: str) -> List[Message]:
        key  = self._stm_key(user_id, conv_id)
        raws = self._redis.lrange(key, 0, self.SHORT_TERM_MAX - 1)
        msgs = []
        for raw in reversed(raws):  # Redis lpush 最新在前，reversed 还原时序
            d = json.loads(raw)
            msgs.append(Message(
                role=MsgRole(d["role"]),
                content=d["content"],
                timestamp=datetime.fromisoformat(d["ts"]),
                metadata=d.get("metadata", {}),
            ))
        return msgs

    # ── 短期记忆恢复链路（Phase D: Redis→MySQL→ChromaDB 三级 fallback）────

    async def _get_short_term_with_fallback(
        self, user_id: str, conv_id: str, *, tenant_id: str = "default"
    ) -> List[Message]:
        """短期记忆三级恢复：Redis → MySQL → ChromaDB episodic。"""
        # Level 1: Redis 热缓存
        msgs = await self.get_short_term_messages(user_id, conv_id)
        if msgs:
            return msgs

        # Level 2: MySQL 权威存储
        if self._session_log:
            try:
                rows = await self._session_log.get_messages(
                    user_id, conv_id, limit=self.SHORT_TERM_MAX
                )
                if rows:
                    msgs = [
                        Message(
                            role=MsgRole(r["role"]),
                            content=r["content"],
                            timestamp=datetime.fromtimestamp(r.get("created_at", time.time())),
                        )
                        for r in rows
                    ]
                    await self._backfill_redis(user_id, conv_id, msgs)
                    logger.info(
                        "短期记忆从 MySQL 恢复: user=%s conv=%s count=%d",
                        user_id, conv_id, len(msgs),
                    )
                    return msgs
            except Exception as ex:
                logger.warning("MySQL 恢复短期记忆失败: %s", ex)

        # Level 3: ChromaDB episodic（同 conv_id 摘要级别兜底）
        try:
            episodic = await self._get_episodic_by_conv_id(
                user_id, conv_id, tenant_id=tenant_id
            )
            if episodic:
                logger.info(
                    "短期记忆从 ChromaDB episodic 恢复（摘要级别）: user=%s conv=%s",
                    user_id, conv_id,
                )
        except Exception:
            pass

        return []

    async def _backfill_redis(
        self, user_id: str, conv_id: str, msgs: List[Message]
    ) -> None:
        """将关系型权威日志恢复的消息回填到 Redis 热缓存。"""
        try:
            key = self._stm_key(user_id, conv_id)
            self._redis.delete(key)
            for m in reversed(msgs):
                self._redis.lpush(key, json.dumps({
                    "role": m.role.value,
                    "content": m.content,
                    "ts": m.timestamp.isoformat(),
                    "metadata": m.metadata,
                }))
            self._redis.expire(key, 86400)
        except Exception as ex:
            logger.warning("短期记忆回填 Redis 失败: %s", ex)

    async def _get_episodic_by_conv_id(
        self, user_id: str, conv_id: str, *, tenant_id: str = "default"
    ) -> List[str]:
        """绕过语义检索，直接按 conv_id 查询 ChromaDB episodic。"""
        try:
            results = self._episodic.get(
                where={"$and": [
                    {"tenant_id": self._safe_text(tenant_id or "default")},
                    {"user_id": user_id},
                    {"conv_id": conv_id},
                ]},
                limit=5,
            )
            docs = results.get("documents", []) if results else []
            metas = results.get("metadatas", []) if results else []
            return [
                self._safe_text(document)
                for index, document in enumerate(docs)
                if isinstance(document, str)
                and document.strip()
                and is_active(
                    metas[index] if index < len(metas) else {},
                    importance_threshold=self.config.importance_threshold,
                )
            ]
        except Exception as ex:
            logger.warning("episodic_by_conv_id 查询失败: %s", ex)
            return []

    # ── 情景记忆检索 ────────────────────────────────────────────────────────

    async def _search_episodic(
        self,
        user_id: str,
        query: str,
        *,
        conv_id: Optional[str] = None,
        doc_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> List[str]:
        """语义检索情景记忆。ChromaDB 内置 embedding，不依赖外部 API。"""
        query_text = self._safe_text(query).strip()
        if not query_text:
            return []
        try:
            clean_tenant = self._safe_text(tenant_id or "default")
            filters: List[Dict[str, Any]] = [
                {"tenant_id": clean_tenant},
                {"user_id": self._safe_text(user_id)},
            ]
            if conv_id:
                filters.append({"conv_id": self._safe_text(conv_id)})
            if doc_id:
                filters.append({"doc_id": self._safe_text(doc_id)})
            where = filters[0] if len(filters) == 1 else {"$and": filters}
            # 直接传 query_texts，ChromaDB 内置模型自动生成向量做匹配
            results = self._episodic.query(
                query_texts=[query_text],
                n_results=self.HISTORY_TOP_K,
                where=where,
            )
            result_ids = results.get("ids", [[]])[0] if results.get("ids") else []
            result_docs = results.get("documents", [[]])[0] if results.get("documents") else []
            result_metas = results.get("metadatas", [[]])[0] if results.get("metadatas") else []
            active_rows: List[tuple[str, str]] = []
            now = datetime.now().isoformat()
            for index, result_id in enumerate(result_ids):
                metadata = result_metas[index] if index < len(result_metas) else {}
                if str(metadata.get("tenant_id") or "default") != clean_tenant:
                    continue
                if str(metadata.get("user_id") or "") != self._safe_text(user_id):
                    continue
                if not is_active(
                    metadata,
                    now=now,
                    importance_threshold=self.config.importance_threshold,
                ):
                    continue
                document = result_docs[index] if index < len(result_docs) else ""
                active_rows.append((str(result_id), self._safe_text(document)))
                if len(active_rows) >= self.HISTORY_TOP_K:
                    break
            # 更新检索命中的记录的 last_retrieved_at（Phase S3: R-S03）
            hit_ids = [row_id for row_id, _ in active_rows]
            if hit_ids:
                try:
                    self._episodic.update(
                        ids=list(hit_ids),
                        metadatas=[{"last_retrieved_at": now}] * len(hit_ids),
                    )
                except Exception:
                    pass  # 更新失败不阻塞检索
            return [doc for _, doc in active_rows if doc.strip()]
        except Exception as ex:
            logger.warning(f"情景记忆检索失败: {ex}")
            return []

    async def _store_episodic(
        self,
        user_id: str,
        conv_id: str,
        summary: str,
        *,
        source_message_range: str = "",
        message_count: int = 0,
        doc_id: Optional[str] = None,
        key_points: Optional[List[str]] = None,
        entities: Optional[List[str]] = None,
        importance: float = 0.5,
        tenant_id: str = "default",
    ) -> None:
        """将压缩后的会话摘要以 EpisodicCard 格式存入 ChromaDB（Phase H: R-MDQ04）。

        documents 字段只存语义内容（summary + key_points），不含原文噪音。
        原文通过 source_message_range 从关系型权威日志按需回查。
        """
        try:
            card = EpisodicCard(
                user_id=self._safe_text(user_id),
                conv_id=self._safe_text(conv_id),
                summary=self._safe_text(summary),
                key_points=key_points or [],
                entities=entities or [],
                source_message_range=self._safe_text(source_message_range),
                message_count=message_count,
                importance=importance,
                doc_id=self._safe_text(doc_id or ""),
                tenant_id=self._safe_text(tenant_id or "default"),
            )

            memory_id = hashlib.md5(
                f"{card.user_id}{card.conv_id}{time.time()}".encode()
            ).hexdigest()

            self._episodic.add(
                ids=[memory_id],
                documents=[card.to_document_text()],
                metadatas=[card.to_metadata()],
            )
            logger.debug(
                "EpisodicCard 写入: user=%s conv=%s range=%s points=%d",
                card.user_id, card.conv_id, source_message_range,
                len(card.key_points),
            )
        except Exception as ex:
            logger.warning(f"存储情景记忆失败: {ex}")

    async def _get_profile(self, user_id: str, *, tenant_id: str = "default") -> Dict[str, Any]:
        """获取用户画像（取最新一条）。"""
        try:
            results = self._profile.get(where={"$and": [
                {"tenant_id": self._safe_text(tenant_id or "default")},
                {"user_id": user_id},
            ]}, limit=5)
            docs = results.get("documents") or []
            metas = results.get("metadatas") or []
            for index, document in enumerate(docs):
                metadata = metas[index] if index < len(metas) else {}
                if is_active(
                    metadata,
                    importance_threshold=self.config.importance_threshold,
                ):
                    return json.loads(document)
        except Exception:
            pass
        return {}

    @staticmethod
    def _stm_key(user_id: str, conv_id: str) -> str:
        from memory.namespace import redis_key
        return redis_key(f"wm:{user_id}:{conv_id}")

    @staticmethod
    def _summary_key(user_id: str, conv_id: str) -> str:
        from memory.namespace import redis_key
        return redis_key(f"summary:{user_id}:{conv_id}")

    @staticmethod
    def _safe_text(value: Any) -> str:
        """转成 ChromaDB 可接受的普通 UTF-8 字符串。"""
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")

    @staticmethod
    def _history_requested(query: str) -> bool:
        lower = (query or "").lower()
        keywords = (
            "之前", "刚才", "上次", "历史", "前面", "先前", "上一轮",
            "previous", "history", "last time", "earlier",
        )
        return any(keyword in lower for keyword in keywords)

    @classmethod
    def _safe_metadata_value(cls, value: Any) -> Any:
        """递归清洗 metadata，避免 Redis/ChromaDB 后续读写遇到非法 UTF-8。"""
        if isinstance(value, str):
            return cls._safe_text(value)
        if isinstance(value, dict):
            return {cls._safe_text(k): cls._safe_metadata_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [cls._safe_metadata_value(v) for v in value]
        return value
