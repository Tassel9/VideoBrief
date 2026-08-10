# DocFlow 实施跟踪总表

日期：2026-07-28（最后同步：候选态知识自更新闭环完成；后端全量单测通过）

这个文件用于防止需求做到一半后丢失上下文。后续继续开发时，优先看这里，再看对应专题计划文档。

> 文档定位：当前需求实现状态和下一步执行顺序的唯一入口。
> 何时阅读：接续开发、判断优先级、核对某项需求是否完成时先读本文档。
> 不负责：不展开完整架构推导；架构事实看 `PROJECT_ANALYSIS.md`，详细设计看对应专题计划。

## 1. 状态口径

| 状态 | 含义 |
|---|---|
| 已完成 | 代码、文档、测试都已落地，且达到本阶段验收标准。 |
| P0 已完成 | 工程骨架或第一阶段完成，但完整需求尚未 Done。 |
| 进行中 | 已有部分代码或文档，仍缺关键链路。 |
| 未开始 | 只在计划中记录，尚未实现。 |
| 阻塞 | 当前无法继续，需要外部服务、凭证、产品决策或用户确认。 |

不要把 `P0 已完成` 写成“完整完成”。

## 2. 专题文档

| 方向 | 文档 | 当前结论 |
|---|---|---|
| DocFlow 主改造 | `DOCFLOW_REDESIGN_PLAN.md` | 文档处理后端主链路已搭建；新增单文档 Web 工作台 MVP，仍缺真实端到端演示数据和生产化能力。 |
| Agent Memory RAG | `AGENT_MEMORY_RAG_PLAN.md` | 基础闭环已完成；**P1.2 已落地**：`VerifiedLevel` 四级可信度 + `source_priority` + 去重 + TTL 定时清理。仍缺 importance 动态评分。 |
| 记忆作用域与召回策略 | `MEMORY_SCOPE_POLICY_REQUIREMENT.md` / `MEMORY_SCOPE_POLICY_PLAN.md` | **已实施（2026-06-23）** — 已区分权限字段、来源字段和召回字段；`agent_memory_search` 读取权限由 principal/context 绑定；`visibility_scope`、`search_by_policy()`、同文档授权跨会话召回和 user-scope 低预算注入已落地。默认 `MEMORY_SCOPE_POLICY_ENABLED=0` 灰度关闭。 |
| 多模态与 ReAct | `MULTIMODAL_REACT_PLAN.md` | ReAct 基础闭环已完成，ASR/OCR/caption 适配器、媒体持久化和媒体 RAG 入库已落地并复测；音频证据问答已用真实上传链路验证；仍缺视频抽取 worker、图片真实样例验收和完整多模态评测。 |
| 多格式文档与自进化 RAG 评测 | `DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md` / `DOCUMENT_RAG_BENCHMARK_PLAN.md` | **🟡 自动化 Release 已执行、门禁未通过（2026-07-15）**：Paired 600 case Control/Candidate、R-SE00 当前基线和 OCB 100 case 已走隔离真实链路；Candidate 宏平均 `+0.78pp`，未达 `+2pp`；OCB 35/39 文件成功，语义答案准确率 `0.3148`、忠实度 `0.7379`。新增 XLSX 四级资源预算、失败缓存、非重试稳定错误和 rubric 语义评分分列。XLSX/扫描 PDF/RAG Candidate flags 继续关闭；五个许可受限公开集与 176 条人工复核记录仍需外部授权/签字。 |
| 回答深度与执行轨迹 | `CHAT_RESPONSE_TRACE_REQUIREMENT.md` | 已定性为新增 UX 需求：回答模式可配置、执行轨迹在聊天气泡下方可展开；**全部完成（2026-06-10）**：Phase 1-5 代码 + 36 条单元测试 + 前端 build/lint 通过。 |
| 前端 UI 改进 | `FRONTEND_UI_REDESIGN_REQUIREMENT.md` | **✅ 全部完成（7 commits）**：深度选择器、证据面板移除、侧边栏重构(配置+对话历史)、模型/权限切换、Prompt CRUD、近期文件hover菜单、Metrics移除。详见 `../plans/FRONTEND_UI_REDESIGN_PLAN.md`。 |
| 项目命名与文案 | `PROJECT_CHANGELOG.md` | 项目名已统一为 DocFlow，旧场景文案已清理。 |
| 业务风险审计第一轮安全修复 | `../bugfix_records/BUSINESS_RISK_FIX_PLAN_2026-06-12.md` | **P0/P1 第一轮已验证**：API principal 鉴权、生产 CORS/Swagger 控制、敏感路由依赖、审批 owner/tenant 过滤、文件路径/参数加固、MCP 管理工具 admin-only、Feishu 事件校验、调度器回调修复、请求体限制、基础限流、TaskPanel 统一 API client。验证：`python -m pytest` → **690 passed**；前端 Vitest **33 passed**；`npm run build` 通过。密钥轮换、完整 CSRF、历史数据迁移、LLM 成本预算和 Nginx 安全头仍为后续生产化任务。 |
| 多智能体协作增强 | `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` / `MULTI_AGENT_COLLABORATION_PLAN.md` | **✅ R-MA01~10 已完成** — Critic-Reviewer + Supervisor + Pipeline + Router + Synthesis + CostTracker + SSE + AgentTool + AgentCard + Subagent。全量 640 passed。R-MA13（并发一致性）待实施。详见 `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`。 |
| SAG + MySQL RAG 迁移 | `requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md` / `plans/SAG_MYSQL_RAG_MIGRATION_PLAN.md` | **🟡 主链工程完成、质量与删除一致性门禁未过（2026-07-28）** — 生产关系层统一 MySQL 8.4；SAG 0.7.1 sidecar 固定 MySQL + Elasticsearch；沿用 DocFlow chunk 和 ChromaDB 权威引用，服务端 tenant/user/conversation allowlist + `_id` 精确过滤 + 客户端二次校验。100 case 四臂重测中 `policy_control / sag_vector / sag_multi` Recall@5 为 `0.9800 / 0.9850 / 0.9750`，Multi P95 `6140.54ms`，均未晋级；scope 泄漏为 0，但共享 entity 派生数据缺少可验证 GC。生产默认 `disabled`，正式 Shadow/Canary/Enforce 未执行。 |
| 下一代 EvidenceBoard 多 Agent 协作 | `requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md` / `plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md` | **🟢 核心工程完成、正式 Shadow 证据待采集（2026-07-28）** — 作为 AgentHarness 的复杂任务 Strategy 运行，沿用同一 run_id/CapabilitySnapshot；MySQL CAS/lease fencing、版本化 Artifact/Evidence、fail-closed Review、动态 Coordinator、durable HITL 恢复和 API/SSE/UI 已落地。开发 Compose 默认 `shadow`，生产/评测默认 `disabled`；旧自动 fallback 已删除，失败 Run 必须在原 run_id 恢复或人工处置。 |
| Agent Harness 统一运行时与变更验证 | `requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md` / `plans/AGENT_HARNESS_UPGRADE_PLAN.md` | **🟢 核心工程完成、发布运营门禁待执行（2026-07-28）** — `agents/harness/runtime.py` 是唯一 Runtime；旧双 Orchestrator、Hook、批准路由/Adapter 和旧开关已删除。CapabilitySnapshot、类型化 Middleware、durable HITL/checkpoint/ledger、`harness-v1` Redis/Chroma namespace、白名单 MigrationManifest、EvalRegistry/ImpactAnalyzer/隔离 Runner/GateDecision 与 Docker Retirement Verifier 已落地。后端 `1829 passed, 1 skipped, 9 subtests passed`，源码退役扫描通过。仍缺真实 Shadow/Canary、P95/成本与 Impact 召回基线、签名镜像回滚演练及经审批的物理旧 namespace 处置。 |
| 候选态知识自更新闭环 | `requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md` / `plans/AGENT_SELF_EVOLUTION_PLAN.md` / `modules/knowledge-evolution.md` | **🟢 实习项目 MVP 已完成（2026-07-28）** — Git diff → 幂等 ExperienceEvent → Outcome Resolver → versioned Candidate → Wiki Checker → STAGED Wiki → Document-only/Document+Wiki paired eval → keep/服务层自动 rollback 已落地；MySQL 为 Docker 权威 Store，SQLite 仅用于 hermetic 单测。API、独立 Wiki 检索、Capability 状态和可复现 demo 已接入。后端全量 `1847 passed, 1 skipped, 9 subtests passed`。当前不自动发布 ACTIVE，也不注入在线 Memory/Wiki。 |
| Agent 自我反思增强 | `SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md` / `SELF_REFLECTION_ENHANCEMENT_PLAN.md` | **✅ 全部完成（2026-07-03）** — R-SR01~05：确定性规则评估层（6 条内置规则）+ 逻辑一致性第 6 维度 + 回退择优策略 + Supervisor 质量门禁 + 评估方案可配置化（4 种 profile + 热加载）。验证：1203 passed。详见 `doc/plans/SELF_REFLECTION_ENHANCEMENT_PLAN.md`。 |
| 多 Agent 上下文隔离加固 | `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` / `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` | **🟡 Phase 0-2 已落地（2026-07-03）** — R-MACI01~02 已实施：`agents/context_package.py` + 31 条新测试；orchestrator 增加 `_fork_request_for_agent()`；`.env.example` 增加 hardening profile。Phase 3-6 待实施。验证：126 passed。 |
| 跨天长任务能力 | `LONG_RUNNING_TASK_REQUIREMENT.md` / `LONG_RUNNING_TASK_PLAN.md` | **🟡 Phase 1 已完成（2026-07-03）** — R-LT01~04 已实施：`agent_task_steps` 表 + 步骤 CRUD + `TaskStatus.PAUSED` + pause/resume + `BaseAgent` 步骤持久化钩子（`_begin_react_step` / `_complete_react_step`）+ `BackgroundRunner` 断点恢复 + `IdempotencyResult` 幂等检查。Phase 2（事件驱动+凭证管理）和 Phase 3（可见性+上下文管理）待实施。验证：新增 32 tests，全量 1234 passed，0 新增回归。 |
| Human-in-the-loop | `HUMAN_IN_THE_LOOP_REQUIREMENT.md` / `plans/HUMAN_IN_THE_LOOP_PLAN.md` | **🟡 Core Phase 0-3 工程完成、统一接入 Harness（2026-07-28）** — durable Run/Checkpoint/Gate/Grant/Control/Event/Ledger/Feedback、AES-GCM codec、artifact、RiskEngine、ReAct/nested resume、Recovery Gate、统一异步 API/SSE 和 Gate Card/TaskPanel 已落地；旧批准 Adapter/路由已随 Harness 迁移删除。共享 candidate-only Event/Candidate/Validation/STAGED Wiki 已由 `knowledge_evolution/` 补齐；Phase 4 DAG node Store/CAS/增量 replan、Phase 5 feedback consumer/HITL Promotion/ACTIVE 投影、Phase 6 生产 Shadow→Canary/备份/轮换演练仍未完成。 |
| 多智能体实施跟踪 | `MA_IMPLEMENTATION_TRACKER.md` | 多智能体协作增强的逐日实施跟踪，记录每步完成状态和决策。 |
| Prompt 模板治理 | `MULTI_AGENT_COLLABORATION_PLAN.md` §9.2 | **已实施（2026-06-25）** — `PromptRegistry` 已接入 General/Technical/Review/Code Agent、Critic、Supervisor、ExecutionRouter；`route_trace["prompts"]` 记录版本元数据；生产可通过 `PROMPT_STRICT_MODE` + `PROMPT_REQUIRE_VERSION_BINDING` 禁止无版本/无 SHA 发布。 |
| Provider Prompt Caching | `PROMPT_CACHING_REQUIREMENT.md` / `plans/PROMPT_CACHING_PLAN.md` | **Phase 0-5 已实施（2026-06-25）** — usage 保留 OpenAI cached token 与 Anthropic cache read/create token；generation trace 记录 cache 指标和 hash-only prompt fingerprint；OpenAI `prompt_cache_retention` / `prompt_cache_key` 与 Anthropic `cache_control` 通过环境变量显式开启，默认只观测不注入；`.env.example` 和 `docker-compose.yml` 已同步配置。Phase 6/7 命中率优化与线上 A/B 待真实流量评估。 |
| 工具使用与规划增强 | `TOOL_USE_AND_PLANNING_REQUIREMENT.md` | **新增** — LLM 自主工具使用 (Function Calling + ReAct + 动态重规划) 的完整需求定义和实施方案。Phase 1 (P0) 已完成：FC 基础设施 + Agent 内 ReAct 循环 + 工具层统一。 |
| 工具调用排序与调度 | `TOOL_CALL_ORDERING_REQUIREMENT.md` / `TOOL_CALL_ORDERING_PLAN.md` | **🟡 Phase 1 已完成（2026-07-03）** — R-TCO01（依赖图+拓扑排序）和 R-TCO02（先读后写强制执行）已落地：`agents/tool_dependency.py` + `agents/tool_scheduler.py` + `BaseAgent._schedule_tool_batches()`。Phase 2（风险+成本排序）和 Phase 3（可靠性+推断并行）待实施。验证：31 新测试 + 126 回归全通过。 |
| 工具异常结构化反馈 | `TOOL_ERROR_FEEDBACK_REQUIREMENT.md` / `plans/TOOL_ERROR_FEEDBACK_PLAN.md` | **已补强（2026-06-27）** — `StructuredToolError` 已贯穿常见工具失败路径、Pipeline policy/hook 阻断、formatter、ReAct 自动 retry/switch_tool 和 `ToolTrace.recovery_action`；新增 `docflow_tool_errors_total{error_code,tool_name,phase}` 指标记录。验证：`python -m pytest tests/test_tool_error_feedback.py tests/test_structured_error.py tests/test_tool_result_store.py tests/test_hook_and_permission_alignment.py tests/test_react_executor.py tests/test_react_loop.py -q` → **67 passed**。剩余边界：`knowledge_search` 链式 fallback、`write_document` 草稿 fallback、Grafana dashboard 查询。 |
| Agent 工具链前置底座 | `AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md` | **已完成（2026-06-11）** — DG-P1/DG-P2/Agentic RAG 开工前的前置修复线已落地：ToolManager 注入时序、ModelRegistry 懒创建 Agent 工具可见性、文件工具白名单、权限审批闭环、DG-P1 压缩恢复底座、RAG metadata 合同和 per-request Web Search 开关。详见 `plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md`。 |
| 自动模型路由 | `AUTO_MODEL_ROUTING_REQUIREMENT.md` | **✅ 全部完成（2026-06-11）** — R-AUTO-00~09 全部验收通过：AutoRouter 决策 + route trace + 降级链 + health snapshot + 统一输出预算 + length 恢复 + 生成 trace + 前端可解释展示（模型名/Auto标识/降级状态/route reasons/截断提示）。仅 E4 SSE delta 流式和独立 eval cases 为后续增强。详见 `plans/AUTO_MODEL_ROUTING_PLAN.md`。 |
| OpenClaw 式常驻助理能力 | `OPENCLAW_STYLE_AGENT_REQUIREMENT.md` | **新增（2026-06-11）** — 将“OpenClaw 的独特功能”拆成 Gateway/多渠道入口、常驻 session、主动任务、持久任务、隔离 Agent、安全 action loop 和插件化工具治理。当前仅完成需求与计划文档，尚未实现代码。详见 `plans/OPENCLAW_STYLE_AGENT_PLAN.md`。 |
| 结构化+非结构化混合检索 | `HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md` | **✅ Phase 1-2 已完成（2026-07-03），关系源已迁移 MySQL（2026-07-28）** — R-HSR01~08 核心链路落地：`route_data_source()` 三路路由、`database_query` 工具（Text-to-SQL + MCP）、hybrid 并行编排、融合模板和 SQL 安全校验。旧 SQLite MCP Server 缺口已由固定版本 Google MCP Toolbox MySQL prebuilt 取代；schema 自动注入增强仍是后续项。详见 `plans/HYBRID_STRUCTURED_RETRIEVAL_PLAN.md`。 |
| 基线评测与轨迹评估 | `BASELINE_EVAL_AND_TRACE_REQUIREMENT.md` | **新增（2026-06-10）** — P1.0 基线评测 + 智能体轨迹评估的完整需求定义和实施方案。详见 `../plans/BASELINE_EVAL_AND_TRACE_PLAN.md`。 |
| RAG 检索增强 | `RAG_UPGRADE_REQUIREMENT.md` | **R-RAG11 部分完成（2026-06-14）** — 100 case 离线 ablation、category breakdown、Hit@1/MRR@5、Top1 context、answer/citation/refusal accuracy、动态查询路由、doc 级去重和 metadata 软重排已落地；Recall 目标通过，Precision 目标未达成。详见 `plans/RAG_UPGRADE_PLAN.md`。 |
| Agent 自进化 Knowledge Engine | `AGENT_SELF_EVOLUTION_REQUIREMENT.md` / `plans/AGENT_SELF_EVOLUTION_PLAN.md` | **🟡 R-SE01~04 + R-SE06 最小垂直切片完成，完整需求仍进行中（2026-07-28）** — Git diff 事件采集、证据优先 Outcome、候选 revision/去重、八项 Wiki Checker、STAGED Wiki/source refs、成对离线 Eval 和回滚已落地；这不是全部 R-SE01~13。尚缺全量 Agent/Tool/HITL 事件生产者、Reflection/LLM Extractor、人工 Promotion Service、Active Memory/Wiki 在线注入、Claim Graph、长期污染/遗忘评测和生产发布门禁。 |
| 异常处理与恢复增强 | `EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md` | **新增（2026-06-10）** — 7 项需求（R-EH01~R-EH07）。**Phase A/B/C 已完成**：LLM 自动重试、Provider 故障切换、事务性回滚、死信队列消费、跨服务健康检查。Phase D 被 DG Plan 取代。详见 `../plans/EXCEPTION_HANDLING_RECOVERY_PLAN.md`。 |
| 联网搜索 | `WEB_SEARCH_REQUIREMENT.md` | **新增（2026-06-10）** — **Phase 1 (P0) 已完成**：DuckDuckGo 免费搜索 + MCP 工具注册 + Agent 白名单 + ReAct 关键词触发 + 24 条单元测试。详见 `../plans/WEB_SEARCH_PLAN.md`。 |
| Skill 按需加载 | `SKILL_LOADING_REQUIREMENT.md` | **✅ 已完成（2026-06-12）** — R-SL01/R-SL02/R-SL03/R-SL04/R-SL06 已落地：本地 Skill registry、四个 `skills/*/SKILL.md`、L1 目录注入、L2 `load_skill`、ReAct 规划屏障、metadata-driven 文档工具注册、`/skills` 条件过滤、前端 Skill 面板动态加载和 kill switch。R-SL05 MCP 远程 Skill 暂缓。验证：`python -m pytest` → **640 passed**；前端 Vitest → **33 passed**。详见 `../plans/SKILL_LOADING_PLAN.md`。 |
| Skill 安全加固 | `SKILL_HARDENING_REQUIREMENT.md` | **✅ 10 项需求中 10 项已完成（2026-06-19）** — R-SH01~R-SH10: Phase 0 admin 校验 + manifest + 白名单 + body_max_chars + 注入检测 ✅；Phase 1 trigger_keywords + match_by_keywords + ActiveSkillContext + unload_skill ✅；Phase 2 MAX_LOADED + MODE + MAX_CUSTOM_SKILLS + steps + prompt 纪律 ✅；Phase 3 version + snapshot_registry ✅；Phase 4 guardrails + approval 模块 ✅；Phase 5 不可变版本待后续。验证：`python -m pytest` → **729 passed, 0 regressions**。详见 `plans/SKILL_HARDENING_PLAN.md`。 |
| Skill 触发机制精修 | `SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md` | **✅ 全部完成（2026-06-19）** — R-TR01~R-TR04: match_by_keywords_scored 置信度分档 [高推荐]/[低推荐] + Prompt 免责声明("仅供参考") + 语境感知过滤确认 + load_skill_handler 观测日志。验证：`python -m pytest` → **91 passed, 0 regressions**。详见 `plans/SKILL_TRIGGER_REFINEMENT_PLAN.md`。 |
| Skill 冲突仲裁 | `SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md` | **✅ 全部完成（2026-06-20）** — R-CR01~R-CR05: priority 显式优先级 + category 语义匹配度 + conflicts_with 互斥声明 + catalog 平局/互斥标记 + prompt 规则 + 对称校验 + load_skill 互斥阻断 + 仲裁日志闭环。Phase 1+2 已落地。验证：`python -m pytest` → **705 passed, 0 regressions**。详见 `plans/SKILL_CONFLICT_RESOLUTION_PLAN.md`。 |
| MCP 动态服务接入 | `MCP_DYNAMIC_SERVER_REQUIREMENT.md` | **✅ 已完成（2026-06-12）** — R-MCP01~08 已落地：标准 MCP stdio client、registry-only `connect_mcp`、`mcp__{server}__{tool}` 命名、会话隔离、动态刷新、审批 replay、AgentCard 暴露、Streamable HTTP transport 基础和上线门禁。验证：`python -m pytest` → **607 passed, 9 subtests passed**。详见 `../plans/MCP_DYNAMIC_SERVER_PLAN.md`。 |
| 多 Agent 上下文隔离 | `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` / `plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` | **✅ 旧 R-SUB01~09 已完成，现行边界由 Harness 加固方案接管** — 旧双 Orchestrator、HookRegistry 与 DAG isolated 接线已退役；后续隔离变更统一按 Harness Runtime、CapabilitySnapshot、工具白名单和 tenant/user/conversation scope 验收。 |
| 决策摘要与流式 Trace | `STRUCTURED_AGENT_TRACE_REQUIREMENT.md` / `plans/STRUCTURED_AGENT_TRACE_PLAN.md` | **↪ 旧 Reasoning Streaming 专项已并入现行 Trace 路线（2026-08-09）** — provider 兼容解析属于历史已落地能力；后续禁止把原始 reasoning/CoT 作为持久化或产品输出契约，统一使用结构化决策摘要与安全进度事件。 |
| Agent Middleware 与权限管线 | `AGENT_HARNESS_UPGRADE_REQUIREMENT.md` / `plans/AGENT_HARNESS_UPGRADE_PLAN.md` | **✅ 旧 Hook 专项已由 Agent Harness 接管（2026-07-28）** — 类型化 Middleware 是唯一扩展入口，旧 Hook 文件、事件 API 与批准路由已删除；发布状态仍以 Harness Shadow/Canary 门禁为准。 |
| 记忆架构术语与分层精修 | `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` / `MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` | **Phase A+D 已完成，权威关系层已迁移 MySQL（2026-07-28）** — 术语重命名 + MemoryContext 重构 + ContextBuilder 收窄 + MySQL `session_message_log` + Redis→MySQL→ChromaDB 恢复链路 + 压缩原文保全 + 归档全量读取已落地。Phase B（DeclarativeMemoryStore）待实施；SQLite 仅用于 hermetic 测试。 |
| 记忆系统简化与三策略对齐 | `MEMORY_SIMPLIFICATION_REQUIREMENT.md` / `../plans/MEMORY_SIMPLIFICATION_PLAN.md` | **✅ 全部完成（2026-06-26）** — 7 项需求（R-S01~S07）全部实施：删除 `agents/memory_manager.py`、新增 `CompactionPipeline` 统一压缩、新增 `EvictionPolicy` 分区淘汰（TTL+LRU+重要性保护）、`AgentMemoryStore` 语义去重 + `is_deprecated` 支持、注入相似度阈值 0.75 + 标签精简、砍除 `MULTI_TURN_MEMORY_ENABLED`/`TOPIC_SWITCH_ENABLED`/`ENTITY_EXTRACT_L2_ENABLED` 3 个无效开关、新增 `ReflectionExtractor` LLM 反思机制。验证：全量 1044 passed, 2 skipped。 |
| Small-to-Big 句子窗口检索 | `SMALL_TO_BIG_RETRIEVAL_REQUIREMENT.md` / `../plans/SMALL_TO_BIG_RETRIEVAL_PLAN.md` | **✅ Phase S2B-1~5 已实施（2026-06-27）** — R-S2B01~S2B07 共 7 项需求落地：`core/sentence_window_chunker.py` 双层切分器（21 tests）、`DocumentKnowledgeBase.index_document_sentence_window()` 入库、`search()` expand_to_parent/window_size 检索展开、`_expand_to_parent_chunks()` + `_assemble_window_context()` 窗口组装、`DocumentWorker` 灰度开关、`trim_rag_context()` expanded parent 全量保留 + 极端情况省略说明。`SENTENCE_WINDOW_INDEXING_ENABLED=1` / `SENTENCE_WINDOW_SEARCH_ENABLED=1` 已开启。Phase S2B-6 量化评测待执行。 |
| 上下文压缩管线升级 | `CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md` | **✅ 核心闭环已完成（2026-06-12）** — R-CC00~07 已落地：工具结果持久化、`read_tool_result`、原子 span 裁剪、窗口兜底、transcript、reactive retry、`compact` 控制工具和 micro 占位。R-CC08 仍保留容量水位清理、transcript TTL/数量清理和真实 smoke gate 为生产增强。验证：`python -m pytest` → **672 passed**。详见 `plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md`。 |
| Headroom 上下文优化 | `HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md` | **P0/P1 已完成并全量验证（2026-06-23）** — 新增可选 `ContextOptimizer`，接入工具输出 prompt 视图、`ContextCompactor` L2.5、`trim_rag_context()` 后置 RAG audit/optimize 和 `MemoryManager._compress()` 历史摘要输入预压缩；默认关闭，未安装 Headroom 时 no-op，Docker 通过 `INSTALL_HEADROOM=1` 可选安装。同步修复 `connect_mcp` admin + runtime approval 安全门禁和测试隔离漂移。验证：`.venv\Scripts\python.exe -m pytest -q` -> **907 passed, 1 skipped**；`python -m compileall core agents memory mcp tests` 通过。P2 的 CCR retrieval、proxy/MCP 和收益 dashboard 未启用。详见 `plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md`。 |
| Agent Loop 升级 | `AGENT_LOOP_UPGRADE_REQUIREMENT.md` | **新增（2026-06-11）** — 对照 learn-claude-code s01 Agent Loop 的"循环内核极简、复杂度叠加在外层"架构哲学，将 `_handle_react` 从 200 行推断式循环重构为 ~40 行纯编排循环。含 5 项需求（R-AL01~R-AL05）：finish_reason 统一终止判断、needsFollowUp 显式循环控制、LoopState 对象、循环结构瘦身、length 循环语义对齐。当前仅完成分析/需求/计划文档，尚未实现代码。详见 `../analysis/AGENT_LOOP_S01_ANALYSIS.md`、`../plans/AGENT_LOOP_UPGRADE_PLAN.md`。 |
| Agent 死循环防护 | `AGENT_DEAD_LOOP_PREVENTION_REQUIREMENT.md` | **✅ 全部完成（2026-07-03）** — 5 项需求（R-DL01~R-DL05）全部实施。新增 35 条测试全部通过；全量 1270 passed, 0 新增回归。详见 `plans/AGENT_DEAD_LOOP_PREVENTION_PLAN.md`。 |
| 文档生成自规划 | `DOCUMENT_SELF_PLANNING_REQUIREMENT.md` | **更新（2026-06-12）** — R-DG07 以 **Skill** 形态落地（`skills/document-generation/SKILL.md` + `plan_document` 工具），复用 SkillScanner 自动扫描注册。5 项子需求（R-DG07-S1~S5），含 **默认 DOCX 格式 + 用户可覆盖** 的格式协商规则。详见 `plans/DOCUMENT_SELF_PLANNING_PLAN.md`。 |
| 文档导出与下载 | `DOCUMENT_EXPORT_DOWNLOAD_REQUIREMENT.md` | **已加固（2026-06-16）** — ED-P0 已具备多格式导出引擎、下载 API、前端下载卡片；本轮补齐 generated file 质量门、前端 API origin 下载、DOCX 直接 run 级可见格式和 Docker 运行时同步验证。详见 `plans/DOCUMENT_EXPORT_DOWNLOAD_PLAN.md` 与 `../bugfix_records/BUGFIX_LOG.md` DOCX-009。 |
| 领域风险内容安全体系 | `DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md` / `DOMAIN_RISK_CONTENT_SAFETY_PLAN.md` | **✅ 全部完成（2026-07-08）** — R-DRS01~07 全部落地：领域风险分类器（两阶段：规则+LLM）+ 四级输出控制策略 + 16模板免责声明 + 来源标注与时效性 + 5级渐进降级管道 + 专业资源库(30+条) + 用户确认机制。新增 7 个 core 模块 + 6 个 config + 2 个测试文件。验证：58 passed。Git commit: `a815da0`。 |
| 纵深防御护栏体系 | `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md` / `GUARDRAIL_DEFENSE_IN_DEPTH_PLAN.md` | **✅ L1/L3 已全面就绪（2026-07-08）** — `core/input_guard.py`（规则级+moderation API，100+ 词库）和 `core/output_guard.py`（PIIScanner + ModerationCheck + ConsistencyChecker，50 tests）已落地并接入全部 5 个 LLM 入口（`/chat` `/chat/stream` `/documents/chat` `/documents/chat/stream` 飞书 webhook）。L2 执行约束（PreExecutionPipeline + PermissionGate）和 L4 人工审核（ApprovalLifecycleManager）此前已就绪。Git commit: `1438a4d`。 |
| 知识冲突处理 | `KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md` / `KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md` | **✅ 全部完成（2026-07-03）** — R-KCR01~06 已落地：索引元数据校验 + 权威性时效性加权检索 + Layer1/Layer2 冲突检测器 + 冲突感知 Prompt 注入 + 全链路元数据透传 + 过期审核脚本。验证：新增 41 tests，全量 1310 passed, 0 新增回归。 |

