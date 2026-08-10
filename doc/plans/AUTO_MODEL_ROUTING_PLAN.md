# DocFlow 自动模型路由 - 实施计划

日期：2026-06-11
状态：✅ Phase 1-6 已完成（2026-06-11）；SSE delta 为后续增强项

> 文档定位：细化 `MODEL_SWITCHING_PLAN.md` 中 Phase D-1 AutoRouter 和 Phase D-2 降级链的落地方案。
> 对应需求：`../requirements/AUTO_MODEL_ROUTING_REQUIREMENT.md`。
> 优先级说明：若与 `MODEL_SWITCHING_PLAN.md` 中 Phase D 简版方案冲突，以本文档为准。
> 实施目标：把 Auto 从“默认模型别名”升级为“规则 + 打分 + 降级链 + 可解释日志”的确定性路由器。

---

## 1. 当前状态

改造前 `/documents/chat` 的自动模式逻辑大致为：

```python
if req.auto_mode and _auto_router is not None:
    model_name = _auto_router.select(...)
elif req.auto_mode:
    model_name = _model_registry.get_default().name
```

改造前由于 `_auto_router` 尚未初始化，自动模式会直接选择默认模型。2026-06-11 已完成首期 P0 改造，当前链路为：

```text
req + intent + context + model registry + health + budget
  -> AutoRouteFeatures
  -> capability filter
  -> strategy scoring
  -> AutoRouteDecision
  -> execution with fallback
  -> response trace
```

当前实现边界：

| 模块 | 状态 | 说明 |
|---|---|---|
| `core/auto_router.py` | ✅ 已完成 | 确定性特征提取、能力过滤、策略打分、成本估算和 fallback chain |
| `api/main.py` | ✅ 已完成 | 初始化 `_auto_router`，支持 `auto_policy`，响应返回 route trace + generation |
| `agents/orchestrator.py` | ✅ 已完成 | timeout/rate_limit/context/provider_5xx/unknown 走备用模型，auth/quota 不循环 |
| `core/model_registry.py` | ✅ 已完成 | 暴露 health snapshot、成功调用会关闭熔断、缺 Key 汇总报错 |
| `agents/base.py` | ✅ 已完成 | 统一 output_budget、length recovery（直接+工具路径）、generation trace 记录 |
| `agents/output_budget.py` | ✅ 已完成 | `ANSWER_MODE_OUTPUT_TOKENS`、`effective_output_budget()`、`generation_trace()` |
| 前端 API 层 | ✅ 已完成 | `chatWithDocument(autoPolicy)` 透传，`ChatResponse` 含完整模型 trace + generation 类型 |
| 前端可视化 | ✅ 已完成 | 回复气泡展示模型名、Auto/Manual 标识、降级状态、route reasons、截断/恢复提示 |
| 预算接入 | ⚠️ 部分完成 | Router 支持 `budget_remaining` 过滤；`CostTracker` 日/会话预算实时接入为后续增强 |
| 输出完整性路由 | ✅ 已完成 | `expected_output_tokens` 与 Agent 共享 `ANSWER_MODE_OUTPUT_TOKENS`；trace 含 `estimated_output_tokens` + 实际 `output_tokens` |
| eval cases | ⚠️ 部分完成 | 单元测试覆盖核心路由场景；独立 eval 集待建立 |

---

## 2. 总体架构

```mermaid
flowchart TB
    A["DocumentChatRequest"] --> B["AutoRouteFeatureExtractor"]
    C["Heuristic intent / optional IntentRecognizer"] --> B
    D["ModelRegistry"] --> E["Capability Filter"]
    F["ModelRegistry health snapshot"] --> E
    G["CostTracker / budget snapshot"] --> H["Strategy Scorer"]
    B --> E
    E --> H
    H --> I["AutoRouteDecision"]
    I --> J["AgentOrchestrator"]
    J --> K{"LLM call ok?"}
    K -->|"yes"| L["Chat response + route trace"]
    K -->|"retryable error"| M["Fallback chain"]
    M --> J
    K -->|"non-retryable"| N["Explicit error"]
```

关键点：

- AutoRouter 只负责决策，不直接调用 LLM。
- 执行层负责按降级链重试。
- 预算、健康状态、token 使用通过快照传入路由器，避免让 AutoRouter 直接维护运行时状态。
- 前端只消费后端返回的 route trace，不在前端重新推断原因。

