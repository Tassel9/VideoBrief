# DocFlow 异常处理与恢复增强 — 需求规格

日期：2026-06-10

> 文档定位：DocFlow 在"异常处理与恢复"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前与第12章（异常处理和恢复）最佳实践的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/EXCEPTION_HANDLING_RECOVERY_PLAN.md`。
> 前置分析：`第12章对照分析`（2026-06-10 对话中已完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 对照分析结论

经与《Building Effective Agents》第12章（异常处理和恢复 / Exception Handling and Recovery）对照分析，DocFlow 已有的异常处理能力**覆盖面较广**——在错误检测、错误处理和恢复三个维度上都有落地。真正的差距集中在 **"LLM 调用层重试"**、**"事务性回滚"** 和 **"死信队列消费"** 三个环节。

| 维度 | 第12章最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 工具参数校验 | JSON Schema 校验必填和类型 | `_validate_params()` ✅ | — |
| API 错误码检测 | 检查 HTTP 状态码 | `AsyncLLMMessages.create()` 抛 `RuntimeError` ✅ | — |
| 超时检测 | 工具调用超时 | `Tool.timeout_s` + `asyncio.wait_for` ✅ | — |
| 熔断器 | 连续失败后自动断开 | `CircuitBreaker` 三态熔断（CLOSED/OPEN/HALF_OPEN）✅ | — |
| 监控 + 异常检测 | Z-score / 滑动窗口 | `PerformanceMonitor` + `AnomalyDetector` ✅ | — |
| 日志记录 | 关键路径结构化日志 | `logging` 全覆盖 ✅ | — |
| 重试机制（工具/Agent层） | 多层级重试 | Worker 3次重试、ReAct 三级降级、Critic 修订闭环 ✅ | — |
| 回退/Fallback | 多级回退策略 | ReAct FC→Planner→Direct 三级降级链 ✅ | — |
| 降级结果 | 工具不可用时返回有意义降级 | `_fallback_result()` 调用 `Tool.fallback` handler ✅ | — |
| 通知机制 | 告警 + Webhook | `Alert` + Prometheus + Webhook ✅ | — |
| 诊断分析 | 执行轨迹追踪 | `ToolTrace` + Z-score `AnomalyDetector` ✅ | — |
| 自我纠正 | 审查-修订闭环 | Critic-Reviewer（R-MA01）闭环 ✅ | — |
| 升级机制 | 自动升级到人工 | `AgentType.ESCALATION` + `_needs_escalation()` ✅ | — |
| LLM 调用层重试 | 429/5xx 自动重试 | **❌ 无。`AsyncLLMMessages.create()` 不重试** | **严重** |
| 事务性状态回滚 | 失败后撤销已写入数据 | **❌ 无。Worker 失败后 ChromaDB 已写入数据不回滚** | **高** |
| 死信队列消费 | 死信恢复流程 | **❌ 只写入 `docflow:jobs:dead`，不消费** | **高** |
| 跨服务健康检查 | Agent/Tool/Worker/Provider 心跳 | **❌ 无** | 中 |
| LLM Provider 故障切换 | 主 Provider 不可用时自动切换 | **❌ 无。只依赖单一 DeepSeek endpoint** | 中 |

### 1.2 核心问题示意

```text
当前异常处理链路（已覆盖 ✅）：
  工具调用 → 参数校验 → 熔断检查 → 超时保护 → 降级结果
  Agent 执行 → 三级降级链 → 升级人工
  Worker 任务 → 3次重试 → 死信队列（只写不读）

缺失链路（需补齐 ❌）：
  1. LLM API 调用 → 5xx/429 → ❌ 直接抛异常，无自动重试
  2. Worker 失败 → ChromaDB 已写入 → ❌ 无法回滚，残留脏数据
  3. 死信消息 → ❌ 无人消费，永久丢失
  4. Provider 宕机 → ❌ 无备用 Provider，服务不可用
