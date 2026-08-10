# DocFlow 工具调用健壮性增强 — 实施方案

日期：2026-06-22

> 文档定位：工具调用层健壮性增强（R-TRS01~R-TRS03）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TOOL_ROBUSTNESS_REQUIREMENT.md`。
> 前置依赖：R-TP01/02/03（Function Calling + ReAct 循环）已落地；R-RF06（意图级追问）已落地。

---

## 1. 实施总览

```text
Phase 1（P0，1-2d）: R-TRS01 — 两阶段工具路由
  ├─ 1.1 新增 mcp/tool_router.py（规则预过滤器）
  ├─ 1.2 MCPToolManager 集成预过滤
  ├─ 1.3 BaseAgent._call_llm_with_tools() 接入
  └─ 1.4 降级：预过滤失败回退全量工具

Phase 2（P1，0.5-1d）: R-TRS02 — 工具调用超时重试
  ├─ 2.1 Tool 数据类增加 max_retries
  ├─ 2.2 MCPToolManager.call() 增加退避重试逻辑
  └─ 2.3 检索工具默认 max_retries=1

Phase 3（P1，1-2d）: R-TRS03 — 工具参数缺失追问补全
  ├─ 3.1 新增 mcp/param_clarifier.py
  ├─ 3.2 _validate_params() 改为非异常模式
  ├─ 3.3 ReAct 循环中处理 missing_params
  └─ 3.4 前端 ChatResponse 接入追问
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |

## 2.1 当前状态（2026-06-22）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P0) | R-TRS01 | 两阶段工具路由 | � 已完成 |
| Phase 2 (P1) | R-TRS02 | 工具调用超时重试 | 🟢 已完成 |
| Phase 3 (P1) | R-TRS03 | 工具参数缺失追问补全 | 🟢 已完成 |
| — (P2) | R-TRS04 | 返回压缩能力盘点 | ✅ 仅交叉引用，不纳入实施 |
| — (P2) | R-TRS04 | 返回压缩能力盘点 | ✅ 仅交叉引用，不纳入实施 |

---

## 3. Phase 1：R-TRS01 两阶段工具路由

### 3.1 架构变更

**当前架构**：

```text
BaseAgent._call_llm_with_tools()
  ├─ tools = self._tools_for_request(req)     # 全量工具
  └─ LLM API call(tools=所有 tools)
```

**目标架构**：

```text
BaseAgent._call_llm_with_tools()
  ├─ tools = self._tools_for_request(req)     # 全量工具（已含 Agent 类型过滤）
  ├─ if len(tools) > TOOL_PREFILTER_THRESHOLD:
  │     # 注意：_call_llm_with_tools 接收的 messages 是对话列表，
  │     # 需提取最后一条 role='user' 的消息作为用户 query 传给 filter_candidates
  │     user_query = _extract_last_user_message(messages)
  │     candidates = tool_router.filter_candidates(user_query, tools, agent_type, context)
  │     if candidates: tools = candidates     # 缩小到 3-5 个
  │     else: pass                             # 降级：用全量
  └─ LLM API call(tools=候选 tools)
```

### 3.2 新增文件：`mcp/tool_router.py`

核心类设计：

