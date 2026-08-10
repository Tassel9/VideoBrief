# DocFlow 测试脚本说明与运行记录

## 2026-07-28 候选态知识自更新闭环

本轮新增 Git diff ExperienceEvent、Outcome Resolver、Candidate revision、Wiki Checker、STAGED Wiki、独立 Wiki 检索和 Document/Wiki paired eval，并接入认证 API、runtime capability、Compose 和 demo Runner。

```text
知识闭环专项：11 passed
受影响关系层/API/HITL/Harness/SAG 回归：114 passed
Feature Flag/Compose/运行能力专项：74 passed
后端全量 pytest：1847 passed, 1 skipped, 9 subtests passed
示例闭环：candidate_count=1, staged_wiki=1, decision=keep_staged
Docker/MySQL：docflow-app healthy；configured backend keep_staged；scope_leakage=0；runtime candidate_only/enabled
```

覆盖项包括：Event 幂等、Agent 自报降级 unknown、Candidate 精确去重与 revision、校验报告失效、密钥阻断、同名冲突隔离、tenant Wiki 隔离、显式 staging、paired-eval keep/rollback 和 API round trip。该结果只证明离线/candidate-only 工程闭环，不代表在线 RAG、ACTIVE 发布或生产 Shadow/Canary。

## 2026-07-28 Agent Harness 唯一运行时

本轮将旧双 Orchestrator 与 Hook/批准兼容链迁入唯一 `AgentHarness`，新增 CapabilitySnapshot、类型化 Middleware、durable HITL 恢复接入、`harness-v1` Memory namespace、Change Validation Harness 和 Retirement Verifier。

```text
后端全量 pytest：1829 passed, 1 skipped, 9 subtests passed
Harness Runtime/Middleware/HITL/Memory/Eval/Retirement 专项：included in full suite
Retirement Verifier：passed
Change impact plan CLI：passed
```

该结果证明单元/回归覆盖，不代表真实流量 Shadow/Canary、P95/成本门禁、物理旧 namespace 清理或签名镜像回滚演练已经完成。前端、Compose 和最终 Docker 组合验证见 [`AGENT_HARNESS_VERIFICATION_REPORT.md`](AGENT_HARNESS_VERIFICATION_REPORT.md)。

## 2026-07-28 SAG + MySQL-only 关系层

生产关系后端已统一为 MySQL 8.4；SAG sidecar 固定 `zleap-sag==0.7.1`、MySQL + Elasticsearch。单元测试继续使用显式 SQLite 临时库以保持 hermetic，但部署默认和 Compose 均不允许 SQLite 回退。

```text
后端全量 pytest：1816 passed, 2 skipped, 2 warnings
失败组修复回归：44 passed
真实 MySQL 8.4 + SAG 最终焦点：19 passed
MySQL MCP/Compose/relational smoke：69 passed, docflow_mysql_smoke_ok
前端 Vitest / ESLint / production build：45 passed / passed / passed
真实 SAG Docker：health/ready/index/vector/multi/cross-tenant/delete passed
Python compileall：passed
```

本记录只证明工程覆盖。`SAG_RAG_MODE` 生产仍为 `disabled`，没有完成正式 Shadow/Canary/Enforce。

## 2026-07-16 EvoRAG V3 证据可见性与安全融合

V3 已落地 turn 级 LongMemEval 适配、长 turn 保真压缩、label 隔离、`protected_top_k` admission、subject-safe Temporal Policy、`return_budget`、正文无 Trace、独立 160 条校准集与 160 条一次性冻结验证集。校准选择 0.8B 普通语义权重 `0.80`；最新状态仍使用 Evo `0.50` + Temporal Policy `0.65`。生产 Document/Agent Memory 模式保持 `disabled`。

一次性合成冻结验证通过：Hit@1 `0.98125`、MRR `0.990625`、Precision@returned `0.6875`、latest/historical/stale 均为 `1.0`、顺序增益 `+40pp`、Top-K Jaccard `1.0`、P95 `453ms`、0 fallback；Full 相对 Policy-only `+13.7663pp`，CI 下界 `+10.8513pp`。

LongMemEval V3 仍失败：session Recall@20 已提升到 `0.992553`，但 turn Recall@32 只有 `0.775284`、evidence payload coverage `0.858437 < 0.90`。Full 相对 Control 的 Recall@5/Hit@1/MRR@5 分别为 `-1.0355pp/-7.6596pp/-4.3227pp`，Full 相对 Policy-only 宏平均为 `-1.7045pp`，CI 上下界均为负。Agent Memory 不具备 Shadow 资格，Release 继续 `blocked`；不得引用合成集增益填写项目亮点 X/Y/Z。详见 [`EVO_RAG_V3_EVIDENCE_SAFETY_RESULT.md`](EVO_RAG_V3_EVIDENCE_SAFETY_RESULT.md)。

```text
V3/相邻专项：75 passed
后端全量 pytest：1743 passed
Python compileall：passed
6 组 Compose config：passed
真实 GPU V3 冻结验证：160 case / 960 请求 / 0 fallback / P95 453ms
真实 GPU LongMemEval V3：470 case / 940 请求 / 0 fallback / P95 2156ms / Jaccard 1.0
报告正文键审计：3 files / 0 forbidden keys
manifest / validation ledger / report / implementation hash：全部一致
```

## 2026-07-16 EvoRAG 泛化与时序权威性 V2

V2 已落地意图分层融合、确定性 TemporalAuthorityPolicy、线上/Runner 同源四消融、160 条校准集、160 条一次性冻结验证集及 LongMemEval 470 条检索适配。合成冻结验证的指代 Hit@1/MRR、最新状态准确率、stale suppression、历史/as-of 准确率均为 1.0，Precision@returned 为 0.797917，顺序增益 +10.625pp，P95 375ms，0 fallback。

外部泛化门禁未通过：LongMemEval Top-20 候选召回 0.971206，但 Full 相对 Control 的 Recall@5/Hit@1/MRR@5 分别为 -3.7553pp/-20.4255pp/-13.9362pp。该负结果证明当前主要缺口在跨域长会话二阶段排序，而不是一阶段候选召回。Release 继续 `blocked`，生产开关保持 `disabled`，不得引用合成集增益作为项目最终指标。详见 [`EVO_RAG_V2_GENERALIZATION_RESULT.md`](EVO_RAG_V2_GENERALIZATION_RESULT.md)。

```text
V2 专项及线上相邻回归：76 passed
后端全量 pytest：1729 passed
Python compileall：passed
6 组 Compose config：passed
真实 GPU LongMemEval：470 case / 470 次调用 / 0 fallback / P95 1062ms
评测 JSON 正文键审计：8 files / 0 forbidden keys
```

