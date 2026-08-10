# UX-TRACE-1 需求实现现状评估

日期：2026-06-10

> 本文档对照 `CHAT_RESPONSE_TRACE_REQUIREMENT.md` 逐项评估实现状态。
> 结论速览：**全部 Phase 已完成。** 后端已实现 `answer_mode` 参数 / `max_tokens` 分支 / `trace_summary` 响应；前端已实现回答深度分段控件 / 气泡执行摘要 / 阶段化生成状态。

---

## 1. 逐项评估

### UX-TRACE-1.0：文档和需求定稿 ✅ 已完成

### UX-TRACE-1.1：回答深度参数 ✅ 已完成（2026-06-10）

| 工作项 | 状态 | 说明 |
|---|---|---|
| 前端增加 `answer_mode` 状态和分段控件 | ✅ | `App.tsx` 有 `answerMode` 状态 + `简短 | 标准 | 详细` 三段按钮 |
| `/documents/chat` 请求透传 `answer_mode` | ✅ | `DocumentChatRequest` 含 `answer_mode: str = "standard"` + `@field_validator` |
| 后端按模式设置 `max_tokens` 和 prompt 约束 | ✅ | `BaseAgent._MODE_MAX_TOKENS` (brief=800, standard=1500, detailed=2800) + `_build_system_prompt()` 在 `agent_orchestrator.py` 和 `base.py` 同步 |
| `show_trace` 字段控制 trace_summary 返回 | ✅ | `DocumentChatRequest.show_trace: bool = True` |

### UX-TRACE-1.2：执行记录气泡 ✅ 已完成（2026-06-10）

| 工作项 | 状态 | 说明 |
|---|---|---|
| 后端 `trace_summary` 响应字段 | ✅ | `_build_trace_summary()` + `_truncate()` + `_count_result_items()` 辅助函数 |
| 前端 `TraceSummary` / `TraceSummaryStep` 类型 | ✅ | `frontend/src/api/docflow.ts` 新增 interface |
| 助手消息气泡下方执行摘要行 | ✅ | `已检索 X 个片段 · 调用 Y 个工具 · 耗时 Zs` |
| 展开查看工具步骤详情 | ✅ | 工具名、参数摘要、状态图标、缓存标记 |
| 右侧证据面板保留完整证据 | ✅ | 未变更 |

### UX-TRACE-1.3：阶段化生成状态 ✅ 已完成（2026-06-10）

| 工作项 | 状态 | 说明 |
|---|---|---|
| 前端三阶段文案推进 | ✅ | 检索文档 → 整理证据 → 生成回答（1.5s / 3.5s 定时器推进） |
| 快速响应不误导用户 | ✅ | 阶段通过 setTimeout 推进，finally 中清理 |

---

## 2. 汇总矩阵

| 需求章节 | 项目 | 后端 | 前端 | 状态 |
|---|---|---|---|---|
| 1.1 | `answer_mode` 请求参数 | ✅ | ✅ | **已完成** |
| 1.1 | 回答深度分支 (max_tokens/prompt) | ✅ | — | **已完成** |
| 1.1 | 前端分段控件 (简短/标准/详细) | — | ✅ | **已完成** |
| 1.2 | `trace_summary` 响应字段 | ✅ | — | **已完成** |
| 1.2 | 气泡下方执行摘要 | — | ✅ | **已完成** |
| 1.2 | 执行记录展开区 | — | ✅ | **已完成** |
| 1.2 | 右侧证据面板 | ✅ | ✅ | **已完成** |
| 1.3 | 阶段化生成状态 | — | ✅ | **已完成** |
| — | `sources` + `tool_traces` 返回 | ✅ | ✅ | **已完成** |
| — | 单元测试 | ✅ | — | **已完成**（36 tests, `tests/test_ux_trace_1.py`） |

**已完成：10 项 / 未开始：0 项**

---

## 3. 变更文件清单

| 文件 | 变更类型 |
|---|---|
| `api/main.py` | `DocumentChatRequest` 加 `answer_mode`/`show_trace`；新增 `_build_trace_summary`/`_truncate`/`_count_result_items`；`/documents/chat` 响应含 `trace_summary`；修复 `_stream_chat` 预存语法错误 |
| `agents/agent_orchestrator.py` | `Request` 加 `answer_mode`；`BaseAgent` 加 `_MODE_MAX_TOKENS` + `_build_system_prompt()`；`_call_llm` 按模式分支 |
| `agents/base.py` | 同步 `agent_orchestrator.py` 全部改动（保持 `tools` 参数兼容） |
| `frontend/src/api/docflow.ts` | 新增 `TraceSummaryStep`/`TraceSummary` interface；`ChatResponse` 加 `trace_summary?`；`chatWithDocument` 加 `answerMode` 参数 |
| `frontend/src/App.tsx` | 新增 `answerMode`/`sendPhase` 状态；`Message` 加 `traceSummary?`；输入区加深度分段控件；`MessageBubble` 加可展开执行记录；发送时三阶段 loading 文案；`startNewTask` 重置所有新状态 |
| `tests/test_ux_trace_1.py` | **新增** 36 个单元测试覆盖全部后端变更 |
| `doc/UX_TRACE_1_IMPLEMENTATION_STATUS.md` | 更新为已完成状态 |
    "sources": react_result.evidence_items(),
    "tool_traces": [trace.to_dict() for trace in react_result.traces],
    # 缺少: "trace_summary": { ... }
}
```

需求目标（`CHAT_RESPONSE_TRACE_REQUIREMENT.md:204`）：
```json
{
  "trace_summary": {
    "tool_count": 1,
    "source_count": 2,
    "latency_ms": 3200,
    "steps": [
      {
        "tool_name": "doc_search",
        "status": "success",
        "params_summary": "query=..., top_k=4",
        "result_summary": "命中文档片段 0、1"
      }
    ]
  }
}
| `tests/test_ux_trace_1.py` | **新增** 36 个单元测试覆盖全部后端变更 |
| `doc/UX_TRACE_1_IMPLEMENTATION_STATUS.md` | 更新为已完成状态 |

---

## 4. 与现有架构的衔接点

- **`ReActExecutionResult`**（`agents/react_executor.py`）包含 `traces` 列表 → 用于 `trace_summary.steps`。（注：`ReActToolExecutor` 已于 2026-06-27 移除，trace 由 `BaseAgent._handle_react()` 直接生成）
- **`react_result.evidence_items()`** → 用于 `trace_summary.source_count`。
- **`_orchestrator.run()`** 返回 `OrchestratorResult`，含 `latency_ms` → 用于 `trace_summary.latency_ms`。
- **`BaseAgent._build_system_prompt(mode)`** （`agent_orchestrator.py` / `base.py` 同步）→ 按模式追加 system prompt 约束。
- **SSE `/chat/stream`** 已有 `progress` 事件结构 → 后续可升级为实时阶段推进。
