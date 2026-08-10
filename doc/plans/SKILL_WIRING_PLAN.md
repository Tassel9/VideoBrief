# DocFlow Skill 运行时接入与健壮性提升 — 实施方案

日期：2026-06-19

> 文档定位：把 `../requirements/SKILL_WIRING_REQUIREMENT.md` 中 R-WR01~R-WR06 落到当前仓库的具体改动。
> 关键原则：本次为已有代码的**接入补丁**——不改 ActiveSkillContext 数据结构、不改 MCP 工具 API 契约、不改数据库 schema。所有改动聚焦于"把已写好的代码接上线"。
> 前置依赖：R-SH02（ActiveSkillContext 数据结构）✅ 代码已存在、R-SH03（max_loaded_skills_per_session）✅ 函数已定义、R-TR01~R-TR04（触发精修）✅ 已上线。
> 关联文档：`../requirements/SKILL_WIRING_REQUIREMENT.md`（需求规格）、`SKILL_HARDENING_PLAN.md`（Phase 0~5 主计划）。

---

## 1. 架构决策：状态管理归属

### 1.1 关键约束

`load_skill_handler` 和 `_unload_skill_handler` 是 MCP 工具 handler。它们收到的 `context` dict 来自 `tool_manager.call()` 内部构造的 `merged_context`——这是**每次工具调用的独立副本**。handler 中 `context["_active_skill_context"] = ...` **不会传回 Agent**。

### 1.2 正确归属

| 操作 | 执行者 | 存储位置 |
|---|---|---|
| Skill 激活 | Agent ReAct 循环，在 `load_skill` 成功后 | `self._active_skill_ctx` |
| Skill 卸载 | Agent ReAct 循环，在 `unload_skill` 成功后 | `self._active_skill_ctx = None` |
| 工具列表约束 | `get_function_definitions_for_agent` | 通过 `context` 参数传入 |
| 消息淘汰标记 | `_unload_skill_handler`（无需改） | messages 列表 |
| System prompt [已加载] | `_build_system_prompt`（无需改） | 读取 `self._active_skill_ctx` |

### 1.3 状态传递路径

```text
Agent ReAct 循环
  │
  ├─ load_skill 成功 → self._active_skill_ctx = ActiveSkillContext(...)
  ├─ unload_skill 成功 → self._active_skill_ctx = None
  │
  ├─ _tool_context_for_request() → context["_active_skill_context"] = self._active_skill_ctx
  │     │
  │     ├─→ get_function_definitions_for_agent(context=...) → 读取 → 取交集
  │     └─→ _unload_skill_handler(context=...) → 读取 → clear/evict
  │
  └─ _build_system_prompt() → getattr(self, '_active_skill_ctx', None) → loaded_skills
```

---

## 2. 实施总览

```text
Phase A（P0 紧急）: ActiveSkillContext 接入 + unload 修复（R-WR01 + R-WR02）
  ├─ A.1 ReAct 循环：load_skill 成功后设置 self._active_skill_ctx
  ├─ A.2 ReAct 循环：unload_skill 成功后清除 self._active_skill_ctx
  ├─ A.3 _tool_context_for_request：注入 _active_skill_context
  ├─ A.4 get_function_definitions_for_agent：从 context 读取并取交集
  └─ A.5 _unload_skill_handler：无需改动（A.3 注入后自动生效）

Phase B（P1）: 覆盖保护 + 次数限制（R-WR03 + R-WR04）
  ├─ B.1 ReAct 循环：load_skill 前检查覆盖保护
  ├─ B.2 ReAct 循环：load_skill 前检查 load_count 上限
  ├─ B.3 system prompt 执行纪律更新
  └─ B.4 MAX_LOADED_SKILLS_PER_SESSION 默认值 3 → 10

Phase C（P2）: 自动 unload + Compactor 优先级（R-WR05 + R-WR06）
  ├─ C.1 新增 SKILL_AUTO_UNLOAD_IDLE_ROUNDS 环境变量
  ├─ C.2 _build_system_prompt 中实现空闲轮次计数 + 自动 unload
  └─ C.3 tool_result_budget 优先持久化 Skill 内容
```

