# DocFlow 工具使用与规划增强 — 实施方案

日期：2026-06-10

> 2026-07-28 退役说明：本文保留原实施过程。现行文件为 `agents/harness/runtime.py`，Supervisor 由 Router 按需创建；不得再使用 `SUPERVISOR_ENABLED` 或旧 Orchestrator import。当前操作见 `../AGENT_HARNESS_OPERATIONS_RUNBOOK.md`。

> 文档定位：LLM 自主工具使用（R-TP01/02/03）和动态规划增强（R-TP04/05/06/07）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TOOL_USE_AND_PLANNING_REQUIREMENT.md`。
> 前置依赖：Phase 1 多智能体协作代码均已落地（Critic/Supervisor/Router/Pipeline/Synthesis）。

---

## 1. 实施总览

```text
Phase 1（P0）: R-TP01 + R-TP02 + R-TP03 — LLM 自主工具使用闭环
  ├─ 1.1 Function Calling 基础设施（BaseAgent + Tool schema 转换）
  ├─ 1.2 Agent 内 ReAct 循环（BaseAgent 内置 thought-action-observation）
  ├─ 1.3 工具层与 Agent 层统一（移除前置 _run_react_tools）
  └─ 1.4 降级与兼容（保留关键词 planner 为 fallback）

Phase 2（P1）: R-TP04 + R-TP05 — 动态规划 + Router 默认启用
  ├─ 2.1 Supervisor 动态重规划
  ├─ 2.2 Router 默认启用（Supervisor 由 Router 按需触发）
  └─ 2.3 性能基线验证

Phase 3（P2）: R-TP06 + R-TP07 — 体验优化
  ├─ 3.1 执行计划前端可见
  └─ 3.2 工具定义标准化
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

## 2.1 当前状态（2026-06-10 更新）

| Phase | 编号 | 需求 | 状态 | 测试 |
|-------|------|------|------|------|
| Phase 0 | — | `core/llm_client.py` FC 重构 | 🟢 已完成 | 16 条 FC 解析测试 PASS |
| Phase 1 (P0) | R-TP01 | Function Calling 基础设施 | 🟢 已完成 | Tool FD 转换 + Agent 过滤测试 PASS |
| Phase 1 (P0) | R-TP02 | Agent 内 ReAct 循环 | 🟢 已完成 | 21 条 ReAct 循环测试 PASS |
| Phase 1 (P0) | R-TP03 | 工具层与 Agent 层统一 | 🟢 已完成 | 现有 395 条回归测试通过 |
| Phase 2 (P1) | R-TP04 | Supervisor 动态重规划 | 🔴 未开始 | — |
| Phase 2 (P1) | R-TP05 | Router 默认启用 | 🟢 已完成 | Router Level 1 默认启用 |
| Phase 3 (P2) | R-TP06 | 执行计划用户可见 | 🔴 未开始 | — |
| Phase 3 (P2) | R-TP07 | 工具定义标准化 | 🟢 已完成 | `to_function_definition()` 已实现 |

---

## 3. Phase 1（P0）：LLM 自主工具使用闭环

### 3.1 架构变更

**当前架构**：

```text
document_chat()
  ├─ _run_react_tools()           # 关键词规划 → MCP 工具调用 → context 文本
  └─ orchestrator.run()           # Agent 接收 context → LLM 生成回答（无工具）
```

**目标架构**：

```text
document_chat()
  └─ orchestrator.run()
       ├─ intent_recognizer.recognize()
       ├─ execution_router.route()
       └─ agent.handle()
            └─ ReAct 循环 ──────────────────────────
                ├─ Thought: reasoning
                ├─ Action: function_call(doc_search, ...)
                │    → MCPToolManager.call()
                ├─ Observation: tool_result
                ├─ Thought: reasoning based on observation
                ├─ Action: function_call(doc_summarize, ...)  # 第二轮
                ├─ Observation: tool_result
                └─ Final Answer
```

### 3.2 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `core/llm_client.py` | **重构** | 🔴 **关键**：`LLMTextBlock` 增加 `tool_calls` 字段；`LLMResponse` 支持非文本 content；`_normalize_messages()` 处理 `tool_calls`/`tool_call_id`；`create()` 透传 `tools`/`tool_choice` 参数 |
| `agents/base.py` | **重构** | 新增 `_call_llm_with_tools()`、内置 ReAct 循环；新增 `inject_tool_manager()`、`_format_tool_result()`、`_build_user_message()`；`AgentResponse` 增加 `react_traces` 字段 |
| `mcp/tool_manager.py` | **扩展** | 新增 `Tool.to_function_definition()`、`MCPToolManager.get_function_definitions()`；新增 `get_function_definitions_for_agent()` 按 Agent 类型过滤工具 |
| `agents/orchestrator.py` | **修改** | `run()` 不再依赖前置 `_run_react_tools()`；新增 `inject_tool_manager()`；Router 默认启用 |
| `agents/react_planner.py` | **保留+标记** | 保留为 fallback，新增模块级 `deprecated` 注释，标记降级路径 |
| `agents/react_executor.py` | **保留+标记** | 保留为 fallback，新增模块级注释说明新路径。`ToolTrace` 扩展 `thought` 字段（复用现有结构，不新建 `ReActStep`，避免命名冲突） |
| `api/main.py` | **修改** | `document_chat` 移除前置 `_run_react_tools()`，context 由 Agent 内部 ReAct 构建；lifespan 中 Router 默认启用、Supervisor 按需触发 |
| `agents/types.py` | **扩展** | 新增 `ToolCall` 数据类（轻量，仅含 `id`/`name`/`arguments`）；`ReActStep` 不新建——复用 `react_executor.ToolTrace`（扩展 `thought` 字段） |
| `mcp/document_skills.py` | **不变** | tool handler 不变，仅通过 function definition 暴露 |
| `tests/test_react_loop.py` | **新增** | ReAct 循环单元测试 |
| `tests/test_function_calling.py` | **新增** | Function Calling 基础设施测试 |

