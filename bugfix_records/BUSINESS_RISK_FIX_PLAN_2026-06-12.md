# 2026-06-12 业务风险修复修改计划

> 关联审计：`BUSINESS_RISK_AUDIT_2026-06-12.md`  
> 文档定位：把审计记录中的 SEC/DOCKER/TENANT/BUG/DEAD/TOOL/FLOW/MCP 等风险项整理成可执行修改计划。  
> 执行边界：本计划只描述修改顺序、改动范围、验收标准和回归方式；不代表对应代码已经完成。  
> 核心目标：先阻断越权、密钥、审批和文件写出风险，再处理可靠性、成本、外部渠道、文档状态和运维防护。

## 执行状态（2026-06-12）

本轮已完成并通过单元测试的范围：

- Phase 0 部分完成：`.dockerignore` 已排除 `.env` / `.env.*` / 运行时目录 / SQLite 数据库；生产环境 Swagger/OpenAPI 默认关闭；生产 CORS 禁止 `*`。
- Phase 1 部分完成：新增 `core/security.py`，提供 `Principal`、Bearer/API key 认证、`require_user()`、`require_admin()`；管理、审批、模型管理、任务、调度、知识库、ReAct 等敏感接口已接入鉴权依赖；`/chat`、`/documents/chat`、ReAct 请求会用服务端 principal 覆盖客户端自报 `user_id` / `permission_level`。
- Phase 2 部分完成：文件工具审批和 MCP/OpenClaw 审批增加 owner/tenant 过滤；`decided_by` / `revoked_by` 改为来自 principal，不再信任请求体。
- Phase 3 部分完成：文件路径包含判断从字符串 `startswith` 改为 `Path.relative_to()`；公开工具参数禁止覆盖 `output_dir`；ToolManager 对显式 JSON schema 默认拒绝 schema 外字段；`connect_mcp` / `disconnect_mcp_server` 改为仅 admin 权限可调用。
- Phase 4 部分完成：修复调度器回调调用 `_document_chat_impl()` 的传参错误；新增请求体大小限制和 API 级内存限流。
- Phase 5 部分完成：Feishu 普通事件必须通过 verification token 或加密事件校验；伪造事件会被忽略。
- Phase 6 部分完成：`TaskPanel` 改用统一 API client，不再直接 `fetch('/agent-tasks')`。

本轮未完成、仍需后续排期的范围：

- 密钥实际轮换、旧镜像清理、CI secret scanning。
- 完整 CSRF token 闭环。
- 文档、媒体、记忆、任务、知识库历史数据的 owner/tenant 迁移。
- Redis 版分布式限流和 LLM 成本预算持久化闭环。
- `LLMProviderRouter` 深度接入所有生产链路。
- Nginx CSP/HSTS/HTTPS 模板落地。
- trace/tool result 加密、TTL、脱敏策略的生产化治理。

验证结果：

```powershell
python -m pytest
# 690 passed

cd frontend
npm test -- --run
# 33 passed

npm run build
# passed
```

---

## 0. 总体策略

本轮修复不能按“功能模块好不好用”排序，而要按业务风险传播链排序：

1. 先止血：密钥、Docker 镜像、公开管理接口、CORS、Swagger 暴露面。
2. 再建立身份事实：所有权限、租户、审批、任务、模型、知识库操作必须从服务端 principal/claims 派生，不能信任客户端自报字段。
3. 再补工具兜底：ToolManager、文件工具、ReAct executor、MCP 管理工具必须在最底层也能拒绝越权调用。
4. 再修运行时可靠性：调度器、Provider fallback、速率限制、上传限流、成本预算。
5. 最后同步文档和部署防护，避免把“代码骨架存在”误判成“生产可用”。

关键约束：

