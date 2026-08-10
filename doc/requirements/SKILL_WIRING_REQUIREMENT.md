# DocFlow Skill 运行时接入与健壮性提升 — 需求规格

日期：2026-06-19

> 文档定位：基于 2026-06-19 代码审计发现——ActiveSkillContext 数据结构已定义但完全未接入运行时，导致 R-SH02（执行期工具约束）、R-SH03（加载次数限制）、unload_skill 等已声明"已完成"的功能实际未生效。本文档定义接入所需的 6 个需求（R-WR01~R-WR06）。
> 何时阅读：在实施 SKILL_HARDENING_PLAN.md Phase 1/2 的"已完成"功能接入运行时之前阅读。
> 不负责：不重新设计 ActiveSkillContext 数据结构或 API 契约；实施方案见 `../plans/SKILL_WIRING_PLAN.md`。
> 前置依赖：`SKILL_HARDENING_REQUIREMENT.md`（R-SH01~R-SH10）中 R-SH02 的代码文件已存在（`agents/skill_context.py`），R-SH03 的限制函数已定义（`max_loaded_skills_per_session()`）。
> 关联文档：`SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md`（R-TR01~R-TR04 精修需求）。

---

## 1. 审计背景

### 1.1 审计方法

2026-06-19 对当前 Skill 运行时代码进行了**全量交叉引用审计**，排查 `ActiveSkillContext`、`_active_skill_ctx`、`_active_skill_context`、`max_loaded_skills_per_session`、`load_count` 在整个代码库中的导入、实例化、赋值和调用链路。

### 1.2 核心发现

| 发现 | 严重程度 | 影响范围 |
|---|---|---|
| `ActiveSkillContext` 仅在其 docstring 中被实例化，无任何业务代码 import | 🔴 严重 | R-SH02 全部验收标准未生效 |
| `_active_skill_ctx` 在 agent 对象上仅被 `getattr` 读取，从未被赋值 | 🔴 严重 | `[已加载]` 标记永远不会出现 |
| `_active_skill_context` 在 context dict 中仅被读取，从未被设置 | 🔴 严重 | `unload_skill` 永远返回 "No active skill to unload." |
| `max_loaded_skills_per_session()` 定义后从未被调用 | 🟡 中等 | R-SH03 加载次数限制为死代码 |
| `activate()` 方法无覆盖保护 | 🟡 中等 | 上线后可能出现隐式状态丢失 |
| 无自动 unload 机制（超时/话题切换） | 🟡 中等 | Skill 可能永久锁定工具集 |

### 1.3 当前代码口径（审计时状态，2026-06-19）

| 模块 | 文件 | 状态 |
|---|---|---|
| ActiveSkillContext 数据结构 | `agents/skill_context.py` | ✅ 已定义（含 `activate`/`clear`/`is_active`/`load_count`） |
| load_skill_handler | `agents/skill_scanner.py` | ✅ 已实现，但未创建/更新 ActiveSkillContext |
| unload_skill_handler | `api/main.py` | ✅ 已注册为 MCP 工具，但 context 中无 ActiveSkillContext |
| _build_system_prompt 中的 [已加载] | `agents/base.py` | ✅ 读取 `_active_skill_ctx` 的逻辑已写，但属性从未被设置 |
| get_function_definitions_for_agent 工具约束 | `mcp/tool_manager.py` | ❓ 代码中无 `active_skill` 参数（仅 SKILL_HARDENING_PLAN.md 中描述了预期行为） |
| max_loaded_skills_per_session | `agents/skill_scanner.py` | ✅ 函数已定义，但从未被调用 |
| ContextCompactor Skill FIFO 淘汰 | `agents/context_compactor.py` | ❌ 完全未实现 |
| 自动 unload | 全代码库 | ❌ 完全未实现 |

---

## 2. 需求列表

### R-WR01：ActiveSkillContext 接入运行时（R-SH02 上线）

**优先级**：P0（阻塞 R-SH02 全部验收标准）

**描述**：将 `ActiveSkillContext` 从孤立模块接入 Agent 生命周期——Agent 在自己的 ReAct 循环中检测 `load_skill` 成功后创建状态、检测 `unload_skill` 成功后清除状态。`_build_system_prompt` 和工具列表构建时从 `self._active_skill_ctx` 读取。