## 2026-07-16 EvoRAG + EvoMemory 工程接入与 0.8B 本地开发集实测

本轮已实现外部 `evo-rerank-v1` GPU 服务契约、固定 upstream/model/tokenizer revision、Token 与 mTLS 部署、正文无日志 Trace、单次无重试回退、五次失败熔断，以及文档 RAG 和 Agent Memory 两条独立的 `disabled / shadow / enforce` 链路。生产默认均为 `disabled`，没有重建 Chroma 索引，也没有改变公开 HTTP API。

专项测试覆盖：文档/表格/记忆流分组、顺序恢复、12K token 截断、候选保留、候选内分数校准、中文当前状态意图、状态有效性、融合权重、精确查询绕过、缺失顺序回退、tenant/user scope 先过滤、跨主体正文不进入 Evo、Shadow 不改结果、Enforce 改排序、失败回退、熔断、服务认证、重复 ID、越限请求、模型选择和独立 Surface Release ledger。

当前发布状态仍为 `blocked`：0.8B 已在本机 RTX 5080 上完成 120 条合成开发集真实 GPU 评测，但该结果只用于开发判断；4B、200 条真实脱敏查询、LongMemEval、独立 Judge、人工复核、7 天/1000 查询 Shadow 和 Canary 均未运行。历史 R-SE00 `Recall@5=0.990 / Precision@5=0.242 / Context Precision@5=0.298` 仅保留在 Control 列，不得作为 Evo 实测收益。

本轮工程验证结果：

```text
Evo 专项与相邻回归：96 passed
后端全量 pytest：1712 passed
Python compileall：passed
production / development / evaluation / Evo base / Evo mTLS Compose config：passed
确定性测试服务 HTTP smoke：120 case，正确/打乱顺序共 240 次调用，0 fallback
smoke 报告正文审计：query/segment body 未落盘
GPU 显存选择器：本机 16303 MiB 自动选择锁定的 0.8B Candidate
LongMemEval cleaned oracle 准备 smoke：固定 revision/SHA-256，500 answer / 470 retrieval 校验通过
真实 0.8B GPU：RTX 5080 / PyTorch 2.7.1+cu128，服务 healthy，固定 model/tokenizer/upstream revision
本次修正相邻回归：43 passed（Evo / RAG online alignment / retrieval policy / Release）
真实 0.8B 开发集：120 case / 720 请求 / 0 fallback；宏平均 +53.19pp，95% CI [+47.77pp,+58.49pp]
真实 0.8B 时序门禁：顺序增益 +56.67pp、最新状态准确率 1.0、Agent Memory 过期抑制率 1.0，通过开发集门禁
真实 0.8B Memory：Hit@3 1.0；标准 Precision@3 为 0.3333，但单相关 ID 数据结构下其上限即 1/3，不用于对照 0.70 Release 门槛
真实 0.8B 稳定性与时延：5 次重复 Top-5 Jaccard 1.0；mean 345.960ms / P95 422ms；4B 未运行
```

0.8B 实测详情、通过项与 Release 边界见 [`EVO_LOCAL_08B_DEV120_RESULT.md`](EVO_LOCAL_08B_DEV120_RESULT.md)。

实施说明见 `../plans/EVO_RAG_MEMORY_IMPLEMENTATION.md`，固定格式冻结报告见 `EVO_RAG_MEMORY_RELEASE_REPORT.md`。

本文档用于持久化记录 `tests/` 目录下各测试脚本的作用、覆盖的功能点，以及最近一次测试运行结果。

> 文档定位：测试脚本清单、运行命令和最近一次测试结果。
> 何时阅读：新增测试、排查测试失败、确认某条链路是否有测试覆盖时阅读。
> 不负责：不记录需求排期、架构设计或 bug 根因细节；bug 根因看 `../bugfix_records/BUGFIX_LOG.md`。

## 状态口径（2026-07-15 起强制分列）

以下四种状态不能互相替代：

| 状态 | 含义 |
|---|---|
| 测试通过 | 自动化回归通过，只证明已覆盖行为没有在该测试集内回退 |
| 能力启用 | 某个运行环境的有效配置和依赖均就绪；不能仅凭代码或环境变量为 `1` 判断 |
| 评测完成 | 规定数据集、真实 service path、独立 Judge、重复次数和人工复核均完成 |
| 质量门禁通过 | 所有硬阈值、隔离泄漏、稳定性、Control/Candidate 和签署条件均通过 |

当前边界：production 六项开关继续关闭；`docker-compose.dev.yml` 是独立开发环境，启用 HITL Core、Context Fork、Context Package、Dead-loop、MCP 和 RAG Online Alignment。开发环境启用不代表 production 发布，也不代表历史质量门禁已通过。

## 测试目录

项目自有单元测试集中放在：

```text
tests/
```

项目自有单元测试以 `tests/` 为正式收集范围。仓库根目录已配置 `pytest.ini`，直接运行 `python -m pytest` 会只收集 `tests/`，不会误收集 `scripts/` 下的本地调试/联调脚本。

## 运行命令

后端单元测试统一运行命令：

```powershell
python -m pytest
```

后端专项回归可按变更范围运行，例如 Agent 工具链前置底座：

```powershell
python -m pytest tests/test_agent_toolchain_foundation.py -q
```