> **数据结构设计决策（2026-06-10 审查修正）**：Plan 初稿拟在 `agents/types.py` 新增 `ToolCall` + `ReActStep`，但 `react_executor.py` 已有 `ToolTrace`（字段高度重叠：`step_index`/`tool_name`/`params`/`observation`/`latency_ms`/`cached`/`reranked`）。最终方案：**扩展 `ToolTrace` 增加 `thought` 字段**，新增轻量 `ToolCall`（仅含 `id`/`name`/`arguments`）用于 ReAct 循环内部的消息构建。前端仍使用 `ToolTrace` 格式展示，避免引入两个并行数据结构。

### 3.3 详细技术方案

#### 3.3.0 前置依赖：`core/llm_client.py` 重构（🔴 必须）

> **审查发现（2026-06-10）**：Plan 初稿遗漏了 `llm_client.py` 的改动，但当前代码存在三个阻断性问题，必须在 Phase 1.1 最先处理。

**问题 A**：`AsyncLLMMessages.create()` 不传递 `tools`/`tool_choice` 参数。
当前第 56 行 `payload.update(extra.get("extra_body") or {})` 只合并 `extra_body`，`tools` 和 `tool_choice` 会被丢弃。

**问题 B**：`LLMResponse` 和 `LLMTextBlock` 没有 `tool_calls` 字段。
`LLMTextBlock` 仅有 `text: str`，无法承载 function calling 响应中的 `tool_calls`。

**问题 C**：`_normalize_messages()` 不处理 function calling 消息格式。
只处理 `role` + `content`，不处理 assistant 消息的 `tool_calls` 字段和 tool 消息的 `tool_call_id` 字段。

**修改方案**：

```python
# core/llm_client.py — 修改

@dataclass
class LLMTextBlock:
    text: str
    tool_calls: Optional[List[Dict[str, Any]]] = None  # 新增：function calling 响应

@dataclass
class LLMResponse:
    content: List[LLMTextBlock]
    raw: Dict[str, Any]
    usage: Optional[Dict[str, int]] = None  # 新增：token 用量

    @classmethod
    def from_raw(cls, data: Dict[str, Any]) -> "LLMResponse":
        """从 DeepSeek/OpenAI API 原始响应构建 LLMResponse。
        
        解析策略：直接在 raw JSON 上提取，不依赖 SDK 对象模型。
        这样可以兼容 DeepSeek 和 OpenAI 的细微格式差异。
        """
        choices = data.get("choices") or []
        content_blocks = []
        
        if choices:
            message = choices[0].get("message") or {}
            text = message.get("content")
            tool_calls_raw = message.get("tool_calls")
            
            # 构建 LLMTextBlock
            block = LLMTextBlock(
                text=text if isinstance(text, str) else None,
                tool_calls=[
                    {
                        "id": tc.get("id"),
                        "name": tc.get("function", {}).get("name"),
                        "arguments": (
                            json.loads(tc.get("function", {}).get("arguments", "{}"))
                            if isinstance(tc.get("function", {}).get("arguments"), str)
                            else tc.get("function", {}).get("arguments", {})
                        ),
                    }
                    for tc in tool_calls_raw
                ] if tool_calls_raw else None,
            )
            content_blocks.append(block)
        
        # 提取 usage
        usage_raw = data.get("usage")
        usage = {
            "input_tokens": usage_raw.get("input_tokens") or usage_raw.get("prompt_tokens", 0),
            "output_tokens": usage_raw.get("output_tokens") or usage_raw.get("completion_tokens", 0),
        } if usage_raw else None
        
        return cls(content=content_blocks, raw=data, usage=usage)


class AsyncLLMMessages:
    # ... 现有方法 ...

    async def create(self, *, model, messages, max_tokens=None,
                     system=None, temperature=None, **extra) -> LLMResponse:
        chat_messages = self._normalize_messages(messages, system=system)
        payload: Dict[str, Any] = {
            "model": model, "messages": chat_messages, "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        
        # 🔴 修正：透传 function calling 参数
        for key in ("tools", "tool_choice"):
            if key in extra:
                payload[key] = extra[key]
        # 保留 extra_body 兼容
        if "extra_body" in extra:
            payload.update(extra["extra_body"])
        
        # ... HTTP 请求不变 ...
        data = response.json()
        return LLMResponse.from_raw(data)  # 使用新的解析方法

    @staticmethod
    def _normalize_messages(messages, *, system):
        """🔴 修正：支持 function calling 消息格式。
        
        处理四种 role：system / user / assistant / tool
        assistant 消息可含 tool_calls；tool 消息含 tool_call_id。
        """
        normalized = []
        if system:
            normalized.append({"role": "system", "content": str(system)})
        for msg in messages:
            role = str(msg.get("role") or "user")
            if role not in {"system", "user", "assistant", "tool"}:
                role = "user"
            
            entry = {"role": role, "content": str(msg.get("content") or "")}
            
            # 保留 assistant 消息的 tool_calls
            if role == "assistant" and msg.get("tool_calls"):
                entry["tool_calls"] = msg["tool_calls"]
            
            # 保留 tool 消息的 tool_call_id
            if role == "tool" and msg.get("tool_call_id"):
                entry["tool_call_id"] = msg["tool_call_id"]
            
            normalized.append(entry)
        return normalized
```

**验证方法**：Phase 1 开工前，先写一个 smoke test 用真实 DeepSeek API 发送带 `tools` 的请求，验证 `LLMResponse.from_raw()` 能正确解析 `tool_calls`。

---

#### 3.3.1 Function Calling 基础设施（R-TP01）

**Tool → Function Definition 转换**：

在 `mcp/tool_manager.py` 中新增方法：

```python
# mcp/tool_manager.py — 新增

@dataclass
class Tool:
    # ... 现有字段 ...

    def to_function_definition(self) -> Dict[str, Any]:
        """将 Tool 转换为 OpenAI/DeepSeek function calling 兼容格式。

        Returns:
            {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}
        """
        # 确保 parameters 是合法的 JSON Schema
        params_schema = self.schema or {
            "type": "object",
            "properties": {},
            "required": [],
        }
        # 兼容：部分历史 schema 缺少 type
        if "type" not in params_schema:
            params_schema = {"type": "object", "properties": params_schema}

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description[:1024],  # 部分模型有长度限制
                "parameters": params_schema,
            },
        }


class MCPToolManager:
    # ... 现有方法 ...

    def get_function_definitions(self, names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """返回已注册工具的 function calling 定义列表。

        Args:
            names: 可选，只返回指定名称的工具；None 返回全部

        Returns:
            [{"type": "function", "function": {...}}, ...]
        """
        tools = self._tools.values()
        if names:
            tools = [t for t in tools if t.name in names]
        return [t.to_function_definition() for t in tools]
```

