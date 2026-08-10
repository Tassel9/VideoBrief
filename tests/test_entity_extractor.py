"""测试 entity_extractor — L1 规则提取 + L2 mock 提取"""
import pytest
from core.entity_extractor import EntityRecord, extract_entities_l1


class TestEntityExtractorL1:
    """L1 正则提取测试。"""

    def test_extract_regulation_id(self):
        records = extract_entities_l1("请查阅 ZD-2024-003 制度的适用范围")
        names = {r.name for r in records}
        assert "ZD-2024-003" in names

    def test_regulation_id_alias(self):
        records = extract_entities_l1("ZD-2024-005 是关键文档")
        reg = next(r for r in records if r.name == "ZD-2024-005")
        assert "2024-005" in reg.aliases

    def test_extract_date_iso(self):
        records = extract_entities_l1("截止日期为 2024-06-30，请在此之前完成")
        dates = {r.name for r in records if r.type == "date_iso"}
        assert "2024-06-30" in dates

    def test_extract_money_cny(self):
        records = extract_entities_l1("预算为人民币50万元")
        money = [r.name for r in records if r.type == "money_cny"]
        assert any("50万" in m for m in money)

    def test_extract_percentage(self):
        records = extract_entities_l1("违约金按日万分之五计算，即 0.05%")
        pcts = [r.name for r in records if r.type == "percentage"]
        assert any("0.05%" in p for p in pcts)

    def test_extract_phone_cn(self):
        records = extract_entities_l1("联系人手机 13812345678")
        phones = {r.name for r in records if r.type == "phone_cn"}
        assert "13812345678" in phones

    def test_extract_email(self):
        records = extract_entities_l1("发送至 test@example.com")
        emails = {r.name for r in records if r.type == "email"}
        assert "test@example.com" in emails

    def test_dedup_within_single_text(self):
        """同一文本中重复出现的实体只记录一次。"""
        records = extract_entities_l1("ZD-2024-003 和 ZD-2024-003 是同一份")
        regs = [r for r in records if r.name == "ZD-2024-003"]
        assert len(regs) == 1

    def test_entityrecord_defaults(self):
        rec = EntityRecord(name="test", type="test_type")
        assert rec.occurrence_count == 1
        assert rec.aliases == []
        assert rec.metadata == {}

    def test_empty_text(self):
        records = extract_entities_l1("")
        assert records == []

    def test_no_entities(self):
        records = extract_entities_l1("这是一段普通的文本，没有任何特殊实体。")
        assert records == []

    def test_multiple_entity_types(self):
        text = "请于 2024-12-31 前联系 13900001111 或发邮件到 hr@company.com 确认 ZD-2025-001"
        records = extract_entities_l1(text)
        types_found = {r.type for r in records}
        assert "date_iso" in types_found
        assert "phone_cn" in types_found
        assert "email" in types_found
        assert "regulation_id" in types_found
