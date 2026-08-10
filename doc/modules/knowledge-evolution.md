# 知识自更新闭环

日期：2026-07-28

本文档说明 DocFlow 面向日常实习演示落地的“知识提取—规范校验—效果验证”闭环。当前能力运行在 `candidate_only` / `demo` 模式，不依赖 SAG 通过生产发布门禁，也不会把候选知识自动注入在线 Agent Memory。

## 1. 已落地链路

```text
Git diff + 可验证结果
  -> ExperienceEvent（append-only、idempotency_key、trace/run/task 回链）
  -> OutcomeResolver（结果置信度与知识置信度分离）
  -> GitDiffKnowledgeExtractor
  -> versioned Knowledge Candidate
  -> WikiChecker
       Schema / Value / Evidence / Scope
       Security / Dedup / Conflict / Freshness
  -> STAGED Wiki Revision（Claim + source_refs）
  -> Document-only vs Document+Wiki paired eval
  -> keep_staged 或 rollback
```

核心代码：

- `knowledge_evolution/models.py`：事件、候选、校验与评测契约；
- `knowledge_evolution/store.py`：关系型权威 Store；Docker 使用 MySQL，单测使用显式临时 SQLite；
- `knowledge_evolution/extractor.py`：证据优先的 Outcome Resolver 与确定性 Git diff 提取器；
- `knowledge_evolution/checker.py`：Wiki Checker；
- `knowledge_evolution/evaluator.py`：独立 Wiki 检索与成对离线评测；
- `knowledge_evolution/service.py`：端到端编排；
- `api/knowledge_evolution_routes.py`：认证 API；
- `scripts/run_knowledge_evolution_demo.py`：可复现演示入口。

## 2. 权威数据与状态

| 表 | 用途 | 关键约束 |
|---|---|---|
| `knowledge_experience_events` | 经验事件账本 | `idempotency_key` 唯一；保留 trace/run/task/source/evidence |
| `knowledge_candidates` | 候选知识 revision | `(candidate_id, revision)` 主键；`canonical_key` 唯一 |
| `knowledge_validation_reports` | Checker 报告 | 绑定 candidate revision、content hash 和 policy version |
| `knowledge_wiki_pages` | Wiki 页面当前指针 | tenant + scope + slug 唯一 |
| `knowledge_wiki_revisions` | 不可变 Wiki revision | 绑定 Candidate、Claim 和 source refs |
| `knowledge_eval_runs` | 成对评测与决策 | 冻结 dataset hash、两臂指标、逐 case Diff 和 reason code |

状态流：

```text
CANDIDATE -> VALIDATED -> STAGED
          -> QUARANTINED
STAGED -> DEPRECATED（离线评测回归或显式回滚）
```

当前没有自动 `ACTIVE`。修改 Candidate 内容、证据或目标页面时必须创建新 revision，旧 Validation Report 不再满足新 revision 的 staging 条件。

## 3. 提取与结果判定

`OutcomeResolver` 的默认可信顺序为：

```text
human_verified
  > deterministic_test
  > tool_verified
  > evidence_bound
  > critic_judgement
  > agent_self_report
```

仅有 `agent_self_report` 时，即使 Agent 声明成功，事件也保持 `outcome=unknown`，不会生成 Candidate。确定性提取器当前支持：

- Markdown/RST/TXT：按新增标题分组抽取稳定事实、决策或流程；
- Python：只提取新增类、函数、环境变量和有意义注释，不保存整段代码；
- YAML/TOML：只提取新增配置键，不保存配置值，降低密钥进入 Candidate 的风险；
- lock 文件和低信息变更：不生成 Candidate。

这是无需外部模型即可复现的 MVP。未来可以增加 LLM Extractor，但输出仍必须进入同一 Candidate Store 和 Checker。

## 4. Wiki Checker

Checker 对每个 revision 生成结构化 reason code：

| 检查 | 失败示例 | 处理 |
|---|---|---|
| Schema / Value | 空标题、内容过短、生成文件 | `FAILED` |
| Evidence | 没有可验证引用 | `FAILED` |
| Scope | tenant/scope 不完整 | `FAILED` |
| Security | API key、密码、Private Key | `FAILED` |
| Dedup | 缺少规范化身份 | `FAILED` |
| Conflict | 同 scope 同标题内容不同且未声明 revision target | `QUARANTINED` |
| Freshness | 来源不可重放或时间无效 | `QUARANTINED` |

同名页面更新必须显式携带 `target_page_id`，防止新内容静默覆盖旧结论。

## 5. Wiki 与评测边界

- Wiki 是独立派生层，不替换原始 Document Chunk；
- 每个 Wiki revision 保存 Claim 和 `source_refs`；
- `search_wiki()` 强制 tenant 过滤，并只检索 `STAGED/ACTIVE`；当前项目只产生 `STAGED`；
- `DocumentWikiRetriever` 在评测时融合 Document 与 Wiki，但不会修改在线 `doc_search`；
- `knowledge-wiki-paired-v1` 使用同一 case 对比两臂 Recall@K、Precision@K、MRR、NDCG、引用正确率、P95 和 scope leakage；
- 门禁失败返回 `rollback`，`KnowledgeEvolutionService` 会以 `expected_revision` 锁定被评测版本，并在同一闭环中把它标为 `DEPRECATED`；若页面已被更新则 fail-closed，不误回滚新版本。Runner 不需要另行补偿。

## 6. API

所有端点复用 DocFlow `Principal`，tenant/user 由认证上下文绑定：

| Method | Path | 作用 |
|---|---|---|
| `POST` | `/knowledge-evolution/git-diff` | 写入事件、判定结果、抽取并校验 Candidate |
| `GET` | `/knowledge-evolution/candidates` | 查询当前租户最新 Candidate revision |
| `POST` | `/knowledge-evolution/candidates/{id}/stage` | 显式把已通过校验的 revision 写入 STAGED Wiki |
| `GET` | `/knowledge-evolution/wiki/search` | 检索当前租户的实验 Wiki |

## 7. 配置与 Docker

```env
AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED=1
AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED=1
AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED=1
AGENT_EVOLUTION_MODE=candidate_only
AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED=0
```

`AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED=1` 只表示允许 `VALIDATED -> STAGED`，不表示在线发布。代码在没有 mode 配置时 fail-closed 为 `disabled`；开发 Compose 使用 `demo`，主 Compose 显式默认 `candidate_only`。任一依赖 flag 关闭时 API 返回 degraded/503。`HITL_KNOWLEDGE_PROMOTION_ENABLED`、自动晋升和在线 Wiki 注入继续关闭。

## 8. 本地演示

```powershell
python scripts/run_knowledge_evolution_demo.py
```

默认读取：

- `examples/knowledge_evolution/change.diff`
- `examples/knowledge_evolution/eval.json`

输出：

- `reports/knowledge_evolution_demo.json`
- `reports/knowledge_evolution_demo.md`

Runner 默认使用独立 SQLite 演示库。传入 `--backend configured` 时复用 Docker/MySQL 关系层。

## 9. 当前未做

- 未把所有 Agent/Tool/HITL 运行事件自动接入 Experience Ledger；当前入口是 Git diff API/CLI；
- 未把 `ReflectionExtractor` 或 LLM 抽取器接入该链路；
- 未实现人工审批 UI 和知识 `ACTIVE` 发布；
- 未把 Wiki 融入在线 `doc_search`；
- 未实现 Claim Graph、Skill/Policy 自更新、长期稳定性和遗忘评测；
- SAG 四臂结果仍只用于独立检索评估，不构成本闭环的发布前置条件。
