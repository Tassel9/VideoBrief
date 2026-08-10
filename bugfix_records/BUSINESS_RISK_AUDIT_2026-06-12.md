# 2026-06-12 业务漏洞综合审计记录

> 记录范围：结合当前代码、`doc/` 下需求与计划、以及两份粘贴审计文本整理。  
> 操作边界：本记录只标记问题与修复建议，不修改业务代码。  
> 敏感信息处理：`.env` 中疑似真实密钥仅记录变量名和行号，所有值均已脱敏。

## 2026-06-12 修复进展

本审计中的部分高风险项已经进入第一轮修复并通过回归测试：

- 已修复/缓解：DOCKER-001、SEC-001 部分、SEC-002 部分、SEC-003 部分、SEC-005、SEC-006 部分、SEC-008 基础限流、SEC-009 基础请求体限制、BUG-001、TOOL-001、FLOW-001 部分、RCE-001 中 MCP 管理工具权限入口、FE-001。
- 已新增测试：`tests/test_api_security.py`、`tests/test_business_risk_hardening.py`，并扩展 `tests/test_mcp_approval.py`、`tests/test_openclaw_phase3_6.py`。
- 已验证：`python -m pytest` 通过 690 项；`cd frontend && npm test -- --run` 通过 33 项；`npm run build` 通过。
- 未完成：密钥实际轮换、旧 Docker 镜像清理、完整 CSRF、历史数据 owner/tenant 迁移、LLM 成本预算闭环、Nginx CSP/HSTS/HTTPS、Provider Router 深度接入和 trace/tool result 生产化数据治理仍需后续排期。

## 总体判断

当前项目已经具备较多核心能力代码：文档问答、ReAct 工具调用、文件工具、权限审批、OpenClaw/Feishu 入口、MCP 框架、上下文压缩、工具结果存储等。但从实际业务上线角度看，最大风险不是“功能有没有代码”，而是：

1. HTTP 层缺少统一鉴权与租户边界。
2. 客户端可直接上送 `permission_level=admin`，服务端把它当作权限事实。
3. 审批接口、调度接口、任务接口、模型接口、文件工具接口缺少用户身份绑定。
4. 文件工具存在额外参数与路径前缀绕过风险。
5. 调度器回调存在传参错误（BUG-001），主动调度功能实际不可用。
6. 跨 Provider 故障切换代码已编写但从未接入生产链路（DEAD-001）。
7. ToolManager 不拒绝 schema 外参数，存在额外参数注入风险（TOOL-001）。
8. `.dockerignore` 漏排 `.env`，Docker 镜像内含真实密钥（DOCKER-001）。
9. 无 CSRF 保护、无速率限制、无请求体大小限制（SEC-007/008/009）。
10. Swagger UI 公网可访问，缺少 CSP 头和 HTTPS 加密（NGX-001/002）。
11. 基础设施服务端口全绑定宿主机，含硬编码默认密码（DOCKER-002）。
12. 文档状态与运行时事实不一致，容易把"骨架已实现"误判为"生产可用"。

这些问题会直接影响真实业务中的数据安全、越权操作、审批绕过、定时任务可靠性、多模型容灾能力、Docker 供应链安全、API 暴露面、基础设施暴露面和审计可信度。

## 优先级总览

| 编号 | 优先级 | 风险点 | 业务影响 |
| --- | --- | --- | --- |
| SEC-001 | P0 | API 无统一鉴权，CORS 全开，管理/审批/模型/任务接口公开 | 任意访问者可读取状态、触发重试、注册模型、批准操作 |
| SEC-002 | P0 | 客户端可自提权为 `admin`，服务端直接信任 | 文件审批和工具权限可被绕过 |
| SEC-003 | P0 | 审批 pending/approve 接口无身份与会话绑定 | 任意人可查看待审批并批准原始工具调用 |
| SEC-004 | P0 | `.env` 存在疑似真实 API/Feishu 密钥 | 密钥泄露后可造成外部服务滥用与业务数据泄露 |
| SEC-005 | P0/P1 | 文件工具 `output_dir` 额外参数和 `startswith` 路径校验可绕过根目录 | 可写出 `output/` 外部文件 |
| SEC-006 | P1 | legacy ReAct executor 直连 ToolManager，绕过 BaseAgent 文件权限 hook | ReAct 路径下文件工具审批可能失效 |
| DOCKER-001 | P0 | `.dockerignore` 缺少 `.env` 排除规则，`COPY . .` 将真实密钥打包进 Docker 镜像 | 任何人拉取镜像即可提取全部 API 密钥 |
| SEC-007 | P1 | 无 CSRF 保护，状态变更端点无 token 和 SameSite cookie | 浏览器端跨站请求可触发审批/任务/模型操作 |
| SEC-008 | P1 | 全 API 端点无速率限制 | 可被暴力调用、资源耗尽或撞库 |
| SEC-009 | P2 | 非文件上传端点（如 `/chat`）无请求体大小限制 | 超大 JSON payload 可导致内存耗尽（DoS） |
| TENANT-001 | P0/P1 | 文档、媒体、记忆、任务缺少服务端 owner/tenant 绑定 | 用户可通过自报 `user_id`/`conv_id`/`doc_id` 读取或污染他人数据 |
| KB-001 | P1 | `/knowledge/add`、`/knowledge/upload` 可写全局知识库且缺少来源治理 | 任意调用方可污染所有用户共享 RAG 结果 |
| DOS-002 | P1 | 文件/媒体上传先 `await file.read()` 后检查大小 | 超大 multipart 请求会先占用内存，再返回 413 |
| DATA-002 | P1 | action audit 和 ReAct trace 明文保存参数、结果、observation | 文件内容、模型参数、潜在密钥会进入 SQLite 审计表 |
| RCE-001 | P0（条件触发） | MCP stdio 连接会按 registry/adhoc command 启动本地进程 | MCP 开启且审批被绕过时，可演变为远程命令执行入口 |
| COST-001 | P1 | LLM/eval/model 调用无强制预算和限流闭环 | 未授权调用可快速消耗模型额度 |
| FE-001 | P3 | `TaskPanel` 绕过统一 API client，直接 `fetch('/agent-tasks')` | 未来接入鉴权后任务面板容易漏带 token 或打错 API base |
| NGX-001 | P2 | Swagger UI (`/docs`, `/redoc`, `/openapi.json`) 无 IP 限制和鉴权，公网可访问 | API 完整 schema、所有端点、请求模型暴露给任意访问者 |
| NGX-002 | P2 | Nginx 缺少 CSP 头；HSTS 仅注释未启用；HTTPS 整段注释 | LLM 生成内容无 XSS 防护；数据传输无加密 |
| DOCKER-002 | P1 | Redis/ChromaDB/SearXNG/Grafana/Prometheus 端口全部绑定宿主机，含硬编码默认密码 | 基础设施服务暴露面大，默认凭证可被利用 |
| DOC-003 | P3 | `IMPLEMENTATION_TRACKER` 声称 `duckduckgo-search>=5.0` 依赖，但 `requirements.txt` 中并无此项 | 文档声称的依赖与实际不符 |
| FLOW-001 | P1 | Feishu/OpenClaw 入口存在但默认网关只允许 `webchat`，且事件校验不足 | Feishu 真实链路可能不可用或可被伪造请求触发 |
| MCP-001 | P1/P2 | MCP 文档标记接近完成，但运行默认关闭、无真实 registry、HTTP transport 未实现 | 生产交付能力被高估 |
| CFG-001 | P2 | 本地 `.env` 与 Docker feature flags 不一致 | 本地运行会静默关闭多智能体/工具链能力 |
| DATA-001 | P2 | 上下文压缩/工具结果持久化默认关闭；开启后缺少脱敏/加密/保留策略 | 敏感对话和工具输出可能落盘 |
| BUG-001 | P1 | 调度器回调传参错误，定时任务触发时 TypeError | 主动调度功能实际不可用 |
| DEAD-001 | P1 | `LLMProviderRouter` 从未接入生产链路，跨 Provider 故障切换不生效 | 多模型容灾能力名存实亡 |
| TOOL-001 | P1 | `ToolManager` 参数校验不拒绝 schema 外字段 | 存在额外参数注入改变文件落盘位置的风险 |
| CFG-002 | P2 | `ContextCompactor` 完整四级压缩管线默认关闭 | 长对话自动压缩能力在默认部署中不生效 |
| DOC-001 | P2 | 实现追踪文档与代码现实不一致 | 排期、验收和交付风险被掩盖 |
| DOC-002 | P2 | `IMPLEMENTATION_TRACKER` 与 `OPENCLAW_PLAN` 对同一功能状态描述完全相反 | 排期决策被严重误导 |
| QLT-001 | P3 | `api/main.py` 生命周期代码存在重复 `global` 等质量问题 | 可维护性下降，易误判初始化状态 |

