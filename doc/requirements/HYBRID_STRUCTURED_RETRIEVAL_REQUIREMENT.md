# DocFlow 结构化+非结构化混合检索 — 需求规格

日期：2026-07-03
状态：待实现

> 2026-07-28 基线更新：DocFlow 生产关系后端已统一 MySQL 8.4，Google MCP Toolbox 已切 MySQL；本需求仍待实现，正文中的 PostgreSQL/SQLite 选项不是当前默认。

> 文档定位：定义 DocFlow 在"同时跨越结构化数据库和非结构化文档"的混合查询场景中的质量要求。
> 何时阅读：当需要在 DocFlow 中接入 SQL 数据库、实现 Text-to-SQL + RAG 并行检索融合时阅读。
> 不负责：不替代现有 RAG 检索（`knowledge_search` / `doc_search` / `HybridRetriever`）和 Web 搜索（`web_search`）；不覆盖数据库 schema 自动发现（DDL 解析）和完整 SQL 执行沙箱（容器级隔离 / WAF）；SQL 安全控制仅做基础关键字校验和注入模式检测，非完整数据库防火墙。
> 对应计划：`../plans/HYBRID_STRUCTURED_RETRIEVAL_PLAN.md`。
> 前置依赖：`TOOL_USE_AND_PLANNING_REQUIREMENT.md`（ReAct Function Calling 基础设施）、`ROUTING_FUNNEL_REQUIREMENT.md`（路由漏斗）。
> 设计参考：用户提供的企业混合检索架构（QueryRouter → Text-to-SQL + RAG → Prompt 融合 → LLM 生成）。

---

## 1. 背景与现状

### 1.1 问题场景

真实企业场景中，知识同时存在于两种形态：

- **结构化数据**：数据库里的销售数字、用户记录、库存数据（如 MySQL / PostgreSQL / SQLite 业务库）。
- **非结构化文档**：PDF 报告、Wiki、邮件、制度文件。

用户的问题可能需要同时跨越两者。例如：

> "今年 Q3 销售额下降的原因是什么？"

- 数字（Q3 销售额、同比下降百分比）在数据库里。
- 原因分析在经营分析报告（PDF/DOCX）里。

### 1.2 DocFlow 当前能力

| 能力 | 状态 | 位置 |
|---|---|---|
| 文档 RAG（向量 + BM25 混合检索） | ✅ 已实现 | `mcp/hybrid_retriever.py` |
| 知识库检索（ChromaDB） | ✅ 已实现 | `mcp/knowledge_base.py` |
| Web 搜索 | ✅ 已实现 | `mcp/web_search.py` |
| ReAct Function Calling | ✅ 已实现 | `agents/base.py` |
| 意图识别（9 种文档意图） | ✅ 已实现 | `core/intent_recognizer.py` |
| 工具预过滤路由（ToolRouter） | ✅ 已实现 | `mcp/tool_router.py` |
| 多 Agent 编排（并行/串行/混合） | ✅ 已实现 | `agents/orchestrator.py` |
| MCP 外部工具协议 | ✅ 已实现 | `mcp/mcp_client.py` |
| **Text-to-SQL / 结构化数据库查询** | ❌ 缺失 | — |
| **SQL + RAG 跨模路由** | ❌ 缺失 | — |
| **SQL + RAG 结果融合生成** | ❌ 缺失 | — |

### 1.3 目标架构

```text
用户: "Q3 销售额下降的原因是什么？"

[QueryRouter] ─── 判断: 混合查询
    ├── [Text-to-SQL] ──→ Q3 销售数据（结构化表格）
    └── [RAG 检索]  ──→ 经营分析报告相关段落（文本 chunk）

[Prompt 融合] ─── 组装: 精确数据（来自 DB）+ 分析内容（来自文档）

[LLM 生成] ─── "Q3 销售额同比下降 15%（数据来源: sales_db），
                根据 Q3 经营分析报告，主要原因是……"
```

