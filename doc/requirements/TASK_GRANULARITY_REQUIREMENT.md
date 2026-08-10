# DocFlow 任务粒度规范化 — 需求规格

版本：v1.0
日期：2026-07-03
状态：✅ 已完成
关联计划：`doc/plans/TASK_GRANULARITY_PLAN.md`
关联分析：`doc/analysis/TASK_GRANULARITY_ANALYSIS.md`
关联文档：
- `doc/requirements/MULTI_AGENT_COLLABORATION_REQUIREMENT.md`（R-MA02 SupervisorAgent）
- `doc/plans/MULTI_AGENT_COLLABORATION_PLAN.md`（Supervisor + DAG 设计）
- `doc/requirements/TOOL_USE_AND_PLANNING_REQUIREMENT.md`（R-TP04 动态重规划）

> 文档定位：将"复杂任务拆分四标准"（语义完整性、工具与能力边界、可验证性、失败代价）显式编码到 DocFlow 的任务分解机制中，使 SupervisorAgent 的 decompose 输出从"LLM 自由裁决"提升为"有粒度约束的规划"。
> 何时阅读：需要理解"为什么 Supervisor 拆分结果不够稳定"和"粒度规则怎么定义"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `TASK_GRANULARITY_PLAN.md`。

---

## 1. 需求背景

### 1.1 问题陈述

当前 `SupervisorAgent.decompose()` 的任务分解完全依赖 LLM 对"任务规划"的通用理解。`DECOMPOSE_PROMPT` 只告诉 LLM"有哪些 Agent 可用"和"输出什么格式"，**没有任何粒度约束**。

这导致两个方向的问题：

| 问题方向 | 表现 | 根因 |
|---|---|---|
| **过粗** | LLM 输出 `"instruction": "全面分析文档架构并检查格式错误并评估风险"` —— 一个子任务承担了三个不同工具域的工作 | prompt 未要求"跨工具边界应拆分" |
| **过细** | LLM 可能输出 `"instruction": "打开文档A"` —— 一个子任务是 Agent 内部 ReAct 循环的一步，不应暴露为 Supervisor 层任务 | prompt 未定义 Supervisor 与 ReAct 的边界 |
| **不可验证** | 子任务完成后无法判断是否达标，只能依赖 Agent 是否抛异常 | `SubTask` 无 `acceptance_criteria` 字段 |
| **高风险操作未分层** | 涉及写操作或外部 API 调用的任务没有"校验→提交"两阶段保护 | prompt 未引导按失败代价分层 |

### 1.2 业界对照

| 粒度原则 | 来源 | DocFlow 当前 |
|---|---|---|
| **语义完整性**：子任务对应完整工作单元，不是半截动作 | 复杂任务拆分基本原理 | ❌ 未编码 |
| **工具与能力边界**：跨工具/数据源/权限域应拆分 | 同上 | ⚠️ Agent type 过滤已具备，但 decompose 不感知 |
| **可验证性**：子任务完成应可判断是否达标 | 同上 | ❌ 未编码 |
| **失败代价**：高成本操作拆成"准备→生成→校验→提交" | 同上 | ⚠️ `on_failure` 已具备执行层保护，规划层未分层 |

### 1.3 与现有机制的关系

```
ExecutionRouter.route()
  ├─ 简单 (score<0.3)  → DIRECT_TOOL（不拆分）
  ├─ 中等 (0.3~0.7)   → BOUNDED_REACT（不拆分）
  └─ 复杂 (score≥0.7) → PLAN_AND_SOLVE
                           └─ SupervisorAgent.decompose()  ← 本需求的作用点
                                └─ DAGExecutor.execute()
```

本需求不改 ExecutionRouter、不改 DAGExecutor 执行逻辑、不改 Agent type 工具过滤。**只改 Supervisor 的分解 prompt 和 TaskPlan 数据结构**，让 decompose 输出的子任务粒度更合理。

---

## 2. 需求列表

### R-TG01：Supervisor decompose prompt 粒度规则注入

优先级：P0

描述：在 `DECOMPOSE_PROMPT` 中显式加入四项粒度规则，让 LLM 在分解时有明确的粒度判断依据。

验收标准：