**按 Agent 类型过滤工具**：

> **审查补充（2026-06-10）**：不同 Agent 应有不同的工具视野。在 `MCPToolManager` 和 `BaseAgent` 中增加过滤机制。注意：`ReviewAgent` **需要** `doc_search`（用于定位待审校段落），但**不暴露** `doc_summarize`/`doc_keywords`（审校 Agent 不应做分析类操作）。

```python
# mcp/tool_manager.py — 新增

class MCPToolManager:
    # ... 现有方法 ...

    # Agent 类型 → 允许的工具名称集合
    # 设计原则：每个 Agent 只看到与其职责相关的工具。
    # - general: 全功能（对话式文档助手）
    # - technical: 文档分析相关，不暴露审校工具（避免分析 Agent 做审校）
    # - review: 文档审校相关，可搜索文档内容（需要定位待审校段落）
    # - escalation: 无工具（人工复核占位，直接 LLM 回复）
    _AGENT_TOOL_WHITELIST: Dict[str, Set[str]] = {
        "general":   {"doc_search", "doc_summarize", "doc_keywords",
                      "knowledge_search", "agent_memory_search"},
        "technical": {"doc_search", "doc_summarize", "doc_keywords",
                      "knowledge_search"},
        "review":    {"doc_search", "doc_proofread", "knowledge_search"},
        # escalation 无工具
    }

    def get_function_definitions_for_agent(
        self, agent_type: str
    ) -> List[Dict[str, Any]]:
        """返回某个 Agent 类型可用的 function calling 定义。"""
        allowed = self._AGENT_TOOL_WHITELIST.get(agent_type, set())
        if not allowed:
            return []
        return [
            t.to_function_definition()
            for name, t in self._tools.items()
            if name in allowed
        ]


# agents/base.py — 修改 inject_tool_manager

class BaseAgent:
    def inject_tool_manager(self, tool_manager: Any) -> None:
        """注入 MCPToolManager，自动按 Agent 类型过滤工具。"""
        self._tool_manager = tool_manager
        # 按 agent_type 获取本 Agent 可见的工具定义
        if hasattr(tool_manager, 'get_function_definitions_for_agent'):
            self._available_tools = (
                tool_manager.get_function_definitions_for_agent(
                    self.agent_type.value
                )
            )
        else:
            self._available_tools = tool_manager.get_function_definitions()
```

**BaseAgent 工具注入**：

在 `agents/base.py` 中新增：

```python
# agents/base.py — 新增

from typing import Any, Dict, List, Optional

@dataclass
class ToolCall:
    """LLM 返回的工具调用请求（仅用于 ReAct 循环内部消息构建）。"""
    id: str
    name: str
    arguments: Dict[str, Any]


class BaseAgent:
    # ... 现有字段 ...

    def __init__(self, client: AsyncLLMClient, model: str):
        # ... 现有初始化 ...
        self._tool_manager = None           # 由 Orchestrator 注入
        self._available_tools: List[Dict] = []  # 本 Agent 可见的工具定义
        self._max_react_steps = int(os.getenv("MAX_REACT_STEPS", "5"))
        self._react_traces: List[Any] = []  # 复用 ToolTrace 格式

    def inject_tool_manager(self, tool_manager: Any) -> None:
        """注入 MCPToolManager 引用，使 Agent 可以调用工具。
        
        自动按 agent_type 过滤工具子集（通过 get_function_definitions_for_agent）。
        """
        self._tool_manager = tool_manager
        if hasattr(tool_manager, 'get_function_definitions_for_agent'):
            self._available_tools = (
                tool_manager.get_function_definitions_for_agent(
                    self.agent_type.value
                )
            )
        else:
            self._available_tools = tool_manager.get_function_definitions()

    def _build_user_message(self, req: "Request") -> str:
        """从 Request 构建初始 user 消息。
        
        将 context（记忆上下文）和 message 合并为一条消息，
        而不是拆成两条（简化消息历史）。
        """
        parts = []
        if req.context:
            parts.append(f"[背景信息]\n{req.context}")
        parts.append(req.message)
        return "\n\n".join(parts)

    def _format_tool_result(self, result: Any) -> str:
        """将 MCPToolManager.call() 返回的 ToolResult 转为 LLM 可读的文本。
        
        规则：
        - 成功：提取 data，截断到 2000 字符
        - 失败：返回简短错误信息
        - 缓存命中：加 [cached] 标记
        """
        if not getattr(result, 'success', False):
            error = getattr(result, 'error', '未知错误')
            return f"[工具调用失败] {error}"
        
        data = getattr(result, 'data', None)
        if data is None:
            return "[工具返回空结果]"
        
        prefix = "[cached] " if getattr(result, 'cached', False) else ""
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if len(text) > 2000:
            text = text[:2000] + f"\n... (截断，共 {len(data) if isinstance(data, list) else '?'} 项)"
        return f"{prefix}{text}"

    def _manage_message_window(
        self, messages: List[Dict], max_messages: int = 6
    ) -> None:
        """管理 ReAct 消息历史窗口，防止超出模型上下文限制。
        
        策略：保留前 2 条（初始 user 消息 + 首轮 assistant）+ 最近 N-2 条。
        中间被移除的是一个连续的 assistant+tool 对，保证不产生孤立的 tool_call_id。
        缺失部分用一条 user 消息替代。
        """
        if len(messages) <= max_messages:
            return
        
        keep_head = 2
        keep_tail = max_messages - keep_head
        if keep_tail <= 0:
            keep_tail = 2
        
        omitted_count = len(messages) - keep_head - keep_tail
        if omitted_count <= 0:
            return
        
        # 注意：保留前 2 条（初始 user + 首轮 assistant）+ 后 N-2 条，
        # 中间被移除的是连续的 assistant+tool 消息对，不会破坏 tool_call_id 关联。
        # 插入 user role 而非 system role，因为 system 消息
        # 通过 create() 的 system 参数传递，不应混入 conversation 数组
        truncated = messages[:keep_head] + [
            {"role": "user", "content": f"[已省略中间 {omitted_count} 条工具调用结果]"}
        ] + messages[-keep_tail:]
        messages.clear()
        messages.extend(truncated)
        logger.debug(f"消息窗口管理: {omitted_count} 条消息被压缩")

    async def _call_llm_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict:
        """调用 LLM 并传入工具定义，返回可能包含 tool_calls 的响应。

        Returns:
            {
                "content": str | None,
                "tool_calls": [{"id": ..., "name": ..., "arguments": {...}}] | None,
                "usage": {"input_tokens": ..., "output_tokens": ...},
            }
        """
        # 注意：DeepSeek API 使用与 OpenAI 兼容的 function calling 格式
        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system_prompt,
            messages=messages,
            tools=tools,
            tool_choice="auto",  # 模型自主决定是否调用工具
        )
        return self._parse_tool_response(resp)

    @staticmethod
    def _parse_tool_response(resp: Any) -> dict:
        """解析 LLM 响应，提取 content 和 tool_calls。

        依赖 §3.3.0 重构后的 LLMResponse：
        - resp.content[0].text → 文本内容
        - resp.content[0].tool_calls → 已解析的工具调用列表
        - resp.usage → token 用量
        """
        if not resp.content:
            return {"content": None, "tool_calls": None, "usage": None}

        block = resp.content[0]
        result = {
            "content": block.text if hasattr(block, 'text') else None,
            "tool_calls": block.tool_calls if hasattr(block, 'tool_calls') else None,
            "usage": {
                "input_tokens": resp.usage.get("input_tokens", 0) if resp.usage else 0,
                "output_tokens": resp.usage.get("output_tokens", 0) if resp.usage else 0,
            } if resp.usage else None,
        }
        return result
```

