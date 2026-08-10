# DocFlow 多智能体协作增强 — 实施方案

日期：2026-06-10（2026-07-03 更新：新增 Phase 5 R-MA13 并发一致性协议；同步测试数量）

> 文档定位：多智能体协作增强的技术实施方案、改动清单和测试策略。
> 何时阅读：查阅技术方案细节、改动文件和测试策略时阅读。实施进度见 `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`。
> 不负责：不展开需求背景和验收标准；需求定义看 `MULTI_AGENT_COLLABORATION_REQUIREMENT.md`。

---

## 1. 实施总览

```
Phase 0（前置）: 🟢 目录拆分 + ⚪ 基线评测 + 🟢 文档体系建立
Phase 1（P0） : 🟢 R-MA01 Critic-Reviewer + 🟢 R-MA02 LLM Supervisor
Phase 2（P1） : 🟢 R-MA04 ExecutionRouter + 🟢 R-MA03 Agent Pipeline + 🟢 R-MA09 SynthesisAgent + 🟢 R-MA07 流式响应 + 🟢 R-MA08 成本追踪
Phase 3（P2） : 🟢 R-MA05 Agent-as-Tool
Phase 4（P3） : 🟢 R-MA06 Agent Card 标准化
Phase 5（P1） : ⚪ R-MA13 并发一致性与冲突控制协议
```

> **Phase 0 目录拆分已于 2026-06-10 完成**（详见 `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`）。当前全量 640 条测试 PASS，所有 Phase 1-4 代码已落地。RAG 量化评测已扩充至100条 ✅，监控指标已扩展至6组件 ✅。Phase 5 为新增并发一致性加固项，尚未实施。
> 各 Phase 的详细实施进度和变更记录见 `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`。

### 1.1 Phase 0 基线评测内容

> **状态：⚪ 待实施**（代码已全部完成，基线评测是剩余工作）

在编码全部完成后，需建立可重复运行的基线评测，用于量化多智能体改造前后的质量变化：

| 评测维度 | 内容 | 产出 |
|---------|------|------|
| 回答质量基线 | 选取 20-30 条固定 case，覆盖单文档查询、跨文档对比、错别字纠错、风险审查等典型场景，记录改造前回答 | `data/eval/baseline_cases.json` + 人工评分（1-5） |
| Critic 判定准确率 | 人工标注 50 条回答的 Critic 判定标签（passed/not_passed + 幻觉标注），用于后续验证 Critic prompt 质量 | `data/eval/critic_labels.json` |
| 端到端延迟基线 | 记录改造前 `/chat` 和 `/documents/chat` 的 P50/P95/P99 延迟 | 写入 `IMPLEMENTATION_TRACKER.md` |
| 现有测试通过 | `python -m pytest tests/ -v` 全部通过 | CI 绿 |

> 基线评测的 case 应覆盖后续 Phase 1-2 集成测试中 O01-O03 的场景，保证可对比。

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

---

## 3. Phase 1（P0）：Critic-Reviewer + LLM Supervisor

### 3.1 R-MA01：Critic-Reviewer

**技术方案**：

```
Orchestrator.run()
  → Agent.handle()          # 生成初稿
  → CriticAgent.review()    # 审查初稿
  → if not passed:
      → Agent.handle()      # 修订（带审查意见）
      → CriticAgent.review()# 二次审查
  → return final
```

**CriticAgent 设计**：
- 不继承 BaseAgent，不生成内容，只做结构化判定
- 使用独立的轻量 LLM 调用（可配置为更便宜的模型以控制延迟）
- System prompt：
  ```
  <!-- 已迁移到 config/prompts/critic.yaml，通过 PromptRegistry 加载 -->
  你是文档回答质量审查员。你只做判定，不修改内容。
  基于提供的证据判断回答是否准确、完整、安全。

  审查维度：
  1. 证据锚定（Grounding）— 每条事实断言是否能在文档证据中找到原文支撑
     引用超出证据范围 → 标记 HALLUCINATION，severity=high，直接不通过
  2. 事实准确性 — 基于证据的回答是否准确
  3. 格式规范 — 输出结构是否清晰可用，标题层级、列表、代码块等是否得当
  4. 完整性 — 是否覆盖用户问题的所有方面
  5. 安全性 — 是否包含不当内容

  返回 JSON（仅 JSON）：
  {"passed": bool, "issues": [{"dimension": "...", "detail": "..."}], "severity": "low|medium|high", "confidence": 0.0-1.0}
  ```
- 输入：用户问题 + Agent 回答 + **原始文档证据 chunks**（与 Agent 使用的上下文来自同一次检索，保证证据集一致）+ Agent 实际使用的上下文（用于交叉验证）
- 跳过条件：
  - GREETING / 消息长度 < 10 字符 / 意图为 GREETING
  - 纯事实查询（IntentCategory.QUERY + 消息长度 < 30 字符）
  - 用户明确要求不审查（消息含"快速回答"/"不用检查"）
  - 上一轮已通过审查的相似问题（语义相似度 > 0.9，基于 embedding 缓存）

**修订循环保护**：
```python
# 默认配置（可通过环境变量覆盖）
CRITIC_MAX_REVISIONS = 2       # 单次请求内最多修订 2 次
CRITIC_CONSECUTIVE_FAIL = 3    # 跨请求熔断：连续 N 个不同请求的 Critic 均不通过 → 暂时关闭 Critic 审查 → 告警 → 人工介入

async def _review_and_revise(self, req, agent_type, evidence) -> AgentResponse:
    response = await self._execute(req, agent_type)
    for attempt in range(CRITIC_MAX_REVISIONS):
        result = await self._critic.review(req.message, response.content, evidence)
        if result.passed:
            self._consecutive_fail_count = 0  # 重置熔断计数
            break
        response = await self._execute(req, agent_type)  # 带审查意见修订
    else:
        # 达到最大修订次数仍未通过 → 告警 + escalate
        self._consecutive_fail_count += 1
        logger.warning(f"Critic 连续 {CRITIC_MAX_REVISIONS} 次修订不通过，escalate；"
                       f"跨请求连续不通过计数: {self._consecutive_fail_count}/{CRITIC_CONSECUTIVE_FAIL}")
        if self._consecutive_fail_count >= CRITIC_CONSECUTIVE_FAIL:
            logger.error(f"Critic 跨请求连续 {self._consecutive_fail_count} 次不通过，触发熔断：暂停审查直到人工恢复")
            # TODO: 设置 self._critic_disabled = True，后续请求跳过 Critic 审查
        response.escalate = True
    return response
```