多格式文档评测专项：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_document_text_extractor.py tests/test_structured_document_parser.py tests/test_document_worker_ingest.py tests/test_document_benchmark_schema.py tests/test_document_benchmark_metrics.py tests/test_document_benchmark_runner.py tests/test_public_benchmark_manifest.py tests/test_document_chat_sources.py tests/test_multimodal_api.py tests/test_multimodal_extraction.py -q
```

PR CI 还会运行时生成 2 个资料包、每包 5 种格式共 10 个文件，以 Fake OCR 执行无网络 parser smoke。Release 必须改用 `--mode service`，禁止用 parser smoke 代替真实上传/Worker/索引/问答验证。

前端当前使用 Vitest + Testing Library，统一运行命令：

```powershell
cd frontend
npm test -- --run
npm run build
```

## 测试脚本清单

| 测试脚本 | 主要作用 | 覆盖功能 |
|---|---|---|
| `tests/test_agent_memory.py` | 验证 Agent 记忆存储与检索 | 结构化 agent 输出写入、scope metadata、policy 检索、读取伪造拒绝、同文档跨会话召回、无当前文档不注入 document memory、user-scope 预算、去重 source/scope 稳定性 |
| `tests/test_agent_toolchain_foundation.py` | 验证 Agent 工具链前置底座 | ModelRegistry 懒创建注入、文件工具白名单、权限审批 pending/replay、per-request web search、LLM 截断恢复、RAG metadata 合同 |
| `tests/test_api_security.py` | 验证 API 安全边界 | 生产模式认证、admin 角色、请求体大小限制、基础速率限制、生产 CORS 禁止通配、`/agent-memory/search` principal 绑定和伪造 user_id 拒绝 |
| `tests/test_auto_router.py` | 验证自动模型路由器 | 简单/审校/长上下文/function calling/前置工具/策略覆盖/预算过滤/熔断跳过 |
| `tests/test_business_risk_hardening.py` | 验证业务风险第一轮安全修复 | `.dockerignore` 排除 `.env`、路径前缀绕过防护、`output_dir` 拒绝、ToolManager schema 外参数拒绝、文件/MCP 审批 owner/tenant 过滤 |
| `tests/test_context_compactor.py` | 验证上下文压缩管线 | OpenAI function-calling 消息合法性、原子 span 裁剪、工具结果预算兜底、micro ref 保留、Headroom L2.5 内容级优化、reactive/active compact transcript |
| `tests/test_context_memory_enhance.py` | 验证上下文与记忆增强 | Agent memory 注入、Memory Scope Policy 分层检索、MemoryContext 去重、scratchpad trace、会话归档、Headroom 历史摘要输入预压缩 |
| `tests/test_context_optimizer.py` | 验证 Headroom 上下文优化适配器 | 未安装 no-op、audit 不替换、optimize 替换、schema changed fail-open、Kompress 禁用配置、trace 不含原文 |
| `tests/test_coordination_contracts.py` | 验证 EvidenceBoard 领域契约 | 类型序列化、状态机、非法转换、review/adoption 双状态、完成反例与框架无关性 |
| `tests/test_coordination_store.py` | 验证 CoordinationStore | additive migration/checksum、scope、CAS claim、lease fencing、Artifact/Evidence/Review、per-consumer delivery 与 replay |
| `tests/test_coordination_end_to_end.py` | 验证协作端到端闭环 | Specialist claim/publish、fail-closed review、动态 synthesis WorkItem、Coordinator adoption、rework/终止门禁与 Shadow 隔离 |
| `tests/test_coordination_routing.py` | 验证 Collaborative 路由与模式 | complex-only 路由、候选/原因/成本/风险/fallback、disabled/shadow/canary/enforce 与稳定分桶 |
| `tests/test_coordination_api.py` | 验证 EvidenceBoard API/SSE | principal scope、Board/WorkItem/Artifact/Review 投影、事件 cursor、版本化 cancel 与 404 隐藏 |
| `tests/test_coordination_hitl.py` | 验证协作 HITL 恢复 | Collaboration Gate、subject resolution、人工 ReviewDecision 物化、checkpoint 与原 Run continuation |
| `tests/test_critic_agent.py` | 验证 CriticAgent 审查链路 | JSON 容错、通过/不通过判定、LLM 失败降级、熔断恢复、PromptRegistry system prompt 注入和版本 trace |
| `tests/test_document_chat_sources.py` | 验证文档聊天接口的证据来源输出 | `/documents/chat` 保留媒体抽取 metadata；agent 失败时返回基于证据的 fallback 摘要；伪造其他 conversation 的 `doc_id` 会返回 403 |
| `tests/test_document_knowledge_base.py` | 验证文档知识库对媒体抽取内容的索引和检索 | 媒体 chunk 不覆盖文档 chunk；doc_id 限定检索；媒体问题优先返回 media_extraction 证据；doc_search hybrid 接入 documents BM25；chunk metadata 支持 user/tenant/conversation scope |
| `tests/test_document_list_api.py` | 验证文档列表与上传接口契约 | `/documents` 前端字段结构；状态归一化；失败阶段和错误信息透出；允许 pdf/docx/pptx；拒绝旧版 doc/ppt；上传必须携带 `conv_id`，列表按 owner/session scope 过滤 |
| `tests/test_document_text_extractor.py` | 验证文档文本抽取器 | txt/md/json 读取；PDF 页文本抽取；DOCX 段落和表格抽取；PPTX 文本框和表格抽取 |
| `tests/test_document_worker_ingest.py` | 验证文档 worker 入库闭环 | DOCX 文件解析、文档 chunk 生成、chunk 持久化、任务 success、文档 ready、失败阶段清空、入库后刷新 BM25 |
| `tests/test_export_engine.py` | 验证多格式导出引擎 | DOCX 导出基础能力；DOCX 可见文本 run 级字体、东亚字体和颜色直接格式；Markdown 表格、列表、代码块和加粗片段导出；PDF 用例依赖 `reportlab` |
| `tests/test_evo_reranker.py` | 验证 Evo 文档/Memory 二阶段重排 | 序列恢复、融合 Profile、subject-safe Temporal Policy、protected Top-K、回填、正文无 Trace、失败回退和 Surface 独立开关 |
| `tests/test_evo_eval_v3_dataset.py` | 验证 Evo Eval V3 契约 | 160+160 独立分片、8 类均衡、graded relevance、时序目标、真实返回预算、冻结验证 selection-ineligible |
| `tests/test_longmemeval_evo_runner.py` | 验证 LongMemEval turn 级适配 | turn 配对、奇数 turn、长文本窗口、向外相邻轮询、11,800/64/32 预算、session 聚合、标签隔离和 Answer/Judge fail closed |
| `tests/test_media_store.py` | 验证媒体持久化层 | 关系表和索引初始化；原始媒体安全落盘；success/failed/unavailable/skipped 抽取审计记录；媒体资产保存 tenant/conversation scope |
| `tests/test_mysql_relational_integration.py` | 验证生产 MySQL 关系层 | MySQL 8.4 上所有 Store/schema bootstrap、tenant round-trip、长路径、Workbook、HITL 和 EvidenceBoard |
| `tests/test_sag_retrieval.py` | 验证 DocFlow SAG 客户端 | mode、Bearer、scope fingerprint、tenant/user/doc/media 二次校验、错误脱敏 |
| `tests/test_sag_service.py` / `tests/test_sag_scoped_search.py` | 验证 SAG sidecar | MySQL/ES fail-fast 配置、认证、scope SQL、精确 `_id` allowlist、vector/multi fallback |
| `tests/test_sag_media_lifecycle.py` | 验证媒体 SAG 生命周期 | 媒体 chunk 发布、resource ID、required 模式、删除和 API 状态 |
| `tests/test_model_fallback.py` | 验证模型降级执行链 | timeout 切备用、auth 不循环、熔断模型跳过、fallback trace |
| `tests/test_model_registry.py` | 验证多模型注册表 | MODELS 解析、默认模型、启用列表、临时模型、熔断、health snapshot |
| `tests/test_mcp_agent_refresh.py` | 验证 MCP 动态工具对 Agent ReAct 的刷新 | `_available_tools` 为空但请求时有工具仍进入 ReAct；`connect_mcp` 后下一步 LLM 可见新增 `mcp__*` 工具 |
| `tests/test_mcp_approval.py` | 验证 MCP 审批闭环 | `connect_mcp` 未审批不启动子进程；approve replay 后连接；deny 不连接；写入类外部工具逐次审批；批准后只允许原工具、原参数和原上下文重放，篡改参数拒绝 |
| `tests/test_mcp_client.py` | 验证 MCP stdio client 协议 | newline-delimited JSON-RPC、无 `Content-Length`、initialize、tools/list 分页、tools/call structuredContent |
| `tests/test_mcp_runtime_guards.py` | 验证 MCP 运行门禁 | kill switch、server/tool 数量限制、idle cleanup、结果大小限制、Streamable HTTP header |
| `tests/test_mcp_tool_manager.py` | 验证 MCP ToolManager 集成 | registry-only 连接、scope 隔离、proxy tool、disconnect、命名规范化、ad-hoc command 拒绝 |
| `tests/test_hook_and_permission_alignment.py` | 验证 Hook/权限管线对齐 | HookRegistry sync/async 语义、BaseAgent hook 集成、stop continuation、orchestrator 注入、文件权限 hook、ToolSpec、默认 hook |
| `tests/test_multimodal_api.py` | 验证多模态上传抽取 API | `/multimodal/extract` 返回 media_id/extraction_id；媒体落盘；抽取结果持久化；RAG 入库；失败/跳过状态；大小限制；视频未启用 worker 时返回稳定 unavailable；请求必须绑定当前 conversation scope |
| `tests/test_multimodal_extraction.py` | 验证多模态抽取服务和各 adapter | 音频 ASR；图片 OCR+Caption 合并；ASR fallback；OpenAI/Qwen 请求 payload；占位 key 降级；环境变量装配；PaddleOCR 新旧返回结构解析 |
| `tests/test_multimodal_input.py` | 验证多模态输入归一化 | 文本上传解码；音频/图片/视频 modality 判断；required_pipeline 标记；未知文件 unsupported；prompt context 汇总 |
| `tests/test_phase2.py` | 验证 Phase 2 多智能体组件 | ExecutionRouter 规则/LLM 路由、orchestrator execution route、AgentPipeline、CostTracker、PromptRegistry 元数据、strict 校验、生产版本绑定、router prompt trace |
| `tests/test_prompt_cache_config.py` | 验证 Provider Prompt Caching 配置注入 | OpenAI official provider 参数注入、兼容 provider 不注入、`prompt_cache_key` hash 化、Anthropic `cache_control`/TTL 配置和 unsupported mode 错误 |
| `tests/test_prompt_cache_fingerprint.py` | 验证 prompt cache fingerprint | stable prefix hash 稳定性、用户输入变化不污染稳定前缀、fingerprint 不记录 prompt 原文 |
| `tests/test_prompt_cache_trace.py` | 验证 prompt cache trace | cached token/cache read-create 指标、cache hit ratio、trace 开关和无原文泄露 |
| `tests/test_prompt_cache_usage.py` | 验证 prompt cache usage normalization | OpenAI cached tokens、Anthropic cache read/create tokens、流式/非流式 usage 保真、BaseAgent 不截断扩展字段 |
| `tests/test_react_executor.py` | 验证 ReAct 工具执行与 trace | `ReActExecutionResult` 证据 item 输出（`evidence_items`/`format_context`）；媒体抽取 metadata 保留；媒体问题上下文优先媒体证据（注：`ReActToolExecutor` 已于 2026-06-27 移除） |
| `tests/test_react_planner.py` | 已删除 | `ReActToolPlanner` 已于 2026-06-27 随工具链路简化移除，工具选择统一走 LLM Function Calling |
| `tests/test_reasoning_streaming.py` | 验证 Reasoning Streaming | `reasoning_content` / `reasoning_tokens` 解析、出站 message 剥离、ContextCompactor 防护、ReAct 流式 callback 安全边界 |
| `tests/test_rag_quant_metrics.py` | 验证 RAG 量化指标 | fact 支持判断、上下文召回/精确度、忠实度、抽取式答案、Top1/answer/citation/refusal 指标、报告聚合、Markdown 对比和阈值标定 |
| `tests/test_rag_precision_router.py` | 验证 R-RAG11 Precision ablation 辅助逻辑 | 查询路由、city/channel metadata 提取、doc 级去重、metadata 软重排、业务重排保守降权 |
| `tests/test_rag_retrieval_policy.py` | 验证 R-SE00 共享检索策略 | 配置 fail-fast、稳定 chunk ID、候选倍数、显式检索模式、逐阶段无正文 Trace |
| `tests/test_rag_online_alignment.py` | 验证 R-SE00 线上/离线一致性和安全边界 | service/direct Top-K 对齐、5 次稳定性、shadow/control、disabled 回退、document/tenant 作用域先过滤后重排 |
| `tests/test_dev_feature_enablement.py` | 验证六项能力开发启用边界 | 开发密钥幂等初始化、四张基础 Agent Card、单一版本、运行态能力依赖、MCP enabled/auto_connect 和未知策略 fail-closed |
| `tests/test_spreadsheet_query.py` | 验证 XLSX 结构化查询 | sheet/cell range 定位、行查找、数值解析、聚合与定位失败 |
| `tests/test_skill_loading.py` | 验证 Skill Loading 集成链路 | L1 目录注入、`load_skill` 规划屏障、registry metadata 驱动注册、`/skills` 兼容与过滤 |
| `tests/test_skill_scanner.py` | 验证本地 Skill registry | SKILL.md frontmatter 解析、字段别名、非法/重复/超限跳过、agent/tool/path 过滤和安全加载 |
| `tests/test_subagent.py` | 验证 Subagent 上下文隔离 | 父消息隔离、只读工具白名单、web_search 继承、Hook 阻断、safe_tool_result、父级只读缓存、AgentTool isolated、DAG isolated、结构化失败码 |
| `tests/test_supervisor_agent.py` | 验证 Supervisor/DAG 执行链路 | 任务分解 JSON 解析、降级、DAG 拓扑/环检测/取消/失败策略、Critic/Supervisor 集成、PromptRegistry system prompt 注入和版本 trace |
| `tests/test_tool_manager.py` | 验证 MCP 工具管理器缓存逻辑 | 命中缓存后仍执行 rerank；`doc_search` 缓存键纳入 user/tenant/conversation/doc/media scope、RAG policy 与 index version，`agent_memory_search` 纳入 memory policy version |
| `tests/test_tool_result_store.py` | 验证工具结果持久化和读回 | persisted ref 生成、分页读回、跨用户/会话拒绝、大结果 trace 瘦身、Headroom prompt-only 压缩、`read_tool_result` 不递归持久化或二次压缩 |
| `tests/test_trim_rag_context.py` | 验证 RAG 上下文 trim 与 Headroom 后置优化 | raw_similarity_score 排序、去重、chunk 截断、metadata 保留、Headroom audit 不改正文、optimize 只改长尾 chunk |

前端测试文件：

| 测试脚本 | 主要作用 | 覆盖功能 |
|---|---|---|
| `frontend/src/api/modelSelection.test.ts` | 验证模型选择 API 映射 | `modelType`、`auto_mode`、`model`、`auto_policy` 参数映射与持久化相关行为 |
| `frontend/src/components/DownloadCard.test.tsx` | 验证生成文件下载卡片 | 相对下载路径拼接 `VITE_DOCFLOW_API_BASE_URL`；绝对 URL passthrough；下载按钮 href；复制链接使用后端 API origin |
| `frontend/src/components/EvidenceBoardPanel.test.tsx` | 验证公开协作面板 | Run/WorkItem/Artifact 状态渲染、Owner/attempt/等待原因/证据数、轮询与版本化取消，不展示 content ref 或隐藏 CoT |
| `frontend/src/components/controls/ModelSelector.test.tsx` | 验证模型选择控件 | 自动模式、手动选择、模型列表展示和交互状态 |

## 最近一次运行结果

### 2026-07-28 EvidenceBoard 多 Agent 协作核心工程

本轮在兼容 Python 3.10 环境完成第二次后端全量回归，并完成前端全量、静态检查和 production build：

```text
backend: E:\anaconda3\envs\my_env\python.exe -m pytest -q
result: 1776 passed, 1 warning, 9 subtests passed in 261.97s

