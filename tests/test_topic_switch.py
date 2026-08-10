"""测试 topic_switch — 余弦相似度 + 显式信号 + 降级"""
import pytest
from memory.conversation_memory import MemoryManager, _EXPLICIT_SWITCH_PATTERNS


class TestTopicSwitch:
    """话题切换检测单元测试。"""

    def test_cosine_similarity_identical(self):
        a = [1.0, 0.0, 0.0]
        b = [1.0, 0.0, 0.0]
        assert MemoryManager._cosine_similarity(a, b) == pytest.approx(1.0, abs=0.001)

    def test_cosine_similarity_orthogonal(self):
        a = [1.0, 0.0]
        b = [0.0, 1.0]
        assert MemoryManager._cosine_similarity(a, b) == pytest.approx(0.0, abs=0.001)

    def test_cosine_similarity_opposite(self):
        a = [1.0, 0.0]
        b = [-1.0, 0.0]
        assert MemoryManager._cosine_similarity(a, b) == pytest.approx(-1.0, abs=0.001)

    def test_cosine_similarity_empty_lists(self):
        """空列表返回 1.0（降级为未切换）。"""
        assert MemoryManager._cosine_similarity([], []) == 1.0

    def test_cosine_similarity_different_lengths(self):
        """不同长度返回 1.0（降级为未切换）。"""
        assert MemoryManager._cosine_similarity([1.0], [1.0, 2.0]) == 1.0

    def test_cosine_similarity_zero_norm(self):
        """零向量返回 1.0（降级为未切换）。"""
        assert MemoryManager._cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 1.0

    def test_cosine_similarity_partial(self):
        a = [3.0, 4.0]
        b = [3.0, 0.0]
        # cos = 3/5 = 0.6
        assert MemoryManager._cosine_similarity(a, b) == pytest.approx(0.6, abs=0.001)

    def test_explicit_switch_pattern_huan_ge_hua_ti(self):
        text = "好，换个话题，帮我写周报"
        assert any(p.search(text) for p in _EXPLICIT_SWITCH_PATTERNS)

    def test_explicit_switch_pattern_bu_shuo_zhe_ge(self):
        text = "不说这个了，聊点别的"
        assert any(p.search(text) for p in _EXPLICIT_SWITCH_PATTERNS)

    def test_explicit_switch_pattern_xin_hua_ti(self):
        text = "新话题：我们来讨论项目进度"
        assert any(p.search(text) for p in _EXPLICIT_SWITCH_PATTERNS)

    def test_explicit_switch_no_match(self):
        """普通对话不应匹配。"""
        text = "帮我分析 ZD-2024-003 的第三章"
        assert not any(p.search(text) for p in _EXPLICIT_SWITCH_PATTERNS)

    def test_explicit_switch_huan_ge_wen_ti(self):
        text = "换个问题，这个不太对"
        assert any(p.search(text) for p in _EXPLICIT_SWITCH_PATTERNS)

    def test_mt_enabled_default(self, monkeypatch):
        """默认 MULTI_TURN_MEMORY_ENABLED 未设置时视为启用。"""
        monkeypatch.delenv("MULTI_TURN_MEMORY_ENABLED", raising=False)
        # 构造最小实例测试 _mt_enabled
        mgr = MemoryManager.__new__(MemoryManager)
        assert mgr._mt_enabled() is True

    def test_mt_disabled_by_env(self, monkeypatch):
        monkeypatch.setenv("MULTI_TURN_MEMORY_ENABLED", "0")
        mgr = MemoryManager.__new__(MemoryManager)
        assert mgr._mt_enabled() is False

    def test_env_int_default(self):
        import os as _os
        _os.environ.pop("_NONEXISTENT_ENV_VAR_", None)
        val = MemoryManager._env_int("_NONEXISTENT_ENV_VAR_", 42)
        assert val == 42
