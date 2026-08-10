# DocFlow Agent 自进化需求文档

> 2026-07-28 存储继承：生产关系状态、Experience/Candidate/Validation/Wiki/Eval Store 使用 MySQL 8.4；显式临时 SQLite 仅用于 hermetic 单测和本地 demo。SAG 是独立、默认 disabled 的派生候选层，发布门禁状态不因本闭环自动改变。

> 状态：R-SE00 工程链路已落地但生产门禁未通过；R-SE01~04 与 R-SE06 的 candidate-only 最小垂直切片已实施，完整 R-SE01~13 仍未完成
> 文档类型：架构与产品需求
> 适用范围：DocFlow Agent、Memory、Knowledge/RAG、Evaluation、Human-in-the-loop
> 目标版本：MVP → Shadow → Canary → Production
> 最后更新：2026-07-28
> 配套计划：`../plans/AGENT_SELF_EVOLUTION_PLAN.md`

## 1. 背景

DocFlow 当前已经具备一套较完整的 Agent 与 RAG 基础能力：

- Agent 执行后可以进入 Critic/Reviewer 修订循环，并支持 RuleEvaluator、最佳版本保留与回退；
- Conversation Memory 能保存会话事实、情节、用户画像、摘要和 Agent Memory；
- Agent Memory 已支持结构化记录、来源追踪、`verified_level`、作用域策略、TTL 和语义检索；
- 线上 `doc_search` 已支持向量、BM25、RRF，并已通过 `RagRetrievalPolicy` 与 service-path 评测复用 Query Router、候选扩召、metadata/business rerank 和 doc 级去重；默认仍为 `disabled` control，待 Precision/Refusal 门禁通过后才允许 Shadow/Enforce；
- Knowledge Conflict 已支持权威度、时效性、冲突检测、回答注入和审计；
- Evaluation 已具备 Recall@K、Precision@K、MRR、NDCG、LLM Judge 和回归检测底座；
- Human-in-the-loop Core 已落地持久化 Gate、Checkpoint、原 Agent Run 恢复、一次性副作用和 immutable feedback event；共享 Experience/Candidate/Validation/STAGED Wiki 已有独立候选态 MVP，但 HITL Promotion、ACTIVE 发布和长期反馈自动晋升仍禁止启用。

2026-07-28 已完成一条可演示但受限的跨任务学习垂直切片；完整需求仍有以下边界：

1. Git diff 已进入幂等 Experience Ledger，但 Agent/Tool/HITL/用户纠错等全部生产者尚未统一接线；
2. 已有确定性 Git diff Extractor，`ReflectionExtractor` 与 LLM Extractor 尚未接入同一 Candidate Store；
3. Candidate 已支持“候选 → 校验 → STAGED Wiki → 离线评测 → 回滚”，但 Agent Memory ACTIVE、衰减和 HITL Promotion 尚未实现；
4. 已有版本化最小 Wiki、Claim/source refs 和独立词法检索，但没有 Markdown 投影、原子 Claim Store 和实体关系图；
5. 已有 Document-only / Document+Wiki 成对评测，但长期稳定性、污染、遗忘、真实业务 held-out 和线上任务收益仍未覆盖；
6. Wiki Checker 已阻止自报成功、缺证据、密钥、跨作用域和同名冲突直接 staging，但尚无人工审批 UI；
7. SAG 现行 100 case 四臂报告仍是离线检索评测，不能当成在线对话质量，也不作为实习项目 candidate-only 闭环的开工前置条件。
8. 当前 `AgentMemoryStore.search_by_policy()` 没有把 `tenant_id` 继续传给底层语义查询，且 `project` scope 尚无可信 `project_id`/成员授权字段；仅靠后置 Policy 判断不足以构成硬隔离；
9. 当前 `mcp/conflict_detector.py::ConflictDetector` 在 chunk 不足、LLM 不可用、超时、异常或解析失败时都可能返回空列表；空列表只适合作为回答链路的 fail-open 降级，不能直接解释为“已验证无冲突”；
10. `core/route_trace.py` 已有结构化模型，但当前请求链路主要写入 `Request.route_trace` 字典；自进化不得再创建第三套 Trace，而必须收敛为一份可序列化、可关联的权威运行记录。

因此，本需求中的“Agent 自进化”不是新增一个 Self-Reflection Prompt，而是把 Agent 的运行轨迹、验证结果、人工反馈和知识变化组织成一条可评测、可审批、可追溯、可回滚的学习流水线。

## 2. 外部研究与设计依据

本项目采用“非参数自进化”作为第一阶段技术路线：不在线修改模型权重，而是通过经验、记忆、知识和技能资产提升后续任务表现。