---

## 2. 设计原则

1. **路由先于执行**：先判断查询类型（纯 SQL / 纯 RAG / 混合），再决定执行路径。不对所有查询无差别双路检索，避免不必要的延迟和成本。

2. **并行不串行**：混合查询时 SQL 和 RAG 两路必须异步并行执行，不能串行等待。

3. **来源可溯源**：生成的回答中，数值/表格数据必须标注数据库来源（表名/字段名），分析/解读内容必须标注文档来源（文档名/章节/页码）。

4. **宽度优先于深度**：Phase 1 先打通完整链路（路由 → 并行 → 融合），不追求 SQL 生成的极致准确率。Text-to-SQL 的复杂 JOIN / 聚合 / 窗口函数留给后续迭代。

5. **MCP 优先**：数据库连接通过 MCP 协议接入，不在 DocFlow 核心代码中引入数据库驱动依赖。用户可使用社区 MCP Server（如 `@anthropic/mcp-server-postgres`）或自建。

6. **安全边界明确**：SQL 只读（SELECT only），禁止 DDL / DML / DCL；数据库凭证不进入 LLM prompt；查询结果集大小和超时有硬上限。

7. **MCP 协议天然解耦**：SQL 数据库作为 MCP Server 接入，DocFlow 不直接依赖任何数据库驱动（psycopg2 / pymysql / etc），数据库连接、凭证管理和 schema 发现完全由 MCP Server 负责。

---

## 3. 当前真实差距

| 方向 | 当前事实 | 风险 | 优先级 |
|---|---|---|---|
| SQL 查询能力 | 完全没有 Text-to-SQL 或 SQL 执行工具 | 无法回答任何需要查数据库的问题 | P0 |
| 跨模路由 | `IntentRecognizer` 只分类文档意图，不区分结构化/非结构化数据源 | 混合查询会被错误路由到纯 RAG 或纯文档工具 | P0 |
| 并行执行框架 | `HybridRetriever` 支持双路并行，但仅限 RAG 内部（BM25 + 向量） | 缺少 SQL + RAG 跨模并行编排 | P0 |
| 结果融合 prompt | Agent prompt 中已有 sources 标注模式 | 缺少"精确数据 vs 分析内容"的区分标注格式 | P0 |
| 数据库连接 | 无任何外部数据库连接能力 | 无法触达结构化数据 | P0 |
| MCP 协议支持 | 已有 `MCPClient` / `MCPServerRegistry`，支持 stdio/HTTP MCP Server | 可复用，但未针对 SQL MCP Server 做适配 | P1 |
| SQL 安全控制 | 无 SQL 注入防护、只读强制、结果集限制 | 直接暴露数据库风险极大 | P1 |
| 查询改写 | 无 SQL 相关的 query 改写或 schema 上下文注入 | Text-to-SQL 准确率会很差 | P1 |
| 结果格式化 | 无表格/数值的统一渲染格式 | 前端可能无法正确展示 SQL 返回的结构化数据 | P2 |
| 评测体系 | 无混合查询评测用例 | 后续改动无法回归验证 | P2 |

---

## 4. 需求列表

### R-HSR01：跨模查询路由（P0）

**描述**：在现有 `ToolRouter` 中新增 "SQL vs RAG vs 混合" 的三路分类能力。对用户 query 输出 `data_source` 路由决策。

**路由分类**：

| data_source | 触发条件 | 示例 |
|---|---|---|
| `structured_only` | 纯数据查询（聚合、排序、 Top-N、统计、数字对比），无分析/原因/解读语义 | "列出上个月销售额最高的 10 个产品" |
| `unstructured_only` | 纯知识/文档/政策/概念查询，无数字/表格/统计语义 | "公司的休假政策是什么" |
| `hybrid` | 同时包含数据查询和分析/原因/解读语义 | "Q3 销售额下降的原因是什么" |

