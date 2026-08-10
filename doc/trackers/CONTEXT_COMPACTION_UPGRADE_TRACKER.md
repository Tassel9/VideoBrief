# DocFlow 上下文压缩管线升级 — 实施跟踪

日期：2026-06-12（最后更新：核心闭环已完成，后端 672 条测试通过）

> 文档定位：跟踪 `CONTEXT_COMPACTION_UPGRADE_PLAN.md` 的实施进度，记录每一步的完成状态、遇到的问题和决策。
> 何时阅读：每次继续开发前，先看本文档了解当前进度和下一步。

---

## 1. 总体进度

| Phase | 编号 | 需求 | 状态 | 完成日期 |
|-------|------|------|------|---------|
| **Phase A** | R-CC00 | A0: 工具结果持久化 + `read_tool_result` 读回闭环 | 🟢 已完成 | 2026-06-12 |
| **Phase A** | R-CC02 | A1: L3 tool_result_budget 大结果落盘兜底 | 🟢 已完成 | 2026-06-12 |
| **Phase A** | R-CC01 | A2: L1 snip_compact 消息数量裁剪 | 🟢 已完成 | 2026-06-12 |
| **Phase A** | R-CC05 | A3: 重构四层管线 + 修正执行顺序 | 🟢 已完成 | 2026-06-12 |
| **Phase A** | R-CC08 | A4: feature flags、日志和 TTL cleanup 基础 | 🟡 部分完成 | 2026-06-12 |
| **Phase B** | R-CC03 | B1: L4 transcript 存档 | 🟢 已完成 | 2026-06-12 |
| **Phase B** | R-CC06 | B2: reactive_compact 熔断器 | 🟢 已完成 | 2026-06-12 |
| **Phase B** | R-CC04 | B3: 主动 compact 工具 | 🟢 已完成 | 2026-06-12 |
| **Phase C** | R-CC07 | C1: L2 micro_compact 对齐 s08 | 🟢 已完成 | 2026-06-12 |

状态说明：🔴 未开始 | 🟡 进行中/部分完成 | 🟢 已完成 | ⚪ 已跳过

本轮验证：

```powershell
python -m pytest tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py
# 39 passed

python -m pytest
# 672 passed
```

---

## 2. Phase A-1 — L3 tool_result_budget

### 2.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 新增方法 | `tool_result_budget()`（扫描末尾连续 role="tool" 消息批次）+ `_persist_large_output()` |
| `tests/test_context_compactor.py` | 新增测试 | 5 个测试用例（含非连续 tool 消息边界） |

### 2.2 实施记录

2026-06-12 已落地到 `ContextCompactor.tool_result_budget()`。该方法扫描全部历史 `role="tool"` 消息，跳过已有 `<persisted-output>` 的内容，在 request context 完整时写入 `data/tool_results/` 并替换为可读回 ref。

---

## 3. Phase A-2 — L1 snip_compact

### 3.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 新增方法 | `snip_compact()` + `_message_has_tool_use()` + `_is_tool_result_message()` |
| `tests/test_context_compactor.py` | 新增测试 | 4 个测试用例 |

### 3.2 实施记录

2026-06-12 已落地 `snip_compact()`、`_build_atomic_spans()` 和 `_validate_function_call_sequence()`。裁剪以 OpenAI function-calling 原子 span 为单位，避免孤立 `tool` 或缺失 tool result。

---

## 4. Phase A-3 — 重构四层管线

### 4.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 重构方法 | `compact_message_window()` 改为 budget→snip→micro→summary 顺序；新增 `snip_max_messages`、`token_threshold` 参数；`max_messages` 保持向后兼容 |
| `agents/context_compactor.py` | 新增方法 | `_estimate_tokens()` |
| `agents/context_compactor.py` | 扩展类 | `CompactEvent` 加 `detail` 字段 |
| `agents/base.py` | 适配 | `_manage_message_window()` 传入 `snip_max_messages=50`，日志记录 `detail` |

### 4.2 实施记录

2026-06-12 已完成 `compact_message_window()` 顺序调整：budget fallback → snip → micro → threshold check → summary。旧 `max_messages=6` 不再触发激进裸切片。

---

## 5. Phase B-1 — transcript 存档

### 5.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 新增方法 | `_write_transcript()` 写入 `logs/transcripts/` |
| `agents/context_compactor.py` | 修改方法 | `_summary_compact()` 开头插入存档调用 |
| `agents/context_compactor.py` | 修改方法 | `reactive_compact()` 开头插入存档调用 |

### 5.2 实施记录

2026-06-12 已完成 `_write_transcript()`，并接入 `_summary_compact()`、`reactive_compact()` 和 `compact_history()`。

---

## 6. Phase B-2 — reactive 熔断器

### 6.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 新增异常类 | `ContextLengthExceededError` |
| `agents/context_compactor.py` | 修改方法 | `reactive_compact()` 加重试上限 |
| `agents/base.py` | 修改方法 | `_call_llm_with_tools()` 捕获新异常 |

### 6.2 实施记录

2026-06-12 已新增 `ContextLengthExceededError`。`BaseAgent._call_llm_with_tools()` 按 `MAX_REACTIVE_RETRIES` 做 reactive compact，耗尽后返回结构化失败，不再静默降级成 direct LLM。

---

## 7. Phase B-3 — compact 工具

### 7.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/base.py` | 新增工具定义 | `compact` 工具 schema |
| `agents/base.py` | 新增处理逻辑 | compact 工具的分发处理 |
| `agents/context_compactor.py` | 新增方法 | `compact_history()` |

### 7.2 实施记录

2026-06-12 已完成。`BaseAgent._tools_for_request()` 在 `REACT_COMPACT_TOOL_ENABLED=1` 时暴露 `compact` 控制工具；`_handle_react()` 特殊处理该工具，不调用普通 ToolManager。

---

## 8. Phase C-1 — L2 micro 对齐 s08

### 8.1 计划内容

| 文件 | 操作 | 说明 |
|------|------|------|
| `agents/context_compactor.py` | 重写方法 | `_micro_compact_tool_results()` 改为保留最近 N 条 |

### 8.2 实施记录

2026-06-12 已完成。`_micro_compact_tool_results()` 默认保留最近 3 条工具结果；旧普通工具结果替换为占位；`<persisted-output>` 保留 ref；`load_skill` observation 显式跳过微压缩。

---

## 9. 遇到的问题和决策

| 日期 | 问题 | 决策 |
|------|------|------|
| 2026-06-11 | — | 初始化需求+计划+跟踪文档 |
| 2026-06-12 | 容量治理未完全生产化 | 本轮先完成核心闭环和单元测试；`TOOL_RESULT_MAX_TOTAL_MB` 水位清理、transcript TTL/数量清理和真实端到端 smoke gate 留作生产增强。 |
