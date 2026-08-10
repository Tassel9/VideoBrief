# DocFlow 文档入口

日期：2026-07-28（最后更新：候选态知识自更新闭环完成并通过后端全量单测）

本文档是 `doc/` 目录的阅读入口和维护规则。后续接手项目时，先读这里，再按问题进入对应文档。

## 最新同步

- 2026-07-28：**“知识提取—规范校验—效果验证”candidate-only MVP 已完成**。新增幂等 Experience Ledger、证据优先 Outcome Resolver、Git diff Candidate、八项 Wiki Checker、版本化 STAGED Wiki/Claim/source refs、独立 tenant-scoped Wiki 检索，以及 Document-only / Document+Wiki 成对 Eval 和服务层自动回滚。FastAPI、runtime capability、Compose 与可复现 demo 已同步；专项 `11 passed`，后端全量 `1847 passed, 1 skipped, 9 subtests passed`。主 Docker 镜像已重建，容器内 MySQL demo 为 `keep_staged / scope_leakage=0`。当前不自动发布 ACTIVE，也不注入在线 Memory/Wiki。详见 [模块说明](modules/knowledge-evolution.md)、[结果记录](analysis/KNOWLEDGE_EVOLUTION_RESULT.md)、[需求](requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md) 和 [计划](plans/AGENT_SELF_EVOLUTION_PLAN.md)。
- 2026-07-28：**旧 RAG 基线已删除，SAG + MySQL 四臂重测完成但未通过生产门禁**。100 case 中 `policy_control / sag_vector / sag_multi` Recall@5 为 `0.9800 / 0.9850 / 0.9750`；SAG Vector 相对同策略控制臂综合宏指标 `-2.40pp`，SAG Multi `+1.04pp` 且 P95 `6140.54ms`。跨租户投毒探针通过，但稳定性仅 1 次，共享 entity 派生数据 GC 也未闭环。生产保持 `disabled`。详见 [完整结果](analysis/SAG_RAG_QUALITY_RESULT.md)、[迁移需求](requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md)、[实施计划](plans/SAG_MYSQL_RAG_MIGRATION_PLAN.md) 和 [运维手册](SAG_MYSQL_OPERATIONS_RUNBOOK.md)。
- 2026-07-28：**Agent Harness 核心工程已完成，生产 Shadow/Canary 待执行**。`agents/harness/runtime.py` 现为唯一 Agent Runtime，Direct/ReAct/Router/Supervisor/EvidenceBoard 共享 canonical `run_id` 与 CapabilitySnapshot；旧 Orchestrator、Hook、`/permissions/*`、`/approvals/*`、旧开关及兼容脚本已删除。类型化 Middleware 覆盖 Run/Model/Tool/Checkpoint/Interrupt/Resume，安全事件 fail-closed；durable HITL、记忆 namespace、白名单迁移规划、EvalRegistry/ImpactAnalyzer/隔离 Runner/GateDecision 和 Docker 退役扫描均已接入。后端全量为 `1829 passed, 1 skipped, 9 subtests passed`。这不等于真实流量门禁通过：P95/成本基线、Shadow/Canary、签名镜像回滚演练及物理旧存储处置仍待执行。详见 [需求](requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md)、[计划](plans/AGENT_HARNESS_UPGRADE_PLAN.md)、[退役清单](analysis/AGENT_HARNESS_RETIREMENT_MANIFEST.md) 和 [运维手册](AGENT_HARNESS_OPERATIONS_RUNBOOK.md)。
- 2026-07-28：**EvidenceBoard 多 Agent 协作核心工程已完成，开发环境默认 Shadow，生产仍保持 disabled**。CoordinatorAgent 维护 RunGoal/ProgressLedger 并按已采纳结果动态创建 WorkItem，专业 Agent 原子 claim 并发布绑定 EvidenceRef 的版本化 ArtifactRevision，Reviewer fail-closed，最终仅由 Coordinator 采纳指定版本。该能力现作为 AgentHarness 的复杂任务 Strategy，沿用同一 run_id/CapabilitySnapshot；旧自动执行引擎 fallback 已删除，失败 Run 只能在原 run_id 恢复或人工处置。正式 Shadow 样本报告、Canary 和生产默认切换尚未执行。详见 [需求](requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md)、[计划](plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md)、[运维手册](EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md) 和 [Tracker](IMPLEMENTATION_TRACKER.md)。
- 2026-07-14：**Agent 结构化 Trace 统一升级需求与计划已定稿，代码未实施**。目标以 `TraceRun / TraceStep / TraceEvent` 替代分散 Trace 存储，使用结构化决策摘要而非原始 reasoning/CoT，统一父子步骤、事件顺序、Token/成本、完整性和权限视图；生产采用备份、dry-run、迁移校验和一次性直接切换，不长期双写。详见 [STRUCTURED_AGENT_TRACE_REQUIREMENT.md](requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md) 和 [STRUCTURED_AGENT_TRACE_PLAN.md](plans/STRUCTURED_AGENT_TRACE_PLAN.md)。
- 2026-07-15：**多格式文档与自进化 RAG Release 评测已执行，门禁未通过**。同源 600 case 的 Paired Candidate 相对 Control 宏平均提升 `0.78` 个百分点，95% CI 下界大于 0，但未达到 `2` 个百分点晋级线；OCB 100 case 真实 XLSX 链路成功 35/39 文件，语义答案准确率 `0.3148`、忠实度 `0.7379`。R-SE00 Treatment 的 Precision@5 `0.2420`、Context Precision@5 `0.2980` 仍未过线。新增 XLSX cell/block/text/worksheet XML 预算、稳定非重试错误、同文件失败复用和 rubric/Judge 分列；XLSX/扫描 PDF/RAG Candidate 继续默认关闭。其余五个公开集受显式许可证门禁阻塞，Paired 147 条与 OCB 29 条人工复核队列尚未签字。详见 [DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md](requirements/DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md)、[DOCUMENT_RAG_BENCHMARK_PLAN.md](plans/DOCUMENT_RAG_BENCHMARK_PLAN.md) 和 [Tracker](trackers/DOCUMENT_RAG_BENCHMARK_TRACKER.md)。
- 2026-07-14：**Human-in-the-loop Core Phase 0-3 已完成工程落地，默认关闭等待发布门禁**。新增 durable Run/Checkpoint/Gate/Grant/Control/Event/Ledger/Feedback、加密 checkpoint 与 artifact、确定性风险策略、原 Agent Run 恢复、多阶段职责分离、统一异步 API/SSE、legacy 202 adapter、Gate Card 与 TaskPanel。2026-07-28 已补候选态 Evolution Store/Validation/STAGED Wiki，但 HITL Promotion、DAG 增量 replan、ACTIVE 发布与生产 Shadow→Canary 尚未完成，对应在线 flags 保持关闭。详见 [HUMAN_IN_THE_LOOP_REQUIREMENT.md](requirements/HUMAN_IN_THE_LOOP_REQUIREMENT.md) 和 [HUMAN_IN_THE_LOOP_PLAN.md](plans/HUMAN_IN_THE_LOOP_PLAN.md)。
- 2026-07-14：**Agent 自进化首个切片 R-SE00 工程链路已完成，发布门禁未通过（历史快照）**。新增共享 `RagRetrievalPolicy`、`doc_search` 的 disabled/shadow/enforce、无正文检索 Trace、service-path 100 case、5 次稳定性、索引/代码指纹、缓存版本隔离和逐 case Diff。当时的 Treatment Recall@5 0.9900、Precision@5 0.2420；旧报告已于 2026-07-28 删除，不再作为现行基线。详见 [AGENT_SELF_EVOLUTION_REQUIREMENT.md](requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md)、[AGENT_SELF_EVOLUTION_PLAN.md](plans/AGENT_SELF_EVOLUTION_PLAN.md) 和 [新四臂结果](analysis/SAG_RAG_QUALITY_RESULT.md)。
- 2026-07-03：**R-HSR01~08 结构化+非结构化混合检索 Phase 1-2 落地**。新增 `mcp/data_source_router.py`（数据契约）、`mcp/database_query.py`（Text-to-SQL+MCP 协议执行）、`mcp/hybrid_fusion.py`（融合 prompt）、`mcp/sql_guard.py`（SQL 安全校验）、`config/query_routing.yaml`（路由规则）。`mcp/tool_router.py` 新增 `route_data_source()` 三路路由，`agents/base.py` 新增 `_try_hybrid_retrieval()` 并行编排，`api/main.py` 注册 `database_query` 工具，`mcp/mcp_registry.py` 新增 `server_type` 字段。验证：新增 50 tests，全量 1360 passed, 0 新增回归。详见 [HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md](requirements/HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md) 和 [HYBRID_STRUCTURED_RETRIEVAL_PLAN.md](plans/HYBRID_STRUCTURED_RETRIEVAL_PLAN.md)。
- 2026-07-03：**R-KCR01~06 知识冲突处理全链路 Phase 1/2/3 全部完成**。新增 `mcp/conflict_detector.py`（Layer1 规则 + Layer2 LLM 冲突检测器）、`scripts/backfill_doc_metadata.py`、`scripts/audit_knowledge_base.py`。`mcp/document_knowledge_base.py` 新增 `_validate_metadata_contract`/`_apply_authority_boost` 加权检索；`mcp/knowledge_base.py` 复用同上。`agents/base.py` 新增冲突感知 Prompt 指令。`agents/synthesis_agent.py` 的 `SynthesisResult` 新增 `conflict_report` 字段。验证：新增 41 tests，全量 1310 passed, 0 新增回归。详见 [KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md](requirements/KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md) 和 [KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md](plans/KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md)。
- 2026-07-03：**R-DL01~05 Agent 死循环防护体系全部完成 (Phase A/B/C)**。新增 `agents/dead_loop_detector.py`（4 条规则 ReAct 循环死循环检测器）、`agents/escalation.py`（人工接管管理器）。`agents/types.py` 新增 `TerminationReason` 枚举（9 种终止原因）。`agents/base.py` 的 `AgentResponse` 新增 `termination_reason` 字段 + `__post_init__` 向后兼容推导，`_handle_react` 集成检测/升级/硬上限检查。`mcp/tool_manager.py` 的 `max_retries` 默认值 0→1。验证：120 直接相关测试通过，全量 1234/1252 passed。详见 [AGENT_DEAD_LOOP_PREVENTION_REQUIREMENT.md](requirements/AGENT_DEAD_LOOP_PREVENTION_REQUIREMENT.md) 和 [AGENT_DEAD_LOOP_PREVENTION_PLAN.md](plans/AGENT_DEAD_LOOP_PREVENTION_PLAN.md)。
- 2026-07-03：**R-LT01~04 跨天长任务 Phase 1 步骤持久化与断点恢复已完成**。新增 `agent_task_steps` 表 + `AgentTaskStep`/`ResumeContext`/`IdempotencyResult` 数据类 + 步骤 CRUD + `TaskStatus.PAUSED` + pause/resume。`BaseAgent` 新增 `inject_task_manager()` + `_begin_react_step()`/`_complete_react_step()` 步骤持久化钩子，`_handle_react` 接受可选 `task_id`。`BackgroundRunner._execute_task()` 新增断点恢复（`get_resume_context` + 崩溃残留处理 + 幂等检查）+ `build_resume_messages()`。验证：新增 32 tests，全量 1234 passed 0 新增回归。详见 [LONG_RUNNING_TASK_REQUIREMENT.md](requirements/LONG_RUNNING_TASK_REQUIREMENT.md) 和 [LONG_RUNNING_TASK_PLAN.md](plans/LONG_RUNNING_TASK_PLAN.md)。
- 2026-07-03：**R-SR01~05 Agent 自我反思增强全部完成 (Phase A/B/C)**。新增 `agents/rule_evaluator.py`（6 条内置确定性规则 + YAML 配置）、`config/critic_rules.yaml`、`config/critic_profiles.yaml`（4 种评估方案 + 热加载）。`CriticAgent` 新增第 6 审查维度 `logical_consistency` + `profile` 参数 + `_refresh_profile()` 热加载。`Orchestrator._review_and_revise()` 新增版本跟踪 + `best_of` 择优回退。`DAGExecutor` 新增 `quality_gate` 参数。验证：全量 1203 passed。详见 [SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md](requirements/SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md) 和 [SELF_REFLECTION_ENHANCEMENT_PLAN.md](plans/SELF_REFLECTION_ENHANCEMENT_PLAN.md)。
- 2026-07-03：**R-MA11 多 Agent 上下文隔离加固已完成 (Phase 0-6)**。新增 `agents/context_package.py`（AgentContextPackage/ContextSection/SectionBuilder 统一上下文授权装配模型），`orchestrator.py` 增加 per-agent Request fork + ReAct 证据提取，`api/main.py` 增加 `REQUIRE_SESSION_LINK_STRICT` 严格模式，`MEMORY_SCOPE_POLICY_ENABLED` 默认启用。验证：47 项核心隔离测试通过。详见 [MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md](requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md) 和 [MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md](plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md)。
- 2026-06-26：记忆架构术语与分层精修需求与计划文档已创建。核心问题诊断：① `conversation_memory.py` 中的"工作记忆"实际是短期记忆，与 `context_builder.py` 注释中的三层定义冲突；② 缺少陈述性记忆（确定性 KV）与程序性记忆（语义检索）的差异化策略。详见 [MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md](requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md) 和 [MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md](plans/MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md)。代码尚未改动，待文档 review 通过后进入 Phase A 实施。
- 2026-06-25：Provider Prompt Caching 的 Phase 0-5 工程能力已实施。当前支持 OpenAI cached token 与 Anthropic cache read/create token 解析、generation trace 指标、hash-only prompt fingerprint，以及 OpenAI/Anthropic 主动缓存参数的显式开关；`.env.example` 和 `docker-compose.yml` 默认只观测不主动注入。验证：专项 + 相关回归 18 passed，扩展受影响回归 92 passed，后端全量 `.venv\Scripts\python.exe -m pytest -q` -> 980 passed, 1 skipped，前端 `npm test` -> 41 passed，`npm run build` 通过；命中率优化和线上 A/B 仍待真实流量评估。详见 [PROMPT_CACHING_REQUIREMENT.md](requirements/PROMPT_CACHING_REQUIREMENT.md)、[PROMPT_CACHING_PLAN.md](plans/PROMPT_CACHING_PLAN.md) 和 [PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md)。
- 2026-06-25：Prompt 模板治理已从“YAML 可读取”升级为运行时接入。`PromptRegistry` 现在给基础 Agent、Critic、Supervisor、ExecutionRouter 提供版本化 system prompt，并把 `version/source/changelog/git_sha` 写入 `route_trace["prompts"]`；生产发布可通过 `PROMPT_STRICT_MODE` 和 `PROMPT_REQUIRE_VERSION_BINDING` 禁止无 changelog / 无代码 SHA / `latest` 版本。详见 [PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md) 和 [MULTI_AGENT_COLLABORATION_PLAN.md](plans/MULTI_AGENT_COLLABORATION_PLAN.md#92-prompt-版本管理phase-2p1-同步实施)。
- 2026-06-23：记忆作用域与召回策略已实施，默认 `MEMORY_SCOPE_POLICY_ENABLED=0` 灰度关闭。核心口径是区分权限边界、来源字段和召回策略：`tool_result_store` 继续保持请求级强隔离，`agent_memory_search` 始终由 principal/context 绑定读取身份，Agent Memory 可在开启策略后通过 `visibility_scope` 控制同文档跨会话召回和 user-scope 低预算注入。详见 [MEMORY_SCOPE_POLICY_REQUIREMENT.md](requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md) 和 [MEMORY_SCOPE_POLICY_PLAN.md](plans/MEMORY_SCOPE_POLICY_PLAN.md)。
- 2026-06-16：文档生成下载链路已完成专项加固。涉及 `api/main.py` generated file 质量门、`DownloadCard` 后端 API origin 下载、`tools/export_engine.py` DOCX run 级可见格式、`docflow-app` 容器热同步和下载端点探针验证。详见 [PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md) 和 [../bugfix_records/BUGFIX_LOG.md](../bugfix_records/BUGFIX_LOG.md) 的 DOCX-009。

## 目录结构

```
doc/
├── README.md                         ← 你在这里
├── ARCHITECTURE.md                   ← 架构全景图（Mermaid 图表 + 模块速览 + 数据流）
├── IMPLEMENTATION_TRACKER.md         ← 当前进度总表
├── PROJECT_ANALYSIS.md               ← 当前架构、能力与边界
├── PROJECT_CHANGELOG.md              ← 项目级修改记录
├── AGENT_HARNESS_OPERATIONS_RUNBOOK.md ← AgentHarness 构建、发布、迁移与回滚
├── modules/knowledge-evolution.md      ← 候选态知识自更新模块、API、配置与演示
├── requirements/                     ← 需求规格（做什么、做到什么程度算完成）
│   ├── AGENT_SELF_EVOLUTION_REQUIREMENT.md
│   ├── AGENT_HARNESS_UPGRADE_REQUIREMENT.md
│   ├── SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md
│   ├── AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md
│   ├── CHAT_RESPONSE_TRACE_REQUIREMENT.md
│   ├── COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md
│   ├── CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md
│   ├── CONTEXT_MEMORY_REQUIREMENT.md
│   ├── DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md
│   ├── MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md
│   ├── MEMORY_SCOPE_POLICY_REQUIREMENT.md
│   ├── EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md
│   ├── EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md
│   ├── MULTI_AGENT_COLLABORATION_REQUIREMENT.md
│   ├── MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md
│   ├── MCP_DYNAMIC_SERVER_REQUIREMENT.md
│   ├── OPENCLAW_STYLE_AGENT_REQUIREMENT.md
│   ├── PROMPT_CACHING_REQUIREMENT.md
│   ├── RAG_UPGRADE_REQUIREMENT.md
│   ├── SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md
│   ├── SKILL_LOADING_REQUIREMENT.md
│   ├── KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md
│   ├── LONG_RUNNING_TASK_REQUIREMENT.md
│   ├── STRUCTURED_AGENT_TRACE_REQUIREMENT.md
│   └── TOOL_USE_AND_PLANNING_REQUIREMENT.md
├── plans/                            ← 实施方案（怎么做、分几步、改哪些文件）
│   ├── AGENT_MEMORY_RAG_PLAN.md
│   ├── AGENT_HARNESS_UPGRADE_PLAN.md
│   ├── SAG_MYSQL_RAG_MIGRATION_PLAN.md
│   ├── AGENT_SELF_EVOLUTION_PLAN.md
│   ├── AGENT_TOOLCHAIN_FOUNDATION_PLAN.md
│   ├── COMPACTION_TEXT_READBACK_LEARN_PLAN.md
│   ├── CONTEXT_COMPACTION_UPGRADE_PLAN.md
│   ├── CONTEXT_MEMORY_PLAN.md
│   ├── MEMORY_SCOPE_POLICY_PLAN.md
│   ├── DOCFLOW_REDESIGN_PLAN.md
│   ├── DOCUMENT_RAG_BENCHMARK_PLAN.md
│   ├── EXCEPTION_HANDLING_RECOVERY_PLAN.md
│   ├── EVIDENCE_BOARD_COLLABORATION_PLAN.md
│   ├── MULTIMODAL_REACT_PLAN.md
│   ├── MULTI_AGENT_COLLABORATION_PLAN.md
│   ├── MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md
│   ├── MCP_DYNAMIC_SERVER_PLAN.md
│   ├── MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md
│   ├── OPENCLAW_STYLE_AGENT_PLAN.md
│   ├── PROMPT_CACHING_PLAN.md
│   ├── RAG_UPGRADE_PLAN.md
│   ├── SKILL_CONFLICT_RESOLUTION_PLAN.md
│   ├── SKILL_LOADING_PLAN.md
│   ├── KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md
│   ├── LONG_RUNNING_TASK_PLAN.md
│   ├── STRUCTURED_AGENT_TRACE_PLAN.md
│   ├── SYNTHESIS_AGENT_AND_AGENT_AS_TOOL_PLAN.md
│   ├── TOOL_USE_AND_PLANNING_PLAN.md
│   └── UX_TRACE_1_EXECUTION_PLAN.md
├── trackers/                         ← 进度追踪（做到哪了、改了什么、状态如何）
│   ├── COMPACTION_TEXT_READBACK_LEARN_TRACKER.md
│   ├── CONTEXT_COMPACTION_UPGRADE_TRACKER.md
│   ├── MA_IMPLEMENTATION_TRACKER.md
│   ├── DOCUMENT_RAG_BENCHMARK_TRACKER.md
│   └── UX_TRACE_1_IMPLEMENTATION_STATUS.md
└── analysis/                         ← 专项分析与验证结果
    ├── AGENT_HARNESS_RETIREMENT_MANIFEST.md
    ├── AGENT_HARNESS_VERIFICATION_REPORT.md
    └── TESTING_OVERVIEW.md
```

## 先读哪个

| 你要确认的问题 | 首先阅读 | 再阅读 |
|---|---|---|
| 如何在不破坏 DocFlow 证据与租户边界的前提下接入 SAG，并将生产关系存储统一为 MySQL | [SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md](requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md) | [SAG_MYSQL_RAG_MIGRATION_PLAN.md](plans/SAG_MYSQL_RAG_MIGRATION_PLAN.md) / [SAG_MYSQL_OPERATIONS_RUNBOOK.md](SAG_MYSQL_OPERATIONS_RUNBOOK.md) |
| Agent 运行入口如何统一，以及 Prompt/Skill/Tool/代码变更如何自动选择相关 Eval 并形成发布门禁 | [AGENT_HARNESS_UPGRADE_REQUIREMENT.md](requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md) | [计划](plans/AGENT_HARNESS_UPGRADE_PLAN.md) / [运维](AGENT_HARNESS_OPERATIONS_RUNBOOK.md) |
| Agent 执行链路如何统一 Trace、隐藏原始 CoT、记录父子步骤与 Token/成本并迁移旧表 | [STRUCTURED_AGENT_TRACE_REQUIREMENT.md](requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md) | [STRUCTURED_AGENT_TRACE_PLAN.md](plans/STRUCTURED_AGENT_TRACE_PLAN.md) |
| 跨天 Agent 的能力缺口、需求拆解和验收线（步骤持久化、断点恢复、幂等、事件驱动、凭证管理） | [LONG_RUNNING_TASK_REQUIREMENT.md](requirements/LONG_RUNNING_TASK_REQUIREMENT.md) | [LONG_RUNNING_TASK_PLAN.md](plans/LONG_RUNNING_TASK_PLAN.md) |
| 高风险工具如何人工中断、持久等待、审批后恢复原 Agent Run | [HUMAN_IN_THE_LOOP_REQUIREMENT.md](requirements/HUMAN_IN_THE_LOOP_REQUIREMENT.md) | [HUMAN_IN_THE_LOOP_PLAN.md](plans/HUMAN_IN_THE_LOOP_PLAN.md) |
| 系统架构全景、模块关系、数据流 | [ARCHITECTURE.md](ARCHITECTURE.md) | [PROJECT_ANALYSIS.md](PROJECT_ANALYSIS.md) |
| 当前需求做到哪里、下一步做什么 | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) | 对应专题计划 |
| 当前真实架构、已落地能力、边界是什么 | [PROJECT_ANALYSIS.md](PROJECT_ANALYSIS.md) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| DocFlow 主改造的完整需求拆解和历史设计依据 | [DOCFLOW_REDESIGN_PLAN.md](plans/DOCFLOW_REDESIGN_PLAN.md) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| Agent Memory RAG 怎么设计、完成到什么阶段 | [AGENT_MEMORY_RAG_PLAN.md](plans/AGENT_MEMORY_RAG_PLAN.md) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| 上下文和记忆管理怎么增强（第8章对照） | [CONTEXT_MEMORY_REQUIREMENT.md](requirements/CONTEXT_MEMORY_REQUIREMENT.md) | [CONTEXT_MEMORY_PLAN.md](plans/CONTEXT_MEMORY_PLAN.md) |
| 记忆架构的三层定义和陈述性/程序性记忆怎么区分、术语怎么统一 | [MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md](requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md) | [MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md](plans/MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md) |
| 记忆作用域过严、跨会话复用和 Agent Memory 读取权限怎么处理 | [MEMORY_SCOPE_POLICY_REQUIREMENT.md](requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md) | [MEMORY_SCOPE_POLICY_PLAN.md](plans/MEMORY_SCOPE_POLICY_PLAN.md) |
| 上下文压缩、工具结果持久化和 `compact` 控制工具做到哪里 | [CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md](requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md) | [CONTEXT_COMPACTION_UPGRADE_PLAN.md](plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md) |
| Headroom 上下文优化如何接入工具输出、RAG 和对话历史 | [HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md](requirements/HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md) | [HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md](plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md) |
| 纯文本/日志压缩、压缩原文回读、压缩参数自适应学习 | [COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md](requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md) | [COMPACTION_TEXT_READBACK_LEARN_PLAN.md](plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md) |
| Agent Middleware、权限与工具调用门禁以什么为准 | [AGENT_HARNESS_UPGRADE_REQUIREMENT.md](requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md) | [AGENT_HARNESS_UPGRADE_PLAN.md](plans/AGENT_HARNESS_UPGRADE_PLAN.md) |
| 多模态输入、媒体 RAG、ReAct 工具链怎么设计 | [MULTIMODAL_REACT_PLAN.md](plans/MULTIMODAL_REACT_PLAN.md) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| 聊天回答为什么短、工具轨迹怎么展示 | [CHAT_RESPONSE_TRACE_REQUIREMENT.md](requirements/CHAT_RESPONSE_TRACE_REQUIREMENT.md) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| Agent 如何输出安全的结构化决策摘要和进度事件 | [STRUCTURED_AGENT_TRACE_REQUIREMENT.md](requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md) | [STRUCTURED_AGENT_TRACE_PLAN.md](plans/STRUCTURED_AGENT_TRACE_PLAN.md) |
| Prompt 模板如何版本化、接入运行时和绑定生产代码版本 | [MULTI_AGENT_COLLABORATION_PLAN.md](plans/MULTI_AGENT_COLLABORATION_PLAN.md#92-prompt-版本管理phase-2p1-同步实施) | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| Provider Prompt Caching 如何观测、配置和评估 | [PROMPT_CACHING_REQUIREMENT.md](requirements/PROMPT_CACHING_REQUIREMENT.md) | [PROMPT_CACHING_PLAN.md](plans/PROMPT_CACHING_PLAN.md) |
| LLM 如何自主选择和使用工具（Function Calling + ReAct） | [TOOL_USE_AND_PLANNING_REQUIREMENT.md](requirements/TOOL_USE_AND_PLANNING_REQUIREMENT.md) | [TOOL_USE_AND_PLANNING_PLAN.md](plans/TOOL_USE_AND_PLANNING_PLAN.md) |
| 开始 DG-P1/DG-P2/Agentic RAG 前置底座做到哪里 | [AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md](requirements/AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md) | [AGENT_TOOLCHAIN_FOUNDATION_PLAN.md](plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md) |
| OpenClaw 式常驻个人助理还缺什么（Gateway/多渠道/主动任务/隔离 Agent） | [OPENCLAW_STYLE_AGENT_REQUIREMENT.md](requirements/OPENCLAW_STYLE_AGENT_REQUIREMENT.md) | [OPENCLAW_STYLE_AGENT_PLAN.md](plans/OPENCLAW_STYLE_AGENT_PLAN.md) |
| SQL+文档混合检索怎么做（Text-to-SQL + RAG 并行路由+融合，三路分类） | [HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md](requirements/HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md) | [HYBRID_STRUCTURED_RETRIEVAL_PLAN.md](plans/HYBRID_STRUCTURED_RETRIEVAL_PLAN.md) |
| 异常处理与恢复怎么做（第12章对照，LLM重试/Provider切换/事务回滚/死信消费） | [EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md](requirements/EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md) | [EXCEPTION_HANDLING_RECOVERY_PLAN.md](plans/EXCEPTION_HANDLING_RECOVERY_PLAN.md) |
| RAG 检索怎么升级（第14/16章对照，量化评测/混合检索/中文Embedding/Agentic RAG/资源感知） | [RAG_UPGRADE_REQUIREMENT.md](requirements/RAG_UPGRADE_REQUIREMENT.md) | [RAG_UPGRADE_PLAN.md](plans/RAG_UPGRADE_PLAN.md) |
| RAG 如何进一步演化为经验驱动、可审计、可回滚的 Knowledge Engine | [AGENT_SELF_EVOLUTION_REQUIREMENT.md](requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md) | [AGENT_SELF_EVOLUTION_PLAN.md](plans/AGENT_SELF_EVOLUTION_PLAN.md) |
| 多 Agent 如何脱离 DAG/框架约束，以任务认领、ArtifactRevision 和审查事件动态协作 | [EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md](requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md) | [EVIDENCE_BOARD_COLLABORATION_PLAN.md](plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md) |
| 多 Agent 协作怎么做（Supervisor/DAG/Critic） | [MULTI_AGENT_COLLABORATION_REQUIREMENT.md](requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md) | [MULTI_AGENT_COLLABORATION_PLAN.md](plans/MULTI_AGENT_COLLABORATION_PLAN.md) |
| 多 Skill 命中冲突怎么仲裁（平局优先级/互斥声明/语义仲裁/目录冲突标记） | [SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md](requirements/SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md) | [SKILL_CONFLICT_RESOLUTION_PLAN.md](plans/SKILL_CONFLICT_RESOLUTION_PLAN.md) |
| Skill 按需加载做到哪里（L1目录+L2按需load_skill/条件激活/回退） | [SKILL_LOADING_REQUIREMENT.md](requirements/SKILL_LOADING_REQUIREMENT.md) | [SKILL_LOADING_PLAN.md](plans/SKILL_LOADING_PLAN.md) |
| MCP 动态服务怎么接入外部工具（stdio/registry/connect_mcp/审批/scope隔离） | [MCP_DYNAMIC_SERVER_REQUIREMENT.md](requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md) | [MCP_DYNAMIC_SERVER_PLAN.md](plans/MCP_DYNAMIC_SERVER_PLAN.md) |
| 多 Agent 上下文、缓存和工具权限如何做纵深隔离 | [MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md](requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md) | [MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md](plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md) |
| 最近改过什么、为什么改 | [PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md) | 相关代码 diff 或专题计划 |
| 测试脚本覆盖什么、最近一次测试结果如何 | [TESTING_OVERVIEW.md](analysis/TESTING_OVERVIEW.md) | `tests/` 目录 |
| 某个 bug 的根因、修复记录和回归验证 | [../bugfix_records/BUGFIX_LOG.md](../bugfix_records/BUGFIX_LOG.md) | 相关测试文件 |

## 文档职责

| 文档 | 类型 | 职责 | 不负责 |
|---|---|---|---|
| `README.md` | 导航入口 | 说明文档地图、阅读顺序和维护规则 | 不记录具体实现进度 |
| `requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md` | 专项需求 | 定义统一 Trace 模型、结构化决策摘要、事件完整性、权限视图和迁移验收线 | 不表示运行时代码已经实施 |
| `requirements/CHAT_RESPONSE_TRACE_REQUIREMENT.md` | 专项需求 | 记录回答深度、回答模式和执行轨迹可见性需求 | 不记录具体 bug 修复 |
| `requirements/CONTEXT_MEMORY_REQUIREMENT.md` | 专项需求 | 记录上下文自动注入、记忆生命周期、Scratchpad 等增强需求 | 不展开技术实现细节 |
| `requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` | 专项需求 | 记录记忆三层术语统一、陈述性/程序性记忆差异化存储和 MemoryContext 分层重构的需求 | 不新增功能，只修正已有实现的术语和分层 |
| `requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md` | 专项需求 | 记录记忆权限边界、来源字段、visibility scope 和召回策略的重构需求 | 不放宽 `tool_result_store` 请求级读回隔离 |
| `requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md` | 专项需求 | 记录工具结果持久化、`read_tool_result`、原子 span 裁剪、transcript 和主动 compact 的完成口径 | 不记录上下文记忆生命周期 |
| `requirements/HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md` | 专项需求 | 记录 Headroom 可选上下文优化、工具输出 prompt 视图压缩、RAG audit 和历史预压缩边界 | 不启用 proxy/MCP/CCR retrieval |
| `requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md` | 专项需求 | 记录纯文本/日志轻量压缩、压缩原文存储回读和自适应学习的需求定义和验收标准 | 不引入 ML 模型依赖或 Headroom CCR |
| `requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md` | 专项需求 | 定义唯一 Agent Runtime、类型化 Middleware、权限门禁和发布验收线 | 不把工程测试通过写成生产 Shadow/Canary 通过 |
| `requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md` | 专项需求 | 定义框架无关的 EvidenceBoard、WorkItem claim、ArtifactRevision、ReviewDecision、per-consumer event delivery 和动态 Coordinator 协作协议 | 区分核心工程完成、Shadow/Canary 证据和生产启用，不以 DAG 作为新主路径 |
| `requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md` | 专项需求 | 记录多 Agent 协作（Critic/Supervisor/Agent-as-Tool）的需求定义 | 不展开技术实现细节 |
| `requirements/TOOL_USE_AND_PLANNING_REQUIREMENT.md` | 专项需求 | 记录 LLM 自主工具使用和动态规划的需求定义与验收标准 | 不展开技术实现细节 |
| `requirements/AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md` | 专项需求 | 记录 DG-P1/DG-P2/Agentic RAG 开工前必须修复且已在 2026-06-11 落地的工具链、文件工具、权限审批和 RAG metadata 底座需求 | 不展开技术实现细节 |
| `requirements/OPENCLAW_STYLE_AGENT_REQUIREMENT.md` | 专项需求 | 记录常驻 Gateway、多渠道入口、主动任务、隔离 Agent、安全 action loop 和插件治理需求 | 不展开技术实现细节 |
| `requirements/PROMPT_CACHING_REQUIREMENT.md` | 专项需求 | 记录 provider 层 prompt cache 指标、主动参数开关、trace/fingerprint、安全边界和 A/B 验收口径 | 不替代工具结果缓存、ContextCompactor 或 Headroom |
| `requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md` | 专项需求 | 记录 R-SE00 已落地但质量门禁未过，以及后续经验反馈、Candidate、Wiki/Claim、Graph、演化治理与评测门禁 | 不允许反思直接成为生产知识，不把工程完成写成质量门禁通过 |
| `requirements/HUMAN_IN_THE_LOOP_REQUIREMENT.md` | 专项需求 | 记录风险中断、durable checkpoint、原 Run 恢复、统一决策、DAG Gate、反馈与审计的需求和验收口径 | 不把 Core 工程完成写成 DAG/Knowledge/生产门禁通过 |
| `requirements/SKILL_LOADING_REQUIREMENT.md` | 专项需求 | 记录 Skill 两级加载（L1 目录+L2 按需）、SKILL.md 元数据增强、目录规范化、条件激活和上线回退的完成口径 | 不展开技术实现细节 |
| `requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md` | 专项需求 | 记录 MCP 动态服务接入、registry-only 策略、会话隔离、审批治理、Transport 和上线门禁需求 | 不展开技术实现细节 |
| `requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` | 专项需求 | 定义多 Agent 上下文、缓存、工具和租户作用域的纵深隔离要求 | 不复用已退役的双 Orchestrator/Hook 路径 |
| `plans/AGENT_MEMORY_RAG_PLAN.md` | 专项计划 | 记录 Agent Memory RAG 的设计、阶段和验收标准 | 不跟踪其他模块状态 |
| `plans/STRUCTURED_AGENT_TRACE_PLAN.md` | 专项计划 | 记录统一 Trace 存储、运行链路接入、迁移、API/SSE、直接切换与回滚步骤 | 不修改 Agent 决策和调度业务语义 |
| `plans/HUMAN_IN_THE_LOOP_PLAN.md` | 专项计划 | 记录 HITL Phase 0-6 的实施状态、开关、测试、迁移和回滚边界 | Phase 4/5/6 未关闭项必须继续保持显式 |
| `plans/CONTEXT_MEMORY_PLAN.md` | 专项计划 | 记录上下文与记忆管理增强的分步实施方案 | 不展开需求背景 |
| `plans/MEMORY_SCOPE_POLICY_PLAN.md` | 专项计划 | 记录记忆作用域策略、Agent Memory 读取权限加固、跨会话同文档召回和灰度回滚方案 | 不替代 `CONTEXT_MEMORY_PLAN.md` 的会话内记忆增强 |
| `plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md` | 专项计划 | 记录上下文压缩核心闭环、已完成阶段和剩余生产治理项 | 不展开长期记忆系统 |
| `plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md` | 专项计划 | 记录 Headroom 适配器、工具输出、ContextCompactor、RAG、对话历史和 Docker 配置的实施状态 | 不展开 Headroom 上游实现细节 |
| `plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md` | 专项计划 | 记录 LightweightTextCompressor、CompressedOriginStore 和 CompactionLearner 的分步实施方案 | 不展开 Headroom 上游实现细节 |
| `plans/DOCFLOW_REDESIGN_PLAN.md` | 主改造规划 | 保留主需求拆解、目标架构和历史设计依据 | 不作为当前进度唯一来源 |
| `plans/MULTIMODAL_REACT_PLAN.md` | 专项计划 | 记录多模态输入、媒体证据和 ReAct 工具链设计 | 不跟踪普通文档解析状态 |
| `plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md` | 专项计划 | 记录 EvidenceBoard 从契约、Store、Event/Claim、Artifact、Review/Coordinator 到 Shadow/Canary 的分阶段迁移 | 当前执行入口和 fallback 以 Agent Harness 文档为准 |
| `EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md` | 专项运维 | 记录 EvidenceBoard 启停、迁移、恢复、dead-letter、租约、保留期、回滚与发布门禁 | 不把本地工程验证替代正式 Shadow/Canary 证据 |
| `AGENT_HARNESS_OPERATIONS_RUNBOOK.md` | 专项运维 | 记录唯一 Runtime、退役扫描、Eval、namespace、Shadow/Canary 和镜像回滚 | 不把单测通过描述成生产 Gate 通过 |
| `plans/MULTI_AGENT_COLLABORATION_PLAN.md` | 专项计划 | 记录多 Agent 协作的实施方案和文件改动清单 | 不展开需求背景 |
| `plans/SYNTHESIS_AGENT_AND_AGENT_AS_TOOL_PLAN.md` | 专项计划 | 记录 SynthesisAgent 综合和 Agent-as-Tool 互调的设计 | 不跟踪其他模块状态 |
| `plans/TOOL_USE_AND_PLANNING_PLAN.md` | 专项计划 | 记录 Function Calling + ReAct + 工具层统一的实施方案 | 不展开需求背景 |
| `plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md` | 专项计划 | 记录 Agent 工具链前置底座的分阶段修复方案、完成状态和验证命令 | 不展开需求背景 |
| `plans/OPENCLAW_STYLE_AGENT_PLAN.md` | 专项计划 | 记录 OpenClaw 式常驻助理能力的分阶段实施方案 | 不展开需求背景 |
| `plans/PROMPT_CACHING_PLAN.md` | 专项计划 | 记录 Prompt Caching 的分阶段实施、验证矩阵、回滚策略和后续真实流量评估路径 | 不记录 provider 账单侧最终成本结论 |
| `plans/AGENT_SELF_EVOLUTION_PLAN.md` | 专项计划 | 记录 R-SE00 工程完成状态及 R-SE01~13 的阶段、依赖、测试、Shadow/Canary 和回滚顺序 | R-SE00 默认 control，后续阶段未实施；不以图数据库作为第一阶段前置条件 |
| `plans/MCP_DYNAMIC_SERVER_PLAN.md` | 专项计划 | 记录 MCP 动态服务接入的实现阶段、文件改动、测试策略和灰度上线步骤 | 不展开其他外部工具生态 |
| `plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` | 专项计划 | 记录 Harness 统一运行时下的多 Agent 隔离加固步骤、测试和回滚边界 | 不恢复旧 Hook/DAG isolated 接线 |
| `plans/UX_TRACE_1_EXECUTION_PLAN.md` | 专项计划 | 记录聊天回答深度与执行轨迹的分步实施方案 | 不展开需求背景 |
| `IMPLEMENTATION_TRACKER.md` | 当前进度总表 | 作为需求实现状态和下一步执行顺序的唯一入口 | 不展开完整设计推导 |
| `trackers/MA_IMPLEMENTATION_TRACKER.md` | 专项进度 | 跟踪多 Agent 协作的实施进度 | 不展开完整设计推导 |
| `trackers/CONTEXT_COMPACTION_UPGRADE_TRACKER.md` | 专项进度 | 跟踪上下文压缩升级的完成状态和剩余生产增强项 | 不替代需求和计划文档 |
| `trackers/COMPACTION_TEXT_READBACK_LEARN_TRACKER.md` | 专项进度 | 跟踪文本压缩、原文回读和自适应学习的实施进度 | 不替代需求和计划文档 |
| `PROJECT_CHANGELOG.md` | 修改记录 | 按日期记录项目级变更和验证摘要 | 不代替实施跟踪表 |
| `trackers/UX_TRACE_1_IMPLEMENTATION_STATUS.md` | 专项进度 | 跟踪 UX-TRACE-1 的实施完成状态 | 不展开需求背景 |
| `PROJECT_ANALYSIS.md` | 当前架构分析 | 描述当前真实代码架构、已落地能力和边界 | 不记录每日变更流水 |
| `analysis/TESTING_OVERVIEW.md` | 测试说明 | 记录测试脚本清单、运行命令和最近测试结果 | 不记录代码设计方案 |
| `analysis/AGENT_HARNESS_VERIFICATION_REPORT.md` | 验证报告 | 记录 Harness 最终后端、前端、Compose、镜像和容器验证 | 不替代真实流量 Shadow/Canary 报告 |

## 状态口径

当前需求实现状态以 [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) 为准。

如果专题计划、分析报告和变更日志之间出现状态不一致：

1. 先看 `IMPLEMENTATION_TRACKER.md` 的"当前路线"和"下一步执行顺序"。
2. 再看对应专题计划的阶段表和验收标准。
3. 最后回看 `PROJECT_CHANGELOG.md` 确认变更发生日期和验证命令。

不要把 `P0 已完成` 写成“完整完成”或“生产可用”。当前文档必须区分：

- 已经在代码中落地并验证的能力。
- 只完成工程骨架但仍缺评测、治理或生产化能力的 P0 能力。
- 仍在规划中的 P1/P2 能力。

## 维护规则

现行生产事实以本页“最新同步”、`IMPLEMENTATION_TRACKER.md`、模块文档和最新专项迁移文档为准。旧 requirement/plan/changelog 中的 SQLite、PostgreSQL 与早期测试数字保留作历史设计证据；若文件顶部已标注被 `SAG_MYSQL_RAG_MIGRATION_*` 取代，不得据此恢复旧部署默认值或宣称当前状态。

| 发生的事情 | 应更新的文档 |
|---|---|
| 改变下一步开发路线、状态、优先级 | `IMPLEMENTATION_TRACKER.md` |
| 改变当前真实架构、组件边界、已落地能力 | `PROJECT_ANALYSIS.md` |
| 新增或调整主需求拆解、验收线、整体目标 | `plans/DOCFLOW_REDESIGN_PLAN.md` |
| 新增或调整上下文/记忆管理需求或方案 | `requirements/CONTEXT_MEMORY_REQUIREMENT.md` 或 `plans/CONTEXT_MEMORY_PLAN.md` |
| 修改记忆架构定义、三层术语、MemoryContext 字段或陈述性/程序性记忆存储 | `requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` 或 `plans/MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` |
| 修改记忆作用域、Agent Memory 读取权限、visibility scope 或跨会话召回策略 | `requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md` 或 `plans/MEMORY_SCOPE_POLICY_PLAN.md` |
| 修改上下文压缩、工具结果持久化、`read_tool_result` 或 `compact` 控制工具 | `requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md` 或 `plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md` |
| 修改 Headroom 上下文优化、工具输出/RAG/历史预压缩或 Docker 可选安装 | `requirements/HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md` 或 `plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md` |
| 修改纯文本/日志压缩、压缩原文回读或压缩参数自适应学习 | `requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md` 或 `plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md` |
| 修改 Agent Middleware、权限门禁、工具接线或运行时生命周期 | `requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md` 或 `plans/AGENT_HARNESS_UPGRADE_PLAN.md` |
| 修改 Agent Memory RAG 设计或阶段状态 | `plans/AGENT_MEMORY_RAG_PLAN.md` |
| 修改多模态、媒体入库、ReAct 设计或阶段状态 | `plans/MULTIMODAL_REACT_PLAN.md` |
| 修改 Agent Trace、决策摘要、父子步骤、Token/成本、审计视图或旧 Trace 迁移 | `requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md` 或 `plans/STRUCTURED_AGENT_TRACE_PLAN.md` |
| 修改聊天回答深度、回答模式或执行轨迹展示需求 | `requirements/CHAT_RESPONSE_TRACE_REQUIREMENT.md` |
| 修改 LLM 工具使用或动态规划需求 | `requirements/TOOL_USE_AND_PLANNING_REQUIREMENT.md` 或 `plans/TOOL_USE_AND_PLANNING_PLAN.md` |
| 修改 Agent 工具链、文件工具白名单、权限审批或 RAG metadata 前置底座 | `requirements/AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md` 或 `plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md` |
| 修改常驻助理、Gateway、多渠道、主动任务或隔离 Agent 需求 | `requirements/OPENCLAW_STYLE_AGENT_REQUIREMENT.md` 或 `plans/OPENCLAW_STYLE_AGENT_PLAN.md` |
| 修改现有 Supervisor/DAG/Critic 多 Agent 能力 | `requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md` 或 `plans/MULTI_AGENT_COLLABORATION_PLAN.md` |
| 修改下一代 EvidenceBoard、WorkItem claim、Artifact/ReviewDecision 或事件协作协议 | `requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md` 或 `plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md` |
| 修改 Skill Loading、Skill registry、`load_skill` 或 Skill 条件激活 | `requirements/SKILL_LOADING_REQUIREMENT.md` 或 `plans/SKILL_LOADING_PLAN.md` |
| 修改决策摘要、进度事件、Trace SSE 或原始 reasoning 安全边界 | `requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md` 或 `plans/STRUCTURED_AGENT_TRACE_PLAN.md` |
| 修改 Provider Prompt Caching、cache usage trace、prompt fingerprint 或 provider 参数注入 | `requirements/PROMPT_CACHING_REQUIREMENT.md` 或 `plans/PROMPT_CACHING_PLAN.md` |
| 修改 MCP 动态服务接入、外部 MCP 工具、审批或 registry 策略 | `requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md` 或 `plans/MCP_DYNAMIC_SERVER_PLAN.md` |
| 修改多 Agent 上下文、缓存、工具权限或租户隔离 | `requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` 或 `plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` |
| 完成一次项目级功能、配置、安全或文档变更 | `PROJECT_CHANGELOG.md` |
| 新增测试文件、改变测试命令、更新测试运行结果 | `analysis/TESTING_OVERVIEW.md` |
| 修复具体 bug 并需要留下根因、修复和回归记录 | `../bugfix_records/BUGFIX_LOG.md` |

同一结论只允许有一个主文档。其他文档可以引用或摘要，但不能各自维护一套互相冲突的状态。

## 接续开发阅读路径

1. 读 `README.md` 确认文档地图。
2. 读 `IMPLEMENTATION_TRACKER.md` 确认当前路线和下一步任务。
3. 如果要改架构或判断现状，读 `PROJECT_ANALYSIS.md`。
4. 如果要做某个专题，读对应专题计划（`plans/` 目录）。
5. 开始改代码前检查 `git status -sb`，避免把运行数据、`.env`、构建产物或用户临时改动混入提交。
6. 改完后按维护规则更新对应文档和测试记录。