---

## SEC-001 - API 无统一鉴权，CORS 全开，管理接口公开

**优先级**：P0  
**状态**：仅记录，未修复

### 证据

- `api/main.py:855-860` 配置 `CORSMiddleware`，`allow_origins=["*"]`、`allow_methods=["*"]`、`allow_headers=["*"]`。
- 多个敏感接口未看到 `Depends(...)`、Bearer/JWT、session 校验或管理员校验：
  - `/chat`: `api/main.py:1043`
  - `/admin/dead-letter`: `api/main.py:1497-1523`
  - `/monitor`: `api/main.py:1528`
  - `/metrics`: `api/main.py:1536`
  - `/models/reload`: `api/main.py:2008`
  - `/models/custom`: `api/main.py:2020-2048`
  - `/permissions/pending`: `api/main.py:2080-2085`
  - `/permissions/{approval_id}/approve`: `api/main.py:2088-2107`
  - `/agent-tasks`: `api/main.py:3035-3065`
  - `/schedules`: `api/main.py:3070-3102`
  - `/approvals/pending`: `api/main.py:3144-3150`
  - `/approvals/{approval_id}/approve`: `api/main.py:3154-3175`

### 业务风险

只要服务暴露到内网或公网，未授权请求就能查看监控、读取待审批、批准工具调用、重试任务、管理调度、注册模型或重放死信任务。CORS 全开会进一步扩大浏览器侧 CSRF/跨站调用风险，尤其当前接口又缺少身份校验。

### 建议修复

1. 增加统一认证依赖，例如 `get_current_user()` / `require_admin()`，并按 router 分层绑定。
2. 管理类接口拆到 admin router，强制管理员角色。
3. CORS 改为显式 allowlist，生产环境禁止 `*`。
4. 对所有状态读取和变更接口补充审计日志：操作者、租户、会话、来源 IP、请求 ID。

### 验收标准

- 未登录请求访问管理/审批/任务/调度/模型接口返回 401。
- 普通用户访问 admin 接口返回 403。
- 生产配置不允许 `allow_origins=["*"]`。

---

## SEC-002 - 客户端可自提权为 `admin`

**优先级**：P0  
**状态**：仅记录，未修复

### 证据

- `api/main.py:900-910` 的 `DocumentChatRequest` 接受 `permission_level`。
- `api/main.py:921-926` 校验允许 `"default"`, `"admin"`, `"readonly"`。
- `api/main.py:2169-2231` 将请求体中的 `permission_level` 传入 agent/tool 上下文。
- `frontend/src/components/controls/PermissionSelector.tsx:4-8` 前端存在 `admin` 选项。
- `frontend/src/api/docflow.ts:357-386` 会将 `permissionLevel` 直接发给 `/documents/chat`。
- `agents/permission.py:246-250` 中 `permission_level == "admin"` 直接 `allowed=True`。

### 业务风险

权限等级来自客户端请求体，而不是服务端认证后的用户角色。真实业务里，任何调用方都可以构造请求设置 `permission_level=admin`，从而绕过文件审批和部分工具权限限制。

### 建议修复

1. 从公开请求模型中移除 `permission_level`，或仅允许服务端内部写入。
2. 后端根据已认证用户、租户、角色映射出权限等级。
3. 前端只展示当前用户权限，不允许手动选择 `admin`。
4. `PermissionGate` 不应信任调用参数中的 admin，应信任服务端签发的 principal/claims。

### 验收标准

- 普通用户即使提交 `permission_level=admin`，服务端也按普通角色处理。
- 文件写入、编辑、导出等高风险工具必须经过服务端角色判断或审批。

---

## SEC-003 - 审批接口无身份绑定且可重放原始工具调用

**优先级**：P0  
**状态**：仅记录，未修复

### 证据

- `api/main.py:2080-2085` 公开返回 `_permission_gate.pending()`。
- `api/main.py:2088-2107` approve 后直接用原始参数重放 `_tool_manager.call(...)`。
- `api/main.py:3144-3150` 公开返回 `_approval_lifecycle.pending_items()`。
- `api/main.py:3154-3175` OpenClaw approval 接口从请求体读取 `decided_by`，再调用 `_tool_manager.call(..., approval_granted=True)` 重放。
- `agents/permission.py:154-182` 生成短 `approval_id = str(uuid.uuid4())[:8]`。
- `agents/permission.py:184-196` 仅按 approval id 批准，没有用户、租户、会话绑定。

### 业务风险

任意访问者可以列出待审批项，并批准本不属于自己的文件操作或 MCP 操作。审批人也可由请求体伪造。由于 approve 会重放原始工具调用，风险不只是状态变更，而是实际执行写文件、编辑、外部工具等操作。

### 建议修复

1. `pending` 只返回当前用户/租户/会话有权看到的审批。
2. approve/deny 必须校验审批项 owner、scope、tenant、conversation id、tool name、风险级别。
3. `decided_by` 从认证上下文获取，禁止客户端传入。
4. 审批 id 使用完整 UUID 或不可枚举 token，并设置过期时间。
5. 重放前重新执行权限校验，而不是仅靠 `approval_granted=True`。

### 验收标准

- 用户 A 不能看到或批准用户 B 的待审批项。
- 审批日志中的审批人不可由请求体伪造。
- 审批过期、重复审批、参数篡改均被拒绝。

---

## SEC-004 - `.env` 中存在疑似真实密钥

**优先级**：P0  
**状态**：仅记录，未修复

### 证据

当前工作区 `.env` 中存在疑似真实密钥。以下只记录变量名和行号，不记录值：

- `.env:23` `DEEPSEEK_API_KEY`
- `.env:28` `GLM_API_KEY`
- `.env:58` `OPENAI_API_KEY`
- `.env:89` `FEISHU_APP_ID`
- `.env:90` `FEISHU_APP_SECRET`
- `.env:92` `FEISHU_ENCRYPT_KEY`

`.gitignore` 已包含 `.env`，但这只能避免常规提交，不能消除本地、日志、附件、终端历史或误上传风险。

### 业务风险

密钥一旦外泄，攻击者可能调用模型 API、访问 Feishu 应用能力、伪造回调或消耗额度。由于本次审计文本中已出现密钥内容，建议按“已经暴露”处理。

### 建议修复

1. 立即轮换上述所有密钥。
2. 检查 git 历史、日志、附件、CI artifact 是否含有明文密钥。
3. `.env.example` 只保留占位符，不保留真实格式过强的示例。
4. 增加 secret scanning，例如 pre-commit 或 CI 扫描。
5. 日志中禁止打印密钥值，只允许打印 provider、model、key source。

### 验收标准

- 旧密钥全部失效。
- 仓库历史和构建产物扫描无明文密钥。
- 新密钥只存在受控 secret manager 或本地 `.env`。

---

## SEC-005 - 文件工具根目录可被额外参数与路径前缀绕过

**优先级**：P0/P1  
**状态**：仅记录，未修复

### 证据

- `tools/file_tools.py:26-45` 的 `_resolve_path` 使用 `str(target).startswith(str(root_path))` 判断是否在根目录内。
- `agents/permission.py:273-276` 的 `_outside_output` 也使用类似 `startswith` 判断。
- `tools/file_tools.py:50-68`, `134-161`, `212-257` 的写入、编辑、导出都依赖 `_resolve_path`。
- `api/main.py:721-723`, `758-787` 注册的文件工具 schema 未声明 `output_dir`。
- `mcp/tool_manager.py:1213-1230` 参数校验只检查 schema 中已有字段的 required/type，没有拒绝额外字段。
- `api/main.py:2684-2688` `_normalize_file_tool_params` 只处理 `format -> fmt`，不会删除未知参数。

### 业务风险

