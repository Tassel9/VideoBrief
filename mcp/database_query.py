"""database_query tool — Text-to-SQL via MCP protocol.

Allows Agent to query external SQL databases through MCP-connected servers.
Performs automatic Text-to-SQL conversion using LLM with schema context.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from mcp.data_source_router import SQLResult

logger = logging.getLogger(__name__)

# ── Phase 1 最小化 SQL 安全检查 ──────────────────────────────────────────────

def _basic_sql_safety_check(sql: str) -> Tuple[bool, str]:
    """Phase 1 最小化 SQL 安全检查：仅阻止明显危险操作。"""
    clean = sql.strip()
    if len(clean) > 4000:
        return False, "SQL 语句过长"
    upper = clean.upper()
    if not upper.startswith(("SELECT", "WITH", "EXPLAIN")):
        return False, "仅允许 SELECT/WITH/EXPLAIN 查询"
    for keyword in ("DROP", "DELETE", "INSERT", "UPDATE", "ALTER", "CREATE"):
        if keyword in upper.split():
            return False, f"禁止的 SQL 关键字: {keyword}"
    return True, ""


# ── Phase 2 SQL 安全校验（条件导入，避免循环依赖）───────────────────────────

def _validate_sql_safety(sql: str) -> Tuple[bool, str]:
    """SQL 安全校验：优先使用 sql_guard，降级到基本检查。"""
    try:
        from mcp.sql_guard import validate_sql_safety as _guard
        return _guard(sql)
    except ImportError:
        return _basic_sql_safety_check(sql)


# ── SQL 生成 System Prompt ──────────────────────────────────────────────────

SQL_GENERATION_SYSTEM_PROMPT = """你是一个 SQL 查询生成器。根据用户的自然语言查询和数据库 schema，生成只读的 SQL SELECT 语句。

## 数据库 Schema
{schema_summary}

## 规则
1. 只生成 SELECT 语句（或 WITH ... SELECT）。
2. 不要使用 INSERT / UPDATE / DELETE / DROP / ALTER / CREATE。
3. 使用双引号包裹表名和列名（如果包含特殊字符或大写）。
4. 默认 LIMIT 100（除非用户明确要求更多）。
5. 只返回 SQL 语句本身，不要加解释、不要用 ```sql 包裹。
6. 如果查询无法用当前 schema 表达，返回 "CANNOT_GENERATE: <原因>"。

## 示例
用户: "销售额最高的 10 个产品"
SQL: SELECT product_name, SUM(sales_amount) AS total_sales FROM sales GROUP BY product_name ORDER BY total_sales DESC LIMIT 10

用户: "Q3 每个月的平均订单金额"
SQL: SELECT strftime('%m', order_date) AS month, AVG(order_amount) AS avg_amount FROM orders WHERE order_date >= '2025-07-01' AND order_date < '2025-10-01' GROUP BY month ORDER BY month

用户: "北京和上海的库存对比"
SQL: SELECT city, SUM(stock_quantity) AS total_stock FROM inventory WHERE city IN ('北京', '上海') GROUP BY city

## 当前查询
{user_query}

SQL:"""


# ── MCP SQL Server 发现 ─────────────────────────────────────────────────────

def _find_sql_mcp_server(preferred_name: Optional[str] = None) -> Optional[Any]:
    """查找已注册的数据库型 MCP Server。

    优先匹配 preferred_name，否则返回第一个 server_type=database 的 Server。
    """
    try:
        from mcp.mcp_registry import MCPServerRegistry
        registry = MCPServerRegistry.from_env()
    except Exception:
        logger.debug("MCP registry not available for database_query")
        return None

    candidates: List[Any] = []
    for server in registry.list():
        st = getattr(server, "server_type", "") or ""
        if st == "database":
            candidates.append(server)

    if not candidates:
        return None

    if preferred_name:
        for srv in candidates:
            if srv.name == preferred_name:
                return srv

    return candidates[0]


async def _get_schema_summary(mcp_server: Any) -> str:
    """通过 MCP Server 的 get_schema 工具获取 schema 摘要。"""
    try:
        result = await mcp_server.call_tool("get_schema", {})
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            return result.get("schema", str(result))
        return str(result)
    except Exception as ex:
        logger.warning("Failed to get schema from MCP server %s: %s",
                       getattr(mcp_server, 'name', 'unknown'), ex)
        return "(schema 获取失败，请基于查询语义生成 SQL)"


async def _text_to_sql(user_query: str, schema_summary: str) -> str:
    """调用 LLM 完成 Text-to-SQL 转换。"""
    from core.llm_client import AsyncLLMClient

    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
    model = os.getenv("DEEPSEEK_MODEL", os.getenv("LLM_MODEL", "deepseek-v4-flash"))

    if not api_key:
        return "CANNOT_GENERATE: LLM API key 未配置"

    prompt = SQL_GENERATION_SYSTEM_PROMPT.format(
        schema_summary=schema_summary,
        user_query=user_query,
    )

    client = AsyncLLMClient(api_key=api_key, base_url=base_url)
    try:
        response = await client.chat(
            messages=[{"role": "user", "content": prompt}],
            model=model,
            temperature=0.0,
            max_tokens=500,
        )
        sql = (response.content or "").strip()
        # 清理可能的 markdown 包裹
        sql = re.sub(r'^```(?:sql)?\s*', '', sql)
        sql = re.sub(r'\s*```$', '', sql)
        if not sql or sql.startswith("CANNOT_GENERATE"):
            return sql or "CANNOT_GENERATE: LLM 未返回有效 SQL"
        return sql
    except Exception as ex:
        logger.error("Text-to-SQL generation failed: %s", ex)
        return f"CANNOT_GENERATE: {ex}"


