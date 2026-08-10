# DocFlow 敏感工具控制系统 — 实施方案

日期：2026-06-27

状态同步（2026-07-14）：本计划原有 `PermissionGate` / `ApprovalLifecycleManager` 仍保留用于存量排空；HITL 开关开启后，`/permissions/*` 与 `/approvals/*` 由兼容适配器映射到统一 durable Gate，决策只返回 `202` 并调度原 Run 恢复，不再孤立重放工具。兼容响应带弃用/日落/successor 头。动态 RiskEngine 叠加在静态 Guardrail 后，默认 `disabled`。

> 文档定位：把 `../requirements/SENSITIVE_TOOL_CONTROL_REQUIREMENT.md` 中 R-STC01~R-STC06 落到当前仓库的具体改动、顺序和测试。
> 关键原则：先统一执行入口（Pipeline），再建策略引擎，再做分级授权和参数约束，最后补审计和隔离。
> 前置依赖：`TOOL_PIPELINE_SIMPLIFICATION_PLAN.md` 的 R-SP05（统一执行前 Pipeline）是本方案的**前置合并项**——本方案 Phase 1 实际上就是把 R-SP05 扩展为完整的 PreExecutionPipeline。
> 历史兼容约束：默认关闭 HITL 时，`/permissions/*`、`/approvals/*`、原审批存储、`CircuitBreaker` 和参数校验行为保持不变；开启兼容适配器后，旧路径仅保持响应契约兼容，底层写入统一 HITL Store。

---

## 1. 实施总览

```text
Phase 1（P0，2d）: R-STC01 — 统一 PreExecutionPipeline
  ├─ 1.1 新建 agents/pre_execution_pipeline.py
  ├─ 1.2 接入 Guardrail 到 Pipeline 第1层
  ├─ 1.3 接入 is_tool_allowed / _requires_runtime_approval 逻辑到 Pipeline 第2/3层
  ├─ 1.4 重构 MCPToolManager.call() 和 BaseAgent._handle_react()
  └─ 1.5 单元测试 + 集成测试

Phase 2（P0，1.5d）: R-STC02 — 策略引擎 PolicyEngine
  ├─ 2.1 新建 agents/policy_engine.py
  ├─ 2.2 实现 ToolGrant 配置模型
  ├─ 2.3 接入 Pipeline 第2层
  └─ 2.4 _AGENT_TOOL_WHITELIST 渐进迁移

Phase 3（P1，1d）: R-STC03 — 风险分级→动作映射
  ├─ 3.1 定义 RiskAction 枚举
  ├─ 3.2 ToolManifest 扩展 risk_action 字段
  └─ 3.3 Pipeline 根据 RiskAction 分支处理

Phase 4（P2，1d）: R-STC04 — 参数级约束
  ├─ 4.1 定义 ParamConstraint 数据类
  ├─ 4.2 PolicyEngine 实现 apply_param_constraints()
  └─ 4.3 为高风险文件工具添加默认约束

Phase 5（P1，0.5d）: R-STC05 — 完整审计链路
  ├─ 5.1 ActionAuditLogger 扩展 record_full()
  └─ 5.2 Pipeline 拒绝时也记录审计

Phase 6（P2，0.5d）: R-STC06 — 高风险隔离（轻量）
  └─ 6.1 接口定义 + 文档化
```

---

## 2. 状态口径

| 状态 | 含义 |
|------|------|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

## 2.1 当前状态（2026-06-27）

| Phase | 编号 | 需求 | 状态 | 前置 |
|-------|------|------|------|------|
| Phase 1 (P0) | R-STC01 | 统一 PreExecutionPipeline | � 已完成 | R-SP05 |
| Phase 2 (P0) | R-STC02 | 策略引擎 PolicyEngine | 🔴 未开始 | R-STC01 |
| Phase 3 (P1) | R-STC03 | 风险分级→动作映射 | 🔴 未开始 | R-STC01 |
| Phase 4 (P2) | R-STC04 | 参数级约束 | 🔴 未开始 | R-STC02 |
| Phase 5 (P1) | R-STC05 | 完整审计链路 | 🔴 未开始 | R-STC01 |
| Phase 6 (P2) | R-STC06 | 高风险隔离（轻量） | 🔴 未开始 | R-STC03 |

---

## 3. Phase 1：统一 PreExecutionPipeline（R-STC01）

### 3.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `agents/pre_execution_pipeline.py` | 新建 | `PreExecDecision`、`PreExecutionPipeline` 类 |
| `agents/guardrails.py` | 不改 | 保持 `Guardrail`/`GuardrailResult`/`get_guardrails_for_tool()` 不变，由 Pipeline 调用 |
| `mcp/tool_manager.py` | 重构 | `call()` 中移除分散的 `is_tool_allowed`、`_requires_runtime_approval` 安全检查（`is_tool_allowed()` 方法保留给可见性过滤；`web_search` 开关保留在 `call()` 中）；改为调用 `pipeline.evaluate()` |
| `agents/base.py` | 适配 | `_handle_react()` 中移除 `_trigger_before_tool_call()` 调用，hook 触发改由 `MCPToolManager.call()` 内部 Pipeline 第4层完成 |
| `agents/permission_hooks.py` | 合并 | `create_file_permission_hook()` 逻辑迁移到 Pipeline 第3层，旧 hook 标记 deprecated |
| `tests/test_pre_execution_pipeline.py` | 新建 | Pipeline 单元测试 |

