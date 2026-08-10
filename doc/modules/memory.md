# Memory 与会话管理

日期：2026-08-08（更新：租户全链路隔离 + 版本化更新 + 统一生命周期）

本文档详解 DocFlow 的 Memory 体系，包括四层记忆架构（Redis 热缓存 + MySQL 权威存储 + ChromaDB 情景卡片 + Agent Memory）、归档价值判断、两级压缩、EpisodicCard 卡片化、ArchiveQueue 可靠队列、以及 MemoryScopePolicy 作用域策略。

> 术语定义见 `doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md`。
> 质量层需求见 `doc/requirements/MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md`（R-MDQ01~R-MDQ05）。
> 简化与三策略对齐方案见 `doc/requirements/MEMORY_SIMPLIFICATION_REQUIREMENT.md` 和 `doc/plans/MEMORY_SIMPLIFICATION_PLAN.md`（2026-06-26 已完成实施）。

---

## 一、模块职责

Memory 体系负责在对话过程中保存和检索有价值的信息，让 Agent 具备跨会话的记忆能力。

核心文件：

| 文件 | 职责 |
|---|---|
| `memory/conversation_memory.py` | 短期记忆（Redis + MySQL）+ 长期记忆-情景/画像（ChromaDB）+ 陈述性记忆 |
| `memory/agent_memory.py` | Agent Memory 长期记忆（ChromaDB，跨 Agent 协作） |
| `memory/declarative_memory.py` | 陈述性长期记忆（确定性 KV 存储，零召回误差） |
| `memory/scope_policy.py` | 作用域策略控制 |
| `memory/namespace.py` | 统一 Redis key / ChromaDB collection namespace，默认 `harness-v1` |
| `agents/harness/memory_migration.py` | 白名单迁移决策与 HMAC 签名 MigrationManifest |
| `memory/session_log.py` | MySQL 消息权威存储 + session_cards 回合摘要 + memory_archive_job 归档队列 |
| `memory/archive_queue.py` | ✅ 可靠归档任务队列（Phase I: R-MDQ05，替代 asyncio.create_task） |
| `memory/compaction_pipeline.py` | ✅ 统一压缩管线（Phase S2 已完成） |
| `memory/eviction_policy.py` | ✅ 分区淘汰策略（Phase S3 已完成） |
| `memory/lifecycle.py` | ACTIVE、superseded、deprecated、soft-deleted 的共享判定与转换规则 |
| `memory/config.py` | 压缩、保留、保护和维护阈值的单一配置源 |
| `memory/maintenance.py` | 维护 Worker；协调软淘汰与延迟硬删除 |
| `agents/context_builder.py` | 上下文窗口压缩器 |
| `agents/memory_manager.py` | 🗑️ 已删除（Phase S1）— 同名混淆，功能已由上述模块覆盖 |
| `core/tool_result_store.py` | 工具结果持久化（请求级强隔离） |

---

## 二、四级记忆架构

对齐认知模型的四层记忆体系：

| 层级 | 存储 | 生命周期 | 检索方式 | 误差 |
|------|------|---------|---------|------|
| **工作记忆** | Context Window（不持久化） | 推理结束消失 | LLM 直接可见 | 零误差 |
| **短期记忆-热缓存** | Redis（session 消息） | session 内跨轮，24h TTL，可丢失 | 直接拼入 context | 零召回误差 |
| **短期记忆-权威存储** | MySQL `session_message_log` | 持久化，不依赖 TTL | `get_context()` 恢复链路 | 零召回误差 |
| **长期记忆-情景** | ChromaDB `<namespace>__episodic`（EpisodicCard 卡片） | 跨 session 持久 | 语义向量检索 | 有召回 trade-off |
| **长期记忆-画像** | ChromaDB `<namespace>__user_profile` | 跨 session 持久 | 语义向量检索 | 有召回 trade-off |

> 设计原则：**Redis = 热缓存（可丢失），MySQL = 权威存储（不可丢），ChromaDB = 语义检索（可重建）**。
> 短期记忆三级恢复链路：Redis → MySQL → ChromaDB episodic。恢复成功后回填 Redis。

