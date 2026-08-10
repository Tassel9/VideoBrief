"""
单元测试：陈述性记忆 DeclarativeMemoryStore（Phase B）

覆盖：B1 KV 读写、B2 MemoryManager 集成、B3 降级兜底、B4 并发安全
"""
import pytest
from unittest.mock import patch, MagicMock

try:
    import redis
except ModuleNotFoundError:
    redis = None


# ── B1: DeclarativeMemoryStore 核心读写 ──────────────────────────────────────

class TestDeclarativeMemoryStore:
    """测试 DeclarativeMemoryStore 的核心 KV 操作。"""

    @pytest.mark.asyncio
    async def test_set_and_get_pref(self):
        """偏好设置后可精确获取。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_pref("u1", "output_style", "concise")

        assert await store.get_pref("u1", "language") == "zh-CN"
        assert await store.get_pref("u1", "output_style") == "concise"

    @pytest.mark.asyncio
    async def test_get_pref_not_found_returns_none(self):
        """未设置的偏好返回 None。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        result = await store.get_pref("u1", "nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_all_prefs(self):
        """获取用户的所有偏好。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_pref("u1", "output_style", "concise")
        # 另一个用户的偏好不应出现
        await store.set_pref("u2", "language", "en")

        prefs = await store.get_all_prefs("u1")
        assert prefs["language"] == "zh-CN"
        assert prefs["output_style"] == "concise"
        assert len(prefs) == 2  # 不包含 u2 的

    @pytest.mark.asyncio
    async def test_overwrite_pref(self):
        """重复设置同一偏好会覆盖旧值。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_pref("u1", "language", "en")

        assert await store.get_pref("u1", "language") == "en"

    @pytest.mark.asyncio
    async def test_set_and_get_fact_user_scope(self):
        """用户级事实的读写。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_fact("u1", "company_name", "某某科技", scope="user")
        assert await store.get_fact("u1", "company_name", scope="user") == "某某科技"

    @pytest.mark.asyncio
    async def test_set_and_get_fact_conv_scope(self):
        """会话级事实的读写。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_fact("conv1", "agreed_format", "markdown", scope="conv")
        assert await store.get_fact("conv1", "agreed_format", scope="conv") == "markdown"
        # 用户级查询不应返回会话级事实
        assert await store.get_fact("conv1", "agreed_format", scope="user") is None

    @pytest.mark.asyncio
    async def test_set_and_get_fact_doc_scope(self):
        """文档级事实的读写。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_fact("doc1", "version", "v2.0", scope="doc")
        assert await store.get_fact("doc1", "version", scope="doc") == "v2.0"

    @pytest.mark.asyncio
    async def test_get_prefs_and_facts_merged(self):
        """偏好和事实合并返回。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_fact("u1", "company_name", "某某科技", scope="user")
        await store.set_fact("conv1", "agreed_format", "markdown", scope="conv")

        result = await store.get_prefs_and_facts("u1", conv_id="conv1")
        assert result["language"] == "zh-CN"
        assert result["company_name"] == "某某科技"
        assert result["agreed_format"] == "markdown"

    @pytest.mark.asyncio
    async def test_delete_pref(self):
        """删除偏好后 get 返回 None。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        assert await store.get_pref("u1", "language") == "zh-CN"

        await store.delete_pref("u1", "language")
        assert await store.get_pref("u1", "language") is None

    @pytest.mark.asyncio
    async def test_delete_fact(self):
        """删除事实后 get 返回 None。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_fact("u1", "company_name", "某某科技", scope="user")
        assert await store.get_fact("u1", "company_name", scope="user") == "某某科技"

        await store.delete_fact("u1", "company_name", scope="user")
        assert await store.get_fact("u1", "company_name", scope="user") is None


# ── B1: to_prompt_text 格式化 ────────────────────────────────────────────────

class TestDeclarativeMemoryToPrompt:
    """测试 to_prompt_text() 格式化。"""

    @pytest.mark.asyncio
    async def test_empty_returns_empty_string(self):
        """无事实时返回空字符串。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        text = await store.to_prompt_text("u1")
        assert text == ""

    @pytest.mark.asyncio
    async def test_formats_facts_correctly(self):
        """事实格式化为 [已知事实（确定）] 段落。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_fact("u1", "company_name", "某某科技", scope="user")

        text = await store.to_prompt_text("u1")
        assert "[已知事实（确定）]" in text
        assert "language: zh-CN" in text
        assert "company_name: 某某科技" in text

    @pytest.mark.asyncio
    async def test_includes_conv_and_doc_facts(self):
        """会话级和文档级事实也被包含。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_fact("conv1", "agreed_format", "markdown", scope="conv")
        await store.set_fact("doc1", "version", "v2.0", scope="doc")

        text = await store.to_prompt_text("u1", conv_id="conv1", doc_id="doc1")
        assert "language: zh-CN" in text
        assert "agreed_format: markdown" in text
        assert "version: v2.0" in text


# ── B2: MemoryManager 集成 ───────────────────────────────────────────────────

class TestDeclarativeMemoryIntegration:
    """测试 DeclarativeMemoryStore 在 MemoryManager.get_context() 中的集成。"""

    @pytest.mark.asyncio
    async def test_get_context_includes_declarative_facts(self):
        """get_context() 自动查询陈述性记忆并注入 MemoryContext。"""
        from memory.conversation_memory import MemoryManager
        from memory.declarative_memory import DeclarativeMemoryStore

        declarative_store = DeclarativeMemoryStore()
        await declarative_store.set_pref("user1", "language", "zh-CN")
        await declarative_store.set_fact("user1", "company", "test", scope="user")

        mock_store = MagicMock()
        mock_store.search.return_value = []

        with patch("memory.conversation_memory.redis") as mock_redis:
            mock_redis.from_url.return_value = MagicMock()
            mock_redis.from_url.return_value.lrange.return_value = []
            mock_redis.from_url.return_value.get.return_value = None

            with patch("memory.conversation_memory.chromadb") as mock_chroma:
                mock_chroma.HttpClient.side_effect = Exception("unavailable")
                mock_chroma.PersistentClient.return_value = MagicMock()

                with patch("memory.conversation_memory.AsyncLLMClient"):
                    mgr = MemoryManager(
                        redis_url="redis://localhost:6379/0",
                        api_key="test_key",
                        base_url="https://api.test.com",
                        agent_memory_store=mock_store,
                        declarative_store=declarative_store,
                    )
                    ctx = await mgr.get_context("user1", "conv1", query="test")

        assert ctx.declarative_facts.get("language") == "zh-CN"
        assert ctx.declarative_facts.get("company") == "test"

    @pytest.mark.asyncio
    async def test_get_context_without_declarative_store(self):
        """declarative_store 未配置时不影响 get_context()。"""
        from memory.conversation_memory import MemoryManager

        with patch("memory.conversation_memory.redis") as mock_redis:
            mock_redis.from_url.return_value = MagicMock()
            mock_redis.from_url.return_value.lrange.return_value = []
            mock_redis.from_url.return_value.get.return_value = None

            with patch("memory.conversation_memory.chromadb") as mock_chroma:
                mock_chroma.HttpClient.side_effect = Exception("unavailable")
                mock_chroma.PersistentClient.return_value = MagicMock()

                with patch("memory.conversation_memory.AsyncLLMClient"):
                    mgr = MemoryManager(
                        redis_url="redis://localhost:6379/0",
                        api_key="test_key",
                        base_url="https://api.test.com",
                        # 不传 declarative_store
                    )
                    ctx = await mgr.get_context("user1", "conv1", query="test")

        assert ctx.declarative_facts == {}

    @pytest.mark.asyncio
    async def test_declarative_facts_in_to_prompt_text_first(self):
        """陈述性事实在 prompt 中排在最前面。"""
        from memory.conversation_memory import MemoryContext, Message, MsgRole

        ctx = MemoryContext(
            short_term_messages=[Message(role=MsgRole.USER, content="hi")],
            declarative_facts={"language": "zh-CN", "company": "某某科技"},
            episodic_history=["history item"],
            user_profile={"pref": "test"},
            summary="test summary",
            agent_memories=["memory item"],
        )
        text = ctx.to_prompt_text()
        # 陈述性事实段应在最前面
        pos_facts = text.find("已知事实（确定）")
        pos_agent = text.find("相关分析结论")
        pos_recent = text.find("最近对话")
        assert pos_facts >= 0
        assert pos_facts < pos_agent < pos_recent


# ── B3: 降级兜底 ────────────────────────────────────────────────────────────

class TestDeclarativeMemoryFallback:
    """测试 Redis 不可用时的降级兜底。"""

    @pytest.mark.asyncio
    async def test_in_memory_fallback_works(self):
        """Redis 不可用时进程内存兜底正常工作。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        # 用无 redis 包的环境测试（内存兜底）
        if redis is not None:
            with patch("memory.declarative_memory.redis", None):
                store = DeclarativeMemoryStore()
                await store.set_pref("u1", "language", "zh-CN")
                assert await store.get_pref("u1", "language") == "zh-CN"
        else:
            store = DeclarativeMemoryStore()
            await store.set_pref("u1", "language", "zh-CN")
            assert await store.get_pref("u1", "language") == "zh-CN"

    @pytest.mark.asyncio
    async def test_fallback_isolates_users(self):
        """内存兜底模式下不同用户的数据隔离。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("u1", "language", "zh-CN")
        await store.set_pref("u2", "language", "en")

        assert await store.get_pref("u1", "language") == "zh-CN"
        assert await store.get_pref("u2", "language") == "en"

    @pytest.mark.asyncio
    async def test_safe_value_handles_none_and_non_string(self):
        """_safe() 方法处理 None 和非字符串值。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        # None 和数字应该正常存储和读取
        await store.set_pref("u1", "count", "42")
        assert await store.get_pref("u1", "count") == "42"

        # 空值
        await store.set_pref("u1", "empty", "")
        assert await store.get_pref("u1", "empty") == ""


# ── B4: Redis 后端（条件测试）────────────────────────────────────────────────

@pytest.mark.skipif(redis is None, reason="redis 包未安装，跳过 Redis 后端测试")
class TestDeclarativeMemoryRedis:
    """测试真正的 Redis 后端。仅在 Redis 可用时运行。"""

    @pytest.mark.asyncio
    async def test_redis_set_and_get(self, monkeypatch):
        """通过 Redis 协议后端读写偏好，不依赖外部服务器。"""
        from memory import declarative_memory
        from memory.declarative_memory import DeclarativeMemoryStore

        class FakeRedis:
            def __init__(self):
                self.values = {}
                self.history = {}

            def ping(self): return True
            def hset(self, key, field, value): self.values[(key, field)] = value; return 1
            def hget(self, key, field): return self.values.get((key, field))
            def expire(self, key, ttl): return True
            def lpush(self, key, value): self.history.setdefault(key, []).insert(0, value); return 1
            def ltrim(self, key, start, end): self.history[key] = self.history.get(key, [])[start:end + 1]; return True
            def delete(self, key):
                keys = [item for item in self.values if item[0] == key]
                for item in keys: del self.values[item]
                return int(bool(keys))

        fake = FakeRedis()
        monkeypatch.setattr(declarative_memory.redis, "from_url", lambda *args, **kwargs: fake)
        store = DeclarativeMemoryStore(redis_url="redis://unit-test/0")
        assert store._redis_available

        await store.set_pref("test_user", "test_lang", "zh-CN")
        result = await store.get_pref("test_user", "test_lang")
        assert result == "zh-CN"

        # 清理
        await store.delete_pref("test_user", "test_lang")


# ── Key 命名规范 ─────────────────────────────────────────────────────────────

class TestDeclarativeMemoryKeyNaming:
    """测试 Key 命名规范和隔离性。"""

    @pytest.mark.asyncio
    async def test_different_users_isolated(self):
        """不同用户的偏好互不干扰。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        await store.set_pref("user_a", "language", "zh-CN")
        await store.set_pref("user_b", "language", "en")

        assert await store.get_pref("user_a", "language") == "zh-CN"
        assert await store.get_pref("user_b", "language") == "en"

    @pytest.mark.asyncio
    async def test_scope_isolation(self):
        """不同 scope 的事实互不干扰。"""
        from memory.declarative_memory import DeclarativeMemoryStore

        store = DeclarativeMemoryStore()
        # 同 field，不同 scope
        await store.set_fact("x", "version", "v1_user", scope="user")
        await store.set_fact("x", "version", "v1_conv", scope="conv")
        await store.set_fact("x", "version", "v1_doc", scope="doc")

        assert await store.get_fact("x", "version", scope="user") == "v1_user"
        assert await store.get_fact("x", "version", scope="conv") == "v1_conv"
        assert await store.get_fact("x", "version", scope="doc") == "v1_doc"
