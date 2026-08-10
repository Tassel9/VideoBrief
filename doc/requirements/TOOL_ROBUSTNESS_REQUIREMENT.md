# DocFlow 工具调用健壮性增强 — 需求规格

日期：2026-06-22

> 文档定位：DocFlow 在"工具调用层"的健壮性增强需求，覆盖两阶段工具路由（规则预过滤 → LLM 精挑）、工具调用超时重试、工具参数缺失追问补全、以及现有返回压缩能力的盘点。
> 何时阅读：需要了解当前工具调用链路的可靠性短板和改进方向时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/TOOL_ROBUSTNESS_PLAN.md`。
> 前置分析：2026-06-22 对话中对 `MCPToolManager.call()`、`ReActToolPlanner`、`_handle_react_with_fallback` 的代码级审查。

---

## 1. 需求背景

### 1.1 问题来源

经对 DocFlow 工具调用链路的代码级审查，发现以下四个维度的健壮性缺口：

| 维度 | 问题 | 严重度 |
|---|---|---|
| 工具过多时 LLM 选错 | Function Calling 路径无预过滤，所有工具全量给 LLM；工具数量 > 10 时显著增加选错概率 | **高** |
| 工具调用超时无重试 | 超时后直接走降级/熔断，不做指数退避重试 | **中** |
| 工具参数缺失不追问 | `_validate_params()` 缺参数直接 `ValueError`，无友好追问机制 | **中** |
| 返回太长 | ✅ R-RAG09 双层压缩已落地，此处仅做能力盘点 | **低** |

### 1.2 当前工具选择路径分析

DocFlow 存在两条并行的工具选择路径：

```text
路径 A: Function Calling（LLM 原生 tool_choice="auto"）
  用户消息 → _handle_react() → _call_llm_with_tools(tools=所有工具)
    → LLM 从全部工具中自主选择
  问题：工具 > 10 时 LLM 容易选错；token 消耗大

路径 B: ReActToolPlanner（纯规则，作为 FC 不可用时的降级）
  用户消息 → planner.plan(message, available_tools)
    → 关键词匹配 → 优先级排序 → 去重 → max_steps=3
  问题：完全绕过 LLM，无法理解自然语言意图
```

**核心缺失**：缺少一个"规则/分类器快速预过滤 → 候选工具集缩小到 3-5 个 → LLM 精挑"的两阶段路由。这是业界成熟模式（如 LangChain 的 `ToolSelector`、OpenAI Assistants 的 `tool_choice` 配合 tool filtering）。

### 1.3 现有相关能力盘点

| 已有能力 | 位置 | 说明 |
|---|---|---|
| 工具级超时 | `Tool.timeout_s` + `asyncio.wait_for` | 每工具独立超时，默认 30s |
| 熔断器 | `CircuitBreaker` (三态) | 连续 5 次失败断开 60s |
| 降级回调 | `Tool.fallback` → `_fallback_result()` | 超时/失败后执行备选逻辑 |
| 意图级追问 | `ClarificationNeed` (R-RF06) | 置信度低/意图不明/槽位缺失时追问 |
| 返回压缩 Layer 1 | `safe_tool_result()` | 超 8000 字落盘 + 预览 |
| 返回压缩 Layer 2 | `trim_rag_context()` | token 预算 2048，最少保留 3 条 |
| Agent 工具过滤 | `get_function_definitions_for_agent()` | 按 Agent 类型过滤可见工具 |
| RAG 查询路由 | `route_rag_query()` (R-RAG11) | 按查询特征选检索策略，但这是检索层不是工具选择层 |
| AutoRouter | `core/auto_router.py` (R-RAG08) | 模型选择路由，不是工具选择路由 |

---

## 2. 需求列表

### R-TRS01：两阶段工具路由（规则预过滤 + LLM 精挑）

**优先级**：P0（必须）

**描述**：在 Function Calling 路径中增加一个轻量级预过滤层。当可用工具数量超过阈值（默认 3）时，先用确定性规则/分类器将候选工具缩小到 3-5 个，再交给 LLM 做最终选择。同时保留当前"全量工具给 LLM"作为可配置行为。

**当前痛点**：
- Level 1 Function Calling 路径中 `_call_llm_with_tools(tools=所有工具)` 不经过任何过滤
- 随着 `connect_mcp` 动态接入外部工具，工具数量可能增长到 20+
- LLM 在大量工具描述中容易选错（类似"大海捞针"效应）
- 每条工具描述的 function definition 也消耗 prompt token

**两阶段路由设计**：

```text
可用工具池（全量，如 15 个）
  ↓
