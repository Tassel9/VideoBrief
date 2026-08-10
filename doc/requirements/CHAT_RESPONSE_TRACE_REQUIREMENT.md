# 聊天回答深度与执行轨迹可见性需求

日期：2026-06-08 ｜ 最后更新：2026-06-10（全部 Phase 已完成）

> 文档定位：记录"回答长度/深度"和"Agent 执行轨迹展示"的新增产品需求。
> 何时阅读：需要解释为什么 DocFlow 回答比网页 ChatGPT 短、为什么工具调用不明显、下一步如何增强聊天体验时阅读。
> 不负责：不记录具体 bug 根因；具体 bug 仍写入 `../bugfix_records/BUGFIX_LOG.md`。
> 配套文档：
> - 现状评估：`UX_TRACE_1_IMPLEMENTATION_STATUS.md`（逐项代码级检查）
> - 执行计划：`UX_TRACE_1_EXECUTION_PLAN.md`（分步实施方案）

## 0. 实现状态速览

| 阶段 | 状态 | 说明 |
|---|---|---|
| UX-TRACE-1.0 文档定稿 | ✅ 已完成 | 本文档 |
| UX-TRACE-1.1 回答深度参数 | ✅ 已完成 | `answer_mode` + `_MODE_MAX_TOKENS` + 前端分段控件 |
| UX-TRACE-1.2 执行记录气泡 | ✅ 已完成 | `trace_summary` 字段 + 气泡展开区 |
| UX-TRACE-1.3 阶段化生成状态 | ✅ 已完成 | 三阶段 loading 文案 |
| 右侧证据面板 (Sources + Traces) | ✅ 已有 | 见 EvidencePanel/SourceBlock/TraceBlock |

详细逐项评估见 `UX_TRACE_1_IMPLEMENTATION_STATUS.md`。

## 1. 需求定性

本需求不是单一 bug，而是 Web 工作台聊天体验增强需求。

当前现象：

- 助手回答明显短于用户日常使用的网页 ChatGPT。
- 用户期望在回答过程中或回答完成后看到 Agent 做了哪些检索、用了哪些工具、读取了哪些证据。
- 当前右侧已有 `Sources` 和 `Tool traces`，但展示位置和表达方式偏工程调试，用户不一定意识到这就是执行轨迹。

因此本需求定性为：

```text
UX-TRACE-1：回答深度可配置 + 可审计执行轨迹可见化
```

## 2. 当前代码现实

### 2.1 回答长度

当前回答由 `AgentOrchestrator` 调用 LLM 生成，核心限制如下：

```text
agents/agent_orchestrator.py
BaseAgent._call_llm(...)
max_tokens=1024
```

系统提示词也偏向简洁回答：

```text
请基于用户问题和文档上下文，清晰、准确地回答，必要时说明依据来自哪些文档片段。
如果文档信息不足，请明确说明缺少的信息。
```

文档聊天入口默认传入：

```text
frontend/src/api/docflow.ts: top_k = 4
api/main.py: DocumentChatRequest.top_k = 4
```

结论：当前回答短主要由生成参数、系统提示词和证据召回数量共同决定，不是前端截断。

### 2.2 工具轨迹

当前后端已经返回工具证据：

```text
api/main.py
"sources": react_result.evidence_items()
"tool_traces": [trace.to_dict() for trace in react_result.traces]
```

当前前端已经展示：

```text
frontend/src/App.tsx
EvidencePanel
SourceBlock
TraceBlock
```

结论：工具轨迹不是没有，而是展示方式不够面向用户；它在右侧证据面板中，且不是聊天气泡内的自然流程说明。

## 3. 目标

### 3.1 回答深度目标

让用户可以按任务选择回答深度：

| 模式 | 目标 | 典型场景 |
|---|---|---|
| 简短 | 只给核心结论，适合快速浏览 | 一句话摘要、简单问答 |
| 标准 | 默认模式，包含核心内容、依据和必要条目 | 文档总结、风险审查 |
| 详细 | 展开层次、证据依据、遗漏信息和下一步建议 | 学习讲解、报告审查、复杂文档分析 |

默认建议：`标准`。

### 3.2 执行轨迹目标

让用户能看懂 Agent 做了什么，但不展示内部思维链。

允许展示：

- 调用了哪个工具，例如 `doc_search`、`agent_memory_search`。
- 工具参数摘要，例如 query、top_k、doc_id。
- 工具状态，例如 success / failed。
- 命中的证据片段摘要。
- 证据来源类型，例如 document chunk、media extraction、tool result。
- 耗时、trace id、是否命中缓存。

不展示：

- 模型隐藏推理过程。
- 私密系统提示词。
- 未清洗的内部 prompt。
- API key、环境变量、完整数据库路径等敏感信息。

## 4. 用户体验方案

### 4.1 聊天输入区增加回答深度控制

在发送按钮附近增加分段控制：

```text
简短 | 标准 | 详细
```

状态进入请求参数：

```json
{
  "answer_mode": "brief | standard | detailed"
}
```

后端根据模式调整：