- 文件工具审批 `/permissions/*` 与 MCP/OpenClaw 审批 `/approvals/*` 继续保持两套语义，不强行合并。
- Hook 只能作为横切治理入口，不能成为唯一权限防线；ToolManager 和服务端依赖必须有兜底拒绝能力。
- 所有涉及 `.env` 的处理只记录变量名，不写入密钥明文。
- 业务代码改动前先补最小安全测试，避免后续重构掩盖越权回归。

---

## 1. Phase 0：立即止血

**目标**：在大改认证体系前，先降低已经确认的高危暴露面。

**覆盖风险**：SEC-004、DOCKER-001、SEC-001 的公开暴露面、NGX-001、DOCKER-002。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `.dockerignore` | 增加 `.env`、`.env.*`、本地输出、缓存、数据库、日志等排除规则。 |
| `.env.example` | 确保只保留占位符，不包含可误用的真实格式密钥。 |
| `api/main.py` | 生产环境关闭或限制 `/docs`、`/redoc`、`/openapi.json`；管理类端点先加临时保护开关。 |
| 部署脚本/镜像产物 | 清理旧镜像，重新构建不含 `.env` 的镜像。 |
| `docker-compose.yml` | 修复硬编码默认密码（`REDIS_PASSWORD`、`SEARXNG_SECRET`）；生产环境基础设施端口不绑定宿主机或仅绑定 `127.0.0.1`。 |
| 密钥管理 | 轮换 `.env` 中所有疑似真实密钥，并检查 git 历史、日志、CI artifact。 |

### 实施步骤

1. 更新 `.dockerignore`，本地执行一次 Docker build 上下文检查，确认 `.env` 不会进入镜像。
2. 轮换并失效旧密钥：DeepSeek、GLM、OpenAI、Feishu app id/secret/encrypt key。
3. 加生产环境保护：当 `DOCFLOW_ENV=production` 时，默认禁用公开 Swagger UI 或强制走 admin 鉴权。
4. 修复 `docker-compose.yml`：所有基础设施端口仅绑定 `127.0.0.1`（或移除 ports 仅用内部网络）；`SEARXNG_SECRET` 改为 `${SEARXNG_SECRET:-}`；`REDIS_PASSWORD` 移除硬编码默认值；ChromaDB 增加认证配置。
5. 对管理、审批、模型、任务、调度端点增加临时 feature flag 或 admin guard，作为正式鉴权前的止血措施。

### 验收标准

- 构建上下文和镜像中查不到 `.env` 及真实密钥变量值。
- 旧密钥全部失效，新密钥只存在受控 `.env` 或 secret manager。
- 生产环境无法匿名访问 Swagger UI 和管理类接口。
- 生产环境基础设施端口（Redis/ChromaDB/SearXNG/Prometheus/Grafana）不暴露到宿主机公网接口。
- `SEARXNG_SECRET`、`REDIS_PASSWORD` 无硬编码默认值，未配置时服务启动失败或生成随机密码。
- 本阶段不要求完整用户体系，但必须把最危险的匿名入口先挡住。

### 回归测试

```powershell
python -m pytest tests/test_docker_startup_config.py
```

需要新增或补充：

- Docker build context 不包含 `.env` 的测试或脚本检查。
- 生产模式下 `/docs`、`/redoc`、`/openapi.json` 的访问控制测试。

---

## 2. Phase 1：统一认证、CORS 与管理员边界

**目标**：建立服务端身份事实，所有敏感接口统一依赖 `current_user` / `principal`。

**覆盖风险**：SEC-001、SEC-002、SEC-007、SEC-008、COST-001 的前置条件。

### 设计要求

新增轻量认证模块，先支持本地开发和生产两套模式：

| 模式 | 行为 |
| --- | --- |
| development | 未带 token 时生成固定本地 principal，保证本地测试和开发可用；可通过 `DOCFLOW_DEV_*` 环境变量调整。 |
| production | 禁止匿名访问敏感接口；支持 Bearer token、API key 或后续 JWT/session 扩展。 |