---

## 3. 文件改动清单

| 文件 | 改动 | Phase |
|---|---|---|
| `agents/base.py` | ReAct 循环：load_skill 后激活 ctx、unload 后清除 ctx、覆盖保护、load_count 检查；`_tool_context_for_request`：注入 `_active_skill_context`；`_build_system_prompt`：自动 unload + 执行纪律更新 | A, B, C |
| `mcp/tool_manager.py` | `get_function_definitions_for_agent`：从 context 读取 `_active_skill_context` 并取交集 | A |
| `agents/skill_scanner.py` | `max_loaded_skills_per_session` 默认值 3 → 10 | B |
| `agents/context_compactor.py` | `tool_result_budget`：`_skill_content` 消息优先持久化 | C |
| `doc/requirements/SKILL_WIRING_REQUIREMENT.md` | **新建** | — |
| `doc/plans/SKILL_WIRING_PLAN.md` | **新建（本文档）** | — |
| `doc/plans/SKILL_HARDENING_PLAN.md` | 更新 §2.1 状态表 | — |

**明确不改的文件**：
- `agents/skill_context.py` — 数据结构保持不变
- `agents/skill_scanner.py` — `load_skill_handler` / `match_by_keywords` 等逻辑不变
- `api/main.py` — `_unload_skill_handler` 逻辑不变（A.3 注入后自动生效）

---

## 4. Phase A：ActiveSkillContext 接入 + unload 修复（R-WR01 + R-WR02）🔴 P0

### A.1 ReAct 循环：load_skill 成功后设置 `self._active_skill_ctx`

**文件**：`agents/base.py`，`_handle_react()` 方法中 skill loading barrier 段（约 line 1146-1221）

在 `load_skill` 工具调用成功后（`result = await self._tool_manager.call(...)` 之后，`continue` 之前），新增：

```python
# 在 load_skill 的 tool_manager.call() 返回后（约 line 1195）
result = await self._tool_manager.call(
    tc["name"], tc["arguments"], context=tool_context, request=req,
)
# ── R-WR01: load_skill 成功后激活 Skill 上下文 ──
if result.success and tc["name"] == "load_skill":
    skill_name = tc["arguments"].get("name", "")
    from agents.skill_scanner import get_skill
    from agents.skill_context import ActiveSkillContext
    skill_entry = get_skill(skill_name)
    if skill_entry is not None:
        ctx = ActiveSkillContext()
        old_ctx = getattr(self, '_active_skill_ctx', None)
        ctx.load_count = (old_ctx.load_count if old_ctx else 0) + 1
        ctx.activate(skill_name, set(skill_entry.allowed_tools))
        self._active_skill_ctx = ctx
```

**要点**：仅在 `result.success` 时激活；`load_count` 从旧 ctx 继承。

### A.2 ReAct 循环：unload_skill 成功后清除 `self._active_skill_ctx`

**文件**：`agents/base.py`，正常工具执行段（约 line 1257-1430）

在每个工具调用成功后新增：

```python
# 在 tool result 处理后、messages.append 前
if tc["name"] == "unload_skill" and getattr(result, 'success', False):
    self._active_skill_ctx = None
```

并行执行路径（batch）同样需要此检测。

### A.3 `_tool_context_for_request`：注入 `_active_skill_context`

**文件**：`agents/base.py`，`_tool_context_for_request()` 方法（约 line 360-381），在 `return context` 前：

```python
# R-WR01: 注入活跃 Skill 上下文
active_skill = getattr(self, '_active_skill_ctx', None)
if active_skill is not None:
    context["_active_skill_context"] = active_skill
    context["_active_skill_name"] = active_skill.skill_name
```

### A.4 `get_function_definitions_for_agent`：读取并取交集

**文件**：`mcp/tool_manager.py`，`get_function_definitions_for_agent()`（约 line 483-515），在 `allowed = self._AGENT_TOOL_WHITELIST.get(...)` 之后：

