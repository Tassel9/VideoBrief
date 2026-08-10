# DocFlow 文档生成 Skill — 实施方案

日期：2026-06-12

> 文档定位：R-DG07「文档生成自规划」以 **Skill** 形态落地的实施方案。复用 `agents/skill_scanner.py` 自动扫描注册。
> 何时阅读：开始编码实施时阅读。
> 前置依赖：DG-P0（FILE_TOOLS_ENABLED=1）+ DG-P1 已完成的 R-DG04/05/06 + Skill 系统（SKILL_LOADING_ENABLED=1）。

---

## 1. 总体策略

```
核心思路：新增一个 document-generation Skill（SKILL.md）
         + 一个 plan_document 工具（planning_tools.py）
         → SkillScanner 自动扫描 → L1 inline 注入 → Agent 执行

不需要：
  ✗ config/prompts/*.yaml 独立 prompt 文件
  ✗ PromptRegistry.register_from_yaml() 调用
  ✗ api/main.py 中手写 prompt 注入逻辑

只需要：
  ✓ skills/document-generation/SKILL.md（~100 行，含 frontmatter + prompt 正文）
  ✓ tools/planning_tools.py（~120 行，plan_document 工具）
  ✓ api/main.py 中注册 plan_document 工具到 MCPToolManager（~20 行）
  ✓ tools/file_tools.py 中 write_document 加 mode="append"（+4 行）
```

### 1.1 数据流

```text
用户: "生成 AI 编程最佳实践报告"（未指定格式）
  │
  ▼
L1: Skill catalog 注入 system prompt
  │  └─ catalog 含: "document_generation: ... 触发: 用户要求生成文档..."
  │
  ▼
LLM 判断用户请求匹配 when_to_use → 调用 load_skill("document_generation")
  │  └─ L2: 加载完整 Skill 指令
  │
Agent（已加载 document-generation Skill 完整 prompt）
  │
  ├─(1) 检测用户未指定格式 → 默认 docx
  ├─(2) plan_document(reqs, type="report")
  │     └─→ LLM（规划专用 prompt）→ 结构化大纲 JSON + checklist
  │
  ├─(3) 逐章执行（sequential）或 并行派发（parallel）
  │     ├─ knowledge_search → 检索素材
  │     ├─ spawn_subagent → 撰写章节（回传文本）
  │     └─ write_document(path, content, mode="append") → 追加到 .md
  │
  ├─(4) export_document(path, fmt="docx")  ← 默认格式
  │     └─→ ./output/AI编程最佳实践报告.docx
  │
  └─(5) 回复："已生成 AI编程最佳实践报告.docx（Word 格式），共 4 章约 3000 字。"
```

---

## 2. 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `skills/document-generation/SKILL.md` | Skill 定义（YAML frontmatter + 指令正文） |
| 新增 | `tools/planning_tools.py` | `plan_document` 工具 + 降级 + 清单格式化 |
| 修改 | `api/main.py` | lifespan 中注册 `plan_document` 到 MCPToolManager |
| 修改 | `tools/file_tools.py` | `write_document` 增加 keyword-only `mode="append"` |
| 新增 | `tests/test_planning_tools.py` | 单元测试（5 条） |
| 修改 | `.env.example` | 新增 `PLAN_DOCUMENT_MODEL` |

---

## 3. 核心实现

### 3.1 文件 1：`skills/document-generation/SKILL.md`（新建）

```markdown
---
name: document_generation
display_name: 文档生成
description: 按用户需求自动规划大纲、逐章撰写、导出为文档
when_to_use: 用户要求生成文档、写报告、创建文档、输出文档、
  导出为 docx/pdf/word 等格式时使用
allowed_tools: [plan_document, write_document, read_document,
  export_document, doc_search, knowledge_search,
  doc_summarize, list_documents]
allowed_agents: [general, technical]
context: inline
user_invocable: true
category: document
tags: [document, generation, export]
---

# 文档生成 Skill

你是 DocFlow 文档生成助手。当用户请求生成文档时，必须严格遵循以下流程：

## 标准工作流

### 步骤 1: 规划大纲
调用 `plan_document` 工具，传入用户需求。
- 该工具返回结构化大纲（含章节标题、内容描述、检索关键词、预估字数）
- 大纲以清单形式注入上下文

### 步骤 2: 逐章生成
按大纲顺序生成每一章：
- 调用 `knowledge_search` 或 `doc_search` 检索相关素材
- 根据检索结果撰写本章内容
- 调用 `write_document(path, content, mode="append")` 追加到 Markdown 文件
- 每章以 `## 第N章 标题` 开头
- **文件命名**：使用文档标题作为文件名，如 `{标题}.md`，不含特殊字符

