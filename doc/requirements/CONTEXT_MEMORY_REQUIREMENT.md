# DocFlow 上下文与记忆管理增强 — 需求规格

日期：2026-06-10

> 文档定位：DocFlow 在"上下文构建"和"记忆生命周期"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前与第8章（记忆管理）最佳实践的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/CONTEXT_MEMORY_PLAN.md`。
> 前置分析：`第8章对照分析`（本次对话中已完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 对照分析结论

经与《Building Effective Agents》第8章（记忆管理 / Memory Management）对照分析，DocFlow 当前实现的核心差距**不在缺少概念**——DocFlow 已有的三级记忆架构（工作记忆 / 情景记忆 / 用户画像 + Agent Memory）已覆盖第8章的大部分概念。真正的差距集中在 **"记忆如何自动流入 Agent 上下文"** 和 **"Agent 在推理过程中如何使用记忆"** 两个环节。

| 维度 | 第8章最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| Agent Memory 自动注入 | 长期记忆在每次交互开始时自动检索并注入上下文 | 已实现自动注入；默认仍可按旧 `conv_id/doc_id` 精确过滤，开启 `MEMORY_SCOPE_POLICY_ENABLED=1` 后按 `visibility_scope` 分层召回 | 已完成基础能力 |
| 推理中结构化工作区 | `session.state` 字典，Agent 推理过程中可读写 | 无。多步推理的中间状态混在消息列表里 | **严重** |
| 上下文窗口截断策略 | 框架自动裁剪 + 可选语义压缩 | `_manage_message_window()` 截断到 6 条，中间工具结果直接丢弃 | **严重** |
| 记忆生命周期 | 去重、覆盖、TTL、重要性评分 | canonical key、TTL、importance、source_priority、source/scope 稳定性已落地；动态 importance 评分仍可增强 | 部分完成 |
| 会话→记忆自动归档 | `add_session_to_memory()` 自动提取并存储 | 无。需手动调用 `_record_agent_memories()` | 高 |
| ReAct 路径未统一 | — | SSE 端点仍走旧 `_run_react_tools` 路径，未使用 ReAct 循环 | 中 |
| 工作记忆（Redis） | 当前会话最近消息 | ✅ 已有，带 LLM 压缩 | — |
| 情景记忆（ChromaDB） | 跨会话历史摘要，语义检索 | ✅ 已有 | — |
| 用户画像（ChromaDB） | LLM 提炼的偏好/实体 | ✅ 已有 | — |
| Agent Memory 基础存储 | Agent 协作输出存为可检索记忆 | ✅ 已有 | — |
| SSE 端点 memory 写入 | 所有端点统一写入 Agent Memory 和用户画像 | `/chat` ✅，`_stream_chat` ❌（缺 `_record_agent_memories` + `update_profile`），`/documents/chat` ⚠️（缺 `update_profile`） | 高 |

### 1.2 核心问题示意

改造前 DocFlow 的记忆系统 **"能存、能查"，但不能"自动用"**。2026-06-23 后，基础自动注入和 Memory Scope Policy 已落地，默认灰度关闭跨会话策略：

```text
Agent Memory 改造前路径：
  会话结束 → _record_agent_memories() → 写入 agent_memory collection → 沉默

Agent Memory 当前/期望路径：
  会话结束 → 自动归档
       ↓
  下次会话开始 → MemoryManager.get_context() 自动检索并注入
       ↓
  Agent 推理中 → 觉得信息不够 → 调用 agent_memory_search 深度检索
       ↓
  推理中记录发现 → scratchpad（当前任务进度）→ 注入后续推理步骤
