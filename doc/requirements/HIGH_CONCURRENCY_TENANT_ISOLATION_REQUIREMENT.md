# DocFlow 高并发与多租户/多用户隔离 - 需求规格

日期：2026-06-25
状态：需求定义中，尚未进入实现

> 文档定位：定义 DocFlow 在 Agent/LLM 场景下的高并发、多租户隔离和多用户隔离要求。
> 对应计划：`../plans/HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md`。
> 核心原则：租户是平台级隔离单元，用户是租户内二级隔离单元；隔离必须覆盖身份、数据、工具、模型、Prompt、队列、缓存、限流和审计。

---

## 1. 审查结论

本需求基于 2026-06-25 的源码审查制定，当前结论是：DocFlow 已有一部分身份绑定、文档/媒体范围检查、向量检索范围字段、Memory scope policy 和 prompt cache tenant key 基础，但还没有形成完整的高并发、多租户运行时治理。

需要特别避免三个误判：

- 入口层有 `Principal(tenant_id, user_id, roles)` 不等于所有数据、工具、缓存和 LLM 调用都已经隔离。
- 文档/媒体/Memory 已有部分 scope 校验，不等于显式 `doc_id/media_id`、hybrid search、legacy fallback、tool result ref、compressed origin 等路径已经全部按 tenant 强制过滤。
- 已有 IP/path rate limit 和部分 prompt cache key，不等于已经具备租户级 LLM queue、worker pool、公平配额和 usage 审计。

---

## 2. 背景

Agent 系统的高并发主要来自 LLM、工具、检索、文档解析和后台任务。LLM 调用是典型 IO 密集型操作，适合异步并发，但必须有队列、并发槽和速率限制，否则会出现供应商限流、单租户耗尽资源、流式请求长期占用连接等问题。

多租户隔离不能只在请求入口做身份绑定。真正的隔离需要贯穿：

- API 认证和请求体身份覆盖。
- SQL、向量库、Memory、缓存、Redis、后台任务、trace 的 tenant/user scope。
- Agent 可见工具列表和实际工具调用时的二次校验。
- 租户级 System Prompt、模型参数、允许模型和资源配额。
- 用户级会话、长期 Memory、工具结果和权限。

---

## 3. 目标

1. 支持多个租户共用同一套服务实例，同时做到数据、工具、Prompt、模型参数和资源配额隔离。
2. 支持租户内多用户隔离，确保用户 A 不能读取或污染用户 B 的会话、Memory、文档、媒体、缓存和工具结果。
3. 支持多用户并发发起聊天、文档问答、工具调用和长任务处理，主 API 不因单个长任务阻塞。
4. 支持租户级和用户级观测：请求量、LLM 调用量、token 用量、限流、排队、失败和拒绝原因可审计。
5. 灰度开关关闭时不破坏现有单租户/本地开发体验。

---

## 4. 非目标

- 不在首期引入真实计费结算系统，只做资源统计、配额和限流基础。
- 不在首期实现跨数据库物理租户拆分，先完成逻辑隔离和可验证的命名空间隔离。
- 不在首期实现多地域部署和分布式全局公平调度；首期只要求单实例/单 worker 组内的租户并发边界正确。
- 不改变手动模型选择硬契约：`auto_mode=false` 且用户明确指定模型时，不能静默换模型；如模型不被租户允许，应明确拒绝。

---

## 5. 术语

| 术语 | 定义 |
|---|---|
| Tenant | 平台级隔离单元，所有数据、工具、Prompt、模型和配额默认按租户分区 |
| User | 租户内用户，用户之间隔离会话、Memory、工具结果和权限 |
| Session | 一次对话或渠道会话，通常由 `conv_id` 或 `session_key` 表示 |
| Tenant Runtime | 按租户加载的运行时配置、限流、排队、Prompt、模型和工具策略 |
| Tool Whitelist | 租户或用户可见、可调用的工具集合 |
| Public Cache | 显式标记为公共、且经测试证明不含用户私有信息的缓存 |

---

## 6. 当前基础能力快照

