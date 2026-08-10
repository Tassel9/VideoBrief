# DocFlow 工具调用链路简化 — 需求规格

日期：2026-06-27

> 文档定位：对 DocFlow 工具调用链路中过度设计、历史遗留和冗余模块的简化需求定义。
> 何时阅读：了解"哪些地方做得太复杂了"以及"简化到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/TOOL_PIPELINE_SIMPLIFICATION_PLAN.md`。
> 前置背景：Phase 1（R-TP01/02/03）已将 Function Calling + ReAct 循环落地为主路径，但旧的 keyword planner、prefetch executor 和降级路径未清理。

---

## 1. 需求背景

### 1.1 当前架构诊断

经 2026-06-27 代码审查，工具调用链路存在以下过度设计：

| 问题 | 具体表现 | 严重度 |
|---|---|---|
| **三条执行路径并存** | FC 主路径 + Keyword Planner 降级 + Direct LLM 终极降级，实际 90%+ 流量只走第一条 | 高 |
| **两套关键词规则独立维护** | `ReActToolPlanner` 的 `SUMMARY_KEYWORDS` 等集合与 `ToolRouter._KW_MAP` 是两套互不知晓的规则 | 中 |
| **prefetch 路径未清理** | `api/main.py` 中 `_run_react_tools()` 仍在多处调用。虽然 `REACT_LOOP_ENABLED=1` 默认走 ReAct 主路径，但旧代码未删除，且 `REACT_LOOP_ENABLED=0` 时仍会执行旧路径 | 高 |
| **抽象层次过多** | 从用户请求到工具执行经过 10+ 层调用：`_handle_react_with_fallback → _handle_react → ToolRouter → _call_llm_with_tools → before_tool_call hook → MCPToolManager.call → is_tool_allowed → breaker.allow → validate_params → handler`（注：`ReActToolExecutor` 仅存在于旧降级路径，主路径不经过） | 中 |
| **MCP 动态工具层未使用** | `connect_mcp`/`disconnect_mcp` meta tools 及其 proxy 机制增加了 `tool_manager.py` 约 40% 的代码量，但大部分部署场景不需要 | 低 |
| **执行前检查三套机制重叠** | `hooks.py`（before_tool_call）、`guardrails.py`（tripwire）、`permission.py`（三道闸门）都在做"执行前拦截"，职责边界模糊 | 低 |

### 1.2 当前调用链路全景

```text
用户消息
  └─ api/main.py: document_chat()
       ├─ if REACT_LOOP_ENABLED:         ← 主路径（默认启用）
       │    └─ orchestrator.run()
       │         └─ agent.handle()
       │              └─ _handle_react_with_fallback()
       │                   ├─ Level 1: _handle_react()        ← FC + ReAct 循环 ✅
       │                   ├─ Level 2: _handle_react_with_planner()  ← 关键词降级 ❌ 冗余
       │                   └─ Level 3: _handle_direct()       ← 无工具降级
       │
       └─ else:                           ← 旧路径（REACT_LOOP_ENABLED=0）
            └─ _run_react_tools()         ← 关键词预取 ❌ 应移除
                 ├─ doc_search 强制预取
                 └─ ReActToolPlanner.plan() + ReActToolExecutor.execute()
            └─ orchestrator.run()         ← 收到静态 context → LLM 回答
```

---

## 2. 需求列表

### R-SP01：移除 Keyword Planner 降级路径

**优先级**：P0（必须）

**描述**：砍掉 `_handle_react_with_planner()` 及其依赖的 `ReActToolPlanner` 关键词匹配降级。FC 主路径已稳定运行，保留关键词 fallback 的维护成本超过收益。

**当前痛点**：
- `ReActToolPlanner` 的 `SUMMARY_KEYWORDS`、`DOCUMENT_KEYWORDS` 等硬编码集合与 `ToolRouter._KW_MAP` 各自维护
- `_handle_react_with_planner()` 中再次创建一个 `ReActToolExecutor` 实例，调用 `MCPToolManager.call()`，逻辑与 `_handle_react()` 重复
- 三层降级（FC → Keyword → Direct）退化为二层（FC → Direct），模型不支持 FC 时直接走 Direct LLM

**验收标准**：
- [ ] 删除 `agents/react_planner.py` 中的 `ReActToolPlanner` 类
- [ ] `ToolDecision` / `ToolDecisionReason` 暂时保留（仍被 `ReActToolExecutor` 引用），待 R-SP02 一并移除
- [ ] 从 `_handle_react_with_fallback()` 中移除 `_handle_react_with_planner()` 调用分支
- [ ] `FunctionCallingNotSupportedError` 异常直接触发 `_handle_direct()` 降级
- [ ] 现有全部测试通过（含 `test_react_planner.py` 中不再适用的用例调整）

---

### R-SP02：移除 API 层 prefetch 路径，统一走 ReAct 循环

**优先级**：P0（必须）

**描述**：移除 `api/main.py` 中的 `_run_react_tools()` 函数和 `REACT_LOOP_ENABLED` 特性开关，所有请求统一走 Agent 内部 ReAct 循环。

