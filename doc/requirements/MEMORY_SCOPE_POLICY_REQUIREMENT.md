# DocFlow 记忆作用域与召回策略重构 — 需求规格

版本：v0.1
日期：2026-06-23
状态：已实施（默认灰度关闭）
关联计划：`doc/plans/MEMORY_SCOPE_POLICY_PLAN.md`
相关文档：
- `doc/requirements/CONTEXT_MEMORY_REQUIREMENT.md`
- `doc/plans/CONTEXT_MEMORY_PLAN.md`
- `doc/plans/AGENT_MEMORY_RAG_PLAN.md`
- `doc/requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md`

> 文档定位：把当前“按 user_id、conv_id、doc_id、agent_type、memory_type 五维强绑定”的记忆设计，重构为“权限边界、来源信息、召回策略”三层模型。目标是在不放松工具原文和文档权限隔离的前提下，让长期记忆具备可控复用能力。

> 实施状态（2026-06-23）：代码已落地，默认通过 `MEMORY_SCOPE_POLICY_ENABLED=0` 保持旧精确过滤行为；开启后使用 `memory/scope_policy.py`、`AgentMemoryStore.search_by_policy()` 和 `MemoryManager.get_context()` 的分层召回。`agent_memory_search` 读取权限加固不受灰度开关影响。

---

## 0. 当前结论

原实现偏安全，但长期记忆复用能力被压住了。问题不在“写入时记录五维 metadata”，而在读取时把这些 provenance 字段都当成硬过滤条件。2026-06-23 已补充 `visibility_scope`、`source_*`、`tenant_id`、策略检索、prompt scope 标签和读取权限加固；默认灰度关闭跨会话策略，避免未验证上线改变生产行为。

必须保留的强边界：

- `tool_result://` / `read_tool_result` 仍必须按当前请求上下文中的 `user_id + conv_id + session_key` 授权。工具输出、日志、RAG 原始结果属于请求产物，不是长期记忆。
- 文档、媒体、RAG chunk 的读取仍必须服从 owner、tenant、session link、doc/media 白名单。
- 普通聊天在没有当前文档或显式历史语义时，不得自动注入旧文档的具体结论。

需要放宽的长期记忆：

- 同一用户对同一 `doc_id` 的审校结论，应该能在新会话中复用，前提是当前请求仍有该文档权限。
- 用户偏好、术语习惯、输出格式偏好不应被锁死在单个 `conv_id`。
- `agent_type` 和 `memory_type` 应主要用于路由、排序、展示和治理，不应默认作为权限边界。

---

## 1. 改造前锚点

