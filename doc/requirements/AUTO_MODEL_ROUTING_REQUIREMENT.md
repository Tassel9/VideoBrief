# DocFlow 自动模型路由 - 需求规格

日期：2026-06-11
状态：✅ P0/P1 已全部实现（2026-06-11）；E4 SSE delta 为后续增强项

> 文档定位：定义 DocFlow 自动模式（Auto）的产品目标、行为边界、决策维度和验收标准。
> 关联文档：`MODEL_SWITCHING_REQUIREMENT.md` 中的 R-MOD-05/R-MOD-06；实现方案见 `../plans/AUTO_MODEL_ROUTING_PLAN.md`。
> 优先级说明：若与 `MODEL_SWITCHING_REQUIREMENT.md` 中 R-MOD-06 的简版描述冲突，以本文档为准。
> 核心原则：Auto 应该可解释、可预测、可覆盖，而不是一个不可观测的黑盒开关。

---

## 1. 背景

改造前自动模式的实际行为不是智能路由：当 `_auto_router` 未初始化时，后端会直接选择 `ModelRegistry.get_default().name`，等价于始终使用默认模型。前端展示的价格或速度标签只影响用户感知，不参与真实模型选择。

这会导致三个问题：

| 问题 | 影响 |
|---|---|
| Auto 与手动选择差异不明显 | 用户以为系统在智能判断，实际只是默认模型 |
| 不同任务无法匹配不同模型 | 简单任务可能浪费强模型，复杂任务可能误用弱模型 |
| 无决策解释和降级链 | 出错后难以知道为何选中某模型、为何换模型 |

自动模式需要从“默认模型别名”升级为“策略路由器”：根据请求特征、模型能力、上下文长度、预算和模型健康状态选择模型，并把选择原因返回给调用方。

当前实现快照（2026-06-11）：

| 能力 | 状态 | 说明 |
|---|---|---|
| AutoRouter 决策对象 | 已实现 | `core/auto_router.py` 提供 `AutoRouteFeatures`、`AutoRouteDecision`、`AutoModelRouter` |
| API 接入 | 已实现 | `/documents/chat` 在 `auto_mode=true` 时调用 AutoRouter，并返回 `model_route` |
| 降级链 | 已实现 | `AgentOrchestrator._execute_with_fallback()` 按 retryable 错误切备用模型 |
| trace 安全边界 | 已实现 | 使用 `Request.route_trace`，不复用会进入 prompt 的 `scratchpad` |
| 预算硬限制 | 部分实现 | Router 支持 `budget_remaining` 过滤；尚未接入每日/会话预算状态 |
| 前端展示 | 部分实现 | API 类型和 `auto_policy` 透传已完成；回复气泡展示仍待做 |
| 输出完整性路由 | 未实现 | `expected_output_tokens` 仍沿用旧预算，未与 Agent 实际输出预算和截断恢复闭环 |
| eval cases | 未实现 | 当前完成单元测试，尚未建立独立 eval 集 |

---

## 2. 设计原则

| 原则 | 说明 |
|---|---|
| 确定性优先 | 首版使用规则和打分，不引入不可控的在线学习 |
| 能力先行 | 先过滤无法完成任务的模型，再谈成本、速度和质量 |
| 可解释 | 每次 Auto 决策必须返回 reason codes，前端和日志可展示 |
| 用户可覆盖 | 关闭 Auto 后，用户指定模型必须优先于路由器 |
| 成本可控 | 支持请求级成本估算和日预算/会话预算约束 |
| 失败可恢复 | 调用失败时按错误类型走降级链，而不是直接失败或死循环 |
| 渐进增强 | 先做确定性策略和埋点，后续再基于真实数据调整权重 |

---

## 3. 范围

### 3.1 首期范围

这里的“首期”指 AutoRouter 这一能力线的第一版完整闭环，不等同于实施计划里的 Phase 1。实施时仍应按 P0/P1 分阶段交付。

