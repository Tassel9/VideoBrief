# DocFlow 结构化+非结构化混合检索 — 实施方案

日期：2026-07-03
状态：待实现

> 2026-07-28 基线更新：结构化检索后续应复用 MySQL 8.4 与 `toolbox-mysql`；正文旧 PostgreSQL/SQLite 路由需在实施前重新审计。

> 对照需求：`../requirements/HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md`。
> 本计划用于在 DocFlow 中补齐"结构化数据（SQL）+ 非结构化文档（RAG）混合检索"能力，打通路由 → 并行 → 融合的全链路。
> 前置条件：ReAct Function Calling、ToolRouter、HybridRetriever、MCP Client/Registry 均已可用。

---

## 总览

```text
Phase 0  前置补丁与基座加固
  HSR0-0  冻结 data_source 路由 schema 和数据库查询结果契约
  HSR0-1  新增混合检索路由关键词字典与规则文件
  HSR0-2  创建评测用例骨架

Phase 1  核心链路（P0）—— 路由 + 工具 + 并行 + 融合
  HSR1-0  ToolRouter 新增 data_source 三路分类（R-HSR01）
  HSR1-1  database_query 工具注册 + handler 实现（R-HSR02）
  HSR1-2  hybrid 并行编排（R-HSR03）
  HSR1-3  混合结果融合 prompt 模板（R-HSR04）

Phase 2  安全与增强（P1）
  HSR2-0  SQL 安全校验层（R-HSR06）
  HSR2-1  MCP SQL Server 适配器 + 内置 SQLite MCP Server（R-HSR05）
  HSR2-2  Text-to-SQL schema 上下文注入 + few-shot（R-HSR07）

Phase 3  评测与文档（P2）
  HSR3-0  混合检索评测用例 + 自动评测脚本（R-HSR08）
  HSR3-1  更新 IMPL Tracker / Changelog / README / .env.example
  HSR3-2  全量回归测试
```

---

## 状态口径

| 状态 | 含义 |
|---|---|
| 未开始 | 尚未实施 |
| 进行中 | 代码编写中 |
| 部分完成 | 核心代码已落地，集成/端点/测试未完成 |
| 已完成 | 代码、测试、文档到位，通过验收 |
| 阻塞 | 依赖未满足 |
| 暂缓 | 主动推迟 |

### 当前状态（2026-07-03）

| Phase | 编号 | 需求 | 状态 | 备注 |
|---|---|---|---|---|
| Phase 0 | R-HSR01 | 路由 schema 与配置文件 | 未开始 | — |
| Phase 0 | — | 评测用例骨架 | 未开始 | — |
| Phase 1 | R-HSR01 | data_source 三路分类 | 未开始 | — |
| Phase 1 | R-HSR02 | database_query 工具 | 未开始 | — |
| Phase 1 | R-HSR03 | 并行编排 | 未开始 | — |
| Phase 1 | R-HSR04 | 融合 prompt | 未开始 | — |
| Phase 2 | R-HSR06 | SQL 安全控制 | 未开始 | — |
| Phase 2 | R-HSR05 | MCP SQL Server 适配 | 未开始 | — |
| Phase 2 | R-HSR07 | Text-to-SQL 增强 | 未开始 | — |
| Phase 3 | R-HSR08 | 评测体系 | 未开始 | — |

---

## Phase 0：前置补丁与基座加固

**目标**：在正式编码前固定数据契约、路由规则配置文件和测试骨架，避免后续返工。

### HSR0-0：冻结 data_source 路由 schema 和数据库查询结果契约

**新增文件**：`mcp/data_source_router.py`

