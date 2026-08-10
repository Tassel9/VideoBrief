"""R-KCR03: 冲突检测器单元测试。"""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from mcp.conflict_detector import (
    ConflictDetector,
    CONFLICT_NUMBER,
    CONFLICT_CONCLUSION,
    CONFLICT_SCOPE,
    CONFLICT_DEFINITION,
)


def _chunk(text, doc_id="doc-1", title="Test", source_authority="unknown", doc_date="2025-01-01", chunk_index=0):
    return {
        "content": text,
        "text": text,
        "doc_id": doc_id,
        "title": title,
        "metadata": {
            "doc_id": doc_id,
            "title": title,
            "source_authority": source_authority,
            "doc_date": doc_date,
            "chunk_index": chunk_index,
        },
        "source_authority": source_authority,
        "doc_date": doc_date,
    }


class TestConflictDetectorLayer1(unittest.TestCase):
    """Layer 1 规则层测试。"""

    def setUp(self):
        self.detector = ConflictDetector(client=None)

    def _run(self, chunks, query=""):
        return asyncio.run(self.detector.detect(chunks, query))

    # ── 数字矛盾 ──────────────────────────────────────────────────────

    def test_number_conflict_same_subject_different_value(self):
        chunks = [
            _chunk("项目预算为 50,000 元", doc_id="a"),
            _chunk("项目预算为 65,000 元", doc_id="b"),
            _chunk("其他内容", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["type"], CONFLICT_NUMBER)
        self.assertEqual(conflicts[0]["field"], "预算")

    def test_number_conflict_same_value_no_conflict(self):
        chunks = [
            _chunk("项目预算为 50,000 元", doc_id="a"),
            _chunk("项目预算为 50,000 元", doc_id="b"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        # 同值不冲突
        number_conflicts = [c for c in conflicts if c["type"] == CONFLICT_NUMBER]
        self.assertEqual(len(number_conflicts), 0)

    def test_number_conflict_different_modifier_no_conflict(self):
        # 不同修饰词不冲突：一个说"不超过"，一个说"至少"——不是同一个约束
        chunks = [
            _chunk("项目预算不得超过 50,000 元", doc_id="a"),
            _chunk("项目预算至少需要 65,000 元", doc_id="b"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        # modifier 不同（不超过 vs 至少），不视为冲突
        number_conflicts = [c for c in conflicts if c["type"] == CONFLICT_NUMBER]
        self.assertEqual(len(number_conflicts), 0)

    # ── 结论冲突 ──────────────────────────────────────────────────────

    def test_conclusion_conflict(self):
        chunks = [
            _chunk("该技术方案可行，建议采纳实施", doc_id="a"),
            _chunk("该技术方案不可行，不建议继续推进", doc_id="b"),
            _chunk("其他内容", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        conclusion_conflicts = [c for c in conflicts if c["type"] == CONFLICT_CONCLUSION]
        self.assertGreaterEqual(len(conclusion_conflicts), 1)

    def test_conclusion_same_opinion_no_conflict(self):
        chunks = [
            _chunk("该方案可行，建议采纳", doc_id="a"),
            _chunk("该方案可行，推荐使用", doc_id="b"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        conclusion_conflicts = [c for c in conflicts if c["type"] == CONFLICT_CONCLUSION]
        self.assertEqual(len(conclusion_conflicts), 0)

    # ── 范围不一致 ────────────────────────────────────────────────────

    def test_scope_conflict(self):
        chunks = [
            _chunk("支持 JSON、XML、YAML 格式", doc_id="a"),
            _chunk("支持 JSON、XML 格式", doc_id="b"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        scope_conflicts = [c for c in conflicts if c["type"] == CONFLICT_SCOPE]
        self.assertGreaterEqual(len(scope_conflicts), 1)

    # ── 边界条件 ──────────────────────────────────────────────────────

    def test_less_than_min_chunks_no_detection(self):
        chunks = [
            _chunk("预算 50,000", doc_id="a"),
            _chunk("预算 65,000", doc_id="b"),
        ]
        conflicts = self._run(chunks)
        self.assertEqual(len(conflicts), 0)

    def test_empty_chunks(self):
        conflicts = self._run([], "test")
        self.assertEqual(len(conflicts), 0)

    def test_disable_via_env(self):
        with patch.dict(os.environ, {"CONFLICT_DETECT_ENABLED": "false"}):
            # 环境变量由调用方检查，detector 本身仍可运行
            detector = ConflictDetector(client=None)
            chunks = [
                _chunk("预算 50,000", doc_id="a"),
                _chunk("预算 65,000", doc_id="b"),
                _chunk("其他", doc_id="c"),
            ]
            conflicts = asyncio.run(detector.detect(chunks))
            # detector 不受环境变量控制（开关在调用方）
            self.assertEqual(len(conflicts), 1)


class TestConflictDetectorLayer2(unittest.TestCase):
    """Layer 2 LLM 层测试（mock）。"""

    def setUp(self):
        self.mock_client = MagicMock()
        self.mock_client.messages = MagicMock()
        self.mock_client.messages.create = AsyncMock()
        self.detector = ConflictDetector(client=self.mock_client)

    def test_llm_layer_called_when_layer1_empty(self):
        self.mock_client.messages.create.return_value = MagicMock(
            content='[{"type": "术语定义冲突", "chunk_a": 1, "chunk_b": 2, '
                   '"description": "术语定义不一致"}]'
        )
        chunks = [
            _chunk("审核指人工审核流程", doc_id="a"),
            _chunk("审核指自动校验机制", doc_id="b"),
            _chunk("第三个无关文档片段", doc_id="c"),
        ]
        conflicts = asyncio.run(self.detector.detect(chunks))
        self.assertGreaterEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["type"], CONFLICT_DEFINITION)

    def test_llm_timeout_returns_empty(self):
        async def slow_response(*args, **kwargs):
            await asyncio.sleep(10)
            return MagicMock(content="[]")

        self.mock_client.messages.create = slow_response
        detector = ConflictDetector(client=self.mock_client, model="test")
        detector._timeout_s = 0.01  # 极短超时
        chunks = [_chunk("a", "a"), _chunk("b", "b"), _chunk("c", "c")]
        conflicts = asyncio.run(detector.detect(chunks))
        self.assertEqual(len(conflicts), 0)

    def test_llm_returns_invalid_json(self):
        self.mock_client.messages.create.return_value = MagicMock(
            content="这不是 JSON"
        )
        chunks = [_chunk("a", "a"), _chunk("b", "b"), _chunk("c", "c")]
        conflicts = asyncio.run(self.detector.detect(chunks))
        self.assertEqual(len(conflicts), 0)


class TestConflictReportStructure(unittest.TestCase):
    """冲突报告结构测试。"""

    def _run(self, chunks, query=""):
        detector = ConflictDetector(client=None)
        return asyncio.run(detector.detect(chunks, query))

    def test_conflict_report_has_required_fields(self):
        chunks = [
            _chunk("预算为 50,000", doc_id="a", source_authority="draft", doc_date="2024-01-01"),
            _chunk("预算为 65,000", doc_id="b", source_authority="official", doc_date="2025-06-01"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        self.assertGreaterEqual(len(conflicts), 1)
        c = conflicts[0]
        self.assertIn("type", c)
        self.assertIn("chunks", c)
        self.assertIn("description", c)
        self.assertIn("detection_method", c)
        self.assertEqual(len(c["chunks"]), 2)
        for ch in c["chunks"]:
            self.assertIn("chunk_id", ch)
            self.assertIn("doc_id", ch)
            self.assertIn("title", ch)
            self.assertIn("source_authority", ch)
            self.assertIn("doc_date", ch)
            self.assertIn("text_preview", ch)

    def test_detection_method_is_rule(self):
        chunks = [
            _chunk("预算为 50,000", doc_id="a"),
            _chunk("预算为 65,000", doc_id="b"),
            _chunk("其他", doc_id="c"),
        ]
        conflicts = self._run(chunks)
        for c in conflicts:
            self.assertEqual(c["detection_method"], "rule")


if __name__ == "__main__":
    unittest.main()