def _parse_mcp_sql_result(raw: Any, sql: str, source: str) -> SQLResult:
    """解析 MCP Server 返回的 SQL 查询结果为 SQLResult。"""
    if isinstance(raw, dict):
        return SQLResult(
            columns=raw.get("columns", []),
            rows=raw.get("rows", []),
            row_count=raw.get("row_count", len(raw.get("rows", []))),
            truncated=raw.get("truncated", False),
            sql=sql,
            source=source,
            error=raw.get("error"),
            latency_ms=raw.get("latency_ms", 0.0),
        )
    if isinstance(raw, (list, tuple)):
        return SQLResult(
            columns=[],
            rows=[[item] for item in raw],
            row_count=len(raw),
            sql=sql,
            source=source,
        )
    return SQLResult(
        columns=[],
        rows=[[str(raw)]],
        row_count=1,
        sql=sql,
        source=source,
    )


# ── database_query handler ──────────────────────────────────────────────────

async def database_query_handler(params: Dict[str, Any], context: Any) -> SQLResult:
    """database_query 工具的 handler。

    1. 从 params 获取自然语言 query 和可选的 mcp_server 名称。
    2. 找到已连接的 MCP SQL Server。
    3. 获取目标数据库的 schema 摘要。
    4. 调用 LLM 完成 Text-to-SQL。
    5. 安全检查 + 通过 MCP 执行 SQL。
    6. 返回结构化 SQLResult。
    """
    query = str(params.get("query", "")).strip()
    mcp_server_name = params.get("mcp_server", "").strip() or None

    if not query:
        return SQLResult(columns=[], rows=[], row_count=0, error="查询内容不能为空")

    # 1. 查找 MCP SQL Server
    mcp_server = _find_sql_mcp_server(mcp_server_name)
    if mcp_server is None:
        return SQLResult(
            columns=[], rows=[], row_count=0,
            error="未找到可用的数据库连接。请在 MCP 设置中配置 SQL 数据库 Server（server_type=database），"
                  "或在 https://github.com/modelcontextprotocol/servers 查找合适的 MCP Server。"
        )

    # 2. 获取 schema
    schema_summary = await _get_schema_summary(mcp_server)

    # 3. Text-to-SQL
    sql = await _text_to_sql(query, schema_summary)

    if sql.startswith("CANNOT_GENERATE"):
        return SQLResult(columns=[], rows=[], row_count=0, sql=sql, error=sql)

    # 4. 安全检查
    safe, block_reason = _validate_sql_safety(sql)
    if not safe:
        return SQLResult(columns=[], rows=[], row_count=0, sql=sql, error=block_reason)

    # 5. 通过 MCP 执行
    try:
        import time as _time
        t0 = _time.monotonic()
        raw_result = await mcp_server.call_tool("sql_query", {"sql": sql})
        latency_ms = (_time.monotonic() - t0) * 1000
        result = _parse_mcp_sql_result(raw_result, sql, getattr(mcp_server, 'name', 'database'))
        result.latency_ms = latency_ms
        return result
    except Exception as ex:
        logger.error("SQL execution via MCP failed: %s", ex)
        return SQLResult(
            columns=[], rows=[], row_count=0, sql=sql,
            source=getattr(mcp_server, 'name', 'database'),
            error=f"SQL 执行失败: {ex}",
        )
