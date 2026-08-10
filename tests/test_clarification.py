"""R-RF06: 追问功能单元测试。"""
import os
import unittest
from unittest.mock import patch

from core.intent_recognizer import (
    ClarificationNeed,
    IntentCategory,
    IntentRecognizer,
    IntentResult,
    UrgencyLevel,
)


class TestClarificationNeed(unittest.TestCase):
    """ClarificationNeed 数据结构测试。"""

    def test_default_no_clarification(self):
        c = ClarificationNeed()
        self.assertFalse(c.needed)
        self.assertEqual(c.reason, "")
        self.assertEqual(c.questions, [])
        self.assertEqual(c.missing_slots, [])

    def test_to_dict(self):
        c = ClarificationNeed(
            needed=True,
            reason="置信度过低",
            questions=["请再详细描述一下"],
            missing_slots=["document", "topic"],
        )
        d = c.to_dict()
        self.assertTrue(d["needed"])
        self.assertEqual(d["reason"], "置信度过低")
        self.assertEqual(len(d["questions"]), 1)
        self.assertEqual(d["missing_slots"], ["document", "topic"])

    def test_to_dict_default(self):
        c = ClarificationNeed()
        d = c.to_dict()
        self.assertFalse(d["needed"])
        self.assertEqual(d["reason"], "")
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["missing_slots"], [])


class TestIntentResultClarification(unittest.TestCase):
    """IntentResult 中包含 clarification 字段的测试。"""

    def test_default_clarification(self):
        result = IntentResult(
            intent=IntentCategory.QUERY,
            confidence=0.9,
            urgency=UrgencyLevel.LOW,
            entities={},
            reasoning="test",
            latency_ms=100.0,
        )
        self.assertIsNotNone(result.clarification)
        self.assertFalse(result.clarification.needed)

    def test_clarification_in_result(self):
        clar = ClarificationNeed(
            needed=True,
            reason="缺少关键信息",
            questions=["您想查询哪个文档？"],
            missing_slots=["document"],
        )
        result = IntentResult(
            intent=IntentCategory.QUERY,
            confidence=0.5,
            urgency=UrgencyLevel.LOW,
            entities={},
            reasoning="test",
            latency_ms=100.0,
            clarification=clar,
        )
        self.assertTrue(result.clarification.needed)
        self.assertEqual(result.clarification.missing_slots, ["document"])