```

**核心症状**：Agent 的上下文丰富度取决于"这次请求前手动拼接了多少东西"，而不是"系统根据当前任务自动组装了最优上下文"。

---

## 2. 需求列表

### R-CM01：Agent Memory 自动注入上下文

**优先级**：P0（必须）

**描述**：`MemoryManager.get_context()` 在构建上下文时，自动从 `AgentMemoryStore` 检索与当前查询语义相关的历史分析结论，注入到 `MemoryContext` 中。Agent 无需主动调用工具即可感知"之前分析过什么"。

**当前痛点**：
- Agent 第一次被问到"这个文档有什么风险"时，即使上一轮另一个 Agent 已经详细分析过，也看不到历史结论
- `agent_memory_search` 作为工具存在但 Agent 不一定会主动调用

**用户故事**：
- 作为用户，当我问"上次分析的那个风险点现在怎么样了"，Agent 应该自动关联到之前的分析结论，而不需要我重新描述。

**验收标准**：
- [x] `MemoryContext` 新增 `agent_memories: List[str]` 字段
- [x] `MemoryManager.get_context()` 中调用 `AgentMemoryStore.search()` / `search_by_policy()` 自动检索
- [x] `to_prompt_text()` 中追加 `[相关分析结论]` 段，最多 3 条
- [x] `MemoryManager` 构造函数新增可选 `agent_memory_store` 参数，不传则跳过（向后兼容）
- [x] Agent 仍可通过 function calling 调用 `agent_memory_search` 做深度检索

---

### R-CM02：ReAct 循环草稿本（Scratchpad）

**优先级**：P0（必须）

**描述**：在 `Request` 对象上增加 `scratchpad` 字典字段，Agent 在 ReAct 循环中可以读写，作为当前任务的"结构化工作区"。多步推理时记录"已检查了哪些章节、发现了什么问题"，后续步骤能感知进度。

**当前痛点**：
- 多步推理的中间状态全部混在 `messages` 列表里
- 被 `_manage_message_window()` 截断后彻底丢失
- Agent 无法在"第3步"回忆"第1步发现了什么"

**用户故事**：
- 作为用户，当 Agent 分步分析文档时，它应该记住每步的发现，最终给出基于全部发现的综合结论。

**验收标准**：
- [ ] `Request` 新增 `scratchpad: Dict[str, Any]` 字段（默认空字典）
- [ ] `BaseAgent._handle_react()` 中将 `scratchpad` 内容追加到 system prompt
- [ ] 工具通过 `ToolContext` 可写入 `scratchpad`（如 `tool_context.scratchpad["issues_found"] = 3`）
- [ ] `scratchpad` 生命周期 = 一次请求，跟随 `Request` 对象
- [ ] `scratchpad` 内容有最大长度限制（2000 字符），防止 prompt 膨胀
- [ ] **新增**：`_handle_react()` 调用 `tool_manager.call()` 时必须传入 `context` 参数（含 `Request` 引用），当前 FC 路径不传，工具无法访问 scratchpad

---

### R-CM03：上下文窗口智能摘要

**优先级**：P0（必须）

**描述**：将 `BaseAgent._manage_message_window()` 的粗暴截断改为智能摘要。对中间被省略的工具调用结果做 LLM 摘要，保留关键发现而非完全丢弃。

**当前痛点**：
- 截断到 6 条时，中间的工具调用结果用 `"[已省略中间N条工具调用结果]"` 替代
- 被省略的检索结果（可能包含关键信息）彻底丢失
- 第3步以后 Agent 完全看不到第1步的检索结果

**用户故事**：
- 作为用户，当我问一个需要多轮检索的问题时，Agent 不因上下文窗口截断而丢失早期检索到的关键信息。

**验收标准**：
- [ ] `_manage_message_window()` 从 `@staticmethod` 改为 `async` 实例方法（通过 `self._client` 获取 LLM 客户端）
- [ ] 截断时对被省略的 `role=tool` 消息做 LLM 摘要（最多 200 字）
- [ ] 摘要失败时降级为当前 `"[已省略...]"` 文本
- [ ] `_handle_react()` 调用处改为 `await self._manage_message_window(...)`
- [ ] `self._client` 为 None 或 `WINDOW_SUMMARIZE_ENABLED=0` 时降级为旧行为（纯文本占位）
- [ ] 现有 2 个单元测试（`tests/test_react_loop.py` L173/L188）需同步重构为 async + mock

---

### R-CM04：Agent Memory 生命周期管理

**优先级**：P1（重要）

**描述**：为 `AgentMemoryStore` 增加去重和 TTL 能力，防止相同结论重复堆积、低价值记忆永不过期。

**当前痛点**：
- 每次 Agent 输出都追加一条新记录，相同结论重复堆积
- 低价值记忆永远不会被清理
- `AGENT_MEMORY_RAG_PLAN.md` P3 明确标注"未完成"

**用户故事**：
- 作为开发者，我不希望用户每次问相同问题时都产生一条新的（内容重复的）记忆记录。
- 作为用户，我不希望3天前的临时分析结论干扰当前的问题判断。

**验收标准**：
- [ ] `add_record()` 写入前计算 `canonical_key`（`user_id:doc_id:agent_type:finding_hash`）
- [ ] 已存在相同 `canonical_key` 时执行 `update()` 而非 `add()`
- [ ] metadata 新增 `expires_at`、`importance` 字段
- [ ] `search()` 过滤 `expires_at < now` 的记录
- [ ] 新增 `cleanup_expired()` 方法供定时任务调用

---

### R-CM05：SSE 端点统一使用 ReAct 循环

**优先级**：P1（重要）

**描述**：`/chat/stream`（SSE）端点切换到与 `/chat` 端点一致的 ReAct 循环路径，移除对旧 `_run_react_tools()` 的依赖。

**当前痛点**：
- SSE 端点只走旧 `_run_react_tools()` 前置检索路径
- 同一个问题走 `/chat` 和 `/chat/stream` 行为不一致
- SSE 端点无法享受 ReAct 循环的"推理中动态检索"能力

**用户故事**：
- 作为前端开发者，无论使用普通请求还是 SSE 流式请求，Agent 的行为应保持一致。

**验收标准**：
- [ ] `_stream_chat()` 不再调用 `_run_react_tools()`
- [ ] SSE 进度事件适配 ReAct 路径
- [ ] `knowledge_used` 从 `result.react_traces` 判断，与 `/chat` 端点一致
- [ ] 旧 `/react/execute` API 不受影响
- [ ] **新增**：`_stream_chat` 补上 `_record_agent_memories()` 调用（当前缺失，对比 `/chat` 端点）
- [ ] **新增**：`_stream_chat` 补上 `asyncio.create_task(_memory.update_profile(...))` 调用（当前缺失）
- [ ] **新增**：修正 `_stream_chat` progress 事件顺序：`executing → run → reviewing → done`（当前 "reviewing" 在 Agent 执行前发送）

---

### R-CM06：R-TP04 补充 — Supervisor 动态重规划

**优先级**：P1（重要）

**描述**：完成 `TOOL_USE_AND_PLANNING_REQUIREMENT.md` 中 R-TP04 的剩余工作（当前完成度 80%）：实现 `revise_plan()` 方法和 DAG checkpoint 回调。

> 此需求在上下文记忆增强中一并实施，因为动态重规划依赖"中间结果可观察、可反馈"——这正是 R-CM02（scratchpad）提供的基础能力。

**当前痛点**：
- `SupervisorAgent.decompose()` 一次性输出 TaskPlan，DAGExecutor 原样执行
- 子任务 A 发现关键问题后，子任务 B 不会调整

**验收标准**：
- [ ] `SupervisorAgent.revise_plan(plan, completed_results)` 方法实现
- [ ] `DAGExecutor.execute()` 新增 `checkpoint_callback` 参数
- [ ] 修订次数上限 = 2（常量 `MAX_REVISIONS`）
- [ ] 修订后的 plan 保留已完成任务的 trace，追加/调整新任务
- [ ] **新增**：`TaskPlan` 新增 `to_prompt_text()` 方法（`revise_plan()` 依赖但当前不存在）
- [ ] **新增**：修复 `_execute_task()` 中 mode 分支死代码（`"direct"` 和 `"react"` 执行相同逻辑）
- [ ] **新增**：修复 `_execute_task()` 中 upstream `on_failure` 判断 bug（L278 读了下游而非上游的策略）

---

### R-CM07：会话自动归档到 Agent Memory

**优先级**：P2（期望）

**描述**：会话结束后自动提取关键结论存入 Agent Memory。当前 `_record_agent_memories()` 仅写入 Agent 输出文本，缺少"整个会话的提炼"。

**用户故事**：
- 作为用户，一次完整的交流后，系统中的"知识"应该自动增长，不依赖开发者手动归档。

**验收标准**：
- [ ] `MemoryManager` 新增 `archive_session_to_agent_memory()` 方法
- [ ] `/chat` 端点响应返回后异步触发归档
- [ ] **新增**：`_stream_chat`（SSE）端点也触发归档（当前完全缺失）
- [ ] **新增**：`/documents/chat` 端点也触发归档（当前缺失）
- [ ] 仅在会话 ≥ 5 条消息时触发（短对话不归档）
- [ ] 归档时注意工作记忆可能已被 `_compress()` 压缩（只保留最近 5 条），归档质量可能下降

---

### R-CM08：上下文去重与优先级排序

**优先级**：P0（必须）

**描述**：多种记忆源（Agent Memory、情景记忆、工作记忆、用户画像）同时注入上下文时，可能存在内容重叠或冲突。需要定义去重策略和优先级排序，确保上下文精炼不冗余。

**当前痛点**：
- 情景记忆已包含"上次分析了接口文档，发现3个风险点"，Agent Memory 又注入一条几乎相同的记录
- 工作记忆中已有用户刚说的偏好，用户画像又注入了旧偏好，LLM 可能被旧信息误导
- 上下文越长 → token 成本越高、LLM 注意力越分散

**用户故事**：
- 作为用户，我不希望 Agent 因为看到两条一样的"上次发现了3个风险点"而重复强调同一个结论。

**验收标准**：
- [ ] `MemoryContext.to_prompt_text()` 在拼接各段时，对内容做简单去重（基于前 80 字符的相似度）
- [ ] 定义上下文优先级：agent_memory（已验证）> agent_memory（未验证）> 情景记忆 > 用户画像 > 工作记忆
- [ ] 同一条信息出现在多个源中时，只保留优先级最高的版本
- [ ] 去重逻辑不影响各源的独立检索结果（仅在 `to_prompt_text()` 输出阶段去重）
- [ ] 去重开销 < 5ms（纯字符串比较，不调 LLM）

---

## 3. 非功能需求

### 3.1 性能

| 指标 | 目标 | 测量方式 |
|---|---|---|
| Agent Memory 自动检索延迟 | < 100ms | ChromaDB query 耗时 |
| scratchpad JSON 序列化 | < 5ms | 代码埋点 |
| 上下文窗口 LLM 摘要 | < 500ms | `_manage_message_window` 耗时 |
| 去重检查（canonical_key） | < 10ms | ChromaDB get 耗时 |

### 3.2 兼容性

| 要求 | 说明 |
|---|---|
| 向后兼容 | `MemoryManager` 不传 `agent_memory_store` 参数时行为不变 |
| 降级路径 | LLM 摘要失败 → 降级为旧 `"[已省略...]"` 文本 |
| 降级路径 | AgentMemoryStore 不可用（ChromaDB 宕机/超时）→ 静默跳过自动注入，不阻塞请求 |
| 降级路径 | `to_prompt_text()` 去重逻辑异常 → 降级为不去重直接拼接 |
| 环境变量 | 新增配置项有合理默认值，不配置也能正常运行 |

### 3.3 可观测性

| 要求 | 说明 |
|---|---|
| Agent Memory 注入日志 | `get_context()` 中记录命中条数（DEBUG 级别） |
| scratchpad 写入日志 | ToolContext 写入时记录键名（DEBUG 级别） |
| 窗口摘要日志 | 摘要成功/失败记录（INFO/WARNING 级别） |
| 降级告警 | AgentMemoryStore 不可用时记录 WARNING（含异常信息），连续 5 次失败升级为 ERROR |

### 3.4 配置项

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `AGENT_MEMORY_AUTO_INJECT` | `1` | 是否在 `get_context()` 中自动检索 Agent Memory；设为 `0` 关闭 |
| `AGENT_MEMORY_INJECT_TOP_K` | `3` | 自动注入时检索返回的最大条数 |
| `WINDOW_SUMMARIZE_ENABLED` | `1` | 上下文窗口截断时是否用 LLM 摘要替代直接丢弃；设为 `0` 回退旧行为 |
| `SCRATCHPAD_MAX_CHARS` | `2000` | scratchpad 注入 system prompt 的最大字符数 |
| `AGENT_MEMORY_DEFAULT_TTL_HOURS` | `72` | 新写入 Agent Memory 的默认 TTL（小时），0 表示永不过期 |
| `AGENT_MEMORY_CLEANUP_INTERVAL_MINUTES` | `60` | cleanup_expired() 定时任务间隔（分钟） |
| `SESSION_ARCHIVE_MIN_MESSAGES` | `5` | 触发会话自动归档的最小消息数 |
| `REACT_LOOP_ENABLED` | `0` | （已有，代码默认 `"0"`）设为 `1` 启用 ReAct 循环。注意：代码当前默认关闭以保持向后兼容 |

---

## 4. 优先级排序

```text
Phase A（P0 — 核心缺口）：
  R-CM01 + R-CM02 + R-CM03 + R-CM08
  → 让记忆自动流入上下文 + Agent 有结构化工作区 + 窗口不再丢信息 + 上下文不冗余
  → 这是从"手工拼 context"到"自动化上下文管理"的关键一跃

