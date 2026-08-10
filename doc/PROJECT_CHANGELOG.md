# DocFlow 项目修改记录

本文档记录项目级别的命名、架构、功能和文档维护变更。详细任务状态以 `IMPLEMENTATION_TRACKER.md` 为准。

> 文档定位：按日期记录项目级变更、验证摘要和维护动作。
> 何时阅读：需要追溯某项能力什么时候改、改了什么、验证过什么时阅读。
> 不负责：不作为需求状态总表；当前实现状态以 `IMPLEMENTATION_TRACKER.md` 为准。

## 2026-08-09

### 清理过期 Markdown 文档

- 删除已由 Agent Harness、Structured Agent Trace 和多 Agent 上下文隔离加固文档取代的 6 份旧需求/计划。
- 删除 `analysis/PROJECT_ANALYSIS.md` 与 `trackers/PROJECT_CHANGELOG.md` 两份重复旧副本，权威入口统一为 `PROJECT_ANALYSIS.md` 与 `PROJECT_CHANGELOG.md`。
- 删除 `.pytest_cache/README.md` 生成文件，并同步修正文档导航、Tracker、技术手册及关联需求/计划中的引用。

## 2026-07-28

### 候选态知识自更新闭环

- 新增 `knowledge_evolution/`，将 Git diff 与验证证据依次写入幂等 ExperienceEvent、Outcome Resolver、versioned Candidate、Wiki Checker、STAGED Wiki Revision 和成对 Eval；Agent 自报成功不能单独触发候选。
- `knowledge_evolution/store.py` 复用关系型兼容层：Docker/MySQL 保存 `knowledge_experience_events`、`knowledge_candidates`、`knowledge_validation_reports`、`knowledge_wiki_pages/revisions` 和 `knowledge_eval_runs`；显式 SQLite 仅用于 hermetic 单测/demo。
- Wiki Checker 覆盖 Schema、Value、Evidence、Scope、Security、Dedup、Conflict、Freshness；报告绑定 Candidate revision、content hash 和 policy version。同 scope 同标题内容变化必须显式声明 `target_page_id`。
- 新增独立 tenant-scoped Wiki 词法检索与 `knowledge-wiki-paired-v1`，比较 Document-only / Document+Wiki 的 Recall、Precision、MRR、NDCG、引用正确率、P95 和 scope leakage；回归返回 `rollback` 并可废弃当前 Wiki revision。
- 新增 `/knowledge-evolution/git-diff`、Candidate 查询/显式 staging、Wiki search API；`/admin/runtime-capabilities` 增加 knowledge_evolution 状态，明确 `online_injection_enabled=false`。
- 新增 `scripts/run_knowledge_evolution_demo.py` 与固定小型 example；默认结果为 `candidate_count=1 / staged_wiki=1 / keep_staged`。示例只证明链路可复现，不代表真实业务质量增益。
- Compose/.env 同步 `AGENT_EVOLUTION_*`：开发为 `demo`，生产默认 `candidate_only`，自动 promotion、HITL ACTIVE 发布和在线 Wiki 注入继续关闭。
- 验证：知识闭环专项 `11 passed`；加固后 API/配置联合专项 `16 passed`；受影响基础设施 `114 passed`；配置专项 `74 passed`；后端全量 `1847 passed, 1 skipped, 9 subtests passed`。
- Docker 主镜像已重建，`docflow-app` healthy；容器内 MySQL 闭环为 `keep_staged`、`scope_leakage=0`，runtime capability 为 `candidate_only/enabled` 且自动发布/在线注入关闭。首轮自定义 tenant 夹具不一致曾触发安全 rollback，修复后新增跨租户回滚用例并完成复测。

### 删除旧 RAG 基线并完成 SAG 四臂重测

- 删除 14 份旧 `reports/rag_quant_*` / `rag_min_score_calibration.json` 报告，新增 `sag-rag-paired-v1` 评测器和 `current_control / policy_control / sag_vector / sag_multi` 四份 100 case 报告；现行指标以 `reports/sag_rag_comparison.md` 为准。
- `policy_control / sag_vector / sag_multi` 的 Recall@5 为 `0.9800 / 0.9850 / 0.9750`。SAG 相对同策略控制臂没有形成可发布优势；Multi P95 为 `6140.54ms`，两种候选均保持 blocked。
- 真实 MySQL 8.4 + Elasticsearch 8.17.6 + `zleap-sag 0.7.1` + DashScope 路径抽取 63 个事件；跨租户投毒探针通过，100 case scope leakage 为 0。
- 修正 Multi 无事件回退时仍被误标为 `sag_multi` 的归因错误；增加可配置 `SAG_LLM_MAX_TOKENS`，Compose 显式透传 Provider 数据检查开关。
- 删除后 canonical scope/source/event 清零，但实体及 event-entity 派生向量仍会残留，仓库内尚无可验证的安全 GC；删除一致性继续作为生产晋级阻塞项。
- 验证：Python 3.12 SAG + Docker 配置专项 `77 passed`；生产/开发 Compose 静态解析通过。生产 `SAG_RAG_MODE` 继续保持 `disabled`。

### SAG 派生检索与 MySQL-only 生产关系层

- 新增 `core/relational_db.py`，把 Document/Media/Session/Audit/Confirmation/Gateway/Task/Scheduler/HITL/EvidenceBoard/Workbook/Release Ledger 的生产关系存储统一到 MySQL；`DOCFLOW_RELATIONAL_BACKEND` 默认 `mysql`，`DOCFLOW_REQUIRE_MYSQL=1` 时禁止 SQLite 回退。SQLite 分支仅保留给 pytest 临时库。
- production/dev/evaluation Compose 全部使用 MySQL 8.4；删除旧 SQLite MCP server，Google MCP Toolbox 固定 `@toolbox-sdk/server@1.6.0 --prebuilt=mysql`，只读诊断显式放行，`execute_sql` 保持高风险 HITL。
- 新增 `services/sag_retrieval/` 与 `mcp/sag_retrieval.py`，固定 `zleap-sag==0.7.1`、MySQL + Elasticsearch、Bearer 内部边界、`disabled/shadow/enforce`、vector/multi 策略和 fail-closed scope。
- 文档 Worker 和媒体抽取沿用 DocFlow 原始 chunk 发布 SAG，不重新解析/切片；SAG 结果必须携带 `source_chunk_id` 并通过 `DocumentKnowledgeBase.hydrate_sag_results()` 回填 ChromaDB 权威文本，最终引用、阈值、rerank、上下文预算和拒答仍由 DocFlow 控制。
- 为规避 SAG 0.7.1 动态 `source_config_id` 映射为 text 导致 `term` 查询失配，服务端先从 MySQL scope 表获取授权 chunk UUID，再以 Elasticsearch `_id` allowlist + tenant routing 执行 vector/entity/event 检索；DocFlow 客户端再校验 tenant/user/doc/media。
- 文档、媒体完成 index/delete/终态失败清理闭环；`enforce` 或 `SAG_RAG_INDEX_REQUIRED=1` 下派生索引/删除失败会阻断权威操作，避免静默失配。
- 验证：后端全量 `1816 passed, 2 skipped`；MySQL + SAG 最终焦点 `19 passed`；前端 `45 passed` 且 lint/build 通过；真实 Docker MySQL/Elasticsearch/SAG 完成 health/ready、两 chunk index、vector/multi、跨租户空结果、delete 后 canonical scope/source/event 清零。共享实体派生数据不在该删除验证范围内，最新 GC 缺口以上一节四臂重测为准。生产 `SAG_RAG_MODE` 仍默认 `disabled`，正式 Shadow、Canary 和 Enforce 未执行。

### Agent Harness 唯一运行时与变更验证核心工程

- 将高级编排能力迁入 `agents/harness/runtime.py`，API、Router、Supervisor、ReAct 和 EvidenceBoard 使用同一 canonical `run_id`；删除 `agents/orchestrator.py`、`agents/agent_orchestrator.py` 及旧导入路径，不保留进程内旧 Runtime fallback。
- 新增 `contracts.py` 与 `capabilities.py`：Run 创建时冻结模型配置、Prompt/实验分配、Skill、Tool schema/risk、Policy、代码版本和 Memory namespace 的安全 hash；快照进入 Trace 与 HITL checkpoint，不保存密钥、原文 Prompt、文档正文或隐藏 CoT。
- 用类型化 Middleware 替代 `hooks.py`、`default_hooks.py`、`permission_hooks.py`，覆盖 Run/Context/Model/Tool/Checkpoint/Interrupt/Resume/Finalize；安全敏感的 `PRE_TOOL`、`PRE_CHECKPOINT` 默认 fail-closed。
- 高风险工具统一接入 durable HITL Gate/Grant/checkpoint/ledger，删除旧 `/permissions/*`、`/approvals/*` API、旧 Adapter 开关及会重新写入旧路由的脚本；启动时遇到退役环境变量直接失败。
- 新增 `DOCFLOW_MEMORY_NAMESPACE=harness-v1`，统一 Redis key 与 ChromaDB collection；白名单迁移仅接受具备 owner/scope/source/schema/verification 的事实、偏好、批准制品与审计记录，派生向量重建，scratchpad/reflection/hidden reasoning/checkpoint 拒绝迁移。
- 新增 `evaluation/harness/`、`config/harness/` 与 CLI，实现 ChangeSet、EvalRegistry、确定性 ImpactAnalyzer、隔离 baseline/candidate Runner、Eval Integrity 和 GateDecision；零样本、缺失结果、infra failure 或候选自改 Eval 均不能 PASS。
- Dockerfile 构建执行 Retirement Verifier，阻止旧路径、类、路由和开关重新进入制品；后端全量 `1829 passed, 1 skipped, 9 subtests passed`，源码退役扫描与变更计划 CLI 通过。
- 本轮证明核心工程迁移，不宣称真实流量验证闭环：P95/成本/Impact 召回基线、Shadow/Canary、上一签名镜像 + 匹配备份回滚演练，以及经审批的物理旧 namespace 清理仍待执行。

### EvidenceBoard 框架无关多 Agent 协作核心工程

- 新增 `agents/coordination/` 与 `CoordinatorAgent`，实现 DocFlow 自有 `RunGoal / ProgressLedger / WorkItem / ArtifactRevision / EvidenceRef / ReviewDecision / WorkPacket` 契约；运行时按 Board 状态和类型化事件动态推进，不引入 LangGraph、AutoGen、CrewAI，也不以全局 DAG 拓扑调度为协作核心。
- 在现有 HITL SQLite 数据库上增加独立 checksum migration，落地 run-scoped goal/WorkItem/progress/revision/evidence/review/delivery 表；所有权通过 CAS、`lease_epoch`、heartbeat 和 run lease fencing 保护，事件采用 per-consumer claim/ack/nack/dead-letter/replay。
- Specialist Agent 按 capability、权限、健康和固定输入版本主动 claim；结构化产物写入加密物理 ArtifactStore 并发布不可变逻辑 revision，事实类产物必须绑定 EvidenceRef 或显式 inference 标记。跨 run/tenant、过期 lease 和 Shadow claim 均 fail closed。
- ReviewerAdapter 固定发布时 review policy/hash，规则或 LLM disabled/异常/低置信度均映射为 abstain；Coordinator 在两个 specialist revision 被接受后动态创建 synthesis WorkItem，只有审查通过的 synthesis revision 可被显式 adoption，未选择版本标记 not adopted。
- 复用 durable HITL Gate/Checkpoint，新增 `COLLABORATION_REVIEW` 及 subject-specific resolution；人工 Artifact 决定物化为 ReviewDecision，恢复处理继续原 EvidenceBoard Run，不启动重复副作用的独立 fallback Run。
- `ExecutionRouter` 新增 `COLLABORATIVE` 与 `disabled/shadow/canary/enforce`，记录候选、理由、成本/延迟/风险和 fallback；Shadow 使用独立 namespace，只生成计划与 WorkItem，不 claim、不执行工具、不发布 Artifact/创建 Gate、不返回用户结果。Harness 迁移后旧执行引擎 fallback 已删除。
- 新增 `/agent-runs/{run_id}/board|work-items|artifacts|reviews|events` 与版本化 cancel；SSE cursor 签名并绑定 principal/run。前端新增 EvidenceBoard 面板，只展示公开状态、Owner、attempt、等待原因、证据数、审查/采纳状态，不泄露内容引用或隐藏 CoT。
- 配置同步至 `.env.example`、生产/开发/评测 Compose 和 `config/coordination/`；开发默认 `shadow`，生产/评测默认 `disabled`。三套 Compose 静态解析通过，`docflow-docflow:latest` 已基于最终 HEAD 重建，镜像内 CoordinationStore migration 与三份配置 smoke 通过；生产容器按预期保持 `disabled`，但因本机缺少 OIDC issuer/audience/JWKS 被安全启动门禁阻止，未伪造认证配置，因此完整容器健康验收待外部 OIDC 配置就绪。
- 验证：后端 Python 3.10 全量 `1776 passed, 1 warning, 9 subtests passed`；前端 Vitest `45 passed`，ESLint 与 Vite production build 通过。正式 Shadow 报告、Canary、Enforce、生产备份恢复/回滚演练仍未完成，不得表述为生产默认路径。

## 2026-07-27

### EvidenceBoard 下一代多 Agent 协作需求与计划审查定稿（仅文档）

- 新增 `requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md` 和 `plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md`，定义框架无关的 EvidenceBoard、WorkItem claim、ArtifactRevision、ReviewDecision、动态 Coordinator 与事件通知协议；DAG 只保留为迁移期兼容路径。
- 审查后明确拆分物理 Artifact 存储状态与逻辑 revision/review/adoption 状态，并为多个 durable consumer 增加独立 event delivery 语义，避免复用 HITL 单一 `processed_at` 导致漏消费。
- 补齐 Run/WorkItem/Artifact 状态机、claim_declined 与业务 rejected 分界、reject/abstain/blocked 完成门禁、mandatory review fail-closed、goal/review policy 版本固定、Coordinator/delivery fencing、主动 claim loop、版本化 EvidenceRef、迁移 checksum、取消/恢复、Shadow/fallback 和 SQLite 单主机边界。
- 同步 `README.md` 与 `IMPLEMENTATION_TRACKER.md`：当前仅文档审查完成，代码、配置、数据库迁移、Collaborative 路由、Shadow/Canary 和生产切流均未实施，也未改变当前 Supervisor/DAG 行为。
- 验证：五份变更文档的本地 Markdown 链接与 JSON 示例、两份新增文档的表格结构/重复标题、SQL 示例、需求/验收/Phase 连续编号和 `git diff --check` 均通过；四个官方设计依据 URL 均返回 HTTP 200 且关键语义可检索。未运行后端/前端测试，因为本次没有运行时代码或配置变更。

## 2026-07-15

### 多格式文档与自进化 RAG Release 实跑（门禁未通过）

- 完成 Paired Control/Candidate 各 600 case、5 次重复的隔离 service-path 运行；两组 case hash 均为 `6d6fc69a9135aa791df12d1577e70141d875576b51a7a23605fe1eeee32a58cd`。Candidate 宏平均提升 `0.78pp`，95% CI `[+0.34pp, +1.26pp]`，未达到 `+2pp` 晋级线。
- Candidate 入库成功率 `0.9920`、答案准确率 `0.9950`、忠实度 `0.9988`；仍有 XLSX/照片等格式子门禁失败，147 条记录进入人工复核队列。
- 完成 OCB 100 case/39 XLSX 真实运行：35 文件成功，16 个 case 失败；语义答案准确率 `0.3148`、忠实度 `0.7379`，29 条进入人工复核。确定性答案指标对 rubric case 正确记为 N/A，不再与语义 Judge 混算。
- XLSX 增加 50 万 cell、1 万 block、100 万字符、8 MB 单 worksheet XML 四级预算；稳定校验失败不再重试，并按文件缓存失败，防止多个 case 重复上传和解析同一超大工作簿。
- R-SE00 当前 Treatment Recall@5 `0.9900`，但 Precision@5 `0.2420`、Context Precision@5 `0.2980` 仍未通过旧门禁；XLSX、扫描 PDF 与 RAG Candidate flags 均保持关闭。
- 公共数据审计确认 OCB 可执行；OmniDocBench、MP-DocVQA、DocPTBench、XFUND、HiTab 需要显式接受许可或使用条款，未自动下载、未进入自进化数据。
- Paired manifest 最终 SHA-256 为 `b3d58543c46861ed83c1b0b1a3e9db2b37039b6196ed319714b4249cae3b04b5`；OCB case hash 为 `b4cdc0928c021d143d3fb66b386c6cffa5631a037c97e5eda8b0e199a79dfd38`。
- 验证：后端 `1630 passed, 2 skipped`，前端 `43 passed` 且 production build 通过；10 文件/40 case parser smoke 0 失败，compileall 与两套 Compose 配置通过；production/evaluation 镜像已重建，`docflow-app` 使用最新镜像且 `/health` healthy、`/models` 返回 5 项。宿主 80 端口被非 DocFlow 的 `municipal-mesh-control-plane` 占用，故 nginx 未启动，其他 DocFlow 服务健康。