**验收标准**：

- [ ] `ToolRouter` 新增 `route_data_source()` 方法，支持 `structured_only` / `unstructured_only` / `hybrid` 三种路由结果。
- [ ] 聚合/对比词（"最多"、"最少"、"平均"、"总和"、"排名"、"Top"、"同比"、"环比"）→ 无分析词时路由到 `structured_only`，同时出现数据词+分析词时路由到 `hybrid`。
- [ ] 原因/分析词（"原因"、"为什么"、"分析"、"因素"、"导致"）+ 数据词 → `hybrid`。
- [ ] 纯概念/政策/制度/定义查询（不含数据词）→ `unstructured_only`。
- [ ] 分类结果进入 `DataSourceRoute.rules_hit`，可追溯为什么做出该路由决策。
- [ ] 路由规则可作为配置文件覆盖（`config/query_routing.yaml`），不硬编码。

---

### R-HSR02：数据库查询工具（P0）

**描述**：注册 `database_query` 工具，允许 Agent 在 ReAct 循环中通过 MCP 协议查询外部 SQL 数据库。

**工具接口**：

```json
{
  "name": "database_query",
  "description": "通过 MCP 协议查询外部 SQL 数据库（只读 SELECT）。自动进行 Text-to-SQL 转换。",
  "parameters": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "description": "自然语言查询，如'上个月销售额 Top 10 产品'"},
      "mcp_server": {"type": "string", "description": "MCP 服务器名称（可选，不传则使用默认数据库）"}
    },
    "required": ["query"]
  }
}
```

**内部链路**：

```text
database_query("上个月销售额 Top 10 产品")
  → Text-to-SQL（LLM + schema context）
  → 通过 MCP 协议调用远端 MCP Server 的 sql_query 工具
  → MCP Server 执行 SELECT（只读校验 + 结果集限制）
  → 返回结构化表格 + 列元数据
```

**验收标准**：

- [ ] `database_query` 工具在 `_tool_manager` 中注册，并添加到 general 和 technical Agent 的工具白名单中（`_AGENT_TOOL_WHITELIST` + `_AGENT_SAFE_TOOLS`）。
- [ ] 工具自动选择已连接的 MCP SQL Server（`server_type=database`）。
- [ ] 调用时生成 SQL（LLM 完成 Text-to-SQL），并通过 MCP 协议发送到 MCP Server 执行。
- [ ] 返回结果包含 `columns`（列名+类型）、`rows`（数据行）、`row_count`、`sql`（执行的 SQL）、`source`（数据库标识）。
- [ ] 无可用 MCP SQL Server 时，返回结构化错误而非静默失败，提示用户配置数据库连接。
- [ ] 工具结果缓存 TTL 可配置（默认 120s），同 query 短期内不重复查库。

---

### R-HSR03：并行检索编排（P0）

**描述**：当路由判定为 `hybrid` 时，SQL 查询和 RAG 检索必须通过 `asyncio.gather` 并行执行，不能串行。

**执行流程**：

```text
hybrid 路由
  → asyncio.gather(
      database_query("Q3 销售额"),
      knowledge_search("Q3 销售额下降原因分析"),
    )
  → 两个结果都就绪后，进入融合阶段
  → 任一路失败不影响另一路（降级为单路回答）
```

**验收标准**：

- [ ] `BaseAgent._handle_react` 支持 hybrid 并行调度的显式路径。
- [ ] SQL 和 RAG 真正并行（通过 `asyncio.gather` 或 `asyncio.create_task`），延迟不叠加。
- [ ] 任一路失败（SQL 超时 / RAG 无结果）时，另一路结果仍然可用，Agent 在回答中标注"数据库查询未成功"或"文档检索未找到相关内容"。
- [ ] 并行调度信息进入 `RouteTrace` / `react_traces`，可观测两路各自的延迟。

---