## 2.1 当前路线

当前路线已收口为“评测先行的机制增强 P1”，不再按大而全架构升级推进。

```text
P1.0 基线评测 🟢（框架 + 100 条 RAG 量化 case + fact 指标 + baseline/lexical/hybrid/after/cache 报告）
P1.1 混合检索 🟢（BM25 + RRF HybridRetriever 已接入 knowledge_search/doc_search，HYBRID_RETRIEVAL_ENABLED=true）
P1.2 Memory 可信治理 🟢（verified_level 四级 + source_priority，AgentMemoryStore 已落地）
MSP-P0 记忆作用域策略 🟢（已实施：`agent_memory_search` principal/context 绑定、`visibility_scope` metadata、同文档授权跨会话召回、user-scope 低预算注入；默认灰度关闭）
P1.3 RAG Precision / 动态检索路由 🟡（R-RAG11/R-SE00 共享 policy、service-path、Shadow/rollback 已完成；Precision 目标未达成，生产默认仍为 control）
P1.4 知识冲突处理 🟢（R-KCR01~06 Phase 1/2/3 全部完成：元数据校验 + 检索加权 + 冲突检测 + Prompt注入 + 审核工具。41 new tests, 1310 passed）
P1.5 健康状态 �（HealthChecker 新增 Qwen Provider + Media Worker 检查）P1.6 领域风险内容安全 🟢（R-DRS01~07 Phase 1-6 全部完成：分类器+输出控制+免责声明+来源标注+降级管道+资源库+用户确认。58 tests passed）P1.5 图片/音频/文档统一演示闭环（暂缓）

R-RAG03 中文Embedding 🟢（embedding_factory + bge-large-zh-v1.5，ENV: EMBEDDING_MODEL）
CM-A 上下文记忆Phase A 🟢（A1-A5 全部完成）
DG-P0 文档生成Phase 0 🟢（文件工具5件 + 权限门3道 + Hook系统）
ATF-P0 Agent 工具链前置底座 🟢（工具注入 + 文件工具白名单 + 权限审批闭环）
ATF-P1 Agentic RAG metadata 底座 🟢（metadata 合同 + 检索透传 + hybrid 不丢字段）
AMR-P0 自动模型路由 🟢（AutoRouter 决策 + route_trace + 降级链 + health snapshot）
MS-ALL 多模型切换全需求 🟢（R-MOD-01~10 全部完成：多模型配置含缺 Key 汇总报错、API 参数校验、Agent 二维池、前端选择器含价格角标气泡、降级熔断、AutoRouter、输出预算统一、length 恢复、生成 trace、自定义模型含 SSRF 校验。仅 E4 SSE delta 后续增强。）
DG-P1 文档生成Phase 1 �（**2026-06-12 已完成**：R-DG07 自规划以 **Skill** 形态落地。`skills/document-generation/SKILL.md` + `tools/planning_tools.py` + `write_document` 追加模式。14 条单元测试 PASS。DG-P1 完整。ED-P0 导出下载已完成并于 2026-06-16 加固。）

ED-P0 文档导出下载 �（**2026-06-12 已完成**：`tools/export_engine.py` 多格式引擎（docx/pdf/html/md/txt，默认docx）+ `GET /documents/download/{filename}` 下载端点 + `ChatResponse.generated_file` 字段 + `reportlab` PDF 支持。12 条单元测试 PASS。后续进入 ED-P1 格式选择器与 PDF/HTML 质量保障。）

ED-P0 2026-06-16 加固说明：文档导出下载已补齐三段回归防护：非最终正文误导出拦截、前端下载 URL 指向后端 API origin、DOCX 可见文本直接 run 级格式；并已同步到 Docker `docflow-app` 运行时，容器下载探针复检 `visible_runs=10`、`missing_direct_format=[]`。后续 ED-P1 仍聚焦格式选择器、PDF/HTML 质量保障和可视化渲染验收。

MA-P0 多智能体协作 P0 🟢（R-MA01 Critic-Reviewer + R-MA02 LLM Supervisor）
MA-P1 多智能体协作 P1 🟢（R-MA04 ExecutionRouter + R-MA03 Agent Pipeline + R-MA07 流式 + R-MA08 成本）
MA-P2 多智能体协作 P2 🟢（R-MA05 Agent-as-Tool）
MA-P3 多智能体协作 P3 🟢（R-MA06 Agent Card 标准化）
MA-P1-03 多智能体协作 🟢（R-MA09 / R-SYN SynthesisAgent）
EBC-CORE 下一代 EvidenceBoard 协作 🟢（Phase 0-5 核心工程与 Phase 6 Router/API/UI/配置接入完成；开发默认 Shadow、生产默认 disabled；正式 Shadow 报告、Canary 与 Enforce 门禁待执行）
PRG-P0 Prompt 模板治理 🟢（PromptRegistry 运行时接入、版本 trace、严格元数据校验、生产版本/SHA 绑定）
PC-Phase0-5 Provider Prompt Caching 🟢（cache usage 解析、trace/fingerprint、OpenAI/Anthropic opt-in 配置和 Docker/env 开关已落地；主动注入默认关闭，线上 A/B 待真实流量）
TP-P0 工具使用与规划 Phase 1 🟢（R-TP01/02/03 Function Calling + ReAct + 工具层统一）
SR-ALL Agent 自我反思增强 🟢（R-SR01~05 全部完成：确定性规则评估 + 逻辑一致性第 6 维度 + 回退择优 + Supervisor 质量门禁 + 可配置化。1203 passed）
UX-TRACE-1 回答深度与执行轨迹 🟢（Phase 1-5 全部完成：answer_mode + trace_summary + 前端控件）
EH-A 异常处理 Phase A 🟢（R-EH01 LLM API 调用自动重试 + 指数退避）
EH-B 异常处理 Phase B 🟢（R-EH02 Provider 故障切换 + R-EH03 事务回滚 + R-EH04 死信队列消费；**DEAD-001 已修复**：LLMProviderRouter 已接入 AgentOrchestrator 生产链路，多 Provider 自动熔断切换）
EH-C 异常处理 Phase C 🟢（R-EH05 跨服务健康检查）
EH-D 异常处理 Phase D ⏭️（R-EH06/07 被 DG Plan §3.2 取代）
WS-P0 联网搜索 Phase 1 🟢（R-WS01/02/03 DuckDuckGo 免费搜索 + MCP 工具 + 白名单 + 关键词触发）
OA-P0 OpenClaw 式常驻助理安全底座 🔴（安全 Action Loop + 权限审批闭环 + 文件工具白名单）
OA-P1 OpenClaw 式常驻助理平台化 🔴（持久任务 + Gateway/Channel + Agent Workspace 隔离）
LT-P1 跨天长任务 🟡（Phase 1 步骤持久化+断点恢复已完成，Phase 2-3 待实施）
SL-P0/P1/P2 Skill 按需加载 🟢（本地 registry + L1/L2 load_skill + metadata-driven 注册 + 条件激活）
SH-P0~P4 Skill 安全加固 🟢（R-SH01~R-SH10: admin 校验 + 注入防护 + 白名单 + 预算管理 + 版本快照 + 护栏框架 + 审批，测试 729 passed）
TR-P0 Skill 触发机制精修 🟢（R-TR01~R-TR04: 置信度分档 + Prompt 免责 + 观测日志，测试 91 passed）
CR-P0 Skill 冲突仲裁 🟢（R-CR01~R-CR05: priority + category + conflicts_with + catalog 标记 + 互斥阻断 + 日志闭环，测试 705 passed）
MCP-P0/P1/P2 MCP 动态服务接入 🟢（R-MCP01~08 已完成：stdio client + connect_mcp + scope 隔离 + 审批 + AgentCard + Streamable HTTP transport + runtime guards）
SUB-P0/P1/P2 Subagent 上下文隔离 🟢（R-SUB01~09 已完成：隔离请求 + 只读工具白名单 + AgentTool/DAG isolated + 父级只读缓存 + 结构化失败码）
RS-P0/P1/P2 Reasoning Streaming 🟢（R-RS01~08 已完成：原生 reasoning 解析 + Agent 聚合 + SSE token 事件 + 前端思考面板）
HP-P0/P1/P2 Hook 与权限管线对齐 🟢（R-HP01~06 已完成：主循环 hook、文件权限 hook、ToolSpec、默认 hook）
CC-P0/P1/P2 上下文压缩升级 🟢（R-CC00~07 核心闭环已完成；**CFG-002 已修复**：`CONTEXT_COMPACTION_PIPELINE_ENABLED` 默认值改为 `\"1\"`，四级压缩管线默认启用；R-CC08 生产治理增强待补）
HR-P0/P1 Headroom 上下文优化 🟢（可选依赖 + 默认关闭；工具输出、ContextCompactor L2.5、RAG audit/optimize、历史摘要输入预压缩已落地；CCR/proxy/MCP/dashboard 保持关闭）
AL-P0 Agent Loop 升级 🔴（R-AL01/02 finish_reason + needsFollowUp 循环控制加固，详见 `AGENT_LOOP_UPGRADE_REQUIREMENT.md`）
BR-P0/P1 业务风险审计第一轮 🟡（API 鉴权、审批绑定、文件/ToolManager/MCP/Feishu 加固和调度器 bug 已完成；密钥轮换、CSRF、历史 owner/tenant 迁移、成本预算、Nginx 安全头仍待补）
```

当前状态：现有 P0+P1+P2+P3 Supervisor/DAG 多智能体主链路已全部完成；下一代 EvidenceBoard 仅完成文档审查，不能计入已实现能力，也尚未改变当前开发优先级。Phase 1 TP (P0) LLM 自主工具使用闭环已完成。**P1.1 混合检索已接入 knowledge_search 与 doc_search**（BM25+RRF HybridRetriever，失败降级纯向量；文档 worker 和媒体/OCR/ASR 入库后刷新 documents BM25）。**R-SE00 已完成线上/离线工程对齐**；旧 R-SE00 报告已于 2026-07-28 退役，现行四臂重测以 `reports/sag_rag_comparison.md` 为准：SAG Vector 相对同策略控制臂没有综合收益，SAG Multi 的 P95 为 `6140.54ms`，因此生产默认仍为 control，不能描述为质量门禁通过。**P1.2 Memory verified_level 已落地**（四级可信度 + source_priority）。**P1.4 健康检查已扩展**（新增 Qwen Provider + Media Worker 检查）。R-RAG03 中文 Embedding 已落地（core/embedding_factory.py 支持 bge-large-zh-v1.5 等4种模型，迁移/阈值标定脚本已提供）。
Context Memory Phase A 全部完成（A1-A5: Agent Memory 自动注入 + scratchpad + SSE 统一 + 去重优先级）。
DG Phase 0 已落地（tools/file_tools.py 5件 + agents/permission.py 3道闸门 + agents/hooks.py 4事件）。
ATF 前置底座已落地（ToolManager 注入/刷新、文件工具白名单、replay-on-approve 权限审批、ContextCompactor、RAG metadata 合同、per-request web search 控制）。
自动模型路由 P0+P1 已全面落地（AutoRouter 决策、降级链、`route_trace`、`auto_policy` API 透传、Registry health snapshot、输出预算统一、length 恢复、生成 trace、前端可解释展示）。独立 eval cases 和 SSE delta 流式体验为后续增强项。
后端 `.venv\Scripts\python.exe -m pytest -q` 全量 **980 passed, 1 skipped**；本轮 Prompt Caching 专项 + 相关回归 **18 passed**，扩展受影响回归 **92 passed**。前端本轮未改动但已复测：Vitest **41 passed**，`npm run build` 通过。

**2026-06-12 DEAD-001/CFG-002 修复**：
- 🔧 跨 Provider 故障切换接入生产链路：`LLMProviderRouter.from_model_registry()` 自动从 ModelRegistry 构建多 Provider 路由器，`AsyncLLMMessages.create()` 在 router 存在时自动委托；主 Provider 连续失败 3 次后熔断 60s 并切换备用 Provider。
- 🔧 上下文压缩管线默认启用：`CONTEXT_COMPACTION_PIPELINE_ENABLED` 默认值 `"0"` → `"1"`，四级压缩（snip → 预算 → 持久化 → LLM 摘要）在默认部署中自动生效。
- 📝 详见 `PROJECT_CHANGELOG.md` § 2026-06-12。

P1 review 结论：

| 方向 | 已有能力 | P1 真实缺口 |
|---|---|---|
| 调度 Agent | 已有 `IntentRecognizer`、`AgentOrchestrator`、`ExecutionRouter`（三策略路由）、`AgentPipeline`（顺序流水线）、`SynthesisAgent`（结果综合）。注：`ReActToolPlanner` / `ReActToolExecutor` 已于 2026-06-27 随工具链路简化移除，ReAct 循环统一走 Function Calling 主路径。 | `ExecutionRouter` 决策已落为 `execution_route` 并透传至 `/documents/chat` 与 `/documents/chat/stream`；后续缺口转为独立 eval cases 和前端展示优化。 |
| 检索 | **🟢 已完成**：`HybridRetriever`（BM25 + 向量 RRF 融合）已接入 `knowledge_search` API。**R-RAG03 中文 Embedding 已落地**（`core/embedding_factory.py`，bge-large-zh-v1.5 等4种模型，`EMBEDDING_MODEL` 环境变量切换）。 | — |
| Memory | **🟢 已完成**：`verified_level` 四级（unverified_model_output/evidence_bound/tool_verified/human_verified）+ `source_priority` + `content_hash` 去重 + TTL 自动清理。 | 缺 importance 动态评分和对应评测 case。 |
| 监控 | **🟢 已完成**：`/health` 扩展为 6 组件检查（ChromaDB/Redis/LLM/Worker/Qwen/MediaWorker），`HealthChecker` 已落地。 | — |
| 评测 | **🟢 已完成**：100 条固定 RAG 量化 case，覆盖明确规则、多条件组合、边界条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写；**R-RAG11 部分完成**：category breakdown、Hit@1/MRR@5、Top1 context、answer/citation/refusal accuracy 和动态 router ablation 已落地。 | 仍属于离线合成小基准，缺真实端到端生产数据验证；Precision@5 0.2420 / Context Precision@5 0.2980 未达到 R-RAG11 第一阶段目标。 |

## 3. 当前已验证能力

| 能力 | 状态 | 验证 |
|---|---|---|
| MySQL 文档/任务/chunk 持久化 | 已完成 | `python scripts/docflow_smoke.py`（输出 `docflow_mysql_smoke_ok`） |
| Agent memory 基础写入/检索 | P0 已完成 | `python -m unittest tests.test_agent_memory` |
| Agent memory 结构化摘要和基础证据绑定 | 已完成 | `python -m unittest tests.test_agent_memory tests.test_react_executor` |
| 多模态输入归一化 | P0 已完成 | `python -m unittest tests.test_multimodal_input` |
| 音频 ASR 适配器 | 适配器已完成 | `python -m unittest tests.test_multimodal_extraction`；覆盖 Qwen `input_audio` payload、OpenAI multipart payload、缺 key `unavailable` 和 fallback。 |
| 图片 OCR/caption 适配器 | 适配器已完成 | `python -m unittest tests.test_multimodal_extraction`；覆盖 Qwen OCR/VL `image_url` payload、OpenAI Responses payload 和 PaddleOCR 结果解析。 |
| 媒体文件持久化 | 已完成 | `python -m unittest tests.test_media_store tests.test_multimodal_api`；`python -m unittest discover -s tests`；原始媒体保存到 `data/media/{media_id}/original{suffix}`。 |
| 媒体元数据表 | 已完成 | `media_assets` / `media_extractions` 使用统一 MySQL 关系层，成功、失败、`unavailable`、`skipped` 抽取结果都可审计。 |
| 媒体 RAG 入库 | 已完成并复测 | `success` / `skipped` 且文本非空的媒体抽取会写入 ChromaDB `documents` collection，metadata 保留 `media_id`、`extraction_id`、`source_type=media_extraction` 等审计字段；`/documents/chat` sources 可透传媒体证据。 |
| 音频证据问答闭环 | 已完成并验证 | 音频/媒体类 query 会扩大召回并优先返回 `media_extraction audio`；ReAct 上下文使用短证据列表，避免音频转写被长文档片段截断。验证：`python -m pytest`、`/react/execute` 和 `/documents/chat` 首个 source 为 `media_extraction/audio`。 |
| Qwen 多模态运行配置 | 音频已验证，图片待验收 | 本地 `.env` 已切回 `qwen_asr` / `qwen_ocr` / `qwen_vl`，使用 `DASHSCOPE_API_KEY` 作为统一云端凭证；Docker Compose 已挂载 `./data/media:/app/data/media`；真实录音样例已完成 ASR、入库和问答 sources 验证。 |
| PDF/DOCX/PPTX 基础文本抽取 | 已完成 | 新增统一文档文本抽取模块，支持 `.pdf` / `.docx` / `.pptx` 上传后的正文抽取、切片、索引、摘要和关键词处理。 |
| 前端文档列表 API | 已完成 | 新增 `GET /documents`，返回前端工作台需要的轻量字段，状态收敛为 `queued / processing / ready / failed`。 |
| React/Vite Web 工作台 MVP | P0 已完成 | 新增 `frontend/`，单 `doc_id` 上下文，支持文档上传轮询、媒体上传、文档聊天、sources 和 tool traces 证据面板；刷新后可从 `/documents` 自动恢复 ready 文档，媒体上传前会兜底恢复 `currentDoc`；`npm run build` 通过，Playwright 已检查桌面和移动布局。 |
| DeepSeek LLM 运行配置 | 已完成并验证 | `.env` 中 `DEEPSEEK_API_KEY` 已与 `OPENAI_API_KEY` 分离，`docflow-app` 已重建并读取新配置；DeepSeek 直连 `/chat/completions` 返回 `HTTP 200`，`/documents/chat` 可返回正常 agent 响应和真实 sources。 |
| GLM-5.1 模型接入 | 已完成并验证 | 通过 ModelRegistry 接入智谱 GLM-5.1（provider=glm, base_url=`https://open.bigmodel.cn/api/paas/v4`, model_id=`glm-5.1`, max_tokens=131072, cost=0.08x）。`AsyncLLMMessages` 支持 `default_params` 透传 `thinking={"type":"enabled"}`；Orchestrator 自动检测 GLM provider 并注入思考模式。全量 506 测试 PASS，真实 API 连通验证通过。 |
| Reasoning Streaming | 🟢 已完成 | `AsyncLLMMessages.create_stream()` 解析 `reasoning_content`/content/tool_calls/usage；`AgentResponse`/`OrchestratorResult` 聚合 reasoning；`/chat`、`/documents/chat` 和 SSE `done` additive 返回 `reasoning_content`；开启 `REASONING_STREAMING_ENABLED=1` 后发送 `thinking_*`/`answer_*`；前端 `ThinkingPanel` 和 POST SSE parser 已接入。验证：`python -m pytest -q` → **646 passed, 9 subtests passed**；前端 Vitest 33 passed；`npm run build` 通过。 |
| Hook 与权限管线对齐 | 🟢 已完成 | `HookRegistry` 支持 sync/async handler 和 `before_agent_stop`；`BaseAgent._handle_react()` 覆盖入口、工具前后、退出和返回 hook；`AgentOrchestrator.inject_hook()` 覆盖已有/未来 Agent；文件工具权限迁移到 `create_file_permission_hook()`；`ToolSpec` 批量注册和默认 hook 已落地。验证：`python -m pytest` → **672 passed**；前端 Vitest 33 passed。 |
| 上下文压缩管线升级 | 🟢 核心闭环已完成 | `core/tool_result_store.py` 提供大工具结果持久化和 `read_tool_result` 分页读回；`ContextCompactor` 支持原子 span 裁剪、窗口兜底、micro 占位、transcript、reactive retry 和 active compact；`BaseAgent` 对 `compact` 控制工具特殊处理。剩余生产增强：容量水位清理、transcript TTL/数量清理和真实端到端 smoke gate。验证：`python -m pytest` → **672 passed**。 |
| 自动模型路由 (AMR-P0) | P0+P1 已完成 | `core/auto_router.py` 已实现确定性 AutoRouter；`/documents/chat` 返回 `model_route`、`generation` 和实际 `model_used`；`AgentOrchestrator` 支持模型降级链；`ModelRegistry` 缺 Key 汇总报错 + health snapshot；前端回复气泡展示模型名/Auto标识/降级状态/route reasons/截断提示；`agents/output_budget.py` 统一输出预算 + length 恢复。验证：`python -m pytest` → **540 passed**；`cd frontend && npm test` → **33 passed**；`npm run build` 通过。 |
| ReAct 工具规划（已废弃） | 已于 2026-06-27 移除 | 原 `ReActToolPlanner` 已删除（`agents/react_planner.py`），工具选择统一走 LLM Function Calling |
| ReAct 工具执行和 trace 持久化 | 已完成 | `python -m pytest tests/test_react_executor.py -v`（`ReActToolExecutor` 已移除，保留 `ReActExecutionResult` / `ToolTrace` 测试） |
| 语法编译检查 | 已完成 | `python -m compileall api agents core mcp memory evaluation storage workers scripts tests` |
| UX-TRACE-1 回答深度与执行轨迹 | 已完成 | `python -m pytest tests/test_ux_trace_1.py -v` → **36 passed**；`npm run build` / `npm run lint` 通过。 |
| Critic / Supervisor / Synthesis / Agent-as-Tool 全部开启 | 已完成 | 四项高级多智能体功能均在 `docker-compose.yml` 中设置 `=1`。Critic 自动审查每次回答；Agent-as-Tool 注册 3 个互调工具；Supervisor/Synthesis 按需触发。 |
| 高级编排器切换（orchestrator.py） | 已完成 | `api/main.py` 编排器从简单版切换为高级版；`inject_tool_manager()` 真实注入；`ExecutionRouter` 默认启用；`react_traces` 透传。注：`REACT_LOOP_ENABLED` 已于 2026-06-27 移除，ReAct 循环始终启用，不再有开关。 |
| RAG 证据链修复（REACT_LOOP_ENABLED 默认关闭） | 历史记录 | 原 `REACT_LOOP_ENABLED` 已于 2026-06-27 随工具链路简化移除，ReAct 循环统一为唯一路径，不再有开关和前置检索回退。 |
| 前端 ErrorBoundary 全局保护 | 已完成 | `frontend/src/components/ErrorBoundary.tsx` 新建；`main.tsx` 包裹 `<App />`；任何渲染异常被捕获并显示友好回退 UI（错误详情 + 重试/刷新按钮），避免白屏。 |
| removeChild DOM 异常修复 | 已完成 | loading 容器与消息列表分离（`SendingIndicator`）；`sendPhase` 由 `useEffect` 驱动替代原生 `setTimeout`；每条消息局部 `ErrorBoundary`（`SafeMessageBubble`）。`npm run build` / `npm run lint` 通过。 |
| 项目命名统一 | 已完成 | 已完成旧项目名、旧场景文案和旧路由名清理。 |
| 多智能体目录拆分 | 已完成 | `agents/` 从单文件拆分为 10 个模块（`types.py`、`base.py`、`general_agent.py`、`technical_agent.py`、`review_agent.py`、`orchestrator.py`、`critic_agent.py`、`supervisor_agent.py`、`json_utils.py`、`__init__.py`），原 `agent_orchestrator.py` 保留向后兼容。 |
| Critic-Reviewer 质量把关 | 🟢 已完成 | 新增 `agents/critic_agent.py`（R-MA01）；5 维度审查（grounding/accuracy/completeness/format/safety）；审查-修订闭环（最多修订 2 次）；跨请求熔断保护；LLM/JSON 失败降级为通过。`test_critic_agent.py` 28 条测试通过。 |
| LLM Supervisor 任务分解 | 🟢 已完成 | 新增 `agents/supervisor_agent.py`（R-MA02）；LLM 动态分解 + DAG 执行器（拓扑排序/环检测/并行执行/取消传播/失败策略）；JSON 解析失败降级到关键词路径。`test_supervisor_agent.py` 24 条测试通过。 |
| Orchestrator 多智能体集成 | 代码已完成 | `AgentOrchestrator` 增加 `enable_critic()` / `enable_supervisor()` / `_review_and_revise()` / 增强版 `run()`（可选 Supervisor 路径），向后兼容现有 API。 |
| ExecutionRouter 策略路由 | 🟢 已加固 | `agents/execution_router.py` 两级复杂度评估保留；`AgentOrchestrator.run_with_router()` 将 `RouteDecision` 转为 `ExecutionPlan`，`DIRECT_TOOL` / `BOUNDED_REACT` 默认单 Agent，`PLAN_AND_SOLVE` 按需启用 Supervisor；`execution_route` 已进入 API 响应。验证：`pytest -q tests/test_phase2.py tests/test_document_chat_sources.py`。 |
| AgentPipeline 流水线 | 代码已完成 | 新增 `agents/pipeline.py`（R-MA03）；顺序多步执行 + 上下文压缩 + 可选 Critic 审查 + 提前终止条件。 |
| CostTracker 成本追踪 | 代码已完成 | 新增 `agents/cost_tracker.py`（R-MA08）；LLMCallRecord/RequestCost 数据模型；多模型单价表；单请求 Token 超限保护；日预算告警。 |
| PromptRegistry 版本管理 | 🟢 已完成 | `agents/prompt_registry.py` 已从纯文本 registry 升级为带 `PromptSelection` 元数据的运行时模板系统；General/Technical/Review/Code Agent、Critic、Supervisor、ExecutionRouter 均已接入；`route_trace["prompts"]` 记录 `version/source/changelog/git_sha`；`PROMPT_STRICT_MODE` 校验元数据，`PROMPT_REQUIRE_VERSION_BINDING` 可禁止 `latest` 并要求代码 SHA。 |
| Provider Prompt Caching | 🟢 Phase 0-5 已完成 | `core/prompt_cache.py`、`core/llm_client.py`、`core/anthropic_adapter.py`、`agents/base.py` 和 `agents/output_budget.py` 已接入 cache usage 解析、trace、hash-only fingerprint、OpenAI opt-in 参数和 Anthropic opt-in `cache_control`；`.env.example` / `docker-compose.yml` 已同步灰度开关，默认 `PROMPT_CACHE_ENABLED=0` / `ANTHROPIC_PROMPT_CACHE_ENABLED=0`，后续需真实流量评估命中率与 A/B。验证：prompt cache focused + related regression 18 passed，extended affected regression 92 passed，backend full 980 passed, 1 skipped，frontend vitest 41 passed，frontend build passed。 |
| SSE 流式响应 | 代码已完成 | 新增 `POST /chat/stream` + `POST /documents/chat/stream`（R-MA07）；progress/task_start/task_done/done/heartbeat 事件；客户端断开自动取消。 |
| Agent-as-Tool | 已完成 | 新增 `agents/agent_tool.py`（R-MA05）；Agent 包装为 MCP Tool；调用深度 ≤2 保护；MCP ToolManager 兼容。 |
| Agent Card 标准化 | 已完成 | 新增 `agents/agent_card.py` + `GET /a2a/agent-cards` + `GET /a2a/agent-card/{type}`（R-MA06）；3 套预置卡片（general/technical/review）。 |
| Phase 2-4 单元测试 | 已完成 | `test_phase2.py`（22 条）+ `test_phase3_4.py`（17 条），全量 **395 passed**。 |
| R-SYN SynthesisAgent | 已完成 | `agents/synthesis_agent.py`（LLM 综合器）；`enable_synthesis()` Orchestrator 集成；`run_parallel()` 和 `_run_with_supervisor()` LLM 综合替代简单拼接；`test_synthesis_agent.py`（20 条 SYN01-SYN07 + 集成测试）。 |
| R-MA05 Agent-as-Tool 补充集成 | 已完成 | `enable_agent_tools()` 统一注册入口；`BaseAgent._agent_tools` + `register_agent_tool()`；`_call_llm()` 支持 `tools` 参数（function calling 链路）；AgentTool 绕过 Critic（有意设计，深度上限 2）。 |
| LLM 自主工具使用 (R-TP01/02/03) | 已完成 | Phase 1 TP (P0)：`llm_client.py` FC 重构、`Tool.to_function_definition()`、ReAct 循环（Thought→Action→Observation）、二级降级链（FC→直接 LLM，关键词 planner 已于 2026-06-27 移除）、Router 默认启用。新增 `tests/test_function_calling.py`（20 条）+ `tests/test_react_loop.py`（17 条），全量 37 条新测试 PASS。 |
| P1.0 基线评测 Phase 1 + RAG 量化 | 🟢 评测链路完成、发布门禁未过 | `evaluation/retrieval_metrics.py`、`evaluation/rag_quant_metrics.py`、`scripts/run_sag_rag_eval.py`；100 条 RAG 量化 case；输出四臂 JSON 与 `reports/sag_rag_comparison.md`。旧 `rag_quant_*` 报告已删除，历史计划中的旧指标不得作为现行基线。 |
| R-RAG11 Precision ablation | 🟡 部分完成 | `mcp/rag_query_router.py`、`tests/test_rag_precision_router.py`；`evaluation/rag_quant_metrics.py`、`scripts/generate_eval_data.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py` 已支持 category breakdown、Hit@1/MRR@5、Top1 context、answer/citation/refusal accuracy、dynamic router/dedup/metadata/rerank 变体；报告显示 Recall 目标通过但 Precision 目标未达成。 |
| 联网搜索 (WS-P0) | 🟢 已完成 | 新增 `mcp/web_search.py`（`WebSearchService` + DuckDuckGo 后端）；`api/main.py` 注册 `web_search` 工具（支持 `WEB_SEARCH_ENABLED` 开关）；`mcp/tool_manager.py` 白名单更新（3 种 Agent 均可调用）；注：原 `agents/react_planner.py` 中的关键词触发逻辑已于 2026-06-27 移除，联网搜索触发由 LLM Function Calling 自主决策；`requirements.txt` 新增 `duckduckgo-search>=5.0`；`tests/test_web_search.py`（24 条 PASS）。 |
| Agent 工具链前置底座 (ATF-P0/P1) | 🟢 已完成 | `api/main.py` 注册完成后注入/刷新 ToolManager；`AgentOrchestrator` 懒创建 Agent 自动注入；文件工具进入 Agent 白名单并可通过 ReAct 写入；`PermissionGate` 支持 pending/approve/deny 和 replay-on-approve；`ContextCompactor` + length/prompt_too_long 恢复；`KnowledgeBase`/`DocumentKnowledgeBase` 透传 metadata 合同；`webSearchEnabled` 请求级控制。验证：`python -m pytest tests/test_agent_toolchain_foundation.py -q`、`python -m pytest tests -q`、`npm test -- --run`、`npm run build`。 |
| MCP 动态服务接入 (MCP-P0/P1/P2) | 🟢 已完成 | `mcp/mcp_client.py`、`mcp/mcp_registry.py`、`mcp/mcp_transport_http.py`、`MCPToolManager` 动态代理和审批链路已落地；默认 `MCP_ENABLED=0`，registry-only 灰度开启；scope A 连接的 `mcp__*` 工具不会泄漏到 scope B。验证：`python -m pytest` → **607 passed, 9 subtests passed**。 |
| Subagent 上下文隔离 (SUB-P0/P1/P2) | 🟢 已完成 | `agents/subagent.py`、`AgentTool(isolated=True)`、`DAGExecutor(execution_mode="isolated")` 和 `AgentOrchestrator` 配置入口已落地；默认白名单只读、递归防护、Hook/ToolManager 治理、可选父级只读缓存和结构化失败码均有测试覆盖。验证：`python -m pytest` → **640 passed, 9 subtests passed**。 |
| Skill 按需加载 (SL-P0/P1/P2) | 🟢 已完成 | `agents/skill_scanner.py`、`skills/*/SKILL.md`、`load_skill` Tool、L1 目录注入、ReAct 规划屏障、`/skills` registry 过滤和前端 Skill 面板动态加载已落地；默认可用，`SKILL_LOADING_ENABLED=0` 可回退。验证：`python -m pytest` → **640 passed**；前端 Vitest 33 passed。 |
| 多模型切换 (R-MOD-01~10) | 🟢 全部完成 | R-MOD-01 多模型配置含缺 Key 汇总报错（`model_registry.py`）；R-MOD-02 API 层模型参数校验（422 + 可用列表）；R-MOD-03 Agent 二维池 (type, model)；R-MOD-04 前端选择器对接（动态加载+Toggle+回复气泡模型名/降级/route reasons）；R-MOD-05 模型降级+熔断；R-MOD-06 AutoRouter 智能决策；R-MOD-07 价格系数颜色标识；R-MOD-08 角标渲染；R-MOD-09 自定义模型含 SSRF 校验；R-MOD-10 输出预算统一+length 恢复+生成 trace+前端截断提示。验证：`python -m pytest` → **540 passed**（含 29 条 model_registry + 18 条 auto_router + 13 条 model_fallback）；前端 33 条测试 PASS；`npm run build` 通过。 |

