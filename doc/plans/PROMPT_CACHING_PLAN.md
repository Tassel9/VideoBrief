# Prompt Caching 集成计划

版本：v0.1
日期：2026-06-25
状态：Phase 0-5 已实施；Phase 6/7 待真实流量评估
对应需求：`doc/requirements/PROMPT_CACHING_REQUIREMENT.md`
外部文档核对日期：2026-06-25

## 1. 总体方案

Prompt Caching 采用“三段式”路线：

1. 先观测：解析 provider 返回的 cached token 指标，进入 trace/log，不改变 prompt 和请求参数。
2. 再接入：仅对明确支持的 OpenAI 官方 API 和 Anthropic 原生 Messages API 做配置化参数注入。
3. 后优化：基于真实命中率，再调整 prompt 前缀结构，提升缓存稳定性。

核心原则：

1. 默认不改变现有回答行为。
2. 不把 provider-specific 参数发给未知兼容网关。
3. 不显式标记动态证据、当前用户输入、scratchpad 或敏感内容为 cache breakpoint；Anthropic auto 模式若缓存历史消息，必须默认关闭并显式说明范围。
4. 所有收益必须通过 cached token、延迟和成本数据证明。
5. 与 Headroom、ContextCompactor、tool_result_store 保持职责分离。
6. 保留 `prompt_tokens` / `completion_tokens` 兼容字段，避免影响现有成本追踪和测试。

## 2. 目标落点

实际修改文件：

- `core/llm_client.py`
- `core/anthropic_adapter.py`
- `core/prompt_cache.py`
- `agents/base.py`
- `agents/cost_tracker.py`
- `agents/output_budget.py`
- `.env.example`
- `docker-compose.yml`
- `doc/analysis/TESTING_OVERVIEW.md`
- `doc/PROJECT_ANALYSIS.md`

实际新增测试：

- `tests/test_prompt_cache_usage.py`
- `tests/test_prompt_cache_config.py`
- `tests/test_prompt_cache_trace.py`
- `tests/test_prompt_cache_fingerprint.py`

tracker/changelog 同步：

- 本轮实现完成后已更新 `doc/IMPLEMENTATION_TRACKER.md`、`doc/PROJECT_CHANGELOG.md`、`doc/README.md`、`doc/PROJECT_ANALYSIS.md` 和 `doc/analysis/TESTING_OVERVIEW.md`。
- 仍未执行线上 A/B；Phase 6/7 需要真实 provider cache usage、TTFT、成本和质量数据后继续。

## 3. Phase 0：当前链路核对

状态：已完成（2026-06-25）。

目标：在写代码前确认现有 LLM 调用、usage、trace 和 prompt 组装真实路径。

任务：

1. 核对 `core/llm_client.py::_normalize_usage()`、非流式 `create()`、流式 `stream()` 的 usage 解析。
2. 核对 `core/anthropic_adapter.py` 的非流式和流式 usage 转换。
3. 核对 `BaseAgent._record_prompt_trace()`、`ToolTrace`、前端 trace 展示是否已有 token usage 承载字段。
4. 核对 `BaseAgent._parse_response()` 是否截断 usage 扩展字段。
5. 核对 `CostTracker.record()` 当前只读取 `prompt_tokens` / `completion_tokens` 的成本口径。
6. 核对 `_build_system_prompt()` 动态拼接点：日期、Skill catalog、Skill 推荐、loaded skill、auto skill、scratchpad。
7. 核对 provider/model 配置是否能可靠区分官方 OpenAI、Anthropic 原生 API、DeepSeek/Qwen/GLM 兼容网关。
8. 核对 `core/anthropic_adapter.py` 当前是否透传 `tools` / `tool_choice`；若未透传，Anthropic tools schema caching 不纳入本轮验收。
9. 核对目标 provider 或网关的 cache 隔离粒度：OpenAI 官方、Anthropic 官方 workspace、本地网关、聚合网关必须分开记录。

产出：

- 一份实现前 code audit 记录，可写入 PR 描述或 tracker。
- 确认 P0 只改 usage/trace，不改 prompt 内容。

验证：

```powershell
rg -n "prompt_tokens_details|cached_tokens|cache_read_input_tokens|cache_creation_input_tokens|_normalize_usage|cache_control" core agents tests
```

## 4. Phase 1：Cache 指标解析

状态：已完成（2026-06-25）。

目标：不改变请求 payload，只扩展 usage 数据结构。

