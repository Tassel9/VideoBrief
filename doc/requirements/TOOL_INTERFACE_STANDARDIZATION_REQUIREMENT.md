# DocFlow 工具输入输出接口标准化 — 需求规格

日期：2026-06-27

> 文档定位：DocFlow 工具（Tool）输入/输出接口的标准化需求定义，覆盖参数 Schema、返回结构、错误语义、元数据和版本管理五个维度的规范化改进行动。
> 何时阅读：需要了解当前工具接口设计在 OpenAI/行业最佳实践的对照差距，以及"改到什么程度算合格"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/TOOL_INTERFACE_STANDARDIZATION_PLAN.md`。
> 前置分析：2026-06-27 对话中对 `mcp/tool_manager.py`、`mcp/tool_manifest.py`、`mcp/tool_spec.py`、`tools/file_tools.py`、`api/main.py`、`agents/agent_tool.py` 的代码级审查。

---

## 1. 需求背景

### 1.1 问题来源

接口设计的本质，是把"模型能理解的调用方式"和"系统能稳定执行的工程接口"对齐。经对 DocFlow 工具体系（含 `Tool`、`ToolSpec`、`ToolManifest`、`ToolResult`、文件工具、Agent 工具）的代码级审查，对照 OpenAI 官方工具设计指南的六个原则和五个标准化维度，发现当前工程框架层已有良好基础（JSON Schema 注册、ToolManifest 元数据、统一执行链），但**业务规范层存在六个关键缺口**。

### 1.2 现状总览

| 维度 | 原则 | 现状 | 评价 |
|------|------|------|------|
| 输入 — 参数名自解释 | 参数名应见名知义 | `path`/`content`/`query` 等合理，但 `limit` 不够语义化 | ⚠️ 小瑕疵 |
| 输入 — 结构尽量简单 | 扁平、可枚举 | 普遍扁平，较少深层嵌套 | ✅ 基本符合 |
| 输入 — 必填/选填分明 | schema 声明 required | 所有工具 schema 均声明 required | ✅ 符合 |
| 输入 — 枚举值优先 | 有限集合用 enum | `mode` 用了 enum，但 `doc_type`/`format`/`retrieval_mode` 等关键字段用自由 string | ❌ 覆盖不足 |
| 输出 — 返回结构统一 | 统一字段契约 | `ToolResult` 统一了 success/data/error 框架，但 data 为 Any，各 handler 自行决定内部字段，文件工具返回字段互不一致 | ❌ 框架统一、业务不统一 |
| 输出 — 显式表达状态 | 区分 success/error/empty/partial | 仅有 success: bool，无 empty/partial 等粒度 | ❌ 缺失 |
| 输出 — 结果面向模型可消费 | 结构化，非杂日志 | 部分工具返回结构化 dict，部分返回大段文本 | ⚠️ 不一致 |
| 输出 — 错误可解释 | type/code/retryable 字段 | 错误仅有 message: str，无结构化错误码体系 | ❌ 严重不足 |
| 标准化 — 统一命名规范 | 工具名/字段名/状态码一致 | 工具名统一 snake_case；字段名基本一致但分页字段不统一 | ⚠️ 基本符合 |
| 标准化 — 统一 Schema 风格 | 所有工具遵循同一套规范 | ToolSpec → Tool 注册路径已统一 | ✅ 符合 |
| 标准化 — 统一错误语义 | 超时/权限/不存在等有稳定表达 | 无统一 ErrorCode 枚举，各工具错误表达方式各异 | ❌ 缺失 |
| 标准化 — 统一元数据 | 风险/幂等/成本/权限/可并行 | ToolManifest 含 risk_level/read_write/requires_approval/concurrency_safe，缺 idempotent/estimated_cost | ⚠️ 较好但不完整 |
| 标准化 — 统一版本管理 | 接口有版本意识 | MCP 协议层有 DEFAULT_PROTOCOL_VERSION，但 Tool/ToolSpec 无 version 字段 | ❌ 缺失 |

### 1.3 已有相关能力盘点

| 已有能力 | 位置 | 说明 |
|---|---|---|
| JSON Schema 参数定义 | `Tool.schema` | 所有工具通过标准 JSON Schema 定义输入，可转为 OpenAI function calling 格式 |
| 统一执行链 | `MCPToolManager.call()` | 缓存→熔断→参数校验→执行→重试→重排，六阶段统一管道 |
| ToolManifest 元数据 | `mcp/tool_manifest.py` | risk_level、read_write、requires_approval、concurrency_safe、allowed_agents、allowed_channels、gateway_exposed |
| 声明式注册 | `ToolSpec` + `register_tools()` | 统一的工具注册范式 |
| 参数澄清追问 | `mcp/param_clarifier.py` (R-TRS03) | 缺必填参数时生成人类可读追问，不直接抛异常 |
| 超时重试 | `MCPToolManager.call()` (R-TRS02) | 指数退避重试，可重试异常判断 |
| 两阶段工具路由 | `mcp/tool_router.py` (R-TRS01) | 规则预过滤 → LLM 精挑，减少选错概率 |
| MCP 协议版本 | `DEFAULT_PROTOCOL_VERSION` | MCP 通信协议版本管理 |
| Prompt 版本治理 | `agents/prompt_registry.py` | semver + sha256 + A/B 实验分流，可作为工具版本管理的参考实现 |

---

## 2. 需求列表

### R-TIS01：统一输出结构（UnifiedToolOutput）

**优先级**：P0（必须）

**描述**：定义统一的工具输出数据类 `UnifiedToolOutput`，强制所有工具 handler 返回结构符合统一契约。当前 `ToolResult.data` 是 `Any` 类型，各 handler 返回的 dict 字段各异（如 `write_document` 返回 `{success, path, size, message}`，`read_document` 返回 `{success, path, content, lines, truncated}`），模型难以从异构返回中提取一致信息。

**当前痛点**：

| 工具 | 返回字段 |
|------|---------|
| `write_document` | `{success, path, size, message}` |
| `read_document` | `{success, path, content, lines, truncated}` |
| `edit_document` | `{success, path, replaced, message}` |
| `list_documents` | `{success, files, count}` |
| `export_document` | `{success, path, format, size, mime_type, message}` |
| `doc_search` | list of dict（各字段名随知识库条目结构变化） |

模型很难从上述异构返回中安全地提取"操作是否成功"、"核心结果是什么"、"出了什么错"。

**目标结构**：

```text
UnifiedToolOutput
├─ status: enum("success" | "error" | "empty" | "partial")
│     success: 操作完全成功，结果完整
│     error: 操作失败，查看 error 字段
│     empty: 操作成功但无匹配结果（如搜索无结果，区别于"失败"）
│     partial: 部分成功（如大文件截断、多步任务部分完成）
├─ data: Any           # 核心结果，结构化（列表/字典/字符串）
├─ error: ErrorInfo?   # 失败时的结构化错误（含 type/code/message/retryable）
├─ meta: OutputMeta    # 元数据（可选）
│     ├─ tool_name: str
│     ├─ latency_ms: float
│     ├─ cached: bool
│     ├─ truncated: bool
│     └─ result_count: int
```

**验收标准**：
- [ ] 新增 `mcp/unified_output.py`，定义 `UnifiedToolOutput`、`OutputMeta` 两个 dataclass（`ErrorInfo` 由 R-TIS02 的 `mcp/error_codes.py` 定义，`unified_output.py` 从中导入）
- [ ] `OutputStatus` 枚举为 `success`、`error`、`empty`、`partial`
- [ ] `ToolResult` 新增 `output: Optional[UnifiedToolOutput]` 字段；原有 `data`/`success`/`error` 等字段保持不变（向后兼容）
- [ ] 所有文件工具（`write_document`、`read_document`、`edit_document`、`list_documents`、`export_document`）的返回 dict 统一包装为 `UnifiedToolOutput`
- [ ] 向后兼容：现有代码中 `ToolResult.data`、`ToolResult.success`、`ToolResult.error` 行为不变
- [ ] 不影响现有 ReAct 循环中对 `ToolResult.data` 的消费

---

### R-TIS02：统一错误码体系（ErrorCode）

**优先级**：P0（必须）

**描述**：定义 `ErrorCode` 枚举，覆盖工具调用中所有已知错误类型，并在 `UnifiedToolOutput.error` 中结构化表达。当前错误仅有 `message: str`，模型无法根据错误类型做分支决策（如"是重试还是让用户补充参数"）。

**目标错误码体系**：

```text
ErrorCode 枚举
├─ 参数类
│   ├─ MISSING_REQUIRED_PARAM  # 缺少必填参数
│   ├─ INVALID_PARAM_TYPE      # 参数类型错误
│   └─ INVALID_PARAM_VALUE     # 参数值超出允许范围
├─ 资源类
│   ├─ RESOURCE_NOT_FOUND      # 文档/知识库条目不存在
│   └─ RESOURCE_ALREADY_EXISTS # 创建时冲突
├─ 权限类
│   ├─ PERMISSION_DENIED       # 无权限调用该工具
│   └─ APPROVAL_REQUIRED       # 需要人工审批
├─ 系统类
│   ├─ TIMEOUT                 # 执行超时
│   ├─ CIRCUIT_OPEN            # 熔断器打开中
│   ├─ RATE_LIMITED            # 频率限制
│   └─ INTERNAL_ERROR          # 未知内部错误
└─ 数据类
    ├─ CONTENT_TRUNCATED       # 结果被截断（局部成功）
    └─ EMPTY_RESULT            # 无匹配结果
