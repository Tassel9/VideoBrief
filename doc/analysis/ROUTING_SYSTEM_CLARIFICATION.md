# DocFlow 路由系统概念澄清与能力盘点

日期：2026-06-22

> 背景：简历中存在将"意图识别 + 执行路由"误标为"Agentic RAG"的问题；同时需要对三层级联、DAG 编排、槽位/置信度/追问等能力做一次准确的代码级盘点，明确哪些已落地、哪些是缺口。

---

## 1. 概念纠正：这不是 "Agentic RAG"，是"意图识别 + 执行路由"

### 1.1 两个不同层面的系统

| 简历误写 | 实际系统 | 所属层 |
|---|---|---|
| "Agentic RAG 动态执行路由" | `ExecutionRouter` + `IntentRecognizer` | **Agent 编排层** |
| — | `HybridRetriever` + `BM25Index` + RRF 融合 | **RAG 检索层** |

**RAG（Retrieval-Augmented Generation）** 的定义是"检索增强生成"——关注的是**怎么从文档库中查到相关内容**，涉及混合检索、Embedding、重排序、chunk 策略等。对应代码在 `mcp/hybrid_retriever.py`、`mcp/bm25_index.py`、需求文档 R-RAG01~R-RAG17。

**ExecutionRouter（执行路由）** 的定义是"请求复杂度评估 + 执行策略分发"——关注的是**拿到请求后走哪条执行路径**（直接调工具 / ReAct 多步推理 / Plan-and-Solve 任务编排）。对应代码在 `agents/execution_router.py`、`core/intent_recognizer.py`。

**Agentic RAG** 在学术上有特定含义（如 Self-RAG：Agent 自主判断要不要检索、检索结果好不好、要不要再搜一次），对应需求 R-RAG17，**当前代码尚未实现**。

> **结论**：简历中用"Agentic RAG"描述路由系统是概念错位。应改为"意图驱动的多策略执行路由"或"请求复杂度感知的动态执行路由"。

### 1.2 实际系统架构

```text
用户请求
  │
  ├─ IntentRecognizer（意图识别，三路融合）
  │   ├─ L1 规则快筛（关键词模式匹配，零延迟，权重 10%）
  │   ├─ L2 语义匹配（n-gram 哈希向量相似度，低延迟，权重 20%）
  │   └─ L3 LLM 推理（Few-shot 语义理解，~300ms，权重 70%）
  │   输出：IntentCategory / confidence / urgency / entities / reasoning
  │
  ├─ ExecutionRouter（执行策略路由，两级评估）
  │   ├─ L1 规则引擎（消息长度 / 问候语 / 复杂关键词，零延迟）
  │   └─ L2 LLM 复杂度评估（0-1 打分，~300ms）
  │
  └─ 三条执行路径
      ├─ Strategy.DIRECT_TOOL    → 直接工具调用（不经过 Agent）
      ├─ Strategy.BOUNDED_REACT  → ReAct 多步推理 + Agent
      └─ Strategy.PLAN_AND_SOLVE → SupervisorAgent 拆解 → DAGExecutor 编排
```

---

## 2. 三层级联降本提效 — 盘点

### 2.1 IntentRecognizer 的三层融合（✅ 已落地）

代码位置：`core/intent_recognizer.py:14-17`

```python
# 三路融合策略：
#   1. LLM 语义理解（权重 70%）—— 主力，理解复杂语义和上下文
#   2. Embedding 向量相似度（权重 20%）—— 快速匹配常见表达
#   3. 关键词模式匹配（权重 10%）—— 零延迟兜底
```

| 层级 | 方法 | 权重 | 延迟 | 定位 |
|---|---|---|---|---|
| L1 规则快筛 | `_pattern_recognize()` — 关键词命中计数 | 10% | 零延迟 | 兜底，极端情况保可用 |
| L2 语义匹配 | `_embedding_recognize()` — n-gram 哈希向量 + 余弦相似度 | 20% | 低延迟 | 快速匹配常见表达，不调 LLM |
| L3 LLM 推理 | `_llm_recognize()` — Few-shot prompt + 对话上下文 | 70% | ~300ms | 主力，处理复杂语义 |