frontend: npm test -- --run
result: 7 test files, 45 tests passed

frontend: npm run lint
result: passed

frontend: npm run build
result: passed

docker compose config --quiet
docker compose -f docker-compose.dev.yml config --quiet
docker compose -f docker-compose.evaluation.yml config --quiet
result: passed（dev 校验使用命令级临时 HITL_CURSOR_SIGNING_KEY，不写入仓库）
```

覆盖重点：

- 领域对象、状态机、非法转换、review/adoption 双状态与完成反例；
- 同库 migration checksum、scope、一致性 Board 查询、原子 claim、lease expiry/fencing、并发冲突；
- per-consumer delivery claim/ack/nack/dead-letter/replay 与必需 consumer 完成门禁；
- Artifact 物理/逻辑分层、EvidenceRef、策略快照、多审查聚合与 fail-closed Reviewer；
- Specialist 最小 WorkPacket、动态 synthesis WorkItem、Coordinator adoption、HITL 决策物化和原 Run 恢复；
- Collaborative 路由、Shadow 零执行语义、fallback 边界、tenant 隔离、API/SSE cursor 和公开前端投影。

唯一 warning 来自第三方 `jieba` 对已弃用 `pkg_resources` API 的导入，不是测试失败。默认 Python 3.13 无法为锁定的 `chromadb==0.5.23` 构建 `hnswlib`，因此全量验证使用项目已有 Python 3.10 环境；锁定依赖未为迁就测试而升级。

以下 Docker 说明是 2026-07-28 EvidenceBoard 迁移前验证快照；当前生产关系层与镜像验证以本文首节 SAG + MySQL-only 记录为准。当时三套 Compose 静态解析通过，生产容器因本机未配置 `DOCFLOW_OIDC_ISSUER/AUDIENCE/JWKS_URL` 被既有安全门禁拒绝；未通过伪造认证配置绕过，因此该快照不证明完整生产容器健康。

发布边界：核心工程和本地自动化通过；开发 Compose 默认 Shadow、生产/评测默认 disabled。尚未采集持续 Shadow 样本或执行 Canary/Enforce，故不能推导生产收益或生产默认可用。

### 2026-07-15 RAG/XLSX 多租户生产整改（工程闭环完成，发布仍 blocked）

本轮已完成 `rse00-v2`、动态 Top-K/路由阈值、配置 hash 缓存隔离、召回前 tenant/document 过滤、结构化 `answerability`、Workbook Manifest/tenant 分区关系制品、XLSX OCR/LibreOffice、严格 Judge JSON Schema、`rag-eval-v2`/`document-benchmark-v3`、双人复核与 Release/Canary ledger。该段是 2026-07-15 历史快照；当前关系制品已迁移 MySQL，生产候选开关仍关闭。

```text
backend pytest: 1683 passed, 0 skipped
frontend Vitest: 43 passed
frontend ESLint: passed (0 errors)
frontend production build: passed
Python compileall: passed
production / development / evaluation Compose config: passed
git diff --check: passed
candidate image build: passed (`docflow-candidate:rse00-v2`, image ID `sha256:1364f3f8...`)
candidate image smoke: API startup passed; `/models` returned 1 configured smoke model; `/health` exposed the intentionally invalid provider key as degraded rather than hiding it
```

发布结论仍为 `blocked`，原因不是工程回归失败，而是尚未取得并冻结 200 条真实脱敏查询、未执行独立 Answer/Judge 的完整 Release、未完成两名评审签署与第三人分歧仲裁，也未完成 7 天/1000 查询 Shadow 及 5%→25%→100% Canary。旧 100 case R-SE00 只保留为 legacy regression；不得用其历史 Precision@5 或纯合成数据改变发布结论。运行和事故处置见 `RAG_XLSX_PRODUCTION_RUNBOOK.md`。

### 2026-07-15 六项能力隔离开发栈与评测 v2 整改（工程与运行态验收完成）

已完成代码与专项回归：

- 新增 `docker-compose.dev.yml`、幂等密钥初始化和独立开发 Registry；production Compose/`.env` 未启用六项能力。
- `/admin/runtime-capabilities` 分别报告有效模式、依赖、MCP 启动结果、策略版本和禁用原因；`/health` 仍只表示服务存活。
- MCP 只自动连接 `enabled=true && auto_connect=true` 的固定版本服务，未知工具按 `write/high/requires_approval=true`。
- 开发 Registry 实际加载路径为 `/app/config/mcp_servers.dev.json`；5 个服务均已连接，单服务失败会在能力接口中显示 `degraded`。
- `scripts/verify_dev_mcp_hitl.py` 当前使用 Google MCP Toolbox MySQL prebuilt；只读诊断可直接调用，`execute_sql` 写调用仍执行“暂停审批 → 批准 → 原动作重放”，重放参数或身份不匹配会 fail-closed。
- 评测报告升级为 v2；N/A/invalid 与 pass/fail 分开；release 自评直接失败；Prompt/Baseline 改走真实 Orchestrator、工具轨迹、路由 trace 和独立 Judge。
- XLSX 增加格式化显示值、表头/合并单元格传播、工作表/图片 OCR 与结构化查询；RAG 增加校准、动态 Top-K、相关性截断、跨文档限额和无证据终止。
- CI 已分为 PR 确定性 parser smoke、每日 nightly 真实 service/独立 Judge、手动 release 的 Paired 600 + OCB 100；缺少独立 Judge、人工复核或硬门禁失败时 release 失败。

当前验证结果：

```text
后端全量：1648 passed, 2 skipped
前端 Vitest：43 passed
前端 production build：passed
Python compileall：passed
开发 Compose（该段原始快照已被取代）：当前关系库为 MySQL 8.4，不再启动 PostgreSQL
运行态能力：HITL / Context Fork / Context Package / Dead-loop / MCP / RAG Online Alignment 全部 enabled
MCP：MySQL Toolbox 真实协议已列出诊断工具；read 工具显式只读，`execute_sql` 保持高风险审批
Agent Card：未懒加载时仍返回 general / technical / review / _orchestrator 共 4 张，版本统一为 2.2.0
XLSX 渲染依赖：开发镜像 LibreOffice 25.2.3.2 可用
Compose：development / evaluation / production 配置校验通过；CI workflow YAML 可解析
production：六项开关仍为 disabled/0，production Compose 无变更
前端 ESLint：22 个存量错误，位于本次未改动的前端源码；单独保留为既有门禁问题
质量门禁：仍 blocked；不得把本轮代码/测试通过写成 Release 通过
```

说明：本节的“工程与运行态验收完成”不表示完整 release 门禁通过。RAG 当前结论以 2026-07-28 的 SAG 四臂重测为准；多格式 Paired、OCB 和人工复核仍沿用 2026-07-15 的边界。新的 XLSX/RAG 策略必须由 nightly/release 真实链路产生新报告后，才能改变发布结论。

### 2026-07-28 SAG RAG 重新基线评测

- 删除旧 `reports/rag_quant_*` 报告，以 `reports/sag_rag_comparison.md` 和同批四份 JSON 作为现行 RAG 基线。
- 100 case 四臂同源结果：`current_control / policy_control / sag_vector / sag_multi` 的 Recall@5 分别为 `0.9217 / 0.9800 / 0.9850 / 0.9750`。
- SAG 增量相对 `policy_control` 归因：Vector Recall@5 仅 `+0.0050` 且综合宏指标 `-2.40pp`；Multi Recall@5 `-0.0050`、综合宏指标 `+1.04pp`，未达 `2pp` 晋级线。
- P95：Control `73.40ms`、Policy Control `41.07ms`、SAG Vector `247.92ms`、SAG Multi `6140.54ms`。
- 100 case scope leakage 为 0，跨租户投毒探针通过；只执行 1 次稳定性重复，因此稳定性门禁未通过。
- 删除后 canonical scope/source/event 已归零，但共享 entity 派生数据没有仓库内可验证的 GC 任务；删除一致性仍是阻塞项。
- 结论：两个 SAG 候选均不具备生产晋级条件，`SAG_RAG_MODE` 保持 `disabled`。详见 `doc/analysis/SAG_RAG_QUALITY_RESULT.md`。

### 2026-07-15 多格式 Release 实跑与评测链路加固（历史结果）

已执行：

- `DocFlow-Paired-Bench` Control/Candidate：各 600 个唯一 case、5 次重复，共各 3000 条格式级记录；case hash 一致。
- R-SE00 当前 Control/Treatment：100 case 回归，Treatment Recall@5 `0.9900`，Precision@5 `0.2420`、Context Precision@5 `0.2980`，门禁仍失败。
- Office Comprehension Benchmark：固定 100 case、39 个真实 XLSX 文件，35 个文件成功；4 个文件分别触发 worksheet XML/text budget 或空抽取稳定错误。
- 评测链路专项：XLSX cell/block/text/worksheet XML 四级预算、稳定错误非重试、同文件上传失败复用、rubric 与确定性指标分列、Judge 输出预算和人工复核选择均有回归覆盖。

关键结论：

```text
Paired Candidate macro delta: +0.78pp, bootstrap 95% CI [+0.34pp, +1.26pp]
Paired Candidate ingestion/answer/faithfulness: 0.9920 / 0.9950 / 0.9988
OCB file ingestion: 35/39; semantic answer accuracy: 0.3148; faithfulness: 0.7379
Scope leakage / silent empty parse / partition leakage: 0
Release promotion: blocked
```

最终工程验证：

```text
backend pytest: 1630 passed, 2 skipped
frontend Vitest: 43 passed
frontend production build: passed
10-file / 40-case parser smoke: hard gate passed, 0 failures
compileall: passed
production/evaluation Compose config: passed
production image: rebuilt; docflow-app /health healthy; /models returned 5 models
evaluation image: rebuilt; RapidOCR/OpenCV/PyArrow/benchmark imports passed
npm production audit: 0 vulnerabilities
```

说明：Paired 147 条与 OCB 29 条人工复核记录尚未签字；OmniDocBench、MP-DocVQA、DocPTBench、XFUND、HiTab 需要显式接受各自条款，未绕过许可证门禁。宿主 80 端口由非 DocFlow 的 `municipal-mesh-control-plane` 占用，因此 `docflow-nginx` 未启动；API 直连 8010 及 DocFlow 其他服务均健康。完整 npm audit 仍报告 jsdom 测试链路的间接开发依赖 `undici@7.27.2` 1 个 high，生产依赖审计为 0，本次未越界升级前端测试栈。

### 2026-07-14 HITL Core、R-SE00 与 Docker 最终 HEAD

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest -qq
.venv\Scripts\python.exe -m pytest --collect-only -q
cd frontend
npm test
npm run build
docker compose config --quiet
```

