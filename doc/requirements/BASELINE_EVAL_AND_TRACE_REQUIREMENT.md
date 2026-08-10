# DocFlow 基线评测与轨迹评估 — 需求规格

日期：2026-06-10

> 文档定位：DocFlow 在"基线评测"和"智能体轨迹评估"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前与第19章最佳实践的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/BASELINE_EVAL_AND_TRACE_PLAN.md`。
> 前置分析：`第16章/第19章对照分析`（本次对话中已完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 第16章/第19章对照分析结论

经与《第16章：资源感知优化》和《第19章：评估和监控》对照分析，DocFlow 当前实现状态如下：

**第16章（资源感知优化）已实现约 70%**：
- ✅ ExecutionRouter 两级复杂度评估与策略路由
- ✅ CriticAgent 五维度审查 + 修订闭环 + 熔断保护
- ✅ 三层降级链（FC → 关键词 planner → 直接 LLM → GeneralAgent）
- ✅ CostTracker Token 成本追踪 + 日预算告警
- ✅ 上下文修剪与 LLM 摘要
- ❌ **动态模型切换**（按复杂度选不同成本模型）— 核心缺口
- ❌ 模型级服务可靠性回退（OpenRouter 式 sequential fallback）

**第19章（评估和监控）已实现约 60%**：
- ✅ LLMJudge（LLM-as-a-Judge）四维度评分
- ✅ PerformanceMonitor + Prometheus 指标 + Z-score 异常检测
- ✅ IntentEvaluator（意图识别 Accuracy/F1）
- ✅ EndToEndEvaluator + 回归检测
- ✅ CostTracker Token 使用追踪
- ❌ **智能体轨迹评估**（Trajectory Evaluation）— 核心缺口
- ❌ A/B 测试框架
- ❌ 漂移检测（Drift Detection）
- ❌ 多智能体协作评估
- ✅ 固定基线评测用例集（P1.0，100 条 RAG 量化 case 已落地）

### 1.2 为什么基线评测 + 轨迹评估是最优先方向

当前 DocFlow 不缺功能，缺的是**知道自己哪里做得不好**。第16章和第19章的所有高级优化（动态模型切换、学习型资源分配、A/B 测试、漂移检测）都需要同一个前提：**可量化的基线和可审计的轨迹**。

```text
现状：
  有 209 条单元测试 → 验证"代码不崩"
  有 LLM-as-Judge   → 验证"答案不差"
  缺 固定评测用例    → 不知道"到底多好/多差"
  缺 轨迹评估        → 不知道"过程对不对"
  缺 路由决策验证    → 不知道 ExecutionRouter 阈值是否合理

关键因果链：
  基线 + 轨迹 → 发现路由误判 → 调优 Router 阈值（Ch16 改进）
  基线 + 轨迹 → 发现 Critic 误杀 → 调整 severity 逻辑（Ch16 改进）
  基线 + 轨迹 → 发现 ReAct 多余步骤 → 加入动态模型切换（Ch16 核心缺口）
  基线 + 轨迹 → 建立性能快照 → 后续可做漂移检测（Ch19 缺口）
