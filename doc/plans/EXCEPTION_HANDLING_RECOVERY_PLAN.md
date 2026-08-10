# DocFlow 异常处理与恢复增强 — 执行计划

日期：2026-06-10
状态：🟢 Phase A/B/C 已完成（2026-06-10），Phase D 被 DG Plan 取代

> 对照 `../requirements/EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md` 和第12章（异常处理和恢复）对照分析结论，
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。
>
> ⚠️ **跨 Plan 声明（2026-06-10）**：
> - **Phase D（D1/D2 — Agent 层截断恢复 + 上下文超限恢复）已被 `DOCUMENT_GENERATION_PLAN.md` Phase 1 §3.2（R-DG05）取代**。
>   DG Plan §3.2 提供了更完整的一体化实现（截断升级 + 续写 + prompt_too_long 恢复 + 429/529 退避 + 模型降级），
>   且 `_reactive_compact()` 统一由 `agents/context_compactor.py` 管理。
> - **本 Plan 中 Phase D 的验收标准和测试策略仍有效**，但实现代码应参考 DG Plan §3.2，不可按本文 §6.1/§6.2 的代码独立实施。
> - Phase A/B/C 不受影响——HTTP 层重试、Provider 切换、事务回滚、死信消费、健康检查均为独立变更。

---

## 总览

```
Phase A (P0 — 核心缺口, 1 个任务)
  A1  LLM API 调用自动重试 + 指数退避
       ── 1 个文件, ~60 行

Phase B (P1 — 补齐增强, 3 个任务)
  B1  LLM Provider 故障切换
  B2  文档处理事务性回滚（ChromaDB 清理）
  B3  死信队列消费与重放（API + Worker）
       ── 约 5 个文件, ~220 行

Phase C (P2 — 锦上添花, 1 个任务)
  C1  跨服务健康检查
       ── 约 2 个文件, ~120 行

Phase D (P1 — Agent 层恢复, 2 个任务)
  D1  Agent 循环内 LLM 输出截断恢复
  D2  Agent 循环内上下文超限恢复
       ── 约 2 个文件, ~130 行
```

依赖关系：

```mermaid
flowchart TB
    subgraph Phase A
        A1["A1: LLM 调用重试"]
    end
    subgraph Phase B
        B1["B1: Provider 故障切换"]
        B2["B2: 事务性回滚"]
        B3["B3: 死信队列消费"]
    end
    subgraph Phase C
        C1["C1: 跨服务健康检查"]
    end
    subgraph Phase D
        D1["D1: 输出截断恢复"]
        D2["D2: 上下文超限恢复"]
    end

    A1 --> B1
    A1 --> D1
    A1 --> D2
    B2 --> B3
    D1 --> D2
```

> 依赖说明：
> - B1 依赖 A1（Provider 切换复用 A1 的重试判断逻辑）
> - D1/D2 依赖 A1（截断/超限检测在 A1 HTTP 层重试成功后进行）
> - B3 依赖 B2（死信重放前需先清理残留向量）
> - D2 依赖 D1（上下文超限可能由截断续写累积触发）

---

## Phase A-1：LLM API 调用自动重试

> 状态：🟢 已完成（2026-06-10）
> 目标：`AsyncLLMMessages.create()` 在 429/5xx/网络错误时自动指数退避重试。
> 需求：R-EH01
> 完成标准：单次 DeepSeek 429 限流时自动重试成功，用户无感知；重试耗尽后有明确错误信息。

### ⚠️ 风险点

- `httpx.AsyncClient` 的超时配置与重试参数可能冲突，须用 `timeout_s` 作为单次请求超时，重试间隔独立控制
- 重试不应影响 `CostTracker` 的准确性——只记录最终成功那次调用的 token

### 1.1 改造 `AsyncLLMMessages.create()`

**文件：** `core/llm_client.py`

**现状：**
```python
async def create(self, *, model, messages, max_tokens=None, 
                 system=None, temperature=None, **extra):
    # ... 构建 payload ...
    async with httpx.AsyncClient(timeout=self._timeout_s) as client:
        response = await client.post(...)
        if response.is_error:
            raise RuntimeError(...)
        data = response.json()
    return LLMResponse.from_raw(data)
```

**改为：** 在 HTTP 调用层包装重试循环，增加以下参数和逻辑。

> ⚠️ 实现要点：`httpx.AsyncClient` 应在重试循环**外部**创建一次并复用，
> 避免每次重试都重建 TCP 连接池。超时控制通过单次 `client.post()` 的 timeout 参数完成。