[Stage 1] 规则预过滤器（零延迟，确定性）
  ├─ Agent 类型过滤已在调用方完成（`_tools_for_request()` / `get_function_definitions_for_agent()`），不重复
  ├─ 按关键词/意图匹配工具 description 和 tags（新增）
  ├─ 按工具 category 排除（如 `web_search_enabled=False` 时排除 web_search）
  ├─ 实体感知匹配（如检测到制度编号 ZD-2024-003 → 优先检索类工具）
  └─ 输出：候选工具集（3-5 个）
  ↓
[Stage 2] LLM 精挑（Function Calling）
  ├─ 仅传入候选工具集的 function definitions
  └─ LLM 从 3-5 个候选中选择最合适的工具和参数
```

**验收标准**：
- [ ] 新增 `mcp/tool_router.py`，实现 `ToolRouter.filter_candidates()` 方法
- [ ] 预过滤规则（确定性，按优先级叠加）：
  - (a) 关键词匹配：用户消息中的关键词 vs 工具的 `description` + `tags`（利用已有 `Tool.tags` 字段，需确保工具注册时填充）
  - (b) 意图分类 boost：快速判断用户意图（search/generate/code/manage），对应 category 的工具加分
  - (c) 上下文排除：`web_search_enabled=False` 时排除 web_search 等上下文不匹配的工具
  - (d) 保底：如果过滤后候选为空，回退到全量工具
  - 注：Agent 类型过滤已由调用方 `_tools_for_request()` 完成，ToolRouter 不重复执行
- [ ] 预过滤阈值：可用工具 > `TOOL_PREFILTER_THRESHOLD`（默认 3）时触发
- [ ] 环境变量 `TOOL_PREFILTER_ENABLED=1` 控制开关，默认开启
- [ ] 预过滤后的候选工具数量上限 `TOOL_PREFILTER_MAX_CANDIDATES`（默认 5）
- [ ] 预过滤失败或候选为空时，自动降级为全量工具给 LLM
- [ ] 日志记录每次预过滤的工具数量变化（`before` → `after`）和命中规则
- [ ] `ReActToolPlanner` 降级路径不受影响（planner 本身已是规则驱动）
- [ ] 与 `connect_mcp` 动态工具接入兼容（新工具注册后自动参与预过滤）

---

### R-TRS02：工具调用超时重试（指数退避）

**优先级**：P1（重要）

**描述**：在 `MCPToolManager.call()` 中增加可选的指数退避重试机制。当前超时后直接走 `_fallback_result()` + 熔断器，缺少"可能是瞬时故障，等 1 秒再试试"这一层。

**当前痛点**：
- `asyncio.TimeoutError` → 直接 `_fallback_result()`，不做重试
- 网络抖动、ChromaDB 短暂过载等瞬时故障被当作永久失败处理
- 熔断器在连续失败后才断开，但每次失败本身没有自救机会
- R-EH01 已覆盖 LLM API 调用的重试，但**工具调用层没有对应的重试机制**

**与 R-EH01 的关系**：
- R-EH01：LLM API 调用重试（`AsyncLLMMessages.create()` 层）
- R-TRS02：工具 handler 调用重试（`MCPToolManager.call()` 层）
- 两者互补，不重叠

**重试策略**：

```text
工具调用失败（TimeoutError / 临时性异常）
  ↓
判断是否可重试：
  ├─ 可重试：asyncio.TimeoutError、含 "timeout"/"connection" 消息的 RuntimeError
  └─ 不可重试：ValueError（参数错误，此时由 R-TRS03 软校验处理）、PermissionError（权限不足）
  ↓
指数退避重试（最多 N 次）：
  Attempt 1: 立即执行
  Attempt 2: 等待 1s ± 25% jitter
  Attempt 3: 等待 2s ± 25% jitter
  ↓