```python
# mcp/tool_router.py — 工具预过滤器（R-TRS01）
"""
Deterministic tool pre-filter that narrows 15+ tools to 3-5 candidates
before handing them to the LLM for final function-calling selection.
"""

from __future__ import annotations
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ToolFilterResult:
    candidates: List[Dict[str, Any]]
    total_before: int
    total_after: int
    rules_hit: List[str] = field(default_factory=list)
    reason: str = ""


class ToolRouter:
    """Deterministic tool pre-filter for ReAct function-calling paths."""

    def __init__(self, threshold: int = 3, max_candidates: int = 5):
        self.threshold = threshold
        self.max_candidates = max_candidates

    def filter_candidates(
        self,
        message: str,
        tools: List[Dict[str, Any]],
        *,
        agent_type: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> ToolFilterResult:
        """Pre-filter tools before LLM function calling.

        Only activates when len(tools) > self.threshold.
        Returns all tools unchanged if filtering produces empty candidates.
        """
        if len(tools) <= self.threshold:
            return ToolFilterResult(
                candidates=tools,
                total_before=len(tools),
                total_after=len(tools),
                reason="below_threshold",
            )

        rules_hit: List[str] = []
        scored: List[tuple[Dict[str, Any], int]] = []

        for tool_def in tools:
            func = tool_def.get("function", {})
            name = func.get("name", "")
            desc = (func.get("description", "") or "").lower()

            score = 0

            # Rule 1: keyword match in tool description
            keywords = self._extract_keywords(message)
            for kw in keywords:
                if kw.lower() in desc or kw.lower() in name:
                    score += 2
                    rules_hit.append(f"keyword:{kw}")

            # Rule 2: entity-aware matching
            entities = self._extract_entities(message)
            for ent in entities:
                if ent.lower() in desc or ent.lower() in name:
                    score += 3
                    rules_hit.append(f"entity:{ent}")

            # Rule 3: intent-based category boost
            intent = self._quick_intent(message)
            category_map = {
                "search": ["knowledge_search", "doc_search", "web_search", "agent_memory_search"],
                "generate": ["doc_summarize", "doc_keywords", "doc_proofread", "doc_outline"],
                "manage": ["connect_mcp", "disconnect_mcp", "list_mcp_tools"],
                "code": ["read_file", "write_file", "run_command", "search_text"],
            }
            if name in category_map.get(intent, []):
                score += 2
                rules_hit.append(f"intent:{intent}")

            # Rule 4: context-based filtering (channel, gateway, etc.)
            if context:
                if name == "web_search" and not context.get("web_search_enabled"):
                    score -= 100  # effectively exclude
                    rules_hit.append("context:web_search_disabled")

            scored.append((tool_def, score))

        # Sort by score descending, take top N
        scored.sort(key=lambda x: x[1], reverse=True)
        candidates = [t for t, s in scored[:self.max_candidates] if s >= 0]

        # Fallback: if all filtered out, return all tools
        if not candidates:
            return ToolFilterResult(
                candidates=tools,
                total_before=len(tools),
                total_after=len(tools),
                rules_hit=rules_hit,
                reason="all_filtered_out",
            )

        return ToolFilterResult(
            candidates=candidates,
            total_before=len(tools),
            total_after=len(candidates),
            rules_hit=rules_hit,
            reason="filtered",
        )

    # ── helpers ──

    @staticmethod
    def _extract_keywords(message: str) -> List[str]:
        """Extract Chinese/English keywords from message."""
        keywords = []
        msg = message.lower()
        kw_map = {
            "搜索": "search", "查询": "search", "找": "search",
            "摘要": "summarize", "总结": "summarize", "概括": "summarize",
            "关键词": "keywords", "实体": "entity",
            "纠错": "proofread", "错别字": "proofread", "润色": "proofread",
            "文档": "document", "制度": "policy", "合同": "contract",
            "接口": "api", "API": "api", "字段": "field",
            "之前": "memory", "刚才": "memory", "上次": "memory", "历史": "memory",
            "代码": "code", "运行": "run", "文件": "file",
            "联网": "web", "最新": "web", "搜索": "web",
        }
        for cn, en in kw_map.items():
            if cn.lower() in msg or en.lower() in msg:
                keywords.append(en)
        return list(dict.fromkeys(keywords))

    @staticmethod
    def _extract_entities(message: str) -> List[str]:
        """Extract code-like entities (reuse logic from R-RAG11)."""
        pattern = re.compile(
            r"\b(?:[A-Z]{1,12}(?:-[A-Z]{0,8})?-\d{3,4}(?:-\d{3})?|"
            r"[A-Z]{2,}\d+(?:-\d+)?|"
            r"[A-Z_]{4,})"
        )
        return pattern.findall(message)

    @staticmethod
    def _quick_intent(message: str) -> str:
        """Fast intent classification for tool routing."""
        msg = message.lower()
        if any(w in msg for w in ("搜索", "搜", "查", "找", "query", "search", "检索")):
            return "search"
        if any(w in msg for w in ("生成", "创建", "写", "摘要", "总结", "generate", "create")):
            return "generate"
        if any(w in msg for w in ("运行", "执行", "代码", "run", "code", "test")):
            return "code"
        if any(w in msg for w in ("连接", "断开", "mcp", "connect")):
            return "manage"
        return "search"  # default
```

