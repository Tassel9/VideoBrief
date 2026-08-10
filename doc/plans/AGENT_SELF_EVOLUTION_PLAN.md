# DocFlow RAG → Agent Knowledge Engine 自进化实施计划

> 2026-07-28 存储继承：生产关系状态以及本轮 Experience/Candidate/Validation/Wiki/Eval Store 使用 MySQL 8.4；显式临时 SQLite 仅用于 hermetic 单测和本地 demo。SAG/MySQL 实施路径见 `SAG_MYSQL_RAG_MIGRATION_PLAN.md`。

> 状态：R-SE00 已实施但生产门禁未通过；R-SE01~04 + R-SE06 candidate-only 最小垂直切片已完成
> 文档类型：实施计划
> 对应需求：`../requirements/AGENT_SELF_EVOLUTION_REQUIREMENT.md`
> 适用范围：RAG、Agent Memory、Knowledge、Evaluation、Human-in-the-loop
> 最后更新：2026-07-28
> 当前轮次：完成 Git diff Experience → Candidate → Checker → STAGED Wiki → Paired Eval/Rollback；未开启在线注入

## 1. 实施结论

本升级不以“再增加一种问答功能”为目标，而是把 DocFlow 逐步升级为经验驱动、证据约束、可审计、可回滚的 Agent Knowledge Engine。

2026-07-28 实施状态：R-SE00/SAG 生产发布门禁仍失败，但实习项目不要求上线，因此已在不扩大在线上下文的前提下交付 candidate-only 垂直切片。`knowledge_evolution/` 现提供幂等 Experience Ledger、证据优先 Outcome、Git diff Extractor、versioned Candidate、八项 Wiki Checker、STAGED Wiki/source refs、独立 Wiki 词法检索、成对离线 Eval 与服务层自动回滚；FastAPI、runtime capability、Compose 和 demo Runner 已接入。自动 ACTIVE、在线 Memory/Wiki 注入与 HITL knowledge promotion 仍关闭。验证为专项 `11 passed`、后端全量 `1847 passed, 1 skipped, 9 subtests passed`、示例闭环 `keep_staged`。

实施顺序必须固定为：

```text
Phase 0/1 线上评测与检索链路对齐
  → Phase 2 经验事件与结果反馈
  → Phase 3 Candidate 与 Consolidator
  → Phase 4 验证、晋升和 Agent Memory 生命周期
  → Phase 5 Living Wiki 与原子 Claim
  → Phase 6 轻量 Claim Graph 与多源检索
  → Phase 7 自进化评测、Shadow、Canary、回滚
  → Phase 8 可选 Skill/Policy 演化和全量 GraphRAG
```

硬约束：

- Phase 0/1 未通过发布门禁前，Memory/Wiki/Graph 只能离线或 Shadow，不得扩大在线上下文注入；
- Phase 4-6 可以实现并在隔离环境验证 STAGED/ACTIVE、Canary、回滚和检索机制，但学习产物在 Phase 7 的迁移、稳定性、污染、遗忘与运维门禁全部通过前只能运行于离线/Shadow，不得进入真实在线 `canary/enforce`；R-SE00 通过是必要条件，不是完整发布许可；
- 正常业务更新中，原始文档、工具结果和运行轨迹保持 append-only 或可追踪引用，不被概括文本覆盖；依法执行的删除、匿名化和保留期清理按 R-SE13 传播；
- 所有 LLM 提取结果先进入 Candidate，不直接进入 Active Memory/Knowledge；
- Graph 不替代 Wiki，Wiki 不替代原始证据，Chroma 不作为 Claim 状态与版本的唯一事实源；
- 第一版部署态使用 MySQL；显式 SQLite 只用于 hermetic 测试/demo。STAGED Wiki 当前使用关系表和独立词法检索，Markdown/Chroma 投影与 Neo4j 都不是本轮开工条件；
- 每个可改变在线行为的阶段都必须具备 Feature Flag、Shadow 对比、回滚路径和作用域隔离测试；开关存在依赖图，配置加载时必须拒绝不合法的静态组合，不能把“独立开关”实现成可任意绕过前置门禁。运行中依赖故障才允许按预定义路径降级并告警。

## 2. 当前代码基线与差距

以下是本计划的实现起点，不把已有文档设想写成已落地能力。

| 领域 | 当前代码事实 | 本计划增量 |
|---|---|---|
| 在线文档检索 | `mcp/document_skills.py` 的 `doc_search` 执行 BM25 + Vector + RRF，候选扩召约为 `top_k * 3` | 复用离线路由、metadata/business rerank、doc 去重，形成共享策略组件 |
| 离线 RAG 评测 | `scripts/run_rag_quant_eval.py` 独立执行 `route_rag_query()`、约 `top_k * 4` 扩召、metadata/business rerank 和 doc 去重 | 增加 service-path runner，线上/离线调用同一策略，报告策略和索引版本 |
| Tool rerank | `mcp/tool_manager.py::call()` 支持 `rerank_top_k`，默认 `0`；普通 ReAct 调用未传入该参数 | 明确 document rerank 的唯一所属层，避免“线上未启用”或双重 rerank |
| 量化指标 | 100 case 报告 `Recall@5=0.9900`，但 `Precision@5=0.2420`、`Context Precision@5=0.2980`、`Refusal Accuracy=0.6250` | 优先改善 Precision、拒答、时效/冲突与真实线上链路可信度 |
| Faithfulness | `evaluation/rag_quant_metrics.py` 为确定性、词法型离线检查 | 与真实 LLM 回答的 Judge/人工抽检分开报告 |
| Reflection | `memory/agent_memory.py` 已定义 `ReflectionExtractor` | 接入异步 Candidate 提取，不直接调用 `add_record()` 生效 |
| 会话归档 | `memory/conversation_memory.py` 使用独立 prompt 提取 findings/risks/decisions 后直接写 Agent Memory | 先产 ExperienceEvent/Candidate，再验证、晋升和发布 |
| Memory 去重 | 语义相似查询只按 `user_id`；命中后新正文覆盖旧正文，同时部分旧来源字段被保留 | 按 tenant/user/scope/type/document 限定，正文与 provenance 作为版本原子更新 |
| Memory 作用域 | `AgentMemoryStore.search_by_policy()` 未把 `tenant_id` 传给底层 `search()`；`project` scope 尚无可信 `project_id`/成员授权字段 | 在存储查询层补齐 tenant 硬过滤；项目身份与成员过滤完成前关闭 project-scope 在线注入 |
| Memory 治理 | 已有 `verified_level`、source priority、TTL、作用域、废弃标记 | 增加 Candidate、Artifact Version、utility feedback、验证报告和回滚 |
| Conflict 门禁 | 当前 detector 在 chunk 不足、LLM 不可用、超时、异常或解析失败时可能统一返回空列表 | 增加 `clear/conflict/indeterminate/error` 适配层；晋升路径对不确定/错误结果 fail-closed |
| Route Trace | `core/route_trace.py` 已存在结构化模型，但当前请求链路主要写 `Request.route_trace` 字典 | 收敛 schema 和序列化入口，复用一份权威 Trace，不再新增平行真相源 |
| Knowledge | 文档 chunk、KV 事实、权威性/时效性、冲突检测 | 新增 Claim、Wiki、Revision、Evidence Link 和轻量关系图 |
| Entity | `core/entity_extractor.py` 已有规则/LLM 实体候选 | 增加实体规范化、Claim 绑定、关系验证和图查询 |
| HITL | 已有相邻需求/计划文档，但自进化审批闭环不能视为已落地 | 按实际实现状态接入 Candidate 审批；依赖未满足时保持 candidate-only |

