# Prompt Caching 集成需求

版本：v0.1
日期：2026-06-25
状态：Phase 0-5 已实施；命中率优化与线上 A/B 待真实流量评估
关联计划：`doc/plans/PROMPT_CACHING_PLAN.md`
外部文档核对日期：2026-06-25

## 0. 当前实现状态

截至 2026-06-25，本需求的 Phase 0-5 工程能力已落地：

- `core/prompt_cache.py` 统一处理 usage normalization、cache hit ratio、trace、OpenAI 参数注入、Anthropic `cache_control` 和 prompt fingerprint。
- OpenAI-compatible 响应保留 `cached_input_tokens`、`prompt_tokens`、`completion_tokens`、`reasoning_tokens` 等字段；Anthropic 非流式和流式路径保留 cache read/create token。
- 主动缓存参数默认关闭：`PROMPT_CACHE_ENABLED=0`、`ANTHROPIC_PROMPT_CACHE_ENABLED=0`；指标解析和 trace 默认可观测，但不记录 prompt 原文。
- `BaseAgent` 的 generation trace 可带 prompt cache 指标，并补充 request_id/provider/model 聚合字段；prompt fingerprint 只记录 hash、长度和动态段 flag。
- `.env.example` 和 `docker-compose.yml` 已补齐默认只观测、主动注入关闭的配置，保证本地和容器默认行为一致。
- 验证：Prompt Caching 专项 + 相关回归 18 passed；扩展受影响回归 92 passed；后端全量 `.venv\Scripts\python.exe -m pytest -q` -> 980 passed, 1 skipped；前端 `npm test` -> 41 passed，`npm run build` 通过。
- 后续 Phase 6/7 仍需基于真实请求样本评估命中率、TTFT、成本和业务质量后再做 prompt 结构优化或线上 A/B。

## 1. 背景

DocFlow 已有多类上下文成本治理能力：

1. `core/tool_result_store.py` 负责长工具输出持久化、预览截断和 `read_tool_result` 回读。
2. `agents/context_compactor.py` 负责 ReAct 消息窗口压缩，包括 tool result budget、snip、micro compact、Headroom 和 LLM summary。
3. `mcp/tool_manager.py` 负责工具级 TTL cache，例如 `doc_search`、`web_search`、`agent_memory_search`。
4. `core/context_optimizer.py` 提供可选 Headroom 内容级优化，默认关闭。

这些能力都发生在 DocFlow 应用层，目标是减少或整理进入模型的上下文。Prompt Caching 是 provider 推理层能力，目标是在请求前缀完全一致时复用已计算的 KV cache，从而降低 prefill 延迟和输入 token 成本。两者可以互补，但不能混为一谈。

当前代码基线：

- `core/llm_client.py` 的 OpenAI-compatible payload 只组装 `model`、`messages`、`stream`、`max_tokens`、`temperature`、`tools`、`tool_choice`、`thinking` 和 `extra_body`，没有专门的 prompt cache 配置。
- `core/llm_client.py::_normalize_usage()` 只保留 `input_tokens`、`output_tokens` 和 `reasoning_tokens`，没有保留 OpenAI `usage.prompt_tokens_details.cached_tokens`，也没有保留 `prompt_tokens` / `completion_tokens` 兼容字段。
- `core/anthropic_adapter.py` 只把 system prompt 放到顶层 `system` 字段，没有传递 Anthropic `cache_control`，且当前 `**extra` 中的 `tools` / `tool_choice` 未写入 Anthropic payload。
- `agents/base.py::_parse_response()` 会把 `resp.usage` 截断为 `input_tokens` / `output_tokens`，后续 trace 若要展示 cache 指标，需要同步保留扩展字段。
- `agents/cost_tracker.py` 仍读取 `prompt_tokens` / `completion_tokens`，新增 canonical usage 字段时必须保持成本追踪兼容。
- `agents/base.py::_build_system_prompt()` 会拼接当前日期、Skill catalog、Skill 推荐标记、已加载 Skill、自动激活 Skill 和 scratchpad 等动态内容，当前整体前缀不一定稳定。