### 3.2 核心设计

#### 3.2.1 PreExecDecision 数据类

```python
# agents/pre_execution_pipeline.py

from dataclasses import dataclass, field
from typing import Any, Optional

@dataclass
class PreExecDecision:
    """统一的执行前检查决策"""
    allowed: bool
    reason: str = ""
    # 审批相关
    requires_approval: bool = False
    approval_id: str = ""
    approval_message: str = ""
    approval_status: str = ""       # "pending" | "approved" | "denied" | "expired"
    # 策略相关
    matched_rule: Optional[str] = None
    policy_decision: str = ""       # 审计用："auto" | "policy_passed" | "denied" | "pending_approval" | "approved" | "escalated"
    # 参数级约束结果
    rewritten_params: Optional[dict] = None
    # 调试：哪一层做的决定 + 详细 trace
    pipeline_layer: str = ""        # "guardrails" | "policy" | "permission" | "hooks"
    check_trace: list[str] = field(default_factory=list)  # 经过了哪些检查
```

#### 3.2.2 PreExecutionPipeline 类

```python
class PreExecutionPipeline:
    """统一的工具执行前检查管道

    顺序（四层，任一层拒绝即短路）：
      第1层 Guardrails  — 安全护栏（不可绕过）
      第2层 Policy      — 策略引擎（上下文条件评估 + 参数约束）
      第3层 Permission  — 审批检查（需要人工确认时）
      第4层 Hooks       — 业务扩展（不承载安全决策核心职责）

    用法:
        pipeline = PreExecutionPipeline(tool_manager, approval_lifecycle, permission_gate)
        decision = await pipeline.evaluate(
            tool_name="write_document",
            params={"path": "report.md", "content": "..."},
            context=tool_context,
        )
        if not decision.allowed:
            return decision  # 短路，返回拒绝原因
        # 使用 decision.rewritten_params or params 继续执行
    """

    def __init__(
        self,
        *,
        tool_manager: "MCPToolManager",
        approval_lifecycle: Optional["ApprovalLifecycleManager"] = None,
        permission_gate: Optional["PermissionGate"] = None,
        hooks: Optional["HookRegistry"] = None,
        audit_logger: Optional["ActionAuditLogger"] = None,
    ):
        self._tool_manager = tool_manager
        self._approval_lifecycle = approval_lifecycle
        self._permission_gate = permission_gate
        self._hooks = hooks
        self._audit_logger = audit_logger
        self._policy_engine: Optional["PolicyEngine"] = None  # Phase 2 注入

    async def evaluate(
        self,
        tool_name: str,
        params: dict,
        context: dict,
    ) -> PreExecDecision:
        trace: list[str] = []

        # ── 第1层：安全护栏（不可绕过） ──────────────────────
        for guardrail in get_guardrails_for_tool(tool_name):
            result = guardrail.check(params, context)
            if not result.allowed:
                trace.append(f"guardrail:{guardrail.name}=denied")
                return PreExecDecision(
                    allowed=False,
                    reason=f"护栏触发 [{guardrail.name}]: {result.reason}",
                    pipeline_layer="guardrails",
                    check_trace=trace,
                    policy_decision="denied",
                )
            trace.append(f"guardrail:{guardrail.name}=passed")

        # ── 第2层：策略引擎 ──────────────────────────────────
        if self._policy_engine is not None:
            policy_decision = self._policy_engine.evaluate(
                tool_name, params, context
            )
            trace.append(f"policy:{policy_decision.policy_decision}")
            if not policy_decision.allowed:
                return PreExecDecision(
                    allowed=False,
                    reason=policy_decision.reason,
                    pipeline_layer="policy",
                    check_trace=trace,
                    policy_decision="denied",
                    matched_rule=policy_decision.matched_rule,
                )
            # 策略引擎可改写参数
            if policy_decision.rewritten_params:
                params = policy_decision.rewritten_params
        else:
            # Phase 2 前：降级到现有的 is_tool_allowed() 检查
            if not self._tool_manager.is_tool_allowed(
                tool_name, context=context,
                agent_type=context.get("agent_type"),
            ):
                trace.append("policy:is_tool_allowed=denied")
                return PreExecDecision(
                    allowed=False,
                    reason="tool not allowed by manifest/tenant policy",
                    pipeline_layer="policy",
                    check_trace=trace,
                    policy_decision="denied",
                )
            trace.append("policy:is_tool_allowed=passed")

        # ── 第3层：审批检查 ──────────────────────────────────
        # 获取 tool 对象以查询 manifest（注：_tools 是同包私有属性，Pipeline 持有 tool_manager 引用）
        tool = self._tool_manager._tools.get(tool_name)
        manifest = manifest_for_tool(tool) if tool else ToolManifest(tool_name=tool_name)
        risk_action = _effective_risk_action(manifest)  # Phase 3 升级为 RiskAction 枚举

        if risk_action in ("human_confirm", "human_escalate"):
            approval_result = await self._check_approval(
                tool_name, params, context, manifest
            )
            trace.append(f"permission:{approval_result.policy_decision}")
            return approval_result  # 可能返回 pending_approval（等待用户确认）

        # Phase 3 前降级：兼容现有的 _requires_runtime_approval 逻辑（仅 mcp_management/mcp_external）
        if tool is not None and self._tool_manager._requires_runtime_approval(
            tool, manifest, context
        ):
            approval_result = await self._check_approval(
                tool_name, params, context, manifest
            )
            trace.append(f"permission:{approval_result.policy_decision}")
            return approval_result

        trace.append("permission:auto_passed")

        # ── 第4层：业务 Hooks ─────────────────────────────────
        if self._hooks is not None:
            hook_result = await self._hooks.trigger(
                "before_tool_call",
                tool_name=tool_name,
                params=params,
                context=context,
            )
            if hook_result is False or (
                hasattr(hook_result, 'allowed') and not hook_result.allowed
            ):
                trace.append("hook:blocked")
                return PreExecDecision(
                    allowed=False,
                    reason=str(getattr(hook_result, 'denied_reason', 'blocked by hook')),
                    pipeline_layer="hooks",
                    check_trace=trace,
                    policy_decision="denied",
                )
            trace.append("hook:passed")

        return PreExecDecision(
            allowed=True,
            pipeline_layer="hooks",
            check_trace=trace,
            policy_decision="auto",
            rewritten_params=params,  # 可能已被 PolicyEngine 改写
        )
```