```python
import asyncio
import random

# 类常量
_RETRYABLE_STATUS = {429, 502, 503, 504}
_RETRYABLE_EXCEPTIONS = (httpx.TimeoutException, httpx.ConnectError, 
                          httpx.RemoteProtocolError)

async def create(self, *, model, messages, max_tokens=None,
                 system=None, temperature=None, 
                 max_retries: int = 3,        # 新增
                 **extra):
    # ... 构建 payload（不变）...
    
    last_error = None
    async with httpx.AsyncClient(timeout=self._timeout_s) as client:
        for attempt in range(max_retries + 1):
            try:
                response = await client.post(
                    self._chat_completions_url(),
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                
                # 可重试状态码
                if response.status_code in self._RETRYABLE_STATUS:
                    last_error = RuntimeError(
                        f"LLM retryable error: HTTP {response.status_code}")
                    if attempt < max_retries:
                        wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                        logger.warning(
                            f"LLM 调用 {response.status_code}，"
                            f"第 {attempt+1}/{max_retries} 次重试，等待 {wait:.1f}s")
                        await asyncio.sleep(wait)
                        continue
                    raise last_error
                
                # 不可重试状态码
                if response.is_error:
                    raise RuntimeError(
                        f"LLM request failed: HTTP {response.status_code}")
                
                data = response.json()
                return LLMResponse.from_raw(data)
                
            except self._RETRYABLE_EXCEPTIONS as ex:
                last_error = ex
                if attempt < max_retries:
                    wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                    logger.warning(
                        f"LLM 网络异常: {ex}，"
                        f"第 {attempt+1}/{max_retries} 次重试，等待 {wait:.1f}s")
                    await asyncio.sleep(wait)
                    continue
                raise
    
    raise last_error  # unreachable but safe
```

**改动量**：约 40 行新增 + 3 行 import（`asyncio`, `random`）

**测试要点**：
- `httpx` mock 返回 429 → 3 次重试后抛异常
- `httpx` mock 返回 429 → 2 次重试后 200，返回正常数据
- `httpx` mock 抛 `TimeoutException` → 重试后恢复
- `httpx` mock 返回 401 → 直接抛异常，不重试
- 重试间隔验证（指数增长 + 随机抖动）

---

## Phase B-1：LLM Provider 故障切换

> 状态：🟢 已完成（2026-06-10）
> 目标：主 Provider 不可用时自动切换到备用 Provider。
> 需求：R-EH02
> 完成标准：DeepSeek 连续失败 3 次后自动切 Qwen，60s 后探测恢复。

### ⚠️ 风险点

- 模型名称在不同 Provider 间不通用，需要映射表
- `AsyncLLMClient` 当前的单例模式需要改为多实例管理
- Provider 切换对外部调用者（Agent、Critic、Supervisor）应透明

### 2.1 新增 `ProviderConfig` 和 `LLMProviderRouter`

**新增文件：** `core/llm_provider.py`（约 80 行）

```python
@dataclass
class ProviderConfig:
    name: str           # "deepseek" | "qwen"
    api_key: str
    base_url: str
    models: List[str]   # 该 Provider 支持的模型列表
    priority: int = 0   # 越小越优先

class LLMProviderRouter:
    def __init__(self, providers: List[ProviderConfig], 
                 model_map: Dict[str, Dict[str, str]]):
        # model_map: {"deepseek-v4-flash": {"qwen": "qwen-turbo"}}
        ...
    
    async def create(self, *, model, messages, ...):
        """自动选择健康 Provider 发起调用，失败时切换。"""
```

**改动量**：约 80 行新文件 + `llm_client.py` 约 10 行适配

---

## Phase B-2：文档处理事务性回滚

> 状态：🟢 已完成（2026-06-10）
> 目标：Worker 失败时清理 ChromaDB 已写入的向量。
> 需求：R-EH03
> 完成标准：上传文档处理失败后，ChromaDB 中无残留向量；重新上传不产生重复。

### 3.1 `DocumentKnowledgeBase` 新增删除方法

**文件：** `mcp/document_knowledge_base.py`

> ⚠️ 注意：`index_document()` 开头已有 `self._collection.delete(where={"doc_id": doc_id})` 作为幂等性保护。
> 新增的 `delete_document()` 应提取为公共方法，供 `index_document()` 和 Worker 失败清理**两处复用**。