关键设计点：
- **LLM 和 Embedding 并行调用**（`asyncio.gather`），不串行等待
- 三路结果通过**加权投票**合并（权重可通过 `INTENT_WEIGHTS` 环境变量调整）
- Embedding 不可用时（如 DeepSeek API 不支持），自动降级为 `LLM:0.85 + PAT:0.15` 两路
- 远端 Embedding 失败时，用**本地字符 n-gram 哈希向量**兜底（`_local_embedding()`），不中断服务

### 2.2 ExecutionRouter 的两级评估（✅ 已落地）

代码位置：`agents/execution_router.py:81-228`

| 层级 | 方法 | 延迟 | 触发条件 |
|---|---|---|---|
| L1 规则引擎 | `_rule_based_assess()` — 消息长度 < 20 / 命中问候语 / 命中复杂关键词 | 零延迟 | 规则命中则直接返回，跳过 LLM |
| L2 LLM 评估 | `_assess_complexity()` — LLM 打分 0-1，映射到策略 | ~300ms | L1 无法判定时 |

```text
L1 规则引擎命中逻辑：
  消息长度 < 20 字符           → DIRECT_TOOL
  命中 GREETING 集合           → DIRECT_TOOL
  命中复杂关键词（对比/跨文档等） → PLAN_AND_SOLVE
  以上都不命中                  → 进入 L2

L2 LLM 打分映射：
  score < 0.3  → DIRECT_TOOL    （简单查询，直接工具调用）
  0.3 ≤ score < 0.7 → BOUNDED_REACT  （中等复杂度，ReAct + Agent）
  score ≥ 0.7 → PLAN_AND_SOLVE  （高复杂度，Supervisor 拆解 → DAG）
```

### 2.3 "三层级联降本提效" 的准确描述

虽然 IntentRecognizer 和 ExecutionRouter 是两个独立模块，但它们的组合客观上形成了**关键词规则 → 语义向量 → LLM 推理**的递进式降本链路。简历中可统一表述为：

> 设计**三层级联意图理解与执行路由架构**：关键词规则快筛（零延迟兜底）→ 向量语义匹配（低延迟常见意图）→ LLM 深度推理（复杂语义 + 复杂度评估），三路并行加权投票，按置信度与复杂度自适应分发至直接问答、ReAct 推理与 Plan-and-Solve 三条执行路径，兼顾响应速度、推理质量与 API 成本。

---

## 3. 多意图拆解与 DAG 编排 — 盘点

### 3.1 SupervisorAgent：LLM 驱动的任务分解（✅ 已落地）

代码位置：`agents/supervisor_agent.py:118-228`

```python
class SupervisorAgent:
    """LLM 驱动的任务分解与调度 Agent。"""

    async def decompose(self, message: str) -> TaskPlan:
        """LLM 分解任务，返回 TaskPlan（含 DAG）。"""
```

输出的 `TaskPlan` 结构：

```python
@dataclass
class TaskPlan:
    tasks: List[SubTask]           # 原子子任务列表
    strategy: str                  # "sequential" | "parallel" | "hybrid"
    needs_decomposition: bool      # 是否需要分解

@dataclass
class SubTask:
    id: int                        # 任务 ID
    agent: str                     # Agent 类型: "general" | "technical" | "review"
    instruction: str               # 子任务指令
    mode: str = "react"            # "react" | "direct"
    depends_on: List[int]          # 依赖关系（关键：按依赖编排）
    on_failure: str = "skip"       # 上游失败策略: "skip" | "retry" | "abort"
```

### 3.2 DAGExecutor：拓扑排序 + 并行执行（✅ 已落地）

代码位置：`agents/supervisor_agent.py:231-350`

