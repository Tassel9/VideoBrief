# DocFlow 工具异常结构化反馈 — 实施方案

日期：2026-06-27

> 2026-07-28 同步：旧 Hooks 层已迁移为 AgentHarness Middleware；当前结构化错误码为 `MIDDLEWARE_BLOCKED`，相应回归名为 `test_pre_execution_pipeline_middleware_block_has_structured_error`。

> 文档定位：工具异常结构化反馈（R-TRE01~R-TRE05）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `../requirements/TOOL_ERROR_FEEDBACK_REQUIREMENT.md`。
> 前置依赖：R-TRS01/02/03（工具健壮性）已落地；R-STC01（统一执行前 Pipeline）已落地。
> 实施状态：✅ R-TRE 核心链路已完成（2026-06-27）：结构化失败分支、Pipeline 阻断、ReAct 自动恢复、指标/日志和真实测试矩阵均已补强，相关回归 67 passed / 0 failures；`knowledge_search` 链式 fallback、`write_document` 草稿 fallback 和 Grafana dashboard 查询仍作为后续边界。

---

## 1. 实施总览

```text
Phase 1（P0，0.5d）: R-TRE01 — 定义结构化异常模型
  ├─ 1.1 新增 mcp/structured_error.py（StructuredToolError + 枚举 + 序列化）
  ├─ 1.2 ToolResult 新增 structured_error 字段（向后兼容）
  └─ 1.3 单元测试 + 序列化/反序列化测试

Phase 2（P0，1d）: R-TRE02 — Pipeline 输出结构化错误
  ├─ 2.1 PreExecDecision 新增 structured_error 字段
  ├─ 2.2 PreExecutionPipeline 四层拒绝时填充 structured_error
  ├─ 2.3 MCPToolManager.call() 中 Pipeline 拒绝路径适配
  └─ 2.4 集成测试：各阻断场景下验证 structured_error 正确性

Phase 3（P1，1d）: R-TRE04 — Fallback 覆盖率提升
  ├─ 3.1 doc_search 注册 fallback
  ├─ 3.2 knowledge_search 注册 fallback（内部链式调用 doc_search）
  ├─ 3.3 write_document 注册 fallback（写入草稿目录）
  └─ 3.4 各 fallback 单元测试

Phase 4（P1，1.5d）: R-TRE03 — ReAct 消费结构化错误 + 自动恢复
  ├─ 4.1 _handle_react() 新增 _auto_recover_from_tool_error()（每步开始时重置 `_auto_recover_used` 标记）
  ├─ 4.2 自动重试逻辑（retry 动作）
  ├─ 4.3 自动切换备用工具逻辑（switch_tool 动作，依赖 Phase 3 的 fallback）
  ├─ 4.4 format_tool_observation() 支持 structured_error → 结构化文本
  └─ 4.5 集成测试：ReAct 循环中各种错误场景的恢复行为

Phase 5（P2，0.5d）: R-TRE05 — 错误可观测性
  ├─ 5.1 Prometheus Counter 指标暴露
  └─ 5.2 统一日志格式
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

### 2.1 当前状态（2026-06-27，已实施）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P0) | R-TRE01 | 定义结构化异常模型 | 🟢 已完成 |
| Phase 2 (P0) | R-TRE02 | Pipeline 输出结构化错误 | 🟢 已完成 |
| Phase 3 (P1) | R-TRE04 | Fallback 覆盖率提升 | 🟡 核心完成：fallback 失败结构化已补；`knowledge_search` / `write_document` 业务 fallback 待补 |
| Phase 4 (P1) | R-TRE03 | ReAct 消费结构化错误 + 自动恢复 | 🟢 已完成 |
| Phase 5 (P2) | R-TRE05 | 错误可观测性 | 🟡 核心完成：metrics/log 已补；Grafana dashboard 查询待补 |

---

### 2.2 测试闭环与验收门禁

本轮参考 `ai-api-test-skill` 的可执行测试闭环，但不引入其接口自动化模板、抓包、Java Controller 或 SQLite URL 索引。DocFlow 侧只吸收三条工程规则：

1. 每个 R-TRE 需求必须对应真实 pytest selector，而不是只写计划文件名。
2. 失败后先看最后一个 pytest 中断报错，分类为实现缺口、测试期望不准或环境问题，再做最小补丁。
3. 交付时必须记录执行命令、通过统计和未覆盖边界。

当前真实 selector：

```bash
python -m pytest tests/test_tool_error_feedback.py tests/test_structured_error.py tests/test_tool_result_store.py tests/test_hook_and_permission_alignment.py tests/test_react_executor.py tests/test_react_loop.py -q
```

覆盖矩阵：

| 需求 | 真实测试入口 | 关键断言 |
|---|---|---|
| R-TRE01 | `tests/test_structured_error.py` | 工厂方法、`to_observation()`、`to_log()`、旧 `ToolResult` 兼容 |
| R-TRE02 | `tests/test_tool_error_feedback.py::test_pre_execution_pipeline_policy_denial_has_structured_error` / `::test_pre_execution_pipeline_middleware_block_has_structured_error` | Pipeline policy/middleware 阻断返回 `structured_error` |
| R-TRE03 | `tests/test_tool_error_feedback.py::test_auto_recover_*` / `::test_react_loop_auto_recover_records_recovery_action` | retry、switch_tool、开关关闭、每步只恢复一次；主 ReAct loop 写入 `ToolTrace.recovery_action` |
| R-TRE04 | `tests/test_tool_error_feedback.py::test_fallback_*` | fallback 不可用/崩溃时返回 `StructuredToolError`，并注入 `_tool_manager` |
| R-TRE05 | `tests/test_tool_error_feedback.py::test_structured_error_metric_and_log_are_emitted` | `docflow_tool_errors_total` labels 和 `tool.error` 日志格式 |
| Formatter 兼容 | `tests/test_tool_error_feedback.py::test_format_tool_observation_*` / `tests/test_tool_result_store.py` | 新结构化 observation 优先；旧 `[工具调用失败]` 仍可用；大结果持久化不回归 |

---

## 3. Phase 1（P0）：R-TRE01 — 定义结构化异常模型

### 3.1 新增文件

| 文件 | 说明 |
|---|---|
| `mcp/structured_error.py` | 核心数据类 + 枚举 + 序列化方法 |

### 3.2 数据结构设计

```python
# mcp/structured_error.py

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ErrorPhase(str, Enum):
    PRE_EXECUTION = "pre_execution"
    EXECUTION = "execution"
    POST_EXECUTION = "post_execution"