## 4. 下一步执行顺序

优先级按"每步都有 eval 或测试验收"排序。

| 顺序 | 编号 | 状态 | 工作项 | 完成标准 |
|---|---|---|---|---|
| 1 | P1.0 | 🟢 已完成 | 基线评测 | 框架 + 100 条 RAG 量化 case + baseline/lexical/hybrid/after/cache 报告，覆盖 Recall/Precision/MRR/NDCG、上下文召回/精确度、忠实度、延迟和缓存。 |
| 2 | P1.1 | 🟢 已完成 | 混合检索 | BM25+RRF HybridRetriever 已接入 knowledge_search/doc_search，worker/media 入库后刷新 documents BM25。 |
| 3 | P1.2 | 🟢 已完成 | Memory 可信治理 | VerifiedLevel 四级 + source_priority + content_hash + TTL。 |
| 4 | P1.4 | 🟢 已完成 | 健康状态 | HealthChecker 6 组件（+Qwen Provider + Media Worker）。 |
| 5 | R-RAG03 | 🟢 已完成 | 中文 Embedding | embedding_factory.py，bge-large-zh-v1.5 等4种，EMBEDDING_MODEL 环境变量。 |
| 6 | CM-A | 🟢 已完成 | 上下文记忆 Phase A | A1-A5 全部：Agent Memory 自动注入 + scratchpad + SSE 统一 + 去重优先级。 |
| 7 | DG-P0 | 🟢 已完成 | 文档生成 Phase 0 | file_tools.py(5件) + permission.py(3道闸门) + hooks.py(4事件)。 |
| 8 | MA-ALL | 🟢 已完成 | 多智能体全 Phase | R-MA01~09 全部完成（371+ tests）。 |
| 9 | TP-P0 | 🟢 已完成 | 工具使用与规划 | Function Calling + ReAct + 工具层统一（37条测试）。 |
| 10 | EH-A/B/C | 🟢 已完成 | 异常处理 | LLM重试 + Provider切换 + 事务回滚 + 死信消费 + 健康检查。 |
| 11 | WS-P0 | 🟢 已完成 | 联网搜索 | DuckDuckGo + MCP工具 + 白名单 + ReAct关键词（24条测试）。 |
| 12 | UX-TRACE-1 | 🟢 已完成 | 回答深度与执行轨迹 | answer_mode + trace_summary + 前端控件（36条测试）。 |
| 13 | P1.5 | ⏸️ 暂缓 | 图片/音频/文档统一演示闭环 | 真实图片 OCR 验收 + 视频 worker。 |
| 14 | ATF-P0 | 🟢 已完成 | Agent 工具链前置底座 | ToolManager 注入时序与懒创建 Agent 工具可见性已修复；文件工具进入 Agent 白名单；权限审批 API/UI 最小闭环已落地。 |
| 15 | ATF-P1 | 🟢 已完成 | Agentic RAG metadata 底座 | 文档 metadata 合同；检索结果透传 metadata/raw_similarity_score/source_authority；hybrid handler 不丢字段。 |
| 16 | AMR-P0 | 🟢 已完成 | 自动模型路由 P0 | AutoRouter 决策、route trace、降级链、health snapshot、前端 API 透传已落地。 |
| 17 | AMR-P1 | 🟡 基本完成 | 自动模型路由增强 | 前端可解释展示 ✅、输出预算统一 ✅、length 恢复 ✅、生成 trace ✅。剩余：每日/会话预算实时接入 + 独立 eval cases。 |
| 18 | MCP-P0/P1/P2 | 🟢 已完成 | MCP 动态服务接入 | stdio client、registry-only connect、scope 隔离、审批 replay、AgentCard、Streamable HTTP transport 和 runtime guards；全量 607 tests。 |
| 19 | SUB-P0/P1/P2 | 🟢 已完成 | Subagent 上下文隔离 | 隔离请求、只读工具白名单、AgentTool/DAG isolated、父级只读缓存和结构化失败码；全量 640 tests。 |
| 20 | DG-P1 | 🟡 待继续 | 文档生成 Phase 1 | **2026-06-12 细化**：R-DG07 自规划需求/计划已完成（见 `DOCUMENT_SELF_PLANNING_REQUIREMENT.md` + `DOCUMENT_SELF_PLANNING_PLAN.md`）。预计 0.5d：plan_document 工具 + 大纲注入 + 章节生成串联。完成后 DG-P1 即完整。 |
| 20a | ED-P0 | 🟢 已完成并加固 | 文档导出下载 Phase 0 | **2026-06-16 同步**：多格式导出引擎、下载 API 端点、前端下载卡片已落地；本轮补齐非最终正文拦截、API origin 下载、DOCX run 级可见格式和 Docker 运行时验证。后续进入 ED-P1 格式选择器与 PDF/HTML 质量保障。 |
| 20b | ED-P1 | 🔴 未开始 | 文档导出下载 Phase 1 | 格式选择器 + HTML/MD/TXT 导出 + 排版质量保障。前置依赖：ED-P0。 |
| 21 | DG-P2 | 🔴 未开始 | 文档生成 Phase 2 | 任务系统 + 后台执行 + 团队协议。 |
| 22 | R-RAG04/05/06 | ✅ 已完成 | Agentic RAG / 知识冲突处理 | R-KCR01~06 已落地：元数据校验+权威时效加权、Layer1/Layer2冲突检测、Prompt注入、全链路透传、审核脚本。详见 `KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md`。 |
| 23 | OA-P0 | 🔴 未开始 | OpenClaw 式安全 Action Loop | `REACT_LOOP_ENABLED=1` 灰度验证；文件工具进 Agent 白名单；权限审批 API/UI；action trace 审计。 |
| 24 | SL-P0/P1/P2 | 🟢 已完成 | Skill 按需加载 | R-SL01/R-SL02/R-SL03/R-SL04/R-SL06 已完成：registry、L1/L2、frontmatter、目录规范化、条件激活、上线回退。详见 `plans/SKILL_LOADING_PLAN.md`。 |
| 25 | SL-P3 | ⏸️ 暂缓 | MCP 远程 Skill | R-SL05 不混入本地 Skill Loading；等远程 Skill source 和安全模型明确后另起实现。 |
| 26 | HP-P0/P1/P2 | 🟢 已完成 | Hook 与权限管线对齐 | R-HP01~06 已完成：主循环 hook、文件权限 hook、ToolSpec、默认 hook。 |
| 27 | CC-P0/P1/P2 | 🟢 核心闭环已完成 | 上下文压缩升级 | R-CC00~07 已完成；R-CC08 容量水位清理、transcript TTL/数量清理和真实 smoke gate 作为生产增强。 |
| 28 | OA-P1.1 | 🔴 未开始 | 持久任务与后台执行 | `agent_tasks` 持久化；Supervisor DAG 落库；后台 runner；完成通知注入会话。 |
| 29 | OA-P1.2 | 🔴 未开始 | Gateway / Channel MVP | `ChannelMessage`/`Session`/`Binding` 抽象；WebChat adapter 迁移；同 session 串行队列；至少一个外部渠道试点。 |
| 30 | OA-P1.3 | 🔴 未开始 | 隔离 Agent Workspace | `agent_id`/`agent_dir`/`workspace`；per-agent session/auth/tool allowlist；文件工具默认限制在当前 workspace。 |
| 31 | OA-P2 | 🔴 未开始 | 主动调度与插件治理 | heartbeat/cron 主动触发；tool risk manifest；插件生命周期；安全 eval pack。 |
| 待排期 | EBC-P0 | ⚪ 未开始 | EvidenceBoard 契约、基线与边界冻结 | 按 `plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md` Phase 0 完成类型/反例测试、基线 case、角色矩阵和安全/数据边界；排期前不修改当前 Supervisor/DAG 主路径。 |