```

### 1.3 设计原则

| 原则 | 说明 |
|---|---|
| 渐进增强 | 不重构已有正常工作的异常处理链，只在缺失点补齐 |
| 自愈优先 | LLM 重试、死信重放优先于人工干预 |
| 可观测 | 所有异常恢复行为必须有日志 + 指标暴露 |
| 不阻塞用户 | 恢复失败时最终降级到友好提示，不无限重试 |

---

## 2. 需求列表

### R-EH01：LLM API 调用自动重试

**优先级**：P0（必须）

**描述**：`AsyncLLMMessages.create()` 和 `AsyncLLMClient` 在遇到可重试错误（HTTP 429、5xx、网络超时）时自动重试，使用指数退避策略。这是多 Agent 链路中最薄弱的单点——一次 LLM 调用失败可能导致整个 ReAct 循环中断。

**当前痛点**：
- `AsyncLLMMessages.create()` 在 `response.is_error` 时直接 `raise RuntimeError`
- 没有区分可重试错误（429/5xx/ConnectionError）和不可重试错误（401/403/400）
- ReAct 循环中每步工具调用都依赖 LLM，单点故障放大到整条链路

**用户故事**：
- 作为系统运维，当 DeepSeek API 偶尔返回 429（限流）时，系统应自动退避重试，用户无感知。

**验收标准**：
- [ ] `AsyncLLMMessages.create()` 新增 `max_retries` 参数（默认 3）
- [ ] 可重试错误：429、5xx（502/503/504）、`httpx.TimeoutException`、`httpx.ConnectError`
- [ ] 不可重试错误：401、403、400，直接抛出
- [ ] 指数退避：1s → 2s → 4s，加 ±25% 随机抖动
- [ ] 重试耗尽后抛出带 `retry_count` 的异常
- [ ] 每次重试记录 WARNING 日志

---

### R-EH02：LLM Provider 故障切换（Fallback Provider）

**优先级**：P1（重要）

**描述**：当主 LLM Provider 不可用时（连续失败超过阈值），自动切换到备用 Provider（如 Qwen）。

**当前痛点**：
- `AsyncLLMClient` 构造函数只接受单一 `base_url`
- 所有 LLM 调用走同一 endpoint，无冗余

**用户故事**：
- 作为系统运维，当 DeepSeek 服务中断时，系统自动切换到 Qwen 继续服务，用户基本无感知。

**验收标准**：
- [ ] `AsyncLLMClient` 支持多 Provider 配置（`providers: List[ProviderConfig]`）
- [ ] `ProviderConfig` 含 `name`、`api_key`、`base_url`、`models`、`priority`
- [ ] 主 Provider 连续失败 3 次 → 自动切换到下一个 priority
- [ ] 熔断的 Provider 在 60s 后进入 HALF_OPEN 探测
- [ ] 切换事件记录 WARNING 日志 + Prometheus counter
- [ ] 模型名称自动适配（如 `deepseek-v4-flash` → `qwen-turbo`）

---

### R-EH03：文档处理事务性回滚

**优先级**：P1（重要）

**描述**：Worker 处理文档失败时，清理已写入 ChromaDB 的向量数据，避免残留脏数据。

**当前痛点**：
- `_process_ingest()` 中 ChromaDB `index_document()` 先于后续步骤执行
- 后续步骤（chunk_persist、post_process）失败时，ChromaDB 中已写入的向量无法回滚
- 用户重新上传同一文档时可能产生重复向量

**用户故事**：
- 作为用户，当我上传的文档处理失败时，系统不应留下"半个文档"的索引数据，重新上传时也不会出现重复。

**验收标准**：
- [ ] `DocumentKnowledgeBase` 新增 `delete_document(doc_id)` 方法
- [ ] Worker `_process_ingest()` 失败时（catch 块中）调用 `delete_document()`
- [ ] 重试时检查 ChromaDB 是否已有旧数据，有则先删除再索引
- [ ] 删除操作失败时记录 ERROR 日志但不阻断重试流程

---

### R-EH04：死信队列消费与重放

**优先级**：P1（重要）

**描述**：为 `docflow:jobs:dead` 死信队列提供消费能力，支持手动或定时重放失败任务。

**当前痛点**：
- `_retry_or_fail()` 在重试耗尽后将消息写入 `docflow:jobs:dead`
- 没有任何消费者读取死信队列
- 失败的任务永久丢失，无法事后恢复

**用户故事**：
- 作为系统运维，当文档处理因临时问题（如磁盘满）全部失败后，修复环境后能一键重放失败任务。

**验收标准**：
- [ ] 新增 `DeadLetterConsumer` 类或 Worker 方法
- [ ] 支持 `GET /api/admin/dead-letter` 查看死信列表
- [ ] 支持 `POST /api/admin/dead-letter/{message_id}/replay` 单条重放
- [ ] 支持 `POST /api/admin/dead-letter/replay-all` 批量重放
- [ ] 重放时重置 `attempts` 计数
- [ ] 重放成功后 ACK 原死信消息

---

### R-EH05：跨服务健康检查

**优先级**：P2（可选）

**描述**：暴露 Agent、Tool、Worker、LLM Provider 各级的健康状态，供监控系统消费。

**当前痛点**：
- 只有 `/health` 检查 HTTP 服务存活
- 无法判断 ChromaDB、Redis、LLM API 是否健康
- Monitor 的异常检测依赖"请求驱动"（有请求才能发现异常）

**用户故事**：
- 作为系统运维，我能在 Grafana 面板上实时看到所有依赖服务的健康状态，并在某服务异常时收到告警。

**验收标准**：
- [ ] 新增 `HealthChecker` 类
- [ ] 检查项：ChromaDB（heartbeat）、Redis（PING）、LLM API（轻量模型列表请求）、Worker（Stream 消费者状态）
- [ ] `/health` 扩展为结构化 JSON 响应，含各组件状态
- [ ] `PerformanceMonitor` 定期（每 30s）触发健康检查
- [ ] 不健康组件打 ERROR 日志 + Prometheus gauge

---

### R-EH06：Agent 循环内 LLM 输出截断恢复

**优先级**：P1（重要）

**来源**：learn-claude-code s11 Error Recovery — max_tokens 升级 + 续写提示

**描述**：Agent 循环内 LLM 输出被 `max_tokens` 截断时，自动升级上限并重试；升级后仍截断则注入续写提示让模型接着输出。与 R-EH01（HTTP 层重试）互补——R-EH01 处理网络层故障，R-EH06 处理应用层截断。

**当前痛点**：
- `_handle_react()` 和 `_call_llm_with_tools()` 使用固定 `max_tokens=1024`
- 复杂 RAG 回答（多文档对比 + 冲突分析）常在第 800-1000 token 处被截断
- 截断后没有恢复路径，直接返回不完整回答

**验收标准**：
- [ ] `_call_llm_with_tools()` 检测 `finish_reason == "length"`（或等价信号）
- [ ] 第一次截断：升级 `max_tokens` 到 8192，**不追加截断输出**，重试同一请求
- [ ] 升级后仍截断：保存截断输出到 messages，注入续写提示 `"Continue directly — no recap."`，最多 3 次
- [ ] 3 次续写后仍截断：返回已有内容 + `[输出被截断]` 标记
- [ ] 每次升级/续写记录 WARNING 日志
- [ ] 与 R-EH01 HTTP 层重试互不干扰（先 R-EH01 网络重试 → 成功 → R-EH06 截断检查）

---

### R-EH07：Agent 循环内上下文超限恢复

**优先级**：P1（重要）

**来源**：learn-claude-code s11 Error Recovery — prompt_too_long → reactive compact

**描述**：当 LLM API 返回 `prompt_too_long` 错误时，触发比正常压缩更激进的应急裁剪（reactive compact），然后重试。当前 DocFlow 遇到此错误直接失败。

**验收标准**：
- [ ] `_call_llm_with_tools()` 捕获 `prompt_too_long` / `context_length_exceeded` 错误
- [ ] 触发应急裁剪：只保留头部 2 条 + 尾部 5 条消息
- [ ] 裁剪后重试一次，仍失败则返回友好错误提示
- [ ] 与 R-DG04 四层压缩配合：L1-L3 常规压缩 + L4 reactive compact 应急

---

## 3. 优先级总结

```text
P0（必须，阻塞生产上线）：
  R-EH01  LLM API 调用自动重试

