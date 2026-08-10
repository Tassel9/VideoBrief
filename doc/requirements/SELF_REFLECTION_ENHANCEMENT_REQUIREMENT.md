# DocFlow Agent 自我反思增强 — 需求规格

日期：2026-07-03（2026-07-03 更新：全部代码已实施，1203 条测试 PASS）

> 文档定位：DocFlow Agent 自我反思（Self-Reflection）机制的增强需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前 Critic-Reviewer 闭环与理想自我反思机制的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/SELF_REFLECTION_ENHANCEMENT_PLAN.md`。
> 前置分析：2026-07-03 对话中已完成对现有 Critic-Reviewer 机制的全面审查，结论记录于 §1。
> **实施进度**：全部 5 个需求已完成代码实施，1203 条测试 PASS。详见 `doc/plans/SELF_REFLECTION_ENHANCEMENT_PLAN.md`。

---

## 1. 需求背景

### 1.1 现有自我反思机制回顾

DocFlow 已实现一套 **Critic-Reviewer 审查-修订闭环**（R-MA01），核心架构为：

```
生成器（Agent._execute）→ 评估器（CriticAgent.review）→ 修正器（_review_and_revise 循环）
```

| 组件 | 实现 | 文件 |
|------|------|------|
| 🟢 生成器 | Agent ReAct 循环 + Function Calling | `agents/base.py`, `agents/orchestrator.py:_execute` |
| 🔵 评估器 | CriticAgent 五维度审查（Grounding/Accuracy/Completeness/Format/Safety） | `agents/critic_agent.py` |
| 🟠 修正器 | 审查反馈注入 → 重新生成（最多 2 轮） | `agents/orchestrator.py:_review_and_revise` |
| 🛡️ 熔断 | 跨请求连续 3 次不通过 → 自动禁用 Critic | `agents/orchestrator.py:disable_critic` |

### 1.2 对照理想自我反思模型的差距

对照"评估标准明确 + 规则校验优先 + 修正轮次受控"的有效反思三条件，逐项分析：

| 理想条件 | DocFlow 现状 | 差距评估 |
|----------|-------------|----------|
| 评估标准明确 | ✅ 五维度结构化评估，返回 JSON | 维度可扩展性不足——缺少逻辑一致性、矛盾检测等维度 |
| 规则校验优先 | ✅ Guardrails 做路径穿越/注入规则检查 | 缺少 Schema 校验、字段约束校验、测试用例驱动的确定性评估 |
| 修正轮次受控 | ✅ CRITIC_MAX_REVISIONS=2 | 修正策略单一——只有"带反馈重新生成"，无回退、无对比择优 |
| 评估-修正分层 | 🟡 Critic 覆盖单 Agent 回答 | DAG Supervisor 不对子任务结果做事后质量评估 |
| 回退机制 | ❌ 无 | 修正后如果变得更差，无法回退到修正前的版本 |
| 测试用例驱动 | ❌ 无 | 评估完全依赖 LLM 语义判断，没有确定性测试用例验证 |

### 1.3 核心问题示意

```text
当前反思链路（已实现 ✅）：
  Agent 生成 → Critic 审查 → [不通过] → 带反馈重新生成 → 再次审查 → 返回

缺失能力（需补齐 ❌）：
  1. 逻辑一致性 —— Critic 不检查"结论与前提是否自洽""多步推理是否有跳跃"
  2. 确定性评估 —— 没有 Schema/正则/测试用例做确定性校验，全靠 LLM 主观判断
  3. 回退与择优 —— 修正后若质量反而下降，无法回退到前一版本
  4. Supervisor 反思 —— DAG 子任务完成后，Supervisor 不做质量验收
  5. 评估标准可配置 —— 五维度硬编码，不同场景（代码审查 vs 文档问答）无法定制