> **设计约束**：`load_skill_handler` 收到的 `context` dict 是 `tool_manager.call()` 内部副本，往其中写入 `_active_skill_context` 不会传回 Agent。因此状态管理必须在 Agent 侧（ReAct 循环中）完成，不能依赖 tool handler 传状态。

**现状态**：`ActiveSkillContext` 定义了但无任何业务代码引用。`_build_system_prompt` 中 `getattr(self, '_active_skill_ctx', None)` 因为从未被赋值而永远返回 None。

**验收标准**：

- [ ] Agent 的 ReAct 循环中，检测到 `load_skill` 工具调用成功后：用 Skill 的 `allowed_tools` 创建 `ActiveSkillContext`，挂载到 `self._active_skill_ctx`。
- [ ] Agent 的 ReAct 循环中，检测到 `unload_skill` 工具调用成功后：清除 `self._active_skill_ctx`（设为 None）。
- [ ] 覆盖保护：`load_skill` 执行前检查 `self._active_skill_ctx` 是否已有活跃 Skill，若有且名称不同则拒绝（返回错误），若同名则提示无需重复加载。
- [ ] 加载次数限制：`load_skill` 执行前从 `self._active_skill_ctx.load_count` 读取当前计数，检查是否超过 `max_loaded_skills_per_session()`，超限返回错误。
- [ ] `_tool_context_for_request()` 将当前 `self._active_skill_ctx` 注入返回的 context dict（key `_active_skill_context`），供 `get_function_definitions_for_agent` 和 `_unload_skill_handler` 读取。
- [ ] `_build_system_prompt()` 通过 `self._active_skill_ctx` 正确传递 `loaded_skills`，使 `[已加载]` 标记生效。（此读取逻辑已存在，只需保证 `self._active_skill_ctx` 被正确赋值。）
- [ ] `get_function_definitions_for_agent()` 从 `context` 参数中读取 `_active_skill_context`，有活跃 Skill 时工具集与 `skill.allowed_tools` 取交集；元工具（`load_skill`/`unload_skill`/`read_tool_result`）始终保留。
- [ ] `_active_skill_ctx` 仅作用于当前请求/会话，请求结束时清空，不跨会话泄漏。
- [ ] 若 Skill 未声明 `allowed_tools`，不施加额外工具限制。

### R-WR02：unload_skill 功能修复

**优先级**：P0（阻塞 unload_skill 工具）

**描述**：修复 unload Skill 的完整闭环——`_unload_skill_handler` 负责消息淘汰标记，Agent 的 ReAct 循环负责清除自身状态。

**现状态**：`context.get("_active_skill_context")` 永远为 None；Agent 的 `self._active_skill_ctx` 从未被赋值。

**验收标准**：

- [ ] R-WR01 接入后，`_tool_context_for_request` 将 `self._active_skill_ctx` 注入 context dict → `_unload_skill_handler` 可读取到。
- [ ] `_unload_skill_handler` 执行 `active_ctx.clear()` + `_evictable` 标记（逻辑已存在，接入后自动生效）。
- [ ] Agent 的 ReAct 循环检测到 `unload_skill` 调用成功后，将 `self._active_skill_ctx` 设为 None。
- [ ] unload 后下一轮 ReAct 迭代中，`get_function_definitions_for_agent` 恢复全量 Agent 白名单（因 `_active_skill_context` 为 None → 不施加额外限制）。

### R-WR03：Skill 覆盖保护

**优先级**：P1

**描述**：当已有活跃 Skill 时，若 LLM 直接调用 `load_skill` 加载另一个 Skill 而未先 `unload`，Agent 程序层应阻止，避免隐式状态丢失。

**现状态**：`activate()` 直接覆盖，无任何检查。

**验收标准**：

- [ ] Agent 的 ReAct 循环在执行 `load_skill` 前检查 `self._active_skill_ctx`：若已有活跃 Skill 且名称不同 → 拒绝执行并返回错误提示（"请先调用 unload_skill 卸载当前 Skill 'X'，再加载新 Skill 'Y'。"）。
- [ ] 若新 Skill 名称与当前活跃 Skill 相同 → 返回友好提示（"Skill 'X' 已在上下文中，无需重复加载。"），不抛异常。
- [ ] system prompt 执行纪律中增加声明："直接加载新 Skill 的操作会被系统拒绝。"

### R-WR04：加载次数限制从死代码激活

**优先级**：P1

**描述**：将已定义的 `max_loaded_skills_per_session()` 和 `load_count` 接入运行时，防止 LLM 循环加载 Skill。