### 3.3 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/tool_router.py` | **新增** | `ToolRouter` 类 + `ToolFilterResult` |
| `agents/base.py` | **修改** | `_call_llm_with_tools()` 中调用 `tool_router.filter_candidates()`（需先从 `messages` 中提取用户 query） |
| `mcp/tool_manager.py` | **修改** | 利用已有 `Tool.tags` 字段，确保工具注册时填充 tags 以提升预过滤精度 |
| `tests/test_tool_router.py` | **新增** | 单元测试：低于阈值不触发、关键词匹配、实体匹配、空候选降级 |

### 3.4 测试策略

| 测试场景 | 输入 | 期望输出 |
|---|---|---|
| 低于阈值不触发 | 2 个工具 | 返回原始 2 个工具 |
| 关键词匹配过滤 | 15 个工具, message="帮我搜索文档" | 候选包含 `knowledge_search`, `doc_search` |
| 实体匹配过滤 | 15 个工具, message="ZD-2024-003" | 候选优先检索类工具 |
| 空候选降级 | 15 个工具, message="hello" | 返回全部 15 个工具（`reason="all_filtered_out"`） |
| 联网搜索禁用 | `web_search_enabled=False` | `web_search` 不在候选中 |
| 全量 tags 为空 | 15 个工具, 所有 tags=[] | 降级到 intent 分类 + description 匹配，不崩溃 |
| 混合中英文 | message="run the code 测试" | 候选包含 code 类 + search 类工具 |

---

## 4. Phase 2：R-TRS02 工具调用超时重试

### 4.1 架构变更

```text
当前:  handler() → TimeoutError → _fallback_result() → breaker.record_failure()
目标:  handler() → TimeoutError → 退避重试(max_retries次) → 仍失败 → _fallback_result() → breaker
```

### 4.2 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/tool_manager.py` | **修改** | `Tool` 数据类增加 `max_retries: int = 0` |
| `mcp/tool_manager.py` | **修改** | `MCPToolManager.call()` 增加重试循环 |
| `mcp/tool_manager.py` | **新增** | `_is_retryable_error(exc) → bool` 静态方法 |
| `mcp/tool_manager.py` | **新增** | `_retry_delay(attempt) → float` 退避计算 |
| `tests/test_tool_retry.py` | **新增** | 单元测试 |

### 4.3 关键代码改造

`MCPToolManager.call()` 中 `asyncio.wait_for` 附近（约 L1020-L1055），将当前直接 catch 改为重试循环：

```python
# 当前代码（简化）
try:
    data = await asyncio.wait_for(tool.handler(params, merged_context), timeout=tool.timeout_s)
except asyncio.TimeoutError:
    tool.stats.failed += 1
    tool.breaker.record_failure()
    result = await self._fallback_result(tool, params, merged_context, "执行超时")
```

改为：

```python
# 目标代码（简化）
last_error = None
for attempt in range(tool.max_retries + 1):
    try:
        data = await asyncio.wait_for(
            tool.handler(params, merged_context),
            timeout=tool.timeout_s,
        )
        break  # 成功
    except Exception as exc:
        last_error = exc
        # _is_retryable_error 按异常消息模式匹配（不硬编码 httpx/aiohttp 具体类型）：
        #   - asyncio.TimeoutError → 可重试
        #   - RuntimeError 且消息含 "timeout" 或 "connection" → 可重试
        #   - ValueError / PermissionError → 不可重试，直接抛出
        if attempt < tool.max_retries and self._is_retryable_error(exc):
            delay = self._retry_delay(attempt)
            logger.warning(
                "工具重试: %s attempt=%d/%d delay=%.1fs",
                name, attempt + 1, tool.max_retries + 1, delay,
            )
            await asyncio.sleep(delay)
            continue
        raise  # 重试耗尽，进入现有异常处理链路
```

### 4.4 检索工具默认配置

> `max_retries` 在 `Tool` 数据类中默认值为 0（向后兼容）。检索类工具需在注册时显式覆盖。
> `register()` 接收 `Tool` 对象而非 kwargs，使用时需构造 `Tool` 实例后注册。

```python
# 在 MCPToolManager 注册工具处逐一设置
self.register(Tool(
    name="knowledge_search",
    handler=...,
    schema=...,
    category="search",
    max_retries=1,      # 检索工具允许重试 1 次
    timeout_s=30.0,
))

self.register(Tool(
    name="doc_search",
    handler=...,
    schema=...,
    category="search",
    max_retries=1,
    timeout_s=30.0,
))

self.register(Tool(
    name="connect_mcp",
    handler=...,
    schema=...,
    category="mcp_management",
    max_retries=0,      # 有副作用的工具不重试（也是默认值）
    timeout_s=15.0,
))
```