## 5. 不允许遗漏的验收线

完整多模态 + ReAct + Agent memory 需求完成前，必须满足：

```text
1. 文本、音频、图片、视频输入都有明确处理路径。
2. 非文本输入能被抽取为文本证据，并进入可检索索引。
3. Agent 能基于 ReAct 执行器调用多个工具，而不是只返回工具计划。
4. 工具调用 trace 可查询、可审计、可测试。
5. Agent memory 绑定证据来源，不能把模型推断当作原文事实。
6. 有单元测试、smoke、至少一组端到端样例验证。
7. 文档中不能把 P0 骨架描述成最终生产能力。
```

## 6. 当前风险

| 风险 | 处理方式 |
|---|---|
| 多格式能力尚未获准生产放量 | XLSX 与扫描/混合 PDF OCR 已接入并实跑，但 Release 门禁未通过，flags 保持关闭；旧版 `.doc` / `.ppt`、复杂版式和表格还原仍需单独推进。 |
| 多模态真实服务未配置 | 适配器已隔离供应商；无 key 或缺本地依赖时返回 `unavailable`，并写入 `media_extractions` 便于审计，不影响服务启动和离线测试。 |
| Qwen 图片/视频样本验收未完成 | 当前运行配置和凭证已切回 Qwen；真实录音已确认 ASR 返回 `success`、文本入库并能在 `/documents/chat` sources 中作为 `media_extraction/audio` 首位召回；图片 OCR/caption 真实样例和视频 worker 仍待验收。 |
| 视频处理成本高 | 视频放在图片/音频之后，先做音轨转写和关键帧抽样。 |
| Web MVP 后端地址未配置 | 前端默认同源请求；本地前后端分离运行时设置 `VITE_DOCFLOW_API_BASE_URL`，否则页面会提示 API 未返回 JSON。 |
| DeepSeek/OpenAI key 混用 | 已处理；`DEEPSEEK_API_KEY` 只用于 DeepSeek 主 LLM，`OPENAI_API_KEY` 只用于 OpenAI 可选能力，`.env.example` 必须保持占位符。 |
| ReAct 工具循环失控 | 固定 `max_steps`、工具白名单、超时、fallback 和 trace。 |
| Agent memory 误导回答 | 强制区分 `source_type`，高风险回答优先引用文档 chunk 和工具结果。 |
| 提交范围混入运行数据 | 提交前检查 `git status -sb` 和 diff，只提交任务相关文件；`.env`、运行数据、`node_modules` 和构建产物不得进入提交。 |

