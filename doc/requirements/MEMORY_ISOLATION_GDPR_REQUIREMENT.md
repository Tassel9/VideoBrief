# DocFlow 记忆隔离加固与 GDPR 合规 — 需求规格

版本：v0.2
日期：2026-06-26
状态：已实施（MEMORY_STRICT_ISOLATION 默认开启；GDPR 删除/恢复 API 已就绪）

> 2026-07-28 存储更新：关系型删除、审计与恢复当前作用于 MySQL 8.4；正文 SQLite 引用为历史实现，tenant/user fail-closed 语义不变。
关联计划：`doc/plans/MEMORY_ISOLATION_GDPR_PLAN.md`
相关文档：
- `doc/requirements/HIGH_CONCURRENCY_TENANT_ISOLATION_REQUIREMENT.md`
- `doc/requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md`
- `doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md`
- `doc/requirements/MEMORY_SIMPLIFICATION_REQUIREMENT.md`

> 文档定位：基于 2026-06-26 的源码审查，定义 DocFlow 在多用户/多 session 场景下记忆隔离的剩余缺口和 GDPR 合规需求。核心原则：**存储封装层必须强制 user_id 过滤，不能依赖调用方自觉；GDPR 删除能力必须在设计初期就内建，不能事后补救。**

---

## 0. 审查结论

2026-06-26 全面审查了 DocFlow 的记忆隔离现状，结论如下：

**已做好的部分（保持）：**

- 四级记忆架构（工作记忆 / 短期记忆 / 长期记忆 / 全局知识）分层清晰，存储介质选择合理（Redis/SQLite/ChromaDB）
- `Principal(tenant_id, user_id, roles)` 身份模型 + `bind_principal_user_and_permission()` 强制覆盖客户端身份
- `MemoryScopePolicy` 实现了 `allow()` 硬过滤 user_id / tenant_id，`rank()` 分层排序
- `get_context()` 统一入口实现三层注入（用户偏好 / 历史事件 / 会话摘要）
- `DeclarativeMemoryStore` 提供确定性 KV 偏好存储（零召回误差）

**存在缺口（本需求要解决）：**

| 缺口 | 严重程度 | 影响 |
|------|---------|------|
| `AgentMemoryStore.search()` 的 `user_id` 为可选参数，未传时不过滤 | 🔴 高 | 调用方遗漏 → 跨用户数据泄露 |
| `MemoryScopePolicy` 默认关闭，硬过滤不生效 | 🔴 高 | 生产环境并未实际隔离 |
| 无 `delete_by_user_id()` / `delete_by_tenant_id()` 批量删除 API | 🔴 高 | GDPR "被遗忘权" 无法执行 |
| `DeclarativeMemoryStore` 无 delete_all_for_user | 🟡 中 | 部分用户数据无法清除 |
| 无统一的 RequestContext 对象传递 user_id/tenant_id | 🟡 中 | 参数散落，易遗漏 |
| 无显式的用户偏好版本管理 | 🟢 低 | 变更历史不可追溯 |

---

## 1. 需求列表

### R-MI01：存储层 user_id 强制硬过滤

优先级：**P0**

描述：
`AgentMemoryStore.search()` 的 `user_id` 参数当前为 `Optional[str]`，`_build_where()` 对空值直接跳过不添加过滤。这违反了"隔离应在存储封装层强制执行"的安全原则。必须改为：检索入口强制要求 user_id（或明确标记为全局管理员调用），且 `_build_where()` 始终包含 user_id 过滤。

要求：
- `AgentMemoryStore.search()` 的 `user_id` 改为必填（除非通过内部 `_admin_read_all` 标记）
- `_build_where()` 始终包含 `user_id` 条件，不可跳过
- `DocumentKnowledgeBase._scope_where()` 同样强制 user_id/tenant_id
- `DeclarativeMemoryStore` 的 `get_all_prefs()`、`get_all_facts()` 通过 key 前缀天然隔离，但需审计无参数入口
- 不受 `MEMORY_SCOPE_POLICY_ENABLED` 灰度开关影响——基础隔离始终启用

