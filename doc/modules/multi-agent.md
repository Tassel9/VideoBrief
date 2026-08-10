# 多智能体协作

日期：2026-07-28（更新：统一接入 AgentHarness）

本文档详解 DocFlow 的多智能体协作架构，包括 Critic 审查修订、Supervisor DAG 分解、SynthesisAgent 综合、ExecutionRouter 策略路由、Agent-as-Tool 和上下文隔离加固。

---

## 一、协作架构总览

```text
AgentHarness（唯一 Runtime，共享 run_id + CapabilitySnapshot）
  ├─ ExecutionRouter         两级复杂度评估 → direct / boundedReAct / planSolve
  ├─ SupervisorAgent         LLM 任务分解 + DAG 拓扑执行
  ├─ AgentPipeline           2-5 步顺序执行 + 上下文压缩 + Critic 审查
  ├─ CriticAgent             5 维度审查 + 修订闭环（最多 3 轮）
  ├─ SynthesisAgent          并行/DAG 结果 LLM 综合
  ├─ AgentTool               Agent 包装为 MCP Tool（深度 ≤2）
  ├─ AgentCard               Agent 能力卡片标准化
  ├─ CostTracker             Token 成本 + 预算告警
  ├─ PromptRegistry          YAML 版本化 prompt + 运行时 trace
  ├─ ContextPackage          统一上下文授权装配（R-MA11, 2026-07-03）
  │   ├─ ContextSection      每个 section 记录 source_type/scope/authorized_by/max_chars
  │   ├─ AgentContextPackage 按角色过滤 section（technical/review/general）
  │   └─ build_context_package() 统一构建入口
  ├─ Per-Agent Context Fork  run_parallel() 深复制 Request + 角色过滤上下文
  ├─ Evidence Extraction     从 ReAct tool trace 提取文档证据，修复 Critic 空证据
  └─ Session Policy          REQUIRE_SESSION_LINK_STRICT 严格模式
```

### 上下文隔离加固 (R-MA11, 2026-07-03)

Phase 0-6 全部落地：

| 特性 | 状态 | 说明 |
|---|---|---|
| AgentContextPackage | ✅ | 统一上下文授权装配模型（`agents/context_package.py`） |
| Per-Agent Context Fork | ✅ | `PARALLEL_AGENT_CONTEXT_FORK_ENABLED`，`copy.deepcopy` scratchpad |
| DAG Isolated 默认 | ✅ | hardening profile 推荐 `AGENT_HARNESS_DAG_EXECUTION_MODE=isolated` |
| Memory Scope Policy | ✅ | `MEMORY_SCOPE_POLICY_ENABLED=1` 默认启用 |
| Evidence 注入校准 | ✅ | 从 ReAct tool trace 提取文档证据给 Critic |
| Session 端点策略 | ✅ | `REQUIRE_SESSION_LINK_STRICT` 严格模式 |

production 仍按安全默认关闭；隔离 `docker-compose.dev.yml` 已开启 Context Package、Per-Agent Context Fork、DAG isolated、Memory Scope Policy 与严格 Session Link，用于运行态和泄漏回归。开发启用不等于完整 Agent Registry、handoff、冲突所有权或补偿回滚体系已完成。

---

## 二、CriticAgent — 回答质量审查

### 2.1. 审查维度

| 维度 | 检查内容 |
|---|---|
| 完整性 | 是否完整回答用户问题，有无遗漏关键信息 |
| 准确性 | 事实是否正确，引用来源是否匹配 |
| 安全性 | 是否包含不安全或违规内容 |
| 格式 | 输出格式是否符合要求 |
| 引用 | sources 引用是否准确可追溯 |

### 2.2. 审查-修订闭环

```text
主 Agent 生成回答
  → CriticAgent 审查（5 维度评分）
  → 分数低于阈值 → 返回修订建议
  → 主 Agent 修订回答
  → CriticAgent 再审查
  → 最多 3 轮，超限熔断
  → 输出最终回答 + 审查 trace
```

### 2.3. 启用

```bash
CRITIC_ENABLED=1
```

---

## 三、SupervisorAgent — 任务分解

### 3.1. 工作流程

```text
用户复杂请求
  → SupervisorAgent 分析
  → LLM 分解为子任务列表
  → 构建 DAG（依赖关系）
  → 拓扑排序
  → 检测环（有环则拒绝）
  → 并行/串行分派子任务
  → 收集结果
  → SynthesisAgent 综合（可选）
```

### 3.2. DAG 执行

支持并行执行无依赖的子任务，串行执行有依赖的子任务。支持取消操作。

### 3.3. 启用

