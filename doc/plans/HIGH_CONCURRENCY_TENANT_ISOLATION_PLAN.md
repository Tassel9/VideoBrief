# DocFlow 高并发与多租户/多用户隔离 - 实施计划

日期：2026-06-25
状态：计划制定中，尚未进入实现

> 文档定位：把 `../requirements/HIGH_CONCURRENCY_TENANT_ISOLATION_REQUIREMENT.md` 拆成可落地的工程阶段。
> 实施原则：先补边界和测试，再接运行时控制；先单进程正确，再扩展到 Redis/worker pool；所有代码改动前必须能对应到本文阶段和需求编号。

---

## 1. 总体架构

目标链路：

```text
Principal(token -> tenant/user/roles)
  -> Request binding
  -> Tenant Runtime config
  -> API tenant/user rate limit
  -> Agent request context
  -> Tool visible/call-time whitelist
  -> LLM queue + semaphore + RPM/TPM limiter
  -> SQL/vector/cache/Redis/task tenant scope
  -> worker pool / dead letter / replay permission
  -> trace + usage snapshot
```

关键分层：

| 层 | 职责 |
|---|---|
| Identity | 认证 token 到 tenant/user/role，禁止请求体伪造身份 |
| Tenant Runtime | 读取租户配置，提供限流、并发槽、模型参数、Prompt 后缀、工具白名单 |
| Agent Runtime | 将 tenant/user/request context 传入 LLM、工具、Prompt、cache 和 trace |
| Data Boundary | SQL WHERE、vector metadata filter、Redis/cache/task scope |
| Task Boundary | 长任务入队、worker pool、dead letter、replay 权限 |
| Observability | 结构化日志、route trace、usage snapshot、限流和拒绝统计 |

---

## 2. 当前代码事实锚点

本计划不是实现状态说明。进入代码实现前，Phase 0 必须复核这些源码事实：

| 领域 | 当前锚点 | 计划影响 |
|---|---|---|
| Principal | `core/security.py` 已有 `Principal`、dev/default principal、请求体身份覆盖 helper | 需要补生产多 token map，且生产解析失败 fail closed |
| API rate limit | `api/main.py` 当前主要是 IP/path bucket | 需要 Principal 解析后增加 tenant/user limiter |
| `/skills` | `GET /skills` 当前无 `require_user`，写操作要求 admin | 需要明确保持 public metadata，或改成按租户可见列表 |
| 模型选择 | `_apply_model_selection()` 未统一覆盖所有 chat 路径；`/documents/chat` 有内联逻辑 | 需要统一 helper，并修复 manual invalid model 静默回退风险 |
| 文档/媒体 | `DocumentStore`、`MediaStore` 有 `tenant_id/user_id/conv_id` 和 session link | 保留现有能力，补 legacy fallback 和跨租户测试 |
| 向量检索 | `DocumentKnowledgeBase` 和 `DocumentSkillService` 支持 scope 字段，但显式 `doc_id`/hybrid 路径需审计 | Phase 5 必须补绕过测试和过滤修复 |
| Memory | `MemoryScopePolicy` 与 `AgentMemoryStore` 支持 tenant/user/session/doc scope | 严格模式下默认阻断跨租户，灰度关闭保持兼容 |
| Tool result | `ToolResultStore` 主要按 user/conv/session 授权 | 增加 tenant 元数据和授权判断 |
| Compressed origin | `CompressedOriginStore` 当前缺少 tenant 字段 | 增加 tenant 元数据和授权判断 |
| Prompt cache | `core/prompt_cache.py` 支持 `prompt_cache_tenant_id` key 维度 | 新 Tenant Runtime 不能破坏现有 prompt cache，且要稳定传递 tenant |
| LLM client | `core/llm_client.py` 尚无统一 tenant queue/limiter | Phase 2 在 create/create_stream 层统一接入 |
| Tool manager | `mcp/tool_manager.py` 有 Agent whitelist、manifest、ActiveSkill | 增加租户/用户白名单，且可见列表和调用前都校验 |
| Worker | `workers/document_worker.py` 使用全局 Redis stream，部分消息缺少 tenant/user/conv/request | Phase 6 先补 payload scope，再决定是否 stream key 分租户 |

---

## 3. 需求到阶段映射

