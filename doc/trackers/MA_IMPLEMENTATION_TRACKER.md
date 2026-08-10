# DocFlow 多智能体协作增强 — 实施跟踪

日期：2026-07-28（新增 EvidenceBoard 框架无关协作路径工程完成记录；正式 Shadow/Canary 门禁待执行）

> 文档定位：跟踪 `MULTI_AGENT_COLLABORATION_PLAN.md` 的实施进度，记录每一步的完成状态、遇到的问题和决策。
> 何时阅读：每次继续开发前，先看本文档了解当前进度和下一步。

---

## 1. 总体进度

| Phase | 编号 | 需求 | 状态 | 完成日期 |
|-------|------|------|------|---------|
| **Phase 0** | — | 目录拆分 + 基线评测 + 文档体系 | 🟢 拆分已完成 | 2026-06-10 |
| Phase 1 (P0) | R-MA01 | Critic-Reviewer 质量把关 | 🟢 已完成 | 2026-06-10 |
| Phase 1 (P0) | R-MA02 | LLM Supervisor 任务分解 | 🟢 已完成 | 2026-06-10 |
| Phase 1 (P0) | — | Orchestrator 集成 | 🟢 已完成 | 2026-06-10 |
| Phase 1 (P0) | — | 单元测试 + 集成测试 | 🟢 已完成 | 2026-06-10 |
| Phase 2 (P1) | R-MA04 | ExecutionRouter | 🟢 代码已完成 | 2026-06-10 |
| Phase 2 (P1) | R-MA03 | Agent Pipeline | 🟢 代码已完成 | 2026-06-10 |
| Phase 2 (P1) | R-MA07 | 流式响应反馈 | 🟢 代码已完成 | 2026-06-10 |
| Phase 2 (P1) | R-MA08 | Token 成本追踪 | 🟢 代码已完成 | 2026-06-10 |
| Phase 2 (P1) | — | Prompt 版本管理 | 🟢 已完成（运行时接入 + 生产绑定） | 2026-06-25 |
| Phase 3 (P2) | R-MA05 | Agent-as-Tool | 🟢 已完成 | 2026-06-10 |
| Phase 4 (P3) | R-MA06 | Agent Card 标准化 | 🟢 已完成 | 2026-06-10 |
| **R-SYN** | R-MA09 | SynthesisAgent + 集成 | 🟢 已完成 | 2026-06-10 |
| **R-MA05 补充** | — | enable_agent_tools + BaseAgent._agent_tools | 🟢 已完成 | 2026-06-10 |
| **全部阶段** | — | **单元测试** | 🟢 640 passed, 9 subtests passed | 2026-06-12 |
| — | R-MA10 | 子 Agent 上下文隔离 | 🟢 已完成并纳入统一加固 | 历史实现已由 `../requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` 和 `../plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` 接管；18 条新增测试，后端全量 640 passed |
| — | R-MA11 | 多 Agent 上下文隔离加固 | 🟢 已完成 | 2026-07-03；详见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` / `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md`。Phase 0-6 全部落地，47 项核心隔离测试通过。 |
| — | R-MA13 | 并发一致性与冲突控制协议 | 🟡 EvidenceBoard 已实现，legacy DAG 未回填 | 新路径已通过 WorkItem CAS、lease fencing、Artifact 不可变版本和 ReviewDecision 解决；现有 Supervisor/DAG 不继续扩展为新协作主路径，是否回填仅按兼容需求决定。详见 EvidenceBoard 需求/计划。 |
| **R-SR** | R-SR01~05 | Agent 自我反思增强 | 🟢 已完成 | 2026-07-03；R-SR01 逻辑一致性第 6 维度 + R-SR02 确定性规则评估层 + R-SR03 回退择优 + R-SR04 Supervisor 质量门禁 + R-SR05 可配置化。全量 1203 passed。详见 `SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md` / `SELF_REFLECTION_ENHANCEMENT_PLAN.md` |
| **EBC Core** | R-EBC01~11 | EvidenceBoard、WorkItem claim、Artifact/Review、Coordinator、HITL 恢复 | 🟢 核心工程完成 | 2026-07-28；不依赖 DAGExecutor 完成动态 `WorkItem → claim → ArtifactRevision → ReviewDecision → Synthesis → adoption`，包含 CAS/lease fencing、per-consumer delivery、权限隔离与恢复门禁。开发默认 Shadow，生产 disabled。 |
| **EBC Release** | R-EBC12~13 | 轨迹评测、正式 Shadow、Canary、Enforce | 🔵 集成就绪、运行证据待完成 | Router/API/SSE/UI、指标与四级 mode 已接入；尚未形成正式 Shadow 样本报告，未启用 Canary/生产默认路径，legacy DAG 保留为兼容回退。验证：后端 1776 passed；前端 45 passed + lint/build。 |

## 2. Phase 0 — 目录拆分

### 2.1 完成内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/__init__.py` | **新增** | 向后兼容重导出；Phase 1 模块用 try/except 渐进引入 |
| `agents/types.py` | **新增** | `AgentType`、`Strategy` 枚举（Phase 2 预置） |
| `agents/base.py` | **新增** | `BaseAgent`、`AgentResponse`、`AgentStats`、`Request`、`OrchestratorResult` |
| `agents/general_agent.py` | **新增** | `GeneralAgent`（从原文件提取） |
| `agents/technical_agent.py` | **新增** | `TechnicalAgent`（从原文件提取） |
| `agents/review_agent.py` | **新增** | `ReviewAgent`（从原文件提取） |
| `agents/orchestrator.py` | **新增** | `AgentOrchestrator`（从原文件提取 + Phase 1 增强） |
| `agents/agent_orchestrator.py` | **保留** | 原文件未删除，保持所有现有 import 路径不受影响 |