#### 3.3.2 Agent 内 ReAct 循环（R-TP02）

**核心循环逻辑**：

在 `agents/base.py` 的 `handle()` 方法中实现：

```python
# agents/base.py — handle() 重构

async def handle(self, req: "Request") -> "AgentResponse":
    """Agent 入口：如果注入了 tool_manager 且有可用工具，走 ReAct 循环；否则走直接 LLM 调用。"""
    t0 = time.monotonic()

    if self._tool_manager is None or not self._available_tools:
        # Fallback: 无工具可用（如 EscalationAgent）或工具白名单为空，直接调用 LLM
        return await self._handle_direct(req, t0)
    # _handle_direct() 等价于当前 BaseAgent.handle() 的原始逻辑（_call_llm 无 tools 参数）
    # 保留为独立方法以便降级链和测试中显式引用

    return await self._handle_react_with_fallback(req, t0)  # 带降级保护的 ReAct 入口

async def _handle_react(self, req: "Request", t0: float) -> "AgentResponse":
    """ReAct 循环：Thought → Action → Observation → ... → Final Answer。"""
    self._react_traces = []

    # 构建初始消息
    messages = [{"role": "user", "content": self._build_user_message(req)}]
    tools = self._available_tools  # 使用 inject_tool_manager 时过滤后的工具子集

    final_answer = None
    tool_call_count = 0

    for step in range(self._max_react_steps):
        step_index = step + 1

        # 消息窗口管理：超出限制时保留 system prompt + 最近 N 条
        self._manage_message_window(messages, max_messages=6)

        # 调用 LLM（带工具定义）
        response = await self._call_llm_with_tools(
            system_prompt=self.system_prompt,
            messages=messages,
            tools=tools,
        )

        # 情况 1：LLM 直接返回文本（无需工具或已完成推理）
        if response["content"] and not response["tool_calls"]:
            final_answer = response["content"]
            # 记录最后一步（仅 thought，无工具调用）
            self._react_traces.append(ToolTrace(
                id=str(uuid.uuid4())[:8],
                request_id=req.request_id,
                user_id=req.user_id,
                conv_id=req.conv_id,
                step_index=step_index,
                tool_name="",
                decision_reason="final_answer",
                params={},
                success=True,
                observation="",
                thought=response["content"][:500],
            ))
            break

        # 情况 2：LLM 请求调用工具
        if response["tool_calls"]:
            # 将 LLM 响应加入消息历史
            assistant_msg = {"role": "assistant", "content": response["content"] or ""}
            assistant_msg["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"], ensure_ascii=False)},
                }
                for tc in response["tool_calls"]
            ]
            messages.append(assistant_msg)

            # 执行每个工具调用
            for tc in response["tool_calls"]:
                tool_call_count += 1
                result = await self._tool_manager.call(tc["name"], tc["arguments"])
                observation = self._format_tool_result(result)

                # 记录 ReAct 步骤（复用 ToolTrace 格式）
                trace = ToolTrace(
                    id=str(uuid.uuid4())[:8],
                    request_id=req.request_id,
                    user_id=req.user_id,
                    conv_id=req.conv_id,
                    step_index=step_index,
                    tool_name=tc["name"],
                    decision_reason="function_calling",
                    params=tc["arguments"],
                    success=getattr(result, 'success', False),
                    observation=observation,
                    thought=response["content"] or "",   # 🟢 新增：记录 LLM 推理
                    latency_ms=getattr(result, 'latency_ms', 0.0),
                    cached=getattr(result, 'cached', False),
                )
                self._react_traces.append(trace)

                # 将工具结果加入消息历史
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": observation,
                })

            # 继续循环（LLM 将在下轮看到工具结果）
            continue

        # 情况 3：LLM 既无文本也无 tool_calls（异常）
        logger.warning(f"ReAct step {step_index}: LLM 返回空响应")
        final_answer = "抱歉，无法生成回答。"
        break

    # 达到最大步数仍未得到 final answer
    if final_answer is None:
        final_answer = "抱歉，处理超时。请尝试简化您的问题。"
        logger.warning(f"ReAct 达到最大步数 {self._max_react_steps}，强制终止")

    # 统计
    ms = (time.monotonic() - t0) * 1000
    self.stats.total += 1
    self.stats.success += 1
    self.stats.total_ms += ms

    return AgentResponse(
        agent_type=self.agent_type,
        content=final_answer,
        success=True,
        latency_ms=ms,
        react_traces=self._react_traces,   # 🟢 透传 ReAct 步骤给上层（API → 前端）
    )
```