结果：

```text
backend pytest final HEAD: 1581 passed, 2 skipped
frontend vitest: 43 passed
frontend build: passed
HITL risk baseline: 6/6
Docker docflow + dependencies: healthy
```

说明：

- 覆盖 durable Run/Checkpoint/Gate/Grant、原 Run 恢复、一次性副作用、Recovery Gate、异步 API/SSE、旧 schema 迁移、R-SE00 共享策略与 SearXNG 可执行健康探针。
- HITL 与 RAG 新策略仍按安全默认关闭；真实 Provider、Shadow→Canary、性能/备份/密钥轮换演练及 R-SE00 Precision 门禁不在“本地自动化通过”结论内。

### 2026-07-14 R-SE00 线上/离线 RAG 对齐

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_docker_startup_config.py tests\test_reasoning_streaming_api.py tests\test_document_chat_sources.py tests\test_ux_trace_1.py
.venv\Scripts\python.exe -m pytest -qq
cd frontend
npm test
npm run build
docker compose config --quiet
```

结果：

```text
R-SE00 / adjacent runtime tests: 99 passed
backend pytest full (commit snapshot): 1538 passed, 2 skipped
frontend vitest (commit snapshot): 41 passed
frontend build: passed
docker compose config: passed
```

说明：

- 覆盖共享 RetrievalPolicy、service-path、disabled/shadow/enforce、scope 防御过滤、版本化 cache、无正文 Trace、5 次 Top-K 稳定性和 control/treatment Diff。
- 量化召回与稳定性通过；Precision@5 `0.2420` 和 Context Precision@5 `0.2980` 未达到 `0.35/0.40` 门禁，线上默认保持 `disabled`。

### 2026-06-25 Provider Prompt Caching 专项回归

运行命令：
```powershell
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_usage.py tests/test_prompt_cache_config.py tests/test_prompt_cache_trace.py tests/test_prompt_cache_fingerprint.py -q
.venv\Scripts\python.exe -m pytest tests/test_prompt_cache_usage.py tests/test_prompt_cache_config.py tests/test_prompt_cache_trace.py tests/test_prompt_cache_fingerprint.py tests/test_reasoning_streaming.py tests/test_phase2.py -q
.venv\Scripts\python.exe -m pytest tests/test_agent_toolchain_foundation.py tests/test_function_calling.py tests/test_reasoning_streaming.py tests/test_phase2.py tests/test_prompt_cache_usage.py tests/test_prompt_cache_config.py tests/test_prompt_cache_trace.py tests/test_prompt_cache_fingerprint.py -q
.venv\Scripts\python.exe -m pytest -q
```

结果：
```text
prompt cache focused + related regression tests: 18 passed
extended affected regression tests: 92 passed
backend pytest full: 980 passed, 1 skipped
frontend vitest: 41 passed
frontend build: passed
```

说明：
- 覆盖 OpenAI `usage.prompt_tokens_details.cached_tokens`、Anthropic `cache_read_input_tokens` / `cache_creation_input_tokens`、stream usage、CostTracker 兼容、generation trace、hash-only prompt fingerprint、OpenAI/Anthropic opt-in 配置和默认关闭主动注入。
- 本轮未改动前端，但已补跑前端 Vitest 与 build，验证前端单元测试和构建仍通过。

### 2026-06-25 Prompt 模板治理专项回归

运行命令：
```powershell
.venv\Scripts\python.exe -m pytest tests/test_phase2.py tests/test_critic_agent.py tests/test_supervisor_agent.py -q
.venv\Scripts\python.exe -m pytest tests/test_phase2.py tests/test_critic_agent.py tests/test_supervisor_agent.py tests/test_agent_toolchain_foundation.py tests/test_ux_trace_1.py -q
.venv\Scripts\python.exe -m compileall agents tests
.venv\Scripts\python.exe -m pytest -q
cd frontend
npm test -- --run
npm run build
```

结果：
```text
Prompt governance focused tests: 93 passed
Prompt governance / adjacent runtime tests: 150 passed
compileall agents/tests: passed
backend pytest full: 962 passed, 1 skipped
frontend vitest: 41 passed
frontend build: passed
```

说明：
- 覆盖 `PromptRegistry.resolve()/trace()` 元数据、YAML `latest` alias、strict metadata 校验、`PROMPT_REQUIRE_VERSION_BINDING` 生产约束、Critic/Supervisor/Router 运行时 prompt 注入和 route trace。
- 生产环境应固定 `PROMPT_VERSION`，并由发布流水线注入 `DOCFLOW_GIT_SHA` 后再开启 `PROMPT_REQUIRE_VERSION_BINDING=1`。

### 2026-06-23 记忆作用域与召回策略专项回归

运行命令：
```powershell
.venv\Scripts\python.exe -m pytest tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_tool_result_store.py -q
.venv\Scripts\python.exe -m pytest tests/test_api_security.py tests/test_tool_manager.py tests/test_tool_concurrency.py -q
.venv\Scripts\python.exe -m pytest tests/test_reasoning_streaming_api.py tests/test_document_chat_sources.py -q
.venv\Scripts\python.exe -m pytest tests/test_react_executor.py -q
```

结果：
```text
Agent Memory / MemoryManager / tool_result_store: 39 passed
API security / ToolManager / tool concurrency: 25 passed
Reasoning streaming API / document chat sources: 9 passed
ReAct planner / loop / executor: 29 passed
backend pytest full: 954 passed, 1 skipped
frontend vitest: 41 passed
```

说明：
- 覆盖 `agent_memory_search` principal/context 绑定、body 伪造拒绝、scoped cache、`visibility_scope` metadata、同文档授权跨会话召回、无当前文档不注入 document memory、user-scope 默认 1 条预算、tool_result_store 请求级强隔离。
- `MEMORY_SCOPE_POLICY_ENABLED` 默认仍为 `0`，专项测试通过显式开关验证新策略路径。

### 2026-06-23 Headroom 上下文优化与后端全量回归

运行命令：
```powershell
.venv\Scripts\python.exe -m pytest tests/test_context_optimizer.py tests/test_tool_result_store.py tests/test_context_compactor.py tests/test_trim_rag_context.py tests/test_context_memory_enhance.py -q
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m compileall core agents memory mcp tests
```

结果：
```text
Headroom targeted pytest: 55 passed
backend pytest: 907 passed, 1 skipped
compileall: passed
```

说明：
- 本轮覆盖 Headroom 可选适配器、工具输出 prompt-only 压缩、ContextCompactor L2.5、RAG 后置 audit/optimize、历史摘要输入预压缩。
- 全量回归同时确认 `connect_mcp` admin + runtime approval 安全门禁、Skill 扫描测试隔离和桌面模式默认配置入口。

### 2026-06-16 DOCX 生成下载专项回归

运行命令：

```powershell
cd frontend
npm test -- DownloadCard
npm test

