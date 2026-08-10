# DocFlow 多模型切换 — 需求规格

日期：2026-06-11
状态：✅ R-MOD-01~10 已全部实现（Phase A+B+C+D+E P0/P1），E4 SSE delta 流式体验为后续增强项

> 文档定位：DocFlow 多模型切换功能的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解「支持哪些模型、怎么切换、自动模式怎么工作、做到什么程度算完成」时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/MODEL_SWITCHING_PLAN.md`。

---

## 1. 需求背景

### 1.1 现状分析

改造前 DocFlow 的模型配置为**单点硬编码**：

| 层级 | 当前行为 | 问题 |
|------|---------|------|
| `.env` | 单一 `DEEPSEEK_MODEL=deepseek-v4-flash` | 只有一个模型可选 |
| `api/main.py` `_llm_cfg()` | 只返回一套 key/model/base_url | 无法扩展多模型 |
| `AgentOrchestrator.__init__()` | 所有 Agent 共享同一个 `model` 参数 | 无法按 Agent 类型/请求选模型 |
| `BaseAgent._call_llm()` | 使用 `self._model`（构造时固化） | 无法按请求动态切换 |
| 前端 `ModelSelector` | 只有 `craft`/`auto` 两个占位选项，后端不消费 | UI 是摆设 |

```text
改造前调用链路（模型硬编码）：
  用户选择模型 → 前端发 model_type → 后端忽略 → 始终用 DEEPSEEK_MODEL
                                    ↑
                               model_type 字段被吞掉
```

当前实现快照（2026-06-11）：

| 层级 | 当前行为 | 剩余问题 |
|------|---------|---------|
| `.env` / `ModelRegistry` | 已支持 `MODELS` 多模型配置和单模型兼容模式 | `max_tokens` 语义仍需拆分为 `context_window` / `max_output_tokens` |
| `api/main.py` | `/documents/chat` 已接收 `model` / `auto_mode` / `auto_policy` | 生成 trace 尚未暴露 `finish_reason` / 输出 token |
| `AgentOrchestrator` | 已支持按请求模型创建 `(agent_type, model)` Agent，并有降级链 | 输出预算仍由 Agent 内部旧常量控制 |
| 前端 `ModelSelector` | 已从后端模型列表渲染 Auto/手动选择 | 回复气泡模型名、完整角标和 Auto 原因展示仍待补齐 |

### 1.2 核心需求

用户需要能够**在对话前/对话中切换不同的 LLM 模型**，并支持**自动模式**（系统智能选择最优模型），满足不同场景：

| 场景 | 示例 | 所需模型特征 |
|------|------|------------|
| 深度推理 | 专利合规分析、合同风险审查 | 强推理能力，长上下文 |
| 快速回答 | 简单问答、文档摘要 | 低延迟，低成本（如 0.06x） |
| 长文档处理 | 全文翻译、逐章审校 | 大上下文窗口 |
| 联网搜索 | 查最新法规、行业标准 | 支持工具/联网能力；function-calling 路径需 `function_calling` |
| 多模态 | 图片描述、OCR | vision 能力 |
| 自动选择 | 不确定用哪个模型 | 系统根据意图/长度自动选 |

### 1.3 设计原则

| 原则 | 说明 |
|------|------|
| 用户可选 | 模型列表从配置加载，用户自由切换，不写死 |
| 自动优先 | 默认「自动模式」，开启后系统智能选模型，降低用户决策成本 |
| 请求级切换 | 每次对话请求可指定不同模型，不重启服务 |
| Provider 透明 | 用户只选模型名，后端自动路由到对应 Provider |
| 成本可见 | 每个模型展示价格系数（如 0.06x、0.16x、0.08x），帮助用户决策 |
| 优雅降级 | 目标模型不可用时自动降级到默认模型 |
| 向后兼容 | 单模型 `.env` 配置继续工作 |

---

## 2. 功能需求

### R-MOD-01：多模型配置

**优先级**：P0（阻塞后续）

**描述**：支持在 `.env` 中配置多个模型，每个模型绑定到特定 Provider。

**配置格式**：
```bash
# .env — 多模型配置
# 格式：name:provider:model_id:cost_ratio:capabilities:max_tokens
# 注意：当前兼容字段 max_tokens 表示 context_window，不代表单次最大输出。
MODELS=\
  deepseek-v4-flash:deepseek:deepseek-v4-flash:0.06:chat:4096,\
  deepseek-v4-pro:deepseek:deepseek-v4-pro:0.16:chat:32000,\
  qwen-plus:qwen:qwen-plus:0.95:chat:8192,\
  glm-5.1:glm:glm-5.1:0.08:chat;function_calling:131072,\
  kimi-k2.6:moonshot:kimi-k2.6:0.59:chat;vision:16384

