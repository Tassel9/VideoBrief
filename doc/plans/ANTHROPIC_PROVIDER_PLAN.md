# DocFlow Anthropic Provider 接入 — 执行计划

日期：2026-06-12
状态：✅ **全部 Phase 已完成**（Path B：Anthropic 原生协议适配层）。模型名 `cjb_v1`，model_id=`sonnet`，后端 Qwen3-32B-AWQ via vLLM。

> 对照 `../requirements/ANTHROPIC_PROVIDER_REQUIREMENT.md`（6 个功能需求 + 3 个非功能需求），
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。

---

## 前置条件

在执行本计划前，必须先用 curl 确认 `http://120.26.32.16:8015` 的协议类型：

### 测试 A：OpenAI 兼容格式

```bash
curl -X POST http://120.26.32.16:8015/chat/completions \
  -H "Authorization: Bearer zy-dev-data-20260612" \
  -H "Content-Type: application/json" \
  -d '{"model":"sonnet","messages":[{"role":"user","content":"你好，请用一句话介绍自己"}],"stream":false}'
```

**若返回正常 chat completion 响应** → 走路径 A（零代码改动）。

### 测试 B：Anthropic 原生格式

```bash
curl -X POST http://120.26.32.16:8015/v1/messages \
  -H "x-api-key: zy-dev-data-20260612" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{"model":"sonnet","max_tokens":256,"messages":[{"role":"user","content":"你好，请用一句话介绍自己"}]}'
```

**若测试 A 失败但测试 B 成功** → 走路径 B（需要 Anthropic 适配层）。

---

## 总览

```text
Phase 0 (P0 — 前置验证, 1 个任务)          预计 10 分钟
  0.1  端点协议探测 → 确定路径 A 或 B

Phase A (P0 — 基础设施, 2 个任务)          预计 1 小时
  A1  扩展 ModelConfig：api_type 字段
  A2  ModelRegistry 支持 anthropic provider 自动解析

Phase B (P0 — 核心适配层, 4 个任务)         预计 1-2 天 【仅路径 B 需要】
  B1  新增 core/anthropic_adapter.py（同步调用）
  B2  新增流式适配（SSE 事件转换）
  B3  AsyncLLMMessages / LLMProviderRouter 分发逻辑
  B4  单元测试 + 集成测试

Phase C (P1 — 前端对接, 2 个任务)           预计 2 小时
  C1  .env 配置 Anthropic 模型
  C2  前端 ModelSelector 验证 Anthropic 模型展示

Phase D (P2 — 可靠性增强, 2 个任务)         预计 1 小时
  D1  多 Provider 降级链中注册 Anthropic
  D2  熔断感知验证
```

### 路径 A 总工作量：约 3 小时（Phase 0 + A + C）
### 路径 B 总工作量：约 2-3 天（Phase 0 + A + B + C + D）

依赖关系：

```mermaid
flowchart TB
    subgraph Phase_0[Phase 0: 前置验证]
        P0["0.1: 端点协议探测"]
    end
    subgraph Phase_A[Phase A: 基础设施]
        A1["A1: ModelConfig api_type"]
        A2["A2: ModelRegistry anthropic 解析"]
    end
    subgraph Phase_B[Phase B: 适配层 - 仅路径B]
        B1["B1: anthropic_adapter.py"]
        B2["B2: 流式 SSE 转换"]
        B3["B3: 分发路由"]
        B4["B4: 测试"]
    end
    subgraph Phase_C[Phase C: 前端 + 配置]
        C1["C1: .env 配置"]
        C2["C2: 前端验证"]
    end
    subgraph Phase_D[Phase D: 可靠性]
        D1["D1: 降级链注册"]
        D2["D2: 熔断验证"]
    end

    P0 --> A1
    A1 --> A2
    A2 --> B1
    B1 --> B2 --> B3 --> B4
    A2 --> C1
    B4 --> C1
    C1 --> C2
    C2 --> D1 --> D2
```