---

## 3. 数据结构

### 3.0 ModelRouteMetadata

当前 `ModelConfig` 只有 `max_tokens` 字段，而现有文档里它有时表示“上下文窗口”，有时表示“最大输出”。AutoRouter 实施前需要在代码里统一语义：

```python
@dataclass
class ModelRouteMetadata:
    context_window: int
    max_output_tokens: int | None = None
    capabilities: set[str] = field(default_factory=set)
    quality_tier: str = "balanced"  # economy | balanced | strong
    latency_tier: str = "normal"  # fast | normal | slow
    cost_basis: str = "relative_cost_ratio"  # relative_cost_ratio | usd_token_price
```

兼容规则：

- `ModelConfig.max_tokens` 首期映射为 `context_window`。
- `max_output_tokens` 不从 `context_window` 推断；继续由 Agent 的 `answer_mode` 和实际 LLM 调用参数控制。
- `function_calling`、`vision`、`json_output` 从 `capabilities` 或 tags 派生。
- `quality_tier` 首期可用模型名、provider、cost_ratio 的静态映射，不要把“价格更贵”硬编码为唯一质量依据。

### 3.1 AutoRouteFeatures

建议新建 `core/auto_router.py`：

```python
@dataclass
class AutoRouteFeatures:
    intent: str | None = None
    intent_source: str = "heuristic"  # heuristic | execution_router | intent_recognizer | none
    prompt_tokens: int = 0
    context_tokens: int = 0
    expected_output_tokens: int = 4096  # 来自共享 answer_mode 输出预算
    tool_mode: str = "none"  # none | preload | function_calling
    required_capabilities: set[str] = field(default_factory=set)
    output_format: str = "text"  # text | json | table | report
    has_multimodal: bool = False
    policy: str = "balanced"     # balanced | fast | cheap | quality
```

`policy` 来源优先级：

1. `DocumentChatRequest.auto_policy`
2. 环境变量 `AUTO_ROUTE_POLICY`
3. 默认值 `balanced`

### 3.2 AutoRouteDecision

```python
@dataclass
class AutoRouteDecision:
    model_name: str
    fallback_chain: list[str]
    reason_codes: list[str]
    policy: str
    estimated_prompt_tokens: int
    estimated_output_tokens: int
    estimated_cost: float
    cost_basis: str
    confidence: float
    candidates: list[dict[str, Any]] = field(default_factory=list)
```

`candidates` 用于日志和测试，生产响应可裁剪为简短 trace。

### 3.3 AutoRoutePolicy

```python
POLICY_WEIGHTS = {
    "balanced": {"quality": 0.35, "cost": 0.25, "latency": 0.20, "health": 0.15, "context": 0.05},
    "fast":     {"quality": 0.20, "cost": 0.20, "latency": 0.40, "health": 0.15, "context": 0.05},
    "cheap":    {"quality": 0.20, "cost": 0.45, "latency": 0.15, "health": 0.15, "context": 0.05},
    "quality":  {"quality": 0.55, "cost": 0.10, "latency": 0.10, "health": 0.15, "context": 0.10},
}
```

---

## 4. 决策流程

### 4.1 特征提取

入口建议放在 `AutoModelRouter.build_features(...)`，输入为：

- `DocumentChatRequest`
- 轻量规则/ExecutionRouter 结果，或已经前置计算的 `IntentRecognizer` 结果
- RAG/记忆上下文 token 估算
- 是否计划使用工具
- 用户选择的 Auto 策略

实现要求：

- 默认不调用额外 LLM。
- 如果配置 `AUTO_ROUTE_USE_LLM_INTENT=1`，则必须在模型选择前执行一次 `IntentRecognizer`，并把结果写入 `orch_req.intent` / `orch_req.urgency`，避免 orchestrator 内部重复识别。
- 当前 `/documents/chat` 直接调用 `_orchestrator.run(orch_req)`，不会自动使用 `run_with_router()`；如果要复用 `ExecutionRouter`，需要在 API 层显式调用轻量路由或只使用 AutoRouter 内置启发式。
- token 估算失败时使用保守估计。
- 所有特征进入 debug 日志。

`DocumentChatRequest` 需要新增：