```

**验收标准**：
- [ ] 新增 `mcp/error_codes.py`，定义 `ErrorCode` 枚举和 `ErrorInfo` dataclass
- [ ] `ErrorInfo` 包含 `type: ErrorCode`、`message: str`、`retryable: bool`、`details: dict`（可选）
- [ ] `MCPToolManager.call()` 中所有错误路径改用 `ErrorInfo` 替代裸字符串
- [ ] 文件工具的错误返回统一包装为 `ErrorInfo`
- [ ] 熔断器打开时返回 `ErrorCode.CIRCUIT_OPEN`
- [ ] 超时时返回 `ErrorCode.TIMEOUT`，且 `retryable=True`
- [ ] 参数校验失败时返回 `ErrorCode.MISSING_REQUIRED_PARAM` 或 `ErrorCode.INVALID_PARAM_TYPE`
- [ ] 权限不足时返回 `ErrorCode.PERMISSION_DENIED`（复用 `ToolManifest.allowed_agents` 检查逻辑）

---

### R-TIS03：枚举参数强化

**优先级**：P1（重要）

**描述**：将所有有限取值集合的参数从自由 `"type": "string"` 改为 `"type": "string" + "enum": [...]`。这是降低"参数漂移"（模型自由生成不在预期内的值）最直接的手段。

**待改造参数清单**：

| 工具 | 参数 | 当前类型 | 应改为 |
|------|------|---------|--------|
| `plan_document` | `doc_type` | `string`（描述中写 `report|guide|...`） | `enum: ["report", "guide", "summary", "proposal", "spec", "general"]` |
| `export_document` | `format` | `string` | `enum: ["docx", "pdf", "html", "md", "txt"]` |
| `doc_search` | `retrieval_mode` | `string`（默认 "hybrid"） | `enum: ["hybrid", "vector", "bm25"]` |
| `write_document` | `mode` | `enum: ["overwrite", "append"]` | ✅ 已合规，无需改造 |
| `list_documents` | `doc_type` | `string` | `enum: ["md", "docx", "txt", "pdf", "html"]` |

**验收标准**：
- [ ] `plan_document` 的 `doc_type` 改为 enum
- [ ] `export_document` 的 `format` 改为 enum
- [ ] `doc_search` 的 `retrieval_mode` 改为 enum
- [ ] `list_documents` 的 `doc_type` 改为 enum
- [ ] 改造后不影响现有调用（enum 值覆盖了所有原有合法输入）
- [ ] 对于 enum 外的输入，schema 验证给出明确的错误提示（"允许值: [a, b, c]"，由 R-TIS02 的 `INVALID_PARAM_VALUE` 承载）

---

### R-TIS04：工具版本管理

**优先级**：P1（重要）

**描述**：给 `ToolSpec` 和 `Tool` 增加 `version: str` 字段，使工具定义具有版本追溯能力。当前 MCP 协议层有版本管理（`DEFAULT_PROTOCOL_VERSION`），但工具层完全没有，工具升级后无法判断调用方是否兼容。Prompt 版本治理（`agents/prompt_registry.py`）的 semver + sha256 模式可作为参考但不照搬——工具版本管理侧重接口兼容性声明，不需要 A/B 分流。

**目标设计**：

```text
ToolSpec.version: str          # semver, 如 "1.0.0"
ToolSpec.deprecated: bool      # 是否已废弃
ToolSpec.superseded_by: str?   # 替代工具名