## 2026-07-14

### 多格式文档与自进化 RAG 评测（2026-07-14 工程快照，Release 状态已由 2026-07-15 记录取代）

- 新增 `ParsedDocument/ParsedBlock`，PDF/DOCX/PPTX/XLSX 以结构块入库并透传 page/paragraph/sheet/cell/block/BBox locator；`extract_document_text()` 保持兼容。
- XLSX 支持公式、显示值、合并单元格和隐藏内容隔离；扫描/混合 PDF 按页低文本检测并以 200 DPI OCR；加密、损坏、超页数、空抽取和 OCR 不可用写入稳定 `error_code`。
- 新增独立 `multidoc-eval-v1`、旧 case adapter、N/A 指标、发布门禁、配对 Bootstrap、三次 Judge 多数与人工复核清单；Control/Candidate case hash 不一致时拒绝收益结论。
- 实际生成 `DocFlow-Paired-Bench` 30 包、150 文件、120 问题、600 case，中文/英文 21:9；连续两次生成的 manifest SHA-256 均为 `b6dcfa1583ddf64608f577334cd3c3a14159473c2874af82266eed5b81c380b8`。
- 六个公开集仅提交来源/版本/许可证 Manifest 和准备脚本；受限数据强制 `--accept-license`，数据本体不进入仓库、镜像或自进化记忆。
- 新增隔离 parser/service Runner、五件套报告、Docker evaluation target/profile 和 GitHub Actions 10 文件 Fake OCR smoke。XLSX/扫描 PDF feature flags 默认关闭。
- 验证：最终专项 `31 passed`、受影响回归 `65 passed`、后端全量 `1602 passed, 2 skipped`；10 文件五格式 parser smoke、独立 evaluation Compose project/镜像构建、隔离 API `/health` 和 compileall 通过。完整公开集、真实 OCR/Judge、人工抽检及 Release 门禁尚未运行，不声明质量达标。

### Human-in-the-loop Core Phase 0-3（工程完成，默认关闭）

- 新增 `agents/hitl/`：版本化 Run/Checkpoint/Gate/Grant/Control/Event/Ledger/Feedback Store、CAS/lease/heartbeat/TTL、AES-GCM checkpoint codec、加密 artifact、确定性 RiskEngine、授权/职责分离、Resume Worker、webhook outbox 与低基数指标。
- ReAct、Orchestrator、Agent-as-Tool、Subagent、Supervisor、Task/Background 路径传播 typed interruption；批准后恢复同一 Agent Run，执行前精确消费一次性 Grant，并用 execution ledger 防止副作用重放；非幂等首步崩溃残留转 Recovery Gate。
- 新增 `/human-gates`、`/agent-runs`、SSE replay、artifact 与 pause/resume/cancel API；旧 `/permissions/*`、`/approvals/*` 可切为 durable `202` adapter，带弃用头且不再孤立重放工具。
- 前端新增 Human Gate Card/Panel、服务端授权决策矩阵、风险/阶段/职责分离展示、modify JSON、stale conflict、TaskPanel 控制和刷新后最终结果回取。
- 全部 HITL feature flag 默认关闭。DAG node Store/CAS/增量 replan、共享 Evolution Candidate/Promotion、生产密钥轮换/备份和 Shadow→Canary 未完成，不计入 Core 已完成范围。
- Docker 持久卷验证发现旧 `agent_tasks` 缺少 `tenant_id` 时索引先于列迁移创建；已调整为先 `ALTER TABLE`、再建索引，并增加 legacy schema 回归测试。
- 验证：最终 HEAD 后端全量 `1581 passed, 2 skipped`；风险基线 6/6、accuracy 1.0；前端 Vitest `43 passed`；生产构建与 Docker 全服务重建/健康探针通过。

### R-SE00 Agent 自进化前置门禁 — 线上/离线 RAG 工程对齐

- 新增 `mcp/rag_retrieval_policy.py`：版本化 query route、候选扩召、metadata/business rerank、doc 级预算、稳定 chunk ID 和逐阶段 Trace。
- `DocumentSkillService` 支持 `disabled/shadow/enforce`；Shadow 双跑只返回 control，Trace 不写正文；向量与 BM25 候选在策略前执行 scope 下推和防御复核。
- `scripts/run_rag_quant_eval.py` 增加 `shared_policy`、`online_control`、`--evaluation-path service`、5 次稳定性和 policy/index/code/case 指纹；`compare_rag_quant_reports.py` 输出 provenance、drift 与逐 case Diff。
- `doc_search` 缓存新增策略版本、索引版本、project/document/media 白名单维度；媒体查询的最终优先级不再被 authority boost 反向覆盖。
- 100 case treatment：Recall@5 `0.9900`、Context Recall@5 `0.9617`、Precision@5 `0.2420`、Context Precision@5 `0.2980`、Top-K 5 次一致率 `1.0000`。Precision 门禁未过，Docker/env 默认 `RAG_ONLINE_ALIGNMENT_MODE=disabled`，未开启 Experience/Wiki/Graph。
- 报告：`reports/rag_quant_rse00_control.json`、`reports/rag_quant_rse00_service.json`、`reports/rag_quant_rse00_comparison.md`。
- 验证：R-SE00/关联路径专项 `99 passed`；提交快照后端全量 `1538 passed, 2 skipped`；前端 Vitest `41 passed`；`npm run build` 与 `docker compose config --quiet` 通过。

## 2026-07-08

### SEC-L3-001 补齐 `POST /chat` OutputGuard — L3 输出内容安全过滤全覆盖

- **修改文件（1个）**：
  - `api/main.py` — `chat()` 函数新增 `_output_guard.check()` 调用块，PII 脱敏 → Moderation 拦截 → 一致性修正；`ChatResponse.response` 和记忆写入统一使用经 L3 处理后的 `response_text`
- **文档更新（4个）**：
  - `bugfix_records/BUGFIX_LOG.md` — 新增 SEC-L3-001 修复记录
  - `doc/IMPLEMENTATION_TRACKER.md` — 更新实施日期
  - `doc/requirements/GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md` — 审计结论 L1 30%→95%、L3 55%→95%，调用链路图更新，模块关系表更新
  - `doc/requirements/DATA_PRIVACY_COMPLIANCE_REQUIREMENT.md` — PII 检测完成度 20%→80%，数据流图更新
  - `doc/requirements/DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md` — InputGuard/OutputGuard 状态 需求已定义→已就绪
- **验证**：`python -m pytest tests/test_input_guard.py tests/test_output_guard.py -v` → **50 passed**；`api/main.py` AST 语法校验通过
- **影响**：DocFlow L3 输出内容安全过滤覆盖率从 4/5 入口提升至 5/5（100%）
- **分支**：`main` @ `1438a4d`

### R-DRS01~07 领域风险内容安全体系 — Phase 1-6 落地

- **新增文件（13个）**：
  - `core/domain_risk_classifier.py` — R-DRS01 两阶段领域风险分类器（规则级关键词+LLM语义）
  - `core/output_control_strategy.py` — R-DRS02 四级输出控制策略引擎（NORMAL/CAUTIOUS/RESTRICTED/EMERGENCY）
  - `core/disclaimer_registry.py` — R-DRS03 定制化免责声明注册表（16个领域×风险模板）
  - `core/source_attribution.py` — R-DRS04 来源标注与时效性服务
  - `core/degradation_pipeline.py` — R-DRS05 5级渐进降级管道
  - `core/professional_resource.py` — R-DRS06 专业资源库（30+条）
  - `core/user_confirmation.py` — R-DRS07 用户确认机制（SQLite持久化）
  - `config/domain_risk/high_risk_terms.json` — 高危关键词库（15条，覆盖医疗/法律/心理CRITICAL场景）
  - `config/domain_risk/output_strategies.yaml` — 四级策略配置
  - `config/domain_risk/emergency_messages.yaml` — 7类紧急消息模板
  - `config/domain_risk/disclaimers.yaml` — 16个领域免责声明模板
  - `config/domain_risk/degradation_prompts.yaml` — 5级降级prompt模板
  - `config/domain_risk/professional_resources.yaml` — 30+条专业资源
- **测试文件（2个）**：
  - `tests/test_domain_risk_classifier.py` — 23条（规则级+LLM级+缓存+解析+降级）
  - `tests/test_output_control_strategy.py` — 15条（四级策略+紧急消息+工具权限+前缀+免责ID）
- **修改文件（4个）**：
  - `api/main.py` — lifespan初始化 + `_document_chat_impl()` + `_stream_chat()` 嵌入分类器调用
  - `agents/base.py` — `Request` 新增 `domain_risk` / `system_prompt_override` / `effective_tool_whitelist`
  - `mcp/structured_error.py` — `SuggestedAction` 新增 `REFER_TO_PROFESSIONAL` / `CONFIRM_WITH_USER`
  - `doc/IMPLEMENTATION_TRACKER.md` — 新增领域风险专题行
- **文档新增（2个）**：
  - `doc/requirements/DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md` — 7条需求 R-DRS01~07
  - `doc/plans/DOMAIN_RISK_CONTENT_SAFETY_PLAN.md` — 6 Phase实施方案
- **验证**：`python -m pytest tests/test_domain_risk_classifier.py tests/test_output_control_strategy.py tests/test_input_guard.py -v` → **58 passed**
- **分支**：`main` @ `a815da0`

## 2026-07-03

### R-HSR01~08 结构化+非结构化混合检索 — Phase 1-2 落地

- **新增文件（7个）**：
  - `mcp/data_source_router.py` — `DataSourceRoute` / `SQLResult` / `HybridFusionContext` 数据契约
  - `mcp/database_query.py` — `database_query` 工具 handler（Text-to-SQL + MCP 协议执行 + Phase 1 安全校验）
  - `mcp/hybrid_fusion.py` — `build_hybrid_fusion_prompt()` 融合 prompt 模板
  - `mcp/sql_guard.py` — `validate_sql_safety()` SQL 安全校验（关键字+注入模式检测）
  - `config/query_routing.yaml` — data_source 路由关键词字典配置
  - `tests/test_hybrid_structured_retrieval.py` — 28 条测试（路由+融合+安全+契约）
  - `tests/test_sql_guard.py` — 22 条 SQL 安全测试
- **修改文件（5个）**：
  - `mcp/tool_router.py` — 新增 `route_data_source()` 方法 + `_load_data_source_rules()` YAML 加载
  - `agents/base.py` — 新增 `_try_hybrid_retrieval()` / `_execute_hybrid_path()` / `_execute_structured_path()` 混合检索编排
  - `api/main.py` — lifespan 中注册 `database_query` 工具 + whitelist
  - `mcp/mcp_registry.py` — `MCPServerConfig` 新增 `server_type: str = ""` 字段
  - `.env.example` — 新增 `MCP_SQLITE_ENABLED` / `MCP_SQLITE_DB_PATH` / `DB_MAX_RESULT_ROWS` / `DB_QUERY_TIMEOUT_S` / `DB_CACHE_TTL`
- **文档更新**：
  - `doc/IMPLEMENTATION_TRACKER.md` — 新增混合检索专题行
  - `doc/requirements/HYBRID_STRUCTURED_RETRIEVAL_REQUIREMENT.md` — 8 条需求 R-HSR01~08
  - `doc/plans/HYBRID_STRUCTURED_RETRIEVAL_PLAN.md` — 3 Phase 实施方案
- **验证**：`python -m pytest tests/test_hybrid_structured_retrieval.py tests/test_sql_guard.py -v` → **50 passed**；全量 `python -m pytest tests/ -q` → **1360 passed, 16 failed, 2 skipped**（16 个预存失败与本次改动无关，0 新增回归）

### R-KCR01~06 知识冲突处理全链路 — Phase 1/2/3 全部完成

- **新增文件**：
  - `mcp/conflict_detector.py` — Layer 1 规则 + Layer 2 LLM 冲突检测器，覆盖数字矛盾、结论冲突、范围不一致、术语定义冲突四种类型
  - `scripts/backfill_doc_metadata.py` — 已有文档元数据回填脚本（支持 --dry-run / --doc-id）
  - `scripts/audit_knowledge_base.py` — 知识库过期/多版本审核脚本（支持 --auto-archive / --output report.md）
  - `tests/test_authority_boost.py` — 权威性与时效性加权单元测试（20 case）
  - `tests/test_conflict_detector.py` — 冲突检测器单元测试（14 case，含 Layer1/Layer2/报告结构）
  - `tests/test_conflict_prompt_injection.py` — Prompt 注入单元测试（7 case）
  - `doc/requirements/KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md` — 6 条需求规格（经 5 轮自查修复 22 处问题）
  - `doc/plans/KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md` — 3 Phase 实施方案（经 5 轮自查修复 22 处问题）
- **修改文件**：
  - `mcp/document_knowledge_base.py` — 新增元数据校验（`_validate_metadata_contract`/`_infer_authority`）+ 权威性时效性加权（`_apply_authority_boost`/`_load_authority_weights`）；`index_document()` 入口校验；`search()` 集成加权
  - `mcp/knowledge_base.py` — 复用 document_knowledge_base 的校验与加权函数；`add_documents()` 入口校验；`search()` 集成加权
  - `agents/base.py` — `_build_system_prompt()` 新增 R-KCR04 冲突感知处理指令（5 条原则）
  - `agents/synthesis_agent.py` — `SynthesisResult` 新增 `conflict_report: List[Dict]` 字段
- **设计原则**：渐进叠加（环境变量独立开关）、失败降级（加权失败回退原排序，检测失败回退无冲突）、评测可量化（复用 RAG 100 case 基线）
- **验证**：`python -m pytest tests/test_authority_boost.py tests/test_conflict_detector.py tests/test_conflict_prompt_injection.py -v` → **41 passed**；全量 `python -m pytest tests/ -q` → **1310 passed, 16 failed, 2 skipped**（16 个预存失败与本次无关，0 新增回归）
- **同步**：待 git commit + push + Docker compose build

### R-DL01~05 Agent 死循环防护体系 — 全部完成 (Phase A/B/C)

- **新增文件**：
  - `agents/dead_loop_detector.py` — ReAct 循环死循环检测器：4 条规则（DL-SAME-TOOL/DL-SAME-PARAMS/DL-NO-NEW-INFO/DL-ALL-FAIL），首次警告→再次强制终止
  - `agents/escalation.py` — 人工接管管理器：`EscalationManager` 内存队列 + `EscalationRequest` 数据结构，支持提交/查询/确认/解决
  - `doc/requirements/AGENT_DEAD_LOOP_PREVENTION_REQUIREMENT.md` — 5 条需求规格 R-DL01~05（经 4 轮自查修复 8 处问题）
  - `doc/plans/AGENT_DEAD_LOOP_PREVENTION_PLAN.md` — 3 Phase 实施方案（经 4 轮自查修复 8 处问题）
- **修改文件**：
  - `agents/types.py` — 新增 `TerminationReason` 枚举（9 种终止原因：TASK_COMPLETED/TASK_PARTIAL/TASK_FAILED/INSUFFICIENT_INFO/REPETITION_DETECTED/MAX_STEPS_REACHED/CONTENT_FILTERED/CONTEXT_EXCEEDED/CIRCUIT_BREAKER）
  - `agents/base.py` — `AgentResponse` 新增 `termination_reason` 字段 + `__post_init__` 向后兼容推导；`_handle_react` 集成死循环检测（A2）、升级检查（B1）、硬上限（B2）；`_format_tool_result` 支持部分结果格式化（C1）
  - `agents/subagent.py` — `SubagentResult` 新增 `termination_reason` 字段
  - `mcp/tool_manager.py` — `max_retries` 默认值 0→1
  - `tests/test_tool_retry.py` — 适配新默认值
