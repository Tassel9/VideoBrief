"""多格式文档导出引擎（ED-P0 / R-ED01）

支持将 Markdown 内容导出为 DOCX、PDF、HTML、MD、TXT。
默认格式为 DOCX。
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf":  "application/pdf",
    "html": "text/html; charset=utf-8",
    "md":   "text/markdown; charset=utf-8",
    "txt":  "text/plain; charset=utf-8",
}

DEFAULT_FORMAT = "docx"

# PDF 中文字体回退链（按平台自动选择）
_PDF_FONT_FAMILY = os.getenv(
    "EXPORT_PDF_FONT_FAMILY",
    "Microsoft YaHei,SimSun,Noto Sans CJK SC,sans-serif",
)


def _set_cjk_font(style, font_name: str, font_size=None) -> None:
    """设置样式的西文和东亚字体，确保中文正常渲染。

    python-docx 的 style.font.name 只设置 w:ascii / w:hAnsi，
    中文需要额外设置 w:eastAsia 属性。
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    style.font.name = font_name
    if font_size is not None:
        style.font.size = font_size

    # 通过 XML 设置东亚字体到 style 的 rPr
    rPr = style.element.find(qn("w:rPr"))
    if rPr is None:
        rPr = OxmlElement("w:rPr")
        style.element.append(rPr)
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        rFonts.attrib.pop(qn(attr), None)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rFonts.set(qn(attr), font_name)

    color = rPr.find(qn("w:color"))
    if color is None:
        color = OxmlElement("w:color")
        rPr.append(color)
    color.set(qn("w:val"), "000000")


