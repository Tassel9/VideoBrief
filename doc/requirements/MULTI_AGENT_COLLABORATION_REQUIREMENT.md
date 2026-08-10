# DocFlow 多智能体协作增强 — 需求规格

日期：2026-06-12（2026-07-03 更新：新增 R-MA13 并发一致性与冲突控制；R-MA10 Subagent 上下文隔离已完成）

> 文档定位：多智能体协作增强的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"为什么做这些改进"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `MULTI_AGENT_COLLABORATION_PLAN.md`。
> **实施进度**：R-MA01 ~ R-MA10 代码+测试已完成（后端全量 640 passed，9 subtests passed），R-MA11 ~ R-MA13 未开始。详见 `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`。

---

## 1. 需求背景

当前 DocFlow 多 Agent 协作采用**意图路由 + 关键词并行检测 + 结果拼接**模式，能处理"接口文档 + 制度风险"类复合问题，但与业界多智能体最佳实践（CrewAI、Google ADK、A2A 协议）相比存在以下核心缺口：

| 维度 | 最佳实践 | DocFlow 现状（2026-06-10 更新） |
|---|---|---|
| 质量把关 | Critic-Reviewer 审查输出 | ✅ 已实现 — CriticAgent 五维度审查 + 幻觉检测 + 修订闭环 + 熔断 |
| 任务分解 | LLM 动态分解 + DAG 调度 | ✅ 已实现 — SupervisorAgent + DAGExecutor（两种模式：react/direct） |
| 顺序协作 | Agent A 输出 → Agent B 输入 | ✅ 已实现 — AgentPipeline + 上下文压缩 + 提前终止 |
| Agent 互调 | Agent 作为 Tool 被其他 Agent 调用 | ✅ 已实现 — AgentTool + function calling + 深度保护 |
| 执行策略 | 按复杂度选 direct/ReAct/Plan-Solve | ✅ 已实现 — ExecutionRouter 两级评估 + 三策略路由 |
| 能力声明 | Agent Card 标准化 | ✅ 已实现 — AgentCard + `GET /a2a/agent-cards` |
| 并行综合 | SynthesisAgent 结构化报告 | ✅ 已实现 — 归属标注 + 矛盾检测 |
| 成本控制 | Token 追踪 + 预算告警 | ✅ 已实现 — CostTracker + 超限保护 |
| 子 Agent 隔离 | 独立上下文深度研究 | ✅ 已实现 — 见 R-MA10 / `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` |
| 上下文隔离加固 | 统一 Context Package + per-agent fork | 🟡 Phase 0-2 已实施 — AgentContextPackage + `_fork_request_for_agent()` + hardening profile；Phase 3-6 待实施。见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` |
| 并发一致性 | 单写者 + 资源锁/Lease + 版本/CAS + 状态机 | 🟡 部分实现 — 读工具批量并发、写工具审批、DAG 状态和 Synthesis 冲突标注已有；缺统一资源粒度锁、版本冲突协议和跨 Agent 状态机约束 |

## 2. 需求列表

### R-MA01：Critic-Reviewer 质量把关层

**优先级**：P0（必须）

**描述**：在 Agent 生成回答后、返回用户前，插入 CriticAgent 审查环节。审查不通过则触发一次修订，修订后再次审查。

**用户故事**：
- 作为用户，我希望 DocFlow 的回答不包含事实错误和幻觉，即使这意味着响应稍慢。
- 作为系统管理员，我希望能看到每次审查的通过/不通过记录，用于质量监控。

**审查维度**：
1. 事实准确性 — 回答是否严格基于提供的文档证据
2. 证据锚定（Grounding）— 回答中每条事实性断言是否都能在文档证据中找到原文支撑；引用超出证据范围视为 HALLUCINATION
3. 格式规范 — 输出结构是否清晰可用
4. 完整性 — 是否完整覆盖用户问题
5. 安全性 — 是否包含不当内容

**证据上下文来源**：
- Critic 判定 hallucination 需要**原始文档证据**（检索到的文档 chunk / 媒体抽取文本），而非仅依赖 Agent 收到的上下文
- Orchestrator 在执行 Agent 前先检索一轮文档，检索结果同时传给 Agent 和 Critic，保证双方基于同一证据集
- Critic 输入结构：`{question, answer, evidence_chunks[], agent_used_context}`

**跳过条件**（避免低风险场景多余审查）：
- GREETING / 消息长度 < 10 字符 / 意图为 GREETING → 跳过
- 纯事实查询（IntentCategory.QUERY + 消息长度 < 30 字符）→ 跳过
- 用户明确要求不审查（消息含"快速回答"/"不用检查"）→ 跳过
- 上一轮已通过审查的相似问题（语义相似度 > 0.9，基于 embedding 缓存）→ **P2 远期优化，Phase 1 不做**（需额外维护 embedding 缓存和相似度计算，ROI 待验证；Phase 1 先用前三条规则覆盖绝大多数低风险场景）

**修订循环保护**：
- 默认最多修订 2 次，可通过环境变量 `CRITIC_MAX_REVISIONS` 配置
- 跨请求连续不通过达到 `CRITIC_CONSECUTIVE_FAIL`（默认 3）次后触发熔断：暂时关闭 Critic 审查 → 告警 → 人工介入恢复（防止 Critic 自身出问题时所有请求被误伤）
- 防止 Critic-Agent 无限拉锯

**验收标准**：
- [x] CriticAgent 独立于业务 Agent，不生成内容只做判定
- [x] 判定结果为结构化 JSON：`{passed, issues[], severity}`
- [x] 审查维度覆盖"证据锚定/幻觉检测"，超出证据范围的断言标记为 HALLUCINATION
- [x] 审查不通过时自动触发修订（默认最多 2 次，可配置）
- [x] 修订循环有硬上限保护，超限自动降级并告警
- [x] 问候/简单查询等低风险场景可跳过审查
- [ ] 审查耗时 < 3s（P95）— 待基线评测验证
- [ ] `/monitor` 可查看审查通过率 — 指标待接入

---

### R-MA02：LLM 驱动的层次化 Supervisor

**优先级**：P0（必须）

**描述**：替代当前硬编码关键词并行检测，引入 SupervisorAgent 用 LLM 做动态任务分解和调度。支持 DAG 依赖（任务 C 依赖 A、B 完成）。

**用户故事**：
- 作为用户，当我问"对比文档 A 和 B 的接口差异，并评估风险"时，系统应自动分解为"分别分析 A、B → 对比差异 → 风险评估"并顺序执行。
- 作为用户，简单问题不应走 Supervisor 路径，避免多余延迟。

**任务计划格式**（LLM 输出）：
```json
{
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "分析文档A的接口定义", "depends_on": []},
    {"id": 2, "agent": "technical", "instruction": "分析文档B的接口定义", "depends_on": []},
    {"id": 3, "agent": "review",    "instruction": "对比差异并评估风险",   "depends_on": [1, 2]}
  ],
  "strategy": "hybrid"
}
```

**JSON 解析鲁棒性**：
- LLM 返回非标准 JSON 时，用正则容错提取（`_extract_json()`），仍失败则**降级到快速路径**（现有关键词 `_collaboration_targets()`）
- 降级事件记录告警日志，供后续 prompt 调优参考

**与现有 ReAct 循环的职责边界**：
- Supervisor 负责**Agent 间**的任务分解和调度（"谁做什么"）
- 单个 Agent 内部仍可使用 ReAct 循环做**Agent 内**的工具调用（"怎么做"）
- 子任务 `instruction` 区分两种模式：
  - `mode: "react"` — Agent 收到 instruction 后走 ReAct 工具循环（检索文档、调用工具等）
  - `mode: "direct"` — Agent 直接用 instruction 作为 prompt 生成回答（不调工具，适用于格式转换、简单总结等）
- 两层分工互不替代：Supervisor 不替代 ReAct planning，ReAct 不跨越 Agent 边界

**DAG 错误传播策略**：
| 上游任务状态 | 下游行为 |
|-------------|---------|
| 成功 | 正常执行，传入上游结果 |
| 失败（可重试） | 重试 1 次，仍失败则下游标记 `partial_result` 继续 |
| 失败（不可恢复） | 下游用降级策略尽力完成，结果中标注缺失环节 |

**验收标准**：
- [x] SupervisorAgent 用 LLM（非关键词）判断是否需要分解
- [x] 支持 sequential / parallel / hybrid 三种执行策略
- [x] DAG 依赖正确：依赖任务完成前不执行后续任务
- [x] 错误传播：上游失败时下游有明确的 skip/retry/abort 策略，不静默丢失
- [x] LLM JSON 输出解析失败时自动降级到快速路径（关键词并行检测）
- [x] 简单场景不调 Supervisor（保留快速路径）
- [x] 任务计划可追溯：记录在 trace 中供调试
- [ ] LLM 分解耗时 < 2s（P95）— 待基线评测验证

---

### R-MA03：Agent 顺序流水线

**优先级**：P1

**描述**：支持将多个 Agent 串联为 Pipeline，前一个 Agent 的输出自动成为下一个 Agent 的上下文。与 R-MA02 协作：Supervisor 规划出的 sequential 任务自动走 Pipeline。

**用户故事**：
- 作为用户，我希望"先总结文档 → 再检查总结质量 → 最后格式化"这样的多步处理能自动串联。

**上下文窗口管理**：
- Pipeline 中前一步的完整输出可能很长（如 TechnicalAgent 输出 3000 token 分析），直接传给下一步容易超出模型上下文窗口
- `PipelineStep` 支持 `context_mode` 配置：
  - `"full"` — 完整传递上一步输出（默认）
  - `"summary"` — 先调用轻量 LLM 对上一步输出做摘要（≤ `max_context_tokens`），再传给下一步
  - `"key_points"` — 仅提取关键结论和行动项
- 默认 `max_context_tokens = 2048`

**提前终止条件**（典型用例）：
- 质量门：ReviewAgent 判定文档质量分 > 0.9 → 跳过后续纠错步骤
- 信息不足：TechnicalAgent 判定"文档中未找到相关信息" → 跳过后续分析步骤，直接返回

**验收标准**：
- [x] `AgentPipeline` 封装顺序执行，支持 2-5 步
- [x] 每步可访问前面所有步骤的输出
- [x] 支持提前终止（某步骤判定无需继续）
- [x] `PipelineStep` 支持可选的 Critic 审查（`critic_review: bool = False`），与 R-MA01 复用同一 CriticAgent
- [x] 与 R-MA02 Supervisor 无缝对接
- [x] Pipeline 执行轨迹完整记录

---

### R-MA04：ExecutionRouter — 执行策略智能路由

**优先级**：P1

**描述**：在 ReAct 规划与 Agent 执行之间插入路由层，根据请求复杂度动态选择最优执行策略。

**三种策略**：
| 策略 | 适用场景 | 延迟目标 |
|---|---|---|
| Direct Tool | 简单事实查询 | < 1s |
| Bounded ReAct | 中等复杂度（当前流程） | < 5s |
| Plan-and-Solve | 高复杂度多步任务 | < 15s |

**两级复杂度评估**（避免简单查询也调 LLM 评估）：
```
Level 1（零延迟规则引擎）:
  - 消息长度 < 20 字符 → Direct Tool
  - 命中 GREETING 集合 → Direct Tool
  - 命中明确复杂关键词（"对比"、"评估风险"、"差异分析"）→ Plan-and-Solve
  - 无法判定 → 进入 Level 2（LLM 评估）