**现状态**：限制函数和计数器已定义但从未被调用/检查。

**验收标准**：

- [ ] Agent 的 ReAct 循环在执行 `load_skill` 前从 `self._active_skill_ctx.load_count` 读取当前计数，与 `max_loaded_skills_per_session()` 比较，超限返回错误（含当前计数和上限值）。
- [ ] 每次 `load_skill` 成功后，`self._active_skill_ctx.load_count += 1`。
- [ ] `unload_skill` 不重置 `load_count`（限制为会话总次数，非并发数）。
- [ ] `MAX_LOADED_SKILLS_PER_SESSION` 默认值从 3 调整为 10（原值 3 过于严格）。

### R-WR05：自动 unload 兜底机制

**优先级**：P2

**描述**：当 LLM 忘记调用 `unload_skill` 时，提供程序层的兜底释放机制，防止 Skill 永久锁定工具集。

**现状态**：完全无自动 unload。

**验收标准**：

- [ ] 新增 `SKILL_AUTO_UNLOAD_IDLE_ROUNDS` 环境变量（默认 5）：连续 N 轮用户输入与当前 Skill 的 `trigger_keywords` 无关键词匹配时，自动 unload。
- [ ] 自动 unload 时向 system prompt 注入一条系统通知："[系统] Skill 'X' 因连续 N 轮未使用已自动卸载，工具集已恢复。"
- [ ] `SKILL_AUTO_UNLOAD_IDLE_ROUNDS = 0` 表示禁用自动 unload。
- [ ] 自动 unload 执行 `clear()` + `self._active_skill_ctx = None`（与手动 unload 的 Agent 侧行为一致；`_evictable` 标记因 `_build_system_prompt` 无法直接访问 messages 列表，留待后续 ContextCompactor 通过其他策略处理）。
- [ ] 可选增强（本次不实施）：基于 embedding 相似度的话题切换检测。

### R-WR06：ContextCompactor Skill 内容优先级标记

**优先级**：P2

**描述**：在上下文压缩时，已 unload 或低优先级的 Skill 内容应优先被淘汰，避免挤占业务数据空间。

**现状态**：ContextCompactor 无 Skill 内容感知。

**验收标准**：

- [ ] `load_skill` 的 tool result 消息在写入时标记 `_skill_content = True`。
- [ ] `tool_result_budget()` 在处理超预算的 tool result 时，优先持久化 `_skill_content` 标记的消息。
- [ ] 持久化后的 Skill 内容引用附带 Skill name 和加载时间戳，便于 LLM 判断是否需要重新读取。
- [ ] 该行为通过 `CONTEXT_COMPACT_SKILL_PRIORITY_ENABLED` 环境变量控制（默认开启）。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 解决的问题 |
|---|---|---|---|
| R-WR01 | ActiveSkillContext 接入运行时 | P0 | 工具白名单约束、[已加载] 标记完全不生效 |
| R-WR02 | unload_skill 功能修复 | P0 | unload 永远返回 "No active skill" |
| R-WR03 | Skill 覆盖保护 | P1 | 隐式状态丢失风险 |
| R-WR04 | 加载次数限制激活 | P1 | 死代码，无限循环加载无防护 |
| R-WR05 | 自动 unload 兜底 | P2 | Skill 永久锁定工具集风险 |
| R-WR06 | ContextCompactor Skill 优先级 | P2 | Skill 内容挤占业务数据空间 |

---

## 4. 与其他需求的关系

| 关联需求 | 关系 |
|---|---|
| R-SH02 执行期工具动态约束 | R-WR01 是 R-SH02 的运行时接入层，R-WR02 修复其 unload 链路 |
| R-SH03 上下文预算管理 | R-WR04 激活其加载次数限制，R-WR06 补充其 Skill FIFO 淘汰 |
| R-SH04 执行步骤结构化 | R-WR03 的覆盖保护与 R-SH04 的执行纪律互补 |
| R-TR03 语境感知过滤 | R-WR01 上线后，R-TR03 的 [已加载] 标记才实际生效 |

---

## 5. 非目标

- 不改变 ActiveSkillContext 的数据结构定义（`agents/skill_context.py` 保持不变）。
- 不改变 load_skill / unload_skill 的 MCP 工具 schema 和 API 契约。
- 不引入新的数据库表或持久化存储。
- 不引入 embedding 语义匹配替代关键词匹配。
- 不修改 `create_skill` 的行为。