#### 3.2.3 _check_approval() 审批统一入口

```python
async def _check_approval(
    self, tool_name: str, params: dict, context: dict, manifest: ToolManifest
) -> PreExecDecision:
    """统一的审批检查，内部根据工具类别分派到不同审批管线。

    文件工具（write_document / edit_document / export_document）：
      → PermissionGate.check() → request_approval() → 写 /permissions/* 存储
    MCP management/external 工具（connect_mcp / disconnect_mcp_server）：
      → ApprovalLifecycleManager.request_approval() → 写 /approvals/* 存储

    两条管线的存储和 API 保持独立，仅在调用入口统一。
    """
    from agents.permission_hooks import FILE_PERMISSION_TOOLS, _serializable_context

    # 文件工具 → PermissionGate
    if (self._permission_gate is not None
            and tool_name in FILE_PERMISSION_TOOLS):
        permission_level = str(
            context.get("permission_level") or "default"
        )
        result = self._permission_gate.check(
            tool_name, params, permission_level=permission_level
        )
        if not result.allowed:
            return PreExecDecision(
                allowed=False, reason=result.denied_reason,
                pipeline_layer="permission",
                policy_decision="denied",
                matched_rule=result.matched_rule,
            )
        if result.requires_approval:
            serializable = _serializable_context(context=context)
            approval_id = self._permission_gate.request_approval(
                result, tool_name=tool_name, params=params,
                context=serializable,
            )
            return PreExecDecision(
                allowed=False,
                reason=f"需要审批: {result.approval_message}",
                requires_approval=True,
                approval_id=approval_id,
                approval_message=result.approval_message,
                approval_status="pending",
                matched_rule=result.matched_rule,
                pipeline_layer="permission",
                policy_decision="pending_approval",
            )
        return PreExecDecision(
            allowed=True, pipeline_layer="permission",
            policy_decision="auto",
        )

    # MCP management/external → ApprovalLifecycleManager
    if self._approval_lifecycle is not None:
        replay_context = MCPToolManager._serializable_approval_context(context)
        record = await self._approval_lifecycle.request_approval(
            tool_name=tool_name,
            risk_level=manifest.risk_level,
            params=params,
            trace_id=str(context.get("request_id", "")),
            channel=str(context.get("channel", "")),
            account_id=str(context.get("account_id", "")),
            sender_id=str(context.get("sender_id", context.get("user_id", ""))),
            agent_id=str(context.get("agent_id", context.get("agent_type", ""))),
            conv_id=str(context.get("conv_id", "")),
            approval_message=f"需要用户批准后才能执行 {tool_name}",
            context=replay_context,
        )
        return PreExecDecision(
            allowed=False,
            reason=f"需要审批: {tool_name}",
            requires_approval=True,
            approval_id=record.approval_id,
            approval_message=f"需要用户批准后才能执行 {tool_name}",
            approval_status="pending",
            pipeline_layer="permission",
            policy_decision="pending_approval",
        )

    # 无审批管线配置
    return PreExecDecision(
        allowed=False,
        reason="Tool requires approval but no approval pipeline configured",
        pipeline_layer="permission",
        policy_decision="denied",
    )
```

#### 3.2.4 _effective_risk_action() 辅助函数（Phase 3 预埋）

```python
# 在 Phase 1 中先以简单形式实现，Phase 3 升级为完整的 RiskAction 枚举

def _effective_risk_action(manifest) -> str:
    """返回 'auto' | 'policy_check' | 'human_confirm' | 'human_escalate'"""
    # Phase 3 会改为从 manifest.effective_action() 读取
    # Phase 1 简单实现：requires_approval=True → human_confirm
    if getattr(manifest, 'requires_approval', False):
        return "human_confirm"
    risk = getattr(manifest, 'risk_level', 'low') or 'low'
    if risk in ('high', 'critical'):
        return "human_confirm"
    if risk == 'medium':
        return "policy_check"
    return "auto"
```

### 3.3 MCPToolManager 改造

#### 3.3.1 Pipeline 注入