cd ..
python -m pytest tests/test_export_engine.py::TestExportEngine::test_export_docx tests/test_export_engine.py::TestExportEngine::test_export_docx_writes_direct_visible_run_formatting tests/test_generated_file_validation.py -q
python -m pytest tests/test_export_engine.py -q -k "not export_pdf"
```

结果：

```text
frontend DownloadCard: 4 passed
frontend vitest: 37 passed
DOCX export targeted pytest: 5 passed
export_engine without PDF dependency case: 12 passed, 1 skipped, 1 deselected
runtime container download probe: downloaded_size=37173, visible_runs=10, missing_direct_format=[]
```

说明：

- 当前机器未安装 `soffice`，未执行 LibreOffice PNG 渲染。
- 当前环境缺少 `reportlab`，完整 `tests/test_export_engine.py` 的 PDF 用例会失败，和 DOCX 修复无关。
- 当前 `npm run build` 被既有 `App.tsx` 未使用变量和 `ConfigPanel.tsx` fallback skill 类型问题阻断，和 DownloadCard 修复无关。

### 2026-06-15 全量基线

运行时间：2026-06-15

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest -q
cd frontend
npm test -- --run
npm run build
```

总体结果：

```text
backend pytest: 1581 passed, 2 skipped
frontend vitest: 43 passed
frontend build: passed
```

