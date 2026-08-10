# DocFlow 文档导出与下载 — 需求规格

日期：2026-06-16

> 文档定位：DocFlow "文档自动生成" 中 **格式导出 + 浏览器下载** 的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解 "生成的文档支持哪些格式、如何通过浏览器下载、对话框内如何点击获取" 时阅读。
> 不负责：不重复 DG-P0/P1 已有的文件工具、权限、压缩、子Agent 需求；那些需求背景见 `DOCUMENT_GENERATION_REQUIREMENT.md`。
> 前置依赖：DG Phase 0（`FILE_TOOLS_ENABLED=1`）的 5 个文件工具 + 权限门 + Hook 系统。

---

## 0. 2026-06-16 实现状态同步

ED-P0 已落地并在本轮完成空白 DOCX 链路加固：

- `export_document` 支持 `docx/pdf/html/md/txt`，默认 DOCX；当前 DOCX 路径已补齐 run 级可见字体、东亚字体和颜色直接格式。
- `GET /documents/download/{filename}` 已作为浏览器下载通道使用；前端下载卡片仍接收后端返回的相对 `download_url`，但点击时会拼接 `VITE_DOCFLOW_API_BASE_URL`，避免命中 Vite dev server。
- `ChatResponse.generated_file` 已接入前端 `DownloadCard`；导出源若只是“导出结果/文档结构/大纲摘要”，后端不再返回下载卡片，或用合格回复正文重建最终 `.docx`。
- WPS 空白问题已通过 `tools/export_engine.py` 直接 run 级格式加固和容器下载探针验证；Docker `docflow-app` 运行时已同步最新文件并重启。

仍未视为完全完成的质量项：

- LibreOffice/Word/WPS 的自动化 PNG 渲染验收尚未接入，当前机器缺 `soffice`。
- PDF 用例在当前环境依赖 `reportlab`，缺依赖时完整 `test_export_engine.py` 会失败。
- 图片、公式、复杂版式质量仍属于后续 ED-P1/质量保障范围。

## 1. 需求背景

### 1.1 当前状态

```text
DG-P0 ✅    文件工具（write/read/edit/list/export_document）
            当前 export_document 仅支持 markdown→docx 的简单转换，
            不支持多格式，不支持通过浏览器下载。

DG-P1 🟡    生成内核（压缩/恢复/子Agent/自规划）
            子Agent 分段生成 + 上下文压缩底座已具备，
            但生成后的文档仍无法在对话框内点击下载。

现状痛点：
- 用户生成文档后，不知道文件在哪里（服务端 output/ 目录不可直接访问）
- export_document 只支持 docx，用户不能选 PDF/HTML/TXT 等常用格式
- 对话框内没有可点击的下载链接，用户需要联系管理员或手动复制
```

### 1.2 目标

用户通过对话描述需求 → DocFlow Agent 生成文档内容 → 系统默认导出为 `.docx` → 
同时在对话框中展示可点击的下载链接，用户点击即通过浏览器下载。

用户可以通过对话指令（或前端 UI）指定输出格式，如 "生成 PDF"、"导出为 HTML"。

---

## 2. 需求列表

### R-ED01：多格式文档导出引擎

**优先级**：P0（必须，是下载能力的前置依赖）

**描述**：升级现有 `export_document` 工具，支持将生成的 Markdown 文档转换为多种常见格式。默认格式为 DOCX，用户可通过参数指定目标格式。

**验收标准**：

- [ ] **R-ED01.1 DOCX 导出（默认）**：基于 `python-docx`，支持 Heading 1-4、正文段落、有序/无序列表、粗体/斜体、表格、图片占位符。
- [ ] **R-ED01.2 PDF 导出**：基于 `weasyprint` 或 `reportlab`，将 Markdown 渲染为 PDF；中文回退字体（思源黑体/宋体），A4 页面。
- [ ] **R-ED01.3 HTML 导出**：Markdown → HTML 完整单文件（内联 CSS），可直接在浏览器中打开预览。
- [ ] **R-ED01.4 MD 导出**：直接输出 Markdown 原文（纯文本），不做转换。
- [ ] **R-ED01.5 TXT 导出**：去除 Markdown 标记，纯文本输出。
- [ ] `export_document(path, fmt="docx")` 的 `fmt` 参数接受 `docx` | `pdf` | `html` | `md` | `txt`。
- [ ] 导出后的文件保存在 `DOCFLOW_OUTPUT_DIR` 内，与原文件同目录，文件名自动加格式后缀（如 `report.draft.docx`）。
- [ ] PDF/HTML 需要中文字体时，自动检测系统可用字体并回退（Windows: 微软雅黑/宋体，Linux: Noto Sans CJK）。
- [ ] 各格式导出失败时返回明确的错误信息，不抛裸异常。

