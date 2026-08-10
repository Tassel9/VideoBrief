# DocFlow 上下文压缩补强 — 文本压缩、原文回读、自适应学习 需求规格

版本：v0.1
日期：2026-06-23
状态：已完成，943 passed 全量验证通过
关联计划：`doc/plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md`
前置依赖：`CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md`（R-CC00~R-CC08）、`HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md`（R-HR-00~R-HR-08）

> 文档定位：在现有四层压缩管线 + Headroom L2.5 之上，补齐三个缺口——纯文本/日志内容压缩、非工具内容的压缩原文回读、从失败会话中自适应调整压缩参数。

---

## 0. 当前缺口诊断

现有管线覆盖情况：

```
场景                                    DocFlow 现状                     有缺口？
────────────────────────────────────────────────────────────────────────────
JSON 工具输出内容压缩                    ✅ SmartCrusher (L2.5)            无
代码块压缩                              ⚠️ CodeCompressor 未专项验证      可能有
纯文本/日志内容压缩                      ❌ Kompress 禁用，完全空白         有缺口 ← 问题1
结构化消息裁剪（条数控制）                ✅ L1 snip + L4 summary           无
大工具结果持久化 + 回读                   ✅ L3 budget + read_tool_result   无
旧工具结果占位符                         ✅ L2 micro                      无
压缩后原文回读 → 消息窗口/RAG/历史        ❌ 只有 tool_result://            有缺口 ← 问题2
压缩后原文回读 → 工具结果                 ✅ read_tool_result              无
压缩参数自适应                           ❌ 全静态阈值                     有缺口 ← 问题3
跨会话学习改进                           ❌ 无                            有缺口 ← 问题3
```

三个缺口的根因：

1. **纯文本/日志无压缩**：Headroom 的 Kompress-base 被显式禁用（`HEADROOM_KOMPRESS_MODEL=disabled`），ContentRouter 对纯文本返回 `router:noop`。DocFlow 自己的 L1/L2/L3/L4 做的是消息级裁剪，不做文本内容级压缩。一条位于最近消息中（受 protect_recent 保护）的 5000 字符报错日志，没有任何机制去压缩它。

2. **非工具内容无回读**：`tool_result://` + `read_tool_result` 只覆盖 `role="tool"` 消息。L2.5 Headroom 压缩的消息窗口内容、RAG 长尾 chunk、对话历史预压缩后的内容——这些被压缩后，如果模型需要原文，没有任何回读路径。

3. **参数全静态无反馈**：`REACT_SNIP_MAX_MESSAGES=50`、`COMPACT_TOKEN_THRESHOLD=50000` 等阈值是硬编码的。会话 A 中 reactive_compact 触发了 5 次，会话 B 仍然用同样的参数，没有任何自适应的调整机制。

### 0.1 关于 Headroom 上游 SearchCompressor/LogCompressor

Headroom 0.27.0 上游提供了显式的 `SearchCompressor`（针对 rg/grep 输出）和 `LogCompressor`（针对 pytest/npm/cargo/build 日志），可按工具类型做更精确路由。本需求选择**不复用**这些上游 utility，理由：

1. **版本稳定性**：Headroom 尚在 0.x 阶段，内部 API（ContentRouter、各 Compressor 注册机制）不保证向后兼容。直接在 DocFlow 代码中依赖具体的 Compressor 类会增加未来升级风险。
2. **路由复杂度**：上游 Compressor 需要按工具名称显式路由（如 `run_command` → `LogCompressor`），而 DocFlow 的工具生态多样且动态注册，维护路由表成本高。LightweightTextCompressor 采用"对**所有** Headroom noop 纯文本统一兜底"策略，不绑定工具类型。
3. **零依赖**：LightweightTextCompressor 是纯规则引擎，无 ML 模型、无外部包依赖，与 DocFlow "可选、默认关闭、fail-open" 的集成原则一致。
4. **可控性**：五种策略均可独立开关和配置阈值，比上游 Compressor 的黑盒行为更透明。