```python
from dataclasses import dataclass, field
from typing import Literal, Optional, List, Dict, Any

DataSourceMode = Literal["structured_only", "unstructured_only", "hybrid", "unknown"]

@dataclass
class DataSourceRoute:
    """data_source 路由决策结果"""
    mode: DataSourceMode
    confidence: float           # 0.0 ~ 1.0
    rules_hit: List[str] = field(default_factory=list)
    reason: str = ""

@dataclass
class SQLResult:
    """数据库查询结果的结构化契约"""
    columns: List[Dict[str, str]]    # [{"name": "product", "type": "TEXT"}, ...]
    rows: List[List[Any]]
    row_count: int
    truncated: bool = False
    sql: str = ""
    source: str = ""                 # 数据库标识，如 "sales_db (PostgreSQL)"
    error: Optional[str] = None
    latency_ms: float = 0.0
```

**需要补充的枚举**（放入 `mcp/data_source_router.py` 或 `core/route_trace.py`）：

```python
@dataclass
class HybridFusionContext:
    """混合检索结果融合上下文，注入 Agent prompt"""
    sql_result: Optional[SQLResult] = None
    rag_chunks: List[Dict[str, Any]] = field(default_factory=list)
    sql_error: Optional[str] = None
    rag_error: Optional[str] = None

    def is_sql_available(self) -> bool:
        return self.sql_result is not None and self.sql_result.error is None

    def is_rag_available(self) -> bool:
        return len(self.rag_chunks) > 0 and self.rag_error is None

    def is_hybrid_available(self) -> bool:
        return self.is_sql_available() and self.is_rag_available()
```

### HSR0-1：创建路由规则配置文件

**新增文件**：`config/query_routing.yaml`

```yaml
# DocFlow 查询路由规则配置
# 用于 ToolRouter 的 data_source 三路分类（R-HSR01）

data_source_routing:
  structured_only:
    keywords:
      aggregation:
        - "最多"
        - "最少"
        - "最高"
        - "最低"
        - "平均"
        - "总和"
        - "合计"
        - "排名"
        - "排序"
        - "前.*名"
        - "Top"
        - "top"
      comparison:
        - "同比"
        - "环比"
        - "对比"
        - "增长"
        - "下降"
        - "变化"
    # 纯 structured_only：有数据词但无原因/分析词
    exclude_if_present:
      - "原因"
      - "为什么"
      - "分析"
      - "因素"
      - "导致"
      - "解读"
      - "报告"
      - "文档"

  hybrid:
    # 同时出现数据词 + 原因/分析词
    require_both:
      data_keywords:
        - "销售额"
        - "收入"
        - "利润"
        - "订单"
        - "库存"
        - "用户数"
        - "数量"
        - "金额"
        - "价格"
        - "指标"
        - "数字"
        - "数据"
      analysis_keywords:
        - "原因"
        - "为什么"
        - "分析"
        - "因素"
        - "导致"
        - "解读"
        - "影响"
        - "复盘"

  # default: unstructured_only（纯文档/知识查询）
```

### HSR0-2：创建评测用例骨架

**新增文件**：`tests/test_hybrid_structured_retrieval.py`

包含至少 20 条评测用例的占位函数和 fixture 骨架（如 `def test_routing_structured_only_stub(): pass`）。Phase 3（HSR3-0）中将替换占位实现为完整测试逻辑。

**新增目录**：`scripts/eval_hybrid_retrieval/` — 后续放置混合检索评测脚本。

---

## Phase 1：核心链路（P0）

**目标**：打通路 → 工具 → 并行 → 融合的全链路，用最简单的方式实现端到端可用。

### HSR1-0：ToolRouter 新增 data_source 三路分类（R-HSR01）

**修改文件**：`mcp/tool_router.py`

在现有 `ToolRouter` 中新增 `route_data_source()` 方法。

**实现要点**：