- **验证**：`python -m pytest tests/test_termination_reason.py tests/test_dead_loop_detector.py tests/test_escalation.py -v` → **35 passed**；全量 `python -m pytest tests/ -q` → **1270 passed, 15 failed, 2 skipped**（15 个预存失败与本次改动无关，0 新增回归）
- **同步**：`git commit 749bcec` + `git push origin main`（14 files, +2830/-532）。Docker daemon 未运行，启动后需 `docker compose build`。

### R-LT01~04 跨天长任务 Phase 1 — 步骤持久化与断点恢复

- **新增文件**：
  - `tests/test_long_running_task.py` — 32 条单元测试（步骤CRUD 10、断点恢复 4、幂等检查 3、暂停/恢复 5、重启恢复 2、兼容性 3、BackgroundRunner 5）
  - `doc/requirements/LONG_RUNNING_TASK_REQUIREMENT.md` — 7 条需求规格 R-LT01~07（v1.0，经 9 处自查修复）
  - `doc/plans/LONG_RUNNING_TASK_PLAN.md` — 3 Phase 实施方案（v1.0，经 9 处自查修复）
- **修改文件**：
  - `agents/task_system.py` — 新增 `agent_task_steps` 表 + `AgentTaskStep`/`ResumeContext`/`IdempotencyResult` 数据类 + 6 个步骤 CRUD 方法 + `TaskStatus.PAUSED` + `pause_task`/`resume_task` + `AgentTask.paused_at_step`
  - `agents/base.py` — `BaseAgent` 新增 `inject_task_manager()` + `_begin_react_step()`/`_update_react_step()`/`_complete_react_step()` 步骤持久化钩子；`_handle_react` 接受可选 `task_id` 参数
  - `agents/background_runner.py` — `_execute_task()` 新增断点恢复（`get_resume_context` + 崩溃残留处理 + 幂等检查）；新增 `build_resume_messages()`/`inject_task_manager_to_agent()`/`set_tool_manager()`
- **设计原则**：向前兼容（同步 Agent 调用 `task_id=None` 走原内存路径）、安全默认（写工具崩溃残留标记需人工确认，不自动重试）
- **验证**：`python -m pytest tests/test_long_running_task.py -v` → **32 passed**；全量 `python -m pytest tests/ -q` → **1234 passed, 2 skipped**（0 新增回归）；`tests/test_openclaw_phase3_6.py + test_long_running_task.py` → **82 passed**
- **同步**：`git commit b08a8e0` + `git push origin main`。Docker 需 Desktop 运行后 `docker compose build`。

### R-SR01~05 Agent 自我反思增强 — 全部完成 (Phase A/B/C)

- **新增文件**：
  - `agents/rule_evaluator.py` — 确定性规则评估器（R-SR02）：6 条内置规则（Markdown 代码块闭合/表格分隔行/JSON Schema/章节引用/金额非负/证据日期实体）+ 并行执行 + YAML 配置启用/禁用
  - `config/critic_rules.yaml` — 6 条确定性规则的启用/禁用配置
  - `config/critic_profiles.yaml` — 4 种 Critic 评估方案（doc_qa/code_review/content_gen/compliance）
  - `doc/requirements/SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md` — 5 条需求规格 R-SR01~05（经 7 轮自查修复 27 处问题）
  - `doc/plans/SELF_REFLECTION_ENHANCEMENT_PLAN.md` — 3 Phase 实施方案（经 7 轮自查修复 27 处问题）
- **修改文件**：
  - `agents/critic_agent.py` — R-SR01: 新增第 6 审查维度 `logical_consistency`（自洽性/推理完整性/因果方向）+ 矛盾关键词正则扫描；R-SR02: `review()` 注入 Phase 1 规则检查层，high severity 直接返回；R-SR05: 支持 `profile` 参数 + `DIMENSION_TEMPLATES` + `_refresh_profile()` 热加载 + `_build_system_prompt()` 动态 prompt
  - `agents/orchestrator.py` — R-SR02: `enable_critic()` 注入 `RuleEvaluator`；R-SR03: `_review_and_revise()` 新增版本跟踪 + `_compute_quality_score()` + `best_of` 择优回退（score 差 >1.0 触发）；R-SR05: `_AGENT_TYPE_PROFILE` 映射
  - `agents/base.py` — `AgentResponse` 新增 3 个字段：`revision_regressed`、`revision_best_version`、`revision_total_versions`
  - `agents/supervisor_agent.py` — R-SR04: `DAGExecutor` 新增 `quality_gate` 参数 + `_run_quality_gate()` 方法；`TaskResult` 新增 `quality` 字段
- **验证**：`python -m pytest tests/test_critic_agent.py tests/test_supervisor_agent.py -v` → **57 passed**；全量 `python -m pytest tests/ -q` → **1203 passed**（15 个预存失败与本次改动无关）
- **同步**：`git commit 9211295` + `git push origin main`（9 files, +957/-48）。Docker daemon 未运行，启动后需 `docker compose build`。

### R-TCO01~02 工具调用排序与调度 — Phase 1 完成

- **新增文件**：
  - `agents/tool_dependency.py` — 工具 I/O 依赖图构建（DependencyGraph）+ DFS 三色环检测 + Kahn 拓扑分层排序
  - `agents/tool_scheduler.py` — ToolCallScheduler 五阶段调度管道（分批→依赖分析→拓扑排序→策略排序→执行计划）+ 3 种排序策略（RiskOrdering/CostOrdering/WriteAfterRead）
  - `tests/test_tool_dependency.py` — 16 条单元测试（无依赖/线性/分叉/合并/菱形/循环检测/显式depends_on/参数字面量/tool_registry集成）
  - `tests/test_tool_scheduler.py` — 15 条单元测试（调度开关/降级/先读后写/风险排序/成本排序/拓扑分层/元数据记录）
  - `doc/requirements/TOOL_CALL_ORDERING_REQUIREMENT.md` — 6 条需求规格 R-TCO01~06（v1.0，四轮自查修复）
  - `doc/plans/TOOL_CALL_ORDERING_PLAN.md` — 3 Phase 实施方案（v1.0，四轮自查修复）
- **修改文件**：
  - `agents/base.py` — `_handle_react()` 接入 `ToolCallScheduler`：新增 `_schedule_tool_batches()` 方法，在保留 `partition_tool_calls` 逻辑基础上注入依赖分析+先读后写重排
  - `mcp/tool_manifest.py` — `ToolManifest` 新增 `input_schema`、`output_schema`、`depends_on`、`cost_estimate` 四个字段
  - `mcp/tool_manager.py` — `Tool` 类新增 `input_schema`、`depends_on`、`cost_estimate` 三个字段
  - `agents/__init__.py` — 导出 12 个新符号（ToolDependencyGraph、ToolCallScheduler、ExecutionPlan 等）
- **文档一致性**：需求与计划经四轮自查自纠，消除 20 处问题（行号错误、字段名不一致、变量未定义先使用、缺失枚举定义、工期不匹配等）。
- **验证**：`python -m pytest tests/test_tool_dependency.py tests/test_tool_scheduler.py -v` → **31 passed**。现有回归测试 126 passed 无破坏。
- **同步**：`git commit 5a744ba` + `git push origin main`（9 files, +1366 lines）。Docker 构建需 Desktop 运行后手动执行。

### R-TG01~04 任务粒度规范化 — 全部完成 (Phase 1-3)

- **新增文件**：
  - `tests/test_task_granularity.py` — 10 条粒度回归测试（TG-S01~S05 + 向后兼容）
  - `doc/requirements/TASK_GRANULARITY_REQUIREMENT.md` — 4 条需求规格 R-TG01~04（v1.0，4 轮自查修复）
  - `doc/plans/TASK_GRANULARITY_PLAN.md` — 3 Phase 实施方案（v1.0，4 轮自查修复）
  - `doc/analysis/TASK_GRANULARITY_ANALYSIS.md` — 代码审计 + 四标准对照
- **修改文件**：
  - `agents/supervisor_agent.py` — `DECOMPOSE_PROMPT` 注入四项粒度规则（语义完整性/工具边界/可验证性/失败代价）+ 正反例 + 3 个新示例；`SubTask` 新增 `acceptance_criteria` 字段；`from_dict()`/`to_prompt_text()` 兼容
  - `agents/execution_router.py` — 新增 `WRITE_RISK_KEYWORDS` 常量；`_rule_based_assess()` 改为风险优先组合逻辑
  - `config/prompts/supervisor.yaml` — 新增 v1.1 版本（粒度规则同步）
- **验证**：`python -m pytest tests/test_task_granularity.py tests/test_supervisor_agent.py tests/test_subagent.py tests/test_agent_memory.py tests/test_tool_result_store.py -v` → **87 passed, 1 failed**（1 个失败为预存 bug，非本次引入）

### R-MA11 多 Agent 上下文隔离加固 — 全部完成 (Phase 0-6)

- **新增文件**：
  - `agents/context_package.py` — AgentContextPackage、ContextSection、SectionBuilder、build_context_package()、render_prompt()（统一上下文授权装配模型，12 项验证通过）
  - `agents/context_builder.py` — 新增 `build_agent_context_package()` 静态方法（Phase 1 统一入口）
  - `doc/plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` — 6 阶段执行计划（v0.1，经三轮自查修复）
  - `doc/requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` — 7 项需求规格 R-MACI01~07（v0.1，经三轮自查修复）
- **修改文件**：
  - `agents/orchestrator.py` — `_fork_request_for_agent()` 集成 ContextPackage 按角色过滤 + `_extract_evidence_from_react_trace()` 从 ReAct trace 提取文档证据修复 Critic 空证据问题
  - `api/main.py` — `_assert_document_access()` 新增 `REQUIRE_SESSION_LINK_STRICT` 严格模式
  - `.env` — 新增 `MEMORY_SCOPE_POLICY_ENABLED=1` + hardening feature flags
  - `.env.example` — 新增 hardening profile 配置块（5 个 feature flags + 推荐值注释），去重 SUBAGENT_DAG_EXECUTION_MODE
  - `docker-compose.yml` — 新增 `SUBAGENT_DAG_EXECUTION_MODE`、`CONTEXT_PACKAGE_ENABLED`、`PARALLEL_AGENT_CONTEXT_FORK_ENABLED`、`REQUIRE_SESSION_LINK_STRICT` 环境变量透传
  - `doc/trackers/MA_IMPLEMENTATION_TRACKER.md` — R-MA11 状态更新为已完成
- **文档一致性**：计划与需求经三轮自查自纠，消除编号错误(R-MACI→R-MA11)、Markdown 分隔线空行、术语不一致(灰度默认化→默认化)、Phase 级回滚结构统一等全部问题。
- **验证**：`python -m pytest tests/test_subagent.py tests/test_agent_memory.py tests/test_tool_result_store.py tests/test_agent_toolchain_foundation.py tests/test_context_package_quick.py -v` → **47 passed, 1 failed**（1 个失败为 document_knowledge_base 预存 bug，非本次引入）

## 2026-06-27

### 工具异常结构化反馈测试闭环补强

- **结构化失败分支**：`MCPToolManager.call()` 的缺工具、权限阻断、web_search 开关、熔断、缺参、超时、执行异常等常见失败路径补充 `StructuredToolError`；fallback 不可用或 fallback handler 崩溃时返回结构化 `ToolResult`。
- **ReAct 自动恢复接入**：`BaseAgent._handle_react()` 三个工具结果处理点接入 `_maybe_auto_recover_tool_result()`；retry / switch_tool 成功后使用恢复结果生成 observation，并在 `ToolTrace.recovery_action` 记录动作。
- **可观测性**：新增 `_record_structured_tool_error()`，统一递增 `docflow_tool_errors_total{error_code,tool_name,phase}` 并输出 `tool.error ...` 日志。
- **测试闭环**：新增 `tests/test_tool_error_feedback.py`，覆盖 R-TRE01~R-TRE05 的真实 selector、旧格式兼容、Pipeline 阻断、fallback 失败、ReAct 自动恢复和 metrics/log。验证：`python -m pytest tests/test_tool_error_feedback.py tests/test_structured_error.py tests/test_tool_result_store.py tests/test_hook_and_permission_alignment.py tests/test_react_executor.py tests/test_react_loop.py -q` -> 67 passed。
- **文档同步**：`TOOL_ERROR_FEEDBACK_PLAN.md` 增加测试矩阵和 pytest 失败闭环；`TOOL_ERROR_FEEDBACK_REQUIREMENT.md` 按真实完成状态更新，并保留 `knowledge_search` 链式 fallback、`write_document` 草稿 fallback、Grafana dashboard 查询为后续边界。

## 2026-06-26

### 短期记忆持久化 — Phase D 完成（R-MA06~R-MA09）

- **R-MA06 SQLite 兜底**：新增 `memory/session_log.py`，提供 `session_message_log` 表。`add_message()` 中 Redis 写入后同步写 SQLite（通过 `loop.run_in_executor` 包装）。复用现有 `DOCFLOW_DB_PATH`，无新增依赖。
- **R-MA07 恢复链路**：`get_context()` 增加三级 fallback：Redis → SQLite → ChromaDB episodic。恢复成功后自动回填 Redis。新增 `_get_short_term_with_fallback()`、`_backfill_redis()`、`_get_episodic_by_conv_id()` 方法。
- **R-MA08 原文保全**：`_store_episodic()` 不再存储截断原文（`text[:500]`），改为存储 `source_message_range` 引用。原文已由 R-MA06 写入 SQLite，可按 range 回查。
- **R-MA09 归档全量**：`archive_session_to_agent_memory()` 优先从 SQLite 读全量消息（最多 200 条），Redis 仅作 fallback。解决压缩后仅剩 5 条导致归档质量下降的问题。
- **测试**：新增 `tests/test_session_log.py` 7 条用例全通过；全量回归 1041 passed, 1 skipped。
- **注入**：`api/main.py` 中初始化 `SessionLog` 并注入 `MemoryManager(session_log=...)`。

### 记忆架构术语与分层精修 — Phase A 完成

- **术语重命名**：`memory/conversation_memory.py` 中 `MemoryManager` 的命名与四级记忆理论严格对齐：
  - `WORKING_MAX` → `SHORT_TERM_MAX`，`COMPRESS_AT` → `STM_COMPRESS_AT`
  - `_wm_key()` → `_stm_key()`，`_get_working_memory()` → `get_short_term_messages()`
  - 模块文档注释和日志消息同步更新（"工作记忆" → "短期记忆"）
- **MemoryContext 重构**：
  - `recent_messages` → `short_term_messages`，`relevant_history` → `episodic_history`
  - 新增 `declarative_facts: Dict[str, str]` 字段（Phase B 启用）
  - `to_prompt_text()` 注入优先级更新为：陈述性事实 > Agent Memory > 摘要 > 情景 > 画像 > 短期对话
  - `CONTEXT_PRIORITY` 字典更新（保持与注入顺序一致，当前为死代码/设计参考）
- **ContextBuilder 职责收窄**：`agents/context_builder.py` 模块文档注释从"三层记忆模型"改为"短期记忆窗口压缩器"
- **调用方更新**：`api/main.py`、`tests/test_context_memory_enhance.py`、`tests/test_document_chat_sources.py`、`tests/test_ux_trace_1.py`、`tests/test_reasoning_streaming_api.py` 中所有旧字段名已更新
- **文档**：需求 `doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` + 计划 `doc/plans/MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` 已创建；`doc/modules/memory.md` 已更新为四级记忆架构
- **验证**：`python -m pytest -q` → 全量回归，Phase A 零新增失败（4 个预存 `test_document_chat_sources.py` 失败与本次改动无关）。专项测试 33 passed。

## 2026-06-25

### 高并发与多租户/多用户隔离 — Phase 0-7 实施