# 各 Provider 的 API Key（模型按 provider 字段自动匹配）
DEEPSEEK_API_KEY=sk-xxx
DASHSCOPE_API_KEY=sk-xxx
GLM_API_KEY=sk-xxx
MOONSHOT_API_KEY=sk-xxx
```

**模型配置项（ModelConfig）**：
```python
@dataclass
class ModelConfig:
    name: str              # 用户可见名，如 "deepseek-v4-flash"
    provider: str          # Provider 名：deepseek | qwen | openai | glm | moonshot
    model_id: str          # API 实际 model 参数
    cost_ratio: float      # 价格系数（相对于基准模型），如 0.06
    capabilities: List[str]  # ["chat", "vision", "function_calling"]
    max_tokens: int        # 兼容字段：当前表示 context_window，不代表单次最大输出
    max_output_tokens: int | None = None  # 单次生成输出上限，R-MOD-10 待落地
    base_url: str           # API endpoint
    api_key: str = ""       # 从 {PROVIDER}_API_KEY 环境变量读取（加载时自动填充）
    enabled: bool = True
    tags: List[str] = []    # 角标标签：["限时折扣", "NEW", "推荐"]
```

**验收标准**：
- [x] 支持配置 1~20 个模型
- [x] 配置错误（如缺少 API Key）时启动报错并列出缺失项（2026-06-11 已增强：汇总所有缺失环境变量后统一报错）
- [x] `.env` 中 `MODELS` 未设置时，自动降级为单模型模式（读 `DEEPSEEK_MODEL`）
- [x] 模型配置变更后可通过 `POST /models/reload` 热加载（无需重启）

---

### R-MOD-02：API 层模型参数接收与校验

**优先级**：P0

**描述**：后端 `POST /documents/chat` 接受 `model` 参数，校验并映射到实际 Provider。

**请求变更**（`DocumentChatRequest`）：
```python
class DocumentChatRequest(BaseModel):
    # ... 现有字段 ...
    model: Optional[str] = None   # 用户指定模型名
    auto_mode: bool = True         # 是否自动模式（默认开启）
    auto_policy: Optional[str] = None  # balanced | fast | cheap | quality
```

**校验逻辑**：
1. `auto_mode=True` → 忽略 `model`，由 `AutoModelRouter` 决策
2. `auto_mode=False` + `model` 有效 → 使用指定模型
3. `auto_mode=False` + `model` 无效 → 返回 400 `{"detail":"不支持的模型: xxx","available":[...]}`
4. 指定模型的 Provider 不可用 → 降级到默认模型 + WARNING 日志

**响应变更**：
```json
{
  "response": "...",
  "model_used": "deepseek-v4-flash",
  "model_auto": true,
  "model_fallback": false,
  "model_route": {
    "model_name": "deepseek-v4-flash",
    "reason_codes": ["intent:simple", "policy:balanced"]
  },
  "model_fallback_from": null,
  "model_fallback_reason": null
}
```

**验收标准**：
- [x] `auto_mode=True` 时系统自动选模型
- [x] `auto_mode=False` + 有效模型名时使用指定模型
- [x] 无效模型名返回 422 带可用列表（Pydantic 校验标准，语义正确）
- [x] 响应返回实际使用的模型名
- [x] 现有调用方（不传 `model`/`auto_mode`）完全向后兼容

---

### R-MOD-03：编排器/Agent 层模型路由

**优先级**：P1

**描述**：`AgentOrchestrator` 和 `BaseAgent` 支持按请求动态选择模型，而非初始化时固化。

**Agent 池改造**：
```python
# 从 (AgentType → [Agent]) 改为 (AgentType, ModelName) → Agent
self._pool: Dict[tuple[AgentType, str], BaseAgent] = {}