```python
# mcp/tool_router.py — 新增方法

class ToolRouter:
    # 新增 data_source 路由
    def route_data_source(self, message: str) -> DataSourceRoute:
        """判断查询应走 SQL / RAG / 混合。

        优先使用 YAML 配置文件（config/query_routing.yaml），
        配置缺失时使用内置规则兜底。
        """
        rules_hit: List[str] = []
        text = message or ""

        # 1. 检查聚合词 + 无分析词 → structured_only
        has_aggregation = any(kw in text for kw in self._structured_kw_aggregation)
        has_comparison = any(kw in text for kw in self._structured_kw_comparison)
        has_analysis = any(kw in text for kw in self._hybrid_analysis_kw)
        has_data = any(kw in text for kw in self._hybrid_data_kw)

        if (has_aggregation or has_comparison) and not has_analysis:
            rules_hit.append("data_source:structured_only")
            return DataSourceRoute(
                mode="structured_only",
                confidence=0.85,
                rules_hit=rules_hit,
                reason="aggregation/comparison keywords without analysis intent",
            )

        # 2. 同时有数据词 + 分析词 → hybrid
        if has_data and has_analysis:
            rules_hit.append("data_source:hybrid")
            return DataSourceRoute(
                mode="hybrid",
                confidence=0.80,
                rules_hit=rules_hit,
                reason="both data and analysis keywords detected",
            )

        # 3. default → unstructured_only
        rules_hit.append("data_source:unstructured_only")
        return DataSourceRoute(
            mode="unstructured_only",
            confidence=0.90,
            rules_hit=rules_hit,
            reason="default to document/knowledge retrieval",
        )
```

**关键词字典加载**：从 `config/query_routing.yaml` 读取，若文件不存在则使用内置默认值。`ToolRouter.__init__` 中调用 `_load_data_source_rules()` 初始化 `self._structured_kw_aggregation`、`self._structured_kw_comparison`、`self._hybrid_data_kw`、`self._hybrid_analysis_kw` 四个列表属性。

**验收**：
- [ ] `route_data_source("列出上个月销售额最高的 10 个产品")` → `structured_only`。
- [ ] `route_data_source("公司的休假政策是什么")` → `unstructured_only`。
- [ ] `route_data_source("Q3 销售额下降的原因是什么")` → `hybrid`。
- [ ] `route_data_source("销售额")` → `unstructured_only`（仅有数据词无分析词无聚合词）。

**涉及文件**：
- `mcp/tool_router.py` — 新增 `route_data_source()` 方法，引用 HSR0-0 中定义的 `DataSourceRoute`

---

### HSR1-1：database_query 工具注册 + handler 实现（R-HSR02）

**新增文件**：`mcp/database_query.py`

**实现要点**：

```python
# mcp/database_query.py

async def database_query_handler(params: Dict[str, Any], context: Any) -> SQLResult:
    """database_query 工具的 handler。

    1. 从 params 获取自然语言 query 和可选的 mcp_server 名称。
    2. 找到已连接的 MCP SQL Server。
    3. 获取目标数据库的 schema 摘要。
    4. 调用 LLM 完成 Text-to-SQL。
    5. 通过 MCP Client 执行 SQL。
    6. 返回结构化 SQLResult。
    """
    query = str(params.get("query", "")).strip()
    mcp_server_name = params.get("mcp_server", "").strip() or None

    if not query:
        return SQLResult(columns=[], rows=[], row_count=0, error="查询内容不能为空")

    # 1. 查找 MCP SQL Server（_find_sql_mcp_server 在同文件 database_query.py 中实现）
    mcp_server = _find_sql_mcp_server(mcp_server_name)
    if mcp_server is None:
        return SQLResult(
            columns=[], rows=[], row_count=0,
            error="未找到可用的数据库连接。请在 MCP 设置中配置 SQL 数据库 Server（server_type=database），"
                  "或在 https://github.com/modelcontextprotocol/servers 查找合适的 MCP Server。"
        )

    # 2. 获取 schema
    schema = await _get_schema_summary(mcp_server)

    # 3. Text-to-SQL（LLM）
    sql = await _text_to_sql(query, schema)

    # 4. 安全检查（Phase 1：最小化内联检查；Phase 2 升级为 sql_guard.validate_sql_safety）
    safe, block_reason = _basic_sql_safety_check(sql)
    if not safe:
        return SQLResult(columns=[], rows=[], row_count=0, sql=sql, error=block_reason)

    # 5. 通过 MCP 执行
    result = await mcp_server.call_tool("sql_query", {"sql": sql})
    return _parse_mcp_sql_result(result, sql, mcp_server.name)
```