`MCPToolManager` 在 `__init__()` 中创建 `PreExecutionPipeline` 实例（与 `ActionAuditLogger`、`ApprovalLifecycleManager` 等组件平级）：

```python
# mcp/tool_manager.py

class MCPToolManager:
    def __init__(self, ...):
        # ... 现有初始化 ...
        self._pipeline = PreExecutionPipeline(
            tool_manager=self,
            approval_lifecycle=self._approval_lifecycle,  # 可能为 None
            permission_gate=None,  # Phase 1 暂不注入，由 api/main.py 后续注入
            hooks=None,            # Phase 1 暂不注入，由 BaseAgent 后续注入
            audit_logger=self._audit_logger,
        )

    def inject_permission_gate(self, gate) -> None:
        """由 api/main.py 在 lifespan 中调用，注入 PermissionGate"""
        self._pipeline._permission_gate = gate

    def inject_hooks(self, hooks) -> None:
        """由 BaseAgent 在 inject_tool_manager() 后调用"""
        self._pipeline._hooks = hooks
```

#### 3.3.2 call() 重构

当前 `call()` 方法中的检查顺序：
```
is_tool_allowed → web_search 检查 → _requires_runtime_approval → 缓存 → breaker → validate → execute
```

重构后的 `call()` 方法：

```python
async def call(self, name, params, context=None, *, use_cache=True, 
               rerank_top_k=0, request=None) -> ToolResult:
    tool = self._tools.get(name)
    if not tool:
        return ToolResult(success=False, data=None, tool_name=name, 
                          error=f"工具不存在: {name}")
    started_at = time.time()

    # 构建 merged_context（现有逻辑不变，约 40 行上下文合并代码保持原样）
    merged_context: Dict[str, Any] = dict(context or {})
    if request is not None:
        # ... 现有上下文合并逻辑（permission_level、web_search_enabled、doc_id、
        #     tenant_id、channel、account_id、sender_id、session_key、agent_id、
        #     repo_root、scratchpad、ToolContext 构建等）保持不变 ...

    # ── 统一执行前检查（替代分散的 is_tool_allowed + _requires_runtime_approval 安全检查；
    #     web_search 开关和熔断器保留在下方）──
    decision = await self._pipeline.evaluate(name, params, merged_context)
    if not decision.allowed:
        result = ToolResult(
            success=False,
            data={
                "blocked": True,
                "reason": decision.reason,
                "approval_required": decision.requires_approval,
                "approval_id": decision.approval_id,
                "approval_status": decision.approval_status,
            },
            tool_name=name,
            error=decision.reason,
        )
        self._record_action_audit(tool, params, merged_context, result, started_at)
        return result

    # Pipeline 可能改写了参数
    if decision.rewritten_params:
        params = decision.rewritten_params

    # 缓存、熔断、参数校验、执行（以下不变，保留全部现有逻辑）
    # ... (保留现有逻辑)
```

### 3.4 BaseAgent._handle_react() 适配

当前 `_handle_react()` 中的工具执行路径：

```python
# 现有代码（简化）
blocked_reason, blocked_data = await self._trigger_before_tool_call(
    tool_name=tc["name"], params=tc["arguments"], req=req, context=tool_context,
)
if blocked_reason:
    # 阻断逻辑...
    continue
result = await self._tool_manager.call(tc["name"], tc["arguments"], ...)
```

**关键变更**：

1. **Hook 注册方式变化**：`BaseAgent.inject_tool_manager()` 同时将 `self._hooks` 注入 Pipeline：
   ```python
   # agents/base.py
   def inject_tool_manager(self, tool_manager):
       self._tool_manager = tool_manager
       if hasattr(tool_manager, '_pipeline'):
           tool_manager.inject_hooks(self._hooks)
   ```

2. **不再单独调用 `_trigger_before_tool_call()`**：Pipeline 已在 `call()` 内部（第4层）完成 hook 触发。`_handle_react()` 直接调用 `self._tool_manager.call()`。

3. **阻断检测**：Pipeline 阻断后 `call()` 返回 `ToolResult(success=False, data={blocked: True, ...})`，`_handle_react()` 检查 `result.data.get("blocked")` 来生成对应的 observation 和 trace。

保持的行为：
- 阻断后的 observation 格式：`[工具调用被阻断] {reason}`
- `ToolTrace` 中 `success=False`、`result_data` 包含 `approval_id`、`approval_status`
- `after_tool_call` hook 仅在工具真正执行后触发（Pipeline 第4层通过后，即 `call()` 返回 `success=True` 时）

### 3.5 文件权限 hook 迁移

当前 `create_file_permission_hook()` 注册在 `before_tool_call` 事件中。重构后：

- `PermissionGate.check()` 的逻辑迁移到 Pipeline 第3层 `_check_approval()` 中
- 文件工具（`FILE_PERMISSION_TOOLS`）的审批统一走 Pipeline 第3层
- `create_file_permission_hook()` 保留但标记为 deprecated，内部实现改为 no-op（Pipeline 已处理）
- `api/main.py` 中：
  ```python
  # 旧方式（移除）
  # _orchestrator.inject_hook("before_tool_call", create_file_permission_hook(_permission_gate))
  
  # 新方式：注入 PermissionGate 到 Pipeline（通过 MCPToolManager）
  _tool_manager.inject_permission_gate(_permission_gate)
  ```

### 3.6 测试策略

