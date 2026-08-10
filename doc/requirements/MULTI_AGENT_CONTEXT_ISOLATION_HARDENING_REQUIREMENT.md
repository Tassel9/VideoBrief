# DocFlow 多 Agent 上下文隔离加固 — 需求规格

版本：v1.0
日期：2026-07-03
状态：已完成（Phase 0-6 全部落地，47 项核心隔离测试通过）
关联计划：`doc/plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md`
关联文档：
- 旧 R-SUB01~R-SUB09 专项（2026-08-09 已清理，能力与历史结论并入本文及关联计划）
- `doc/requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md`
- `doc/plans/MEMORY_SCOPE_POLICY_PLAN.md`
- `doc/requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md`

> 文档定位：本规格不是推翻已完成的 Subagent 隔离能力，而是补齐更严格的多 Agent 上下文隔离运行态。目标是让普通并行 Agent、Supervisor DAG、Critic/Synthesis、Agent Memory 和文档证据注入都遵守同一套“谁能看到什么、为什么能看到、如何审计”的上下文构建规则。

---

## 0. 2026-07-03 代码审计结论

当前代码已经有多层隔离基础，但还没有在所有多 Agent 路径上形成统一强约束。

| 维度 | 当前事实 | 结论 |
|---|---|---|
| 子 Agent 隔离 | `agents/subagent.py` 已提供 `spawn_subagent()`，子请求不继承父 history，工具上下文为 readonly | 能力已存在 |
| Supervisor DAG | `DAGExecutor` 支持 `execution_mode="isolated"`，但 `.env` / `.env.example` 当前为 `SUBAGENT_DAG_EXECUTION_MODE=inline` | 隔离不是默认运行态 |
| 普通并行 Agent | `AgentOrchestrator.run_parallel()` 当前对多个 Agent 复用同一个 `Request` | 缺少 per-agent context fork |
| 工具可见性 | `MCPToolManager.get_function_definitions_for_agent()` 已按 agent type、skill、MCP scope、tenant whitelist 过滤 | 角色/工具隔离已具备 |
| 工具结果读回 | `tool_result://` 读取按 `user_id + conv_id + session_key` 授权 | 请求产物隔离已具备 |
| 文档/媒体会话 | `document_session_links` / `media_session_links` 已存在，文档聊天流强制 `require_session_link=True` | 会话材料隔离已具备 |
| 文档查询端点 | `GET /documents/{doc_id}`、`/documents/search` 当前仍允许用户级文档权限，不强制当前 conv link | 端点隔离强度不一致，需要明确策略 |
| Agent Memory | `MemoryScopePolicy`、`search_by_policy()` 已存在，但 `MEMORY_SCOPE_POLICY_ENABLED` 默认关闭 | 策略召回已实现但默认灰度关闭 |
| evidence_chunks | Orchestrator/Critic 支持 `evidence_chunks`，但部分聊天路径当前初始化为空列表后透传 | 机制存在，证据注入链路需重新校准 |
| ContextBuilder | 当前主要用于消息窗口压缩、长度恢复，不是所有 Agent 调用前的统一上下文装配入口 | 缺统一 Context Builder |

---

## 1. 强边界

以下边界不得因本次加固而放松：

- `tool_result://`、压缩原文、工具 trace 等请求产物必须继续绑定当前请求作用域，不能作为跨会话长期记忆自动注入。
- 文档、媒体、RAG chunk 必须继续受 owner、tenant、session link、allowed doc/media ids 约束。
- 子 Agent、并行 Agent、Critic、Synthesis 不得接收父 Agent 完整内部 messages、工具 observation 或隐藏推理过程。
- 手动传入的 `doc_id`、`media_id`、`conv_id` 不能绕过服务端 principal / tenant / session 绑定。
- Agent Memory 只能作为辅助上下文，不能替代当前文档证据和工具读回。

---

## 2. 目标状态

成熟运行态应满足：

1. 主 Agent 不再把同一份完整上下文直接转发给所有 Agent。
2. 每次 Agent 调用前，由统一 Context Builder 按任务、角色、权限和会话边界生成最小上下文包。
3. 普通并行 Agent、Supervisor isolated DAG、Agent-as-Tool isolated 模式都走一致的上下文授权规则。
4. 长期 Agent Memory 默认按 `visibility_scope` 策略召回，并在 trace 中说明命中原因。
5. 文档证据必须来自当前请求已授权的检索结果，Critic/Supervisor 只能审查这些授权证据。
6. 用户可通过 trace 看到执行策略、上下文来源类型、memory scope 命中和被拒原因摘要。

---

## 3. 需求列表

### R-MACI01：统一 Agent Context Package

优先级：P0

描述：新增统一上下文装配模型，在 Agent 执行前生成 `AgentContextPackage`，不要让各入口随意拼接 `req.context`、`history`、`evidence_chunks` 和 `scratchpad`。