**工具注册**（在 `api/main.py` lifespan 中）：

```python
from mcp.database_query import database_query_handler

# 注册 database_query 工具
_tool_manager.register(Tool(
    name="database_query",
    description=(
        "查询外部 SQL 数据库，自动进行 Text-to-SQL 转换（只读 SELECT）。"
        "适用于需要精确数字、统计、排名、聚合的数据查询。"
        "结果包含结构化表格（列名+数据行+行数+执行的 SQL+数据来源）。"
    ),
    category="database",
    tags=["database", "sql", "structured", "query"],
    handler=database_query_handler,
    schema={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "自然语言数据查询，如'上个月销售额 Top 10 产品'",
            },
            "mcp_server": {
                "type": "string",
                "description": "MCP SQL Server 名称（可选，不传则使用默认数据库）",
            },
        },
        "required": ["query"],
    },
    output_schema={"type": "object"},
    cache_ttl=120.0,  # SQL 查询结果缓存 2 分钟
))

# 添加到 Agent 工具白名单（general 和 technical Agent 可调用）
_tool_manager._AGENT_TOOL_WHITELIST["general"].add("database_query")
_tool_manager._AGENT_TOOL_WHITELIST["technical"].add("database_query")
_tool_manager._AGENT_SAFE_TOOLS["general"].add("database_query")
_tool_manager._AGENT_SAFE_TOOLS["technical"].add("database_query")
```

> **注意**：HSR1-1（Phase 1）中 SQL 安全校验先使用最小化内联版本（仅检查 SELECT 开头和基本关键字），完整安全层在 HSR2-0（Phase 2）中通过 `mcp/sql_guard.py` 替换升级。

Phase 1 最小化检查（`_basic_sql_safety_check`，位于 `mcp/database_query.py`）：
```python
def _basic_sql_safety_check(sql: str) -> tuple[bool, str]:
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
```

**验收**：
- [ ] `database_query` 出现在 `GET /skills?source=tools` 返回的工具列表中。
- [ ] 无连接时调用返回结构化错误而非 500。
- [ ] 正常连接时返回包含 `columns`/`rows`/`row_count`/`sql`/`source` 的结果。
- [ ] 同一 query 在 120s 内第二次调用返回缓存结果（`cached: true`）。

---

### HSR1-2：hybrid 并行编排（R-HSR03）

**修改文件**：`agents/base.py`

> **为什么选 `base.py` 而非 `orchestrator.py`**：hybrid 并行编排应发生在单个 Agent 的 ReAct 循环内部（`_handle_react`），而非跨 Agent 编排层。这样每个 Agent（general / technical）都能独立利用 SQL + RAG 混合能力，不需要 Orchestrator 感知数据源路由。
>
> **⚠️ 排序约束**：HSR1-2 的 hybrid 分支最后一步调用 `build_hybrid_fusion_prompt()`，此函数在 HSR1-3（`mcp/hybrid_fusion.py`）中定义。实施方案：先完成 HSR1-3（创建文件+函数签名），再在 HSR1-2 中导入使用；或在 HSR1-2 中先用内联 stub 占位，HSR1-3 完成后替换为正式导入。

在 Agent 的 ReAct 循环中，当 `data_source == "hybrid"` 时，并行发起 SQL + RAG。

**实现要点**：

> **前置**：`BaseAgent` 需持有 `ToolRouter` 引用。在 `api/main.py` lifespan 中创建 `ToolRouter` 实例并通过 `_orchestrator` 或直接注入到 `BaseAgent`。