| 模块 | 改造前事实 | 风险或影响 |
|---|---|---|
| `memory/conversation_memory.py::get_context()` | 情景记忆默认不跨会话注入；只有 `_history_requested()` 命中“之前/刚才/上次/历史”等关键词才查历史 | 避免串会话，但很多可复用经验不会自然浮出 |
| `memory/conversation_memory.py::get_context()` | Agent Memory 自动注入时带 `user_id + conv_id + doc_id` 过滤；无 `doc_id` 时过滤掉带文档的记忆 | 同一文档跨会话的审校结论难以复用 |
| `memory/agent_memory.py::add_record()` | metadata 保存 `user_id`、`conv_id`、`doc_id`、`agent_type`、`memory_type`、`verified_level`、`source_priority` | provenance 足够，但没有显式 visibility/sensitivity 策略 |
| `memory/agent_memory.py::_make_canonical_key()` | 去重 key 使用 `user_id + doc_id + agent_type + content[:100]`，不含 `conv_id` / `memory_type` | 跨会话相似内容可能更新同一条记录的 metadata，导致可见范围漂移 |
| `memory/agent_memory.py::search()` | `user_id/conv_id/doc_id/agent_type/memory_type` 有值就拼到 Chroma where | 改造前过滤语义是“精确匹配”，不是“策略授权后分层召回” |
| `api/main.py` | 改造前 `agent_memory_search` 工具 schema 暴露 `user_id/conv_id/doc_id`；`/agent-memory/search` 只用 `dependencies=[Depends(require_user)]` 做鉴权，未把 `Principal` 注入 handler，随后直接转 body 调工具 | 如果读取侧不强制使用当前 principal，这些字段只是过滤参数，不是权限边界 |
| `mcp/tool_manager.py::_cache_params()` | 改造前只给 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread` 合入 `_scope_user_id/_scope_tenant_id/_scope_conv_id/_scope_doc_id` | `agent_memory_search` 若改为从 context 取身份而不把 scope 纳入 cache key，会有跨用户/会话缓存串读风险 |
| `core/tool_result_store.py` | `read_tool_result_ref()` 按 metadata 的 `user_id + conv_id + session_key` 授权 | 这是正确的请求级强隔离，不应被长期记忆策略放宽 |

---

## 2. 设计原则

### P1：provenance 不等于 visibility

`conv_id`、`doc_id`、`agent_type`、`memory_type` 首先是来源信息。它们可以参与召回排序、展示、审计和治理，但不应天然等同于访问权限。

### P2：authorization 必须独立于查询参数

读取入口必须从当前登录用户、tenant、请求上下文和文档 session link 推导权限，不能信任模型或客户端提交的 `user_id` / `conv_id`。

### P3：长期记忆按类型分层复用

不同 memory_type 应有不同默认可见范围。请求产物、文档结论、用户偏好、工作流经验不应使用同一个硬过滤策略。

### P4：记忆只能辅助，不替代证据

Agent Memory 的 prompt 标签、排序和回答规则必须明确：原始文档片段、工具读回结果、用户当前输入优先于未验证的历史记忆。

### P5：放宽必须可观测、可回退

任何跨会话或跨文档的自动召回都必须有 trace、命中原因、scope 标签和 kill switch。默认上线采用保守策略。

---

## 3. 需求列表

### R-MSP00：保留 `tool_result_store` 请求级强隔离

**优先级**：P0

**描述**：`tool_result://` 引用和 `read_tool_result` 读回继续按当前请求作用域授权，不参与长期记忆可见性放宽。

**验收标准**：

- [x] `read_tool_result_ref()` 仍要求 `user_id` 和 `conv_id` 与 metadata 精确匹配。
- [x] 任一侧存在 `session_key` 时仍要求 session 精确匹配。
- [x] `read_tool_result` 不接受由模型或客户端覆盖的 `user_id/conv_id/session_key`。
- [x] 跨用户、跨会话读回继续返回权限错误。
- [x] 新增记忆策略文档和实现不得把 `tool_result://` 作为可跨会话召回的长期记忆。

### R-MSP01：建立记忆作用域分类

**优先级**：P0

**描述**：为 Agent Memory 和情景记忆定义显式可见范围，至少包含：

| visibility_scope | 含义 | 默认召回 |
|---|---|---|
| `request` | 请求产物或原始工具输出，仅能通过专属读回工具按请求上下文授权读取 | 不进入长期记忆自动注入 |
| `conversation` | 当前会话结论或摘要 | 当前 `conv_id` 优先；显式历史语义可跨会话查 |
| `document` | 与特定 `doc_id` 绑定的结论 | 当前请求有该 `doc_id` 权限时可跨 `conv_id` 召回 |
| `user` | 用户偏好、术语、输出格式 | 同一用户默认低预算注入 |
| `project` | 同一项目/tenant 内可复用经验 | 需要 tenant/project 权限和配置开关 |
| `global_template` | 通用流程或模式 | 只允许人工确认或高可信规则进入 |

**验收标准**：

- [x] 记忆 metadata 增加 `visibility_scope` 字段。
- [x] 写入时根据 `memory_type`、`doc_id`、source_type 推导默认 visibility。
- [x] 未知类型默认 `conversation`，不得默认提升到 `user` 或 `project`。
- [x] 现有旧记录可被安全回填或运行时按兼容规则解释。

### R-MSP02：分离权限字段、来源字段和召回字段

**优先级**：P0

**描述**：长期记忆记录必须同时保留三类信息：

| 字段类别 | 字段示例 | 用途 |
|---|---|---|
| 权限字段 | `user_id`、`tenant_id`、document ACL、`sensitivity` | 判断是否允许读取 |
| 来源字段 | `source_conv_id`、`source_doc_id`、`agent_type`、`trace_id`、`created_at` | 展示、审计、证据回溯 |
| 召回字段 | `visibility_scope`、`memory_type`、`verified_level`、`source_priority`、`importance`、`expires_at` | 决定是否注入、排序和预算 |