def _set_run_cjk_font(run, font_name: str, font_size=None, *, bold: Optional[bool] = None) -> None:
    """Set direct run formatting so WPS does not depend on inherited styles."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run.font.name = font_name
    if font_size is not None:
        run.font.size = font_size
    if bold is not None:
        run.bold = bold

    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        rFonts.attrib.pop(qn(attr), None)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rFonts.set(qn(attr), font_name)

    color = rPr.find(qn("w:color"))
    if color is None:
        color = OxmlElement("w:color")
        rPr.append(color)
    color.set(qn("w:val"), "000000")


class ExportEngine:
    """多格式文档导出引擎。"""

    def export(
        self,
        content: str,
        fmt: str = DEFAULT_FORMAT,
        title: str = "Document",
        output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """将 Markdown 内容导出为指定格式。

        Args:
            content: Markdown 源文本
            fmt: 目标格式 (docx|pdf|html|md|txt)
            title: 文档标题
            output_path: 输出路径（可选，默认 ./output/{title}.{fmt}）

        Returns:
            {"success": bool, "path": str, "format": str, "size": int, "mime_type": str}
        """
        if fmt not in SUPPORTED_FORMATS:
            available = ", ".join(SUPPORTED_FORMATS)
            return {
                "success": False, "format": fmt,
                "message": f"不支持的格式: {fmt}。可用: {available}",
            }

        handler = getattr(self, f"_export_{fmt}", None)
        if handler is None:
            return {"success": False, "format": fmt, "message": f"格式 {fmt} 未实现"}

        try:
            result = handler(content, title, output_path)
            result["mime_type"] = SUPPORTED_FORMATS[fmt]
            return result
        except ImportError as e:
            return {"success": False, "format": fmt,
                    "message": f"缺少依赖库: {e}"}
        except Exception as e:
            logger.error(f"导出 {fmt} 失败: {e}")
            return {"success": False, "format": fmt, "message": f"导出失败: {e}"}

    # ── DOCX ───────────────────────────────────────────────────────────

    def _add_docx_heading(self, doc: Any, text: str, level: int, font_name: str) -> Any:
        from docx.shared import Pt

        sizes = {1: Pt(16), 2: Pt(14), 3: Pt(12), 4: Pt(11)}
        paragraph = doc.add_heading("", level=level)
        self._add_docx_runs(paragraph, text, font_name, sizes.get(level, Pt(11)), bold=True)
        return paragraph

    def _add_docx_paragraph(
        self,
        doc: Any,
        text: str,
        font_name: str,
        *,
        style: Optional[str] = None,
        font_size=None,
    ) -> Any:
        paragraph = doc.add_paragraph(style=style) if style else doc.add_paragraph()
        self._add_docx_runs(paragraph, text, font_name, font_size)
        return paragraph

    def _add_docx_runs(
        self,
        paragraph: Any,
        text: str,
        font_name: str,
        font_size=None,
        *,
        bold: bool = False,
    ) -> None:
        # Keep a tiny inline Markdown subset so exported text is visible and readable.
        parts = re.split(r"(\*\*[^*]+\*\*)", text)
        for part in parts:
            if not part:
                continue
            is_bold = part.startswith("**") and part.endswith("**")
            run_text = part[2:-2] if is_bold else part
            run = paragraph.add_run(run_text)
            _set_run_cjk_font(run, font_name, font_size, bold=bold or is_bold)

    def _export_docx(
        self, content: str, title: str, output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Markdown → DOCX。"""
        from docx import Document
        from docx.shared import Pt

        doc = Document()
        docx_font = "Microsoft YaHei"

        # ── 设置默认字体（含东亚字体，确保中文正常显示）──────────────
        _set_cjk_font(doc.styles["Normal"], "微软雅黑", Pt(11))
        for level in range(1, 5):
            try:
                heading_style = doc.styles[f"Heading {level}"]
                _set_cjk_font(heading_style, "微软雅黑")
            except KeyError:
                pass

        self._add_docx_heading(doc, title, 1, docx_font)

        lines = content.split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]

            if line.startswith("```"):
                code_lines = []
                i += 1
                while i < len(lines) and not lines[i].startswith("```"):
                    code_lines.append(lines[i])
                    i += 1
                p = doc.add_paragraph()
                run = p.add_run("\n".join(code_lines))
                _set_run_cjk_font(run, "Consolas", Pt(9))
                i += 1
                continue

            if line.startswith("# ") and not line.startswith("## "):
                self._add_docx_heading(doc, line[2:], 1, docx_font)
            elif line.startswith("## ") and not line.startswith("### "):
                self._add_docx_heading(doc, line[3:], 2, docx_font)
            elif line.startswith("### ") and not line.startswith("#### "):
                self._add_docx_heading(doc, line[4:], 3, docx_font)
            elif line.startswith("#### "):
                self._add_docx_heading(doc, line[5:], 4, docx_font)
            elif line.strip().startswith("- ") or line.strip().startswith("* "):
                text = re.sub(r"^\s*[-*]\s+", "", line)
                self._add_docx_paragraph(doc, text, docx_font, style="List Bullet", font_size=Pt(11))
            elif "|" in line and i + 1 < len(lines) and "---" in lines[i + 1]:
                table_lines = self._extract_table(lines, i)
                if table_lines:
                    self._add_docx_table(doc, table_lines)
                i += len(table_lines)
                continue
            elif not line.strip():
                doc.add_paragraph("")
            else:
                self._add_docx_paragraph(doc, line, docx_font, font_size=Pt(11))
            i += 1

        output_path = output_path or Path(f"./output/{title}.docx")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(output_path))
        return {"success": True, "path": str(output_path), "format": "docx",
                "size": output_path.stat().st_size}

    # ── PDF ────────────────────────────────────────────────────────────

    def _export_pdf(
        self, content: str, title: str, output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Markdown → PDF（使用 reportlab）。"""
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Preformatted
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.enums import TA_LEFT

        output_path = output_path or Path(f"./output/{title}.pdf")
        output_path.parent.mkdir(parents=True, exist_ok=True)

        # 尝试注册中文字体
        _register_chinese_fonts()

        doc = SimpleDocTemplate(
            str(output_path), pagesize=A4,
            leftMargin=20 * mm, rightMargin=20 * mm,
            topMargin=20 * mm, bottomMargin=20 * mm,
        )

        styles = getSampleStyleSheet()
        body_style = ParagraphStyle(
            "ChineseBody", parent=styles["Normal"],
            fontName="ChineseFont" if _has_chinese_font() else "Helvetica",
            fontSize=11, leading=18, spaceAfter=6,
        )
        h1_style = ParagraphStyle(
            "ChineseH1", parent=styles["Heading1"],
            fontName="ChineseFont" if _has_chinese_font() else "Helvetica-Bold",
            fontSize=18, leading=24, spaceAfter=12,
        )
        h2_style = ParagraphStyle(
            "ChineseH2", parent=styles["Heading2"],
            fontName="ChineseFont" if _has_chinese_font() else "Helvetica-Bold",
            fontSize=14, leading=20, spaceAfter=10,
        )
        code_style = ParagraphStyle(
            "Code", parent=styles["Code"],
            fontName="Courier", fontSize=9, leading=12,
            backColor="#f5f5f5", leftIndent=10,
        )

        story = [Paragraph(title, h1_style), Spacer(1, 6)]

        for line in content.split("\n"):
            stripped = line.strip()
            if not stripped:
                story.append(Spacer(1, 8))
            elif stripped.startswith("# ") and not stripped.startswith("## "):
                story.append(Paragraph(stripped[2:], h1_style))
            elif stripped.startswith("## ") and not stripped.startswith("### "):
                story.append(Paragraph(stripped[3:], h2_style))
            elif stripped.startswith("```"):
                continue  # 代码块在 DOCX 中处理，PDF 简化跳过标记行
            elif stripped.startswith("- ") or stripped.startswith("* "):
                text = "• " + re.sub(r"^\s*[-*]\s+", "", stripped)
                story.append(Paragraph(text, body_style))
            else:
                story.append(Paragraph(stripped, body_style))

        doc.build(story)
        return {"success": True, "path": str(output_path), "format": "pdf",
                "size": output_path.stat().st_size}

    # ── HTML ───────────────────────────────────────────────────────────

    def _export_html(
        self, content: str, title: str, output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Markdown → 单文件 HTML。"""
        try:
            import markdown
            md = markdown.Markdown(extensions=["tables", "fenced_code"])
            body = md.convert(content)
        except ImportError:
            body = content.replace("\n", "<br>\n")

        html = f"""<!DOCTYPE html><html lang="zh-CN">
<head><meta charset="utf-8"><title>{title}</title>
<style>
body{{font-family:"{_PDF_FONT_FAMILY}";max-width:800px;margin:40px auto;padding:0 20px;line-height:1.8}}
pre,code{{background:#f5f5f5;padding:12px;border-radius:4px;overflow-x:auto;font-family:Consolas,monospace}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ddd;padding:8px;text-align:left}}
h1{{font-size:1.8em}}h2{{font-size:1.4em}}h3{{font-size:1.1em}}
img{{max-width:100%}}
</style></head>
<body><h1>{title}</h1>{body}</body></html>"""

        output_path = output_path or Path(f"./output/{title}.html")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(html, encoding="utf-8")
        return {"success": True, "path": str(output_path), "format": "html",
                "size": output_path.stat().st_size}

    # ── MD ─────────────────────────────────────────────────────────────

    def _export_md(
        self, content: str, title: str, output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """直接输出 Markdown 原文。"""
        output_path = output_path or Path(f"./output/{title}.md")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")
        return {"success": True, "path": str(output_path), "format": "md",
                "size": output_path.stat().st_size}

    # ── TXT ────────────────────────────────────────────────────────────

    def _export_txt(
        self, content: str, title: str, output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """去除 Markdown 标记，纯文本输出。"""
        text = content
        text = re.sub(r"^#{1,4}\s+", "", text, flags=re.MULTILINE)
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
        text = re.sub(r"\*(.+?)\*", r"\1", text)
        text = re.sub(r"`(.+?)`", r"\1", text)
        text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)

        output_path = output_path or Path(f"./output/{title}.txt")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
        return {"success": True, "path": str(output_path), "format": "txt",
                "size": output_path.stat().st_size}

    # ── 辅助方法 ───────────────────────────────────────────────────────

    def _extract_table(self, lines: List[str], start: int) -> List[str]:
        """从 Markdown 中提取表格行（含表头+分隔行+数据行）。"""
        table_lines = []
        for i in range(start, len(lines)):
            line = lines[i]
            if "|" in line:
                table_lines.append(line)
            else:
                break
        return table_lines if len(table_lines) >= 2 else []

    def _add_docx_table(self, doc: Any, table_lines: List[str]) -> None:
        """向 DOCX 文档添加表格。"""
        from docx.shared import Pt

        rows = [[cell.strip() for cell in row.split("|")[1:-1]]
                for row in table_lines if "---" not in row]
        if len(rows) < 2:
            return

        table = doc.add_table(rows=len(rows), cols=len(rows[0]))
        table.style = "Table Grid"
        font_name = "Microsoft YaHei"

        for i, row_data in enumerate(rows):
            for j, cell_text in enumerate(row_data):
                cell = table.cell(i, j)
                cell.text = cell_text
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        _set_run_cjk_font(run, font_name, Pt(10), bold=(i == 0))


# ── 中文字体注册（PDF 专用）────────────────────────────────────────────

_chinese_font_registered = False


def _has_chinese_font() -> bool:
    return _chinese_font_registered


def _register_chinese_fonts() -> None:
    """尝试注册系统可用的中文字体。"""
    global _chinese_font_registered
    if _chinese_font_registered:
        return

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    font_paths = [
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        # Linux
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
    ]

    for fp in font_paths:
        if os.path.isfile(fp):
            try:
                pdfmetrics.registerFont(TTFont("ChineseFont", fp))
                _chinese_font_registered = True
                logger.info(f"PDF 中文字体已注册: {fp}")
                return
            except Exception:
                continue

    logger.warning("未找到中文字体文件，PDF 中文可能显示为空白")


# ── 模块级单例 ──────────────────────────────────────────────────────────

_engine: Optional[ExportEngine] = None


def get_export_engine() -> ExportEngine:
    global _engine
    if _engine is None:
        _engine = ExportEngine()
    return _engine


def extract_generated_file(traces: list) -> Optional[Dict[str, Any]]:
    """从工具调用轨迹中提取生成的文件下载信息。

    优先找 export_document（支持多格式转换），回退到 write_document（直接下载源文件）。
    支持 dict/list/JSON/纯文本等多种 observation 格式。
    """
    import ast, re as _re
    import json as _json

    if not traces:
        return None

    def _parse_result(trace: Any) -> Optional[Dict[str, Any]]:
        raw = getattr(trace, "result_data", None)
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            for parser in (_json.loads, ast.literal_eval):
                try:
                    parsed = parser(raw)
                    if isinstance(parsed, dict):
                        return parsed
                    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        return parsed[0]
                except Exception:
                    pass
        obs = getattr(trace, "observation", "")
        if isinstance(obs, dict):
            return obs
        if isinstance(obs, str):
            for parser in (_json.loads, ast.literal_eval):
                try:
                    parsed = parser(obs)
                    if isinstance(parsed, dict):
                        return parsed
                    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        return parsed[0]
                except Exception:
                    pass
            m = _re.search(r'(?:output[/\\][^\s,.]+(?:\.\w+))', obs)
            if m:
                path = m.group(0)
                suffix = Path(path).suffix.lower()
                fmt_map = {".docx": "docx", ".pdf": "pdf", ".html": "html", ".md": "md", ".txt": "txt"}
                return {"success": True, "path": path, "format": fmt_map.get(suffix, suffix.lstrip("."))}
        return None

    def _unwrap(data: dict) -> Optional[Dict[str, Any]]:
        inner = data.get("data") if isinstance(data.get("data"), dict) else None
        return inner if inner else data

    def _build(info: Dict[str, Any], fmt: str) -> Dict[str, Any]:
        path = info.get("path", "")
        filename = Path(path).name
        return {
            "filename": filename,
            "format": fmt,
            "size": info.get("size", 0),
            "download_url": f"/documents/download/{filename}",
            "mime_type": info.get("mime_type", ""),
        }

    for trace in reversed(traces):
        if getattr(trace, "tool_name", "") != "export_document":
            continue
        if not getattr(trace, "success", False):
            continue
        data = _parse_result(trace)
        if not isinstance(data, dict):
            continue
        info = _unwrap(data)
        if info.get("success") and info.get("path"):
            return _build(info, info.get("format", "docx"))

    for trace in reversed(traces):
        if getattr(trace, "tool_name", "") != "write_document":
            continue
        if not getattr(trace, "success", False):
            continue
        data = _parse_result(trace)
        if not isinstance(data, dict):
            continue
        info = _unwrap(data)
        path = info.get("path", "")
        if path:
            suffix = Path(path).suffix.lower()
            fmt_map = {".md": "md", ".txt": "txt", ".html": "html"}
            return _build({"path": path, "success": True}, fmt_map.get(suffix, suffix.lstrip(".") or "md"))

    return None