class TestAssessClarification(unittest.TestCase):
    """_assess_clarification() 规则逻辑测试。"""

    def setUp(self):
        # 创建一个 IntentRecognizer 实例用于测试（不调 LLM）
        self.recognizer = IntentRecognizer(
            api_key="test_key",
            base_url="http://localhost",
            confidence_threshold=0.5,
        )

    def _assess(self, message, intent, confidence, entities=None, conflict=False, intent_scores=None):
        return self.recognizer._assess_clarification(
            message=message,
            intent=intent,
            confidence=confidence,
            entities=entities or {},
            conflict=conflict,
            intent_scores=intent_scores,
        )

    # ── 规则 1: 置信度过低 ───────────────────────────────────────────────

    def test_low_confidence_triggers_clarification(self):
        result = self._assess(
            "test", IntentCategory.QUERY, confidence=0.25,
        )
        self.assertTrue(result.needed)
        self.assertIn("置信度过低", result.reason)
        self.assertTrue(len(result.questions) > 0)

    def test_low_confidence_other_intent(self):
        result = self._assess(
            "um", IntentCategory.OTHER, confidence=0.2,
        )
        self.assertTrue(result.needed)
        self.assertIn("置信度过低", result.reason)

    def test_normal_confidence_no_clarification(self):
        result = self._assess(
            "请帮我总结一下ZD-2024-003制度的主要内容",
            IntentCategory.REQUEST,
            confidence=0.85,
            entities={"document": ["ZD-2024-003"]},
        )
        self.assertFalse(result.needed)

    # ── 规则 2: OTHER 意图 + 中等置信度 ──────────────────────────────────

    def test_other_intent_medium_confidence(self):
        result = self._assess(
            "呃...就是那个",
            IntentCategory.OTHER,
            confidence=0.45,
        )
        self.assertTrue(result.needed)
        self.assertIn("无法明确分类意图", result.reason)

    def test_other_intent_high_confidence_no_clarification(self):
        # OTHER + 高置信度意味着用户意图明确不是已有类别，不追问
        result = self._assess(
            "今天天气怎么样，适合出去旅游吗",
            IntentCategory.OTHER,
            confidence=0.8,  # 明确超出了文档处理范围
        )
        # 置信度 0.8 > 0.55，不会触发规则 2；长度足够不触发规则 4
        self.assertFalse(result.needed)

    # ── 规则 3: 多路投票冲突 ────────────────────────────────────────────

    def test_conflict_triggers_question(self):
        result = self._assess(
            "费用报销有哪些规定？",
            IntentCategory.QUERY,
            confidence=0.65,
            conflict=True,
            intent_scores={"llm": 0.65, "emb": 0.3, "pat": 0.1},
        )
        # Note: confidence 0.65 > 0.4, intent not OTHER, 但 conflict=True
        # 然而 missing_slots 可能也触发
        self.assertTrue(result.needed)

    # ── 规则 4: 消息过短 ─────────────────────────────────────────────────

    def test_short_message_triggers_clarification(self):
        result = self._assess(
            "怎么查",
            IntentCategory.QUERY,
            confidence=0.55,
        )
        self.assertTrue(result.needed)
        self.assertIn("过于简短", result.reason)

    def test_short_greeting_no_clarification(self):
        result = self._assess(
            "你好",
            IntentCategory.GREETING,
            confidence=0.9,
        )
        self.assertFalse(result.needed)

    # ── 规则 5: 关键实体槽位缺失 ─────────────────────────────────────────

    def test_query_missing_document_slot(self):
        result = self._assess(
            "这个制度怎么规定的？",
            IntentCategory.QUERY,
            confidence=0.7,
        )
        self.assertTrue(result.needed)
        self.assertIn("document", result.missing_slots)
        self.assertTrue(any("哪个文档" in q for q in result.questions))

    def test_review_missing_document_slot(self):
        result = self._assess(
            "帮我审校一下",
            IntentCategory.REVIEW,
            confidence=0.75,
        )
        self.assertTrue(result.needed)
        self.assertIn("document", result.missing_slots)

    def test_query_with_document_slot_no_clarification(self):
        result = self._assess(
            "ZD-2024-003 制度的适用范围是什么？",
            IntentCategory.QUERY,
            confidence=0.85,
            entities={"document": ["ZD-2024-003"], "topic": ["适用范围"]},
        )
        self.assertFalse(result.needed)

    def test_request_with_document_slot_no_clarification(self):
        result = self._assess(
            "帮我总结 ZD-2024-003 制度",
            IntentCategory.REQUEST,
            confidence=0.9,
            entities={"document": ["ZD-2024-003"]},
        )
        self.assertFalse(result.needed)

    def test_greeting_never_needs_clarification(self):
        result = self._assess(
            "早上好",
            IntentCategory.GREETING,
            confidence=0.95,
        )
        self.assertFalse(result.needed)

    def test_technical_missing_system_slot(self):
        result = self._assess(
            "这个接口的字段怎么定义的？",
            IntentCategory.TECHNICAL,
            confidence=0.7,
        )
        self.assertTrue(result.needed)
        self.assertIn("system", result.missing_slots)

    def test_permission_missing_system_slot(self):
        result = self._assess(
            "我的权限在哪里看？",
            IntentCategory.PERMISSION,
            confidence=0.7,
        )
        self.assertTrue(result.needed)
        self.assertIn("system", result.missing_slots)

    # ── 综合场景 ─────────────────────────────────────────────────────────

    def test_multiple_missing_slots(self):
        result = self._assess(
            "有什么风险？",
            IntentCategory.COMPLAINT,
            confidence=0.5,
        )
        self.assertTrue(result.needed)
        # complaint 期望 document, topic, risk 三个槽位
        self.assertTrue(len(result.missing_slots) >= 2)

    def test_questions_deduplication(self):
        """同一个问题不应重复出现。"""
        result = self._assess(
            "查一下",
            IntentCategory.QUERY,
            confidence=0.5,
        )
        self.assertTrue(result.needed)
        # 去重：不应该有重复问题
        self.assertEqual(len(result.questions), len(set(result.questions)))

    def test_escalation_no_slot_check(self):
        """ESCALATION 意图不检查槽位（自包含）。消息长度足够避规则4。"""
        result = self._assess(
            "请帮我转人工复核一下这个问题",
            IntentCategory.ESCALATION,
            confidence=0.8,
        )
        self.assertFalse(result.needed)


class TestIntentDisplayName(unittest.TestCase):
    """_intent_display_name 静态方法测试。"""

    def test_all_intents_have_display_name(self):
        for intent in IntentCategory:
            name = IntentRecognizer._intent_display_name(intent)
            self.assertIsNotNone(name)
            self.assertTrue(len(name) > 0)

    def test_query_display_name(self):
        name = IntentRecognizer._intent_display_name(IntentCategory.QUERY)
        self.assertEqual(name, "文档查询")


class TestINTENT_WEIGHTSEnvVar(unittest.TestCase):
    """环境变量 INTENT_CLARIFY_CONFIDENCE_THRESHOLD 控制追问阈值。"""

    def setUp(self):
        self.recognizer = IntentRecognizer(
            api_key="test_key",
            base_url="http://localhost",
        )

    def test_default_threshold_0_4(self):
        """默认阈值 0.4：confidence=0.45 应不触发。"""
        result = self.recognizer._assess_clarification(
            message="怎么查",
            intent=IntentCategory.QUERY,
            confidence=0.45,
            entities={},
        )
        # confidence 0.45 > 0.4 不触发规则1，但会触发规则4（消息过短）
        self.assertNotIn("置信度过低", result.reason)

    def test_default_threshold_below(self):
        """默认阈值 0.4：confidence=0.35 应触发。"""
        result = self.recognizer._assess_clarification(
            message="我想了解文档处理的相关制度和规范要求",
            intent=IntentCategory.QUERY,
            confidence=0.35,
            entities={"document": ["doc1"], "topic": ["制度"]},
        )
        self.assertTrue(result.needed)
        self.assertIn("置信度过低", result.reason)


if __name__ == "__main__":
    unittest.main()