建议新增结构：

```text
core/security.py
  Principal
  get_current_principal()
  require_user()
  require_admin()
  require_csrf()
  get_request_context()
```

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `api/main.py` | 给管理、审批、模型、任务、调度、知识库、文档聊天端点加 `Depends(...)`。 |
| `api/main.py` CORS 配置 | `allow_origins` 改为从环境变量读取 allowlist；生产禁止 `*`。 |
| `frontend/src/api/docflow.ts` | 为统一 API client 增加认证 header、CSRF header 预留。 |
| `frontend/src/components/controls/PermissionSelector.tsx` | 移除或降级 `admin` 手动选择，改为展示服务端返回角色。 |
| `mcp/tool_manifest.py` / `mcp/tool_manager.py` | `permission_level` 不再信任请求体，改从 principal 派生。 |

### 实施步骤

1. 引入 `Principal`：`user_id`、`tenant_id`、`roles`、`permission_level`、`auth_source`。
2. `DocumentChatRequest` 保留兼容字段时只能作为 debug 输入；正式权限由 `Principal.permission_level` 覆盖。
3. 所有敏感路由接入 `require_user()` 或 `require_admin()`。
4. CORS 改为环境变量 `DOCFLOW_CORS_ORIGINS`，生产环境启动时拒绝空 allowlist 或 `*`。
5. 增加 CSRF 基础能力：对 cookie/session 模式的状态变更端点要求 CSRF token；API key/Bearer 模式可豁免但必须记录 auth source。
6. 在统一 API client 中集中处理 token、CSRF、API base，禁止组件直接 `fetch()` 新敏感接口。

### 验收标准

- 未认证访问 `/admin/*`、`/permissions/*`、`/approvals/*`、`/models/*`、`/agent-tasks/*`、`/schedules/*` 返回 401。
- 普通用户访问 admin 能力返回 403。
- 客户端提交 `permission_level=admin` 不会提升服务端权限。
- 生产 CORS 不允许 `allow_origins=["*"]`。
- 状态变更接口具备 CSRF 或 Bearer/API key 认证豁免逻辑。

### 回归测试

需要新增：

```text
tests/test_api_authz.py
tests/test_cors_security.py
tests/test_permission_level_server_side.py
```

保留并运行：

```powershell
python -m pytest tests/test_hook_and_permission_alignment.py tests/test_mcp_approval.py tests/test_openclaw_action_governance.py
```

---

## 3. Phase 2：审批身份绑定与租户隔离

**目标**：阻断“看见/批准别人的操作”和“自报 id 读写别人数据”的风险。

**覆盖风险**：SEC-003、TENANT-001、KB-001、DATA-002 的基础 owner 字段。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `agents/permission.py` | 审批记录增加 owner、tenant、conv_id、request_id、tool_name、expires_at、risk_level。 |
| `agents/approval_lifecycle.py` | MCP/OpenClaw 审批增加 owner/tenant/scope 过滤与审批人来源校验。 |
| `api/main.py` | `/permissions/pending`、approve、deny 和 `/approvals/*` 都从 principal 获取操作者。 |
| `storage/document_store.py` | 文档记录增加 owner/tenant 查询过滤。 |
| `storage/media_store.py` | 媒体资产增加 owner/tenant 查询过滤。 |
| `memory/conversation_memory.py` | conv/user/tenant 绑定，拒绝跨 tenant 读取。 |
| `mcp/document_knowledge_base.py` / `mcp/knowledge_base.py` | 区分 tenant scoped KB 与 global KB；写入必须携带来源和 owner。 |

### 实施步骤

