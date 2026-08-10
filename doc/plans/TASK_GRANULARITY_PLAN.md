# DocFlow 任务粒度规范化 — 实施方案

日期：2026-07-03

> 文档定位：任务粒度四项规则（R-TG01~R-TG04）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TASK_GRANULARITY_REQUIREMENT.md`。
> 前置分析：`doc/analysis/TASK_GRANULARITY_ANALYSIS.md`（代码审计结论 + 四标准对照）。

---

## 1. 实施总览

```text
Phase 1（P0）: R-TG01 + R-TG04 — prompt 粒度规则 + 回归测试
  ├─ 1.1 DECOMPOSE_PROMPT 增强（四项粒度规则 + 正反例）
  ├─ 1.2 PromptRegistry YAML 同步更新
  └─ 1.3 粒度专项单测

Phase 2（P1）: R-TG02 — SubTask.acceptance_criteria
  ├─ 2.1 SubTask 数据结构扩展
  ├─ 2.2 from_dict/to_prompt_text 兼容
  └─ 2.3 decompose prompt 引导 LLM 填写

Phase 3（P2）: R-TG03 — Router 高风险动词检测
  ├─ 3.1 WRITE_RISK_KEYWORDS 规则集
  └─ 3.2 路由升级逻辑 + trace
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

### 2.1 当前状态（2026-07-03）

| Phase | 编号 | 需求 | 状态 | 测试 |
|-------|------|------|------|------|
| Phase 1 (P0) | R-TG01 | Supervisor decompose prompt 粒度规则注入 | � 已完成 | 10 条粒度测试 PASS |
| Phase 1 (P0) | R-TG04 | 粒度回归测试 | 🟢 已完成 | 10 条粒度测试 PASS |
| Phase 2 (P1) | R-TG02 | SubTask 增加 acceptance_criteria | 🟢 已完成 | TG-S03/S04 PASS |
| Phase 3 (P2) | R-TG03 | Router 高风险动词检测 | 🟢 已完成 | TG-S05 PASS |

---

## 3. Phase 1（P0）：prompt 粒度规则 + 测试

### 3.1 R-TG01：DECOMPOSE_PROMPT 增强

#### 3.1.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/supervisor_agent.py` | **修改** | `DECOMPOSE_PROMPT` 类变量增加"任务粒度规则"章节 |
| `config/prompts/supervisor.yaml` | **修改** | 同步更新 PromptRegistry 版本 |

#### 3.1.2 prompt 修改方案

**当前 prompt**（`agents/supervisor_agent.py:127-166`）：

```python
DECOMPOSE_PROMPT = """你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

返回 JSON（仅 JSON，不要包含任何其他文本）：
{...}

mode 取值：
  - "react": ...
  - "direct": ...

on_failure 取值：
  - "skip": ...
  - "retry": ...
  - "abort": ...

示例 1（单任务）：...
示例 2（需要分解）：..."""
```

**目标 prompt**（在"可用 Agent"与"返回 JSON"之间插入粒度规则章节）：

```python
DECOMPOSE_PROMPT = """你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

## 任务粒度规则（必须遵守）

1. **语义完整性**：每个子任务必须是一个完整的工作单元。
   ✅ 正确: "抽取文档A的关键技术指标"
   ❌ 错误: "打开文档A"（这是工具动作，不是规划层任务）
   ❌ 错误: "全面分析所有文档并给出建议"（目标过多，应拆分）

2. **工具边界**：如果一个子任务需要用不同类别的工具（检索 vs 分析 vs 审校），应拆分为独立子任务。
   ✅ 正确: Task1→technical"分析文档架构", Task2→review"检查格式错误"
   ❌ 错误: 一个 task 同时要求"分析架构并检查格式错误"

3. **可验证性**：每个 instruction 中应隐含判断标准，让执行者知道"怎样算完成"。
   ✅ 正确: "列出文档中不少于 3 个架构风险点，每个附原文引用"
   ❌ 错误: "看看文档有什么问题"（过于模糊，无法判断是否完成）

4. **失败代价**：涉及写操作、外部发送、审批提交的任务，拆成"准备→生成→校验→提交"阶段。
   ✅ 正确: Task1→"准备报告内容", Task2→"生成报告草稿", Task3→"校验格式和完整性", Task4→"确认提交"
   ❌ 错误: 一个 task 直接"生成报告并发送"

返回 JSON（仅 JSON，不要包含任何其他文本）：
{
  "needs_decomposition": true/false,
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "具体指令", "mode": "react", "depends_on": [], "on_failure": "skip"},
    {"id": 2, "agent": "review",    "instruction": "具体指令", "mode": "direct", "depends_on": [1], "on_failure": "abort"}
  ],
  "strategy": "sequential" | "parallel" | "hybrid"
}

（mode 取值、on_failure 取值和示例保持不变，与当前 prompt 一致）
"""
```

