# DocFlow 工具调用链路简化 — 实施方案

日期：2026-06-27

> 文档定位：工具调用链路简化的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TOOL_PIPELINE_SIMPLIFICATION_REQUIREMENT.md`。
> 前置依赖：Phase 1（R-TP01/02/03）Function Calling + ReAct 循环已落地且默认启用。

---

## 1. 实施总览

```text
Phase 1（P0，0.5d）: R-SP01 — 移除 Keyword Planner 降级路径
  ├─ 1.1 删除 ReActToolPlanner 类（保留 ToolDecision/ToolDecisionReason）
  ├─ 1.2 删除 _handle_react_with_planner() 方法
  ├─ 1.3 简化 _handle_react_with_fallback() 为二层降级
  └─ 1.4 更新/删除相关测试

Phase 2（P0，1d）: R-SP02 — 移除 API 层 prefetch 路径
  ├─ 2.1 删除 _run_react_tools() 函数
  ├─ 2.2 删除 _react_loop_enabled 全局变量及所有条件分支
  ├─ 2.3 删除 _react_planner / _react_executor 全局变量
  ├─ 2.4 清理 ReActToolExecutor 在 api/main.py 中的引用
  └─ 2.5 更新相关测试

Phase 3（P1，0.5d）: R-SP04 — 精简 ToolRouter
  ├─ 3.1 统计 ToolRouter 命中率数据
  ├─ 3.2 根据工具数量决定保留/移除
  └─ 3.3 清理与旧 Planner 重复的关键词

Phase 4（P2）: R-SP03 + R-SP05 — MCP 清理 + 执行前 Pipeline 统一
  ├─ 4.1 评估 MCP 动态工具使用率 → 决定移除/保留
  └─ 4.2 统一 hooks + guardrails + permission 为顺序 Pipeline
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

## 2.1 当前状态（2026-06-27 实施后）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P0) | R-SP01 | 移除 Keyword Planner 降级路径 | 🟢 已完成 |
| Phase 2 (P0) | R-SP02 | 移除 API 层 prefetch 路径 | 🟢 已完成 |
| Phase 3 (P1) | R-SP04 | 精简 ToolRouter | 🔴 未开始 |
| Phase 4 (P2) | R-SP03 | 移除 MCP 动态工具层（条件） | 🔴 未开始 |
| Phase 4 (P2) | R-SP05 | 统一执行前检查 Pipeline | 🔴 未开始 |

---

## 3. Phase 1（P0）：R-SP01 — 移除 Keyword Planner 降级路径

### 3.1 架构变更

**当前架构**（`BaseAgent._handle_react_with_fallback()`）：

```text
Level 1: _handle_react()                ← FC + ReAct 循环
  ↓ FunctionCallingNotSupportedError
Level 2: _handle_react_with_planner()   ← ReActToolPlanner 关键词匹配 ❌ 移除
  ↓ Exception
Level 3: _handle_direct()               ← 无工具直接 LLM
```

**目标架构**：

```text
Level 1: _handle_react()                ← FC + ReAct 循环
  ↓ FunctionCallingNotSupportedError / Exception
Level 2: _handle_direct()               ← 无工具直接 LLM
```

### 3.2 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/react_planner.py` | ✂️ 删除 `ReActToolPlanner` 类 | `ToolDecision`、`ToolDecisionReason` 暂留（Ph2 随 executor 一并移除） |
| `agents/base.py` | ✂️ 删除 `_handle_react_with_planner()` 方法（~70 行） | |
| `agents/base.py` | 🔧 修改 `_handle_react_with_fallback()` | 移除 `FunctionCallingNotSupportedError` → planner 分支，统一 catch 后走 `_handle_direct()` |
| `tests/test_react_planner.py` | 🔧 调整 | 删除 `ReActToolPlanner` 相关测试，保留 `ToolDecision`/`ToolDecisionReason` 测试 |
| `tests/test_web_search.py` | 🔧 调整 | 移除 `ReActToolPlanner` import 和相关断言 |

### 3.3 关键代码变更

**`_handle_react_with_fallback()` 变更前**：
```python
try:
    return await self._handle_react(req, ...)
except FunctionCallingNotSupportedError:
    logger.warning("Function calling 不可用，降级到规则 planner")
    return await self._handle_react_with_planner(req)
except Exception as ex:
    # ContextLengthExceededError 特殊处理
    # 其他异常降级到 _handle_direct()
```