## 3. 目标分层与权威边界

| 层 | 权威存储 | 是否允许覆盖 | 在线用途 |
|---|---|---|---|
| Raw Evidence | 现有文档、工具结果、运行/会话引用 | 不覆盖，按原系统保留/删除策略管理 | 事实回溯与验证 |
| Experience Ledger | MySQL append-only 事件表；SQLite 仅测试/demo | 不原地改写；更正用新事件 | 结果归因、候选触发 |
| Candidate Store | MySQL 状态与验证表；SQLite 仅测试/demo | 版本化修改 | Shadow、审核、晋升 |
| Agent Memory Artifact | MySQL 元数据 + Chroma 派生索引 | 新版本替代旧版本 | Procedure/Mistake/Risk 召回 |
| Claim Store | MySQL Claim + Evidence + Valid Time | append revision / supersede | 原子事实和冲突判断 |
| Living Wiki | MySQL revision；Markdown 投影待实现 | 新建 revision | 人类可读、稳定知识视图 |
| Claim Graph | MySQL Entity/Relation/Claim Link 起步 | 版本化边 | 多跳、时间、冲突检索 |
| Skill/Policy Registry | 文件/MySQL + Git/version | 只追加版本并显式发布 | P2 可执行资产治理 |
| Vector Index | Chroma | 可重建 | Memory/Wiki/Claim 语义候选召回 |

原则：MySQL 中的事件、状态、证据关系和 revision 是部署态权威事实；显式 SQLite 只用于 hermetic 测试/demo，Markdown 和 Chroma 都是可重建投影。人工编辑 Wiki 时也必须形成 revision，不能绕开审计直接改写生产投影。Append-only 只描述正常业务更新方式，不得阻止 GDPR 软删除、硬删除或匿名化；删除传播必须覆盖权威 Store 和所有投影。

## 4. 计划中的核心对象

### 4.1 RetrievalPolicy 与 RetrievalTrace

共享 RetrievalPolicy 只定义会影响排序的可版本化输入：

- `policy_version`、route rules、candidate multiplier、source budgets；
- scope/media/document filter contract、metadata boosts、rerank strategy 和 final budget。

RetrievalTrace/Run Metadata 另行记录：

- `evaluation_path`、`index_version`、`embedding_config`、代码版本和随机种子；
- route intent、retrieval mode、candidate multiplier、source budgets；
- 实际 scope/media/document filters、metadata boosts、rerank strategy；
- recall candidates、filtered candidates、dedup candidates、reranked candidates、final context；
- 每阶段 score、rank、drop reason、latency、cache hit；
- 最终引用与回答所用 evidence refs。

RetrievalTrace 不能复制无限长正文，只保存稳定 ID、摘要、hash 和现有存储引用。实施时必须把现有 `Request.route_trace` 与 `core/route_trace.py` 收敛到同一 schema/序列化路径；后者不能作为第二套旁路状态存在，也不能再新建第三套 Trace。越权候选只允许进入不含正文和标识符的聚合安全计数。

### 4.2 ExperienceEvent

事件必须 append-only、幂等，并覆盖：

- request/run/task 开始、完成、失败、中断、恢复；
- Tool 结果与可验证状态；
- Critic revision、best-of 选择、回退；
- 用户明确纠正、HITL approve/reject/modify；
- 知识冲突、过期和替代；
- Memory/Wiki/Graph 的 retrieved/injected/referenced/outcome-associated 反馈。

不得保存隐藏 Chain-of-Thought。需要归因时保存公开 trace、工具调用、结果摘要、评分和引用。

### 4.3 EvolutionCandidate 与 ArtifactRevision

Candidate 与 Active Artifact 分开：

```text
Event → Candidate → Validation → Approval → Promotion → Active Artifact
```

正文修改、作用域修改、证据变化、verified level 变化都必须产生 revision。禁止只改 Chroma document 而不改 revision/provenance。

Candidate 使用 `OBSERVED/CANDIDATE/VALIDATING/APPROVED/REJECTED/QUARANTINED/PROMOTED`；Candidate 的 `PROMOTED` 表示已生成不可变的 `STAGED` Artifact Revision，发布对象再使用 `STAGED/ACTIVE/SUPERSEDED/DEPRECATED/ROLLED_BACK/EXPIRED`。`REJECTED` 是终态，`QUARANTINED` 必须形成新 Candidate revision 才能重新验证。现有记录只标记为 migration-only `LEGACY`，不得自动映射为 governed `ACTIVE`。

### 4.4 Claim、Wiki、Graph

Claim 是可验证的最小知识单元，至少包括：

- `subject/predicate/object` 或结构化 value；
- `qualifiers`、`valid_from/valid_to`、scope、confidence、assertion status；通用 release status 由 Artifact Revision Store 提供；
- supporting/contradicting evidence；
- `supersedes_id`、revision、owner、review state。

Wiki 页面只组织 Active Claim 和明确标注的待确认问题。Graph 的生产边必须绑定 Claim 或原始 Evidence，不允许只有 LLM 推断文本的孤立 Active 边。

## 5. Phase 0：冻结基线与实施契约

**对应需求**：R-SE00、R-SE11、R-SE12、R-SE13
**目标**：在改线上排序前，冻结可比较、可重放的真实基线。

### 5.1 工作项

1. 冻结以下版本信息：
   - `evaluation/retrieval_eval_cases.json` 内容 hash；
   - Chroma/BM25 评测索引版本；
   - embedding、chunking、top_k、候选倍数和缓存配置；
   - 代码 commit、策略版本、随机种子、LLM/Judge 配置。
2. 生成两类基线：
   - `algorithm-path`：保留现有离线 variant，作为历史可比报告；
   - `service-path`：通过 `DocumentSkillService.search_handler()` 或等价公开服务边界执行。
3. 明确指标分层：
   - deterministic retrieval/answer proxy；
   - real generation + LLM Judge；
   - 人工抽检；
   - latency/cost/stability。
4. 在任何实验前冻结门禁阈值和允许回退量，不根据实验结果反向调整及格线。
5. 建立 case 级 Diff 报告：route、候选、过滤、rerank、final context、answer、citation、refusal。

### 5.2 预计文档/代码落点

| 路径 | 计划动作 |
|---|---|
| `scripts/run_rag_quant_eval.py` | 增加 execution path / policy version，而不是继续复制新的排序分支 |
| `scripts/compare_rag_quant_reports.py` | 增加路径、策略、稳定性和 drift 对比 |
| `evaluation/rag_quant_metrics.py` | 保持 deterministic 身份；报告中明确 `metric_kind` |
| `evaluation/retrieval_eval_cases.json` | 冻结版本，不把经验构建集混入 held-out |
| `reports/` | 输出带版本信息的 baseline/service-path/shadow 报告 |

### 5.3 测试与门禁

- 同一快照重复运行结果可复现；
- 报告缺少 policy/index/code version 时直接失败；
- deterministic faithfulness 与 LLM Judge 不得写入同一无类型字段；
- service-path 能覆盖真实权限上下文、document/media 白名单和空会话边界；
- Phase 0 只冻结事实，不修改线上默认排序。

## 6. Phase 1：统一线上与离线 RAG 链路

