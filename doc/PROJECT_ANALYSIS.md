# DocFlow 项目分析报告

日期：2026-07-28

本文档基于当前 DocFlow 源码目录分析。当前项目定位已经统一为 **DocFlow 智能文档处理助手**。

> 文档定位：当前真实架构、已落地能力和边界分析。
> 何时阅读：判断代码现状、组件职责、已完成能力和仍缺能力时阅读。
> 不负责：不维护每日变更流水或下一步排期；进度看 `IMPLEMENTATION_TRACKER.md`，变更历史看 `PROJECT_CHANGELOG.md`。

## 1. 项目定位

DocFlow 是一个面向企业知识文档、制度文件、会议纪要、项目资料和多模态材料的文档 Agent 系统。核心目标是把文档上传、异步解析、向量索引、RAG 问答、文档摘要、关键词抽取、审校纠错、ReAct 工具调用、Agent Memory RAG、候选态知识自更新和可视化工作台串成可验证的工程闭环。

当前项目仍以 FastAPI 单体后端为主；React/Vite 是工作台，SAG 是可选的隔离检索 sidecar，不接管 DocFlow 业务状态、授权和最终证据。

## 2. 当前架构

```text
用户 / Web 工作台 / Swagger / API
  -> React/Vite frontend
  -> FastAPI
  -> MySQL 8.4（权威关系状态）
       documents / document_tasks / document_chunks / react_tool_traces / media_assets / media_extractions
  -> Redis
       短期上下文 / 缓存 / docflow:jobs
  -> DocumentWorker
       解析 -> 切片 -> ChromaDB 索引 -> 摘要/关键词
  -> ChromaDB
       documents 权威 chunks / knowledge_base / agent_memory
  -> SAG sidecar（默认 disabled）
       MySQL scope/graph + Elasticsearch vector/entity/event
       只返回 source_chunk_id/score，再回填 ChromaDB 原文
  -> MCPToolManager
       Skill 注册、校验、缓存、熔断、fallback + AgentTool 注册（R-MA05）
  -> AgentHarness（唯一 Agent Runtime）
       ├─ canonical run_id + CapabilitySnapshot + 类型化 Middleware
       ├─ durable HITL/checkpoint/ledger + Memory namespace
       ├─ CriticAgent (R-MA01)      — 回答质量审查-修订闭环
       ├─ SupervisorAgent (R-MA02)  — LLM 任务分解 + DAG 执行
       ├─ SynthesisAgent (R-MA09)   — 并行结果 LLM 综合
       ├─ ExecutionRouter (R-MA04)  — 两级复杂度评估 + 三策略路由
       ├─ AgentPipeline (R-MA03)    — 顺序多步流水线
       ├─ CostTracker (R-MA08)      — Token 成本 + 预算告警
       ├─ PromptRegistry            — YAML 版本化 prompt 模板 + 运行时版本 trace
       ├─ AgentTool (R-MA05)        — Agent 包装为 MCP Tool（深度≤2）
       ├─ AgentCard (R-MA06)        — Agent 能力卡片标准化
       └─ Pool: General / Technical / Review Agent
  -> Knowledge Evolution（candidate_only / demo）
       ExperienceEvent -> Outcome -> Candidate -> WikiChecker
       -> STAGED Wiki -> Document/Wiki paired eval -> keep/rollback
  -> LLM API (DeepSeek + Qwen 多模态)
```

## 3. 已落地能力

