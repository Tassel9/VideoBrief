# DocFlow Anthropic Provider 接入 — 需求规格

日期：2026-06-12
状态：✅ R-ANT-01~06 已全部实现（Path B：Anthropic 原生协议适配层）

> 文档定位：DocFlow 接入 Anthropic 兼容 API（本地部署大模型）的完整需求定义。
> 何时阅读：需要了解「支持哪些 Anthropic 模型、如何接入、API 协议差异如何处理」时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/ANTHROPIC_PROVIDER_PLAN.md`。

---

## 1. 需求背景

### 1.1 现状分析

DocFlow 当前 LLM 调用链路仅支持 **OpenAI 兼容** 的 API 格式（`POST {base_url}/chat/completions`），已接入的 Provider：

| Provider | 协议格式 | 鉴权方式 | 备注 |
|----------|---------|---------|------|
| deepseek | OpenAI 兼容 | `Bearer {key}` | 默认 Provider |
| glm | OpenAI 兼容 | `Bearer {key}` | 通过 `default_params` 注入 `thinking` |

用户拥有一套**本地部署的 Anthropic 兼容大模型**，配置如下：

```json
{
  "ANTHROPIC_BASE_URL": "http://120.26.32.16:8015",
  "ANTHROPIC_API_KEY": "zy-dev-data-20260612",
  "ANTHROPIC_AUTH_TOKEN": "zy-dev-data-20260612",
  "ANTHROPIC_DEFAULT_HAIKU_MODEL": "haiku",
  "ANTHROPIC_DEFAULT_OPUS_MODEL": "opus",
  "ANTHROPIC_DEFAULT_SONNET_MODEL": "sonnet",
  "ANTHROPIC_MODEL": "sonnet",
  "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY": "1"
}
```

关键信息：
- 端点：`http://120.26.32.16:8015`（内网地址，非公网 Anthropic API）
- 模型名：`haiku`、`opus`、`sonnet`（Anthropic Claude 系列命名）
- 鉴权：`x-api-key` header（Anthropic 原生格式）或 `Bearer` token（OpenAI 兼容格式），待验证
- `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY` 表明该端点可能是一个 **LLM 网关**，可能同时支持多种协议

### 1.2 核心挑战

DocFlow 的 `AsyncLLMMessages`（`core/llm_client.py`）基于 OpenAI 协议构建请求：

```python
# 当前硬编码的 OpenAI 格式
POST {base_url}/chat/completions
Authorization: Bearer {api_key}
Content-Type: application/json

{
  "model": "...",
  "messages": [{"role": "user", "content": "..."}],
  "stream": true/false,
  "max_tokens": 4096,
  "temperature": 0.7
}
```

而 **Anthropic 原生 Messages API** 格式为：

```
POST {base_url}/v1/messages
x-api-key: {api_key}
anthropic-version: 2023-06-01
Content-Type: application/json

{
  "model": "...",
  "system": "...",           // system prompt 是顶层字段，不在 messages 数组里
  "messages": [{"role": "user", "content": "..."}],
  "max_tokens": 4096,
  "stream": true/false
}
```

**两种协议的核心差异**：

| 差异点 | OpenAI 格式 | Anthropic 原生格式 |
|--------|------------|-------------------|
| 端点路径 | `/chat/completions` | `/v1/messages` |
| 鉴权 Header | `Authorization: Bearer {key}` | `x-api-key: {key}` |
| system prompt | 在 `messages` 数组中 `role: "system"` | 顶层 `system` 字段（字符串或数组） |
| 流式事件格式 | SSE `data: {"choices":[{"delta":{...}}]}` | SSE `data: {"type":"content_block_delta",...}` |
| 响应结构 | `choices[0].message.content` | `content[0].text` |
| tool_use | `tool_calls` 数组 | `content` 中的 `tool_use` 块 |
| stop_reason | `choices[0].finish_reason` | `stop_reason` 顶层字段 |

### 1.3 两种接入路径

| 路径 | 条件 | 工作量 | 风险 |
|------|------|--------|------|
| **路径 A：端点已是 OpenAI 兼容** | 网关层做了协议翻译（常见于 LiteLLM / OneAPI 等） | 零代码改动，仅配置 `.env` | 低 |
| **路径 B：端点仅支持 Anthropic 原生** | 网关未做 OpenAI 翻译 | 需开发 Anthropic 适配层（~250 行新增 + ~50 行改动） | 中 |

> **前置验证**：必须先用 curl 探测端点协议类型，确认走路径 A 还是路径 B。

---

## 2. 功能需求

### R-ANT-01：端点协议探测

**优先级**：P0（阻塞性前置） ✅ 已完成

**描述**：在开发前用 curl 确认 `http://120.26.32.16:8015` 是否支持 OpenAI 兼容格式。

**验收标准**：
- [x] 执行 OpenAI 格式 curl 测试（`POST /chat/completions` + `Bearer` token）→ 404，不支持
- [x] 执行 Anthropic 格式 curl 测试（`POST /v1/messages` + `x-api-key`）→ 200，确认为 Anthropic 原生 Messages API
- [x] 记录探测结果，确定走路径 B

**探测结论**：端点为 Anthropic 原生 Messages API（`POST /v1/messages`），后端为 Qwen3-32B-AWQ 通过 vLLM + 企业 AI Gateway 部署。

### R-ANT-02：ModelRegistry 支持 anthropic Provider

**优先级**：P0 ✅ 已完成

**描述**：`ModelRegistry` 能正确解析 provider 为 `anthropic` 的模型配置，自动读取 `ANTHROPIC_API_KEY` 和 `ANTHROPIC_BASE_URL` 环境变量。