- **身份**：`core/security.py` 新增 `DOCFLOW_AUTH_TOKEN_MAP` / `DOCFLOW_AUTH_TOKEN_MAP_PATH` 多租户 token 映射，支持 JSON 文件/环境变量双重来源；token map 优先于静态 token 解析；生产环境配置格式错误时 fail closed。
- **租户运行时**：新增 `core/tenant_runtime.py` — `TenantRuntimeConfig`（13 个配置字段）、`TenantRuntimeRegistry`（单例，JSON 加载、默认值继承、租户覆盖）、`TenantLimitExceeded` 异常。
- **LLM 并发控制**：`core/llm_client.py` 的 `create()`/`create_stream()` 接入 `TenantRuntimeRegistry`，按 `tenant_id` 做 semaphore 并发槽 + RPM/TPM 速率限制；流式请求全生命周期持槽。
- **工具白名单**：`mcp/tool_manager.py` 在 `get_function_definitions_for_agent()` 和 `is_tool_allowed()` 中增加租户工具白名单过滤和调用时二次校验。
- **Prompt/模型参数**：`agents/base.py` 新增 `_apply_tenant_prompt_suffix()` 方法；LLM 调用链路（`_build_direct_call_kwargs`、`_call_llm_with_tools`、`_call_llm_with_tools_stream`、直接 create 调用）全链路传递 `tenant_id`。
- **数据隔离**：`core/compressed_origin_store.py` 的 `CompressedOrigin` 新增 `tenant_id` 字段，`_authorized()` 增加租户校验。
- **测试**：新增 `tests/test_tenant_runtime.py`（21 个测试）、扩展 `tests/test_api_security.py`（+7 个 token map 测试）。
- **验证**：`python -m pytest -q` → **903 passed, 1 skipped**。
- **文档**：需求 `doc/requirements/HIGH_CONCURRENCY_TENANT_ISOLATION_REQUIREMENT.md` + 计划 `doc/plans/HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md` + 追踪 `doc/IMPLEMENTATION_TRACKER.md` 已同步。

### Provider Prompt Caching Phase 0-5 接入（已实施，主动注入默认关闭）

- **Usage 保真**：新增 `core/prompt_cache.py`，统一保留 OpenAI `cached_tokens`、Anthropic cache read/create token、reasoning token 以及 `prompt_tokens` / `completion_tokens` 兼容字段；`CostTracker` 支持 canonical 字段回退。
- **Trace 与审计**：`generation_trace()` 可记录 prompt cache token 指标、命中率、request_id/provider/model；`BaseAgent` 记录不含原文的 prompt fingerprint hash 和动态段 flag，避免泄露 system prompt、RAG evidence 或用户输入。
- **Provider 参数接入**：OpenAI `prompt_cache_retention` / `prompt_cache_key` 和 Anthropic 顶层 `cache_control` 均通过环境变量显式开启，默认只观测不主动注入，避免污染 DeepSeek/Qwen/GLM/本地兼容网关。
- **配置与 Docker**：`.env.example` 和 `docker-compose.yml` 新增 `PROMPT_CACHE_*`、`OPENAI_PROMPT_CACHE_*`、`ANTHROPIC_PROMPT_CACHE_*` 开关；主动 provider 参数默认关闭，本轮不做 prompt 结构重排和线上 A/B。
- **测试**：新增 `tests/test_prompt_cache_usage.py`、`tests/test_prompt_cache_config.py`、`tests/test_prompt_cache_trace.py`、`tests/test_prompt_cache_fingerprint.py`；专项 + 相关回归 18 passed，扩展受影响回归 92 passed，后端全量 `.venv\Scripts\python.exe -m pytest -q` -> **980 passed, 1 skipped**，前端 `npm test` -> **41 passed**，`npm run build` 通过。

### Prompt 模板治理运行时接入（已实施）

- **Registry 元数据化**：`agents/prompt_registry.py` 从纯文本返回升级为 `PromptSelection`，统一记录 `name/version/requested_version/source/date/changelog/git_sha`，并可写入 `route_trace["prompts"]`。
- **运行时接入**：General/Technical/Review/Code Agent、Critic、Supervisor 和 ExecutionRouter 均支持从 `config/prompts/*.yaml` 加载模板；registry 不可用时回退到内置 prompt。
- **生产发布约束**：新增 `PROMPT_STRICT_MODE` 和 `PROMPT_REQUIRE_VERSION_BINDING`，严格模式要求每个模板版本包含 `version/date/changelog/template`；绑定模式禁止 `latest` 并要求注入 `DOCFLOW_GIT_SHA`。
- **模板补齐**：新增 `general.yaml`、`technical.yaml`、`review.yaml`、`code.yaml`，并更新 `critic.yaml`、`supervisor.yaml`、`router.yaml` 注释，明确生产环境应固定 `PROMPT_VERSION`，不依赖运行时热改。
- **测试**：新增 PromptRegistry 元数据/严格模式/版本绑定、router prompt trace、critic/supervisor registry system prompt 用例；高相关回归 **150 passed**，后端全量 `.venv\Scripts\python.exe -m pytest -q` → **962 passed, 1 skipped**，前端 Vitest → **41 passed**，`npm run build` 通过。

## 2026-06-23

### 记忆作用域与召回策略重构（已实施，默认灰度关闭）

- **策略层**：新增 `memory/scope_policy.py`，定义 `MemoryScopePolicy`、`MemoryScopeRequest`、`visibility_scope` 推导、授权判断、排序和 scope 预算。
- **Agent Memory**：`memory/agent_memory.py` 新增 `visibility_scope`、`tenant_id`、`source_conv_id`、`source_doc_id`、`sensitivity`、`policy_version` 和 `sources_json`；新增 `search_by_policy()`；canonical key 纳入 scope 和 `memory_type`，重复写入追加 provenance，不覆盖原始 source/scope。
- **上下文注入**：`memory/conversation_memory.py` 支持 `tenant_id` 和 `allowed_doc_ids`；开启 `MEMORY_SCOPE_POLICY_ENABLED=1` 后按策略召回当前会话、同文档 document-scope 和 user-scope 记忆；prompt 标签带 scope/source/verified/reason，并声明仅辅助。
- **权限加固**：`/agent-memory/search` 显式接收 `Principal`，拒绝 body 中伪造 `user_id/tenant_id`；工具 handler 从 context / `_tool_context` 继承身份；`/chat` 读取记忆前绑定 principal。
- **缓存与配置**：`MCPToolManager._cache_params()` 将 `agent_memory_search` 纳入 scoped cache；`.env.example` 和 `docker-compose.yml` 增加 Memory Scope Policy 灰度开关和预算变量，默认总开关关闭。
- **测试**：新增/扩展 `tests/test_agent_memory.py`、`tests/test_context_memory_enhance.py`、`tests/test_api_security.py`、`tests/test_tool_manager.py`；专项回归已通过：Agent Memory/MemoryManager/tool_result_store 39 passed，API/ToolManager/并发 25 passed，文档聊天/流式 9 passed，ReAct 规划/执行 29 passed；后端全量 `954 passed, 1 skipped`，前端 Vitest `41 passed`。

### 上下文压缩补强 — 文本压缩/原文回读/自适应学习（已全量验证）

- **轻量文本压缩**：新增 `core/lightweight_text_compressor.py`，纯规则引擎（逐行去重、堆栈截断、空白压缩、长行截断、重复结构折叠），零 ML 依赖；Headroom noop 时自动兜底。工厂函数 `create_lightweight_compressor()` 从环境变量读取配置。
- **集成**：`core/context_optimizer.py` 的 `_compress_messages()` 内部增加 `_maybe_lightweight_fallback()`，Headroom 返回 noop/no_savings/not_installed/timeout/error 时统一触发轻量压缩，覆盖工具输出、消息窗口、RAG、历史四种路径。
- **压缩原文回读**：新增 `core/compressed_origin_store.py`，泛化压缩前原文存储（sha256 去重 + atomic write + TTL + LRU 淘汰 + 授权校验）。引用格式 `compressed://<category>/<sha256[:16]>`。`read_compressed_content` 工具已注册到 `api/main.py`、`mcp/tool_manifest.py`、`mcp/tool_manager.py`、`agents/permission.py`、`agents/base.py`。
- **自适应学习**：新增 `core/compaction_learner.py`，按模型维度三阶段渐进调整压缩参数（观测/保守/成熟），硬下限保护（token_threshold ≥ 5000, snip_max ≥ 6）。`ContextCompactor.compact_message_window()` 和 `BaseAgent._call_llm_with_tools()` 中已埋点。
- **配置**：`.env.example` 新增 3 个配置块（Lightweight Text Compressor / Compressed Origin Store / Compaction Learner）。
- **文档**：新增 `doc/requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md`、`doc/plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md`、`doc/trackers/COMPACTION_TEXT_READBACK_LEARN_TRACKER.md`，同步 `doc/README.md`。
- **验证**：`python -m pytest tests/test_lightweight_text_compressor.py tests/test_compressed_origin_store.py tests/test_compaction_learner.py tests/test_context_optimizer.py tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py -q` -> **78 passed**；`.venv\Scripts\python.exe -m pytest -q` -> **943 passed, 1 skipped**。

### Headroom 上下文优化集成 P0/P1 完成（已全量验证）

- **可选适配器**：新增 `core/context_optimizer.py`，Headroom 未安装时 no-op；支持 `audit`/`optimize`/`simulate`、超时 fail-open、token 节省指标和不含原文的 trace metadata。
- **工具输出**：`core/tool_result_store.py` 在原始结果持久化之后只优化 prompt observation/preview；`read_tool_result` 不二次压缩；Headroom 参与时 trace 基础数据降为 size + preview，避免记录原文全文。
- **消息窗口**：`agents/context_compactor.py` 增加 L2.5 `headroom_optimize_messages`，只在 token 预算紧张时触发，且先校验 assistant/tool 序列合法性。
- **RAG**：`mcp.tool_manager.trim_rag_context()` 保留现有排序、去重、chunk 截断和 metadata 合同，在结果后置阶段为长尾 chunk 增加 Headroom audit/optimize；top evidence 默认保护。
- **对话历史**：`memory/conversation_memory.py` 在 `MemoryManager._compress()` 的 LLM 摘要 prompt 前增加可选预压缩；episodic memory 仍保存原始历史。
- **配置与 Docker**：新增 `requirements-headroom.txt`，`.env.example` 增加 Headroom 配置；Docker 使用 `INSTALL_HEADROOM=1` build arg 可选安装，默认关闭。
- **文档**：新增并更新 `HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md`、`HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md`，同步 `doc/README.md`、`doc/IMPLEMENTATION_TRACKER.md` 和本 changelog。
- **全量回归对齐**：补齐 `core/desktop_config.py` 桌面模式默认配置入口；恢复 `connect_mcp` admin + runtime approval 安全门禁；`scan_skills(skills_dir=...)` 测试模式不再混入 `data/skills` 自定义 Skill。
- **验证**：`python -m pytest tests/test_context_optimizer.py tests/test_tool_result_store.py tests/test_context_compactor.py tests/test_trim_rag_context.py tests/test_context_memory_enhance.py -q` -> **55 passed**；`.venv\Scripts\python.exe -m pytest -q` -> **907 passed, 1 skipped**；`python -m compileall core agents memory mcp tests` 通过。全量测试结果见 `doc/analysis/TESTING_OVERVIEW.md`。

## 2026-06-22

### 多模态 RAG 基础加固 — 第一批实施完成（已测试）

- **需求文档**：`doc/requirements/MULTIMODAL_RAG_FOUNDATION_REQUIREMENT.md`（v1.0，MM-RAG01~MM-RAG05）
- **实施方案**：`doc/plans/MULTIMODAL_RAG_FOUNDATION_PLAN.md`（v1.0）
- **MM-RAG01 上下文锚点**：`DocumentKnowledgeBase.index_media_extraction()` 新增 `document_title` 参数和 `_build_media_chunk_prefix()` 方法，给每个媒体 chunk 拼接确定性 metadata 前缀（≤300 字符）；`api/main.py` 中 `_index_media_extraction_for_rag()` 通过 `DocumentStore.get_document()` 获取文档标题传入
- **MM-RAG02 媒体字段透传**：`HybridRetriever.rrf_fuse()` 融合输出新增 `MEDIA_RESULT_FIELDS` 顶层透传；`_format_search_item()` 对 hybrid 路径结果补充媒体字段
- **MM-RAG03 doc_id 白名单过滤**：`DocumentKnowledgeBase.search()` 两个分支（标准路径 + allowed_doc_ids 路径）均调用 `_filter_media_items_by_whitelist()`；`_item_matches_scope()` 改为 media_extraction 先检查 media_id 白名单再走 doc_id；`_hybrid_search` 中 vector/BM25 路径均传递白名单语义；模块级新增 `_filter_media_items_by_whitelist()` helper
- **MM-RAG04 关键词扩展**：`MODALITY_QUERY_KEYWORDS["image"]` 新增 16 个视觉关键词（架构图/流程图/白板/扫描件表格等）；`_is_media_query()` 改为通用词 OR 任一 modality 词；`ReActExecutionResult` 新增 `MODALITY_QUERY_KEYWORDS` 并同步 `_is_media_query()` 逻辑
- **测试**：`tests/test_multimodal_rag_foundation.py`（23 个用例全部通过）
- **涉及文件**：修改 5 个现有文件（`mcp/document_knowledge_base.py`、`mcp/hybrid_retriever.py`、`mcp/document_skills.py`、`agents/react_executor.py`、`api/main.py`），新增 3 个文件（需求文档、实施方案、测试文件）
- **存量测试**：710 passed, 12 pre-existing failures（无回归）

### 多模态 RAG 基础加固 — 需求与计划文档（只读分析，已实施）

- **现状诊断**：完成 DocFlow 当前多模态 RAG 链路的全量只读分析，识别出 5 个结构性问题：媒体 chunk 缺少上下文锚点、hybrid 路径丢失媒体字段、doc_id 检索绕过媒体白名单、媒体 query 关键词过窄、评测体系不支持媒体 case。
- **关键设计决策**：上下文锚点采用纯确定性 metadata 拼接，不调用 LLM；不改索引结构；后续阶段依赖本批次落地。

## 2026-06-20

### Skill 冲突仲裁 (R-CR01~R-CR05) — Phase 1+2 全部落地（已验证）

- **显式优先级**：`SkillEntry` 新增 `priority` 字段，排序链从单一 `hits desc` 升级为 `hits → priority → category → 字母序` 四级。
- **category 语义匹配**：新增 `_CATEGORY_VERB_MAP`（document/review/search/summary/meta 五类特征动词）和 `_category_match_score()`，可通过 `SKILL_CATEGORY_VERB_MAP` 环境变量热更新。
- **互斥声明**：`SkillEntry` 新增 `conflicts_with` 字段；`_validate_conflict_symmetry()` 在 `scan_skills()` 末尾全量扫描后统一对称校验；`load_skill` 工具执行时若新旧 Skill 互斥则阻断并返回明确原因。
- **catalog 标记**：`list_skill_catalog()` 平局低推荐 Skill 追加 `[匹配度与 XX 相同]` 标记，互斥 Skill 追加 `[冲突: 与 XX 互斥]` 标记；`_build_system_prompt()` 追加平局选择规则和互斥提示。
- **仲裁日志**：新增 `log_tie_break_decision()`，在 `should_auto_activate()` 中记录平局 Skill 列表、各维度得分和最终选择。
- **文档**：新建 `doc/requirements/SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md`（5 项需求 R-CR01~R-CR05）和 `doc/plans/SKILL_CONFLICT_RESOLUTION_PLAN.md`（2 Phase 7 Step 实施方案）；更新 `doc/IMPLEMENTATION_TRACKER.md` 和 `doc/README.md`。
- **验证**：`python -m pytest tests/ -q --ignore=tests/test_env_templates.py --ignore=tests/test_docker_startup_config.py` → 705 passed, 0 regression；Docker 重建后容器 healthy。
- **涉及的修改文件**：`agents/skill_scanner.py`、`agents/base.py`。

## 2026-06-16

### ExecutionRouter 编排计划落地与风险审查路由修正（已验证）

- **执行计划落地**：`AgentOrchestrator.run_with_router()` 不再只记录 `RouteDecision` 日志，而是转换为 `ExecutionPlan` 并写入 `req.route_trace["execution_route"]`，API 返回可直接看到 `strategy`、`source`、`complexity_score`、`use_supervisor`、`allow_parallel` 和 `synthesize`。
- **避免误并行**：`DIRECT_TOOL` 与 `BOUNDED_REACT` 默认进入单 Agent 执行，只有 `PLAN_AND_SOLVE` 才按需启用 Supervisor；避免“合同风险条款”这类 bounded 请求被关键词协作规则强行拆成 Technical + Review 并行。
- **风险审查优先级**：`合同`、`条款`、`违约`、`赔偿`、`合规` 等风险审查词升级为 Review 强信号；即使 LLM 意图误判为 technical，只要没有真实 API/接口/部署等技术词，也会路由到 ReviewAgent。
- **文档问答证据透传**：`/documents/chat` 与 `/documents/chat/stream` 会把前置 `doc_search` 证据转为 `evidence_chunks` 传给编排器，Critic/Supervisor 路径可以复用确定性检索结果。
- **会话隔离补强**：显式传入 `conv_id` 的文档聊天和流式文档聊天必须命中文档 session link，阻止同用户不同会话直接复用 `doc_id`。
- **验证**：`python -m py_compile api\main.py agents\orchestrator.py agents\review_agent.py` 通过；`pytest -q tests/test_agent_toolchain_foundation.py tests/test_phase2.py tests/test_document_chat_sources.py tests/test_reasoning_streaming_api.py tests/test_ux_trace_1.py` → 89 passed；`pytest -q tests/test_synthesis_agent.py tests/test_critic_agent.py tests/test_supervisor_agent.py` → 76 passed, 6 subtests passed。