```python
def delete_document(self, doc_id: str) -> int:
    """删除指定文档的所有向量 chunk。
    
    幂等：若 doc_id 无对应向量，返回 0。
    index_document() 内部也复用此方法做前置清理。
    """
    try:
        results = self._collection.get(where={"doc_id": doc_id})
        ids = results.get("ids", [])
        if ids:
            self._collection.delete(ids=ids)
        return len(ids)
    except Exception:
        # ChromaDB 不可用时静默降级，不阻断主流程
        logger.warning(f"delete_document failed for {doc_id}", exc_info=True)
        return 0
```

同时修改 `index_document()` 开头的内联 delete 为调用 `self.delete_document(doc_id)`。

### 3.2 Worker 失败时调用清理

**文件：** `workers/document_worker.py`，修改 `_process_ingest()` 和 `_retry_or_fail()`

在 catch 块中（或 `_retry_or_fail` 的最终失败路径）添加：
```python
try:
    deleted = self._kb.delete_document(doc_id)
    logger.info(f"已清理 ChromaDB 中 {doc_id} 的 {deleted} 条向量")
except Exception as cleanup_ex:
    logger.error(f"清理 ChromaDB 失败（不影响重试）: {cleanup_ex}")
```

**改动量**：`document_knowledge_base.py` +15 行，`document_worker.py` +10 行

---

## Phase B-3：死信队列消费与重放

> 状态：🟢 已完成（2026-06-10）
> 目标：为死信队列提供查询和重放能力。
> 需求：R-EH04
> 完成标准：可通过 API 查看死信列表，支持单条和批量重放。

### 4.1 新增管理 API

**文件：** `api/main.py`，新增路由：

```python
@router.get("/admin/dead-letter")
async def list_dead_letters(limit: int = 50):
    """查看死信队列中的失败任务"""
    ...

@router.post("/admin/dead-letter/{message_id}/replay")
async def replay_dead_letter(message_id: str):
    """重放单条死信消息"""
    ...

@router.post("/admin/dead-letter/replay-all")
async def replay_all_dead_letters():
    """批量重放所有死信消息"""
    ...
```

### 4.2 重放逻辑

- 从 `docflow:jobs:dead`（`self._dead_stream`）读取消息
- 重置 `attempts` 为 0，更新 task 状态为 `pending`
- 将消息重新写入 `docflow:jobs` 主 Stream（`self._stream`）
- **ACK 原死信消息**（针对 `self._dead_stream`，非主 Stream）

> ⚠️ 注意：重放时 ACK 的目标 Stream 是 `docflow:jobs:dead`，与 Worker 正常消费时 ACK `docflow:jobs` 不同。
> 需要在 `DocumentWorker` 中新增 `_ack_dead(message_id)` 方法或通过 API 层直接操作 Redis。

**改动量**：`api/main.py` +45 行，`workers/document_worker.py` +15 行

---

## Phase C-1：跨服务健康检查

> 状态：🟢 已完成（2026-06-10）
> 目标：暴露各依赖服务的实时健康状态。
> 需求：R-EH05
> 完成标准：`/health` 返回结构化 JSON 含 ChromaDB/Redis/LLM/Worker 各组件状态。

### 5.1 新增 `HealthChecker`

**新增文件：** `monitor/health_checker.py`（约 80 行）

```python
class HealthChecker:
    def __init__(self, chroma_client, redis_client, llm_client, worker_status):
        ...
    
    async def check_all(self) -> Dict[str, Any]:
        return {
            "status": "healthy" | "degraded" | "unhealthy",
            "components": {
                "chromadb": {"status": ..., "latency_ms": ...},
                "redis": {"status": ..., "latency_ms": ...},
                "llm_api": {"status": ..., "latency_ms": ...},
                "worker": {"status": ..., "consumer_count": ...},
            },
            "checked_at": datetime.now().isoformat(),
        }
```

### 5.2 修改 `/health` 端点

**文件：** `api/main.py`

将简单 `{"status": "ok"}` 替换为调用 `HealthChecker.check_all()`。

**改动量**：新文件 ~80 行，`api/main.py` ~15 行

---

## Phase D-1：Agent 循环内 LLM 输出截断恢复

> 目标：`_call_llm_with_tools()` 检测 `finish_reason == "length"` 截断信号，自动升级 `max_tokens` 并重试。
> 需求：R-EH06
> 完成标准：复杂 RAG 回答被截断时自动升级到 8192 tokens 完成输出；升级后仍截断则续写，最多 3 次。

### ⚠️ 风险点