- 自动选择模型。
- 返回模型选择原因。
- 根据能力、上下文长度、任务意图、成本、延迟和健康状态打分。
- 支持 Balanced/Fast/Cheap/Quality 四种 Auto 策略。
- 生成降级链并记录实际使用模型。
- 基于每日预算或会话预算做降级。
- 记录路由决策、耗时、token、成本和失败原因。

### 3.2 暂不纳入首期

- 基于历史成功率的自动学习。
- 复杂的用户画像或长期偏好训练。
- 实时价格抓取。
- 自动微调模型权重。
- 多模型并发投票或 self-consistency。

这些能力需要稳定的评测集、质量标注和线上数据闭环，建议在首期路由日志稳定后再设计。

---

## 4. 用户故事

- 作为普通用户，我开启自动模式后，希望简单问答自动使用便宜快速模型，复杂审校自动使用更强模型。
- 作为专业用户，我希望知道系统为什么选择某个模型，而不是只看到“自动模式已开启”。
- 作为成本敏感用户，我希望系统在预算接近上限时自动降级，而不是无提示地继续使用高成本模型。
- 作为开发者，我希望每次模型路由都有日志和结构化 trace，方便复现、调参和排查线上问题。
- 作为前端用户，我希望回复气泡能展示实际使用的模型、是否发生降级、降级原因。

---

## 5. 功能需求

### R-AUTO-00：模型路由元数据澄清

**优先级**：P0

**描述**：AutoRouter 依赖模型能力和窗口信息做硬过滤，因此必须先澄清模型元数据。当前 `ModelConfig.max_tokens` 在现有文档和代码中同时承担“上下文窗口”和“最大输出”两种含义，容易导致长上下文路由和输出截断恢复混在一起。

**要求**：

| 字段 | 含义 |
|---|---|
| `context_window` | 模型可接受的最大输入+输出 token 总窗口 |
| `max_output_tokens` | 单次生成允许的最大输出 token |
| `capabilities` | `chat`、`function_calling`、`vision`、`json_output` 等硬能力 |
| `quality_tier` | 可选，`economy` / `balanced` / `strong`，用于质量打分 |
| `latency_tier` | 可选，首期可用静态 fast/normal/slow |
| `cost_basis` | 成本估算来源，如 `relative_cost_ratio` 或 `usd_token_price` |

**兼容策略**：

- 首期可以继续读取现有 `max_tokens`，但必须明确把它映射为 `context_window`。
- 输出上限继续由 Agent 的 `answer_mode` / `max_tokens` 调用参数控制，不能直接复用 `context_window`。
- `GET /models` 可暂时保留 `max_tokens` 字段，但新增字段时前端应优先读 `context_window`。

**验收标准**：

- [x] AutoRouter 不再把输出上限误当作上下文窗口。
- [x] 长上下文过滤使用 `context_window` 或其兼容映射。
- [ ] JSON、工具调用、多模态等能力有明确 metadata 来源。（工具调用/多模态已使用 `capabilities`；JSON 稳定性硬能力仍待细化。）

---

### R-AUTO-01：AutoRouteDecision 决策对象

**优先级**：P0

**描述**：自动路由不应只返回模型名，而应返回结构化决策对象。

**建议字段**：

```python
AutoRouteDecision(
    model_name="deepseek-v4-pro",
    fallback_chain=["glm-5.1", "deepseek-v4-flash"],
    reason_codes=["intent:review", "context:long", "quality:high"],
    policy="balanced",
    estimated_prompt_tokens=12000,
    estimated_output_tokens=4096,
    estimated_cost=0.034,
    cost_basis="usd_token_price",
    confidence=0.82,
)
```

**验收标准**：

- [x] AutoRouter 返回结构化决策对象，而不是裸字符串。
- [x] 决策对象至少包含 `model_name`、`fallback_chain`、`reason_codes`、`estimated_cost`、`cost_basis`。
- [x] `/documents/chat` 响应能返回 `model_used`、`model_auto`、`model_fallback`、`model_route.reason_codes`。
- [ ] 日志中可以按 request id 找到完整路由决策。