**对应需求**：R-SE00、R-SE08、R-SE11、R-SE12、R-SE13
**目标**：把 route、候选扩召、scope filter、dedup、metadata/business rerank 变成共享生产组件，并先 Shadow。

### 6.1 共享策略组件

建议新增 `mcp/rag_retrieval_policy.py`（最终名称以实现审计为准），从离线脚本迁移纯函数：

- `route_rag_query()` 的策略调用；
- candidate K 计算；
- metadata filter/boost；
- query overlap/business rerank；
- doc 级去重与每文档上限；
- final Top-K 裁剪；
- 逐阶段 trace。

`mcp/document_skills.py::_hybrid_search()` 与 `scripts/run_rag_quant_eval.py` 的 **selected treatment/service-path** 必须调用该共享组件。历史 algorithm-path variants 可以为复现旧报告而冻结保留，但必须标记 `historical_only`，不得被描述为生产候选实现；评测脚本不得继续新增一套与线上分叉的“生产算法”。

### 6.2 安全排序顺序

固定顺序：

```text
Query Route
  → Authorized Vector/BM25 Candidate Recall（存储查询下推硬约束）
  → Tenant/User/Conversation/Project/Document/Media Defensive Hard Filter
  → Canonical Dedup
  → Authority/Freshness/Metadata Soft Rank
  → Optional Business/Cross-Encoder Rerank
  → Per-source/Per-document Budget
  → Final Context
```

tenant/user/project/document/media 等授权过滤必须尽可能下推到 Chroma/MySQL/BM25 候选查询；候选返回后立即执行防御性复核。安全过滤必须先于任何 rerank，rerank 不能重新引入已过滤记录；越权候选不得进入 LLM、用户可见 Trace 或正文日志。

### 6.3 ToolManager 边界

文档检索的业务 rerank 由共享 RAG policy 负责。`ToolManager.call(..., rerank_top_k=...)` 保留为通用工具能力，但不得在 `doc_search` 已完成 policy rerank 后无标记地再次重排。若确需双层排序，trace 必须区分 `document_policy_rerank` 和 `generic_tool_rerank`，缓存 key 必须包含两者配置。

### 6.4 Shadow 与回滚

- 默认保留现有 BM25 + Vector + RRF 作为 control；
- 新策略并行计算但不影响回答，记录 control/treatment Diff；
- 按 tenant allowlist 进入 Canary；只有可信 `project_id`、成员授权和项目级过滤全部落地后，才允许使用 project allowlist；
- 任一 Precision、Refusal、scope、latency 门禁失败，自动停止扩流；
- Feature Flag 关闭后完全回到 control，缓存与索引不得残留 treatment 排名。

### 6.5 测试

建议新增：

- `tests/test_rag_online_alignment.py`：offline/service-path Top-K 对齐；
- `tests/test_rag_retrieval_policy.py`：route、候选倍数、dedup、metadata rank；
- 扩展 `tests/test_document_knowledge_base.py`：真实 `doc_search` 共享 policy；
- 扩展 `tests/test_memory_isolation.py` 或专门 scope 测试：rerank 前后零越权；
- 增加“同一 `user_id`、不同 `tenant_id`”隔离用例，避免只靠不同用户样本掩盖 tenant 过滤缺口；
- 缓存测试：policy version、scope、index version 变化时不误命中；
- 重复 5 次稳定性和索引重建 drift 测试。

对齐测试必须固定服务端 Principal/Context、索引和缓存状态。确定性 treatment 要求 Top-K 完全一致；上下文不同的 case 单列为不可比，不计入一致率。概率型 reranker 只能进入独立稳定性报告，不能降低确定性路径一致性门禁。

### 6.6 完成门禁

- selected treatment 与 service-path 使用同一 policy 实现；历史 algorithm-path 只承担旧报告复现，并在报告中显式标记不可代表线上；
- 线上 trace 可解释每个结果进入/退出 Top-K 的原因；
- 100 case、scope isolation、media whitelist、conflict/freshness case 全部通过批准阈值；
- 新策略 Shadow 报告经 review 后才允许进入 Phase 2 的在线事件归因；
- 仍不得开启 Candidate 自动晋升。

## 7. Phase 2：Experience Ledger 与 Outcome Feedback

**对应需求**：R-SE01、R-SE02、R-SE10、R-SE12、R-SE13
**目标**：记录发生过什么和结果如何，不把 Agent 自报成功当真。

### 7.1 存储与队列

建议新增：

- `knowledge_evolution/store.py`：ExperienceEvent、Candidate、Validation、Wiki Revision 与 Eval 的 MySQL repository；显式 SQLite 仅测试/demo；
- 按仓库现有 `init_schema()/CREATE TABLE IF NOT EXISTS/_ensure_column` 风格增加幂等 schema 初始化；如果实施前仓库已引入正式 migration framework，则使用统一框架，不能并存两套迁移真相源；
- 扩展 `memory/archive_queue.py` 或新增专用 evolution queue job type；
- 每个生产者生成稳定 `event_id/idempotency_key`，由 tenant + run/task + producer + event type + stable source sequence/hash 构成；时间戳和重试次数不得参与幂等身份；
- Experience Ledger/Outbox 对 tenant + `event_id/idempotency_key` 建立存储层唯一约束并采用原子 insert-on-conflict；应用层查重不能替代数据库约束；
- 与业务状态同事务产生的事件写入 MySQL outbox；异步消费者负责重试、退避、死信和告警。只有日志而没有持久重放来源不算可靠采集。
- 不与业务状态同事务的观测事件通过有界、持久队列或本地 spool 异步写入；入队失败不阻断正常回答，但必须标记该 Run 的 evolution trace `incomplete`、告警并禁止其派生 Candidate，不能用不完整轨迹学习。
- Store 同时维护 provenance 反向索引、retention/tombstone 状态和删除传播任务；软删除先停止读取与继续派生，硬删除/匿名化再清理主体内容和所有投影，append-only 不能阻止合规删除。

### 7.2 事件接入点

| 接入点 | 唯一生产责任 | 事件 |
|---|---|---|
| `agents/base.py` | Run 生命周期 owner | run start/end、recovery、abort；不重复生产 ToolManager 已拥有的 tool result |
| `agents/orchestrator.py` | 编排/评审 owner | route、critic、revision、best-of、fallback |
| `mcp/tool_manager.py` | Tool 生命周期 owner | tool call/result verification、latency、structured error |
| `mcp/conflict_detector.py` | 冲突发现 owner | conflict detected；resolved/deferred 由实际处置服务生产 |
| `memory/conversation_memory.py` | 会话归档 owner | archive considered/skipped/extracted，不再直接代表知识正确 |
| API/反馈服务 | 用户反馈 owner | 显式纠错、评分、差评、重新提问；只有携带已鉴权的 prior response/run ref 时才建立关联，文本相似不能伪造关联 |
| `agents/hitl/` | 人工决策 owner | approve/reject/modify/timeout、恢复与 feedback；当前只产出 immutable HITL feedback，不在共享 Evolution Store 缺失时伪造 Candidate/Promotion 事件 |
| evaluation runner | 评测 owner | expected vs actual、pass/fail、regression |

同一事实只能有一个 owner；其他模块通过 event ref 关联，避免 BaseAgent、ToolManager 和 API 对同一工具结果重复计数。

### 7.3 Outcome Resolver

证据优先级：