本需求定义 DocFlow 是否、如何接入 provider 层 Prompt Caching。第一阶段目标不是立即追求缓存命中，而是先让命中率、成本和延迟可观测。

## 2. Provider 能力摘要

外部参考：

- OpenAI Prompt Caching: `https://developers.openai.com/api/docs/guides/prompt-caching`
- Anthropic Prompt Caching: `https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching`

实现前必须重新核对官方文档和目标模型支持情况，尤其是 OpenAI Chat Completions、Responses、兼容网关和 Anthropic 原生 Messages API 的参数差异。

### 2.1 OpenAI

已知行为：

- 对支持模型，Prompt Caching 自动生效，不需要 DocFlow 主动开启；DocFlow 的 `PROMPT_CACHE_ENABLED` 只能控制主动参数注入，不能阻止 provider 自身的自动缓存行为。
- 官方文档要求 prompt 至少达到 1024 tokens 才可能产生缓存命中。
- 命中统计通过 `usage.prompt_tokens_details.cached_tokens` 返回。
- 官方文档当前说明 `prompt_cache_retention` 可用于 Responses API 和 Chat Completions；in-memory cache 通常在 5-10 分钟未使用后失效，extended retention 最长 24 小时且只支持部分模型。
- `prompt_cache_key` 会与 prompt 前缀 hash 共同影响路由；同一 prefix + key 组合请求速率过高时可能溢出到其他机器，降低命中率。
- 新模型或特定账户可能支持 `prompt_cache_retention`、`prompt_cache_key` 等请求参数；这些参数不得默认传给 DeepSeek、Qwen、GLM、本地 vLLM 或未知 OpenAI-compatible 网关。

DocFlow 对 OpenAI 的最低要求是先解析并记录 `cached_tokens`，即使不主动传缓存参数，也能知道是否已经吃到自动缓存收益。

### 2.2 Anthropic

已知行为：

- Anthropic 原生 Messages API 支持顶层 `cache_control` 自动缓存，也支持在内容块上放置显式 cache breakpoint。
- Prompt cache 作用于 `tools`、`system`、`messages` 的前缀。
- 命中统计通过 `usage.cache_read_input_tokens`、`usage.cache_creation_input_tokens`、`usage.input_tokens` 等字段返回。
- 默认缓存 TTL 通常较短，1 小时 TTL 可能有额外成本。
- 顶层 automatic caching 适合多轮对话，但不是“只缓存 system prompt”；它会随对话增长移动 breakpoint，可能把历史 user/assistant 消息作为缓存前缀的一部分。
- Anthropic 显式 block-level breakpoint 有数量和位置约束；标错 breakpoint 会导致请求失败或缓存动态内容。
- Anthropic 官方文档当前说明 Claude API / Claude Platform on AWS / Microsoft Foundry 的 prompt cache 使用 workspace 级隔离；若 DocFlow 通过自建网关访问 Anthropic-compatible 端点，必须单独确认网关是否改变隔离边界。
- Anthropic cache hit 要求 cache control 覆盖的 prompt segment 100% 完全一致，包括文本、图片和 block 顺序。

DocFlow 对 Anthropic 的最低要求是 provider 显式开关控制 `cache_control`，并解析 cache read/create token 指标。

## 3. 集成定位

Prompt Caching 在 DocFlow 中应被定义为：

> provider 层、可观测、可关闭、按模型/协议显式启用的前缀复用优化。

它不应成为：

- 应用层工具结果 cache 的替代品。
- Headroom、ContextCompactor 或 `read_tool_result` 的替代品。
- 输出缓存或问答结果缓存。
- 绕过 provider、租户、用户或会话隔离的共享缓存。
- 默认发给所有 OpenAI-compatible 网关的通用参数。

## 4. 目标

1. 在不改变现有回答行为的前提下，记录 provider 返回的 prompt cache 指标。
2. 对 OpenAI 官方 provider 支持 `cached_tokens` 观测，并可选支持官方缓存参数。
3. 对 Anthropic 原生 provider 支持 `cache_control` 配置和 cache read/create 指标。
4. 把 prompt cache 指标写入 trace/log，支持后续计算命中率、成本节省和延迟变化。
5. 梳理 system prompt、tools、Skill catalog、memory、RAG evidence、scratchpad 的稳定/动态边界，为缓存命中率优化提供依据。
6. 保持 `CostTracker`、generation trace、前端 trace summary 对旧 usage 字段的兼容。