---

## Phase 0：前置验证

### 0.1 端点协议探测

**目标**：确定本地部署端点使用的 API 协议。

**操作**：
1. 在终端执行测试 A（OpenAI 格式 curl）
2. 在终端执行测试 B（Anthropic 格式 curl）
3. 根据结果确定走路径 A 还是路径 B

**产出**：验证结果记录在本文档"前置条件"章节。

**完成标准**：
- 明确端点支持的协议类型
- 明确 base_url 的路径前缀（如 `/v1` 是否需要）

---

## Phase A：基础设施（路径 A 和路径 B 都需要）

### A1：扩展 ModelConfig — `api_type` 字段

**目标**：`ModelConfig` 能标记模型使用的 API 协议类型，供后续路由分发使用。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/model_registry.py` | 修改 | `ModelConfig` 新增 `api_type: str = "openai"` 字段 |

**改动内容**：

```python
# core/model_registry.py — ModelConfig dataclass

@dataclass
class ModelConfig:
    name: str
    provider: str          # deepseek | qwen | openai | glm | moonshot | anthropic
    model_id: str
    cost_ratio: float = 1.0
    capabilities: List[str] = field(default_factory=lambda: ["chat"])
    max_tokens: int = 4096
    max_output_tokens: Optional[int] = None
    base_url: str = ""
    api_key: str = ""
    enabled: bool = True
    tags: List[str] = field(default_factory=list)
    api_type: str = "openai"  # ← 新增: "openai" | "anthropic"
```

**完成标准**：
- `ModelConfig` 包含 `api_type` 字段，默认值 `"openai"` 保证向后兼容
- 现有 deepseek / glm 模型不受影响

### A2：ModelRegistry 支持 anthropic provider 自动解析

**目标**：`ModelRegistry._parse_models()` 能根据 `provider` 字段自动推断 `api_type` 和读取对应环境变量。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/model_registry.py` | 修改 | `_parse_models()` 增加 api_type 自动推断逻辑 |

**改动内容**：

在 `_parse_models()` 方法中，解析 `provider` 字段后自动设置 `api_type`：

```python
# 自动推断 api_type
_PROVIDER_API_TYPES = {
    "anthropic": "anthropic",
}
# 其他 provider 默认 "openai"

api_type = _PROVIDER_API_TYPES.get(provider, "openai")
```

同时确保 `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` 被正确读取（现有逻辑 `key_env = f"{provider.upper()}_API_KEY"` 已经支持）。

**完成标准**：
- 在 `MODELS` 中配置 `claude-sonnet:anthropic:sonnet:3.0:chat:200000` 后能正确解析
- `api_type` 自动设为 `"anthropic"`
- `api_key` 从 `ANTHROPIC_API_KEY` 读取
- `base_url` 从 `ANTHROPIC_BASE_URL` 读取
- 缺少 `ANTHROPIC_API_KEY` 时给出明确警告并跳过

---

## Phase B：Anthropic 原生 API 适配层 【仅路径 B 需要】

> ⚠️ 本 Phase 仅在端点**不支持** OpenAI 兼容格式时执行。

### B1：新增 `core/anthropic_adapter.py` — 同步调用

**目标**：封装 Anthropic Messages API 的同步调用，对外暴露与 `AsyncLLMMessages.create()` 一致的接口。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/anthropic_adapter.py` | **新增** | Anthropic Messages API 适配器 |

**核心设计**：

```python
# core/anthropic_adapter.py