class SuggestedAction(str, Enum):
    RETRY = "retry"
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    SWITCH_TOOL = "switch_tool"
    ASK_USER = "ask_user"
    ABORT = "abort"
    PROCEED_WITHOUT_TOOL = "proceed_without_tool"
    REDUCE_SCOPE = "reduce_scope"


@dataclass
class StructuredToolError:
    phase: ErrorPhase
    error_type: str               # 如 "timeout", "permission_denied", "empty_result"
    error_code: str               # 如 "TOOL_TIMEOUT", "TOOL_PERMISSION_DENIED"
    retryable: bool
    suggested_action: SuggestedAction
    retry_attempted: int = 0
    retry_exhausted: bool = False
    detail: str = ""
    fallback_tools: List[str] = field(default_factory=list)
    context: Dict[str, Any] = field(default_factory=dict)

    def to_observation(self) -> str:
        """生成给 LLM 的结构化 observation 文本（硬限制 ≤500 字符）。"""
        parts = [
            f"[工具状态: 失败]",
            f"错误类型: {self.error_type}",
            f"错误码: {self.error_code}",
        ]
        if self.retryable:
            parts.append(f"可重试: 是（已尝试 {self.retry_attempted} 次{'，已耗尽' if self.retry_exhausted else ''}）")
        else:
            parts.append("可重试: 否")
        parts.append(f"建议动作: {self.suggested_action.value}")
        if self.fallback_tools:
            parts.append(f"可用备用工具: {', '.join(self.fallback_tools)}")
        if self.detail:
            detail_short = self.detail[:200] + "..." if len(self.detail) > 200 else self.detail
            parts.append(f"详情: {detail_short}")
        result = "\n".join(parts)
        # 硬截断保证 ≤500 字符
        if len(result) > 500:
            result = result[:497] + "..."
        return result

    def to_log(self) -> str:
        """生成结构化的日志行。"""
        return (
            f"tool.error "
            f"phase={self.phase.value} "
            f"error_type={self.error_type} "
            f"error_code={self.error_code} "
            f"retryable={self.retryable} "
            f"retry_attempted={self.retry_attempted} "
            f"suggested_action={self.suggested_action.value} "
            f"detail=\"{self.detail}\""
        )

    # ── 工厂方法：按阶段创建 ──────────────────────────────

    @classmethod
    def pre_exec(cls, error_type: str, error_code: str, suggested_action: SuggestedAction,
                 detail: str = "", **kwargs) -> "StructuredToolError":
        return cls(
            phase=ErrorPhase.PRE_EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=False,
            suggested_action=suggested_action,
            detail=detail,
            **kwargs,
        )

    @classmethod
    def exec_error(cls, error_type: str, error_code: str, retryable: bool,
                   suggested_action: SuggestedAction, retry_attempted: int = 0,
                   retry_exhausted: bool = False, detail: str = "", **kwargs) -> "StructuredToolError":
        return cls(
            phase=ErrorPhase.EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=retryable,
            suggested_action=suggested_action,
            retry_attempted=retry_attempted,
            retry_exhausted=retry_exhausted,
            detail=detail,
            **kwargs,
        )

    @classmethod
    def post_exec(cls, error_type: str, error_code: str, suggested_action: SuggestedAction,
                  detail: str = "", **kwargs) -> "StructuredToolError":
        return cls(
            phase=ErrorPhase.POST_EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=False,
            suggested_action=suggested_action,
            detail=detail,
            **kwargs,
        )
