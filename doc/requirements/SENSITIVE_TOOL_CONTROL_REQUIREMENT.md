# DocFlow 敏感工具控制系统 — 需求规格

日期：2026-06-27

状态同步（2026-07-14）：静态 Guardrail/PreExecutionPipeline 保持为硬边界；HITL 新增确定性 `RiskEngine`、Shadow/Enforce 模式、durable Gate 与一次性 Grant。所有 HITL 风险与兼容适配开关默认关闭，待真实流量 Shadow/Canary 门禁后再切流。

> 文档定位：定义 DocFlow 敏感工具权限控制的五原则需求、优先级和验收标准。
> 何时阅读：了解"系统层权限控制怎么做"以及"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/SENSITIVE_TOOL_CONTROL_PLAN.md`。
> 前置依赖：`AGENT_HARNESS_UPGRADE_REQUIREMENT.md`（现行 Middleware/权限入口）、`TOOL_PIPELINE_SIMPLIFICATION_REQUIREMENT.md`（待实施）。

---

## 0. 核心原则

敏感工具控制的核心，不是"告诉模型不要乱用"，而是把权限约束做在**系统层**，而不是做在**提示词层**。因为模型本身并不可靠地承担最终授权职责，真正的安全边界必须由程序、策略引擎和执行环境共同保证。

本文档围绕以下五个原则展开：

| 原则 | 一句话 | 系统层含义 |
|------|--------|-----------|
| **1. 最小权限** | 默认不给，按需授予 | 不同 Agent、用户、会话、任务阶段拿到的工具集不同 |
| **2. 分级授权** | 低风险自动，中风险策略检查，高风险人工确认 | 工具按风险分级，不同级别走不同授权路径 |
| **3. 策略引擎** | 模型决策与工具执行之间的 policy layer | 统一评估点，判断身份、上下文、资源范围、时间窗口 |
| **4. 参数级约束** | 不只是"能不能调"，而是"能调到什么范围" | 允许查订单但只允许查当前用户的；允许发邮件但只允许发白名单域名 |
| **5. 隔离与审计** | 高风险工具隔离运行 + 完整审计日志 | 谁触发、何时触发、传了什么参数、执行了什么结果，全部可追溯 |

---

## 1. 需求背景

### 1.1 当前安全架构诊断

经 2026-06-27 代码审查，DocFlow 已有一定的安全基础设施，但存在**分散、不统一、缺中间档**三个结构性问题：

**已有模块**：

| 模块 | 文件 | 职责 | 状态 |
|------|------|------|------|
| Hook 系统 | `agents/hooks.py` | 5 事件生命周期钩子（`before_tool_call` 等） | ✅ 已接入主循环 |
| 文件权限 | `agents/permission.py` | 三道闸门（deny list → rule match → user approval） | ✅ 已通过 hook 接入 |
| 文件权限适配器 | `agents/permission_hooks.py` | `create_file_permission_hook()` 桥接 PermissionGate → Hook | ✅ 已接入 |
| MCP 审批 | `agents/approval_lifecycle.py` | MCP management/external 工具的审批生命周期 | ✅ 已实现 |
| 护栏框架 | `agents/guardrails.py` | Tripwire 护栏定义（`write_document_path_safety`、`create_skill_injection_check`） | ⚠️ 已定义但**未接入执行链** |
| Tool Manifest | `mcp/tool_manifest.py` | 工具静态属性（`risk_level`、`requires_approval`、`allowed_agents`） | ✅ 已用于可见性过滤 |
| Agent 白名单 | `mcp/tool_manager.py:_AGENT_TOOL_WHITELIST` | 按 Agent 类型分配工具集 | ✅ 已用于可见性过滤 |
| 执行时检查 | `mcp/tool_manager.py:call()` | `is_tool_allowed()` + `_requires_runtime_approval()` + 熔断 + 参数校验 | ✅ 已实现 |
| 审计日志 | `mcp/action_audit.py` | MySQL 持久审计（tool_name、status、timestamps） | ✅ 已实现但字段不完整 |

**结构性问题**：