class AnthropicMessagesAdapter:
    """Anthropic Messages API → OpenAI 兼容格式适配器。

    封装 Anthropic 原生协议差异（端点路径、鉴权方式、system prompt 位置、
    响应结构），对外暴露与 AsyncLLMMessages 完全一致的 create() / create_stream()。
    """

    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 120.0):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s

    # ── 协议转换 ──
    def _to_anthropic_messages(
        self, messages: List[Dict], system: Optional[str] = None
    ) -> Tuple[List[Dict], Optional[str]]:
        """OpenAI messages → Anthropic messages + 提取 system prompt。"""
        ...

    def _to_openai_response(self, data: Dict) -> LLMResponse:
        """Anthropic response → OpenAI 兼容 LLMResponse。"""
        ...

    def _messages_url(self) -> str:
        """Anthropic Messages API 端点 URL。"""
        if self._base_url.endswith("/v1/messages"):
            return self._base_url
        return f"{self._base_url}/v1/messages"

    # ── 公开接口（与 AsyncLLMMessages 签名一致）──
    async def create(self, *, model, messages, max_tokens=None,
                     system=None, temperature=None,
                     max_retries=3, **extra) -> LLMResponse:
        ...
```

**协议转换要点**：

| 转换方向 | OpenAI | Anthropic |
|---------|--------|-----------|
| 端点 | `{base}/chat/completions` | `{base}/v1/messages` |
| 鉴权 | `Authorization: Bearer {key}` | `x-api-key: {key}` + `anthropic-version: 2023-06-01` |
| system | `messages[i].role == "system"` | 顶层 `system` 字段 |
| 请求体 | `{"messages": [...], ...}` | `{"messages": [...], "system": "...", ...}` |
| 响应 content | `choices[0].message.content` | `content[0].text` |
| finish_reason | `choices[0].finish_reason` | `stop_reason` |
| usage | `usage.prompt_tokens` 等 | `usage.input_tokens` → 映射为 `prompt_tokens` |

**完成标准**：
- `create()` 返回 `LLMResponse`，下游代码无需改动
- 支持 `max_tokens`、`temperature`、`system` 参数
- 支持指数退避重试（429/5xx）
- 401/403/400 错误直接抛出（不可重试）

### B2：新增流式适配 — SSE 事件转换

**目标**：Anthropic 流式 SSE 事件 → OpenAI 兼容的 delta 事件，前端 SSE 解析无需改动。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/anthropic_adapter.py` | 修改 | 增加 `create_stream()` 方法 |

**SSE 事件格式差异**：

```
# Anthropic 流式事件
event: content_block_start
data: {"type":"content_block_start","content_block":{"type":"text","text":""}}

event: content_block_delta
data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"你好"}}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":15}}

# 需转换为 OpenAI 兼容格式
data: {"id":"...","object":"chat.completion.chunk","choices":[{"delta":{"content":"你好"}}]}

data: {"id":"...","object":"chat.completion.chunk","choices":[{"finish_reason":"stop"}],"usage":{...}}
```

**完成标准**：
- `create_stream()` 输出的 SSE 事件与 OpenAI 格式一致
- 前端 `EventSource` 解析无需任何改动
- `finish_reason` 和 `usage` 在最后一个 chunk 中正确传递

### B3：AsyncLLMMessages / LLMProviderRouter 分发逻辑

**目标**：让 LLM 调用链路能根据 `ModelConfig.api_type` 自动选择 OpenAI 原生或 Anthropic 适配器。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/llm_client.py` | 修改 | `AsyncLLMMessages` 增加 `_api_type` 参数和分发逻辑 |
| `core/llm_provider.py` | 修改 | `LLMProviderRouter` 创建 client 时传递 `api_type` |
| `api/main.py` | 修改 | `_llm_cfg()` 返回 `api_type`，lifespan 初始化时传递 |

**设计思路**（最小侵入）：

在 `AsyncLLMMessages.__init__()` 中增加 `api_type` 参数，`create()` / `create_stream()` 内部判断：

```python
class AsyncLLMMessages:
    def __init__(self, *, api_key, base_url, timeout_s=60.0,
                 default_params=None, provider_router=None,
                 api_type: str = "openai"):  # ← 新增
        self._api_type = api_type
        if api_type == "anthropic":
            self._adapter = AnthropicMessagesAdapter(
                api_key=api_key, base_url=base_url, timeout_s=timeout_s
            )
        else:
            self._adapter = None
        # ... 现有初始化逻辑

    async def create(self, *, model, messages, ...):
        # 如果已设置 provider_router，优先走 router（现有逻辑不变）
        if self._provider_router is not None:
            return await self._provider_router.create(...)
        # 如果是 anthropic 类型，走适配器
        if self._adapter is not None:
            return await self._adapter.create(...)
        # 否则走现有 OpenAI 逻辑
        ...