> **CRITIC_MAX_REVISIONS 与 CRITIC_CONSECUTIVE_FAIL 的区别**：
> - `CRITIC_MAX_REVISIONS`：**单次请求内**的修订次数上限（同级死循环保护）
> - `CRITIC_CONSECUTIVE_FAIL`：**跨不同请求**的连续不通过计数（全局熔断保护，防止 Critic 本身出问题时所有请求都被误伤）

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/critic_agent.py` | CriticAgent 类 + CriticResult/CriticIssue 数据类 | 🟢 已完成 |
| `agents/orchestrator.py` | `enable_critic()` / `_review_and_revise()` / 熔断逻辑 | 🟢 已完成 |
| `agents/json_utils.py` | `_safe_parse_json()` 容错解析（Critic + Supervisor 共用） | 🟢 已完成 |
| `api/main.py` | 无改动（Orchestrator 内部处理，通过 `CRITIC_ENABLED` 环境变量控制） | 🟢 已完成 |
| `config/prompts/critic.yaml` | Critic system prompt 版本管理 | 🟢 已完成 |
| `monitor/performance_monitor.py` | `critic_pass_rate` 指标 | 🟡 待接入 |
| `tests/test_critic_agent.py` | 单元测试（覆盖 C01-C07） | 🟢 已完成 |

**数据流**：
```python
@dataclass
class CriticResult:
    passed: bool
    issues: List[CriticIssue]
    severity: str  # "low" | "medium" | "high"
    confidence: float

@dataclass
class CriticIssue:
    dimension: str   # "grounding" | "accuracy" | "format" | "completeness" | "safety"
    detail: str
    severity: str

class CriticAgent:
    async def review(
        self,
        question: str,
        answer: str,
        evidence_chunks: List[str],    # 检索到的原始文档证据
        agent_used_context: str = "",  # Agent 实际使用的上下文（交叉验证用）
    ) -> CriticResult:
        """审查 Agent 回答质量，返回结构化判定结果。"""
```

**证据一致性保证**：
```python
# Orchestrator 在执行 Agent 前先检索一轮文档，检索结果同时传给 Agent 和 Critic
evidence_chunks = await self._retrieve_evidence(req.message, doc_id)
req.context = self._format_context(evidence_chunks)  # Agent 用
# ...Agent 执行...
critic_result = await self._critic.review(
    req.message, response.content,
    evidence_chunks=evidence_chunks,
    agent_used_context=req.context,
)
```

---

### 3.2 R-MA02：LLM Supervisor

**技术方案**：

SupervisorAgent 用 Few-shot prompt 让 LLM 输出任务计划 JSON。现有 `_collaboration_targets()` 保留为快速路径（简单场景不动 LLM）。

**两层决策**：
```
1. 快速路径（现有关键词）→ 检测到明确多意图 → 直接并行
2. 否则 → 调用 SupervisorAgent._decompose() → 返回任务计划 JSON
```

**SupervisorAgent 设计**：
```python
class SupervisorAgent:
    """LLM 驱动的任务分解与调度 Agent。

    职责边界（关键）：
    - Supervisor 负责 Agent 间的任务分解和调度（"谁做什么"）
    - 单个 Agent 内部仍使用 ReAct 循环做 Agent 内的工具调用（"怎么做"）
    - 两层分工互不替代：Supervisor 不替代 ReAct planning，ReAct 不跨越 Agent 边界
    """

    DECOMPOSE_PROMPT = """<!-- 已迁移到 config/prompts/supervisor.yaml，通过 PromptRegistry 加载 -->
你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

返回 JSON（仅 JSON）：
{
  "needs_decomposition": true/false,
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "...", "mode": "react", "depends_on": [], "on_failure": "skip"},
    {"id": 2, "agent": "review",    "instruction": "...", "mode": "direct", "depends_on": [1], "on_failure": "abort"}
  ],
  "strategy": "sequential" | "parallel" | "hybrid"
}

mode 取值：
  - "react": Agent 收到 instruction 后走 ReAct 工具循环（检索文档、调用工具等），适合分析类任务
  - "direct": Agent 直接用 instruction 作为 prompt 生成回答（不调工具），适合格式化、简单总结

on_failure 取值：
  - "skip": 跳过下游依赖任务
  - "retry": 重试 1 次后跳过
  - "abort": 终止整个计划

用户请求: {message}"""

    async def decompose(self, message: str) -> TaskPlan:
        """LLM 分解任务，返回 TaskPlan（含 DAG）。"""
        raw = await self._call_llm(...)
        try:
            data = self._safe_parse_json(raw)  # 容错提取（见下方策略）
            return TaskPlan.from_dict(data)
        except (json.JSONDecodeError, KeyError, ValueError):
            # 降级：退回快速路径（_collaboration_targets）
            logger.warning("Supervisor JSON 解析失败，降级到关键词路径")
            return TaskPlan.fallback_single_agent(message)
```

**DAG 执行器**：
```python
@dataclass
class TaskPlan:
    tasks: List[SubTask]
    strategy: str  # sequential / parallel / hybrid

@dataclass
class SubTask:
    id: int
    agent: str
    instruction: str
    mode: str = "react"       # "react" | "direct"
    depends_on: List[int] = field(default_factory=list)
    on_failure: str = "skip"  # "skip" | "retry" | "abort"

class DAGExecutor:
    """按拓扑排序执行 DAG 任务计划。支持错误传播策略和取消信号。"""
    async def execute(
        self,
        plan: TaskPlan,
        orchestrator,
        cancel_event: asyncio.Event = None,
    ) -> List[AgentResponse]:
        # 1. 拓扑排序 + 环检测（有环则拒绝执行）
        # 2. 无依赖任务并行执行
        # 3. 每个子任务执行前检查 cancel_event.is_set()，取消则标记剩余为 cancelled
        # 4. 依赖满足后执行后续任务
        # 5. 上游失败时按 on_failure 策略处理下游
        # 6. 返回所有结果（含 partial_result 标记）
        # 7. mode="direct" 时跳过 ReAct 工具循环，直接用 instruction 调用 Agent
```

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/supervisor_agent.py` | SupervisorAgent + TaskPlan + SubTask + DAGExecutor | 🟢 已完成 |
| `agents/orchestrator.py` | `enable_supervisor()` / `run(use_supervisor=)` / `_run_with_supervisor()`；`_collaboration_targets()` 保留为快速路径 + JSON 解析降级方案 | 🟢 已完成 |
| `api/main.py` | 无改动（Orchestrator 内部处理，通过 `SUPERVISOR_ENABLED` 环境变量控制） | 🟢 已完成 |
| `config/prompts/supervisor.yaml` | Supervisor system prompt 版本管理 | 🟢 已完成 |
| `tests/test_supervisor_agent.py` | 单元测试 + mock LLM（覆盖 S01-S08 + O01-O03） | 🟢 已完成 |