验收标准：
- [ ] `AgentMemoryStore.search()` 不传 `user_id` 时抛出 `ValueError`，而非返回全量数据
- [ ] `_build_where(user_id=None)` 仍包含 `user_id` 条件（以 sentinel 空字符串匹配 metadata 中 `user_id=""` 的记录）
- [ ] 跨用户检索测试：用户 A 无法检索到用户 B 的记忆
- [ ] 跨租户检索测试：租户 A 无法检索到租户 B 的记忆

---

### R-MI02：GDPR 按 user_id 全量删除

优先级：**P0**

描述：
根据 GDPR 第 17 条"被遗忘权"，用户有权要求删除其全部个人数据。当前 DocFlow 缺少按 `user_id` 批量删除的 API。ChromaDB 底层支持 `collection.delete(where={"user_id": "xxx"})`，但未封装；Redis 中的 DeclarativeMemory 和短期记忆也缺少批量清除入口。

要求：
- `AgentMemoryStore.delete_by_user_id(user_id)` — ChromaDB metadata filter 删除
- `AgentMemoryStore.delete_by_tenant_id(tenant_id)` — 租户级全量删除
- `DeclarativeMemoryStore.delete_all_for_user(user_id)` — Redis SCAN + DEL 模式
- `MemoryManager.delete_all_for_user(user_id)` — 统一入口，协调 Redis 短期记忆 + SQLite session_log + ChromaDB episodic + user_profile
- 删除操作记录审计日志（操作者、时间、删除范围、结果计数）
- 支持"软删除"标记（is_deleted=true）作为硬删除的过渡态，保留 30 天恢复窗口

验收标准：
- [ ] 调用 `delete_by_user_id("u1")` 后，`search(user_id="u1")` 返回空列表
- [ ] 删除仅影响指定用户，不影响其他用户或租户
- [ ] `delete_by_tenant_id("t1")` 删除租户下所有用户的记忆
- [ ] 审计日志包含删除操作的完整记录
- [ ] 软删除模式下，30 天内可通过管理员工具恢复

---

### R-MI03：MemoryScopePolicy 基础隔离解耦

优先级：**P1**

描述：
当前 `MEMORY_SCOPE_POLICY_ENABLED=0`（灰度关闭），基础权限边界（user_id/tenant_id 硬过滤）被绑定在 scope policy 内部一同受灰度控制。但基础隔离不应依赖灰度开关。设计策略：**将 user_id/tenant_id 硬过滤从 `MemoryScopePolicy.allow()` 中解耦，下沉到 `_build_where()` / `search()` 存储层强制执行；`visibility_scope` 跨会话复用策略仍由 `MEMORY_SCOPE_POLICY_ENABLED` 灰度控制。** 这不是"默认开启 scope policy"，而是"将基础隔离从 scope policy 中剥离"。

要求：
- user_id / tenant_id 基础过滤从 `MemoryScopePolicy` 中解耦，下沉到 `_build_where()` / `search()` 层，始终启用
- `visibility_scope` 跨会话复用策略（document/user/project scope）继续由 `MEMORY_SCOPE_POLICY_ENABLED` 控制
- 新增 `MEMORY_STRICT_ISOLATION=1` 环境变量（默认开启），控制基础 user_id/tenant_id 硬过滤
- 向后兼容：开发环境可设 `MEMORY_STRICT_ISOLATION=0` 恢复宽松模式

验收标准：
- [ ] 默认配置下，user_id 不匹配的记录不会被返回
- [ ] 设置 `MEMORY_STRICT_ISOLATION=0` 后，旧行为不受影响
- [ ] 灰度开关 `MEMORY_SCOPE_POLICY_ENABLED` 仅影响跨会话复用策略

---

### R-MI04：DeclarativeMemory 版本管理

优先级：**P2**

描述：
`DeclarativeMemoryStore.set_pref()` 当前直接覆盖旧值，没有版本历史。当用户偏好反复变更时无法追溯。需要增加简单的版本管理：每次更新保留时间戳，`get_pref()` 返回最新值，新增 `get_pref_history()` 返回变更记录。

