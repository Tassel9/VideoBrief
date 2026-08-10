# BUGFIX: WPS Opens Generated DOCX As Blank Despite XML Text

## Symptom

After fixing the frontend download origin, the newly downloaded `.docx` was a real OOXML package (~38 KB), but WPS still displayed a blank page.

## Evidence

- The latest downloaded file was no longer Vite HTML.
- `word/document.xml` contained 47 text nodes and about 1.2K visible text characters.
- `python-docx` could read the title, headings, paragraphs, bullets, and tables.
- LibreOffice visual rendering could not be run on this machine because `soffice` is not installed.

## Root Cause

The export engine relied too much on inherited Word styles for visible text formatting. In WPS, that path can render as a blank page even when the text exists in `word/document.xml`.

## Fix

- Set style fonts with explicit `w:ascii`, `w:hAnsi`, `w:eastAsia`, and `w:cs` values.
- Remove theme font attributes from the styles touched by the exporter.
- Add direct run-level font and black color formatting for headings, body paragraphs, lists, code blocks, and table cells.
- Export Markdown tables as a plain `Table Grid` table with explicit cell run formatting.
- Convert simple `**bold**` Markdown spans into real bold runs instead of writing raw markers into the DOCX.

## Verification

- `python -m pytest tests/test_export_engine.py::TestExportEngine::test_export_docx tests/test_export_engine.py::TestExportEngine::test_export_docx_writes_direct_visible_run_formatting tests/test_generated_file_validation.py -q`
- Generated `output/_codex_wps_visible_probe.docx` and inspected `word/document.xml`; all visible text runs had direct formatting.

## Known Local Test Limitation

`tests/test_export_engine.py` as a whole still includes the existing PDF export test, which fails in the current environment because `reportlab` is not installed. This is unrelated to the DOCX/WPS fix.