```python
# tests/test_pre_execution_pipeline.py

class TestGuardrailLayer:
    async def test_path_traversal_blocked(self): ...
    async def test_skill_injection_blocked(self): ...
    async def test_safe_tool_passes_guardrail(self): ...

class TestPolicyLayer:
    async def test_manifest_denied_tool_blocked(self): ...
    async def test_tenant_whitelist_blocked(self): ...
    async def test_allowed_tool_passes(self): ...

class TestPermissionLayer:
    async def test_high_risk_triggers_approval(self): ...
    async def test_approval_pending_returns_blocked(self): ...
    async def test_approval_granted_context_bypasses(self): ...

class TestHookLayer:
    async def test_hook_can_block(self): ...
    async def test_hook_block_does_not_bypass_guardrail(self): ...

class TestPipelineShortCircuit:
    async def test_guardrail_denial_skips_policy(self): ...
    async def test_policy_denial_skips_approval(self): ...

class TestMCPToolManagerIntegration:
    async def test_call_with_pipeline_blocked_guardrail(self): ...
    async def test_call_with_pipeline_blocked_policy(self): ...
    async def test_call_passes_pipeline_executes(self): ...
```

---

## 4. Phase 2：策略引擎 PolicyEngine（R-STC02）

### 4.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `agents/policy_engine.py` | 新建 | `PolicyEngine`、`PolicyDecision`、`ToolGrant` 类 |
| `agents/pre_execution_pipeline.py` | 扩展 | 注入 `PolicyEngine` 到 Pipeline 第2层 |
| `mcp/tool_manager.py` | 适配 | `_AGENT_TOOL_WHITELIST` 迁移为 `PolicyEngine` 的默认 `ToolGrant` 配置 |
| `tests/test_policy_engine.py` | 新建 | PolicyEngine 单元测试 |

### 4.2 核心设计

#### 4.2.1 PolicyDecision 数据类

```python
@dataclass
class PolicyDecision:
    allowed: bool
    reason: str = ""
    requires_approval: bool = False
    approval_mode: str = "auto"  # "auto" | "policy_check" | "human_confirm" | "human_escalate"
    rewritten_params: Optional[dict] = None
    matched_rule: Optional[str] = None
    policy_decision: str = ""    # "auto" | "policy_passed" | "denied" | "pending_approval"
```

#### 4.2.2 ToolGrant 配置模型

```python
@dataclass
class ToolGrant:
    """工具授权描述 — 替代分散的白名单和 manifest 检查"""
    tool_name: str
    # 谁可以用
    agent_types: list[str] = field(default_factory=list)   # 空=所有
    user_ids: list[str] = field(default_factory=list)       # 空=所有
    permission_levels: list[str] = field(default_factory=lambda: ["default"])
    # 什么条件下可以用
    channels: list[str] = field(default_factory=list)       # 空=所有
    tenant_ids: list[str] = field(default_factory=list)     # 空=所有
    session_phases: list[str] = field(default_factory=list) # 空=所有阶段
    # 用到什么程度
    max_calls_per_session: int = 0    # 0=不限制
    max_calls_per_step: int = 0
    # 授权方式
    approval_mode: str = "auto"
    # 参数约束（Phase 4）
    param_constraints: list = field(default_factory=list)
```

#### 4.2.3 PolicyEngine 类

```python
class PolicyEngine:
    """统一策略评估引擎
    
    评估维度（按优先级）：
      1. 工具是否存在
      2. Agent 类型是否允许
      3. 用户是否允许
      4. 租户是否允许
      5. 通道是否允许
      6. 权限级别是否允许
      7. 会话阶段是否允许
      8. 调用次数是否超限
      9. 参数约束是否满足（Phase 4）
    """

    def __init__(self):
        self._grants: dict[str, list[ToolGrant]] = {}  # tool_name → grants

    def register(self, grant: ToolGrant) -> None: ...

    def _find_grant(self, tool_name: str, context: dict) -> Optional[ToolGrant]:
        """查找匹配当前上下文的最佳 ToolGrant。

        匹配规则：grants 列表中第一个满足所有非空条件的 grant 胜出。
        若 tool_name 无 grants，返回 None（表示无额外策略限制，由 manifest 兜底）。
        """
        grants = self._grants.get(tool_name, [])
        if not grants:
            return None
        agent_type = context.get("agent_type", "")
        user_id = context.get("user_id", "")
        tenant_id = context.get("tenant_id", "default")
        channel = context.get("channel", "")
        perm_level = context.get("permission_level", "default")
        for grant in grants:
            if grant.agent_types and agent_type not in grant.agent_types:
                continue
            if grant.user_ids and user_id not in grant.user_ids:
                continue
            if grant.tenant_ids and tenant_id not in grant.tenant_ids:
                continue
            if grant.channels and channel not in grant.channels:
                continue
            if grant.permission_levels and perm_level not in grant.permission_levels:
                continue
            return grant
        return None

    def evaluate(
        self,
        tool_name: str,
        params: dict,
        context: dict,
    ) -> PolicyDecision: ...
```

#### 4.2.4 _AGENT_TOOL_WHITELIST 迁移策略

Phase 2 采用**双轨并行**策略：

