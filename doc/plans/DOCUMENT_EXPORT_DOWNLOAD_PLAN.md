# DocFlow 文档导出与下载 — 实施方案

日期：2026-06-16

> 文档定位：DocFlow "文档导出与下载" 的详细实施方案，包含阶段划分、技术选型、文件级改动清单和测试策略。
> 何时阅读：开始实施 R-ED01 ~ R-ED05 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/DOCUMENT_EXPORT_DOWNLOAD_REQUIREMENT.md`。
> 前置依赖：DG Phase 0 已完成（`FILE_TOOLS_ENABLED=1` 时可用）。

---

## 0. 2026-06-16 执行状态

本方案的 ED-P0 已实现，并在 2026-06-16 针对“生成后下载的 DOCX 在 WPS 中为空白”完成专项加固：

- `api/main.py`：`generated_file` 生成前增加最终正文质量门，避免把导出摘要、大纲或结构说明误当成最终文档。
- `frontend/src/components/DownloadCard.tsx`：下载 URL 从相对路径解析为后端 API origin，避免前端 Vite 返回 `index.html`。
- `tools/export_engine.py`：DOCX 导出对标题、正文、列表、代码块、表格单元格写入直接 run 级 `w:rFonts`、`w:eastAsia`、`w:color=000000`；Markdown `**bold**` 转为真实加粗 run；表格使用 `Table Grid`。
- `tests/test_export_engine.py`、`frontend/src/components/DownloadCard.test.tsx`：补齐下载和 DOCX 可见格式回归测试。
- Docker 运行时：已同步 `api/main.py`、`tools/file_tools.py`、`tools/export_engine.py`、`skills/document-generation/SKILL.md` 到 `docflow-app` 并重启，下载端点探针复检 `missing_direct_format=[]`。

后续 ED-P1 继续保留：格式选择器、PDF/HTML 质量增强、图片/公式支持、LibreOffice/Word/WPS 自动渲染验收。

## 1. 总体策略

### 1.1 实施原则

1. **最小增量**：在现有 `export_document` 和 `ChatResponse` 上增量扩展，不重写。
2. **安全优先**：下载端点复用现有 `require_user` 鉴权 + `_resolve_path` 路径穿越防护。
3. **渐进格式**：P0 先确保 DOCX + PDF + 下载闭环；P1 补 HTML/MD/TXT + 格式选择器 + 质量打磨。
4. **前端复用**：下载卡片复用现有 `TraceSummary` 气泡下方扩展区域的 UI 模式，不引入新组件范式。

### 1.2 阶段划分

```text
Phase ED-0   ✅ 已完成并加固    P0 最小可下载闭环   (R-ED01 P0部分 + R-ED02 + R-ED03)
Phase ED-1   🔴 未开始/待增强    P1 格式扩展与质量    (R-ED01 P1部分 + R-ED04 + R-ED05)
```

### 1.3 与现有 DG Plan 的关系

本方案是对 `DOCUMENT_GENERATION_PLAN.md` 的横向补充，不重复也不替换 DG Phase 0-3。

```text
DG Phase 0 ✅  文件工具5件 + 权限门 + Hook
DG Phase 1 🟡  压缩/恢复/子Agent/自规划
    └─ 本方案 Phase ED-0  ──→  多格式导出 + 下载API + 前端卡片
    └─ 本方案 Phase ED-1  ──→  格式选择器 + 质量保障