### R-HSR04：混合结果融合与生成（P0）

**描述**：将 SQL 结果（结构化表格/数值）和 RAG 结果（文档 chunk）统一注入 LLM prompt，要求 LLM 区分"精确数据"和"分析内容"。

**Prompt 融合模板**：

```text
## 结构化数据（来自数据库: {source}）
执行 SQL: {sql}
查询结果（{row_count} 行）：
| {col1} | {col2} | ... |
| {val1} | {val2} | ... |

## 文档检索结果（来自知识库/文档）
- [来源: {doc_title}, 页码: {page}] {chunk_content}
- [来源: {doc_title}] {chunk_content}

## 回答要求
1. 涉及数字、百分比、金额等精确数据时，必须标注「数据来源: {source}」。
2. 涉及原因分析、解读、背景时，必须标注「文档来源: {doc_title}」。
3. 如果数据和文档的结论一致，说明互相印证。
4. 如果数据和文档的结论冲突，明确指出冲突并分别陈述。
5. 如果仅有一路有结果，说明"数据库查询未成功"或"文档检索未找到相关内容"。
```

**验收标准**：

- [ ] Agent system prompt 中注入融合模板，LLM 按要求生成标注来源的回答。
- [ ] 回答中数值标注了数据库来源，分析内容标注了文档来源。
- [ ] 两路结果冲突时，LLM 明确指出冲突而非强行合并。
- [ ] 仅一路有结果时，LLM 标注缺失的数据源。
- [ ] 融合 prompt 构建逻辑封装为独立函数（`build_hybrid_fusion_prompt`，位于 `mcp/hybrid_fusion.py`），可单独测试。

---

### R-HSR05：MCP SQL Server 适配（P1）

**描述**：DocFlow 通过 MCP 协议发现并连接 SQL 数据库，不直接依赖数据库驱动。

**MCP Server 要求**：

- MCP Server 提供 `sql_query` 或等效工具，接受 SQL 字符串、返回结构化结果。
- MCP Server 声明 `server_type: database` 标签，便于 DocFlow 自动发现并分类。
- DocFlow 内置一个轻量级 `sqlite_mcp_server` 作为本地开发和测试的默认后端（可选，通过 `MCP_SQLITE_ENABLED=1` 启用）。

**验收标准**：

- [ ] `MCPServerRegistry` 支持按 `server_type=database` 标签筛选 MCP Server，`_find_sql_mcp_server()` 可定位数据库型 MCP Server。
- [ ] `MCPServerRegistry` 连接数据库型 MCP Server 后自动识别其 `sql_query` / `get_schema` 工具并提供给 `database_query` 使用。
- [ ] 内置 `mcp/servers/sqlite_mcp_server.py` 作为本地开发用的 SQLite MCP Server（可选启用）。
- [ ] `.env.example` 和文档中给出连接 PostgreSQL / MySQL MCP Server 的示例配置。
- [ ] MCP SQL Server 断开时，`database_query` 工具返回明确错误而非崩溃。

---

### R-HSR06：SQL 安全控制（P1）

**描述**：确保 SQL 查询的安全性。

**安全规则**：

1. **只读强制**：DocFlow 侧在发送 SQL 前做关键字检测（`INSERT` / `UPDATE` / `DELETE` / `DROP` / `ALTER` / `TRUNCATE` / `CREATE` / `EXEC` / `EXECUTE`），命中即拒绝。MCP Server 侧也应做二次校验。
2. **结果集上限**：`row_count` 默认上限 1000 行，可配置 `DB_MAX_RESULT_ROWS`。
3. **查询超时**：单次 SQL 执行超时 30s，可配置 `DB_QUERY_TIMEOUT_S`。
4. **凭证安全**：数据库凭证仅在 MCP Server 侧配置，不进入 LLM prompt 和任何 trace。
5. **SQL 注入基础防护**：对常见注入模式（`'; DROP`、`UNION SELECT`、`--` 注释符）做关键字告警。

