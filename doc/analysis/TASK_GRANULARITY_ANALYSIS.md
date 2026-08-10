# DocFlow 任务拆分粒度分析

日期：2026-07-03

> 背景：对照"复杂任务拆分四标准"（语义完整性、工具与能力边界、可验证性、失败代价），审计 DocFlow 当前的任务分解机制，判断项目是否已学习并编码了这些粒度原则。
> 关联需求：`doc/requirements/TASK_GRANULARITY_REQUIREMENT.md`
> 关联计划：`doc/plans/TASK_GRANULARITY_PLAN.md`
> **实施状态（2026-07-03）**：✅ 全部实施完成。4 条需求落地，10 条粒度测试通过。

---

## 1. 审计结论（实施前）

> 以下为 2026-07-03 实施前的代码审计结论。当前状态见关联需求/计划文档。

**DocFlow 当前的任务拆分机制没有显式学习或编码任务粒度四标准。** 任务分解完全委托给 LLM（`SupervisorAgent.decompose()`），prompt 中只有"有哪些 Agent 可用"和"输出什么格式"，没有任何粒度约束。

不过，DocFlow 在架构层面有几个设计与这些原理**方向一致**，只是尚未上升为显式的粒度规则。

---

## 2. 当前拆分机制全景

### 2.1 三层决策链路

```text
用户请求
  │
  ├─ IntentRecognizer（意图识别，三路融合）
  │   └─ 判断用户意图类别，与拆分无关
  │
  ├─ ExecutionRouter（复杂度评估 → 策略分发）
  │   ├─ 简单 (score<0.3)  → DIRECT_TOOL（不拆分）
  │   ├─ 中等 (0.3~0.7)   → BOUNDED_REACT（不拆分）
  │   └─ 复杂 (score≥0.7) → PLAN_AND_SOLVE（进入 Supervisor 拆分）
  │
  └─ SupervisorAgent.decompose()（LLM 自由裁决拆分）
      └─ DAGExecutor.execute()（拓扑排序 + 并行执行 + 失败传播）
```

关键文件：
- `agents/execution_router.py` — 复杂度评估与策略路由
- `agents/supervisor_agent.py` — LLM 驱动的任务分解 + DAGExecutor

### 2.2 SupervisorAgent 的 decompose prompt（完整原文）

```python
DECOMPOSE_PROMPT = """你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

返回 JSON（仅 JSON，不要包含任何其他文本）：
{
  "needs_decomposition": true/false,
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "具体指令", "mode": "react",
     "depends_on": [], "on_failure": "skip"},
    {"id": 2, "agent": "review", "instruction": "具体指令", "mode": "direct",
     "depends_on": [1], "on_failure": "abort"}
  ],
  "strategy": "sequential" | "parallel" | "hybrid"
}

mode 取值：
  - "react": Agent 收到 instruction 后走 ReAct 工具循环（检索文档、调用工具等）
  - "direct": Agent 直接用 instruction 作为 prompt 生成回答（不调工具）

on_failure 取值：
  - "skip": 跳过下游依赖任务
  - "retry": 重试 1 次后跳过
  - "abort": 终止整个计划
"""
```

**问题：prompt 完全依赖 LLM 对"任务规划"的通用理解，没有注入任何粒度判断规则。**

---

## 3. 与四项核心标准的逐项对照

### 3.1 语义完整性："子任务应对应完整工作单元"

| 维度 | 当前状态 | 判定 |
|---|---|---|
| 是否有防止"半截动作"的约束？ | ❌ 没有。LLM 可能输出 `"instruction": "打开文档A"` 这种过细任务 | **缺失** |
| 是否有防止"过于抽象的大块"的约束？ | ❌ 没有。LLM 可能输出 `"instruction": "全面分析文档并给出所有建议"` 这种过粗任务 | **缺失** |
| 两层分工（Supervisor vs ReAct）是否体现此原则？ | ✅ 代码注释明确写了"Supervisor 不替代 ReAct planning，ReAct 不跨越 Agent 边界" | **隐式一致** |

**详细分析**：

DocFlow 的架构在 Supervisor（Agent 间调度）和 ReAct（Agent 内工具循环）之间画了清晰的边界。这恰好呼应了"不要拆成机械化小动作"的原则——如果某个动作只是 Agent 内部工具调用的一步（如"打开文档"），它不应该暴露为 Supervisor 层的子任务。