### DOCX 生成下载空白链路修复和运行时同步（已验证）

- **非最终正文拦截**：`api/main.py` 的 `generated_file` 质量门会读取导出源文本，发现只是“导出结果/文档结构/大纲摘要”时不再直接返回下载卡片；如果回复正文合格，会用回复正文重建 `.md` 和 `.docx`。
- **前端下载 origin 修复**：`frontend/src/components/DownloadCard.tsx` 将相对下载路径拼接到 `VITE_DOCFLOW_API_BASE_URL`，避免 Vite dev server 把 `index.html` 保存成 `.docx`；新增 `DownloadCard.test.tsx` 覆盖下载按钮和复制链接。
- **WPS 可见格式加固**：`tools/export_engine.py` 对标题、正文、列表、代码块和表格单元格写入直接 run 级字体、东亚字体和黑色颜色属性，Markdown `**bold**` 转为真实加粗 run，表格使用保守 `Table Grid`。
- **运行时同步**：确认本地代码未自动进入 Docker 容器后，已将 `api/main.py`、`tools/file_tools.py`、`tools/export_engine.py`、`skills/document-generation/SKILL.md` 同步到 `docflow-app` 并重启；`/health` 返回 healthy。
- **验证**：`npm test -- DownloadCard` -> 4 passed；`npm test` -> 37 passed；DOCX 导出专项 `pytest` -> 5 passed；`python -m pytest tests/test_export_engine.py -q -k "not export_pdf"` -> 12 passed, 1 skipped, 1 deselected；容器下载探针复检 `downloaded_size=37173`, `visible_runs=10`, `missing_direct_format=[]`。
- **限制**：当前机器未安装 `soffice`，未做 LibreOffice PNG 渲染；完整 `tests/test_export_engine.py` 的 PDF 用例因缺少 `reportlab` 仍会失败；当前前端 build 被既有 `App.tsx` / `ConfigPanel.tsx` 类型问题阻断。

## 2026-06-15

### MCP-003 bilibili-search 会话作用域与 Windows EventLoop 修复（已验证）

- **Windows 子进程兼容**：`mcp/mcp_client.py` 新增 `NotImplementedError` fallback，当 uvicorn `--reload` 模式强制使用 `WindowsSelectorEventLoopPolicy`（不支持子进程）时，自动回退到线程池 + `subprocess.Popen`。
- **`/chat/stream` MCP 自动连接**：`api/main.py` 的 `_stream_chat` 补齐会话级 MCP 自动连接逻辑（原仅 `/documents/chat` 有），确保用户对话中 MCP 工具可用。
- **全局作用域工具可见/可用**：`mcp/tool_manager.py` 的 `get_function_definitions_for_agent` 和 `_handle_mcp_proxy_tool` 均支持 `_global_` 作用域回退，启动时连接的 MCP 工具对所有用户会话可见且可调用。
- **环境变量**：`load_dotenv(override=True)` 确保 `.env` 配置优先生效；显式设置 `WindowsProactorEventLoopPolicy`。
- **验证**：`python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py` → **10 passed**；`POST /chat/stream` → `mcp.tool.call.succeeded tool=search_videos`；Agent 正常调用B站搜索。

### DOCCTX-001 文档上下文与会话隔离修复（已验证）

- **流式文档聊天**：`/documents/chat/stream` 不再把 `doc_id` 拼进用户文本，而是把 `doc_id`、`conv_id`、`tenant_id`、`top_k`、`answer_mode`、`model`、`permission_level` 和 `web_search_enabled` 作为结构化上下文传入，确保流式链路也会预检索 `doc_search`。
- **文档/媒体 scope**：`DocumentStore`、`MediaStore`、`DocumentKnowledgeBase` 和文档工具补齐 user/tenant/conversation metadata；新增 `document_session_links`，历史文档必须显式 attach 后才能进入当前会话。
- **访问与缓存隔离**：文档上传、列表、详情、搜索、文档聊天、媒体抽取和媒体读取接口均按 principal + tenant + conversation 校验；`doc_search` 缓存键纳入 scope，避免跨会话命中缓存。
- **前端当前材料**：工作台当前材料以 `activeDocs` 为事实来源；切换/删除对话、移除附件会清空当前材料；近期文件只作为手动添加入口。
- **记忆注入**：`conversation_memory` 默认只注入当前会话/当前文档范围内的记忆；明确历史意图才检索历史摘要，普通无文档对话不注入文档绑定记忆。
- **文档同步**：已更新 bugfix 记录、bugfix 计划、`README.md`、`PROJECT_ANALYSIS.md`、`TESTING_OVERVIEW.md` 和 `IMPLEMENTATION_TRACKER.md`。
- **验证**：`.venv\Scripts\python.exe -m pytest -q` → **751 passed, 1 skipped**；`cd frontend && npm test -- --run` → **33 passed**；`cd frontend && npm run build` 通过。

## 2026-06-14

### RAG Precision ablation — R-RAG11 离线评测框架（部分完成）

- **新增指标**：`reports/rag_quant_comparison.md` 主表补充 Hit@1、MRR@5、Top1 context accuracy、answer correctness、citation accuracy、refusal accuracy，并输出 type/tag category breakdown。
- **动态变体**：`scripts/run_rag_quant_eval.py` 支持 `hybrid_dynamic_router`、`hybrid_dynamic_router_dedup`、`hybrid_dynamic_router_dedup_metadata`、`hybrid_dynamic_router_dedup_metadata_rerank`；新增 `mcp/rag_query_router.py` 做确定性查询路由。
- **结果结论**：最终 `hybrid_dynamic_router_dedup_metadata_rerank` Recall@5 `0.9900`、Context Recall@5 `0.9617` 通过目标；Precision@5 `0.2420`、Context Precision@5 `0.2980` 未达 R-RAG11 第一阶段目标，不能写成“Precision 优化已达标”。
- **文档同步**：`RAG_UPGRADE_REQUIREMENT.md`、`RAG_UPGRADE_PLAN.md`、`IMPLEMENTATION_TRACKER.md` 已同步为“部分完成 / Precision 目标未达成”。
- **验证**：`.venv\Scripts\python.exe -m pytest tests/test_rag_quant_metrics.py tests/test_rag_precision_router.py -q` → **22 passed**；`.venv\Scripts\python.exe -m pytest -q` → **745 passed, 1 skipped**；`docker compose config --quiet` 通过。

### RAG 量化评测与文档库混合检索闭环 — R-RAG07/R-RAG10/R-RAG01（已验证）

- **RAG 量化**：新增 `evaluation/rag_quant_metrics.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py`、`scripts/calibrate_min_score.py`，100 条评测 case 覆盖明确规则、多条件组合、边界条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写，并补齐 `gold_facts`、`answer_must_include` 和 `answer_must_not_include`。
- **量化报告**：生成 `reports/rag_quant_baseline.json`、`reports/rag_quant_lexical.json`、`reports/rag_quant_hybrid.json`、`reports/rag_quant_after.json`、`reports/rag_quant_cache.json`、`reports/rag_quant_comparison.md`、`reports/rag_min_score_calibration.json`；后续对外 RAG 指标必须引用这些报告。
- **混合检索**：`doc_search` 接入 documents BM25 + 向量 + RRF；文档 worker 和媒体/OCR/ASR 入库后刷新 documents BM25；`knowledge_search` 与 `doc_search` 均支持混合检索失败降级。
- **Chunk 与迁移**：`KnowledgeBase` / `DocumentKnowledgeBase` 索引入口默认统一为 `chunk_size=600`、`chunk_overlap=60`；新增 `scripts/migrate_embeddings.py` dry-run/`--yes` 迁移脚本，生产数据重建需运维窗口执行。
- **配置与 Docker**：`.env.example` 和 `docker-compose.yml` 增加 `HYBRID_RETRIEVAL_ENABLED`、`DOCUMENT_BM25_INDEX_PATH`、`RAG_MIN_SIMILARITY_SCORE` 等 RAG 配置，并修正 `EMBEDDING_MODEL` 示例 key。
- **验证**：`.venv\Scripts\python.exe -m pytest -q` → **745 passed, 1 skipped**；`docker compose config --quiet` 通过。

## 2026-06-12

### ReAct 步数上限提升 + 步数耗尽兜底回答 — REACT-004 修复（待验证）

- **需求来源**：用户反馈追问复杂问题时返回"抱歉，处理超时"。
- **根因**：`agents/base.py` 中 `MAX_REACT_STEPS` 默认值为 5，复杂问题的多轮工具调用（搜索文档不同方面、逐条分析）5 步不足。
- **修复 1 — 提升上限**：`docker-compose.yml` docflow 服务新增 `MAX_REACT_STEPS=30`，覆盖"生成文档 + 自审 + 修订"的完整工作流。
- **修复 2 — 兜底机制**：`agents/base.py` 中步数耗尽时不再直接返回错误，改为不带工具再调用一次 LLM，强制基于已有上下文生成最终回答；仅当此次调用也失败时才返回"处理超时"。
- **验证**：`python -m pytest tests/test_react_loop.py -q` → 20 passed。
- **待完成**：Docker 重建后需端到端验证复杂追问场景。

### 跨 Provider 故障切换接入生产链路 — DEAD-001 修复（已验证）

- **需求来源**：`bugfix_records/BUSINESS_RISK_AUDIT_2026-06-12.md` § DEAD-001。
- **LLM Client 层**：`AsyncLLMMessages.__init__` 新增 `provider_router` 参数；`create()` 在 router 存在时优先委托给 `LLMProviderRouter.create()`，确保多 Provider 故障切换在单 Provider 重试之上生效。
- **Provider Router 工厂**：`LLMProviderRouter.from_model_registry()` 从 `ModelRegistry` 自动按 provider 分组、生成 `ProviderConfig`、构建跨 provider 的 `model_map`；仅单 provider 时返回 `None`。
- **编排器接入**：`AgentOrchestrator.__init__` 新增 `provider_router` 参数；`api/main.py` lifespan 从 `_model_registry` 构建 router 并传入 orchestrator。
- **验证**：`python -m pytest` → **690 passed**。

### 上下文压缩管线默认启用 — CFG-002 修复（已验证）

- **需求来源**：`bugfix_records/BUSINESS_RISK_AUDIT_2026-06-12.md` § CFG-002。
- **默认值变更**：`agents/context_compactor.py` 中 `CONTEXT_COMPACTION_PIPELINE_ENABLED` 默认值 `"0"` → `"1"`。
- **部署配置**：`docker-compose.yml` 显式设置 `CONTEXT_COMPACTION_PIPELINE_ENABLED=1`；`.env.example` 新增说明及 `TOOL_RESULT_BUDGET_BYTES`、`WINDOW_SUMMARIZE_ENABLED` 文档。
- **效果**：ReAct 长对话/大量工具调用时自动执行四级压缩（L2 snip → L3 工具结果预算 → L3 大结果持久化 → L4 LLM 智能摘要）。
- **验证**：`python -m pytest tests/test_context_compactor.py -q` → passed。

### 业务风险审计第一轮安全修复 — API、工具、审批和外部入口加固（已验证）

- **统一安全入口**：新增 `core/security.py`，提供 `Principal`、Bearer/API key 认证、生产 CORS allowlist、生产 Swagger/OpenAPI 默认关闭、`require_user()` 和 `require_admin()`。
- **敏感接口加固**：管理、审批、模型管理、任务、调度、知识库、ReAct 等接口接入鉴权依赖；`/chat`、`/documents/chat`、ReAct 请求使用服务端 principal 覆盖客户端自报 `user_id` / `permission_level`。
- **Docker 止血**：`.dockerignore` 排除 `.env`、`.env.*`、运行时目录和 SQLite 数据库，避免本地密钥和运行时数据进入构建上下文。
- **文件工具加固**：`tools/file_tools.py` 和 `agents/permission.py` 的路径包含判断改为 `Path.relative_to()`；公开工具参数拒绝 `output_dir` 覆盖。
- **ToolManager 严格参数**：显式 JSON schema 默认拒绝 schema 外字段，阻断额外参数注入；空 legacy schema 保持兼容。
- **审批 owner/tenant 绑定**：文件工具审批和 MCP/OpenClaw 审批均支持按 principal 过滤 pending、approve、deny、revoke；审批人不再从请求体信任。
- **MCP/Feishu 防护**：`connect_mcp` / `disconnect_mcp_server` 仅 admin 可调用；Feishu 普通事件必须通过 verification token 或加密事件校验。
- **运行时缺陷修复**：修复调度器回调错误调用 `_document_chat_impl()` 导致的 TypeError；新增请求体大小限制和基础 API 限流。
- **前端统一调用**：`TaskPanel` 改用 `frontend/src/api/docflow.ts` 中的任务 API 封装，不再直接 `fetch('/agent-tasks')`。
- **测试**：新增 `tests/test_api_security.py`、`tests/test_business_risk_hardening.py`，扩展 MCP approval 和 Feishu 事件测试。
- **验证**：`python -m pytest` → **690 passed**；`cd frontend && npm test -- --run` → **33 passed**；`npm run build` 通过。
- **未完成项**：密钥实际轮换、旧镜像清理、完整 CSRF、历史数据 owner/tenant 迁移、LLM 成本预算闭环、Nginx CSP/HSTS/HTTPS、Provider Router 深度接入和 trace/tool result 生产化治理仍需后续排期。

### Hook/Permission 与上下文压缩核心闭环 — 代码、测试和文档落地（已验证）

- **Hook 主循环接入**：`HookRegistry` 支持 `before_agent_stop` 与 sync/async handler；`BaseAgent._handle_react()` 已接入 `before_agent_execute`、`before_tool_call`、`after_tool_call`、`before_agent_stop`、`after_agent_execute`，覆盖 `load_skill`、串行工具和并发工具路径。
- **权限管线对齐**：新增 `agents/permission_hooks.py`，文件工具权限迁移到 `before_tool_call` hook；`_with_permission()` 保留为 deprecated 兼容；文件权限继续走 `/permissions/*`，MCP runtime approval 继续走 `/approvals/*`。
- **跨 Agent 注入与注册简化**：`AgentOrchestrator.inject_hook()` 覆盖已有和懒创建 Agent；`AgentTool(isolated=True)` 透传父级 hook registry；新增 `mcp/tool_spec.py`，文件工具注册迁移到 `ToolSpec` / `register_tools()`。
- **上下文压缩核心闭环**：新增 `core/tool_result_store.py`，支持大工具结果持久化、不可猜 ref、分页读回、trace 瘦身和安全截断；新增 `read_tool_result` 工具、manifest、Agent 白名单和并发安全配置。
- **Compactor 升级**：`ContextCompactor` 支持原子 span 裁剪、消息合法性校验、窗口级工具结果预算兜底、micro 占位、transcript 存档、reactive retry、`ContextLengthExceededError` 和主动 `compact` 控制工具。
- **默认 hook**：新增 `agents/default_hooks.py`，提供大输出告警、工具调用统计和可选上下文注入。
- **测试**：新增/扩展 `tests/test_context_compactor.py`、`tests/test_hook_and_permission_alignment.py`、`tests/test_tool_result_store.py`、`tests/test_react_loop.py`、`tests/test_agent_toolchain_foundation.py`、`tests/test_tool_concurrency.py`。
- **验证**：`python -m pytest tests/test_context_compactor.py tests/test_hook_and_permission_alignment.py` → 21 passed；`python -m pytest tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py` → 39 passed；`python -m pytest` → **672 passed**；`cd frontend && npm test` → **33 passed**。
- **剩余生产增强**：`TOOL_RESULT_MAX_TOTAL_MB` 容量水位清理、transcript TTL/数量清理和真实端到端 smoke gate 仍保留为后续生产化任务。

### Reasoning Streaming — provider 原生思考过程展示落地（已验证）