**验收标准**：

- [x] 不再把 `conv_id` 单独作为 Agent Memory 自动注入的唯一硬边界。
- [x] `doc_id` 作为 document-scope 召回锚点时，必须先通过文档访问校验。
- [x] `agent_type` 默认作为排序/过滤选项，不作为权限条件。
- [x] `memory_type` 默认作为策略输入，不作为权限条件。
- [x] prompt 中展示来源 scope，避免模型误把旧结论当作当前证据。

### R-MSP03：实现分层召回策略

**优先级**：P0

**描述**：`MemoryManager.get_context()` 构造上下文时，应按策略分层召回：

1. 当前 `conv_id` 的最近消息和摘要。
2. 当前 `conv_id + doc_id` 的会话内结论。
3. 当前用户对当前 `doc_id` 有访问权时，召回 document-scope 记忆。
4. 同一用户的 user-scope 偏好，低预算注入。
5. 只有显式历史语义时，召回跨会话 episodic history。

**验收标准**：

- [x] 当前会话记忆仍优先于跨会话记忆。
- [x] `doc_id` 缺失时，不自动注入 document-scope 的具体文档结论。
- [x] 有 `doc_id` 且访问校验通过时，可以召回同一文档的跨会话结论。
- [x] user-scope 偏好最多注入少量高置信记录，并带 `[用户偏好]` 标签。
- [x] 显式历史语义仍是 episodic history 跨会话召回的前提。
- [x] 每条自动注入的记忆记录 trace 包含 scope、source_conv_id/source_doc_id、命中原因。

### R-MSP04：加固 `agent_memory_search` 读取权限

**优先级**：P0

**描述**：`agent_memory_search` 不能把 `user_id/conv_id/doc_id` 当作可信入参。工具 handler 和 API endpoint 必须用当前 principal/request context 覆盖或校验这些字段。

**验收标准**：

- [x] `/agent-memory/search` 不再只用 `dependencies=[Depends(require_user)]`，而是显式接收 `principal: Principal = Depends(require_user)`。
- [x] `/agent-memory/search` 用 principal 覆盖 body 中的 `user_id/tenant_id` 身份字段；如 body 中身份与 principal 不一致，返回 403 或记录并强制改写。
- [x] 工具调用时 `user_id`、`tenant_id`、`conv_id`、`doc_id` 来自 `ToolContext`、`_tool_context` 或经过明确校验的 request context。
- [x] schema 中可移除 `user_id`，或保留为调试字段但普通请求不能覆盖当前用户。
- [x] ToolManager 的 `agent_memory_search` 缓存键包含 principal/scope，避免跨用户缓存命中。
- [x] 跨用户伪造 `user_id` 搜索必须失败或被强制改写为当前用户。

### R-MSP05：修正去重与作用域漂移

**优先级**：P0

**描述**：Agent Memory 的 canonical key 和 metadata 更新逻辑必须避免“同一内容在不同会话写入后改变原记录可见范围”。

**验收标准**：

- [x] canonical key 至少纳入 `visibility_scope` 和 `memory_type`，或采用独立 source list 记录多来源。
- [x] 去重更新不得无条件覆盖 `source_conv_id/source_doc_id/visibility_scope`。
- [x] 同一记忆多次命中时可提升 `importance` 或追加 provenance，但不能扩大权限范围。
- [x] 单测覆盖同一 `doc_id` 跨 `conv_id` 重复写入时的 metadata 稳定性。

### R-MSP06：可信度与证据优先级进入召回排序

**优先级**：P1

**描述**：`verified_level`、`source_priority`、`confidence`、`expires_at`、`importance` 应参与 Agent Memory 排序和注入预算。

**验收标准**：

- [x] 召回排序至少考虑语义相关度、verified_level、source_priority、importance、freshness。
- [x] `unverified_model_output` 默认低于 `evidence_bound` / `tool_verified` / `human_verified`。
- [x] 低可信记忆可以召回，但 prompt 必须标注“仅辅助”。
- [x] 过期记录不注入。
- [x] 同一答案中引用记忆结论时，应优先回到当前文档 evidence 或工具结果验证。

### R-MSP07：提供配置开关和灰度策略

**优先级**：P1