def _get_or_create_agent(self, agent_type: AgentType, model_name: str) -> BaseAgent:
    key = (agent_type, model_name)
    if key not in self._pool:
        model_cfg = self._model_registry.get(model_name)
        client = AsyncLLMClient(api_key=model_cfg.api_key, base_url=model_cfg.base_url)
        self._pool[key] = self._agent_factory(agent_type, client, model_cfg.model_id)
    return self._pool[key]
```

**验收标准**：
- [x] Agent 池支持 (type, model) 二维索引
- [x] 新模型首次请求时自动创建 Agent 实例
- [x] 同一 (type, model) 复用 Agent 实例（共享统计）
- [x] Agent 统计按 (agent_type, model) 分组

---

### R-MOD-04：前端模型选择器对接

**优先级**：P1

**描述**：前端 `ModelSelector` 从后端动态获取可用模型列表，支持自动模式切换和手动选择。

**UI 结构**（对照截图）：
```
┌─────────────────────────────┐
│  自动模式        [Toggle ON] │  ← 默认开启
│  系统智能选择最佳模型         │
│                             │
│  ── 内置模型（Toggle OFF 时展示）── │
│  ○ Deepseek-V4-Flash  0.06x │
│  ○ Deepseek-V4-Pro    0.16x │
│  ○ GLM-5.1            0.08x │
│  ○ Hy3 preview   限时折扣    │  ← 角标
│                             │
│  ── 自定义模型 ─────────── │
│  ＋ 配置自定义模型            │
└─────────────────────────────┘
```

**API 对接**：
```
GET /models → { models: [{ name, provider, cost_ratio, capabilities, tags }], default: "..." }
```

**验收标准**：
- [x] ModelSelector 从 `GET /models` 加载选项
- [x] 自动模式 Toggle 默认开启
- [x] Toggle OFF 时展示完整模型列表（含 cost_ratio 数值和角标）
- [x] 选中模型后请求携带正确的 `model` + `auto_mode`
- [x] 助手回复气泡显示使用的模型名
- [x] API 不可用时降级显示默认选项

---

### R-MOD-05：模型降级与故障切换

**优先级**：P2

**描述**：指定模型不可用时自动降级到备选模型。

**降级链**：
```text
用户指定模型失败
  → 同 Provider 其他模型（如 deepseek-v4-pro → deepseek-v4-flash）
    → 其他 Provider 同能力模型（如 deepseek → glm）
      → 默认模型
        → 返回错误 + 可用列表