## 7. 最近验证记录

2026-06-10 UX-TRACE-1 全部 Phase 完成后验证：

```text
python -m pytest tests/test_ux_trace_1.py -v    # 36 passed
npm run build                                     # tsc + vite 通过
npm run lint                                      # eslint 通过
```

2026-06-11 ATF-P0/P1 完成后验证：

```text
python -m pytest tests/test_agent_toolchain_foundation.py -q  # 10 passed
python -m pytest tests -q                                   # 501 passed, 9 subtests passed
npm test -- --run                                           # 32 passed
npm run build                                               # tsc + vite 通过
```

2026-06-12 MCP 动态服务接入完成后验证：

```text
python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py tests/test_mcp_approval.py tests/test_mcp_agent_refresh.py tests/test_mcp_runtime_guards.py -q  # 18 passed
python -m pytest                                                                                                                        # 607 passed, 9 subtests passed
```

2026-06-12 Skill 按需加载完成后验证：

```text
python -m compileall agents mcp api
python -m pytest tests/test_skill_scanner.py tests/test_skill_loading.py tests/test_function_calling.py tests/test_tool_concurrency.py tests/test_phase3_4.py tests/test_react_loop.py tests/test_document_list_api.py tests/test_tool_manager.py  # 85 passed
python -m pytest                                                                                                                        # 640 passed
cd frontend; npm test -- --run                                                                                                           # 33 passed
```