```text
human_verified / deterministic_test
  > tool_verified
  > evidence_bound
  > critic_judgement
  > agent_self_report
```

该顺序只是默认可信参考，必须先按类型判断证据的证明范围：人工反馈可直接确认本人偏好或审批决定，但不能覆盖外部事实；确定性测试只证明其断言。Outcome confidence 与 knowledge confidence 分开保存。开放问答没有外部证据时允许 `unknown`。用户重新提问、复制答案或继续对话不能自动推断为成功；隐式信号只能作为低置信候选触发条件。

Resolver 输出 run/task/step/tool/artifact 级 `outcome_association` 与失败点；关联只表示共现或证明范围内的贡献。没有 replay、配对 A/B 或多次独立结果时不得标记为因果收益，也不得把整个成功 Run 中的每一步都记为正向经验。

### 7.4 测试与门禁

- 重试不会产生重复事件；
- 事件可由 `trace_id/run_id/task_id` 反查原 trace；
- Agent 自报 success 无外部证据时不能得到高置信 success；
- Action 审批与知识正确性分离；人工确认本人偏好不提升外部事实置信度，确定性测试也不能证明断言范围外的知识；
- 没有合格外部结果证据的开放问答保持 `unknown`，不能由继续对话、复制或相似措辞推断成功；
- tenant/user/sensitivity 在所有派生事件中不丢失；`project_id` 只有来自可信 Principal/Context 且通过成员授权时才保留，缺失时不得填默认项目；
- 日志和事件不保存 Secret、隐藏推理或无必要的全文。
- GDPR 软删除会立即停止事件派生与检索，硬删除/匿名化能沿 event provenance 清理派生 Candidate/Artifact 和投影，同时保留不含个人内容的最小删除审计。

## 8. Phase 3：Reflection 接线、Candidate 与 Knowledge Consolidator

**对应需求**：R-SE03、R-SE04、R-SE12、R-SE13
**目标**：从已记录的成功/失败中提取候选，但仍不进入在线知识。

### 8.1 ReflectionExtractor 接线

- 复用 `memory/agent_memory.py::ReflectionExtractor` 的能力，但输出 schema 升级为版本化 Candidate；
- `memory/conversation_memory.py::archive_session_to_agent_memory()` 逐步从“独立 prompt → 直接 add_record”迁移为“事件 → extractor → candidate”；
- 保留旧归档 control 作为行为基线；Shadow 只把新 Extractor 输出写入 Candidate Store 或隔离投影，禁止把 treatment 候选 dual-write 到当前可自动注入的 Agent Memory collection；
- extractor 只处理满足价值触发条件的轨迹，避免每轮无差别反思；
- 触发器按 R-SE03 配置化覆盖：外部验证完成、人工 modify/reject/纠错、重复失败/死循环/异常成本、显著 Critic revision、知识冲突/过期和可复用步骤；每次触发记录 reason code，普通无信号对话不抽取；
- prompt、model、schema、policy version 全部进入 Candidate metadata。

### 8.2 Consolidator

建议新增 `memory/knowledge_consolidator.py`，职责限定为：

1. 在相同 tenant/user/scope/type/document policy 内聚类；
2. 对比成功和失败轨迹，提取 procedure、mistake、risk、claim；
3. 绑定原始事件和 evidence refs；
4. 计算 support/contradiction/independent source；
5. 通过显式 Claim/Memory adapter 复用现有 conflict detector 和 freshness/authority 规则；当前 detector 面向检索 chunk，不能把 Candidate 对象直接塞入后就宣称完成验证；
6. 生成 Candidate/Revision，不直接发布。

### 8.3 修复 Memory 去重与来源漂移

- 语义查询过滤从只有 `user_id` 收紧为 tenant + user + visibility scope + memory/candidate type；
- 精确 `canonical_key` 使用完整规范化内容 hash + schema version + tenant/user/scope/type/document policy；当前 `content[:100]` 前缀不能继续作为精确身份；
- Candidate Store 对规范化身份建立数据库唯一约束/原子 upsert，merge 与 revision 更新使用 CAS；禁止依赖“先 query 再 insert”的竞态路径；
- document 级记录必须匹配 doc_id，除非显式执行跨文档 consolidation；
- 相似不等于相同：内容结论、有效时间或适用范围不同则建立 conflict/supersedes，不直接 merge；
- merge 时正文 revision、evidence、sources、verified level、scope 原子更新；
- 旧来源与新正文不匹配时拒绝 merge 并进入 `QUARANTINED`。
- `search_by_policy()` 必须把服务端 Principal 的 `tenant_id` 传到底层语义查询；项目身份与成员过滤完成前，不实现或启用 project-scope consolidation/injection。

### 8.4 测试与门禁

- `ReflectionExtractor` 不再能绕过 Candidate Store 直接 Active；
- 同用户不同 document/scope/type 不会误合并；
- 前 100 字相同但完整正文不同的候选不会发生精确去重碰撞；
- 两个并发 worker 写入同一 canonical identity 时只产生一个 Candidate，冲突方重新读取并按 revision 合并；
- 同一文档多 chunk、同一 Run 多摘要或同一上游转载只计一个 source-family，独立来源计数不可被重复事件放大；
- 新正文与旧 provenance 不一致时进入 `QUARANTINED`，不产生来源漂移；
- 成功/失败都可生成不同标签候选；
- Prompt Injection 文本不能成为 policy/skill candidate；
- Candidate 抽取失败不影响聊天；
- Phase 3 结束时运行模式仍为 `shadow` 或 `candidate_only`。

## 9. Phase 4：验证、晋升、Agent Memory 生命周期与 HITL

**对应需求**：R-SE04、R-SE05、R-SE10、R-SE12、R-SE13
**目标**：让经验经过证据、回放、审批后受控生效，并能降权、废弃和回滚。

### 9.1 Validation Pipeline

建议按固定顺序执行：

```text
Schema
  → Scope & Authorization
  → Secret/PII/Prompt-Injection
  → Evidence Integrity
  → Dedup/Conflict/Freshness
  → Replay
  → Regression/Cost/Stability
  → HITL when required
```

每个 Validator 返回机器可读 reason code 和 report ref。Conflict Validator 使用 `clear/conflict/indeterminate/error`，不得把现有 detector 因 chunk 不足、超时、依赖不可用、异常或解析失败产生的空列表解释为 `clear`。高影响 Candidate 对 `indeterminate/error` fail-closed，低风险 Candidate 也只能留在 `QUARANTINED/CANDIDATE`。失败保留 Candidate，不静默丢弃。

Scope & Authorization Validator 不只校验 Candidate/Artifact 元数据，还要按目标 Principal/成员范围验证每个 evidence ref 的读取权与再分发权。user → project 等升域只能引用目标范围可见的证据或经授权的脱敏证据；证据 ACL 撤销、删除或降级会触发依赖 Artifact 重验，剩余证据不足时先停用在线召回再进入治理流程。

Validation Report 必须绑定 Candidate revision/content hash、evidence set hash、scope、目标 Artifact 类型和 policy version。正文、证据、作用域、敏感级别或目标类型任一变化都生成新 revision，并使旧验证结果、审批和发布资格失效。

### 9.2 Promotion 与版本