统计：

| 结果 | 数量 |
|---|---:|
| 后端通过 | 1581 |
| 后端跳过 | 2 |
| 前端通过 | 43 |
| 错误 | 0 |
| 失败断言 | 0 |
| 本轮后端总数 | 1583 |

### 当前通过范围

当前后端单元测试全部通过，包括：

- Agent memory RAG 存储、检索和上下文格式化
- RAG 量化评测：Recall/Precision/MRR/NDCG、context_recall/context_precision、faithfulness、Hit@1/MRR@5、Top1 context、answer/citation/refusal accuracy、报告聚合、category breakdown 和阈值标定
- R-RAG11 Precision ablation：dynamic router、doc 级去重、metadata 软重排和业务 rerank 保守策略
- RAG 混合检索：knowledge_search/doc_search 的 BM25 + 向量 + RRF，worker/media 入库后刷新 documents BM25
- API 安全边界：生产模式认证、admin 角色、CORS 通配拒绝、请求体大小限制、基础限流
- 业务风险第一轮安全修复：Docker build context 敏感文件排除、文件路径包含判断、ToolManager 严格参数、文件/MCP 审批 owner/tenant 过滤
- Agent 工具链前置底座：ToolManager 注入/刷新、文件工具可见性、审批 replay、上下文压缩恢复、RAG metadata 合同、请求级 web search 开关
- 自动模型路由：策略选择、预算过滤、上下文窗口过滤、function calling 能力过滤、熔断跳过和模型降级 trace
- 文档列表接口、失败阶段/error message 透出、文档上传扩展名校验、`conv_id` 必填和 owner/session scope 过滤
- 文档聊天 sources 输出、agent 失败 fallback 和跨 conversation `doc_id` 访问拒绝
- 文档流式聊天结构化 `doc_search` 预检索、tool context 和 memory metadata 透传
- 文档知识库中媒体抽取证据的索引、过滤、优先级和 chunk owner/session metadata
- PDF/DOCX/PPTX 基础文本抽取
- DOCX worker 解析、切片、chunk 持久化和 ready 状态更新闭环
- 媒体文件持久化和抽取审计记录
- 媒体文件 tenant/conversation scope、未绑定文档媒体的会话隔离和多模态抽取接口 scope 校验
- 多模态输入归一化
- 多模态抽取服务及 OpenAI/Qwen/PaddleOCR adapter 行为
- `/multimodal/extract` API 行为
- ReAct planner 和 executor
- Hook/Permission 对齐：主 ReAct hook、文件权限 hook、默认 hook、ToolSpec 和 orchestrator hook 注入
- 上下文压缩升级：工具结果持久化/读回、原子 span 裁剪、transcript、reactive retry、`compact` 控制工具
- Reasoning Streaming：provider 原生 reasoning 解析、ReAct 安全 answer delta、ContextCompactor 剥离和 trace 截断边界
- Skill Loading：本地 registry、L1/L2 加载、`load_skill` 规划屏障、metadata-driven 文档工具注册、`/skills` registry 过滤
- MCP tool manager 缓存与 rerank 逻辑
- 文档工具缓存按 user/tenant/conversation/doc scope 隔离
- MCP 动态服务接入：stdio client、registry-only 连接、scope 隔离、审批 replay、Agent 动态刷新、Streamable HTTP transport header、运行门禁
- Subagent 上下文隔离：只读工具白名单、递归防护、AgentTool isolated、DAG isolated、父级只读缓存和结构化失败码
- 前端模型选择组件/API 测试，包含 `auto_policy` 请求透传
- 多格式结构化解析：XLSX 公式/显示值/隐藏内容、cell/block/text/worksheet XML 预算、扫描 PDF 低文本页、稳定错误码、source locator
- `multidoc-eval-v1`：Schema、旧 case 兼容、确定性哈希、source_group 分区防泄漏
- 公开集治理：显式许可证接受、SHA-256、确定性采样和安全解压
- 评测指标：N/A 分母、rubric 语义答案与确定性答案分列、Recall/Hit/MRR/NDCG、答案/引用/拒答、配对 Bootstrap 与硬门禁
- 知识自更新：Experience/Outcome/Candidate/Validation/Wiki revision、tenant search、Document/Wiki paired eval 和 rollback