## 5. 非目标

1. 不在第一阶段重写整个 prompt 编排系统。
2. 不默认开启 24h 或 1h 这类长保留策略。
3. 不把动态 RAG evidence、memory 召回、用户输入、scratchpad 放进强缓存区。
4. 不把 prompt cache 命中作为正确性依据；缓存只影响成本和延迟，不应改变输出语义。
5. 不为 DeepSeek、Qwen、GLM、本地 vLLM 或未知兼容网关盲目注入 OpenAI/Anthropic 专属参数。
6. 不把 provider cache 指标作为唯一成本口径；仍需和实际 billing/dashboard 对账。

## 6. 功能需求

### R-PC01：Cache 指标解析

描述：扩展 LLM response usage normalization，保留 provider 层 prompt cache 指标。

要求：

1. OpenAI-compatible 响应中若存在 `usage.prompt_tokens_details.cached_tokens`，必须保留为 `cached_input_tokens` 或等价字段。
2. Anthropic 响应中若存在 `cache_read_input_tokens`、`cache_creation_input_tokens`，必须保留。
3. 标准化 usage 必须同时保留 canonical 字段（`input_tokens` / `output_tokens`）和兼容字段（`prompt_tokens` / `completion_tokens`），避免 `CostTracker` 和旧测试失效。
4. 兼容旧响应：无这些字段时不得报错，指标默认为 0 或缺省。
5. `BaseAgent._parse_response()`、stream wrapper 和 generation trace 不得截断 cache 指标。
6. 流式响应和非流式响应的 usage 口径必须一致。

验收：

- 单元测试覆盖 OpenAI 非流式、OpenAI 流式、Anthropic 非流式、Anthropic 流式 usage 解析。
- 现有不含 cache 字段的模型响应测试不回归。

### R-PC02：Trace 与日志观测

描述：将 prompt cache 指标进入现有 trace/log，不记录 prompt 原文。

要求：

1. 记录字段至少包含：`input_tokens`、`output_tokens`、`prompt_tokens`、`completion_tokens`、`cached_input_tokens`、`cache_read_input_tokens`、`cache_creation_input_tokens`、`cache_hit_ratio`。
2. cache hit ratio 只基于 provider 返回的 token 指标计算；无法计算时为空，不伪造。
3. trace 中不得记录完整 system prompt、RAG evidence、用户输入或工具原文。
4. 支持按 provider/model/request id 聚合。
5. OpenAI hit ratio 建议使用 `cached_tokens / prompt_tokens`；Anthropic hit ratio 建议使用 `cache_read_input_tokens / (input_tokens + cache_read_input_tokens + cache_creation_input_tokens)`。

验收：

- 测试覆盖 trace 字段存在、缺失 provider 字段时安全降级、无原文泄露。
- 测试覆盖 `CostTracker` 对新旧 usage 字段均能计算成本。

### R-PC03：OpenAI 官方 Provider 可选配置

描述：仅对明确配置为官方 OpenAI 或已确认支持相关参数的 provider 注入 OpenAI prompt cache 参数。

要求：

1. 新增配置建议：`PROMPT_CACHE_ENABLED=0`、`OPENAI_PROMPT_CACHE_RETENTION=`、`OPENAI_PROMPT_CACHE_KEY_MODE=off|agent|tenant_agent|conversation`。
2. 默认只解析指标，不主动注入 `prompt_cache_retention` 或 `prompt_cache_key`。
3. 只有 provider 标识和 `api_type` 明确允许时才注入参数。
4. 参数注入必须可通过配置关闭。
5. `prompt_cache_key` 的默认粒度不得包含用户输入、RAG 内容或完整 conversation id；`conversation` 模式只用于诊断，否则会降低跨会话共享稳定前缀的命中机会。
6. 若 provider 返回 unknown parameter 或 400，不得自动重试切换到其他 provider，除非请求本身允许 fallback。