| 需求编号 | 主题 | 主要阶段 |
|---|---|---|
| R-CTI-01 | 服务端身份可信绑定 | Phase 1 |
| R-CTI-02 | 租户运行时配置 | Phase 1 |
| R-CTI-03 | LLM 异步队列与并发控制 | Phase 2 |
| R-CTI-04 | LLM 速率和 token 配额 | Phase 2 |
| R-CTI-05 | HTTP 请求租户级限流 | Phase 1, Phase 7 |
| R-CTI-06 | 数据访问强制 tenant filter | Phase 0, Phase 5 |
| R-CTI-07 | 租户级工具白名单 | Phase 3 |
| R-CTI-08 | 用户级工具权限 | Phase 3 |
| R-CTI-09 | 租户级 System Prompt 和模型参数 | Phase 4 |
| R-CTI-10 | 长任务异步队列 | Phase 6 |
| R-CTI-11 | 租户级缓存和工具结果隔离 | Phase 5 |
| R-CTI-12 | 观测、审计和故障可见性 | Phase 7 |

---

## 4. 阶段划分

### Phase 0：现状审计与只读测试基线

目标：在任何实现前确认当前隔离基础和缺口，避免重复造轮子或误改活跃路径。

任务：
1. 审计入口：
   - `/chat`
   - `/documents/chat`
   - `/documents/chat/stream`
   - `/agent-memory/search`
   - `/skills`
   - `/tools`
   - admin/dead-letter replay
2. 审计数据路径：
   - `storage/document_store.py`
   - `storage/media_store.py`
   - `mcp/document_knowledge_base.py`
   - `mcp/document_skills.py`
   - `memory/conversation_memory.py`
   - `memory/agent_memory.py`
   - `core/tool_result_store.py`
   - `core/compressed_origin_store.py`
3. 审计运行时路径：
   - `agents/base.py`
   - `agents/orchestrator.py`
   - `agents/task_system.py`
   - `agents/background_runner.py`
   - `core/llm_client.py`
   - `mcp/tool_manager.py`
   - `workers/document_worker.py`
4. 先补只读测试，记录当前能力和缺口，不改变实现行为。

交付：
- 当前隔离矩阵。
- 每条主请求的 `tenant_id/user_id/conv_id/request_id` 传播图。
- 只读基线测试清单（记录当前行为，非回归对比）。

验收：
- [ ] 能列出每个主入口的 Principal 绑定位置。
- [ ] 能列出每个 store 的隔离字段、legacy fallback 和缺口。
- [ ] 能证明本阶段没有修改运行时行为。

### Phase 1：身份和租户配置

目标：建立可信身份和租户配置入口。

实现建议：
1. 在 `core/security.py` 增加生产 token map：
   - `DOCFLOW_AUTH_TOKEN_MAP`
   - `DOCFLOW_AUTH_TOKEN_MAP_PATH`
2. token map 示例：

```json
{
  "tenant-a-token": {
    "tenant_id": "tenant-a",
    "user_id": "alice",
    "roles": ["user"]
  },
  "tenant-a-admin-token": {
    "tenant_id": "tenant-a",
    "user_id": "admin",
    "roles": ["admin", "user"]
  }
}
```

3. 解析规则：
   - 不记录明文 token。
   - 生产环境配置格式错误时 fail closed。
   - dev bypass 只在非生产环境启用。
4. 新增 `core/tenant_runtime.py`：
   - `TenantRuntimeConfig`
   - `TenantRuntimeRegistry`
   - `TenantLimitExceeded`
   - `get_tenant_runtime()`
5. 租户配置示例：

```json
{
  "default": {
    "max_concurrent_llm": 4,
    "llm_queue_timeout_s": 30,
    "llm_requests_per_minute": 0,
    "llm_tokens_per_minute": 0,
    "http_requests_per_minute": 0,
    "temperature": null,
    "max_tokens": null,
    "strict_tools": false,
    "strict_data_scope": false
  },
  "tenant-a": {
    "max_concurrent_llm": 2,
    "llm_requests_per_minute": 60,
    "llm_tokens_per_minute": 120000,
    "allowed_tools": ["knowledge_search", "doc_search", "read_tool_result"],
    "allowed_models": ["cjb_v1", "cjb_flash"],
    "default_model": "cjb_flash",
    "temperature": 0.7,
    "max_tokens": 4096,
    "system_prompt_suffix": "本租户要求回答必须保留审计依据。"
  }
}
```