| 问题 | 具体表现 | 严重度 |
|------|---------|--------|
| **检查点分散** | `call()` 中有 `is_tool_allowed` → web_search 检查 → `_requires_runtime_approval` → breaker → validate；`_handle_react()` 中还有 `before_tool_call` hook；共 6 个不同检查分布在 4 个模块，各自独立判断 | 高 |
| **无统一策略评估点** | Hook、Guardrail、PermissionGate、Manifest 四套机制互不知晓，无法表达"用户 X 在租户 Y 会话阶段 Z 可调工具 A 但参数受限"的复合条件 | 高 |
| **风险分级未驱动行为** | `ToolManifest.risk_level`（low/medium/high）已定义但仅作标注；`requires_approval` 是二值字段，缺少"策略检查"中间档；`Guardrail` 定义了但 `get_guardrails_for_tool()` 从未被调用 | 高 |
| **审批管线分裂** | 文件工具走 `PermissionGate` + `/permissions/*` API；MCP 工具走 `ApprovalLifecycleManager` + `/approvals/*` API；两套互不知晓 | 中 |
| **无参数级约束** | 只能控制"能不能调某工具"，不能控制"能调到什么范围"；没有参数值改写机制 | 中 |
| **审计不完整** | `ActionAuditLogger` 记录 `params_summary` 和 `result_summary`（摘要），非完整链路；缺少 `user_id`、`policy_decision`、`isolated` 等字段 | 低 |
| **无隔离执行** | 所有工具在同一进程内直接 `await tool.handler(params, context)`，高风险工具无沙箱 | 低 |

### 1.2 当前调用链路中的安全检查分布

```text
LLM 决策调用工具
  │
  ├─ get_function_definitions_for_agent()    ← 工具可见性过滤（manifest + 白名单 + 租户 + Skill）
  │
  └─ BaseAgent._handle_react()
       │
       ├─ before_tool_call Hook              ← 文件权限检查（PermissionGate）+ 业务扩展
       │    └─ create_file_permission_hook()
       │         └─ PermissionGate.check()    ← 三道闸门（仅文件工具）
       │
       └─ MCPToolManager.call()
            ├─ is_tool_allowed()              ← manifest + tenant whitelist
            ├─ web_search 开关检查
            ├─ _requires_runtime_approval()   ← 仅 mcp_management / mcp_external
            │    └─ ApprovalLifecycleManager
            ├─ 缓存检查
            ├─ CircuitBreaker.allow()         ← 熔断
            ├─ _validate_params_soft()        ← 参数类型/必填校验
            ├─ tool.handler()                 ← 实际执行（无隔离）
            └─ _record_action_audit()         ← 摘要审计

⚠️ Guardrail(tripwire) 定义在 agents/guardrails.py 但未接入上述任何环节
```

### 1.3 与现有需求的关系

| 关联需求 | 关系 |
|---------|------|
| `AGENT_HARNESS_UPGRADE_REQUIREMENT.md` | 类型化 Middleware 和权限门禁是本需求的现行执行基础 |
| `TOOL_PIPELINE_SIMPLIFICATION_REQUIREMENT.md`（待实施） | R-SP05（统一执行前 Pipeline）被本需求 R-STC01 **包含并扩展**，合并执行 |
| `SKILL_HARDENING_REQUIREMENT.md` | Guardrail 框架已定义但未接入，本需求将其纳入统一 Pipeline |

---

## 2. 需求列表

### R-STC01：统一 PreExecutionPipeline，消除检查点分散

**优先级**：P0（必须）

**描述**：将当前分散在 `BaseAgent._handle_react()`（before_tool_call hook）、`MCPToolManager.call()`（`is_tool_allowed` + `_requires_runtime_approval`）、`agents/permission.py`（三道闸门）、`agents/guardrails.py`（护栏，已定义但未接入）共 6 处独立检查统一为一个顺序执行的 `PreExecutionPipeline`。Pipeline 内部按"安全 > 权限 > 审批 > 业务"的顺序逐层执行，任一层拒绝即短路返回。`CircuitBreaker`（熔断）属于运行时保护，保留在 `call()` 中不纳入 Pipeline。

**当前痛点**：
- 6 个检查分布在 4 个模块，各自独立判断，无统一决策记录
- `Guardrail` 已定义但 `get_guardrails_for_tool()` 从未被生产代码调用（`grep_search` 全仓库仅 `guardrails.py` 自身引用）
- `_requires_runtime_approval()` 仅覆盖 `mcp_management` 和 `mcp_external` 类别，文件工具走另一套
- 无法回答"本次调用经过了哪些检查、最终谁放行/拒绝的"