| 能力 | 当前状态 | 源码锚点与缺口 |
|---|---|---|
| 服务端身份对象 | 部分具备 | `core/security.py` 已有 `Principal(tenant_id,user_id,roles)` 和 dev/default principal；生产多 token 到多 tenant/user/role 的映射入口仍缺失 |
| API 请求身份绑定 | 部分具备 | `/chat`、`/documents/chat`、ReAct、Agent Memory 等会覆盖请求体身份；`GET /skills` 当前是公共 metadata 列表，后续需明确是否保持公开或按租户过滤 |
| 文档/媒体访问隔离 | 部分具备 | `DocumentStore`、`MediaStore` 已有 `tenant_id/user_id/conv_id` 与 session link；legacy fallback 必须继续显式开关和测试 |
| 向量检索隔离 | 部分具备 | 标准搜索支持 tenant/user/conv/doc/media metadata；显式 `doc_id`、allowed doc/media、hybrid search 路径依赖上游 access check 和局部过滤，必须补跨租户绕过测试 |
| Memory 隔离 | 部分具备 | `MemoryScopePolicy`、`AgentMemoryStore` 支持 tenant/user/session/doc scope；灰度开关关闭时仍需保留兼容语义并防止跨租户读取 |
| 工具结果与压缩原文 | 不完整 | `ToolResultStore` 主要按 user/conv/session 授权，`CompressedOriginStore` 缺少 tenant 维度，需纳入 tenant/user/session key |
| Prompt cache | 部分具备 | `core/prompt_cache.py` 支持 `prompt_cache_tenant_id` 进入 cache key；后续 LLM/Agent 调用必须稳定传递 tenant，且公共/私有 cache 要分开 |
| 请求限流 | 基础能力 | `api/main.py` 当前主要是 IP/path 限流，不是 Principal 解析后的 tenant/user 资源治理 |
| LLM 并发控制 | 缺失 | `core/llm_client.py` 还没有统一消费 tenant/user/request context 来做 tenant queue、semaphore、RPM/TPM |
| 租户工具白名单 | 缺失 | Agent whitelist、manifest、ActiveSkill 已存在；缺少租户/用户级可见和执行前二次校验 |
| 租户 Prompt/模型参数 | 缺失 | 租户级 prompt suffix、允许模型和默认参数未形成统一运行时；`/documents/chat` 手动模型找不到时仍存在回退默认模型的风险 |
| 长任务/Redis | 不完整 | `workers/document_worker.py` 使用全局 stream 名称，部分 payload 缺少 tenant/user/conv/request 字段；dead letter/replay 需要 scope 校验 |

---

## 7. 功能需求

### R-CTI-01：服务端身份可信绑定

优先级：P0

要求：
- 生产环境必须支持一个 token/API key 映射到明确的 `tenant_id/user_id/roles`。
- 请求体中的 `tenant_id/user_id/permission_level` 不能覆盖服务端认证出的 Principal。
- 所有用户直接访问的业务 API 必须使用 Principal 绑定后的身份；公开 metadata API 必须逐项标注公开原因和返回字段边界。
- token map 或配置文件解析失败时，生产环境必须 fail closed；不得记录明文 token。
- dev bypass 只允许在非生产环境使用。

验收标准：
- [ ] 同一接口使用不同 token 时，后端得到不同 `tenant_id/user_id/roles`。
- [ ] 请求体伪造其他 `tenant_id/user_id` 会被覆盖或拒绝。
- [ ] 生产环境未配置合法 token 时返回 401。
- [ ] 配置解析错误不会静默落到宽松默认值。

### R-CTI-02：租户运行时配置

优先级：P0

要求：
- 新增统一 Tenant Runtime 配置入口，支持 `default` 和按租户覆盖。
- 每个租户可配置：
  - `max_concurrent_llm`
  - `llm_queue_timeout_s`
  - `llm_requests_per_minute`
  - `llm_tokens_per_minute`
  - `http_requests_per_minute`
  - `allowed_tools`
  - `allowed_models`
  - `default_model`
  - `temperature`
  - `max_tokens`
  - `system_prompt_suffix`
  - `strict_tools`
  - `strict_data_scope`
- 配置来源支持环境变量 JSON 或配置文件路径。

验收标准：
- [ ] 未配置租户时使用 `default`。
- [ ] 指定租户配置能覆盖默认值。
- [ ] 生产严格模式下，配置解析失败时服务启动失败或明确拒绝请求。

### R-CTI-03：LLM 异步队列与并发控制

优先级：P0