1. 审批 ID 改为完整 UUID 或不可枚举 token，短 8 位 ID 仅保留历史兼容读取。
2. `pending` 只返回当前 principal 有权查看的审批项。
3. approve/deny 校验审批项 owner、tenant、conv_id、tool_name、过期时间、审批人角色。
4. replay 前重新执行权限校验，禁止仅凭 `approval_granted=True` 跳过策略。
5. 文档、媒体、记忆、任务、知识库写入统一记录 owner/tenant。
6. 迁移旧数据：缺 owner 的历史数据标记为 `legacy`，默认只允许 admin 或本地开发模式读取。

### 验收标准

- 用户 A 看不到、批准不了用户 B 的待审批项。
- `decided_by` 不再从请求体信任，审计日志中的审批人来自 principal。
- 自报 `user_id`、`conv_id`、`doc_id` 不能跨租户读取或污染数据。
- 全局知识库写入必须是 admin 或明确授权的系统任务。

### 回归测试

需要新增：

```text
tests/test_approval_owner_binding.py
tests/test_tenant_isolation.py
tests/test_knowledge_base_tenant_scope.py
```

保留并扩展：

```powershell
python -m pytest tests/test_document_knowledge_base.py tests/test_media_store.py tests/test_document_chat_sources.py
```

---

## 4. Phase 3：文件工具、ToolManager 与 ReAct 路径兜底

**目标**：修复额外参数注入、路径前缀绕过、legacy ReAct 绕过文件权限 hook 的组合风险。

**覆盖风险**：SEC-005、SEC-006、TOOL-001、RCE-001 的工具入口前置。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `mcp/tool_manager.py` | 参数校验默认拒绝 schema 外字段；为少数兼容工具提供显式 allow_extra 开关。 |
| `tools/file_tools.py` | `_resolve_path()` 使用 `Path.resolve()` + `relative_to()` 或 `os.path.commonpath()`，不再用字符串 `startswith`。 |
| `agents/permission.py` | `_outside_output()` 使用同样的路径包含判断。 |
| `agents/permission_hooks.py` | 文件权限 hook 校验所有会影响落盘位置的参数。 |
| `agents/react_executor.py` | legacy ReAct executor 调用 ToolManager 前接入同一 policy 或直接复用统一工具执行入口。 |
| `api/main.py` | `_normalize_file_tool_params()` 只做格式兼容，不透传 schema 外高危参数。 |

### 实施步骤

1. 在 `Tool` 或 `ToolSpec` 增加严格参数模式，默认 `additionalProperties=false`。
2. `MCPToolManager.call()` 在 handler 前剔除或拒绝额外字段；安全类工具必须拒绝而不是静默剔除。
3. 移除公开文件工具对 `output_dir` 的外部可控性；如需内部指定，必须走 server-only context。
4. 统一路径校验 helper，并在 file tools 与 PermissionGate 中共用。
5. legacy ReAct executor 执行文件写入、编辑、导出时必须得到与 BaseAgent 路径一致的审批/拒绝结果。
6. 对 MCP stdio/adhoc 管理工具叠加 admin guard 和审批 owner 绑定。

### 验收标准

- 传入 `output_dir`、未知字段、`../output_evil/file.txt`、符号链接路径均不能写出允许目录。
- ToolManager 拒绝 schema 外字段的行为有测试覆盖。
- BaseAgent、legacy ReAct、API 直调对同一文件工具给出一致权限结果。
- MCP 管理工具不能被普通用户或未认证请求触发。

### 回归测试

需要新增：

```text
tests/test_tool_argument_strictness.py
tests/test_file_path_containment.py
tests/test_react_executor_permission_policy.py
```

保留并扩展：

```powershell
python -m pytest tests/test_hook_and_permission_alignment.py tests/test_agent_toolchain_foundation.py tests/test_react_executor.py tests/test_mcp_runtime_guards.py
```

---

## 5. Phase 4：运行时可靠性、防滥用与成本闭环

**目标**：修复已经存在但不可用的调度/容灾能力，并补上 DoS、限流、成本预算。