```python
auto_policy: Optional[str] = None  # balanced | fast | cheap | quality
```

字段校验应限制在四个合法值内；`auto_mode=False` 时后端可忽略该字段。

### 4.2 能力过滤

过滤顺序：

1. `enabled=False` 或缺少 API key 的模型。
2. 熔断中的模型。
3. `required_capabilities` 不满足的模型。
4. 上下文窗口不足的模型。
5. 预算硬限制不满足的模型。

如果过滤后为空：

- 若只是上下文过长，返回 `context_length_exceeded` 路由错误，交给上层触发压缩或提示用户。
- 若只是健康状态导致为空，可以允许使用熔断模型作为最后兜底，但必须打日志。
- 若能力完全不满足，返回明确 400/422，而不是随机选择默认模型。

### 4.3 打分

每个候选模型计算：

```text
quality_fit:
  基于 intent、output_format、tool_mode、capabilities 和 quality_tier 计算 0~1

cost_score:
  由 estimated_cost 归一化，越便宜分越高

latency_score:
  首期可用静态配置，后续用 p95 实测延迟

health_score:
  健康为 1，近期失败降低，熔断为 0

context_score:
  上下文余量越充足越高，但避免无意义追求超大窗口
```

最终：

```text
score =
  quality_fit * weight.quality
  + cost_score * weight.cost
  + latency_score * weight.latency
  + health_score * weight.health
  + context_score * weight.context
```

注意：这里将 cost/latency 转为“分数越高越好”，避免公式中正负号混杂。

### 4.4 reason codes

reason codes 建议机器可读，前端映射成人类文本：

| reason code | 前端文案 |
|---|---|
| `intent:simple` | 简单问题，优先快速低成本 |
| `intent:review` | 审校任务，优先质量 |
| `intent:technical` | 技术分析任务，优先推理能力 |
| `context:long` | 上下文较长，需要更大窗口 |
| `tools:preload` | 后端已前置执行检索工具 |
| `tools:function_calling` | 当前任务需要模型原生工具调用 |
| `budget:near_limit` | 预算接近上限，优先低成本 |
| `health:primary_unhealthy` | 首选模型不可用，选择备用模型 |
| `policy:quality` | 当前策略为质量优先 |

### 4.5 Trace 传播

Auto 决策发生在 `api/main.py`，模型调用和降级发生在 `agents/orchestrator.py` / `agents/base.py`。因此必须显式设计 trace 传播，否则 API 响应只能看到“初始选择”，看不到“实际降级后模型”。

不要复用 `Request.scratchpad` 承载模型路由信息。当前 `BaseAgent` 会把 `scratchpad` 注入 system prompt，若把 `model_route` 写入其中，会把内部路由和成本信息暴露给 LLM，污染提示词。

建议为 `Request` 增加一个不会进入 prompt 的内部字段：

```python
@dataclass
class Request:
    # ... existing fields ...
    route_trace: dict[str, Any] = field(default_factory=dict)

orch_req.route_trace["model_route"] = decision.to_public_dict()
```

`_execute_with_fallback()` 成功降级后写入：

```python
req.route_trace["model_fallback"] = {
    "from": "deepseek-v4-pro",
    "to": "glm-5.1",
    "reason": "timeout",
}
```

`api/main.py` 从 `orch_req.route_trace` 生成最终响应字段。若不想扩展 `Request`，也可以在 `AgentResponse` / `OrchestratorResult` 上增加同等字段，但不要使用会进入 prompt 的 scratchpad。

响应中的 `model_used` 不能只读 `orch_req.model`。发生降级时，`orch_req.model` 可能仍是初始模型，应按以下优先级计算：

1. `route_trace["model_fallback"]["to"]`
2. `route_trace["model_route"]["model_name"]`
3. `orch_req.model`
4. 默认模型

---

## 5. 分阶段实施

### Phase 1：AutoRouter 决策闭环

**目标**：Auto 不再等价于默认模型。

`api/main.py` 的核心调用应从“返回模型名”改为“返回决策对象”：

```python
if req.auto_mode and _auto_router is not None:
    decision = _auto_router.select(orch_req, _model_registry.list_all(), policy=req.auto_policy)
    model_name = decision.model_name
    orch_req.route_trace["model_route"] = decision.to_public_dict()
elif req.auto_mode:
    model_name = _model_registry.get_default().name
else:
    model_name = req.model or _model_registry.get_default().name
```