- **`finish_reason` 在当前代码链路中丢失**：`LLMResponse.from_raw()` 未提取 `finish_reason`，
  `_parse_tool_response()` 将 `LLMResponse` 转为 `dict` 时也丢弃了 `raw` 对象。
  需先在 `core/llm_client.py` 的 `LLMResponse` 中新增 `finish_reason` 字段（+5 行），
  再修改 `_parse_tool_response()` 透传该字段（+2 行）。
- 与 R-EH01 HTTP 层重试的执行顺序：先 R-EH01 网络重试 → 成功后 → D1 截断检查
- `max_tokens` 升级需考虑 Provider 的实际上限（DeepSeek 默认 8192）
- 截断检测依赖于 `finish_reason` 字段，不同 Provider 可能格式有差异

### 6.1 前置修改：`LLMResponse` 新增 `finish_reason`

**文件：** `core/llm_client.py`（+5 行）

```python
@dataclass
class LLMResponse:
    content: List[LLMTextBlock]
    raw: Dict[str, Any]
    usage: Optional[Dict[str, int]] = None
    finish_reason: Optional[str] = None  # 新增："stop" | "length" | "tool_calls"

    @classmethod
    def from_raw(cls, data: Dict[str, Any]) -> "LLMResponse":
        # ... 现有解析逻辑不变 ...
        finish_reason = None
        if choices:
            finish_reason = (choices[0] or {}).get("finish_reason")
        return cls(content=content_blocks, raw=data, usage=usage,
                   finish_reason=finish_reason)
```

### 6.2 改造 `_call_llm_with_tools()` 和 `_parse_tool_response()`

**文件：** `agents/base.py`（约 65 行新增）

**① 修改 `_parse_tool_response()`** — 透传 `finish_reason`（+2 行）：

```python
@staticmethod
def _parse_tool_response(resp: Any) -> dict:
    # ... 现有 content/tool_calls/usage 解析不变 ...
    result["finish_reason"] = resp.finish_reason  # 新增
    return result
```

**② 改造 `_call_llm_with_tools()`** — 新增内部参数和截断恢复逻辑。

当前方法签名：`(system_prompt, messages, tools, *, max_tokens=1024, temperature=0.0)`
新增内部参数（调用方不感知，仅递归时使用）：
- `_original_max_tokens` — 首次调用时的 max_tokens，用于判断是否已升级
- `_continuation_count` — 续写次数（默认 0）

```python
async def _call_llm_with_tools(
    self,
    system_prompt: str,
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    *,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    _original_max_tokens: Optional[int] = None,  # 新增内部参数
    _continuation_count: int = 0,                 # 新增内部参数
) -> dict:
    resp = await self._client.messages.create(
        model=self._model, max_tokens=max_tokens,
        temperature=temperature, system=system_prompt,
        messages=messages, tools=tools, tool_choice="auto",
    )
    result = self._parse_tool_response(resp)

    # ── 截断检测（R-EH06）─────────────────────────────────────────
    if result.get("finish_reason") == "length":
        original = _original_max_tokens or max_tokens
        truncated_text = result.get("content") or ""

        # 情况 A：首次截断，升级 max_tokens 到 8192
        if original < 8192:
            logger.warning(
                f"LLM 输出截断（finish_reason=length, max_tokens={original}），"
                f"升级到 8192 重试"
            )
            return await self._call_llm_with_tools(
                system_prompt=system_prompt, messages=messages,
                tools=tools, max_tokens=8192, temperature=temperature,
                _original_max_tokens=original,
            )

        # 情况 B：升级后仍截断，续写（最多 3 次）
        if _continuation_count < 3:
            logger.warning(
                f"max_tokens=8192 仍截断，第 {_continuation_count+1} 次续写"
            )
            continuation_messages = list(messages) + [
                {"role": "assistant", "content": truncated_text},
                {"role": "user", "content": "Continue directly — no recap."},
            ]
            continuation_result = await self._call_llm_with_tools(
                system_prompt=system_prompt,
                messages=continuation_messages, tools=tools,
                max_tokens=8192, temperature=temperature,
                _original_max_tokens=original,
                _continuation_count=_continuation_count + 1,
            )
            # 合并截断文本和续写内容
            result["content"] = (
                truncated_text + "\n" + (continuation_result.get("content") or "")
            )
            return result

        # 情况 C：3 次续写后仍截断 → 降级标记
        logger.warning("LLM 输出 3 次续写后仍截断，返回已有内容")
        result["content"] = truncated_text + "\n\n[输出被截断]"

    return result
```