Supervisor 不再由全局 `SUPERVISOR_ENABLED` 开关控制。`ExecutionRouter` 选择 `planSolve` 时，由 `AgentHarness` 在同一 Run 中按需创建 Supervisor；显式测试或嵌入场景也可调用 `AgentHarness.enable_supervisor()`。

---

## 四、ExecutionRouter — 策略路由

### 4.1. 两级复杂度评估

| 级别 | 评估方式 | 输出 |
|---|---|---|
| 规则引擎 | 关键词、问题长度、工具需求 | 初步复杂度分 |
| LLM 评分 | 语义理解 | 精细复杂度分 |

### 4.2. 三策略路由

| 策略 | 适用场景 | 行为 |
|---|---|---|
| `direct` | 简单问答 | 直接 LLM 调用，不走 ReAct |
| `boundedReAct` | 中等复杂度 | 带步数上限的 ReAct 循环 |
| `planSolve` | 复杂任务 | Supervisor 分解 + DAG 执行 |

### 4.3. 降级

无 LLM client 时自动降级到 `boundedReAct`。

---

## 五、AgentPipeline — 顺序流水线

2-5 步顺序执行，支持：

- 上下文压缩（truncate / key_points）
- 可选 Critic 审查
- 提前终止条件

```text
Step 1 → Step 2 → ... → Step N
   ↓         ↓              ↓
 压缩       Critic        输出
```

---

## 六、SynthesisAgent — 结果综合

并行或 DAG 执行的多个结果，由 LLM 综合为单一结构化报告。

```text
子任务 1 结果 ─┐
子任务 2 结果 ─┼→ SynthesisAgent（LLM）→ 综合报告
子任务 3 结果 ─┘
```

特性：

- 单 Agent 穿透优化（结果仅 1 个时跳过 LLM）
- LLM 失败降级拼接
- 简单关键词矛盾检测

启用：

```bash
SYNTHESIS_ENABLED=1
```

---

## 七、Agent-as-Tool

### 7.1. AgentTool

将 Agent 包装为标准 MCP Tool，`_call_llm()` 支持 `tools` 参数。

```python
# 注册 Agent 为工具
harness.enable_agent_tools()
```

### 7.2. 深度保护

调用深度 ≤2。防止 Agent 工具调用 Agent 工具形成无限递归。

### 7.3. Agent Card

`AgentCard` / `AgentSkill` 数据类描述 Agent 能力：

- `GET /a2a/agent-cards` — 列出所有 Agent 卡片
- `GET /a2a/agent-card/{type}` — 查询指定 Agent

---

## 八、CostTracker — 成本追踪

### 8.1. 数据模型

| 记录类型 | 内容 |
|---|---|
| `LLMCallRecord` | model、input_tokens、output_tokens、cost |
| `RequestCost` | 单次请求的总 cost、各模型用量 |

### 8.2. 保护机制

- 单请求 Token 超限保护
- 日预算告警

---

## 九、PromptRegistry — Prompt 版本管理

详见 `config/prompts/*.yaml`。特性：

- YAML 版本化模板（version、source、changelog、git_sha）
- 内置 fallback
- 版本选择与列表
- 生产严格模式（`PROMPT_STRICT_MODE=1` 必须绑定 git_sha）

Agent 注册：`BaseAgent.set_prompt_registry(prompt_registry, version="v1.0")`

---

## 十、环境变量总览

| 变量 | 默认值 | 说明 |
|---|---|---|
| `AGENT_HARNESS_DAG_EXECUTION_MODE` | `inline` | Supervisor DAG 执行模式；hardening profile 使用 `isolated` |
| `CRITIC_ENABLED` | 0 | Critic 审查 |
| `ROUTER_ENABLED` | 1 | ExecutionRouter；复杂任务按需创建 Supervisor |
| `SYNTHESIS_ENABLED` | 0 | Synthesis 综合 |
| `AGENT_TOOLS_ENABLED` | 0 | Agent-as-Tool |
| `PROMPT_STRICT_MODE` | 0 | Prompt 严格模式 |
| `PROMPT_REQUIRE_VERSION_BINDING` | 0 | 版本绑定强制 |

---

## 十一、相关文档

| 文档 | 说明 |
|---|---|
| [MULTI_AGENT_COLLABORATION_REQUIREMENT.md](../requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md) | 多智能体需求 |
| [MULTI_AGENT_COLLABORATION_PLAN.md](../plans/MULTI_AGENT_COLLABORATION_PLAN.md) | 实施方案 |
| [agent-framework.md](agent-framework.md) | Agent 框架基座 |
| [AGENT_HARNESS_OPERATIONS_RUNBOOK.md](../AGENT_HARNESS_OPERATIONS_RUNBOOK.md) | Harness 验证、发布与回滚 |
| [tool-framework.md](tool-framework.md) | 工具框架 |