```python
allowed = self._AGENT_TOOL_WHITELIST.get(agent_type, set())
# ── R-WR01: 活跃 Skill 工具约束 ──
active_skill = (context or {}).get("_active_skill_context")
if active_skill is not None and hasattr(active_skill, 'is_active'):
    if active_skill.is_active and active_skill.allowed_tools:
        allowed = allowed & active_skill.allowed_tools
    allowed |= {"load_skill", "unload_skill", "read_tool_result"}
```

**要点**：不改变函数签名（`context` 参数已存在）；`hasattr` 防 ImportError。

### A.5 `_unload_skill_handler`：无需改动

**文件**：`api/main.py`

A.3 注入后，`context.get("_active_skill_context")` 非 None → 现有逻辑自动生效。Agent 侧由 A.2 完成 `self._active_skill_ctx = None`。

---

## 5. Phase B：覆盖保护 + 次数限制（R-WR03 + R-WR04）🟡 P1

### B.1 ReAct 循环：load_skill 前检查覆盖保护

**文件**：`agents/base.py`，skill loading barrier 段（在 A.1 的 `tool_manager.call()` **之前**）

```python
for tc in skill_tool_calls:
    # ── R-WR03: 覆盖保护 ──
    if tc["name"] == "load_skill":
        skill_name = tc["arguments"].get("name", "")
        active = getattr(self, '_active_skill_ctx', None)
        if active and active.is_active:
            if active.skill_name == skill_name:
                observation = f"Skill '{skill_name}' 已在当前会话中加载，无需重复加载。"
                continue  # 同名：跳过
            else:
                observation = (
                    f"当前已有活跃 Skill '{active.skill_name}'。"
                    f"请先调用 unload_skill 卸载它，再加载新 Skill '{skill_name}'。"
                )
                continue  # 不同名：阻断

    # 原有 load_skill 执行逻辑（tool_manager.call 等）
    ...
```

### B.2 ReAct 循环：load_skill 前检查 load_count 上限

**文件**：`agents/base.py`，同 B.1 位置，覆盖检查之后

```python
    # ── R-WR04: 加载次数限制 ──
    if tc["name"] == "load_skill":
        from agents.skill_scanner import max_loaded_skills_per_session
        max_loads = max_loaded_skills_per_session()
        active = getattr(self, '_active_skill_ctx', None)
        old_count = active.load_count if active else 0
        if old_count >= max_loads:
            observation = (
                f"已达到 Skill 加载次数上限 ({max_loads} 次)。"
                f"当前已加载 {old_count} 次，请先调用 unload_skill 后再试。"
            )
            continue

    # 原有 load_skill 执行逻辑（tool_manager.call 等）
    ...
```

**要点**：覆盖保护（B.1）和次数限制（B.2）都放在 `tool_manager.call` **之前**；阻断时构造 observation 走 `continue` 跳过执行而非抛异常。

### B.3 system prompt 执行纪律更新

### B.3 system prompt 执行纪律更新

**文件**：`agents/base.py`，`_build_system_prompt()` 中的 Skill 执行纪律部分

**当前文本**：

```text
## Skill 执行纪律
- 加载 Skill 后，严格按照 Skill 指引的步骤顺序执行。
- 完成当前步骤并确认结果后，才能进入下一步。
- 执行一个 Skill 期间，禁止加载另一个 Skill（除非先调用 unload_skill）。
- 完成 Skill 任务后，调用 unload_skill 恢复完整的工具可用性。
```

**改为**：

```text
## Skill 执行纪律
- 加载 Skill 后，严格按照 Skill 指引的步骤顺序执行。
- 完成当前步骤并确认结果后，才能进入下一步。
- 执行一个 Skill 期间，禁止加载另一个 Skill——必须先调用 unload_skill。直接加载新 Skill 的操作会被系统拒绝。
- 完成 Skill 任务后，调用 unload_skill 恢复完整的工具可用性。
```

### B.4 MAX_LOADED_SKILLS_PER_SESSION 默认值调整

**文件**：`agents/skill_scanner.py`