虽然 schema 没有暴露 `output_dir`，但 ToolManager 当前没有拒绝额外字段，文件工具函数本身又接受 `output_dir=None`。攻击者或模型如果传入额外 `output_dir`，可能重新定义文件根目录。再叠加 `startswith` 前缀判断，存在将文件写出预期 `output/` 目录的风险。

### 建议修复

1. ToolManager 参数校验默认拒绝 schema 外字段，或对每个 handler 只传白名单参数。
2. 公开工具调用路径禁止传入 `output_dir`，服务端内部固定根目录。
3. 路径包含关系改用 `Path.resolve()` 后的 `relative_to()` 或 `os.path.commonpath()`。
4. PermissionGate 同时检查所有会影响落盘位置的参数，不只检查 `path`。

### 验收标准

- 传入未知参数会被拒绝。
- `..\output_evil\file.txt`、自定义 `output_dir`、符号链接路径均无法逃逸允许目录。
- 文件写入审批与路径校验在 BaseAgent、ReAct、API 直调路径表现一致。

---

## SEC-006 - legacy ReAct executor 绕过 BaseAgent 文件权限 hook

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `api/main.py:1656-1670` `/react/execute` 直接调用 `_run_react_tools`。
- `api/main.py:2189-2206` 文档问答中可能预加载 `_run_react_tools`。
- `api/main.py:2691-2736` `_run_react_tools` 使用 `_react_executor.execute(...)`。
- `agents/react_executor.py:287-309` `ReActToolExecutor._execute_one` 直接调用 `self.tool_manager.call(...)`。
- `mcp/tool_manager.py:976-986` 运行时审批主要覆盖 `mcp_management` / `mcp_external`，文件工具审批依赖 BaseAgent hook/PermissionGate。

### 业务风险

当前文件工具的审批 hook 主要挂在 BaseAgent 执行链路上。legacy ReAct executor 直接进 ToolManager，可能绕过 BaseAgent 的 `before_tool_call` 文件权限 hook。如果 planner 选择写入、编辑、导出等文件工具，就可能出现与正常 Agent 路径不一致的审批行为。

### 建议修复

1. 统一所有工具调用入口：BaseAgent、legacy ReAct、API preload、直接执行都必须经过同一套 policy。
2. ToolManager 内部增加文件工具审批/路径校验兜底，不依赖外层 hook。
3. `/react/execute` 限制为只读或显式实验接口，生产默认关闭。
4. 增加跨入口一致性测试：同一工具在 BaseAgent 和 ReAct executor 下应有相同权限结果。

### 验收标准

- ReAct executor 调用文件写入工具时会触发同样的审批或拒绝。
- 绕过 BaseAgent 的任何工具调用路径都不能跳过 PermissionGate。

---

## FLOW-001 - Feishu/OpenClaw 入口存在但默认链路不可靠

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `api/main.py:2984-3024` 存在 `/feishu/webhook`，会处理 challenge、parse event、提交到 gateway、异步回复。
- `gateway/router.py:38` `GatewaySecurityPolicy.allowed_channels` 默认只有 `{"webchat"}`。
- `gateway/router.py:285-292` `gateway_from_env()` 未从环境变量传入 allowed channels 或 authorized senders。
- `gateway/adapters/feishu.py:194-223` challenge 阶段校验 verification token。
- `gateway/adapters/feishu.py:225-253` 普通事件 parse 流程中没有看到对明文事件 token 的等价校验。
- 粘贴审计文本中提到 ngrok 侧出现 `ERR_NGROK_6024`，真实公网链路仍需端到端验证。

### 业务风险

代码入口存在不等于 Feishu 业务链路可用。默认 gateway 只允许 `webchat` 时，`feishu` 消息可能被拒绝。另一方面，如果后续放开渠道但没有强制事件签名/加密/token 校验，就可能被伪造事件触发任务。

### 建议修复

1. 明确配置 `GATEWAY_ALLOWED_CHANNELS`，并让 `gateway_from_env()` 读取。
2. Feishu 普通事件必须验证签名、加密或 verification token，未校验请求直接拒绝。
3. 增加 sender/app/tenant allowlist。
4. 建立 Feishu E2E 验收：challenge、文本消息、异步回复、拒绝非法签名、拒绝未授权 sender。

### 验收标准

- 默认配置下行为明确：要么不启用 Feishu，要么完整配置后可用。
- 伪造 Feishu 事件不能进入 gateway。
- Feishu 真实消息能够完成“接收 -> 任务 -> 回复”闭环。

---

## MCP-001 - MCP 文档状态高于运行时事实

**优先级**：P1/P2  
**状态**：仅记录，未修复

### 证据

- `mcp/tool_manager.py:234-240` `MCP_ENABLED` 默认是 `0`。
- `mcp/tool_manager.py:291-297` MCP 关闭时不会注册管理工具。
- `mcp/mcp_registry.py:70-86` 默认读取 `config/mcp_servers.json`，不存在时视为空。
- `mcp/tool_manager.py:470-504` 非 stdio transport 仍抛出 `NotImplementedError`。
- `doc/IMPLEMENTATION_TRACKER.md:42-45` 将 MCP Dynamic Server 等标记为 Completed。
- `.env.example:91-96` MCP 相关配置区域存在格式/可读性问题，`MCP_ENABLED=0` 可能被注释文本吞掉。

### 业务风险

文档容易让业务方误以为 MCP 动态服务已生产可用；实际运行时默认关闭、缺少真实 server registry、HTTP transport 未实现。上线计划如果依赖 MCP，会出现交付偏差。

### 建议修复

1. 文档拆分“代码骨架完成”“本地可用”“生产可用”三个状态。
2. 提供真实 `config/mcp_servers.json` 示例和最小可运行验收命令。
3. 若 HTTP/streamable transport 未实现，文档明确标红。
4. MCP 管理接口必须纳入 SEC-001/SEC-003 的鉴权审批体系。

### 验收标准

- 按文档配置后可以连接一个真实 MCP server。
- 未实现 transport 不再被标记为 completed。
- MCP 工具调用、审批、失败恢复都有测试覆盖。

---

## CFG-001 - 本地 `.env` 与 Docker feature flags 不一致

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `docker-compose.yml:115-121` 显式设置：
  - `CRITIC_ENABLED=1`
  - `SUPERVISOR_ENABLED=1`
  - `SYNTHESIS_ENABLED=1`
  - `AGENT_TOOLS_ENABLED=1`
  - `REACT_LOOP_ENABLED=1`
  - `FILE_TOOLS_ENABLED=1`
- 当前 `.env` 中只看到 `REACT_LOOP_ENABLED`、`FILE_TOOLS_ENABLED` 等部分开关；未看到 `CRITIC_ENABLED`、`SUPERVISOR_ENABLED`、`SYNTHESIS_ENABLED`、`AGENT_TOOLS_ENABLED`、`MCP_ENABLED`。

### 业务风险

开发者本地 `python api/main.py` 与 Docker 运行表现不一致。某些多智能体能力、工具链能力可能在本地静默关闭，导致测试结果和部署结果不一致。

### 建议修复

1. `.env.example` 列全 feature flags，并说明默认值。
2. 启动日志打印每个关键功能的 enable/disable 状态。
3. 本地、Docker、CI 使用同一套配置模板，差异显式记录。

### 验收标准

- 本地启动时可以一眼看到 multi-agent、MCP、file tools、ReAct 是否启用。
- Docker 与本地的默认能力差异有文档说明。

---

## DATA-001 - 上下文压缩和工具结果持久化缺少数据治理

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `agents/context_compactor.py:61-74` 上下文压缩 pipeline 默认关闭。
- `agents/context_compactor.py:545-553` `_write_transcript` 会将完整消息写到 `logs/transcripts`。
- `core/tool_result_store.py:51-52` `TOOL_RESULT_PERSIST_ENABLED` 默认关闭。
- `core/tool_result_store.py:139-185` 开启后会将工具输出写入 `data/tool_results/content/<sha>.txt`。
- `core/tool_result_store.py:222-245` 读取时有 user/session/conv 绑定检查，但落盘内容未看到加密或脱敏。

### 业务风险

默认关闭意味着相关升级计划在本地不一定真正生效；一旦开启，完整对话、文档片段、工具输出可能落盘。真实业务处理合同、报告、客户资料时，需要明确保留周期、脱敏策略、加密和删除机制。