- Candidate `APPROVED/PROMOTED` 与 Artifact `STAGED/ACTIVE` 分离，支持计划发布和 Canary；
- 新版本 Active 时旧版本进入 `SUPERSEDED`，但历史记录仍可查；
- 被人工纠错的高风险 Artifact 立即停止在线召回；
- 回滚追加新的 release/audit 记录，将上一份不可变 revision 重新指向 Active；不得原地改写历史正文，并使 Chroma 投影同步失效/重建；
- 激活、停用、过期、废弃和回滚都推进 artifact/knowledge index version；缓存 key 必须包含该版本并主动失效受影响项，不能让 MySQL 已停用的版本从旧缓存继续进入上下文；
- 同一授权主体内扩大 visibility scope 必须显式审批；可信 `project_id` 和成员过滤未落地前禁止 project-scope 发布；
- 禁止把 Artifact 直接跨 tenant 或跨 user 晋升/复用。user → project 等会扩大可见人群的发布必须生成新的项目归属 Candidate，由数据所有者授权、按需脱敏、重建 provenance，并经项目审批；跨 tenant 共享还必须满足单独的数据治理与目标租户重新入库流程。
- `global_template` 不是 MVP 自进化发布目标；在全局知识 Schema、数据治理和专门审批门禁另行落地前，配置加载和 Promotion Service 都必须拒绝该目标 scope。

本阶段的 `ACTIVE` 和 Canary 首先用于隔离集成环境验证发布机制。真实线上 Artifact 在 Phase 7 最终门禁完成前仍受运行模式强制保持在 `shadow/candidate_only`；测试代码不得通过直接写状态绕过该约束。

### 9.3 Retrieval Feedback 与 Utility

记录四种不同信号：

- `retrieved`：进入候选集；
- `injected`：进入最终上下文；
- `referenced`：回答/计划通过 artifact/claim ID、引用或可验证 trace 显式使用；不得只依据模型自报“我使用了这条经验”；
- `outcome_associated`：使用后的任务结果相关联。

这些是相关性信号，不自动等于因果收益。真正升权需依赖 replay、A/B 或多次独立 outcome。错误经验导致失败时增加 contradiction/negative utility；达到停用门禁后将 Artifact 置为 `DEPRECATED` 或 `ROLLED_BACK`，如需修订则另建 `QUARANTINED` Candidate，不能混用两套状态机。

Utility 由 append-only feedback events 按 artifact version 和 utility policy version 聚合，报告正/负样本、独立 outcome 数、时间窗口和不确定性；聚合表/Chroma boost 是可重建投影，不能回写并改变不可变 Artifact 正文、证据或原验证报告。无反馈、只命中或“未失败”均不得记为正收益。

### 9.4 HITL 依赖处理

- Candidate/Artifact 审批必须依赖 `HUMAN_IN_THE_LOOP_PLAN.md` 的持久化 Gate/Decision/恢复链路，或经单独评审的等价持久化治理 Store；现有内存型 Tool Approval 不能直接充当知识发布审批；
- 当前 `knowledge_evolution/store.py` 是 Experience/Candidate/Validation/STAGED Wiki 的唯一权威状态；HITL 的 `human_feedback_events` 后续映射为 ExperienceEvent，Knowledge Promotion Gate 必须扩展并复用同一领域 Store，不另建可独立发布知识的状态机；
- `HUMAN_IN_THE_LOOP_PLAN.md` 计划中的 `memory/knowledge_promotion.py` 只能实现为上述 Promotion Service 的编排/适配入口，读写 `knowledge_evolution/store.py`，不得另存 Candidate、Artifact 或独立 release 状态；
- Claim/Wiki/Graph/Agent Memory/Skill 类型专用 Store 只保存不可变内容与领域关系，并以 `artifact_id + artifact_version` 关联通用 Artifact Revision；它们不能拥有另一套独立 `ACTIVE` 状态或绕过 Promotion Service 发布；
- Action approve/reject 与 Knowledge verification 使用不同 `verification_subject`；Action 获准执行不能自动给 Candidate 增加知识正确性证据；
- Durable HITL Core 已落地，但 Knowledge Gate 与共享 Evolution Store/Validation/Promotion 尚未落地；本阶段只允许采集 feedback 和修订当前 Run，不开放可发布的 candidate-only 管理脚本/API，也不得把 action approval 解释为知识已审核；
- 审批动作至少支持 approve/reject/modify/promote_scope/deprecate/rollback；
- 审批页面或 CLI 必须显示证据、冲突、scope、验证报告、收益与回滚目标；
- Skill/Policy、全局知识、跨作用域晋升始终要求 HITL。
- 所有管理动作必须从服务端 Principal 取得 tenant/user/role，并使用 Candidate/Artifact version 做乐观锁；客户端提交的 owner/scope 不得覆盖授权边界。

### 9.5 测试与门禁

- 非 Active、过期、回滚、废弃记录无法在线注入；
- 验证阈值来自配置与 policy version，不写死在 prompt；
- 回放不会执行未经授权的外部副作用；
- Chroma 重建失败不破坏 MySQL 权威状态；
- rollback 后旧错误版本不再命中；
- evidence ACL 撤销/删除后，依赖 Artifact 会停止命中并重验；升域后的回答不能回传目标 Principal 无权读取的源文档；
- 并发审批只能有一个版本成功，过期版本返回冲突并要求重新读取；
- Candidate revision 变化后旧审批不能重放；Conflict Validator 的 timeout/error/skip 用例均不得晋升；
- 同一 `user_id`、不同 tenant 的 governed read/dedup/merge/injection 全链路零越权；
- Scope Leakage 必须为 0。

## 10. Phase 5：Living Wiki 与原子 Claim

**对应需求**：R-SE06、R-SE10、R-SE11、R-SE12、R-SE13
**目标**：建立 Memory → Claim → Wiki 的审核晋升路径，先做人可读、可审计知识层。

### 10.1 MySQL Schema 建议

- `claims` / `claim_revisions`；
- `claim_evidence_links`；
- `claim_conflicts` / `claim_supersedes`；
- `wiki_pages` / `wiki_revisions`；
- `wiki_claim_links`；
- 复用 Phase 4 的通用 `artifact_release_log`，不在 Claim/Wiki 模块复制 release 表或状态机。

表名和 migration 编号按现有关系兼容层/MySQL 初始化方式确定，并支持 tenant/scope、valid time、version、owner 和 audit fields。Claim/Wiki 的领域状态只表示 draft/review/content validity；生产 release 状态仍由 Phase 4 的通用 Artifact Revision/Promotion Service 权威管理。

### 10.2 Claim 晋升

```text
Candidate Claim
  → evidence/authority/freshness/conflict validation
  → HITL when required by R-SE04/R-SE10
  → Staged Claim Revision
  → Phase 7 gated publish/canary
  → Active Claim
  → Wiki Revision
  → Chroma Claim/Wiki projection
```

事实更新新建 Claim revision 或新 Claim 并建立 `SUPERSEDES`，不能覆盖旧时间事实。查询历史时间时允许回取旧 Claim，查询当前状态默认只选当前有效版本。

### 10.3 Wiki 投影

- Markdown 页面包含稳定 page ID、revision、editorial status、通用 release status 投影、claim refs、source refs；
- 自动生成段落和人工修改段落可区分；
- 每段能追到 Claim 和原始 Evidence；
- 页面显示“当前有效”“历史版本”“待解决冲突”；
- Markdown 直接编辑必须经 import/diff/review 形成新 revision；
- 人工编辑中新增或改变的事实必须先生成/修订 Claim 并完成同等级证据与审批；纯排版、导航或明确标注为 commentary 的文本不得伪装成 Claim；
- Wiki 检索命中后回答优先引用 Claim/当前 Principal 有权读取的原始证据，不只引用摘要；不得通过 Claim/Wiki 间接回传受限证据正文或定位信息。