**验收标准**：
- [ ] 新建 `agents/pre_execution_pipeline.py`，包含 `PreExecutionPipeline` 类和 `PreExecDecision` 数据类
- [ ] Pipeline 四层顺序：**Guardrails（安全护栏）→ Policy（策略引擎）→ Permission（审批）→ Hooks（业务扩展）**
- [ ] 第1层 Guardrails：执行 `get_guardrails_for_tool(tool_name)` 返回的所有护栏；任一 tripwire 触发立即拒绝（不可绕过）
- [ ] 第2层 Policy：统一评估 agent_type、user_id、tenant_id、channel、permission_level、session_phase 等上下文条件
- [ ] 第3层 Permission：需要审批时发起审批请求（统一对接 `PermissionGate` 和 `ApprovalLifecycleManager` 的审批存储）
- [ ] 第4层 Hooks：保留现有 `before_tool_call` hook 作为业务扩展点（不承载安全决策核心职责）
- [ ] 任一环节拒绝时记录完整决策链（哪一层、哪个规则、什么原因）
- [ ] `MCPToolManager.call()` 中移除分散的 `is_tool_allowed`、`_requires_runtime_approval` 检查（安全策略迁移到 Pipeline 内）
- [ ] `is_tool_allowed()` 方法保留（继续被 `get_function_definitions_for_agent()` 用于工具可见性过滤）
- [ ] `web_search` 开关检查保留在 `call()` 中（简单的布尔开关，不涉及策略评估）
- [ ] `CircuitBreaker` 保留在 `call()` 中（熔断是运行时保护，非安全策略，不属于 Pipeline）
- [ ] `BaseAgent._handle_react()` 中 `_trigger_before_tool_call()` 改为通过 Pipeline（即 `call()` 内部）触发
- [ ] 现有全部测试通过

---

### R-STC02：实现策略引擎，支持上下文感知的复合条件评估

**优先级**：P0（必须）

**描述**：在 `PreExecutionPipeline` 第2层实现 `PolicyEngine`，统一评估以下维度的复合条件：谁（user/agent）、用什么工具（tool）、在什么环境（channel/tenant）、在什么阶段（session_phase）、有什么限制（参数约束）。

**当前痛点**：
- `is_tool_allowed()` 只检查 manifest + tenant whitelist（静态条件）
- `_AGENT_TOOL_WHITELIST` 只按 Agent 类型区分（general/technical/review/code），无用户级粒度
- `PermissionGate.check()` 只覆盖文件工具，不覆盖 code 工具和 MCP 工具
- 无法表达"用户在深度编辑阶段可以 edit_document，但在初期浏览阶段不行"

**验收标准**：
- [ ] 新建 `agents/policy_engine.py`，包含 `PolicyEngine` 类和 `PolicyDecision` 数据类
- [ ] `PolicyDecision` 包含：`allowed: bool`、`reason: str`、`requires_approval: bool`、`rewritten_params: dict | None`
- [ ] `PolicyEngine` 支持以下评估维度（全部可选，缺省时宽松放行）：
  - `agent_types`: 哪些 Agent 类型可用
  - `user_ids`: 哪些用户可用（空 = 所有）
  - `tenant_ids`: 哪些租户可用（空 = 所有）
  - `channels`: 哪些通道可用（空 = 所有）
  - `permission_levels`: 哪些权限级别可用
  - `session_phases`: 哪些会话阶段可用（空 = 所有阶段）
  - `param_constraints`: 参数级约束规则列表
  - `max_calls_per_session`: 单会话最大调用次数（0 = 不限制）
  - `requires_approval`: 是否需要审批
  - `approval_mode`: `"auto"` | `"policy_check"` | `"human_confirm"` | `"human_escalate"`
- [ ] `PolicyEngine.evaluate(tool_name, params, context) -> PolicyDecision` 返回统一决策
- [ ] `_AGENT_TOOL_WHITELIST` 逐步迁移为 `PolicyEngine` 的 `ToolGrant` 配置，保持向后兼容
- [ ] 现有全部测试通过

---

### R-STC03：风险分级驱动授权行为（统一 risk_level → action 映射）

**优先级**：P1（应该）

**描述**：将 `ToolManifest.risk_level` 从纯标注升级为驱动授权行为。定义 `risk_level` → `RiskAction` 的默认映射，并在 `PreExecutionPipeline` 中统一执行对应动作。

**当前痛点**：
- `ToolManifest.risk_level` 有 low/medium/high 三级但仅作标注
- `requires_approval` 是二值字段，无法表达"需要策略检查但不一定需要人点确认"的中间态
- 文件工具和 MCP 工具的风险判断逻辑完全不同且互不知晓