后续如果 Headroom 发布 1.0 且 SearchCompressor/LogCompressor 证明稳定、收益显著高于 LightweightTextCompressor，可再做 A/B proof 决定是否替换。

---

## 1. 需求列表

### R-CT01：轻量文本/日志压缩器（LightweightTextCompressor）

**优先级**：P0

**描述**：在 Headroom Kompress-base 禁用的大前提下，提供一个纯 Python 的轻量文本压缩器，处理 ContentRouter 跳过的纯文本/日志场景。不引入 ML 模型依赖。

**压缩策略**：

| 策略 | 触发条件 | 行为 | 可配置 |
|---|---|---|---|
| 逐行去重 | 同一行连续或间隔重复 ≥ N 次 | 保留首行 + `[以上行重复 M 次]` | `LW_DEDUP_THRESHOLD` (默认 3) |
| 堆栈截断 | 匹配 Python/JS/Java 堆栈帧模式 | 保留前 K1 + 后 K2 帧，中间省略计数 | `LW_STACKTRACE_HEAD` (3) / `LW_STACKTRACE_TAIL` (3) |
| 空白压缩 | 连续空行 ≥ N | 压缩到最多 M 行 | `LW_MAX_BLANK_LINES` (2) |
| 长行截断 | 单行字符数 ≥ N | 保留首尾各 M 字符，中间截断计数 | `LW_LONG_LINE_CHARS` (2000) |
| 重复结构折叠 | JSON 数组/重复文本块 | 检测重复 pattern，折叠为模板 + 计数 | `LW_FOLD_REPEATED` (开启) |

**验收标准**：

- [ ] Headroom 返回 noop 时（非 JSON、非代码），LightweightTextCompressor 作为兜底自动介入。
- [ ] 五种策略均可独立开关和配置阈值。
- [ ] 压缩后文本长度 ≤ 原始长度（不允许膨胀）。
- [ ] 压缩失败时透传原文（fail-open）。
- [ ] 不影响 assistant/tool 消息的 role、tool_call_id、tool_calls 等结构化字段。
- [ ] 对 system/developer 消息默认不压缩。
- [ ] 日志中记录命中策略和节省字符数，不记录原文全文。

### R-CT02：压缩原文存储与回读（CompressedOriginStore）

**优先级**：P0

**描述**：建设一套泛化的"压缩前原文存储"机制，覆盖消息窗口压缩、RAG 结果压缩、对话历史压缩三种场景。提供 `read_compressed_content` 工具让模型按需回读。

**引用格式**：
```
compressed://<category>/<sha256[:16]>
```
其中 category ∈ {`message_window`, `rag`, `history`}

**与 `tool_result://` 的关系**：
- `tool_result://` 继续负责工具执行结果的持久化和回读，不变。
- `compressed://` 负责压缩管线中间产物的原文存档，与工具结果无关。
- 两套协议不混用，避免回读冲突。

**存储设计**：
- 复用 `tool_result_store.py` 的成熟模式：sha256 内容去重 + atomic write + JSON metadata
- 存储目录：`data/compressed_origins/`（与 `data/tool_results/` 平行）
- 授权范围：`request_id + user_id + conv_id` 三重校验，与 `read_tool_result` 一致
- TTL：默认 1 小时（`COMPRESSED_ORIGIN_TTL_SEC=3600`）
- 容量上限：默认 500MB（`COMPRESSED_ORIGIN_MAX_TOTAL_MB=500`）

**集成点**：

| 压缩场景 | 存储时机 | 存储内容 |
|---|---|---|
| L2.5 headroom_optimize_messages | 调用 Headroom 压缩前 | 当前 messages[] 的快照（deepcopy） |
| RAG trim_rag_context 后置压缩 | Headroom 压缩前 | 被压缩的 chunk 列表 |
| MemoryManager._compress 预压缩 | Headroom 压缩前 | to_compress 的拼接文本 |