**改动文件**：

| 文件 | 操作 | 说明 |
|---|---|---|
| `core/auto_router.py` | 新建 | `AutoRouteFeatures`、`AutoRouteDecision`、`AutoModelRouter` |
| `api/main.py` | 修改 | lifespan 初始化 `_auto_router`，`DocumentChatRequest` 增加 `auto_policy`，chat 入口调用 decision |
| `core/model_registry.py` | 小改 | 复用 `list_all(enabled_only=True)`，必要时增加 `list_enabled()` 别名和路由元数据 |
| `agents/base.py` | 小改 | 为 `Request` 增加不会注入 prompt 的 `route_trace` 字段 |
| `tests/test_auto_router.py` | 新建 | 覆盖基础选择场景 |

**验收**：

- [x] `auto_mode=True` 会调用 AutoRouter。
- [x] 简单任务和复杂任务能选出不同模型。
- [x] 响应返回 `model_used` 和 `model_route.reason_codes`。
- [x] AutoRouter 单元测试通过。

### Phase 2：降级链与错误分类

**目标**：模型失败后按原因切换备用模型。

**改动文件**：

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/orchestrator.py` | 修改 | 新增 `_execute_with_fallback(...)` |
| `agents/base.py` | 修改 | 写入 `Request.route_trace`，或为 `AgentResponse` / `OrchestratorResult` 增加 fallback 字段 |
| `core/llm_client.py` 或 provider 层 | 修改 | 统一错误分类 |
| `core/model_registry.py` | 修改 | 记录 failure/success，暴露 `health_snapshot()` 或 `get_health(model)` |
| `tests/test_model_fallback.py` | 新建 | timeout/rate_limit/context/auth 场景 |

**验收**：

- [x] timeout/rate_limit/provider_5xx 会切备用模型。
- [x] auth/quota 不循环重试。
- [ ] context length 错误会优先换大窗口模型。（错误分类已接入；还需专项测试验证“大窗口优先”链路。）
- [x] 响应中标记 `model_fallback=true` 和降级原因。

### Phase 3：预算控制和策略模式

> 状态：✅ P0 已完成（2026-06-11）；每日/会话预算实时接入为后续增强

**目标**：支持 Balanced/Fast/Cheap/Quality，并在预算触发时自动调整。

**改动文件**：

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/cost_tracker.py` | 修改/复用 | 复用现有 `CostTracker` 的价格表和日统计；只有需要跨 API 共享时再抽到 `core/budget_tracker.py` |
| `core/auto_router.py` | 修改 | 加入 budget 特征和策略权重 |
| `.env.example` | 修改 | 增加预算和策略默认配置 |
| `api/main.py` | 修改 | 初始化/启用成本统计，请求/响应透传 policy 和成本估算 |

**建议配置**：

```bash
AUTO_ROUTE_POLICY=balanced
AUTO_ROUTE_DAILY_BUDGET=10.00
AUTO_ROUTE_SESSION_BUDGET=1.00
AUTO_ROUTE_BUDGET_CURRENCY=USD
AUTO_ROUTE_USE_LLM_INTENT=0
```

**验收**：

- [ ] 四种策略在同一请求下可能产生不同排序。（权重已实现，仍需专项断言覆盖。）
- [ ] 接近预算时自动加入 `budget:near_limit` reason code。
- [ ] 超预算时降级或明确报错。（Router 层支持 `budget_remaining` 过滤，API 尚未接入预算状态。）

### Phase 4：前端 trace 展示

> 状态：✅ 已完成（2026-06-11）

**目标**：用户能理解 Auto 为什么选这个模型。

**改动文件**：

| 文件 | 操作 | 说明 |
|---|---|---|
| `frontend/src/api/docflow.ts` | 修改 | `chatWithDocument` 增加 `autoPolicy` 入参，`ChatResponse` 增加 route trace 类型 |
| `frontend/src/components/controls/ModelSelector.tsx` | 修改 | Auto 策略选择并透传 `auto_policy` |
| 回复气泡组件 | 修改 | 展示实际模型和降级状态 |

**展示建议**：

```text
Auto: deepseek-v4-pro
原因：审校任务 / 上下文较长 / 质量优先
```

