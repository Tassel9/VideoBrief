from types import SimpleNamespace

import pytest


def _export_trace(path: str, result: dict) -> SimpleNamespace:
    return SimpleNamespace(
        tool_name="export_document",
        success=True,
        params={"path": path},
        result_data=result,
        observation=str(result),
    )


def _body(title: str = "完整报告") -> str:
    paragraph = (
        "这一节给出可验证反馈机制、证据组织方式、技术路线和关键结论。"
        "系统需要先完成检索和正文撰写，再进入格式导出，避免把计划或导出摘要当作最终正文。"
    )
    return (
        f"# {title}\n\n"
        "## 第一章 核心内容\n\n"
        + paragraph * 8
        + "\n\n## 第二章 关键结论\n\n"
        + paragraph * 8
    )


@pytest.mark.asyncio
async def test_generated_file_keeps_substantive_export(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCFLOW_OUTPUT_DIR", str(tmp_path))
    import api.main as main_mod
    from tools.file_tools import export_document

    source = tmp_path / "good.md"
    source.write_text(_body("已有正文"), encoding="utf-8")
    result = await export_document("good.md", fmt="docx")

    generated = await main_mod._generated_file_for_response(
        response_text=_body("兜底正文"),
        traces=[_export_trace("good.md", result)],
        user_message="生成一份报告",
    )

    assert generated is not None
    assert generated["filename"] == "good.docx"


@pytest.mark.asyncio
async def test_generated_file_rebuilds_when_export_source_is_summary(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCFLOW_OUTPUT_DIR", str(tmp_path))
    import api.main as main_mod
    from core.document_text_extractor import extract_document_text
    from tools.file_tools import export_document

    nonfinal = (
        "# 导出结果\n\n"
        "| 项目 | 详情 |\n|---|---|\n| 文件名 | bad.docx |\n| 格式 | Word |\n\n"
        "## 文档结构\n\n"
        "这里只是导出摘要和大纲，不是实际正文。"
    )
    (tmp_path / "bad.md").write_text(nonfinal, encoding="utf-8")
    result = await export_document("bad.md", fmt="docx")

    generated = await main_mod._generated_file_for_response(
        response_text=_body("真正报告"),
        traces=[_export_trace("bad.md", result)],
        user_message="生成一份报告",
    )

    assert generated is not None
    assert generated["filename"] == "真正报告.docx"
    text = extract_document_text(tmp_path / generated["filename"], "docx")
    assert "可验证反馈机制" in text
    assert "这里只是导出摘要" not in text


@pytest.mark.asyncio
async def test_generated_file_drops_nonfinal_export_when_no_body_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCFLOW_OUTPUT_DIR", str(tmp_path))
    import api.main as main_mod
    from tools.file_tools import export_document

    nonfinal = (
        "# 导出结果\n\n"
        "| 项目 | 详情 |\n|---|---|\n| 文件名 | bad.docx |\n| 格式 | Word |\n\n"
        "## 文档结构\n\n"
        "第一章、第二章、第三章仍是结构说明，并没有实际正文。"
    )
    (tmp_path / "bad.md").write_text(nonfinal, encoding="utf-8")
    result = await export_document("bad.md", fmt="docx")

    generated = await main_mod._generated_file_for_response(
        response_text=nonfinal,
        traces=[_export_trace("bad.md", result)],
        user_message="生成一份报告",
    )

    assert generated is None
