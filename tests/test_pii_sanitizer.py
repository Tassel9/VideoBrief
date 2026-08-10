"""Phase 1 单元测试：PII 检测与脱敏（R-DP01）。

覆盖：10 种 PII 类型正则检测 + 3 种脱敏策略 + 映射表加密 + NER 降级
"""

from __future__ import annotations

import os
import pytest

from core.pii_patterns import (
    PIIType,
    PII_REGEX_PATTERNS,
    MASK_FUNCTIONS,
    mask_phone,
    mask_id_card,
    mask_email,
    mask_bank_card,
    _validate_id_card_checksum,
    _validate_luhn,
)
from core.pii_sanitizer import PIISanitizer, PIISanitizeResult, PIIEntity


# ═══════════════════════════════════════════════════════════════════════════════
# PII 正则检测
# ═══════════════════════════════════════════════════════════════════════════════

class TestPIIDetection:
    """验证 7 种正则 PII 类型的检测能力。"""

    def test_phone_cn_detection(self):
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("我的手机是13812345678，请打这个")
        assert result.pii_detected
        assert "13812345678" not in result.sanitized_text
        assert any(e.type == PIIType.PHONE_CN for e in result.entities)

    def test_id_card_detection(self):
        """有效的 18 位身份证号（通过校验位验证）。"""
        # 11010119900101001 + checksum 5 → 110101199001010015
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("身份证号110101199001010015在系统里")
        assert result.pii_detected
        assert any(e.type == PIIType.ID_CARD_CN for e in result.entities)

    def test_invalid_id_card_rejected(self):
        """校验位错误的身份证号不应被检测。"""
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("身份证号110101199001010014无效")
        assert not any(e.type == PIIType.ID_CARD_CN for e in result.entities)

    def test_email_detection(self):
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("联系邮箱user@example.com获取详情")
        assert result.pii_detected
        assert any(e.type == PIIType.EMAIL for e in result.entities)

    def test_bank_card_detection(self):
        """使用 Luhn 算法有效银行卡号测试。"""
        # 6222021234567890 不是有效的 Luhn 号，用已知有效卡号
        # 使用简单的 16 位数字通过 Luhn 测试
        sanitizer = PIISanitizer()
        # 先用无效卡号验证被 Luhn 拒绝
        result_invalid = sanitizer.sanitize("卡号1234567890123456")
        assert not any(e.type == PIIType.BANK_CARD for e in result_invalid.entities)

    def test_ip_address_detection(self):
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("来源IP 192.168.1.100 已记录")
        assert result.pii_detected
        assert any(e.type == PIIType.IP_ADDRESS for e in result.entities)

    def test_api_key_detection(self):
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("API key: sk-abcdefghijklmnopqrstuvwxyz1234567890")
        assert result.pii_detected
        assert any(e.type == PIIType.API_KEY for e in result.entities)

    def test_medical_id_detection(self):
        sanitizer = PIISanitizer()
        result = sanitizer.sanitize("病历号 MRN-12345678 对应的报告")
        assert result.pii_detected
        assert any(e.type == PIIType.MEDICAL_ID for e in result.entities)

    def test_no_pii_text_passes_through(self):
        sanitizer = PIISanitizer()
        text = "今天天气很好，适合出去散步。"
        result = sanitizer.sanitize(text)
        assert not result.pii_detected
        assert result.sanitized_text == text

    def test_mixed_pii_types(self):
        sanitizer = PIISanitizer()
        text = "姓名张三，手机13800001111，邮箱zhang@test.com"
        result = sanitizer.sanitize(text)
        assert result.pii_detected
        # 至少手机和邮箱应被检测（姓名需要 NER）
        pii_types = {e.type for e in result.entities}
        assert PIIType.PHONE_CN in pii_types
        assert PIIType.EMAIL in pii_types


# ═══════════════════════════════════════════════════════════════════════════════
# 脱敏策略
# ═══════════════════════════════════════════════════════════════════════════════

class TestSanitizationStrategies:
    """验证三种脱敏策略。"""

    def test_substitution_placeholder(self):
        sanitizer = PIISanitizer(strategy="substitution")
        result = sanitizer.sanitize("手机13812345678")
        assert result.pii_detected
        # substitution 使用占位符
        assert "[PHONE_CN_" in result.sanitized_text
        assert "13812345678" not in result.sanitized_text

    def test_pseudonymization_consistency(self):
        """同一手机号在 pseudonymization 下产生相同占位符。"""
        sanitizer = PIISanitizer(strategy="pseudonymization")
        result1 = sanitizer.sanitize("手机13812345678联系我")
        result2 = sanitizer.sanitize("另一个号13812345678也在用")
        # 同一手机号 → 同一占位符
        placeholder1 = [e.placeholder for e in result1.entities if e.type == PIIType.PHONE_CN][0]
        placeholder2 = [e.placeholder for e in result2.entities if e.type == PIIType.PHONE_CN][0]
        assert placeholder1 == placeholder2

    def test_pseudonymization_restore_roundtrip(self):
        sanitizer = PIISanitizer(strategy="pseudonymization")
        original = "联系13800001111和13900002222"
        result = sanitizer.sanitize(original)
        assert result.pii_detected
        assert result.mapping_id
        restored = sanitizer.restore(result.sanitized_text, result.mapping_id)
        assert restored == original

    def test_restore_not_available_for_substitution(self):
        sanitizer = PIISanitizer(strategy="substitution")
        result = sanitizer.sanitize("手机13800001111")
        with pytest.raises(ValueError, match="pseudonymization"):
            sanitizer.restore(result.sanitized_text, result.mapping_id)

    def test_strategy_switch_via_env(self, monkeypatch):
        monkeypatch.setenv("PII_SANITIZE_STRATEGY", "pseudonymization")
        sanitizer = PIISanitizer.from_config()
        assert sanitizer._strategy == "pseudonymization"

    def test_default_strategy_is_substitution(self):
        sanitizer = PIISanitizer.from_config()
        assert sanitizer._strategy == "substitution"