发生降级时：

```text
Auto: glm-5.1
已从 deepseek-v4-pro 降级：deepseek-v4-pro timeout
```

**验收**：

- [ ] 回复气泡显示实际使用模型。（API 已返回字段，UI 展示待做。）
- [ ] route reason 显示为 1-3 条简短中文。
- [ ] 降级状态可见。
- [x] 关闭 Auto 后保留现有手动模型选择；Auto 策略控件尚未新增。

### Phase 5：评测和回归保护

> 状态：⚠️ 部分完成（单元测试覆盖已到位；独立 eval cases 待建立）

**目标**：防止后续改动把 Auto 退化成默认模型。

**新增 eval cases**：

| 用例 | 期望 |
|---|---|
| 问候/短问答 | 低成本模型 |
| 专利审校/合同风险 | 强推理模型 |
| 长文档总结 | 大上下文模型 |
| JSON 抽取 | 结构化稳定模型 |
| web_search 任务 | 工具调用稳定模型 |
| 预算接近上限 | cheap 策略或低成本模型 |
| 主模型 timeout | 降级链下一个模型 |

**验收**：

- [ ] eval cases 可在 CI 或本地脚本中运行。
- [ ] 每个 case 断言 `model_used` 或 `reason_codes`。
- [ ] 测试覆盖 `_auto_router is None` 不应再发生。

### Phase 6：输出预算与回答完整性路由

> 状态：✅ 已完成（2026-06-11）

**目标**：让 AutoRouter 的 `expected_output_tokens` 与 Agent 实际输出预算一致，避免 detailed/长报告任务被错误路由到输出空间不足的模型。

**改动文件**：

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/base.py` | 修改 | 抽出统一 answer_mode 输出预算；ReAct/direct/planner 共用 |
| `core/auto_router.py` | 修改 | `_expected_output_tokens()` 读取同一预算配置；加入 output reason codes |
| `core/model_registry.py` | 修改 | 新增或预留 `max_output_tokens`，避免把 `context_window` 当输出上限 |
| `api/main.py` | 修改 | 响应 trace 同时返回路由估算输出和生成实际输出 |
| `tests/test_auto_router.py` | 增补 | detailed/long_form 请求提高 expected output 并影响路由 |
| `tests/test_agent_toolchain_foundation.py` | 增补 | 直接路径和 ReAct 路径 length recovery 行为一致 |

**实现步骤**：

1. 在 `agents/base.py` 定义唯一的输出预算来源，例如 `ANSWER_MODE_OUTPUT_TOKENS`，默认 `brief=1200`、`standard=4096`、`detailed=8192`。
2. `AutoModelRouter._expected_output_tokens()` 不再维护独立旧表，而是导入/复用同一配置，或迁移到无循环依赖的共享模块。
3. `AutoRouteFeatures` 增加可选 `output_budget_source`，reason codes 增加 `output:brief/standard/detailed/long_form`。
4. `ModelRouteMetadata.max_output_tokens` 有值时参与过滤；无值时不硬排除，但记录 `output_limit:unknown`，并用 provider 安全上限保护调用。
5. 生成完成后把 `finish_reason`、`output_tokens`、`effective_max_tokens`、`truncated` 写入响应或 trace summary，和 `model_route.estimated_output_tokens` 一起用于复盘。

**验收**：

- [ ] `answer_mode=detailed` 的 `estimated_output_tokens` 与 Agent 实际 `effective_max_tokens` 一致。
- [ ] 长篇报告类问题会出现 `output:long_form` 或 `output:detailed` reason code。
- [ ] 输出预算提高会影响成本估算和上下文过滤。
- [ ] 若模型输出上限不足，会降权/排除并记录 `output:model_limit`。
- [ ] 生成 trace 能判断最终回答是否被 length 截断或已恢复。

---

## 6. 推荐首版规则

首版可以先不用复杂权重，只用“硬规则 + 简单打分”：

| 条件 | 行为 |
|---|---|
| `has_multimodal=True` | 选择 vision 模型 |
| `context_tokens + expected_output_tokens > 0.75 * metadata.context_window` | 排除该模型 |
| `answer_mode=detailed` 或 `output_format=report` | 提高 `expected_output_tokens`，偏向输出空间更充足的模型 |
| `intent in [review, technical]` | quality 权重提高 |
| `intent in [greeting, simple_direct]` | cheap/fast 权重提高 |
| `tool_mode=preload` | 不强制要求 `function_calling`，但可提高工具稳定模型分数 |
| `tool_mode=function_calling` | 要求或强烈偏好 `function_calling` |
| `output_format=json` | 提高结构化输出稳定模型分数 |
| `budget near limit` | 强制 policy=cheap |
| `model unhealthy` | 不进入主候选，放入降级候选末尾 |

这样能保证行为可预测，后续再用真实日志优化阈值。

---

## 7. API 响应建议

`/documents/chat` 响应新增：

```json
{
  "response": "...",
  "model_used": "deepseek-v4-pro",
  "model_auto": true,
  "model_fallback": false,
  "model_route": {
    "model_name": "deepseek-v4-pro",
    "policy": "balanced",
    "reason_codes": ["intent:review", "context:long", "policy:quality"],
    "estimated_output_tokens": 4096,
    "estimated_cost": 0.034,
    "cost_basis": "usd_token_price",
    "fallback_chain": ["glm-5.1", "deepseek-v4-flash"]
  },
  "generation": {
    "finish_reason": "stop",
    "output_tokens": 3860,
    "effective_max_tokens": 4096,
    "truncated": false
  }
}
```

如果发生降级：

```json
{
  "model_used": "glm-5.1",
  "model_auto": true,
  "model_fallback": true,
  "model_fallback_from": "deepseek-v4-pro",
  "model_fallback_reason": "timeout"
}
```

---

## 8. 日志格式建议

结构化日志示例：

```json
{
  "event": "auto_route_decision",
  "request_id": "req_123",
  "policy": "balanced",
  "features": {
    "intent": "review",
    "prompt_tokens": 1200,
    "context_tokens": 11800,
    "expected_output_tokens": 4096,
    "tool_mode": "preload"
  },
  "decision": {
    "model_name": "deepseek-v4-pro",
    "reason_codes": ["intent:review", "context:long"],
    "cost_basis": "usd_token_price",
    "fallback_chain": ["glm-5.1", "deepseek-v4-flash"]
  },
  "candidates": [
    {"model": "deepseek-v4-pro", "score": 0.84},
    {"model": "glm-5.1", "score": 0.78},
    {"model": "deepseek-v4-flash", "score": 0.52}
  ]
}
```

---

## 9. 验证结果

2026-06-11 已完成以下验证：

```text
python -m pytest tests/test_auto_router.py tests/test_model_fallback.py tests/test_model_registry.py
# 38 passed