**验收标准**：
- [ ] 在 `mcp/tool_manifest.py` 中定义 `RiskAction` 枚举：`AUTO`、`POLICY_CHECK`、`HUMAN_CONFIRM`、`HUMAN_ESCALATE`
- [ ] 定义 `risk_level → RiskAction` 默认映射：
  - `low` → `AUTO`（自动执行）
  - `medium` → `POLICY_CHECK`（策略引擎评估上下文条件）
  - `high` → `HUMAN_CONFIRM`（必须人工确认，单因子）
  - `critical` → `HUMAN_ESCALATE`（必须多因子审批，预留）
- [ ] `ToolManifest` 新增可选字段 `risk_action: str`，留空则按 `risk_level` 自动推导
- [ ] `PreExecutionPipeline` 根据 `effective_risk_action()` 决定走第2层（POLICY_CHECK）还是第3层（HUMAN_CONFIRM/ESCALATE）
- [ ] `ToolManifest` 现有所有工具的 `risk_level` 不改变（low 的保持 low，high 的保持 high），仅增加行为映射
- [ ] 现有全部测试通过

---

### R-STC04：参数级约束（参数值校验 + 上下文自动注入）

**优先级**：P2（建议）

**描述**：权限控制从"能不能调这个工具"扩展到"能调到什么范围"。支持在 `ToolManifest` 中声明参数级约束，由 `PolicyEngine` 在执行前校验并可选改写参数。

**当前痛点**：
- `PermissionGate._check_deny_list()` 只检查路径穿越（`..`），是硬编码的简单规则
- 无法表达"允许发邮件但只允许发给 @company.com"这类业务约束
- 无法自动注入上下文值（如自动把 `user_id` 替换为当前用户）

**验收标准**：
- [ ] 在 `mcp/tool_manifest.py` 中定义 `ParamConstraint` 数据类：
  - `param_name: str` — 要约束的参数名
  - `constraint_type: str` — `"whitelist"` | `"pattern"` | `"scope"` | `"deny_pattern"`
  - `constraint_value: Any` — 约束值
- [ ] `scope` 类型支持上下文变量自动注入：`$current_user`、`$current_tenant`、`$output_dir`、`$session_id`
- [ ] `pattern` 类型支持正则匹配（如 `r".*@company\.com$"`）
- [ ] `deny_pattern` 类型支持危险模式拒绝（如 `r"\.\."` 防路径穿越，替代硬编码 `_check_deny_list`）
- [ ] `PolicyEngine.apply_param_constraints()` 返回 `(allowed: bool, rewritten_params: dict, reason: str)`
- [ ] 为 `write_document`、`edit_document`、`export_document` 三个高风险文件工具添加默认 `ParamConstraint`（路径必须在 output_dir 下）
- [ ] 现有全部测试通过

---

### R-STC05：完整审计链路

**优先级**：P1（应该）

**描述**：将审计日志从"摘要记录"升级为"完整链路"：记录谁触发、何时触发、传了什么参数、策略评估结果、审批状态、执行了什么结果、是否隔离运行。

**当前痛点**：
- `_record_action_audit()` 只记录 `params_summary` 和 `result_summary`（摘要），非完整参数/结果
- 未记录 `policy_decision`（是自动放行还是人工批准）
- 未记录 `approval_id` 关联
- 高风险工具的完整参数和结果未脱敏存储

**验收标准**：
- [ ] `ActionAuditLogger` 新增 `record_full()` 方法，参数包含：
  - 谁：`user_id`、`agent_type`、`agent_id`
  - 何时：`requested_at`、`approved_at`、`executed_at`
  - 什么参数：`params_full: dict`（高风险工具脱敏后存储）
  - 策略决策：`policy_decision: str`（`"auto"` / `"policy_passed"` / `"approved"` / `"denied"` / `"escalated"`）、`policy_reason: str`
  - 审批：`approval_id`、`approval_status`
  - 结果：`result_summary`、`success`
  - 执行：`latency_ms`、`isolated: bool`
- [ ] 高风险工具（`risk_level` = high/critical）完整参数和结果脱敏后存入 `params_full` / `result_full`
- [ ] 低风险工具继续使用摘要模式（`record()` 现有方法，向后兼容）
- [ ] `PreExecutionPipeline` 在拒绝时也记录审计事件（`status = "blocked"`，`policy_decision = "denied"`）
- [ ] 现有全部测试通过

---