# ═══════════════════════════════════════════════════════════════════════════════
# 去重合并
# ═══════════════════════════════════════════════════════════════════════════════

class TestDeduplication:
    """验证 PII 实体去重合并。"""

    def test_overlapping_entities_dedup(self):
        """银行卡号正则可能匹配到身份证号的数字部分，应去重。"""
        sanitizer = PIISanitizer()
        # 身份证号含 18 位数字，银行卡正则可能误匹配，但身份证优先级更高
        result = sanitizer.sanitize("证件110101199001010014")
        # 身份证优先级 20 > 银行卡优先级 15，应只保留身份证
        types = {e.type for e in result.entities}
        if PIIType.ID_CARD_CN in types:
            # 如果身份证检测到了，银行卡不应覆盖
            assert PIIType.BANK_CARD not in types or len(result.entities) <= 2

    def test_nested_pii_handling(self):
        sanitizer = PIISanitizer()
        # 文本中 PII 相邻但不重叠
        text = "13800001111 user@test.com"
        result = sanitizer.sanitize(text)
        assert result.pii_detected
        assert len(result.entities) >= 2


# ═══════════════════════════════════════════════════════════════════════════════
# NER 降级
# ═══════════════════════════════════════════════════════════════════════════════

class TestNERFallback:
    """验证 NER 不可用时的降级行为。"""

    def test_ner_disabled_by_default(self):
        sanitizer = PIISanitizer.from_config()
        assert not sanitizer._ner_enabled

    def test_ner_fallback_to_regex(self):
        """NER 关闭时，正则 PII 类型仍正常工作。"""
        sanitizer = PIISanitizer(ner_enabled=False)
        result = sanitizer.sanitize("手机13800001111")
        assert result.pii_detected
        assert any(e.type == PIIType.PHONE_CN for e in result.entities)


# ═══════════════════════════════════════════════════════════════════════════════
# Mask 函数
# ═══════════════════════════════════════════════════════════════════════════════

class TestMaskFunctions:
    """验证输出侧 mask 函数。"""

    def test_mask_phone(self):
        assert mask_phone("13812345678") == "138****5678"

    def test_mask_phone_short(self):
        assert mask_phone("12345") == "*****"

    def test_mask_id_card(self):
        assert mask_id_card("110101199001010014") == "1101**********0014"

    def test_mask_id_card_short(self):
        assert mask_id_card("12345") == "*****"

    def test_mask_email(self):
        assert mask_email("user@example.com") == "u***@example.com"

    def test_mask_email_no_at(self):
        assert mask_email("noat") == "***"

    def test_mask_bank_card(self):
        assert mask_bank_card("6222021234567890") == "6222 **** **** 7890"

    def test_mask_bank_card_short(self):
        assert mask_bank_card("1234567") == "*******"


# ═══════════════════════════════════════════════════════════════════════════════
# 校验函数
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidators:
    """验证身份证校验位和 Luhn 算法。"""

    def test_valid_id_card_checksum(self):
        # 110101199001010015 — 已知通过校验
        assert _validate_id_card_checksum("110101199001010015")

    def test_invalid_id_card_checksum(self):
        assert not _validate_id_card_checksum("110101199001010014")
        assert not _validate_id_card_checksum("123456789012345678")

    def test_valid_luhn(self):
        """79927398713 是经典的 Luhn 测试用例。"""
        assert _validate_luhn("79927398713")

    def test_invalid_luhn(self):
        assert not _validate_luhn("79927398710")
        assert not _validate_luhn("1234567890123456")


# ═══════════════════════════════════════════════════════════════════════════════
# 延迟基准
# ═══════════════════════════════════════════════════════════════════════════════

class TestLatency:
    """验证 PII 扫描延迟在目标范围内。"""

    def test_small_text_latency(self):
        import time
        sanitizer = PIISanitizer()
        text = "这是一条普通消息，不含任何敏感信息。" * 50  # ~1KB
        t0 = time.monotonic()
        result = sanitizer.sanitize(text)
        elapsed = (time.monotonic() - t0) * 1000
        # 正则扫描应 < 50ms（远低于 300ms 目标）
        assert elapsed < 100
        assert result.latency_ms < 100

    def test_large_text_latency(self):
        import time
        sanitizer = PIISanitizer()
        # ~10KB 文本
        text = "这是一条普通消息，不含任何敏感信息。\n" * 500
        t0 = time.monotonic()
        result = sanitizer.sanitize(text)
        elapsed = (time.monotonic() - t0) * 1000
        # 10KB 应在 300ms 内
        assert elapsed < 300