### 建议修复

1. 开启前设计数据分类：普通日志、敏感对话、工具结果、长期审计记录分开存储。
2. 对 transcript 和 tool result 增加脱敏、加密、TTL 和删除接口。
3. 在 UI 或 API 层标明哪些内容会被持久化。
4. 将上下文压缩默认状态与文档计划保持一致。

### 验收标准

- 敏感字段不会明文写入 transcript。
- tool result 可按用户/会话删除。
- 生产环境开启持久化前有明确 retention policy。

---

## DOC-001 - 文档追踪状态与代码现实不一致

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `doc/README.md:122-126` 要求文档区分 P0 完成与生产可用。
- `doc/IMPLEMENTATION_TRACKER.md:42-45` 将 Skill Loading、MCP Dynamic Server、Subagent isolation、Reasoning Streaming 等标记为 completed。
- `doc/IMPLEMENTATION_TRACKER.md:81-84` 将 OpenClaw P0/P1 标红，但代码中已有 `gateway`、approval lifecycle、task runner、scheduler、workspace manager 和 `/feishu/webhook` 等路径。
- 粘贴审计文本也指出：MCP/Skill/ContextCompactor 等存在“有代码但默认关闭或未端到端验证”的情况。

### 业务风险

业务侧会根据文档判断能力可用性和上线风险。如果 completed 表示“代码存在”，但不表示“生产可用”，项目排期、验收和测试都会产生偏差。

### 建议修复

1. 每个能力使用统一状态字段：`Not started` / `Skeleton` / `Dev usable` / `E2E verified` / `Production ready`。
2. Completed 必须绑定验收证据：启动命令、测试、E2E 截图/日志、已知限制。
3. 对 OpenClaw、MCP、Skill、ContextCompaction 分别补一页“当前事实 vs 计划能力”。

### 验收标准

- 文档中的完成状态可以被测试或命令复现。
- 未验证链路不会被标为生产完成。

---

## QLT-001 - 生命周期初始化代码可维护性问题

**优先级**：P3  
**状态**：仅记录，未修复

### 证据

- 粘贴审计文本指出 `api/main.py` lifespan 中存在重复 `global` 声明。
- 当前 `api/main.py` 体量较大，初始化了模型注册、工具管理、文档索引、gateway、approval lifecycle、task runner、workspace manager、scheduler 等多个职责。

### 业务风险

短期不一定导致安全问题，但会增加初始化顺序、失败恢复、局部功能开关和测试隔离的复杂度。后续修复安全问题时，容易误伤其他启动流程。

### 建议修复

1. 拆分 lifespan 初始化函数，按模型、工具、文档、gateway、任务调度分模块。
2. 移除重复 `global`，增加启动状态对象。
3. 每个子系统提供独立 smoke test。

### 验收标准

- lifespan 主流程只负责编排，不堆积大量具体初始化细节。
- 任一子系统初始化失败时日志明确，不影响无关子系统判断。

---

## BUG-001 - 调度器回调传参错误，定时任务触发时必然崩溃

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `api/main.py:384-406` `_scheduler_trigger` 回调通过 lambda 调用 `_document_chat_impl`：

```python
await _channel_gateway.handle(msg, lambda s: _document_chat_impl(
    message=s.raw.get("text", ""),   # ← 作为 req 位置参数，类型是 str 而非 DocumentChatRequest
    user_id=s.sender_id,             # ← _document_chat_impl 不接受此 kwarg
    conv_id=s.conv_id,               # ← _document_chat_impl 不接受此 kwarg
    doc_id=None,
    model=None,
    session=s,                       # ← 参数名应为 channel_session
))
```

- `api/main.py:2171` `_document_chat_impl` 实际签名为：

```python
async def _document_chat_impl(
    req: DocumentChatRequest,                 # 第一个位置参数，必须是 Pydantic 模型
    *, channel_session: Any = None,           # 仅接受两个 keyword-only 参数
    request_id: Optional[str] = None,
):
```

- `api/main.py:900-914` `DocumentChatRequest` 是 Pydantic BaseModel，不接受散列 keyword 参数。

### 业务风险

调度器的定时任务（heartbeat / cron / one-shot）触发时，Python 会抛出 `TypeError: _document_chat_impl() got unexpected keyword argument 'user_id'`，整个调度执行失败。这行代码**从未在真实调度触发场景下运行过**。OpenClaw Phase 6 的主动调度能力名义上存在但实际不可用。

相比之下，`/feishu/webhook` 入口的调用方式是正确的（先构造 `DocumentChatRequest` 对象再传入）：

```python
# api/main.py:3006-3009 — 正确的调用方式
lambda session: _document_chat_impl(
    DocumentChatRequest(message=message.text, user_id=message.sender_id, conv_id=session.conv_id),
    channel_session=session,
)
```

### 建议修复

1. 修正 scheduler 回调中的 lambda，改为先构造 `DocumentChatRequest`，对齐 feishu webhook 的调用模式。
2. 增加 scheduler 触发的烟雾测试（至少一次 mock 触发验证参数传递正确）。
3. 对所有通过 lambda/闭包调用 `_document_chat_impl` 的路径做签名一致性检查。

### 验收标准

- 定时任务触发时不抛 TypeError。
- scheduler 回调路径有单元测试覆盖。

---

## DEAD-001 - LLMProviderRouter 跨 Provider 故障切换从未接入生产链路

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `core/llm_provider.py:41-153` 完整实现了 `LLMProviderRouter`，包含熔断探测（连续失败 3 次 → 熔断 60s）、HALF_OPEN 恢复、按 priority 排序的多 Provider 遍历。
- `core/llm_client.py:492-518` `AsyncLLMClient.__init__` 接受可选 `provider_router` 参数，`AsyncLLMMessages.create()` 在 `provider_router` 存在时会走 `provider_router.create()`。
- `api/main.py:154-161` 和 `api/main.py:203-208` 中创建 `AsyncLLMClient` 时**从未传入 `provider_router`**：

```python
# api/main.py — 实际创建方式
kwargs = {"api_key": api_key}
if base_url:
    kwargs["base_url"] = base_url
client = AsyncLLMClient(**kwargs)  # provider_router 永远是 None
```

- `api/main.py` 全文搜索 `LLMProviderRouter` 或 `provider_router` 或 `provider_fallback` —— **零匹配**。

### 业务风险

文档宣称的"主 Provider 不可用时自动切换到备用 Provider"在生产运行中永远不会发生。当前实际生效的容错能力仅限于同一 Provider 的 HTTP 级重试（429/502/503/504 指数退避，在 `AsyncLLMMessages.create()` 中实现）。若 DeepSeek API 整体宕机，系统无法自动切换到 GLM 或其他备用模型。

### 建议修复

1. 在 `api/main.py` lifespan 中初始化 `LLMProviderRouter`，按 `ModelRegistry` 中不同 provider 构造 `ProviderConfig` 列表。
2. 将 `provider_router` 传入 `AsyncLLMClient` 构造函数。
3. 增加集成测试验证：mock 主 Provider 连续失败 → 自动切换到备用 Provider → 主 Provider 恢复后切回。
4. 暴露 provider status 到 `/health` 端点，便于运维监控。

### 验收标准

- 主 Provider 连续失败 3 次后自动切换到下一个健康 Provider。
- Provider 状态变化有日志和 metrics 记录。
- `/health` 端点可查询各 Provider 的熔断状态和失败次数。

---

## TOOL-001 - ToolManager 参数校验不拒绝 schema 外字段，存在额外参数注入风险

**优先级**：P1  
**状态**：仅记录，未修复（与 SEC-005 配合）

### 证据

- `mcp/tool_manager.py:1213-1230` 参数校验只检查 schema 中已有字段的 required/type，**不会拒绝 schema 未声明的额外字段**。
- `tools/file_tools.py:50-68` 文件写入函数接受 `output_dir=None` 参数，但工具注册 schema 中未声明此字段。
- `api/main.py:2684-2688` `_normalize_file_tool_params` 只做 `format → fmt` 重命名，不删除未知参数。
- `tools/file_tools.py:26-45` `_resolve_path` 依赖传入的 `root_path`（如 `output_dir`）。

### 业务风险

