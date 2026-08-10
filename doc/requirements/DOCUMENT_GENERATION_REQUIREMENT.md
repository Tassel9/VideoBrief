# DocFlow 文档自动生成 — 需求规格

日期：2026-06-10

> 文档定位：DocFlow 在"文档自动生成"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"从文档 QA 演进到文档自动生成需要哪些新能力"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/DOCUMENT_GENERATION_PLAN.md`。
> 能力来源：learn-claude-code s03-s20 各章节的系统性对照分析。

---

## 1. 需求背景

### 1.1 能力演进

DocFlow 当前定位是**文档 QA 助手**（检索 → 回答），下一步演进为**文档自动生成平台**——用户描述需求，系统自动完成检索、大纲、撰写、审校、导出全流程。

这一演进需要从零构建以下基础能力：

```text
当前（QA 模式）                          目标（生成模式）

用户提问                                 用户描述生成需求
  ↓                                        ↓
ReAct 检索 → 回答                         [权限门] → 规划大纲 → 检索素材 →
                                          [子Agent并行撰写各章节] →
                                          [审校Agent修订] → 导出docx/pdf
```

### 1.2 learn-claude-code 对照分析

经与 learn-claude-code 课程 s03-s20 全部章节对照分析，识别出以下能力缺口：

| 维度 | 课程章节 | 课程最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|---|
| 文件操作工具 | s02 Tool Use | read/write/edit/glob 五个专用工具 | **无**，不操作文件系统 | **严重** |
| 权限管线 | s03 Permission | 三道闸门（拒绝列表→规则→审批） | **无** | **严重** |
| 上下文压缩 | s08 Context Compact | 四层压缩（snip→micro→摘要→reactive） | 有 `_manage_message_window` 但简陋 | **高** |
| 错误恢复 | s11 Error Recovery | max_tokens 升级/reactive compact/退避+模型切换 | 有三级降级链但缺 API 层重试 | **高** |
| 子 Agent | s06 Subagent | 独立 messages[] 做深度研究，只回传结论 | 无，多 Agent 走并行派发 | **高** |
| 任务规划 | s05 TodoWrite | LLM 自规划执行清单 | ReActToolPlanner 是关键词匹配 | **高** |
| 任务系统 | s12 Task System | 文件持久化 + blockedBy DAG | Supervisor 内存 DAG，不持久化 | **中** |
| 后台执行 | s13 Background Tasks | 慢操作扔后台线程，完成后通知注入 | 有 asyncio.create_task 但无对话注入 | **中** |
| 定时调度 | s14 Cron Scheduler | cron 表达式 + 持久化任务队列 | 无 | **中** |
| 团队协作 | s15 Agent Teams | 文件收件箱 + 多 Agent 线程 | AgentOrchestrator 内存派发 | **中** |
| 团队协议 | s16 Team Protocols | 结构化 request-response + 状态机 | Critic-Reviewer 有闭环但无形式化协议 | **中** |
| 自治认领 | s17 Autonomous Agents | 空闲轮询 + 自动认领任务 | 无，Agent 完全被动 | **低** |
| 目录隔离 | s18 Worktree Isolation | Git worktree 并行隔离 | **无** | **低** |
| MCP 外部工具 | s19 MCP Plugin | 标准协议发现+调用外部工具 | `MCPToolManager` 已实现内部工具 | **低** |
| 记忆增强 | s09 Memory | YAML 文件 + 索引 + 自动提取偏好 | AgentMemory (ChromaDB) 已更完善 | **低** |

---

## 2. 需求列表

### R-DG01：文件操作工具集（CRUD）

**优先级**：P0（必须，所有生成能力的前置依赖）

**来源**：s02 Tool Use

**描述**：为 DocFlow 新增文件读写工具，使 Agent 能够创建、读取、修改、列出、导出文档。当前 DocFlow 无任何文件操作工具，所有输出只能通过 API 响应返回。

**当前痛点**：
- Agent 生成的内容无法持久化到文件系统
- 无法读取已有文档进行增量修订
- 无法列出已生成文档进行管理

**验收标准**：
- [ ] 新增 `tools/file_tools.py`，注册到 `MCPToolManager`
- [ ] `write_document(path, content)` — 创建/覆写文档，自动创建父目录
- [ ] `read_document(path, limit)` — 读取文档内容，支持行数限制
- [ ] `edit_document(path, old_text, new_text)` — 精确文本替换（单次），用于局部修订
- [ ] `list_documents(pattern, doc_type)` — 按 glob 模式 + 文档类型过滤列出文件
- [ ] `export_document(path, format)` — 导出为 docx/pdf（v1 先支持 docx）
- [ ] 所有文件工具默认工作目录限定在 `DOCFLOW_OUTPUT_DIR`（默认 `./output/`）
- [ ] 所有文件操作受权限系统（R-DG02）约束
- [ ] 大文件（> 100KB）读取自动截断并提示

---

### R-DG02：权限管线

**优先级**：P0（必须，安全的底线）

**来源**：s03 Permission

**描述**：在工具执行前增加三道闸门权限检查——拒绝列表（永远禁止）→ 规则匹配（条件触发）→ 用户审批（暂停等待确认）。文档生成涉及文件写入，没有权限系统就是安全隐患。

**当前痛点**：
- DocFlow 无任何工具级权限控制
- 一旦接入文件工具，Agent 理论上可以写任意路径
- 没有用户审批机制，生成的内容直接落盘

**验收标准**：
- [ ] 新增 `agents/permission.py`，实现 `PermissionGate` 类
- [ ] **闸门 1 — 拒绝列表**：硬编码禁止操作（写系统目录 `/etc/`、`C:\Windows\`、删除 `output/` 外文件）
- [ ] **闸门 2 — 规则匹配**：可配置规则（如"覆盖已有文档需审批"、"写超出配额告警"）
- [ ] **闸门 3 — 用户审批**：规则命中后暂停执行，通过 WebSocket/SSE 向用户推送审批请求
- [ ] 三道都没命中 → 直接执行（大多数日常操作走此路径）
- [ ] 权限检查挂载在 `PreToolUse` 位置（R-DG03 Hook 系统）
- [ ] 拒绝/审批结果记录在 `ToolTrace` 中
- [ ] 审批超时（默认 60s）自动拒绝

---

### R-DG03：Hook 事件扩展系统

**优先级**：P1（重要，所有横切关注点的基础设施）

**来源**：s04 Hooks

**描述**：在 Agent Loop 的关键节点（用户输入后、工具执行前、工具执行后、循环退出时）提供可注册的事件钩子。当前 `_handle_react()` 中每个横切关注点（权限、日志、冲突检测）都需要改循环体，Hook 系统让这些扩展"挂载"而非"写入"循环。

**当前痛点**：
- 权限（R-DG02）、冲突检测（R-RAG05）、缺口检测（R-RAG06）每个都要修改 `_handle_react()`
- 循环体越来越臃肿，扩展性差

**验收标准**：
- [ ] 新增 `agents/hooks.py`，定义四个事件：`UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`Stop`
- [ ] `register_hook(event, callback)` — 注册回调
- [ ] `trigger_hooks(event, *args)` — 触发回调链，返回第一个非 None 值即中止
- [ ] `PreToolUse` 的非 None 返回值阻止工具执行
- [ ] `Stop` 的非 None 返回值强制续跑
- [ ] 权限检查（R-DG02）作为 `PreToolUse` hook 注册，不写在循环体内
- [ ] 兼容现有 `_handle_react()` 结构，不破坏现有逻辑

