from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.document_text_extractor import extract_document_text


class DocumentTextExtractorTests(unittest.TestCase):
    def test_text_and_json_are_read_as_plain_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text_path = root / "notes.md"
            json_path = root / "data.json"
            text_path.write_text("DocFlow markdown note", encoding="utf-8")
            json_path.write_text(json.dumps({"risk": "审批缺失"}, ensure_ascii=False), encoding="utf-8")

            self.assertIn("DocFlow markdown note", extract_document_text(text_path, "md"))
            self.assertIn('"risk": "审批缺失"', extract_document_text(json_path, "json"))

    def test_pdf_text_is_extracted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.pdf"
            path.write_bytes(_minimal_pdf_with_text("DocFlow PDF sample"))

            text = extract_document_text(path, "pdf")

            self.assertIn("DocFlow PDF sample", text)
            self.assertIn("[Page 1]", text)

    def test_docx_paragraphs_and_tables_are_extracted(self):
        from docx import Document

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.docx"
            document = Document()
            document.add_paragraph("DocFlow Word paragraph")
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "风险"
            table.cell(0, 1).text = "负责人缺失"
            document.save(path)

            text = extract_document_text(path, "docx")

            self.assertIn("DocFlow Word paragraph", text)
            self.assertIn("风险 | 负责人缺失", text)

    def test_pptx_text_frames_and_tables_are_extracted(self):
        from pptx import Presentation

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.pptx"
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[5])
            slide.shapes.title.text = "DocFlow PPT title"
            table_shape = slide.shapes.add_table(1, 2, 0, 0, 4000000, 600000)
            table_shape.table.cell(0, 0).text = "结论"
            table_shape.table.cell(0, 1).text = "需要追踪"
            presentation.save(path)

            text = extract_document_text(path, "pptx")

            self.assertIn("[Slide 1]", text)
            self.assertIn("DocFlow PPT title", text)
            self.assertIn("结论 | 需要追踪", text)


def _minimal_pdf_with_text(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 24 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]

    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.append(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")

    xref_offset = sum(len(chunk) for chunk in chunks)
    xref = [b"xref\n0 6\n", b"0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n".encode("ascii") for offset in offsets[1:])
    trailer = (
        b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n"
        + str(xref_offset).encode("ascii")
        + b"\n%%EOF\n"
    )
    return b"".join(chunks + xref + [trailer])


if __name__ == "__main__":
    unittest.main()