虽然工具注册的公开 schema 没有暴露 `output_dir`，但由于 ToolManager 不拒绝额外参数，LLM 在 function calling 时如果自行推断并传入 `{"path": "report.txt", "output_dir": "C:\\Windows\\Temp"}` 这样的额外字段，文件工具可能接受并使用它，改变文件实际落盘位置。与 SEC-005 的 `startswith` 路径检验配合形成绕过链。

### 建议修复

1. ToolManager 参数校验默认**拒绝 schema 外字段**，返回明确错误而非静默接受。
2. 文件工具的 `output_dir` 等内部参数从 handler 签名中移除，改为服务端闭包捕获固定值。
3. 此修复与 SEC-005 的路径校验改造同步进行。

### 验收标准

- 传入未声明参数时 ToolManager 返回错误。
- 文件工具无法通过额外参数改变输出目录。

---

## DOCKER-001 - `.dockerignore` 缺少 `.env` 排除规则，真实密钥被打包进 Docker 镜像

**优先级**：P0  
**状态**：仅记录，未修复

### 证据

- `.dockerignore` 第 1-16 行排除了 `.git`、`.idea`、`.venv`、`__pycache__`、`data`、`logs`、`output`、`frontend/node_modules`、`*.bak`、`*.log` 等。
- `.dockerignore` 第 15 行为 `.env.example.env`，该模式仅匹配字面文件名 `.env.example.env`，不匹配 `.env` 或 `.env.example`，疑似输入错误。
- `Dockerfile` 第 45 行 `COPY . .` 将整个构建上下文复制到镜像的 `/app` 目录。
- `.env` 未被 `.dockerignore` 排除，也不在 `.gitignore` 的 Docker 构建上下文排除范围内。
- `docker-compose.yml` 使用 `build: context: .`，构建上下文为当前目录，包含 `.env`。

### 业务风险

`docker build` 或 `docker compose build` 会将含真实 DeepSeek/GLM/OpenAI/飞书 密钥的 `.env` 文件复制到 Docker 镜像层中。任何人获取该镜像后可通过 `docker history` 或 `docker cp` 提取 `.env` 内容。即使后续从 `.dockerignore` 修复，已构建的旧镜像仍含有密钥。

### 建议修复

1. 在 `.dockerignore` 中添加 `.env` 行（替换当前无效的 `.env.example.env`）。
2. 立即轮换 `.env` 中所有密钥（见 SEC-004）。
3. 清理已构建的本地镜像：`docker image prune -a`。
4. 检查是否有镜像被推送到任何 registry。
5. 增加 CI 检查：构建后扫描镜像层是否含 `.env` 或密钥模式。

### 验收标准

- `docker build` 后进入容器执行 `ls -la /app/.env` 返回"文件不存在"。
- `.dockerignore` 明确包含 `.env` 规则。
- 旧密钥全部失效。

---

## SEC-007 - 无 CSRF 保护

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `api/main.py` 全文搜索 `csrf`、`SameSite`、`CSRF`、`xsrf` — **零匹配**。
- `api/main.py:830-860` CORS 配置允许 `allow_origins=["*"]`、`allow_credentials=True` 时浏览器会携带 cookie 但 origin 不限制。
- 所有状态变更端点（审批 approve/deny、模型注册、任务取消/重试、调度管理、文件上传）均接受 POST 请求，但未要求 CSRF token 或自定义 header。
- 前端 `docflow.ts` 未发送 `X-CSRF-Token` 或类似 header。

### 业务风险

在 CORS `*` + `allow_credentials=True` 的组合下（已违反浏览器安全模型，浏览器会拒绝该组合），但若 CORS 后续被收紧为具体域名，攻击者仍可通过钓鱼页面发起跨站 POST 请求触发审批、注册模型、取消任务等操作。

### 建议修复

1. 引入 CSRF token 机制（Double Submit Cookie 或 header 校验）。
2. 所有状态变更端点要求 `X-Requested-With: XMLHttpRequest` 或自定义 header。
3. CORS 配置移除 `allow_origins=["*"]`，改为具体域名白名单。
4. 设置 Cookie 的 `SameSite=Strict` 或 `SameSite=Lax`。
5. 审批和敏感操作增加二次确认（当前已有审批生命周期，但缺少操作者身份绑定）。

### 验收标准

- 浏览器跨站 POST 请求无法触发状态变更。
- 所有 POST/PUT/DELETE 端点返回 403 若缺少 CSRF token。

---

## SEC-008 - 全 API 端点无速率限制

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `api/main.py` 全文搜索 `rate_limit`、`RateLimit`、`throttle`、`slowapi`、`limiter` — **零匹配**。
- 未引入任何速率限制中间件或库（slowapi、fastapi-limiter 等均未在 `requirements.txt` 中）。
- 所有公开端点（`/chat`、`/documents/chat`、`/react/execute`、审批接口、模型接口）均可被无限制调用。

### 业务风险

攻击者可：
- 对 `/chat` 和 `/documents/chat` 发起高频调用，快速消耗 LLM API 额度。
- 暴力枚举审批 ID（当前为短 UUID `[:8]`）。
- 高频上传文件耗尽磁盘。
- 通过大量并发请求触发 OOM。

由于 LLM 调用本身有成本（DeepSeek/GLM/OpenAI 按 token 计费），无速率限制直接转化为经济损失风险。

### 建议修复

1. 引入 `slowapi` 或 `fastapi-limiter`（基于 Redis）。
2. 按端点类型设置差异化限制：
   - `/chat`：每用户 30 req/min
   - `/documents/chat`：每用户 20 req/min
   - 审批/管理接口：每 IP 10 req/min
   - 文件上传：每用户 5 req/min
3. 超出限制返回 429 并包含 `Retry-After` header。
4. 限制规则可通过环境变量配置，支持全局关闭。

### 验收标准

- 连续调用超过阈值后返回 HTTP 429。
- `429` 响应包含 `Retry-After` header。
- 速率限制不影响正常使用体验。

---

## SEC-009 - 非文件上传端点无请求体大小限制

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `api/main.py` 全文搜索 `max_body_size`、`request.*size`、`content-length.*limit`、`body.*limit` — 除媒体上传外**零匹配**。
- `/chat`（行 1043）、`/documents/chat`（行 1156）、`/react/execute`（行 1656）等端点接受 JSON body，但未限制大小。
- `DocumentChatRequest` 的 `message` 字段为 `str` 无 `max_length` 约束。
- 文件上传端点（`/documents/upload`）通过 `_media_max_bytes()` 限制了 25MB，但 JSON API 端点无等效保护。
- FastAPI 默认无请求体大小限制。

### 业务风险

攻击者发送超大 JSON（如 500MB 的 message 字段）可导致服务端内存耗尽（OOM），触发容器重启或 OOMKill。由于无速率限制（SEC-008），单次请求即可造成 DoS。

### 建议修复

1. FastAPI 应用层设置全局 `maximum_request_body_size`。
2. `DocumentChatRequest.message` 增加 `max_length` 约束（如 50000 字符）。
3. Nginx 反向代理层增加 `client_max_body_size`（已有 nginx config，确认是否生效）。
4. ASGI 层（uvicorn）增加 `--limit-max-requests` 和内存限制。

### 验收标准

- 发送超过限制的请求体返回 HTTP 413。
- 限制值可通过环境变量配置。

---

## CFG-002 - ContextCompactor 完整四级压缩管线默认关闭

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `agents/context_compactor.py:72-74` 完整管线入口由 `CONTEXT_COMPACTION_PIPELINE_ENABLED` 控制，默认值 `"0"`：

```python
if os.getenv("CONTEXT_COMPACTION_PIPELINE_ENABLED", "0").lower() not in ("1", "true", "yes"):
    return events  # L1-L4 全部跳过
```

- 四级管线包括：
  - **L2**: snip 截断（超过 token 阈值时按原子 span 保留头尾）
  - **L3**: tool result budget（超出预算时自动持久化到 `data/tool_results/`）
  - **L4**: summary compact（LLM 摘要压缩中间步骤）
- 当管线关闭时，ReAct 循环中的 `_manage_message_window` 仅执行基础的消息窗口截断（snip 模式），不做 LLM 摘要压缩。
- LLM 主动调用 `compact` 工具时仍可触发 `compact_history()`（真实的 LLM 摘要），不受此开关影响。

### 业务风险