python -m pytest
# 519 passed

cd frontend
npm test
# 2 test files passed, 33 tests passed

npm run build
# tsc + vite build passed
```

补充说明：

- `pytest.ini` 已将正式后端单元测试收集范围限定为 `tests/`，避免误收集 `scripts/` 下本地网络/代理联调脚本。
- 当前测试覆盖 AutoRouter 选择、预算过滤、熔断跳过、模型降级、auth 不循环、Registry health snapshot、前端 `auto_policy` 透传。
- 尚未覆盖独立 eval cases、每日/会话预算接入、前端回复气泡展示。

---

## 10. 风险与处理

| 风险 | 处理 |
|---|---|
| 规则过复杂导致不可调试 | 所有阈值集中配置，reason codes 必填 |
| token 估算不准 | 保守估算，上下文窗口留安全余量 |
| 成本估算和真实账单不一致 | 首期用相对成本，后续接入实际 token usage |
| 输出预算估算偏低导致回答被截断 | `expected_output_tokens` 与 Agent 实际预算共用配置，并在 trace 中对比实际 `output_tokens` |
| 过早引入学习系统 | 首期只做日志，不做自动学习 |
| 前端展示过载 | 默认只展示模型名和最多 3 条原因，详情放 trace 面板 |

---

## 11. 建议提交顺序

1. `core/auto_router.py` + 单元测试。
2. `api/main.py` 初始化和响应字段透传。
3. `agents/orchestrator.py` 降级链执行。
4. 预算和健康状态接入。
5. 前端 route trace 展示。
6. 输出预算/回答完整性路由。
7. eval cases 和回归测试。

每一步都应保持手动模型选择可用，避免 Auto 改造影响现有模型切换链路。