```python
# mcp/tool_manager.py

class MCPToolManager:
    def __init__(self, ...):
        # ... 现有初始化 ...
        self._policy_engine = PolicyEngine()
        self._init_default_grants()  # 从 _AGENT_TOOL_WHITELIST 生成默认 ToolGrant

    def _init_default_grants(self):
        """从 _AGENT_TOOL_WHITELIST 生成默认 ToolGrant 配置（向后兼容）"""
        for agent_type, tool_names in self._AGENT_TOOL_WHITELIST.items():
            for tool_name in tool_names:
                manifest = DEFAULT_TOOL_MANIFESTS.get(tool_name)
                self._policy_engine.register(ToolGrant(
                    tool_name=tool_name,
                    agent_types=[agent_type],
                    permission_levels=(
                        manifest.allowed_permission_levels if manifest else ["default"]
                    ),
                    channels=(
                        manifest.allowed_channels if manifest else []
                    ),
                    approval_mode=(
                        "human_confirm" if manifest and manifest.requires_approval
                        else "auto"
                    ),
                ))
```

`_AGENT_TOOL_WHITELIST` **不删除**，继续作为权威数据源；`_init_default_grants()` 是单向同步。后续可通过配置文件或 API 注册额外的 `ToolGrant`（如用户级、会话级），叠加到默认配置之上。

---

## 5. Phase 3：风险分级→动作映射（R-STC03）

### 5.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `mcp/tool_manifest.py` | 扩展 | 新增 `RiskAction` 枚举，`ToolManifest` 新增 `risk_action` 字段 |
| `agents/pre_execution_pipeline.py` | 更新 | `_effective_risk_action()` 改为从 `ToolManifest.effective_action()` 读取 |
| `tests/test_risk_action.py` | 新建 | 风险分级映射测试 |

### 5.2 核心设计

#### 5.2.1 RiskAction 枚举和默认映射

```python
# mcp/tool_manifest.py

from enum import Enum

class RiskAction(Enum):
    AUTO = "auto"                  # 自动执行（Pipeline 第1层护栏后直接放行）
    POLICY_CHECK = "policy_check" # 策略引擎上下文条件评估
    HUMAN_CONFIRM = "human_confirm"  # 单因子人工确认
    HUMAN_ESCALATE = "human_escalate"  # 多因子审批（预留）

# risk_level → RiskAction 默认映射
RISK_LEVEL_TO_ACTION = {
    "low": RiskAction.AUTO,
    "medium": RiskAction.POLICY_CHECK,
    "high": RiskAction.HUMAN_CONFIRM,
    "critical": RiskAction.HUMAN_ESCALATE,
    "unknown": RiskAction.POLICY_CHECK,  # 未标记风险的工具默认策略检查
}


@dataclass(frozen=True)
class ToolManifest:
    # ... 现有字段保持不变 ...
    risk_action: str = ""  # 新增：留空则按 risk_level 自动推导

    def effective_action(self) -> RiskAction:
        if self.risk_action:
            try:
                return RiskAction(self.risk_action)
            except ValueError:
                pass
        # 向后兼容：requires_approval=True 等同于 HUMAN_CONFIRM，覆盖 risk_level 映射
        if self.requires_approval:
            return RiskAction.HUMAN_CONFIRM
        return RISK_LEVEL_TO_ACTION.get(
            self.risk_level, RiskAction.POLICY_CHECK
        )
```

#### 5.2.2 Pipeline 中的动作分支

```python
# agents/pre_execution_pipeline.py — evaluate() 第2/3层更新（Phase 3）

# _effective_risk_action() 已升级为调用 manifest.effective_action()，返回 RiskAction 枚举
risk_action = _effective_risk_action(manifest)

if risk_action == RiskAction.AUTO:
    # 护栏通过后直接放行，跳过策略和审批
    trace.append("risk_action:auto")
elif risk_action == RiskAction.POLICY_CHECK:
    # 需要策略引擎评估
    if self._policy_engine is not None:
        decision = self._policy_engine.evaluate(tool_name, params, context)
        if not decision.allowed:
            ...
    trace.append("risk_action:policy_check_passed")
elif risk_action in (RiskAction.HUMAN_CONFIRM, RiskAction.HUMAN_ESCALATE):
    # 需要人工审批
    approval_result = await self._check_approval(...)
    ...
```

#### 5.2.3 现有工具的 risk_action 设置

| 工具 | risk_level | requires_approval | 推导 risk_action | 说明 |
|------|-----------|-------------------|-----------------|------|
| `read_document` | low | false | AUTO | 不变 |
| `list_documents` | low | false | AUTO | 不变 |
| `doc_search` | low | false | AUTO | 不变 |
| `web_search` | medium | false | **POLICY_CHECK** | 新增：需要上下文检查 |
| `write_document` | high | true | **HUMAN_CONFIRM** | 不变（原本就走审批） |
| `edit_document` | high | true | **HUMAN_CONFIRM** | 不变 |
| `export_document` | high | true | **HUMAN_CONFIRM** | 不变 |
| `create_skill` | high | true | **HUMAN_CONFIRM** | 不变 |
| `connect_mcp` | medium | true | **HUMAN_CONFIRM** | 不变（`requires_approval=True` 优先于 `risk_level=medium`；admin only） |
| `disconnect_mcp_server` | medium | true | **HUMAN_CONFIRM** | 不变（`requires_approval=True` 优先于 `risk_level=medium`；admin only） |

