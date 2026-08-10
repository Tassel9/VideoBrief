"""plan_document unit tests (R-DG07 / document-generation Skill)"""
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from tools.planning_tools import (
    plan_document, _fallback_plan, _safe_parse_plan_json,
    _validate_plan, _format_outline_as_checklist, PLAN_DOCUMENT_SYSTEM_PROMPT,
)


class TestFallbackPlan:
    def test_fallback_has_required_fields(self):
        plan = _fallback_plan("test")
        assert plan["title"] == "\u6587\u6863"
        assert len(plan["sections"]) == 1
        assert plan["_fallback"] is True


class TestSafeParsePlanJson:
    def test_parse_clean_json(self):
        raw = '{"title": "T", "sections": []}'
        result = _safe_parse_plan_json(raw)
        assert result["title"] == "T"

    def test_parse_json_with_codeblock(self):
        raw = '```json\n{"title": "T", "sections": []}\n```'
        result = _safe_parse_plan_json(raw)
        assert result["title"] == "T"

    def test_parse_invalid_json_raises(self):
        with pytest.raises(json.JSONDecodeError):
            _safe_parse_plan_json("not json")


class TestValidatePlan:
    def test_missing_title_gets_default(self):
        plan = {"sections": []}
        result = _validate_plan(plan)
        assert result["title"] == "\u6587\u6863"

    def test_empty_sections_gets_default(self):
        plan = {"title": "R"}
        result = _validate_plan(plan)
        assert len(result["sections"]) == 1

    def test_missing_section_fields_filled(self):
        plan = {"title": "R", "sections": [{"title": "C1"}]}
        result = _validate_plan(plan)
        sec = result["sections"][0]
        assert sec["id"] == 1
        assert sec["search_queries"] == []


class TestFormatOutlineAsChecklist:
    def test_checklist_contains_info(self):
        plan = {
            "title": "T", "strategy": "sequential",
            "estimated_total_words": 1000,
            "sections": [{"id": 1, "title": "C1", "description": "d",
                           "search_queries": ["q"], "depends_on": [2],
                           "estimated_words": 500}],
        }
        text = _format_outline_as_checklist(plan)
        assert "T" in text
        assert "C1" in text
        assert "write_document(mode='append')" in text
        assert "export_document" in text


class TestPlanDocument:
    @pytest.mark.asyncio
    async def test_plan_document_success(self):
        mock_raw = '{"title":"R","sections":[{"id":1,"title":"C1","description":"d","search_queries":["q"],"depends_on":[],"estimated_words":500}],"estimated_total_words":500,"strategy":"sequential"}'
        with patch("core.llm_client.AsyncLLMMessages") as mc:
            mock_client = MagicMock()
            mock_resp = MagicMock()
            mock_resp.content = [MagicMock()]
            mock_resp.content[0].text = mock_raw
            mock_client.create = AsyncMock(return_value=mock_resp)
            mc.return_value = mock_client
            result = await plan_document("test", doc_type="report")
        assert result["success"] is True
        assert result["plan"]["title"] == "R"

    @pytest.mark.asyncio
    async def test_plan_document_json_parse_fallback(self):
        with patch("core.llm_client.AsyncLLMMessages") as mc:
            mock_client = MagicMock()
            mock_resp = MagicMock()
            mock_resp.content = [MagicMock()]
            mock_resp.content[0].text = "not json at all"
            mock_client.create = AsyncMock(return_value=mock_resp)
            mc.return_value = mock_client
            result = await plan_document("test")
        assert result["success"] is True
        assert result["plan"]["_fallback"] is True

    @pytest.mark.asyncio
    async def test_plan_document_llm_exception_fallback(self):
        with patch("core.llm_client.AsyncLLMMessages") as mc:
            mock_client = MagicMock()
            mock_client.create = AsyncMock(side_effect=Exception("timeout"))
            mc.return_value = mock_client
            result = await plan_document("test")
        assert result["success"] is True
        assert result["plan"]["_fallback"] is True

    @pytest.mark.asyncio
    async def test_plan_document_with_context(self):
        with patch("core.llm_client.AsyncLLMMessages") as mc:
            mock_client = MagicMock()
            mock_resp = MagicMock()
            mock_resp.content = [MagicMock()]
            mock_resp.content[0].text = '{"title":"T","sections":[]}'
            mock_client.create = AsyncMock(return_value=mock_resp)
            mc.return_value = mock_client
            await plan_document("req", context="extra ctx")
            call_args = mock_client.create.call_args
            user_msg = call_args[1]["messages"][0]["content"]
            assert "extra ctx" in user_msg


class TestPromptConstants:
    def test_plan_prompt_contains_all_doc_types(self):
        for t in ["report", "guide", "summary", "proposal", "spec", "general"]:
            assert t in PLAN_DOCUMENT_SYSTEM_PROMPT

    def test_plan_prompt_contains_format_instruction(self):
        assert "JSON" in PLAN_DOCUMENT_SYSTEM_PROMPT