```python
class DAGExecutor:
    """按拓扑排序执行 DAG 任务计划。

    支持：
    - 拓扑排序 + 环检测（有环则拒绝执行）
    - 无依赖任务并行执行（同一拓扑层并发）
    - cancel_event 中途取消
    - 上游失败时按 on_failure 策略处理下游（skip/retry/abort）
    - mode="direct" 时跳过 ReAct 工具循环
    """
```

执行流程：
```text
SupervisorAgent.decompose()
  → TaskPlan（含 SubTask 列表 + depends_on）
    → DAGExecutor.execute()
      → 1. 环检测 (_has_cycle)
      → 2. 拓扑排序 (_topological_sort)
      → 3. 按拓扑层级分批并行执行 (_topological_layers)
      → 4. 上游失败按 on_failure 策略处理下游
      → 5. SynthesisAgent 汇总结果
```

### 3.3 动态重规划（✅ 已落地）

```python
async def revise_plan(
    self,
    original_plan: TaskPlan,
    completed_results: List[TaskResult],
) -> Optional[TaskPlan]:
    """基于已完成任务的结果，修订剩余计划。"""
```

---

## 4. 输出能力盘点：槽位 / 置信度 / 追问

### 4.1 IntentResult 完整输出结构

代码位置：`core/intent_recognizer.py:58-65`

```python
@dataclass
class IntentResult:
    intent:        IntentCategory              # 意图类别（10 类）
    confidence:    float                       # 置信度 0-1
    urgency:       UrgencyLevel                # 紧急程度（LOW/MEDIUM/HIGH/CRITICAL）
    entities:      Dict[str, List[str]]        # 槽位实体
    reasoning:     str                         # LLM 推理说明
    latency_ms:    float                       # 识别耗时
    intent_scores: Dict[str, float]            # 各路原始得分（LLM/EMB/PAT）
```

### 4.2 能力盘点

| 能力 | 状态 | 实现位置 | 说明 |
|---|---|---|---|
| **槽位抽取** | ✅ 已落地 | `IntentRecognizer._extract_entities()` | 提取 `document`, `topic`, `date`, `person`, `system`, `risk` 六类实体 |
| **置信度** | ✅ 已落地 | `IntentResult.confidence` + `IntentResult.intent_scores` | 综合置信度 + 各路原始得分，可追溯 |
| **是否要追问** | ❌ **缺失** | — | 代码中不存在 `need_clarification`、`follow_up_questions`、`missing_info` 等字段或逻辑 |

### 4.3 追问能力的缺口分析 → ✅ 已实现（2026-06-22）

**当前状态**：R-RF06 追问功能已落地，纯规则引擎零额外 LLM 调用。

**实现文件**：

| 文件 | 变更 |
|---|---|
| `core/intent_recognizer.py` | 新增 `ClarificationNeed` 数据类、`_assess_clarification()` 方法、`_intent_display_name()` 静态方法；`IntentResult` 增加 `clarification` 字段 |
| `agents/base.py` | `OrchestratorResult` 增加 `clarification` 字段 |
| `agents/orchestrator.py` | `run()` 和 `_run_with_supervisor()` 透传 `clarification` |
| `api/main.py` | `ChatResponse` 增加 `need_clarification`/`clarification_reason`/`clarification_questions`/`missing_slots`；`/chat` 和 `/documents/chat` 端点返回追问信息 |
| `tests/test_clarification.py` | 27 条单元测试覆盖全部 5 条判定规则 |

**判定逻辑（五条纯规则，零 LLM 调用）**：

1. **置信度过低**（< 0.4，可通过 `INTENT_CLARIFY_CONFIDENCE_THRESHOLD` 配置）→ 必须追问
2. **意图为 OTHER + 置信度 < 0.55** → 追问用户意图澄清
3. **多路投票存在冲突** → 提示用户明确需求
4. **消息过短**（< 10 字符且非问候语）→ 要求补充细节
5. **关键实体槽位缺失**：
   - QUERY → 缺 `document`/`topic`
   - COMPLAINT → 缺 `document`/`topic`/`risk`
   - REQUEST/REVIEW → 缺 `document`
   - TECHNICAL/PERMISSION → 缺 `system`