```python
def max_loaded_skills_per_session() -> int:
    return int(os.getenv("MAX_LOADED_SKILLS_PER_SESSION", "10"))  # R-WR04: 3 → 10
```

**理由**：
- 原值 3 在正常三步骤工作流（总结→校对→翻译）中可能触发上限。
- 限制的目的是防死循环，不是限制正常使用。10 次足以覆盖绝大多数合法场景，同时仍能拦截异常循环。

---

## 6. Phase C：自动 unload + Compactor 优先级（R-WR05 + R-WR06）🟢 P2

### C.1 自动 unload 空闲轮次计数

**文件**：`agents/base.py`，`_build_system_prompt()` 中

**新增逻辑**（在 Skill catalog 注入之后）：

```python
# R-WR05: 自动 unload 空闲轮次检测
import os as _os
_idle_max = int(_os.getenv("SKILL_AUTO_UNLOAD_IDLE_ROUNDS", "5"))
if _idle_max > 0 and active_ctx and active_ctx.is_active:
    idle_key = f"_skill_idle_{active_ctx.skill_name}"
    idle_count = getattr(self, idle_key, 0)

    # 检查当前用户输入是否命中活跃 Skill 的 trigger_keywords
    user_input = getattr(self, '_last_user_input', '') or ''
    user_lower = user_input.lower()
    try:
        from agents.skill_scanner import SKILL_REGISTRY
        skill_entry = SKILL_REGISTRY.get(active_ctx.skill_name)
        keyword_hit = any(
            kw.lower() in user_lower
            for kw in (skill_entry.trigger_keywords if skill_entry else [])
        ) if skill_entry else False
    except Exception:
        keyword_hit = False

    if keyword_hit:
        setattr(self, idle_key, 0)  # 命中 → 重置计数
    else:
        idle_count += 1
        setattr(self, idle_key, idle_count)
        if idle_count >= _idle_max:
            skill_name = active_ctx.skill_name  # 保存名称（clear 后丢失）
            active_ctx.clear()
            self._active_skill_ctx = None
            # 注入系统通知
            base += (
                f"\n\n> [系统] Skill '{skill_name}' "
                f"因连续 {_idle_max} 轮未使用已自动卸载，工具集已恢复。"
            )
```

**要点**：
- 通过动态属性 `_skill_idle_{skill_name}` 存储计数，不污染类定义。
- 每轮用户输入检查是否命中当前 Skill 的 `trigger_keywords`，命中则重置计数，不命中则 +1。
- 达到上限后自动执行 `clear()` + `self._active_skill_ctx = None`，并向 system prompt 注入通知。
- `_evictable` 标记不适用于自动 unload（`_build_system_prompt` 无法直接访问 messages 列表）；卸载后的 Skill 内容由 ContextCompactor R-WR06 的优先级策略间接处理。
- `SKILL_AUTO_UNLOAD_IDLE_ROUNDS = 0` 禁用此功能。

### C.2 tool_result_budget 优先持久化 Skill 内容

**文件**：`agents/context_compactor.py`，`tool_result_budget()` 方法

**改动**：在现有的按字节数降序排序前，增加 `_skill_content` 标记的优先排序。

```python
# R-WR06: Skill 内容优先淘汰
tool_messages = [
    (idx, str(msg.get("content") or ""))
    for idx, msg in enumerate(messages)
    if msg.get("role") == "tool" and "<persisted-output" not in str(msg.get("content") or "")
]
# _skill_content 标记的消息排在最前面（优先持久化）
tool_messages.sort(
    key=lambda item: (
        0 if messages[item[0]].get("_skill_content") else 1,  # Skill 内容优先
        len(item[1].encode("utf-8")),                          # 其次按大小降序
    ),
    reverse=False,  # False: 0 (Skill) 排前，1 (业务数据) 排后
)
```

**配套**：在 A.1（ReAct 循环中 load_skill 成功后）为对应的 tool result 消息标记 `_skill_content`：

```python
# 在 A.1 中 messages.append({"role": "tool", ...}) 之后
if tc["name"] == "load_skill":
    messages[-1]["_skill_content"] = True
```