任务：

1. 扩展 `LLMResponse.usage` 约定，保留：
   - `input_tokens`
   - `output_tokens`
   - `prompt_tokens`
   - `completion_tokens`
   - `reasoning_tokens`
   - `cached_input_tokens`
   - `cache_read_input_tokens`
   - `cache_creation_input_tokens`
2. OpenAI-compatible 解析：
   - `usage.prompt_tokens`
   - `usage.completion_tokens`
   - `usage.prompt_tokens_details.cached_tokens`
   - `usage.completion_tokens_details.reasoning_tokens`
3. Anthropic 解析：
   - `usage.input_tokens`
   - `usage.output_tokens`
   - `usage.cache_read_input_tokens`
   - `usage.cache_creation_input_tokens`
4. 流式路径保持与非流式一致。
5. `BaseAgent._parse_response()` 返回 usage 时保留完整扩展字段，不能只复制 `input_tokens` / `output_tokens`。
6. `CostTracker.record()` 支持 canonical 字段回退：优先 `prompt_tokens` / `completion_tokens`，缺失时读取 `input_tokens` / `output_tokens`。
7. 缺字段时不报错。

测试：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_usage.py -q
```

验收：

- fake OpenAI usage 能解析 `cached_tokens`。
- fake Anthropic usage 能解析 cache read/create。
- `BaseAgent._parse_response()` 不丢失 cache usage 扩展字段。
- `CostTracker` 对新旧 usage 字段都能计算成本。
- 旧 usage fixture 不回归。

## 5. Phase 2：Trace 与日志接入

状态：已完成（2026-06-25）。

目标：让缓存收益可观测，但不泄露 prompt 原文。

任务：

1. 在 agent response trace 中加入 prompt cache metrics。
2. 计算 `cache_hit_ratio`：
   - OpenAI：`cached_input_tokens / max(prompt_tokens if present else input_tokens, 1)`，若口径不明确则保留 raw 字段不计算。
   - Anthropic：`cache_read_input_tokens / total_input_tokens`，其中 `total_input_tokens = input_tokens + cache_read_input_tokens + cache_creation_input_tokens`。
3. 日志记录 provider、model、request_id、cached token 数、cache read/create token 数、是否启用主动缓存参数。
4. 在 `route_trace["generation"]` 或独立 `route_trace["prompt_cache"]` 中记录指标，避免污染 `route_trace["prompts"]` 的 prompt registry 元数据。
5. 前端 trace 暂不新增 UI 也可，先保证后端 trace 数据可用。

测试：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_trace.py -q
```

验收：

- trace 有指标。
- trace/log 不含完整 prompt。
- provider 未返回 cache 字段时 trace 仍正常。

## 6. Phase 3：OpenAI 官方 Provider 配置

状态：已完成（2026-06-25，默认关闭主动参数注入）。

目标：仅对官方 OpenAI API 或明确 allowlist provider 注入 OpenAI prompt cache 参数。

建议配置：

```env
PROMPT_CACHE_METRICS_ENABLED=1
PROMPT_CACHE_ENABLED=0
PROMPT_CACHE_TRACE_ENABLED=1
OPENAI_PROMPT_CACHE_RETENTION=
OPENAI_PROMPT_CACHE_KEY_MODE=off
```

任务：

1. 在 provider config 中增加 prompt cache capability 标记，例如：
   - `prompt_cache_supported`
   - `prompt_cache_provider=openai`
2. provider allowlist 应优先来自 `ModelConfig` / `ProviderConfig` 显式字段，不只靠 base_url 字符串猜测。
3. 仅当 `PROMPT_CACHE_ENABLED=1` 且 provider allowlist 命中时注入参数。
4. `OPENAI_PROMPT_CACHE_KEY_MODE` 可选策略：
   - `off`：不传 key。
   - `agent`：按 provider/model/agent_type 构造。
   - `tenant_agent`：按 tenant/provider/model/agent_type 构造。
   - `conversation`：按 tenant/user/conv/provider/model 构造，仅用于特定验证；常态不推荐，因为会降低跨会话复用稳定前缀的机会。
5. `prompt_cache_key` 必须是 hash 或结构化非原文标识，不得包含用户输入、RAG evidence、memory 原文或文档正文。
6. 对 `prompt_cache_retention` 的传递保持空值不传；只接受官方支持值，例如 `in_memory` 或 `24h`，并按目标模型支持情况校验。
7. provider 返回 unknown parameter 时，错误透明抛出或按现有 request fallback contract 处理，不做静默切换。