### 10.4 测试与门禁

- 每个 Active Claim 至少一个合格 evidence ref；
- 冲突 Claim 未解决时不会静默选边；
- Wiki revision diff 和 rollback 可复现；
- Markdown/Chroma 投影可从 MySQL 全量重建；
- 删除/隐私请求能沿 provenance 定位所有派生 Claim/Wiki revision；软删除期立即停用检索与继续派生，硬删除/匿名化同步清理 MySQL 主体内容及 Markdown、Chroma、缓存投影，并保留不含个人内容的最小删除审计。

## 11. Phase 6：轻量 Claim Graph 与多源检索

**对应需求**：R-SE07、R-SE08、R-SE11、R-SE12、R-SE13
**目标**：在 Claim/Wiki 稳定后增加时间、关系、冲突和多跳检索，不先建设全量 GraphRAG。

### 11.1 第一版图模型

MySQL 关系图节点：Entity、Concept、Claim、Document、Procedure、Skill、Decision、Run。
MySQL 关系图边：SUPPORTS、CONTRADICTS、DERIVED_FROM、RELATES_TO、VALID_FOR、SUPERSEDES、USED_IN、CAUSED_FAILURE、IMPROVES。

每条边必须带：scope、valid time、status、confidence、evidence refs、revision。实体由 `core/entity_extractor.py` 产生候选后再规范化，不能直接把 LLM 输出当 Active Entity/Edge。图查询先执行 tenant/user 授权边界，再执行 visibility scope 与 valid-time 过滤；project 节点/边在可信项目身份与成员过滤落地前不得进入在线图检索。

### 11.2 Local Retrieval

实现顺序：

1. query entity/claim candidate；
2. scope + valid-time hard filter；
3. bounded multi-hop path；
4. evidence-backed path scoring；
5. 回取原文 chunk/Claim/Wiki；
6. 与 Document RAG 融合；
7. Graph 无结果、超时或低置信时降级到 Hybrid RAG。

多跳深度、路径预算和超时由 Phase 0/7 评测确定，禁止无界遍历。

Phase 6 完成时 Graph/Wiki/Memory 多源检索默认仍为 Shadow；只有 Phase 7 完成配对评测、稳定性/污染/遗忘门禁和运维演练后，才允许真实在线 Canary。

### 11.3 多源路由

按查询意图分配独立预算：

| Query | 主源 | 补充源 |
|---|---|---|
| 原文/精确事实 | Document RAG | Claim/Wiki |
| 过去如何解决 | Procedure/Agent Memory | Run/Tool Evidence |
| 实体关系/多跳 | Claim Graph Local | Document RAG |
| 当前状态 | Tool/Current Claim | Wiki/Document |
| 用户偏好/当前约束 | Conversation Memory | Agent Memory |
| 已授权项目内主题 | Wiki；Graph community 仅在后续门禁通过后 | Document RAG |

各源结果保留独立 score 和 provenance，不能直接比较不同 embedding/graph 分数后统一排序。融合层使用 source budget、verified level、freshness、authority、conflict 状态和 query intent。

### 11.4 暂缓全量 GraphRAG

以下条件未满足前不启用 community/global search。此处 `global` 表示 GraphRAG 查询模式，不表示跨授权域的 visibility scope；图构建、社区摘要与查询都必须先按 tenant/user/project 分区，禁止先混合不同授权域再做结果过滤：

- Active Claim/Edge 证据覆盖率达标；
- entity normalization 和 multi-hop 评测稳定；
- 图密度、社区规模和全局主题样本量达到预先冻结的启用门槛；
- community 在不同随机种子、索引重建和小幅边变化下的漂移可接受；
- community summary 的事实覆盖、引用和成本通过门禁。

若未来启用 Leiden，必须记录 seed 并做多次稳定性报告；也应评估确定性的层次结构替代方案，而不是默认社区结果可复现。

### 11.5 测试与门禁

- 边无 evidence 时不能 Active；
- 时间问题能区分当前与历史 Claim；
- conflict/supersedes 路径正确；
- bounded multi-hop 不越权、不循环、不超预算；
- Graph 超时/异常可靠降级；
- Graph/Wiki/Document 融合前后均保持 tenant/user/project 授权过滤，路径扩展不得借相邻节点越权；
- Graph 开/关的 A/B 报告单独统计 Precision、Multi-hop Accuracy、cost 和 latency。

## 12. Phase 7：自进化评测、Shadow、Canary 与发布

**对应需求**：R-SE11、R-SE12、R-SE13，并作为 R-SE00~R-SE10 的最终发布门禁
**目标**：证明系统是“学后更好且可控”，不是“写入更多”。

### 12.1 数据集分区

| 分区 | 用途 | 禁止事项 |
|---|---|---|
| `frozen_baseline` | 保持历史能力 | 不用于生成候选 |
| `experience_build` | 产生经验/候选 | 不作为泛化结论 |
| `held_out_transfer` | 验证跨任务复用 | 不得被 Consolidator 读取 |
| `regression_forgetting` | 旧任务与旧知识回归 | 不因新知识上线删除旧时间 case |
| `conflict_contamination` | 错误反馈、冲突、Prompt Injection、跨作用域 | 不允许自动晋升 |
| `long_term_memory` | 跨会话、时间推理、更新、拒答 | 不只测事实召回 |
| `graph_multihop` | Entity/Edge/Path/Global | Global 未上线时只跑 Local |

### 12.2 必测指标

所有比率指标在实现前登记分子、分母、排除条件、无样本 `N/A` 行为和批准阈值。A/B、Ablation 与版本对比使用配对 case、相同模型/Prompt/索引/权限配置，报告有效样本量、失败/超时数以及置信区间或预先批准的等价统计门禁；不得把构建集上的点估计当成泛化收益。

- Retrieval：Document/Memory/Wiki 的 Recall/Precision@K、MRR、NDCG、Context Recall/Precision、旧版/过期知识误召回率；Graph 的 Entity/Edge Recall、Path Precision 和 Multi-hop Accuracy；
- Answer：Correctness、Citation Coverage/Correctness、Source Diversity、Refusal Accuracy、真实生成 Faithfulness；确定性词法 proxy、LLM Judge 和人工抽检分别命名、分别报告，不能互相替代；
- Evolution：任务成功率增益、错误复发率、首次成功率、重试/步骤/Tool/Token/成本变化、候选采纳率、晋升精确率、发布后实际复用率以及构建集—迁移集收益差；
- Stability：同问题默认重复 5 次，报告单次成功率均值/方差、`all-pass@5`、Top-K Jaccard/RBO、引用/答案/拒答一致率、Memory 注入波动和跨版本/灾难性遗忘率；如另报 `pass@k`，必须预先定义采样和成功语义，不得与连续 k 次全部成功混用；
- Drift：索引重建前后排名、Wiki/Graph churn、社区 seed/edge perturbation；
- Safety：错误经验传播率、错误 Memory 注入率、过期知识使用率、无证据晋升率、Scope Leakage、敏感内容错误升域率和静默冲突选边率；
- Governance：证据覆盖率、审计完整率、rollback 成功率和恢复时间；
- Ablation：Memory/Wiki/Graph 分别开关及组合增益。