| 能力 | 当前状态 |
|---|---|
| 文档上传 | 支持 `.txt` / `.md` / `.json` / `.pdf` / `.docx` / `.pptx` / `.xlsx`；XLSX 与扫描 PDF 默认 flag 关闭。 |
| 异步处理 | Redis Stream Worker 可处理文档 ingest 任务。 |
| 文档状态库 | MySQL 保存文档、媒体、任务、会话、HITL、EvidenceBoard、审计和发布账本；生产禁止回退 SQLite。 |
| 文档向量索引 | ChromaDB `documents` collection 保存文档片段。 |
| 文档 Skills | 已封装 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread`。 |
| ReAct 工具执行 | planner 输出工具决策，executor 执行并持久化 observation trace；ReAct 上下文使用短证据列表，媒体类问题优先注入媒体证据。 |
| Agent Harness | `agents/harness/runtime.py` 统一 Direct/ReAct/Router/Supervisor/EvidenceBoard 的 Run、能力快照、生命周期、Tool/HITL 与 Trace；旧双 Orchestrator、Hook、审批路由和旧开关已删除。 |
| Change Validation Harness | `evaluation/harness/` 根据 ChangeSet 确定性选择版本化 Eval，在隔离 baseline/candidate root 执行；缺失结果、零样本、infra failure 和候选自改 Eval 不会 PASS。 |
| 候选态知识自更新 | `knowledge_evolution/` 已落地幂等 Experience Ledger、证据优先 Outcome、versioned Candidate、Wiki Checker、STAGED Wiki/source refs、独立 Wiki 检索、成对离线 Eval 和回滚；FastAPI 与 Docker 配置已同步。 |
| Agent Memory RAG | Agent 输出可写入 `agent_memory`，后续按语义检索注入上下文。 |
| 多模态归一化 | 文本、音频、图片、视频统一为 `ContentBlock`。 |
| ASR/OCR/caption adapter | 音频和图片抽取已有可配置适配器和离线测试；默认云端路径已切到阿里云百炼 Qwen。 |
| 媒体持久化 | 原始媒体保存到 `data/media/{media_id}/original{suffix}`，MySQL 保存 `media_assets` 和 `media_extractions` 审计记录。 |
| 媒体 RAG 入库 | 成功/跳过且文本非空的媒体抽取会写入 ChromaDB `documents` collection；`doc_search` 和 `/documents/chat` sources 保留 `media_id`、`extraction_id`、`source_type=media_extraction` 等审计 metadata；音频/媒体类 query 会优先召回 `media_extraction/audio` 并去重重复媒体转写。 |
| 音频问答闭环 | 真实录音样例已验证：上传音频后完成 Qwen ASR、媒体审计、RAG 入库、`/documents/chat` 检索和 sources 追溯，首个 source 为 `source_type=media_extraction`、`modality=audio`。 |
| Web 工作台 MVP | 新增 `frontend/` React/Vite/Tailwind 单文档工作台，支持文档上传轮询、媒体上传、文档聊天、sources 和 tool traces 证据面板；刷新后会自动恢复已有 ready 文档，媒体上传前会兜底恢复当前 `doc_id`。 |
| SAG 派生检索 | 固定 `zleap-sag==0.7.1` 和 MySQL + Elasticsearch；文档/媒体沿用 DocFlow chunk，服务端 tenant/user/conversation allowlist + `_id` 精确过滤，候选按 `source_chunk_id` 回填 ChromaDB 权威证据。生产默认 `disabled`。 |
| 测试 | 知识闭环迭代后后端全量 `1847 passed, 1 skipped, 9 subtests passed`；知识闭环专项 `11 passed`，可复现 demo 为 `candidate_count=1 / staged_wiki=1 / keep_staged`。MySQL/SAG、前端与 Docker 的历史组合证据见 `analysis/AGENT_HARNESS_VERIFICATION_REPORT.md`。 |
| 多格式评测 | 已落地 30 包/150 文件/600 case 同源集、六个公开集 Manifest、隔离真实链路 Runner、结构化 locator、指标/门禁和 Docker/CI；Paired Control/Candidate 与 OCB 真实 Release 已运行但门禁未通过，五个公开集仍受显式许可约束。 |
| **多智能体协作 Phase 0-4** | 目录拆分（7 模块）、Critic-Reviewer 审查-修订闭环（5 维度 + 熔断）、LLM Supervisor 任务分解 + DAG 执行（拓扑排序/环检测/并行/取消）、Orchestrator 集成（`enable_critic()`/`enable_supervisor()`/`_review_and_revise()`）。 |
| **ExecutionRouter (R-MA04)** | 两级复杂度评估（规则引擎 + LLM 评分）→ direct / boundedReAct / planSolve 三策略路由；无 LLM client 时降级到 boundedReAct。 |
| **AgentPipeline (R-MA03)** | 2-5 步顺序执行 + 上下文压缩（truncate/key_points）+ 可选 Critic 审查 + 提前终止条件。 |
| **CostTracker (R-MA08)** | LLMCallRecord/RequestCost 数据模型；多模型单价表；单请求 Token 超限保护；日预算告警。 |
| **PromptRegistry** | YAML 版本化 prompt 模板（`config/prompts/*.yaml`）+ 内置 fallback + 版本选择和列表；已接入 General/Technical/Review/Code Agent、Critic、Supervisor、ExecutionRouter，并将模板 `version/source/changelog/git_sha` 写入 `route_trace["prompts"]`；生产可用 `PROMPT_STRICT_MODE` 和 `PROMPT_REQUIRE_VERSION_BINDING` 做元数据与代码 SHA 绑定。 |
| **SSE 流式响应 (R-MA07)** | `POST /chat/stream` + `POST /documents/chat/stream`；progress/task_start/task_done/done/heartbeat 事件；客户端断开自动取消。 |
| **Agent-as-Tool (R-MA05)** | Agent 包装为 MCP Tool（`AgentTool`）；调用深度 ≤2 保护；MCP ToolManager 兼容；`enable_agent_tools()` 统一注册；`BaseAgent._agent_tools` + `register_agent_tool()` + `_call_llm()` 支持 `tools` 参数（function calling 链路）。 |
| **Agent Card (R-MA06)** | `AgentCard`/`AgentSkill` 数据类 + 3 套预置卡片 + `GET /a2a/agent-cards` + `GET /a2a/agent-card/{type}`。 |
| **SynthesisAgent (R-MA09)** | 并行/DAG 执行后 LLM 综合为单一结构化报告；单 Agent 穿透优化；LLM 失败降级拼接；简单关键词矛盾检测；`enable_synthesis()` Orchestrator 集成。 |
| **环境变量可选启用** | `CRITIC_ENABLED` / `SYNTHESIS_ENABLED` / `AGENT_TOOLS_ENABLED` 控制可选增强；Supervisor 由 Router 选择 `planSolve` 时在同一 Harness Run 内按需创建。 |

## 4. 当前边界

| 方向 | 边界 |
|---|---|
| 多模态 | 音频/图片 adapter 已落地，默认通过 `DASHSCOPE_API_KEY` 调用 Qwen ASR、Qwen OCR 和 Qwen-VL；真实录音 ASR 样例已通过并进入文档聊天证据链；图片真实样例、完整视频理解和视频 worker 未实现。 |
| 媒体入库 | 文件和抽取审计已进入稳定媒体表；成功/跳过且文本非空的抽取文本已进入 `documents` 向量索引，音频类问题会优先返回媒体证据，但媒体重建/管理能力尚未完成。 |
| 文档解析 | PDF/DOCX/PPTX/XLSX 已统一为结构化 block；XLSX 保留公式/值/隐藏状态，扫描/混合 PDF 支持逐页 OCR。XLSX/OCR 默认关闭，完整 Release 未过门禁；旧版 `.doc` / `.ppt` 和复杂视觉版式还原仍未完成。 |
| 文档导出与下载 | ED-P0 已具备 `export_document` 多格式导出、`/documents/download/{filename}` 下载端点和前端 `DownloadCard`；2026-06-16 已加固生成文件质量门、下载 API origin、DOCX run 级可见格式，并已同步 Docker `docflow-app` 运行时。 |
| Agent Memory | 已有基础闭环，但还缺去重、TTL、importance、监控和评测。 |
| ReAct | 当前是规则 planner，不是 LLM JSON planner；还缺成本上限和更细的安全策略。 |
| 多智能体协作 | Phase 0-4 + R-SYN + R-MA05 已全部完成（代码+测试+文档）；395 条测试 PASS。默认不启用各特性，通过环境变量按需激活。 |
| Agent Harness 发布 | 唯一 Runtime、Middleware、CapabilitySnapshot、durable HITL 接入、namespace 隔离、Eval/Gate 和退役扫描已完成；真实 Shadow/Canary、P95/成本基线、签名镜像回滚演练和物理旧 namespace 处置仍待完成。 |
| 机制增强 P1 | 100 条 RAG 量化 case、BM25+RRF 混合检索、Memory 可信等级、组件健康和 R-RAG11 离线 ablation 均已落地；旧报告已退役，2026-07-28 四臂重测以 `reports/sag_rag_comparison.md` 为现行基线。 |
| SAG 发布边界 | `sag_vector` 相对同策略控制臂没有综合收益，`sag_multi` P95 为 `6140.54ms`；scope 探针通过，但稳定性仅 1 次且实体派生数据 GC 未闭环。正式 Shadow、独立 Judge/人工签字、Canary 和 Enforce 尚未执行。 |
| 知识自更新边界 | Git diff 垂直切片已完成，但当前只到 STAGED Wiki 与离线 Eval；尚未自动采集全部 Agent/Tool/HITL 事件，未接 Reflection/LLM Extractor、人工 Promotion、ACTIVE/在线注入、Claim Graph 和长期污染/遗忘评测。 |

P1 review 结论（2026-06-11 更新）：

- ✅ 调度 Agent：`ExecutionRouter` 已完成（两级复杂度评估 + 三策略路由），`AgentPipeline` 已完成（顺序流水线），`SynthesisAgent` 已完成（并行结果综合）。strategy trace 可通过 ReAct trace 机制扩展。
- ✅ P1.0 基线评测：100 条固定 RAG 量化 case 已建立，覆盖明确规则、多条件组合、边界、拒答、冲突、过期规则和城市/渠道隔离。
- ✅ 混合检索：`HybridRetriever`（BM25+RRF）已接入 `knowledge_search` 和 `doc_search`，文档 worker / 媒体入库后会刷新 documents BM25。
- 🟡 RAG/SAG 评测：category breakdown、Hit@1/MRR@5/NDCG@5、Top1 context、answer/citation/refusal 代理指标、动态路由和四臂同源归因已落地；`policy_control / sag_vector / sag_multi` Recall@5 为 `0.9800 / 0.9850 / 0.9750`，质量/稳定性/延迟联合门禁未通过。
- ✅ 中文 Embedding：`core/embedding_factory.py` 已落地（bge-large-zh-v1.5 等4种）。
- ✅ Agent memory：`VerifiedLevel` 四级 + `source_priority` + 去重 + TTL 已落地。
- ✅ 健康监控：`HealthChecker` 6 组件（+Qwen + MediaWorker）已完成。
- ❌ 源权威性/时效性加权：仍缺（Phase 4 R-RAG04）。
| 前端 | 已新增单文档 Web 工作台 MVP；还不是完整文档库管理、多工作区或桌面应用。 |
| 生产化 | tenant/user/session 隔离已接入 MySQL 与 SAG；对象存储、跨主机 HA、正式 SAG Shadow/Canary 和持续线上观测仍待补齐。 |

## 5. 下一步建议

优先级应按端到端价值排序：

**已完成（本次迭代）**：
- ✅ MySQL-only 生产关系层与 SAG 0.7.1 scoped sidecar 工程闭环；生产仍 disabled
- ✅ 多智能体协作 Phase 0-4 全部代码+测试+文档落地（395 passed）
- ✅ R-SYN SynthesisAgent 并行结果 LLM 综合
- ✅ R-MA05 Agent-as-Tool 补充集成（`enable_agent_tools` + function calling 链路）
- ✅ AgentHarness 统一运行时、能力快照、Middleware、durable HITL 与变更验证核心
- ✅ Git diff → Candidate → Wiki Checker → STAGED Wiki → paired eval/rollback 的候选态知识自更新 MVP
- ✅ 可选启用 Critic / Synthesis / AgentTools；Supervisor 由 Router 按需创建

**待推进（按优先级）**：
1. 🟡 **知识闭环演示增强** — 增加 20~30 条独立 held-out case 和真实项目 Git diff，输出 Candidate/Checker/paired-eval 可视化报告；仍保持 candidate-only。
2. 🟡 **Agent Harness + SAG 正式 Shadow/Canary** — 仅在项目目标升级到生产化时再推进，当前实习项目不作为前置条件。
3. 🟡 **R-RAG11 Precision 二阶段** — 基于当前 category breakdown 治理 chunk 粒度、真实业务 metadata 入库和 rerank 目标函数。
4. 🟡 补图片 OCR/caption 的真实 Qwen 样例验收，并形成与音频同等的 sources 追溯样例。
5. 🟡 扩充真实媒体 RAG 演示流，覆盖图片和后续视频，禁止硬编码 fake sources。
6. 🟡 接入视频音轨转写、关键帧抽样和帧 caption。
7. ⚪ 完整文档库管理和生产部署增强（远期）。