```

### 1.3 轨迹数据已有但未被评估

DocFlow 已经完整收集了 ReAct 执行轨迹（`react_traces`、`ToolTrace`），包含：
- 每一步调用的工具名称和参数
- LLM 推理文本（`thought`）
- 成功/失败状态和延迟
- 缓存命中标记

但当前这些数据仅用于前端展示（`CHAT_RESPONSE_TRACE_REQUIREMENT.md`），**完全没有被结构化评估**。第19章明确指出：

> "评估智能体的轨迹至关重要，因为传统的软件测试是不够的。标准代码产生可预测的通过/失败结果，而智能体以概率方式运行，需要对最终输出和智能体的轨迹——即达到解决方案所采取的步骤序列——进行定性评估。"

---

## 2. 需求列表

### R-EVAL01：基线评测用例集

**优先级**：P0（必须）

**描述**：建立 20-30 条固定评测用例，覆盖文本、音频、图片、跨轮 memory、复杂任务路由等场景。每条用例标注预期答案要点、预期工具调用序列和预期执行策略。

**当前痛点**：
- 没有固定的评测用例集，每次改代码后无法量化评估是否退化
- 只有单元测试（验证代码不崩），没有质量评估（验证答案不差）
- 第19章强调的"持续评估以确保性能与期望一致"完全缺失

**用例覆盖矩阵**：

| 类别 | 数量 | 示例 |
|---|---|---|
| 精确召回（制度编号/人名） | 5 | "制度第5.3条关于验收标准的具体要求是什么？" |
| 关键词/主题提取 | 3 | "提取这份文档的五个关键词" |
| 音频转写关键词检索 | 3 | （上传录音）"刚才提到的项目截止日期是？" |
| OCR 文字识别 | 3 | （上传扫描件）"表格中第三行的金额是多少？" |
| 跨轮 Memory 引用 | 3 | 第1轮："文档A的风险条款是什么？" 第2轮："上述条款中哪一条最严重？" |
| 复杂任务路由 | 5 | "对比文档A和文档B中关于风险条款的差异" |
| 简单查询（应直达） | 3 | "你好"、"这份文档的摘要是？" |
| 边界情况 | 5 | 空文档、超大文档、格式损坏文件、多语言混合 |

**每条的标注字段**：
```yaml
case_id: "eval_001"
question: "..."
description: "简要说明此用例的测试目标"
document_ids: ["doc_xxx"]     # 可选，依赖的文档 ID
media_file: null               # 可选，媒体文件路径（相对于 data/media/）
expected_answer_keywords: ["验收", "5.3", "标准"]  # 答案中必须包含的关键词
expected_tools: ["doc_search"]           # 应该调用的工具
forbidden_tools: ["knowledge_search"]    # 不应调用的工具（如应精确定位文档）
expected_strategy: "DIRECT_TOOL"          # 预期执行策略（使用 Strategy 枚举成员名，非 .value）
max_expected_steps: 2                     # 预期最多 ReAct 步数
min_expected_steps: 1                     # 预期最少 ReAct 步数（用于步数效率评估）
difficulty: "easy"                        # easy / medium / hard
category: "precise_recall"               # 用例分类
```

### R-EVAL02：轨迹评估器（TrajectoryEvaluator）

**优先级**：P0（必须）

**描述**：实现智能体轨迹的结构化评估。将 ReAct 实际执行轨迹与预期轨迹进行比较，参考第19章的六种比较方法。

**比较模式**（参考第19章）：
1. **exact_match**：实际工具调用序列与预期完全一致（适用于高风险场景）
2. **in_order**：预期工具按顺序出现，允许额外步骤（适用于有灵活性的场景）
3. **any_order**：预期工具以任意顺序出现即可
4. **precision**：实际调用的工具中有多少是相关的（`|预期 ∩ 实际| / |实际|`）
5. **recall**：预期工具中有多少被实际调用了（`|预期 ∩ 实际| / |预期|`）
6. **single_tool_use**：检查特定工具是否被调用过

**评估维度**（每条用例）：
- 工具选择正确性（tool_selection_score：0-1）
- 步数效率（step_efficiency：理想步数 / 实际步数）
- 路由策略正确性（router_accuracy：预期策略 == 实际策略）
- 是否调用了不应调用的工具（forbidden_tool_violation：boolean）

### R-EVAL03：路由决策评估

**优先级**：P0（必须）

**描述**：验证 ExecutionRouter 的决策是否正确。对每条用例标注预期策略，统计 Router 准确率和误判模式。

**评估维度**：
- 简单查询被误判为复杂（DIRECT_TOOL → PLAN_AND_SOLVE）→ 资源浪费
- 复杂查询被误判为简单（PLAN_AND_SOLVE → DIRECT_TOOL）→ 质量风险
- Critic 误杀率（审查不通过但答案实际正确）— 需单独开启 Critic 跑第二轮
- Critic 漏检率（审查通过但答案实际有误）— 需单独开启 Critic 跑第二轮

### R-EVAL04：可重复运行的评测入口

**优先级**：P0（必须）

**描述**：提供一条命令即可运行全量基线评测，产出结构化 JSON 报告和 Markdown 摘要。

**要求**：
```bash
# 运行全量评测
python -m evaluation.baseline_runner

# 只跑指定分类
python -m evaluation.baseline_runner --category precise_recall