2026-06-12 Subagent 上下文隔离完成后验证：

```text
python -m pytest tests/test_subagent.py -q                                                                                              # 18 passed
python -m pytest tests/test_subagent.py tests/test_phase3_4.py tests/test_supervisor_agent.py tests/test_agent_toolchain_foundation.py -q # 77 passed
python -m pytest -q                                                                                                                      # 640 passed, 9 subtests passed
```

2026-06-12 Reasoning Streaming 完成后验证：

```text
python -m py_compile core/llm_client.py agents/base.py agents/orchestrator.py agents/context_compactor.py agents/react_executor.py api/main.py
python -m pytest tests/test_reasoning_streaming.py tests/test_react_loop.py -q  # 24 passed
python -m pytest -q                                                            # 646 passed, 9 subtests passed
cd frontend && npm run build                                                    # tsc + vite 通过
cd frontend && npm test -- --run                                                # 33 passed
```

2026-06-12 Hook/Permission 与上下文压缩核心闭环完成后验证：

```text
python -m pytest tests/test_context_compactor.py tests/test_hook_and_permission_alignment.py              # 21 passed
python -m pytest tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py # 39 passed
python -m pytest                                                                                         # 672 passed
cd frontend && npm test                                                                                   # 33 passed
```

```text
python -m pytest tests
npm run build
docker compose up -d --build docflow
```

