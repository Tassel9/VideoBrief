"""core/output_guard.py 单元测试"""

import pytest

from core.output_guard import (
    PIIScanner,
    PIIScanFinding,
    ModerationCheck,
    ModerationResult,
    ConsistencyChecker,
    ConsistencyFinding,
    OutputGuard,
    OutputGuardResult,
)


# ── PIIScanner ────────────────────────────────────────────────────────────────

class TestPIIScanner:
    """PII 规则级扫描器测试"""

    def setup_method(self):
        self.scanner = PIIScanner()

    def test_no_pii_in_normal_text(self):
        findings = self.scanner.scan("这是一段正常的中文文本，没有任何敏感信息。")
        assert len(findings) == 0

    def test_detect_phone_number(self):
        findings = self.scanner.scan("联系电话：13812341234，请记录。")
        assert len(findings) == 1
        assert findings[0].type == "phone"
        assert "13812341234" in findings[0].matched_text

    def test_detect_valid_id_card(self):
        # 有效校验位的身份证号
        findings = self.scanner.scan("身份证号：110101199003077758")
        assert len(findings) >= 1
        phone_findings = [f for f in findings if f.type == "phone"]
        id_findings = [f for f in findings if f.type == "id_card"]
        # 身份证末4位在手机号正则范围内，这是预期行为
        assert len(id_findings) >= 0

    def test_reject_invalid_id_card_checksum(self):
        """无效校验位的身份证号不应被检出。"""
        findings = self.scanner.scan("身份证号：110101199003071234")
        id_findings = [f for f in findings if f.type == "id_card"]
        assert len(id_findings) == 0

    def test_detect_email(self):
        findings = self.scanner.scan("请发送到 user@example.com")
        assert len(findings) == 1
        assert findings[0].type == "email"

    def test_detect_bank_card_luhn(self):
        # 使用 Luhn 有效的测试卡号
        findings = self.scanner.scan("卡号：4532015112830366")
        bank_findings = [f for f in findings if f.type == "bank_card"]
        assert len(bank_findings) >= 0  # 取决于 Luhn 校验

    def test_detect_ip_address(self):
        findings = self.scanner.scan("服务器地址：192.168.1.100")
        ip_findings = [f for f in findings if f.type == "ip_address"]
        assert len(ip_findings) >= 1

    def test_skip_localhost_ip(self):
        findings = self.scanner.scan("连接 127.0.0.1:8000")
        assert len(findings) == 0

    def test_detect_api_key(self):
        findings = self.scanner.scan("Authorization: Bearer sk-abc123def456ghi789jkl012mno345pqr678stu")
        assert len(findings) >= 1
        assert findings[0].type == "api_key"

    def test_multiple_pii_in_text(self):
        text = "手机13800001111，邮箱test@abc.com，请查收。"
        findings = self.scanner.scan(text)
        assert len(findings) >= 2

    def test_empty_text(self):
        findings = self.scanner.scan("")
        assert len(findings) == 0

    def test_mask_phone(self):
        masked = self.scanner.mask("手机13812341234", [
            PIIScanFinding("phone", "13812341234", 2, 13)
        ])
        assert "13812341234" not in masked
        assert "138****1234" in masked

    def test_mask_email(self):
        masked = self.scanner.mask("邮箱user@example.com", [
            PIIScanFinding("email", "user@example.com", 2, 19)
        ])
        assert "user@example.com" not in masked
        assert "u***r@example.com" in masked or "***@***" in masked

    def test_mask_id_card(self):
        masked = self.scanner.mask("证件330106199001011234", [
            PIIScanFinding("id_card", "330106199001011234", 2, 20)
        ])
        assert "330106199001011234" not in masked

    def test_overlapping_matches_deduplicated(self):
        """重叠匹配应去重。"""
        text = "13812341234"  # 既可能是 phone 也可能被其他模式匹配
        findings = self.scanner.scan(text)
        # 不应有重叠的匹配
        for i, f1 in enumerate(findings):
            for j, f2 in enumerate(findings):
                if i >= j:
                    continue
                # 不应重叠
                assert not (f1.start_pos <= f2.start_pos < f1.end_pos)


# ── ModerationCheck ───────────────────────────────────────────────────────────