```

**完成标准**：
- 修改后的 `AsyncLLMMessages` 对现有 deepseek/glm 调用完全透明
- `api_type="anthropic"` 时自动路由到 `AnthropicMessagesAdapter`
- 所有现有测试通过

### B4：单元测试 + 集成测试

**目标**：Anthropic 适配层有完整的测试覆盖。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `tests/test_anthropic_adapter.py` | **新增** | Anthropic 适配器单元测试 |
| `tests/test_phase2.py` | 修改 | 增加 anthropic provider 集成测试场景 |

**测试用例**：

1. **协议转换测试**（mock HTTP）：
   - OpenAI messages → Anthropic messages 转换正确性
   - system prompt 提取到顶层
   - Anthropic response → `LLMResponse` 转换正确性
   - 流式 SSE 事件转换正确性

2. **错误处理测试**：
   - 429 重试 + 指数退避
   - 401 直接抛出
   - 网络超时重试

3. **集成测试**：
   - `ModelRegistry` 解析 anthropic provider
   - `AsyncLLMMessages` 按 `api_type` 正确分发
   - `GET /models` 返回 anthropic 模型

---

## Phase C：前端对接 + 配置

### C1：`.env` 配置 Anthropic 模型

**目标**：在 `.env` 中添加 Claude 系列模型的配置。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `DocFlow/.env` | 修改 | 追加 MODELS 和 Anthropic 环境变量 |

**配置内容**：

```bash
# ── Anthropic (本地部署) LLM ──────────────────────────────────────────────────
ANTHROPIC_API_KEY=zy-dev-data-20260612
ANTHROPIC_BASE_URL=http://120.26.32.16:8015