---

## 5. Phase 3：R-TRS03 工具参数缺失追问补全

### 5.1 架构变更

```text
当前流程：
  LLM 选工具 → _validate_params() → ValueError
    → ReAct 循环收到失败 observation → LLM 胡乱处理

目标流程：
  LLM 选工具 → _validate_params_soft() → 缺参数
    → 返回 ToolResult(error="missing_params", clarification=...)
    → ReAct 循环检测 → 中断循环 → OrchestratorResult.clarification ≠ None
    → 前端展示追问 → 用户补充 → 新请求携带 clarification_response
    → Agent 提取补充参数 → 继续执行
```

### 5.2 新增文件：`mcp/param_clarifier.py`

核心类设计：

```python
# mcp/param_clarifier.py — 工具参数追问生成器（R-TRS03）

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class ParamClarification:
    tool_name: str
    missing_params: List[str]
    question: str
    param_schema: Dict[str, Any] = field(default_factory=dict)


# 预设追问模板
_PARAM_QUESTION_TEMPLATES: Dict[str, Dict[str, str]] = {
    "knowledge_search": {
        "query": "请问您要搜索什么内容？",
        "top_k": "请问需要返回多少条结果？（默认 5 条）",
    },
    "doc_search": {
        "query": "请问您要在文档中搜索什么内容？",
        "doc_id": "请问要搜索哪个文档？请提供文档编号或名称。",
    },
    "web_search": {
        "query": "请问您想在网上搜索什么？",
    },
    "doc_summarize": {
        "doc_id": "请问需要为哪个文档生成摘要？",
    },
    "doc_proofread": {
        "doc_id": "请问需要审校哪个文档？",
    },
}


def generate_param_question(
    tool_name: str,
    missing_params: List[str],
    schema: Dict[str, Any],
) -> str:
    """Generate a natural-language question asking the user for missing tool parameters.

    Uses preset templates when available; falls back to schema descriptions.
    """
    questions = []
    templates = _PARAM_QUESTION_TEMPLATES.get(tool_name, {})
    properties = schema.get("properties", {})

    for param in missing_params:
        if param in templates:
            questions.append(templates[param])
        else:
            prop = properties.get(param, {})
            desc = prop.get("description", param)
            questions.append(f"请提供 {desc}")

    if not questions:
        return (
            f"调用 {tool_name} 需要补充一些信息，"
            f"请问您能再详细描述一下需求吗？"
        )

    return " ".join(questions)
```

### 5.3 `_validate_params()` 重构

将硬校验（`raise ValueError`）改为可选的软校验模式：

```python
# mcp/tool_manager.py 中新增

@dataclass
class ParamValidationResult:
    valid: bool
    missing: List[str] = field(default_factory=list)
    type_errors: List[str] = field(default_factory=list)
    extra_params: List[str] = field(default_factory=list)


def _validate_params_soft(
    self, tool: Tool, params: Dict[str, Any]
) -> ParamValidationResult:
    """Soft validation that returns structured result instead of raising."""
    schema = tool.schema
    required = schema.get("required", [])
    properties = schema.get("properties", {})
    allow_extra = bool(schema.get("additionalProperties", False))

    missing = [f for f in required if f not in params]
    type_errors = []
    extra_params = []

    if not allow_extra and "properties" in schema:
        extra_params = sorted(set(params) - set(properties))

    for key, value in params.items():
        if key in properties:
            expected_type = properties[key].get("type")
            if expected_type and expected_type in self._TYPE_MAP:
                if not isinstance(value, self._TYPE_MAP[expected_type]):
                    type_errors.append(
                        f"{key}: 期望 {expected_type}，实际 {type(value).__name__}"
                    )

    return ParamValidationResult(
        valid=(not missing and not type_errors and not extra_params),
        missing=missing,
        type_errors=type_errors,
        extra_params=extra_params,
    )
```

### 5.4 ReAct 循环中处理 missing_params

在 `BaseAgent._handle_react()` 工具调用结果处理处增加检测。
当前 ReAct 循环用局部变量 + `messages` 列表管理状态（不存在独立的 `ReActState` 对象），
检测到 `missing_params` 时通过以下方式中断循环：