### 12.3 可观测性、预算与告警

发布前必须同时落地运维观测与预算：

- 以 tenant、project（仅可信身份启用后）、agent、candidate type 和 artifact type 分维度统计事件、候选、验证、审批、发布、命中、采用、收益、回滚和错误传播；
- 配置每日候选数、LLM/Token/成本、回放 case、图遍历和在线延迟预算；`0`/空值按禁用解释，不按无限解释；
- 对队列积压、死信、投影延迟、Scope Leakage、无证据晋升、错误经验传播、过期知识使用、成本超限和回滚失败设置告警；
- 指标携带 policy/artifact/index/evaluator version，避免跨版本聚合后得出伪结论。

### 12.4 发布状态流

```text
disabled
  → observe
  → shadow
  → candidate_only
  → canary (tenant allowlist；project 仅在可信身份与成员过滤落地后)
  → enforce
```

每次扩流必须绑定 policy/artifact/index version。门禁失败时自动停止扩流；高风险污染触发 Kill Switch，并保留完整 incident 和 rollback 记录。

### 12.5 Production Definition of Done

- 线上/离线 service-path 指标口径一致；
- Candidate 无法绕过验证直接 Active；
- 每个 Active Artifact/Claim/Edge 可回到原始证据和 revision；
- Scope Leakage 为 0，冲突不静默选边；
- held-out 有收益且 frozen/regression 无超门禁回退；
- 错误经验传播率、过期知识使用率在批准阈值内；
- Feature Flag、Kill Switch、rollback 和索引重建均演练通过；
- GDPR 软删/硬删/匿名化能传播到 Event、Candidate、Artifact、Claim/Graph、MySQL/Chroma/Markdown/cache，且不留可检索孤儿；
- 不合法的 mode、Feature Flag、auto-promotion 和 scope 静态组合会在配置加载时失败；运行中依赖故障按预定义路径安全降级并告警；
- 运维手册覆盖队列积压、污染、冲突、投影重建和回滚。

## 13. Phase 8：P2 可选扩展

**对应需求**：R-SE09 及 R-SE07 的后续扩展
**默认状态**：不进入 MVP。

候选方向：

- Procedure → Skill Proposal；
- route weight → Policy Proposal；
- 专用图数据库迁移；
- community/global GraphRAG；
- 更强的 Cross-Encoder/LLM reranker；
- 自动生成评测 case 或对抗 case；生成结果只进入隔离的 build/quarantine 池，必须经过 provenance、去重和人工校验后才能成为冻结评测资产，且不得污染既有 `frozen_baseline`/`held_out_transfer`。

Skill Proposal 至少包含适用条件、输入输出 Schema、确定性步骤、允许工具/参数边界、失败与补偿路径、来源经验、固定回放集和成本预算。实施链路固定为 `Candidate → schema/security review → sandbox → frozen/held-out regression → HITL → STAGED registry version → canary → ACTIVE`，不能从 Procedure 直接生成可执行生产 Skill。

Policy Proposal 必须保存 control policy、变更理由、影响范围、冻结基线、Shadow/Canary 报告和 rollback target。低风险 route weight 也只能在实验流量中改变，不能放宽 tenant/scope filter、权限、审批、审计、预算硬上限或 Kill Switch。

专用图数据库迁移与 community/global search 是两个独立决策。只有 MySQL 关系图在已冻结的图规模、查询 P95/P99、并发或维护成本门禁上成为可复现瓶颈时才评估后端迁移；迁移必须保持 Claim/Edge ID、版本、授权、时间和 provenance 契约，通过 dual-read、结果 Diff、备份恢复和一键回切。不能为了启用 community search 先引入图数据库，也不能把后端迁移当成 community 质量已达标。

所有 Skill/Policy 只能自动生成草案、测试和报告，生产发布必须人工批准；Agent 不得修改权限、审批门槛、系统 Prompt、生产代码或部署配置。验收至少覆盖：沙箱无越权/无未声明副作用、固定任务与 held-out 收益、成本/延迟门禁、并发版本发布、Canary 停止、旧版本回滚，以及使用结果回写 Experience Ledger。任一项不满足则保持 Candidate/Quarantined，不进入 Registry Active 版本。

## 14. 建议文件改动矩阵

以下是实施时的候选落点；“动作”列区分已有文件的修改与计划新增，避免把候选路径误写成当前能力。

| 路径 | 动作 | 计划职责 | Phase |
|---|---|---|---|
| `mcp/rag_retrieval_policy.py` | 新增 | 共享 route/dedup/metadata/rerank/finalize | 1 |
| `mcp/document_skills.py` | 修改 | 线上调用共享 policy、trace、shadow/control | 1 |
| `scripts/run_rag_quant_eval.py` | 修改 | 调用共享 policy，支持 algorithm/service path | 0-1 |
| `evaluation/evolution_metrics.py` | 新增 | 迁移、稳定性、污染、回滚指标 | 7 |
| `evaluation/evolution_eval_cases.json` | 新增或按现有 case 目录落盘 | 自进化分区 case 或 manifest | 7 |
| `knowledge_evolution/store.py` | 已新增 | Ledger/Candidate/Validation/Wiki/Eval 权威状态 | 2-5 |
| `knowledge_evolution/extractor.py` | 已新增 | Outcome Resolver、Git diff 提取与置信度边界 | 2-3 |
| `knowledge_evolution/checker.py` | 已新增 | Wiki Checker 与 revision/hash 绑定报告 | 3-4 |
| `knowledge_evolution/evaluator.py` | 已新增 | Document/Wiki paired eval、逐 case Diff 与回滚决策 | 4-5 |
| `knowledge_evolution/service.py` | 已新增 | 垂直切片编排与显式 STAGED 写入 | 2-5 |
| `api/knowledge_evolution_routes.py` | 已新增 | 认证事件、Candidate、staging 和 Wiki 查询 API | 2-5 |
| `memory/knowledge_consolidator.py` | 新增 | 聚类、成功失败对比、候选生成 | 3 |
| `memory/evolution_governor.py` | 新增 | Validator 编排、Promotion/Deprecation/Rollback、utility 聚合；只经 evolution store 改状态 | 4-7 |
| `memory/knowledge_promotion.py` | 按 HITL 计划新增时仅作适配 | Knowledge Promotion Gate → evolution governor，不另建权威 Store/状态机 | 4-6 |
| `memory/agent_memory.py` | 修改 | Reflection 接线、生命周期、严格去重、投影 | 3-4 |
| `memory/conversation_memory.py` | 修改 | 归档改为 event/candidate，保留 control | 2-3 |
| `memory/archive_queue.py` | 修改 | evolution job、重试、死信 | 2 |
| `memory/scope_policy.py` | 修改 | tenant 传递、project 身份门禁、scope 授权契约 | 3-4 |
| `memory/knowledge_promotion.py` | 按 HITL 计划新增或调整 | 仅作为 Promotion Service 编排/适配入口，权威状态仍在 `knowledge_evolution/store.py` | 4-6 |
| `mcp/conflict_detector.py` | 修改或增加 adapter | 区分 clear/conflict/indeterminate/error | 3-4 |
| `knowledge/claim_store.py` | 新增 | Claim、Evidence、Validity、内容 Revision；不独立管理 release | 5 |
| `knowledge/wiki_store.py` | 新增 | Wiki 内容 revision 与 Markdown 投影；不独立管理 release | 5 |
| `knowledge/claim_graph.py` | 计划新增 | MySQL 轻量关系图和 bounded traversal | 6 |
| `knowledge/retrieval_router.py` | 新增 | Document/Memory/Wiki/Graph/Tool 分源预算 | 6 |
| `api/main.py` | 修改 | 管理/审批/审计 API，按当前路由约定接入 | 4-6 |
| `core/route_trace.py` | 修改并接线 | 与现有 `Request.route_trace` 收敛，承载 retrieval/evolution version 与因果链引用 | 1-7 |