**关键设计决策**：

| 决策点 | 选择 | 理由 |
|---|---|---|
| 消息历史格式 | OpenAI 兼容的 `tool` role | DeepSeek API 兼容 OpenAI 格式，零适配成本 |
| 工具结果格式 | JSON 字符串（截断到 2000 字符） | 防止上下文溢出；后续可优化为结构化 message |
| 循环终止条件 | 优先检查 `content`（含文本且无 tool_calls 即视为 final） | 简单可靠，大部分模型在 tool_calls 和 content 之间互斥 |
| 多工具并行 | 支持，单步内依次执行多个 tool_call | 减少往返次数，适合独立查询 |
| 最大步数 | 默认 5，环境变量 `MAX_REACT_STEPS` 可配置 | 5 步覆盖绝大多数场景（平均 2-3 步） |
| CostTracker 集成 | 每次 LLM 调用后调用 `orchestrator.track_llm_call()` | 满足需求 §3.3 成本追踪要求 |
| Trace 透传 | `AgentResponse.react_traces` 字段携带 `ToolTrace` 列表 | 前端可展示 Thought→Action→Observation 轨迹（R-TP02 验收标准） |
| 连续无调用终止 | Phase 1 仅实现 (a)(b)；(c) 连续 2 步无新工具调用作为 Phase 2 优化 | 减少 Phase 1 复杂度，先用 max_steps 兜底 |

#### 3.3.3 工具层与 Agent 层统一（R-TP03）

**Orchestrator 改动**：

```python
# agents/orchestrator.py — 修改

class AgentOrchestrator:
    def __init__(self, ...):
        # ... 现有初始化 ...
        self._tool_manager = None  # 新增

    def inject_tool_manager(self, tool_manager: Any) -> None:
        """注入 MCPToolManager，并传递给池中所有 Agent。"""
        self._tool_manager = tool_manager
        for agents in self._pool.values():
            for agent in agents:
                if hasattr(agent, 'inject_tool_manager'):
                    agent.inject_tool_manager(tool_manager)

    async def run(self, req: Request, ...) -> OrchestratorResult:
        """Agent 内部已含 ReAct 循环，不再需要前置 _run_react_tools()。"""
        t0 = time.monotonic()

        # 1. 意图识别
        if req.intent is None:
            intent_result = await self._intent_recognizer.recognize(req.message, history=req.history)
            req.intent = intent_result.intent
            req.urgency = intent_result.urgency

        # 2. 路由（Router 默认启用，Supervisor 由 Router 按需触发）
        # 注：run_with_router() 在 PLAN_AND_SOLVE 时按需创建 Supervisor，
        # 因此 run() 中 use_supervisor=True 时不检查 _supervisor_enabled
        if self._router_enabled and self._router:
            return await self.run_with_router(req)

        # 3. 并行协作检测
        collaboration = self._collaboration_targets(req)
        if len(collaboration) > 1:
            return await self.run_parallel(req, collaboration)

        # 4. 单 Agent 执行（内部走 ReAct 循环）
        agent_type = self._route(req.intent, req.urgency)
        response = await self._review_and_revise(req, agent_type)

        return OrchestratorResult(
            request_id=req.request_id,
            response=response.content,
            agent_type=response.agent_type,
            intent=req.intent,
            escalated=response.escalate,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_outputs=[response],
            react_traces=response.react_traces,   # 🟢 透传 ReAct 步骤到 API 层
        )
```

**`AgentResponse` 和 `OrchestratorResult` 字段扩展**：

```python
# agents/base.py — 扩展已有 dataclass

@dataclass
class AgentResponse:
    agent_type:  AgentType
    content:     str
    success:     bool
    confidence:  float = 1.0
    latency_ms:  float = 0.0
    escalate:    bool  = False
    error: Optional[str] = None
    react_traces: Optional[List[Any]] = None  # 🟢 新增：ReAct 步骤轨迹（ToolTrace 列表）


@dataclass
class OrchestratorResult:
    request_id:  str
    response:    str
    agent_type:  AgentType
    intent:      Optional[IntentCategory]
    escalated:   bool  = False
    latency_ms:  float = 0.0
    agent_outputs: List[AgentResponse] = field(default_factory=list)
    react_traces: Optional[List[Any]] = None      # 🟢 新增：ReAct 步骤轨迹
    plan_summary: Optional[List[Dict[str, Any]]] = None  # Phase 3：Supervisor 执行计划摘要
```

**API 层改动**：

```python
# api/main.py — document_chat 简化

@app.post("/documents/chat", tags=["文档处理"])
async def document_chat(req: DocumentChatRequest):
    # ... 前置检查 ...

    conv_id = req.conv_id or str(uuid.uuid4())
    request_id = str(uuid.uuid4())[:8]

    # 获取对话上下文（不再需要前置 _run_react_tools）
    mem_ctx = await _memory.get_context(req.user_id, conv_id, query=req.message)

    orch_req = Request(
        message=req.message,
        user_id=req.user_id,
        conv_id=conv_id,
        context=mem_ctx.to_prompt_text(),  # Agent 内部自行检索
        history=history,
        request_id=request_id,
    )
    result = await _orchestrator.run(orch_req)

    # ReAct traces 从 Agent 内部获取（现在 OrchestratorResult.react_traces 已包含）
    # ... 响应构建时透传 result.react_traces 到前端 ...
```