测试：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_config.py -q
```

验收：

- 官方 OpenAI provider 可注入。
- DeepSeek/Qwen/GLM/未知 base_url 不注入。
- 配置关闭时 payload 不变。

## 7. Phase 4：Anthropic `cache_control` 配置

状态：已完成（2026-06-25，默认关闭 `cache_control`）。

目标：对 Anthropic 原生 Messages API 增加可选 prompt caching。

建议配置：

```env
ANTHROPIC_PROMPT_CACHE_ENABLED=0
ANTHROPIC_PROMPT_CACHE_MODE=auto
ANTHROPIC_PROMPT_CACHE_TTL=5m
```

任务：

1. 在 `core/anthropic_adapter.py` 构造 payload 时读取配置。
2. `auto` 模式添加顶层：

```json
{"cache_control": {"type": "ephemeral"}}
```

3. `auto` 模式文档和配置说明必须写清：它可能缓存 `system + messages` 的多轮前缀，不是只缓存 system prompt。
4. `ANTHROPIC_PROMPT_CACHE_TTL=1h` 时添加 TTL，但必须显式配置。
5. `system_explicit` 模式只在 system 可安全表示为 content block 时使用块级 cache breakpoint；若当前适配层只支持字符串 system，则先不实现该模式，返回配置错误或显式降级为 off。
6. 如果未来要缓存 Anthropic tool schema，必须先让 adapter 正确透传 Anthropic 原生 `tools` / `tool_choice`，本阶段不把 tools caching 作为完成条件。
7. 解析并保留 Anthropic cache usage 字段，包括 stream 的 `message_start` 或 `message_delta` usage。

测试：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_config.py tests/test_prompt_cache_usage.py -q
```

验收：

- `auto` 模式 payload 正确。
- `off` 模式 payload 不变。
- TTL 只在显式配置时出现。
- 流式/非流式 usage 均保留 cache read/create。
- `system_explicit` 未实现时有清晰错误或显式 off trace，不静默伪装成功。

## 8. Phase 5：Prompt 前缀稳定性审计

状态：已完成（2026-06-25）。

目标：不改 prompt 内容，先找出缓存命中率低的原因。

任务：

1. 新增 prompt fingerprint helper，输出不含原文的 metadata：
   - provider/model/agent_type
   - stable prefix hash
   - full rendered prompt hash
   - tools schema hash
   - skill catalog hash
   - dynamic sections flags
   - estimated static prefix chars/tokens
2. 在 `_build_system_prompt()` 或调用点记录动态段落：
   - date_context
   - skill_recommendations
   - loaded_skill_marker
   - auto_activated_skill
   - scratchpad
3. 在 trace 中记录 fingerprint 和动态段 flags。
4. 对 OpenAI tools schema 和 Anthropic payload 分别计算 fingerprint；Anthropic 当前未透传 tools 时，tools hash 标记为 unavailable 而不是空 hash。
5. fingerprint 必须保留 block 顺序信息的 hash；Anthropic exact matching 会被 block 顺序变化破坏。

测试：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_fingerprint.py -q
```

验收：

- 同 agent、同工具集、同 Skill catalog 的 stable prefix fingerprint 稳定。
- 用户输入变化不应改变 stable prefix fingerprint，但可以改变 full rendered prompt hash 或 dynamic flags。
- Skill 推荐变化能被标记为动态段变化。

## 9. Phase 6：Prompt 结构优化

状态：待评估，需基于 Phase 1-5 数据决定。

目标：提高 cache hit rate，而不是盲目重构 prompt。

候选调整：

1. 将稳定系统约束、Agent 角色、工具 schema、稳定 Skill L1 catalog 放在最前。
2. 将日期上下文从稳定前缀中拆到动态区，或只在需要联网事实时注入。
3. 将 Skill 推荐标记与基础 catalog 分离，避免用户输入改变 catalog 前缀。
4. 将 auto-activated Skill 正文放在 system prompt 后部，避免污染稳定前缀。
5. 将 scratchpad、memory、RAG evidence 始终放到后部动态区。
6. 固定 `available_tools`、Skill catalog 和 tools schema 的排序，避免无意义顺序变化破坏缓存。

风险控制：

- 每项 prompt 结构调整必须单独提交。
- 每项调整都要跑工具选择、Skill 加载、RAG grounding、manual model selection 相关测试。
- 如果缓存命中率提升但行为回归，不合并。
- 若 Headroom optimize 改写 prompt 视图导致缓存命中下降，应在 A/B 中分开比较 Headroom off/audit/optimize 三种状态。

测试建议：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_skill_loading.py tests/test_react_loop.py tests/test_context_memory_enhance.py tests/test_agent_toolchain_foundation.py -q
```