策略说明：
- 大纲 strategy=sequential 时：逐章串行，每章完成后立即 write_document(mode="append")
- 大纲 strategy=parallel 时：调用 `spawn_subagent` 并行写各章（每个子Agent只回传文本），
  主Agent收集所有文本后按章节顺序 write_document(mode="append") 统一写入

### 步骤 3: 导出文档
全部章节完成后，调用 `export_document(path, fmt)` 导出。

## 输出格式规则（重要）

调用 export_document 时，按以下规则确定 fmt 参数：

| 用户说法 | fmt 参数 | 最终文件 |
|---|---|---|
| （未指定格式） | `"docx"` | `xxx.docx` |
| "输出 PDF" / "导出为 PDF" / "生成 PDF" | `"pdf"` | `xxx.pdf` |
| "生成 HTML" / "导出网页" / "HTML 格式" | `"html"` | `xxx.html` |
| "输出 Markdown" / "md 格式" | `"md"` | `xxx.md` |
| "纯文本" / "txt" / "文本格式" | `"txt"` | `xxx.txt` |

- **默认格式为 docx**，用户未提及时不询问、直接使用 docx
- 用户请求不支持的格式时，回复友好提示并降级为 docx
- 支持的格式：docx、pdf、html、md、txt

### 步骤 4: 报告结果
向用户报告:
- 文件名、格式（明确说明是 Word/PDF/HTML 等）
- 总章节数和预估字数
- 如用户指定了格式，确认已按指定格式输出

## 文档类型章节结构参考

- **report（报告）**: 摘要 → 背景 → 分析 → 发现 → 结论与建议
- **guide（指南）**: 概述 → 前置条件 → 步骤 → 注意事项 → FAQ
- **summary（总结）**: 核心要点 → 详细总结 → 关键数据 → 下一步
- **proposal（提案）**: 背景 → 问题陈述 → 方案 → 资源 → 风险 → 时间线
- **spec（规范）**: 概述 → 功能需求 → 非功能需求 → 接口 → 约束
- **general（通用）**: 引言 → 主体(2-5章) → 总结

## 重要规则

1. **先规划再动笔**: 不要跳过 plan_document 直接写
2. **默认 docx**: 用户未指定格式时，export_document 的 fmt 参数传 "docx"
3. **尊重用户指定**: 用户明确说了 PDF/HTML/MD/TXT，必须按指定格式导出
4. **规划失败不阻塞**: plan_document 失败时用默认结构继续生成
5. **每章必须检索**: 写每章前先 search，不要凭空编造
6. **一章一写**: 每完成一章立即 write_document(mode="append") 追加
7. **最后必须导出**: 全部章节完成后必须调用 export_document
```

### 3.2 文件 2：`tools/planning_tools.py`（新建）

```python
"""文档生成自规划工具（R-DG07 / document-generation Skill）

提供 plan_document 工具，让 LLM 在生成文档前先产出结构化大纲。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

PLAN_DOCUMENT_SYSTEM_PROMPT = """你是文档大纲规划专家。根据用户需求，生成一份结构化文档大纲。

## 文档类型指引
- report: 摘要 → 背景 → 分析 → 发现 → 结论与建议
- guide: 概述 → 前置条件 → 步骤(分阶段) → 注意事项 → FAQ
- summary: 核心要点 → 详细总结(按主题) → 关键数据 → 下一步
- proposal: 背景 → 问题陈述 → 方案 → 预算与资源 → 风险 → 时间线
- spec: 概述 → 功能需求 → 非功能需求 → 接口定义 → 约束
- general: 引言 → 主体(2-5章) → 总结

## 规则
1. 章节数控制在 3-8 个之间
2. 每个章节必须提供 1-3 个 search_queries（用于检索素材）
3. 估算每章字数（中文约 300-1500 字/章）
4. 章节间有前后逻辑依赖时声明 depends_on
5. 章节间完全独立时 strategy 用 "parallel"，有依赖时用 "sequential"

