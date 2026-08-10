from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import zipfile
import shutil
import subprocess
import tempfile
from datetime import date, datetime, time as datetime_time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


SUPPORTED_DOCUMENT_FILE_TYPES = {"txt", "md", "json", "pdf", "docx", "pptx", "xlsx"}
STRUCTURED_DOCUMENT_SCHEMA_VERSION = "parsed-document-v1"
logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


class DocumentParseError(ValueError):
    """Stable, machine-readable document parsing failure."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class ParsedBlock:
    block_id: str
    block_type: str
    text: str
    page_number: Optional[int] = None
    paragraph_index: Optional[int] = None
    sheet_name: Optional[str] = None
    cell_range: Optional[str] = None
    bbox: Optional[Tuple[float, float, float, float]] = None
    visible: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

    def locator(self) -> Dict[str, Any]:
        values = {
            "block_id": self.block_id,
            "block_type": self.block_type,
            "page_number": self.page_number,
            "paragraph_index": self.paragraph_index,
            "sheet_name": self.sheet_name,
            "cell_range": self.cell_range,
            "bbox": list(self.bbox) if self.bbox is not None else None,
        }
        return {key: value for key, value in values.items() if value is not None}

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        if self.bbox is not None:
            data["bbox"] = list(self.bbox)
        return data


@dataclass(frozen=True)
class ParsedDocument:
    file_type: str
    blocks: Sequence[ParsedBlock]
    parser_name: str
    parser_version: str = STRUCTURED_DOCUMENT_SCHEMA_VERSION
    warnings: Sequence[str] = field(default_factory=tuple)
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n\n".join(block.text.strip() for block in self.blocks if block.visible and block.text.strip())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.parser_version,
            "file_type": self.file_type,
            "text": self.text,
            "parser_name": self.parser_name,
            "warnings": list(self.warnings),
            "metadata": dict(self.metadata),
            "blocks": [block.to_dict() for block in self.blocks],
        }


def extract_document_text(path: str | Path, file_type: str) -> str:
    """Compatibility wrapper returning the visible text of a structured parse."""
    parsed = extract_document(path, file_type)
    parts: List[str] = []
    for block in parsed.blocks:
        if not block.visible or not block.text.strip():
            continue
        if parsed.file_type == "pdf" and block.page_number is not None:
            parts.append(f"[Page {block.page_number}]\n{block.text.strip()}")
        elif parsed.file_type == "pptx" and block.page_number is not None:
            parts.append(f"[Slide {block.page_number}]\n{block.text.strip()}")
        else:
            parts.append(block.text.strip())
    return "\n\n".join(parts)


def extract_document(path: str | Path, file_type: str = "") -> ParsedDocument:
    """Parse a document without network or OCR side effects."""
    source, clean_type = _source_and_type(path, file_type)
    logger.info(
        "document.parser.start file_type=%s path=%s size_bytes=%s",
        clean_type,
        source,
        source.stat().st_size,
    )
    try:
        if clean_type in {"txt", "md"}:
            parsed = _extract_plain(source, clean_type)
        elif clean_type == "json":
            parsed = _extract_json(source)
        elif clean_type == "pdf":
            parsed = _extract_pdf_native(source)
        elif clean_type == "docx":
            parsed = _extract_docx(source)
        elif clean_type == "pptx":
            parsed = _extract_pptx(source)
        elif clean_type == "xlsx":
            if not _env_bool("XLSX_INGEST_ENABLED", False):
                raise DocumentParseError("DOCUMENT_XLSX_DISABLED", "XLSX ingestion is disabled by feature flag")
            parsed = _extract_xlsx(source)
        else:
            raise DocumentParseError("DOCUMENT_UNSUPPORTED_TYPE", f"Unsupported document file type: {clean_type}")
    except DocumentParseError:
        raise
    except Exception as ex:
        logger.exception("document.parser.failed file_type=%s path=%s", clean_type, source)
        raise DocumentParseError("DOCUMENT_PARSE_FAILED", f"Failed to parse {clean_type} document: {ex}") from ex

    logger.info(
        "document.parser.done file_type=%s path=%s chars=%s blocks=%s",
        clean_type,
        source,
        len(parsed.text),
        len(parsed.blocks),
    )
    return parsed


async def extract_document_async(
    path: str | Path,
    file_type: str = "",
    *,
    ocr_adapter: Optional[Any] = None,
) -> ParsedDocument:
    """Parse a document, selectively OCR-ing low-text PDF pages when enabled."""
    source, clean_type = _source_and_type(path, file_type)
    if clean_type == "xlsx":
        parsed = await asyncio.to_thread(extract_document, source, clean_type)
        has_visuals = await asyncio.to_thread(_xlsx_has_visuals, source)
        if not _env_bool("XLSX_OCR_INGEST_ENABLED", False) or (parsed.text.strip() and not has_visuals):
            return parsed
        return await _augment_xlsx_with_ocr(source, parsed, ocr_adapter=ocr_adapter)

    if clean_type != "pdf":
        # DOCX/XLSX/PPTX parsers are synchronous and can be CPU-heavy.  The
        # document worker shares an event loop with the API process, so running
        # them inline would block task polling and health requests for large
        # Office files.
        return await asyncio.to_thread(extract_document, source, clean_type)

    native = await asyncio.to_thread(_extract_pdf_native, source)
    threshold = max(int(os.getenv("PDF_OCR_MIN_TEXT_CHARS_PER_PAGE", "40")), 0)
    low_text_pages = [
        block.page_number
        for block in native.blocks
        if block.page_number is not None and len(_effective_chars(block.text)) < threshold
    ]
    if not low_text_pages:
        return native

    if not _env_bool("PDF_OCR_INGEST_ENABLED", False):
        if not native.text.strip():
            raise DocumentParseError(
                "DOCUMENT_OCR_DISABLED",
                "PDF contains no extractable text and PDF OCR ingestion is disabled",
            )
        return ParsedDocument(
            file_type="pdf",
            blocks=native.blocks,
            parser_name=native.parser_name,
            warnings=(*native.warnings, f"low_text_pages_not_ocrd:{','.join(map(str, low_text_pages))}"),
            metadata=native.metadata,
        )

    if ocr_adapter is None:
        try:
            from core.multimodal_extraction import MultimodalExtractionService

            ocr_adapter = MultimodalExtractionService.from_env().ocr_adapter
        except Exception as ex:
            raise DocumentParseError("DOCUMENT_OCR_PROVIDER_UNAVAILABLE", f"OCR provider is unavailable: {ex}") from ex

    replacements: Dict[int, ParsedBlock] = {}
    for page_number in low_text_pages:
        image = _render_pdf_page(source, page_number)
        try:
            result = await ocr_adapter.extract_text(
                image,
                filename=f"{source.stem}-page-{page_number}.png",
                content_type="image/png",
            )
        except Exception as ex:
            raise DocumentParseError("DOCUMENT_OCR_FAILED", f"OCR failed for PDF page {page_number}: {ex}") from ex
        status = str(getattr(getattr(result, "status", ""), "value", getattr(result, "status", ""))).lower()
        text = str(getattr(result, "text", "") or "").strip()
        if status == "unavailable":
            raise DocumentParseError(
                "DOCUMENT_OCR_PROVIDER_UNAVAILABLE",
                f"OCR provider unavailable for PDF page {page_number}: {getattr(result, 'error', '')}",
            )
        if not text:
            raise DocumentParseError(
                "DOCUMENT_OCR_EMPTY",
                f"OCR returned no text for PDF page {page_number}: {getattr(result, 'error', '')}",
            )
        replacements[page_number] = ParsedBlock(
            block_id=f"page-{page_number:04d}-ocr",
            block_type="ocr_page",
            text=text,
            page_number=page_number,
            metadata={
                "ocr": True,
                "provider": str(getattr(result, "provider", "")),
                "model": str(getattr(result, "model", "")),
                "native_char_count": len(_effective_chars(_page_text(native.blocks, page_number))),
            },
        )

    blocks = [replacements.get(block.page_number, block) for block in native.blocks]
    return ParsedDocument(
        file_type="pdf",
        blocks=tuple(blocks),
        parser_name="pypdf+ocr",
        warnings=native.warnings,
        metadata={**native.metadata, "ocr_pages": low_text_pages, "ocr_dpi": _pdf_ocr_dpi()},
    )


async def _augment_xlsx_with_ocr(
    source: Path,
    parsed: ParsedDocument,
    *,
    ocr_adapter: Optional[Any],
) -> ParsedDocument:
    """OCR embedded images and rendered worksheets for visual/chart workbooks."""
    if ocr_adapter is None:
        try:
            from core.multimodal_extraction import MultimodalExtractionService

            ocr_adapter = MultimodalExtractionService.from_env().ocr_adapter
        except Exception as ex:
            raise DocumentParseError("DOCUMENT_OCR_PROVIDER_UNAVAILABLE", f"XLSX OCR provider is unavailable: {ex}") from ex

    visuals = await asyncio.to_thread(
        _xlsx_visual_images,
        source,
        _env_bool("XLSX_RENDER_WORKSHEETS", False),
    )
    if not visuals:
        return ParsedDocument(
            file_type=parsed.file_type,
            blocks=parsed.blocks,
            parser_name=parsed.parser_name,
            warnings=(*parsed.warnings, "xlsx_visual_ocr:no_rendered_pages"),
            metadata=parsed.metadata,
        )

    ocr_blocks: List[ParsedBlock] = []
    for index, (label, image_bytes, sheet_name) in enumerate(visuals, start=1):
        try:
            result = await ocr_adapter.extract_text(
                image_bytes,
                filename=f"{source.stem}-{label}.png",
                content_type="image/png",
            )
        except Exception as ex:
            raise DocumentParseError("DOCUMENT_OCR_FAILED", f"OCR failed for XLSX visual {label}: {ex}") from ex
        status = str(getattr(getattr(result, "status", ""), "value", getattr(result, "status", ""))).lower()
        text = str(getattr(result, "text", "") or "").strip()
        if status == "unavailable":
            raise DocumentParseError(
                "DOCUMENT_OCR_PROVIDER_UNAVAILABLE",
                f"OCR provider unavailable for XLSX visual {label}: {getattr(result, 'error', '')}",
            )
        if not text:
            continue
        ocr_blocks.append(
            ParsedBlock(
                block_id=_block_id("xlsx-visual-ocr", index, text),
                block_type="worksheet_ocr",
                text=text,
                page_number=index,
                sheet_name=sheet_name,
                metadata={
                    "ocr": True,
                    "visual_label": label,
                    "provider": str(getattr(result, "provider", "")),
                    "model": str(getattr(result, "model", "")),
                },
            )
        )
    return ParsedDocument(
        file_type="xlsx",
        blocks=(*parsed.blocks, *ocr_blocks),
        parser_name="openpyxl+worksheet-ocr" if ocr_blocks else parsed.parser_name,
        warnings=parsed.warnings,
        metadata={**parsed.metadata, "ocr_visual_count": len(ocr_blocks)},
    )


def _source_and_type(path: str | Path, file_type: str) -> Tuple[Path, str]:
    source = Path(path)
    if not source.exists():
        raise DocumentParseError("DOCUMENT_FILE_NOT_FOUND", f"Document file does not exist: {source}")
    clean_type = (file_type or source.suffix.lstrip(".")).lower().strip()
    return source, clean_type


def _block_id(prefix: str, index: int, text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{index:04d}-{digest}"


def _extract_plain(path: Path, file_type: str) -> ParsedDocument:
    text = path.read_text(encoding="utf-8", errors="ignore").strip()
    blocks = () if not text else (ParsedBlock(_block_id("text", 1, text), "text", text),)
    return ParsedDocument(file_type=file_type, blocks=blocks, parser_name="utf8-text")


def _extract_json(path: Path) -> ParsedDocument:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    try:
        text = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
    except Exception:
        text = raw
    text = text.strip()
    blocks = () if not text else (ParsedBlock(_block_id("json", 1, text), "json", text),)
    return ParsedDocument(file_type="json", blocks=blocks, parser_name="python-json")


def _extract_pdf_native(path: Path) -> ParsedDocument:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as ex:
        raise DocumentParseError("DOCUMENT_PDF_DEPENDENCY_MISSING", "PDF parser dependency is missing: pypdf") from ex

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:
                unlocked = 0
            if not unlocked:
                raise DocumentParseError("DOCUMENT_PDF_ENCRYPTED", "Encrypted PDF cannot be parsed")
        page_count = len(reader.pages)
        max_pages = max(int(os.getenv("DOCUMENT_MAX_PAGES", "500")), 1)
        if page_count > max_pages:
            raise DocumentParseError(
                "DOCUMENT_PAGE_LIMIT_EXCEEDED",
                f"PDF page count {page_count} exceeds configured limit {max_pages}",
            )
        blocks: List[ParsedBlock] = []
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            blocks.append(
                ParsedBlock(
                    block_id=f"page-{index:04d}",
                    block_type="page",
                    text=text,
                    page_number=index,
                    metadata={"native_text": True},
                )
            )
        return ParsedDocument(
            file_type="pdf",
            blocks=tuple(blocks),
            parser_name="pypdf",
            metadata={"page_count": page_count},
        )
    except DocumentParseError:
        raise
    except PdfReadError as ex:
        raise DocumentParseError("DOCUMENT_PDF_CORRUPT", f"PDF is damaged or invalid: {ex}") from ex
    except Exception as ex:
        raise DocumentParseError("DOCUMENT_PDF_PARSE_FAILED", f"PDF parsing failed: {ex}") from ex


def _extract_docx(path: Path) -> ParsedDocument:
    try:
        from docx import Document
    except ImportError as ex:
        raise DocumentParseError("DOCUMENT_DOCX_DEPENDENCY_MISSING", "DOCX parser dependency is missing") from ex

    try:
        document = Document(str(path))
    except Exception as ex:
        raise DocumentParseError("DOCUMENT_DOCX_CORRUPT", f"DOCX is damaged or invalid: {ex}") from ex
    blocks: List[ParsedBlock] = []
    for index, paragraph in enumerate(document.paragraphs, start=1):
        text = paragraph.text.strip()
        if text:
            blocks.append(
                ParsedBlock(
                    block_id=_block_id("paragraph", index, text),
                    block_type="paragraph",
                    text=text,
                    paragraph_index=index,
                )
            )
    for table_index, table in enumerate(document.tables, start=1):
        for row_index, row in enumerate(table.rows, start=1):
            values = [cell.text.strip() for cell in row.cells]
            if any(values):
                text = " | ".join(values)
                blocks.append(
                    ParsedBlock(
                        block_id=_block_id(f"table-{table_index}-row", row_index, text),
                        block_type="table_row",
                        text=text,
                        metadata={"table_index": table_index, "row_index": row_index},
                    )
                )
    return ParsedDocument(file_type="docx", blocks=tuple(blocks), parser_name="python-docx")


def _extract_pptx(path: Path) -> ParsedDocument:
    try:
        from pptx import Presentation
    except ImportError as ex:
        raise DocumentParseError("DOCUMENT_PPTX_DEPENDENCY_MISSING", "PPTX parser dependency is missing") from ex

    try:
        presentation = Presentation(str(path))
    except Exception as ex:
        raise DocumentParseError("DOCUMENT_PPTX_CORRUPT", f"PPTX is damaged or invalid: {ex}") from ex
    blocks: List[ParsedBlock] = []
    for slide_index, slide in enumerate(presentation.slides, start=1):
        parts: List[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                parts.extend(_clean_lines(paragraph.text for paragraph in shape.text_frame.paragraphs))
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    values = [cell.text.strip() for cell in row.cells]
                    if any(values):
                        parts.append(" | ".join(values))
        text = "\n".join(parts).strip()
        if text:
            blocks.append(
                ParsedBlock(
                    block_id=_block_id("slide", slide_index, text),
                    block_type="slide",
                    text=text,
                    page_number=slide_index,
                )
            )
    return ParsedDocument(file_type="pptx", blocks=tuple(blocks), parser_name="python-pptx")


def _extract_xlsx(path: Path) -> ParsedDocument:
    try:
        import openpyxl
        from openpyxl.utils import get_column_letter
    except ImportError as ex:
        raise DocumentParseError("DOCUMENT_XLSX_DEPENDENCY_MISSING", "XLSX parser dependency is missing: openpyxl") from ex

    warnings: List[str] = []
    estimated_cells = _xlsx_cell_envelope(path, warnings=warnings)
    max_cells = max(int(os.getenv("DOCUMENT_XLSX_MAX_CELLS", "500000")), 1)
    if estimated_cells > max_cells:
        raise DocumentParseError(
            "DOCUMENT_XLSX_CELL_LIMIT_EXCEEDED",
            f"XLSX cell envelope {estimated_cells} exceeds configured limit {max_cells}",
        )

    try:
        formulas = openpyxl.load_workbook(path, data_only=False, read_only=False)
        values = openpyxl.load_workbook(path, data_only=True, read_only=False)
    except Exception as ex:
        raise DocumentParseError("DOCUMENT_XLSX_CORRUPT", f"XLSX is damaged or invalid: {ex}") from ex

    blocks: List[ParsedBlock] = []
    hidden_blocks = 0
    extracted_chars = 0
    max_blocks = max(int(os.getenv("DOCUMENT_XLSX_MAX_BLOCKS", "10000")), 1)
    max_chars = max(int(os.getenv("DOCUMENT_XLSX_MAX_TEXT_CHARS", "1000000")), 1)
    partial_on_limit = _env_bool("DOCUMENT_XLSX_PARTIAL_ON_LIMIT", False)
    limit_reached = False
    for sheet_index, sheet in enumerate(formulas.worksheets, start=1):
        value_sheet = values[sheet.title]
        sheet_visible = sheet.sheet_state == "visible"
        merged_ranges = [str(cell_range) for cell_range in sheet.merged_cells.ranges]
        merged_cells: Dict[str, str] = {}
        for merged_range in sheet.merged_cells.ranges:
            anchor = sheet.cell(merged_range.min_row, merged_range.min_col).coordinate
            for merged_row in range(merged_range.min_row, merged_range.max_row + 1):
                for merged_column in range(merged_range.min_col, merged_range.max_col + 1):
                    merged_cells[sheet.cell(merged_row, merged_column).coordinate] = anchor
        header_by_column: Dict[int, str] = {}
        header_row_index: Optional[int] = None
        for row_index in range(1, sheet.max_row + 1):
            entries: List[str] = []
            formula_cells: Dict[str, str] = {}
            value_cells: Dict[str, str] = {}
            number_formats: Dict[str, str] = {}
            merged_from: Dict[str, str] = {}
            coordinates: List[str] = []
            row_values: Dict[int, str] = {}
            row_visible = sheet_visible and not bool(sheet.row_dimensions[row_index].hidden)
            for column_index in range(1, sheet.max_column + 1):
                cell = sheet.cell(row=row_index, column=column_index)
                cached = value_sheet.cell(row=row_index, column=column_index).value
                anchor_coordinate = merged_cells.get(cell.coordinate)
                if cell.value is None and cached is None and anchor_coordinate:
                    anchor_cell = sheet[anchor_coordinate]
                    anchor_cached = value_sheet[anchor_coordinate].value
                    display_value = anchor_cached if anchor_cached is not None else anchor_cell.value
                    if display_value is not None:
                        merged_from[cell.coordinate] = anchor_coordinate
                        cell = anchor_cell
                        cached = anchor_cached
                elif cell.value is None and cached is None:
                    continue
                coordinate = sheet.cell(row=row_index, column=column_index).coordinate
                coordinates.append(coordinate)
                column_hidden = bool(sheet.column_dimensions[get_column_letter(column_index)].hidden)
                row_visible = row_visible and not column_hidden
                display_value = cached if cached is not None else cell.value
                display_text = _xlsx_display_value(display_value, str(cell.number_format or "General"), cell)
                row_values[column_index] = display_text
                number_formats[coordinate] = str(cell.number_format or "General")
                if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.startswith("=")):
                    formula_cells[coordinate] = str(cell.value)
                    value_cells[coordinate] = display_text if cached is not None else "[not-calculated]"
                    entries.append(f"{coordinate}: formula={cell.value}; value={value_cells[coordinate]}")
                else:
                    value_cells[coordinate] = display_text
                    header = header_by_column.get(column_index, "") if header_row_index is not None else ""
                    prefix = f"{header} ({coordinate})" if header and row_index != header_row_index else coordinate
                    entries.append(f"{prefix}: {display_text}")
            if not entries:
                continue
            if header_row_index is None and row_visible and _looks_like_xlsx_header(row_values):
                header_row_index = row_index
                header_by_column = {column: value for column, value in row_values.items() if value}
            cell_range = f"{coordinates[0]}:{coordinates[-1]}" if len(coordinates) > 1 else coordinates[0]
            text = " | ".join(entries)
            if len(blocks) + 1 > max_blocks:
                if not partial_on_limit:
                    raise DocumentParseError(
                        "DOCUMENT_XLSX_BLOCK_LIMIT_EXCEEDED",
                        f"XLSX structured blocks exceed configured limit {max_blocks}",
                    )
                warnings.append(f"partial:block_limit:{sheet.title}!{cell_range}")
                limit_reached = True
                break
            remaining_chars = max_chars - extracted_chars
            if len(text) > remaining_chars:
                if not partial_on_limit:
                    raise DocumentParseError(
                        "DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED",
                        f"XLSX extracted text exceeds configured limit {max_chars}",
                    )
                warnings.append(f"partial:text_limit:{sheet.title}!{cell_range}")
                limit_reached = True
                break
            extracted_chars += len(text)
            if not row_visible:
                hidden_blocks += 1
            blocks.append(
                ParsedBlock(
                    block_id=_block_id(f"sheet-{sheet_index}-row", row_index, text),
                    block_type="sheet_row",
                    text=text,
                    sheet_name=sheet.title,
                    cell_range=cell_range,
                    visible=row_visible,
                    metadata={
                        "sheet_index": sheet_index,
                        "row_index": row_index,
                        "sheet_state": sheet.sheet_state,
                        "formulas": formula_cells,
                        "display_values": value_cells,
                        "number_formats": number_formats,
                        "merged_ranges": merged_ranges,
                        "merged_from": merged_from,
                        "header_row_index": header_row_index,
                        "headers": {
                            get_column_letter(column): header
                            for column, header in header_by_column.items()
                        },
                    },
                )
            )
        if limit_reached:
            break
    workbook_manifest = _xlsx_workbook_manifest(formulas)
    return ParsedDocument(
        file_type="xlsx",
        blocks=tuple(blocks),
        parser_name="openpyxl",
        metadata={
            "sheet_count": len(formulas.worksheets),
            "hidden_block_count": hidden_blocks,
            "workbook_manifest": workbook_manifest,
            "parse_status": "partial" if warnings else "complete",
        },
        warnings=tuple(warnings),
    )


def _xlsx_workbook_manifest(workbook: Any) -> Dict[str, Any]:
    """Extract workbook semantics that row text cannot represent faithfully."""
    sheets: List[Dict[str, Any]] = []
    for sheet in workbook.worksheets:
        tables = []
        for table in sheet.tables.values():
            tables.append({
                "name": str(getattr(table, "name", "") or getattr(table, "displayName", "")),
                "ref": str(getattr(table, "ref", "") or ""),
            })
        conditional_ranges = [str(value) for value in getattr(sheet.conditional_formatting, "_cf_rules", {}).keys()]
        validations = [
            {
                "type": str(getattr(validation, "type", "") or ""),
                "ranges": str(getattr(validation, "sqref", "") or ""),
            }
            for validation in getattr(getattr(sheet, "data_validations", None), "dataValidation", [])
        ]
        charts = [
            {
                "type": type(chart).__name__,
                "title": str(getattr(chart, "title", "") or "")[:200],
                "anchor": _xlsx_anchor(getattr(chart, "anchor", None)),
            }
            for chart in getattr(sheet, "_charts", [])
        ]
        images = [
            {
                "type": type(image).__name__,
                "anchor": _xlsx_anchor(getattr(image, "anchor", None)),
            }
            for image in getattr(sheet, "_images", [])
        ]
        sheets.append({
            "name": sheet.title,
            "state": sheet.sheet_state,
            "used_range": str(sheet.calculate_dimension()),
            "max_row": int(sheet.max_row or 0),
            "max_column": int(sheet.max_column or 0),
            "merged_ranges": [str(value) for value in sheet.merged_cells.ranges],
            "tables": tables,
            "auto_filter": str(getattr(sheet.auto_filter, "ref", "") or ""),
            "hidden_rows": [int(index) for index, dimension in sheet.row_dimensions.items() if dimension.hidden],
            "hidden_columns": [str(index) for index, dimension in sheet.column_dimensions.items() if dimension.hidden],
            "protected": bool(getattr(sheet.protection, "sheet", False)),
            "data_validations": validations,
            "conditional_formatting": conditional_ranges,
            "formula_count": sum(
                1 for row in sheet.iter_rows() for cell in row
                if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.startswith("="))
            ),
            "charts": charts,
            "images": images,
        })
    defined_names = []
    for name, definition in workbook.defined_names.items():
        defined_names.append({
            "name": str(name),
            "value": str(getattr(definition, "attr_text", "") or ""),
            "hidden": bool(getattr(definition, "hidden", False)),
        })
    return {
        "schema_version": "workbook-manifest-v1",
        "sheets": sheets,
        "defined_names": defined_names,
    }


def _xlsx_anchor(anchor: Any) -> str:
    marker = getattr(anchor, "_from", None)
    if marker is None:
        return str(anchor) if isinstance(anchor, str) else ""
    try:
        from openpyxl.utils import get_column_letter
        return f"{get_column_letter(int(marker.col) + 1)}{int(marker.row) + 1}"
    except Exception:
        return ""


def _looks_like_xlsx_header(values: Dict[int, str]) -> bool:
    nonempty = [value.strip() for value in values.values() if value.strip()]
    if not nonempty:
        return False
    textual = sum(not re.fullmatch(r"[-+]?\d[\d,.%$¥￥€£ ]*", value) for value in nonempty)
    return textual / len(nonempty) >= 0.6


def _xlsx_display_value(value: Any, number_format: str, cell: Any = None) -> str:
    """Return a stable human-facing value while retaining its Excel format metadata."""
    if value is None:
        return ""
    if isinstance(value, (datetime, date, datetime_time)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        if getattr(cell, "is_date", False):
            return str(value)
        clean_format = number_format.split(";", 1)[0]
        if clean_format.lower() == "general":
            return str(value)
        if "%" in clean_format:
            decimals = len(re.search(r"\.([0#]+)", clean_format).group(1)) if re.search(r"\.([0#]+)", clean_format) else 0
            return f"{value * 100:.{decimals}f}%"
        decimal_match = re.search(r"\.([0#]+)", clean_format)
        decimals = len(decimal_match.group(1)) if decimal_match else 0
        grouped = "," in clean_format
        rendered = f"{value:,.{decimals}f}" if grouped else f"{value:.{decimals}f}"
        currency = next((symbol for symbol in ("￥", "¥", "$", "€", "£") if symbol in clean_format), "")
        return f"{currency}{rendered}"
    return str(value)


def _xlsx_has_visuals(path: Path) -> bool:
    try:
        import openpyxl

        workbook = openpyxl.load_workbook(path, data_only=False, read_only=False)
        return any(sheet._images or sheet._charts for sheet in workbook.worksheets)
    except Exception:
        return False


def _xlsx_visual_images(
    path: Path,
    render_worksheets: bool,
) -> List[Tuple[str, bytes, Optional[str]]]:
    """Collect embedded images and, when available, rendered worksheet pages."""
    visuals: List[Tuple[str, bytes, Optional[str]]] = []
    try:
        import openpyxl
        from PIL import Image

        workbook = openpyxl.load_workbook(path, data_only=False, read_only=False)
        for sheet in workbook.worksheets:
            for index, image in enumerate(sheet._images, start=1):
                raw = image._data()
                with Image.open(io.BytesIO(raw)) as source_image:
                    output = io.BytesIO()
                    source_image.convert("RGB").save(output, format="PNG")
                anchor = getattr(getattr(image, "anchor", None), "_from", None)
                coordinate = (
                    f"{getattr(anchor, 'col', 0) + 1}-{getattr(anchor, 'row', 0) + 1}"
                    if anchor is not None else str(index)
                )
                visuals.append((f"{sheet.title}-image-{coordinate}", output.getvalue(), sheet.title))
    except Exception:
        logger.warning("document.xlsx.embedded_image_extract_failed path=%s", path, exc_info=True)

    if render_worksheets:
        visuals.extend(_render_xlsx_worksheets(path))
    return visuals


def _render_xlsx_worksheets(path: Path) -> List[Tuple[str, bytes, Optional[str]]]:
    """Render worksheets through LibreOffice when present; development image provides it."""
    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        logger.warning("document.xlsx.renderer_unavailable path=%s", path)
        return []
    try:
        workspace = path.parent / ".work"
        workspace.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="xlsx-render-", dir=workspace) as directory:
            completed = subprocess.run(
                [
                    executable,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    directory,
                    str(path),
                ],
                check=False,
                capture_output=True,
                timeout=max(int(os.getenv("DOCUMENT_XLSX_RENDER_TIMEOUT_SECONDS", "60")), 5),
            )
            pdf_path = Path(directory) / f"{path.stem}.pdf"
            if completed.returncode != 0 or not pdf_path.exists():
                logger.warning(
                    "document.xlsx.render_failed path=%s returncode=%s stderr=%s",
                    path,
                    completed.returncode,
                    completed.stderr.decode("utf-8", errors="replace")[:400],
                )
                return []
            from pypdf import PdfReader

            page_count = len(PdfReader(str(pdf_path)).pages)
            return [
                (f"worksheet-page-{page_number}", _render_pdf_page(pdf_path, page_number), None)
                for page_number in range(1, page_count + 1)
            ]
    except Exception:
        logger.warning("document.xlsx.render_exception path=%s", path, exc_info=True)
        return []


_XLSX_DIMENSION_RE = re.compile(
    rb'<dimension\b[^>]*\bref="\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?"'
)


def _xlsx_cell_envelope(path: Path, *, warnings: Optional[List[str]] = None) -> int:
    """Return a cheap upper bound for cells addressed by all worksheet dimensions."""
    try:
        from openpyxl.utils.cell import column_index_from_string

        total = 0
        max_worksheet_xml_bytes = max(
            int(os.getenv("DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES", "8000000")),
            1,
        )
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            total_uncompressed = sum(info.file_size for info in infos)
            max_uncompressed = max(
                int(os.getenv("DOCUMENT_XLSX_MAX_UNCOMPRESSED_BYTES", "268435456")), 1
            )
            if total_uncompressed > max_uncompressed:
                raise DocumentParseError(
                    "DOCUMENT_XLSX_UNCOMPRESSED_LIMIT_EXCEEDED",
                    f"XLSX uncompressed size {total_uncompressed} exceeds configured limit {max_uncompressed}",
                )
            max_ratio = max(float(os.getenv("DOCUMENT_XLSX_MAX_COMPRESSION_RATIO", "200")), 1.0)
            for info in infos:
                ratio = info.file_size / max(info.compress_size, 1)
                if info.file_size > 1024 * 1024 and ratio > max_ratio:
                    raise DocumentParseError(
                        "DOCUMENT_XLSX_COMPRESSION_RATIO_EXCEEDED",
                        f"XLSX member {info.filename} compression ratio {ratio:.1f} exceeds {max_ratio:.1f}",
                    )
            worksheet_names = (
                name
                for name in archive.namelist()
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
            )
            for name in worksheet_names:
                worksheet_xml_bytes = archive.getinfo(name).file_size
                if worksheet_xml_bytes > max_worksheet_xml_bytes:
                    if not _env_bool("DOCUMENT_XLSX_PARTIAL_ON_LIMIT", False):
                        raise DocumentParseError(
                            "DOCUMENT_XLSX_WORKSHEET_XML_LIMIT_EXCEEDED",
                            "XLSX worksheet XML size "
                            f"{worksheet_xml_bytes} exceeds configured limit {max_worksheet_xml_bytes}",
                        )
                    if warnings is not None:
                        warnings.append(
                            f"large_worksheet_xml:{name}:{worksheet_xml_bytes}>{max_worksheet_xml_bytes}"
                        )
                with archive.open(name) as worksheet:
                    header = worksheet.read(16384)
                match = _XLSX_DIMENSION_RE.search(header)
                if not match:
                    continue
                start_column = column_index_from_string(match.group(1).decode("ascii"))
                start_row = int(match.group(2))
                end_column = column_index_from_string((match.group(3) or match.group(1)).decode("ascii"))
                end_row = int(match.group(4) or match.group(2))
                total += max(end_column - start_column + 1, 0) * max(end_row - start_row + 1, 0)
        return total
    except DocumentParseError:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as ex:
        raise DocumentParseError("DOCUMENT_XLSX_CORRUPT", f"XLSX is damaged or invalid: {ex}") from ex


def _pdf_ocr_dpi() -> int:
    return max(int(os.getenv("PDF_OCR_DPI", "200")), 72)


def _render_pdf_page(path: Path, page_number: int) -> bytes:
    try:
        import pypdfium2 as pdfium
    except ImportError as ex:
        raise DocumentParseError(
            "DOCUMENT_PDF_RENDERER_UNAVAILABLE",
            "PDF OCR renderer dependency is missing: pypdfium2",
        ) from ex
    try:
        pdf = pdfium.PdfDocument(str(path))
        page = pdf[page_number - 1]
        bitmap = page.render(scale=_pdf_ocr_dpi() / 72.0)
        image = bitmap.to_pil()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        page.close()
        pdf.close()
        return buffer.getvalue()
    except DocumentParseError:
        raise
    except Exception as ex:
        raise DocumentParseError("DOCUMENT_PDF_RENDER_FAILED", f"Failed to render PDF page {page_number}: {ex}") from ex


def _effective_chars(text: str) -> str:
    return "".join(char for char in text if not char.isspace())


def _page_text(blocks: Sequence[ParsedBlock], page_number: int) -> str:
    return "\n".join(block.text for block in blocks if block.page_number == page_number)


def _clean_lines(values: Iterable[Any]) -> List[str]:
    return [str(value).strip() for value in values if str(value).strip()]