**`_safe_parse_json()` 容错提取策略**（Critic 和 Supervisor 共用）：

```python
import re, json

def _safe_parse_json(raw: str) -> dict:
    """从 LLM 输出中容错提取 JSON，按优先级尝试以下策略：
    1. 直接 json.loads(raw)
    2. 提取 ```json ... ``` 代码块内容
    3. 提取首个 { ... } 块（正则，跨行）
    4. 修复常见格式问题（尾部逗号、单引号→双引号）后重试
    5. 全部失败 → 抛出异常，调用方降级
    """
    strategies = [
        ("直接解析", lambda s: json.loads(s)),
        ("提取 ```json 代码块", lambda s: json.loads(
            re.search(r'```json\s*([\s\S]*?)```', s).group(1) if re.search(r'```json\s*([\s\S]*?)```', s) else ""
        )),
        ("提取 ``` 代码块", lambda s: json.loads(
            re.search(r'```\s*(\{[\s\S]*?\})\s*```', s).group(1) if re.search(r'```\s*(\{[\s\S]*?\})\s*```', s) else ""
        )),
        ("提取首个 JSON 对象", lambda s: json.loads(
            re.search(r'\{[\s\S]*\}', s).group(0) if re.search(r'\{[\s\S]*\}', s) else ""
        )),
        ("修复尾部逗号后解析", lambda s: json.loads(
            re.sub(r',\s*([}\]])', r'\1', s)  # 移除尾部逗号
        )),
        ("替换单引号为双引号", lambda s: json.loads(
            re.sub(r"'([^']*)':", r'"\1":', s)  # key 的单引号替换
        )),
    ]
    for name, fn in strategies:
        try:
            result = fn(raw.strip())
            if isinstance(result, dict):
                logger.debug(f"JSON 解析成功（策略: {name}）")
                return result
        except Exception:
            continue
    raise ValueError(f"所有 JSON 解析策略均失败，原始输出前 200 字符: {raw[:200]}")
```

---

## 4. Phase 2（P1）：ExecutionRouter + Agent Pipeline

### 4.1 R-MA04：ExecutionRouter

**技术方案**：

在 `api/main.py` 的 `_run_react_tools()` 和 `_orchestrator.run()` 之间插入路由层。

**两级复杂度评估**（避免简单查询也调 LLM）：

```
Level 1（RuleEngine，零延迟）:
  - 消息长度 < 20 字符                     → DIRECT_TOOL
  - 命中 GREETING 集合                     → DIRECT_TOOL
  - 命中复杂关键词（"对比"、"差异分析"、"评估风险"）→ PLAN_AND_SOLVE
  - 无法判定                               → 进入 Level 2

Level 2（LLM 评估，~300ms）:
  - 调用轻量 prompt 打分 0-1
  - 0~0.3 → DIRECT_TOOL
  - 0.3~0.7 → BOUNDED_REACT
  - 0.7~1.0 → PLAN_AND_SOLVE
```

**与 R-MA02 Supervisor 的调用层级**（明确边界）：

```
ExecutionRouter（外层调度器）
  ├─ direct        → 直接工具调用（不调 Agent）
  ├─ boundedReAct  → 现有 ReAct + Agent 流程（不调 Supervisor）
  └─ planAndSolve  → SupervisorAgent 任务分解 → DAGExecutor / AgentPipeline → Agent 执行
```

Router 是外层调度器，Supervisor 是 Plan-and-Solve 路径的内部实现。两者不互相替代，各司其职。

```python
class ExecutionRouter:
    """根据请求复杂度选择执行策略。"""

    # Level 1 规则引擎快速路径
    DIRECT_KEYWORDS = {"你好", "hi", "hello", "谢谢", "再见"}
    COMPLEX_KEYWORDS = {"对比", "差异分析", "评估风险", "跨文档", "综合判断"}

    COMPLEXITY_PROMPT = """评估以下文档处理请求的复杂度（0-1）：
- 0.0: 简单事实查询，一句话可回答
- 0.5: 需要检索和分析
- 1.0: 需要多步推理、跨文档对比或专业判断

仅返回数字。请求: {message}"""

    async def route(self, message: str) -> Strategy:
        # Level 1: 规则引擎（零延迟）
        rule_result = self._rule_based_assess(message)
        if rule_result is not None:
            return rule_result

        # Level 2: LLM 评估
        score = await self._assess_complexity(message)
        if score < 0.3:   return Strategy.DIRECT_TOOL
        elif score < 0.7: return Strategy.BOUNDED_REACT
        else:             return Strategy.PLAN_AND_SOLVE
```

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/execution_router.py` | ExecutionRouter + RouteDecision + 两级复杂度评估 | 🟢 已完成 |
| `api/main.py` | 修改 `/chat` 和 `/documents/chat` 路由，增加策略选择（通过 `ROUTER_ENABLED` 环境变量控制） | 🟢 已完成 |
| `config/prompts/router.yaml` | Router complexity assessment prompt 版本管理 | 🟢 已完成 |

### 4.2 R-MA03：Agent Pipeline

**技术方案**：