**验收标准**：

- [ ] `database_query` handler 在执行前进行 SQL 关键字白名单校验（只允许 SELECT 系）。
- [ ] 危险关键字命中时返回结构化 `StructuredToolError`，`error_code=SQL_SECURITY_BLOCKED`。
- [ ] DML/DDL 拦截有单元测试覆盖。
- [ ] 结果集超过 `DB_MAX_RESULT_ROWS` 时截断并标注 `truncated: true`。
- [ ] 查询超过 `DB_QUERY_TIMEOUT_S` 时取消并返回超时错误。

---

### R-HSR07：Text-to-SQL 查询增强（P1）

**描述**：不依赖 LLM 凭空生成 SQL。为 LLM 提供必要的 schema 上下文和 few-shot 示例。

**增强策略**：

1. **Schema 上下文注入**：在 `database_query` 的 system prompt 中注入可用表名、字段名、字段类型和示例数据（前 3 行）。
2. **Few-shot 示例**：为常见查询类型（Top-N、聚合、时间范围过滤、多条件组合）提供 SQL 示例。
3. **查询改写**：对模糊的自然语言查询进行预处理（如"上个月" → 明确日期范围，"Top 10" → `ORDER BY ... LIMIT 10`）。

**验收标准**：

- [ ] `database_query` 的 system prompt 包含目标数据库的 schema 摘要（表名 + 字段列表）。
- [ ] schema 摘要通过 MCP Server 的 `get_schema` 工具自动获取，缓存 300s。
- [ ] 至少内置 3 类 few-shot SQL 示例（Top-N / 聚合 / 时间范围）。
- [ ] SQL 生成失败（LLM 输出非 SQL）时有明确错误提示。

---

### R-HSR08：混合检索评测体系（P2）

**描述**：建立至少 20 条混合查询评测用例，覆盖三种路由类型和两类数据源组合。

**验收标准**：

- [ ] 评测用例至少 20 条：`structured_only` 6 条、`unstructured_only` 6 条、`hybrid` 8 条。
- [ ] 评测维度：路由准确率、SQL 执行成功率、RAG 命中率、融合回答的数值准确性、来源标注完整性。
- [ ] 评测脚本可自动运行，输出 pass/fail 报告。
- [ ] 评测用例和脚本纳入 `scripts/` 和 `tests/` 目录。

---

## 5. 不在范围内的内容

以下能力明确排除在本需求范围之外，留待后续迭代：

| 能力 | 原因 |
|---|---|
| 数据库 schema 自动发现（DDL 解析） | 依赖 MCP Server 提供，DocFlow 不内置 |
| SQL 执行沙箱（容器级隔离） | 安全性依赖 MCP Server 侧实现 |
| 写操作（INSERT/UPDATE/DELETE） | 安全风险高，需完整的审批+回滚机制 |
| 复杂 SQL（多表 JOIN、子查询、窗口函数） | Text-to-SQL 准确率挑战大，Phase 1 先支持单表查询 |
| 图表可视化（前端图表渲染） | 属于前端展示层需求 |
| 实时数据同步（CDC / 流式） | 属于数据工程基础设施 |

---

## 6. 链路总图

```text
用户 query
  │
  ▼
[L1: IntentRecognizer]  ─── 意图分类（现有，不变）
  │
  ▼
[L2: ToolRouter]  ─── 新增 data_source 路由
  │
  ├── structured_only ──→ database_query  ──→ MCP SQL Server
  │
  ├── unstructured_only ─→ knowledge_search / doc_search  ──→ ChromaDB + BM25
  │
  └── hybrid ──→ asyncio.gather(
                    database_query,
                    knowledge_search,
                  )
                  │
                  ▼
              [Prompt 融合]  ──→ LLM 生成  ──→ 回答（含双重来源标注）
```