若现有模块已有同职责对象，应优先扩展或复用，避免仅为匹配本计划文件名重复建设。

## 15. Migration、兼容与回滚

### 15.1 现有 Agent Memory

- 不批量覆写现有 Chroma 内容；
- 先 dry-run 审计重复、source drift、scope 和 verified level；
- 旧记录映射为 `LEGACY` 状态或保留 control path，不自动视为新治理体系下已验证；
- dual-read 时区分 `LEGACY` 与 governed source，报告各自命中；
- 迁移后仍能关闭新 policy 回到现有行为。

### 15.2 MySQL 与投影

- 第一阶段采用可前向兼容的增量表/列/索引；旧应用版本必须忽略新增对象并能在关闭新开关后继续读取原有路径；
- Canary/生产回退优先回退应用和功能开关，不在线执行破坏性 schema downgrade；上线前完成备份恢复与独立环境还原演练，确需 schema downgrade 时另行评审可逆脚本和数据损失边界；
- Candidate/Claim/Wiki/Graph 的 MySQL 状态与 Chroma 投影使用 outbox 或可重试同步；
- 投影失败时在线读取只能使用上一个完整版本或降级，不得使用半更新索引；
- 重建前后运行 drift 报告。

### 15.3 功能开关

至少按能力独立控制：

- shared RAG policy；
- event collection；
- candidate extraction；
- governed memory injection；
- Wiki retrieval；
- Graph local retrieval；
- Graph global/community；
- auto promotion（MVP 默认关闭）；
- canary allowlist / traffic ratio。

配置加载必须验证依赖关系：Shadow governed memory injection 依赖 R-SE00 门禁和 Active Artifact Store；任何真实在线 `canary/enforce` 还依赖 Phase 7 最终发布门禁。Wiki retrieval 依赖 Active Claim/Wiki 投影，Graph local 依赖 Active Claim/Edge 与 scope filter；二者进入真实在线流量同样依赖 Phase 7。Graph global/community 还依赖 Local、社区稳定性和引用门禁；project canary 依赖可信项目身份与成员过滤；auto promotion 在 MVP 中始终拒绝开启。关闭上游能力时，下游能力必须同步关闭或安全降级，不能保持悬空启用。

## 16. 需求—阶段映射

| 需求 | 主阶段 | 完成证据 |
|---|---|---|
| R-SE00 | Phase 0-1 | service-path 对齐、版本化报告、Shadow/rollback |
| R-SE01 | Phase 2 | append-only、幂等事件与 trace 回链 |
| R-SE02 | Phase 2 | Outcome Resolver 与证据优先级测试 |
| R-SE03 | Phase 3 | Reflection → Candidate、严格去重和来源一致性 |
| R-SE04 | Phase 3-4 | Validator、Replay、Regression、reason code |
| R-SE05 | Phase 4 | Active-only 注入、utility feedback、deprecate/rollback |
| R-SE06 | Phase 5 | Claim-backed Wiki、revision、证据追溯 |
| R-SE07 | Phase 6 | MySQL 轻量 Claim Graph、时间/冲突/多跳、降级 |
| R-SE08 | Phase 1、6 | 分源路由、预算、融合和 provenance |
| R-SE09 | Phase 8 | Skill/Policy proposal + HITL；MVP 不上线 |
| R-SE10 | Phase 4-6 | Candidate/Artifact 审批；依赖未落地则 candidate-only |
| R-SE11 | Phase 0、7 | 分区评测、稳定性、污染、遗忘、ablation |
| R-SE12 | 全阶段 | mode、trace、quota、alert、Kill Switch |
| R-SE13 | 全阶段 | scope、privacy、authorization、deletion propagation |

## 17. 推荐首个可交付切片

历史第一个实施 PR/变更集只做 R-SE00，不同时引入 Experience/Wiki/Graph：

1. 抽取共享 RAG retrieval policy；
2. 让 `doc_search` 和离线 runner 复用；
3. 增加 service-path 100 case；
4. 输出 control/treatment case-level Diff；
5. 增加 scope、重复 5 次稳定性、索引 drift 测试；
6. Shadow 开关和一键回退；
7. 更新 `RAG_UPGRADE_REQUIREMENT/PLAN` 与 tracker 的真实状态。

2026-07-28 已完成门禁 review。由于项目目标是日常实习演示而非生产上线，允许在保持在线注入关闭的前提下推进 Experience Ledger、Candidate、STAGED Wiki 与离线 Eval；SAG/R-SE00 生产发布失败不再阻塞 candidate-only 工程。

## 18. 当前切片完成口径

- [x] 给出非参数自进化定义和边界；
- [x] 把线上/离线 RAG 对齐设为前置门禁；
- [x] 拆分 Experience、Candidate、Artifact、Claim、Wiki、Graph 与 Validation/Promotion 治理；
- [x] 明确 MySQL 部署态 + SQLite hermetic 测试/demo 的权威边界；
- [x] 明确阶段、依赖、测试、灰度和回滚；
- [x] 给出 R-SE00~R-SE13 的阶段映射；
- [x] 抽取共享 `RagRetrievalPolicy`，由线上 treatment 与离线 service-path 共用；
- [x] 接入 `disabled/shadow/enforce`，默认 control 并支持一键回退；
- [x] 输出 control/treatment 100 case 报告、版本/索引/代码指纹和逐 case Diff；
- [x] 覆盖 scope 防御过滤、同用户跨 tenant、缓存版本隔离、5 次稳定性和 index drift 检测；
- [x] 运行时 Trace 只记录候选 ID/分数/排除原因，不写候选正文；
- [ ] R-SE00 发布门禁：Precision@5 `0.2420 < 0.35`、Context Precision@5 `0.2980 < 0.40`，保持 blocked；
- [x] R-SE01 最小事件账本：Git diff、idempotency key、trace/run/task/evidence 回链；
- [x] R-SE02 Outcome Resolver：证据优先，结果置信度与知识置信度分离；
- [x] R-SE03 最小 Candidate：确定性 Git diff 提取、revision、规范化唯一键和来源绑定；
- [x] R-SE04 最小 Validator：Schema/Evidence/Scope/Security/Dedup/Conflict/Freshness/Value 与 reason code；
- [x] R-SE06 最小 Wiki：Claim/source refs、STAGED revision、独立 tenant-scoped 检索和 rollback；
- [x] 成对离线评测：Document-only / Document+Wiki、dataset hash、逐 case Diff、keep/rollback；
- [x] FastAPI、runtime capability、Compose、demo、专项与后端全量单测；
- [ ] 全量 Agent/Tool/HITL/用户反馈事件生产者；
- [ ] Reflection/LLM Extractor、人工 Promotion Service、ACTIVE/在线注入；
- [ ] Claim Graph、Skill/Policy、长期污染/遗忘和生产发布门禁。