DG Phase 2 🔴  任务系统/后台/协议/隔离
DG Phase 3 🔴  Cron/团队/外部集成
```

---

## 2. Phase ED-0：最小可下载闭环

**对应需求**：R-ED01（P0 部分：DOCX + PDF）、R-ED02、R-ED03
**目标**：用户生成文档后，对话框中看到下载卡片，点击即可下载 DOCX 或 PDF。

### 2.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 重写 | `tools/file_tools.py` → `tools/export_engine.py` | 新建多格式导出引擎，原 `export_document` 改为调用新引擎 |
| 修改 | `tools/file_tools.py` | `export_document()` 支持多 `fmt` 参数 |
| 修改 | `api/main.py` | 新增 `GET /documents/download/{filename}` 端点 |
| 修改 | `api/main.py` | `ChatResponse` 模型新增 `generated_file` 字段 |
| 修改 | `api/main.py` | lifespan 中注册新 `export_document` 工具规格 |
| 新增 | `frontend/src/components/DownloadCard.tsx` | 下载卡片组件 |
| 修改 | `frontend/src/App.tsx` | 消息气泡下方渲染 DownloadCard |
| 修改 | `frontend/src/api/docflow.ts` | `ChatResponse` 类型新增 `generated_file` |
| 新增 | `tests/test_export_engine.py` | 导出引擎单元测试 |
| 修改 | `tests/test_file_tools.py` | 增加多格式导出测试用例 |
| 新增 | `tests/test_download_api.py` | 下载端点测试 |

### 2.2 核心设计：多格式导出引擎

```python
# tools/export_engine.py — 新建

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Any, Optional, List

logger = logging.getLogger(__name__)

# 支持的导出格式及其 MIME 类型
SUPPORTED_FORMATS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf":  "application/pdf",
    "html": "text/html; charset=utf-8",
    "md":   "text/markdown; charset=utf-8",
    "txt":  "text/plain; charset=utf-8",
}

class ExportEngine:
    """多格式文档导出引擎。"""

    def __init__(self):
        self._check_dependencies()

    def _check_dependencies(self):
        """检查各格式的底层库是否可用。"""
        self._has_docx = False
        self._has_pdf = False
        try:
            from docx import Document  # noqa: F401
            self._has_docx = True
        except ImportError:
            pass
        try:
            import weasyprint  # noqa: F401
            self._has_pdf = True
        except ImportError:
            pass

    def export(self, content: str, fmt: str, title: str = "Document",
               output_path: Optional[Path] = None) -> Dict[str, Any]:
        """将 Markdown 内容导出为指定格式。

        Args:
            content: Markdown 源文本
            fmt: 目标格式 (docx|pdf|html|md|txt)
            title: 文档标题
            output_path: 输出路径（可选，默认自动生成）

        Returns:
            {"success": bool, "path": str, "format": str, "size": int, "mime_type": str}
        """
        if fmt not in SUPPORTED_FORMATS:
            return {"success": False, "format": fmt, "message":
                    f"不支持的格式: {fmt}。可用: {', '.join(SUPPORTED_FORMATS)}"}

        handler = getattr(self, f"_export_{fmt}", None)
        if handler is None:
            return {"success": False, "format": fmt, "message": f"格式 {fmt} 未实现"}

        try:
            result = handler(content, title, output_path)
            result["mime_type"] = SUPPORTED_FORMATS[fmt]
            return result
        except Exception as e:
            logger.error(f"导出 {fmt} 失败: {e}")
            return {"success": False, "format": fmt, "message": f"导出失败: {e}"}
```

### 2.3 DOCX 导出增强

```python
def _export_docx(self, content: str, title: str,
                 output_path: Optional[Path]) -> Dict[str, Any]:
    """Markdown → DOCX，支持 Heading 1-4、列表、表格、代码块。"""
    from docx import Document
    from docx.shared import Pt, Inches, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()

    # 设置默认字体
    style = doc.styles['Normal']
    font = style.font
    font.name = '微软雅黑'
    font.size = Pt(11)

    # 解析 Markdown 行并写入
    lines = content.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]

        # 标题
        if line.startswith("# ") and not line.startswith("## "):
            p = doc.add_heading(line[2:], level=1)
        elif line.startswith("## ") and not line.startswith("### "):
            p = doc.add_heading(line[3:], level=2)
        elif line.startswith("### ") and not line.startswith("#### "):
            p = doc.add_heading(line[4:], level=3)
        elif line.startswith("#### "):
            p = doc.add_heading(line[5:], level=4)
        # 无序列表
        elif line.strip().startswith("- ") or line.strip().startswith("* "):
            text = line.strip()[2:]
            doc.add_paragraph(text, style='List Bullet')
        # 表格（简化：检测 | 分隔的行）
        elif "|" in line and i+1 < len(lines) and "---" in lines[i+1]:
            table_lines = self._extract_table(lines, i)
            self._add_table(doc, table_lines)
            i += len(table_lines)
            continue
        # 代码块
        elif line.strip().startswith("```"):
            code_lines = self._extract_code_block(lines, i)
            self._add_code_block(doc, code_lines)
            i += len(code_lines) + 1
            continue
        # 空行
        elif not line.strip():
            doc.add_paragraph("")
        # 普通段落
        else:
            doc.add_paragraph(line)
        i += 1

    output_path = output_path or Path(f"./output/{title}.docx")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))

    return {"success": True, "path": str(output_path), "format": "docx",
            "size": output_path.stat().st_size}