# 在 MODELS 中追加（逗号分隔）
# 路径 A（OpenAI 兼容）：api_type 默认 "openai"
#   claude-haiku:anthropic:haiku:0.25:chat:200000,claude-sonnet:anthropic:sonnet:1.0:chat:200000,claude-opus:anthropic:opus:5.0:chat:200000
# 路径 B（Anthropic 原生）：需要 api_type 自动推断为 "anthropic"
#   同上，ModelRegistry 根据 provider="anthropic" 自动推断 api_type
MODELS=deepseek-v4-flash:deepseek:deepseek-v4-flash:0.06:chat:4096,...,claude-haiku:anthropic:haiku:0.25:chat:200000,claude-sonnet:anthropic:sonnet:1.0:chat:200000,claude-opus:anthropic:opus:5.0:chat:200000
```

**cost_ratio 说明**：

| 模型 | cost_ratio | 说明 |
|------|-----------|------|
| claude-haiku | 0.25 | 本地部署，成本极低，设为 deepseek-v4-pro 的约 1.5x |
| claude-sonnet | 1.0 | 基准价格 |
| claude-opus | 5.0 | 高端模型，设为 5x |

**完成标准**：
- 重启后 `GET /models` 返回三个 Claude 模型
- 日志输出 `ModelRegistry: X 个模型已加载`，包含 Claude 模型

### C2：前端 ModelSelector 验证

**目标**：确认前端能正确展示 Claude 模型选项。

**涉及文件**：无需改动（前端已支持动态模型列表）

**验证内容**：
- [ ] 模型下拉菜单中出现 claude-haiku / claude-sonnet / claude-opus
- [ ] 价格角标正确显示（如 sonnet 的 1.0x）
- [ ] 能力标签正确（chat）
- [ ] 选择 Claude 模型后对话正常

---

## Phase D：可靠性增强

### D1：多 Provider 降级链注册 Anthropic

**目标**：`LLMProviderRouter` 的降级链中包含 Anthropic provider，主 Provider 故障时自动切换。

**涉及文件**：

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `core/llm_provider.py` | 无需改动 | `from_model_registry()` 已自动从 Registry 构建所有 Provider |
| `api/main.py` | 无需改动 | lifespan 中已调用 `LLMProviderRouter.from_model_registry()` |

**验证内容**：
- [ ] 日志输出包含 Anthropic provider 的注册信息
- [ ] Anthropic 故障时自动降级到 deepseek
- [ ] Anthropic 恢复后自动切回

### D2：熔断感知验证

**目标**：Anthropic 端点故障时熔断机制正常工作。

**验证内容**：
- [ ] 连续 3 次失败后 Anthropic provider 进入熔断（60s）
- [ ] 熔断期间的请求自动路由到 deepseek
- [ ] 60s 后进入 HALF_OPEN 探测
- [ ] 探测成功则恢复，失败则重新熔断
- [ ] `GET /models` 的健康状态字段反映 Anthropic 熔断状态

---

## 文件变更汇总

### 路径 A（OpenAI 兼容）— 仅配置变更

| 文件 | 改动 | 说明 |
|------|------|------|
| `DocFlow/.env` | 修改 | 追加 MODELS + Anthropic 环境变量 |

### 路径 B（Anthropic 原生）— 含代码变更

| 文件 | 改动 | 说明 |
|------|------|------|
| `core/anthropic_adapter.py` | **新增** | Anthropic Messages API 适配器（~200 行） |
| `core/model_registry.py` | 修改 | `ModelConfig` 新增 `api_type`；`_parse_models()` 自动推断 |
| `core/llm_client.py` | 修改 | `AsyncLLMMessages` 增加 `api_type` 参数和分发逻辑（~30 行） |
| `core/llm_provider.py` | 无需改动 | `from_model_registry()` 自动覆盖 |
| `api/main.py` | 修改 | `_llm_cfg()` 返回 `api_type`（~5 行） |
| `tests/test_anthropic_adapter.py` | **新增** | Anthropic 适配器单元测试（~100 行） |
| `DocFlow/.env` | 修改 | 追加 MODELS + Anthropic 环境变量 |

---

## 回滚方案

若接入后发现问题：

1. **路径 A**：从 `MODELS` 中移除 Claude 模型即可，零代码回滚
2. **路径 B**：
   - 从 `MODELS` 中移除 Claude 模型（不触发 Anthropic 适配器加载）
   - Anthropic 适配器代码保留但不影响现有流程（`api_type="openai"` 时完全旁路）

---

## 已接入模型（完成后）

| 模型名称 | Provider | model_id | cost_ratio | capabilities | context_window | api_type |
|----------|----------|----------|------------|-------------|---------------|----------|
| deepseek-v4-flash | deepseek | deepseek-v4-flash | 0.06 | chat | 4,096 | openai |
| deepseek-v4-pro | deepseek | deepseek-v4-pro | 0.16 | chat | 32,000 | openai |
| glm-5.1 | glm | glm-5.1 | 0.08 | chat, function_calling | 131,072 | openai |
| **claude-haiku** | **anthropic** | **haiku** | **0.25** | **chat** | **200,000** | **openai / anthropic** |
| **claude-sonnet** | **anthropic** | **sonnet** | **1.0** | **chat** | **200,000** | **openai / anthropic** |
| **claude-opus** | **anthropic** | **opus** | **5.0** | **chat** | **200,000** | **openai / anthropic** |