- **历史需求来源**：旧 Reasoning Streaming 专项 R-RS01~R-RS08；该文档已清理，现行输出契约以 `doc/requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md` 为准。
- **现行演进方案**：`doc/plans/STRUCTURED_AGENT_TRACE_PLAN.md`。
- **LLM 层**：`LLMTextBlock` 支持 `reasoning` 和 nullable `text`；`LLMResponse.from_raw()` 解析 `reasoning_content` 和 `reasoning_tokens`；`AsyncLLMMessages.create_stream()` 支持 OpenAI-compatible SSE reasoning/content/tool_calls/usage/done 解析，已输出 delta 后不自动重试。
- **Agent/编排层**：`ToolTrace`、`AgentResponse`、`OrchestratorResult` 增加 `reasoning_content`；direct、ReAct、planner fallback、parallel、Supervisor 分支均做安全聚合；tool-enabled ReAct 只在确认无 `tool_calls` 后释放 answer delta。
- **API/SSE**：`/chat`、`/documents/chat` 和 SSE `done` additive 返回 `reasoning_content`；`REASONING_STREAMING_ENABLED=1` 时发送 `thinking_start/delta/end` 与 `answer_start/delta/end`，默认关闭保持旧 `progress` 兼容。
- **前端**：新增 `ThinkingPanel`；`docflow.ts` 增加 `streamChat()` / `streamChatWithDocument()` POST SSE parser；`App.tsx` 接入非流式 reasoning 和可选流式消息状态。
- **安全控制**：出站 LLM messages 和 ContextCompactor 防御性剥离 `reasoning_content`；trace 级 `MAX_REASONING_IN_CONTEXT_CHARS=3000`，API 级 `MAX_REASONING_RESPONSE_CHARS=8000`；Agent Memory 不持久化完整 reasoning 原文。
- **验证**：`python -m pytest tests/test_reasoning_streaming.py tests/test_react_loop.py -q` → 24 passed；`python -m pytest -q` → **646 passed, 9 subtests passed**；`cd frontend && npm run build` 通过；`cd frontend && npm test -- --run` → **33 passed**。

### Skill 按需加载 — 本地 registry、`load_skill` 和条件激活落地（已验证）

- **需求来源**：`doc/requirements/SKILL_LOADING_REQUIREMENT.md`（R-SL01/R-SL02/R-SL03/R-SL04/R-SL06）。
- **实施方案**：`doc/plans/SKILL_LOADING_PLAN.md`。
- **本地 registry**：新增 `agents/skill_scanner.py`，显式扫描 `skills/`，支持 SKILL.md frontmatter、字段别名、重复/非法/超限跳过、agent/tool/path 过滤和安全加载。
- **首批 Skill**：新增 `skills/doc_search`、`skills/doc_summarize`、`skills/doc_keywords`、`skills/doc_proofread` 四个 `SKILL.md`，目录名、frontmatter `name` 和 Tool name 保持下划线一致。
- **两级加载闭环**：`BaseAgent` 仅在当前请求可见 `load_skill` 时注入 L1 目录；`load_skill` 作为低风险只读 Tool 注册进 general/technical/review，并在 ReAct 中作为规划屏障，先加载 Skill 再进入下一轮业务工具规划。
- **兼容注册与 API**：`register_document_skills()` 优先读取 registry metadata，同时保留现有 schema、cache、rerank、fallback 和 service handler；`/skills` 默认仍返回工具统计，`source=registry/merged` 支持 `agent_type/doc_id/file_type` 过滤。
- **前端与配置**：`frontend/src/api/docflow.ts` 增加 `listSkills()`；侧边栏 Skill 面板从后端 registry 加载并随当前文档刷新；`.env.example` 增加 `SKILL_LOADING_ENABLED`、`MAX_SKILL_CONTENT_CHARS`、`SKILL_CATALOG_FIELD_CHARS`。
- **验证**：`python -m compileall agents mcp api` 通过；Skill Loading 相关后端回归 85 passed；`python -m pytest` → **640 passed**；`cd frontend && npm test -- --run` → **33 passed**；`npm run build` 通过。
- **暂缓项**：R-SL05 MCP 远程 Skill 不混入本地 Skill Loading，本轮保持暂缓。

### Subagent 上下文隔离 — 代码、测试和文档落地（已验证）

- **新增**：`agents/subagent.py` 提供隔离型 `spawn_subagent()` / `spawn_subagents_parallel()`，父 Agent 只接收最终 `SubagentResult`，不接收子 Agent 内部 messages。
- **治理**：Subagent 工具调用统一走 `MCPToolManager.call()`、manifest、permission、web_search 开关、Hook 和 `safe_tool_result()`；默认白名单只开放无副作用工具，并阻断写工具、递归工具、`doc_summarize`、`doc_keywords`。
- **集成**：`AgentTool(isolated=True)` 走 Subagent，默认 inline 兼容旧行为；`DAGExecutor` 支持 isolated 模式，`AgentOrchestrator` 提供配置入口和 AgentTool 注册刷新。
- **缓存**：新增父 scratchpad 下的可选 `subagent_read_cache`，缓存键包含工具名和规范化参数哈希，默认上限 50 条，写回需显式 `sync_parent_cache=True`。
- **验证**：`python -m pytest tests/test_subagent.py -q` → 18 passed；`python -m pytest tests/test_subagent.py tests/test_phase3_4.py tests/test_supervisor_agent.py tests/test_agent_toolchain_foundation.py -q` → 77 passed；`python -m pytest -q` → **640 passed, 9 subtests passed**。

### MCP 动态服务接入 — 代码、测试和上线门禁落地（已验证）

- **需求来源**：`doc/requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md`（R-MCP01~R-MCP08）。
- **实施方案**：`doc/plans/MCP_DYNAMIC_SERVER_PLAN.md`。
- **MCP Client**：新增 `mcp/mcp_client.py`，实现 MCP 2025-11-25 stdio newline-delimited JSON-RPC、`initialize` / `notifications/initialized`、`tools/list` 分页、`tools/call`、`notifications/tools/list_changed`、请求超时 cancellation、stderr 日志和子进程关闭。
- **Registry 与安全策略**：新增 `mcp/mcp_registry.py` 和 `config/mcp_servers.example.json`；默认 registry-only；`MCP_ALLOW_ADHOC_COMMANDS=0` 时拒绝 Agent 传任意 command/args；env 只按后端白名单读取。
- **动态代理工具**：`MCPToolManager` 新增会话级 `(scope_id, server_name)` 连接、`mcp__{server}__{tool}` public name、原始 MCP tool name 映射、scope 过滤、disconnect/cleanup 和结果大小限制。
- **审批闭环**：`connect_mcp` / `disconnect_mcp_server` / 高风险 `mcp_external` 工具接入 `ToolManifest.requires_approval` 运行时拦截；`ApprovalRecord` 保存 replay context；`/approvals/pending`、approve、deny、revoke API 完整可用。
- **Agent 动态刷新**：`BaseAgent.handle()` 不再只看注入时 `_available_tools`；`_handle_react()` 每步重新查询工具，使同一会话动态连接后的 `mcp__*` 工具可见。
- **A2A 暴露**：`AgentCard.to_dict()` 输出 `mcp_servers`；`/a2a/agent-cards` 和 `/a2a/agent-card/{agent_type}` 支持 `user_id` / `conv_id` / `session_key` 查询当前会话 MCP 状态，不暴露 secret。
- **Streamable HTTP**：新增 `mcp/mcp_transport_http.py`，支持当前规范的 POST JSON-RPC、SSE 响应解析、GET server stream、`MCP-Session-Id`、`MCP-Protocol-Version` 和 JSON-RPC response 回传。
- **运行门禁**：`.env.example` 新增 MCP 开关和资源上限；FastAPI lifespan 启动 idle cleanup，shutdown 调用 `disconnect_all_mcp_servers()`；`MCP_ENABLED=0` 时不注册 MCP 元工具。
- **测试**：新增 `tests/fixtures/mock_mcp_server.py`、`tests/test_mcp_client.py`、`tests/test_mcp_tool_manager.py`、`tests/test_mcp_approval.py`、`tests/test_mcp_agent_refresh.py`、`tests/test_mcp_runtime_guards.py`。
- **验证**：`python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py tests/test_mcp_approval.py tests/test_mcp_agent_refresh.py tests/test_mcp_runtime_guards.py -q` → 18 passed；`python -m pytest` → **607 passed, 9 subtests passed**。

## 2026-06-11

### 文件系统记忆层 & 记忆生命周期增强 — 需求与计划文档创建

- **需求来源**：learn-claude-code `s09_memory` 对照分析（Memory — 压缩会丢细节，要有一层不丢的）。
- **新增需求文档**：`doc/requirements/FILE_MEMORY_REQUIREMENT.md`。
- **新增计划文档**：`doc/plans/FILE_MEMORY_PLAN.md`。
- **核心方向**：在不推翻现有三级记忆架构的前提下，补齐 6 项能力——(1) 文件系统记忆层（ChromaDB fallback），(2) INDEX.md 索引常驻 SYSTEM prompt，(3) feedback / reference 新记忆类型，(4) 每轮结束即时提取，(5) 记忆检索关键词降级，(6) 全局记忆整理去重。含 6 项需求（R-FM01~R-FM06），分 2 个 Phase 实施。
- **实施状态**：🔴 未开始（仅完成需求与计划文档）。

### MCP 动态服务接入 — 需求与计划文档创建

- **需求来源**：learn-claude-code `s19_mcp_plugin` 对照分析（MCP Tools — 外接工具，标准协议）。
- **新增需求文档**：`doc/requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md`。
- **新增计划文档**：`doc/plans/MCP_DYNAMIC_SERVER_PLAN.md`。
- **核心方向**：将 DocFlow 从"封闭工具箱"演变为"开放工具平台"——实现标准 MCP 客户端（JSON-RPC + stdio transport），使 Agent 可通过 `connect_mcp` 工具运行时动态接入外部 MCP Server（如 GitHub、Jira、Notion 等），以 `mcp__{server}__{tool}` 命名空间隔离。含 7 项需求（R-MCP01~R-MCP07），分 3 个 Phase 实施。
- **实施状态**：🔴 未开始（仅完成需求与计划文档）。
- **后续更新**：2026-06-12 已完成代码、测试和文档同步；最终状态以本文 2026-06-12 条目和 `IMPLEMENTATION_TRACKER.md` 为准。

### 自动模型路由 AutoRouter — P0 决策与降级链落地（已验证）

- **需求来源**：`doc/requirements/AUTO_MODEL_ROUTING_REQUIREMENT.md`。
- **实施方案**：`doc/plans/AUTO_MODEL_ROUTING_PLAN.md`。
- **AutoRouter**：新增 `core/auto_router.py`，实现 `AutoRouteFeatures`、`AutoRouteDecision`、`AutoModelRouter`；支持意图启发式、上下文窗口过滤、function calling 能力过滤、四种策略权重、相对成本估算、预算硬过滤和健康状态过滤。
- **API 接入**：`api/main.py` 初始化 `_auto_router`；`DocumentChatRequest` 增加 `auto_policy`；`/documents/chat` 在 `auto_mode=true` 时返回 `model_used`、`model_auto`、`model_fallback`、`model_route`、`model_fallback_from`、`model_fallback_reason`。
- **降级链**：`agents.base.Request` 新增不会注入 prompt 的 `route_trace`；`agents/orchestrator.py` 新增 `_execute_with_fallback()`，timeout/rate_limit/context/provider_5xx/unknown 可切备用模型，auth/quota 不循环重试；`ModelRegistry` 暴露 health snapshot，成功调用会关闭熔断。
- **前端 API 层**：`frontend/src/api/docflow.ts` 增加模型 trace 类型和 `autoPolicy` 入参；`modelSelection.test.ts` 覆盖 `auto_policy` 透传。
- **测试配置**：新增 `pytest.ini`，正式后端单元测试收集范围限定为 `tests/`，避免误收集 `scripts/` 下本地联调脚本。
- **验证**：`python -m pytest` → 519 passed；`python -m pytest tests/test_auto_router.py tests/test_model_fallback.py tests/test_model_registry.py` → 38 passed；`cd frontend && npm test` → 33 passed；`npm run build` 通过。
- **剩余项**：每日/会话预算接入、前端回复气泡展示 route reason/fallback、独立 eval cases 尚未完成。

### Agent 工具链前置底座 — ATF-P0/P1 完成（已验证）

- **需求来源**：`doc/requirements/AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md`（R-ATF01~R-ATF07）。
- **实施方案**：`doc/plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md`。
- **Agent 工具链**：`api/main.py` 在工具注册完成后统一注入/刷新 `ToolManager`；`agents/orchestrator.py` 支持 ModelRegistry 懒创建 Agent 后自动注入工具；`get_stats()`/routing penalty 更新兼容二维 agent pool key。
- **文件工具与权限审批**：文件读写/编辑/导出工具进入 Agent 白名单；`PermissionGate` 保存可 replay 的 pending approval；新增 pending/approve/deny API；前端在消息内展示最小审批 UI，approve 后直接重放原工具调用。
- **DG-P1 稳定性底座**：新增 `agents/context_compactor.py`；`BaseAgent` 支持长工具结果压缩、`finish_reason=length` 提升 token 后重试、prompt/context too long reactive compact。
- **Agentic RAG metadata 底座**：`KnowledgeBase` 与 `DocumentKnowledgeBase` 统一透传 `metadata`、`raw_similarity_score`、`retrieval_mode`、`source_authority`、`doc_date`、`version`、`status`、`source_type`。
- **请求级 Web Search 控制**：`DocumentChatRequest`、ReAct plan/execute 和 ToolContext 透传 `web_search_enabled`；请求关闭时 `web_search` 不进入 Agent 可用工具，也不能被直接调用绕过。
- **环境兜底**：`embedding_factory` 提供本地 hash embedding fallback；`conversation_memory` 在缺失 `chromadb` 包时使用内存 fallback，保证测试和轻量开发环境可运行。
- **验证**：`python -m pytest tests/test_agent_toolchain_foundation.py -q` → 10 passed；`python -m pytest tests -q` → 501 passed, 9 subtests passed；`npm test -- --run` → 32 passed；`npm run build` 通过。
- **说明**：正式后端单元测试口径为 `tests/`；当前已通过 `pytest.ini` 保证仓库根目录 `python -m pytest` 只收集该目录。

## 2026-06-10

### 异常处理与恢复增强 — Phase A/B/C 代码落地（365/371 PASS）

- **需求来源**：`doc/requirements/EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md`（7 项需求 R-EH01~R-EH07）
- **实施方案**：`doc/plans/EXCEPTION_HANDLING_RECOVERY_PLAN.md`
- **Phase A (P0)**：`core/llm_client.py` — `AsyncLLMMessages.create()` 新增自动重试（429/5xx/网络错误），指数退避 + 随机抖动（默认 3 次），`LLMResponse` 新增 `finish_reason` 字段。
- **Phase B (P1)**：
  - B1 Provider 故障切换：新增 `core/llm_provider.py`（`LLMProviderRouter` + `ProviderConfig`），连续失败 3 次后熔断 60s，自动切换备用 Provider；`AsyncLLMClient` 新增 `provider_router` 参数。
  - B2 事务性回滚：`mcp/document_knowledge_base.py` 新增 `delete_document()` 公共方法（幂等），`index_document()` 复用前置清理；`workers/document_worker.py` 失败路径自动清理 ChromaDB 残留向量。
  - B3 死信队列消费：`workers/document_worker.py` 新增 `list_dead_letters()` / `replay_dead_message()` / `replay_all_dead_letters()`；`api/main.py` 新增 `GET /admin/dead-letter` / `POST /admin/dead-letter/{id}/replay` / `POST /admin/dead-letter/replay-all`。
- **Phase C (P2)**：新增 `monitor/health_checker.py`（`HealthChecker`），`/health` 端点扩展为结构化 JSON（ChromaDB heartbeat / Redis PING / LLM API 轻量 ping / Worker 死信数）。
- **Phase D (P1) ⏭️**：R-EH06（LLM 输出截断恢复）和 R-EH07（上下文超限恢复）已被 `DOCUMENT_GENERATION_PLAN.md` Phase 1 §3.2 取代，独立实施代码不可用。
- **文件改动**: 6 文件（`core/llm_client.py` 修改、`core/llm_provider.py` 新增、`mcp/document_knowledge_base.py` 修改、`workers/document_worker.py` 修改、`api/main.py` 修改、`monitor/health_checker.py` 新增）
- **验证**: 全量 365/371 PASS（6 FAIL 均为预存：`test_document_chat_sources.py` ×2，`test_react_loop.py` ×4）