**回读工具**：`read_compressed_content(ref, offset?, limit?)`

**验收标准**：

- [ ] 三种场景的原文均可通过 ref 回读，且内容与压缩前完全一致。
- [ ] 回读受 request_id/user_id/conv_id 授权控制，跨会话不可读。
- [ ] TTL 过期后自动清理（或在读取时返回 "expired"）。
- [ ] 存储满时按 LRU 淘汰，不阻塞压缩主流程。
- [ ] 存储失败时压缩流程继续，日志记录警告。
- [ ] `read_compressed_content` 注册到 manifest、Agent 白名单、并发安全集合。

### R-CT03：压缩自适应学习器（CompactionLearner）

**优先级**：P1

**描述**：根据历史会话的压缩指标，自动调整压缩参数。不做完整的 "失败会话挖掘 → 生成修正规则"，而是做一个轻量的参数自适应反馈环。

**按模型独立学习**：不同模型的 context window 差异很大（如 gpt-4o 128K vs gpt-4o-mini 128K vs deepseek 64K），同样的压缩参数在不同模型上效果不同。Learner 按 `model` 维度独立维护调整参数——每个模型的会话指标分别统计、分别计算调整因子、分别持久化。状态文件中的 `"model"` 字段是隔离键。

**三阶段学习模型**：

```
阶段 1 — 被动观测（前 5 个会话）
  只记录指标，不调整参数
  目标：建立基线

阶段 2 — 保守调整（5~20 个会话）
  reactive_count 均值 > 1      → token_threshold × 0.85
  headroom_noop 占比 > 60%     → 日志建议启用 lightweight_compress
  summary_count 均值 > 3       → snip_max × 0.85
  调整幅度上限：±15%

阶段 3 — 成熟调整（20+ 个会话）
  reactive_count 均值 > 2      → snip_max = max(12, snip_max × 0.7)
  context_length_exceeded 出现 → token_threshold × 0.6, snip_max = max(6, snip_max × 0.5)
  budget_count 均值 > 5        → 建议开启 TOOL_RESULT_PERSIST_ENABLED
  调整幅度上限：±30%
```

**每会话跟踪指标**：

| 指标 | 来源 | 含义 |
|---|---|---|
| `snip_count` | `CompactEvent("L1")` 触发次数 | 消息数裁剪频率 |
| `micro_count` | `CompactEvent("L2")` 触发次数 | 旧结果占位频率 |
| `headroom_count` | `CompactEvent("L2.5")` 且非 noop | Headroom 实际压缩次数 |
| `headroom_noop_count` | `CompactEvent("L2.5")` 且 detail 含 noop | Headroom 跳过次数 |
| `summary_count` | `CompactEvent("L4")` 触发次数 | LLM 摘要调用次数 |
| `budget_count` | `CompactEvent("L3")` 触发次数 | 大结果持久化次数 |
| `reactive_count` | `reactive_compact()` 触发次数 | 应急压缩次数 |
| `context_length_exceeded` | `ContextLengthExceededError` 是否抛出 | 压缩失败 |
| `lightweight_count` | Headroom L2.5 CompactEvent.detail 含 `lw=` 前缀时计数 | 轻量文本压缩次数 |

**持久化**：调整参数写入 `data/compaction_learner.json`，跨进程重启保留。格式：

```json
{
  "model": "gpt-4o",
  "updated_at": 1719158400.0,
  "total_sessions": 25,
  "baseline": {
    "avg_reactive_per_session": 0.3,
    "avg_headroom_noop_ratio": 0.65,
    "avg_summary_per_session": 1.2
  },
  "adjustments": {
    "token_threshold": 0.85,
    "snip_max": 0.85
  },
  "suggestions": [
    "headroom_noop_ratio > 60%, consider HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED=1",
    "reactive_count stable at 0.3/session, no urgent action"
  ]
}
```