> **实施注意**：`document_chat` 端点需**条件性地跳过** `_run_react_tools()`：
> ```python
> # api/main.py — document_chat
> 
> if os.getenv("REACT_LOOP_ENABLED", "1").lower() not in ("0", "false", "no"):
>     # 新路径：Agent 内部 ReAct 自行检索
>     full_context = mem_ctx.to_prompt_text()
> else:
>     # 旧路径：前置 _run_react_tools() 检索
>     react_result = await _run_react_tools(...)
>     full_context = mem_ctx.to_prompt_text() + "\n\n" + react_result.format_context()
> ```
> 这样 `REACT_LOOP_ENABLED=0` 时立即回退到旧行为，无需重启服务。
```

**降级开关**：

```python
# api/main.py — lifespan

# 通过环境变量控制是否使用新 ReAct 路径
_use_react_loop = os.getenv("REACT_LOOP_ENABLED", "1").lower() not in ("0", "false", "no")

if _use_react_loop:
    _orchestrator.inject_tool_manager(_tool_manager)
    logger.info("ReAct 循环已启用（Agent 内工具调用）")
else:
    logger.info("ReAct 循环未启用，使用旧版 _run_react_tools() 路径")
```

#### 3.3.4 降级与兼容

**三级降级链**：

```text
Level 1: Function Calling（LLM 原生 tool_choice="auto"）
  ↓ 模型不支持 / API 报错
Level 2: ReActToolPlanner（关键词匹配 + 规则路由）
  ↓ planner 不可用
Level 3: Direct LLM Call（无工具，仅用对话上下文 + 文档 context）
```

```python
# agents/base.py — 降级逻辑

# 注：§3.3.2 的 _handle_react() 为主 ReAct 循环方法。
# 此处 _handle_react_with_fallback() 是包装器，在 handle() 中调用以提供降级保护。
# handle() 调用链: handle() → _handle_react_with_fallback() → _handle_react()（主循环）

async def _handle_react_with_fallback(self, req, t0):
    """ReAct 入口包装器：提供三级降级保护。"""
    try:
        return await self._handle_react(req, t0)      # §3.3.2 定义的主循环
    except FunctionCallingNotSupportedError:
        logger.warning("Function calling 不可用，降级到规则 planner")
        return await self._handle_react_with_planner(req, t0)
    except Exception as ex:
        logger.error(f"ReAct 循环异常: {ex}，降级到直接 LLM")
        return await self._handle_direct(req, t0)

class FunctionCallingNotSupportedError(Exception):
    """模型不支持 function calling 时抛出。"""
    pass
```

### 3.4 测试策略

| 层级 | 测试内容 | 文件 |
|---|---|---|
| 单元 | `Tool.to_function_definition()` 输出格式 | `tests/test_function_calling.py` |
| 单元 | `_parse_tool_response()` 解析 mock 响应 | `tests/test_function_calling.py` |
| 单元 | ReAct 循环终止条件（content、tool_calls、max_steps） | `tests/test_react_loop.py` |
| 单元 | 降级链触发逻辑 | `tests/test_react_loop.py` |
| 集成 | 端到端：`/documents/chat` 走新路径，验证回答仍正确 | 现有 `tests/` 补充 |
| 集成 | function calling 不可用时的 fallback 行为 | `tests/test_react_loop.py` |
| 回归 | 旧 API（`/react/plan`、`/react/execute`）行为不变 | 现有 `tests/` |

---

## 4. Phase 2（P1）：动态规划 + Router 默认启用

### 4.1 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/supervisor_agent.py` | **扩展** | 新增 `revise_plan()` 方法、DAGExecutor 支持 checkpoint 回调 |
| `agents/orchestrator.py` | **修改** | `_run_with_supervisor()` 支持中间重规划 |
| `agents/execution_router.py` | **不变** | 逻辑不变，仅改为默认启用 |
| `api/main.py` | **修改** | lifespan 中 Router 默认启用（`ROUTER_ENABLED` 默认 `1`），Supervisor 不默认启用（`SUPERVISOR_ENABLED` 默认 `0`，由 Router 按需触发） |

### 4.2 详细方案

#### 4.2.1 Supervisor 动态重规划（R-TP04）

**新增数据结构**：

```python
# agents/supervisor_agent.py — 新增

@dataclass
class PlanRevision:
    """Supervisor 重规划的输出。"""
    needs_revision: bool
    reason: str = ""
    new_tasks: List[SubTask] = field(default_factory=list)
    # 当 needs_revision=False 时，new_tasks 为空

    @classmethod
    def no_revision(cls) -> "PlanRevision":
        return cls(needs_revision=False)
```

**DAGExecutor 改动**（向后兼容——新参数全部 keyword-only）：

```python
# agents/supervisor_agent.py — 修改

class DAGExecutor:
    def __init__(self, max_parallel: int = 4, max_replan: int = 2):
        self._max_parallel = max_parallel
        self._max_replan = max_replan
        self._semaphore = asyncio.Semaphore(max_parallel)

    async def execute(
        self,
        plan: TaskPlan,
        orchestrator: "AgentOrchestrator",
        cancel_event: Optional[asyncio.Event] = None,
        *,
        supervisor: Optional["SupervisorAgent"] = None,   # 新增（keyword-only）
        original_message: str = "",                        # 新增（keyword-only）
        enable_replan: bool = True,                        # 新增（keyword-only）
    ) -> DAGResult:
        """执行 TaskPlan，支持中间重规划。

        当 enable_replan=True 且 supervisor 可用时：
          每完成一个子任务，调用 supervisor.revise_plan() 检查是否需要调整。
        
        向后兼容：所有新增参数均为 keyword-only，现有调用
        `executor.execute(plan, orch, cancel_event)` 不受影响。
        """
        # ... 现有拓扑排序 + 分层执行逻辑 ...

        # 新增：重规划钩子
        if enable_replan and supervisor and not abort_all:
            for replan_attempt in range(self._max_replan):
                completed_results = {tid: r for tid, r in results.items() if r.success}
                revision = await supervisor.revise_plan(
                    original_message=original_message,
                    original_plan=plan,
                    completed_results=completed_results,
                )
                if not revision.needs_revision:
                    break
                # 替换剩余任务计划
                logger.info(f"Supervisor 重规划 (attempt {replan_attempt+1}): {len(revision.new_tasks)} 个新任务")
                # ... 合并新任务到执行队列 ...
```