---

### R-DG04：上下文压缩升级（四层压缩管线）

**优先级**：P0（必须，长文档生成时 message window 必爆）

**来源**：s08 Context Compact

**描述**：将当前简陋的 `_manage_message_window()` 升级为四层压缩管线。文档生成涉及大量中间步骤（检索 20 个 chunk、生成 5 个章节草稿、3 轮审校来回），message window 必然溢出。

**当前痛点**：
- `_manage_message_window` 仅做简单的消息数裁剪
- 无工具结果占位符机制——旧检索结果占满上下文
- 无 LLM 摘要压缩——超限只能丢弃

**验收标准**：
- [ ] 新增 `agents/context_compactor.py`，实现四层压缩
- [ ] **L1 snip_compact**（0 API）：消息数 > 50 → 保留头部 3 条 + 尾部 47 条，中间裁掉。保护 `assistant(tool_use)` + `user(tool_result)` 不被拆开
- [ ] **L2 micro_compact**（0 API）：只保留最近 3 条 tool_result 完整内容，更旧的替换为 `[Earlier tool result compacted. Re-run if needed.]`
- [ ] **L3 summary_compact**（1 API）：L1+L2 后仍超限 → 调用轻量模型生成对话摘要，替换早期消息
- [ ] **L4 reactive_compact**（应急）：API 报 `prompt_too_long` 时触发，激进裁剪
- [ ] 每层压缩前后记录消息数和估算 token 数日志
- [ ] 兼容现有 `_handle_react()` 的消息窗口管理调用点