```

### 3.3 改动文件

| 文件 | 改动 | 行数 |
|---|---|---|
| `mcp/structured_error.py` | **新增** — 完整数据模型 | ~100 |
| `mcp/tool_manager.py` | `ToolResult` 新增 `structured_error: Optional[StructuredToolError] = None` | +1 |
| `tests/test_structured_error.py` | **新增** — 单元测试 | ~80 |

### 3.4 测试策略

```text
单元测试（test_structured_error.py + test_tool_error_feedback.py）：
  □ test_pre_exec_factory — 工厂方法创建 PreExecutionError
  □ test_exec_factory — 工厂方法创建 ExecutionError
  □ test_post_exec_factory — 工厂方法创建 PostExecutionError
  □ test_to_observation_length — to_observation() 输出 ≤ 500 字符
  □ test_to_observation_contains_key_fields — 包含 error_type, error_code, suggested_action
  □ test_to_log_format — to_log() 输出符合 key=value 格式
  □ test_backward_compat — ToolResult(success=False, error="...") structured_error=None 序列化正常
  □ test_format_tool_observation_prefers_structured_error — formatter 优先消费 structured_error
  □ test_format_tool_observation_keeps_legacy_error_fallback — structured_error=None 时保持旧文本
```

---

## 4. Phase 2（P0）：R-TRE02 — Pipeline 输出结构化错误

### 4.1 改动文件

| 文件 | 改动 | 行数 |
|---|---|---|
| `agents/pre_execution_pipeline.py` | `PreExecDecision` 新增 `structured_error` 字段；四层拒绝时填充 | ~40 |
| `mcp/tool_manager.py` | `call()` 中 Pipeline 拒绝路径：从 `decision.structured_error` 提取 | ~15 |
| `tests/test_tool_error_feedback.py` | **新增** — Pipeline policy/hook 阻断结构化回归 | ~35 |

### 4.2 关键变更

**pre_execution_pipeline.py** — 四层拒绝时填充 `structured_error`：

```python
# Guardrails 层
decision = PreExecDecision(
    allowed=False,
    reason=f"护栏触发 [{guardrail.name}]: {result.reason}",
    pipeline_layer="guardrails",
    policy_decision="denied",
    structured_error=StructuredToolError.pre_exec(
        error_type="policy_blocked",
        error_code="GUARDRAIL_TRIGGERED",
        suggested_action=SuggestedAction.ABORT,
        detail=f"guardrail={guardrail.name} reason={result.reason}",
    ),
)