```python
class SupervisorAgent:
    # ... 现有 DECOMPOSE_PROMPT ...

    REVISE_PROMPT = """你是文档处理任务规划专家。基于已完成子任务的结果，评估剩余计划是否需要调整。

原始用户请求: {original_message}
原始计划: {original_plan_summary}
已完成任务的结果:
{completed_summary}

返回 JSON（仅 JSON）：
{
  "needs_revision": true/false,
  "reason": "如果需要修订，说明原因",
  "new_tasks": [...]  // 如果需要修订，提供新的剩余任务列表（格式与 decompose 相同）
}
"""

    async def revise_plan(
        self,
        original_message: str,
        original_plan: TaskPlan,
        completed_results: Dict[int, TaskResult],
    ) -> "PlanRevision":
        """基于已完成任务的结果，评估是否需要修订计划。"""
        # ... LLM 调用 + JSON 解析 + 降级 ...
```

#### 4.2.2 默认启用（R-TP05）

> **设计修正（2026-06-10 审查）**：不默认启用 Supervisor（会导致每次请求都走 LLM 分解），只默认启用 Router（Level 1 规则引擎零延迟）。Supervisor 由 Router 按需触发。

```python
# api/main.py — lifespan（修改后）

# Router 默认启用（Level 1 规则引擎零延迟，安全默认）
if os.getenv("ROUTER_ENABLED", "1").lower() not in ("0", "false", "no"):
    _orchestrator.enable_router()
    logger.info("ExecutionRouter 已默认启用（Level 1 规则引擎）")

# Supervisor 不默认启用——由 Router 的 PLAN_AND_SOLVE 策略按需触发
# 如需全局启用 Supervisor（跳过 Router 判断），显式设置 SUPERVISOR_ENABLED=1
if os.getenv("SUPERVISOR_ENABLED", "0").lower() in ("1", "true", "yes"):
    _orchestrator.enable_supervisor()
    logger.info("LLM Supervisor 已手动启用（全局模式）")
```

**执行流程（Router 默认启用后）**：

```text
用户消息
  ↓
Router.route()
  ├─ Level 1 规则: greeting/short → DIRECT_TOOL（零 LLM 调用）
  ├─ Level 1 规则: complex keyword → PLAN_AND_SOLVE（触发 Supervisor 分解）
  └─ Level 2 LLM 评估 → DIRECT_TOOL | BOUNDED_REACT | PLAN_AND_SOLVE
  ↓
根据策略执行:
  - DIRECT_TOOL:    直接单 Agent ReAct（Agent 内部 Function Calling）
  - BOUNDED_REACT:  单 Agent + Critic 审查
  - PLAN_AND_SOLVE: Supervisor 分解 → DAG 执行 → 结果综合
```

Router 的 Level 1 规则引擎是零延迟的（< 1ms），对简单查询不会产生性能影响。Supervisor 仅在复杂度足够高时才会触发 LLM 分解调用。

> **实施注意**：`run_with_router()` 需在 `PLAN_AND_SOLVE` 时**按需创建 Supervisor**（因为默认不全局启用）：
> ```python
> # agents/orchestrator.py — run_with_router 补充
> 
> async def run_with_router(self, req):
>     decision = await self._router.route(req.message)
>     if decision.strategy == Strategy.PLAN_AND_SOLVE:
>         # 按需创建 Supervisor（不依赖全局 _supervisor_enabled 标志）
>         if not self._supervisor:
>             self.enable_supervisor()
>         return await self.run(req, use_supervisor=True)
>     ...
> ```
> 
> 同时修改 `run()` 中的 Supervisor 检查：`use_supervisor=True` 时直接使用 `self._supervisor`（不检查 `_supervisor_enabled`），因为 Router 已确保按需创建。

---

## 5. Phase 3（P2）：体验优化

### 5.1 执行计划前端可见（R-TP06）

后端在 `OrchestratorResult` 中增加 `plan_summary` 字段：

```python
@dataclass
class OrchestratorResult:
    # ... 现有字段 ...
    plan_summary: Optional[List[Dict[str, Any]]] = None
    # 格式: [{"step": 1, "agent": "技术分析", "task": "分析文档架构", "status": "completed"}, ...]
```

前端在 `CHAT_RESPONSE_TRACE_REQUIREMENT.md` 的 §4.2 执行记录折叠区中新增"执行计划"子区域。

### 5.2 工具定义标准化（R-TP07）

已在 Phase 1 的 `Tool.to_function_definition()` 中实现。额外工作：

- 在 `/skills` API 响应中增加 `function_definition` 字段（可选）
- 工具 description 模板化：`"{category} 工具：{description}。输入：{params_summary}。输出：{output_summary}"`

---

## 6. 迁移路径

### 6.1 向后兼容保证

```text
Phase 1 完成后：
  ✅ /documents/chat         → 行为透明升级（内部走 ReAct，外部响应格式不变）
  ✅ /react/plan             → 保留，行为不变
  ✅ /react/execute          → 保留，行为不变
  ✅ /skills                 → 新增 function_definition 字段
  ✅ /chat                   → 保留，行为不变（通用对话不涉及文档工具）

Phase 2 完成后：
  ✅ Router 默认启用（Level 1 规则引擎 < 1ms），根据复杂度自动选策略
  ✅ Supervisor 由 Router 按需触发，LLM 调用失败时自动降级到单 Agent
  ✅ 简单查询（问候/短消息）Router Level 1 规则引擎直接放行，零额外延迟
```

### 6.2 灰度开关

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `REACT_LOOP_ENABLED` | `1` | 设为 `0` 回退到旧版 `_run_react_tools()` 前置路径 |
| `MAX_REACT_STEPS` | `5` | Agent 内 ReAct 最大步数 |
| `ROUTER_ENABLED` | `1` | 设为 `0` 禁用 ExecutionRouter（回退到旧意图路由） |
| `SUPERVISOR_ENABLED` | `0` | 设为 `1` 全局启用 Supervisor（跳过 Router 判断）；Router 默认启用后由 Router 按需触发 Supervisor，无需手动设置 |
| `SUPERVISOR_REPLAN_ENABLED` | `1` | 设为 `0` 禁用动态重规划 |
| `MAX_REPLAN_ATTEMPTS` | `2` | 重规划最大次数 |
| `MAX_MESSAGE_WINDOW` | `6` | ReAct 消息历史中保留的最大消息数（不含 system prompt） |