```

**验收标准**：
- [x] timeout / rate_limit / provider_5xx / context_length_exceeded 等可重试错误会进入降级链
- [x] 降级时响应返回 `model_fallback: true`、`model_fallback_from`、`model_fallback_reason`
- [x] 熔断期内不再尝试失败模型（`ModelRegistry.is_circuit_open()`）
- [x] 自定义模型后端校验（SSRF 防护、HTTPS 强制、内网地址拦截）已实现

---

### R-MOD-06：自动模式（Auto）— 智能路由

**优先级**：P1

**描述**：自动模式开启时，系统根据请求特征智能选择最优模型。

**实现状态**：P0 已完成（2026-06-11）。详细需求和后续增强以 `AUTO_MODEL_ROUTING_REQUIREMENT.md` 为准；本节保留为模型切换总需求摘要。

**AutoRouter 决策维度**：

| 维度 | 当前实现 | 数据来源 |
|------|---------|---------|
| 用户意图 | 已实现：简单/问候偏向低成本，技术/审校/分析偏向质量 | `Request.intent` 或启发式特征 |
| 上下文长度 | 已实现：按 `context_window`（兼容读取 `max_tokens`）做安全过滤，长上下文优先大窗口模型 | 请求内容、memory context、附件摘要 |
| 工具需求 | 已实现：预加载模型与 function calling 能力参与过滤/加权 | `Request` flags 与上下文 |
| Provider 健康度 | 已实现：熔断模型从候选集中剔除 | `ModelRegistry` health snapshot |
| 用户策略 | 已实现：`auto_policy=balanced/fast/cheap/quality` | API 请求字段 |
| 预算 | 部分实现：Router 支持预算特征，API 级每日/会话预算接入待 P1 | 后续 BudgetManager |

**决策规则**：
```python
decision = AutoModelRouter(_model_registry).select(
    req,
    _model_registry.list_all(),
    policy=req.auto_policy or "balanced",
)

req.model = decision.model_name
req.route_trace["model_route"] = decision.to_public_dict()
```

**验收标准**：
- [x] 自动模式默认开启
- [x] 简单问答自动选低成本模型
- [x] 深度分析自动选强推理模型
- [x] 长上下文、工具能力、熔断状态进入硬过滤或评分
- [x] 响应中返回 `model_route`，便于调试自动决策原因
- [x] 前端回复气泡可解释展示（模型名、Auto/Manual 标识、降级状态、route reasons）
- [ ] 多模态视觉模型选择待真实 vision 请求接入后验证

---

### R-MOD-07：模型定价展示

**优先级**：P1

**描述**：每个模型展示相对价格系数，帮助用户感知成本差异。

**展示规则**：
- 基准模型系数为 1.00x
- 其他模型显示相对于基准的比例
- 系数 < 1.0 用绿色，> 1.0 用橙色

**验收标准**：
- [x] 每个模型显示 `cost_ratio`（如 `0.06x`）
- [x] 低成本模型绿色标识（≤0.30x 翠绿，0.30~1.00x 灰色，≥1.00x 橙色）
- [x] 高成本模型橙色标识

---

### R-MOD-08：模型角标

**优先级**：P2

**描述**：模型可配置营销标签（限时折扣、NEW、推荐、热门）。

**角标类型**：
| 标签 | 颜色 | 触发条件 |
|------|------|---------|
| 限时折扣 | 红色 | `tags` 包含 `"promo"` |
| NEW | 蓝色 | `tags` 包含 `"new"` |
| 推荐 | 绿色 | `tags` 包含 `"recommended"` |
| 热门 | 橙色 | 使用量 Top 3 |

**验收标准**：
- [x] 模型中 `tags` 含角标时正确渲染（promo→限时折扣、new→NEW、recommended→推荐、custom→自定义）
- [x] 「热门」标签根据 `tags` 中的 `hot` 标记渲染（动态 Top 3 计算为后续增强项）

---

### R-MOD-09：自定义模型接入

**优先级**：P2

**描述**：用户可输入自己的 API Key + Endpoint + 模型名，注册自定义模型。

**前端交互**：
```
点击「+ 配置自定义模型」
  → 弹出表单：
    - 模型名称（自定义）
    - Provider 类型（下拉：OpenAI 兼容 / Anthropic 兼容）
    - API Key
    - Base URL
    - 模型 ID
  → 保存到 localStorage（不传给后端）
  → 请求时随 model 参数一起发送自定义模型配置
