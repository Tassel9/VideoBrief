"""Tool parameter clarification — generates human-friendly follow-up questions
when required tool parameters are missing (R-TRS03)."""

from __future__ import annotations

from typing import Any, Dict, List

# ── preset clarification templates per tool ──────────────────────────────────

_PARAM_QUESTION_TEMPLATES: Dict[str, Dict[str, str]] = {
    "knowledge_search": {
        "query": "请问您要搜索什么内容？",
        "top_k": "请问需要返回多少条结果？（默认 5 条）",
    },
    "doc_search": {
        "query": "请问您要在文档中搜索什么内容？",
        "doc_id": "请问要搜索哪个文档？请提供文档编号或名称。",
    },
    "web_search": {
        "query": "请问您想在网上搜索什么？",
    },
    "doc_summarize": {
        "doc_id": "请问需要为哪个文档生成摘要？",
    },
    "doc_proofread": {
        "doc_id": "请问需要审校哪个文档？",
    },
    "agent_memory_search": {
        "query": "请问您想查找哪方面的历史信息？",
    },
}


def generate_param_question(
    tool_name: str,
    missing_params: List[str],
    schema: Dict[str, Any],
) -> str:
    """Generate a natural-language question asking the user for missing tool parameters.

    Uses preset templates when available; falls back to schema descriptions.
    """
    questions: List[str] = []
    templates = _PARAM_QUESTION_TEMPLATES.get(tool_name, {})
    properties = schema.get("properties", {})

    for param in missing_params:
        if param in templates:
            questions.append(templates[param])
        else:
            prop = properties.get(param, {})
            desc = prop.get("description", param)
            questions.append(f"请提供 {desc}")

    if not questions:
        return (
            f"调用 {tool_name} 需要补充一些信息，"
            f"请问您能再详细描述一下需求吗？"
        )

    return " ".join(questions)
