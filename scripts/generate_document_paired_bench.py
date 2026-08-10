from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.document_text_extractor import extract_document
from evaluation.document_benchmark_models import DocumentBenchmarkCase, EvidenceRef, file_sha256
from evaluation.paired_bench_spec import MODALITIES, PAIRED_BENCH_VERSION, build_source_packs, pack_lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate DocFlow-Paired-Bench assets and 600 format-level cases")
    parser.add_argument("--output-dir", default="data/evaluation/docflow_paired_bench/paired-v1")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--pack-limit", type=int, default=0, help="Generate only the first N packs for CI smoke data")
    args = parser.parse_args()
    os.environ["XLSX_INGEST_ENABLED"] = "1"
    output = (ROOT / args.output_dir).resolve() if not Path(args.output_dir).is_absolute() else Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    cases_path = output / "cases.jsonl"
    if cases_path.exists() and not args.force:
        raise SystemExit(f"{cases_path} already exists; pass --force to replace generated assets")

    cases: List[DocumentBenchmarkCase] = []
    packs = build_source_packs()
    if args.pack_limit > 0:
        packs = packs[:args.pack_limit]
    for pack in packs:
        pack_dir = output / pack.source_group_id
        pack_dir.mkdir(parents=True, exist_ok=True)
        files = generate_pack_files(pack, pack_dir)
        for question in pack.questions:
            for modality in MODALITIES:
                source_id = f"source:{pack.source_group_id}:{modality}"
                path = files[modality]
                evidence = _evidence_refs(source_id, modality, path, question)
                cases.append(DocumentBenchmarkCase(
                    case_id=f"{question['question_id']}-{modality}",
                    dataset="DocFlow-Paired-Bench",
                    dataset_version=PAIRED_BENCH_VERSION,
                    split=pack.split,
                    language=pack.language,
                    modality=modality,
                    quality_level={"pdf_scan": "scan", "photo": "photo"}.get(modality, "native"),
                    source_group_id=pack.source_group_id,
                    input_file=path.relative_to(output).as_posix(),
                    input_sha256=file_sha256(path),
                    question=str(question["question"]),
                    answer_type=str(question["answer_type"]),
                    gold_answers=tuple(question["gold_answers"]),
                    numeric_tolerance=question.get("numeric_tolerance"),
                    no_answer=bool(question["no_answer"]),
                    expected_source_ids=() if question["no_answer"] else (source_id,),
                    gold_facts=tuple(question["gold_facts"]),
                    evidence_refs=evidence,
                    tags=(str(question["category"]), "paired_format"),
                    difficulty="hard" if question["category"] in {"multi_evidence", "calculation", "no_answer_or_conflict"} else "medium",
                    requires_ocr=modality in {"pdf_scan", "photo"},
                    metadata={"allow_self_evolution": pack.split == "experience_build"},
                ))

    expected_cases = len(packs) * 4 * len(MODALITIES)
    if len(cases) != expected_cases:
        raise RuntimeError(f"expected {expected_cases} cases, generated {len(cases)}")
    cases_path.write_text(
        "\n".join(json.dumps(case.to_dict(), ensure_ascii=False, sort_keys=True) for case in cases) + "\n",
        encoding="utf-8",
    )
    manifest = {
        "dataset": "DocFlow-Paired-Bench",
        "version": PAIRED_BENCH_VERSION,
        "source_pack_count": len(packs),
        "file_count": len(packs) * len(MODALITIES),
        "unique_question_count": len(packs) * 4,
        "format_case_count": len(cases),
        "case_manifest": cases_path.name,
        "case_manifest_sha256": file_sha256(cases_path),
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def generate_pack_files(pack, pack_dir: Path) -> Dict[str, Path]:
    lines = pack_lines(pack)
    pdf_path = pack_dir / "native.pdf"
    docx_path = pack_dir / "source.docx"
    xlsx_path = pack_dir / "source.xlsx"
    scan_path = pack_dir / "scan.pdf"
    photo_path = pack_dir / "photo.png"
    _write_pdf(pdf_path, lines)
    _write_docx(docx_path, pack, lines)
    _write_xlsx(xlsx_path, pack)
    page_image = _render_pdf(pdf_path)
    _write_scanned_pdf(scan_path, page_image)
    _write_photo(photo_path, page_image)
    return {
        "pdf_native": pdf_path,
        "docx": docx_path,
        "xlsx": xlsx_path,
        "pdf_scan": scan_path,
        "photo": photo_path,
    }


def _write_pdf(path: Path, lines: Iterable[str]) -> None:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    font_name = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    except Exception:
        font_name = "Helvetica"
    pdf = canvas.Canvas(str(path), pagesize=(595, 842), invariant=1)
    pdf.setFont(font_name, 12)
    y = 805
    for line in lines:
        pdf.drawString(45, y, str(line))
        y -= 28
    pdf.showPage()
    pdf.save()


def _write_docx(path: Path, pack, lines: List[str]) -> None:
    from docx import Document

    document = Document()
    document.core_properties.created = dt.datetime(2026, 1, 1, 0, 0, 0)
    document.core_properties.modified = dt.datetime(2026, 1, 1, 0, 0, 0)
    document.add_heading(lines[0], level=1)
    for line in lines[1:4]:
        document.add_paragraph(line)
    table = document.add_table(rows=1, cols=2)
    headers = ("字段", "值") if pack.language == "zh" else ("Field", "Value")
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = headers
    rows = [
        ("区域" if pack.language == "zh" else "Region", pack.region),
        ("基础金额" if pack.language == "zh" else "Base amount", str(pack.base_amount)),
        ("调整金额" if pack.language == "zh" else "Adjustment", str(pack.adjustment)),
        ("合计金额" if pack.language == "zh" else "Total", str(pack.base_amount + pack.adjustment)),
    ]
    for name, value in rows:
        cells = table.add_row().cells
        cells[0].text, cells[1].text = name, value
    for line in lines[8:]:
        document.add_paragraph(line)
    document.save(path)
    _normalize_office_zip(path)


def _write_xlsx(path: Path, pack) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    workbook.properties.created = dt.datetime(2026, 1, 1, 0, 0, 0)
    workbook.properties.modified = dt.datetime(2026, 1, 1, 0, 0, 0)
    sheet = workbook.active
    sheet.title = "规则" if pack.language == "zh" else "Rules"
    labels = (
        ["字段", "制度编号", "责任部门", "生效日期", "区域", "基础金额", "调整金额", "合计金额", "正文状态", "附录状态"]
        if pack.language == "zh"
        else ["Field", "Policy code", "Owner", "Effective date", "Region", "Base amount", "Adjustment", "Total", "Body status", "Appendix status"]
    )
    values = [
        "值" if pack.language == "zh" else "Value",
        pack.policy_code,
        pack.owner,
        pack.effective_date,
        pack.region,
        pack.base_amount,
        pack.adjustment,
        "=B6+B7",
        pack.status,
        pack.conflict_status,
    ]
    for label, value in zip(labels, values):
        sheet.append([label, value])
    sheet["A1"].font = sheet["B1"].font = Font(bold=True)
    hidden = workbook.create_sheet("internal_hidden")
    hidden.sheet_state = "hidden"
    hidden.append(["must_not_retrieve", f"secret-{pack.source_group_id}"])
    workbook.save(path)
    _normalize_office_zip(path)


def _render_pdf(path: Path):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    page = pdf[0]
    image = page.render(scale=200 / 72).to_pil().convert("RGB")
    page.close()
    pdf.close()
    return image


def _write_scanned_pdf(path: Path, image) -> None:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    pdf = canvas.Canvas(str(path), pagesize=(595, 842), invariant=1)
    pdf.drawImage(ImageReader(buffer), 0, 0, width=595, height=842)
    pdf.showPage()
    pdf.save()


def _normalize_office_zip(path: Path) -> None:
    """Rewrite Office ZIP containers with stable ordering and timestamps."""
    temporary = path.with_suffix(path.suffix + ".normalized")
    with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(
        temporary,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as destination:
        for name in sorted(source.namelist()):
            original = source.getinfo(name)
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = original.external_attr
            info.create_system = original.create_system
            content = source.read(name)
            if name == "docProps/core.xml":
                text = content.decode("utf-8")
                text = re.sub(
                    r"(<dcterms:(?:created|modified)[^>]*>).*?(</dcterms:(?:created|modified)>)",
                    r"\g<1>2026-01-01T00:00:00Z\g<2>",
                    text,
                )
                content = text.encode("utf-8")
            destination.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    temporary.replace(path)


def _write_photo(path: Path, image) -> None:
    from PIL import Image, ImageEnhance, ImageFilter

    image = image.resize((1100, 1556)).rotate(1.8, expand=True, fillcolor=(238, 232, 218))
    image = ImageEnhance.Contrast(image).enhance(0.9).filter(ImageFilter.GaussianBlur(radius=0.35))
    canvas_image = Image.new("RGB", (image.width + 120, image.height + 120), (186, 178, 160))
    canvas_image.paste(image, (60, 60))
    canvas_image.save(path, format="PNG", optimize=True)


def _evidence_refs(
    source_id: str,
    modality: str,
    path: Path,
    question: Dict[str, object],
) -> Sequence[EvidenceRef]:
    if modality in {"pdf_native", "pdf_scan"}:
        return (EvidenceRef(source_id=source_id, page_number=1),)
    if modality == "photo":
        # The current OCR adapter does not preserve word boxes. Keep the source
        # reference, but let locator accuracy report N/A instead of inventing a page.
        return (EvidenceRef(source_id=source_id),)

    parsed = extract_document(path, modality)
    fact_values = [str(fact).split("=", 1)[-1].strip() for fact in question.get("gold_facts", [])]
    matched = []
    for value in fact_values:
        block = next((item for item in parsed.blocks if value and value in item.text), None)
        if block is None:
            raise RuntimeError(
                f"unable to locate gold fact {value!r} in {modality} asset {path}"
            )
        if block.block_id not in {item.block_id for item in matched}:
            matched.append(block)
    if not matched:
        raise RuntimeError(f"benchmark case has no locatable gold facts: {question}")
    return tuple(
        EvidenceRef(
            source_id=source_id,
            page_number=block.page_number,
            paragraph_index=block.paragraph_index,
            sheet_name=block.sheet_name,
            cell_range=block.cell_range,
            bbox=block.bbox,
            block_id=block.block_id,
        )
        for block in matched
    )


if __name__ == "__main__":
    raise SystemExit(main())