**改动量**：`core/llm_client.py` +5 行，`agents/base.py` +65 行

---

## Phase D-2：Agent 循环内上下文超限恢复

> 目标：当 LLM API 返回 `prompt_too_long` / `context_length_exceeded` 时，触发应急裁剪（reactive compact），然后重试。
> 需求：R-EH07
> 完成标准：上下文超限时自动裁剪到头部 2 条 + 尾部 5 条消息，重试一次；仍失败则返回友好错误。

### ⚠️ 风险点

- 需要准确识别不同 Provider 的上下文超限错误码（DeepSeek: `context_length_exceeded`，OpenAI 兼容: `invalid_request_error` + `prompt_too_long`）
- 应急裁剪比正常压缩（R-DG04 四层压缩中的 L1-L3）更激进——只保留头部 system prompt 和最近对话
- 裁剪后仍失败不应无限循环
- 与 D1 截断恢复的交互：上下文超限可能由截断续写累积消息导致，应在 D1 续写循环中一并检测

### 7.1 改造 `_call_llm_with_tools()`

**文件：** `agents/base.py`（约 55 行新增）

在 `AsyncLLMMessages.create()` 异常捕获中增加：

```python
except RuntimeError as e:
    error_msg = str(e)
    if "context_length_exceeded" in error_msg or "prompt_too_long" in error_msg:
        logger.warning("上下文超限（prompt_too_long），触发应急裁剪（reactive compact）")
        compacted = self._reactive_compact(messages)
        try:
            return await self._call_llm_with_tools(..., messages=compacted)
        except Exception:
            return {
                "content": "抱歉，当前对话上下文过长，请精简您的问题后重试。",
                "tool_calls": None,
                "usage": None,
            }
    raise

def _reactive_compact(self, messages: List[Dict]) -> List[Dict]:
    """应急裁剪（reactive compact）：
    保留 system prompt + 头部 2 条 + 尾部 5 条消息。
    作为四层压缩（R-DG04）的 L4 兜底——比 L1-L3 常规压缩更激进。

    边界处理：当非 system 消息 ≤ 7 条时，head(2) + tail(5) 可能重叠；
    此时保留全部非 system 消息不做裁剪。
    """
    system_msgs = [m for m in messages if m.get("role") == "system"]
    non_system = [m for m in messages if m.get("role") != "system"]
    if len(non_system) <= 7:
        return system_msgs + non_system  # 消息不足，不做裁剪
    head = non_system[:2]
    tail = non_system[-5:]
    return system_msgs + head + tail
```

**改动量**：`agents/base.py` +55 行

---

## 8. 预计改动量汇总

| Phase | 需求 | 文件 | 行数 |
|---|---|---|---|
| A1 | R-EH01 LLM 重试 | `core/llm_client.py` | +50 |
| B1 | R-EH02 Provider 切换 | `core/llm_provider.py`（新） + `core/llm_client.py` | +90 |
| B2 | R-EH03 事务回滚 | `mcp/document_knowledge_base.py` + `workers/document_worker.py` | +30 |
| B3 | R-EH04 死信消费 | `api/main.py` + `workers/document_worker.py` | +65 |
| C1 | R-EH05 健康检查 | `monitor/health_checker.py`（新） + `api/main.py` | +95 |
| D1 | R-EH06 截断恢复 | `core/llm_client.py` + `agents/base.py` | +70 |
| D2 | R-EH07 上下文超限 | `agents/base.py` | +55 |
| **合计** | | **7 个文件（2 个新文件）** | **~455 行** |

## 9. 新增测试

| Phase | 测试文件 | 预计用例 |
|---|---|---|
| A1 | `tests/test_llm_retry.py` | 6 条（429 重试成功/失败、5xx 重试、timeout 重试、401 不重试、抖动验证） |
| B1 | `tests/test_llm_provider.py` | 4 条（切换、模型映射、熔断探测、恢复） |
| B2 | `tests/test_document_rollback.py` | 3 条（删除向量、失败清理、重试前清理旧数据） |
| B3 | `tests/test_dead_letter.py` | 4 条（列表、单条重放、批量重放、ACK 验证） |
| C1 | `tests/test_health_check.py` | 4 条（全健康、单组件异常、超时、JSON 格式） |
| D1 | `tests/test_llm_truncation.py` | 4 条（截断检测、token 升级、续写成功、3 次续写后降级） |
| D2 | `tests/test_context_overflow.py` | 3 条（prompt_too_long 捕获、应急裁剪、裁剪后重试失败降级） |