---

## 6. Phase 4：参数级约束（R-STC04）

### 6.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `mcp/tool_manifest.py` | 扩展 | 新增 `ParamConstraint` 数据类，`ToolManifest` 新增 `param_constraints` 字段 |
| `agents/policy_engine.py` | 扩展 | 新增 `apply_param_constraints()` 方法 |
| `tests/test_param_constraints.py` | 新建 | 参数约束测试 |

### 6.2 核心设计

#### 6.2.1 ParamConstraint 数据类

```python
# mcp/tool_manifest.py

@dataclass(frozen=True)
class ParamConstraint:
    """参数级约束定义"""
    param_name: str
    constraint_type: str  # "whitelist" | "pattern" | "scope" | "deny_pattern"
    constraint_value: Any
    error_message: str = ""

# 上下文变量映射
SCOPE_VARIABLES = {
    "$current_user": "user_id",
    "$current_tenant": "tenant_id",
    "$output_dir": "_output_dir",     # 需要从配置读取
    "$session_id": "session_key",
    "$conv_id": "conv_id",
}
```

#### 6.2.2 PolicyEngine.apply_param_constraints()

```python
class PolicyEngine:
    def apply_param_constraints(
        self,
        tool_name: str,
        params: dict,
        context: dict,
    ) -> tuple[bool, dict, str]:
        """应用参数级约束，返回 (allowed, rewritten_params, reason)"""
        grant = self._find_grant(tool_name, context)
        if grant is None or not grant.param_constraints:
            return True, dict(params), ""

        rewritten = dict(params)
        for constraint in grant.param_constraints:
            value = rewritten.get(constraint.param_name)
            
            if constraint.constraint_type == "deny_pattern":
                if value is not None and re.search(constraint.constraint_value, str(value)):
                    return False, {}, (
                        constraint.error_message
                        or f"参数 {constraint.param_name} 匹配禁止模式: {constraint.constraint_value}"
                    )
            
            elif constraint.constraint_type == "pattern":
                if value is not None and not re.match(constraint.constraint_value, str(value)):
                    return False, {}, (
                        constraint.error_message
                        or f"参数 {constraint.param_name}={value} 不符合: {constraint.constraint_value}"
                    )
            
            elif constraint.constraint_type == "whitelist":
                if value is not None and value not in constraint.constraint_value:
                    return False, {}, (
                        constraint.error_message
                        or f"参数 {constraint.param_name}={value} 不在白名单中"
                    )
            
            elif constraint.constraint_type == "scope":
                context_key = SCOPE_VARIABLES.get(constraint.constraint_value, "")
                if context_key:
                    rewritten[constraint.param_name] = context.get(context_key, value)
        
        return True, rewritten, ""
```

#### 6.2.3 默认参数约束

```python
# mcp/tool_manifest.py — 为高风险文件工具添加默认约束

DEFAULT_PARAM_CONSTRAINTS = {
    "write_document": [
        ParamConstraint("path", "deny_pattern", r"\.\.", 
                        error_message="路径穿越被禁止"),
    ],
    "edit_document": [
        ParamConstraint("path", "deny_pattern", r"\.\.",
                        error_message="路径穿越被禁止"),
    ],
    "export_document": [
        ParamConstraint("path", "deny_pattern", r"\.\.",
                        error_message="路径穿越被禁止"),
    ],
}
```

---

## 7. Phase 5：完整审计链路（R-STC05）

### 7.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `mcp/action_audit.py` | 扩展 | 新增 `record_full()` 方法，扩展审计字段 |
| `agents/pre_execution_pipeline.py` | 扩展 | 拒绝时记录审计事件 |
| `mcp/tool_manager.py` | 适配 | `call()` 调用 `record_full()` |

### 7.2 核心设计

```python
# mcp/action_audit.py

class ActionAuditLogger:
    def record_full(
        self,
        *,
        # 谁
        user_id: str = "",
        agent_type: str = "",
        agent_id: str = "",
        # 何时
        requested_at: Optional[float] = None,
        approved_at: Optional[float] = None,
        executed_at: Optional[float] = None,
        # 什么参数（高风险工具脱敏后存储）
        params_full: Optional[dict] = None,
        # 策略决策
        policy_decision: str = "",       # "auto" | "policy_passed" | "approved" | "denied" | "escalated"
        policy_reason: str = "",
        approval_id: str = "",
        approval_status: str = "",
        # 执行结果
        result_summary: str = "",
        result_full: Optional[dict] = None,
        success: bool = False,
        error: str = "",
        latency_ms: float = 0,
        # 隔离信息
        isolated: bool = False,
        # ... 现有字段保持不变 ...
    ) -> str: ...
```

### 7.3 Pipeline 拒绝时的审计

```python
# agents/pre_execution_pipeline.py — evaluate() 拒绝路径中

if not decision.allowed:
    self._audit_logger.record_full(
        tool_name=tool_name,
        params_full=params,
        policy_decision=decision.policy_decision,
        policy_reason=decision.reason,
        approval_id=decision.approval_id,
        success=False,
        error=decision.reason,
        # ... 上下文字段 ...
    )
```

---

## 8. Phase 6：高风险隔离（R-STC06）