验收：

- 单元测试覆盖官方 OpenAI 注入、非 OpenAI provider 不注入、400 错误不被静默吞掉。
- 单元测试覆盖 `prompt_cache_key` 不含用户输入原文。

### R-PC04：Anthropic `cache_control` 支持

描述：对 Anthropic 原生 Messages API 增加显式 Prompt Caching 支持。

要求：

1. 新增配置建议：`ANTHROPIC_PROMPT_CACHE_ENABLED=0`、`ANTHROPIC_PROMPT_CACHE_TTL=5m|1h`、`ANTHROPIC_PROMPT_CACHE_MODE=auto|system_explicit|off`。
2. `auto` 模式使用顶层 `cache_control`，由 Anthropic 自动选择 cache breakpoint；启用前必须在文档和配置说明中确认它可能缓存多轮历史前缀，而不只是 system prompt。
3. `system_explicit` 模式只在 system 可安全表示为 content block 且 adapter 支持该结构后实现；当前字符串 `system` 路径不得伪造 block-level breakpoint。
4. cache_control 不得显式加在空文本块、动态 scratchpad、当前用户输入、RAG evidence 或 tool result 上。
5. 当前 `core/anthropic_adapter.py` 未透传 `tools` / `tool_choice`；Anthropic tools 前缀缓存只有在 adapter 支持 Anthropic tool payload 后才能纳入验收。
6. 解析并记录 Anthropic cache read/create token。

验收：

- 单元测试覆盖 payload 结构、TTL 配置、禁用模式、usage 解析和流式 `message_start/message_delta` usage。
- 测试覆盖 `auto` 模式不会在配置关闭时改变 payload。
- 如果 `system_explicit` 尚未实现，配置为该模式时必须返回清晰错误或显式降级为 off，不能静默伪装成功。

### R-PC05：Prompt 前缀稳定性审计

描述：提供只读审计能力，判断当前请求为什么能或不能命中缓存。

要求：

1. 生成不含原文的 prompt fingerprint metadata，例如稳定区 hash、完整 rendered prompt hash、稳定区长度估算、动态区出现位置、tools 数量、Skill catalog 是否变动。
2. 对 `_build_system_prompt()` 中动态内容给出分类：日期、Skill 推荐、已加载 Skill、自动激活 Skill、scratchpad。
3. 不改变 prompt 内容，仅输出诊断信息。
4. fingerprint 不得记录用户输入、RAG evidence、memory 召回或工具原文；只允许 hash、长度和布尔 flag。

验收：

- 测试覆盖同一 agent/工具集请求的稳定区 fingerprint 稳定，不同 Skill/工具集请求 fingerprint 变化。
- 测试覆盖用户输入变化只影响完整 rendered prompt hash 或动态段 flags，不影响稳定区 fingerprint。

### R-PC06：Prompt 结构优化候选

描述：在有观测数据后，再考虑调整 prompt 结构以提升命中率。

要求：

1. 固定系统约束、Agent 角色、稳定工具 schema、稳定 Skill L1 catalog 应尽量排在前部。
2. 用户输入、recent messages、memory 召回、RAG evidence、scratchpad、自动激活 Skill 正文应排在后部。
3. 日期上下文应评估是否从 system prompt 前部移到动态区，避免每天破坏缓存前缀。
4. 对 Skill 推荐标记应评估是否与 catalog 分离，避免每次用户输入改变 catalog 文本。
5. 对 `tools` schema 排序、Skill catalog 排序和 `available_tools` 过滤结果必须保持确定性。
6. 任意 prompt 结构调整必须有行为回归测试，不能牺牲工具选择、安全约束和回答正确性。

验收：

- A/B 评估证明 cached token 占比提升，且核心工具选择、Skill 加载、安全约束测试不回归。

## 7. 安全与隐私要求