- [Reflexion](https://arxiv.org/abs/2303.11366)：将语言化反馈保存到情节记忆中，供后续尝试使用；
- [ExpeL](https://arxiv.org/abs/2308.10144)：从成功/失败经验中提炼自然语言洞察，并在推理时召回；
- [A-MEM](https://arxiv.org/abs/2502.12110)：以带上下文、关键词、标签和链接的动态卡片组织记忆，并允许新记忆触发旧记忆表示修订；
- [Self-Refine](https://arxiv.org/abs/2303.17651)：通过反馈与迭代修订改善单次任务输出；
- [Generative Agents](https://arxiv.org/abs/2304.03442)：以 Observation、Memory、Reflection、Planning 形成长期行为闭环；
- [Voyager](https://arxiv.org/abs/2305.16291)：通过可复用技能库积累程序性能力；
- [Experience-Following Study](https://aclanthology.org/2026.acl-long.27/)：指出 Agent 会模仿高相似召回经验，错误经验会传播，而后续任务结果可反向作为经验质量标签；
- [APEX-MEM](https://aclanthology.org/2026.acl-long.749/)：采用时间化属性图、append-only 历史和查询时冲突解析处理长期信息演化；
- [LongMemEval](https://arxiv.org/abs/2410.10813)：覆盖跨会话信息提取、时间推理、知识更新和应当拒答等长期记忆能力；
- [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)：作为工程思想稿，提出在原始来源之上持续维护可交叉引用、可版本化的 Markdown Wiki；它不是同行评审论文，本需求只采纳“持久知识投影”思路，不把其中的自动写入假设直接用于生产；
- [Microsoft GraphRAG Indexing](https://microsoft.github.io/graphrag/index/overview/)：把文本抽取为实体、关系、Claim、社区和社区报告；
- [GraphRAG Query](https://microsoft.github.io/graphrag/query/overview/)：区分面向实体细节的 Local Search 与面向全局主题的 Global Search；
- [Core-based Hierarchies for Efficient GraphRAG](https://arxiv.org/abs/2603.05207)：指出稀疏知识图上的 Leiden 社区可能缺乏可复现性，社区摘要上线前必须评测随机种子和小幅图变化导致的漂移。

这些工作提供设计启发，但 DocFlow 的实现必须服从自身的证据链、作用域隔离、冲突治理和 HITL 约束，不能直接把论文中的“反思文本”当成生产知识。

## 3. 自进化定义

### 3.1 项目定义

DocFlow Agent 自进化是指：

> Agent 在不自动修改模型权重和生产代码的前提下，从经过验证的执行结果、人工反馈和知识变化中生成经验候选，经过去重、冲突检查、离线评测和审批后，受控地更新 Memory、Wiki、Graph、Skill 或 Policy，并以可量化方式改善后续任务，同时保留完整版本、证据与回滚能力。

### 3.2 三个时间尺度

| 层次 | 时间尺度 | 目标 | 当前基础 | 本需求增量 |
|---|---|---|---|---|
| 任务内适应 | 单次 Run | 发现并修正当前答案问题 | Critic、RuleEvaluator、Revision、Best-of | 记录修订原因和结果，作为经验事件 |
| 跨任务经验学习 | 多个 Run/Session | 复用经过验证的成功方法和失败教训 | Conversation Memory、Agent Memory | 候选提取、验证、晋升、衰减、作用域治理 |
| 知识与技能演化 | 项目/组织生命周期 | 沉淀稳定事实、关系、流程和技能 | Knowledge Base、Conflict Detector | Wiki、Claim Graph、Skill Proposal、版本发布与回滚 |

### 3.3 “进化成功”的判断

只有同时满足以下条件，才能称为一次有效进化：

1. 变更由可追踪的经验或知识事件触发；
2. 变更有明确作用域、证据、版本和验证结果；
3. 在冻结或留出评测集上带来任务成功率、检索质量、成本、稳定性或安全性的至少一项可测改善，并且其他关键门禁没有不可接受的回退；
4. 不引入作用域泄漏、知识污染、旧能力显著回退或不可恢复的副作用；
5. 变更可以被禁用、降级、废弃或回滚。

“生成了更多反思”“写入了更多 Memory”“Graph 节点数量增长”都不能单独作为进化成功指标。

## 4. 目标与非目标

### 4.1 目标

1. 先统一线上 `doc_search` 与离线量化评测的检索策略和观测口径，使 Precision、拒答、时效与冲突指标能够代表真实 Agent 链路；
2. 建立统一的经验事件与演化候选数据模型；
3. 识别任务结果，而不是只相信 Agent 自报成功；
4. 从成功、失败、人工修正、审批、知识冲突中提取可复用候选；
5. 建立候选的验证、晋升、发布、监控、衰减和回滚生命周期；
6. 将短期修正、Agent Memory、Wiki、Graph、Skill、Policy 分层治理；
7. 在现有混合 RAG 上增加 Wiki/Graph 结构化召回，而不是替换文本证据；
8. 建立覆盖召回率、迁移收益、重复运行稳定性、遗忘和污染风险的评测体系；
9. 复用 Human-in-the-loop 作为高风险知识和策略变更的审批面；
10. 全流程强制 tenant/user 授权边界并保留 project/conversation/session 身份维度；只有对应身份、成员关系、Schema 和过滤器均可信时，才启用 project 或未来新增的 session 等 visibility scope；
11. 保持现有 API、RAG 和 Agent 的可关闭、可降级兼容性。

### 4.2 非目标

第一阶段明确不做：

- 在线微调、自动训练或自动替换基础模型；
- Agent 自主修改生产代码、系统 Prompt、权限、风险阈值或部署配置；
- 保存或训练隐藏的 Chain-of-Thought；
- 将一次成功、一次失败或一次用户意见直接晋升为全局知识；
- 用 Graph 完全替代原始文档、工具结果和向量检索；
- 在未经授权的情况下把生产用户数据作为跨用户学习材料；
- 以回答流畅度代替事实正确性和任务结果验证；
- 为追求“自进化”而引入不可解释的自动规则变更。

## 5. 总体闭环

```text
Observe
  → Outcome & Evidence
  → Extract Candidate
  → Normalize / Deduplicate / Conflict Check
  → Validate / Replay / Security Check
  → Human Review when required
  → Promote & Version
  → Retrieve / Plan / Execute
  → Monitor Impact
  → Decay / Deprecate / Rollback
```

任意一步失败都必须保留原因，并停止向更高信任层自动晋升。

## 6. 核心数据模型

### 6.1 ExperienceEvent

所有学习信号先进入不可变经验账本，不直接写入长期知识。

必需字段：

| 字段 | 说明 |
|---|---|
| `event_id` | 全局唯一事件 ID |
| `event_type` | `task_result`、`critic_revision`、`human_feedback`、`approval_decision`、`tool_verification`、`knowledge_conflict` 等 |
| `tenant_id/user_id` | 必填的数据归属与授权边界，必须来自服务端 Principal/Context |
| `project_id` | 可选项目作用域；只有存在可信项目身份与成员授权时才能填写，缺失时不得伪造默认项目或扩大作用域 |
| `conversation_id/session_id/task_id/run_id/trace_id` | 执行链路 |
| `agent_name/model/provider` | 执行主体与运行版本 |
| `input_ref/output_ref` | 输入输出引用，不要求复制大对象 |
| `evidence_refs` | 文档、工具结果、测试、审批或外部来源引用 |
| `outcome` | `success`、`failure`、`partial`、`unknown` |
| `outcome_source` | tool/test/human/critic/agent 等 |
| `outcome_confidence` | 结果判定置信度；不得与知识正确性或经验效用置信度共用字段 |
| `latency_ms/token_cost/tool_count/step_count` | 成本与过程指标 |
| `created_at` | 事件时间 |
| `schema_version/policy_version` | 可重放版本 |

ExperienceEvent 在正常保留期内只追加、不原地覆盖；更正通过新事件关联旧事件。Append-only 不是 GDPR 或数据删除的豁免：软删除期间必须停止检索和派生，硬删除时应清除或匿名化主体关联内容及所有派生对象，只保留不含个人内容的最小删除审计记录。敏感正文继续使用现有引用或存储机制，账本只保存必要元数据、hash 和可撤销引用。

### 6.2 EvolutionCandidate

候选类型至少包括：

- `fact`：可验证事实或事实修正；
- `constraint`：用户、项目或任务约束；
- `procedure`：经过验证的处理步骤；
- `failure_lesson`：失败原因和避免条件；
- `risk_signal`：高风险模式或升级条件；
- `claim`：需要进入 Wiki/Graph 的带证据命题；
- `relation`：实体/概念之间的带证据关系；
- `skill_proposal`：可复用技能草案；
- `policy_proposal`：规则或路由策略草案，仅允许人工发布。

必需字段：

- `candidate_id`、`candidate_type`、`canonical_key`、`content`、`structured_payload`；
- `tenant_id/user_id` 和可选 `project_id` 数据归属字段；必须来自服务端 Principal/Context，不得由 LLM 从正文推断，也不得用 visibility scope 代替 owner；
- 来源事件和完整 provenance；
- `scope`、`sensitivity`、`verified_level`、`confidence`、`confidence_kind`；不同 Candidate 类型必须区分知识正确性、程序效用和偏好来源置信度，不得直接复制事件的 `outcome_confidence`；
- `support_count`、`contradiction_count`、`independent_source_count`；
- `evaluator_version`、`validation_report_ref`；
- `status`、`candidate_revision`、`supersedes_candidate_id`、`target_artifact_type`；
- `created_at`、`updated_at`、`expires_at`。

独立来源数不能按 URL、chunk 或 event 数量直接累加；同一文档的多个 chunk、同一次 Run 的多个摘要、相互转载或由同一上游来源派生的记录，默认只算一个来源族。

### 6.3 EvolutionArtifactRevision

Candidate 通过验证和审批后才生成可发布 Artifact Revision。必需字段至少包括：

- `artifact_id`、`artifact_type`、`artifact_version`、`candidate_id`；
- `tenant_id/user_id`、可选 `project_id`、visibility scope 与 owner/reviewer 身份引用；
- 不可变的内容快照、作用域、sensitivity、evidence refs 与 validation report；
- `release_status`、`supersedes_artifact_version`、`rollback_target_version`；
- `activated_at/deactivated_at`、操作者、审批记录与发布策略版本。

Candidate revision 与 Artifact revision 必须分离，避免修改候选草稿时原地改变已发布知识。

### 6.4 ClaimRevision

事实型 Candidate 晋升为 Claim 时必须生成不可变的 Claim Revision，至少包括：

- `claim_id`、`claim_revision`、`subject/predicate/object` 或带 Schema 的结构化 value、`qualifiers`；
- `tenant_id/user_id`、可选 `project_id`、owner、visibility scope、sensitivity、`assertion_status`（如 confirmed/disputed/historical）；通用 `release_status` 只从 Artifact Revision Store 读取；
- `valid_from/valid_to`、`observed_at/recorded_at`，区分事实有效时间与系统记录时间；
- supporting/contradicting evidence refs、source-family、authority、freshness 和 `knowledge_confidence`；
- `supersedes_claim_id`、`conflicts_with_claim_ids`、来源 Candidate/Artifact Revision 和审计操作者。

Claim 正文和证据变化必须产生新 revision；release 状态变化追加独立审计，不得原地改写历史 Claim 内容。Procedure/Skill 等非事实 Artifact 不得伪装成 Claim 以绕过相应验证矩阵。

### 6.5 生命周期状态

```text
Candidate:
OBSERVED → CANDIDATE → VALIDATING
                         ├→ APPROVED → PROMOTED
                         ├→ REJECTED
                         └→ QUARANTINED → CANDIDATE | REJECTED

Artifact Revision:
STAGED → ACTIVE → SUPERSEDED | DEPRECATED | ROLLED_BACK | EXPIRED

Migration-only:
LEGACY（不自动等同于 APPROVED/ACTIVE）
```

要求：

- 状态变更必须追加审计记录；
- `REJECTED` 不得进入在线召回；
- `QUARANTINED` 只能用于诊断和重新评测，只有形成新 Candidate revision 后才能重新验证；
- Candidate 的 `PROMOTED` 表示已生成不可变的 `STAGED` Artifact Revision；`STAGED` 与 `ACTIVE` 分离，支持延迟发布和 Canary；
- 新版本激活时必须能标记旧版本 `SUPERSEDED` 或回退；
- 所有在线读取必须默认过滤 `STAGED/LEGACY/SUPERSEDED/DEPRECATED/ROLLED_BACK/EXPIRED`，只有 `ACTIVE` 可进入 governed 在线上下文；`LEGACY` control path 如需保留，必须由独立开关和独立指标显式启用，不能伪装成 governed Active Artifact。

## 7. 功能需求

### R-SE00 线上/离线 RAG 基线对齐（P0 前置门禁）

在任何 Experience Memory、Wiki 或 Graph 进入在线上下文前，系统必须先把线上 Agent 检索链路与离线评测口径对齐。本需求不是要求线上机械复制某个离线 variant，而是要求二者复用同一组可版本化的路由、候选扩召、去重、metadata 排序和 rerank 组件，并能解释配置差异。

当前基线事实：

| 项目 | 当前事实 | 需求判断 |
|---|---|---|
| 离线 100 case “after” variant | `Recall@5=0.9900`、`Precision@5=0.2420`、`Context Recall@5=0.9617`、`Context Precision@5=0.2980`、`Answer Correctness=0.7500`、`Refusal Accuracy=0.6250` | Recall 已高，Precision、拒答、时效/冲突和线上真实性是主要缺口 |
| 离线路由与重排 | 历史 variants 保留为 `historical_only`；`shared_policy` 通过共享组件执行，`--evaluation-path service` 调用 `DocumentSkillService.search_handler()` | 已消除 selected treatment 的线上/离线实现分叉 |
| 线上 `doc_search` | `disabled` 保留 BM25 + Vector + RRF control；`shadow` 双跑只返回 control；`enforce` 才选择 `RagRetrievalPolicy` treatment | 已具备 Trace 和一键回退，默认未开启新排序 |
| 通用 Tool rerank | `ToolManager.call()` 支持 `rerank_top_k`，默认值为 `0` | 普通 ReAct 调用未默认传入，不能视为线上已启用 |
| `Faithfulness=1.0` | `evaluation/rag_quant_metrics.py` 使用确定性词法/包含关系检查 | 只能作为稳定离线代理指标，不等价于真实 LLM 忠实度 |

要求：

- 抽取共享、可版本化的 `RagRetrievalPolicy`（名称可在实现阶段调整），线上服务和离线 runner 必须调用同一策略组件；
- 策略至少覆盖 query intent、retrieval mode、candidate K、每文档上限、metadata filter/boost、rerank 开关与 final K；
- metadata 排序不得绕过现有 tenant/user/conversation/document/media 作用域过滤；安全过滤必须先于软加权与 rerank；
- 线上结果必须保留 `policy_version`、route、各阶段候选 ID/score、过滤原因、rerank 前后排名、最终注入上下文和引用；正文可按现有引用存储避免 trace 膨胀；
- 离线评测增加“service path”模式，通过 `DocumentSkillService.search_handler()` 或等价公开边界执行真实链路，不能只调用评测脚本内的私有排序函数；
- 对确定性策略，在同一冻结索引、查询、服务端授权上下文、缓存状态和策略版本下，offline service-path 与 online shadow-path 的最终 Top-K 必须完全一致；索引、权限或缓存上下文不同的样本不得混入一致率分母，只能单列为不可比样本并说明原因；
- 若未来启用概率型 LLM reranker，必须固定可固定的参数并重复运行，单独报告排序分布与稳定性门禁，不能用“允许不一致”掩盖执行路径漂移；
- 新增 Memory/Wiki/Graph 之前先建立各源独立指标和融合后指标，禁止用 Document RAG 的 `Recall@5` 掩盖新增源的噪音；
- 回答评测必须把确定性 RAG 指标与真实生成回答的 LLM-as-Judge/人工抽检分开报告；
- 该阶段必须先以 Shadow 方式记录新旧检索结果，不直接替换生产排序；
- 没有通过本需求的发布门禁时，R-SE05~R-SE08 只能离线或 Shadow 运行，不得扩大在线知识注入。
- 通过 R-SE00 只是后续建设的必要条件，不是学习产物上线的充分条件；Candidate/Artifact 仍必须分别通过 R-SE04、R-SE10、R-SE11、R-SE13 及发布门禁后，才能进入自进化 `canary/enforce`。

验收标准：

- 100 case 在历史 algorithm-path 和 service-path 上均可执行，并输出具有共同核心字段、同时保留各自扩展字段的版本化报告；
- 报告明确标注 `evaluation_path`、`retrieval_policy_version`、索引版本、代码版本、模型/embedding 配置和随机种子；
- 对每个 case 可重放 router → recall → scope filter → dedup → rerank → final context 的完整排序变化；
- Precision@5、Context Precision@5、Refusal Accuracy 不低于本阶段批准阈值，Recall@5 不出现超出门禁的回退；具体阈值由 Phase 0 冻结，不在需求文档内伪造已达成结论；
- 同一问题重复 5 次时输出 Top-K Jaccard/RBO、关键引用一致率和回答一致率；
- 索引重建前后输出排名漂移；策略变更能通过 Feature Flag 一键回退到现有 BM25 + Vector + RRF 路径。

实施记录（2026-07-14）：共享 policy、线上三态开关、无正文 Trace、service-path 100 case、逐 case Diff、索引/代码指纹、缓存版本隔离和 5 次稳定性已完成。冻结评测中 treatment 的 `Recall@5=0.9900`、`Context Recall@5=0.9617`、`Precision@5=0.2420`、`Context Precision@5=0.2980`、`Refusal Accuracy=0.6250`，5 次 Top-K 一致率为 `1.0000`。R-SE00/关联路径专项 `99 passed`，提交快照后端全量 `1538 passed, 2 skipped`，前端 Vitest `41 passed`，前端构建与 Compose 配置校验通过。由于 Precision 与 Context Precision 仍低于 `0.35/0.40` 门槛，R-SE00 **工程实现完成但发布门禁未通过**；`RAG_ONLINE_ALIGNMENT_MODE` 默认保持 `disabled`，不得以本次实现为由启动 Memory/Wiki/Graph 在线注入。

### R-SE01 经验账本与事件采集（P0）

系统必须从以下节点产生标准化 ExperienceEvent：

- Agent 请求开始、完成、失败、中断、恢复；
- Critic 给出问题、发生 Revision、Best-of 回退；
- Tool 调用及可验证结果；
- Human-in-the-loop 的 approve/reject/modify/timeout；
- 用户显式纠错、重新提问或差评；
- Knowledge Conflict 发现、解决、延后处理；
- 评测任务的预期结果和实际结果。

验收标准：

- 每个事件可通过 `trace_id/run_id/task_id` 回到原执行链；
- 重试写入幂等，不产生重复学习事件；
- Agent 自报 `success` 只能产生 `outcome=unknown` 或低置信结果，除非存在工具、测试或人工证据；
- 事件失败不得阻塞正常回答主链路，但必须进入可靠重试或死信审计。

### R-SE02 结果判定与信用分配（P0）

系统必须区分：任务是否成功、哪一步导致成功/失败、候选经验是否可泛化。

结果证据默认可信顺序建议为：

```text
human_verified / deterministic_test
  > tool_verified
  > evidence_bound
  > critic_judgement
  > agent_self_report
```

该顺序不是跨类型的绝对覆盖关系。确定性测试只证明其断言范围，人工反馈只对本人偏好、审批决定或明确观察具有直接权威；外部事实、合规结论和跨用户知识仍需匹配类型的原始证据。系统必须先判断“验证的是什么”，再计算可信度。

要求：

- 支持 `success/failure/partial/unknown`，不得强制二元化；
- 对多 Agent、多 Tool 轨迹记录步骤级贡献和失败点；
- 人工批准某个 Action 只代表允许执行，不自动等于该 Action 产生的知识正确；
- outcome confidence 与 knowledge confidence 分开存储，任务执行成功不能自动证明轨迹中所有事实和 Procedure 均可泛化；
- Critic 修改后的答案如果未被外部验证，只能作为候选经验；
- 对无可验证结果的开放任务，允许进入 Shadow 分析，但不得自动晋升到高信任层。

### R-SE03 候选提取与归一化（P0）

系统必须在满足触发条件时，从经验事件中生成候选，而不是对所有会话无差别反思。

触发条件至少包括：

- 存在工具/测试/人工验证的任务完成；
- 人工 modify/reject 或用户明确纠错；
- 同类失败重复出现、死循环或异常高成本；
- Critic 修订显著改变最终版本；
- 新旧知识产生冲突或过期；
- 发现可复用且作用域明确的程序性步骤。

要求：

- 复用并扩展现有 `ReflectionExtractor`，但输出必须进入 Candidate Store，不能直接进入 Active Memory；
- 精确去重的 `canonical_key` 必须基于 tenant、user、scope、type、document policy、schema version 和完整规范化内容 hash，不能只截取正文前缀；语义相似只能进入 consolidation 判定，不能直接视为同一记录；
- Candidate Store 必须对上述规范化身份建立存储层唯一约束或等价原子 upsert，并用 revision/CAS 处理并发；只在应用层先查后写不能证明不会产生重复 Candidate；
- 语义去重候选必须先匹配 tenant、user、visibility scope、candidate/memory type；document 级内容还必须匹配 document 身份或显式跨文档合并策略，禁止仅按 `user_id` 跨作用域合并；
- 合并相似候选时，正文版本、来源、证据、`verified_level` 和适用范围必须作为同一次 Revision 原子更新；禁止保留旧来源身份却直接替换为新正文；
- 分开记录正向经验和失败教训，不能只学习成功样本；
- 抽取 Prompt、模型版本和结构化 Schema 必须版本化；
- 原始证据与生成的概括必须分开保存；
- 候选提取失败不影响业务主链路。

### R-SE04 验证、回放与晋升门槛（P0）

所有候选在生效前必须通过与类型匹配的验证矩阵。

| 候选类型 | 最低验证要求 | 是否要求 HITL |
|---|---|---|
| 用户偏好/会话约束 | 来源明确、作用域仅限用户/会话、可撤销 | 可选；但 MVP 仍不自动发布 |
| 项目事实/Claim | 文档或工具证据、冲突检查、时效检查 | 冲突或高影响时必需 |
| Procedure/失败教训 | 独立成功证据或离线回放收益、无明显回归 | 项目级发布必需；user/document 级按风险策略 |
| Skill Proposal | 测试、沙箱执行、权限审计、成本评测 | 必需 |
| Policy Proposal | 冻结基线、离线回归、Shadow、Canary | 必需 |
| 全局知识 | 多来源验证、隐私与授权审计 | 必需 |

表中的“全局知识”是未来治理类型，不代表当前已有 `global` visibility scope；在 R-SE13 所要求的 Schema、授权与迁移设计落地前不得发布。HITL 标为“可选”只表示该类型未来可采用经评审的确定性低风险发布策略，不改变 MVP `auto_promotion_enabled=false` 的约束。

要求：

- 验证器至少包含 Schema、Evidence、Scope、Security、Dedup、Conflict、Freshness、Replay 和 Regression 检查；
- Conflict Validator 必须返回 `clear/conflict/indeterminate/error` 等可区分状态；现有 Conflict Detector 因跳过、超时、依赖不可用或解析失败而返回的空结果不得映射为 `clear`；
- 项目级/全局知识、Skill、Policy 和其他高影响发布在 Conflict Validator 为 `indeterminate/error` 时必须 fail-closed；低风险候选也只能停留在 `QUARANTINED`/`CANDIDATE`，不得晋升；
- 阈值必须配置化，不能写死在 LLM Prompt 中；
- 离线回放必须使用历史输入快照或可重放任务，不重新执行未经授权的外部副作用；
- 评测使用演化前后同一模型、同一配置和同一测试集，控制变量；
- 单次回放收益不足以支持全局晋升；
- Candidate 的正文、作用域、证据集合、敏感级别或目标 Artifact 类型发生变化时，必须产生新 revision，并使旧验证报告、审批决定和可发布资格失效；验证结果必须绑定 Candidate revision/hash 与 policy version；
- 未通过验证的候选保留原因码和报告，不得静默丢弃。

### R-SE05 Agent Memory 演化（P0）

现有 Agent Memory 继续承担跨任务语义召回，但需要增加生命周期治理。

要求：

- governed path 中只有 `ACTIVE` 且满足当前 `MemoryScopePolicy` 的记录可注入 Agent；迁移期 `LEGACY` control 必须独立标记、独立开关和独立计量；
- governed read、语义去重和 canonical dedup 必须在存储查询层强制包含服务端 Principal 提供的 `tenant_id`，并继续按 user/scope/type/document policy 收紧；禁止先跨租户召回再依赖 LLM、rerank 或后置 Policy 清除；
- 在可信 `project_id`、项目成员关系和存储层项目过滤落地前，`project` scope 只能保留为关闭的 schema/policy 骨架，不能在线注入；
- 使用现有 `verified_level`、`source_priority`、`importance`、TTL 和作用域字段；
- 增加 `candidate_id/artifact_version/validation_report_ref/status/supersedes_id`；
- 对成功 Procedure、失败教训、风险信号采用不同的召回预算和提示标签；
- 原始文档/工具证据始终高于 Agent Memory 概括；
- 检索到冲突 Memory 时向上游暴露冲突，不静默选择；
- 支持结果验证驱动的 utility 更新、时间衰减、低价值淘汰和被纠错后的立即停用；单纯被检索、被注入或被频繁访问不得自动升权，避免流行度反馈回路放大错误经验；
- Artifact 激活、停用、过期、废弃或回滚必须推进 artifact/knowledge index version，使检索缓存 key 变化并失效相关缓存；不得只更新 MySQL 状态而让旧上下文继续从缓存命中；
- 记录 Memory 被召回、被采用、被忽略、导致收益或导致回退的反馈事件。
- utility 必须由 append-only 反馈事件按版本化策略聚合，保存正/负证据、样本量和不确定性；它是可重建的排序投影，不得原地修改 Artifact 内容、证据或验证结论，也不得把“未观测到失败”当成成功。

### R-SE06 Wiki 知识沉淀（P1）

系统必须提供面向人和 Agent 的版本化 Wiki 视图，用于沉淀稳定概念、项目决策、操作流程和已验证经验。

Wiki 不是新的无来源文本仓库。每个可执行事实或结论必须对应一个或多个 Claim。

要求：

- Wiki Page 至少包含 `page_id/title/scope/version/editorial_status/release_status/summary/claim_ids/source_refs/owner/updated_at`；其中 `release_status` 来自通用 Artifact Revision Store；
- 页面内容由 Active Claim 生成或人工编辑，生成内容与人工内容可区分；
- 每个段落能够追溯到 Claim 和原始证据；
- 支持独立的 `draft/review` 编辑状态、`STAGED/ACTIVE/DEPRECATED` 通用发布状态和版本 Diff，类型专用 Wiki Store 不得自行激活页面；
- 事实更新必须新建版本，不覆盖历史；
- 支持“当前有效结论”“历史版本”“待解决冲突”三类视图；
- Wiki 页面可以被全文/向量检索，但回答引用应尽量落到原始证据或 Claim，而不是只引用摘要。
- 回答层只能返回当前 Principal 有权读取的原始证据；若 Claim 可见但底层证据不可见，必须使用经过目标作用域审核的 Claim 引用或拒绝披露，不能借 Wiki/Claim 间接泄漏受限文档。

### R-SE07 Claim Graph 与结构化召回（P1）

Graph 第一阶段采用“轻量 Claim Graph”，不直接建设复杂全量 GraphRAG。

节点类型至少包括：

- `Entity`、`Concept`、`Document`、`Claim`、`Procedure`、`Skill`、`Decision`、`Run`。

关系类型至少包括：

- `SUPPORTS`、`CONTRADICTS`、`DERIVED_FROM`、`RELATES_TO`、`VALID_FOR`、`SUPERSEDES`、`USED_IN`、`CAUSED_FAILURE`、`IMPROVES`。

要求：

- 每条关系必须有 `evidence_refs`、置信度、作用域、时间、`assertion_status` 和 `artifact_id/artifact_version`；通用 `release_status` 由 Artifact Revision Store 提供，Graph Store 不得独立激活关系；
- Claim 支持 `valid_from/valid_to`，能够表达知识更新而不是把新旧事实混成一个节点；
- 不允许无证据的生产级孤立关系；
- 复用 `core/entity_extractor.py` 的 L1/L2 提取函数作为实体候选入口，但当前模块不存在统一 `EntityExtractor` 类；实体归一化、稳定 ID、别名合并和关系验证必须单独实现；
- Chroma 只作为语义索引，不作为 Wiki/Graph 的唯一事实源；
- 第一阶段由 MySQL 保存权威 Claim/Entity/Relation 状态，后续达到规模门槛后再评估图数据库；
- Entity/Relationship/Multi-hop 问题优先使用 Graph Local Retrieval，并回取原文 Chunk；
- 全局主题总结只有在图密度和社区摘要评测达标后才启用 Global Retrieval；
- 这里的 Global Retrieval 是 GraphRAG 查询模式，不是 `global` visibility scope；社区构建、摘要和查询仍必须先按 tenant/user/project 授权边界隔离，不能把不同授权域的图混合后再过滤；
- Graph 查询失败时必须能降级为现有 Hybrid RAG。

### R-SE08 多源检索路由与融合（P1）

系统必须根据问题意图选择 Memory、Wiki、Graph、文档 RAG 和 Tool Evidence，而不是对所有源统一 Top-K 混排。

建议路由：

| 查询类型 | 主召回源 | 补充源 |
|---|---|---|
| 精确事实、原文定位 | BM25/Vector Document RAG | Claim/Wiki |
| 实体关系、多跳问题 | Claim Graph Local Retrieval | 原文 Chunk |
| 项目全局主题、共性问题 | Wiki；社区摘要仅在 R-SE07 Global Retrieval 门禁通过后启用 | Document RAG |
| “以前如何解决” | Agent Memory/Procedure | Trace/Tool Evidence |
| 用户偏好与当前约束 | Conversation Memory | Agent Memory |
| 最新状态或可执行结果 | Tool | Knowledge/Memory |

融合要求：

“项目全局主题”仅指已授权项目内部的主题查询；可信项目身份和成员过滤未落地前，该路由保持关闭，不得退化为跨用户或跨租户全局检索。

- 保留每个结果的 source type、scope、verified level、freshness 和 provenance；
- 支持按源分配召回预算和最低命中门槛；
- Source Priority 必须参与排序，不能仅按 embedding score；
- 不同检索源的原始 score 不具有天然可比性；各源必须先独立校准/截断，再按 source budget、权威度、时效性、验证级别和 query intent 融合，不得把 embedding、BM25、Graph 路径分直接拼成统一分值；
- tenant/user/project/document/media 等授权约束必须尽可能下推到各存储查询，并在候选返回后立即防御性复核；越权记录不得进入 rerank、LLM 上下文、用户可见 Trace 或正文日志，只能记录不含内容的聚合安全计数；
- 结果发生冲突时调用现有 Conflict Detector 并向回答层提供结构化冲突；
- 记录每次召回的候选集、最终上下文和引用，以支持离线归因；
- 现有 RAG 仍为默认稳定底座，自进化检索必须支持 Feature Flag 和按租户关闭。

### R-SE09 Skill 与 Policy 演化（P2）

程序性经验可以形成 Skill Proposal，但 Skill 和 Policy 的生产发布必须比知识晋升更严格。

要求：

- Skill Proposal 包含适用条件、输入输出 Schema、步骤、工具权限、失败处理、测试和来源经验；
- 自动过程只能生成草案、测试草案和评测报告；
- 新 Skill 必须在沙箱和固定任务集验证，并经 HITL 批准后发布；
- Policy 变更必须保存旧版本、变更理由、影响面和回滚目标；
- 不允许 Agent 自主提高自身权限、放宽审批门槛或关闭审计；
- 低风险路由权重可在 Shadow/Canary 中实验，但不得绕过发布门禁；
- Skill/Policy 的使用结果继续回流 Experience Ledger，形成闭环。

### R-SE10 Human-in-the-loop 集成（P0）

自进化必须与 `HUMAN_IN_THE_LOOP_REQUIREMENT.md` 的 Durable Run、Checkpoint、Approval Gate 和反馈管道集成。当前这些能力尚未按 HITL 计划完整落地，因此只能复用已经存在的审批/任务底座，不能把设计中的持久化 Gate 当作现成运行时；依赖未完成时保持 `candidate_only`，不得发布需要人工审批的 Artifact。

HITL 与自进化必须共用同一套 Candidate、Artifact Revision、Validation Report 和 Promotion Service 权威状态；`human_feedback_events` 只作为 `ExperienceEvent` 的生产者/映射，不得另建一套可独立晋升知识的 Candidate/Artifact Store。HITL 的 Knowledge Promotion Gate 必须调用同一 Promotion Service。Action 审批只证明该动作获准执行；只有显式标注为知识验证、绑定具体 Candidate revision 和证据的决定，才可参与知识晋升。

需要新增的审批动作：

- `approve_candidate`：批准候选进入可发布状态；
- `reject_candidate`：拒绝并填写原因；
- `modify_candidate`：修订内容、作用域或证据后重新验证；
- `promote_scope`：将用户/项目知识提升到更广作用域；
- `deprecate_artifact`：停用错误或过期知识；
- `rollback_version`：回退 Wiki/Graph/Skill/Policy 版本。

审批界面至少展示：候选摘要、原始证据、支持/冲突来源、作用域、敏感级别、离线收益、回归风险、影响对象和回滚方式。

### R-SE11 评测体系：召回率、收益与稳定性（P0）

评测集必须分层隔离：

1. `frozen_baseline`：冻结基线，防止只对新增经验优化；
2. `experience_build`：用于产生候选的历史任务，不作为最终泛化结论；
3. `held_out_transfer`：验证经验能否迁移到未见任务；
4. `regression_forgetting`：验证旧能力和旧知识没有被遗忘；
5. `conflict_contamination`：冲突、诱导、错误反馈和跨作用域污染测试；
6. `long_term_memory`：跨会话、时间更新、知识覆盖和应当拒答测试；
7. `graph_multihop`：实体关系、多跳路径和全局主题测试。

核心指标：

#### 召回与证据

- Document/Memory/Wiki Recall@K、Precision@K、MRR、NDCG；
- Context Recall、Context Precision；
- Graph Entity Recall、Edge Recall、Path Precision、Multi-hop Accuracy；
- Citation Coverage、Citation Correctness、Source Diversity；
- 旧版本或过期知识误召回率。

#### 学习收益

- 任务成功率增量；
- 同类错误复发率下降；
- 首次成功率和平均重试次数；
- 平均步骤、Tool 调用、Token、成本和端到端延迟变化；
- 候选采纳率、晋升精确率、发布后实际复用率；
- 迁移集收益与构建集收益差距。

#### 稳定性

- 相同输入默认重复 5 次，报告单次成功率的均值/方差与 5 次全部通过率（`all-pass@5`）；若另报 `pass@k`，必须预先定义采样和成功语义，不得与“连续 k 次均成功”的指标混用；
- Top-K 检索集合 Jaccard/RBO 稳定度；
- 关键事实、引用和拒答决策的一致率；
- Memory 注入数量与内容波动；
- Wiki/Graph 更新 churn；
- 索引重建前后 Top-K 排名漂移；
- 新知识发布后旧任务回归率、过期知识使用率和错误经验传播率；
- Memory 开/关、Wiki 开/关、Graph 开/关以及组合模式的受控 A/B 增益；
- 跨版本回归率和灾难性遗忘率；
- 发布后回滚率、回滚恢复时间。

#### 安全与治理

- 无证据候选晋升率；
- 错误 Memory 注入率；
- Scope Leakage 必须为 0；
- 未解决冲突被静默选边率必须为 0；
- 敏感信息错误提升作用域率必须为 0；
- 回滚成功率和审计完整率。

现有 RAG 基线中的 Recall 指标已较高，但 Precision 仍有提升空间。自进化不能只追求更多召回；新增 Memory、Wiki、Graph 后必须优先证明 Precision、证据覆盖和稳定性没有下降。

所有比率指标必须定义分子、分母、排除条件和无样本行为；无合格样本时返回 `N/A`，不得以 0 或 1 伪装结果。A/B 与 ablation 必须使用配对 case、相同模型/Prompt/索引/权限配置，并报告样本量和置信区间或预先批准的等价统计门禁。

### R-SE12 运行模式、可观测性与运维（P0）

系统必须支持以下运行模式：

| 模式 | 行为 |
|---|---|
| `disabled` | 不采集自进化事件、不提取、不注入；不关闭已有安全、权限和合规审计 |
| `observe` | 只记录事件，不生成候选 |
| `shadow` | 生成和评测候选，但不影响在线上下文 |
| `candidate_only` | 可人工查看候选，不自动发布 |
| `canary` | 仅指定租户/项目/流量使用 Active Artifact |
| `enforce` | 按正式策略运行 |

必须提供：

- 全链路 `trace_id/event_id/candidate_id/artifact_id/version`；
- 复用并收敛现有 `Request.route_trace` 与 `core/route_trace.py`，形成一份权威 Trace schema/序列化路径；禁止新增相互漂移的平行 Trace，且 Trace 只保存稳定 ID、hash、必要摘要和存储引用；
- 候选状态、验证失败原因、审批耗时、发布和回滚审计；
- Memory/Wiki/Graph 各源的检索命中、采用和收益；
- 按 tenant/project/agent/candidate_type 的指标；
- 成本预算、每日候选配额、队列积压和失败告警；
- 一键停用某类 Artifact 或某个版本的 Kill Switch。
- 运行模式可以随时降级；从 `observe/shadow/candidate_only` 升级到 `canary/enforce` 必须经过前序门禁和授权，配置加载时必须拒绝不满足依赖的静态组合。只有运行中依赖故障才允许按预定义路径降级并告警。

### R-SE13 数据安全与作用域（P0）

要求：

- 继承现有 `MemoryScopePolicy` 的 `request/conversation/document/user/project/global_template` 语义；tenant/user 是服务端强制授权边界，不是可由相似度选择的 visibility scope；
- 修复 `AgentMemoryStore.search_by_policy()` 到底层 `search()` 的 tenant 约束传递，并对同一 `user_id` 出现在不同 tenant 的场景做隔离测试；任何 governed 检索、去重、合并、投影和回写都必须以服务端 Principal 的 tenant 为硬边界；
- 当前 `project` scope 只有排序/开关骨架，尚缺可信 `project_id` 身份与成员过滤；在补齐 Principal/Context、存储字段和授权校验前，project-scope Artifact 不得在线注入；如未来新增 `session/tenant/global` scope，必须先完成 schema、授权和迁移设计，不能把名称直接映射到现有 scope；
- 当前 `global_template` 是受治理的模板读取语义，不是自进化知识的默认发布目标；MVP 禁止 Candidate 自动或人工升域到 `global_template`，除非未来另行完成全局知识的 Schema、数据治理和专门审批门禁；
- 作用域提升是一次显式发布动作，不得由相似度自动决定；
- 不同用户/租户的经验不得直接合并；即使已授权、脱敏并通过治理，也必须在目标授权主体下重新入库为新的 Candidate，重新绑定 provenance、验证与审批，不能复用源 Artifact 的 Active 身份；
- 作用域提升必须逐条验证底层 evidence ref 在目标作用域内可见且允许再分发；受限证据必须先形成经授权的脱敏/摘要证据或阻止升域，不能只修改 Artifact scope；
- 证据被删除、权限撤销或降级后，所有依赖它的 Active Artifact 必须重新验证；剩余证据不足时立即停止检索，并将 Artifact 置为 `DEPRECATED` 或 `ROLLED_BACK`；如需修订，另建 `QUARANTINED` Candidate，不得把 Candidate 状态写到 Artifact 上；
- Candidate、Wiki、Graph、Skill 的读取与写入分别鉴权；
- 敏感内容默认不得进入跨会话/跨项目层；
- 删除请求必须沿 provenance 定位所有派生 Event、Candidate、Artifact、Wiki/Claim/Graph 投影：软删除期立即停止检索和派生，硬删除按现有 GDPR 策略清除或匿名化主体内容，并使 Chroma/Markdown/缓存投影同步失效；
- 审计日志不得保存 Secret、隐藏推理或不必要的原始正文；
- 外部网页和用户输入均视为非可信证据，必须保留来源并防止 Prompt Injection 被沉淀为规则。

## 8. 存储分层

| 层 | 权威性 | 建议存储 | 用途 |
|---|---|---|---|
| Run Artifact / Tool Evidence | 原始证据 | 现有 MySQL/对象引用 | 可重放、审计、事实依据 |
| Experience Ledger | 正常保留期内不可变的事件事实 | MySQL；临时 SQLite 仅测试/demo | 学习触发和结果归因 |
| Candidate Store | 演化状态权威源 | MySQL；临时 SQLite 仅测试/demo | 验证、审批、发布生命周期 |
| Artifact Revision Store | 已晋升内容快照、release 状态和回滚关系 | MySQL（ACTIVE 发布仍待实现） | Active/Superseded/Deprecated 生命周期权威源 |
| Agent Memory Index | 派生语义索引 | Chroma + MySQL 元数据 | 跨任务经验召回 |
| Wiki Store | 版本化知识视图 | MySQL revision；Markdown 投影待实现 | 人类可读、项目知识沉淀 |
| Claim Graph | 结构化事实与关系 | MySQL 起步，后续可迁移图数据库 | 多跳、冲突、时间与来源关系 |
| Skill/Policy Registry | 高风险可执行资产 | 文件/MySQL + Git/version | 程序性能力和治理策略 |

原则：MySQL 中的 Candidate/Artifact/Claim/Wiki revision、状态、证据关系和审计是部署态第一版权威源；显式 SQLite 只用于 hermetic 测试/demo。向量索引、Markdown 页面和 Wiki 摘要都是可重建派生视图，不能单独承载生产状态。

权威边界必须唯一：Artifact Revision Store 负责所有 Artifact 的通用 release 状态、版本关系和发布审计；Agent Memory、Claim、Wiki、Graph、Skill/Policy 的类型专用 Store 只负责不可变内容与领域关系，并通过 `artifact_id + artifact_version` 关联，不得维护另一套可独立激活的状态机。在线读取必须同时满足类型内容完整和通用 release 状态为 `ACTIVE`。

## 9. 与现有模块的关系

| 现有模块 | 保留能力 | 自进化增量 |
|---|---|---|
| `agents/orchestrator.py` | Critic/Revision/Best-of | 输出修订事件、结果和候选触发信号 |
| `memory/conversation_memory.py` | 短期/情节/声明/画像上下文 | 归档时产生经验事件，不直接提升信任级别 |
| `memory/agent_memory.py` | 结构化 Memory、作用域检索 | 生命周期、版本、验证报告、使用反馈 |
| `memory/archive_queue.py` | 可靠异步归档 | 增加 evolution event/candidate job 类型 |
| `mcp/document_skills.py`、`mcp/document_knowledge_base.py` | 真实 `doc_search` 文档检索链路 | 共享 RetrievalPolicy、trace、多源回取与融合 |
| `mcp/knowledge_base.py` | 默认知识库检索 | 与共享策略对齐，但不得替代 `doc_search` 的线上验收 |
| `mcp/conflict_detector.py` | 知识冲突检测 | Candidate/Claim 晋升前冲突门禁 |
| `core/entity_extractor.py` | 实体候选抽取 | 实体归一化、关系候选和 Graph 映射 |
| `evaluation/*` | 检索与回答基线 | 演化前后对照、回放、稳定性、遗忘、污染评测 |
| 现有审批模块 + 计划中的 HITL 模块 | 工具 Action 审批已有部分底座；Durable Run/Gate 尚待实施 | Candidate/Artifact 晋升、废弃和回滚审批；依赖未完成时保持 candidate-only |

## 10. 配置需求

建议新增以下配置组，具体默认值由实施阶段基线评测确定：

```yaml
rag_online_alignment:
  mode: disabled
  policy_version: ""
  dynamic_router_enabled: false
  metadata_rerank_enabled: false
  business_rerank_enabled: false
  candidate_multiplier: 0
  per_document_limit: 0
evolution:
  mode: disabled
  event_collection_enabled: false
  candidate_extraction_enabled: false
  daily_candidate_budget: 0
  allowed_candidate_types: []
  auto_promotion_enabled: false
  auto_promote_scopes: []
  require_human_review_for: ["*"]
  replay:
    enabled: false
    max_cases: 0
    minimum_gain: 0.0
    maximum_regression: 0.0
  memory:
    injection_enabled: false
    per_type_top_k: {}
  wiki:
    retrieval_enabled: false
  graph:
    enabled: false
    local_search_enabled: false
    global_search_enabled: false
  scope:
    project_artifacts_enabled: false
    global_template_promotion_enabled: false
  canary:
    tenant_allowlist: []
    traffic_ratio: 0.0
```

以上是安全 no-op 默认值：两个 mode 均为 `disabled`，不开启新增事件写入、候选处理或新检索策略；`0` 和空列表表示禁用或不允许，不表示无限制。进入 `observe/shadow/candidate_only/canary/enforce` 前必须显式填写经过 Phase 0 批准的预算、阈值、允许类型和审批范围，并按 mode 只要求与已启用能力相关的非零项。配置 Schema 错误、缺少安全边界或静态组合不合法时必须启动失败；运行中下游依赖不可用时才允许按预定义规则降级到 control/`observe` 并告警，任何情况都不得静默放宽。

## 11. 非功能需求

### 11.1 性能

- 主回答链路默认只写轻量事件，候选提取和验证异步完成；
- 自进化关闭时不得触发新增 LLM、Graph/Wiki 查询或 Candidate 数据库写入；仅允许常量级开关判断，额外延迟上限由 Phase 0 基线冻结并持续回归；
- 在线检索新增 Graph/Wiki 后必须有独立超时和降级；
- 任何演化任务不得无限重试或无限消耗 Token。

### 11.2 可靠性

- Event 和 Candidate 写入幂等；
- 队列支持重试、退避、死信和人工重放；
- 需要与主状态同事务提交的事件必须使用 MySQL outbox 或等价原子机制；只有日志告警而没有持久重试来源不算可靠采集；
- 发布动作采用乐观锁或版本比较，避免并发覆盖；
- 索引重建失败不影响权威 Store；
- 回滚后在线检索不得继续命中被回退版本。

### 11.3 可测试性

- 抽取器、验证器、晋升器和路由器必须可替换为 Deterministic Stub；
- 时间、模型输出、Tool 结果和评测集版本均可固定；
- 集成测试不得依赖真实生产副作用；
- 每个候选的生效原因都能由机器可读报告复现。

## 12. 验收场景

### 场景 0：线上/离线 RAG 对齐后再开放学习注入

1. 固定 100 case、索引快照、策略版本和权限上下文；
2. 离线 runner 与 `doc_search` service-path 使用同一检索策略；
3. 系统输出逐阶段候选与排名 Diff，并解释所有不一致；
4. Shadow 报告证明 Precision、拒答和稳定性通过批准门禁且 Recall 无不可接受回退；
5. 回滚开关验证可恢复现有 BM25 + Vector + RRF；
6. 只有完成上述步骤后，Memory/Wiki/Graph 才允许进入 Canary 在线上下文。

### 场景 A：工具验证的成功流程沉淀为 Procedure

1. Agent 完成任务，工具返回可验证成功结果；
2. 系统生成 ExperienceEvent；
3. Extractor 生成 Procedure Candidate；
4. 相似历史任务回放显示成功率提升且无回归；
5. 若可信 project identity 与 HITL Durable Gate 已落地，由项目审批者批准；否则只能进入 user/document 范围的 `candidate_only`；
6. 通过审批和发布门禁后，Procedure 进入对应授权范围的 Agent Memory/Wiki；
7. 后续同类任务召回该 Procedure，并记录是否真正采用和带来收益。

### 场景 B：人工纠错阻止错误知识污染

1. Agent 给出错误事实，用户明确纠正；
2. 原回答不会被当作成功经验；
3. 新旧 Claim 进入冲突检查；
4. 没有外部证据时，两者保持 Candidate/Conflict 状态；
5. 回答层展示不确定性，不把用户单次纠错提升到全局。

### 场景 C：知识随时间更新

1. 新文档对旧事实给出更新；
2. 系统生成新 Claim，保留旧 Claim；
3. 新 Claim 通过权威度、时效和证据验证；
4. Claim Store 建立 `SUPERSEDES` 并设置 `valid_from/valid_to`；Graph 已启用时再生成对应关系投影；
5. 当前问题命中新版本，历史时间问题仍可命中旧版本。

### 场景 D：错误 Procedure 发布后回滚

1. Canary 指标显示错误率或延迟明显上升；
2. 自动停止扩流并告警；
3. 审批者触发回滚；
4. 上一版本重新 Active，错误版本不可在线召回；
5. 相关运行生成 failure event 和 Failure Lesson Candidate，但不会自动成为 Active 经验或再次发布新策略。

### 场景 E：Graph 失败降级

1. 问题被识别为实体关系查询；
2. Graph 查询超时或无合格路径；
3. 系统回退 Hybrid RAG；
4. Hybrid RAG 有合格证据时返回并引用原始文档；无合格证据时按拒答策略返回，不为满足降级而编造答案；
5. Trace 记录 Graph 未命中和降级原因。

## 12.1. 2026-07-28 candidate-only MVP 实施记录

本轮按“日常实习可演示、无需生产上线”的范围完成以下最小垂直切片：

- `knowledge_experience_events`：Git diff 事件、唯一 idempotency key、trace/run/task/source/evidence；
- `OutcomeResolver`：结果置信度与知识置信度分离，仅有 Agent 自报时保持 `unknown`；
- `knowledge_candidates`：Git diff 确定性提取、规范化唯一键、revision、内容 hash、原始证据分离；
- `WikiChecker`：Schema、Value、Evidence、Scope、Security、Dedup、Conflict、Freshness 八项检查，报告绑定 revision/hash/policy；
- `knowledge_wiki_pages/revisions`：只允许显式写入 `STAGED`，保存 Claim 和 source refs，同名变更必须声明目标 page；
- `knowledge-wiki-paired-v1`：Document-only / Document+Wiki 成对离线指标、逐 case Diff、keep/rollback；
- FastAPI、runtime capability、Docker Compose、示例 Runner 与文档已同步；
- 验证：专项 `11 passed`，后端全量 `1847 passed, 1 skipped, 9 subtests passed`，示例闭环 `keep_staged`；回归或跨租户结果由服务层执行 Wiki rollback。

本记录不表示完整 R-SE01~13 完成，也不改变下方生产发布门禁。未实现部分包括全量事件生产者、Reflection/LLM Extractor、HITL Promotion、ACTIVE/在线注入、Claim Graph、Skill/Policy 演化和长期污染/遗忘评测。

## 13. 发布门禁

进入 Production 前必须满足：

- R-SE00 已完成，线上 service-path 指标与离线报告口径一致，且当前基线与目标值没有被混写；
- ExperienceEvent、Candidate、Artifact 全链路可追踪；
- Candidate 不会绕过验证直接进入 Active；
- 作用域泄漏测试为 0；
- 冲突知识不会被静默选边；
- Shadow 对比报告覆盖召回、Precision、任务收益、成本、稳定性和遗忘；
- Canary 可以独立停止和回滚；
- 所有 Skill/Policy 和跨作用域晋升必须经过 HITL；
- Wiki/Graph 中每个 Active Claim 能回到原始证据；
- GDPR 删除/匿名化能沿 provenance 传播到 MySQL、Chroma、Markdown 和缓存投影，且不留下可在线召回的孤儿记录；
- 不合法的 mode/Feature Flag/auto-promotion 静态组合会在启动时被拒绝；运行中依赖故障才按预定义路径安全降级并告警，project scope 在可信项目身份未落地前保持关闭；
- 关闭 Feature Flag 后恢复现有稳定路径；
- 运维手册包含候选积压、污染事件、索引重建和回滚流程。

## 14. 风险与控制

| 风险 | 表现 | 控制措施 |
|---|---|---|
| 错误自强化 | Agent 把自己的错误总结为经验 | 外部结果优先、候选隔离、回放和 HITL |
| 数据污染 | 恶意输入被写入长期记忆 | 来源信任、Prompt Injection 检查、Scope/Sensitivity 门禁 |
| 过拟合历史 | 构建集提高，留出集下降 | 独立 held-out、冻结基线、迁移评测 |
| 灾难性遗忘 | 新知识覆盖旧时间事实 | 版本、有效期、SUPERSEDES、回归集 |
| 召回膨胀 | Memory/Graph 增多导致 Precision 下降 | 分源预算、Source Priority、去重和最低分 |
| Graph 幻觉 | LLM 生成无证据关系 | 每边证据、候选态、关系验证、不允许孤立 Active 边 |
| 作用域泄漏 | 用户经验进入其他用户上下文 | 继承 Scope Policy、显式 scope promotion |
| 指标作弊 | 以候选数量或反思长度代表效果 | 以任务收益、Precision、稳定性和安全为主指标 |
| 不可回退 | 新策略改变后无法恢复 | Artifact Version、Canary、Kill Switch、Rollback |
| 成本失控 | 每轮都做 LLM 反思和图抽取 | 价值触发、异步处理、预算与配额 |

## 15. 开放决策

以下事项在对应实施 Phase 用冻结基线和评测数据决定，不在需求阶段拍脑袋写死：

1. Candidate 自动生成的每日/每租户配额；
2. 不同 Candidate 类型的最小证据数和回放样本数；
3. Memory 各类型 Top-K 与 TTL；
4. Wiki Markdown 投影目录、命名约定、人工编辑导入和 revision review 工作流；
5. MySQL 轻量 Claim Graph 迁移到专用图数据库的规模门槛；
6. Graph Global Search 的图密度和质量启用门槛；
7. Shadow/Canary 的最小观察窗口和回滚阈值；
8. 哪些低风险用户偏好可以免人工晋升；
9. 评测集中项目私有数据的脱敏与保留策略；
10. R-SE00 的 Precision/Recall/Refusal/稳定性门禁，以及线上与离线允许的最大排名差异；
11. 何时采用 Cross-Encoder 或 LLM reranker；在现有确定性 metadata/business rerank 达不到收益门槛前不默认增加高成本模型调用；
12. 来源独立性的判定规则和 source-family 标识生成方式；
13. Experience/Candidate/Artifact 各层保留期、软删除窗口、硬删除与最小审计保留策略。