### 8.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `mcp/isolated_executor.py` | 新建 | `IsolatedExecutor` 接口定义（本期不实现容器隔离） |
| `mcp/tool_manager.py` | 扩展 | 高风险工具调用 `isolated_executor.execute()`（轻量：仅标记） |

### 8.2 接口定义

```python
# mcp/isolated_executor.py

class IsolatedExecutor:
    """高风险工具隔离执行器（轻量方案）
    
    当前阶段（Phase 6）：
      - 强制通过 PreExecutionPipeline 全部4层检查
      - 结果标记为 isolated=False（供未来升级）
      - 完整审计记录
    
    未来升级：
      - subprocess 隔离（文件系统命名空间）
      - Docker 容器隔离
    """

    async def execute(
        self,
        tool_name: str,
        params: dict,
        context: dict,
        *,
        timeout_s: float = 30.0,
        allowed_paths: Optional[list[str]] = None,
        allow_network: bool = False,
    ) -> ToolResult:
        """当前阶段：直接执行 + 标记 non-isolated"""
        # 未来替换为 subprocess/Docker 调用
        raise NotImplementedError("容器隔离未实现，使用轻量方案")
```

### 8.3 tool_manager.py 集成

```python
# mcp/tool_manager.py — call() 方法中

manifest = manifest_for_tool(tool)
risk_action = manifest.effective_action()

if risk_action in (RiskAction.HUMAN_CONFIRM, RiskAction.HUMAN_ESCALATE):
    # 高风险工具：标记隔离需求（当前轻量方案，不新增单独执行路径）
    is_high_risk = True
else:
    is_high_risk = False

# 注：实际实现中不拆分 _execute_high_risk / _execute_normal 两个方法，
# 而是在现有 call() 执行路径中根据 is_high_risk 标记决策：
#   - 是否在审计日志标记 isolated 字段
#   - 是否强制通过完整的 PreExecutionPipeline（高风险工具不可跳过任何层）
# 现有重试、超时、异常处理逻辑保持不变，避免代码重复。
```

---

## 9. 测试策略

### 9.1 新增测试文件

| 文件 | 覆盖范围 |
|------|---------|
| `tests/test_pre_execution_pipeline.py` | Pipeline 四层顺序、短路、Guardrail 接入 |
| `tests/test_policy_engine.py` | PolicyEngine 评估维度、ToolGrant 配置、参数约束 |
| `tests/test_risk_action.py` | risk_level → RiskAction 映射、默认行为 |
| `tests/test_param_constraints.py` | ParamConstraint 各类型、上下文变量注入 |

### 9.2 回归测试

| 现有测试文件 | 关注点 |
|-------------|--------|
| `tests/test_hook_and_permission_alignment.py` | `before_tool_call` hook 行为保持不变（仍在 Pipeline 第4层触发） |
| `tests/test_agent_toolchain_foundation.py` | 文件工具权限审批链路不变 |
| `tests/test_react_loop.py` | ReAct 循环中工具执行路径不变 |
| `tests/test_skill_loading.py` | `load_skill` barrier 路径不受影响 |
| `tests/test_mcp_agent_refresh.py` | 工具可见性过滤不受影响 |

### 9.3 验收命令

```powershell
# Phase 1 完成后
python -m pytest tests/test_pre_execution_pipeline.py -v

# Phase 1-2 完成后
python -m pytest tests/test_pre_execution_pipeline.py tests/test_policy_engine.py -v

# 全量回归
python -m pytest tests/ -v --tb=short
```

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| Pipeline 引入后 call() 性能下降 | 每次工具调用多一层统一检查 | 各层检查原本就分散执行，统一后无额外开销；`check_trace` 仅在 debug 模式记录 |
| `_AGENT_TOOL_WHITELIST` 迁移遗漏 | 某些 Agent 类型丢失工具 | 双轨并行（旧白名单 + 新 ToolGrant），`_init_default_grants()` 自动同步 |
| 审批管线合并导致行为差异 | 文件工具审批与 MCP 工具审批混淆 | 第3层内部保持两套存储独立，仅调用入口统一 |
| Guardrail 接入后误杀合法请求 | 护栏规则过于严格 | Phase 1 保持现有护栏规则不变（仅 `write_document_path_safety` + `create_skill_injection_check`） |
| 向后兼容性破坏 | 现有 API 调用失败 | `_AGENT_TOOL_WHITELIST` 不删除；`create_file_permission_hook()` 保留为 deprecated no-op；`/permissions/*` 和 `/approvals/*` API 不变 |

---

## 11. 与现有计划的合并关系

本方案中的 Phase 1（统一 PreExecutionPipeline）实际上**就是** `TOOL_PIPELINE_SIMPLIFICATION_PLAN.md` 中 R-SP05 的完整落地。建议将两个方案的关系处理为：

| 本方案 Phase | TOOL_PIPELINE_SIMPLIFICATION 对应 | 合并策略 |
|-------------|----------------------------------|---------|
| Phase 1 | R-SP05（统一执行前 Pipeline） | **合并执行**：R-SP05 扩大为完整的 PreExecutionPipeline |
| Phase 2 | 无直接对应 | 新增，独立执行 |
| Phase 3 | 无直接对应 | 新增，独立执行 |
| Phase 4 | 无直接对应 | 新增，独立执行 |
| Phase 5 | 无直接对应 | 新增，独立执行 |
| Phase 6 | 无直接对应 | 新增，独立执行 |