**格式优先级**：

| 格式 | 优先级 | 底层库 | 说明 |
|---|---|---|---|
| DOCX | P0 默认 | `python-docx` | 已有基础，需增强排版能力 |
| PDF | P0 | `weasyprint` | 最常用的只读分发格式 |
| HTML | P1 | `markdown` + Jinja2 模板 | 浏览器预览友好 |
| MD | P1 | 原生 | 源格式直出 |
| TXT | P1 | 原生 | 纯文本导出 |

---

### R-ED02：文档下载 API 端点

**优先级**：P0（必须，浏览器下载的唯一通道）

**描述**：新增 HTTP API 端点，允许前端通过 URL 直接下载 `output/` 目录中已生成的文档。端点需要鉴权（复用现有 `require_user`），并防止路径穿越攻击。

**验收标准**：

- [ ] **R-ED02.1 下载端点**：`GET /documents/download/{filename}` — 流式返回文件内容，浏览器自动触发下载。
- [ ] 响应头设置 `Content-Disposition: attachment; filename="xxx.docx"`，确保浏览器下载而非预览。
- [ ] 正确的 `Content-Type`：`.docx` → `application/vnd.openxmlformats-officedocument.wordprocessingml.document`，`.pdf` → `application/pdf`，`.html` → `text/html`，`.md` → `text/markdown`，`.txt` → `text/plain`。
- [ ] 路径安全校验：只允许访问 `DOCFLOW_OUTPUT_DIR` 内的文件，拒绝 `../` 穿越和绝对路径。
- [ ] 鉴权：复用现有 `require_user` 依赖注入，非登录用户返回 401。
- [ ] 文件不存在时返回 404 + JSON 错误信息（非 HTML 错误页）。
- [ ] 支持 `?disposition=inline` 参数，允许浏览器内预览（PDF/HTML/图片）。

---

### R-ED03：对话框内可点击下载

**优先级**：P0（必须，用户体验闭环的关键）

**描述**：Agent 生成文档完成后，在回复消息中附带结构化的 "文档下载卡片"，包含文件名、格式、文件大小、下载按钮。用户点击按钮后浏览器自动下载。

**验收标准**：

- [ ] **R-ED03.1 后端响应扩展**：`ChatResponse` 新增可选字段 `generated_file: {filename, format, size, download_url}`。
- [ ] Agent 调用 `export_document` 成功后，系统自动构造 `generated_file` 信息注入响应。
- [ ] **R-ED03.2 前端下载卡片**：在助手消息气泡下方渲染 "文档生成完成" 卡片，显示文件名、格式标签、文件大小。
- [ ] 卡片包含 "下载" 按钮（主操作）和 "复制链接" 按钮（次操作）。
- [ ] 点击 "下载" → `window.open(download_url)` 或 `<a download>` 触发浏览器下载。
- [ ] 下载支持多种格式时，卡片显示格式切换下拉或标签页（如 "DOCX | PDF | HTML"）。
- [ ] 后端不暴露内部文件系统路径，`download_url` 使用 `/documents/download/{filename}` 相对路径。
- [ ] 下载失败（404/403）时前端显示 toast 错误提示，不白屏。

---

### R-ED04：格式指定与协商

**优先级**：P1（重要，用户自主控制）

**描述**：用户可以在对话中自然语言指定输出格式（如 "生成 PDF 格式"），也可通过前端 UI（如格式选择器）指定偏好格式。系统在生成前确定目标格式。