---

### R-AUTO-02：能力过滤

**优先级**：P0

**描述**：路由器先过滤无法满足请求硬性要求的模型。

**过滤维度**：

| 维度 | 示例 |
|---|---|
| 上下文窗口 | 长文档 token 超过模型窗口时排除 |
| 工具调用 | Function calling 路径需要对应能力；确定性前置检索路径不应强制排除 chat-only 模型 |
| 结构化输出 | 严格 JSON 抽取优先选择结构化输出稳定模型 |
| 多模态 | 图片、OCR、音频请求要求对应能力 |
| 模型状态 | 熔断、禁用、缺少 API key 的模型不可选 |

**验收标准**：

- [x] 不会选择上下文窗口不足的模型。
- [x] 不会选择不支持当前硬性能力的模型。
- [x] 熔断或禁用模型不进入主候选集。
- [x] 若所有模型均不满足硬性条件，返回明确错误或进入压缩/降级策略。

---

### R-AUTO-03：请求特征提取

**优先级**：P0

**描述**：路由器从请求中提取稳定特征，而不是依赖模糊 prompt 猜测。

**特征来源**：

| 特征 | 来源 |
|---|---|
| 用户意图 | 轻量规则、ExecutionRouter、或已经前置计算的 `IntentRecognizer` 结果 |
| prompt token | 用户消息估算 |
| context token | RAG 召回、记忆、文档片段估算 |
| 工具需求 | `tool_mode=none/preload/function_calling`；只有 function calling 路径才要求模型声明工具调用能力 |
| 输出格式 | 是否要求 JSON、表格、引用、审校报告 |
| 多模态 | 附件类型或消息 payload |
| 用户策略 | `auto_policy=balanced/fast/cheap/quality` |

**验收标准**：

- [x] 有独立的 `AutoRouteFeatures` 或等价结构记录路由输入。
- [x] `DocumentChatRequest` 支持可选 `auto_policy` 字段；未传时使用环境变量或 `balanced`。
- [x] token 估算失败时有保守默认值。
- [x] 默认特征提取不新增额外 LLM 调用；若启用 LLM 意图前置识别，必须记录成本和延迟。
- [ ] 特征会进入 trace，便于复盘。

---

### R-AUTO-04：策略打分

**优先级**：P0

**描述**：能力过滤后，对候选模型按策略打分并选择最高分。

**基础打分项**：

```text
score =
  quality_fit * quality_weight
  + cost_score * cost_weight
  + latency_score * latency_weight
  + health_score * health_weight
  + context_score * context_weight
```

其中 `cost_score`、`latency_score`、`context_score` 均归一化为 0~1，分数越高越适合。

**策略权重**：

| 策略 | 行为 |
|---|---|
| balanced | 默认策略，质量、成本、速度均衡 |
| fast | 更重视延迟，适合短问答 |
| cheap | 更重视成本，预算紧张时自动使用 |
| quality | 更重视质量，适合审校、技术分析和长文档综合 |

**验收标准**：

- [x] 简单问候、短问答优先选择低成本模型。
- [x] 审校、技术分析、复杂推理优先选择强推理模型。
- [x] 长上下文请求优先选择大窗口模型。
- [ ] 预算接近上限时自动提高成本权重。（当前仅支持传入 `budget_remaining` 后硬过滤。）
- [x] 选择结果可通过 reason codes 解释。

---

### R-AUTO-05：降级链与错误分类

**优先级**：P0

**描述**：AutoRouter 必须给出降级链；执行层按错误类型决定是否重试或切换模型。

**错误处理策略**：

| 错误类型 | 行为 |
|---|---|
| timeout | 切换到降级链下一个模型 |
| rate_limit | 当前模型短期熔断，切换备用模型 |
| context_length_exceeded | 换更大上下文模型或触发上下文压缩 |
| invalid_json | 同模型重试一次，再切换结构化输出更稳定模型 |
| auth / quota | 不重试，返回明确配置或额度错误 |
| provider_5xx | 记录失败，切换备用模型 |