## 10. Phase 7：A/B 评估

状态：待真实流量与样本量评估；本轮未执行线上 A/B。

目标：用数据证明是否值得继续。

场景：

1. 同一 agent、同一工具集、连续 5 次普通聊天。
2. 同一文档问答会话，连续 5 个相关问题。
3. ReAct 工具调用链，重复触发相同工具 schema。
4. Skill catalog 较长时的 Skill 加载请求。

指标：

- prompt tokens
- cached input tokens
- cache read tokens
- cache creation tokens
- cache hit ratio
- TTFT
- total latency
- provider billed token 对账
- 回答正确性/工具选择是否变化

验收门槛建议：

- P0/P1 只要求指标完整。
- P2 优化至少在两个高频场景中看到稳定 cache hit。
- 若 cached token 占比长期低于 10%，只保留指标观测，不继续做 prompt 重构。

## 11. 验证矩阵

| 验证项 | 命令/方法 | 阶段 |
|--------|-----------|------|
| Usage 解析 | `pytest tests/test_prompt_cache_usage.py -q` | P1 |
| 配置注入 | `pytest tests/test_prompt_cache_config.py -q` | P3/P4 |
| Trace 无原文泄露 | `pytest tests/test_prompt_cache_trace.py -q` | P2 |
| Fingerprint 稳定 | `pytest tests/test_prompt_cache_fingerprint.py -q` | P5 |
| 成本追踪兼容 | `pytest tests/test_phase2.py tests/test_prompt_cache_usage.py -q` | P1/P2 |
| Skill/工具回归 | `pytest tests/test_skill_loading.py tests/test_agent_toolchain_foundation.py -q` | P6 |
| 编译检查 | `python -m compileall core agents tests` | 全阶段 |
| 端到端 smoke | 重复请求同一 agent，检查 cached token 增长 | P7 |

完整后端回归建议：

```powershell
.venv\Scripts\python.exe -m pytest -q
python -m compileall core agents memory mcp tests
```

本轮验证结果（2026-06-25）：

```text
prompt cache focused + related regression tests: 18 passed
extended affected regression tests: 92 passed
backend pytest full: 980 passed, 1 skipped
frontend vitest: 41 passed
frontend build: passed
```

## 12. 回滚策略

1. `PROMPT_CACHE_ENABLED=0`：关闭主动参数注入。
2. `PROMPT_CACHE_METRICS_ENABLED=0`：关闭指标解析之外的 trace 输出。
3. `ANTHROPIC_PROMPT_CACHE_ENABLED=0`：关闭 Anthropic cache_control。
4. 保留 usage 解析字段一般无需回滚；它是兼容性增强。
5. 若 prompt 结构优化引发行为回归，回滚对应 prompt 调整提交，不回滚 usage 指标。
6. 若 provider automatic caching 仍发生，DocFlow 只能停止主动参数注入和本地 trace 展示，不能保证关闭 provider 侧自动缓存。

## 13. 实施顺序建议

优先级：

1. Phase 1 + Phase 2：指标解析和 trace，低风险高价值。
2. Phase 3：OpenAI 继续先只观测；仅在 official provider allowlist 明确后再启用 retention/key。
3. Phase 4：Anthropic auto cache_control，边界清晰但默认关闭，启用前确认缓存范围。
4. Phase 5：fingerprint 审计。
5. Phase 6 + Phase 7：基于数据做 prompt 结构优化和 A/B。

不建议第一步直接做：

- 大规模重排 `_build_system_prompt()`。
- 把长 TTL 作为默认配置。
- 给所有 OpenAI-compatible provider 传 `prompt_cache_retention`。
- 在 Anthropic adapter 未支持 content block system 前伪造 `system_explicit`。
- 为了缓存命中率牺牲 Skill 推荐和安全约束。

## 14. 参考资料

- OpenAI Prompt Caching Guide（2026-06-25 核对）：`https://developers.openai.com/api/docs/guides/prompt-caching`
- Anthropic Prompt Caching Guide（2026-06-25 核对）：`https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching`