# Policy 层
structured_error=StructuredToolError.pre_exec(
    error_type="policy_blocked",
    error_code="POLICY_DENIED",
    suggested_action=SuggestedAction.ABORT,
    detail=policy_decision.reason,
)

# Permission 层（审批待处理）
structured_error=StructuredToolError.pre_exec(
    error_type="approval_pending",
    error_code="TOOL_APPROVAL_PENDING",
    suggested_action=SuggestedAction.ASK_USER,
    detail=f"approval_id={approval_id}",
)

# Permission 层（权限拒绝）
structured_error=StructuredToolError.pre_exec(
    error_type="permission_denied",
    error_code="TOOL_PERMISSION_DENIED",
    suggested_action=SuggestedAction.ABORT,
    detail=result.denied_reason,
)

# Middleware 层
structured_error=StructuredToolError.pre_exec(
    error_type="policy_blocked",
    error_code="MIDDLEWARE_BLOCKED",
    suggested_action=SuggestedAction.ABORT,
    detail=str(getattr(hook_result, 'denied_reason', 'blocked by hook')),
)
```

**tool_manager.py** — `call()` 中消费 `decision.structured_error`：

```python
if not decision.allowed:
    result = ToolResult(
        success=False,
        data={...},
        tool_name=name,
        error=decision.reason,
        structured_error=decision.structured_error,  # ← 新增
    )
    ...
    return result
```

### 4.3 测试策略

```text
集成测试（test_tool_error_feedback.py）：
  □ test_pre_execution_pipeline_policy_denial_has_structured_error — 策略拒绝时 structured_error 不为 None
  □ test_pre_execution_pipeline_middleware_block_has_structured_error — Middleware 阻断时 structured_error 不为 None
  □ test_call_timeout_returns_structured_error — call() 执行超时时携带 TOOL_TIMEOUT
  □ 后续补齐：Guardrails、Permission denied、Approval pending 三条专门 selector（当前由实现路径覆盖，尚缺独立命名测试）
```

---

## 5. Phase 3（P1）：R-TRE04 — Fallback 覆盖率提升

### 5.1 改动文件

| 文件 | 改动 | 行数 |
|---|---|---|
| `mcp/tool_manager.py` | `_fallback_result()` 注入 `_tool_manager`；fallback 不可用/崩溃时返回 `StructuredToolError` | ~35 |
| `mcp/document_skills.py` | `doc_search` 已有 success=True 空结果 fallback | 已存在 |
| `mcp/knowledge_base.py` | `knowledge_search` 链式 fallback 待后续补齐 | 0 |
| `tests/test_tool_error_feedback.py` | **新增** — fallback 不可用/崩溃结构化回归 | ~35 |

### 5.2 Fallback 设计

**doc_search fallback**：

```python
async def _doc_search_fallback(params, context, error):
    """doc_search 降级：返回空结果（success=True，不填充 structured_error）。
    
    设计理由（原则③）：空结果是正常业务状态，不是异常。
    LLM 收到 {"results": []} 后应理解为"检索完成但无匹配"，而非"工具坏了"。
    """
    return ToolResult(
        success=True,
        data={
            "results": [],
            "message": f"文档检索暂时不可用（{error}），请尝试缩小查询范围或指定具体文档。",
        },
        tool_name="doc_search",
        error=error,
        # 注意：success=True 时不填充 structured_error
    )