测试：
- `tests/test_api_security.py`
- 新增 `tests/test_tenant_runtime.py`

验收：
- [ ] token map 能生成不同 Principal。
- [ ] 请求体伪造身份被覆盖或拒绝。
- [ ] 租户配置默认值、覆盖值、解析失败都有测试。

### Phase 2：LLM 并发、排队和速率限制

目标：把高并发控制真正接到 LLM 调用层。

实现建议：
1. 在 `core/llm_client.py` 消费额外上下文字段：
   - `tenant_id`（同时作为 `prompt_cache_tenant_id` 传递给 prompt cache 层）
   - `user_id`
   - `request_id`
   - `conv_id`
2. `AsyncLLMMessages.create()`：
   - 进入 `TenantRuntimeRegistry.llm_slot()`
   - 按 `tenant_id + provider/model` 控制 semaphore
   - 按租户 RPM/TPM 做等待或超时
   - 成功后记录 usage
3. `AsyncLLMMessages.create_stream()`：
   - stream 全生命周期持有并发槽
   - `done` 或异常后释放
4. `agents/base.py`：
   - `_build_direct_call_kwargs()` 带上 tenant context。
   - `_call_llm_with_tools()`、`_call_llm_with_tools_stream()`、planner fallback 带上 tenant context。
   - 保留并复用现有 prompt cache extra 字段，避免 prompt cache 租户维度因重构而丢失。
5. 其他 request-bound LLM 调用：
   - ContextCompactor、Critic/Supervisor/Synthesis、ExecutionRouter、IntentRecognizer 透传 request context。
   - `mcp/tool_manager.py` 的 rewrite/rerank/document summary 接受 context 并传入 LLM client。
6. 无请求上下文的内部调用：平台内部任务使用 `system` tenant，开发/测试回退使用 `default` tenant，并在 trace 中标注。

测试：
- 同租户并发上限测试。
- 跨租户不互相阻塞测试。
- 流式请求持槽测试。
- RPM/TPM 限流测试。
- prompt cache 租户维度回归测试。

验收：
- [ ] 同租户第 N+1 个 LLM 请求进入队列。
- [ ] 不同租户请求可以并行。
- [ ] 超时错误可被 API trace 看到。
- [ ] request-bound 内部 LLM 调用不会丢失 tenant context。

### Phase 3：工具白名单和用户权限

目标：租户工具集不同，用户权限不同，且不可绕过。

实现建议：
1. 在 `mcp/tool_manager.py`：
   - `get_function_definitions_for_agent()` 末尾按租户过滤。
   - `is_tool_allowed()` 在 manifest 后追加租户白名单和用户权限检查。
2. `MCPToolManager.call()` 已经调用 `is_tool_allowed()`，因此直接调用也会被拒绝。
3. 增加用户级覆盖：
   - `roles`
   - `permission_level`
   - 可选 user allow/deny list。
4. 对 MCP 动态连接：
   - `connect_mcp`
   - `list_mcp_servers`
   - `disconnect_mcp_server`
   必须纳入租户白名单和 admin/approval 约束。
5. 明确 `/skills` 策略：
   - 若保持公开，只返回安全 metadata，不返回租户私有白名单。
   - 若返回租户可见工具集，则增加 Principal 依赖并按租户过滤。

测试：
- 租户 A 可见工具与租户 B 不同。
- 被拒工具直接调用失败。
- readonly 用户不能调用写工具。
- admin 也不能越过租户未开放工具。
- `/skills` 不泄露租户私有策略。

验收：
- [ ] 工具可见列表和执行路径都被租户控制。
- [ ] 拒绝原因进入 audit/trace。

### Phase 4：Prompt、模型参数和模型选择边界

目标：租户可配置 Prompt 和模型参数，但不能破坏手动模型选择契约。