**验收标准**：

- [ ] 前 5 个会话只观测不调整。
- [ ] 5~20 个会话内调整幅度不超过 ±15%。
- [ ] 20+ 会话内调整幅度不超过 ±30%。
- [ ] 学习状态持久化到磁盘，重启后恢复。
- [ ] `CompactionLearner` 未初始化（无历史数据）时不调整任何参数。
- [ ] 支持手动重置学习状态（`COMPACTION_LEARNER_RESET=1`）。
- [ ] 支持全局禁用（`COMPACTION_LEARNER_ENABLED=0`，默认开启）。
- [ ] 调整日志记录到 INFO 级别，包含旧值、新值、触发规则。

---

## 2. 与现有系统的关系

### 2.1 对管线的影响

轻量文本压缩**不新增独立的管线步骤**，而是在 `ContextOptimizer._compress_messages()` 内部作为 Headroom noop 的兜底逻辑。因为 ContextCompactor 的 `headroom_optimize_messages()`、工具输出的 `_maybe_optimize_tool_prompt()`、RAG 的 `trim_rag_context()` 和对话历史的 `MemoryManager._compress()` 都通过 `ContextOptimizer` 间接调用 Headroom，在 `_compress_messages()` 一处集成即可覆盖所有场景，避免双重压缩。

修正后的 `_compress_messages()` 内部逻辑：

```text
1. 调用 Headroom compress()
2. 如果 Headroom 返回 noop / no_savings（纯文本未被 SmartCrusher/CodeCompressor 识别）
   → 对每条非 system/developer 消息的 content 调用 LightweightTextCompressor.compress()
3. 返回 ContextOptimizationResult（合并 Headroom + Lightweight 的指标）
```

对外部调用方（ContextCompactor、tool_result_store、trim_rag_context、MemoryManager），管线步骤数和 CompactEvent stage 不变——轻量压缩的指标合并到 L2.5 的 CompactEvent.detail 中（如 `headroom_optimized;lw=line_dedup,stacktrace_trim`），不引入新的 stage 层级。

### 2.2 对 ContextOptimizer 的影响

`_compress_messages()` 在 Headroom 返回 noop 后、构造最终 `ContextOptimizationResult` 前，增加轻量压缩兜底。逻辑隔离在 `_compress_messages()` 内部，不影响 `ContextOptimizer` 的公开 API。

### 2.3 对 CompressedOriginStore 的依赖

- LightweightTextCompressor 不依赖 CompressedOriginStore（纯文本变换，不需要回读）。
- CompressedOriginStore 依赖 ContextCompactor 的压缩事件（在压缩前存档）。
- CompactionLearner 依赖所有压缩阶段的 CompactEvent 指标。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 说明 |
|---|---|---|---|
| R-CT01 | 轻量文本/日志压缩器 | P0 | 填补纯文本压缩空白，影响所有非 JSON 工具输出 |
| R-CT02 | 压缩原文存储与回读 | P0 | 补齐非工具内容的回读路径，安全兜底 |
| R-CT03 | 压缩自适应学习器 | P1 | 提升压缩管线长期稳定性，但不阻塞 P0 |

---

## 4. 不做的事

1. **不引入 Kompress-base 或任何 ML 模型**。LightweightTextCompressor 是纯规则引擎，零模型依赖。
2. **不替换 tool_result:// 协议**。压缩原文回读和工具结果回读是两套独立系统。
3. **不做完整的 "headroom learn"**（失败会话挖掘 + 自动生成修正规则）。CompactionLearner 只做参数自适应。
4. **不做跨 agent 的共享压缩上下文**。DocFlow 仍是单 agent 架构。
5. **不压缩 system/developer 消息**。
6. **不修改 Headroom 的 CCR 或启用 `headroom_retrieve`**。回读路径完全由 DocFlow 自己控制。