**当前痛点**：
- `api/main.py` 中 4 处调用 `_run_react_tools()`（行 2278、2471、3356、4113），各自维护参数传递
- `_react_loop_enabled` 全局变量在 12 处被检查，增加分支复杂度
- 旧路径下的 doc_search 强制预取与 Agent 内部 FC 检索逻辑重复

**验收标准**：
- [ ] 删除 `api/main.py` 中的 `_run_react_tools()` 函数
- [ ] 删除 `/react/plan` 和 `/react/execute` API 端点（依赖旧 planner + executor）
- [ ] 删除 `_react_loop_enabled` 全局变量及相关条件分支（12 处）
- [ ] 删除 `_react_planner` / `_react_executor` 全局变量
- [ ] 删除 `_available_tool_names_for_request()` 辅助函数（仅旧路径使用）
- [ ] 删除整个 `agents/react_planner.py` 文件（`ReActToolPlanner` + `ToolDecision` + `ToolDecisionReason` 均无消费者）
- [ ] `document_chat()` 及其变体统一走 `orchestrator.run()` → ReAct 循环
- [ ] 现有全部测试通过

---

### R-SP03：移除未使用的 MCP 动态工具层（条件执行）

**优先级**：P2（建议，可暂缓）

**描述**：评估 `connect_mcp` / `disconnect_mcp` / `list_mcp_servers` 等 MCP meta tools 的实际使用率。若未使用，移除相关代码以简化 `tool_manager.py`。

**验收标准**：
- [ ] 统计 `MCP_ENABLED` 环境变量在生产环境的设置比例
- [ ] 若使用率 < 5%，移除 `register_mcp_meta_tools()` 及相关 proxy/connection 代码
- [ ] 移除不使用的 MCP 相关环境变量（`MCP_ALLOW_ADHOC_COMMANDS` 等）

---

### R-SP04：精简 ToolRouter，去除与 Planner 的关键词重复

**优先级**：P1（应该）

**描述**：R-SP01 移除 `ReActToolPlanner` 后，`ToolRouter` 中的 `_KW_MAP` 和 `_INTENT_TOOLS` 是唯一的关键词路由规则。审视其实际命中率和误判率，决定保留、简化或替换。

**验收标准**：
- [ ] 统计 `ToolRouter.filter_candidates()` 的命中率（预过滤减少了多少候选工具）
- [ ] 若当前工具数量 < 15 个，评估是否可以直接全量注入（简化掉 ToolRouter）
- [ ] 若保留，清理与旧 Planner 重复的关键词定义

---

### R-SP05：统一执行前检查为单一 Pipeline

**优先级**：P2（建议，可暂缓）

**描述**：当前 `hooks.py`（before_tool_call）、`guardrails.py`（tripwire 护栏）、`permission.py`（三道闸门权限）三套机制都在工具执行前做拦截，职责边界模糊。统一为一个顺序 Pipeline。

**验收标准**：
- [ ] 定义统一的 `PreExecutionCheck` 接口（输入：tool_name + params + context，输出：allowed + reason）
- [ ] 按顺序执行：Guardrails（安全）→ Permission（权限）→ Hooks（业务扩展）
- [ ] 任一环节拒绝即短路返回

---

## 3. 优先级与依赖

```mermaid
graph TD
    SP01[R-SP01: 移除 Keyword Planner] --> SP02[R-SP02: 移除 API prefetch 路径]
    SP01 --> SP04[R-SP04: 精简 ToolRouter]
    SP02 --> SP04
    SP01 --> SP05[R-SP05: 统一执行前 Pipeline]
    SP03[R-SP03: 移除 MCP 动态层]
```

| 需求 | 优先级 | 依赖 | 预计工作量 |
|---|---|---|---|
| R-SP01 | P0 | 无 | 0.5d |
| R-SP02 | P0 | R-SP01 | 1d |
| R-SP04 | P1 | R-SP01, R-SP02 | 0.5d |
| R-SP03 | P2 | 无（独立评估） | 评估 0.5d + 实施 1d |
| R-SP05 | P2 | R-SP01 | 2d |

---

## 4. 成功度量

| 指标 | 当前值 | 目标值 |
|---|---|---|
| 工具调用路径数 | 3 条（FC / Keyword / Direct） | 2 条（FC / Direct） |
| `_run_react_tools()` 调用点 | 4 处 | 0 处 |
| `_react_loop_enabled` 检查点 | 12 处 | 0 处 |
| 关键词规则集合 | 2 套（Planner + Router） | 0~1 套 |
| `MCPToolManager.call()` 前置检查步骤 | 6 步（allowed + web_search + approval + cache + breaker + validate） | 不变（每步职责独立，非冗余） |
| `api/main.py` 中工具调用相关全局变量 | 3 个（`_react_loop_enabled`, `_react_planner`, `_react_executor`） | 0 个 |
| `api/main.py` 中工具调用相关代码行数 | ~400 行（估算） | ~150 行 |
