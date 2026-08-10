"""测试 reference_resolver — 指代消解六种策略"""
import pytest
from core.reference_resolver import resolve_references, ResolvedRef


class TestReferenceResolver:
    """指代消解单元测试。"""

    def _make_cache(self, **entities):
        """Helper: 构造模拟 entity_cache，值为简单对象。"""
        cache = {}
        for name, data in entities.items():
            class _Rec:
                pass
            rec = _Rec()
            rec.name = name
            rec.type = data.get("type", "unknown")
            rec.last_referenced_at = data.get("last_referenced_at", 0.0)
            rec.aliases = data.get("aliases", [])
            rec.metadata = data.get("metadata", {})
            cache[name] = rec
        return cache

    def test_empty_cache_and_stack_returns_original(self):
        query, resolved = resolve_references("那个制度", {}, [])
        assert query == "那个制度"
        assert resolved == []

    def test_demonstrative_near_uses_stack_top(self):
        query, resolved = resolve_references(
            "这个的适用范围是什么",
            {},
            ["ZD-2024-003"],
        )
        assert "ZD-2024-003" in query
        assert resolved[0].mention == "这个"

    def test_demonstrative_far_uses_stack_minus2(self):
        query, resolved = resolve_references(
            "那个文档提到的",
            {},
            ["ZD-2024-001", "ZD-2024-003"],  # stack[-2] = ZD-2024-001
        )
        # "那个" → reference_stack[-2] = ZD-2024-001
        assert "ZD-2024-001" in query

    def test_categorized_ref_matches_by_type(self):
        cache = self._make_cache(
            **{"ZD-2024-003": {"type": "regulation_id", "last_referenced_at": 100.0}}
        )
        query, resolved = resolve_references("那个制度里的条款", cache, [])
        assert "ZD-2024-003 制度" in query
        assert resolved[0].source == "entity_cache"

    def test_pronoun_it_uses_stack_top(self):
        query, resolved = resolve_references(
            "它的截止日期是什么",
            {},
            ["ZD-2024-003"],
        )
        assert "ZD-2024-003" in query
        assert resolved[0].mention == "它"

    def test_former_latter_from_agent_reply(self):
        cache = self._make_cache(
            **{
                "ZD-2024-003": {"type": "regulation_id", "last_referenced_at": 200.0},
                "ZD-2024-002": {"type": "regulation_id", "last_referenced_at": 100.0},
            }
        )
        agent_reply = "ZD-2024-003 是正式版，ZD-2024-002 是旧版"
        query, resolved = resolve_references(
            "前者是正式版", cache, [], recent_agent_reply=agent_reply
        )
        assert "ZD-2024-003" in query

    def test_no_match_preserves_original(self):
        query, resolved = resolve_references(
            "这个的适用范围", {}, []  # empty cache, empty stack
        )
        assert query == "这个的适用范围"
        assert resolved == []

    def test_multiple_resolutions(self):
        cache = self._make_cache(
            **{"ZD-2024-003": {"type": "regulation_id", "last_referenced_at": 100.0}}
        )
        query, resolved = resolve_references(
            "这个和那个制度有什么区别",
            cache,
            ["ZD-2024-005"],
        )
        # "这个" → ZD-2024-005 (stack top), "那个制度" → ZD-2024-003 (entity_cache)
        assert "ZD-2024-005" in query
        assert "ZD-2024-003" in query
        assert len(resolved) >= 1