但这个设计意图**只在代码注释中**，没有写入 Supervisor 的 decompose prompt。LLM 在分解时并不知道这个边界约束。

### 3.2 工具与能力边界："跨工具/数据源/权限域应拆分"

| 维度 | 当前状态 | 判定 |
|---|---|---|
| 不同 Agent type 是否有不同的工具可见性？ | ✅ `MCPToolManager.get_function_definitions_for_agent()` 按 agent type、skill、MCP scope、tenant whitelist 过滤 | **已具备** |
| Supervisor prompt 是否引导按工具边界拆分？ | ❌ 没有。prompt 只说"有哪些 Agent 可用"，不说"什么情况下应该用哪个" | **缺失** |
| 是否有跨工具边界的自动检测？ | ❌ 没有。完全依赖 LLM 判断 | **缺失** |

**详细分析**：

DocFlow 的工具层隔离已经做得很细：不同 Agent type 看到的工具列表不同，MCP scope 和 tenant whitelist 进一步限制。但 Supervisor 在分解任务时，并不知道子任务会用到哪些工具，也无法判断是否跨了工具边界。

如果 LLM 分解出 `{"instruction": "检索文档并分析架构并检查格式错误", "agent": "technical"}`，Supervisor 不会警告"这个子任务涉及检索、分析、审校三类工具，可能应该拆分"。

### 3.3 可验证性："子任务完成应可判断是否达标"

| 维度 | 当前状态 | 判定 |
|---|---|---|
| 是否有 per-task 的校验门槛？ | ❌ `SubTask` 没有 `acceptance_criteria` 字段 | **完全缺失** |
| `on_failure` 是否能判断成功/失败？ | ⚠️ 只能判断 Agent 是否抛异常或返回 `success=False`，不能判断内容质量 | **仅覆盖崩溃，不覆盖质量** |
| Critic/Synthesis 是否能做结果校验？ | ✅ CriticAgent 可审查输出质量，SynthesisAgent 可汇总 | **事后校验，非事前标准** |

**详细分析**：

`SubTask` 数据结构当前为：

```python
@dataclass
class SubTask:
    id: int
    agent: str             # Agent 类型
    instruction: str       # 子任务指令
    mode: str = "react"    # "react" | "direct"
    depends_on: List[int]  # 依赖关系
    on_failure: str = "skip"  # "skip" | "retry" | "abort"
```

没有任何字段定义"怎样算完成"。`on_failure` 只处理 Agent 崩溃/异常，无法判断"Agent 成功返回了，但内容质量不达标"的情况。

对比你提供的原理——"如果一个步骤做完以后无法验证结果质量，这个粒度通常就是不合理的"——DocFlow 既没有在分解时要求子任务可验证，也没有在执行后自动校验子任务结果。

### 3.4 失败代价："高成本操作应拆细"

| 维度 | 当前状态 | 判定 |
|---|---|---|
| `on_failure` 是否支持 abort？ | ✅ `abort` 可终止整个计划，防止级联浪费 | **已具备** |
| 是否按"失败代价"分层拆分？ | ❌ 没有。拆分粒度不区分"只读分析"和"写操作" | **缺失** |
| 是否有"校验→提交"两阶段？ | ❌ 没有。`mode="direct"` 直接生成，无校验阶段 | **缺失** |

**详细分析**：

`DAGExecutor` 的失败处理设计是 DocFlow 最接近"失败代价"原理的部分：

```text
上游失败 → 按 on_failure 策略处理下游：
  - "skip": 跳过下游依赖任务（默认）
  - "retry": 重试 1 次后跳过
  - "abort": 终止整个计划
```

但这是**执行层**的失败处理，不是**规划层**的粒度控制。规划层（`decompose()`）在生成子任务时，不会因为某个步骤涉及"写数据库/发邮件/调付费 API"而自动拆成"读取→生成→校验→提交"四个子任务。

---

## 4. 做得好的部分

以下是 DocFlow 当前设计中与粒度原理方向一致、应保留和强化的部分：