长对话或大量工具调用场景下，默认配置缺少自动压缩能力，可能更快触及模型上下文上限。由于管线默认关闭，相关升级计划的实际效果在本地和默认 Docker 部署中难以验证。

### 建议修复

1. 评估后考虑将 `CONTEXT_COMPACTION_PIPELINE_ENABLED` 默认值改为 `"1"`，或在 Docker 部署中显式开启。
2. 在启动日志中打印管线启用状态和各级预算配置。
3. 与 DATA-001 配合：开启管线前确保落盘数据有脱敏和 TTL 策略。

### 验收标准

- 生产环境明确管线是否开启及各级行为。
- 开启后长对话能自动压缩，不会频繁触及上下文上限。

---

## DOC-002 - IMPLEMENTATION_TRACKER 与 OPENCLAW_STYLE_AGENT_PLAN 状态严重矛盾

**优先级**：P2  
**状态**：仅记录，未修复（补充 DOC-001）

### 证据

- `doc/IMPLEMENTATION_TRACKER.md:81-84` 将 OA-P0、OA-P1、OA-P1.1~P1.3、OA-P2 全部标记为 🔴 **未开始**。
- `doc/plans/OPENCLAW_STYLE_AGENT_PLAN.md:2-4` 声明 **"Phase 0-6 全部落地"**，并列出 OA0-1 到 OA6-1 共 18 项具体落地内容及验证数据。
- 代码实际状态：`gateway/`（5 文件）、`agents/task_system.py`、`agents/background_runner.py`、`agents/workspace_manager.py`、`agents/scheduler.py`、`agents/approval_lifecycle.py`、`mcp/action_audit.py`、`gateway/adapters/feishu.py`、`frontend/src/components/TaskPanel.tsx` 全部存在且被 `api/main.py` lifespan 无条件初始化。
- 对应的测试文件 `test_openclaw_gateway.py`、`test_openclaw_action_governance.py`、`test_openclaw_phase3_6.py` 均存在。

### 业务风险

`IMPLEMENTATION_TRACKER.md` 自称"当前需求实现状态和下一步执行顺序的唯一入口"（第 10 行），但它对 OpenClaw 的判断与实际代码和专项计划完全相反。任何基于 Tracker 做排期决策的人都会认为 OpenClaw 需要从零开始开发，而实际上代码已经写了 2000+ 行。这与 DOC-001 中的"区分 P0 完成与生产可用"不同——这里的问题是 Tracker 完全漏掉了已完成的代码。

### 建议修复

1. 立即更新 `IMPLEMENTATION_TRACKER.md` 中 OA-P0/P1/P2 的状态为 🟢 已完成，并补充 BUG-001（调度器回调 bug）作为已知限制。
2. 建立文档间交叉校验规则：Plan 状态变更时必须同步更新 Tracker。
3. 见 DOC-001 的统一状态字段建议。

### 验收标准

- Tracker 和 Plan 对同一功能的状态描述一致。
- 任一文档更新后，关联文档在下一个 PR 中同步。

---

## TENANT-001 - 文档、媒体、记忆、任务缺少服务端 owner/tenant 绑定

**优先级**：P0/P1  
**状态**：仅记录，未修复

### 证据

- `DocumentChatRequest` 接受客户端自报 `user_id`、`conv_id`、`doc_id`：`api/main.py:902-903`、`api/main.py:2176-2182`。
- `documents` 表没有 `user_id`、`tenant_id`、`owner_id` 字段：`storage/document_store.py:64-78`。
- `/documents/upload` 创建文档时不绑定用户：`api/main.py:1841-1905`。
- `/documents` 返回全量文档列表：`api/main.py:1932-1937`。
- `/documents/{doc_id}` 返回文档和 chunks，但没有 owner 校验：`api/main.py:2406-2414`。
- `DocumentKnowledgeBase.search()` 只按 `doc_id` 过滤，不按 `user_id/tenant_id` 过滤：`mcp/document_knowledge_base.py:243-252`。
- 媒体表记录了 `user_id`，但 `/media/{media_id}` 和 `/media/{media_id}/extractions` 没有校验请求者是否为 owner：`api/main.py:1816-1838`。
- ReAct traces 可按任意 query 参数 `user_id/conv_id/request_id` 查询，接口本身无鉴权：`api/main.py:1679-1697`、`storage/document_store.py:394-423`。

### 业务风险

当前系统把 `user_id`、`conv_id` 当成业务隔离标识，但这些字段主要来自请求体或 query 参数。真实业务中，攻击者只要知道或猜到 `doc_id`、`media_id`、`conv_id`，就可能读取他人文档 metadata、chunks、媒体抽取文本、工具 trace 或任务信息。即使后续补了登录，如果不把这些表和检索条件改成服务端 principal 驱动，仍会保留水平越权漏洞。

### 建议修复

1. 所有业务数据表补充 `tenant_id`、`owner_user_id`、`created_by` 或等价字段。
2. 上传、聊天、检索、trace、任务、媒体读取都从认证上下文获取用户身份，禁止信任请求体自报。
3. 文档/媒体/trace/任务查询必须默认追加 owner/tenant 条件。
4. `doc_id`、`media_id`、`conv_id` 只能作为资源定位，不能作为授权凭证。

### 验收标准

- 用户 A 不能通过用户 B 的 `doc_id/media_id/conv_id` 读取任何数据。
- 所有 list/get/search 接口都有 owner/tenant 过滤测试。
- 手工构造 `user_id=admin` 或他人 `conv_id` 不改变授权结果。

---

## KB-001 - 全局知识库可被任意调用方污染

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `/knowledge/add` 直接把请求体 `documents` 写入全局 `KnowledgeBase`：`api/main.py:2805-2827`。
- `BatchDocInput.documents` 没有条数、单条长度、来源、租户字段约束：`api/main.py:2773-2782`。
- `/knowledge/upload` 接受上传后写入同一个全局知识库：`api/main.py:2830-2871`。
- `KnowledgeBase.add_documents()` 以 title/content 生成稳定 doc id，写入 `knowledge_base` collection，没有 owner/tenant/source trust 分区：`mcp/knowledge_base.py:66-108`。
- `knowledge_search` 对所有用户共享 `KnowledgeBase.search()` 的结果：`mcp/knowledge_base.py:110-155`。

### 业务风险

任何调用方都可以把错误政策、恶意指令、伪造制度、污染性上下文写入全局知识库。后续所有用户的 RAG 问答都会可能引用这些内容，形成跨用户提示注入、事实污染和业务结论污染。

### 建议修复

1. `/knowledge/add`、`/knowledge/upload` 改为管理员接口或租户私有接口。
2. 知识库 collection 或 metadata 按 tenant/source 分区。
3. 写入时记录来源、审批状态、版本、发布状态，未审核内容不得进入默认检索。
4. 增加单次条数、单条字符数、总 chunk 数限制。

### 验收标准

- 普通用户不能写全局知识库。
- 未审核知识只在提交者私有上下文可见。
- 知识库检索结果包含可追溯来源和状态。

---

## DOS-002 - 上传接口先整包读入内存再检查大小

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `/multimodal/extract` 先 `content = await file.read()`，再检查 `len(content) > max_bytes`：`api/main.py:1736-1739`。
- `/documents/upload` 先 `content = await file.read()`，再检查 10MB：`api/main.py:1853-1855`。
- `/knowledge/upload` 先 `content = await file.read()`，再检查 10MB：`api/main.py:2846-2848`。
- 当前记录已有 SEC-009 指出 JSON body 缺少全局大小限制；这里是 multipart 文件上传路径的同类隐藏问题。

### 业务风险

上传接口虽然有逻辑大小限制，但限制发生在完整文件读入内存之后。攻击者上传极大 multipart body 时，服务端会先分配内存、占用事件循环和临时缓冲，再返回 413。并发触发时可能导致 OOM、worker 卡顿或容器重启。

### 建议修复

1. 在网关层设置 `client_max_body_size` 或同等上传上限。
2. ASGI/FastAPI 层增加请求体大小 middleware，检查 `Content-Length` 并限制 streaming read。
3. 上传文件改为分块读取，累计超过阈值立即中止。
4. 对上传接口叠加用户/IP 级速率限制。

### 验收标准

- 超过限制的上传不会完整进入 Python 进程内存。
- 并发大文件上传不会导致 worker OOM。
- 单元/集成测试覆盖无 `Content-Length` 和伪造 `Content-Length` 场景。