> 注：工作记忆 = 每次 LLM 调用前组装 = system_prompt + 短期记忆 + 检索到的长期记忆 + 工具结果。由调用方负责组装，不在本模块持久化。`MemoryContext.to_prompt_text()` 按 陈述性事实 > Agent Memory > 摘要 > 情景 > 画像 > 短期对话 的优先级注入 prompt。

### 2.1. Harness namespace 与迁移边界

`DOCFLOW_MEMORY_NAMESPACE` 默认是 `harness-v1`。Redis key 形如 `harness-v1:<原 key>`，ChromaDB collection 形如 `harness-v1__episodic`、`harness-v1__agent_memory` 和 `harness-v1__documents`。新 Runtime 只通过 `memory.namespace` 构造名称，不读取未加 namespace 的历史数据。

升级不做历史数据全量复制：具备 owner/scope/source/schema/verified_at 的已验证事实、用户偏好、批准制品和审计记录可列入签名 MigrationManifest；文档向量与派生索引从权威源重建；scratchpad、reflection、hidden reasoning、缓存与旧 checkpoint 拒绝迁移。Manifest 生成不会自动删除源数据，物理清理必须在备份、审批和负向读取验证后另行执行。

---

## 三、Agent Memory 写入

ReAct 循环中，每轮工具执行后自动写入 Agent Memory：

```text
工具执行 → 生成 observation → 满足写入条件 → 写入 agent_memory
```

写入条件：

- 工具结果包含有效文本
- observation 长度超过阈值
- 不在排除列表（如纯格式确认消息）

写入内容：工具名称 + 关键发现摘要 + 元数据（`request_id`、`user_id`、`conv_id`、`tenant_id`）。

---

## 四、Agent Memory 检索

后续对话中，`agent_memory_search` 工具按语义检索相关记忆，注入当前上下文：

```text
当前用户 query
  → 语义向量检索（ChromaDB <namespace>__agent_memory collection）
  → metadata filter: tenant_id, user_id, visibility_scope, memory_type, entity_id/doc_id
  → principal + lifecycle 二次校验（防御后端漏过滤）
  → Top-K 记忆片段
  → 注入 system prompt 或上下文
```

检索支持 metadata 过滤：`tenant_id`、`user_id`、`conv_id`、`session_key`、`doc_id`。

---

## 五、MemoryScopePolicy

`core/memory_scope_policy.py` 控制记忆的可见范围。

### 5.1. 作用域维度

| 维度 | 说明 |
|---|---|
| `tenant_id` | 租户级隔离（默认必须） |
| `user_id` | 用户级隔离 |
| `conv_id` | 会话级隔离 |
| `doc_id` | 文档级隔离 |
| `visibility_scope` | 跨会话复用控制 |

### 5.2. 策略开关

默认 `MEMORY_SCOPE_POLICY_ENABLED=1`（R-MA11 后默认启用）。开启后：

- `visibility_scope` 控制同文档跨会话召回
- user-scope 低预算注入
- 权限边界、来源字段和召回策略明确区分

### 5.3. 与 ToolResultStore 的区别

关键口径：

| 维度 | ToolResultStore | Agent Memory |
|---|---|---|
| 隔离级别 | 请求级强隔离 | 可配置的跨会话复用 |
| 访问方式 | `read_tool_result(ref=...)` | `agent_memory_search` |
| 身份绑定 | Principal/context 强绑定 | Principal/context 读取时绑定 |
| TTL | 可配置 | 长期存储 |

---

## 六、可信等级

Agent Memory 支持四级可信等级（`VerifiedLevel`）：

| 等级 | 含义 | 示例 |
|---|---|---|
| `verified` | 已验证的事实 | 用户确认的信息 |
| `observed` | 工具观察结果 | 文档解析输出 |
| `inferred` | LLM 推断结论 | 摘要生成的内容 |
| `speculative` | 推测性内容 | 未经验证的假设 |