要求：
- 所有 request-bound LLM 调用必须携带 `tenant_id/user_id/request_id/conv_id`。
- 覆盖范围包括主 Agent、planner fallback、tool-call stream、ContextCompactor、Critic/Supervisor/Synthesis、ExecutionRouter、MCP query rewrite/rerank/document summary、IntentRecognizer 等有请求上下文的 LLM 调用。
- 无用户请求上下文的内部任务必须显式使用 `default` 或 `system` tenant，并在 trace 中标注。
- LLM 客户端必须按 `tenant_id + provider/model` 使用异步 semaphore 控制并发。
- 超出并发时进入等待队列；等待超过 `llm_queue_timeout_s` 后返回明确排队超时错误。
- 流式响应必须在整个 stream 生命周期内持有并发槽。

验收标准：
- [ ] 同租户超过并发上限时请求被排队。
- [ ] 不同租户互不抢占同一个租户的并发槽。
- [ ] 流式请求未结束前不会释放并发槽。
- [ ] 排队超时错误能被 API 层、route trace 和日志明确展示。

### R-CTI-04：LLM 速率和 token 配额

优先级：P0

要求：
- 按租户限制每分钟 LLM 请求数。
- 按租户限制每分钟估算 token 数，并记录实际 usage：input/output/reasoning tokens。
- 速率限制优先排队等待；无法在 timeout 内获得额度时返回明确错误。
- 使用量聚合不得暴露其他租户的明细。

验收标准：
- [ ] 同租户超过 RPM/TPM 时进入等待或被限流。
- [ ] 使用量按 tenant 聚合。
- [ ] 限流日志包含 `tenant_id/request_id/model/retry_after`。

### R-CTI-05：HTTP 请求租户级限流

优先级：P1

要求：
- 在已有 IP/path 限流基础上，增加 Principal 解析后的租户/用户级限流。
- 对未认证路径保留 IP/path 限流。
- 对认证路径优先使用 `tenant_id:path` 和可选 `tenant_id:user_id:path` 限流。

验收标准：
- [ ] 同 IP 下不同租户的认证请求不会互相影响。
- [ ] 同租户超限返回 429，并带可观测原因。

### R-CTI-06：数据访问强制 tenant filter

优先级：P0

要求：
- 租户拥有的业务数据读写必须带 `tenant_id` 条件，用户私有数据还必须带 `user_id`。
- 公共配置、全局 metadata、admin 运维表必须显式标注 scope，不能混入用户私有内容。
- 向量库检索必须带 metadata filter：`tenant_id`，必要时加 `user_id/conv_id/doc_id/media_id`。
- 显式 `doc_id/media_id`、allowed doc/media、hybrid search 不得绕过 tenant/user/session 授权。
- Redis key、缓存 key、任务 key 必须使用租户维度或 payload scope 双重校验。
- legacy 数据兼容必须显式开关，默认不允许跨租户读取。

验收标准：
- [ ] 文档、媒体、Memory、工具结果、任务状态均有 tenant/user 范围测试。
- [ ] 搜索时无法通过 `doc_id/media_id` 绕过租户过滤。
- [ ] Redis/cache key 或 payload scope 可从测试中证明包含租户维度。

### R-CTI-07：租户级工具白名单

优先级：P0

要求：
- Agent 可见工具列表必须同时满足 Agent 白名单、manifest、ActiveSkill 和租户白名单。
- 工具实际调用时必须再次校验租户白名单，防止绕过可见列表直接调用。
- 租户白名单为空或未配置时使用默认兼容策略；生产环境可启用严格模式。
- `GET /skills` 若继续公开，只能返回不含租户私有策略的 metadata；若返回租户可见工具集，则必须要求 Principal。

验收标准：
- [ ] 租户 A 可见工具不影响租户 B。
- [ ] 被租户白名单拒绝的工具，即使直接调用也失败。
- [ ] 公开 skills metadata 不泄露租户私有配置。
- [ ] 审计日志记录拒绝原因。

### R-CTI-08：用户级工具权限

优先级：P1

要求：
- 在租户工具白名单基础上，支持按 role/user 覆盖。
- 高风险写操作、外部 MCP 连接、管理类工具必须经过权限和审批链路。
- 用户级权限不能提升超过租户上限。

验收标准：
- [ ] readonly 用户不能调用写工具。
- [ ] admin 用户也不能调用租户未开放工具。
- [ ] MCP 动态工具遵守租户和用户双重限制。

### R-CTI-09：租户级 System Prompt 和模型参数

优先级：P0