### 2.2 向后兼容验证

- ✅ `from agents.agent_orchestrator import AgentOrchestrator, Request` — 原路径可用
- ✅ `from agents.base import BaseAgent, ...` — 新路径可用
- ✅ `from agents.orchestrator import AgentOrchestrator` — 新路径可用
- ✅ `python -m compileall api agents core mcp memory evaluation storage workers scripts tests -q` — 全量编译通过

---

## 3. Phase 1 (P0) — 代码实施详情

### 3.1 R-MA01: CriticAgent

| 文件 | 内容 |
|------|------|
| `agents/json_utils.py` | `_safe_parse_json()` — LLM JSON 输出容错解析（7 层策略） |
| `agents/critic_agent.py` | `CriticAgent`、`CriticResult`、`CriticIssue`、`_should_skip_critic()` |

**关键设计决策**：
- CriticAgent **不继承** BaseAgent，只做结构化判定，不生成内容
- 跳过条件：GREETING / 消息 < 10 字符 / 用户明确要求不审查 / 纯事实短查询
- LLM 调用失败或 JSON 解析失败时 **降级为通过**（不阻塞用户）
- 跨请求熔断：连续 `CRITIC_CONSECUTIVE_FAIL=3` 次不通过 → 自动禁用 Critic

**当前状态**：
- [x] `tests/test_critic_agent.py` 单元测试已覆盖核心审查、降级、熔断和 PromptRegistry system prompt 注入。
- [x] system prompt 已迁移到 `config/prompts/critic.yaml`，并通过 PromptRegistry 在运行时加载。
- [ ] Monitor 指标 `critic_pass_rate` 接入。

### 3.2 R-MA02: SupervisorAgent + DAGExecutor

| 文件 | 内容 |
|------|------|
| `agents/supervisor_agent.py` | `SupervisorAgent`、`TaskPlan`、`SubTask`、`DAGExecutor`、`TaskResult`、`DAGResult` |

**关键设计决策**：
- Supervisor 负责 Agent 间任务分解（"谁做什么"），ReAct 负责 Agent 内工具调用（"怎么做"）
- JSON 解析失败 → 降级到 `TaskPlan.fallback_single_agent()`（等效于原关键词路径）
- DAGExecutor 支持：拓扑排序 + 环检测、层级并行、取消传播、三种 on_failure 策略
- `mode="direct"` 时跳过 ReAct 工具循环，直接用 instruction 作为 prompt