检索时可按 `source_priority` 排序，优先返回高可信等级的记忆。

---

## 七、三策略记忆管理

DocFlow 的记忆管理按三策略框架组织（详见 `MEMORY_SIMPLIFICATION_REQUIREMENT.md`），已通过 `MEMORY_SIMPLIFICATION_PLAN.md` 的 6 个 Phase 全部实施。

### 7.1 更新策略 — 解决信息冲突和过时（✅ 已实施）

- **Scope-safe 语义去重**：只在相同 `tenant_id + user_id + visibility_scope + memory_type + entity_id/doc_id` 中合并，禁止跨租户候选参与。
- **版本化事实更新**：同一 `entity_id` 的新事实创建新记录；旧记录保留为 `status=superseded`，并通过 `version`、`supersedes_id`、`valid_from/valid_to` 串联历史。
- **统一状态过滤**：deprecated、superseded、soft-deleted、已淘汰和未受保护的到期记录都不会进入召回结果。

### 7.2 压缩策略 — 解决记忆冗余和 context 膨胀（✅ 已实施）

- **CompactionPipeline**（`memory/compaction_pipeline.py`）：统一压缩入口，三级互不重叠：
  - Level A：消息窗口滑动（> 12 条触发，纯规则）
  - Level B：LLM 摘要 → episodic + Redis summary（默认 ≥ 12 条触发）
  - Level C：会话归档 → AgentMemoryStore（外部显式调用）

### 7.3 淘汰策略 — 解决存储膨胀和检索质量退化（✅ 已实施）

- **EvictionPolicy**（`memory/eviction_policy.py`）：分区淘汰，三种策略组合：
  - TTL 过期：所有 collection，只由策略层判断并标记 `status=soft_deleted` 与 `evicted_at`
  - LRU 淘汰：episodic 按 `last_retrieved_at` 淘汰，每用户上限 100 条
  - 保护条件：`importance >= 0.8`、`manual_confirmed`、`human_verified` 或 `legal_hold` 跳过 TTL、LRU 和硬删除
  - `MemoryMaintenanceWorker → EvictionPolicy` 在默认 30 天保留期后执行物理删除；Store 不再自行清 TTL

### 7.4 去重与 TTL（已增强）

- **去重**：双层去重——语义检索（相似度 > 0.85）优先，精确 hash（canonical_key）兜底
- **TTL**：`MemoryConfig.agent_memory_ttl_hours`（环境变量 `AGENT_MEMORY_DEFAULT_TTL_HOURS`，默认 72h）控制 Agent Memory 有效期

---

## 八、会话管理

### 8.1 短期记忆（热缓存 + 权威存储）

Redis 保存当前会话的最近 N 条消息作为热缓存（24h TTL，可丢失）。
MySQL `session_message_log` 保存每轮消息的权威副本（不依赖 TTL）。

短期记忆三级恢复链路：
```
get_context() 构建短期记忆时：
  1. 读 Redis（热缓存，零延迟）
  2. Redis 为空 → 读 MySQL session_message_log（权威存储）
  3. MySQL 为空 → 读 ChromaDB episodic（同 conv_id 摘要）
  4. 恢复成功 → 回填 Redis（重建热缓存）
```

### 8.2 归档价值判断（Phase F: R-MDQ02）

`archive_session_to_agent_memory()` 使用 4 层判断：
1. **规则过滤**：纯问候/确认/告别会话直接跳过
2. **幂等检查**：已归档会话跳过
3. **LLM 价值评分**：评分 < 0.3 跳过
4. **LLM 提取关键结论**：写入 Agent Memory（findings + decisions + risks）

### 8.3 两级压缩（Phase G: R-MDQ03）

| 级别 | 触发条件 | 输出 | 存储 |
|------|---------|------|------|
| Level A 回合摘要 | 消息数 ≥ 8（TURN_SUMMARY_AT） | 纯规则提取（不调 LLM） | MySQL `session_cards` |
| Level B 滚动压缩 | 消息数 ≥ 12（STM_COMPRESS_AT） | LLM 摘要 + 保留最近 5 条 | Redis summary + ChromaDB episodic |