要求：
- 每个租户可追加 system prompt 后缀，用于租户策略、语气、合规约束。
- 每个租户可配置默认模型、允许模型和默认模型参数。
- 手动模型选择优先级必须保留：`auto_mode=false` 且用户指定模型时，不得被租户默认模型静默覆盖；如果模型不存在，返回 422；模型存在但不在租户允许列表，返回 403。
- Auto 模式下可使用租户默认模型作为候选或默认策略。
- `/chat`、`/documents/chat`、stream 路径的模型选择逻辑必须统一，避免同一参数在不同接口语义不同。

验收标准：
- [ ] 租户 prompt 后缀只影响当前租户请求。
- [ ] 手动模型选择不会被默认租户模型覆盖或静默回退。
- [ ] 租户参数进入 route trace，便于审计。

### R-CTI-10：长任务异步队列

优先级：P1

要求：
- 文档解析、索引、批量处理、后台 agent task 必须进入异步任务队列。
- 队列消息必须包含 `tenant_id/user_id/conv_id/request_id`，worker 处理前必须校验 payload scope。
- 首期要求单实例/单 worker 组内租户级任务并发限制；后续再扩展分布式公平调度。
- 失败任务进入 dead letter，并保留租户/用户审计字段。

验收标准：
- [ ] 长任务不阻塞主 HTTP 请求。
- [ ] 多 worker 并发处理时不会跨租户污染状态。
- [ ] dead letter replay 仍按租户权限校验。

### R-CTI-11：租户级缓存和工具结果隔离

优先级：P0

要求：
- ToolResultStore、CompressedOriginStore、PromptCache、RAG cache、rewrite/rerank cache 均需纳入 tenant/user/session/doc/media key 或明确 public scope。
- 已有 `prompt_cache_tenant_id` 机制必须被主 Agent、文档问答和内部 request-bound LLM 调用稳定传递，不得因新运行时改造退化。
- 可复用的公共缓存必须显式标记为 public，并确认不含用户私有信息。

验收标准：
- [ ] 用户 A 无法读取用户 B 的工具结果 ref 或 compressed origin。
- [ ] 租户 A 无法命中租户 B 的私有缓存。
- [ ] 公共缓存有独立测试证明不包含私有字段。

### R-CTI-12：观测、审计和故障可见性

优先级：P0

要求：
- trace/log 必须包含 `tenant_id/user_id/request_id/conv_id/model/tool_name`。
- 限流、排队、工具拒绝、权限拒绝、租户配置命中、legacy fallback 命中必须有结构化 trace。
- 提供租户 usage snapshot，至少包含请求数、token 数、限流数、排队超时数、工具拒绝数。
- fallback 行为必须保留原始错误类型，不能把 auth/quota/permission 错误包装成普通失败。

验收标准：
- [ ] 单次请求可从 request id 追踪到模型、工具、数据访问和限流结果。
- [ ] 租户级 usage 不泄露其他租户明细。

---

## 8. 安全要求

- 所有身份边界以服务端 Principal 为准。
- 所有跨租户读取默认拒绝。
- 所有 debug/admin 接口必须要求 admin role，并校验 tenant scope。
- 所有工具调用必须在执行前做租户/用户权限校验。
- 所有明文 token、API key、租户私有 Prompt 不得进入普通日志。
- 所有 fallback 和 legacy 兼容都必须可观测、可关闭、可测试。

---

## 9. 测试要求

最低测试覆盖：

- 单元测试：Tenant Runtime 配置解析、并发 semaphore、RPM/TPM 限流、工具白名单、cache key scope。
- API 测试：token 映射、请求体伪造身份被拒绝、租户 HTTP 限流、公开 endpoint 边界。
- 隔离测试：文档、媒体、Memory、工具结果、compressed origin、缓存、任务状态跨租户拒绝。
- 检索测试：显式 `doc_id/media_id`、allowed doc/media、hybrid search 不可绕过 tenant。
- 并发测试：同租户排队、跨租户并行、流式请求持槽、排队超时。
- 回归测试：手动模型选择不被租户默认模型覆盖，不因 invalid model 静默 fallback。

---

## 10. 验收总标准

- [ ] 所有 P0 需求完成并有自动化测试。
- [ ] 默认单租户开发模式不破坏。
- [ ] 多租户模式可通过配置启用，并能 fail closed。
- [ ] 高并发路径不会阻塞主线程。
- [ ] 租户/用户隔离可以用自动化测试证明，而不是只靠代码约定。