重试耗尽 → _fallback_result() + 熔断器
```

**验收标准**：
- [ ] `Tool` 数据类新增 `max_retries: int = 0` 字段（默认 0 保持向后兼容）
- [ ] `MCPToolManager.call()` 在 `TimeoutError` 时按 `max_retries` 退避重试
- [ ] 可重试异常类型：`asyncio.TimeoutError`、含 `"timeout"` 或 `"connection"` 等关键词的 `RuntimeError`（httpx/aiohttp 的网络异常通常以 RuntimeError 包裹，按消息模式匹配而非具体类型；不可重试的 Exception 子类如 ValueError/PermissionError 直接放行到现有异常处理链路）
- [ ] 不可重试异常：`ValueError`（参数校验失败，此时由 R-TRS03 软校验处理）、`PermissionError`
- [ ] 退避策略：`base_delay=1s`，指数因子 2，最大延迟 8s，±25% 随机抖动
- [ ] 每次重试记录 WARNING 日志（含 attempt 次数和等待时间）
- [ ] 重试耗尽后行为不变：走 `_fallback_result()` + `breaker.record_failure()`
- [ ] 重试期间仍受 `tool.timeout_s` 约束（每次尝试独立计时）
- [ ] 检索类工具（`knowledge_search`、`doc_search`）在 `MCPToolManager.register()` 调用处显式设置 `max_retries=1`
- [ ] 写类工具（如 `connect_mcp`）保持 `Tool` 数据类默认值 `max_retries=0`，避免重复副作用

---

### R-TRS03：工具参数缺失追问补全

**优先级**：P1（重要）

**描述**：当 LLM Function Calling 返回了工具调用但参数不完整（缺必填字段），或 `_validate_params()` 校验失败时，系统不直接返回 `ValueError`，而是生成友好的追问消息并回传给前端，让用户补充缺失信息后再继续执行。

**当前痛点**：
- `_validate_params()`（`mcp/tool_manager.py:1337`）只做硬校验：缺 `query` → `raise ValueError("工具 knowledge_search 缺少必需参数: query")`
- 异常被 ReAct 循环捕获后变成"工具调用失败"的 observation，LLM 可能：
  - 胡乱猜测参数重试（浪费 token）
  - 直接告诉用户"出错了"（体验差）
  - 放弃工具调用，给出不完整答案
- 没有标准化的"检测缺参数 → 生成追问 → 暂停等待用户补充 → 恢复执行"闭环

**与 R-RF06 的关系**：
- R-RF06（意图级追问）：在意图识别阶段判断"用户意图不明确/信息不足"，追问**业务层面**的问题（如"您是查询文档还是提交审校？"）
- R-TRS03（工具参数追问）：在工具调用阶段判断"参数不完整"，追问**参数层面**的问题（如"请问您要查询哪个制度编号？"）
- 两者互补：R-RF06 在进入工具调用**之前**做追问，R-TRS03 在工具调用**之中**做追问

**验收标准**：
- [ ] 新增 `mcp/param_clarifier.py`，实现 `generate_param_question(tool_name, missing_params, schema) → str`
- [ ] 参数追问模板按工具类型预设（如 `knowledge_search` 缺 query → "请问您要搜索什么内容？"）
- [ ] 模板未覆盖的工具，用参数 schema 的 `description` 字段自动生成追问
- [ ] `MCPToolManager.call()` 中 `_validate_params()` 失败时，不抛出异常，而是返回特殊的 `ToolResult`：
  - `success=False`
  - `error="missing_params"`
  - `data={"missing_params": [...], "clarification_question": "..."}`
- [ ] ReAct 循环中检测到 `error="missing_params"` 时：
  - (a) 通过 `OrchestratorResult.clarification`（`agents/base.py:203`）返回追问消息（注意：`clarification` 字段属于 `OrchestratorResult` 而非 `AgentResponse`）
  - (b) 中断当前 ReAct 循环（设置 `needs_follow_up=False`）
  - (c) 前端展示追问，等待用户输入
- [ ] 用户补充参数后，下一次请求通过 `Request.clarification_response` 字段（需在 `agents/base.py` 的 `Request` 数据类中新增 `clarification_response: Optional[Dict[str, Any]] = None`）携带补充的参数，Agent 从中提取参数继续执行
- [ ] 追问超时或用户跳过追问时，Agent 使用默认参数或降级执行
- [ ] 环境变量 `TOOL_PARAM_CLARIFY_ENABLED=1` 控制开关

---

### R-TRS04：工具返回压缩能力盘点（交叉引用，不新增需求）

**优先级**：P2（参考）

**描述**：盘点 DocFlow 现有的工具返回压缩能力，确保不重复建设。本需求**不定义新的验收标准**，仅做交叉引用。

**现有能力清单**：

| 能力 | 位置 | 默认参数 |
|---|---|---|
| Layer 1 工具结果溢出保护 | `safe_tool_result()` in `mcp/tool_manager.py` | `MAX_TOOL_RESULT_CHARS=8000` |
| Layer 1 JSON 安全截断 | `_safe_json_truncate()` | 保留前 N 个数组元素 |
| Layer 1 溢出落盘 | `format_tool_observation()` → `persist_tool_result()` | `data/tool_results/` |
| Layer 1 分页读取 | `read_tool_result(ref=...)` | `limit=6000` |
| Layer 2 RAG 上下文修剪 | `trim_rag_context()` | `MAX_RAG_CONTEXT_TOKENS=2048`, `MAX_CHUNK_CHARS=600` |
| ReAct 循环截断 | `BaseAgent._format_tool_result()` | 硬截断 2000 字符 |
| 工具结果预算 | `ContextCompactor.tool_result_budget()` | `TOOL_RESULT_BUDGET_BYTES` |
| MCP 结果大小限制 | `_enforce_mcp_result_size()` | `MCP_MAX_RESULT_BYTES` |

**与 R-RAG09 的关系**：上述能力均在 R-RAG09 中定义和验收。R-RAG09 中唯一未完成项是"同文档 chunk 合并展示"。

**已知缺口**（不属本需求范围）：
- 同文档 chunk 合并展示（R-RAG09 未完成项）
- 工具结果智能摘要（用 LLM 压缩非结构化工具结果）

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 工作量 | 状态 |
|---|---|---|---|---|
| R-TRS01 | 两阶段工具路由（规则预过滤 + LLM 精挑） | P0 | 1-2d | � 已完成 |
| R-TRS02 | 工具调用超时重试（指数退避） | P1 | 0.5-1d | 🟢 已完成 |
| R-TRS03 | 工具参数缺失追问补全 | P1 | 1-2d | 🟢 已完成 |
| R-TRS04 | 返回压缩能力盘点 | P2 | — | ✅ 仅盘点（R-RAG09 已覆盖） |

---

## 4. 与其他需求的交叉依赖

| 本需求 | 依赖 | 关系说明 |
|---|---|---|
| R-TRS01 工具路由 | R-TP01 Function Calling | 在 FC 路径上增加预过滤层，不改变 FC 本身 |
| R-TRS01 工具路由 | R-RAG11 动态检索路由 | R-RAG11 的 `route_rag_query()` 是检索策略路由，R-TRS01 是工具选择路由；两者在不同层面，可协同 |
| R-TRS02 超时重试 | R-EH01 LLM API 重试 | 互补：R-EH01 在 LLM 调用层，R-TRS02 在工具 handler 层 |
| R-TRS02 超时重试 | CircuitBreaker | 重试耗尽后仍走熔断器，不改变熔断行为 |
| R-TRS03 参数追问 | R-RF06 意图级追问 | 互补：R-RF06 在意图识别阶段，R-TRS03 在工具调用阶段；共用 `ClarificationNeed` 数据结构 |
| R-TRS03 参数追问 | R-TP02 ReAct 循环 | 追问需要中断 ReAct 循环并等待用户输入，涉及循环控制变更 |

---

## 5. 不允许遗漏的验收线

```text
1. 两阶段路由开启后，预过滤 15 个工具 → 3-5 个候选的延迟 < 5ms（纯规则，不调 LLM）。
2. 预过滤候选为空时自动降级为全量工具，不影响 Function Calling 可用性。
3. 工具重试不改变 `_fallback_result()` 和熔断器的行为——重试耗尽后链路不变。
4. 工具参数追问不阻塞纯文本对话（无工具调用的请求不受影响）。
5. 所有变更不破坏现有 `/documents/chat`、`/chat`、`/react/execute` 接口。
6. 新增行为均有环境变量开关，默认行为与当前版本兼容。
```