```

### 2.4 PDF 导出设计

```python
def _export_pdf(self, content: str, title: str,
                output_path: Optional[Path]) -> Dict[str, Any]:
    """Markdown → HTML → PDF（通过 weasyprint）。"""
    import markdown
    import weasyprint

    # Step 1: Markdown → HTML
    md = markdown.Markdown(extensions=['tables', 'fenced_code', 'codehilite'])
    html_body = md.convert(content)

    # Step 2: 包裹 HTML 模板（含中文字体 CSS）
    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8">
<style>
  @page {{ size: A4; margin: 2cm; }}
  body {{ font-family: "Microsoft YaHei", "SimSun", "Noto Sans CJK SC", sans-serif; font-size: 12pt; line-height: 1.8; }}
  h1 {{ font-size: 18pt; font-weight: bold; }}
  h2 {{ font-size: 15pt; }}
  h3 {{ font-size: 13pt; }}
  h4 {{ font-size: 12pt; }}
  pre, code {{ font-family: "Consolas", "Courier New", monospace; background: #f5f5f5; padding: 4px 8px; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ border: 1px solid #ccc; padding: 6px 12px; text-align: left; }}
  img {{ max-width: 100%; }}
</style></head>
<body><h1>{title}</h1>{html_body}</body></html>"""

    # Step 3: HTML → PDF
    output_path = output_path or Path(f"./output/{title}.pdf")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = weasyprint.HTML(string=html_doc)
    doc.write_pdf(str(output_path))

    return {"success": True, "path": str(output_path), "format": "pdf",
            "size": output_path.stat().st_size}
```

### 2.5 下载 API 端点设计

```python
# api/main.py — 新增端点

# MIME 类型映射
_MIME_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf":  "application/pdf",
    ".html": "text/html; charset=utf-8",
    ".md":   "text/markdown; charset=utf-8",
    ".txt":  "text/plain; charset=utf-8",
}

@app.get("/documents/download/{filename:path}")
async def download_document(
    filename: str,
    disposition: str = "attachment",
    principal: Principal = Depends(require_user),
):
    """下载生成的文档。

    Args:
        filename: 文件名（相对于 DOCFLOW_OUTPUT_DIR）
        disposition: attachment（下载）或 inline（预览）
    """
    # 安全检查：路径穿越防护
    output_dir = Path(os.getenv("DOCFLOW_OUTPUT_DIR", "./output")).resolve()
    requested = (output_dir / filename).resolve()

    if not str(requested).startswith(str(output_dir)):
        raise HTTPException(403, "禁止访问")

    if not requested.exists() or not requested.is_file():
        raise HTTPException(404, f"文件不存在: {filename}")

    # 确定 MIME 类型
    suffix = requested.suffix.lower()
    media_type = _MIME_TYPES.get(suffix, "application/octet-stream")

    # 文件名编码（支持中文）
    encoded_filename = urllib.parse.quote(requested.name)

    return FileResponse(
        path=str(requested),
        media_type=media_type,
        filename=requested.name,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded_filename}",
        },
    )
```

### 2.6 ChatResponse 模型扩展

```python
# api/main.py — ChatResponse 模型新增字段

class GeneratedFileInfo(BaseModel):
    """生成的文档文件信息。"""
    filename: str = Field(..., description="文件名（如 report.docx）")
    format: str = Field(..., description="格式（docx/pdf/html/md/txt）")
    size: int = Field(..., description="文件大小（bytes）")
    download_url: str = Field(..., description="下载 URL（相对路径）")
    mime_type: str = Field("", description="MIME 类型")
    available_formats: List[str] = Field(default_factory=list,
        description="可用的其他格式")

class ChatResponse(BaseModel):
    # ... 现有字段 ...
    generated_file: Optional[GeneratedFileInfo] = Field(
        None, description="生成的文档下载信息（仅文档生成完成时有值）"
    )
```

### 2.7 Agent 生成后自动注入 generated_file

```python
# agents/base.py — 在 _handle_react() 的工具调用处理中

# export_document 工具调用成功后，自动构造 generated_file
if tc["name"] == "export_document" and result.get("success"):
    generated_file = GeneratedFileInfo(
        filename=Path(result["path"]).name,
        format=result.get("format", "docx"),
        size=result.get("size", 0),
        download_url=f"/documents/download/{Path(result['path']).name}",
        mime_type=result.get("mime_type", "application/octet-stream"),
        available_formats=list(SUPPORTED_FORMATS.keys()),
    )
    # 注入到最终响应的 metadata 中
```

### 2.8 前端 DownloadCard 组件

```tsx
// frontend/src/components/DownloadCard.tsx — 新建

import { Download, Copy, Check, FileText } from 'lucide-react'
import { useState } from 'react'

interface GeneratedFile {
  filename: string
  format: string
  size: number
  download_url: string
  mime_type: string
  available_formats: string[]
}

interface DownloadCardProps {
  file: GeneratedFile
}

const FORMAT_LABELS: Record<string, string> = {
  docx: 'DOCX', pdf: 'PDF', html: 'HTML', md: 'Markdown', txt: 'TXT',
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function DownloadCard({ file }: DownloadCardProps) {
  const [copied, setCopied] = useState(false)

  const handleCopy = () => {
    navigator.clipboard.writeText(window.location.origin + file.download_url)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="download-card">
      <div className="download-card__icon"><FileText /></div>
      <div className="download-card__info">
        <span className="download-card__name">{file.filename}</span>
        <span className="download-card__meta">
          {FORMAT_LABELS[file.format] || file.format} · {formatSize(file.size)}
        </span>
      </div>
      <div className="download-card__actions">
        <a href={file.download_url} download className="btn btn-primary">
          <Download size={16} /> 下载
        </a>
        <button onClick={handleCopy} className="btn btn-ghost">
          {copied ? <Check size={16} /> : <Copy size={16} />}
        </button>
      </div>
    </div>
  )
}
```

### 2.9 前端 App.tsx 集成点

```tsx
// 在消息气泡渲染中，检测 generated_file 并渲染 DownloadCard
{msg.generatedFile && (
  <div className="message-attachments">
    <DownloadCard file={msg.generatedFile} />
  </div>
)}
```

---

## 3. Phase ED-1：格式扩展与质量保障

**对应需求**：R-ED01（P1 部分：HTML/MD/TXT）、R-ED04、R-ED05
**目标**：完整的 5 格式支持 + 前端格式选择器 + 排版质量打磨。

### 3.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 修改 | `tools/export_engine.py` | 补全 `_export_html` / `_export_md` / `_export_txt` |
| 新增 | `tools/export_templates/` | HTML/PDF 模板目录 |
| 修改 | `api/main.py` | `ChatRequest` 新增 `output_format` 字段 |
| 修改 | `frontend/src/components/DownloadCard.tsx` | 增加格式切换标签 |
| 新增 | `frontend/src/components/FormatSelector.tsx` | 输入区格式下拉选择器 |
| 修改 | `frontend/src/App.tsx` | 集成 FormatSelector |
| 修改 | `frontend/src/api/docflow.ts` | `chatWithDocument` 支持 `output_format` 参数 |
| 新增 | `tests/test_export_quality.py` | 导出质量测试（中文、表格、代码块） |

### 3.2 HTML/MD/TXT 导出

```python
# tools/export_engine.py — 补充实现

def _export_html(self, content: str, title: str, output_path=None):
    """Markdown → 单文件 HTML（内联 CSS）。"""
    import markdown
    md = markdown.Markdown(extensions=['tables', 'fenced_code', 'codehilite'])
    body = md.convert(content)

    html = f"""<!DOCTYPE html><html lang="zh-CN">
<head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:"Microsoft YaHei",sans-serif;max-width:800px;margin:40px auto;padding:0 20px;line-height:1.8}}
pre{{background:#f5f5f5;padding:12px;border-radius:4px;overflow-x:auto}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ddd;padding:8px}}
img{{max-width:100%}}</style></head>
<body><h1>{title}</h1>{body}</body></html>"""

    output_path = output_path or Path(f"./output/{title}.html")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return {"success": True, "path": str(output_path), "format": "html",
            "size": output_path.stat().st_size}

def _export_md(self, content: str, title: str, output_path=None):
    """直接输出 Markdown 原文。"""
    output_path = output_path or Path(f"./output/{title}.md")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return {"success": True, "path": str(output_path), "format": "md",
            "size": output_path.stat().st_size}

def _export_txt(self, content: str, title: str, output_path=None):
    """去除 Markdown 标记，输出纯文本。"""
    import re
    # 去掉标题标记、加粗、斜体、代码块、链接等
    text = re.sub(r'^#{1,4}\s+', '', content, flags=re.MULTILINE)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'\*(.+?)\*', r'\1', text)
    text = re.sub(r'`(.+?)`', r'\1', text)
    text = re.sub(r'\[(.+?)\]\(.+?\)', r'\1', text)
    text = re.sub(r'```.*?\n.*?```', '[代码块]', text, flags=re.DOTALL)

    output_path = output_path or Path(f"./output/{title}.txt")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text, encoding="utf-8")
    return {"success": True, "path": str(output_path), "format": "txt",
            "size": output_path.stat().st_size}
```

### 3.3 前端格式选择器

```tsx
// frontend/src/components/FormatSelector.tsx — 新建

const FORMATS = [
  { value: 'docx', label: 'DOCX', desc: 'Word 文档' },
  { value: 'pdf',  label: 'PDF',  desc: '只读分发' },
  { value: 'html', label: 'HTML', desc: '浏览器预览' },
  { value: 'md',   label: 'MD',   desc: 'Markdown' },
  { value: 'txt',  label: 'TXT',  desc: '纯文本' },
]

interface FormatSelectorProps {
  value: string
  onChange: (fmt: string) => void
}

export function FormatSelector({ value, onChange }: FormatSelectorProps) {
  return (
    <select
      value={value}
      onChange={e => onChange(e.target.value)}
      className="format-selector"
      title="选择输出格式"
    >
      {FORMATS.map(f => (
        <option key={f.value} value={f.value}>
          {f.label} — {f.desc}
        </option>
      ))}
    </select>
  )
}
```

---

## 4. 环境变量与配置

```bash
# .env 新增

# 导出引擎
EXPORT_ENGINE_ENABLED=1           # 是否启用多格式导出引擎（默认 1）
EXPORT_DEFAULT_FORMAT=docx        # 默认导出格式
EXPORT_MAX_FILE_SIZE_MB=50        # 导出文件大小上限（MB）
EXPORT_PDF_FONT_FAMILY=Microsoft YaHei,SimSun,Noto Sans CJK SC  # PDF 中文字体回退链

# 下载端点
DOCUMENT_DOWNLOAD_ENABLED=1       # 是否启用下载端点（默认 1）
DOCUMENT_DOWNLOAD_CACHE_SECONDS=0 # 下载缓存时间（0=不缓存）

# 现有变量（已存在）
DOCFLOW_OUTPUT_DIR=./output       # 输出目录
FILE_TOOLS_ENABLED=1              # 文件工具总开关
```

---

## 5. 测试策略

### 5.1 单元测试 (test_export_engine.py)

```text
TEST-ED-001  export_docx: Markdown heading → DOCX heading
TEST-ED-002  export_docx: 无序列表 → List Bullet 样式
TEST-ED-003  export_docx: Markdown 表格 → DOCX 表格
TEST-ED-004  export_docx: 代码块 → 等宽字体段落
TEST-ED-005  export_pdf: 基本 Markdown → PDF（验证文件非空 + header 正确）
TEST-ED-006  export_html: 生成合法 HTML5 文档
TEST-ED-007  export_md: 原文不变
TEST-ED-008  export_txt: Markdown 标记已移除
TEST-ED-009  不支持的格式 → 返回错误 + 可用格式列表
TEST-ED-010  空内容导出 → 生成最小有效文件
```

### 5.2 下载端点测试 (test_download_api.py)

```text
TEST-ED-101  GET /documents/download/{file} → 200 + 正确 Content-Type + Content-Disposition
TEST-ED-102  文件不存在 → 404
TEST-ED-103  路径穿越 ../ → 403
TEST-ED-104  未登录 → 401
TEST-ED-105  ?disposition=inline → 浏览器内预览模式
TEST-ED-106  中文文件名 → Content-Disposition 正确编码
```

### 5.3 端到端测试

```text
TEST-ED-201  完整流程：对话 "生成项目周报" → Agent 生成 → export_docx → 
             响应含 generated_file → 前端渲染下载卡片 → 点击下载成功
TEST-ED-202  格式协商：对话 "生成 PDF 格式的周报" → Agent 调用 export_document(fmt="pdf")
```

---

## 6. 与现有需求的交叉验证矩阵

| ED 需求 | 涉及现有组件 | 改动范围 | 风险评估 |
|---|---|---|---|
| R-ED01 多格式导出 | `tools/file_tools.py` → 新增 `tools/export_engine.py` | 原 `export_document` 改为调用新引擎 | 低：原函数只有 docx 支持，新引擎向后兼容 |
| R-ED02 下载 API | `api/main.py` | 新增 1 个 GET 端点 | 低：独立端点，不影响现有路由 |
| R-ED03 对话框下载 | `api/main.py` + `frontend/src/App.tsx` | ChatResponse +1 字段，前端 +1 组件 | 低：可选字段，前端条件渲染 |
| R-ED04 格式选择器 | `api/main.py` + `frontend/src/App.tsx` | ChatRequest +1 字段，前端 +1 组件 | 低：可选字段 |
| R-ED05 质量保障 | `tools/export_engine.py` | 增强现有导出函数 | 低：纯增量 |

---

## 7. 实施顺序

```text
Day 1 ─┬─ Step 1: 新建 tools/export_engine.py，实现 DOCX + PDF 导出核心
       ├─ Step 2: 修改 tools/file_tools.py 的 export_document，接入新引擎
       └─ Step 3: 补单元测试 test_export_engine.py（10 条）

Day 2 ─┬─ Step 4: api/main.py 新增 GET /documents/download/{filename}
       ├─ Step 5: ChatResponse 新增 generated_file 字段
       ├─ Step 6: Agent 工具调用后自动注入 generated_file
       └─ Step 7: 补下载端点测试 test_download_api.py（6 条）

Day 3 ─┬─ Step 8: 新建 frontend/DownloadCard.tsx
       ├─ Step 9: App.tsx 集成 DownloadCard + generated_file 渲染
       ├─ Step 10: 前端样式打磨（下载卡片、格式标签）
       └─ Step 11: 端到端验证：生成 → 下载卡片 → 点击下载

Day 4 ─┬─ Step 12: export_engine.py 补全 HTML/MD/TXT 导出（Phase ED-1）
       ├─ Step 13: ChatRequest 新增 output_format 字段
       ├─ Step 14: 新建 frontend/FormatSelector.tsx + App.tsx 集成
       └─ Step 15: 导出质量测试：中文/表格/代码块验证
```