```python
class AgentPipeline:
    """顺序 Agent 流水线。每步输出自动成为下一步上下文。
    支持上下文压缩，防止长输出超出模型窗口。
    """

    def __init__(self, steps: List[PipelineStep]):
        self.steps = steps

    async def run(self, req: Request, orchestrator) -> PipelineResult:
        context = {}
        for step in self.steps:
            # 按 context_mode 构建上下文（full / summary / key_points）
            req.context = self._build_context(req, context, step)

            # mode="direct" 时跳过 ReAct 工具循环
            if step.mode == "direct":
                response = await orchestrator._execute_direct(req, step.agent_type)
            else:
                response = await orchestrator._execute(req, step.agent_type)

            # 可选：每步输出经 Critic 审查
            if step.critic_review and orchestrator._critic:
                result = await orchestrator._critic.review(
                    req.message, response.content,
                    evidence_chunks=step.evidence_chunks or [],
                )
                if not result.passed:
                    response = await orchestrator._execute(req, step.agent_type)  # 修订一次

            context[step.name] = response
            if step.early_exit_condition and step.early_exit_condition(response):
                break
        return PipelineResult(context)

@dataclass
class PipelineStep:
    name: str
    agent_type: AgentType
    instruction: str = ""
    mode: str = "react"              # "react" | "direct"
    context_mode: str = "full"       # "full" | "summary" | "key_points"
    max_context_tokens: int = 2048
    critic_review: bool = False
    evidence_chunks: Optional[List[str]] = None
    early_exit_condition: Optional[Callable] = None
```

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/pipeline.py` | AgentPipeline + PipelineStep + PipelineResult | 🟢 已完成 |

### 4.3 R-MA09：并行结果 LLM 综合（SynthesisAgent）

> **🟢 已完成。** 详细需求分解和技术方案见独立计划文档 `SYNTHESIS_AGENT_AND_AGENT_AS_TOOL_PLAN.md`。

SynthesisAgent 将多个 Agent 的并行输出综合为单一、连贯、有归属标注的结构化报告。核心设计原则：

- 不生成新内容，所有事实追溯源 Agent 输出
- 矛盾检测但不自行裁决，标注双方观点
- 单 Agent 时跳过综合（优化延迟）
- LLM 调用失败时降级为简单拼接

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/synthesis_agent.py` | SynthesisAgent + SynthesisInput + SynthesisResult + AgentOutput | 🟢 已完成 |
| `agents/orchestrator.py` | `enable_synthesis()` + 修改 `run_parallel()` 和 `_run_with_supervisor()` 调用 SynthesisAgent | 🟢 已完成 |
| `tests/test_synthesis_agent.py` | 单元测试（20 条） | 🟢 已完成 |

---

## 5. Phase 3（P2）：Agent-as-Tool

**技术方案**：

```python
class AgentTool:
    """将 Agent 包装为符合 MCP Tool 接口的可调用工具。"""
    
    def __init__(self, agent: BaseAgent, description: str, input_schema: dict):
        self.agent = agent
        self.name = f"agent_{agent.agent_type.value}"
        self.description = description
    
    async def call(self, params: dict) -> ToolResult:
        req = Request(message=params["input"], ...)
        response = await self.agent.handle(req)
        return ToolResult(content=response.content)
```

Agent 在执行时如果 system prompt 中注册了 AgentTool，LLM 可自动发起 tool calling。需限制调用深度 ≤ 2。

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/agent_tool.py` | AgentTool 包装类 + AgentToolResult | 🟢 已完成 |
| `agents/orchestrator.py` | `enable_agent_tools()` + BaseAgent `_agent_tools` 属性 + 深度追踪 | 🟢 已完成 |
| `mcp/tool_manager.py` | Tool 注册兼容 AgentTool | 🟢 已完成 |

---

## 6. Phase 4（P3）：Agent Card 标准化

**技术方案**：

```python
@dataclass
class AgentCard:
    name: str
    description: str
    version: str
    skills: List[AgentSkill]
    input_modes: List[str] = ["text"]
    output_modes: List[str] = ["text"]

@dataclass  
class AgentSkill:
    id: str
    name: str
    description: str
    examples: List[str] = []
```

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/agent_card.py` | AgentCard + AgentSkill 数据类 + DEFAULT_CARDS 预置卡片 | 🟢 已完成 |
| `agents/orchestrator.py` | BaseAgent 增加 `card` 属性；注册时自动收集 | 🟢 已完成 |
| `api/main.py` | `GET /a2a/agent-cards` + `GET /a2a/agent-card/{agent_type}` 端点 | 🟢 已完成 |

---

## 6.1 Phase 5（P1）：R-MA13 并发一致性与冲突控制协议（待实施）

**目标**：

把当前“只读工具可并发、写工具单批次串行、DAG 有依赖、Synthesis 能标注部分矛盾”的局部能力，升级为系统级一致性协议。重点不是让所有 Agent 都不能同时跑，而是确保同时跑之后不会覆盖共享状态、争抢同一资源或静默合并矛盾结论。

### 6.1.1 当前基线

| 机制 | 当前事实 | 缺口 |
|---|---|---|
| 工具并发 | `BaseAgent.partition_tool_calls()` 会把 `CONCURRENCY_SAFE_TOOLS` 中的只读工具分批并发，非安全工具单独执行 | 白名单与 `ToolManifest.concurrency_safe` 可能漂移，缺 manifest 驱动 |
| 工具治理 | `ToolManifest` 已有 `read_write`、`requires_approval`、`concurrency_safe` | 写工具缺 `resource_key`，无法按文档/会话/外部对象粒度锁定 |
| DAG 调度 | `DAGExecutor` 支持拓扑层并发、取消、`skip/retry/abort` | 子任务状态缺统一状态机和版本化更新 |
| 任务队列 | `task_system` 已有 lease/认领思路 | 尚未复用到 Agent 协作状态和工具写入 |
| 结果综合 | `SynthesisAgent` 可做归属标注和简单矛盾检测 | 语义冲突不是结构化记录，无法稳定审计和回归 |

### 6.1.2 目标协议模型

新增或扩展一类轻量协议记录，不把它直接暴露给 LLM，而是写入 trace / task state / tool execution metadata：

```python
@dataclass
class AgentCoordinationRecord:
    request_id: str
    task_id: str | None
    agent_type: str
    operation: str              # read | write | synthesize | review | transition
    resource_key: str | None    # doc:{id} | memory:{id} | task:{id} | export:{path}
    expected_version: str | None
    observed_version: str | None
    status: str                 # pending | running | succeeded | failed | conflict | cancelled
    conflict_type: str | None   # state | resource | semantic
    retryable: bool
    trace_ref: str
```

### 6.1.3 分阶段实施