```

### 1.4 设计原则

| 原则 | 说明 |
|------|------|
| 增量增强 | 在现有 CriticAgent 基础上扩展，不重写 |
| 确定性优先 | Schema/正则/测试用例检查先于 LLM 语义判断（规则校验优先） |
| 不增延迟 | 新增检查项异步并行执行，不串行增加端到端延迟 |
| 可观测 | 反思全链路结构化日志 + trace，便于事后分析和 prompt 调优 |
| 向后兼容 | 默认行为不变；新能力通过配置开关启用 |

---

## 2. 需求列表

### R-SR01：逻辑一致性评估维度

**优先级**：P1（重要）

**描述**：在 CriticAgent 现有五维度基础上，新增"逻辑一致性（Logical Consistency）"审查维度。检查回答中的推理链条是否存在矛盾、跳跃或循环论证。

**当前痛点**：
- 现有五维度侧重"是否和证据一致"（Grounding），不检查"推理本身是否自洽"
- 多步推理场景（如"先分析 A，再分析 B，再对比"），模型可能在第三步推翻第一步的结论而不自知
- Critic 只拿到最终回答，看不到中间推理过程

**审查子维度**：
1. **自洽性** — 回答前半段与后半段的结论是否一致；是否有"先说 X 正确，后说 X 不正确"的矛盾
2. **推理完整性** — 从前提推至结论的每一步是否都有交代；是否存在"跳跃"（缺少中间步骤）
3. **因果方向** — 因果关系方向是否正确；是否出现倒因为果或虚假因果

**评估方式**：
- LLM 语义判断（主路径）：逻辑一致性作为第 6 维度嵌入 Critic 单次 LLM 调用中，与现有五维度一起完成，不增加额外串行延迟
- 矛盾关键词扫描（辅助路径）：正则检测"但是""然而""另一方面"等转折词前后的断言，结果注入 LLM prompt 辅助判断（不是独立跳过条件）

**验收标准**：
- [ ] CriticAgent 审查维度从 5 个扩展为 6 个（新增 `logical_consistency`）
- [ ] `logical_consistency` 维度输出包含 `{contradictions: [...], gaps: [...], causality_issues: [...]}` 结构化字段
- [ ] 矛盾关键词扫描作为前置辅助信号（<50ms），结果注入 review_prompt 引导 LLM 关注可疑段落
- [ ] 逻辑一致性问题 severity 为 `medium`（不直接判不通过，因为 LLM 对逻辑一致性的判断本身有噪声）
- [ ] 与现有五维度合并为一次 LLM 调用，不增加串行延迟

---

### R-SR02：确定性规则评估层（Rule-Based Evaluation Layer）

**优先级**：P0（必须）

**描述**：在 CriticAgent 的 LLM 语义评估之前，插入一层**确定性规则检查**。规则检查通过后，再进入 LLM 语义评估。实现"规则校验优先"的原则。

**当前痛点**：
- 格式检查完全依赖 LLM（如"代码块是否正确闭合"），而这是正则就能做的事
- 没有 Schema 校验——回答中提到"第 5.3 节"但文档只有 5.1 和 5.2 节时，LLM 可能漏检
- 字段级约束（如金额不能为负）依赖 LLM 判断不可靠

**规则类型**：

| 规则类型 | 检查内容 | 实现方式 | 示例 |
|---------|---------|---------|------|
| 格式规则 | Markdown 语法正确性、代码块闭合、表格对齐 | 正则 + Markdown parser | 检测未闭合的 \`\`\` 代码块 |
| Schema 规则 | 输出是否包含必需字段、字段类型是否正确 | JSON Schema / Pydantic | 结构化输出缺少 `summary` 字段 |
| 引用规则 | 引用的章节号/页码是否在文档范围内 | 字符串匹配 + 章节索引 | 引用了不存在的"第 8.3 节" |
| 业务规则 | 领域约束（金额非负、日期范围有效等） | 自定义 validator 函数 | 合同金额 ≤ 0 触发告警 |
| 证据规则 | 回答中的关键实体/数字是否出现在证据片段中 | 字符串包含 + 模糊匹配 | 回答中的日期"2024-03-15"不在证据中 |

**架构设计**：
```
CriticAgent.review()
  ├── Phase 1: 确定性规则检查（<200ms）
  │   ├── 格式规则 → format_issues[]
  │   ├── Schema 规则 → schema_issues[]
  │   ├── 引用规则 → reference_issues[]
  │   ├── 业务规则 → business_issues[]
  │   └── 证据规则 → evidence_issues[]
  │
  ├── Phase 2: LLM 语义评估（~1-3s）
  │   ├── Grounding（证据锚定）
  │   ├── Accuracy（准确性）
  │   ├── Completeness（完整性）
  │   ├── Safety（安全性）
  │   └── Logical Consistency（逻辑一致性）— R-SR01
  │
  └── Merge → CriticResult