**验收标准**：

- [ ] **R-ED04.1 自然语言识别**：Agent 从用户消息中提取格式意图 → 调用 `export_document(fmt=...)` 时传入对应格式。
- [ ] **R-ED04.2 前端格式选择器**：聊天输入区旁增加格式下拉选择器（默认 "DOCX"，选项：DOCX / PDF / HTML / MD / TXT）。
- [ ] 前端通过请求参数（`output_format`）传给后端 API。
- [ ] 后端 `ChatRequest` 新增可选字段 `output_format: Optional[str]`。
- [ ] 用户通过对话指定格式（如 "请输出 PDF"）的优先级高于前端默认选择器。
- [ ] 不支持的格式请求返回友好提示 + 可用格式列表。

---

### R-ED05：导出质量保障

**优先级**：P1（重要，生产可用性）

**描述**：确保导出的 DOCX/PDF 在主流软件中打开时排版正常，中文无乱码，图片/表格不丢失。

**验收标准**：

- [ ] **R-ED05.1 中文排版**：DOCX 正文使用宋体/微软雅黑，标题使用黑体；PDF 中文字体正常回退无 tofu。
- [ ] **R-ED05.2 表格支持**：Markdown 表格正确转换为 DOCX 表格和 PDF 表格。
- [ ] **R-ED05.3 代码块**：Markdown 代码块在 DOCX 中使用等宽字体（Consolas），PDF 中带浅灰背景。
- [ ] **R-ED05.4 图片处理**：Markdown 中的 `![alt](url)` 在 DOCX 中嵌入图片（本地路径）；PDF 中内联渲染。
- [ ] **R-ED05.5 文件大小控制**：超过 50MB 的 DOCX/PDF 拒绝生成，建议分拆或压缩图片。
- [ ] **R-ED05.6 简单公式**：支持 LaTeX 行内公式 `$...$` → DOCX 中使用 equation 对象或图片渲染；无 LaTeX 库时降级为原文显示。
- [ ] 各格式输出后自动校验：文件非空、格式头部正确（DOCX header / PDF header）。

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 工作量 | 依赖 |
|---|---|---|---|---|
| R-ED01 | 多格式文档导出引擎 | P0 | 2d | DG-P0 file_tools |
| R-ED02 | 文档下载 API 端点 | P0 | 0.5d | R-ED01 |
| R-ED03 | 对话框内可点击下载 | P0 | 1d | R-ED01, R-ED02 |
| R-ED04 | 格式指定与协商 | P1 | 0.5d | R-ED01, R-ED03 |
| R-ED05 | 导出质量保障 | P1 | 1d | R-ED01 |

---

## 4. 与现有需求的交叉依赖

| 本需求 | 依赖 | 关系说明 |
|---|---|---|
| R-ED01 多格式导出 | R-DG01 文件工具 | 替换/增强现有 `export_document` 函数 |
| R-ED02 下载 API | R-DG02 权限管线 | 下载前需校验用户是否有该文档的读取权限 |
| R-ED03 前端下载卡片 | UX-TRACE-1 回答深度 | 复用气泡下方扩展区域的 UI 模式 |
| R-ED04 格式协商 | R-DG07 自规划 | 格式选择应纳入文档生成规划的上下文 |
| R-ED05 质量保障 | R-DG06 子Agent | 子Agent 生成的内容导出版式一致 |

---

## 5. 不允许遗漏的验收线

```text
1. 用户生成文档后，对话框内必须出现可点击的下载按钮 — 不能只是文本路径。
2. 下载 URL 不能暴露服务端内部文件系统绝对路径。
3. 所有下载请求必须经过鉴权（require_user）。
4. 路径穿越防护必须生效 — 不能通过 ../ 等技巧读取 output 目录外的文件。
5. DOCX 导出的文档在 Microsoft Word / WPS 中打开无乱码、排版正常。
6. PDF 导出的文档中文字体正常显示（不能全是 to□u）。
7. 不支持的格式请求返回明确错误 + 可用格式列表。
8. FILE_TOOLS_ENABLED 未开启时，导出/下载端点返回 503 + 明确提示。
```