**覆盖风险**：BUG-001、DEAD-001、SEC-008、SEC-009、DOS-002、COST-001。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `api/main.py` scheduler 初始化 | 修复 `_scheduler_trigger(entry)` 调用 gateway/orchestrator 的传参错误。 |
| `agents/orchestrator.py` / model routing 相关模块 | 将 `LLMProviderRouter` 接入真实 chat/documents chat 链路。 |
| `api/main.py` | 增加全局或 router 级请求体大小限制。 |
| 上传接口 | multipart 上传改为流式读取并边读边限流，避免先整包入内存。 |
| `gateway/router.py` / API middleware | 统一速率限制，按 user/tenant/IP/route 维度计数。 |
| LLM 调用入口 | 增加预算策略：每用户/租户/会话 token、调用次数、并发、模型白名单。 |

### 实施步骤

1. 为调度器触发写失败复现测试，再修 `_scheduler_trigger` 传参。
2. Provider fallback 先接入单一主链路，验证主 provider 失败后能切到备用 provider，并记录降级原因。
3. API middleware 加 `Content-Length` 快速拒绝；无长度请求按流式读取上限拒绝。
4. 文件/媒体上传改为 chunk 读取，超过阈值立即中止。
5. 速率限制先用内存实现，后续生产可替换 Redis；接口保留统一抽象。
6. LLM 成本预算与认证 principal 绑定，未认证请求不能触发高成本链路。

### 验收标准

- 定时任务真实触发不再 TypeError，并能形成“调度 -> agent/gateway -> 回复/记录”的闭环。
- 主模型 provider 故障时可自动 fallback，且审计记录能看出 fallback 发生。
- 超大 JSON 和 multipart 请求在进入业务逻辑前被拒绝。
- 单用户/租户高频请求返回 429。
- 超预算 LLM 调用被拒绝或降级。

### 回归测试

需要新增：

```text
tests/test_scheduler_trigger_runtime.py
tests/test_provider_router_integration.py
tests/test_request_size_limit.py
tests/test_upload_stream_limit.py
tests/test_api_rate_limit.py
tests/test_llm_budget_guard.py
```

保留并扩展：

```powershell
python -m pytest tests/test_openclaw_phase3_6.py tests/test_model_fallback.py tests/test_auto_router.py tests/test_multimodal_api.py
```

---

## 6. Phase 5：Feishu/OpenClaw 与 MCP 生产可用性校准

**目标**：让外部渠道和 MCP 的“文档状态、默认配置、真实运行能力”一致，并阻断伪造事件与本地命令执行入口。

**覆盖风险**：FLOW-001、MCP-001、RCE-001、DOC-002 的专项状态。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `gateway/router.py` | `gateway_from_env()` 读取 allowed channels、authorized senders、tenant allowlist。 |
| `gateway/adapters/feishu.py` | 普通事件校验签名、加密或 verification token；未校验直接拒绝。 |
| `gateway/adapters/feishu_ws.py` | WS 消息 sender/app/tenant 校验与 principal 映射。 |
| `mcp/mcp_registry.py` | 真实 registry 配置示例、server allowlist、命令路径限制。 |
| `mcp/tool_manager.py` | MCP stdio/connect 管理工具强制 admin + 审批 owner + server allowlist。 |
| `doc/plans/MCP_DYNAMIC_SERVER_PLAN.md` 等文档 | 把骨架完成、本地可用、生产可用分开标记。 |

### 实施步骤

1. `GATEWAY_ALLOWED_CHANNELS`、`GATEWAY_AUTHORIZED_SENDERS`、`GATEWAY_TENANT_ALLOWLIST` 统一从环境变量读取。
2. Feishu challenge 与普通事件都必须验证来源；伪造事件不能进入 gateway。
3. Feishu E2E 测试覆盖 challenge、文本消息、异步回复、非法签名、未授权 sender。
4. MCP registry 只允许配置文件中的 server；adhoc command 默认关闭。
5. stdio command 做路径 allowlist，禁止 shell 拼接和任意命令。
6. 更新 MCP/OpenClaw 文档状态，不再把未验证生产链路标为完成。