### 8.4 情景记忆卡片化（Phase H: R-MDQ04）

ChromaDB `<namespace>__episodic` collection 存储结构化 `EpisodicCard`：
- `documents` 字段只含 summary + key_points（纯语义内容）
- 原文通过 `source_message_range` 从 MySQL 按需回查
- metadata 含 `card_type`、`key_points`、`entities`、`importance`

### 8.5 归档任务队列（Phase I: R-MDQ05）

`memory/archive_queue.py` — `ArchiveQueue` 类：
- 任务持久化到 MySQL `memory_archive_job` 表，并携带 `tenant_id`
- 后台定时扫描（默认 30s），失败自动重试（最多 3 次）
- `ARCHIVE_QUEUE_ENABLED=0` 可降级为旧 `asyncio.create_task` 模式

---

## 九、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MEMORY_SCOPE_POLICY_ENABLED` | 1 | 作用域策略开关（R-MA11 后默认启用） |
| `AGENT_MEMORY_AUTO_INJECT` | 1 | Agent Memory 自动注入开关 |
| `AGENT_MEMORY_INJECT_TOP_K` | 3 | 每次注入的最大记忆条数 |
| `AGENT_MEMORY_INJECT_MIN_SCORE` | 0.75 | ✅ 注入相似度下限阈值（Phase S5 已完成） |
| `AGENT_MEMORY_DEFAULT_TTL_HOURS` | 72 | Agent Memory 默认 TTL（小时） |
| `STM_COMPRESS_AT` | 12 | ✅ 触发滚动压缩的短期记忆条数阈值（Phase G: 15→12） |
| `TURN_SUMMARY_AT` | 8 | 触发回合摘要的消息条数阈值（Phase G） |
| `SESSION_ARCHIVE_MIN_SCORE` | 0.3 | 归档最低价值评分阈值（Phase F） |
| `ARCHIVE_QUEUE_ENABLED` | 1 | 归档任务队列开关（Phase I） |
| `SIMILARITY_CONFLICT_THRESHOLD` | 0.85 | ✅ 语义去重冲突检测阈值（Phase S4 已完成） |
| `TOOL_RESULT_PERSIST_ENABLED` | 0 | 工具结果持久化开关 |
| `COMPRESSED_ORIGIN_ENABLED` | 0 | 压缩原文存储开关 |
| `COMPRESSED_ORIGIN_TTL_SEC` | 3,600 | 压缩原文 TTL |

> �️ 以下变量已移除（Phase S6）：`MULTI_TURN_MEMORY_ENABLED`、`TOPIC_SWITCH_ENABLED`、`ENTITY_EXTRACT_L2_ENABLED`

---

## 十、相关文档

| 文档 | 说明 |
|---|---|
| [MEMORY_SIMPLIFICATION_REQUIREMENT.md](../requirements/MEMORY_SIMPLIFICATION_REQUIREMENT.md) | ✅ 记忆系统简化与三策略对齐 — 需求规格（2026-06-26） |
| [MEMORY_SIMPLIFICATION_PLAN.md](../plans/MEMORY_SIMPLIFICATION_PLAN.md) | ✅ 记忆系统简化与三策略对齐 — 执行计划（2026-06-26） |
| [MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md](../requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md) | 术语与分层精修需求 |
| [MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md](../requirements/MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md) | 持久化兜底与归档质量需求 |
| [MEMORY_SCOPE_POLICY_REQUIREMENT.md](../requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md) | 作用域策略需求 |
| [CONTEXT_MEMORY_REQUIREMENT.md](../requirements/CONTEXT_MEMORY_REQUIREMENT.md) | 上下文记忆增强需求 |
| [context-compaction.md](context-compaction.md) | 上下文压缩管线 |
| [agent-framework.md](agent-framework.md) | Agent 框架 |