```python
# 在工具 observation 处理中（约 L1483+）
if getattr(result, 'error', '') == "missing_params":
    clarification_q = (result.data or {}).get("clarification_question", "")
    missing = (result.data or {}).get("missing_params", [])

    # 设置 needs_follow_up=False 中断循环
    needs_follow_up = False

    # 通过 OrchestratorResult 返回追问（不是 AgentResponse）
    # 在 Orchestrator._execute() 中从 ReAct 循环返回值提取并设置 clarification
    _pending_clarification = ClarificationNeed(
        needed=True,
        reason=f"工具 {tc['name']} 缺少参数: {', '.join(missing)}",
        questions=[clarification_q],
        missing_slots=missing,
    )
    break  # 中断当前 ReAct 循环
```

> **关键纠正**：`clarification` 字段属于 `OrchestratorResult`（`agents/base.py:203`），
> 而非 `AgentResponse`。AgentResponse 不携带 clarification。
> ReAct 循环中检测到的追问需通过 Orchestrator 层传递到 `OrchestratorResult.clarification`。

### 5.5 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/param_clarifier.py` | **新增** | `generate_param_question()` + 预设模板 |
| `mcp/tool_manager.py` | **修改** | 新增 `_validate_params_soft()`；`call()` 中在 `TOOL_PARAM_CLARIFY_ENABLED=1` 时使用软校验 |
| `agents/base.py` | **修改** | (a) `Request` 数据类新增 `clarification_response: Optional[Dict[str, Any]] = None`；(b) ReAct 循环中检测 `missing_params` error 并注入 `ClarificationNeed` |
| `api/main.py` | **修改** | `ChatResponse` 中 `need_clarification` 来源增加工具参数追问路径；请求入口从 `Request.clarification_response` 提取补充参数 |
| `tests/test_param_clarifier.py` | **新增** | 追问模板生成测试 |
| `tests/test_tool_validation.py` | **新增** | 软校验 vs 硬校验行为测试 |

---

## 6. 环境变量汇总

| 变量 | 默认值 | 所属需求 | 说明 |
|---|---|---|---|
| `TOOL_PREFILTER_ENABLED` | `1` | R-TRS01 | 是否启用工具预过滤 |
| `TOOL_PREFILTER_THRESHOLD` | `3` | R-TRS01 | 工具数量超过此值触发预过滤 |
| `TOOL_PREFILTER_MAX_CANDIDATES` | `5` | R-TRS01 | 预过滤后最多保留候选数 |
| `TOOL_PARAM_CLARIFY_ENABLED` | `1` | R-TRS03 | 是否启用参数追问 |
| `MAX_TOOL_RESULT_CHARS` | `8000` | R-RAG09 | 工具结果溢出阈值（已有） |
| `TOOL_RESULT_PREVIEW_CHARS` | `2000` | R-RAG09 | 结果预览长度（已有） |
| `MAX_RAG_CONTEXT_TOKENS` | `2048` | R-RAG09 | RAG 上下文 token 预算（已有） |
| `MAX_CHUNK_CHARS` | `600` | R-RAG09 | 单 chunk 最大字符数（已有） |
| `TOOL_RESULT_PERSIST_ENABLED` | `0` | R-RAG09 | 工具结果落盘开关（已有，默认关闭） |
| `TOOL_RESULT_BUDGET_BYTES` | `32000` | R-RAG09 | 工具结果总字节预算，超限触发批量持久化（已有） |
| `MCP_MAX_RESULT_BYTES` | `1048576` | R-RAG09 | MCP 工具单次返回最大字节数（已有） |

---

## 7. 向后兼容性

| 变更 | 默认行为 | 开启后行为 |
|---|---|---|
| R-TRS01 预过滤 | `TOOL_PREFILTER_THRESHOLD=3` 时若工具 ≤ 3 不触发 | 工具 > 3 时自动预过滤 |
| R-TRS02 重试 | 不重试（`max_retries=0` 向后兼容） | 检索工具默认 max_retries=1 |
| R-TRS03 追问 | 硬校验抛异常（`TOOL_PARAM_CLARIFY_ENABLED=1` 时启用软校验） | 软校验 + 追问 |

---

## 8. 实施依赖图

```text
R-TRS01 ──→ 无前置依赖，可独立实施
R-TRS02 ──→ 无前置依赖，可独立实施
R-TRS03 ──→ 依赖 R-RF06（ClarificationNeed 数据结构已存在）
          ──→ 依赖 R-TP02（ReAct 循环控制点已就绪）
```