---

## 7. 状态表更新（SKILL_HARDENING_PLAN.md §2.1）

| 编号 | 需求 | 旧状态 | 新状态 | 变更原因 |
|---|---|---|---|---|
| R-SH02 | 执行期工具动态约束 | 已完成 | **部分完成** | 代码文件存在但未接入运行时（本次 R-WR01 修补） |
| R-SH03 | 上下文预算管理 | 部分完成 | **部分完成** | load_count 限制未生效（本次 R-WR04 修补）；FIFO 淘汰未实现（本次 R-WR06 修补） |

---

## 8. 上线控制

### 7.1 回退路径

所有改动均为现有函数的小幅扩展 + 新增环境变量。回退方式：
- `git revert` 单次 commit 即可。
- 不涉及数据库 schema。
- 若 `SKILL_AUTO_UNLOAD_IDLE_ROUNDS = 0`（默认 5 但可设 0），自动 unload 功能禁用，退回纯手动 unload。

### 7.2 测试门禁

```bash
# 编译检查
python -m compileall agents mcp api

# 现有测试回归（不得引入 regression）
python -m pytest tests/test_skill_loading.py tests/test_skill_scanner.py tests/test_function_calling.py tests/test_tool_concurrency.py tests/test_react_loop.py tests/test_context_compactor.py -q
```

新增测试：
- `test_active_skill_ctx_set_after_load_skill`：ReAct 循环中 load_skill 成功后 `_active_skill_ctx` 非 None。
- `test_active_skill_ctx_cleared_after_unload`：unload_skill 成功后 `_active_skill_ctx` 为 None。
- `test_load_skill_blocked_when_skill_active`：已有活跃 Skill 时 load 不同 Skill 被阻断。
- `test_load_skill_noop_when_same_skill_active`：同名 Skill 重复加载返回友好提示。
- `test_load_skill_blocked_when_count_exceeded`：超过 MAX 次数后 load 被阻断。
- `test_tools_restricted_when_skill_active`：活跃 Skill 时 `get_function_definitions_for_agent` 返回受限工具列表。
- `test_tools_restored_after_unload`：unload 后工具列表恢复全量。
- `test_auto_unload_after_idle_rounds`：空闲轮次后自动 unload。
- `test_skill_content_prioritized_in_compaction`：Skill 内容优先持久化。

### 7.3 环境变量

| 变量 | 默认值 | Phase | 说明 |
|---|---|---|---|
| `MAX_LOADED_SKILLS_PER_SESSION` | 10（原 3） | B | 会话 Skill 加载次数上限 |
| `SKILL_AUTO_UNLOAD_IDLE_ROUNDS` | 5 | C | 空闲轮次后自动 unload，0 禁用 |
| `CONTEXT_COMPACT_SKILL_PRIORITY_ENABLED` | 1 | C | Skill 内容压缩优先级开关 |

---

## 9. 依赖关系

```text
Phase A（P0）
  ├─ A.3 _tool_context_for_request 注入  ← 无依赖
  ├─ A.1 ReAct: load_skill 后激活 ctx   ← 无依赖
  ├─ A.2 ReAct: unload_skill 后清除 ctx ← 无依赖
  ├─ A.4 get_function_defs 取交集       ← 依赖 A.3
  └─ A.5 unload_skill_handler 自动生效  ← 依赖 A.3

Phase B（P1）
  ├─ B.1 覆盖保护                       ← 依赖 A.1（需 _active_skill_ctx 存在）
  ├─ B.2 次数限制                       ← 依赖 A.1
  ├─ B.3 prompt 纪律更新                ← 独立
  └─ B.4 MAX 默认值调整                 ← 独立

Phase C（P2）
  ├─ C.1 自动 unload                    ← 依赖 A.1
  └─ C.2 Compactor 优先级               ← 依赖 A.1
```

**建议上线顺序**：A.3 → A.1+A.2+A.4+A.5 → B → C。A.3 可最先上线（仅注入数据，不改变行为）。