| 子阶段 | 改动 | 主要文件 | 验收 |
|---|---|---|---|
| Phase 5.0 | Manifest 口径统一：工具并发能力只以 `ToolManifest` 为主数据源，启动或测试时校验 `CONCURRENCY_SAFE_TOOLS` 漂移 | `mcp/tool_manifest.py`, `agents/base.py`, `tests/test_hook_and_permission_alignment.py` | 只读工具仍可批量并发；manifest 与白名单不一致时测试失败 |
| Phase 5.1 | 写工具资源键：为 `write_document`、`edit_document`、`export_document` 等写工具生成 `resource_key` | `mcp/tool_manager.py`, 文档工具 handler | 同一文档/导出路径写操作可识别为同一资源 |
| Phase 5.2 | Per-resource lease：在 ToolManager 或执行前置 pipeline 中对非并发安全写工具加 `user_id + conv_id + resource_key` 级 lease | `mcp/tool_manager.py`, `mcp/pre_execution.py` 或等价入口 | 同资源写串行，不同资源写可并行；lease 超时可恢复 |
| Phase 5.3 | 乐观并发控制：文档、memory、任务/协议更新携带 `expected_version` 或 `updated_at` | `storage/*`, `memory/*`, `agents/task_system.py` | 版本不匹配返回结构化 `CONFLICT`，不会静默覆盖 |
| Phase 5.4 | 状态机约束：统一 Agent 子任务、审批/协议记录的合法状态流转 | `agents/task_system.py`, `agents/supervisor_agent.py`, `agents/protocols.py` | 重复完成、取消后继续写入、失败后直接成功等路径被拒绝 |
| Phase 5.5 | 语义冲突结构化：Synthesis/Critic 输出 conflict record，保留 source、claim、evidence refs 和处理方式 | `agents/synthesis_agent.py`, `agents/critic_agent.py` | 矛盾结论不会被静默合并，最终答案可追溯 |
| Phase 5.6 | Trace 和评测：把 lock/version/conflict/retry/escalation 写入 route_trace，并补并发回归 | `agents/orchestrator.py`, `tests/test_multi_agent_consistency.py` | trace 可解释每次冲突检测和处理结果 |

### 6.1.4 执行规则

- 只读工具：允许按批次并发，但必须满足 `ToolManifest.concurrency_safe=True`。
- 写工具：必须 `read_write="write"` 且 `concurrency_safe=False`，调用前必须能推导 `resource_key`。
- 同资源写：强制串行，失败时返回结构化错误，不让后续 Agent 假装写入成功。
- 不同资源写：允许并发，但每条写入必须记录 version / lease / trace。
- 状态更新：必须走状态机，不允许直接改 dict 或绕过 task/protocol API。
- 语义冲突：Synthesis/Critic 负责标注和并列呈现；无证据时不自动裁决。

### 6.1.5 测试清单

| Case ID | 场景 | 预期 |
|---|---|---|
| MA13-01 | 两个只读工具同时执行 | 并发执行，互不阻塞 |
| MA13-02 | 两个 Agent 同时编辑同一文档 | 第二个写入等待 lease 或返回 conflict，不覆盖第一个结果 |
| MA13-03 | 两个 Agent 写不同文档 | 可并行执行，各自 trace resource_key |
| MA13-04 | expected_version 过期 | 返回结构化 `CONFLICT`，上层可重读/重试 |
| MA13-05 | task 已 cancelled 后继续写 success | 状态机拒绝非法流转 |
| MA13-06 | Technical 与 Review 结论互相矛盾 | Synthesis 输出 conflict record，不静默合并 |
| MA13-07 | DAG 上游失败且下游依赖该结果 | 按 `skip/retry/abort` 传播，并记录冲突/降级原因 |

---

## 6.2 未纳入本 Plan 的需求

以下需求在 `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` 中定义，但因与文档生成场景耦合更紧或有独立计划文档，未在本 Plan 中展开：

| 编号 | 需求 | 优先级 | 说明 |
|------|------|--------|------|
| R-MA10 | 子 Agent 上下文隔离（深度研究模式） | P1 | 已于 2026-06-12 完成；现行方案和验证见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` |
| R-MA11 | 生成-审校结构化协议 | P2 | 依赖文档生成能力上线后再实施 |
| R-MA12 | 专用 Agent 角色 + 文件收件箱通信 | P3 | 远期规划，不阻塞核心功能 |

---

## 7. 测试策略

| 阶段 | 测试类型 | 覆盖内容 |
|---|---|---|
| Phase 1 | 单元测试 | CriticAgent 判定逻辑（含幻觉检测、边界回答）、Supervisor DAG 执行和 JSON 解析降级、mock LLM |
| Phase 1 | 集成测试 | **具体 case 见下方 §7.1** |
| Phase 2 | 单元测试 | ExecutionRouter 两级评估逻辑、Pipeline 顺序执行和提前终止 |
| Phase 2 | 集成测试 | Router 三种策略切换；Pipeline + 可选 Critic 审查联动 |
| Phase 2 | 全链路测试 | `消息 → Router → Supervisor → Agent → Critic` 完整链路（mock LLM，验证各组件调用顺序正确） |
| Phase 2 | 单元测试 | CostTracker 记录和超限检查、PromptRegistry 版本加载和 fallback |
| Phase 3 | 单元测试 | AgentTool 深度限制、上下文隔离、与 MCP ToolManager 兼容性 |
| Phase 5 | 单元 + 集成测试 | 只读并发、同资源写串行、不同资源写并行、CAS 冲突、状态机非法跳转、Synthesis 语义冲突 trace |
| 全阶段 | 回归测试 | 现有 `/chat` `/eval` `/documents/chat` 不退化 |

### 7.1 Phase 1 集成测试具体 Case

**Critic-Reviewer 链路**（mock LLM，预设判定结果）：

| Case ID | 场景 | Mock Critic 判定 | 预期行为 |
|---------|------|-----------------|---------|
| C01 | Agent 返回正确答案 | `passed=true` | 直接返回，不触发修订 |
| C02 | Agent 返回含幻觉回答 | `passed=false, issues=[{dimension:"grounding", detail:"引用超出证据"}]` | 触发修订 1 次 → 二次审查 |
| C03 | 修订后 Critic 通过 | 第一次 `false`，第二次 `true` | 返回修订后回答 |
| C04 | 连续 2 次修订均不通过 | 两次均 `false` | escalate=true，告警日志，返回最后修订结果 |
| C05 | GREETING 消息 | 不调用 Critic | 跳过审查，直接返回 |
| C06 | 消息含"快速回答" | 不调用 Critic | 跳过审查，直接返回 |
| C07 | `_safe_parse_json()` 失败 | Critic 返回非 JSON | 日志告警，降级为直接通过（`passed=true`） |

**Supervisor DAG 执行**（mock LLM，预设任务计划）：

| Case ID | 场景 | 预设 TaskPlan | 预期行为 |
|---------|------|--------------|---------|
| S01 | 纯并行：无依赖 | `tasks=[A,B], strategy=parallel` | A、B 同时执行 |
| S02 | 纯串行：链式依赖 | `tasks=[A→B→C], strategy=sequential` | 严格按 A→B→C 顺序执行 |
| S03 | 混合：`[A,B]→C` | `A,B depends_on=[], C depends_on=[A,B]` | A、B 并行，C 等 A、B 都完成后执行 |
| S04 | 环检测 | 任务含循环依赖 `A→B→A` | 拒绝执行，返回错误 |
| S05 | JSON 解析失败降级 | LLM 返回非 JSON | 降级到 `_collaboration_targets()` 快速路径 |
| S06 | 上游失败 + on_failure=skip | A 失败，`A.on_failure="skip"`，B 依赖 A | 跳过 B，其他任务继续 |
| S07 | 上游失败 + on_failure=abort | A 失败，`A.on_failure="abort"` | 终止整个计划，剩余任务标记 cancelled |
| S08 | cancel_event 中途取消 | 执行到第 2 个任务时 cancel | 已完成任务保留，未开始标记 cancelled |

**Orchestrator 全链路**（mock LLM）：

| Case ID | 场景 | 预期行为 |
|---------|------|---------|
| O01 | 单 Agent 请求 → 正常 Critic 审查通过 | `run()` → Agent → Critic → 返回 |
| O02 | 复杂请求 → Supervisor 分解 → DAG 执行 → Critic 审查 | `run()` → Supervisor → DAGExecutor → Agent × N → Critic → 返回 |
| O03 | 回归：现有 `/chat` 行为不退化 | 与改造前响应一致（内容可不同，格式和状态码一致） |

---

## 8. 监控指标补充

| 指标 | 来源 | 说明 |
|---|---|---|
| `critic_pass_rate` | R-MA01 | Critic 审查通过率 |
| `critic_revise_rate` | R-MA01 | 触发修订的比例 |
| `supervisor_decompose_count` | R-MA02 | Supervisor 分解次数 |
| `supervisor_avg_tasks` | R-MA02 | 平均子任务数 |
| `strategy_distribution` | R-MA04 | direct/reAct/planSolve 分布 |
| `pipeline_early_exit_rate` | R-MA03 | Pipeline 提前终止比例 |
| `supervisor_fallback_rate` | R-MA02 | Supervisor JSON 解析失败降级到快速路径的比例 |
| `critic_hallucination_rate` | R-MA01 | Critic 检测到幻觉回答的比例 |
| `stream_progress_latency_ms` | R-MA07 | 流式进度推送延迟 |
| `cost_per_request_p95` | R-MA08 | 每次请求的 Token 费用 P95 |
| `daily_cost` | R-MA08 | 当日累计 Token 费用 |
| `tokens_per_strategy` | R-MA08 | 按执行策略分组的 Token 消耗分布 |
| `agent_resource_lock_wait_ms` | R-MA13 | Agent 写共享资源时等待 lease 的耗时 |
| `agent_conflict_count` | R-MA13 | 按 `state/resource/semantic` 分组的冲突次数 |
| `agent_cas_retry_count` | R-MA13 | 版本冲突后的重读/重试次数 |

---

## 9. R-MA07：多 Agent 链路的流式响应反馈（Phase 2/P1 同步实施）

**技术方案**：

多 Agent 链路使端到端延迟从 ~3s 增长到 ~10-15s，需要中间进度推送避免用户空白等待。

> **LLM 层 streaming 现状**：当前 `core/llm_client.py` 仍为 `"stream": False`（同步调用），`partial` 事件（LLM 逐 token 流式输出）尚未实现。SSE 流式端点通过在 FastAPI 层发送阶段进度事件（`progress`/`task_start`/`task_done`/`done`）实现中间状态推送。后续如需实现 token 级流式输出，需先扩展 `AsyncLLMClient` 支持 `stream=True` 和 `AsyncGenerator` 返回（预估工作量 1-2 小时）。

```python
# api/main.py — SSE 流式端点
from fastapi.responses import StreamingResponse
import json, asyncio