### RAG 升级 Phase 0.5/3/5 代码落地 — 85 测试全部 PASS（已验证）

- **Phase 0.5 完成**：`knowledge_base.py` 和 `document_knowledge_base.py` 的 `_chunk_text` 方法已委托给 `core/chunk_utils.chunk_text()`，保留向后兼容签名。
- **Phase 3 混合检索**：新增 `mcp/hybrid_retriever.py`（RRF 融合 + 三模式切换）、`mcp/bm25_index.py`（BM25Okapi + jieba 分词 + JSON 持久化）、`scripts/build_bm25_index.py`（CLI 构建脚本）、`tests/test_hybrid_retriever.py`（19 条测试）。
- **Phase 5 上下文压缩**：`mcp/tool_manager.py` 新增 `trim_rag_context()`（按 `raw_similarity_score` 排序 → 去重 → 截断 → token 预算控制 → 最少保留 3 条）、`tests/test_trim_rag_context.py`（10 条测试）。
- **新增依赖**：`requirements.txt` 加入 `rank-bm25==0.2.2` + `jieba==0.42.1`（中文分词+BM25）。
- **验证**: 85 条新测试全部 PASS（chunk_utils 11 + hybrid_retriever 19 + trim_rag_context 10 + tool_concurrency 12 + tool_result_overflow 11 + retrieval_metrics 22），全量 358 PASS / 13 FAIL（13 FAIL 均为预存在）。
- **文件改动**: 6 新增 + 3 修改（`requirements.txt`, `knowledge_base.py`, `document_knowledge_base.py`, `tool_manager.py`）

### Critic / Supervisor / Synthesis / Agent-as-Tool 全部开启 — 高级多智能体完整激活（已验证）

- **开启功能**：`docker-compose.yml` 中设置 `CRITIC_ENABLED=1` / `SUPERVISOR_ENABLED=1` / `SYNTHESIS_ENABLED=1` / `AGENT_TOOLS_ENABLED=1`，配合高级编排器 `orchestrator.py`，四项功能全部真实启用。
- **Critic-Reviewer**：每次 Agent 回答后自动五维度审查，不通过则修订（最多 2 次）。
- **Agent-as-Tool**：注册 3 个 AgentTool（general/technical/review Agent 互调），待 Function Calling 开启后 Agent 可通过 `agent_general`/`agent_technical`/`agent_review` 工具跨 Agent 调用。
- **LLM Supervisor + SynthesisAgent**：已就绪，按 Router 决策或并行执行触发。
- **文件改动**: 1 文件（`docker-compose.yml`，environment +1 行）
- **验证**: API 200 OK，sources=2，latency 正常，Docker 启动无错误。

### 多智能体编排器切换 — 高级编排器激活（已验证）

- **开启功能**：`docker-compose.yml` 中设置 `CRITIC_ENABLED=1` / `SUPERVISOR_ENABLED=1` / `SYNTHESIS_ENABLED=1`，配合已切换的高级编排器 `orchestrator.py`，三项功能真实启用（不再走占位实现）。
- **Critic-Reviewer**：每次 Agent 回答后自动审查（grounding/accuracy/completeness/format/safety 五维度），不通过则修订（最多 2 次）。延迟 +~30%（~8800→~11700ms）。
- **LLM Supervisor**：已启用但仅当 Router 决策为 PLAN_AND_SOLVE 或显式 `use_supervisor=True` 时触发任务分解+DAG 执行。
- **SynthesisAgent**：已启用但仅当并行执行且 `synthesize=True` 时触发 LLM 综合。
- **文件改动**: 1 文件（`docker-compose.yml`，environment 部分 +3 行）
- **验证**: 两次 `/documents/chat` 调用均 200 OK；Critic 审查正常执行（3 次 LLM 调用全部 200）；RAG 文档检索不受影响。

### 多智能体编排器切换 — 高级编排器激活（已验证）

- **改动**：`api/main.py` 编排器从 `agents/agent_orchestrator.py`（简单版）切换为 `agents/orchestrator.py`（高级版）。`Request` 导入统一改为 `agents.base`。`REACT_LOOP_ENABLED` 保持 `"0"`（Function Calling 独立验证后再开启）。
- **激活的能力**：
  - ✅ `inject_tool_manager()` 真实注入（Agent 工具就绪）
  - ✅ `ExecutionRouter` 策略路由（Level 1 规则引擎，默认启用）
  - ✅ Critic/Supervisor/Synthesis/Agent-as-Tool 转为可用实现（按环境变量开启）
  - ✅ `react_traces` 从 `OrchestratorResult` 透传到 API 响应
  - ✅ 前置文档检索保持不变（`_run_react_tools`，`sources=2, source_count=2`）
- **文件改动**: 1 文件（`api/main.py`，5 处 import + 注释更新）
- **验证**: `sources=2, source_count=2, tool_count=1`；`agent_type=general` 路由正常；Docker 启动无错误。

### Agent 无法看到上传文档内容（RAG 证据链断裂）— P0 修复（已验证）

- **问题**：上传文档后提问，Agent 表示看不到文档内容，`/documents/chat` 返回 `sources=[]`、`source_count=0`。ChromaDB 文档检索被完全跳过。
- **根因**：`REACT_LOOP_ENABLED` 默认为 `True`，导致 `document_chat` 跳过 `_run_react_tools()` 前置检索；同时 `inject_tool_manager()` 在简单编排器中是占位实现，Agent 无 Function Calling 能力兜底 → 两条证据链同时断裂（"双断"）。
- **修复**：`REACT_LOOP_ENABLED` 默认值从 `"1"` 改为 `"0"`（1 行改动），回退到已验证的前置检索路径。**⚠️ 声明**：代码中已明确注释——开启 ReAct 需先将 Orchestrator 切换为 `agents/orchestrator.py`（高级编排器），否则 RAG 证据链会完全断裂。
- **文件改动**: 1 文件（`api/main.py`，lifespan 默认值 + 注释声明）
- **验证**: `sources` 从 `[]` 恢复为 2 条文档片段；`source_count` 从 0 恢复为 2；`tool_count` 从 0 恢复为 1。Docker 重建后服务正常。
- **关联**: 详见 `bugfix_records/BUGFIX_LOG.md` § 2026-06-10 - RAG 证据链断裂

### 上传文档后提问触发 removeChild DOM 异常 — P0 修复（已验证）

- **问题**：ErrorBoundary 捕获 `removeChild` DOM 异常——loading 指示器与消息列表共享父容器 + `setTimeout` 驱动 `sendPhase` + `react-markdown` 异步渲染三重叠加，导致 React 19 并发协调时 `removeChild` 抛出。
- **修复 1 - loading 容器分离**：loading 指示器从消息列表 `<div>` 中移出，使用独立渲染区域（`SendingIndicator` 组件），消除增删子节点的并发冲突。
- **修复 2 - useEffect 驱动 sendPhase**：`setTimeout` → `useEffect` 管理 `sendPhase` 定时器，受 React 调度器控制，`isSending=false` 时自动清理。
- **修复 3 - SafeMessageBubble 局部 ErrorBoundary**：每条消息包裹 `<ErrorBoundary fallback={...}>`，单条消息渲染失败不影响整个聊天区（降级显示"已跳过"）。
- **文件改动**: 1 文件（`frontend/src/App.tsx`，~50 行改动：`SendingIndicator` 组件、`SafeMessageBubble` 组件、`useEffect` 定时器、loading 容器分离）
- **验证**: `npm run build` ✓ / `npm run lint` ✓ / API 200 OK / Vite preview 200 OK
- **关联**: 详见 `bugfix_records/BUGFIX_LOG.md` § 2026-06-10 - removeChild DOM 异常

### 上传文档后提问导致页面空白 — P0 修复（已验证）

- **问题**：Web 工作台上传文档后提问，页面整体变空白（React 组件树卸载）。根因为三因素叠加：(1) React 19 缺少 Error Boundary；(2) 前后端版本不一致（Docker 旧镜像缺失 `answer_mode`/`show_trace`/`trace_summary`）；(3) `react-markdown` v10 + React 19 兼容性风险。
- **P0 修复 1 - Error Boundary**: 新增 `frontend/src/components/ErrorBoundary.tsx`，用 `componentDidCatch` 捕获渲染异常，显示友好回退 UI（含错误详情和重试/刷新按钮）；`main.tsx` 包裹 `<App />`。
- **P0 修复 2 - Docker 重建**: `docker compose up -d --build docflow` 同步后端代码，`DocumentChatRequest` 恢复 `answer_mode`/`show_trace` 字段，`/documents/chat` 响应恢复 `trace_summary`。
- **P1 加固 - 防御性渲染**: `MessageBubble` 对 `message.content` 做字符串类型检查，对 `traceSummary.steps` 做数组类型检查，对 `latency_ms`/`source_count`/`tool_count` 做数字类型检查，防止后端返回异常数据时渲染崩溃。
- **P1 加固 - 状态更新保护**: `handleChatSubmit` 中 API 调用成功后的状态更新包裹独立 try-catch，状态更新失败时显示友好提示而非白屏。
- **兼容性修复**: `agent_orchestrator.py` 新增 `inject_tool_manager`/`enable_critic`/`enable_supervisor`/`enable_router`/`enable_synthesis`/`enable_agent_tools` 占位方法，确保 `api/main.py` lifespan 代码在不支持 ReAct 的简单编排器上不会崩溃。
- **文件改动**: 5 文件（`frontend/src/components/ErrorBoundary.tsx` 新建、`frontend/src/main.tsx`、`frontend/src/App.tsx`、`agents/agent_orchestrator.py`、`bugfix_records/BUGFIX_LOG.md`）
- **验证**: `npm run build` → ✓ 通过；Docker 重建后 `POST /documents/chat` → 200 OK，响应含 `trace_summary`
- **关联**: 详见 `bugfix_records/BUGFIX_LOG.md` § 2026-06-10 - 上传文档后提问导致页面空白

### UX-TRACE-1 回答深度与执行轨迹 — 全部落地

- **Phase 1 后端**: `DocumentChatRequest` 新增 `answer_mode`（`brief|standard|detailed` + `@field_validator`）/ `show_trace` 字段；`BaseAgent._MODE_MAX_TOKENS`（brief=800/standard=1500/detailed=2800）+ `_build_system_prompt()` 在 `agent_orchestrator.py` 和 `base.py` 同步；`_stream_chat` 预存语法错误修复
- **Phase 3 后端**: 新增 `_build_trace_summary()`/`_truncate()`/`_count_result_items()` 辅助函数；`/documents/chat` 响应含 `trace_summary`（`show_trace=True` 时），过滤敏感参数，截断过长值
- **Phase 2 前端**: 输入区增加 `简短 | 标准 | 详细` 三段控件；`chatWithDocument` 透传 `answerMode`
- **Phase 4 前端**: `TraceSummary`/`TraceSummaryStep` TypeScript 接口；助手气泡下方可展开执行记录（工具名、参数摘要、状态图标、缓存标记）
- **Phase 5 前端**: 发送过程三阶段 loading 文案（检索文档→整理证据→生成回答），1.5s/3.5s 定时器推进
- **文件改动**: 7 文件（`api/main.py`、`agents/agent_orchestrator.py`、`agents/base.py`、`frontend/src/api/docflow.ts`、`frontend/src/App.tsx`、`tests/test_ux_trace_1.py`、`doc/UX_TRACE_1_IMPLEMENTATION_STATUS.md`）
- **测试**: `python -m pytest tests/test_ux_trace_1.py -v` → **36 passed**
- **文档**: `UX_TRACE_1_IMPLEMENTATION_STATUS.md` 更新为已完成；`IMPLEMENTATION_TRACKER.md`/`PROJECT_CHANGELOG.md`/`CHAT_RESPONSE_TRACE_REQUIREMENT.md`/`README.md` 同步

### LLM 自主工具使用闭环 — Phase 1 TP (P0) 落地

- **R-TP01 Function Calling 基础设施**: `core/llm_client.py` 重构（`LLMTextBlock.tool_calls`、`LLMResponse.from_raw()`/`usage`、`_normalize_messages()` FC 支持、`create()` 透传 `tools`/`tool_choice`）；`Tool.to_function_definition()` + `MCPToolManager.get_function_definitions()`/`get_function_definitions_for_agent()` + Agent 类型白名单
- **R-TP02 Agent 内 ReAct 循环**: `BaseAgent` 内置 `Thought→Action→Observation→Final Answer` 循环（`_handle_react()`/`_call_llm_with_tools()`/`_parse_tool_response()`）；三级降级链（FC→关键词 planner→直接 LLM）；消息窗口管理；`ToolTrace` 新增 `thought` 字段
- **R-TP03 工具层与 Agent 层统一**: `AgentOrchestrator.inject_tool_manager()` 注入并传递给池中 Agent；Router 默认启用（Level 1 规则引擎）；`REACT_LOOP_ENABLED` 灰度开关；`chat`/`document_chat`/SSE 端点条件切换新/旧路径
- **文件改动**: 11 文件，+2670/-68 行（`core/llm_client.py`、`agents/base.py`、`agents/types.py`、`agents/react_executor.py`、`agents/orchestrator.py`、`mcp/tool_manager.py`、`api/main.py` + 2 新测试文件 + 2 文档文件）
- **测试**: `python -m pytest tests/test_function_calling.py tests/test_react_loop.py -v` → **37 passed**，全量 395 条测试通过
- **文档**: `TOOL_USE_AND_PLANNING_REQUIREMENT.md`（需求规格）+ `TOOL_USE_AND_PLANNING_PLAN.md`（实施方案）

### 多智能体协作增强 — Phase 0-4 全部落地

- **Phase 0**: 目录拆分（14 个模块文件）
- **Phase 1 (P0)**: CriticAgent + SupervisorAgent + DAGExecutor
- **Phase 2 (P1)**: ExecutionRouter + AgentPipeline + CostTracker + PromptRegistry + SSE 流式
- **Phase 3 (P2)**: Agent-as-Tool（Agent→MCP Tool 包装 + 深度保护）
- **Phase 4 (P3)**: Agent Card 标准化（AgentCard + AgentSkill + `/a2a/agent-cards` API + 预置卡片）
- **测试**: `python -m pytest tests/ -v` → **152 passed**, 0 failed
- **API 新增**: `POST /chat/stream`, `POST /documents/chat/stream`, `GET /a2a/agent-cards`, `GET /a2a/agent-card/{type}`

## 2026-06-08

### 回答深度与执行轨迹需求定稿

- 新增 `doc/CHAT_RESPONSE_TRACE_REQUIREMENT.md`，将“回答短于网页 ChatGPT”和“工具/执行过程不够明显”定性为新增 UX 需求，而不是 bug。
- 明确当前代码现实：回答短主要来自 `max_tokens=1024`、系统提示词偏简洁和 `top_k=4` 证据召回；工具轨迹已由 `/documents/chat` 返回，但主要藏在右侧 `EvidencePanel`。
- 规划 `UX-TRACE-1`：回答模式支持简短/标准/详细；每条助手回答下方增加可展开执行记录；保留右侧工程级 sources/tool traces；不展示隐藏思维链和敏感信息。
- 更新 `doc/README.md` 和 `doc/IMPLEMENTATION_TRACKER.md`，把该需求接入文档入口和后续执行队列。当前仅完成需求文档，尚未实现代码。

### 聊天回答 Markdown 渲染修复

- 修复 Web 工作台助手消息把 Markdown 标记原样显示的问题，助手消息改用 `react-markdown` 渲染，加粗、列表、段落和代码块按结构化内容展示。
- 用户消息仍按纯文本展示，并保留换行，避免用户输入被误解释为 Markdown。
- 新增 `.assistant-markdown` 基础排版样式，控制段落、标题、列表、代码块和长文本换行。
- 顺带修复前端上传图标动态组件写法，使 `npm run lint` 不再被 `react-hooks/static-components` 阻塞。
- 验证结果：`npm run build` 通过，`npm run lint` 通过；Playwright 实际聊天回归确认 `**格式测试标题**` 渲染为 `strong`，短横线条目渲染为 `listitem`，原始星号不再显示。

### DOCX 上传后入库失败修复