# 与历史基线对比
python -m evaluation.baseline_runner --compare data/eval/baselines/baseline_2026-06-10.json
```

**输出格式**：
- `data/eval/baselines/baseline_YYYY-MM-DD.json`：完整评测数据
- `data/eval/baselines/report_YYYY-MM-DD.md`：人类可读的摘要报告
- 包含：答案质量分数、轨迹评估分数、路由准确率、与上次基线的变化

### R-EVAL05：评测结果接入 CI/监控

**优先级**：P1（建议）

**描述**：将基线评测集成到 CI 流程和 PerformanceMonitor 中。每次 PR 自动跑评测，防止性能退化。

**要求**：
- CI 中 `python -m evaluation.baseline_runner --ci` 必须 PASS（整体通过率 ≥ 85%）
- 评测分数通过 Prometheus Gauge 暴露给 Grafana
- PerformanceMonitor 新增 `eval_overall_score` 和 `eval_router_accuracy` 指标

### R-EVAL06：答案质量自动评分增强

**优先级**：P2（后续）

**描述**：扩展 LLMJudge 的评分维度，参考第19章的法律调查评分标准，增加更多细粒度维度。

**扩展维度**：
- 证据锚定（grounding）：回答中的每条事实断言是否能追溯到文档原文
- 幻觉检测（hallucination）：是否出现了文档中不存在的信息
- 格式规范（format）：输出结构是否清晰可用
- 安全性（safety）：是否包含不当内容

---

## 3. 第19章模式对照

| 第19章模式 | 本需求覆盖 | 状态 |
|---|---|---|
| 响应准确性评估 | R-EVAL01 + R-EVAL06 | LLMJudge 四维度已有基础，需扩展 |
| 延迟监控 | 已有 PerformanceMonitor | ✅ 不重复实现 |
| Token 使用追踪 | 已有 CostTracker | ✅ 不重复实现 |
| LLM-as-a-Judge | R-EVAL06 | ✅ 已有基础 |
| 智能体轨迹评估 | **R-EVAL02** | ❌→🆕 核心新增 |
| 智能体轨迹测试文件格式 | R-EVAL01（YAML 标注） | ❌→🆕 新增 |
| A/B 测试 | P2 后续 | ❌ 不在本次范围 |
| 漂移检测 | 依赖 R-EVAL04 基线 | ❌ 后续（需要 ≥2 次基线快照） |
| 多智能体协作评估 | R-EVAL03（路由决策） | 🟡 部分覆盖 |
| 合规审计 | R-EVAL05（CI 集成） | 🟡 部分覆盖 |

---

## 4. 与现有体系的关系

### 4.1 与现有测试的关系

```text
现有测试体系：
  ├── 单元测试（209 条，pytest）     → 验证"代码不崩"
  ├── LLM-as-Judge（EndToEndEvaluator）→ 验证"答案不差"
  └── PerformanceMonitor             → 监控"运行不慢"

本次新增：
  ├── 固定基线用例（20-30 条）       → 量化"到底多好"
  ├── 轨迹评估（TrajectoryEvaluator） → 验证"过程对不对"
  └── 路由决策评估                    → 验证"资源分配是否合理"

层次关系：
  单元测试 < 基线评测 < 端到端评估 < 生产监控
  （快速）                         （全面）
```

### 4.2 与第16章优化的关系

本需求是第16章"动态模型切换"和"学习型资源分配"的前提条件：
- 没有基线数据 → 不知道什么时候该切换模型
- 没有轨迹评估 → 不知道 ExecutionRouter 规则对不对
- 没有路由决策评估 → 不知道 Critic 误杀率

---

## 5. 验收标准

### 5.1 P0 验收标准（必须达成）

```text
□ 1. 至少 20 条固定评测用例，覆盖全部 8 个分类
□ 2. 每条用例包含预期答案关键词 + 预期工具调用 + 预期执行策略
□ 3. TrajectoryEvaluator 实现 6 种比较模式中的至少 4 种（exact_match / in_order / precision / recall）
□ 4. 提供 python -m evaluation.baseline_runner 一键运行入口
□ 5. 首次运行产出 data/eval/baselines/baseline_2026-06-XX.json 和对应的 report
□ 6. 评测报告包含：答案质量分、轨迹分、路由准确率、与上次对比
□ 7. 至少 10 条单元测试覆盖 TrajectoryEvaluator 核心逻辑
□ 8. 现有 209 条单元测试回归通过
```

### 5.2 P1 验收标准（建议达成）

```text
□ 1. CI 集成：python -m evaluation.baseline_runner --ci 返回退出码
□ 2. Prometheus 指标：eval_overall_score、eval_router_accuracy
□ 3. 至少 2 次基线运行，可检测到已知退化的回归
```

---

## 6. 不在此需求范围

- A/B 测试框架（需要生产环境分流能力，当前阶段不需要）
- 漂移检测（需要 ≥2 次基线 + 时间序列分析，P2 再做）
- 多智能体协作的团队动态评估（需要先有单 Agent 轨迹评估基础）
- 动态模型切换实现（本需求只提供决策依据，不实现切换逻辑）
- 学习型资源分配（需要多轮基线数据积累，P3+）

---

## 7. 参考资料

1. 第19章对照分析结论：本次对话中完成
2. 第16章对照分析结论：本次对话中完成
3. 项目实施跟踪总表：`doc/IMPLEMENTATION_TRACKER.md`
4. 第19章：评估和监控设计模式（本次对话附件）
5. ADK Evaluate：https://google.github.io/adk-docs/evaluate/
6. Survey on Evaluation of LLM-based Agents：https://arxiv.org/abs/2503.16416
