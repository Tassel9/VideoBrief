"""Hybrid fusion prompt builder for SQL + RAG results.

Injects structured data (SQL tables) and unstructured text (document chunks)
into a single LLM prompt with source attribution requirements.
"""

from __future__ import annotations

from typing import Any, Dict, List

from mcp.data_source_router import HybridFusionContext


def build_hybrid_fusion_prompt(ctx: HybridFusionContext) -> str:
    """构建混合检索结果融合 prompt，注入 Agent 的 system prompt。"""
    parts: List[str] = []

    # ── 结构化数据部分 ──
    if ctx.is_sql_available() and ctx.sql_result:
        sql = ctx.sql_result
        parts.append("## 结构化数据（来自数据库: {source}）".format(source=sql.source))
        parts.append(f"执行 SQL: `{sql.sql}`")
        parts.append(f"查询结果（{sql.row_count} 行{f'，已截断' if sql.truncated else ''}）：")
        if sql.columns and sql.rows:
            header = "| " + " | ".join(col["name"] for col in sql.columns) + " |"
            separator = "|" + "|".join("---" for _ in sql.columns) + "|"
            parts.append(header)
            parts.append(separator)
            for row in sql.rows[:50]:
                parts.append("| " + " | ".join(str(cell) for cell in row) + " |")
    elif ctx.sql_error:
        parts.append(f"## 结构化数据\n> ⚠️ 数据库查询未成功：{ctx.sql_error}")

    # ── 文档检索部分 ──
    if ctx.is_rag_available():
        parts.append("## 文档检索结果（来自知识库/文档）")
        for chunk in ctx.rag_chunks[:5]:
            doc_title = chunk.get("title") or chunk.get("doc_name") or "未知文档"
            page = chunk.get("page") or ""
            location = f", 页码: {page}" if page else ""
            parts.append(f"- [来源: {doc_title}{location}] {chunk.get('content', '')[:500]}")
    elif ctx.rag_error:
        parts.append(f"## 文档检索结果\n> ⚠️ 文档检索未找到相关内容：{ctx.rag_error}")

    # ── 回答要求 ──
    parts.append("""## 回答要求

1. **数据溯源**：涉及数字、百分比、金额等精确数据时，必须标注 `「数据来源: {数据库名}」`。
2. **文档溯源**：涉及原因分析、解读、背景时，必须标注 `「文档来源: {文档名}」`。
3. **交叉验证**：如果数据和文档的结论一致，说明"数据与文档互相印证"。
4. **冲突声明**：如果数据和文档的结论存在矛盾，明确指出冲突点并分别陈述两方的依据。
5. **缺失声明**：如果仅有一路返回了有效结果，需说明另一路的状态（"数据库查询未成功，以下分析仅基于文档内容"或"未找到相关文档，以下仅基于数据库查询结果"）。
6. **不做猜测**：不要编造不在检索结果中的数字或事实。
""")

    return "\n\n".join(parts)