要求：
- `set_pref()` 写入时追加 `updated_at` 时间戳
- 新增 `get_pref_history(user_id, field)` → `List[{"value": str, "updated_at": str}]`
- 历史记录保留最近 10 个版本（超过自动裁剪）
- 不改变现有 `get_pref()` / `get_all_prefs()` 的返回值格式

验收标准：
- [ ] 连续 3 次 `set_pref("u1", "language", "zh")` → `"en"` → `"ja"` 后，`get_pref_history("u1", "language")` 返回 3 条记录
- [ ] `get_pref("u1", "language")` 返回最新值 `"ja"`
- [ ] 历史超过 10 条时自动裁剪为最近 10 条

---

### R-MI05：统一 RequestContext 传递

优先级：**P2**

描述：
当前 `MemoryManager.get_context()` 接受多个独立参数（`user_id`, `conv_id`, `tenant_id`, `doc_id`, `allowed_doc_ids`），API 层通过 `_get_memory_context()` helper 做兼容性降级。缺少一个显式的 Context 对象来承载这些字段，导致参数散落在各层。应引入 `RequestContext` 或复用已有的 `MemoryScopeRequest`，统一传递。

要求：
- 定义 `RequestContext` dataclass（或扩展 `MemoryScopeRequest`），包含 `user_id`, `tenant_id`, `conv_id`, `doc_id`, `allowed_doc_ids`, `permission_level`
- `MemoryManager.get_context(ctx: RequestContext, query: str)` 以 Context 对象为参数
- API 层 `_get_memory_context()` 构建 `RequestContext` 后传递
- 向后兼容：保留旧签名作为 deprecated wrapper

验收标准：
- [ ] `get_context()` 接受 `RequestContext` 对象
- [ ] 所有调用点统一使用 `RequestContext`
- [ ] 旧签名仍可用但标记 deprecated

---

### R-MI06：跨租户/跨用户绕过测试

优先级：**P1**

描述：
高并发隔离计划（`HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md`）Phase 5 要求补绕过测试，本需求将其提前。需要针对以下路径编写安全测试：显式 `doc_id` 绕过、hybrid search 绕过、`agent_memory_search` 工具伪造身份、`/agent-memory/search` API 伪造 `user_id`。

要求：
- 测试：伪造 `user_id` 查询其他用户 Agent Memory → 返回空或拒绝
- 测试：伪造 `tenant_id` 查询其他租户文档 → 返回空或拒绝
- 测试：通过 `doc_id` 参数绕过 tenant 过滤访问其他租户文档 → 拒绝
- 测试：`agent_memory_search` 工具调用时传入其他用户的 user_id → 被 Principal 覆盖
- 测试：Redis key 模式不含租户维度时不会跨租户读取
- 测试：HybridRetriever 混合检索时伪造 scope 参数绕过用户过滤 → 拒绝

验收标准：
- [ ] 6 个安全测试用例全部通过
- [ ] 测试覆盖 `AgentMemoryStore`、`DocumentKnowledgeBase`、`DeclarativeMemoryStore`、`MemoryManager`、`HybridRetriever`

---

## 2. 与现有需求的关系

| 现有需求/计划 | 本需求如何关联 |
|-------------|--------------|
| `HIGH_CONCURRENCY_TENANT_ISOLATION_REQUIREMENT.md` R-CTI-06 | 本需求是 R-CTI-06（数据访问强制 tenant filter）在 Memory 层的具体细化 |
| `MEMORY_SCOPE_POLICY_REQUIREMENT.md` | 本需求将 scope policy 中的基础隔离下沉为存储层强制行为 |
| `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` | 本需求补充了 DeclarativeMemory 的版本管理和批量删除 |
| `MEMORY_SIMPLIFICATION_REQUIREMENT.md` | 不影响已完成的简化架构 |

---

## 3. 术语

| 术语 | 定义 |
|------|------|
| Hard filter | 存储层强制执行的过滤条件，不可被调用方跳过或绕过 |
| Soft filter | 可配置的策略层过滤，受灰度开关控制 |
| GDPR 被遗忘权 | EU GDPR 第 17 条，用户有权要求删除其个人数据 |
| 软删除 | 标记 `is_deleted=true` 而非物理删除，保留恢复窗口 |