### 6.3 回滚方案

如果 Phase 1 新路径出现问题：

1. 设置 `REACT_LOOP_ENABLED=0` → 立即回退到旧 `_run_react_tools()` 路径
2. 旧路径的所有代码均保留（`ReActToolPlanner`、`ReActToolExecutor`），不受新代码影响
3. API 响应格式不变，前端不受影响

---

## 7. 风险与缓解

| 风险 | 概率 | 影响 | 缓解措施 |
|---|---|---|---|
| DeepSeek function calling 格式与 OpenAI 有差异 | 中 | 高 | §3.3.0 的 `LLMResponse.from_raw()` 直接在 raw JSON 上解析，不依赖 SDK 对象模型；Phase 1 开工前先写 smoke test 用真实 API 验证 |
| `llm_client.py` 重构引入回归（消息格式、现有调用方） | 中 | 高 | `LLMResponse.from_raw()` 保持 `content[0].text` 向后兼容；旧 `_extract_text()` 逻辑在新方法中保留；全量 395 条测试回归 |
| ReAct 循环增加 LLM 调用次数，延迟显著上升 | 中 | 中 | 设置 max_steps=5；Router 对简单查询走 DIRECT_TOOL 跳过 ReAct；监控 P95 延迟 |
| Agent 在 ReAct 循环中反复调用同一工具 | 低 | 中 | 检测连续相同调用的去重逻辑（Phase 2）；max_steps 硬限制 |
| 现有集成测试因路径变更失败 | 中 | 中 | 保留旧路径为 fallback；新旧路径并行运行一阶段后切换 |
| function calling 上下文长度超出模型窗口 | 低 | 高 | 工具结果截断（2000 字符）；消息历史窗口管理：保留最近 6 条消息 + 系统提示，超出部分用摘要替代（`_manage_message_window()` 方法，Phase 1 实现） |
| 按 Agent 过滤工具后某些 Agent 无可用工具导致退化 | 低 | 中 | `EscalationAgent` 等无工具 Agent 走 `_handle_direct()` 直接 LLM；日志记录无工具降级 |

---

## 8. 现有代码复用分析

| 现有模块 | Phase 1 后的角色 |
|---|---|
| `ReActToolPlanner` | Fallback：当 function calling 不可用时启用 |
| `ReActToolExecutor` | Fallback：执行 planner 产出的工具决策 |
| `MCPToolManager` | **核心**：工具注册 + 执行 + 统计；新增 function definition 导出 |
| `ToolTrace` / `ReActExecutionResult` | **扩展+复用**：Agent 内 ReAct 循环产出 `ToolTrace`（扩展 `thought` 字段）；不再新建 `ReActStep` 数据类 |
| `AgentPipeline` | **不变**：顺序流水线不受影响 |
| `ExecutionRouter` | **升级**：默认启用，Level 1 规则引擎处理简单查询 |
| `SupervisorAgent` / `DAGExecutor` | **扩展**：新增 `revise_plan()` 方法 |

---

## 9. 时间估算

> **审查修正（2026-06-10）**：Phase 1.1 增加了 `llm_client.py` 重构（消息归一化、响应解析、function calling 参数透传），时间上调。

| 阶段 | 预估时间 | 产出 |
|---|---|---|
| Phase 0: `llm_client.py` 重构 + DeepSeek FC smoke test | 3-4h | `llm_client.py` 重构（`LLMTextBlock.tool_calls`、`LLMResponse.from_raw()`、`_normalize_messages()` FC 支持）；DeepSeek function calling 格式验证 |
| Phase 1.1: Function Calling 基础设施 | 2-3h | `base.py` 扩展（`ToolCall`、`_call_llm_with_tools()`、`_build_user_message()`、`_format_tool_result()`）+ `tool_manager.py` 扩展（`to_function_definition()`、`get_function_definitions_for_agent()`）+ 单元测试 |
| Phase 1.2: Agent 内 ReAct 循环 | 3-4h | `base.py` 重构 `handle()` + 降级逻辑 + CostTracker 集成 + `AgentResponse.react_traces` + 集成测试 |
| Phase 1.3: 工具层与 Agent 层统一 | 1-2h | `orchestrator.py` + `main.py` 修改 + 回归测试 |
| Phase 2.1: Supervisor 动态重规划 | 2-3h | `supervisor_agent.py` 扩展（`PlanRevision` + `revise_plan()`）+ DAGExecutor 改造 |
| Phase 2.2: Router 默认启用 + 性能验证 | 1h | `main.py` lifespan 修改 + 延迟基线对比 |
| Phase 3: 体验优化 | 2-3h | 前端展示 + API schema 扩展 |

**总预估**：14-20h（较初版增加 3-5h，主要增加在 llm_client.py 重构和 CostTracker/trace 集成）

---

## 10. 参考

- OpenAI Function Calling 文档: https://platform.openai.com/docs/guides/function-calling
- DeepSeek Function Calling 兼容说明: https://api-docs.deepseek.com/guides/function_calling
- LangChain Tool Calling Agent 实现: `TOOL_USE_AND_PLANNING_REQUIREMENT.md` 关联的第 5 章
- Google ADK 工具与规划: `TOOL_USE_AND_PLANNING_REQUIREMENT.md` 关联的第 6 章
- DocFlow 现有文档:
  - `TOOL_USE_AND_PLANNING_REQUIREMENT.md` — 需求定义
  - `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` — 多智能体协作需求
  - `MULTI_AGENT_COLLABORATION_PLAN.md` — 多智能体协作实施方案
  - `CHAT_RESPONSE_TRACE_REQUIREMENT.md` — 执行轨迹可见性需求
  - `MA_IMPLEMENTATION_TRACKER.md` — 实施进度跟踪
