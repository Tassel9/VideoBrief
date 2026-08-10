# DocFlow Skill 按需加载 — 需求规格

日期：2026-06-12

> 文档定位：定义 DocFlow 本地操作型 Skill 的两级加载、SKILL.md 标准、条件激活、上线回退和远期 MCP 远程 Skill 边界。
> 何时阅读：需要判断 Skill Loading 做到什么程度才算完成，或需要避免把 Agent 身份 prompt、MCP Tool、SKILL.md 三者混为一谈时阅读。
> 不负责：不展开代码实现步骤；实施方案见 `../plans/SKILL_LOADING_PLAN.md`。

---

## 1. 当前事实与设计边界

### 1.1 代码现状

以下口径以当前仓库为准：

| 维度 | 当前事实 | 状态 |
|---|---|---|
| 操作型工具 | `mcp/document_skills.py` 仍注册 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread`，但描述、schema、tags、cache、timeout、rerank 可优先读取 `skills/*/SKILL.md` registry 元数据 | 已完成 metadata-driven 注册，并保留 `DocumentSkillService` 依赖注入 |
| 工具命名 | API、测试、白名单、ToolManifest 均使用下划线工具名 | 后续 Skill `name` 必须保持 `doc_summarize` 这类稳定 ID，不能改成短横线破坏兼容 |
| Agent prompt | `BaseAgent._build_system_prompt()` 在当前请求可见 `load_skill` 时追加过滤后的 L1 Skill 目录；完整 `SKILL.md` 只通过 `load_skill` 进入 messages | 已完成，direct/no-tools 路径不提示不可调用工具 |
| 工具可见性 | Agent 可见工具由 `MCPToolManager._AGENT_TOOL_WHITELIST` + `ToolManifest` 过滤；`load_skill` 已进入 general/technical/review 白名单和默认 manifest | 已完成，`load_skill` 为只读低风险并作为 ReAct 规划屏障 |
| AgentSkill | `AgentSkill` 已扩展 `when_to_use`、`allowed_tools`、`allowed_agents`、`context`、`model_override`、`paths`、`user_invocable`、schema 等字段 | 已完成，并支持从 registry entry 构造 |
| `/skills` API | 默认仍返回 `MCPToolManager.list_skills()` 工具统计；`source=registry/merged` 返回 SKILL.md registry metadata，并支持 `agent_type/doc_id/file_type` 过滤 | 已完成，保持兼容 |
| 前端 Skill | 侧边栏 Skill 配置入口从后端 registry 动态加载，按当前选中文档 `doc_id/file_type` 刷新，并保留本地启用状态 | 已完成 |
| 生产开关 | `SKILL_LOADING_ENABLED` 控制扫描、L1 注入和 `load_skill` 注册；`.env.example` 提供默认配置和大小限制 | 已完成 |

### 1.1.1 实施状态

截至 2026-06-12，R-SL01、R-SL02、R-SL03、R-SL04、R-SL06 已完成代码、测试和文档同步；R-SL05（MCP 远程 Skill）按计划暂缓到远程 Skill source 需求明确后再做。

验证结果：

- `python -m compileall agents mcp api` 通过。
- `python -m pytest` → 640 passed。
- `cd frontend; npm test -- --run` → 33 passed。

### 1.2 必须遵守的边界

1. Agent 身份 prompt 不迁移到 `skills/`。`GeneralAgent`、`TechnicalAgent`、`ReviewAgent`、`CriticAgent`、`SupervisorAgent` 的身份和推理职责继续留在 Agent 类属性或 `PromptRegistry`。
2. `skills/` 只放操作型 Skill 指引和可选执行适配；首批只覆盖 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread`。
3. Skill ID / Tool name 使用现有下划线命名，例如 `doc_summarize`。目录名也与 ID 保持一致，例如 `skills/doc_summarize/SKILL.md`。
4. L1 目录只注入名称、描述和短触发条件；完整 SKILL.md 只能通过 `load_skill(name)` 按需进入 `messages` 历史。
5. 两级加载不替代 Function Calling 的 `tools` 参数；LLM 仍通过现有 OpenAI-compatible function calling 调工具。
6. 现有文档 API、工具 schema、缓存、rerank、fallback、ToolManifest 和测试语义必须保持兼容。
7. `DocumentSkillService` 仍是首批文档 Skill 的业务依赖注入入口；不能把实例方法粗暴拆成无上下文的动态 `handler.py`。
8. 上线必须有 kill switch。关闭 Skill Loading 时，系统不得注入 L1 目录，也不得暴露 `load_skill` 给 Agent，现有文档工具仍照常工作。

---

## 2. 需求列表

### R-SL01：两级 Skill 加载机制

**优先级**：P0

**描述**：新增本地 Skill registry。启动时扫描 `skills/`，向 system prompt 注入 L1 目录；需要完整指引时由 Agent 调用 `load_skill(name)` 获取 L2 SKILL.md 内容。

**验收标准**：

- [x] 项目根目录下存在 `skills/{tool_name}/SKILL.md`，首批目录为 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread`。
- [x] 启动时按项目根路径扫描 `skills/`，不依赖当前工作目录。
- [x] `agents.skill_scanner` 模块 import 不得自动扫描或注册 Skill；只有显式 `scan_skills()` / `reload_skills()` 才能更新 registry。
- [x] `SKILL_REGISTRY` 以稳定下划线 `name` 为 key；`name` 必须匹配现有 Tool name 或明确声明为纯指引型 Skill。
- [x] `BaseAgent._build_system_prompt()` 仅在当前请求工具定义包含 `load_skill` 时追加 L1 目录，不注入完整 SKILL.md；direct/no-tools 路径不得提示不可用工具。
- [x] L1 目录按当前 Agent 可见工具和 Skill `allowed_agents` 过滤；例如 `doc_proofread` 不应出现在 `general` / `technical` Agent 的 L1 目录。
- [x] `load_skill(name)` 作为 MCP Tool 注册；`general`、`technical`、`review` Agent 在 ReAct 工具列表中可见。
- [x] `load_skill` 有默认 `ToolManifest`，属于只读、低风险、无需审批工具。
- [x] `load_skill` 只接受 registry 中的 Skill 名称，不接受路径、相对路径、绝对路径或 URL。
- [x] `load_skill` 必须校验当前 `agent_type` 和可见工具集，只返回当前 Agent 有权加载的 Skill，不能绕过 L1 过滤加载 review-only 或其他不可用 Skill。
- [x] ReAct 调用工具时 context 必须携带当前请求的可见工具名列表，供 `load_skill` 做权限和可用性校验。
- [x] `load_skill` 返回的文本作为 tool result 进入 `messages` 历史，可被上下文压缩自然淘汰。
- [x] `BaseAgent._format_tool_result()` 对字符串型工具结果直接透传，避免把 SKILL.md JSON 转义成不可读字符串；`load_skill` 不得被现有通用 2000 字符截断逻辑截断，内容大小由 SKILL.md 注册上限控制。
- [x] 如果后续接入 `safe_tool_result()` 或等价大工具结果预览/落盘机制，`load_skill` / `skill_meta` 结果不得被替换成 preview 或 persisted-output 引用；超限 SKILL.md 应在 registry 扫描阶段拒绝注册。
- [x] `load_skill` 不使用 ToolManager TTL cache；每次从内存 registry 返回当前内容，避免热重载或文件更新后出现 stale cache。
- [x] ReAct 中如果同一轮同时出现 `load_skill` 和业务工具调用，只执行 `load_skill`，保持消息序列合法，然后进入下一轮重新规划；不得在同一轮继续执行业务工具。
- [x] 注册和扫描发生在 `_orchestrator.inject_tool_manager(_tool_manager)` 之前，避免 Agent 缓存不到 `load_skill`。
- [x] 单个 SKILL.md 有内容大小上限，超限时该 Skill 不注册并记录 warning，防止误把大资料塞入 L2。

### R-SL02：SKILL.md Frontmatter 标准化

**优先级**：P0

**描述**：定义 SKILL.md YAML frontmatter 的统一字段，并扩展 `AgentSkill` 以承载这些字段。

**规范字段**：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 稳定 Skill/Tool ID，例如 `doc_summarize` |
| `display_name` | 否 | 前端展示名 |
| `description` | 是 | L1 目录中的一句话能力说明 |
| `when_to_use` | 是 | 触发条件，帮助模型判断何时先加载该 Skill |
| `allowed_tools` | 否 | 加载该 Skill 后允许/建议调用的工具名；兼容 `allowed-tools` 别名 |
| `allowed_agents` | 否 | 可看到/加载该 Skill 的 Agent 类型；兼容 `allowed-agents` 别名；缺省时由 `allowed_tools` 与当前 Agent 可见工具交集推导 |
| `context` | 否 | `inline` 或 `fork`，首期只实现 `inline` |
| `model` / `model_override` | 否 | 可选模型覆盖；registry 内归一为 `model_override` |
| `paths` | 否 | 条件激活 glob，例如 `["**/*.pdf", "**/*.docx"]` |
| `user_invocable` | 否 | 是否允许未来 `/name` 直接调用；兼容 `user-invocable` 别名 |
| `category` / `tags` | 否 | 复用 Tool 元数据 |
| `input_schema` / `output_schema` | 可选 | 可执行 Skill 自动注册时使用；首批文档 Skill 必须保留现有 schema |
| `cache_ttl` / `timeout_s` / `supports_rerank` | 否 | 可执行 Tool 的运行参数 |

**验收标准**：

- [x] `_parse_frontmatter()` 支持上述字段，支持 hyphen/underscore 别名归一。
- [x] YAML 解析失败只跳过该 Skill 并记录 warning，不影响其他 Skill。
- [x] 未知字段不报错，可保留在 `extra` 中供后续扩展。
- [x] 重复 `name` 时保留第一份有效 Skill，跳过后续重复项并记录 warning。
- [x] L1 目录对 `description`、`when_to_use` 做长度截断，不允许单个 Skill 目录项撑大 system prompt。
- [x] `AgentSkill` 新增 `when_to_use`、`allowed_tools`、`allowed_agents`、`context`、`model_override`、`paths`、`user_invocable`、`input_schema`、`output_schema`。
- [x] `AgentCard.to_dict()` 输出新增字段，保持旧字段兼容。

### R-SL03：目录结构与可执行 Skill 注册规范化

**优先级**：P1

**描述**：把操作型 Skill 的指引、元数据和可选执行适配集中到 `skills/{name}/`，同时保持当前 `DocumentSkillService` 的运行时依赖注入。

**目标结构**：

```text
DocFlow/
├── agents/                         # Agent 身份定义，保留
├── mcp/document_skills.py           # 首期仍保留 DocumentSkillService
├── skills/
│   ├── doc_search/
│   │   └── SKILL.md
│   ├── doc_summarize/
│   │   └── SKILL.md
│   ├── doc_keywords/
│   │   └── SKILL.md
│   └── doc_proofread/
│       └── SKILL.md
└── config/prompts/                  # Agent 身份 prompt YAML，保留
```

**验收标准**：

- [x] 每个本地 Skill 有独立目录，目录名与 `name` 一致。
- [x] 每个目录至少包含 `SKILL.md`。
- [x] `register_document_skills()` 可读取 registry 元数据，但必须保留当前四个工具的名称、schema、cache/rerank/fallback/manifest 行为。
- [x] 如果未来引入 `handler.py`，必须通过 `get_handler(service)`、`register(tool_manager, service, skill_data)` 或等价工厂函数接收依赖，不能要求无状态 handler 直接访问 store/kb/LLM client。
- [x] `SKILL.md` 正文可以引用 `references/`、`scripts/`、`assets/`，但首期不自动内联这些大文件；需要读取时走受控文件/工具路径。

### R-SL04：Skill 条件激活

**优先级**：P2

**描述**：根据当前处理文档的路径或文件类型过滤 L1 目录和前端 Skill 列表，减少无关 Skill 干扰。

**验收标准**：

- [x] `paths` 使用 glob 语义匹配完整路径和文件名；无 `paths` 表示始终可用。
- [x] `allowed_agents` 与 `paths` 同时生效：先按当前 Agent/工具权限过滤，再按文档路径或文件类型过滤。
- [x] `Request` 或等价上下文能携带当前文档路径/文件类型；若只有 `doc_id`，后端必须通过 `DocumentStore` 解析文件元数据。
- [x] `/skills` 保持当前默认工具统计响应兼容；通过 `source=registry`、`catalog=true` 或新增等价兼容入口返回过滤后的 registry 元数据。
- [x] registry 过滤接口支持 `agent_type`、`doc_id`、`file_type` 或等价查询参数。
- [x] 前端 Skill 面板改为从后端加载 Skill 列表，并在选中文档变化后刷新。
- [x] 未指定 `agent_type` 且无文档上下文时返回全部本地 Skill；指定 `agent_type` 时先返回该 Agent 可见 Skill，有文档上下文时再返回路径匹配 Skill。

### R-SL05：MCP 远程 Skill 支持

**优先级**：P3

**描述**：在 MCP 动态服务接入完成后，把远程 Server 提供的 Skill 元数据纳入 L1 目录，并通过 MCP 转发调用。

**依赖**：`MCP_DYNAMIC_SERVER_REQUIREMENT.md` 中 R-MCP01、R-MCP02、R-MCP04 至少完成后再实施。

**验收标准**：

- [ ] 远程 Skill 使用命名空间，例如 `mcp__{server}__{skill}`，避免与本地 Skill 冲突。
- [ ] 远程 Skill 元数据可进入 L1 目录，但完整内容仍按需加载。
- [ ] 远程 Skill 调用失败时返回明确错误，并不影响本地 Skill registry。
- [ ] 远程 Skill 权限、安全和审计复用 MCP 动态工具治理。

### R-SL06：上线控制、观测和回退

**优先级**：P0

**描述**：Skill Loading 是会影响 prompt 和工具可见性的行为变更，必须具备上线开关、日志、测试门禁和回退路径。

**验收标准**：

- [x] 新增 `SKILL_LOADING_ENABLED` 环境变量；关闭时跳过 registry 扫描、L1 注入和 `load_skill` 工具注册。
- [x] registry 扫描日志记录启用状态、成功注册数量、跳过数量、重复/非法/超限 Skill 名称，但不输出完整 SKILL.md 正文。
- [x] `load_skill` 调用纳入现有 tool trace 和 ActionAuditLogger；审计日志只记录 Skill 名称、字符数、状态等元数据，不记录 SKILL.md 正文预览。
- [x] 上线前通过局部测试、文档 API 回归、ReAct 工具可见性测试和 FastAPI 启动 smoke test。
- [x] 回退只需设置 `SKILL_LOADING_ENABLED=0` 并重启服务，不需要数据库迁移或文件删除。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 核心收益 |
|---|---|---|---|
| R-SL01 | 两级 Skill 加载 | P0 | Agent 可按需读取完整指引，避免把长指引常驻 system prompt |
| R-SL02 | Frontmatter 标准化 | P0 | Skill 可发现、可过滤、可映射到 AgentCard |
| R-SL03 | 目录和注册规范化 | P1 | 降低新增 Skill 成本，同时不破坏现有文档工具 |
| R-SL04 | 条件激活 | P2 | 按文档类型减少无关 Skill 干扰 |
| R-SL05 | MCP 远程 Skill | P3 | 远期扩展外部 Skill 生态 |
| R-SL06 | 上线控制和回退 | P0 | 支持灰度、观测和快速回退 |

---

## 4. 与其他需求的关系

| 关联需求 | 关系 |
|---|---|
| R-TP01 Function Calling | Skill 仍通过 OpenAI-compatible tool definitions 调用；L1/L2 只补充指引加载 |
| R-TP02 ReAct 循环 | `load_skill` 是 ReAct 中的只读 action，返回内容作为 observation |
| R-MA06 Agent Card | `AgentSkill` 扩展后可把 SKILL.md metadata 暴露到 Agent Card |
| s08 Context Compact | L2 内容进入 `messages` 后可被 compact 淘汰 |
| MCP_DYNAMIC_SERVER | R-SL05 依赖动态 MCP client、动态工具刷新和命名空间治理 |

---

## 5. 非目标

- 不把 Agent 身份 prompt、Critic/Supervisor/Router prompt 迁入 `skills/`。
- P0/P1 不实现 `/name` slash command；`user_invocable` 只作为元数据预留。
- P0/P1 不实现 MCP 远程 Skill。
- 不改变现有 `/documents/search`、`/documents/summarize`、`/documents/keywords`、`/documents/proofread` 的请求和响应语义。