> **设计决策**：粒度规则放在"可用 Agent"之后、"返回 JSON"之前。不放末尾——LLM 对 prompt 中间位置的注意力通常高于末尾。不放开头——Agent 列表是分解的前提信息，必须先知道有哪些 Agent 可用才能讨论粒度。

#### 3.1.3 示例更新

现有两个示例替换为覆盖粒度规则的示例：

```text
示例 1（单任务，语义完整无需拆分）：
用户请求: "总结这份文档"
{"needs_decomposition": false, "tasks": [{"id": 1, "agent": "general", "instruction": "用 3-5 个要点总结文档核心内容，每个要点附原文引用", "mode": "react", "depends_on": [], "on_failure": "skip"}], "strategy": "sequential"}

示例 2（跨工具边界，需要拆分）：
用户请求: "分析这份技术文档的架构，并检查其中的格式错误"
{"needs_decomposition": true, "tasks": [{"id": 1, "agent": "technical", "instruction": "分析文档架构，列出至少 3 个关键技术组件及其交互关系", "mode": "react", "depends_on": [], "on_failure": "skip"}, {"id": 2, "agent": "review", "instruction": "检查文档格式错误，列出发现的格式问题", "mode": "react", "depends_on": [], "on_failure": "skip"}], "strategy": "parallel"}

示例 3（高失败代价，需要分层拆分）：
用户请求: "生成项目总结报告并发送给团队"
{"needs_decomposition": true, "tasks": [{"id": 1, "agent": "technical", "instruction": "检索项目信息并准备报告内容大纲", "mode": "react", "depends_on": [], "on_failure": "abort"}, {"id": 2, "agent": "general", "instruction": "根据大纲生成报告草稿", "mode": "direct", "depends_on": [1], "on_failure": "retry"}, {"id": 3, "agent": "review", "instruction": "校验报告格式和内容完整性，确认无误", "mode": "direct", "depends_on": [2], "on_failure": "retry"}, {"id": 4, "agent": "general", "instruction": "确认校验通过后，提交发送", "mode": "direct", "depends_on": [3], "on_failure": "abort"}], "strategy": "sequential"}
```

#### 3.1.4 supervisor.yaml 新增版本

`config/prompts/supervisor.yaml` 在现有 `v1.0` 后新增 `v1.1` 版本：

```yaml
  - version: "v1.1"
    change_type: "minor"
    date: "2026-07-03"
    owner: "docflow"
    reason: "注入四项任务粒度规则，提升 LLM 分解输出稳定性"
    changelog: "新增任务粒度规则章节（语义完整性、工具边界、可验证性、失败代价）；示例更新为 3 个覆盖粒度场景的示例"
    compatibility: "backward_compatible"
    risk_level: "low"
    eval_report: ""
    template: |
      （完整模板与 §3.1.2 目标 prompt 一致，实施时从 Python 源码同步到此处）
```

> **注意**：`template` 字段值必须与 Python 代码中 `DECOMPOSE_PROMPT` 保持同步。YAML 中的 `|` 块标量支持多行字符串，直接复制 prompt 文本即可。

---

### 3.2 R-TG04：粒度回归测试

#### 3.2.1 新文件

`tests/test_task_granularity.py`

#### 3.2.2 测试用例