---

### R-DG05：API 调用层错误恢复

**优先级**：P0（必须，生产可用性底线）

**来源**：s11 Error Recovery

**描述**：在 LLM API 调用层增加自动重试、max_tokens 自动升级、模型降级切换。当前仅 `EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md` 覆盖了工具/Agent 层，API 调用层仍是盲区。

**当前痛点**：
- `AsyncLLMMessages.create()` 不重试，429/5xx 直接抛异常
- `_handle_react()` 用固定 `max_tokens=1024`，长回答直接截断
- prompt_too_long 无恢复路径

**验收标准**：
- [ ] `_call_llm_with_tools()` 包裹 try/except，区分可重试/不可重试
- [ ] **max_tokens 升级**：第一次截断 → 升级到 8 倍上限重试（不追加截断输出）。仍截断 → 保存输出并注入续写提示，最多 3 次
- [ ] **prompt_too_long 恢复**：触发 reactive compact（L4）后重试，压缩过一次仍超限则退出
- [ ] **临时故障重试**：429/529 → 指数退避 1s→2s→4s + 随机抖动，最多 3 次
- [ ] **模型降级**：连续 529 超过 5 次 → 自动切换到备用模型（如 `deepseek-chat`），`model_used` 记录在 trace 中
- [ ] 与 R-EH01（LLM API 自动重试）和 R-EH02（Provider 故障切换）互补，本需求聚焦 Agent 循环内的恢复策略

---

### R-DG06：子 Agent 分段生成

**优先级**：P1（重要，长文档生成的核心模式）

**来源**：s06 Subagent

**描述**：长文档拆分为章节，每个章节 spawn 独立子 Agent，拥有全新 `messages[]` 和干净的上下文，生成后只回传章节摘要给主 Agent。主 Agent 保持对用户需求的完整理解，不受各章节的中间过程污染。

**当前痛点**：
- 50 页文档的检索和生成过程会把 message window 彻底撑爆
- 多 Agent 当前是并行派发（同一问题给多个 Agent），不是上下文隔离的子任务

**验收标准**：
- [ ] 新增 `agents/subagent.py`，实现 `spawn_subagent(description, tools, max_steps)` 函数
- [ ] 子 Agent 拥有独立的 `messages[]`，不受主 Agent 上下文污染
- [ ] 子 Agent 的工具受限：有文件工具 + 检索工具，但没有 spawn_subagent（禁止递归）
- [ ] 子 Agent 只回传最终文本结论，中间过程全部丢弃
- [ ] 子 Agent 最大步数限制（默认 10 步），防止无限循环
- [ ] 子 Agent 的工具调用仍经过 Hook 系统（权限、日志等不跳过）
- [ ] 主 Agent 可并行 spawn 多个子 Agent（如第 1 章和第 2 章同时生成）

---

### R-DG07：文档生成自规划（Plan-and-Solve）

**优先级**：P1（重要）

**来源**：s05 TodoWrite

**描述**：给 LLM 一个 `plan_document` 工具，在开始生成前先规划：章节大纲、每章的检索需求、预计生成顺序。防止长文档生成过程中模型"忘了自己在做什么"。

**当前痛点**：
- 文档生成无规划环节，LLM 自由发挥容易跑偏
- 当前 `ReActToolPlanner` 是关键词匹配，不是 LLM 自规划

**验收标准**：
- [ ] 新增 `tools/planning_tools.py`，注册 `plan_document` 工具到 `MCPToolManager`
- [ ] `plan_document(requirements, doc_type)` → 返回结构化大纲 JSON：`{sections: [{title, description, search_queries[], depends_on[]}], estimated_length, strategy}`
- [ ] 大纲作为 `todo_write` 风格的清单注入对话上下文
- [ ] Agent 可按大纲逐章推进，每完成一章更新状态
- [ ] 支持根据中间结果动态调整计划（如第 3 章发现缺少数据，回插检索步骤）
- [ ] 规划失败时降级为无规划直接生成（不影响基本功能）

---

### R-DG08：文档生成任务系统（持久化 + DAG）

**优先级**：P2（期望）

**来源**：s12 Task System

**描述**：复杂文档生成工作流（大纲→各章节草稿→审校→终稿→导出）持久化为 `.tasks/` JSON 文件，支持 `blockedBy` 依赖声明，跨请求/跨会话可恢复。

**当前痛点**：
- Supervisor DAG 存在内存中，会话结束即丢失
- 无法跟踪"第 3 章草稿已完成、等待审校"这类中间状态