**变更后**：
```python
try:
    return await self._handle_react(req, ...)
except FunctionCallingNotSupportedError:
    logger.warning("Function calling 不可用，降级到直接 LLM")
    return await self._handle_direct(req)
except Exception as ex:
    # ContextLengthExceededError 特殊处理 → 返回错误
    # 其他异常降级到 _handle_direct()
```

### 3.4 验证方式

```powershell
# 删除 planner 后的回归测试
python -m pytest tests/test_react_planner.py -v
python -m pytest tests/test_web_search.py -v
python -m pytest tests/ -v -k "react"  # 全部 ReAct 相关测试
python -m pytest tests/                 # 全量回归
```

---

## 4. Phase 2（P0）：R-SP02 — 移除 API 层 prefetch 路径

### 4.1 架构变更

**当前架构**（`api/main.py`）：

```text
document_chat()
  ├─ if _react_loop_enabled:
  │    └─ orchestrator.run() → Agent 内部 ReAct 循环
  │
  └─ else:
       └─ _run_react_tools()            ← 关键词预取 ❌ 移除
            ├─ doc_search 强制预取
            └─ _react_planner.plan() + _react_executor.execute()
       └─ orchestrator.run()            ← 静态 context → LLM
```

**目标架构**：

```text
document_chat()
  └─ orchestrator.run() → Agent 内部 ReAct 循环
```

### 4.2 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `api/main.py` | ✂️ 删除 `_run_react_tools()` 函数（~120 行） | 行 4670-4784 |
| `api/main.py` | ✂️ 删除 `_react_loop_enabled` 全局变量 | 行 87 |
| `api/main.py` | ✂️ 删除 `_react_planner` 全局变量 | 行 ~84 |
| `api/main.py` | ✂️ 删除 `_react_executor` 全局变量（含 `global` 声明和 lifespan 初始化） | 行 ~84, 566, ~1367 |
| `api/main.py` | 🔧 移除所有 `if _react_loop_enabled:` 条件分支 | 12 处 |
| `api/main.py` | 🔧 移除 `from agents.react_planner import ReActToolPlanner` | 行 596 |
| `api/main.py` | 🔧 移除 `from agents.react_executor import ReActToolExecutor` | 行 595 |
| `api/main.py` | ✂️ 删除 `_available_tool_names_for_request()` | 仅被 `/react/plan` 和 `_run_react_tools()` 调用，二者均在本 Phase 删除 |
| `api/main.py` | ✂️ 删除 `/react/plan` 和 `/react/execute` 端点函数 | 行 ~3335-3370；依赖已删除的 planner + executor |
| `agents/react_executor.py` | 🔧 移除 `ReActToolExecutor` 类和 `ReActExecutionResult` 类 | `ToolTrace` 保留（ReAct 主循环使用）；`_is_media_query` 等类方法迁移到 `core/tool_result_store.py`；`format_context`/`evidence_items` 逻辑不再需要（仅旧路径消费） |
| `agents/react_planner.py` | ✂️ 删除整个文件 | `ReActToolPlanner` + `ToolDecision` + `ToolDecisionReason` 均无消费者 |
| `tests/test_react_executor.py` | 🔧 调整 | 移除 `ReActToolExecutor` 测试；`ToolTrace`/`ReActExecutionResult` 相关测试迁移到 `test_tool_result_store.py` |
| `tests/test_react_planner.py` | ✂️ 删除 | 整个文件的测试对象已不存在 |
| `tests/test_ux_trace_1.py` | 🔧 调整 | 移除涉及 `_run_react_tools` mock 的测试 |
| `tests/test_document_chat_sources.py` | 🔧 调整 | 移除 `ReActExecutionResult` 旧路径断言 |
| `tests/test_multimodal_rag_foundation.py` | 🔧 调整 | `ReActExecutionResult._is_media_query` 引用改为新位置 |

### 4.3 各调用点处理

| 行号 | 上下文 | 处理方式 |
|---|---|---|
| 2278 | `document_chat()` 主流程 else 分支 | 删除 else 分支，移除 `react_result` 变量 |
| 2471 | `document_chat()` 另一个 else 分支 | 同上 |
| 3356 | `/react/execute` API 端点 | 删除整个端点函数（依赖 `_run_react_tools`） |
| 3340 | `/react/plan` API 端点 | 删除整个端点函数（依赖 `_react_planner`） |
| 4113 | 前置 preload 路径 | 删除 `should_preload_tools` 条件块 |

### 4.4 验证方式

```powershell
python -m pytest tests/test_react_executor.py -v
python -m pytest tests/test_ux_trace_1.py -v
python -m pytest tests/test_document_chat_sources.py -v
python -m pytest tests/                  # 全量回归
```

---