| 模式 | max_tokens | Prompt 要求 |
|---|---:|---|
| brief | 700-900 | 只输出核心结论，最多 3-5 条 |
| standard | 1200-1600 | 默认结构化回答，包含依据 |
| detailed | 2200-3000 | 展开说明、证据、限制和建议 |

### 4.2 回答气泡下方增加执行记录折叠区

每条助手消息下方增加一行轻量摘要：

```text
已检索 2 个文档片段 · 调用 1 个工具 · 生成用时 3.2s
```

点击展开后展示：

```text
执行记录
1. doc_search
   状态：success
   参数：query=..., top_k=4, doc_id=...
   结果：命中文档片段 0、1

证据来源
- 片段 0：...
- 片段 1：...
```

右侧证据面板保留，用于更详细的工程级信息；气泡下方执行记录用于普通用户理解。

### 4.3 生成中状态增强

当前只显示：

```text
正在检索和生成
```

建议改成阶段化状态：

```text
正在检索文档
正在整理证据
正在生成回答
```

第一阶段可以不做真正 streaming，只在请求生命周期内用本地状态展示固定阶段。后续再考虑 Server-Sent Events 或 WebSocket。

## 5. 后端接口设计

### 5.1 请求模型

`DocumentChatRequest` 增加：

```python
answer_mode: str = "standard"
show_trace: bool = True
```

### 5.2 响应模型

当前返回：

```json
{
  "response": "...",
  "sources": [],
  "tool_traces": []
}
```

建议增加面向 UI 的摘要字段：

```json
{
  "response": "...",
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
  },
  "sources": [],
  "tool_traces": []
}
```

说明：

- `tool_traces` 保留原始审计数据。
- `trace_summary` 是前端友好摘要。
- 前端默认展示 `trace_summary`，右侧证据面板继续展示 `tool_traces` 和 `sources`。

## 6. 实施阶段

### UX-TRACE-1.0 文档和需求定稿

状态：已完成本文档。

完成标准：

- 明确该问题是新需求，不是 bug。
- 明确当前代码现实。
- 明确回答深度和轨迹展示的目标。

### UX-TRACE-1.1 回答深度参数

状态：✅ 已完成（2026-06-10）。

工作项：

- 前端增加 `answer_mode` 状态。
- `/documents/chat` 请求透传 `answer_mode`。
- 后端按模式设置 `max_tokens` 和 prompt 约束。
- 默认模式为 `standard`。

完成标准：

- 简短模式回答明显更短。
- 详细模式回答能展开证据、限制和建议。
- 不同模式不影响 sources 和 tool traces 返回。

### UX-TRACE-1.2 执行记录气泡

状态：✅ 已完成（2026-06-10）。

工作项：

- 后端新增 `trace_summary` 响应字段。
- 为每条 assistant message 保存对应 `sources`、`tool_traces`、`trace_summary`。
- 消息气泡下方展示执行摘要。
- 支持展开查看工具步骤和证据片段。
- 右侧证据面板继续保留最近一次回答的完整证据。

完成标准：

- 用户不看右侧面板也能知道调用了哪些工具。
- 展开后可看到工具名、参数摘要、状态、命中证据。
- 不展示模型内部思维链和敏感信息。

### UX-TRACE-1.3 阶段化生成状态

状态：✅ 已完成（2026-06-10）。前端三阶段固定文案推进，后续可切换到 SSE。

工作项：

- 前端把发送状态拆成检索、整理证据、生成回答。
- 后端暂不需要 streaming，第一阶段用前端固定阶段推进即可。
- 后续如要实时化，再引入 SSE / WebSocket。

完成标准：

- 用户等待时知道系统正在做什么。
- 不误导用户认为已经完成某个实际未完成的工具调用。

## 7. 验收标准

整体需求完成时应满足：

- [x] 用户可以选择简短、标准、详细三种回答模式。
- [x] 详细模式的回答长度和信息密度明显高于当前默认回答。
- [x] 每条助手回答能看到执行摘要。
- [x] 展开执行记录后，能看到工具名、参数摘要、状态、证据来源和结果摘要。
- [x] 右侧证据面板仍保留完整 `Sources` 和 `Tool traces`。
- [x] 不展示隐藏推理链、系统 prompt、API key 或敏感路径。
- [x] `npm run build` 和 `npm run lint` 通过。
- [x] 后端相关单测或接口测试覆盖 `answer_mode` 和 `trace_summary`。

## 8. 与现有 P1 路线关系

本需求与 `IMPLEMENTATION_TRACKER.md` 中的 P1.3 执行策略路由、P1.4 健康状态有关，但不是同一件事。

关系如下：

| 需求 | 侧重点 |
|---|---|
| UX-TRACE-1 | 用户能看懂回答深度和执行过程 |
| P1.3 执行策略路由 | 系统如何选择 direct tool、bounded ReAct、Plan-and-Solve |
| P1.4 健康状态 | 系统如何监控 Agent、Tool、Worker、Provider |

UX-TRACE-1 可以先做 UI 和接口增强；P1.3 完成后，再把 strategy trace 合并进执行记录。