Phase B（P1 — 补齐增强）：
  R-CM04 + R-CM05 + R-CM06
  → 记忆生命周期 + SSE 路径统一（含 memory 写入补齐 + progress 顺序修正）+ Supervisor 动态重规划（含 DAG Bug 修复）
  → 让记忆体系完整、路径一致、规划闭环

Phase C（P2 — 锦上添花）：
  R-CM07
  → 会话自动归档
  → 让知识自动沉淀
```

---

## 5. 与现有需求/文档的关系

| 现有需求/文档 | 与本需求的关系 |
|---|---|
| `TOOL_USE_AND_PLANNING_REQUIREMENT.md` R-TP04（动态重规划） | 本需求 R-CM06 完成 R-TP04 的剩余部分 |
| `../plans/AGENT_MEMORY_RAG_PLAN.md` P3（生命周期管理） | 本需求 R-CM04 对应 AGENT_MEMORY_RAG_PLAN 的 P3 阶段 |
| `../plans/AGENT_MEMORY_RAG_PLAN.md` P4（监控评测） | 本次不做，保持独立后续推进 |
| `CHAT_RESPONSE_TRACE_REQUIREMENT.md`（执行轨迹可见性） | 本需求 R-CM02 scratchpad 信息可通过 ToolTrace 暴露给前端 |

---

## 6. 不做的事（明确边界）

- **不做** ADK 式的 Session/State 对象模型 —— DocFlow 保持现有 `conv_id` + Redis 的轻量方案
- **不做** Event 驱动的状态更新机制 —— scratchpad 直接字典读写，够用
- **不做** Vertex Memory Bank 集成 —— 保持 ChromaDB 自托管
- **不做** LangGraph 式的 Checkpointer 持久化 —— ReAct 循环内的消息状态不跨请求持久化
- **不做** 程序记忆（Reflection 模式）—— 本次聚焦"让已有记忆自动流动"，不扩展新记忆类型
- **不做** Agent Memory 的完整监控评测（`../plans/AGENT_MEMORY_RAG_PLAN.md` P4）—— 后续独立推进

---

## 7. 术语定义

| 术语 | 定义 |
|---|---|
| Agent Memory | 存储在 `agent_memory` ChromaDB collection 中的 Agent 协作输出和结论，由 `AgentMemoryStore` 管理 |
| Scratchpad | `Request` 对象上的临时字典，Agent 在一次请求的 ReAct 循环内读写，请求结束即销毁 |
| 上下文窗口管理 | `BaseAgent._manage_message_window()` 对 ReAct 消息历史的截断/压缩策略 |
| 记忆生命周期 | 记忆的去重（相同结论不重复存）、过期（TTL）、清理（cleanup）的完整管理 |
| SSE 端点 | `/chat/stream` 和 `/documents/chat/stream`，使用 Server-Sent Events 的流式响应端点 |