## 5. Phase 3（P1）：R-SP04 — 精简 ToolRouter

### 5.1 决策逻辑

当前 `ToolRouter.filter_candidates()` 在工具数量 > `TOOL_PREFILTER_THRESHOLD`（默认 3）时触发，用关键词+实体+意图匹配预过滤到 Top-K（默认 5）。

**决策树**：
```text
当前已注册工具数量 < 15？
  ├─ 是 → 移除 ToolRouter，工具全量注入（预过滤收益极小）
  └─ 否 → 保留 ToolRouter，但清理 _KW_MAP 与旧 Planner 重复项
```

### 5.2 改动文件（路径 A：移除）

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/tool_router.py` | ✂️ 删除整个文件 | |
| `agents/base.py` `_handle_react()` | 🔧 移除 ToolRouter 调用块 | ~10 行 |
| `tests/` | 🔧 移除 ToolRouter 相关 import 和测试 | |

### 5.3 改动文件（路径 B：保留 + 清理）

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/tool_router.py` | 🔧 审计 `_KW_MAP` 和 `_INTENT_TOOLS` | 移除无命中记录的关键词；与当前工具名对齐 |
| `doc/modules/tool-framework.md` | 🔧 更新 ToolRouter 文档 | |

### 5.4 数据收集

实施前先加一行日志统计预过滤命中率：

```python
logger.info(
    "tool_prefilter before=%d after=%d ratio=%.2f",
    filter_result.total_before,
    filter_result.total_after,
    filter_result.total_after / max(filter_result.total_before, 1),
)
```

跑一周后根据实际数据决定路径 A 或路径 B。

---

## 6. Phase 4（P2）：R-SP03 + R-SP05

### 6.1 R-SP03：MCP 动态工具层评估

| 步骤 | 操作 |
|---|---|
| 1 | 检查生产环境 `MCP_ENABLED` 环境变量设置 |
| 2 | 搜索日志中 `connect_mcp` / `disconnect_mcp` 调用记录 |
| 3 | 若 7 天内零调用 → 移除 `register_mcp_meta_tools()` 及 3 个 meta tool 注册 |
| 4 | 移除 `_mcp_clients`、`_mcp_connections`、`_mcp_tool_index` 等内部状态 |

### 6.2 R-SP05：统一执行前 Pipeline

| 步骤 | 操作 |
|---|---|
| 1 | 定义 `PreCheck` 协议：`async (tool_name, params, context) -> PreCheckResult(allowed, reason)` |
| 2 | 将 `guardrails.py` 的 tripwire 检查适配为 PreCheck |
| 3 | 将 `permission.py` 的三道闸门适配为 PreCheck |
| 4 | 在 `MCPToolManager.call()` 中按 `[guardrails, permission, hooks]` 顺序执行 |
| 5 | 保留 hooks 的独立触发机制（业务扩展点），不强制统一 |

---

## 7. 风险与回滚

| 风险 | 概率 | 缓解措施 |
|---|---|---|
| 移除 Planner 后 FC 不可用场景缺少工具辅助 | 低 | FC 不可用时走 Direct LLM（仍可基于对话上下文回答，仅无法主动检索新信息）；可快速回滚（git revert） |
| `_run_react_tools()` 移除后某些调用点遗漏 | 低 | Phase 2 用 grep 全量搜索 `_run_react_tools` / `_react_loop_enabled` / `_react_planner` / `_react_executor` 确保零引用 |
| ToolRouter 移除后模型工具选择准确率下降 | 低 | 当前工具数 ~17，远低于需要预过滤的 20-30 阈值；预过滤只是缩小候选，不影响 FC 最终选择 |
| 测试覆盖不足导致回归 | 中 | 每个 Phase 完成后跑全量 `python -m pytest`；CI 自动验证 |

### 回滚方案

所有改动按 Phase 独立 commit，出现问题 git revert 对应 commit 即可。

---

## 8. 简化效果预估

| 指标 | 当前 | 目标 |
|---|---|---|
| 工具调用路径（agent/base.py） | 3 条 | 2 条 |
| `api/main.py` 工具调用相关函数 | `_run_react_tools` + `_available_tool_names_for_request` | 0（Agent 内部闭环） |
| `api/main.py` 全局变量 | 3 个（`_react_loop_enabled`, `_react_planner`, `_react_executor`） | 0 个 |
| 关键词规则集合 | 2 套（Planner + Router） | 0~1 套 |
| 删除代码行数（估算） | — | ~300 行（Planner ~100 + api ~120 + executor ~50 + 条件分支 ~30） |
| 新增代码行数 | — | <20 行 |