---

## DATA-002 - 审计表和 ReAct trace 明文保存参数与结果

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `ActionAuditLogger.record()` 将完整 `params` JSON 截断到 1000 字符后写入 `params_summary`，没有字段级脱敏：`mcp/action_audit.py:77-101`。
- `ToolManager._record_action_audit()` 直接传入原始 `params`：`mcp/tool_manager.py:1255-1296`。
- `DocumentStore.record_react_tool_trace()` 明文写入 `params_json`、`observation`、`result_json`：`storage/document_store.py:341-392`。
- 前端 trace summary 只在展示层过滤 `api_key/token/password`：`api/main.py:2571-2609`，不影响 SQLite 中已经落盘的原始审计数据。

### 业务风险

文件工具的 `content`、外部工具参数、模型参数、检索结果、文档片段、错误详情都可能进入 SQLite 审计表。即使 `.env` 不提交，数据库备份、日志导出、工单附件或调试截图也可能泄露业务文档和凭证。

### 建议修复

1. 审计层统一做字段级 redaction，覆盖 `api_key`、`token`、`password`、`secret`、`content`、`headers`、`Authorization` 等。
2. 对大文本只保存 hash、长度、类型和安全摘要，不保存正文。
3. 审计 DB 加 TTL、归档和访问控制。
4. trace API 返回前再次按调用者权限过滤。

### 验收标准

- 写入 `write_document(content=...)` 后，SQLite 中不出现正文。
- 工具参数中的密钥字段不会进入 `params_summary/params_json/result_json/observation`。
- 审计记录仍能满足排障：有 tool、risk、status、trace_id、hash、大小和错误类别。

---

## RCE-001 - MCP stdio 连接是条件型本地命令执行入口

**优先级**：P0（条件触发）  
**状态**：仅记录，未修复

### 触发条件

该问题不是默认必现，因为 MCP 默认关闭。但只要满足以下任一组合，风险会迅速升级：

- `MCP_ENABLED=1` 且 registry 中配置了高权限 stdio server。
- `MCP_ALLOW_ADHOC=1` 允许临时 command/args。
- `config/mcp_servers.json` 或 `MCP_SERVER_REGISTRY` 指向的 registry 可被低权限用户写入。
- 叠加 SEC-001/SEC-003，未授权用户可触发 MCP connect 或批准 MCP 管理操作。

### 证据

- `StdioTransport.start()` 使用 `asyncio.create_subprocess_exec(command, *args, env=...)` 启动本地进程：`mcp/mcp_client.py:59-70`。
- `connect_mcp_server()` 从 registry 或 adhoc 参数读取 `command/args`：`mcp/tool_manager.py:470-504`。
- adhoc 关闭时依赖 registry，registry 解析命令和 args：`mcp/mcp_registry.py:117-150`。
- MCP 管理工具 `connect_mcp` 属于 `mcp_management`，当前 HTTP 审批接口仍受 SEC-001/SEC-003 影响：`mcp/tool_manager.py:291-327`、`api/main.py:3144-3175`。

### 业务风险

MCP stdio 的设计本质上就是在本机启动进程。如果 MCP 开启后没有强管理员鉴权、registry 写保护和审批身份绑定，外部请求可能间接触发本地命令执行。即使没有 adhoc，只要 registry 被污染，也会变成持久化命令执行入口。

### 建议修复

1. MCP 管理工具只允许管理员角色调用，并与 SEC-003 的审批 owner 绑定。
2. 生产环境禁止 `MCP_ALLOW_ADHOC=1`。
3. registry 文件只允许部署账号写入，并做签名或 hash 校验。
4. stdio command 使用 allowlist，不允许任意路径或 shell 包装命令。
5. MCP server 进程运行在低权限 sandbox/container 中。

### 验收标准

- 普通用户无法调用或批准 `connect_mcp`。
- 修改 registry 后未通过签名校验则拒绝加载。
- MCP 进程权限低于主服务，不能读取 `.env` 或业务数据库。

---

## COST-001 - LLM/eval/model 调用缺少强制预算闭环

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `/eval/run` 公开运行默认或用户提交的评测用例，会触发 evaluator：`api/main.py:2884-2932`。
- `/models/custom` 公开注册临时模型，允许用户提供 `base_url/api_key/model_id`：`api/main.py:2020-2048`。
- `/chat`、`/documents/chat` 可直接触发多 Agent、ReAct、Critic、Supervisor 等链路，见 SEC-001。
- `CostTracker.check_limit()` 存在，但代码搜索未发现生产链路调用；`CostTracker.record()` 对日预算仅 warning，不中断：`agents/cost_tracker.py:139-164`。

### 业务风险

未授权或恶意调用者可以通过高频聊天、长上下文、评测接口、多智能体链路快速消耗模型额度。当前成本追踪更偏观测，不是强制配额。即使接入自动路由，也缺少按用户/租户/API key 的预算扣减和拒绝策略。

### 建议修复

1. 所有 LLM 入口按用户/租户/API key 做配额。
2. `/eval/run` 仅允许管理员或 CI 内部调用。
3. `CostTracker.check_limit()` 接入实际请求链路，超额返回 429/402/403。
4. 增加每日预算、单请求 token、并发 LLM 调用数和评测用例数限制。

### 验收标准

- 超过用户预算后无法继续触发 LLM 调用。
- `/eval/run` 普通用户不可访问。
- 成本统计按租户和用户可追踪，且能阻断而不只是 warning。

---

## FE-001 - TaskPanel 绕过统一 API client

**优先级**：P3  
**状态**：仅记录，未修复

### 证据

- `frontend/src/components/TaskPanel.tsx:73` 直接 `fetch('/agent-tasks?...')`。
- `frontend/src/components/TaskPanel.tsx:86` 直接 `fetch('/agent-tasks/stats')`。
- `frontend/src/components/TaskPanel.tsx:106`、`116` 直接调用 cancel/retry。
- 其他业务 API 主要集中在 `frontend/src/api/docflow.ts`，未来如果统一加 auth header、API base、错误处理或 CSRF token，TaskPanel 容易漏接。

### 业务风险

当前主要表现为部署一致性问题：前端如果不和 API 同源部署，TaskPanel 会打错地址。后续修 SEC-001/SEC-007 时，如果认证 token、CSRF header、租户 header 都封装在统一 API client，TaskPanel 会因为绕过封装而继续失败或形成未受控调用面。

### 建议修复

1. 将 task API 封装进 `frontend/src/api/docflow.ts`。
2. TaskPanel 使用统一 API client，继承 API base、认证 header、错误处理和 CSRF token。
3. cancel/retry 检查响应状态，失败时展示可读错误。

### 验收标准

- 修改 API base 后 TaskPanel 仍能正常工作。
- 加入 auth/CSRF header 后 TaskPanel 不需要额外手工改 fetch。

---

## NGX-001 - Swagger UI 无 IP 限制和鉴权，公网可访问

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `api/main.py:850-854` FastAPI 创建时 `docs_url="/docs"`，未传入任何认证依赖或条件关闭逻辑。
- `config/nginx/nginx.conf:123-131` 将 `/docs`、`/redoc`、`/openapi.json` 全部代理到后端，无 IP 限制、无 basic auth。
- 对比 `/metrics` 端点（第 107-112 行）有显式的 `allow 127.0.0.1; allow 172.28.0.0/16; deny all`。
- `.env` 有 `ENABLE_SWAGGER_UI=true`，但 nginx 层不感知此变量。

### 业务风险

Swagger UI 暴露了完整的 API schema——所有端点路径、HTTP 方法、请求/响应模型、字段定义、校验规则。攻击者可直接在 Swagger UI 的 "Try it out" 中构造并发送请求。在 SEC-001（无鉴权）的叠加下，攻击者通过 Swagger UI 即可完成从"了解 API"到"调用 API"的完整攻击链，无需任何外部工具。

### 建议修复

1. Nginx 层对 `/docs`、`/redoc`、`/openapi.json` 增加 IP 白名单（对齐 `/metrics`）或 basic auth。
2. 生产环境通过 `ENABLE_SWAGGER_UI=false` 或环境变量关闭 Swagger。
3. 若需保留外部访问，至少增加 basic auth 或 IP 白名单。

### 验收标准