```python
# agents/base.py — _handle_react 中新增 hybrid 分支

async def _handle_react(self, ...):
    # ... existing ReAct loop ...
    # self._data_source_router 在 lifespan 中注入（类型: ToolRouter）
    data_source_route = self._data_source_router.route_data_source(request.message)

    if data_source_route.mode == "hybrid":
        sql_task = asyncio.create_task(
            self._tool_manager.call("database_query", {"query": request.message})
        )
        rag_task = asyncio.create_task(
            self._tool_manager.call("knowledge_search", {"query": request.message, "top_k": 5})
        )
        sql_result, rag_result = await asyncio.gather(sql_task, rag_task, return_exceptions=True)

        # 从 ToolResult / Exception 中提取 SQLResult 和 RAG chunks
        sql_data = None
        sql_err = None
        if isinstance(sql_result, Exception):
            sql_err = str(sql_result)
        elif sql_result is not None and sql_result.success:
            sql_data = sql_result.data
            # SQLResult.data 自身可能携带业务级错误（如 SQL 语法错误）
            if hasattr(sql_data, 'error') and sql_data.error:
                sql_err = sql_data.error
        else:
            sql_err = getattr(sql_result, 'error', None) or str(sql_result)

        rag_data = []
        rag_err = None
        if isinstance(rag_result, Exception):
            rag_err = str(rag_result)
        elif rag_result is not None and rag_result.success:
            rag_data = rag_result.data if isinstance(rag_result.data, list) else []
        else:
            rag_err = getattr(rag_result, 'error', None) or str(rag_result)

        fusion_ctx = HybridFusionContext(
            sql_result=sql_data,
            rag_chunks=rag_data,
            sql_error=sql_err,
            rag_error=rag_err,
        )
        # 注入融合 prompt → LLM 生成
        fusion_prompt = build_hybrid_fusion_prompt(fusion_ctx)
        # ... continue to LLM call with fusion_prompt ...
    elif data_source_route.mode == "structured_only":
        # 仅走 SQL
        ...
    else:
        # 默认走 RAG（现有逻辑）
        ...
```

**并行调度的 trace 记录**：

```python
# 在 trace 中记录并行执行信息
react_traces.append(ToolTrace(
    tool_name="hybrid_parallel",
    params={"mode": "hybrid", "message": request.message},
    success=fusion_ctx.is_hybrid_available(),
    result_data={
        "sql_available": fusion_ctx.is_sql_available(),
        "rag_available": fusion_ctx.is_rag_available(),
        "sql_latency_ms": ...,  # 从 MCP client stats 获取
        "rag_latency_ms": ...,
        "total_latency_ms": ...,
    },
))
```

**涉及文件**：
- `agents/base.py` — `_handle_react` 中新增 hybrid 分支
- `mcp/data_source_router.py` — `HybridFusionContext` 数据类

---

### HSR1-3：混合结果融合 prompt 模板（R-HSR04）

**新增文件**：`mcp/hybrid_fusion.py`

```python
# mcp/hybrid_fusion.py
from typing import List, Dict, Any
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
        # 格式化为 Markdown 表格
        if sql.columns and sql.rows:
            header = "| " + " | ".join(col["name"] for col in sql.columns) + " |"
            separator = "|" + "|".join("---" for _ in sql.columns) + "|"
            parts.append(header)
            parts.append(separator)
            for row in sql.rows[:50]:  # 只展示前 50 行，避免 prompt 过长
                parts.append("| " + " | ".join(str(cell) for cell in row) + " |")
    elif ctx.sql_error:
        parts.append(f"## 结构化数据\n> ⚠️ 数据库查询未成功：{ctx.sql_error}")

    # ── 文档检索部分 ──
    if ctx.is_rag_available():
        parts.append("## 文档检索结果（来自知识库/文档）")
        for i, chunk in enumerate(ctx.rag_chunks[:5], 1):  # 只展示前 5 个 chunk
            doc_title = chunk.get("title") or chunk.get("doc_name") or "未知文档"
            page = chunk.get("page") or ""
            location = f", 页码: {page}" if page else ""
            parts.append(f"- [来源: {doc_title}{location}] {chunk.get('content', '')[:500]}")
    elif ctx.rag_error:
        parts.append(f"## 文档检索结果\n> ⚠️ 文档检索未找到相关内容：{ctx.rag_error}")

    # ── 回答要求 ──
    parts.append("""
## 回答要求

1. **数据溯源**：涉及数字、百分比、金额等精确数据时，必须标注 `「数据来源: {数据库名}」`。
2. **文档溯源**：涉及原因分析、解读、背景时，必须标注 `「文档来源: {文档名}」`。
3. **交叉验证**：如果数据和文档的结论一致，说明"数据与文档互相印证"。
4. **冲突声明**：如果数据和文档的结论存在矛盾，明确指出冲突点并分别陈述两方的依据。
5. **缺失声明**：如果仅有一路返回了有效结果，需说明另一路的状态（"数据库查询未成功，以下分析仅基于文档内容"或"未找到相关文档，以下仅基于数据库查询结果"）。
6. **不做猜测**：不要编造不在检索结果中的数字或事实。
""")

    return "\n\n".join(parts)
```