### R-STC06：高风险工具执行隔离（轻量方案）

**优先级**：P2（建议，可暂缓）

**描述**：对 `risk_level` = high/critical 的工具提供隔离执行保障。当前阶段采用**轻量方案**（严格参数约束 + 路径沙箱），不引入容器/子进程。

**当前痛点**：
- 所有工具在同一进程内 `await tool.handler(params, context)`，高风险工具无任何隔离
- 无法限制高风险工具的文件系统访问范围

**验收标准**：
- [ ] `MCPToolManager.call()` 中高风险工具执行前强制通过 `PreExecutionPipeline` 全部4层检查（不可跳过）
- [ ] 高风险工具执行结果在审计日志中标记 `isolated=False`（当前轻量方案无真正隔离，标记为 false 供未来升级）
- [ ] 设计并文档化未来容器隔离方案（`mcp/isolated_executor.py` 接口定义），本期不实现
- [ ] 现有全部测试通过

---

## 3. 优先级与依赖

```mermaid
graph TD
    STC01[R-STC01: 统一 PreExecutionPipeline<br/>（包含并扩展 R-SP05）]
    STC01 --> STC02[R-STC02: 策略引擎 PolicyEngine]
    STC01 --> STC03[R-STC03: 风险分级→动作映射]
    STC02 --> STC04[R-STC04: 参数级约束]
    STC01 --> STC05[R-STC05: 完整审计链路]
    STC03 --> STC06[R-STC06: 高风险隔离]
```

| 需求 | 优先级 | 依赖 | 预计工作量 |
|------|--------|------|-----------|
| R-STC01 | P0 | 无（R-SP05 被本需求 R-STC01 包含并扩展，合并执行） | 2d |
| R-STC02 | P0 | R-STC01 | 1.5d |
| R-STC03 | P1 | R-STC01 | 1d |
| R-STC04 | P2 | R-STC02 | 1d |
| R-STC05 | P1 | R-STC01 | 0.5d |
| R-STC06 | P2 | R-STC03 | 0.5d（仅设计+接口，不含容器实现） |

---

## 4. 成功度量

| 指标 | 当前值 | 目标值 |
|------|--------|--------|
| 工具执行前检查入口数 | 4 处（hook / is_tool_allowed / _requires_runtime_approval / PermissionGate） | 1 处（`PreExecutionPipeline.evaluate()`） |
| 审批管线数 | 2 套（PermissionGate + ApprovalLifecycleManager） | 2 套存储保持独立，但统一通过 Pipeline 第3层调用 |
| 风险分级是否驱动行为 | 否（`risk_level` 仅标注） | 是（`risk_level` → `RiskAction` 映射驱动授权路径） |
| Guardrail 是否接入执行链 | 否（`get_guardrails_for_tool()` 未被调用） | 是（Pipeline 第1层自动执行） |
| 参数级约束 | 无（仅硬编码路径穿越检查） | 有（声明式 `ParamConstraint`，支持 scope/pattern/whitelist） |
| 审计字段完整度 | 摘要模式（params_summary + result_summary） | 完整链路（who/when/params/decision/approval/result/isolated） |
| 最小权限粒度 | Agent 类型级（general/technical/review/code） | Agent 类型 + 用户 + 会话阶段 |

---

## 5. 不变更的范围

以下模块和管线在本需求中**保持不变**：

| 范围 | 说明 |
|------|------|
| `/permissions/*` API | 文件工具审批的 pending/approve/deny/replay 接口不变 |
| `/approvals/*` API | MCP 工具审批的接口不变 |
| `PermissionGate` 审批存储 | `_pending_approvals` 字典和超时策略不变 |
| `ApprovalLifecycleManager` 审批存储 | `_pending` 字典和生命周期管理不变 |
| `CircuitBreaker` | 熔断器属于运行时保护，非安全策略，保留在 `MCPToolManager.call()` 中 |
| 参数校验（`_validate_params_soft`） | 属于输入合法性校验，非安全策略，保留在 `MCPToolManager.call()` 中 |
| `_AGENT_TOOL_WHITELIST` | 保持向后兼容，逐步迁移到 `PolicyEngine` 的 `ToolGrant` 配置 |
| `ToolManifest` 现有字段 | `allowed_agents`、`allowed_channels`、`allowed_permission_levels` 等保持不变 |
| 模型层提示词 | 不在 system prompt 中做权限约束（核心原则：权限做在系统层，不做在提示词层） |