| 设计 | 对应原理 | 说明 |
|---|---|---|
| **两层分工**（Supervisor ↔ ReAct） | 语义完整性 | Supervisor 不拆 Agent 内部动作，避免"机械化小动作" |
| **复杂度自适应路由**（ExecutionRouter） | 稳定性 vs 成本平衡 | 简单请求不拆分，避免"过度拆分导致链路过长" |
| **DAG 拓扑执行**（DAGExecutor） | 失败代价 | 按依赖分层并行，失败隔离，支持 cancel |
| **on_failure 三级策略**（skip/retry/abort） | 失败代价 | 控制了级联失败的成本 |
| **Agent type 工具过滤** | 工具边界 | 不同 Agent 看到不同工具，隐式约束了"谁能做什么" |
| **Critic 审查 + Synthesis 汇总** | 可验证性（事后） | 结果质量有审查和综合环节 |

---

## 5. 建议：将粒度原则显式编码

> **注意（2026-07-03）**：以下建议已正式化为需求规格和实施方案，详见：
> - `doc/requirements/TASK_GRANULARITY_REQUIREMENT.md` — 4 条需求（R-TG01~R-TG04）
> - `doc/plans/TASK_GRANULARITY_PLAN.md` — 3 个 Phase 的技术实施方案
>
> 本章保留作为快速参考摘要，以正式文档为准。

### 5.1 短期（改 prompt，零代码改动）

增强 `DECOMPOSE_PROMPT`，在 `agents/supervisor_agent.py` 中加入粒度规则：

```python
DECOMPOSE_PROMPT = """你是文档处理任务规划专家。将用户请求分解为子任务。

## 可用 Agent
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

## 任务粒度规则（必须遵守）
1. **语义完整性**：每个子任务必须是一个完整的工作单元（如"抽取文档关键信息"），
   不要拆成半截动作（如"打开文档"），也不要合并过多目标。
2. **工具边界**：如果子任务需要用不同类别的工具（检索 vs 分析 vs 审校），应拆开。
3. **可验证性**：每个 instruction 中应隐含判断标准（如"列出不少于 3 个风险点"）。
4. **失败代价**：涉及写操作或外部调用的任务，拆成"准备→生成→校验→提交"阶段。

## 输出格式
...（保持现有格式不变）
"""
```

### 5.2 中期（改数据结构 + 执行器）

- 在 `SubTask` 中增加 `acceptance_criteria: Optional[str]` 字段
- 在 `DAGExecutor` 中增加 per-task 的 post-execution 校验钩子
- 在 `ExecutionRouter` 中增加"是否含写操作"的快速检测（关键词匹配），含写操作自动提高复杂度分数

### 5.3 长期（规则引擎 + LLM 混合）

- 构建一个轻量的 **Task Granularity Rule Engine**，在 LLM 分解后做结构校验：
  - instruction 长度过短（< 10 字）→ 警告"可能过细"
  - instruction 含 3+ 个不同动作动词 → 警告"可能过粗"
  - 跨 Agent type 依赖但 instruction 语义重叠 → 警告"可能需要合并"
- 将校验结果作为 `warnings` 字段附加到 `TaskPlan`，供上层决策是否重新分解

---

## 6. 非目标

- 不要求 LLM 分解达到 100% 的粒度正确率（LLM 本质上是概率性的）
- 不引入硬编码的任务模板（会丧失灵活性）
- 不在本阶段增加 per-task 的自动质量评分（那是 Critic 的职责）

---

## 附录：关键代码位置

| 文件 | 关键内容 |
|---|---|
| `agents/supervisor_agent.py:48-97` | `SubTask` / `TaskPlan` 数据结构 |
| `agents/supervisor_agent.py:118-228` | `SupervisorAgent` + `DECOMPOSE_PROMPT` |
| `agents/supervisor_agent.py:280-435` | `DAGExecutor` 拓扑执行 + 失败传播 |
| `agents/execution_router.py:81-228` | `ExecutionRouter` 两级复杂度评估 |
| `agents/orchestrator.py:1394-1450` | `_run_with_supervisor()` 全流程入口 |
| `doc/plans/MULTI_AGENT_COLLABORATION_PLAN.md:194-310` | Supervisor + DAG 设计文档 |
| `doc/plans/TOOL_USE_AND_PLANNING_PLAN.md:870-1070` | 动态规划增强方案 |
| `doc/analysis/ROUTING_SYSTEM_CLARIFICATION.md` | 路由系统能力盘点 |
