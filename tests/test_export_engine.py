"""export_engine + download API unit tests (ED-P0)"""
import os
import json
import tempfile
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tools.export_engine import (
    ExportEngine, SUPPORTED_FORMATS, DEFAULT_FORMAT,
    get_export_engine, _register_chinese_fonts,
)


class TestExportEngine:
    def setup_method(self):
        self.engine = ExportEngine()
        self.tmpdir = tempfile.mkdtemp()

    def _tmp_path(self, name: str) -> Path:
        return Path(self.tmpdir) / name

    def test_supported_formats(self):
        assert "docx" in SUPPORTED_FORMATS
        assert "pdf" in SUPPORTED_FORMATS
        assert "html" in SUPPORTED_FORMATS
        assert "md" in SUPPORTED_FORMATS
        assert "txt" in SUPPORTED_FORMATS
        assert DEFAULT_FORMAT == "docx"

    def test_unsupported_format(self):
        result = self.engine.export(content="# Test", fmt="epub", title="T")
        assert result["success"] is False
        assert "不支持的格式" in result["message"]

    def test_export_docx(self):
        content = "# Hello\n\n## World\n\n- item 1\n- item 2\n\nnormal text"
        path = self._tmp_path("test.docx")
        result = self.engine.export(content=content, fmt="docx", title="TestDoc",
                                     output_path=path)
        assert result["success"] is True
        assert path.exists()
        assert path.stat().st_size > 0
        assert result["mime_type"] == SUPPORTED_FORMATS["docx"]

    def test_export_docx_writes_direct_visible_run_formatting(self):
        from zipfile import ZipFile
        from xml.etree import ElementTree as ET

        content = (
            "# \u6807\u9898\n\n"
            "\u6b63\u6587**\u91cd\u70b9**\u5185\u5bb9\n\n"
            "| \u9879\u76ee | \u8be6\u60c5 |\n"
            "|---|---|\n"
            "| \u666e\u901aRAG | \u751f\u6210\u524d\u68c0\u7d22 |\n"
        )
        path = self._tmp_path("visible.docx")
        result = self.engine.export(content=content, fmt="docx", title="\u53ef\u89c1\u6587\u6863",
                                    output_path=path)

        assert result["success"] is True

        w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with ZipFile(path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))

        visible_runs = []
        for run in root.findall(f".//{w}r"):
            text = "".join(node.text or "" for node in run.findall(f"{w}t"))
            if text:
                visible_runs.append((text, run))

        assert visible_runs
        assert any(text == "\u91cd\u70b9" for text, _ in visible_runs)
        assert all("**" not in text for text, _ in visible_runs)
        for _, run in visible_runs:
            rpr = run.find(f"{w}rPr")
            assert rpr is not None
            rfonts = rpr.find(f"{w}rFonts")
            assert rfonts is not None
            assert rfonts.attrib[f"{w}eastAsia"]
            assert rfonts.attrib[f"{w}ascii"]
            color = rpr.find(f"{w}color")
            assert color is not None
            assert color.attrib[f"{w}val"] == "000000"

    def test_export_pdf(self):
        content = "# Test PDF\n\nHello world.\n\n- bullet 1"
        path = self._tmp_path("test.pdf")
        result = self.engine.export(content=content, fmt="pdf", title="TestPDF",
                                     output_path=path)
        assert result["success"] is True
        assert path.exists()
        assert path.stat().st_size > 0

    def test_export_html(self):
        content = "# HTML Test\n\nSome content."
        path = self._tmp_path("test.html")
        result = self.engine.export(content=content, fmt="html", title="TestHTML",
                                     output_path=path)
        assert result["success"] is True
        html_text = path.read_text(encoding="utf-8")
        assert "<!DOCTYPE html>" in html_text
        assert "HTML Test" in html_text

    def test_export_md(self):
        content = "# Raw MD\n\ncontent"
        path = self._tmp_path("test.md")
        result = self.engine.export(content=content, fmt="md", title="TestMD",
                                     output_path=path)
        assert result["success"] is True
        assert path.read_text(encoding="utf-8") == content

    def test_export_txt(self):
        content = "# Title\n\n**bold** text\n\n- item"
        path = self._tmp_path("test.txt")
        result = self.engine.export(content=content, fmt="txt", title="TestTXT",
                                     output_path=path)
        assert result["success"] is True
        text = path.read_text(encoding="utf-8")
        assert "Title" in text
        assert "bold" in text
        assert "#" not in text  # Markdown markers stripped

    def test_auto_output_path(self, monkeypatch):
        content = "# Auto path"
        monkeypatch.chdir(self.tmpdir)
        result = self.engine.export(content=content, fmt="md", title="Auto")
        assert result["success"] is True
        assert "Auto.md" in result["path"]
        assert (Path(self.tmpdir) / "output" / "Auto.md").exists()

    def test_table_extraction(self):
        lines = [
            "| A | B |",
            "|---|---|",
            "| 1 | 2 |",
            "| 3 | 4 |",
            "",
        ]
        result = self.engine._extract_table(lines, 0)
        assert len(result) == 4

    def test_singleton_engine(self):
        e1 = get_export_engine()
        e2 = get_export_engine()
        assert e1 is e2


class TestDownloadAPI:
    @pytest.mark.asyncio
    async def test_download_success(self, monkeypatch, tmp_path):
        """Test download endpoint returns file."""
        import httpx
        import api.main as main_mod

        output = tmp_path / "output"
        output.mkdir()
        (output / "report.md").write_text("# report", encoding="utf-8")
        monkeypatch.setenv("DOCFLOW_ENV", "development")
        monkeypatch.setenv("DOCFLOW_OUTPUT_DIR", str(output))
        transport = httpx.ASGITransport(app=main_mod.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/documents/download/report.md")

        assert response.status_code == 200
        assert response.text == "# report"
        assert response.headers["content-type"].startswith("text/markdown")

    def test_path_traversal_blocked(self):
        """Verify path resolution blocks traversal."""
        from tools.file_tools import _resolve_path
        with pytest.raises(ValueError):
            _resolve_path("../../../etc/passwd")

    def test_mime_types(self):
        mime = {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pdf": "application/pdf",
            ".html": "text/html",
            ".md": "text/markdown",
            ".txt": "text/plain",
        }
        for suffix, expected_prefix in mime.items():
            assert expected_prefix in SUPPORTED_FORMATS[suffix.lstrip(".")]
