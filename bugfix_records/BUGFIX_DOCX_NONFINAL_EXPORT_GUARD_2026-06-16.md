# 2026-06-16 - 文档生成导出空正文/过程摘要误导出修复

## 问题现象

用户通过 agent 生成 Word 文档后，前端显示“文档已生成完毕”并出现下载卡片，但下载的 `.docx` 里只有导出结果、文档结构、大纲或很少文本，缺少真正正文。

## 根因

1. 响应组装优先信任 `export_document` 成功 trace，只要导出工具返回 success 就生成下载卡片，没有校验源 Markdown 或导出文件是否包含实质正文。
2. `_auto_persist_document()` 只能在没有成功导出 trace 时兜底；因此“导出成功但源文件只是大纲/导出摘要”的情况会绕过兜底。
3. `export_document()` 默认输出路径没有显式绑定到源文件所在 `DOCFLOW_OUTPUT_DIR`，在自定义输出目录或测试环境中容易让下载信息和真实导出位置脱节。
4. `document-generation` Skill 没有明确要求导出前读回源文件，agent 可能把 `plan_document` 大纲、导出结果表或“文档结构”摘要当成最终正文导出。

## 修复内容

- `api/main.py`
  - 新增 generated file 质量门：读取源 `.md/.txt/.html` 或导出的 `.docx/.pdf/.pptx/.json` 文本，判断是否为实质正文。
  - 拦截“导出结果”“文件名”“文档结构”“大纲 + 需要补充”等非最终正文模式。
  - 三个响应出口统一走 `_generated_file_for_response()`，避免非流式、SSE、文档聊天行为不一致。
  - 导出 trace 不合格但回复正文合格时，强制用回复正文重新生成 `.md` 和 `.docx`；回复也只是过程摘要时，不返回下载卡片。
- `tools/file_tools.py`
  - `export_document()` 现在导出到源文件同目录同名不同后缀，并返回 `source_path/source_size`。
- `skills/document-generation/SKILL.md`
  - 明确要求导出前调用 `read_document(path)` 检查源文件，禁止导出大纲、导出结果表、文件信息表或“文档结构”摘要。
- `tests/test_generated_file_validation.py`
  - 新增回归测试覆盖正常导出、非最终源文件重建、无法恢复时丢弃下载卡片。

## 验证

- `.venv\Scripts\python.exe -m py_compile api\main.py tools\file_tools.py` 通过
- `.venv\Scripts\python.exe -m pytest tests\test_generated_file_validation.py tests\test_export_engine.py tests\test_agent_toolchain_foundation.py tests\test_planning_tools.py tests\test_business_risk_hardening.py -q` -> 49 passed, 1 skipped
- `.venv\Scripts\python.exe -m pytest -q` -> 747 passed, 1 skipped, 9 failed

全量失败项来自当前工作区已有未提交改动，集中在 Docker Compose 新增 `postgres`、MCP `connect_mcp` 审批策略、Skill registry 内置项，以及跨会话文档权限测试；不在本次修改文件范围内。