**当前状态**：
- [x] `tests/test_supervisor_agent.py` 单元测试已覆盖任务分解、降级、DAG 执行和 PromptRegistry system prompt 注入。
- [x] system prompt 已迁移到 `config/prompts/supervisor.yaml`，并通过 PromptRegistry 在运行时加载。
- [ ] Monitor 指标 `supervisor_decompose_count`、`supervisor_avg_tasks`、`supervisor_fallback_rate` 接入。

### 3.3 Orchestrator 集成

`agents/orchestrator.py` 增强内容：

| 方法/属性 | 说明 |
|-----------|------|
| `enable_critic(model?)` | 启用 Critic-Reviewer（默认不启用，按需激活） |
| `enable_supervisor(model?)` | 启用 LLM Supervisor（默认不启用，按需激活） |
| `disable_critic()` | 禁用 Critic（熔断/手动恢复） |
| `_review_and_revise()` | 带 Critic 审查的 Agent 执行闭环（最多修订 CRITIC_MAX_REVISIONS 次） |
| `run(use_supervisor=, evidence_chunks=, cancel_event=)` | 增强版主入口，可选 Supervisor 路径 |
| `_run_with_supervisor()` | Supervisor 分解 → DAG 执行 → 结果合并 |

**向后兼容**：
- `orchestrator.run(req)` — 完全兼容，行为不变（Critic 和 Supervisor 默认不启用）
- 现有测试和 API 端点无需任何修改

---

## 4. 下一步执行顺序

| 优先级 | 任务 | 预估工作量 | 状态 |
|--------|------|-----------|------|
| ✅ 1 | 创建 `tests/test_critic_agent.py`（C01-C07） | 2h | 🟢 已完成 |
| ✅ 2 | 创建 `tests/test_supervisor_agent.py`（S01-S08 + O01-O03） | 3h | 🟢 已完成 |
| ✅ 3 | 创建 `tests/test_orchestrator_ma.py`（O01-O03 全链路） | 2h | 🟢 已合并入 test_supervisor_agent.py |
| ✅ 4 | 运行 `python -m pytest tests/ -v` 验证无回归 | 0.5h | 🟢 640 passed |
| ✅ 5 | `api/main.py` 启用 Critic + Supervisor（可选，按需） | 0.5h | 🟢 已完成 |
| ✅ 6 | R-SYN / R-MA09：创建 `agents/synthesis_agent.py` + 集成到 Orchestrator | 4-6h | 🟢 已完成 |
| ✅ 7 | R-MA05 补充集成：`enable_agent_tools()` + `BaseAgent._agent_tools` + function calling 链路 | 2-3h | 🟢 已完成 |
| � 8 | Phase 2 组件集成启用（ExecutionRouter / AgentPipeline / CostTracker / SSE） | 2h | 代码已完成，已全部启用 |
| ⚪ 9 | P1.0 基线评测 | 4h | 待实施 |

---

## 5. 变更记录

