from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.document_text_extractor import (
    DocumentParseError,
    ParsedBlock,
    ParsedDocument,
    extract_document,
    extract_document_async,
)
from core.multimodal_extraction import ExtractionResult, ExtractionStatus
from core.multimodal_input import InputModality
from mcp.document_knowledge_base import DocumentKnowledgeBase


class FakeOCR:
    async def extract_text(self, content, *, filename="", content_type=""):
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider="fake",
            model="fake-v1",
            status=ExtractionStatus.SUCCESS,
            text="Scanned approval amount 1234",
        )


class UnavailableOCR:
    async def extract_text(self, content, *, filename="", content_type=""):
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider="fake",
            status=ExtractionStatus.UNAVAILABLE,
            error="provider disabled",
        )


class FakeCollection:
    def __init__(self):
        self.rows = []

    def get(self, **kwargs):
        return {"ids": []}

    def delete(self, **kwargs):
        return None

    def add(self, *, ids, documents, metadatas):
        self.rows.extend(
            {"id": item_id, "document": document, "metadata": metadata}
            for item_id, document, metadata in zip(ids, documents, metadatas)
        )


class StructuredDocumentParserTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.previous_xlsx = os.environ.get("XLSX_INGEST_ENABLED")
        self.previous_xlsx_max_cells = os.environ.get("DOCUMENT_XLSX_MAX_CELLS")
        self.previous_xlsx_max_blocks = os.environ.get("DOCUMENT_XLSX_MAX_BLOCKS")
        self.previous_xlsx_max_text_chars = os.environ.get("DOCUMENT_XLSX_MAX_TEXT_CHARS")
        self.previous_xlsx_max_worksheet_xml_bytes = os.environ.get("DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES")
        self.previous_xlsx_partial_on_limit = os.environ.get("DOCUMENT_XLSX_PARTIAL_ON_LIMIT")
        self.previous_ocr = os.environ.get("PDF_OCR_INGEST_ENABLED")
        self.previous_xlsx_ocr = os.environ.get("XLSX_OCR_INGEST_ENABLED")
        os.environ["DOCUMENT_XLSX_PARTIAL_ON_LIMIT"] = "0"

    def tearDown(self):
        _restore_env("XLSX_INGEST_ENABLED", self.previous_xlsx)
        _restore_env("DOCUMENT_XLSX_MAX_CELLS", self.previous_xlsx_max_cells)
        _restore_env("DOCUMENT_XLSX_MAX_BLOCKS", self.previous_xlsx_max_blocks)
        _restore_env("DOCUMENT_XLSX_MAX_TEXT_CHARS", self.previous_xlsx_max_text_chars)
        _restore_env("DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES", self.previous_xlsx_max_worksheet_xml_bytes)
        _restore_env("DOCUMENT_XLSX_PARTIAL_ON_LIMIT", self.previous_xlsx_partial_on_limit)
        _restore_env("PDF_OCR_INGEST_ENABLED", self.previous_ocr)
        _restore_env("XLSX_OCR_INGEST_ENABLED", self.previous_xlsx_ocr)

    def test_xlsx_feature_flag_is_off_by_default(self):
        from openpyxl import Workbook

        os.environ.pop("XLSX_INGEST_ENABLED", None)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.xlsx"
            Workbook().save(path)
            with self.assertRaises(DocumentParseError) as caught:
                extract_document(path, "xlsx")
        self.assertEqual(caught.exception.error_code, "DOCUMENT_XLSX_DISABLED")

    def test_xlsx_preserves_formula_locator_and_excludes_hidden_content(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.xlsx"
            workbook = Workbook()
            visible = workbook.active
            visible.title = "Budget"
            visible.append(["Base", 100])
            visible.append(["Adjustment", 20])
            visible.append(["Total", "=B1+B2"])
            hidden = workbook.create_sheet("Secrets")
            hidden.sheet_state = "hidden"
            hidden.append(["secret", "must-not-retrieve"])
            workbook.save(path)

            parsed = extract_document(path, "xlsx")

        total = next(block for block in parsed.blocks if block.sheet_name == "Budget" and block.cell_range == "A3:B3")
        secret = next(block for block in parsed.blocks if block.sheet_name == "Secrets")
        self.assertEqual(total.metadata["formulas"]["B3"], "=B1+B2")
        self.assertFalse(secret.visible)
        self.assertNotIn("must-not-retrieve", parsed.text)
        self.assertEqual(parsed.metadata["hidden_block_count"], 1)

    def test_xlsx_propagates_headers_merged_values_and_number_formats(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "formatted.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Revenue"
            sheet.append(["Region", "Amount", "Rate"])
            sheet.append(["East", 1234.5, 0.125])
            sheet["B2"].number_format = "$#,##0.00"
            sheet["C2"].number_format = "0.0%"
            sheet.merge_cells("A3:B3")
            sheet["A3"] = "Merged note"
            workbook.save(path)

            parsed = extract_document(path, "xlsx")

        data = next(block for block in parsed.blocks if block.cell_range == "A2:C2")
        merged = next(block for block in parsed.blocks if block.metadata["row_index"] == 3)
        self.assertIn("Amount (B2): $1,234.50", data.text)
        self.assertIn("Rate (C2): 12.5%", data.text)
        self.assertEqual(data.metadata["headers"]["B"], "Amount")
        self.assertEqual(data.metadata["number_formats"]["B2"], "$#,##0.00")
        self.assertEqual(merged.metadata["merged_from"]["B3"], "A3")

    async def test_image_only_xlsx_uses_visual_ocr(self):
        from openpyxl import Workbook
        from openpyxl.drawing.image import Image as SpreadsheetImage
        from PIL import Image, ImageDraw

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        os.environ["XLSX_OCR_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "sheet.png"
            image = Image.new("RGB", (300, 80), "white")
            ImageDraw.Draw(image).text((10, 20), "approval amount 1234", fill="black")
            image.save(image_path)
            path = Path(tmp) / "visual.xlsx"
            workbook = Workbook()
            workbook.active.add_image(SpreadsheetImage(str(image_path)), "A1")
            workbook.save(path)

            with patch("core.document_text_extractor._render_xlsx_worksheets", return_value=[]):
                parsed = await extract_document_async(path, "xlsx", ocr_adapter=FakeOCR())

        self.assertEqual(parsed.parser_name, "openpyxl+worksheet-ocr")
        self.assertIn("Scanned approval amount 1234", parsed.text)
        self.assertEqual(parsed.metadata["ocr_visual_count"], 1)

    def test_xlsx_rejects_cell_envelope_over_budget_before_openpyxl_load(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        os.environ["DOCUMENT_XLSX_MAX_CELLS"] = "1000"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large-envelope.xlsx"
            workbook = Workbook()
            workbook.active["A1"] = "start"
            workbook.active["B1000"] = "outside-budget"
            workbook.save(path)
            with patch("openpyxl.load_workbook") as load_workbook:
                with self.assertRaises(DocumentParseError) as caught:
                    extract_document(path, "xlsx")
        self.assertEqual(caught.exception.error_code, "DOCUMENT_XLSX_CELL_LIMIT_EXCEEDED")
        load_workbook.assert_not_called()

    def test_xlsx_rejects_extracted_text_over_budget_before_indexing(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        os.environ["DOCUMENT_XLSX_MAX_TEXT_CHARS"] = "20"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large-text.xlsx"
            workbook = Workbook()
            workbook.active.append(["field", "a value that exceeds the limit"])
            workbook.save(path)
            with self.assertRaises(DocumentParseError) as caught:
                extract_document(path, "xlsx")
        self.assertEqual(caught.exception.error_code, "DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED")

    def test_xlsx_rejects_large_worksheet_xml_before_openpyxl_load(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        os.environ["DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES"] = "100"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large-worksheet-xml.xlsx"
            workbook = Workbook()
            workbook.active.append(["field", "value"])
            workbook.save(path)
            with patch("openpyxl.load_workbook") as load_workbook:
                with self.assertRaises(DocumentParseError) as caught:
                    extract_document(path, "xlsx")
        self.assertEqual(caught.exception.error_code, "DOCUMENT_XLSX_WORKSHEET_XML_LIMIT_EXCEEDED")
        load_workbook.assert_not_called()

    def test_xlsx_rejects_structured_blocks_over_budget_before_indexing(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        os.environ["DOCUMENT_XLSX_MAX_BLOCKS"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "many-rows.xlsx"
            workbook = Workbook()
            workbook.active.append(["first"])
            workbook.active.append(["second"])
            workbook.save(path)
            with self.assertRaises(DocumentParseError) as caught:
                extract_document(path, "xlsx")
        self.assertEqual(caught.exception.error_code, "DOCUMENT_XLSX_BLOCK_LIMIT_EXCEEDED")

    async def test_non_pdf_async_parse_does_not_block_event_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.txt"
            path.write_text("sample", encoding="utf-8")

            def slow_parse(*_args, **_kwargs):
                time.sleep(0.1)
                return ParsedDocument(file_type="txt", blocks=(), parser_name="test")

            with patch("core.document_text_extractor.extract_document", side_effect=slow_parse):
                task = asyncio.create_task(extract_document_async(path, "txt"))
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
                parsed = await task
        self.assertEqual(parsed.parser_name, "test")

    def test_structured_index_keeps_source_locator(self):
        from openpyxl import Workbook

        os.environ["XLSX_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locator.xlsx"
            workbook = Workbook()
            workbook.active.title = "Evidence"
            workbook.active.append(["Amount", 128])
            workbook.save(path)
            parsed = extract_document(path, "xlsx")
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeCollection()
        records = kb.index_parsed_document(
            doc_id="doc-locator",
            title="Locator",
            file_type="xlsx",
            parsed_document=parsed,
        )
        self.assertEqual(records[0]["locator"]["sheet_name"], "Evidence")
        self.assertEqual(records[0]["locator"]["cell_range"], "A1:B1")
        self.assertEqual(kb._collection.rows[0]["metadata"]["block_id"], records[0]["locator"]["block_id"])

    def test_structured_scope_metadata_survives_index_and_search_result(self):
        parsed = ParsedDocument(
            file_type="docx",
            parser_name="test",
            blocks=(
                ParsedBlock(
                    block_id="table-2-row-0003",
                    block_type="table_row",
                    text="区域 | 华南",
                    metadata={"table_index": 2, "row_index": 3},
                ),
            ),
        )
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeCollection()

        records = kb.index_parsed_document(
            doc_id="doc-scope",
            title="Scope",
            file_type="docx",
            parsed_document=parsed,
        )
        metadata = kb._collection.rows[0]["metadata"]
        self.assertEqual(metadata["table_index"], 2)
        self.assertEqual(metadata["row_index"], 3)
        self.assertEqual(metadata["document_scope_id"], "doc:doc-scope")
        self.assertEqual(metadata["structure_scope_id"], "doc:doc-scope:table:2")
        self.assertEqual(records[0]["locator"]["structure_scope_id"], "doc:doc-scope:table:2")

        items = kb._items_from_results({
            "documents": [["区域 | 华南"]],
            "metadatas": [[metadata]],
            "distances": [[0.1]],
        }, threshold=0.0)
        self.assertEqual(items[0]["locator"]["table_index"], 2)
        self.assertEqual(items[0]["locator"]["row_index"], 3)
        self.assertEqual(items[0]["locator"]["document_scope_id"], "doc:doc-scope")

    async def test_scanned_pdf_uses_fake_ocr_for_low_text_page(self):
        os.environ["PDF_OCR_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.pdf"
            path.write_bytes(_blank_pdf())
            with patch("core.document_text_extractor._render_pdf_page", return_value=b"png"):
                parsed = await extract_document_async(path, "pdf", ocr_adapter=FakeOCR())
        self.assertEqual(parsed.blocks[0].block_type, "ocr_page")
        self.assertEqual(parsed.blocks[0].page_number, 1)
        self.assertIn("1234", parsed.text)

    async def test_scanned_pdf_returns_stable_provider_error(self):
        os.environ["PDF_OCR_INGEST_ENABLED"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.pdf"
            path.write_bytes(_blank_pdf())
            with patch("core.document_text_extractor._render_pdf_page", return_value=b"png"):
                with self.assertRaises(DocumentParseError) as caught:
                    await extract_document_async(path, "pdf", ocr_adapter=UnavailableOCR())
        self.assertEqual(caught.exception.error_code, "DOCUMENT_OCR_PROVIDER_UNAVAILABLE")


def _blank_pdf() -> bytes:
    from tests.test_document_text_extractor import _minimal_pdf_with_text

    return _minimal_pdf_with_text("")


def _restore_env(name: str, value):
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


if __name__ == "__main__":
    unittest.main()