P1（重要，影响可靠性）：
  R-EH02  LLM Provider 故障切换
  R-EH03  文档处理事务性回滚
  R-EH04  死信队列消费与重放
  R-EH06  Agent 循环内 LLM 输出截断恢复
  R-EH07  Agent 循环内上下文超限恢复

P2（可选，锦上添花）：
  R-EH05  跨服务健康检查
```

## 4. 已有能力确认（不需要重复实现）

以下能力已在 DocFlow 中落地，对照第12章属于 ✅ 已完成，**本次不纳入实施范围**：

| 能力 | 实现位置 | 备注 |
|---|---|---|
| 工具参数校验 | `mcp/tool_manager.py:_validate_params()` | JSON Schema required + type 校验 |
| 熔断器（CircuitBreaker） | `mcp/tool_manager.py:CircuitBreaker` | CLOSED/OPEN/HALF_OPEN 三态 |
| 监控异常检测（Z-score） | `monitor/performance_monitor.py:AnomalyDetector` | 滑动窗口 Z-score |
| 告警通知（Webhook） | `monitor/performance_monitor.py:_send_webhook()` | Webhook + Prometheus |
| ReAct 三级降级链 | `agents/base.py:_handle_react_with_fallback()` | FC → Planner → Direct |
| Agent 降级路由 | `agents/orchestrator.py:_execute()` | 专属失败 → GeneralAgent |
| 工具降级（Fallback） | `mcp/tool_manager.py:_fallback_result()` | Tool.fallback handler |
| Critic 审查-修订闭环 | `agents/critic_agent.py` + `orchestrator.py:_review_and_revise()` | R-MA01 |
| Worker 重试 | `workers/document_worker.py:_retry_or_fail()` | max_attempts=3 |
| 升级到人工 | `agents/orchestrator.py:_route()` + `_needs_escalation()` | ESCALATION AgentType |
| 执行轨迹（ToolTrace） | `agents/react_executor.py:ToolTrace` | 含 decision_reason、latency、cached |
| 成本追踪 | `agents/cost_tracker.py:CostTracker` | Token + 美元成本 |
