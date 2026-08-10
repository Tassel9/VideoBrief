# DocFlow 工具异常结构化反馈 — 需求规格

日期：2026-06-27

> 文档定位：对 DocFlow 工具调用失败/异常场景中"如何把错误信息结构化地传递给 LLM 做下一步决策"的需求定义。
> 何时阅读：理解"当前错误处理还缺什么"以及"为什么把错误字符串升级为结构化状态是值得的"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/TOOL_ERROR_FEEDBACK_PLAN.md`。
> 前置背景：R-TRS01/02/03 已落地（工具预过滤、超时重试、参数追问）；R-STC01 已落地（统一执行前 Pipeline）；Exception Handling Recovery（R-EH01/02）已覆盖 LLM 层重试与 Provider 切换。
> 实施状态：✅ 结构化错误模型、Pipeline 阻断、ReAct 自动恢复、失败指标/日志等核心链路已实现（2026-06-27）；`knowledge_search` 链式 fallback、`write_document` 草稿 fallback 和 Grafana dashboard 查询仍作为后续边界，详见 `../plans/TOOL_ERROR_FEEDBACK_PLAN.md`。

---

## 1. 需求背景

### 1.1 问题陈述：错误信息未结构化

经 2026-06-27 对 DocFlow 工具调用链路中异常处理五项原则的对照审查，发现核心短板不在"机制缺失"（重试、降级、熔断、Pipeline 均有落地），而在**"错误信息传递格式"**：

当前，工具调用失败后传给 LLM 的 observation 是自然语言字符串：

```text
[工具调用失败] 执行超时
[工具调用失败] tool not allowed by channel/session policy
[工具返回空结果]             ← 注意：这不是失败，是"无结果"，已做区分（原则③），但 LLM 仍需自行推断语义
```

LLM 必须从这些自然语言中**自行推断**错误类型、严重程度和下一步动作。这在简单场景下勉强可用，但在多步 ReAct 循环中导致：

| 症状 | 根因 | 影响 |
|---|---|---|
| LLM 对超时错误反复重试同一工具 | 无法区分"可重试超时"与"权限拒绝" | 浪费 token + 步数 |
| LLM 放弃工具链，给出不完整答案 | 无法判断"无结果"是可接受的（如"没查到就是没有"） | 回答质量下降 |
| LLM 不尝试备用工具 | 错误信息中无 `suggested_action` | 丢失降级机会 |
| 运维排查困难 | 错误信息无结构化 `error_code` 可检索 | MTTR 升高 |

### 1.2 五项原则对照结论

| 原则 | DocFlow 现状 | 差距 |
|---|---|---|
| ① 先分类再处理 | `_is_retryable_error()` 区分可重试/不可重试；`_classify_model_error()` 分类 LLM 错误 | 分类结果未系统性地编码为 `error_code` |
| ② 错误结构化 | `ToolResult.error: str`，`ParamValidationResult` 结构化较好 | **核心短板**：error 是自由文本，LLM observation 也是自由文本 |
| ③ 区分"无结果"与"调用失败" | `format_tool_observation()` 明确区分两种场景 | ✅ 已达标 |
| ④ 重试与退避 | 指数退避 + jitter，`Tool.max_retries`，`CircuitBreaker` 三态 | ✅ 已达标 |
| ⑤ 降级与兜底 | `Tool.fallback` → `_fallback_result()`；ReAct FC→Direct 降级 | 工具级 fallback 注册率低，suggested_action 未传递给 LLM |

### 1.3 目标状态

将当前的自然语言错误 observation：

```text
[工具调用失败] 执行超时
```

升级为结构化的工具观测（Structured Tool Observation, STO）：

```json
{
  "status": "error",
  "error_type": "timeout",
  "error_code": "TOOL_TIMEOUT",
  "retryable": true,
  "retry_attempted": 2,
  "retry_exhausted": true,
  "suggested_action": "switch_tool",
  "detail": "工具 doc_search 在 30s 内未响应（已重试 2 次）",
  "fallback_tools": ["knowledge_search"]
}
```

LLM 收到 STO 后可以基于结构化字段做决策，而非猜测自然语言。

---

## 2. 需求列表

### R-TRE01：定义结构化工具异常模型（StructuredToolError）

**优先级**：P0（必须）

**描述**：定义统一的工具异常数据结构，覆盖调用前、调用中、调用后三个阶段的所有异常场景。替换当前 `ToolResult.error: Optional[str]` 的纯字符串方案。

**异常分类体系**：

```text
调用前异常（PreExecutionError）
  ├─ MISSING_REQUIRED_PARAM    — 缺失必填参数
  ├─ PARAM_TYPE_MISMATCH       — 参数类型不匹配
  ├─ PARAM_VALUE_INVALID       — 参数值域非法
  ├─ SCHEMA_MISMATCH           — Schema 不匹配
  ├─ PERMISSION_DENIED         — 权限不足
  ├─ PREREQUISITE_UNMET        — 前置依赖未满足（如 Skill 未加载）
  ├─ APPROVAL_PENDING          — 等待人工审批
  └─ POLICY_BLOCKED            — 策略引擎拒绝