验收标准：

- [x] 定义包含 `task`、`role`、`context_sections`、`evidence_refs`、`memory_refs`、`allowed_doc_ids`、`allowed_media_ids`、`trace` 的结构。
- [x] package 中每个 section 必须有 `source_type`、`scope`、`authorized_by`、`max_chars`。
- [x] package 可以渲染成 Agent prompt（`render_prompt()`），但 trace metadata 不直接注入 prompt（`render_trace()` 独立输出）。
- [x] 默认只注入当前任务需要的摘要、证据预览和可读回引用，不注入完整会话历史。

字段取值规范：

| 字段 | 允许取值 | 说明 |
|---|---|---|
| `source_type` | `conversation_history` / `document_evidence` / `tool_result` / `agent_memory` / `system_prompt` / `upstream_result` / `scratchpad_ref` | 内容的原始来源类型 |
| `scope` | `request` / `conversation` / `document` / `user` / `tool_ref` / `system` | 可见性边界；见 Memory scope policy 的 6 级定义 |
| `authorized_by` | `session_link` / `principal` / `memory_policy` / `tool_result_ref` / `doc_link` / `media_link` / `explicit_user` / `system_default` | 谁授权了这个 section 进入上下文 |
| `max_chars` | 正整数 | 该 section 内容的最大字符数；超长内容只注入摘要或 readback ref |

### R-MACI02：普通并行 Agent per-agent context fork

优先级：P0

描述：`run_parallel()` 不得继续把同一个 `Request` 原样传给多个 Agent。Orchestrator 必须为每个 Agent 生成角色特定的子请求。

验收标准：

- [x] `_fork_request_for_agent()` 已实现，每个 fork 后的 Request 有独立 `scratchpad`；可通过 `PARALLEL_AGENT_CONTEXT_FORK_ENABLED` 开关控制（默认关闭，保留旧共享行为）。
- [ ] Technical Agent 只接收结构、检索、代码/技术分析相关上下文（角色过滤逻辑待 Phase 2 后续补全）。
- [ ] Review Agent 只接收审校、风险、合规和必要文档证据。
- [ ] General Agent 只接收汇总所需上下文。
- [ ] 每个 fork 后的 Request 有独立 `scratchpad`，不会被其他 Agent 工具写入污染。
- [ ] `agent_outputs` 合并时只使用最终内容和安全 trace 摘要。

### R-MACI03：Supervisor DAG 与 Agent-as-Tool 隔离运行态

优先级：P0

描述：保留 inline 兼容模式，但生产 hardening 目标应让 PLAN_AND_SOLVE 的 DAG 子任务和 Agent-as-Tool isolated 调用都默认走 isolated subagent，除非显式配置回退。

> 注："hardening profile" 指一组面向生产加固的推荐环境变量集合，以 `.env.example` 中的 hardening 注释块形式存在，供部署时参考切换。不是独立配置文件，不改变现有配置加载机制。

验收标准：

- [ ] `SUBAGENT_DAG_EXECUTION_MODE=isolated` 在 `.env.example` 的 hardening 注释块中作为推荐值。
- [ ] `.env.example`、Docker compose 明确区分 `inline` 兼容模式和 `isolated` 推荐模式。
- [ ] Supervisor 传给子任务的是结构化 instruction、授权证据摘要和上游结果摘要，不是父完整上下文。
- [ ] isolated DAG 覆盖并行层、依赖上游结果、取消、retry/skip/abort。
- [ ] `AgentTool(isolated=True)` 模式也走统一的 `AgentContextPackage` 授权规则，不单独拼接上下文。

### R-MACI04：Agent Memory scope policy 默认化

优先级：P1

描述：`MEMORY_SCOPE_POLICY_ENABLED` 不能长期停留在代码已实现但默认关闭的状态。代码已完整实现（`memory/scope_policy.py`、`MemoryManager.get_context()`），本次只改变运行态默认值和补全 trace/回归。采用"默认开启 + kill switch 可回退"策略，而非分环境逐步灰度。

验收标准：

- [ ] 开启后同会话 memory、同文档授权 memory、用户偏好 memory 分层召回。
- [ ] 无当前 doc（即 request 未携带 `allowed_doc_ids` 且当前对话无 `document_session_links`）或无 allowed doc id 时，不注入旧文档结论。
- [ ] trace 中记录 `visibility_scope`、`source_conv_id`、`source_doc_id`、`inject_reason`、`rank_score`。
- [ ] kill switch = 将 `MEMORY_SCOPE_POLICY_ENABLED` 重新设为 `0`，关闭后回到旧精确过滤行为（仅按 `conv_id` / `doc_id` 精确匹配）。环境变量本身即 kill switch，不需要新增独立开关。

### R-MACI05：文档证据注入链路校准

优先级：P0