1. DocFlow 主动参数注入必须默认关闭或只观测；provider 自动缓存行为若无法关闭，必须在文档中说明。
2. 不得把用户级敏感内容主动放入可长期保留的缓存区。
3. 对 provider cache 的数据保留策略必须在配置和文档中显式说明。
4. 多租户场景下，`prompt_cache_key` 若使用，必须至少包含 tenant/provider/model 粒度，避免跨租户争用或侧信道风险；不得包含明文用户输入或文档内容。
5. 若使用官方 OpenAI / Anthropic 以外的聚合网关或本地兼容服务，必须在启用前确认 cache 隔离粒度、保留时间和是否共享上游组织级凭据。
6. trace/log 只记录 token 指标、hash 和配置状态，不记录 prompt 原文。

## 8. 配置建议

```env
# Provider prompt caching observability and control
PROMPT_CACHE_METRICS_ENABLED=1
PROMPT_CACHE_ENABLED=0
PROMPT_CACHE_TRACE_ENABLED=1

# OpenAI official API only
OPENAI_PROMPT_CACHE_RETENTION=
OPENAI_PROMPT_CACHE_KEY_MODE=off

# Anthropic native Messages API only
ANTHROPIC_PROMPT_CACHE_ENABLED=0
ANTHROPIC_PROMPT_CACHE_MODE=auto
ANTHROPIC_PROMPT_CACHE_TTL=5m
```

默认策略：

- 指标解析可默认开启，并且不改变请求 payload。
- 参数注入默认关闭。
- 长 TTL 默认关闭。
- 未识别 provider 默认不注入 provider-specific 参数。

## 9. 验收指标

### P0 观测阶段

- 所有现有 LLM 调用行为不变。
- trace 中可看到 cached token 指标，缺失时安全为空。
- 单元测试覆盖 usage normalization。

### P1 Provider 接入阶段

- OpenAI 官方 provider 可选注入参数，不影响非官方兼容 provider。
- Anthropic 原生 provider 可选注入 `cache_control`。
- provider 不支持参数时错误透明可见，不被 generic fallback 掩盖。

### P2 命中率优化阶段

- 在重复请求或多轮 Agent 调用中，cached token 占比可观测提升。
- TTFT 或总延迟有 A/B 对比数据。
- 输入 token 成本节省有 provider usage 或账单侧佐证。
- 工具选择、Skill 加载、RAG grounding、manual model selection 语义不回归。

## 10. 风险

| 风险 | 影响 | 缓解 |
|------|------|------|
| 前缀动态内容过多 | 命中率低 | 先做 fingerprint 审计，再调整 prompt 结构 |
| 兼容网关不支持官方参数 | 请求 400 | provider allowlist + 默认不注入 |
| 长 TTL 带来隐私/成本争议 | 合规风险 | 默认关闭，配置显式启用 |
| cache 指标与账单不完全一致 | 成本判断偏差 | trace 与 dashboard 双重核验 |
| Anthropic cache breakpoint 标错 | 缓存动态内容或请求失败 | auto 默认关闭；`system_explicit` 只有在 content block 支持后启用 |
| prompt 结构调整影响行为 | 工具/Skill 选择回归 | 分阶段 A/B + 回归测试 |
| usage 字段改名破坏成本追踪 | 成本统计错误 | 保留 `prompt_tokens` / `completion_tokens` 兼容字段并覆盖测试 |
| Anthropic auto 缓存历史消息 | 隐私或合规边界不清 | 默认关闭，启用前显式说明缓存范围和 TTL |

## 11. 与现有能力的边界

- Headroom：压缩或改写 prompt 视图，减少发送 token；Prompt Caching 复用 provider 已计算前缀。两者可以同时存在，但 Headroom optimize 输出变化可能降低缓存命中率，audit 模式不应改变命中率。
- ContextCompactor：治理长对话窗口，避免超上下文；Prompt Caching 不解决上下文过长。
- tool_result_store：持久化工具原文并返回预览；Prompt Caching 不负责工具结果回读。
- MCP/tool cache：缓存工具调用结果；Prompt Caching 缓存模型输入前缀的 KV 状态。

## 12. 参考资料

- OpenAI Prompt Caching Guide（2026-06-25 核对）：`https://developers.openai.com/api/docs/guides/prompt-caching`
- Anthropic Prompt Caching Guide（2026-06-25 核对）：`https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching`