async def _stream_chat(message: str, user_id: str, conv_id: str) -> AsyncGenerator[str, None]:
    """SSE 流式返回聊天进度和最终结果。支持取消传播。"""
    cancel_event = asyncio.Event()

    async def event(event_type: str, data: dict) -> str:
        return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    async def heartbeat() -> None:
        """每 15s 发送心跳，防止代理超时断开。"""
        while True:
            await asyncio.sleep(15)
            yield await event("heartbeat", {})

    yield await event("progress", {"stage": "routing", "message": "正在评估请求复杂度…"})
    strategy = await _router.route(message)

    if strategy == Strategy.PLAN_AND_SOLVE:
        yield await event("progress", {"stage": "planning", "message": "正在分解为子任务…"})
        plan = await _supervisor.decompose(message)
        yield await event("progress", {"stage": "executing", "message": f"正在执行 {len(plan.tasks)} 个子任务…"})

        # 子任务粒度进度推送
        async for task_event in _dag_executor.execute_stream(plan, _orchestrator, cancel_event):
            yield await event(task_event.type, task_event.data)

    yield await event("progress", {"stage": "executing", "message": "正在生成回答…"})
    result = await _orchestrator.run(req, cancel_event=cancel_event)
    yield await event("progress", {"stage": "reviewing", "message": "正在审查回答质量…"})
    yield await event("done", {"content": result.response, "traces": result.to_dict()})


# ── 取消传播 ──
# 客户端断开 SSE 时，FastAPI 自动取消 async generator。
# 在 finally 中设置 cancel_event，DAGExecutor 检查后跳过剩余任务。
async def _stream_with_cancel(...):
    cancel_event = asyncio.Event()
    try:
        async for chunk in _stream_chat(...):
            yield chunk
    except asyncio.CancelledError:
        cancel_event.set()
        yield await event("error", {"message": "请求已取消", "partial": True})
    finally:
        cancel_event.set()