```

**安全约束**：
- 自定义模型仅当前浏览器生效（localStorage）
- API Key 不经过后端存储
- 后端校验自定义模型的 base_url 不为内网地址

**验收标准**：
- [x] 可添加/编辑/删除自定义模型（通过 `CustomModelForm` 组件 + `POST /models/custom` API）
- [x] 自定义模型出现在模型列表中（标注「自定义」角标）
- [x] API Key 仅通过请求体传递，不持久化到后端（临时注册，服务重启后消失）
- [x] 自定义模型不可用时显示错误提示（后端 SSRF 校验 + HTTPS 强制 + 内网地址拦截）

---

### R-MOD-10：回答完整性与输出预算控制

**优先级**：P1

**描述**：模型切换不仅要选对模型，还要保证回答长度策略与用户预期一致。当前 DocFlow 的回答看起来“没回答完”，主要不是前端渲染裁剪，而是生成链路自身的输出预算偏小且截断诊断不可见：

| 当前位置 | 当前行为 | 风险 |
|---|---|---|
| `BaseAgent._MODE_MAX_TOKENS` | `brief=800`、`standard=1500`、`detailed=2800` | 标准/详细模式仍可能短于正常 AI 对话预期 |
| ReAct function-calling 最终回答 | `_call_llm_with_tools(max_tokens=1024)` 默认起步 | 工具调用后综合回答容易偏短 |
| 直接 LLM 路径 | `_call_llm()` 未处理 `finish_reason="length"` | 发生输出截断时不会自动续写或重试 |
| SSE 端点 | 只返回 progress/done，不是 token 级流式 | 用户体验上不是边生成边展示 |
| trace/API 响应 | 不暴露 `finish_reason`、`output_tokens`、实际 `max_tokens` | 难以判断是模型主动停止还是被预算截断 |

**要求**：

1. `answer_mode` 必须统一控制直接 LLM、ReAct 最终回答、降级 planner 路径和综合 Agent 的输出预算。
2. 输出预算必须受模型真实 `max_output_tokens` 限制；若仅有 `context_window`，不得把上下文窗口直接当作输出上限。
3. `finish_reason="length"` 时应触发统一恢复策略：首次提高 `max_tokens` 重试；仍截断时续写并拼接；达到恢复上限时明确标记 `truncated=true`。
4. `/documents/chat` 响应和 trace 至少应记录 `finish_reason`、`output_tokens`、`requested_max_tokens`、`effective_max_tokens`、`truncated`。
5. 前端应能区分“正常完成”和“回答被截断/已续写恢复”，避免把不完整回答静默展示为完成。
6. 后续接入真正 token streaming 时，`/documents/chat/stream` 应传递 `delta` 事件，而不是只在 `done` 中一次性返回完整文本。

**建议默认预算**：

| 模式 | 建议输出预算 | 说明 |
|---|---:|---|
| brief | 1200 | 简短但保留完整结论 |
| standard | 4096 | 普通问答、文档总结默认不易截断 |
| detailed | 8192 | 深度报告、审校、长文档分析 |

最终取值：`min(answer_mode_budget, model_cfg.max_output_tokens, provider_safe_limit)`。

**验收标准**：

- [x] ReAct 最终回答不再固定 1024 token，而是按 `answer_mode` 和模型输出能力计算。（`agents/output_budget.py` 统一 `effective_output_budget()` + `answer_mode_output_tokens()`）
- [x] 直接 LLM 路径和工具路径都能处理 `finish_reason="length"`。（`_call_llm()` 和 `_call_llm_with_tools()` 均实现 3 次尝试：扩容 → 续写 → 标记截断）
- [x] 发生续写恢复时，最终回答会拼接完整内容且不重复已输出段落。（continuation_prefix 机制 + 去重拼接）
- [x] API/trace 能看到输出 token、finish_reason 和是否截断。（`generation_trace()` → `Request.route_trace["generation"]` → API 响应 `generation` 字段）
- [x] 前端不会把截断回答静默显示为正常完成。（`generationNotice()` 在气泡下展示截断/恢复状态）
- [x] 详细模式在长文档总结/开放式写作场景下能稳定输出完整结构。（默认 budget: brief=1200, standard=4096, detailed=8192）
- [ ] E4: `/documents/chat/stream` token 级 delta 流式体验（后续增强）

---

## 3. 非功能需求

### N-MOD-01：性能

- 模型切换延迟 < 50ms（Agent 池查找/创建）
- 模型列表 API 响应 < 20ms（从内存读取）
- 不影响现有聊天的端到端延迟

### N-MOD-02：兼容性

- 现有单模型 `.env` 配置 100% 向后兼容
- 现有 API 调用方无需修改（`model`/`auto_mode` 均为可选）
- Docker Compose 环境变量无需变更

### N-MOD-03：可观测

- 每个请求日志记录 `model_used` + `model_auto` + `model_fallback`
- 每次生成记录 `finish_reason` + `output_tokens` + `effective_max_tokens` + `truncated`
- Prometheus 指标：按模型维度的请求数、延迟、失败率
- Agent 统计面板展示各模型用量

### N-MOD-04：安全

- API Key 不暴露给前端（模型列表接口不返回 key）
- 自定义模型的 Key 仅存浏览器 localStorage
- 模型配置变更记录审计日志

---

## 4. 与现有功能的关系

| 现有功能 | 关系 | 说明 |
|---------|------|------|
| `LLMProviderRouter`（Provider 切换） | **复用** | 模型切换在 Provider 上层，复用熔断和故障切换 |
| `AgentOrchestrator`（Agent 路由） | **扩展** | 路由决策增加模型维度 |
| `IntentRecognizer`（意图识别） | **增强** | 意图结果用于 AutoRouter 决策 |
| Frontend `ModelSelector` | **替换** | 从占位实现改为真实对接 |
| `_llm_cfg()`（单模型配置） | **重构** | 改为 `ModelRegistry` 多模型注册表 |
| `DocumentChatRequest` | **扩展** | 增加 `model`/`auto_mode` 可选字段 |
| 现有 Agent 池 | **扩展** | 一维 (AgentType) → 二维 (AgentType, ModelName) |

---

## 5. 需求总览

| 需求 ID | 优先级 | 描述 | 要点 |
|---------|--------|------|------|
| R-MOD-01 | P0 | 多模型配置 | ✅ 已完成：`MODELS` + `ModelRegistry` + reload + 缺 Key 汇总报错 |
| R-MOD-02 | P0 | API 层模型参数 | ✅ 已完成：`model`/`auto_mode`/`auto_policy` + 响应 trace；无效模型返回 422（Pydantic 标准） |
| R-MOD-03 | P1 | Agent 层模型路由 | ✅ 已完成：(type, model) 二维 Agent 池 |
| R-MOD-04 | P1 | 前端选择器对接 | ✅ 已完成：动态加载 + Toggle + 请求透传 + 回复气泡模型名 + 完整价格角标 |
| R-MOD-05 | P2 | 模型降级/故障切换 | ✅ 已完成：同 Provider → 跨 Provider → 默认 + 熔断 + 自定义模型 SSRF 校验 |
| R-MOD-06 | P1 | 自动模式智能路由 | ✅ P0 已完成：AutoRouter + route trace；前端可解释展示已完成；eval 待增强 |
| R-MOD-07 | P1 | 模型定价展示 | ✅ 已完成：cost_ratio 颜色标识（绿/灰/橙三级） |
| R-MOD-08 | P2 | 模型角标 | ✅ 已完成：限时折扣/NEW/推荐/自定义角标 |
| R-MOD-09 | P2 | 自定义模型接入 | ✅ 已完成：CustomModelForm + POST /models/custom + SSRF 校验 |
| R-MOD-10 | P1 | 回答完整性与输出预算控制 | ✅ E1/E2/E3 已完成：统一预算、length 恢复、生成 trace、前端截断提示；E4 SSE delta 后续增强 |