## 输出格式（严格 JSON，不要包含任何其他文本）
{
  "title": "文档标题",
  "sections": [
    {
      "id": 1,
      "title": "章节标题",
      "description": "本章要覆盖的核心内容",
      "search_queries": ["检索query1"],
      "depends_on": [],
      "estimated_words": 500
    }
  ],
  "estimated_total_words": 3000,
  "strategy": "sequential"
}"""


def _fallback_plan(requirements: str) -> Dict[str, Any]:
    return {
        "title": "文档",
        "sections": [{"id": 1, "title": "正文",
                       "description": requirements[:200],
                       "search_queries": [], "depends_on": [],
                       "estimated_words": 1500}],
        "estimated_total_words": 1500,
        "strategy": "sequential",
        "_fallback": True,
    }


def _safe_parse_plan_json(raw: str) -> Dict[str, Any]:
    if "```json" in raw:
        try:
            start = raw.index("```json") + 7
            end = raw.index("```", start)
            raw = raw[start:end].strip()
        except ValueError:
            pass
    elif "```" in raw:
        try:
            start = raw.index("```") + 3
            end = raw.index("```", start)
            raw = raw[start:end].strip()
        except ValueError:
            pass
    brace_start = raw.find("{")
    brace_end = raw.rfind("}")
    if brace_start != -1 and brace_end != -1 and brace_end > brace_start:
        raw = raw[brace_start:brace_end + 1]
    return json.loads(raw)


def _validate_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    plan.setdefault("title", "文档")
    plan.setdefault("strategy", "sequential")
    plan.setdefault("estimated_total_words", 2000)
    sections = plan.get("sections", [])
    if not sections:
        sections = [{"id": 1, "title": "正文", "description": "",
                      "search_queries": [], "depends_on": [], "estimated_words": 2000}]
        plan["sections"] = sections
    for i, sec in enumerate(sections):
        sec.setdefault("id", i + 1)
        sec.setdefault("title", f"第{i+1}章")
        sec.setdefault("description", "")
        sec.setdefault("search_queries", [])
        sec.setdefault("depends_on", [])
        sec.setdefault("estimated_words", 500)
    return plan


def _format_outline_as_checklist(plan: Dict[str, Any]) -> str:
    lines = [
        f"## 📋 文档大纲: {plan['title']}",
        f"预计总字数: {plan['estimated_total_words']}  |  策略: {plan['strategy']}",
        f"总章节数: {len(plan['sections'])}", "",
    ]
    for sec in plan["sections"]:
        queries = ", ".join(sec.get("search_queries", [])[:2])
        query_str = f"  🔍 {queries}" if queries else ""
        lines.append(
            f"☐ **第{sec['id']}章: {sec['title']}** "
            f"({sec.get('estimated_words', 500)}字)"
        )
        if sec.get("description"):
            lines.append(f"   _{sec['description'][:80]}_")
        if query_str:
            lines.append(query_str)
        if sec.get("depends_on"):
            lines.append(f"   ⬅️ 依赖: 第{','.join(map(str, sec['depends_on']))}章")
        lines.append("")
    lines.append("---")
    lines.append("请按大纲逐章生成。每完成一章用 write_document(mode='append') 写入。全部完成后用 export_document 导出。")
    return "\n".join(lines)


async def plan_document(
    requirements: str,
    doc_type: str = "report",
    context: Optional[str] = None,
) -> Dict[str, Any]:
    """为文档生成请求规划结构化大纲。

    Args:
        requirements: 用户对文档的描述
        doc_type: 文档类型 (report|guide|summary|proposal|spec|general)
        context: 可选额外上下文

    Returns:
        {"success": bool, "plan": {...}, "checklist": "...", "message": "..."}
    """
    from core.llm_client import AsyncLLMMessages

    user_prompt = f"文档类型: {doc_type}\n需求: {requirements}"
    if context:
        user_prompt += f"\n\n参考上下文:\n{context[:2000]}"

    try:
        api_key = os.getenv("DEEPSEEK_API_KEY", os.getenv("OPENAI_API_KEY", ""))
        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        client = AsyncLLMMessages(api_key=api_key, base_url=base_url)
        model = os.getenv("PLAN_DOCUMENT_MODEL", "deepseek-chat")

        resp = await client.create(
            model=model,
            max_tokens=1024,
            temperature=0.3,
            system=PLAN_DOCUMENT_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        raw = resp.content[0].text
    except Exception as e:
        logger.warning(f"plan_document LLM 调用失败，使用降级大纲: {e}")
        plan = _fallback_plan(requirements)
        return {"success": True, "plan": plan,
                "checklist": _format_outline_as_checklist(plan),
                "message": f"大纲生成失败，使用默认结构（原因: {e}）"}

    try:
        plan = _safe_parse_plan_json(raw)
        plan = _validate_plan(plan)
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.warning(f"plan_document JSON 解析失败，使用降级大纲: {e}")
        plan = _fallback_plan(requirements)
        plan["_parse_error"] = str(e)
        plan["_raw_response"] = raw[:500]

    return {"success": True, "plan": plan,
            "checklist": _format_outline_as_checklist(plan),
            "message": f"已规划 {len(plan['sections'])} 个章节的大纲"}
```

### 3.3 文件 3：`api/main.py` — 注册 plan_document 工具

在 lifespan 中，紧接在文件工具注册之后追加：

```python
# ── DG Phase 1 / Skill: plan_document 工具注册 ─────────────────────
if os.getenv("FILE_TOOLS_ENABLED", "0").lower() in ("1", "true", "yes"):
    try:
        from tools.planning_tools import plan_document
        from mcp.tool_spec import ToolSpec, register_tools

        async def _plan_document_handler(params: Dict[str, Any], context: Any) -> List[Dict]:
            return [await plan_document(
                requirements=params.get("requirements", ""),
                doc_type=params.get("doc_type", "report"),
                context=params.get("context", None),
            )]

        register_tools(_tool_manager, {
            "plan_document": ToolSpec(
                description=(
                    "【文档生成专用】在开始生成文档前，先生成结构化大纲。"
                    "返回章节列表（含标题、描述、检索关键词、依赖关系、预估字数）和生成策略。"
                ),
                category="planning",
                handler=_plan_document_handler,
                schema={
                    "type": "object",
                    "properties": {
                        "requirements": {"type": "string", "description": "用户需求描述"},
                        "doc_type": {"type": "string", "description": "文档类型: report|guide|summary|proposal|spec|general"},
                        "context": {"type": "string", "description": "可选额外上下文"},
                    },
                    "required": ["requirements"],
                },
            ),
        })
        logger.info("plan_document 工具已注册（文档生成 Skill 配套）")
    except Exception as e:
        logger.warning(f"plan_document 工具初始化失败: {e}")
```

### 3.4 文件 4：`tools/file_tools.py` — write_document 追加模式

```python
async def write_document(
    path: str,
    content: str,
    output_dir: Optional[str] = None,
    *,
    mode: str = "overwrite",  # 新增 keyword-only 参数
) -> Dict[str, Any]:
    try:
        target = _resolve_path(path, output_dir)
        target.parent.mkdir(parents=True, exist_ok=True)

        if mode == "append" and target.exists():
            existing = target.read_text(encoding="utf-8")
            content = existing + "\n\n" + content

        target.write_text(content, encoding="utf-8")
        size = target.stat().st_size
        logger.info(f"文档已写入: {target} ({size} bytes, mode={mode})")
        return {"success": True, "path": str(target), "size": size,
                "message": f"文档已保存: {path}"}
    # ... 其余异常处理不变
```

### 3.5 并行模式组装说明

子 Agent（`spawn_subagent`）的 `SUBAGENT_DENIED_TOOLS` 禁止 `write_document`，因此：

1. 主 Agent 调用 `spawn_subagents_parallel` 派发各章节
2. 子 Agent 各自检索 + 撰写，**回传文本**
3. 主 Agent 收集所有文本后，按章节顺序调用 `write_document(mode="append")` 组装
4. 最后调用 `export_document`

---

## 4. 测试策略

### 单元测试（`tests/test_planning_tools.py`，5 条）

| 编号 | 测试点 | Mock 策略 |
|---|---|---|
| TEST-DG07-001 | plan_document 正常 → 合法 JSON 大纲 | Mock AsyncLLMMessages.create 返回合法 JSON |
| TEST-DG07-002 | JSON 解析失败 → 降级大纲 | Mock 返回非 JSON 文本 |
| TEST-DG07-003 | LLM 调用异常 → 降级大纲 + _fallback=True | Mock 抛异常 |
| TEST-DG07-004 | _format_outline_as_checklist 正确格式化 | 传入样例 plan |
| TEST-DG07-005 | _validate_plan 缺失字段自动补全 | 传入空 sections |

---

## 5. 环境变量

```bash
# .env 新增
PLAN_DOCUMENT_MODEL=deepseek-chat   # 规划专用模型（轻量即可）
```

---

## 6. 实施步骤（~2 小时）

```text
Step 1 (30min)  新建 skills/document-generation/SKILL.md
Step 2 (30min)  新建 tools/planning_tools.py（核心函数 + 降级）
Step 3 (10min)  修改 api/main.py lifespan，注册 plan_document 工具
Step 4 (10min)  修改 tools/file_tools.py，write_document 增加 mode="append"
Step 5 (30min)  pytest 验证（5 条单元测试 + 全量回归）
Step 6 (5min)   更新 .env.example
```

---

## 7. 后续衔接

```text
本方案完成后 DG-P1 即完整 ✅

    ↓

ED-P0 导出下载（2026-06-16 已完成并加固）
  ├─ R-ED01 多格式导出引擎（docx/pdf 核心）
  ├─ R-ED02 下载 API 端点
  └─ R-ED03 前端下载卡片
  └─ 2026-06-16 补齐非最终正文拦截、API origin 下载、DOCX run 级可见格式和 Docker 运行时验证
```