ToolManifest 增加:
  min_agent_version: str?      # 最低 Agent 版本要求
  breaking_since: str?         # 从哪个版本开始不向后兼容
```

**验收标准**：
- [ ] `ToolSpec` 和 `Tool` dataclass 增加 `version: str = "1.0.0"` 字段
- [ ] 所有现有工具注册处显式声明版本（默认 `"1.0.0"` 向后兼容）
- [ ] `ToolManifest` 增加 `min_agent_version: Optional[str]` 和 `breaking_since: Optional[str]`
- [ ] `list_skills()` 返回值中包含版本信息
- [ ] 可选：在 `to_function_definition()` 的 `description` 字段中追加版本标识（如 `[v1.0.0]`），使模型感知工具版本
- [ ] 不影响现有功能——所有现有工具版本默认 `"1.0.0"`，行为不变

---

### R-TIS05：output_schema 强制校验

**优先级**：P2（建议）

**描述**：将 `ToolSpec.output_schema` 从可选字段提升为必填（或至少对 P0 工具强制），在 `MCPToolManager.call()` 执行成功后对返回值做 schema 校验。当前 `output_schema` 在几乎所有工具注册中均为 `None`，返回值无结构约束。

**验收标准**：
- [ ] 为所有文件工具（5 个）和核心检索工具（`doc_search`、`knowledge_search`）补充 `output_schema`
- [ ] `MCPToolManager.call()` 中，当 `tool.output_schema` 不为 None 且执行成功时，用 `jsonschema` 库校验返回值
- [ ] 校验失败时记录 WARNING 日志（不阻塞返回，避免线上故障），并通过 `ToolResult` 标记 `schema_validated: bool`
- [ ] 可选：环境变量 `TOOL_ENFORCE_OUTPUT_SCHEMA=1` 时，校验失败改为报错

---

### R-TIS06：元数据补全（幂等性 + 成本）

**优先级**：P2（建议）

**描述**：在 `ToolManifest` 中补全 `idempotent`（幂等性）和 `estimated_cost`（预估成本）两个治理维度。当前已有 `risk_level`、`read_write`、`requires_approval`、`concurrency_safe`，补齐后上层调度器可基于完整元数据做更精细的治理决策。

**验收标准**：
- [ ] `ToolManifest` 增加 `idempotent: bool = False`（幂等工具可安全重试）
- [ ] `ToolManifest` 增加 `estimated_cost: str = "low"`（枚举 `low|medium|high`，粗略分级即可）
- [ ] `DEFAULT_TOOL_MANIFESTS` 中为所有工具标注正确的 `idempotent` 和 `estimated_cost`
  - 只读工具（`doc_search`、`read_document`、`list_documents`、`knowledge_search`）：`idempotent=True`
  - 写入工具（`write_document`、`edit_document`、`export_document`）：`idempotent=False`
  - LLM 调用类工具（`doc_summarize`、`doc_proofread`）：`estimated_cost="high"`
  - 纯本地操作（`list_documents`、`read_document`）：`estimated_cost="low"`
- [ ] `list_skills()` 返回中体现这两个新字段

---

### R-TIS07：参数名语义优化

**优先级**：P3（锦上添花）

**描述**：对不够自解释的参数名做重命名。此项不追求一步到位，以渐进兼容方式推进——旧名保留一段时间后废弃。

**待优化参数**：

| 工具 | 当前参数名 | 建议改为 | 理由 |
|------|-----------|---------|------|
| `read_document` | `limit` | `max_lines` | `limit` 过于抽象，不明确是行数还是字节数 |
| `list_documents` | `pattern` | `glob_pattern` | `pattern` 不够明确匹配规则 |

**验收标准**：
- [ ] `read_document` 接受 `max_lines` 参数，`limit` 仍作为别名兼容
- [ ] `list_documents` 接受 `glob_pattern` 参数，`pattern` 仍作为别名兼容
- [ ] 在 ReAct 工具描述中同时注明新旧参数名，引导模型优先使用新名
- [ ] 后续大版本升级时移除旧名

---

## 3. 不做什么（Out of Scope）

| 不做的 | 理由 |
|--------|------|
| 不改变 `MCPToolManager.call()` 的执行链架构 | 缓存→熔断→校验→执行→重试→重排 已成熟稳定 |
| 不引入工具定义的 A/B 实验 | Prompt 已有 A/B 分流（`prompt_experiment.py`），工具层暂不需要 |
| 不重写 MCP 动态工具接入机制 | `connect_mcp` 的 proxy 机制不在本次标准化范围内 |
| 不要求所有工具一次性改造完成 | 按 P0→P1→P2→P3 分阶段推进 |
| 不统一分页字段命名（`top_k` vs `limit` vs `max_results`） | 涉及面太广（检索库、知识库、前端均需联动），留待后续专项治理 |

---

## 4. 需求优先级矩阵

| 需求 ID | 名称 | 优先级 | 建议工期 | 前置依赖 |
|---------|------|--------|---------|---------|
| R-TIS01 | 统一输出结构 | P0 | 1-2d | 无 |
| R-TIS02 | 统一错误码体系 | P0 | 1-2d | R-TIS01（共享 ErrorInfo） |
| R-TIS03 | 枚举参数强化 | P1 | 0.5d | 无 |
| R-TIS04 | 工具版本管理 | P1 | 0.5d | 无 |
| R-TIS05 | output_schema 强制校验 | P2 | 1d | R-TIS01 |
| R-TIS06 | 元数据补全 | P2 | 0.5d | 无 |
| R-TIS07 | 参数名语义优化 | P3 | 0.5d | 无 |

---

## 5. 成功度量

- **输入侧**：所有有限取值集合的参数 100% 使用 enum
- **输出侧**：所有工具返回结构遵循 `UnifiedToolOutput` 契约
- **错误侧**：100% 的错误路径返回结构化 `ErrorInfo`（含 type/code/retryable）
- **元数据侧**：`idempotent` 和 `estimated_cost` 对所有工具正确标注
- **版本侧**：所有工具声明 `version` 字段
- **兼容性**：改造后所有现有测试通过，不引入 regression