- 按 upload、enqueue、worker、parser、chunker 顺序补充链路日志，复现确认上传、入队和 worker 消费均成功，真实断点在 parser 阶段缺少 `python-docx`。
- 执行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` 恢复 `python-docx`、`lxml`、`pypdf`、`python-pptx` 文档解析依赖。
- `documents` 和 `document_tasks` 新增 `failed_stage` 字段；worker 在 parser、content_validation、index、chunk_persist、post_process 阶段更新断点，失败时保留阶段和 `error_message`。
- 前端上传轮询失败时展示 `failed_stage + error_message`，避免只显示泛化 failed 或百分比。
- 新增 `tests/test_document_worker_ingest.py`，覆盖真实 DOCX 文件被 worker 解析、切片、chunk 持久化并标记 ready；更新 `/documents` 列表测试以覆盖失败阶段和错误信息透出。
- 验证结果：`python -m unittest discover -s tests -v` 51 tests OK，`npm run build` 通过。

### 文档职责边界整理

- 新增 `doc/README.md` 作为文档入口，固定“当前进度、架构分析、历史规划、专项计划、测试记录、变更日志、bug 记录”的阅读顺序和维护规则。
- 在 `IMPLEMENTATION_TRACKER.md`、`DOCFLOW_REDESIGN_PLAN.md`、`PROJECT_ANALYSIS.md`、`AGENT_MEMORY_RAG_PLAN.md`、`MULTIMODAL_REACT_PLAN.md` 和 `TESTING_OVERVIEW.md` 顶部补充文档定位，避免把当前状态、架构分析和专题设计混在一起读。
- 明确当前需求实现状态以 `IMPLEMENTATION_TRACKER.md` 为准；`PROJECT_ANALYSIS.md` 只描述当前真实架构；`DOCFLOW_REDESIGN_PLAN.md` 保留主改造需求拆解和历史设计依据。

### 机制增强 P1 路线收口

- 将下一阶段路线改为“评测先行的机制增强 P1”，先做 P1.0 基线评测，再按 P1.1-P1.5 小步实现混合检索、memory 可信治理、执行策略路由、健康状态和统一演示闭环。
- 明确 review 结论：调度 Agent 已有 `IntentRecognizer`、`AgentOrchestrator`、`ReActToolPlanner`、`ReActToolExecutor`；P1 真正缺口是新增 `ExecutionRouter` 和 strategy trace，不从零重做调度 Agent。
- 明确混合检索边界：`document_chunks.text_preview` 只是预览字段，不能直接作为 BM25 语料；P1.1 需要新增完整文本 lexical index，统一写入文档正文、ASR、OCR 和 caption。
- 将 Agent memory 可信治理从旧 `verified=true/false` 口径升级为 `verified_level` 分级计划，至少覆盖 `unverified_model_output`、`evidence_bound`、`tool_verified`、`human_verified`。
- 将健康状态定位为扩展现有 `/health`、`/monitor`、`PerformanceMonitor` 和 tool stats，覆盖 Agent/Tool/Worker/Provider 心跳，不重做监控系统。
- 更新 `DOCFLOW_REDESIGN_PLAN.md`、`IMPLEMENTATION_TRACKER.md`、`AGENT_MEMORY_RAG_PLAN.md`、`MULTIMODAL_REACT_PLAN.md` 和 `PROJECT_ANALYSIS.md`，避免把 P0/P1 基础能力误写成完整生产能力。

## 2026-06-07

### 音频证据召回与工作台状态恢复

- 修复 Web 工作台刷新后 `currentDoc` 为空导致媒体上传被前端拦截的问题：加载文档列表后优先恢复 `ready` 文档，媒体上传前也会通过 `ensureCurrentDocument()` 从本地状态或后端 `/documents` 重新恢复当前文档。
- 调整单文档工作台的文档选择显示：即使只有一个后端文档但当前状态未选中，也会在左侧提供可选文档，避免用户无法手动恢复 `doc_id`。
- 修复“问音频内容时 agent 看不到音频”的证据链路问题：`DocumentKnowledgeBase.search()` 对音频/媒体类 query 扩大召回窗口，并把匹配模态的 `source_type=media_extraction` 结果排在文档片段前。
- `ReActExecutionResult.format_context()` 改为生成短证据列表，媒体类问题会优先把 `media_extraction audio` 摘要注入 agent 上下文，避免长文档 JSON observation 在音频证据出现前被截断。
- `MCPToolManager.call()` 修复缓存命中后跳过 rerank 的问题，避免同 query/doc_id 第二次命中缓存时退回未重排顺序。
- 对重复上传的相同媒体转写做结果去重，减少 sources 和 ReAct 上下文中的重复音频证据。
- 新增/更新回归测试：`tests/test_document_knowledge_base.py` 覆盖媒体 query 优先返回音频证据，`tests/test_react_executor.py` 覆盖 ReAct 上下文保留音频证据，`tests/test_tool_manager.py` 覆盖缓存命中仍执行 rerank。
- 验证结果：`python -m pytest` 50 passed，`npm run build` 通过；已执行 `docker compose up -d --build docflow` 重建运行中的 `docflow-app`，实测 `/documents/chat` 的首个 source 为 `source_type=media_extraction`、`modality=audio`。

### Qwen 多模态运行配置恢复

- 将本地 `.env` 的多模态运行配置恢复为 Qwen 全链路：`ASR_PROVIDER=qwen_asr`、`OCR_PROVIDER=qwen_ocr`、`CAPTION_PROVIDER=qwen_vl`，模型分别为 `qwen3-asr-flash`、`qwen-vl-ocr` 和 `qwen3-vl-plus`。
- 使用 `DASHSCOPE_API_KEY` 和 `DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1` 作为音频转写、图片 OCR 和图片 caption 的统一云端入口。
- 保留 OpenAI ASR / OpenAI Vision / PaddleOCR / faster-whisper 为显式可选路径，但不再作为当前运行默认配置。
- 更新 Docker Compose：容器内固定 `DOCFLOW_MEDIA_DIR=/app/data/media`，并将 `./data/media` 挂载到容器，确保录音和图片原文件在容器重建后仍可复查。

### DeepSeek 认证修复与配置安全

- 定位 `/documents/chat` 返回“DeepSeek API 认证失败”的直接原因：`docflow-app` 容器内的 `DEEPSEEK_API_KEY` 被配置成了 OpenAI `sk-proj-*` key，DeepSeek 官方接口返回 `HTTP 401 Authentication Fails`。
- 将 `.env` 中的 `DEEPSEEK_API_KEY` 与 `OPENAI_API_KEY` 分离：DeepSeek 文档问答主链路使用 `DEEPSEEK_API_KEY`，OpenAI 相关 key 只保留给 OpenAI ASR / Vision 等可选多模态路径。
- 将 `.env.example` 中误写入的真实 DeepSeek key 恢复为 `your_deepseek_api_key_here` 占位符，真实凭证只保留在已忽略的 `.env`。
- 通过 `docker compose up -d --force-recreate --no-deps docflow` 重建 `docflow-app`，确认容器重新读取新环境变量。
- 验证结果：DeepSeek `/chat/completions` 直连返回 `HTTP 200`，`/documents/chat` 返回正常 `general` agent 响应和真实 `sources`，新日志中 DeepSeek 请求为 `HTTP/1.1 200 OK`。

### PDF/DOCX/PPTX 基础文本抽取

- 新增 `core/document_text_extractor.py`，统一处理 `.txt`、`.md`、`.json`、`.pdf`、`.docx` 和 `.pptx` 的正文抽取。
- `/documents/upload` 白名单扩展到 `.pdf`、`.docx`、`.pptx`；仍不接旧版 `.doc` / `.ppt`。
- `DocumentWorker` 和 `DocumentSkillService` 均改为使用统一抽取器，保证索引、摘要和关键词处理读取的是解析后的文本，而不是二进制原文件。
- 前端上传控件和提示同步支持 PDF、Word DOCX 和 PowerPoint PPTX；边界改为扫描版 PDF OCR、旧版 Office 格式和复杂版式还原尚未完成。
- 新增解析器和上传白名单测试，覆盖 PDF、DOCX、PPTX 文本抽取和 legacy `.doc` 拒绝路径。

### MM-6 收口验证与 Web 工作台 MVP

- 复核 MM-6 后端闭环：`DocumentKnowledgeBase.index_media_extraction()` 已存在，`/multimodal/extract` 已在 `success` / `skipped` 且文本非空后写入 RAG，`/documents/chat` sources 已可透传 `source_type=media_extraction`、`media_id`、`extraction_id` 等媒体 metadata。
- 新增轻量 `GET /documents`，返回 `doc_id`、`title`、`original_filename`、`file_type`、`status`、`chunk_count`、`created_at`、`updated_at`，并把前端状态收敛为 `queued / processing / ready / failed`。
- 新增 `frontend/` React + Vite + TypeScript Web 工作台 MVP，使用 Tailwind CSS 和 `lucide-react`；所有后端请求统一在 `src/api/docflow.ts`，组件内不直接散落 `fetch`。
- Web MVP 采用单 `doc_id` 上下文：上传文档、轮询 `/documents/tasks/{task_id}`、文档 ready 后上传图片/音频/视频并绑定当前文档、提问调用 `/documents/chat`、右侧证据面板展示真实 `sources` 和 `tool_traces`。
- 证据面板不展示模型 thought，只展示 `source_type`、`doc_id`、`chunk`、`score`、`media_id`、`extraction_id`、`tool_name`、`trace_id`、`content_preview`，以及工具调用的 params 摘要、status 和 observation。
- 视频上传在前端明确提示“视频暂未启用 worker”，后端仍按当前能力返回 `unavailable`，不暗示完整视频理解已经完成。
- 本轮验证已执行：`python -m unittest discover -s tests`、`python -m compileall api agents core mcp memory evaluation storage workers scripts tests`、`npm run build`，并用 Playwright 打开 `http://127.0.0.1:5173` 检查桌面和移动布局。

### MM-6 媒体 RAG 入库

- 新增 `DocumentKnowledgeBase.index_media_extraction()`，媒体抽取文本写入现有 ChromaDB `documents` collection，但只按 `extraction_id` 替换媒体 chunk，不复用会按 `doc_id` 删除旧索引的 `index_document()`。
- 媒体 chunk metadata 保留 `source_type=media_extraction`、`media_id`、`extraction_id`、`doc_id`、`user_id`、`modality`、`pipeline`、`provider`、`model`、`filename`。
- `/multimodal/extract` 在 `media_extractions` 审计写入后，对 `success` / `skipped` 且文本非空的结果执行 RAG 入库，并清理 `doc_search` 缓存，避免同 query/doc_id 命中过期空结果。
- `DocumentKnowledgeBase.search()` 和 `ReactExecutionResult.evidence_items()` 保留媒体 metadata；`/documents/chat` 的 `sources` 可透传 `source_type=media_extraction`、`media_id` 和 `extraction_id`。
- MM-6 smoke 要使用同一个 `doc_id`，因为 `/documents/chat` 只有带 `doc_id` 时 planner 才会走 `doc_search`。
- 本次不声明完整视频理解或多模态生产能力；后续已完成真实音频 ASR 样例验证，图片 OCR/caption 真实样例和视频 worker 仍待推进。

### MM-6 验证

- 新增/更新离线单测：
  - `tests.test_document_knowledge_base`
  - `tests.test_multimodal_api`
  - `tests.test_react_executor`
  - `tests.test_document_chat_sources`
- 验证覆盖成功媒体抽取入库、带 `doc_id` 的 `doc_search` 召回、`failed` / `unavailable` 只审计不入库、搜索结果和 `/documents/chat` sources 保留媒体 metadata。

### 文档迁移与状态更新

- 根目录旧项目文档已迁移到 `doc/` 目录，本次在 `doc/IMPLEMENTATION_TRACKER.md`、`doc/MULTIMODAL_REACT_PLAN.md`、`doc/PROJECT_ANALYSIS.md` 和 `doc/PROJECT_CHANGELOG.md` 继续更新状态；提交时应体现为文档迁移加内容更新，而不是单纯删除旧文档。

### 媒体持久化与元数据表

- 新增 `storage/media_store.py`，复用 `DOCFLOW_DB_PATH` 初始化 SQLite 表，不引入迁移框架。
- 新增 `media_assets` 和 `media_extractions`，包含外键和索引：`idx_media_assets_digest`、`idx_media_assets_doc_user`、`idx_media_extractions_media_created`。
- `/multimodal/extract` 新增可选 Form 参数 `user_id` 和 `doc_id`，响应新增 `media_id` 和 `extraction_id`。
- 原始媒体保存到 `data/media/{media_id}/original{suffix}`，数据库保留原始上传 `filename`，磁盘路径不直接使用用户文件名。
- 成功、失败、`unavailable`、`skipped` 抽取结果都会写入 `media_extractions`；图片 OCR + caption 第一版只写一条合并 extraction，`metadata.children` 原样写入 `metadata_json`。
- 新增 `DOCFLOW_MEDIA_MAX_BYTES`，默认 `25MB`；超限在保存前返回 413。
- 新增 `GET /media/{media_id}` 和 `GET /media/{media_id}/extractions` 调试查询接口。
- 视频第一版不启动处理 worker，返回并持久化稳定的 `unavailable` extraction。
- 同步更新 `README.md`、`IMPLEMENTATION_TRACKER.md`、`MULTIMODAL_REACT_PLAN.md`、`DOCFLOW_REDESIGN_PLAN.md` 和 `PROJECT_ANALYSIS.md`，明确 MM-4/MM-5 已完成，当时媒体 RAG 和视频 worker 尚未完成。

### 媒体持久化验证

- 新增离线单测：
  - `tests.test_media_store`
  - `tests.test_multimodal_api`
- 已执行并通过：

```text
python -m unittest tests.test_media_store tests.test_multimodal_api
python -m unittest discover -s tests
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
git diff --check
```

### Qwen 多模态云端接入

- 新增 `QwenASRAdapter`，通过阿里云百炼 OpenAI 兼容 `/chat/completions` + `input_audio` 调用 `qwen3-asr-flash`。
- 新增 `QwenOCRAdapter` 和 `QwenVisionCaptionAdapter`，通过 `image_url` 调用 `qwen-vl-ocr` 和 `qwen3-vl-plus`。
- 将多模态默认配置切到 `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL`，适合开源后的 BYOK 云端部署。
- 保留 OpenAI ASR、OpenAI Vision、PaddleOCR 和 faster-whisper 作为显式可选路径。

### 持久化文档维护

- 更新 `README.md` 的多模态环境变量和 Qwen/OpenAI/本地 fallback 配置说明。
- 更新 `IMPLEMENTATION_TRACKER.md`、`MULTIMODAL_REACT_PLAN.md`、`DOCFLOW_REDESIGN_PLAN.md` 和 `PROJECT_ANALYSIS.md` 的多模态当前状态。

### 验证

- Qwen 多模态单测覆盖：
  - `QwenASRAdapter` 的 `/chat/completions` + `input_audio` payload。
  - `QwenOCRAdapter` 和 `QwenVisionCaptionAdapter` 的 `image_url` payload。
  - `DASHSCOPE_API_KEY` placeholder/缺失时返回 `unavailable`。
  - `MultimodalExtractionService.from_env()` 默认选择 Qwen provider。
- 已执行并通过：

```text
python -m unittest tests.test_multimodal_extraction
python -m compileall core tests
python -m unittest discover -s tests
```

## 2026-06-06

### 项目命名统一

- 将项目对外名称统一为 `DocFlow`。
- 将 Docker 镜像名、容器名、Compose 服务名、Prometheus job 和 Nginx upstream 统一为 `docflow` 前缀。
- 将 FastAPI title、启动横幅、CLI 输出和 README 标题统一为 `DocFlow 智能文档处理助手`。

### 旧场景文案清理

- 移除 README、部署脚本、监控配置和分析文档中的旧对话样板描述。
- 将 `PROJECT_ANALYSIS.md` 改写为当前 DocFlow 文档处理项目分析。
- 将 Agent 路由命名调整为 `review/permission`。
- 将文档审校 Agent 命名为 `ReviewAgent`，用于文档审校、规则风险和表达优化。

### 持久化文档维护

- 更新 `DOCFLOW_REDESIGN_PLAN.md` 的项目名、路径、远端仓库说明和路由命名。
- 更新 `AGENT_MEMORY_RAG_PLAN.md` 的 agent type 示例。
- 更新 `IMPLEMENTATION_TRACKER.md`，记录本次项目改名和文案清理状态。

### 验证

- 已执行并通过：

```text
python -m unittest discover -s tests
python scripts/docflow_smoke.py
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
git diff --cached --check
```