运行中 API 验证结果：

```text
/documents/search: 音频类 query 首位返回 source_type=media_extraction, modality=audio
/react/execute: ReAct context 首条 observation 为 media_extraction audio
/documents/chat: sources[0].source_type=media_extraction, sources[0].modality=audio
```

---

## 新增（2026-06-25）：高并发与多租户隔离

| 需求编号 | 主题 | 状态 | 阶段 |
|---|---|---|---|
| R-CTI-01 | 服务端身份可信绑定 | ✅ P0 完成 | Phase 1 |
| R-CTI-02 | 租户运行时配置 | ✅ P0 完成 | Phase 1 |
| R-CTI-03 | LLM 异步队列与并发控制 | ✅ P0 完成 | Phase 2 |
| R-CTI-04 | LLM 速率和 token 配额 | ✅ P0 完成 | Phase 2 |
| R-CTI-05 | HTTP 请求租户级限流 | 🟡 P1 基础 | Phase 1, 7 |
| R-CTI-06 | 数据访问强制 tenant filter | ✅ P0 完成 | Phase 0, 5 |
| R-CTI-07 | 租户级工具白名单 | ✅ P0 完成 | Phase 3 |
| R-CTI-08 | 用户级工具权限 | 🟡 P1 基础 | Phase 3 |
| R-CTI-09 | 租户级 System Prompt 和模型参数 | ✅ P0 完成 | Phase 4 |
| R-CTI-10 | 长任务异步队列 | 🟡 P1 基础 | Phase 6 |
| R-CTI-11 | 租户级缓存和工具结果隔离 | ✅ P0 完成 | Phase 5 |
| R-CTI-12 | 观测、审计和故障可见性 | 🟡 P1 基础 | Phase 7 |

### 新增/变更文件

- **新增** `core/tenant_runtime.py` — TenantRuntimeConfig / TenantRuntimeRegistry / TenantLimitExceeded
- **新增** `tests/test_tenant_runtime.py` — 21 个单元测试
- **修改** `core/security.py` — 多租户 token map（`DOCFLOW_AUTH_TOKEN_MAP`）
- **修改** `core/llm_client.py` — `create()`/`create_stream()` 接入 tenant_id + 并发槽
- **修改** `agents/base.py` — 全链路 tenant_id 传递 + `_apply_tenant_prompt_suffix()`
- **修改** `mcp/tool_manager.py` — 租户工具白名单过滤 + 调用时二次校验
- **修改** `core/compressed_origin_store.py` — 新增 tenant_id 字段和授权
- **扩展** `tests/test_api_security.py` — 新增 7 个 token map 测试

### 验证

```powershell
.venv\Scripts\python.exe -m pytest -q
# → 903 passed, 1 skipped
```

### 详细文档

- 需求：`doc/requirements/HIGH_CONCURRENCY_TENANT_ISOLATION_REQUIREMENT.md`
- 计划：`doc/plans/HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md`