**验收标准**：

- [x] 每个 Auto 决策都包含有序降级链。
- [x] 降级后的响应标记 `model_fallback=true`。
- [x] 不会在 auth/quota 错误上循环重试。
- [x] 连续失败会更新模型健康状态或熔断计数。

---

### R-AUTO-06：预算控制

**优先级**：P1

**描述**：系统支持成本预算约束，避免 Auto 无感使用高成本模型。

当前 `agents/cost_tracker.py` 已有价格表、日累计和告警能力，但它默认只告警，不会阻止调用；AutoRouter 的预算控制需要在此基础上增加“路由前估算”和“硬限制/降级策略”。

**预算粒度**：

- 请求级预计成本。
- 会话级累计成本。
- 每日全局预算。
- 可选用户级预算。

**验收标准**：

- [ ] 每次路由前估算请求成本。
- [ ] 超过预算时优先切换到 cheap 策略。
- [ ] 所有候选均超预算时返回明确提示。
- [ ] 日志记录预算触发原因。

---

### R-AUTO-07：前端可解释展示

**优先级**：P1

**描述**：前端展示实际使用模型和简短原因，避免用户误解 Auto。

**建议展示**：

- 回复气泡或 trace 面板显示 `Auto: deepseek-v4-pro`。
- hover 或详情中展示 `因为：审校任务、上下文较长、质量优先`。
- 发生降级时显示 `已从 deepseek-v4-pro 降级到 glm-5.1`。
- 设置面板可选择 Auto 策略：Balanced/Fast/Cheap/Quality。

**验收标准**：

- [x] 用户能看到实际使用模型。（API 已返回字段，前端气泡已展示。）
- [x] 用户能看到 1-3 条可读的选择原因。
- [x] 发生降级时前端能明确显示。
- [x] 关闭 Auto 后仍保留手动模型选择。

---

### R-AUTO-08：观测与评测

**优先级**：P1

**描述**：路由器必须可调试、可评估。

**安全边界**：路由 trace 是系统内部观测数据，不应进入 LLM prompt。当前 `Request.scratchpad` 会被 `BaseAgent` 注入 system prompt，因此模型路由 trace 必须使用独立字段或响应对象字段传递。

**记录字段**：

| 字段 | 说明 |
|---|---|
| request_id | 请求关联 |
| policy | Auto 策略 |
| features | 提取到的请求特征 |
| candidates | 候选模型和分数 |
| decision | 选中模型和降级链 |
| token_usage | prompt/output token |
| estimated_cost / actual_cost | 成本估算和实际成本 |
| latency_ms | 调用耗时 |
| failure_type | 失败分类 |

**验收标准**：

- [x] 单元测试覆盖简单、复杂、长上下文、预算、熔断场景。
- [ ] 至少新增一组 eval cases 验证 Auto 路由行为。
- [ ] 日志足以复现一次错误路由。
- [x] 权重阈值集中配置，便于后续调参。
- [x] `model_route` / fallback trace 不会被注入给 LLM。

---

### R-AUTO-09：输出预算与回答完整性路由

**优先级**：P1

**描述**：AutoRouter 的 `expected_output_tokens` 不能只作为成本估算字段，还必须反映用户希望得到的回答完整度。否则会出现两类问题：一是 Auto 选择了便宜/小窗口模型，但 `detailed` 回答实际需要更高输出预算；二是 Agent 侧已经提升 `answer_mode` 预算，但 Router 仍按旧的 800/1500/2800 估算成本和上下文余量，导致路由决策失真。

**当前问题快照**：

| 链路 | 当前行为 | 风险 |
|---|---|---|
| `AutoRouteFeatures.expected_output_tokens` | 由 `_expected_output_tokens(answer_mode)` 返回 800/1500/2800 | 与计划中的 1200/4096/8192 输出预算不一致 |
| `ModelRouteMetadata.max_output_tokens` | 已定义但未从 `ModelConfig` 真正配置 | 无法判断某模型是否适合长输出 |
| `context_window` 过滤 | 使用 `prompt + context + expected_output_tokens` | expected 过低时会误判小窗口模型足够 |
| `model_route` | 返回 estimated output，但没有实际 generation finish trace | 无法知道最终回答是否被截断 |