**API 响应示例**（信息不足时）：

```json
{
  "response": "请问您想查询哪个文档或哪类制度的内容？",
  "need_clarification": true,
  "clarification_reason": "缺少关键信息: document, topic",
  "clarification_questions": [
    "您想查询哪个文档或哪类制度的内容？",
    "您想了解关于什么主题的信息？"
  ],
  "missing_slots": ["document", "topic"]
}
```

**建议后续迭代**（非本需求范围）：
- 前端对话 UI 可以基于 `clarification_questions` 渲染引导按钮/快捷回复
- 多轮对话中可以利用 `missing_slots` 做渐进式槽位填充
- LLM 驱动的高级追问生成（当前为规则模板）

---

## 5. 简历建议改写

### 5.1 问题版本

> ❌ 构建 Agentic RAG 动态执行路由，按复杂度分发至直接问答、ReAct 推理与 DAG 计划执行，解决复杂问题拆解与路径选择问题。

**问题**：
1. "Agentic RAG" 概念错位——这是意图识别 + 执行路由，不是 RAG
2. 三层级联降本提效的设计没有体现
3. DAG 编排的细节（依赖关系、拓扑排序、并行执行、失败策略）没有展开
4. 槽位抽取和置信度输出没有提及

### 5.2 建议版本

> 设计**三层级联意图理解与动态执行路由**：关键词规则快筛（零延迟）→ 向量语义匹配（低延迟常见意图）→ LLM 深度推理（复杂语义+复杂度评估），三路并行加权投票，输出意图类别、置信度与槽位实体；按复杂度自适应分发至直接工具调用、ReAct 多步推理、Plan-and-Solve 三种执行策略。
>
> 实现**LLM 驱动的多意图拆解与 DAG 编排**：对复杂请求自动分解为原子子任务，标注 Agent 类型与依赖关系，通过拓扑排序 + 环检测后按层并行执行无依赖任务，支持上游失败降级策略（skip/retry/abort）与基于中间结果的动态重规划。

### 5.3 可选精简版（单句）

> 构建**三层级联意图识别与自适应执行路由**：规则快筛→向量匹配→LLM 推理三路融合输出意图/置信度/槽位，按复杂度分发至直接问答、ReAct 推理与 DAG 编排三条路径；复杂请求通过 LLM 自动拆解为含依赖关系的原子任务，按拓扑排序并行执行并支持动态重规划。

---

## 6. 相关代码索引

| 模块 | 文件 | 关键类/方法 |
|---|---|---|
| 意图识别 | `core/intent_recognizer.py` | `IntentRecognizer`, `IntentResult`, `IntentCategory` |
| 实体提取 | `core/intent_recognizer.py:359` | `IntentRecognizer._extract_entities()` |
| 执行路由 | `agents/execution_router.py` | `ExecutionRouter`, `RouteDecision`, `Strategy` |
| 模型路由 | `core/auto_router.py` | `AutoModelRouter`, `AutoRouteDecision` |
| 任务分解 | `agents/supervisor_agent.py:118` | `SupervisorAgent.decompose()` |
| DAG 执行 | `agents/supervisor_agent.py:231` | `DAGExecutor.execute()` |
| 路由追踪 | `core/route_trace.py` | `RouteTrace`, `ComplexityRouteTrace` |
| 需求文档 | `doc/requirements/RAG_UPGRADE_REQUIREMENT.md` | R-RAG17 Self-RAG（真正的 Agentic RAG 需求，尚未实现） |
| 路由漏斗需求 | `doc/requirements/ROUTING_FUNNEL_REQUIREMENT.md` | R-RF01~R-RF05 |
| 多智能体方案 | `doc/plans/MULTI_AGENT_COLLABORATION_PLAN.md` | R-MA04 ExecutionRouter |
