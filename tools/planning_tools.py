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