实现建议：
1. `agents/base.py` 增加租户 prompt 后缀应用函数。
2. 只在构造最终 system prompt 后追加租户后缀，不改写基础 prompt 文件。
3. 租户级模型参数（`temperature`、`max_tokens`）在 LLM 调用时从 Tenant Runtime 注入；用户手动指定的参数值优先于租户默认值。
4. API 模型选择统一通过 `_apply_model_selection()`，避免 `/chat`、`/documents/chat`、stream 路径逻辑分叉。
5. Auto 模式：
   - 租户默认模型可以作为默认候选。
   - AutoRouter 可读取租户策略。
6. Manual 模式：
   - 用户指定模型优先。
   - requested model 不存在时明确 422。
   - 模型存在但不在租户允许范围时明确 403。
   - 不允许静默替换为 default model。

测试：
- 租户 prompt 后缀隔离。
- 手动模型不被覆盖。
- invalid manual model 不 fallback。
- 租户默认模型只影响 auto/default。

验收：
- [ ] Prompt trace 记录租户配置命中。
- [ ] 手动模型选择语义不回归。

### Phase 5：数据、Redis、缓存强制隔离

目标：把“入口有身份”升级为“每个存储操作都强制带范围”。

实现建议：
1. 为每个 store 增加隔离检查测试：
   - DocumentStore
   - MediaStore
   - AgentMemoryStore
   - ToolResultStore
   - CompressedOriginStore
2. 向量检索：
   - 标准搜索和 hybrid 搜索都必须带 metadata filter。
   - 显式 `doc_id/media_id` 必须先经过 access check，再进入向量检索。
   - allowed_doc_ids / allowed_media_ids 不能绕过 tenant。
3. Redis/task scope：
   - 先保证 payload 包含 `tenant_id/user_id/conv_id/request_id` 并由 consumer 校验。
   - 再按需要把 stream/group/key 拆为租户前缀，避免一次性迁移破坏现有 worker。
4. key 规则：

```text
tenant:{tenant_id}:session:{conv_id}:...
tenant:{tenant_id}:user:{user_id}:...
tenant:{tenant_id}:task:{task_id}:...
tenant:{tenant_id}:cache:{scope_hash}:...
```

5. cache key：
   - 私有缓存包含 tenant/user/session/doc/media。
   - prompt cache 继续使用 `prompt_cache_tenant_id` 等现有维度。
   - 公共缓存显式标记 `public` 并隔离命名空间。

测试：
- 跨租户 `doc_id/media_id` 检索失败。
- 跨租户 tool result ref 和 compressed origin 读取失败。
- Redis/cache key 或 payload scope 测试。
- legacy fallback 默认关闭测试。

验收：
- [ ] 关键存储路径都有跨租户拒绝测试。
- [ ] 无租户字段的 legacy fallback 默认关闭或被显式开关控制。

### Phase 6：长任务 worker pool 和租户任务并发

目标：长任务不阻塞主线程，并且按租户隔离处理。

实现建议：
1. `workers/document_worker.py`：
   - enqueue/requeue/replay payload 必须包含 `tenant_id/user_id/conv_id/request_id`。
   - consumer 处理前校验 payload scope。
2. `agents/background_runner.py` 和 `agents/task_system.py`：
   - 增加 worker pool semaphore。
   - 增加租户级 task 并发限制。
   - 任务状态记录 tenant/user scope。
3. Redis Stream：
   - 首期可保留全局 stream，但必须用 payload scope 校验。
   - 后续按压测结果决定是否改为租户 stream/group 前缀。
4. dead letter：
   - 保存租户和用户字段。
   - replay 前做 admin + tenant 权限校验。

测试：
- 多 worker 并发处理同租户任务受限。
- 不同租户任务互不污染。
- dead letter replay 不可跨租户。

验收：
- [ ] 长任务 API 快速返回任务状态。
- [ ] worker pool 可以水平扩容。
- [ ] task trace 能按租户聚合。

### Phase 7：观测、灰度和文档同步

目标：上线前可灰度、可观测、可回滚。

实现建议：
1. 环境开关：
   - `DOCFLOW_TENANT_RUNTIME_ENABLED`
   - `DOCFLOW_TENANT_STRICT_TOOLS`
   - `DOCFLOW_TENANT_STRICT_DATA_SCOPE`
2. usage snapshot：
   - tenant requests
   - LLM tokens
   - queue wait ms
   - rate limited count
   - denied tool count