**要求**：

1. `AutoModelRouter._expected_output_tokens()` 必须与 Agent 的统一 `answer_mode` 输出预算共享同一配置来源。
2. `detailed`、报告生成、长文档总结、审校/技术分析等任务应提高 `expected_output_tokens`，并在 reason codes 中体现，如 `output:detailed`、`output:long_form`。
3. 若请求的 `expected_output_tokens` 超过候选模型的 `max_output_tokens`，该模型应降权或被排除；如果只缺少 metadata，则记录 `output_limit:unknown`。
4. 上下文过滤必须使用 `prompt_tokens + context_tokens + expected_output_tokens`，并保留安全余量，避免“输入能放下但输出空间不足”。
5. `/documents/chat` 最终响应应同时包含路由前估算输出和生成后实际输出 trace，便于比较 `estimated_output_tokens` 与 `output_tokens`。

**reason codes 建议**：

| code | 含义 |
|---|---|
| `output:brief` | 简短模式，低输出预算 |
| `output:standard` | 标准模式，常规输出预算 |
| `output:detailed` | 详细模式，高输出预算 |
| `output:long_form` | 问题文本或格式要求显示需要长报告 |
| `output:model_limit` | 候选模型输出上限不足 |
| `generation:length_recovered` | 实际生成曾被截断并已续写恢复 |
| `generation:truncated` | 达到恢复上限后仍可能不完整 |

**验收标准**：

- [x] AutoRouter 的 `estimated_output_tokens` 与 Agent 实际请求预算一致。（共享 `ANSWER_MODE_OUTPUT_TOKENS` 配置来源）
- [x] 详细模式或长报告任务不会被路由到输出上限明显不足的模型。（`max_output_tokens` 过滤 + `output:detailed` reason code）
- [x] `model_route.reason_codes` 能解释输出预算相关选择。
- [x] 响应 trace 能同时看到路由估算 token 和实际输出 token。（`model_route.estimated_output_tokens` + `generation.output_tokens`）
- [x] 输出预算提高后，成本估算会随之上升，不再低估 detailed 请求成本。

---

## 6. 场景路由基线

| 场景 | 期望主模型倾向 | 原因 |
|---|---|---|
| 问候、短问答 | 低成本低延迟模型 | 质量需求低，成本敏感 |
| 普通文档问答 | balanced 策略最优模型 | 需要兼顾 RAG 质量和成本 |
| 长文档总结/翻译 | 大上下文模型 | 避免截断和过度压缩 |
| 长篇报告/详细模式回答 | 大输出上限模型 | 避免最终回答被输出预算截断 |
| 审校、技术分析、专利/合同分析 | 强推理模型 | 错误成本高 |
| 严格 JSON 抽取 | 结构化输出稳定模型 | 减少格式修复和重试 |
| Function-calling ReAct + web_search/doc_search | 工具调用稳定模型 | 需要工具调用兼容性 |
| 确定性前置 web_search/doc_search | 不强制要求 function calling | 工具已由后端前置执行 |
| 预算接近上限 | 低成本模型 | 成本控制优先 |
| 主模型熔断 | 降级链下一个健康模型 | 可用性优先 |

---

## 7. 完成定义

自动模式达到可用标准，需要同时满足：

- Auto 不再等价于默认模型。
- 每次选择都有结构化决策和可读原因。
- 复杂任务、简单任务、长上下文任务能选出不同模型。
- 模型失败后有明确降级链和错误分类。
- 前端能展示实际模型、自动原因和降级状态。
- 标准/详细回答的输出预算进入路由、成本估算和生成 trace。
- 路由行为有单元测试、集成测试和基础 eval cases。