调用中异常（ExecutionError）
  ├─ TIMEOUT                   — 调用超时
  ├─ NETWORK_ERROR             — 网络不可达
  ├─ SERVICE_UNAVAILABLE       — 目标服务不可用（503/502）
  ├─ RATE_LIMITED              — 被限流（429）
  ├─ AUTH_EXPIRED              — 鉴权失效（401/403）
  ├─ CIRCUIT_OPEN              — 熔断器打开
  └─ UNKNOWN_RUNTIME           — 未分类的运行时异常

调用后异常（PostExecutionError）
  ├─ EMPTY_RESULT              — 返回为空（但调用本身成功）
  ├─ FIELD_MISSING             — 返回缺少关键字段
  ├─ FORMAT_ERROR              — 返回格式异常（非预期 JSON/结构）
  ├─ SEMANTIC_CONFLICT         — 返回结果与其他工具结果语义冲突
  ├─ STALE_DATA                — 返回数据过期/不可信
  └─ RESULT_TOO_LARGE          — 返回超出处理上限
```

**数据结构定义**：

```python
@dataclass
class StructuredToolError:
    phase: ErrorPhase             # 异常阶段（枚举，非自由字符串）
    error_type: str               # 如 "timeout", "permission_denied"
    error_code: str               # 如 "TOOL_TIMEOUT", "TOOL_PERMISSION_DENIED"
    retryable: bool               # 是否可重试
    retry_attempted: int = 0      # 已重试次数
    retry_exhausted: bool = False # 重试是否已耗尽
    suggested_action: SuggestedAction  # 枚举，非自由字符串
    detail: str = ""              # 人类可读的详细信息
    fallback_tools: List[str] = field(default_factory=list)  # 可用的备用工具列表
    context: Dict[str, Any] = field(default_factory=dict)     # 附加上下文