3. 日志字段统一：
   - `tenant_id`
   - `user_id`
   - `request_id`
   - `conv_id`
   - `model`
   - `tool_name`
4. 实现阶段完成后同步：
   - `.env.example`
   - `docker-compose.yml`
   - `doc/IMPLEMENTATION_TRACKER.md`
   - `doc/PROJECT_CHANGELOG.md`

验收：
- [ ] 灰度关闭时兼容当前单租户行为。
- [ ] 灰度开启后有明确 usage/limit/denied trace。
- [ ] 文档和实现状态同步，但不把阶段完成写成全量完成。

---

## 5. 建议文件变更清单

首轮实现预计涉及：

```text
core/tenant_runtime.py                   # 新增
core/security.py                         # token -> principal 映射
core/llm_client.py                       # LLM queue / limiter / usage
agents/base.py                           # tenant context + prompt suffix
api/main.py                              # tenant model selection / HTTP limiter / response trace / /skills 策略
mcp/tool_manager.py                      # tenant tool whitelist
workers/document_worker.py               # tenant payload / Redis key / dead letter
agents/background_runner.py              # worker pool + tenant task limiter
agents/task_system.py                    # task tenant/user scope
tests/test_tenant_runtime.py             # 新增
tests/test_api_security.py               # 扩展
tests/test_mcp_tool_manager.py           # 扩展
tests/test_agent_toolchain_foundation.py # 扩展
```

按审计结果决定是否改：

```text
memory/conversation_memory.py
memory/agent_memory.py
storage/document_store.py
storage/media_store.py
mcp/document_knowledge_base.py
mcp/document_skills.py
core/tool_result_store.py
core/compressed_origin_store.py
core/prompt_cache.py
```

---

## 6. 风险与约束

| 风险 | 处理 |
|---|---|
| 手动模型选择被租户默认模型覆盖 | Manual 模式保留硬契约，只能显式拒绝，不能静默替换 |
| invalid manual model 静默 fallback | 统一模型选择 helper，找不到返回 422 |
| 只过滤工具可见列表，执行路径仍可绕过 | `is_tool_allowed()` 和 `call()` 执行前二次校验 |
| `/skills` 泄露租户私有策略 | 保持 public metadata 或改成 Principal 过滤，二选一明确测试 |
| 显式 `doc_id/media_id` 绕过 metadata filter | access check + vector metadata filter + 绕过测试 |
| Redis/cache 遗漏租户 scope | 增加 key/helper 和 payload scope 测试 |
| prompt cache 被新运行时改造破坏 | 保留 `prompt_cache_tenant_id`，加入回归测试 |
| 流式请求提前释放并发槽 | stream generator 生命周期内持有 slot |
| legacy 数据无 tenant_id | 默认拒绝，兼容读取必须开关控制并记录 trace |
| 开启严格模式后影响本地开发 | dev 默认使用 `default` 租户和宽松配置 |

---

## 7. 推荐执行顺序

1. 完成 Phase 0 审计和只读测试。
2. 实现 Phase 1 身份和 Tenant Runtime 配置。
3. 实现 Phase 2 LLM 并发/队列/速率控制。
4. 实现 Phase 3 工具白名单。
5. 实现 Phase 4 Prompt/模型参数隔离。
6. 实现 Phase 5 数据/cache/Redis 范围补强。
7. 实现 Phase 6 长任务 worker pool。
8. Phase 7 灰度、观测、文档同步和全量回归。

每个阶段完成后必须：

- 更新对应测试。
- 运行专项测试。
- 更新 tracker/changelog。
- 不把“P0 已完成”写成“全量完成”。

---

## 8. 首批验收命令

实现阶段新增或扩展测试后执行：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_security.py -q
.venv\Scripts\python.exe -m pytest tests/test_mcp_tool_manager.py -q
.venv\Scripts\python.exe -m pytest tests/test_agent_toolchain_foundation.py -q
.venv\Scripts\python.exe -m pytest tests/test_tenant_runtime.py -q
```

完整回归在实现阶段末执行：

```powershell
.venv\Scripts\python.exe -m pytest -q
```

---

## 9. 暂不实现项

- 租户独立数据库实例。
- 分布式全局公平调度。
- 真实计费结算。
- 多地域任务调度。
- 自动学习型租户配额调整。