**验收标准**：
- [ ] 新增 `agents/task_system.py`，实现 Task 数据模型和 CRUD
- [ ] 每个任务存为 `.tasks/{task_id}.json`，包含 `id/subject/description/status/owner/blockedBy`
- [ ] 状态：`pending → in_progress → completed`（审核不通过可回退到 pending）
- [ ] `blockedBy` 声明依赖——如"审校" blockedBy "所有章节草稿完成"
- [ ] 任务系统与 Supervisor DAG 集成：Supervisor 生成 DAG → 持久化为任务文件 → Agent 按依赖执行
- [ ] 跨会话可恢复：用户第二天打开对话，Agent 能看到上次未完成的任务

---

### R-DG09：长文档后台生成

**优先级**：P2（期望）

**来源**：s13 Background Tasks

**描述**：超过预估时间（如 > 30s）的文档生成任务扔到后台线程执行，Agent 主循环不被阻塞，继续响应用户其他请求。完成后通过通知注入对话。

**当前痛点**：
- 50 页报告生成可能耗时 2-3 分钟，用户干等
- DocFlow 已有 `asyncio.create_task`（用于 memory/profile 更新），但不支持"完成后通知注入对话"

**验收标准**：
- [ ] 新增 `agents/background_worker.py`
- [ ] `run_in_background` 参数：模型可显式请求后台执行，或系统按预估 token 数自动判断
- [ ] 后台任务完成后生成 `<task_notification>` 消息，注入到下一个用户请求的 context 中
- [ ] 后台任务状态查询：`GET /documents/tasks/{task_id}` 查看进度
- [ ] 后台任务失败后自动重试一次，仍失败则通知用户

---

### R-DG10：定时文档生成（Cron 调度）

**优先级**：P3（远期）

**来源**：s14 Cron Scheduler

**描述**：支持按时间表自动触发文档生成——"每周一 9:00 生成上周项目周报"、"每月 1 号生成月度风险报告"。cron 表达式驱动，任务持久化，跨重启保留。

**验收标准**：
- [ ] 新增 `agents/cron_scheduler.py`
- [ ] 独立 daemon 线程，每秒轮询 cron 表达式匹配
- [ ] 支持的 cron 语法：分钟/小时/日/月/星期，含 `*/N` 间隔
- [ ] 任务持久化到 `.tasks/cron/` 目录，跨重启保留
- [ ] 支持一次性任务（`recurring=false`）
- [ ] 队列非空且 Agent 空闲时自动交付

---

### R-DG11：生成-审校结构化协议

**优先级**：P2（期望）

**来源**：s16 Team Protocols

**描述**：文档生成 Agent 与审校 Agent 之间使用结构化 request-response 协议通信，有 request_id 关联、状态机追踪（pending→approved/rejected），替代当前的口语化 Critic 闭环。

**当前痛点**：
- Critic-Reviewer 闭环是隐式的（Orchestrator 内部调用），无形式化协议
- 无法追踪"第 3 版修订已提交、等待审校确认"这类中间状态

**验收标准**：
- [ ] 新增 `agents/protocols.py`，实现 `ProtocolState` 状态机
- [ ] 协议类型至少覆盖：`review_request/response`、`revision_request/response`、`approval_request/response`
- [ ] 每条请求有唯一 `request_id`，回复通过 `request_id` 关联
- [ ] 状态：`pending → approved | rejected`，有超时自动拒绝（默认 300s）
- [ ] 协议消息通过现有 MessageBus（JSONL 收件箱）传递
- [ ] 与现有 CriticAgent 集成：Critic 判定的"不通过"自动生成 revision_request

---

### R-DG12：并行文档隔离（目录级 Worktree）

**优先级**：P2（期望）

**来源**：s18 Worktree Isolation

**描述**：同时生成文档 A 和文档 B 时，各自在独立工作目录（`output/doc_a/`、`output/doc_b/`）中操作，互不覆盖。简化版：文件系统目录隔离，无需 git worktree。

**验收标准**：
- [ ] 新增 `agents/worktree_manager.py`
- [ ] `create_workspace(doc_id)` → 在 `output/{doc_id}/` 下创建独立目录
- [ ] 每个 Agent/子 Agent 绑定到特定 workspace，文件工具自动使用对应路径
- [ ] `cleanup_workspace(doc_id)` → 完成后清理临时文件（可选保留草稿）
- [ ] Workspace 名称校验：只允许 `[A-Za-z0-9._-]{1,64}`，拒绝路径穿越
- [ ] 与任务系统集成：每个文档生成任务绑定一个 workspace