- 生产环境中外部 IP 访问 `/docs` 返回 403 或 401。
- 测试/内网环境可正常访问 Swagger UI。

---

## NGX-002 - Nginx 缺少 CSP 头，HSTS 和 HTTPS 仅注释未启用

**优先级**：P2  
**状态**：仅记录，未修复

### 证据

- `config/nginx/nginx.conf` 全文搜索 `Content-Security-Policy`、`Permissions-Policy`、`X-Permitted-Cross-Domain-Policies` — **零匹配**。
- `config/nginx/nginx.conf:149-150` HSTS 仅出现在被注释的 HTTPS server block 中：

```nginx
#     # HSTS (可选)
#     add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
```

- `config/nginx/nginx.conf:136-160` HTTPS server 整段被注释，生产环境当前只监听 HTTP 80 端口。
- 已有安全头仅 4 个：`X-Frame-Options`、`X-Content-Type-Options`、`X-XSS-Protection`、`Referrer-Policy`。

### 业务风险

DocFlow 的核心功能是 LLM 生成内容并在前端渲染。没有 `Content-Security-Policy` 头，若 LLM 输出中包含恶意脚本（提示注入 + XSS），浏览器将直接执行。同时 HTTP 明文传输意味着 API 密钥、用户消息、文档内容都可能被中间人截获。

### 建议修复

1. 增加 `Content-Security-Policy` 头，至少限制 `script-src 'self'`、`style-src 'self' 'unsafe-inline'`。
2. 生产环境启用 HTTPS（Let's Encrypt 或自签证书 + nginx 反向代理）。
3. 启用 HSTS（HTTPS 就绪后）。
4. 增加 `Permissions-Policy` 头限制不必要的浏览器 API。

### 验收标准

- 响应头包含 `Content-Security-Policy`。
- 生产环境 HTTPS 可访问，HTTP 自动重定向到 HTTPS。
- HSTS header 在 HTTPS 响应中出现。

---

## DOCKER-002 - 基础设施服务端口全绑定宿主机，含硬编码默认密码

**优先级**：P1  
**状态**：仅记录，未修复

### 证据

- `docker-compose.yml` 将多个基础设施端口直接映射到宿主机：

| 服务 | 端口映射 | 认证状态 |
|---|---|---|
| Redis | `6379:6379` | 默认密码 `docflow123`（可通过 `REDIS_PASSWORD` 覆盖） |
| ChromaDB | `8001:8000` | **无任何认证** |
| SearXNG | `8080:8080` | 硬编码 secret `docflow-searxng-secret-key-change-me`（**不可通过环境变量覆盖**） |
| Prometheus | `9090:9090` | 无认证，`--web.enable-lifecycle` 开启（可远程重启/重载） |
| Grafana | `3000:3000` | 默认 `admin/admin` |

- `docker-compose.yml:12` `REDIS_PASSWORD:-docflow123` 作为默认值。
- `docker-compose.yml:79` `SEARXNG_SECRET=docflow-searxng-secret-key-change-me` 为字面字符串，不是 `${VAR:-default}` 格式，不可被环境变量覆盖。
- `docker-compose.yml:79` `SEARXNG_BASE_URL=http://localhost:8080/` 硬编码 localhost，多机部署时不正确。
- `docker-compose.yml:55` Prometheus 开启了 `--web.enable-lifecycle`，允许通过 HTTP API 远程重载配置或关闭。

### 业务风险

所有基础设施服务端口绑定到宿主机 `0.0.0.0`（Docker 默认行为）。如果宿主机防火墙未正确配置，攻击者可：
- 直接读写 Redis（密码 `docflow123`），篡改会话状态和消息队列
- 读写 ChromaDB（无认证），注入恶意向量、窃取所有文档索引
- 访问 SearXNG 搜索代理，利用其发起 SSRF 或代理攻击
- 通过 Prometheus lifecycle API 远程重载配置或关闭监控
- 登录 Grafana（admin/admin），读取所有 dashboards 和 metrics

即使只在本地开发环境运行，局域网内其他设备也可能访问这些端口。

### 建议修复

1. 生产部署时所有基础设施端口**不绑定宿主机**，仅通过 Docker 内部网络通信；或绑定 `127.0.0.1`。
2. `REDIS_PASSWORD` 移除硬编码默认值，未设置时拒绝启动或生成随机密码。
3. `SEARXNG_SECRET` 改为 `${SEARXNG_SECRET:-}` 或 `${SEARXNG_SECRET:?required}` 格式，并在 `.env.example` 中提供生成指引。
4. ChromaDB 生产部署启用 `CHROMA_SERVER_AUTH_CREDENTIALS` 等认证机制。
5. Prometheus 生产部署关闭 `--web.enable-lifecycle` 或增加 web auth。
6. Grafana 强制要求修改默认密码（`GF_SECURITY_ADMIN_PASSWORD` 不为 `admin` 时才启动）。
7. 增加 `docker-compose.prod.yml` 覆盖文件，明确生产端口策略。

### 验收标准

- 生产环境宿主机无法直接访问 Redis/ChromaDB/SearXNG/Prometheus/Grafana 端口。
- 默认密码机制被替换为强制配置或随机生成。
- SearXNG secret 可通过环境变量覆盖。

---

## DOC-003 - IMPLEMENTATION_TRACKER 声称的依赖与 requirements.txt 不符

**优先级**：P3  
**状态**：仅记录，未修复

### 证据

- `doc/IMPLEMENTATION_TRACKER.md:173` 联网搜索条目声称 `requirements.txt 新增 duckduckgo-search>=5.0`。
- `requirements.txt:37` 实际为注释 `# DuckDuckGo Lite/HTML 零依赖方案（仅需 httpx，已安装）`——说明项目实际使用的是自实现的 HTML 抓取方案，不依赖 `duckduckgo-search` 库。
- 这一设计决策（零外部依赖的 DuckDuckGo 实现）本身合理，但文档描述与事实不符。

### 业务风险

文档中关于依赖的错误记录可能导致：
- 安全审计时遗漏对自实现 HTML parser 的审查（相比第三方库，自实现代码的 edge case 风险更高）
- 部署人员按文档安装不存在的依赖，浪费时间排查

### 建议修复

1. 更新 `IMPLEMENTATION_TRACKER.md` 中联网搜索条目，将依赖描述改为"零外部依赖的自实现 DuckDuckGo HTML 抓取方案（仅需 httpx）"。
2. 对 `mcp/web_search.py` 中的 HTML parser（`_DDGHTMLParser`、`_BingHTMLParser`）增加安全测试（XSS、HTML 注入、异常响应处理）。

### 验收标准

- 文档与代码对依赖的描述一致。

---

## 建议修复顺序

1. **先修 P0 安全边界**：API 鉴权、CORS、客户端 admin 自提权、审批身份绑定、密钥轮换、`.dockerignore` 修复 + 旧镜像清理。
2. **同时补租户隔离和数据所有权**：TENANT-001、KB-001、trace/媒体/文档/知识库 owner 绑定。
3. **再修 P1 运行时缺陷**：调度器回调 BUG-001、LLMProviderRouter 接入 DEAD-001、ToolManager 参数校验 TOOL-001。
4. **再修 P1 防护缺失**：CSRF 保护 SEC-007、速率限制 SEC-008、上传流式限流 DOS-002、成本预算 COST-001。
5. **再修文件工具与 ReAct 一致性**：拒绝额外参数、路径包含关系改造、ToolManager 兜底权限、legacy executor 统一 policy。
6. **再修外部渠道和 MCP 可用性**：Feishu 签名/渠道配置/E2E，MCP registry 与 transport 状态校准，RCE-001 的 registry/adhoc/进程 sandbox 防护。
7. **最后修文档、前端、数据治理、运维安全和 DoS 防护**：Tracker/Plan 状态同步 DOC-002、请求体大小限制 SEC-009、DATA-002 审计脱敏、FE-001 统一 API client、NGX-001 Swagger 访问控制、NGX-002 CSP/HTTPS/HSTS、上下文压缩/工具结果持久化的脱敏、加密、TTL。

## 本次记录未做的事

- 未修改任何业务代码。
- 未运行测试。
- 未连接真实 Feishu/ngrok/MCP 服务做端到端验证。
- 未输出或复制任何 `.env` 明文密钥。