| 日期 | 变更内容 |
|------|---------|
| 2026-06-10 | Phase 0 目录拆分完成：7 个新文件，全量编译通过，向后兼容验证通过 |
| 2026-06-10 | Phase 1 R-MA01 CriticAgent 代码完成：`critic_agent.py` + `json_utils.py` |
| 2026-06-10 | Phase 1 R-MA02 SupervisorAgent + DAGExecutor 代码完成：`supervisor_agent.py` |
| 2026-06-10 | Phase 1 Orchestrator 集成完成：`enable_critic()` / `enable_supervisor()` / `_review_and_revise()` / 增强版 `run()` |
| 2026-06-10 | Phase 2 R-MA04 ExecutionRouter 完成：`execution_router.py`（两级评估 + 三策略路由）|
| 2026-06-10 | Phase 2 R-MA03 AgentPipeline 完成：`pipeline.py`（顺序流水线 + 上下文压缩 + 提前终止）|
| 2026-06-10 | Phase 2 R-MA08 CostTracker 完成：`cost_tracker.py`（Token 记录 + 预算告警 + 超限保护）|
| 2026-06-10 | Phase 2 PromptRegistry 完成：`prompt_registry.py` + `config/prompts/*.yaml`（YAML 版本管理 + 内置 fallback）|
| 2026-06-10 | Phase 2 R-MA07 SSE 流式端点完成：`POST /chat/stream` + `POST /documents/chat/stream` |
| 2026-06-10 | Phase 2 Orchestrator 集成：`enable_router()` / `enable_pipeline()` / `enable_cost_tracker()` / `run_with_router()` |
| 2026-06-10 | Phase 3 R-MA05 Agent-as-Tool 完成：`agent_tool.py`（Agent→Tool 包装 + 深度保护 + MCP 兼容）|
| 2026-06-10 | Phase 4 R-MA06 Agent Card 完成：`agent_card.py` + `GET /a2a/agent-card/{type}` + 预置卡片 |
| 2026-06-10 | Phase 2-4 单元测试完成：`test_phase2.py`（22 条）+ `test_phase3_4.py`（17 条），全量 152 passed |
| 2026-06-10 | R-MA05 状态复核：`agent_tool.py` 代码和单元测试已完成；Orchestrator 集成（`enable_agent_tools()`）和 function calling 触发链路待 P2 补充 |
| 2026-06-10 | R-SYN / R-MA09 计划确认：`synthesis_agent.py` 未开始，详细方案见 `SYNTHESIS_AGENT_AND_AGENT_AS_TOOL_PLAN.md` |
| 2026-06-10 | **R-SYN / R-MA09 完成**：`synthesis_agent.py`（200+ 行）、Orchestrator 集成（`enable_synthesis()`、修改 `run_parallel()` 和 `_run_with_supervisor()`）、`test_synthesis_agent.py`（20 条测试） |
| 2026-06-10 | **R-MA05 补充集成完成**：`enable_agent_tools()`、`BaseAgent._agent_tools` + `register_agent_tool()`、`_call_llm()` 增加 `tools` 参数；`api/main.py` 增加 `CRITIC_ENABLED`/`SUPERVISOR_ENABLED`/`SYNTHESIS_ENABLED`/`AGENT_TOOLS_ENABLED` 环境变量控制 |
| 2026-06-10 | **文档同步更新**：`IMPLEMENTATION_TRACKER.md`、`MA_IMPLEMENTATION_TRACKER.md` 状态更新；全量 395 条测试 PASS |
| 2026-06-10 | **Phase 1 TP (P0) 完成**：LLM 自主工具使用闭环 — R-TP01 (Function Calling 基础设施)、R-TP02 (Agent 内 ReAct 循环)、R-TP03 (工具层与 Agent 层统一)。详见 `TOOL_USE_AND_PLANNING_PLAN.md`。新增 37 条单元测试全部通过。 |
| 2026-06-10 | **测试修复与回归验证**：修复 19 个测试失败（DAGExecutor asyncio 延迟初始化、FakeToolManager.call() 补 context 参数、trim_rag_context 测试数据去重问题、document_chat 测试 ReAct 模式兼容），全量 395 passed ✅ |
| 2026-06-12 | **R-MA10 / Subagent 上下文隔离完成**：新增 `agents/subagent.py`，接入 `AgentTool(isolated=True)`、`DAGExecutor(execution_mode="isolated")`、父级只读缓存和结构化失败码；`tests/test_subagent.py` 18 passed，后端全量 640 passed + 9 subtests passed。 |
| 2026-06-25 | **Prompt 版本管理运行时接入完成**：`BaseAgent`、`CriticAgent`、`SupervisorAgent`、`ExecutionRouter` 接入 PromptRegistry；`PromptSelection` 记录版本元数据；`route_trace["prompts"]` 暴露模板版本；新增 `PROMPT_STRICT_MODE` / `PROMPT_REQUIRE_VERSION_BINDING` 生产约束；高相关回归 150 passed，后端全量 962 passed, 1 skipped。 |
| 2026-07-03 | **R-MACI Phase 0-2 落地**：新增 `agents/context_package.py`（AgentContextPackage + ContextSection + SectionBuilder）；新增 `tests/test_context_package.py`（24 条）+ `tests/test_parallel_agent_isolation.py`（7 条）；`orchestrator.py` 增加 `_fork_request_for_agent()` 和 `PARALLEL_AGENT_CONTEXT_FORK_ENABLED` feature flag；`.env.example` 增加 hardening profile 配置块。全量 126 passed。 |