**Agent 集成**：在 `BaseAgent._build_system_prompt()` 中，当 `HybridFusionContext` 非空时，将融合 prompt 注入。

**涉及文件**：
- `mcp/hybrid_fusion.py` — 新增文件
- `agents/base.py` — system prompt 注入点

---

## Phase 2：安全与增强（P1）

### HSR2-0：SQL 安全校验层（R-HSR06）

**新增文件**：`mcp/sql_guard.py`

```python
# mcp/sql_guard.py

import re
import os

# 危险 SQL 关键字（必须完全匹配单词，不能误杀合法列名/值）
_DANGEROUS_SQL_KEYWORDS = [
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "EXEC", "EXECUTE", "GRANT", "REVOKE", "MERGE",
]

# 注入模式检测（正则）
_INJECTION_PATTERNS = [
    re.compile(r"'\s*;\s*(DROP|DELETE|INSERT|UPDATE|ALTER)", re.IGNORECASE),
    re.compile(r"UNION\s+SELECT", re.IGNORECASE),
    re.compile(r"--.*$", re.MULTILINE),  # SQL 行注释（含注入载荷如 -- DROP）
    re.compile(r"/\*.*\*/", re.DOTALL),    # 块注释隐藏
    re.compile(r";\s*SELECT", re.IGNORECASE),  # 多语句
]


def validate_sql_safety(sql: str) -> tuple[bool, str]:
    """校验 SQL 安全性。返回 (is_safe, reason)。

    规则：
    1. 必须是 SELECT 开头（只允许 SELECT/WITH/EXPLAIN）
    2. 不包含危险关键字（INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE/CREATE/EXEC/EXECUTE）
    3. 不匹配注入模式
    4. 长度不超过 4000 字符
    """
    clean = sql.strip()

    if len(clean) > 4000:
        return False, "SQL 语句超过 4000 字符限制"

    upper = clean.upper()

    # 必须以 SELECT / WITH / EXPLAIN 开头
    allowed_prefixes = ("SELECT", "WITH", "EXPLAIN")
    if not any(upper.startswith(prefix) for prefix in allowed_prefixes):
        return False, f"只允许 {'/'.join(allowed_prefixes)} 开头的只读查询"

    # 危险关键字检测
    for keyword in _DANGEROUS_SQL_KEYWORDS:
        if re.search(rf'\b{keyword}\b', upper):
            return False, f"SQL 包含禁止的关键字: {keyword}"

    # 注入模式检测
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(clean):
            return False, f"SQL 匹配注入模式: {pattern.pattern}"

    return True, ""
```

**集成到 `database_query_handler`**：在 MCP 调用前执行 `validate_sql_safety()`。

**涉及文件**：
- `mcp/sql_guard.py` — 新增文件
- `mcp/database_query.py` — 调用安全校验

---

### HSR2-1：MCP SQL Server 适配器 + 内置 SQLite MCP Server（R-HSR05）