```

**knowledge_search fallback**（真正的链式降级）：

```python
async def _knowledge_search_fallback(params, context, error):
    """knowledge_search 降级：内部链式调用 doc_search，返回其实际结果。
    
    设计理由：Fallback handler 应该**实际执行**备用逻辑，
    而非仅返回"建议切换"的 error 让上层再处理一次。
    """
    # 从 context 中获取 ToolContext 引用
    tool_context = (context or {}).get("_tool_context")
    if tool_context is None:
        return ToolResult(
            success=False, data=None, tool_name="knowledge_search",
            error=f"知识库检索失败且无法降级: {error}",
            structured_error=StructuredToolError.pre_exec(
                error_type="prerequisite_unmet",
                error_code="TOOL_FALLBACK_CONTEXT_MISSING",
                suggested_action=SuggestedAction.ASK_USER,
                detail="无法访问工具上下文，降级链路不可用",
            ),
        )
    # 尝试 doc_search 作为备用
    # 注意：fallback handler 通过 context 中的 _tool_manager 引用查找已注册工具，
    # 避免循环导入。MCPToolManager._fallback_result() 调用前负责注入此引用。
    try:
        tool_mgr = (context or {}).get("_tool_manager")
        if tool_mgr is None:
            raise ValueError("无法访问工具管理器，降级不可用")
        # 注：当前通过 _tools 私有属性访问；后续应提供 get_tool() 公开方法
        doc_search_tool = tool_mgr._tools.get("doc_search")
        if doc_search_tool is None:
            raise ValueError("doc_search 工具未注册，无法降级")
        doc_result = await doc_search_tool.handler(params, context)
        return ToolResult(
            success=True,
            data=doc_result if not isinstance(doc_result, ToolResult) else doc_result.data,
            tool_name="knowledge_search",
            error=f"已降级为 doc_search（原错误: {error}）",
        )
    except Exception as ex:
        return ToolResult(
            success=False, data=None, tool_name="knowledge_search",
            error=f"知识库检索失败且 doc_search 降级也失败: {error}; {ex}",
            structured_error=StructuredToolError.post_exec(
                error_type="empty_result",
                error_code="TOOL_DEGRADED_FAILED",
                suggested_action=SuggestedAction.ASK_USER,
                detail=f"knowledge_search and doc_search fallback both failed: {ex}",
            ),
        )
```

**write_document fallback**：

```python
import os
import uuid
from pathlib import Path

async def _write_document_fallback(params, context, error):
    """write_document 降级：写入本地草稿目录。"""
    draft_dir = os.getenv("DOCFLOW_DRAFT_DIR", "data/drafts")
    try:
        filename = params.get("filename", f"draft_{uuid.uuid4().hex[:8]}.md")
        draft_path = Path(draft_dir) / filename
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text(params.get("content", ""), encoding="utf-8")
        return ToolResult(
            success=True,
            data={"draft_path": str(draft_path), "message": f"文档已保存为草稿: {draft_path}"},
            tool_name="write_document",
            error=error,
            # 注意：success=True 时不填充 structured_error（原则③）
        )
    except Exception as ex:
        return ToolResult(
            success=False, data=None, tool_name="write_document",
            error=f"{error}; draft fallback also failed: {ex}",
            structured_error=StructuredToolError.post_exec(
                error_type="empty_result",
                error_code="TOOL_DEGRADED_FAILED",
                suggested_action=SuggestedAction.ASK_USER,
                detail=f"write_document and its draft fallback both failed",
            ),
        )
```

### 5.3 测试策略

```text
单元测试（test_tool_error_feedback.py + 工具注册点现有测试）：
  □ test_fallback_missing_handler_returns_structured_error — 无 fallback handler 时返回 TOOL_FALLBACK_UNAVAILABLE
  □ test_fallback_exception_returns_structured_error_and_injects_manager — fallback 崩溃时返回 TOOL_DEGRADED_FAILED，并注入 _tool_manager
  □ test_format_tool_observation_prefers_structured_error — fallback 失败进入 LLM observation 时保留结构化字段
  □ 后续补齐：doc_search / knowledge_search / write_document 的业务 fallback 端到端 selector
```

---

## 6. Phase 4（P1）：R-TRE03 — ReAct 消费结构化错误 + 自动恢复

### 6.1 改动文件

| 文件 | 改动 | 行数 |
|---|---|---|
| `agents/base.py` | `_handle_react()` 新增 `_maybe_auto_recover_tool_result()` 并接入三个工具结果处理点 | ~110 |
| `core/tool_result_store.py` | `format_tool_observation()` 支持 `structured_error` → 结构化文本 | ~30 |
| `agents/react_executor.py` | `ToolTrace` 新增 `recovery_action` 字段 | +3 |
| `tests/test_tool_error_feedback.py` | **新增** — 自动 retry/switch、开关、防循环、主 ReAct loop trace 回归 | ~100 |

### 6.2 关键变更

**`_auto_recover_from_tool_error()` 逻辑**：

```python
import os