## 2026-07-14 多格式评测验证

- 最终专项：`31 passed`；受影响文档库/多模态/媒体/流式回归：`65 passed`。
- 当日工程快照生成完整 `DocFlow-Paired-Bench`：30 包、150 文件、120 问题、600 case；该快照 manifest SHA-256 为 `b6dcfa1583ddf64608f577334cd3c3a14159473c2874af82266eed5b81c380b8`。2026-07-15 资源预算与 Schema 修订后的最终 SHA-256 为 `b3d58543c46861ed83c1b0b1a3e9db2b37039b6196ed319714b4249cae3b04b5`。
- 10 文件 CI smoke：XLSX/OCR flags 开启、Fake OCR、五种格式 parser gate 全部通过。
- `docker compose -f docker-compose.evaluation.yml --profile evaluation config --quiet` 通过。
- 完整后端回归：`1602 passed, 2 skipped`，耗时 59.27 秒。
- Docker evaluation profile：独立 `docflow-evaluation` project、共享 `docflow-evaluation:latest` 镜像、Compose 静态校验及隔离 API `/health` 验证通过；这是 2026-07-14 的工程验证，完整 Runner 已于 2026-07-15 执行，结果见上方 Release 记录。

## 已解决环境问题

2026-06-08 已通过 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` 恢复以下解析依赖：

```text
pypdf
python-docx
python-pptx
lxml
```

`python -m pip show python-docx lxml pypdf python-pptx` 已确认依赖存在。`bugfix_records/BUGFIX_LOG.md` 中记录的 DOCX 上传失败问题已验证为环境依赖缺失导致的 parser 阶段失败。

## 后续维护规则

- 新增测试文件时，同步更新本文档的“测试脚本清单”。
- 每次修复关键 bug 后，至少运行相关测试文件，并在“最近一次运行结果”中更新结果。
- 如果完整测试不能通过，需要写明失败用例、失败原因、影响范围和下一步处理方案。
- 前端如果引入 Vitest、Playwright test 或 Testing Library，应新增前端测试目录说明和运行命令。