| 编号 | 用例 | 类型 | 覆盖需求 |
|---|---|---|---|
| TG-S01 | 跨工具边界请求（"分析架构+检查格式"）→ ≥2 子任务 | 单元测试 (mock LLM) | R-TG01 |
| TG-S02 | 简单请求（"总结文档"）→ 1 子任务 | 单元测试 (mock LLM) | R-TG01 |

> **注意**：TG-S03 / TG-S04（`acceptance_criteria` 兼容性）在 Phase 2 添加；TG-S05（Router 高风险动词）在 Phase 3 添加。

#### 3.2.3 TG-S01 / TG-S02 的 mock 策略

由于粒度规则编码在 prompt 中，单测不依赖真实 LLM。使用 mock LLM client 返回预设 JSON，验证 `TaskPlan.from_dict()` 正确解析。**粒度规则的实际效果通过 prompt 审查 + 集成测试保证，不在单测中验证 LLM 行为。**

TG-S01 和 TG-S02 的 mock 返回数据改为粒度增强后的示例 JSON（含更具体的 instruction），验证解析正确性。

> **测试策略说明**：粒度规则是 prompt 内容，无法在 mock LLM 的单测中验证"LLM 是否遵守了规则"。单测验证的是 prompt 变更后 JSON schema 兼容性不破、`from_dict()` 仍能正确解析。粒度效果的验证通过 code review 审查 prompt 内容和后续集成测试完成。

---

## 4. Phase 2（P1）：SubTask.acceptance_criteria

### 4.1 R-TG02：数据结构扩展

#### 4.1.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/supervisor_agent.py` | **修改** | `SubTask` dataclass 新增 `acceptance_criteria` 字段 |
| `tests/test_task_granularity.py` | **修改** | 新增 TG-S03、TG-S04 |

#### 4.1.2 代码改动

```python
# agents/supervisor_agent.py — SubTask 数据结构

@dataclass
class SubTask:
    """单个子任务的描述。"""
    id: int
    agent: str             # Agent 类型名称: "general" | "technical" | "review"
    instruction: str       # 该子任务的具体指令
    mode: str = "react"    # "react" | "direct"
    depends_on: List[int] = field(default_factory=list)
    on_failure: str = "skip"  # "skip" | "retry" | "abort"
    acceptance_criteria: Optional[str] = None  # 新增：可验证的完成标准
```

```python
# TaskPlan.from_dict() 兼容处理
@classmethod
def from_dict(cls, data: dict) -> "TaskPlan":
    tasks_data = data.get("tasks", [])
    tasks = [
        SubTask(
            id=t.get("id", i + 1),
            agent=t.get("agent", "general"),
            instruction=t.get("instruction", ""),
            mode=t.get("mode", "react"),
            depends_on=t.get("depends_on", []),
            on_failure=t.get("on_failure", "skip"),
            acceptance_criteria=t.get("acceptance_criteria"),  # 新增，允许 None
        )
        for i, t in enumerate(tasks_data)
    ]
    # ... 其余不变
```

```python
# TaskPlan.to_prompt_text() 展示 acceptance_criteria
def to_prompt_text(self) -> str:
    lines = [f"策略: {self.strategy}"]
    for t in self.tasks:
        line = (
            f"  Task {t.id}: [{t.agent}] {t.instruction} "
            f"(mode={t.mode}, depends_on={t.depends_on}, on_failure={t.on_failure}"
        )
        if t.acceptance_criteria:
            line += f", criteria={t.acceptance_criteria}"
        line += ")"
        lines.append(line)
    return "\n".join(lines)
```

#### 4.1.3 decompose prompt 更新

在"返回 JSON"的 task 对象 schema 中增加 `acceptance_criteria` 字段说明：

```json
{"id": 1, "agent": "technical", "instruction": "...", "mode": "react",
 "depends_on": [], "on_failure": "skip",
 "acceptance_criteria": "列出至少3个关键技术组件及其交互关系，每个附原文引用"}
```

prompt 中补充：
```text
acceptance_criteria 取值：可选字段，描述"怎样算完成这个子任务"。
如果不填，执行者按 instruction 自行判断完成标准。
```

---

## 5. Phase 3（P2）：Router 高风险动词检测

### 5.1 R-TG03：WRITE_RISK_KEYWORDS