async def _auto_recover_from_tool_error(
    self,
    tool_name: str,
    params: Dict[str, Any],
    structured_error: StructuredToolError,
    req: Request,
    step_index: int,
    available_tools: List[str],
) -> Optional[ToolResult]:
    """根据 structured_error.suggested_action 尝试自动恢复。
    
    注意：retry_attempted 字段记录的是 MCPToolManager 内部重试次数（R-TRS02），
    每次新调用都会重置。本方法使用 agent 实例级 _auto_recover_used 标记，
    确保每个 ReAct 步骤中最多执行一次自动恢复（无论链式失败多少次）。
    
    Returns:
        ToolResult — 恢复成功时返回新结果
        None — 无法自动恢复，应由 LLM 决策
    """
    if not os.getenv("TOOL_AUTO_RECOVER_ENABLED", "1").lower() in ("1", "true", "yes"):
        return None

    # 每个 ReAct 步骤最多一次自动恢复（agent 实例级标记，在 _handle_react 每步开始时重置）
    if getattr(self, '_auto_recover_used', False):
        logger.info(
            "tool.auto_recover.skipped tool=%s reason=already_recovered_this_step",
            tool_name,
        )
        return None
    self._auto_recover_used = True

    # step_index 保留用于日志和 trace，当前不参与决策逻辑
    _ = step_index

    action = structured_error.suggested_action
    
    if action == SuggestedAction.RETRY and structured_error.retryable:
        logger.info(
            "tool.auto_recover.retry tool=%s",
            tool_name,
        )
        result = await self._tool_manager.call(
            tool_name, params,
            context=self._tool_context_for_request(req, available_tools=available_tools),
            request=req,
        )
        return result
    
    if action == SuggestedAction.SWITCH_TOOL and structured_error.fallback_tools:
        fallback_tool = structured_error.fallback_tools[0]
        logger.info(
            "tool.auto_recover.switch original=%s fallback=%s",
            tool_name, fallback_tool,
        )
        result = await self._tool_manager.call(
            fallback_tool, params,
            context=self._tool_context_for_request(req, available_tools=available_tools),
            request=req,
        )
        return result
    
    return None
```

**`format_tool_observation()` 增强**：

```python
def format_tool_observation(result, *, tool_name, tool_call_id, request_context):
    if not getattr(result, "success", False):
        structured = getattr(result, "structured_error", None)
        if structured is not None:
            # 结构化路径
            content = structured.to_observation()
            return FormattedToolObservation(
                content=content,
                trace_data={
                    "success": False,
                    "error_type": structured.error_type,
                    "error_code": structured.error_code,
                    "retryable": structured.retryable,
                    "suggested_action": structured.suggested_action.value,
                    "tool_name": tool_name,
                },
            )
        # 回退：旧格式
        error = str(getattr(result, "error", "未知错误"))
        return FormattedToolObservation(
            content=f"[工具调用失败] {error}",
            trace_data={"success": False, "error": error, "tool_name": tool_name},
        )
    # ... 成功路径不变
```

### 6.3 测试策略

```text
集成测试（test_tool_error_feedback.py）：
  □ test_auto_recover_retry_calls_original_tool — retryable=true + retry → 自动重试原工具
  □ test_auto_recover_switch_tool_calls_first_fallback — switch_tool + fallback_tools → 自动调用第一个备用工具
  □ test_auto_recover_disabled_skips_tool_call — TOOL_AUTO_RECOVER_ENABLED=0 → 跳过自动恢复
  □ test_auto_recover_runs_once_per_step — 同一 ReAct 步骤中仅自动恢复一次（_auto_recover_used 标记防护）
  □ test_react_loop_auto_recover_records_recovery_action — 主 ReAct loop 自动恢复后记录 ToolTrace.recovery_action
  □ test_format_tool_observation_prefers_structured_error — 非自动恢复时给 LLM 的 observation 为结构化文本
  □ test_format_tool_observation_keeps_legacy_error_fallback — structured_error=None → 回退到 [工具调用失败] 文本