# 同时定义：
#   ErrorPhase(str, Enum): PRE_EXECUTION / EXECUTION / POST_EXECUTION
#   SuggestedAction(str, Enum): RETRY / RETRY_WITH_BACKOFF / SWITCH_TOOL / ASK_USER / ABORT / PROCEED_WITHOUT_TOOL / REDUCE_SCOPE
```

**验收标准**：
- [x] 新增 `mcp/structured_error.py`，定义 `StructuredToolError`、`ErrorPhase` 枚举、`SuggestedAction` 枚举
- [x] `ToolResult` 新增 `structured_error: Optional[StructuredToolError]` 字段（与 `error: str` 并存，渐进迁移）
- [x] `StructuredToolError` 提供 `to_observation() → str` 方法，输出 LLM 可读的结构化文本（≤500 字符）
- [x] `StructuredToolError` 提供 `to_log() → str` 方法，输出运维友好的日志格式
- [x] 现有所有 `ToolResult(success=False, error=...)` 的调用点**无需立即修改**（向后兼容，`error` 字段保留）
- [x] `MCPToolManager.call()` 的常见失败路径（缺工具、权限、web_search 开关、熔断、缺参、超时、执行异常）已填充 `structured_error`；新增工具或重构旧工具时仍需遵循成功路径不填充原则

---

### R-TRE02：PreExecutionPipeline 输出结构化错误

**优先级**：P0（必须）

**描述**：将 `PreExecutionPipeline.evaluate()` 的拒绝决策从字符串 `reason` 升级为 `StructuredToolError`，让 LLM 在工具被阻断时获得足够的决策信息。

**当前痛点**：
- `PreExecDecision.reason: str`（如 `"护栏触发 [write_document_path_safety]: Path traversal detected in filename"`）
- `ToolResult.error: str`（如 `"tool not allowed by channel/session policy"`）
- 阻断原因以自然语言传回 ReAct 循环后，LLM 只能"阅读"而不能"查询"错误特征

**验收标准**：
- [x] `PreExecDecision` 新增 `structured_error: Optional[StructuredToolError]` 字段
- [x] Pipeline 四层（Guardrails → Policy → Permission → Middleware）拒绝时，各自填充 `structured_error`
- [x] Guardrails 层拒绝 → `error_type="policy_blocked"`, `error_code="GUARDRAIL_TRIGGERED"`
- [x] Policy 层拒绝 → `error_type="policy_blocked"`, `error_code="POLICY_DENIED"`
- [x] Permission 层拒绝 → `error_type="permission_denied"` 或 `error_type="approval_pending"`
- [x] Middleware 层拒绝 → `error_type="policy_blocked"`, `error_code="MIDDLEWARE_BLOCKED"`
- [x] `suggested_action` 根据阻断原因自动推断：
  - 审批待处理 → `"ask_user"`
  - 权限不足 → `"abort"`
  - 参数问题 → `"ask_user"` 或 `"reduce_scope"`
  - 护栏触发 → `"abort"`
- [x] 向后兼容：`PreExecDecision.reason` 字段保留不变

**当前回归**：`tests/test_tool_error_feedback.py` 已覆盖 Policy / Middleware 阻断；Guardrails / Permission / durable HITL 的专门 selector 仍可后续补强。

---

### R-TRE03：ReAct 循环消费结构化错误并决策

**优先级**：P1（应该）

**描述**：在 `_handle_react()` 中，每次工具调用返回后，解析 `ToolResult.structured_error`，按 `suggested_action` 字段辅助决策：自动重试、自动切换备用工具、或向 LLM 呈现结构化 observation 让其自主决策。

**当前痛点**：
- `_format_tool_result()` 将 `ToolResult` 转为纯文本 `[工具调用失败] {error}` 后直接追加到 messages
- LLM 需要自己从文本中推断错误类型
- 没有根据 `structured_error.suggested_action` 的自动决策分支

**目标流程**：

```text
ToolResult 返回
  ├─ success=True → 正常 observation → 追加到 messages
  └─ success=False
       ├─ 检查 structured_error
       │    ├─ suggested_action="retry" 且 retryable=True → 自动重试（不经过 LLM，每步最多一次）
       │    ├─ suggested_action="switch_tool" 且有 fallback_tools → 自动切换
       │    └─ 其他 → 生成结构化 observation → 追加到 messages
       └─ structured_error 为空（旧工具兼容）
            └─ 回退到 [工具调用失败] {error} 文本
```

**验收标准**：
- [x] `_handle_react()` 中新增 `_auto_recover_from_tool_error()` 方法
- [x] `suggested_action="retry"` 且 `retryable=True` → 直接重试（不追加失败 observation；是否允许重试由 `_auto_recover_used` 标记控制，详见 §5 验收线第 3 条）
- [x] `suggested_action="switch_tool"` 且 `fallback_tools` 非空 → 自动调用第一个备用工具
- [x] 自动恢复后记录 INFO 日志：当前实现为 `tool.auto_recover.retry tool=X` / `tool.auto_recover.switch original=X fallback=Y`
- [x] `ToolTrace` 记录自动恢复行为（新增 `recovery_action` 字段）
- [x] 每个 ReAct 步骤最多一次自动恢复（通过 agent 实例级 `_auto_recover_used` 标记防护，在 `_handle_react` 每步开始时重置为 `False`）
- [x] `structured_error` 中 `retry_attempted` 字段记录的是 MCPToolManager 内部重试（R-TRS02），不用于自动恢复的循环控制
- [x] 不可自动恢复的错误 → 生成结构化 observation → 追加到 messages → LLM 自主决策
- [x] 环境变量 `TOOL_AUTO_RECOVER_ENABLED=1` 控制开关

---

### R-TRE04：工具级 Fallback 覆盖率提升

**优先级**：P1（应该）

**描述**：提高关键工具的 `Tool.fallback` handler 注册率。当前仅 `planning_tools.py` 有 fallback，多数核心工具（检索、文档操作）失败后只返回错误，无降级路径。

**原始审查基线**（2026-06-27 计划阶段）：

| 工具类别 | 工具数 | 有 fallback | 覆盖率 |
|---|---|---|---|
| 检索类（doc_search, knowledge_search 等） | ~5 | 0 | 0% |
| 文档类（write_document, export_document 等） | ~4 | 0 | 0% |
| 规划类（create_plan 等） | ~2 | 1 | 50% |
| MCP 管理类（connect_mcp 等） | ~4 | 0 | 0% |
| Skill 类（load_skill 等） | ~4 | 0 | 0% |

**验收标准**：
- [ ] 检索类工具 fallback 覆盖率 ≥ 80%：至少 `doc_search`、`knowledge_search` 需注册 fallback
  - `doc_search` fallback：返回空结果（`success=True`，`data.results=[]`），不填充 `structured_error`（因为 fallback 本身成功，仅结果为空）
  - `knowledge_search` fallback：内部链式调用 `doc_search` 作为备用，而非仅返回 error 建议切换
- [ ] 文档类工具 fallback 覆盖率 ≥ 50%：至少 `write_document` 需注册 fallback（写入草稿目录）
- [x] fallback 不可用或 fallback handler 崩溃时，`ToolResult(success=False)` 携带 `StructuredToolError`（**例外**：任何 fallback 返回 `success=True` 时均不填充 `structured_error`，遵循原则③——降级成功不是错误）
- [x] 结构化失败路径记录 ERROR 日志并上报指标

**当前边界**：`doc_search` 已有 success=True 空结果 fallback；`knowledge_search` 链式 fallback 和 `write_document` 草稿 fallback 仍需后续端到端补齐。

---

### R-TRE05：错误可观测性增强

**优先级**：P2（建议）

**描述**：为结构化工具错误增加指标暴露和日志查询能力，让运维可以快速定位"哪种工具错误最频繁"和"哪个错误码占比最高"。

**验收标准**：
- [x] `MCPToolManager` 暴露按 `error_code` 聚合的 Prometheus 指标：`docflow_tool_errors_total{error_code, tool_name, phase}`
- [x] `StructuredToolError.to_log()` 输出统一格式的 ERROR 日志：`tool.error phase=Y error_type=Z error_code=W retryable=V suggested_action=U detail="..."`
- [ ] 按日滚动的 `docflow_tool_errors_total` 可通过 Grafana dashboard 查询

---

## 3. 优先级与依赖

```mermaid
graph TD
    TRE01[R-TRE01: 定义结构化异常模型] --> TRE02[R-TRE02: Pipeline 输出结构化错误]
    TRE01 --> TRE03[R-TRE03: ReAct 消费结构化错误]
    TRE01 --> TRE04[R-TRE04: Fallback 覆盖率提升]
    TRE04 --> TRE03
    TRE01 --> TRE05[R-TRE05: 错误可观测性]