**新增文件**：`mcp/servers/sqlite_mcp_server.py`

一个轻量级 MCP Server，用 Python 标准库 `sqlite3` 实现，提供：

- `sql_query` 工具：接受 SQL、返回结构化结果
- `get_schema` 工具：返回数据库表名和字段列表
- 只读校验、结果集上限、查询超时
- 默认 `server_type=database` 标签

**MCP Server 注册**（在 `api/main.py` lifespan 中，通过环境变量控制）：

```python
if os.getenv("MCP_SQLITE_ENABLED", "0").lower() in ("1", "true", "yes"):
    sqlite_db_path = os.getenv("MCP_SQLITE_DB_PATH", "./data/sqlite/demo.db")
    # 创建 demo 数据库和示例表（如果不存在）
    _ensure_sqlite_demo_db(sqlite_db_path)
    # 注册 SQLite MCP Server
    _tool_manager._mcp_registry.add_server(MCPServerConfig(
        name="sqlite_local",
        transport="embedded",
        server_type="database",
        ...
    ))
```

**涉及文件**：
- `mcp/servers/__init__.py` — 新增目录
- `mcp/servers/sqlite_mcp_server.py` — 新增文件
- `mcp/mcp_registry.py` — `MCPServerConfig` 新增 `server_type: str = ""` 字段
- `api/main.py` — lifespan 中条件注册

> **实现细节**：`MCPServerConfig` 当前无 `server_type` 字段（仅有 name/transport/command/args/env/allowed_agents 等）。需新增 `server_type: str = ""`，默认空字符串。`_find_sql_mcp_server()` 通过 `server_type == "database"` 过滤。
>
> **transport="embedded" 说明**：`MCPServerConfig.transport` 当前仅支持 `"stdio"` 和 HTTP。内置 SQLite MCP Server 不走子进程/HTTP，而是作为 Python 对象直接调用。实施方案：(a) 在 `MCPClient` 中新增 `EmbeddedTransport` 适配器，包装 `sqlite_mcp_server` 的方法调用；或 (b) `database_query.py` 中检测 `transport="embedded"` 时直接 `import` 并调用本地 server 对象，绕过 MCP 协议层。推荐方案 (a)，保持工具调用路径统一。

---

### HSR2-2：Text-to-SQL schema 上下文注入 + few-shot（R-HSR07）

**修改文件**：`mcp/database_query.py`

**实现要点**：

1. **Schema 获取**：通过 MCP Server 的 `get_schema` 工具自动获取，缓存 300s。
2. **System prompt 模板**：

```python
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
```

3. **Schema 摘要格式**：

```text
表: sales (销售记录)
  列: id (INTEGER, 主键), product_name (TEXT, 产品名称), sales_amount (REAL, 销售额), sale_date (DATE, 销售日期), region (TEXT, 地区)

表: orders (订单)
  列: id (INTEGER, 主键), order_date (DATE, 订单日期), order_amount (REAL, 订单金额), customer_id (INTEGER, 客户ID)
```

> **SQL 方言说明**：以上 few-shot 示例使用 SQLite 语法（`strftime`、`INTEGER`/`REAL`/`TEXT` 类型）。内置 `sqlite_mcp_server` 为默认开发后端，故示例以 SQLite 为准。接入 PostgreSQL/MySQL MCP Server 时，需替换为对应方言的 few-shot 示例（如 `EXTRACT(MONTH FROM ...)`、`DATE_FORMAT(...)` 等）。

---

## Phase 3：评测与文档（P2）

### HSR3-0：混合检索评测用例 + 自动评测脚本（R-HSR08）

**新增文件**：`tests/test_hybrid_structured_retrieval.py`（替换 Phase 0 占位实现，填充实际用例）

**评测用例分布**：