### 验收标准

- 默认配置下 Feishu 行为明确：未配置即关闭，完整配置后才可用。
- 伪造 Feishu 事件不能触发任务。
- MCP connect 只能连接 allowlist server，普通用户无权触发。
- MCP HTTP/streamable transport 未实现时，文档明确标红，不写成 completed。

### 回归测试

需要新增或扩展：

```text
tests/test_feishu_event_security.py
tests/test_mcp_registry_allowlist.py
tests/test_mcp_stdio_command_guard.py
```

保留：

```powershell
python -m pytest tests/test_openclaw_gateway.py tests/test_openclaw_action_governance.py tests/test_mcp_client.py tests/test_mcp_runtime_guards.py
```

---

## 7. Phase 6：数据治理、前端统一调用、运维安全与文档校准

**目标**：清理剩余 P2/P3 风险，保证长期维护时不会再次误判状态。

**覆盖风险**：DATA-001、DATA-002、CFG-001、CFG-002、DOC-001、DOC-002、FE-001、NGX-002、QLT-001。

### 改动范围

| 文件/位置 | 修改内容 |
| --- | --- |
| `core/tool_result_store.py` / trace 存储 | 参数、observation、工具结果脱敏；增加 TTL、最大大小、加密预留。 |
| `agents/context_compactor.py` | 开启四级压缩前检查脱敏、TTL、落盘策略。 |
| `frontend/src/components/TaskPanel.tsx` | 改用 `frontend/src/api/docflow.ts` 的统一 API client。 |
| `nginx` / 部署配置 | 增加 CSP、HSTS、HTTPS 示例和生产开关。 |
| `api/main.py` 生命周期代码 | 去除重复 global 和易误判初始化状态的结构。 |
| `doc/IMPLEMENTATION_TRACKER.md` / `doc/plans/*` | 同步“代码骨架、测试通过、生产可用、默认启用”四种状态。 |

### 实施步骤

1. 定义统一脱敏规则：API key、token、authorization、cookie、文件内容片段、模型响应中的疑似密钥。
2. trace/tool result 落盘前执行脱敏，并限制单条记录大小。
3. TaskPanel 改用统一 client，继承 auth、CSRF、base URL、错误处理。
4. Nginx 生产模板补 CSP/HSTS/HTTPS，开发模板保留宽松配置但标注用途。
5. 清理 `api/main.py` 生命周期重复代码，补启动/关闭初始化状态测试。
6. 文档统一加状态字段：`骨架已实现`、`本地测试通过`、`默认启用`、`生产可用`。

### 验收标准

- SQLite 审计表和 ReAct trace 中不保存明文密钥或完整敏感文件内容。
- TaskPanel 不再直接 `fetch()` 敏感任务接口。
- 生产 Nginx 配置具备 CSP、HSTS、HTTPS。
- 文档不会把默认关闭或未 E2E 的能力标成生产完成。
- `api/main.py` 启停逻辑测试可稳定判断初始化状态。

### 回归测试

需要新增：

```text
tests/test_trace_redaction.py
tests/test_frontend_taskpanel_api_client.ts
tests/test_api_lifecycle_startup.py
```

保留：

```powershell
python -m pytest tests/test_tool_result_store.py tests/test_context_compactor.py
cd frontend
npm test
```

---

## 8. 推荐执行顺序