```

---

## 7. Phase 5（P2）：R-TRE05 — 错误可观测性

### 7.1 改动文件

| 文件 | 改动 | 行数 |
|---|---|---|
| `mcp/tool_manager.py` | Prometheus Counter 指标注册 + `_record_structured_tool_error()` 统一递增 | ~25 |
| `mcp/tool_manager.py` | 结构化错误路径日志改为 `structured_error.to_log()` 格式 | ~10 |
| `tests/test_tool_error_feedback.py` | 指标 labels 与日志格式回归测试 | ~25 |

### 7.2 关键变更

```python
# tool_manager.py 初始化
from prometheus_client import Counter

tool_errors_total = Counter(
    "docflow_tool_errors_total",
    "Total tool call errors by error_code and tool_name",
    ["error_code", "tool_name", "phase"],
)

# MCPToolManager._record_action_audit() 前置调用
_record_structured_tool_error(result.structured_error, result.tool_name)
```

---

## 8. 风险与缓解

| 风险 | 等级 | 缓解 |
|---|---|---|
| `structured_error` 字段向后兼容性 | 低 | `Optional` 类型，所有现有代码路径检查 `is not None` 后再使用 |
| 自动恢复引入无限循环 | 低 | agent 实例级 `_auto_recover_used` 标记确保每步最多一次恢复；每步开始时重置 |
| `to_observation()` 文本过长挤占 LLM context | 低 | 硬限制 500 字符，工厂类控制字段数量 |
| Fallback handler 引入新 bug | 中 | 每个 fallback 用 try/except 包裹 + 单元测试覆盖；失败时返回 standard ToolResult(success=False) |

---

## 9. 文件改动汇总

| 文件 | 改动类型 | 预计行数 |
|---|---|---|
| `mcp/structured_error.py` | 新增 | ~100 |
| `mcp/tool_manager.py` | 修改 | ~90 |
| `agents/pre_execution_pipeline.py` | 修改 | ~40 |
| `agents/base.py` | 修改 | ~80 |
| `core/tool_result_store.py` | 修改 | ~30 |
| `agents/react_executor.py` | 修改 | ~3 |
| `monitor/metrics.py` | 修改 | ~15 |
| `tests/test_structured_error.py` | 新增 | ~80 |
| `tests/test_tool_error_feedback.py` | 新增 | ~270 |
| `tests/test_pre_execution_pipeline_structured.py` | 暂不新增，当前覆盖并入 `test_tool_error_feedback.py` | 0 |
| `tests/test_react_error_recovery.py` | 暂不新增，当前覆盖并入 `test_tool_error_feedback.py` | 0 |
| `tests/test_tool_fallbacks.py` | 暂不新增，当前覆盖并入 `test_tool_error_feedback.py` | 0 |
| **总计** | | **~888** |

---

## 10. 与其他 Plan 的关系

| 本 Plan | 关联 Plan | 关系说明 |
|---|---|---|
| R-TRE01 结构化异常 | R-TRS02 超时重试 | 重试耗尽后填充 `StructuredToolError(retry_exhausted=True)` |
| R-TRE02 Pipeline 结构化 | R-STC01 统一 Pipeline | 在现有 Pipeline 四层基础上增加 structured_error 字段，不改变 Pipeline 架构 |
| R-TRE03 自动恢复 | R-TRS02 超时重试 | 互补：R-TRS02 在 `MCPToolManager.call()` 内重试；R-TRE03 在 ReAct 循环层自动恢复 |
| R-TRE04 Fallback | R-TRS02 降级 | R-TRS02 的 `_fallback_result()` 调用 `Tool.fallback`；本 Plan 提升 fallback 注册率 |
| R-TRE05 可观测性 | R-EH01/02 | 共用 Prometheus + 日志基础设施 |