| 类型 | 数量 | 示例 |
|---|---|---|
| structured_only | 6 | "上个月销售额最高的 10 个产品"、"北京仓库存量排名"、"Q3 每月平均订单金额" |
| unstructured_only | 6 | "公司的休假政策是什么"、"合同审核流程有几个步骤"、"API 接口文档中 500 错误怎么处理" |
| hybrid | 8 | "Q3 销售额下降的原因是什么"、"对比一下北京和上海两个地区的销售表现，文档里有什么策略建议" |

**评测维度**：

1. **路由准确率**：`route_data_source()` 的分类是否与人工标注一致。
2. **SQL 执行成功率**：`database_query` 是否能生成合法 SQL 并成功执行。
3. **RAG 命中率**：`knowledge_search` 是否返回相关文档 chunk。
4. **融合回答数值准确性**：LLM 回答中的数字是否与 SQL 结果一致。
5. **来源标注完整性**：回答中是否包含 `「数据来源: ...」` 和 `「文档来源: ...」` 标注。

**评测脚本**：`scripts/eval_hybrid_retrieval/main.py`

```python
# 伪代码
async def run_hybrid_eval():
    cases = load_hybrid_eval_cases()
    results = []
    for case in cases:
        route = router.route_data_source(case.query)
        if route.mode != case.expected_mode:
            results.append({"case": case.id, "metric": "routing", "passed": False, ...})

        if case.expected_mode in ("structured_only", "hybrid"):
            sql_result = await database_query_handler({"query": case.query}, ctx)
            # 检查 SQL 生成和执行

        if case.expected_mode in ("unstructured_only", "hybrid"):
            rag_result = await tool_manager.call("knowledge_search", {"query": case.query})
            # 检查 RAG 命中

        # 对 hybrid 模式额外检查融合回答
        if case.expected_mode == "hybrid":
            answer = await generate_answer_with_fusion(sql_result, rag_result)
            # 检查数值准确性和来源标注

    print_report(results)
```

---

### HSR3-1：更新项目文档

- [ ] `doc/IMPLEMENTATION_TRACKER.md`：新增混合检索专题行。
- [ ] `doc/PROJECT_CHANGELOG.md`：记录本次变更。
- [ ] `.env.example`：新增 `MCP_SQLITE_ENABLED`、`MCP_SQLITE_DB_PATH`、`DB_MAX_RESULT_ROWS`、`DB_QUERY_TIMEOUT_S`、`DB_CACHE_TTL`。
- [ ] `doc/README.md`：更新架构图和功能列表。

### HSR3-2：全量回归测试

- [ ] `python -m pytest tests/ -q` 全量通过，无新增回归。
- [ ] 新增测试 `tests/test_hybrid_structured_retrieval.py` 全部通过。
- [ ] 新增测试 `tests/test_sql_guard.py` 全部通过。
- [ ] `npm run build` 前端构建通过。

---

## 实施注意事项

1. **MCP Server 是外部依赖**：Phase 1 的 `database_query` 工具在没有 MCP SQL Server 连接时只返回错误提示，不会阻塞其他功能。用户需要自行部署 MCP SQL Server（如 `mcp-server-postgres`）或启用内置 SQLite MCP Server。

2. **Text-to-SQL 质量不追求完美**：Phase 1 的 SQL 生成基于 LLM few-shot，对单表简单查询准确率预期 70-80%。复杂 JOIN 和聚合留给后续增强（如接入专门的 Text-to-SQL 模型或 schema-linking 方案）。

3. **缓存一致性**：`database_query` 的 cache_ttl 默认 120s。如果数据库更新频繁，用户应调低 TTL 或禁用缓存（`DB_CACHE_TTL=0`）。

4. **并行执行的异常处理**：`asyncio.gather(return_exceptions=True)` 确保任一路失败不会导致整个请求崩溃。

5. **与现有 Web Search 的关系**：`database_query` + `knowledge_search` 的 hybrid 模式是内部分析型混合（数据库 + 内部文档），与 `web_search`（外部互联网搜索）是互补关系。未来可以扩展为三路并行：SQL + RAG + Web。