**验收标准**：
- [x] 在 `MODELS` 环境变量中配置 `cjb_v1:anthropic:sonnet:1.0:chat:131072` 后，`ModelRegistry.list_all()` 能返回该模型
- [x] 自动从 `ANTHROPIC_API_KEY` 读取 key，从 `ANTHROPIC_BASE_URL` 读取 base_url
- [x] 与现有 deepseek / glm provider 并行工作，互不干扰
- [x] 缺少 `ANTHROPIC_API_KEY` 时能给出明确警告并跳过该模型

### R-ANT-03：Anthropic 原生 API 适配层（仅路径 B 需要）

**优先级**：P1（取决于 R-ANT-01 结果）

**描述**：新增 `core/anthropic_adapter.py`，封装 Anthropic Messages API，对外暴露与 `AsyncLLMMessages` 一致的 `create()` / `create_stream()` 接口，完成协议转换：

- 端点路径转换：`/v1/messages`（Anthropic 格式）
- 鉴权转换：`x-api-key` header
- system prompt 提取：OpenAI `messages[role=system]` → Anthropic 顶层 `system`
- 响应格式转换：Anthropic `content[0].text` → OpenAI `choices[0].message.content`
- 流式事件转换：Anthropic SSE 事件 → OpenAI SSE delta 事件
- tool_use 转换：Anthropic `content[type=tool_use]` → OpenAI `tool_calls`

**验收标准**：
- [ ] `create()` 返回的 `LLMResponse` 结构与 OpenAI 格式一致
- [ ] `create_stream()` 输出的 SSE 事件与 OpenAI 格式一致（下游无需改动）
- [ ] 支持 `max_tokens`、`temperature`、`system` 参数透传
- [ ] 支持 `tools` / `tool_choice` 的 Anthropic 等效转换
- [ ] 自动重试逻辑与现有 `AsyncLLMMessages` 一致（429/5xx 指数退避）

### R-ANT-04：LLM Client 路由分发

**优先级**：P1 ✅ 已完成

**描述**：`AsyncLLMMessages`（或 `LLMProviderRouter`）能根据 provider 类型自动选择 OpenAI 原生调用还是 Anthropic 适配器调用。

**验收标准**：
- [x] `ModelConfig` 新增 `api_type` 字段（`"openai"` | `"anthropic"`），`ModelRegistry._parse_models()` 中根据 provider 自动推断
- [x] `AsyncLLMMessages` 在 `create()` / `create_stream()` 中根据 `api_type` 分发到对应适配器
- [x] 路由逻辑对上层 `AgentOrchestrator` / `BaseAgent` 完全透明
- [x] `ProviderConfig` 和 `LLMProviderRouter` 正确传递 `api_type`

### R-ANT-05：前端模型选择器展示 Anthropic 模型

**优先级**：P1

**描述**：前端 `ModelSelector` 组件能正确展示 claude 系列模型，含价格角标（cost_ratio）、能力标签。

**验收标准**：
- [ ] `GET /models` 返回包含 claude-haiku、claude-sonnet、claude-opus
- [ ] 前端下拉菜单显示三个 Claude 模型选项
- [ ] 模型名称旁有 Anthropic 的 provider 标识
- [ ] 选择后对话能正常使用对应模型

### R-ANT-06：多 Provider 故障切换兼容

**优先级**：P2

**描述**：`LLMProviderRouter` 的熔断和降级链能正确处理 Anthropic provider。

**验收标准**：
- [ ] Anthropic 端点故障时自动熔断
- [ ] 熔断后自动降级到 deepseek / glm
- [ ] Anthropic 恢复后自动切回

---

## 3. 非功能需求

### NFR-ANT-01：延迟

- Anthropic 适配层额外延迟 < 5ms（纯格式转换，无额外网络调用）
- 本地部署大模型的总响应延迟应在可接受范围内（取决于用户内网带宽和模型推理速度）

### NFR-ANT-02：兼容性

- 不影响现有 deepseek / glm 的任何功能
- 现有测试用例全部通过
- `.env` 中不配置 Anthropic 相关变量时，系统行为与改造前完全一致

### NFR-ANT-03：可维护性

- Anthropic 适配层独立为一个模块，不污染现有 `llm_client.py` 的核心逻辑
- 协议差异集中在适配器中处理，后续 Anthropic API 变更只需改适配器

---

## 4. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| 本地部署端点不稳定 | 对话中断 | 多 Provider 降级链（→ deepseek）；熔断机制 |
| Anthropic 流式事件格式与 OpenAI 差异大 | 前端 SSE 解析失败 | 适配层做完整事件转换；补充 SSE 兼容性测试 |
| tool_use 格式差异 | Function calling 不可用 | 首期默认 Anthropic 模型仅 `chat` capability，不注册 `function_calling` |
| 本地模型输出质量不及预期 | 用户体验下降 | 保留 deepseek 为默认模型，Anthropic 作为可选切换 |

---

## 5. 术语

| 术语 | 含义 |
|------|------|
| OpenAI 兼容格式 | `POST /chat/completions` + `Bearer` token，DeepSeek/GLM/Qwen 等国产模型通用 |
| Anthropic 原生格式 | `POST /v1/messages` + `x-api-key`，Claude 官方 API 格式 |
| 适配层 | 将 Anthropic 协议翻译为 OpenAI 格式的中间层，使下游代码无需改动 |
| 网关 | 用户本地部署的 LLM 代理服务（`http://120.26.32.16:8015`） |