**描述**：跨会话、document-scope、user-scope 自动注入必须可配置、可灰度、可回退。

**验收标准**：

- [x] `MEMORY_SCOPE_POLICY_ENABLED` 默认关闭或保守开启。
- [x] `MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED` 控制同文档跨会话召回。
- [x] `MEMORY_USER_SCOPE_INJECT_ENABLED` 控制用户偏好注入。
- [x] `MEMORY_SCOPE_TRACE_ENABLED` 控制 trace 详细程度。
- [x] 关闭开关后可回退到当前 `conv_id/doc_id` 精确过滤行为。

### R-MSP08：补齐测试和安全门禁

**优先级**：P0

**描述**：新策略必须用单元测试和 API 测试覆盖安全边界与召回收益。

**验收标准**：

- [x] `tests/test_agent_memory.py` 覆盖 metadata、去重、visibility_scope、排序。
- [x] `tests/test_context_memory_enhance.py` 覆盖 `get_context()` 分层召回。
- [x] API 或工具层测试覆盖 `/agent-memory/search` 伪造用户失败。
- [x] `tests/test_tool_result_store.py` 继续覆盖跨用户/跨会话读回拒绝。
- [x] 至少一个回归测试证明：普通聊天不注入旧文档结论，同文档授权请求可以跨会话召回。

---

## 4. 实施记录（2026-06-23）

已落地文件：

- `memory/scope_policy.py`：新增 `MemoryScopePolicy`、`MemoryScopeRequest`、scope 推导、授权判断、排序和环境变量解析。
- `memory/agent_memory.py`：新增 `visibility_scope`、`tenant_id`、`source_conv_id`、`source_doc_id`、`sensitivity`、`policy_version`、`sources_json`；新增 `search_by_policy()`；去重 key 纳入 scope 和 `memory_type`；重复写入追加 provenance，不覆盖原始 scope/source。
- `memory/conversation_memory.py`：`get_context()` 支持 `tenant_id` 和 `allowed_doc_ids`；开启 `MEMORY_SCOPE_POLICY_ENABLED` 后按策略注入；prompt 记忆带 scope/source/verified/reason 标签，并标注“仅辅助”。
- `api/main.py`：`/agent-memory/search` 显式接收 `Principal`，拒绝 body 中伪造 `user_id/tenant_id`；`/chat` 绑定 principal；文档聊天把已校验 `doc_id` 传给记忆层作为 document-scope 授权边界。
- `mcp/tool_manager.py`：`agent_memory_search` cache key 纳入 user/tenant/conv/doc scope 和 policy version。
- `.env.example`、`docker-compose.yml`：新增 Memory Scope Policy 灰度开关和预算配置。

已补测试：

- `tests/test_agent_memory.py`：覆盖 scope metadata、读取伪造拒绝、同文档跨会话召回、无当前文档不召回 document memory、user-scope 默认 1 条预算、去重不漂移。
- `tests/test_context_memory_enhance.py`：覆盖 `MemoryManager.get_context()` 策略检索、授权 doc 边界和 trace。
- `tests/test_api_security.py`：覆盖 `/agent-memory/search` body 伪造用户拒绝，以及 principal 绑定。
- `tests/test_tool_manager.py`：覆盖 `agent_memory_search` cache scope。
- `tests/test_tool_result_store.py`：继续覆盖 tool result 跨用户/跨会话拒绝。

---

## 5. 非目标

- 不取消 `tool_result_store` 的请求级强隔离。
- 不把文档 RAG 的访问控制从 DocumentStore / session link 移到 Memory 层。
- 不让未验证 Agent 结论替代原始文档证据。
- 不在第一阶段引入全局共享记忆或跨用户协作记忆。
- 不要求一次性迁移所有旧 Chroma 记录；允许兼容读取和后台回填。

---

## 6. 完成定义

本需求完成时必须同时满足：

- 记忆 metadata 能表达 provenance、authorization 和 visibility 的差异。
- `MemoryManager.get_context()` 能按策略召回当前会话、同文档跨会话、用户偏好和显式历史。
- `agent_memory_search` 读取权限由当前 principal/context 决定，而不是客户端或模型参数决定。
- `tool_result_store` 请求级读回安全不回退。
- 所有新召回路径都有 trace、配置开关和回归测试。