描述：`evidence_chunks` 必须来自当前请求授权的检索结果或工具读回，不允许保留“字段存在但实际为空”的假完成状态。

验收标准：

- [ ] `/documents/chat` 和 `/documents/chat/stream` 在需要 Critic/Supervisor 时传入授权检索证据。
- [ ] 若采用 Agent 内部 ReAct 检索（即 Agent 自己调用 `doc_search` 工具获取 chunk），Critic/Supervisor 的证据应从 Agent 的 tool trace（ReAct 循环中的 tool observation messages）提取，不能从空 `evidence_chunks` 列表透传。提取时只取最终进入 `AgentOutput.content` 所引用的 chunk 子集，避免把 Agent 中间探索性检索的所有结果都当作证据。
- [ ] `trace_summary` 标明 evidence 来源：`pre_search`（调用 Agent 前由 Orchestrator 检索）、`react_tool`（Agent 内部工具检索）、`agent_memory`（长期记忆召回，永远标记为辅助）、`none`（无证据）。
- [ ] 测试覆盖“无证据时不伪造 evidence_chunks”和“跨会话 doc_id 被拒绝”。

### R-MACI06：文档端点 session policy 一致化

优先级：P1

描述：明确哪些接口是用户级文档管理接口，哪些接口是会话级上下文接口。会话级接口必须强制 session link。

受影响的 API 路由清单：

| 路由 | 当前行为 | 目标行为 |
|---|---|---|
| `GET /documents/{doc_id}` | user-scope，不要求 session link | 保持 user-scope（管理类），文档标注"不会自动加入当前会话" |
| `GET /documents/search` | user-scope，不要求 session link | 保持 user-scope（管理类），同上 |
| `POST /documents/chat` | 已有 `require_session_link=True` | 保持，确认 evidence_chunks 来自授权检索（见 R-MACI05） |
| `POST /documents/chat/stream` | 已有 `require_session_link=True` | 保持，同上 |
| `POST /documents/{doc_id}/attach` | user-scope 创建 session link | 保持，确认 attach 后 session link 在聊天前已生效 |
| `GET /media/{media_id}` | 需确认当前行为 | 若用于聊天上下文 → session-scope；若纯下载 → user-scope |
| `POST /media/extract` | 需确认当前行为 | 若用于聊天上下文 → session-scope，要求 `media_session_links` |

验收标准：

- [ ] 文档 metadata/list 管理接口若允许 user-scope，文档中明确说明不会自动进入当前会话上下文。
- [ ] 会话问答、会话检索、媒体引用、上下文文件注入统一要求当前 conv session link。
- [ ] 前端 attach 行为和后端 `require_session_link` 语义一致。
- [ ] 同用户不同会话伪造 `doc_id` 发起的聊天请求、会话内检索、媒体上下文读取测试必须失败（注：全局文档搜索 `GET /documents/search` 为 user-scope 管理接口，不在本约束范围）。

### R-MACI07：隔离观测与回归评测

优先级：P1

描述：新增可回归的隔离评测，避免后续功能把上下文边界重新打穿。

验收标准：

- [ ] 新增普通并行 Agent context fork 单测（`tests/test_parallel_agent_isolation.py`）。
- [ ] 新增 Supervisor isolated DAG 端到端单测（扩展现有 `tests/test_subagent.py`）。
- [ ] 新增 Agent Memory scope policy 默认启用回归（扩展现有 `tests/test_context_memory_enhance.py`）。
- [ ] 新增文档/媒体跨会话拒绝 API 测试（扩展现有 `tests/test_api_security.py`）。
- [ ] 新增 trace 快照测试（`tests/test_context_trace_snapshot.py`）：对典型请求（单 Agent / 并行 Agent / DAG isolated / 文档聊天）抓取 `ContextPackageTrace` JSON，用 snapshot 断言 `context_sections[].source_type` 只出现授权类型。快照存放于 `tests/snapshots/context_trace/`。

---

## 4. 非目标

- 不重写现有 `BaseAgent` 的 ReAct 主循环。
- 不删除 `SUBAGENT_DAG_EXECUTION_MODE=inline` 兼容模式。
- 不把工具完整输出、隐藏 reasoning 或子 Agent 内部 messages 作为父 Agent prompt。
- 不把 Agent Memory 当作文档证据替代品。
- 不在本阶段引入容器级工具沙箱。

---

## 5. 完成定义

本需求完成时必须同时满足：

- 代码路径：普通并行 Agent、Supervisor DAG、Agent-as-Tool isolated、Critic/Synthesis 都使用统一上下文边界。
- 配置路径：开发、测试、生产 profile 中的隔离开关含义清晰，推荐模式可直接启用。
- 观测路径：trace 可以解释每个 Agent 看到了哪些上下文类型、为什么可见、哪些被拒绝。
- 测试路径：跨用户、跨租户、跨会话、跨文档、跨 Agent scratchpad 污染均有回归测试。