---

### R-DG13：多 Agent 文档团队

**优先级**：P3（远期）

**来源**：s15 Agent Teams, s17 Autonomous Agents

**描述**：专门的「调研 Agent」「撰写 Agent」「审校 Agent」「排版 Agent」各司其职，通过文件收件箱（JSONL）异步通信，空闲时自动认领任务。

**验收标准**：
- [ ] 4 个专用 Agent 类型：Researcher / Writer / Reviewer / Formatter
- [ ] 每个 Agent 有专属 system prompt 和工具子集
- [ ] 文件收件箱（`.inbox/{agent_name}.jsonl`）用于团队通信
- [ ] Agent 空闲时轮询 inbox + 任务板，自动认领 pending 任务
- [ ] 与现有 AgentOrchestrator 集成，不替代而是增强

---

### R-DG14：外部文档平台集成（MCP 导出）

**优先级**：P3（远期）

**来源**：s19 MCP Plugin

**描述**：通过 MCP 协议接入外部文档服务 API，生成后直接推送到 Word Online / Google Docs / WPS / 语雀等平台。

**验收标准**：
- [ ] `MCPToolManager` 增加外部 MCP Server 连接器（stdio/HTTP）
- [ ] 至少对接一个外部平台（优先 Word Online REST API 或 WPS 开放平台）
- [ ] `export_document` 工具支持 `target=external` 模式

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 来源章节 | 工作量 |
|---|---|---|---|---|
| R-DG01 | 文件操作工具集 | P0 | s02 | 1d |
| R-DG02 | 权限管线 | P0 | s03 | 1d |
| R-DG04 | 上下文压缩升级 | P0 | s08 | 1d |
| R-DG05 | API 调用层错误恢复 | P0 | s11 | 0.5d |
| R-DG03 | Hook 事件扩展 | P1 | s04 | 0.5d |
| R-DG06 | 子 Agent 分段生成 | P1 | s06 | 1.5d |
| R-DG07 | 文档生成自规划 | P1 | s05 | 0.5d |
| R-DG08 | 文档生成任务系统 | P2 | s12 | 1.5d |
| R-DG09 | 长文档后台生成 | P2 | s13 | 1d |
| R-DG11 | 生成-审校协议 | P2 | s16 | 1d |
| R-DG12 | 并行文档隔离 | P2 | s18 | 0.5d |
| R-DG10 | 定时文档生成 | P3 | s14 | 1d |
| R-DG13 | 多 Agent 文档团队 | P3 | s15/s17 | 2d |
| R-DG14 | 外部平台集成 | P3 | s19 | 1.5d |

---

## 4. 与其他需求的交叉依赖

| 本需求 | 依赖 | 关系说明 |
|---|---|---|
| R-DG01 文件工具 | R-DG02 权限 | 文件工具的所有写操作必须过权限门 |
| R-DG02 权限 | R-DG03 Hooks | 权限检查作为 PreToolUse hook 注册 |
| R-DG04 压缩 | R-RAG09 上下文修剪 | 四层压缩是 R-RAG09 的增强版，Layer 2 与 trim_rag_context 互补 |
| R-DG05 错误恢复 | R-EH01 LLM 重试 | API 层重试 + Agent 层恢复策略互补 |
| R-DG06 子 Agent | R-DG12 Worktree | 子 Agent 在独立 workspace 中执行 |
| R-DG07 自规划 | R-TP01 Function Calling | 共用 Function Calling 基础设施 |
| R-DG08 任务系统 | R-MA02 Supervisor | Supervisor 生成 DAG → 任务系统持久化 |
| R-DG11 协议 | R-MA01 Critic | 形式化协议替代隐式 Critic 闭环 |

---

## 5. 不允许遗漏的验收线

```text
1. 文件工具上线前，权限系统必须生效——不可绕过权限直接写文件。
2. 四层压缩上线后，50 轮对话的 message window 不超 API 限制。
3. API 调用失败时，用户不应看到裸异常——必须有重试或友好降级。
4. 子 Agent 生成的章节内容不应被中间检索噪音污染。
5. 所有变更不破坏现有 /documents/chat、/chat、/react/execute 接口。
6. 权限审批超时自动拒绝，不阻塞主循环。
7. Document Generation 的 P0 需求可与 RAG Upgrade 的 Phase 3-5 并行推进，
   但 P0 的 DG01/DG02 是全部 DG 需求的前置依赖。
```