| 顺序 | 阶段 | 是否可并行 | 备注 |
| --- | --- | --- | --- |
| 1 | Phase 0 立即止血 | 否 | 密钥和 Docker 泄露必须先处理。 |
| 2 | Phase 1 统一认证 | 否 | 后续 owner、审批、限流都依赖 principal。 |
| 3 | Phase 2 租户与审批绑定 | 部分可并行 | 存储 owner 字段和审批 owner 字段可分支开发，但验收要一起跑。 |
| 4 | Phase 3 工具兜底 | 部分可并行 | ToolManager 严格参数和路径校验必须同步验收。 |
| 5 | Phase 4 可靠性与防滥用 | 可并行 | 调度器、provider fallback、限流可拆小 PR。 |
| 6 | Phase 5 外部渠道与 MCP | 可并行 | Feishu 与 MCP 可分开，但都依赖 Phase 1/2 的 principal。 |
| 7 | Phase 6 治理与文档 | 可并行 | 不阻塞前面修复，但不能晚于上线验收。 |

建议 PR 拆分：

1. `security-stop-bleeding`：Phase 0。
2. `auth-principal-and-cors`：Phase 1。
3. `approval-tenant-binding`：Phase 2。
4. `toolmanager-file-policy-hardening`：Phase 3。
5. `runtime-limits-and-fallback`：Phase 4。
6. `feishu-mcp-production-guardrails`：Phase 5。
7. `data-governance-doc-sync`：Phase 6。

---

## 9. 最小上线门槛

如果只能先做一轮最小上线修复，必须至少完成以下清单：

- [ ] `.dockerignore` 排除 `.env`，旧镜像和旧密钥已处理。
- [ ] 生产环境 Swagger UI 不再匿名公开。
- [ ] 生产环境基础设施端口不绑定 `0.0.0.0`，仅 `127.0.0.1` 或内部网络。
- [ ] `SEARXNG_SECRET`、`REDIS_PASSWORD` 无硬编码默认值。
- [ ] CORS 生产 allowlist 生效。
- [ ] 管理、审批、模型、任务、调度接口必须认证。
- [ ] 客户端 `permission_level=admin` 不能提升权限。
- [ ] 审批 pending/approve 绑定 owner/tenant/session。
- [ ] ToolManager 拒绝 schema 外参数。
- [ ] 文件路径校验不再使用字符串 `startswith`。
- [ ] 超大 JSON/multipart 请求在业务逻辑前被拒绝。
- [ ] 关键回归测试通过，并更新 `BUGFIX_LOG.md` 与 `doc/analysis/TESTING_OVERVIEW.md`。

---

## 10. 验证总入口

阶段性验证：

```powershell
python -m pytest tests/test_hook_and_permission_alignment.py tests/test_mcp_approval.py tests/test_agent_toolchain_foundation.py
python -m pytest tests/test_openclaw_action_governance.py tests/test_openclaw_gateway.py tests/test_openclaw_phase3_6.py
python -m pytest tests/test_document_knowledge_base.py tests/test_media_store.py tests/test_tool_result_store.py
cd frontend
npm test
```

最终验证：

```powershell
python -m pytest
cd frontend
npm test
npm run build
```

手动验收：

1. 匿名访问敏感接口返回 401。
2. 普通用户访问 admin 接口返回 403。
3. 用户 A 无法看到或批准用户 B 的审批项。
4. 构造 `permission_level=admin` 请求不能绕过文件权限。
5. 构造 schema 外 `output_dir` 或路径绕过参数不能写出允许目录。
6. 超大 JSON 和超大上传请求被限流或拒绝。
7. Feishu 伪造事件不能进入 gateway。
8. MCP stdio 不能启动未授权命令。

---

## 11. 记录与收尾

每个阶段完成后需要同步三类记录：

1. `BUGFIX_LOG.md`：记录实际修复、证据、根因、测试结果。
2. `doc/analysis/TESTING_OVERVIEW.md`：记录本阶段新增/运行的测试命令和结果。
3. 相关计划/需求文档：把状态改成真实口径，区分“已实现代码”“已测试”“默认启用”“生产可用”。

未完成项不要写成已完成；如果只做了临时 guard 或 feature flag，必须在记录里标明它是止血措施，而不是最终鉴权体系。