- [x] prompt 中新增"## 任务粒度规则"章节，包含语义完整性、工具边界、可验证性、失败代价四条规则
- [x] 每条规则附带 1 个正例（正确粒度）和 1 个反例（过粗/过细）
- [x] 规则不改变现有输出 JSON schema，仅影响 `instruction` 的内容质量和子任务数量
- [x] 现有 Supervisor 单测（`tests/test_supervisor_agent.py`）全部通过，不做 breaking change
- [x] 新增粒度专项单测：验证 prompt 变更后 JSON schema 兼容性不破、新字段正确解析（粒度规则效果通过 prompt 审查 + 集成测试保证，不在 mock 单测中验证 LLM 行为）

### R-TG02：SubTask 增加 acceptance_criteria 字段

优先级：P1

描述：`SubTask` 数据结构增加可选的 `acceptance_criteria` 字段。LLM 在分解时可为每个子任务声明"怎样算完成"。该字段当前阶段仅用于 trace 和人工审查，不触发自动校验（自动校验留给 Critic 和未来工作）。

验收标准：

- [x] `SubTask` 新增 `acceptance_criteria: Optional[str] = None` 字段
- [x] `TaskPlan.from_dict()` 兼容有/无该字段的 JSON
- [x] `TaskPlan.to_prompt_text()` 在 trace 中展示 acceptance_criteria
- [x] decompose prompt 引导 LLM 为每个子任务填写可验证的完成标准
- [x] 现有 DAG 执行逻辑不受影响（不读取该字段做自动校验）

### R-TG03：复杂度评估考虑"失败代价"维度

优先级：P2

描述：`ExecutionRouter._rule_based_assess()` 在检测到请求中包含"写操作/外部调用/审批/提交"等高风险动词时，自动将复杂度分数提高一档（或直接路由到 PLAN_AND_SOLVE），确保高风险操作进入 Supervisor 分解流程。

验收标准：

- [x] 新增 `WRITE_RISK_KEYWORDS` 常量（"生成文档"、"导出"、"发送"、"提交"、"审批"、"发布"等），与 `COMPLEX_KEYWORDS` 独立判断
- [x] 命中 `WRITE_RISK_KEYWORDS` 时，路由策略至少为 `BOUNDED_REACT`（不直接走 `DIRECT_TOOL`）
- [x] 若同时命中 `COMPLEX_KEYWORDS` 和 `WRITE_RISK_KEYWORDS`，策略为 `PLAN_AND_SOLVE`（来源标记为 `rule:risk+complex`）
- [x] trace 中记录"因高风险动词触发路由升级"

### R-TG04：粒度回归测试

优先级：P0

描述：新增粒度专项测试，确保后续改动不会破坏粒度约束。

验收标准：

- [x] 新增 `tests/test_task_granularity.py`，包含：
  - [x] TG-S01：粒度增强后的含依赖的 JSON 能正确解析为 TaskPlan（≥2 子任务，depends_on 正确）
  - [x] TG-S02：粒度增强后的单任务 JSON 能正确解析（1 子任务，instruction 含判断标准）
  - [x] TG-S03：`TaskPlan.from_dict()` 兼容含 `acceptance_criteria` 的 JSON
  - [x] TG-S04：`TaskPlan.from_dict()` 兼容不含 `acceptance_criteria` 的 JSON（向后兼容）
  - [x] TG-S05：含 "生成文档并发送邮件" 的请求，Router 不应走 `DIRECT_TOOL`

---

## 3. 非目标

- 不引入硬编码的任务模板（保持 LLM 分解的灵活性）
- 不增加 per-task 的自动质量评分（那是 Critic 的职责）
- 不改变 DAGExecutor 的执行逻辑
- 不改变 Agent type 与工具的映射关系
- 不在本阶段实现 acceptance_criteria 的自动校验

---

## 4. 完成定义

本需求完成时必须同时满足：

- **Supervisor 路径**：decompose prompt 包含四项粒度规则 + 正反例，LLM 分解结果粒度合理
- **数据兼容**：`SubTask` 支持 `acceptance_criteria` 字段，向后兼容旧格式
- **路由路径**：高风险动词触发路由升级，不走 `DIRECT_TOOL`
- **测试路径**：粒度专项测试覆盖跨边界拆分、简单不拆分、向后兼容、路由升级四个场景