Level 2（LLM 评估）:
  - 调用轻量 prompt 打分 0-1
  - 0~0.3 → Direct Tool，0.3~0.7 → Bounded ReAct，0.7~1.0 → Plan-and-Solve
```

**与 R-MA02 Supervisor 的关系**（明确调用层级）：
```
ExecutionRouter（外层调度器）
  ├─ direct      → 直接工具调用（不调 Agent）
  ├─ boundedReAct → 现有 ReAct + Agent 流程（不调 Supervisor）
  └─ planAndSolve → SupervisorAgent 任务分解 → DAGExecutor / AgentPipeline → Agent 执行
```
Router 是外层调度器，Supervisor 是 Plan-and-Solve 路径的内部实现。

**验收标准**：
- [x] 两级复杂度评估：规则引擎（零延迟）优先，无法判定才调 LLM
- [x] 三条路径均可独立工作
- [x] Router 与 Supervisor 调用层级明确：Router 选策略，Supervisor 在 planAndSolve 路径内做任务分解
- [x] 策略选择有 trace 记录（为什么选、是否有效）
- [x] 降级：Plan-and-Solve 失败时自动退回 Bounded ReAct
- [ ] 策略分布可监控（/monitor 可见各策略调用比例）— 指标待接入

---

### R-MA05：Agent-as-Tool 互调机制

**优先级**：P2

**描述**：将 Agent 封装为标准 Tool，允许 Agent 在执行过程中调用其他 Agent 的能力。例如 TechnicalAgent 分析时调用 ReviewAgent 审校某段文本。

**约束**：
- 调用深度 ≤ 2 层（防止无限递归）
- 被调用 Agent 获得独立上下文，不污染主 Agent 对话
- 结果以 Tool Result 格式返回

**验收标准**：
- [x] `AgentTool` 包装类，符合 MCP Tool 接口规范
- [x] Agent 可在 system prompt 中声明可用的 AgentTool
- [x] 深度限制生效：超过 2 层返回错误
- [x] 互调记录可追踪

---

### R-MA06：Agent Card 标准化

**优先级**：P3（远期）

**描述**：为每个 Agent 定义标准化的能力声明（参考 Google A2A AgentCard），支持声明式注册和外部发现。

**验收标准**：
- [x] `AgentCard` 数据类：name、description、skills、input/output schema
- [x] Agent 注册时自带 Card，Orchestrator 自动汇总
- [x] `GET /a2a/agent-card/{agent_type}` 端点 + `GET /a2a/agent-cards` 列表端点
- [x] 未来可对接外部 A2A 兼容 Agent

---

### R-MA07：多 Agent 链路的流式响应反馈

**优先级**：P1

**描述**：多 Agent 协作链路（Router → Supervisor → Pipeline → Critic）使端到端延迟从 ~3s 增长到 ~10-15s。没有中间状态推送，用户会面对长时间空白等待。需要在最终答案返回前，向客户端推送处理进度。

**用户故事**：
- 作为用户，当我提交复杂文档分析请求时，我希望看到"正在分析文档结构…"→"正在对比差异…"→"正在审查回答质量…"这样的进度反馈，而不是长时间无响应。

**中间状态推送方案**（增强版 SSE 事件类型）：

| 事件类型 | 触发时机 | 数据 |
|---|---|---|
| `progress` | 阶段切换 | `{stage, message}` |
| `task_start` | 子任务开始执行 | `{task_id, agent, instruction_summary}` |
| `task_done` | 子任务完成 | `{task_id, status, duration_ms}` |
| `partial` | 流式输出片段（可选） | `{task_id, delta_text}` — LLM 支持 streaming 时启用 |
| `error` | 子任务失败 | `{task_id, error, strategy: "skip\|retry\|abort"}` |
| `done` | 全部完成 | `{content, traces}` |
| `heartbeat` | 每 15s 无其他事件时 | `{}` — 保持连接，防止代理超时断开 |

示例流：
```
SSE event: progress  → {"stage":"routing",   "message":"正在评估请求复杂度…"}
SSE event: task_start → {"task_id":1, "agent":"technical", "instruction_summary":"分析文档A接口定义"}
SSE event: task_done  → {"task_id":1, "status":"success", "duration_ms":3200}
SSE event: task_start → {"task_id":2, "agent":"technical", "instruction_summary":"分析文档B接口定义"}
SSE event: task_done  → {"task_id":2, "status":"success", "duration_ms":2800}
SSE event: progress   → {"stage":"reviewing", "message":"正在审查回答质量…"}
SSE event: done       → {"content":"…最终回答…", "traces":[…]}
```

**取消传播机制**：
- 客户端断开 SSE 连接时，触发 `asyncio.Event` 取消信号
- DAGExecutor 每个子任务执行前检查取消信号
- 取消时：已完成任务结果保留在 `partial_result` 中，未开始任务标记为 `cancelled`
- 已发出的 LLM 请求无法中断（模型侧限制），但其结果不再传给下游
- Orchestrator 的 `run()` 增加可选 `cancel_event` 参数

**验收标准**：
- [x] `/chat` 和 `/documents/chat` 支持 `Accept: text/event-stream` 返回 SSE 流
- [x] 每个执行阶段推送一条 `progress` 事件（不含敏感内部信息）
- [x] 最终结果以 `done` 事件推送，包含完整回答和执行轨迹
- [x] 非流式模式（原 `/chat` 行为）不受影响，向后兼容
- [x] 中间状态消息可配置开关（`STREAM_PROGRESS=enabled/disabled`）

---

### R-MA08：Token 成本追踪与预算控制

**优先级**：P1

**描述**：多 Agent 链路使单次请求的 LLM 调用次数从 ~2 次（意图识别 + Agent）增加到 ~5-7 次（Router + Supervisor + N×Agent + Critic + 修订），需要在每次请求中追踪 Token 消耗和预估成本，防止上线后预算失控。

**用户故事**：
- 作为系统管理员，我需要在 `/monitor` 中看到每次请求的 Token 消耗和日均费用。
- 作为开发者，我需要 trace 中记录每个环节的 Token 数，用于定位成本热点。

**验收标准**：
- [x] `CostTracker` 工具类，记录每次 LLM 调用的 `{model, prompt_tokens, completion_tokens, latency_ms}`
- [x] 每次请求的 trace 中附带 `total_tokens` 和 `estimated_cost`（按模型单价计算）
- [x] 环境变量 `MAX_TOKENS_PER_REQUEST` 做硬上限保护（默认 32768）
- [ ] `/monitor` 暴露 `cost_per_request_p95`、`daily_cost`、`tokens_per_strategy` 指标 — 指标待接入
- [x] 接近预算阈值时（`DAILY_BUDGET_ALERT`）触发告警日志

---

### R-MA09：并行结果 LLM 综合（SynthesisAgent）

**优先级**：P1

**描述**：当前并行 Agent 执行后对结果做纯字符串拼接（`"\n\n".join(parts)`），各 Agent 输出之间不做冲突消解、无归属标注、直接暴露内部标签给最终用户。需要新增 SynthesisAgent，在并行/DAG 执行完成后用一次 LLM 调用将多 Agent 输出综合为单一结构化报告。

> **🟢 已实现**：`agents/synthesis_agent.py`（200+ 行）+ Orchestrator 集成 + 20 条单元测试。详见 `SYNTHESIS_AGENT_AND_AGENT_AS_TOOL_PLAN.md`。

**问题诊断**（2026-06-10 对照第 3 章分析发现）：

| 维度 | 第 3 章最佳实践（Google ADK） | DocFlow 现状 |
|------|------------------------------|-------------|
| 并行结果合并 | SynthesisAgent 做结构化综合报告，含归属标注 | `"\n\n".join(["[technical]\n...", "[review]\n..."])` 纯拼接 |
| 矛盾处理 | 标注分歧，并列呈现 | 不做检测，可能输出矛盾结论 |
| 用户体验 | 最终用户看到统一报告 | 暴露内部 Agent 标签 |

**用户故事**：
- 作为用户，当我提出涉及多个方面的复合问题时，我希望收到一份统一、连贯的综合报告，而不是多个专家各自输出拼在一起。
- 作为用户，当不同专家意见矛盾时，我希望能看到双方观点并列呈现，由我自行判断。

**SynthesisAgent 设计原则**：
1. **信息来源**：所有事实必须来自源 Agent 输出，不引入新知识（防幻觉）
2. **冲突处理**：矛盾时并列呈现双方观点，标注"⚠️ 观点分歧"，不自行裁决
3. **归属标注**：每条结论标注来源专家
4. **降级保护**：LLM 调用失败时退回现有拼接逻辑

**适用范围**：
- `run_parallel()` 多 Agent 并行执行后
- `_run_with_supervisor()` DAG 多子任务执行后
- 单 Agent 执行时跳过综合（优化）

**验收标准**：
- [x] `SynthesisAgent` 独立于业务 Agent，只做综合不生成新内容
- [x] 综合报告包含：概述、详细分析、观点分歧（如有）、关键发现、建议
- [x] 每条事实性结论可追溯到源 Agent
- [x] Agent 间矛盾时标注双方观点，不做单方面裁决
- [x] 单 Agent 场景跳过综合（避免多余延迟）
- [x] LLM 综合失败时降级为现有拼接逻辑
- [ ] 综合耗时 < 2s（P95）— 待基线评测验证
- [x] 通过环境变量 `SYNTHESIS_ENABLED` 控制开关

---

### R-MA10：子 Agent 上下文隔离（深度研究模式）

**优先级**：P1

**来源**：learn-claude-code s06 Subagent

> 📎 **现行需求文档**：`MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md`  
> 📎 **现行实施计划**：`../plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md`

**描述**：当前多 Agent 协作是**并行派发**（同一问题给多个 Agent），缺少**上下文隔离**的子任务模式。子 Agent 拥有独立的 `messages[]`，做深度研究后只回传结论，中间过程（如读了 20 个 chunk、做了 3 轮改写）不污染主 Agent 上下文。

**与现有 R-MA05（Agent-as-Tool）的区别**：

| | R-MA05 Agent-as-Tool | R-MA10 Subagent |
|---|---|---|
| 定位 | Agent 间能力互调 | 上下文隔离的深度研究 |
| 上下文 | 共享主对话 | 独立 messages[] |
| 回传 | Tool Result | 文本结论（中间过程丢弃） |
| 递归 | 深度 ≤ 2 层 | 禁止递归（无 spawn 工具） |

**适用场景**：
- 主 Agent 说"对比文档 A 第 3 章和文档 B 第 5 章"→ spawn 两个子 Agent 各自深入检索一个文档，回传摘要
- 主 Agent 保持对用户问题的完整理解，不被各文档的检索噪音干扰

**核心验收标准**（旧 R-SUB01~R-SUB09 已并入现行隔离加固文档）：
- [x] 新增 `agents/subagent.py`，实现 `spawn_subagent()` 核心函数
- [x] 子 Agent 独立的 `messages[]` + 受限工具集（白名单-黑名单过滤）
- [x] 子 Agent 最大步数限制（默认 20 步）+ 超时保护（默认 120s）
- [x] 子 Agent 的工具调用仍经过 Hook 系统
- [x] 主 Agent 可并行 spawn 多个子 Agent（`spawn_subagents_parallel`）
- [x] AgentTool 新增 `isolated=True` 模式
- [x] Supervisor DAGExecutor 支持 `execution_mode: "isolated"`
- [x] 父级只读缓存支持白名单工具、规范化键和默认 50 条上限
- [x] 失败降级返回结构化错误码：`timeout`、`max_steps`、`llm_error`、`all_tools_failed`

---

### R-MA13：并发一致性与冲突控制协议

**优先级**：P1

**来源**：多 Agent 并发执行一致性实践 / 分布式协作控制模式

**描述**：当前系统已经具备部分并发安全基础：`BaseAgent` 会把只读工具分批并发、非安全工具串行执行；`ToolManifest` 已有 `read_write`、`requires_approval`、`concurrency_safe` 元数据；Supervisor DAG 支持依赖、取消和失败传播；SynthesisAgent 能标注部分语义矛盾。但这些能力仍是局部机制，尚未形成一套统一的“共享状态如何被写、共享资源如何被占用、冲突如何被检测并审计”的协议。

多 Agent 并发不是单纯提高吞吐，而是把分布式协作中的一致性问题引入 Agent 系统。需要在系统层约束共享资源和共享状态，不能只依赖 prompt 要求 Agent “不要冲突”。

**冲突类型**：

| 类型 | 典型场景 | 目标处理 |
|---|---|---|
| 状态冲突 | 多个 Agent 同时修改同一任务状态、协议记录、memory 条目或中间结果 | 通过单写者、状态机和版本检查拒绝非法覆盖 |
| 资源冲突 | 多个 Agent 同时调用写工具、编辑同一文档、导出同一文件或操作同一外部对象 | 通过 `resource_key` 级 lease/lock 串行化写操作 |
| 语义冲突 | Technical/Review/Synthesis 给出互相矛盾的结论、风险等级或处理建议 | 通过证据归属、并列呈现、Critic/Synthesis 标注和必要时升级人工确认处理 |

**目标协议**：

1. **单写者模型**：同一个共享可变状态必须有明确 owner。其他 Agent 只能提交 proposal、patch 或 review comment，不能直接覆盖 owner 的结果。
2. **资源锁 / Lease**：所有写工具必须声明 `resource_key`，同一 `user_id + conv_id + resource_key` 下的写操作按 lease 串行执行；lease 必须有超时和释放路径，避免死锁。
3. **乐观并发控制**：文档、任务记录、memory 写入和协议记录更新必须携带 `expected_version`、`updated_at` 或等价 revision。版本不匹配时返回结构化 `CONFLICT`，由上层决定重读、重试、合并或升级。
4. **状态机约束**：任务、协议和工具审批记录只能按预定义流转，例如 `queued -> running -> succeeded/failed/cancelled/dead_letter`，拒绝乱跳和重复完成。
5. **语义冲突标注**：SynthesisAgent/Critic 不应静默合并相互矛盾的结论；必须保留来源 Agent、证据引用、置信度或备注说明。
6. **审计 trace**：`route_trace` / tool trace 必须记录资源键、锁 owner、版本号、冲突类型、重试次数、降级或升级原因，方便复盘。

**与现有能力的关系**：

| 现有能力 | 复用方式 | 需要补强 |
|---|---|---|
| `ToolManifest.concurrency_safe/read_write/requires_approval` | 作为工具调度的事实来源 | 消除与 `CONCURRENCY_SAFE_TOOLS` 的重复白名单漂移；写工具补 `resource_key` |
| `partition_tool_calls()` | 保留只读批量并发、写操作单独批次 | 对同一资源的非安全工具增加资源锁，而不是只靠“单个 unsafe 批次” |
| Supervisor DAG | 保留拓扑排序、并发层、失败传播 | 给 TaskResult / SubTask 增加状态机校验和版本化更新 |
| `task_system` lease | 复用任务认领和过期思路 | 统一到 Agent 协作状态，不只用于后台任务队列 |
| SynthesisAgent | 继续负责最终综合 | 冲突检测从关键词规则升级为结构化 conflict record |

**验收标准**：

- [ ] 工具并发调度以 `ToolManifest.concurrency_safe/read_write` 为主数据源，并检测 `CONCURRENCY_SAFE_TOOLS` 与 manifest 的漂移。
- [ ] 写工具调用必须带 `resource_key`；同一请求/会话内相同 `resource_key` 的写操作不会并发执行。
- [ ] lease/lock 支持 owner、ttl、释放、超时恢复和 trace 记录。
- [ ] 文档、任务、memory、协议记录的写入支持 `expected_version` 或等价 revision；版本不匹配返回结构化冲突错误。
- [ ] Agent 协作任务状态只允许预定义流转，重复完成、失败后改成功、取消后继续写入等路径被拒绝。
- [ ] SynthesisAgent/Critic 输出结构化语义冲突记录：`conflict_type`、`sources`、`claims`、`evidence_refs`、`resolution`。
- [ ] 测试覆盖只读工具并发、同资源写串行、不同资源写可并行、CAS 冲突、状态机非法跳转、DAG 失败传播和语义冲突 trace。

**不做范围**：

- 不实现完整分布式事务协调器或两阶段提交。
- 不为每个 Agent 引入独立进程级调度器；首期在当前 Orchestrator / ToolManager / TaskSystem 内完成。
- 不让 SynthesisAgent 对无证据的语义冲突做最终裁决；只能标注、并列呈现或升级。

---

### R-MA11：生成-审校结构化协议

**优先级**：P2

**来源**：learn-claude-code s16 Team Protocols

**描述**：当前 Critic-Reviewer（R-MA01）是隐式闭环——Orchestrator 内部调用 Critic，无形式化协议。当文档生成能力上线后，生成 Agent 与审校 Agent 之间需要结构化的 request-response 协议：有 `request_id` 关联、状态机追踪（pending→approved/rejected）、超时自动拒绝。

**验收标准**：
- [ ] 新增 `agents/protocols.py`，实现 `ProtocolState` 状态机
- [ ] 协议类型：`review_request/response`、`revision_request/response`、`approval_request/response`
- [ ] request_id 关联请求与回复
- [ ] 超时自动拒绝（默认 300s）
- [ ] 与现有 CriticAgent 集成：Critic "不通过" → 自动生成 revision_request

---

### R-MA12：专用 Agent 角色 + 文件收件箱通信

**优先级**：P3

**来源**：learn-claude-code s15 Agent Teams + s17 Autonomous Agents

**描述**：为文档生成场景引入专用 Agent 角色（Researcher / Writer / Reviewer / Formatter），通过文件收件箱（JSONL）异步通信，空闲时自动认领任务。

**验收标准**：
- [ ] 4 个专用 Agent 类型，各有专属 system prompt 和工具子集
- [ ] 文件收件箱通信（`.inbox/{agent_name}.jsonl`）
- [ ] Agent 空闲时轮询 inbox + 任务板，自动认领任务
- [ ] 与现有 AgentOrchestrator 集成

---

## 3. 不做范围（明确排除）

- ❌ 多租户企业 SaaS 级 Agent 隔离
- ❌ Agent 间实时流式辩论（Debate pattern）
- ❌ 完整的 A2A 协议服务端实现（仅做 AgentCard 声明）
- ❌ 完整分布式事务协调器 / 两阶段提交
- ❌ Agent 的自动扩缩容（水平扩展由 Docker Compose 处理）
- ❌ Agent 付费/计费

---

## 4. 优先级总结

| 编号 | 需求 | 优先级 | 状态 | 理由 |
|---|---|---|---|---|
| R-MA01 | Critic-Reviewer 质量把关 | **P0** | 🟢 已完成 | 直接提升回答质量，改动小效果大 |
| R-MA02 | LLM Supervisor 任务分解 | **P0** | 🟢 已完成 | 解决关键词协作最大短板 |
| R-MA03 | Agent 顺序流水线 | **P1** | 🟢 已完成 | R-MA02 的自然延伸 |
| R-MA04 | ExecutionRouter 策略路由 | **P1** | 🟢 已完成 | IMPLEMENTATION_TRACKER 已计划 |
| R-MA07 | 多 Agent 链路流式响应 | **P1** | 🟢 已完成 | 补偿多 Agent 引入的延迟增长，保证用户体验 |
| R-MA08 | Token 成本追踪与预算控制 | **P1** | 🟢 已完成 | 多 Agent 链路 Token 消耗倍增，需可控 |
| R-MA09 | 并行结果 LLM 综合（SynthesisAgent） | **P1** | 🟢 已完成 | 修复并行结果纯拼接的用户体验缺口 |
| R-MA10 | 子 Agent 上下文隔离（深度研究） | **P1** | 🟢 已完成 | 长文档交叉检索不污染主对话上下文；现行边界见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` 和 `../plans/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` |
| R-MA13 | 并发一致性与冲突控制协议 | **P1** | ⚪ 未开始 | 多 Agent 并发写共享状态/资源时必须有系统级冲突检测、锁和版本协议 |
| R-MA05 | Agent-as-Tool 互调 | **P2** | 🟢 已完成 | 灵活性强但复杂度高，等 P0/P1 稳定 |
| R-MA11 | 生成-审校结构化协议 | **P2** | ⚪ 未开始 | 文档生成场景的形式化握手 |
| R-MA06 | Agent Card 标准化 | **P3** | 🟢 已完成 | 远期标准化，不阻塞核心功能 |
| R-MA12 | 专用 Agent 角色 + 收件箱通信 | **P3** | ⚪ 未开始 | 多 Agent 文档团队的完整形态 |
