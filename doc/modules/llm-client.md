# LLM 调用客户端

日期：2026-06-25

本文档详解 DocFlow 的 LLM 调用层（`core/llm_client.py`），涵盖统一调用接口、Prompt Caching、租户参数注入、流式响应和容错机制。

---

## 一、模块职责

`core/llm_client.py` 是 DocFlow 中所有 LLM 调用的统一入口。上层 Agent 不直接调用模型 API，全部通过此处中转，确保缓存策略、租户配置、错误处理和观测追踪一致生效。

---

## 二、调用链路

```text
BaseAgent._call_llm_with_tools()
  → self._client.messages.create(
        model=...,
        max_tokens=...,
        temperature=...,
        system=...,
        messages=...,
        tools=...,
        tenant_id=...,
    )
  → core/llm_client.py: LLMClient.create()
      ├─ 注入租户参数（temperature / max_tokens）
      ├─ 注入 Prompt Cache headers
      ├─ 发起 HTTP 请求
      └─ 返回标准化 LLMResponse
```

---

## 三、租户参数注入

当 `DOCFLOW_TENANT_RUNTIME_ENABLED=1` 时，`create()` 从 `TenantRuntime` 注入租户级模型参数：

```python
# core/llm_client.py — create() 中的注入逻辑
runtime = get_tenant_runtime()
if runtime.enabled:
    tenant_cfg = runtime.get(tenant_id)
    if tenant_cfg.temperature is not None:
        kwargs["temperature"] = tenant_cfg.temperature
    if tenant_cfg.max_tokens is not None:
        kwargs["max_tokens"] = tenant_cfg.max_tokens
```

注入优先级：租户配置 > 调用方显式传入 > 模型默认值。手动模型选择的优先级不受租户默认模型覆盖。

---

## 四、Provider Prompt Caching

已实施 Phase 0-5，当前默认只观测不主动注入。

### 4.1. 支持的 Provider

| Provider | 缓存机制 | 控制方式 |
|---|---|---|
| Anthropic | cache_control breakpoints | 显式注入 `cache_control` 标记 |
| OpenAI | 自动缓存（最近 128K tokens） | prompt fingerprint + cached token 解析 |

### 4.2. 缓存指标

每次 LLM 调用记录以下缓存相关指标：

- `cached_input_tokens`：命中缓存的输入 token
- `cache_read_tokens`：缓存读取量
- `cache_create_tokens`：新缓存写入量
- `prompt_fingerprint`：基于内容的 hash（仅 OpenAI）

### 4.3. 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PROMPT_CACHE_OBSERVE_ONLY` | 1 | 只观测缓存不主动注入 |
| `PROMPT_CACHE_INJECT_ANTHROPIC` | 0 | Anthropic 主动注入 cache_control |
| `PROMPT_CACHE_INJECT_OPENAI` | 0 | OpenAI 主动缓存 |

---

## 五、流式响应

`POST /chat/stream` 和 `POST /documents/chat/stream` 支持 SSE 流式响应。

事件类型：

| 事件 | 含义 |
|---|---|
| `progress` | 工具执行进度 |
| `task_start` | 子任务开始 |
| `task_done` | 子任务完成 |
| `delta` | LLM 生成增量文本 |
| `tool_call` | LLM 请求工具调用 |
| `done` | 整个回答完成 |
| `heartbeat` | 保活信号 |

流式请求在整个 stream 生命周期内持有并发槽（详见租户并发控制需求）。

---

## 六、容错机制

### 6.1. Context Length 错误恢复

```text
LLM 返回 context_length_error
  → _is_context_length_error() 检测
  → reactive_compact（消息数砍到 4）
  → 重试（最多 MAX_REACTIVE_RETRIES 次）
  → 仍失败 → 抛出 ContextLengthExceededError
```

### 6.2. Length Finish 重试

LLM 因 `max_tokens` 不足被截断（`finish_reason="length"`）时：

1. 增加 `max_tokens`（翻倍或 +1024），上限 `REACT_LENGTH_RECOVERY_MAX_TOKENS`（默认 8,192）
2. 追加 `[截断续写提示]` 消息
3. 重试 LLM 调用

### 6.3. 通用重试

基础重试 3 次，非 context length 错误直接抛出。

---

## 七、标准化响应解析

`BaseAgent._parse_tool_response()` 统一解析 LLM 响应：

```python
{
    "content": str | None,          # 文本内容
    "tool_calls": [                  # 工具调用列表
        {"id": ..., "name": ..., "arguments": {...}}
    ] | None,
    "usage": {                       # Token 用量
        "input_tokens": ..., "output_tokens": ...
    },
    "finish_reason": str,            # stop | length | tool_calls
    "reasoning_content": str | None, # 模型推理过程（Anthropic）
}
```

`reasoning_content` 在进入消息历史前被 `_strip_reasoning_content()` 剥离。

---

## 八、generation_trace

每次 LLM 调用生成结构化追踪记录：

```python
{
    "finish_reason": "stop",
    "output_tokens": 512,
    "requested_max_tokens": 4096,
    "effective_max_tokens": 4096,
    "length_recovery_attempts": 0,
    "truncated": False,
    "usage": {...},
}
```

注入 `route_trace["generation"]`，用于审计和调试。

---

## 九、相关文档

| 文档 | 说明 |
|---|---|
| [PROMPT_CACHING_REQUIREMENT.md](../requirements/PROMPT_CACHING_REQUIREMENT.md) | Prompt Cache 需求 |
| [agent-framework.md](agent-framework.md) | Agent 调用入口 |
| [core/tenant_runtime.py](../../core/tenant_runtime.py) | 租户运行时配置 |