```

| 需求 | 优先级 | 依赖 | 预计工作量 |
|---|---|---|---|
| R-TRE01 | P0 | 无（纯数据模型定义） | 0.5d |
| R-TRE02 | P0 | R-TRE01 | 1d |
| R-TRE03 | P1 | R-TRE01, R-TRE02（核心功能）；R-TRE04（auto-switch 功能，非阻塞） | 1.5d |
| R-TRE04 | P1 | R-TRE01 | 1d |
| R-TRE05 | P2 | R-TRE01 | 0.5d |

---

## 4. 成功度量

| 指标 | 当前值 | 目标值 |
|---|---|---|
| 工具错误信息结构 | 自由文本 `ToolResult.error: str` | 文本 + `StructuredToolError` 并存 |
| LLM 收到结构化 observation 的**失败**工具调用占比 | 0%（全为自由文本） | ≥90%（新工具失败路径 100%） |
| 工具级 fallback 覆盖率（检索类） | 0% | ≥80% |
| 工具级 fallback 覆盖率（全量） | ~5% | ≥40% |
| 因错误未结构化导致的"LLM 误解错误"实例 | 未量化（定性存在） | 0（通过 structured_error 消除该类别） |
| Pipeline 阻断原因结构化率 | 0%（纯字符串） | 100% |
| `MCPToolManager.call()` 中 `ToolResult` 携带 `structured_error` 的比例 | 0% | ≥80% |

---

## 5. 不允许遗漏的验收线

```text
1. 向后兼容：现有所有 ToolResult(success=False, error="...") 调用不受影响，structured_error=None 时系统行为不变。
2. StructuredToolError.to_observation() 生成的 observation 长度 ≤ 500 字符，避免挤占 LLM context。
3. 自动恢复（R-TRE03）不引入无限循环——通过 agent 实例级 `_auto_recover_used` 标记确保每个 ReAct 步骤最多一次自动恢复（与 MCPToolManager 内部重试独立计数）；标记在每步开始时重置。
4. Pipeline 四层的 structured_error 必须包含 pipeline_layer 信息，便于 LLM 区分阻断来源。
5. success=True 时不应填充 structured_error（原则③：空结果是正常状态，不是错误）。
6. Fallback handler 内部不应仅返回"建议切换"的错误——应实际执行备用逻辑（真正的 fallback），或明确标记为不可恢复。
```