#### 5.1.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/execution_router.py` | **修改** | 新增 `WRITE_RISK_KEYWORDS` 常量 + `_rule_based_assess()` 逻辑 |
| `tests/test_task_granularity.py` | **修改** | 新增 TG-S05（Router 高风险动词路由测试） |

#### 5.1.2 代码改动

```python
# agents/execution_router.py

WRITE_RISK_KEYWORDS = {
    "生成文档", "导出", "发送", "提交", "审批", "发布",
    "写入", "保存", "修改文档", "删除",
}

# 修改 _rule_based_assess()：将原有的 COMPLEX_KEYWORDS 单独检测
# 替换为以下"风险优先 + 复杂关键词"组合逻辑（注意移除旧的 COMPLEX_KEYWORDS 检查）：

def _rule_based_assess(self, message: str) -> Optional[RouteDecision]:
    msg = message.strip().lower()
    original = message.strip()

    # ... 现有逻辑：超短消息、GREETING（不变）...

    # 新增：高风险动词检测 + 复杂关键词（替代原 COMPLEX_KEYWORDS 单独检测）
    # 风险检测必须在复杂关键词之前，否则 risk+complex 组合不可达
    has_risk = any(kw in msg for kw in WRITE_RISK_KEYWORDS)
    has_complex = any(kw in msg for kw in COMPLEX_KEYWORDS)

    if has_risk and has_complex:
        return RouteDecision(
            strategy=Strategy.PLAN_AND_SOLVE,
            source="rule:risk+complex",
            reason="高风险动词+复杂请求，强制 Plan-and-Solve",
        )
    if has_risk:
        return RouteDecision(
            strategy=Strategy.BOUNDED_REACT,
            source="rule:risk",
            reason="命中高风险动词，至少走 ReAct",
        )

    # 命中复杂关键词 → Plan-and-Solve
    if has_complex:
        return RouteDecision(
            strategy=Strategy.PLAN_AND_SOLVE,
            source="rule:complex",
            reason="命中复杂关键词",
        )

    # 无法判定 → 进入 Level 2
    return None
```

> **设计决策**：
> 1. 原 `_rule_based_assess()` 中 `COMPLEX_KEYWORDS` 的独立 `if any(...)` 检查被替换为上述组合逻辑。新逻辑中 `has_risk` 和 `has_complex` 一起计算，按 `risk+complex → risk only → complex only → None` 的优先级判断，保证 `has_risk and has_complex` 组合可达且获得独立的 `source` 标记。
> 2. 高风险动词单独命中（无复杂关键词）→ `BOUNDED_REACT`，不直接走 `PLAN_AND_SOLVE`。因为"导出文档"可能是简单操作，没必要触发完整 Supervisor 分解。只有高风险 + 复杂叠加时才强制 PLAN_AND_SOLVE。

---

## 6. 非目标（本方案不涉及）

- 不引入硬编码的任务模板
- 不增加 per-task 自动质量评分
- 不改变 DAGExecutor 执行逻辑
- 不改变 Agent type 工具过滤
- 不实现 acceptance_criteria 自动校验

---

## 7. 文件改动汇总

| 文件 | Phase | 操作 | 说明 |
|---|---|---|---|
| `agents/supervisor_agent.py` | P0 | 修改 | `DECOMPOSE_PROMPT` 增加粒度规则 + 示例更新 |
| `config/prompts/supervisor.yaml` | P0 | 修改 | PromptRegistry 同步更新，新增 v1.1 版本 |
| `tests/test_task_granularity.py` | P0 | **新增** | TG-S01、TG-S02（2 条） |
| `agents/supervisor_agent.py` | P1 | 修改 | `SubTask` 新增 `acceptance_criteria`；`from_dict()`/`to_prompt_text()` 兼容 |
| `tests/test_task_granularity.py` | P1 | 修改 | 新增 TG-S03、TG-S04（`acceptance_criteria` 兼容性测试） |
| `agents/execution_router.py` | P2 | 修改 | 新增 `WRITE_RISK_KEYWORDS` + 路由升级逻辑 |
| `tests/test_task_granularity.py` | P2 | 修改 | 新增 TG-S05（Router 高风险动词路由测试） |