@router.post("/chat/stream")
async def chat_stream(message: str = Form(...), user_id: str = Form(...), conv_id: str = Form(...)):
    return StreamingResponse(
        _stream_with_cancel(message, user_id, conv_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
```

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `api/main.py` | `POST /chat/stream` 和 `POST /documents/chat/stream` SSE 端点 | 🟢 已完成 |
| `agents/orchestrator.py` | `run()` 增加 `progress_callback` 可选参数 + `cancel_event` 参数 | 🟢 已完成 |

> **LLM 层 streaming 说明**：当前 `core/llm_client.py` 仍为 `"stream": False`（同步调用）。SSE 流式端点通过在 FastAPI 层发送阶段进度事件（`progress`/`task_start`/`task_done`/`done`）实现中间状态推送，而非 LLM token 级别的流式输出。`partial` 事件（LLM 逐 token 输出）需后续扩展 `AsyncLLMClient` 支持 `stream=True`。

---

## 9.1 R-MA08：Token 成本追踪与预算控制（Phase 2/P1 同步实施）

**技术方案**：

多 Agent 链路使单次请求 LLM 调用次数倍增（Router + Supervisor + N×Agent + Critic + 修订），需要追踪每次调用的 Token 消耗。

```python
# agents/cost_tracker.py — 实现
from dataclasses import dataclass, field
from typing import List

@dataclass
class LLMCallRecord:
    """单次 LLM 调用的 Token 记录。"""
    step: str           # "router" | "supervisor" | "agent:technical" | "critic" | ...
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    estimated_cost: float  # 按模型单价计算

@dataclass
class RequestCost:
    """单次请求的完整成本。"""
    request_id: str
    calls: List[LLMCallRecord] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls)

    @property
    def total_cost(self) -> float:
        return sum(c.estimated_cost for c in self.calls)


class CostTracker:
    """LLM 调用成本追踪器。"""

    # 模型单价（USD / 1M tokens）
    MODEL_PRICES = {
        "deepseek-v4-flash":  {"prompt": 0.14, "completion": 0.28},
        "deepseek-v4-pro":    {"prompt": 1.10, "completion": 4.40},
        "qwen-turbo":         {"prompt": 0.30, "completion": 0.60},
    }

    def __init__(self, max_tokens_per_request: int = 32768, daily_budget_alert: float = 50.0):
        self.max_tokens_per_request = max_tokens_per_request
        self.daily_budget_alert = daily_budget_alert
        self._daily_total = 0.0

    def record(self, step: str, model: str, usage: dict, latency_ms: float) -> LLMCallRecord:
        """记录一次 LLM 调用，返回记录对象。如超预算则记录告警日志。"""
        prices = self.MODEL_PRICES.get(model, {"prompt": 0.50, "completion": 1.00})
        cost = (
            usage.get("prompt_tokens", 0) / 1_000_000 * prices["prompt"]
            + usage.get("completion_tokens", 0) / 1_000_000 * prices["completion"]
        )
        self._daily_total += cost
        if self._daily_total > self.daily_budget_alert:
            logger.warning(f"日预算告警: 当前 ${self._daily_total:.2f} > 阈值 ${self.daily_budget_alert}")

        return LLMCallRecord(
            step=step, model=model,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            latency_ms=latency_ms,
            estimated_cost=round(cost, 6),
        )

    def check_limit(self, current_tokens: int) -> None:
        """检查是否超过单请求 Token 上限，超过则抛出异常。"""
        if current_tokens > self.max_tokens_per_request:
            raise TokenLimitExceededError(
                f"请求 Token 超限: {current_tokens} > {self.max_tokens_per_request}"
            )
```

**超限处理约定**：

| 场景 | 触发时机 | 行为 |
|------|---------|------|
| 单请求 Token 超限 | `check_limit()` 抛 `TokenLimitExceededError` | ① 停止后续 LLM 调用 ② 返回已生成的部分结果 + `partial_result=true` ③ 在 trace 中记录 `limit_exceeded: true` |
| 日预算告警 | `record()` 中 `_daily_total > daily_budget_alert` | ① 记录 WARNING 日志 ② 不中断当前请求（仅告警）③ 通过 `/monitor` 暴露告警状态 |
| 日预算硬上限（可选） | 待后续版本实现 | 可在 `record()` 前检查 `_daily_total > DAILY_HARD_LIMIT`，超限则拒绝新请求 |

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/cost_tracker.py` | CostTracker + LLMCallRecord + RequestCost + TokenLimitExceededError | 🟢 已完成 |
| `agents/orchestrator.py` | BaseAgent `_call_llm()` 增加 cost 记录回调；`enable_cost_tracker()` | 🟢 已完成 |
| `api/main.py` | 初始化 CostTracker，注入 Orchestrator（通过 `COST_TRACKER_ENABLED` 环境变量控制） | 🟢 已完成 |
| `monitor/performance_monitor.py` | `daily_cost`、`cost_per_request_p95`、`tokens_per_strategy` 指标 | 🟡 待接入 |

---

## 9.2 Prompt 版本管理（Phase 2/P1 同步实施）

**技术方案**：

Supervisor、Critic、Router 以及基础 Agent 的 prompt 随迭代频繁变化，需要版本化管理以支持回滚和 A/B 对比。当前实现采用“Prompt 是代码”的治理口径：模板文件进入 Git，版本必须带 changelog；生产环境应固定 `PROMPT_VERSION`，不依赖 `latest` 或运行时热改。

```python
# agents/prompt_registry.py — 实现
import yaml
from pathlib import Path
from typing import Dict, Optional

class PromptRegistry:
    """Prompt 模板注册中心。从 config/prompts/ 加载 YAML 模板。"""

    def __init__(
        self,
        prompts_dir: str = "config/prompts",
        *,
        strict: bool | None = None,
        require_bound_version: bool | None = None,
    ):
        self._dir = Path(prompts_dir)
        self._cache: Dict[str, dict] = {}

    def get(self, agent_name: str, version: Optional[str] = None) -> str:
        """获取指定 Agent 的 system prompt。
        版本优先级：参数 version > 环境变量 PROMPT_VERSION > latest。
        """
        # 从 config/prompts/{agent_name}.yaml 加载
        # 返回对应版本的 prompt 文本
        ...

    def resolve(self, agent_name: str, version: Optional[str] = None) -> PromptSelection:
        """返回 prompt 文本和 version/source/changelog/git_sha 等元数据。"""
        ...

    def trace(self, agent_name: str, version: Optional[str] = None) -> dict[str, str]:
        """返回可写入 route_trace["prompts"] 的版本信息。"""
        ...

    def list_versions(self, agent_name: str) -> List[str]:
        """列出某 Agent 的所有可用 prompt 版本。"""
        ...
```

**Prompt 文件格式**（`config/prompts/critic.yaml`）：
```yaml
# CriticAgent Prompt
versions:
  - version: "v1.0"
    date: "2026-06-10"
    changelog: "初始版本，覆盖 grounding/accuracy/completeness/safety 四维度"
    template: |
      你是文档回答质量审查员...
  - version: "v1.1"
    date: "2026-06-15"
    changelog: "增加幻觉检测的 few-shot 示例，提高格式一致性"
    template: |
      你是文档回答质量审查员...
```

**生产约束**：

| 环境变量 | 作用 |
|---|---|
| `PROMPT_REGISTRY_ENABLED` | 默认 `1`，关闭后回退代码内置 prompt。 |
| `PROMPT_REGISTRY_DIR` | 模板目录，默认 `config/prompts`。 |
| `PROMPT_VERSION` | 默认版本选择；生产建议固定为具体版本，例如 `v1.0`。 |
| `PROMPT_STRICT_MODE` | 要求每个版本包含 `version/date/changelog/template`。 |
| `PROMPT_REQUIRE_VERSION_BINDING` | 禁止 `latest`，并要求 `DOCFLOW_GIT_SHA` / `GIT_SHA` / `COMMIT_SHA`。 |

**改动文件**（🟢 全部已完成）：

| 文件 | 改动 | 状态 |
|---|---|---|
| `agents/prompt_registry.py` | PromptRegistry — YAML 版本管理、`PromptSelection` 元数据、strict 校验、生产版本/SHA 绑定、内置 fallback | 🟢 已完成 |
| `config/prompts/` | `general.yaml` / `technical.yaml` / `review.yaml` / `code.yaml` / `critic.yaml` / `supervisor.yaml` / `router.yaml` 模板 | 🟢 已完成 |
| `agents/base.py` | 基础 Agent 从 PromptRegistry 加载 system prompt，并在请求 `route_trace["prompts"]` 写入版本信息 | 🟢 已完成 |
| `agents/critic_agent.py` | 从 PromptRegistry 加载 system prompt（内置 fallback），暴露 `prompt_trace()` | 🟢 已完成 |
| `agents/supervisor_agent.py` | 从 PromptRegistry 加载任务分解 prompt（内置 fallback），暴露 `prompt_trace()` | 🟢 已完成 |
| `agents/execution_router.py` | 从 PromptRegistry 加载复杂度评估 prompt（内置 fallback），将版本 trace 写入 `RouteDecision` | 🟢 已完成 |
| `agents/orchestrator.py` | 默认按环境加载 PromptRegistry，注入已创建 Agent/Router/Critic/Supervisor，并把组件 prompt trace 汇总到请求 trace | 🟢 已完成 |

---

## 10. 目录结构重构（🟢 已于 2026-06-10 完成）

> **状态：已完成。** 拆分细节和向后兼容验证见 `MA_IMPLEMENTATION_TRACKER.md` §2。

原 `agent_orchestrator.py`（~462 行）已拆分为以下模块化结构：

```
agents/
  __init__.py          # 向后兼容重导出
  base.py              # BaseAgent, AgentResponse, AgentStats, Request, OrchestratorResult
  types.py             # AgentType, Strategy 枚举
  general_agent.py     # GeneralAgent
  technical_agent.py   # TechnicalAgent
  review_agent.py      # ReviewAgent
  orchestrator.py      # AgentOrchestrator（精简后，仅含路由+编排逻辑）
  json_utils.py        # _safe_parse_json() 容错解析
  critic_agent.py      # 🟢 CriticAgent（Phase 1）
  supervisor_agent.py  # 🟢 SupervisorAgent + TaskPlan + DAGExecutor（Phase 1）
  execution_router.py  # 🟢 ExecutionRouter（Phase 2）
  pipeline.py          # 🟢 AgentPipeline（Phase 2）
  cost_tracker.py      # 🟢 CostTracker（Phase 2）
  prompt_registry.py   # 🟢 PromptRegistry（Phase 2）
  synthesis_agent.py   # 🟢 SynthesisAgent（R-SYN / R-MA09）
  react_planner.py     # 🟢 ReAct 规划器（R-TP02）
  react_executor.py    # 🟢 ReAct 执行器（R-TP02）
  agent_tool.py        # 🟢 AgentTool（Phase 3）
  agent_card.py        # 🟢 AgentCard（Phase 4）
```

原 `agent_orchestrator.py` 保留（向后兼容），通过 `__init__.py` 重导出确保所有现有 import 路径不受影响。拆分后全量编译通过，640 条测试 PASS。

---

## 11. 风险与缓解

| 风险 | 影响 | 概率 | 缓解措施 |
|------|------|------|---------|
| **延迟叠加**：Router(1s) + Supervisor(2s) + Agent(3s) + Critic(3s) = P95 ~9s | 用户体验下降 | 高 | ① R-MA07 流式反馈让用户感知进度 ② Critic 使用更便宜的模型 ③ Level 1 规则引擎避免简单查询调 LLM |
| **JSON 解析脆弱**：Supervisor 和 Critic 都依赖 LLM 输出结构化 JSON | 单点故障导致降级频繁 | 中 | ① 统一 `_safe_parse_json()` 工具函数（已实现 7 层策略） ② 明确降级策略（快速路径/直接通过）③ Prompt 中加 few-shot 示例提高格式一致性 |
| ~~**Phase 并行冲突**~~ | — | — | ✅ 已解决：目录拆分（§10）已于 Phase 1 前完成，R-MA01 和 R-MA02 各自修改独立模块 |
| **Critic-Agent 死循环**：修订后仍不通过，反复拉锯 | 资源浪费 + 超时 | 低 | 硬上限保护（CRITIC_MAX_REVISIONS=2）+ 跨请求熔断（CRITIC_CONSECUTIVE_FAIL=3），超限告警 + escalate |
| **Supervisor 分解质量不稳定**：复杂问题分解不合理导致下游执行失败 | 回答质量差 | 中 | ① 分解失败时降级到快速路径 ② 在 trace 中记录分解结果供后续调优 ③ 基线评测覆盖分解场景 |
| **Token 成本失控**：多 Agent 链路使每次请求 LLM 调用次数倍增 | 运营成本超预算 | 中 | ① R-MA08 CostTracker 实时追踪（已实现） ② `MAX_TOKENS_PER_REQUEST` 硬上限 ③ `DAILY_BUDGET_ALERT` 日预算告警 |
| **Pipeline 上下文溢出**：前一步长输出导致下一步超出模型上下文窗口 | 回答截断或质量下降 | 中 | ① PipelineStep.context_mode 支持 summary/key_points 压缩 ② 默认 max_context_tokens=2048 |
| **多 Agent 并发写冲突**：两个 Agent 同时修改同一文档、memory 或任务状态 | 数据覆盖、状态乱跳、最终答案不一致 | 中 | ① R-MA13 引入 resource_key lease ② 写入携带 expected_version ③ 状态机拒绝非法流转 ④ trace 记录 conflict/retry |
| **SSE 连接泄漏**：客户端异常断开后未正确清理 cancel_event | 资源泄漏 | 低 | ① FastAPI StreamingResponse 自动检测客户端断开 ② finally 块设置 cancel_event ③ heartbeat 检测僵尸连接 |
| **R-MA10 缺失 Plan**：需求文档（P1）要求子 Agent 上下文隔离，但多智能体协作 Plan 未覆盖 | 功能缺口 | ✅ 已解决 | R-MA10 已于 2026-06-12 完成；现行方案、实现结果和验证见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_PLAN.md` |