```

**验收标准**：
- [ ] 新增 `RuleEvaluator` 类，独立于 CriticAgent
- [ ] 支持通过配置文件注册自定义规则（`config/critic_rules.yaml`）
- [ ] 规则检查与 LLM 评估结果合并，规则发现的问题 severity 为 `high` 时直接判不通过
- [ ] 规则检查总耗时 < 200ms（P95）
- [ ] 内置规则覆盖：Markdown 格式、JSON Schema、章节引用、金额非负、证据实体交叉验证
- [ ] 规则命中时返回明确的 error_code 和修复建议（不是模糊描述）

---

### R-SR03：回退与择优修正策略

**优先级**：P1（重要）

**描述**：修正器不再只是"带反馈重新生成"，而是支持**多版本对比择优**和**回退保护**。当修正后质量下降时，自动回退到修正前的版本。

**当前痛点**：
- `_review_and_revise()` 只做简单的"审查 → 重新生成"循环
- 没有对比修正前后的质量——修正可能引入新问题
- 无法回退——修正 2 次后即使第 1 次更好，也只能返回第 2 次的结果

**修正策略升级**：

```text
当前（v1）：
  生成 v1 → 审查 → [不通过] → 带反馈生成 v2 → 审查 → 返回 v2

目标（v2）：
  生成 v1 → 审查 v1（记录 score_v1）
       → [不通过] → 带反馈生成 v2 → 审查 v2（记录 score_v2）
       → [仍不通过] → 带反馈生成 v3 → 审查 v3（记录 score_v3）
       → 从所有版本中选最优（best_of）
           ├── 最优是 v2/v3 → 返回最优版本
           ├── 最优是 v1 → 回退到 v1（标记 revision_regressed）
           └── 所有版本差距不显著 → 返回最新版本（优先信任修正）
```

**质量评分（Quality Score）**：
- 每个审查维度的 severity 映射为扣分：high=-3, medium=-1, low=-0.5
- `score = 10 - Σ(扣分) - (1 - confidence) * 2`
- 评分差 > 1.0 视为显著差异

**验收标准**：
- [ ] `_review_and_revise()` 保存每次生成版本的审查结果和评分
- [ ] 修正后重新审查，比较所有版本的质量评分
- [ ] 最优版本不是最新版本时 → 自动回退到最优版本，在 response 中标记 `revision_regressed: true`
- [ ] 回退事件记录 WARNING 日志 + 指标
- [ ] 新增 `CRITIC_REVISION_STRATEGY` 环境变量：`"best_of"`（从所有版本择优）/ `"latest"`（总是用最新版本，默认值，兼容旧行为）

---

### R-SR04：Supervisor 子任务结果反思

**优先级**：P2（可选）

**描述**：SupervisorAgent 在 **每个关键子任务完成后立即** 对输出做事后质量评估（而非等 DAG 全部执行完再统一检查）。如果关键子任务质量不达标，触发局部重做，在错误传播到下游之前拦截。

**当前痛点**：
- Supervisor 负责调度（"谁做什么"），但不对结果质量负责
- DAGExecutor 只检查任务是否执行成功（HTTP 200 / 无异常），不检查输出质量
- 子任务 B 依赖子任务 A 的输出，如果 A 质量差，B 基于错误输入继续执行，错误会传播放大

**反思触发条件**：
- 关键任务（`on_failure="abort"` 的任务）执行完成后，自动触发 Critic 审查
- 审查不通过 → 重做该任务（带审查反馈），最多 1 次
- 重做后仍不通过 → 按 `on_failure` 策略处理（abort/skip）

**验收标准**：
- [ ] `DAGExecutor` 新增 `quality_gate` 配置（默认关闭）
- [ ] 开启 quality_gate 时，`on_failure="abort"` 的子任务完成后自动触发 Critic 审查
- [ ] 审查不通过时自动重做（最多 1 次），重做仍不通过按 on_failure 处理
- [ ] 质量审查结果写入 `TaskResult.quality` 字段
- [ ] DAG 总耗时增加 < 30%（因为只有 abort 级任务触发审查）

---

### R-SR05：评估标准可配置化

**优先级**：P2（可选）

**描述**：CriticAgent 的审查维度和评估标准从硬编码改为配置文件驱动。不同场景（文档问答、代码审查、合规检查、内容生成）可使用不同的评估标准组合。

**当前痛点**：
- 五维度硬编码在 `CriticAgent.SYSTEM_PROMPT` 中
- 文档问答需要 heavy Grounding 检查，但内容生成（如"写一份会议纪要模板"）不需要
- 不同行业（法律、医疗、工程）对 completeness 和 safety 的要求不同

**配置示例**（`config/critic_profiles.yaml`）：
```yaml
profiles:
  doc_qa:        # 文档问答（默认）
    dimensions: [grounding, accuracy, completeness, safety, logical_consistency]
    grounding:
      strict_mode: true       # 引用超出证据直接 fail
    logical_consistency:
      enabled: true
    
  code_review:   # 代码审查
    dimensions: [accuracy, safety, logical_consistency]
    grounding:
      enabled: false           # 代码审查不需要文档证据
    safety:
      check_injection: true
    
  content_gen:   # 内容生成
    dimensions: [format, safety, completeness]
    grounding:
      enabled: false           # 创意内容不锚定证据