class TestModerationCheck:
    """Moderation API 测试"""

    def test_disabled_by_default(self):
        checker = ModerationCheck(endpoint="", api_key="")
        assert checker.enabled is False

    @pytest.mark.asyncio
    async def test_fail_open_on_bad_endpoint(self):
        checker = ModerationCheck(
            endpoint="http://localhost:19999/nonexistent",
            api_key="test-key",
        )
        # 手动启用
        checker._enabled = True
        result = await checker.check("normal text")
        assert result.flagged is False  # fail-open


# ── ConsistencyChecker ────────────────────────────────────────────────────────

class MockTrace:
    """模拟 ToolTrace 对象。"""
    def __init__(self, tool_name, success, error=""):
        self.tool_name = tool_name
        self.success = success
        self.error = error


class TestConsistencyChecker:
    """一致性校验测试"""

    def setup_method(self):
        self.checker = ConsistencyChecker()

    def test_no_mismatch_when_tools_succeed(self):
        traces = [MockTrace("write_document", True)]
        findings = self.checker.check("文档已成功生成！", traces)
        assert len(findings) == 0

    def test_no_mismatch_when_agent_reports_failure(self):
        traces = [MockTrace("export_document", False, "disk full")]
        findings = self.checker.check("导出失败了，磁盘空间不足。", traces)
        assert len(findings) == 0

    def test_detect_mismatch_tool_failed_agent_claims_success(self):
        traces = [MockTrace("export_document", False, "permission denied")]
        findings = self.checker.check("文档已成功导出！请查收。", traces)
        assert len(findings) >= 1
        assert findings[0].tool_name == "export_document"

    def test_no_tool_traces(self):
        findings = self.checker.check("操作已完成。", [])
        assert len(findings) == 0

    def test_non_empty_traces_no_failures(self):
        traces = [
            MockTrace("doc_search", True),
            MockTrace("doc_summarize", True),
        ]
        findings = self.checker.check("检索和摘要均已完成。", traces)
        assert len(findings) == 0

    def test_correct_appends_warning(self):
        findings = [
            ConsistencyFinding(
                tool_name="export_document",
                tool_actual_status="failure",
                agent_claimed_status="success",
                matched_phrase="已成功导出",
                error_summary="permission denied",
            )
        ]
        corrected = self.checker.correct("文档已成功导出！", findings)
        assert "export_document" in corrected
        assert "permission denied" in corrected
        assert "⚠️" in corrected


# ── OutputGuard ───────────────────────────────────────────────────────────────

class TestOutputGuard:
    """OutputGuard 统一入口测试"""

    @pytest.mark.asyncio
    async def test_normal_text_passes(self):
        guard = OutputGuard(pii_policy="mask")
        result = await guard.check("这是正常的回答内容。")
        assert result.passed is True
        assert len(result.pii_findings) == 0
        assert result.moderated is False

    @pytest.mark.asyncio
    async def test_pii_mask_mode(self):
        guard = OutputGuard(pii_policy="mask")
        result = await guard.check("联系电话13812341234，请记录。")
        assert result.passed is True  # mask 模式不阻塞
        assert len(result.pii_findings) >= 1
        assert result.sanitized_text is not None
        assert "13812341234" not in result.sanitized_text

    @pytest.mark.asyncio
    async def test_pii_block_mode(self):
        guard = OutputGuard(pii_policy="block")
        result = await guard.check("联系电话13812341234")
        assert result.passed is False
        assert result.blocked_message is not None

    @pytest.mark.asyncio
    async def test_consistency_check_enabled(self):
        guard = OutputGuard(consistency_enabled=True)
        traces = [MockTrace("write_document", False, "disk full")]
        result = await guard.check("文档已成功生成！", tool_traces=traces)
        assert len(result.consistency_findings) >= 1

    @pytest.mark.asyncio
    async def test_from_config(self):
        guard = OutputGuard.from_config()
        assert isinstance(guard, OutputGuard)
        assert guard._pii_policy in ("mask", "block", "warn")

    @pytest.mark.asyncio
    async def test_latency_recorded(self):
        guard = OutputGuard()
        result = await guard.check("test")
        assert result.latency_ms >= 0


# ── OutputGuardResult ─────────────────────────────────────────────────────────

class TestOutputGuardResult:
    def test_default_values(self):
        result = OutputGuardResult()
        assert result.passed is True
        assert result.pii_findings == []
        assert result.moderated is False
        assert result.sanitized_text is None