```

**验收标准**：
- [ ] `CriticAgent` 构造函数接受 `profile: str = "doc_qa"` 参数
- [ ] 配置文件 `config/critic_profiles.yaml` 定义多个审查方案
- [ ] 不同 Agent 类型（TechnicalAgent / ReviewAgent / GeneralAgent）可使用不同 profile
- [ ] 配置文件热加载（修改后下一个请求生效，无需重启）
- [ ] 向后兼容：未配置时使用默认五维度（与当前行为相同）

---

## 3. 需求优先级汇总

| 编号 | 需求 | 优先级 | 预计工作量 | 影响范围 |
|------|------|--------|-----------|---------|
| R-SR01 | 逻辑一致性评估维度 | P1 | 中（~150 行） | CriticAgent + prompt |
| R-SR02 | 确定性规则评估层 | P0 | 大（~300 行） | 新增 RuleEvaluator + 配置 |
| R-SR03 | 回退与择优修正策略 | P1 | 中（~120 行） | Orchestrator._review_and_revise |
| R-SR04 | Supervisor 子任务反思 | P2 | 中（~100 行） | DAGExecutor |
| R-SR05 | 评估标准可配置化 | P2 | 中（~150 行） | CriticAgent + 配置系统 |

---

## 4. 非功能需求

### 4.1 性能

| 指标 | 目标 |
|------|------|
| 规则检查耗时 | < 200ms（P95） |
| LLM 语义评估耗时 | < 3s（P95，与当前持平） |
| 端到端反思额外延迟 | < 500ms（相比无反思模式） |
| 回退对比耗时 | < 100ms（纯内存计算） |

### 4.2 可观测性

- 每次反思的完整 trace（规则命中、LLM 各维度评分、修正次数、回退事件）
- Prometheus 指标：`critic_rule_hits_total{rule=*}`, `critic_revision_regressions_total`
- 结构化日志：每次反思的 `CriticTrace` JSON 写入 `logs/critic/`

### 4.3 兼容性

- 所有新功能通过环境变量或配置开关控制，默认关闭（R-SR02 除外——确定性规则默认开启）
- 现有 `CriticAgent.review()` 接口不变，新参数通过 kwargs 扩展
- 现有测试全部通过

---

## 5. 验收测试场景

### 场景 1：逻辑矛盾检测（R-SR01）

**输入**：用户问"这份合同是否对双方公平？"
**Agent 回答**："第 3 条对甲方有利，第 5 条对乙方有利，因此合同对双方公平。但第 3 条赋予甲方单方面终止权，这对乙方明显不利。"
**期望**：Critic 检测到第 1 句"公平"与最后一句"明显不利"矛盾，标记 `logical_consistency.contradictions`

### 场景 2：确定性规则捕获格式错误（R-SR02）

**输入**：Agent 回答中包含未闭合的代码块 \`\`\`python 但没有结尾 \`\`\`
**期望**：RuleEvaluator 的格式规则在 Phase 1 命中，返回 `{rule_id: "markdown_unclosed_fence", dimension: "format", severity: "low", fix_suggestion: "在代码块末尾添加 ``` 闭合标记"}`

### 场景 3：修正后退化回退（R-SR03）

**输入**：v1 有 1 个 medium 问题（score=9），修正后 v2 有 2 个 medium + 1 个 high（score=5.5）
**期望**：自动回退到 v1，response 中标记 `revision_regressed: true`，日志记录回退事件

### 场景 4：Supervisor 拦截低质量子任务（R-SR04）

**输入**：DAG 中关键子任务"分析文档架构"完成后，Critic 审查发现 Grounding 不通过
**期望**：自动重做该子任务（带反馈），重做后通过则继续下游任务；重做仍不通过则 abort 整条 DAG

### 场景 5：评估方案按场景切换（R-SR05）

**输入**：用户发起代码审查请求，Orchestrator 选择 `code_review` profile
**期望**：CriticAgent 仅使用 `[accuracy, safety, logical_consistency]` 三个维度，不检查 Grounding；safety 维度额外检查代码注入和密钥泄露
