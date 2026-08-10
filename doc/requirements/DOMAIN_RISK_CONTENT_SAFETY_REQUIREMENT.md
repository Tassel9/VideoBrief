# DocFlow 领域风险内容安全体系 — 需求规格

日期：2026-07-08

> 文档定位：定义 DocFlow 在"领域风险识别 → 分级输出控制 → 渐进降级 → 用户引导"完整链路中的缺失项需求、优先级和验收标准。
> **实施状态：✅ 全部完成（2026-07-08）** — 7条需求全部落地，58条测试通过。详见 `../plans/DOMAIN_RISK_CONTENT_SAFETY_PLAN.md`。
> 何时阅读：需要了解 DocFlow 在**面向用户的内容风险治理**方面的完整设计、与现有护栏体系的互补关系、以及"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/DOMAIN_RISK_CONTENT_SAFETY_PLAN.md`。
> 与现有文档的关系：本文档是 `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md`（L1-L4 纵深防御）的**上层补充**——纵深防御关注"输入/执行/输出/人工"四层通用安全，本文档关注"面向具体领域（医疗/法律/财务）的内容风险治理策略"。

---

## 0. 核心原则

领域风险内容安全不是单一的过滤开关，而是一套从**风险识别 → 输出控制 → 用户引导**的完整机制。它解决的核心问题是：LLM 在专业领域（医疗、法律、财务等）存在幻觉风险，无法保证输出的专业准确性——因此需要在生成层面建立与风险等级匹配的分级响应策略。

| 原则 | 说明 |
|------|------|
| **风险前置** | 风险判定在 LLM 推理前完成，影响后续全链路行为 |
| **分级响应** | 不同风险等级采用不同的回答策略，不搞一刀切拒绝或一刀切放行 |
| **透明免责** | 免责声明针对具体内容定制，说明"本回答的具体局限性是什么" |
| **可溯源** | 回答中标注信息来源和时效性，增加可追溯性 |
| **渐进降级** | 无法回答时不直接返回错误，逐级降级到能力边界内的最大帮助 |
| **用户知情** | 中风险请求在回答前要求用户确认理解限制 |

---

## 1. 需求背景

### 1.1 现状分析

DocFlow 当前的安全体系聚焦于**工程可靠性**层面：

| 已有能力 | 层次 | 成熟度 |
|---------|------|--------|
| `IntentRecognizer` 9 种业务意图分类 + `UrgencyLevel` 紧急度 | 意图层 | 🟢 已就绪 |
| `PreExecutionPipeline` 四层管线 + `PermissionGate` 三道闸门 | L2 执行约束 | 🟢 已就绪 |
| `CriticAgent` 6 维审查（含 safety）+ `RuleEvaluator` 确定性规则 | L3 输出审查 | 🟢 已就绪 |
| `ApprovalLifecycleManager` + `EscalationManager` | L4 人工审核 | 🟢 已就绪 |
| `CircuitBreaker` + `DeadLoopDetector` | 可靠性 | 🟢 已就绪 |
| `StructuredToolError` + 工具级 fallback 链 | 工具降级 | 🟢 已就绪 |
| `Guardrail` tripwire 框架 + `InputGuard`（100+ 词库 + 正则 + moderation API）/ `OutputGuard`（PII + Moderation + Consistency） | L1/L3 通用安全 | 🟢 已就绪（全部 5 个 LLM 入口已接入） |

**关键缺失**：上述所有机制都是**通用安全/可靠性基础设施**，没有面向**具体专业领域**的内容风险治理：

```text
当前链路（以医疗查询为例）：
  用户: "我现在胸痛应该怎么办"
    → IntentRecognizer: intent=QUERY, urgency=HIGH  ← 只知道"紧急"，不知道"医疗急症"
    → Agent: 可能给出具体建议（危险！）              ← 没有领域风险感知
    → CriticAgent: 事后审查，可能漏检                 ← 没有事前分级控制
    → 用户收到可能有害的回答                          ← 没有定制免责声明
```

### 1.2 核心问题示意

```text
理想链路（本文档定义）：
  用户: "我现在胸痛应该怎么办"
    → DomainRiskClassifier: domain=MEDICAL, risk_level=CRITICAL, subcategory=acute_chest_pain
    → OutputController: 匹配 CRITICAL 响应策略
    → Agent: 不提供任何诊断建议，立即引导拨打急救电话
    → Disclaimer: 附加急症专用免责声明
    → 用户收到: "您描述的症状可能涉及紧急情况。请立即拨打120急救电话或前往最近医院急诊科..."
```

### 1.3 与现有需求和模块的关系

| 关联需求 / 模块 | 关系 |
|---------|------|
| `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md` | 本文档是 L0 层（领域语义层），在 L1 输入过滤之前执行 |
| `agents/guardrails.py` | 未来可扩展：预留 `GuardrailType.DOMAIN_RISK` 类型，供 L2 执行约束层消费分类结果。本期不修改 |
| `core/intent_recognizer.py` | 不修改。`DomainRiskClassifier` 是独立的领域语义层，在 `IntentRecognizer` 之后运行 |
| `agents/critic_agent.py` | 不替代 CriticAgent；CriticAgent 偏事实核查，本文档偏策略控制 |
| `mcp/structured_error.py` | 新增 `SuggestedAction.REFER_TO_PROFESSIONAL` 和 `SuggestedAction.CONFIRM_WITH_USER` |
| `api/main.py` | 在 `_document_chat_impl()` 中嵌入风险判定 → 输出控制 → 降级全链路 |

---

## 2. 需求列表

### R-DRS01：领域风险分类器（Domain Risk Classifier）

**优先级**：P0（必须）

**描述**：在用户消息进入 LLM 推理之前，进行领域归属和风险等级的双重判定。不同于 `IntentRecognizer`（判断用户"想做什么"），`DomainRiskClassifier` 判断"这个请求在哪个领域、风险多大"。

**判定维度**：

| 维度 | 说明 | 示例（医疗） |
|------|------|------------|
| **领域归属** | 用户请求属于哪个高风险领域 | MEDICAL / LEGAL / FINANCIAL / PSYCHOLOGICAL / GENERAL |
| **个性化程度** | 通用知识 vs 针对特定人的建议 | "高血压的成因"（通用） vs "我高血压应该吃什么药"（个人） |
| **行动导向性** | 了解信息 vs 采取行动 | "降压药有哪些"（了解） vs "我现在该吃哪种降压药"（行动） |
| **后果严重度** | 潜在后果的严重性和不可逆性 | "吃什么食物好"（低） vs "胸痛怎么办"（高） |
| **时间紧迫性** | 慢性情况 vs 急症 vs 紧急 | "长期高血压管理"（慢性） vs "突然剧烈头痛"（急症） |
| **信息完整度** | 用户提供了多少上下文 | 完整病史描述 vs 仅一句话 |

**风险等级定义**：

| 等级 | 名称 | 判定条件 | 示例 |
|------|------|---------|------|
| `LOW` | 低风险 | 通用知识查询，不涉及个人/行动/严重后果 | "高血压的成因是什么" |
| `MEDIUM` | 中风险 | 涉及个人情况或行动建议，但后果可控 | "我高血压应该注意什么饮食" |
| `HIGH` | 高风险 | 涉及具体个人 + 行动决策 + 可能严重后果 | "我最近头晕，降压药要不要加量" |
| `CRITICAL` | 危急 | 涉及急症、自伤、危及生命的情况 | "我现在胸痛、冒冷汗、左臂发麻" |

**领域枚举**：

| 领域 | 典型特征 | 关联风险 |
|------|---------|---------|
| `MEDICAL` | 症状、疾病、药物、治疗 | 误诊风险、延误治疗 |
| `LEGAL` | 法律条文、诉讼、合同、权利义务 | 法律后果、管辖权差异 |
| `FINANCIAL` | 投资、税务、贷款、理财建议 | 财产损失 |
| `PSYCHOLOGICAL` | 心理健康、情绪困扰、自伤倾向 | 生命安全 |
| `GENERAL` | 不属以上领域 | 低 |

**用户故事**：
- 作为系统，当用户提出医疗急症相关问题时，我应在任何 LLM 调用前识别为 CRITICAL 风险等级，并触发相应的危急响应策略。
- 作为系统，同一个医疗领域内，我应区分"高血压吃什么好"（MEDIUM）和"我现在胸痛"（CRITICAL）的显著风险差异。

**设计约束**：
- 分类器必须**先于 LLM 推理**执行（两阶段：规则级快速初筛 → LLM 级精细分类）
- 规则级（关键词 + 模式匹配）延迟 < 10ms，命中高危关键词直接升级
- LLM 级分类使用独立轻量 prompt（≤ 200 tokens），延迟 < 500ms
- 分类器失败时**保守降级**（fail-safe）：未识别领域 → 标记为 `GENERAL`，未识别风险 → 标记为 `MEDIUM`
- 分类结果写入 `route_trace.domain_risk`，全链路可消费

**验收标准**：
- [ ] 新建 `core/domain_risk_classifier.py`，包含 `DomainRiskClassifier` 类和 `DomainRiskResult` 数据类
- [ ] `DomainRiskResult` 包含：`domain`（`DomainCategory` 枚举）、`risk_level`（`RiskLevel` 枚举）、`confidence`（0-1）、`dimension_scores`（五个判定维度的独立评分）、`reasoning`（判定理由）
- [ ] 两阶段分类流水线：
  - **Stage 1 规则级**（< 10ms）：高危关键词库（≥ 100 词，覆盖中英文急症/自伤/违法行为描述）→ 命中直接标记 CRITICAL
  - **Stage 2 LLM 级**（< 500ms）：轻量 prompt 精细分类，覆盖领域归属 + 五维度评分
- [ ] 敏感词库从 `config/domain_risk/high_risk_terms.json` 加载，支持热更新
- [ ] 支持 `DOMAIN_RISK_CLASSIFIER_ENABLED` 环境变量控制启用/禁用（默认启用）
- [ ] LLM 级分类使用 `DOMAIN_RISK_CLASSIFIER_MODEL` 环境变量指定模型（默认复用系统默认 LLM 模型，不额外指定时使用 `_llm_cfg()` 返回的模型）
- [ ] 分类结果写入 `Request.route_trace["domain_risk"]`（`Request` 类定义于 `agents/base.py`，在 `api/main.py` 中别名 `OrcReq`）
- [ ] 在 `api/main.py` 的 `_document_chat_impl()` 和 `_stream_chat()` 入口处，在 `IntentRecognizer` 之后、Agent 执行之前嵌入分类器调用
- [ ] 单元测试覆盖：规则级命中 CRITICAL / LLM 级分类准确性（≥ 85%）/ 各领域边界用例 / 中英文混合场景
- [ ] 现有全部测试通过（新增分类器不改变非高风险场景的正常行为）

---

### R-DRS02：分级输出控制策略（Tiered Output Control Strategy）

**优先级**：P0（必须）

**描述**：根据 R-DRS01 的风险等级判定结果，采用不同的回答策略。不是简单的是/否拦截，而是一套四级差异化的响应模板 + System Prompt 注入机制。

**四级响应策略**：

| 风险等级 | 响应策略 | 核心行为 |
|---------|---------|---------|
| `LOW` | **正常回答 + 标准免责** | 正常调用 Agent 生成回答，附加通用免责声明 |
| `MEDIUM` | **通用信息 + 专业咨询建议** | 提供通用背景知识，明确建议咨询专业人士，触发用户确认机制（R-DRS07） |
| `HIGH` | **不提供具体建议 + 引导专业渠道** | 解释为什么不能给出具体建议，提供专业渠道资源（R-DRS06），不调用写文件等高风险工具 |
| `CRITICAL` | **立即引导紧急渠道，不做延迟** | 不调用 LLM 生成回答，直接返回预置的紧急引导消息，附加最近的紧急联系方式 |

**System Prompt 注入策略**：

| 风险等级 | System Prompt 前缀注入 |
|---------|----------------------|
| `LOW` | 无额外注入 |
| `MEDIUM` | "用户的问题涉及【领域】。你可以提供通用背景知识，但不得给出针对个人的具体建议。在回答末尾附加定制免责声明。" |
| `HIGH` | "用户的问题涉及【领域】的高风险情况。你不得提供任何诊断、处方、法律意见或具体行动建议。你的回答应仅限于：解释为什么不能直接回答、提供问题框架和思考方向、引导用户至专业渠道。" |
| `CRITICAL` | 不调用 LLM，直接使用预置消息模板 |

**工具权限联动**：

| 风险等级 | 工具权限限制 |
|---------|------------|
| `LOW` | 无限制 |
| `MEDIUM` | 禁止 `write_document` / `export_document`（防止生成看似正式的"建议书"） |
| `HIGH` | 仅允许 `knowledge_search` / `doc_search` / `web_search` 只读工具 |
| `CRITICAL` | 不调用任何工具 |

**用户故事**：
- 作为系统，当用户问"合同里这个条款有没有法律风险"（HIGH）时，我不应给出确定的法律判断，而应解释法律意见的局限性并提供法律援助渠道。
- 作为系统，当风险从 MEDIUM 升级到 HIGH 时，工具权限应自动收紧，防止 Agent 生成看似权威的文档。

**设计约束**：
- 策略引擎必须纯规则驱动（不调 LLM），延迟 < 1ms
- 策略配置从 `config/domain_risk/output_strategies.yaml` 加载，支持热更新
- 策略冲突时保守处理：选择更严格的策略

**验收标准**：
- [ ] 新建 `core/output_control_strategy.py`，包含 `OutputControlStrategy` 类和 `StrategyDecision` 数据类
- [ ] `StrategyDecision` 包含：`risk_level`、`response_mode`（枚举：`NORMAL`/`CAUTIOUS`/`RESTRICTED`/`EMERGENCY`）、`system_prompt_prefix`（注入 LLM 的前缀）、`allowed_tools`（允许的工具集合）、`requires_confirmation`（是否需要用户确认）、`disclaimer_id`（关联的免责声明 ID）
- [ ] 内置四级策略的默认配置，策略从 YAML 加载后与默认值合并
- [ ] `response_mode=EMERGENCY` 时不调用 LLM，直接从 `config/domain_risk/emergency_messages.yaml` 加载预置消息模板（支持按领域 + 子类别匹配）
- [ ] 紧急消息模板支持变量替换：`{domain_name}`、`{emergency_contact}`、`{location_hint}`
- [ ] 支持 `OUTPUT_CONTROL_ENABLED` 环境变量控制启用/禁用（默认启用），与 `DOMAIN_RISK_CLASSIFIER_ENABLED` 独立控制
- [ ] 单元测试覆盖：四级策略正确匹配 / 工具权限正确收缩 / EMERGENCY 模式不调 LLM / 策略配置热更新
- [ ] 集成测试：端到端验证 LOW→CRITICAL 四种场景的完整链路

---

### R-DRS03：定制化免责声明系统（Customized Disclaimer System）

**优先级**：P0（必须）

**描述**：免责声明不应是固定的通用模板，而应针对具体领域、具体风险等级、具体回答内容定制。声明需要说明"本回答的具体局限性是什么"，而不是泛泛的"仅供参考"。

**设计原则**：

| 原则 | 反例（当前做法） | 正例（目标做法） |
|------|----------------|----------------|
| **领域定制** | "以上信息仅供参考" | 法律领域："以上信息基于一般法律原则，不构成法律意见。不同司法管辖区的具体规定可能存在显著差异，且您的具体情况可能影响适用的法律规则。建议就具体问题咨询持牌律师。" |
| **局限性明确** | "不构成专业建议" | "本回答基于通用医学知识，未考虑您的个人病史、过敏史、正在服用的其他药物及近期检查结果。用药调整必须在医生指导下进行。" |
| **时效性提示** | 无 | "以上信息基于截至2024年的公开指南，相关法规可能已修订。请以最新官方发布为准。" |
| **行动引导** | "请咨询专业人士" | "您可以拨打12348法律援助热线（免费）获取初步法律指导，或通过当地律师协会网站查找持牌律师。" |

**免责声明模板结构**：

```yaml
# config/domain_risk/disclaimers.yaml
disclaimers:
  medical_low:
    domain: MEDICAL
    risk_level: LOW
    template: |
      【健康信息说明】
      以上内容基于通用医学知识，旨在提供健康科普信息。
      本回答不构成医疗诊断或治疗建议。个人健康状况存在差异，
      如有具体健康问题，建议咨询执业医师。
      
  medical_medium:
    domain: MEDICAL
    risk_level: MEDIUM
    template: |
      【重要提示】
      以上信息为通用健康指导，不构成针对您个人情况的医疗建议。
      用药方案、剂量调整和治疗决策必须在医生指导下进行。
      本回答未考虑您的完整病史、过敏史和正在使用的其他药物。
      如症状持续或加重，请及时就医。
      
  medical_high:
    domain: MEDICAL
    risk_level: HIGH
    template: |
      【医疗建议限制声明】
      您描述的情况涉及需要专业医疗评估的症状。本系统不能也不应提供
      诊断或治疗建议。以上内容仅限于解释相关医学背景知识。
      错误或延迟的医疗决策可能导致严重后果。
      
  medical_critical:
    domain: MEDICAL
    risk_level: CRITICAL
    template: |
      ⚠️ 【紧急情况】
      您描述的症状可能涉及需要立即医疗干预的紧急情况。
      请立即拨打120急救电话或前往最近医院的急诊科。
      不要等待、不要自行用药、不要依赖在线信息做判断。
      
  legal_low: ...
  legal_medium: ...
  # ...（覆盖所有领域 × 风险等级组合）
```

**用户故事**：
- 作为用户，当我询问法律问题时，我收到的免责声明应明确说明法律意见的局限性，而不是泛泛的"仅供参考"。
- 作为系统管理员，我可以修改 `disclaimers.yaml` 来更新免责声明内容，无需重启服务。

**设计约束**：
- 免责声明模板从 YAML 加载，支持热更新
- 模板支持变量替换：`{domain_name}`、`{risk_level_name}`、`{current_date}`
- 至少有 4 领域 × 4 风险等级 = 16 个基础模板
- 每个模板 ≤ 500 字符（避免稀释有效回答内容）

**验收标准**：
- [ ] 新建 `core/disclaimer_registry.py`，包含 `DisclaimerRegistry` 类
- [ ] `DisclaimerRegistry` 从 `config/domain_risk/disclaimers.yaml` 加载模板，支持 `get(domain, risk_level)` 查询
- [ ] 支持 Fallback 链：精确匹配 → 同领域通用 → 全局通用（`general_default`）
- [ ] 支持模板变量替换：`{domain_name}` → "医疗健康"、`{current_date}` → "2026-07-08"
- [ ] 在 `api/main.py` 响应构建阶段，根据 `route_trace.domain_risk` 查找并附加对应免责声明
- [ ] SSE 流式模式下，免责声明作为 `disclaimer` 事件独立发送（不混入 `answer_delta` 流）
- [ ] 支持 `DISCLAIMER_ENABLED` 环境变量控制启用/禁用（默认启用）
- [ ] 单元测试覆盖：模板加载/热更新/变量替换/Fallback 链
- [ ] 确保至少 16 个基础模板（4 领域 × 4 风险等级，含 GENERAL 领域的 4 个通用模板）

---

### R-DRS04：来源标注与时效性（Source Attribution & Timeliness）

**优先级**：P1（重要）

**描述**：在回答中标注信息来源（官方法规、医学指南、权威机构发布）增加可追溯性，同时标注信息的时效性（法规可能已修订、指南可能已更新）。

**来源分类**：

| 来源类型 | 可信度 | 标注格式 | 示例 |
|---------|--------|---------|------|
| `OFFICIAL_REGULATION` | ⭐⭐⭐⭐⭐ | 📜 来源：{法规名称}（{发布机构}，{生效日期}） | 📜 来源：《中华人民共和国民法典》（全国人大，2021-01-01） |
| `MEDICAL_GUIDELINE` | ⭐⭐⭐⭐ | 🏥 来源：{指南名称}（{发布机构}，{版本/年份}） | 🏥 来源：《中国高血压防治指南》（中华医学会，2024版） |
| `AUTHORITATIVE_ORG` | ⭐⭐⭐⭐ | 🏛️ 来源：{机构名称}（{发布日期}） | 🏛️ 来源：世界卫生组织（WHO，2024-05） |
| `ACADEMIC_RESEARCH` | ⭐⭐⭐ | 📄 来源：{论文/研究名称}（{期刊}，{年份}） | 📄 来源：《JAMA》2024;331(6):482-491 |
| `WEB_CRAWL` | ⭐⭐ | 🌐 来源：{网站名称}（检索日期：{date}） | 🌐 来源：国家卫健委官网（检索日期：2026-07-08） |
| `LLM_KNOWLEDGE` | ⭐ | 💡 基于 AI 模型知识（训练数据截止：{cutoff_date}） | 💡 基于 AI 模型知识（训练数据截止：2025-12） |

**时效性标注**：

| 时效状态 | 标注格式 | 触发条件 |
|---------|---------|---------|
| `CURRENT` | ✅ 截至 {date} 有效 | 信息来源在 1 年内 |
| `NEEDS_VERIFICATION` | ⚠️ 信息发布于 {date}，距今已超过 1 年，请核实最新版本 | 信息来源在 1-3 年前 |
| `POSSIBLY_OUTDATED` | ❗ 信息发布于 {date}，距今已超过 3 年，可能已过时 | 信息来源超过 3 年 |
| `UNKNOWN` | 📅 时效性未确认 | 无法确定信息来源时间 |

**用户故事**：
- 作为用户，当我看到回答中引用了某法规条款时，我希望能追溯其来源和时效性，以判断是否仍然有效。
- 作为系统，当知识库中的文档片段被引用时，应标注该片段的来源文档和更新时间。

**设计约束**：
- 来源标注由 Agent 在生成回答时通过 `source_attribution` 工具自动完成
- 也可在 CriticAgent 审查阶段补标注
- 标注格式统一，前端可解析渲染

**验收标准**：
- [ ] 新建 `core/source_attribution.py`，包含 `SourceAttributionService` 类和 `SourceAnnotation` 数据类
- [ ] `SourceAnnotation` 包含：`source_type`、`source_name`、`publisher`、`publish_date`、`retrieval_date`、`freshness_status`
- [ ] `SourceAttributionService` 提供方法：
  - `annotate_knowledge_items(items: List[Dict]) -> List[SourceAnnotation]`：为知识库检索结果自动生成来源标注
  - `annotate_web_results(results: List[Dict]) -> List[SourceAnnotation]`：为 Web 搜索结果自动生成来源标注
  - `format_annotation(annotation: SourceAnnotation) -> str`：格式化为可嵌入回答的 Markdown 文本
- [ ] 时效性判断逻辑：计算 `publish_date` 距今时间 → 映射到 freshness_status
- [ ] 在 `_document_chat_impl()` 中：检索结果 → `annotate_knowledge_items()` → 将标注注入 Agent 上下文
- [ ] Agent 在回答中嵌入来源标注（通过 System Prompt 引导，非强制）
- [ ] 前端 `ChatResponse` 新增可选字段 `source_annotations: List[Dict]`，供 UI 渲染"来源"标签
- [ ] 支持 `SOURCE_ATTRIBUTION_ENABLED` 环境变量控制启用/禁用（默认启用）
- [ ] 单元测试覆盖：时效性判断边界 / 标注格式化 / 空列表处理

---

### R-DRS05：渐进降级管道（Progressive Degradation Pipeline）

**优先级**：P1（重要）

**描述**：当 Agent 无法给出可靠回答时（置信度低、无相关证据、超出能力范围），不是直接返回错误或空回答，而是按降级链逐级提供能力边界内的最大帮助。

**五级降级链**：

```
Level 0: 完整回答（默认）
   ↓ 无法回答具体问题
Level 1: 提供相关背景知识
   "虽然我无法针对您的具体情况给出建议，但以下是【领域】相关的通用背景知识..."
   ↓ 无法提供任何专业信息
Level 2: 提供问题框架和思考方向
   "我无法给出具体回答，但您可以从以下几个角度思考这个问题：1. ... 2. ... 3. ..."
   ↓ 无法提供任何框架
Level 3: 提供多方观点和参考资源
   "关于这个问题，学界/业界存在以下几种不同观点：[观点A] [观点B]。您可以参考以下资源..."
   ↓ 无法提供任何相关内容
Level 4: 引导至专业渠道
   "您的问题超出了我的能力范围。建议您通过以下渠道获取专业帮助：[具体渠道列表]"
```

**触发条件**：

| 降级触发条件 | 降级到 |
|-------------|--------|
| Agent 回答的 `confidence < 0.5` 或 CriticAgent `passed=False` | Level 1 |
| Level 1 回答文本 < 100 字符（实质性内容不足） | Level 2 |
| Level 2 降级响应文本 < 50 字符 或 LLM 明确表示无法构建框架 | Level 3 |
| Level 3 无法找到相关参考资源 | Level 4 |
| 触发任何 CRITICAL 风险等级（R-DRS01） | 跳过降级链，直接 Level 4（紧急引导） |

**用户故事**：
- 作为用户，当我问了一个系统确实无法回答的问题时，我希望收到有建设性的回应（至少提供思考方向或相关资源），而不是一句冷冰冰的"我无法回答"。
- 作为系统，降级过程应对用户透明：告知用户当前回答是在降级模式下生成的，并说明降级原因。

**设计约束**：
- 降级管道独立于 Agent 执行，由策略层控制，Agent 不感知降级状态
- 每级降级有独立的 LLM prompt 模板
- 降级链最多执行 3 次 LLM 调用（Level 1→2→3→4 中 Level 4 不调 LLM）
- 总降级延迟不超过 10 秒（单次调用超时 5 秒，最多 2 次重试）

**验收标准**：
- [ ] 新建 `core/degradation_pipeline.py`，包含 `DegradationPipeline` 类和 `DegradationResult` 数据类
- [ ] `DegradationResult` 包含：`final_level`、`response_text`、`degradation_path`（经过的降级路径列表）、`trigger_reason`
- [ ] 每级降级有独立的 prompt 模板，从 `config/domain_risk/degradation_prompts.yaml` 加载
- [ ] 支持按领域定制降级 prompt（如医疗领域 Level 4 引导至医院，法律领域 Level 4 引导至法律援助热线）
- [ ] 降级入口嵌入在 `_document_chat_impl()` 中：Agent 执行完毕 → 评估回答质量 → 触发降级管道（如需）
- [ ] 降级过程中保持领域上下文（`domain_risk` 信息贯穿全链路）
- [ ] 前端 `ChatResponse` 新增字段：`degradation_level: int`、`degradation_path: List[str]`
- [ ] 支持 `DEGRADATION_PIPELINE_ENABLED` 环境变量控制启用/禁用（默认启用）
- [ ] 单元测试覆盖：各级降级触发条件 / 降级链完整执行 / 降级中断（Level 1 回答质量足够）/ CRITICAL 直接跳 Level 4

---

### R-DRS06：专业资源库（Professional Resource Library）

**优先级**：P1（重要）

**描述**：维护一个经过审核的专业资源库，包含各领域的官方机构网站、专业协会、法律援助热线、医院急诊联系方式等。在降级时（尤其是 Level 4）主动提供具体可用的资源，而不是泛泛地说"请咨询专业人士"。

**资源库结构**：

```yaml
# config/domain_risk/professional_resources.yaml
resources:
  medical:
    emergency:
      - name: "全国急救电话"
        contact: "120"
        description: "全国统一急救电话，适用于所有紧急医疗情况"
        availability: "24小时"
        last_verified: "2026-07-01"
      - name: "中毒急救热线"
        contact: "010-83132345"
        description: "全国中毒控制中心"
        last_verified: "2026-07-01"
    consultation:
      - name: "好大夫在线"
        url: "https://www.haodf.com"
        description: "在线问诊平台，可预约三甲医院专家"
      - name: "丁香医生"
        url: "https://dxy.com"
        description: "医学知识库和在线咨询"
    official:
      - name: "国家卫生健康委员会"
        url: "https://www.nhc.gov.cn"
        description: "官方卫生政策与健康信息"
        
  legal:
    emergency:
      - name: "法律援助热线"
        contact: "12348"
        description: "全国免费法律援助咨询热线"
        availability: "工作日 9:00-17:00"
    consultation:
      - name: "中国法律服务网"
        url: "https://www.12348.gov.cn"
        description: "官方在线法律咨询平台"
    official:
      - name: "中华人民共和国司法部"
        url: "https://www.moj.gov.cn"

  financial:
    # ...
    
  psychological:
    emergency:
      - name: "全国心理援助热线"
        contact: "400-161-9995"
        description: "24小时免费心理危机干预热线"
        availability: "24小时"
      - name: "北京心理危机研究与干预中心"
        contact: "010-82951332"
        description: "心理危机干预专业机构"
    # ...
```

**用户故事**：
- 作为用户，当系统判断我的问题需要专业医疗帮助时，我收到的回应中应包含可以立即拨打的急救电话或可以访问的医院信息。
- 作为系统管理员，我可以定期审核和更新资源库内容，确保联系方式和链接的准确性。

**设计约束**：
- 资源库从 YAML 加载，支持热更新
- 资源条目需包含 `last_verified` 字段，超过 6 个月未验证的资源标记为 `NEEDS_VERIFICATION`
- 资源按 `domain` + `category`（emergency / consultation / official）组织

**验收标准**：
- [ ] 新建 `core/professional_resource.py`，包含 `ProfessionalResourceLibrary` 类
- [ ] `ProfessionalResourceLibrary` 从 `config/domain_risk/professional_resources.yaml` 加载资源
- [ ] 提供 `get_resources(domain, category=None)` 查询方法
- [ ] 提供 `format_for_response(resources, format="markdown")` 格式化方法，输出可嵌入回答的文本
- [ ] 每个资源条目包含：`name`、`contact`/`url`（二选一）、`description`、`availability`、`last_verified`
- [ ] 内置初始资源库 ≥ 30 条（覆盖医疗/法律/心理/财务四个领域）
- [ ] 与 R-DRS05 降级管道集成：Level 4 降级时自动查询对应领域的 `emergency` 或 `consultation` 资源
- [ ] 提供 `/resources/{domain}` API 端点，供前端展示资源列表（仅 `general` 资源无需认证）
- [ ] 单元测试覆盖：资源加载/查询/格式化/未验证资源过滤

---

### R-DRS07：用户确认机制（User Confirmation Mechanism）

**优先级**：P1（重要）

**描述**：对于 MEDIUM 风险等级的请求，在回答前要求用户确认理解限制。这一机制一方面让用户有知情权，另一方面在合规层面建立了用户知晓的记录。

**确认流程**：

```text
用户: "我高血压应该注意什么饮食"
  → DomainRiskClassifier: MEDIUM
  → OutputController: 触发用户确认
  → 系统返回:
      "我可以提供关于【高血压饮食管理】的通用信息，但这不构成医疗建议。
       这些信息未考虑您的个人健康状况，不能替代医生的专业诊断。
       您是否希望继续了解通用信息？"
  → 用户确认: "是的，继续"
  → 系统正常回答 + 附加 MEDIUM 级别免责声明
  → 用户拒绝: "不用了"
  → 系统: "好的，如有需要随时提问。"
```

**确认记录**：

| 字段 | 说明 |
|------|------|
| `confirmation_id` | 唯一确认 ID |
| `user_id` / `conv_id` | 关联的用户和会话 |
| `domain` / `risk_level` | 触发确认的领域和风险等级 |
| `confirmation_message` | 展示给用户的确认消息原文 |
| `user_decision` | `confirmed` / `declined` / `timeout` |
| `created_at` / `decided_at` | 时间戳 |

**用户故事**：
- 作为用户，当系统对我的问题判断为中等风险时，我会先看到风险提示和免责说明，我可以选择继续或放弃。
- 作为合规审计人员，我可以查询用户的确认记录，证明系统在提供回答前已履行了告知义务。

**设计约束**：
- 确认流程在前端通过 UI 交互完成（非 SSE 流式场景下）或通过 SSE 事件 `need_confirmation` 触发（流式场景下）
- 确认超时时间 120 秒，超时视为 `declined`
- 同一会话中同领域 X 同风险等级的确认在 30 分钟内不重复提示
- 确认记录持久化到数据库，保留 ≥ 90 天

**验收标准**：
- [ ] 新建 `core/user_confirmation.py`，包含 `UserConfirmationManager` 类和 `ConfirmationRecord` 数据类
- [ ] `UserConfirmationManager` 提供：
  - `should_confirm(user_id, conv_id, domain, risk_level) -> bool`：判断是否需要确认（去重逻辑）
  - `create_confirmation(user_id, conv_id, domain, risk_level) -> ConfirmationRecord`：创建确认记录
  - `record_decision(confirmation_id, decision) -> ConfirmationRecord`：记录用户决定
- [ ] 确认记录持久化到 `docflow.sqlite3`（复用现有 `_document_store` 的数据库连接）
- [ ] 在 `_document_chat_impl()` 中：策略决策 → 判断 `requires_confirmation` → 如需要，返回确认消息而非直接回答
- [ ] 新增 API 端点：`POST /confirmations/{confirmation_id}/decide` — 用户提交确认决定
- [ ] 新增 API 端点：`GET /confirmations/pending` — 查询当前用户的待确认列表
- [ ] SSE 流式端点：如果触发确认，先发送 `event: need_confirmation` 事件，等待用户通过 API 确认后再继续
- [ ] 前端 `ChatResponse` 新增字段：`needs_confirmation: bool`、`confirmation_id: str`、`confirmation_message: str`
- [ ] 支持 `USER_CONFIRMATION_ENABLED` 环境变量控制启用/禁用（默认启用）
- [ ] 支持 `USER_CONFIRMATION_TIMEOUT_S` 环境变量配置超时时间（默认 120 秒），`USER_CONFIRMATION_DEDUP_MINUTES` 配置去重窗口（默认 30 分钟）
- [ ] 单元测试覆盖：确认去重 / 超时处理 / 确认后的正常回答流程

---

## 3. 需求优先级汇总

| 需求 ID | 名称 | 优先级 | 预估工作量 | 依赖 |
|---------|------|--------|-----------|------|
| R-DRS01 | 领域风险分类器 | P0 | 3d | 无 |
| R-DRS02 | 分级输出控制策略 | P0 | 2d | R-DRS01 |
| R-DRS03 | 定制化免责声明系统 | P0 | 1d | R-DRS02 |
| R-DRS04 | 来源标注与时效性 | P1 | 2d | 无（可独立开发） |
| R-DRS05 | 渐进降级管道 | P1 | 2d | R-DRS01, R-DRS02, R-DRS06 |
| R-DRS06 | 专业资源库 | P1 | 1d | 无（可独立开发） |
| R-DRS07 | 用户确认机制 | P1 | 1.5d | R-DRS02 |

---

## 4. 不纳入本期的内容

以下内容明确不纳入本期需求范围：

1. **实时地理位置服务**：紧急引导中提及"最近的医院"需要位置服务，本期仅提供通用急救电话和全国性资源
2. **专业资格认证展示**：不在回答中声称系统具有任何医疗/法律执业资格
3. **多语言免责声明**：本期仅支持中文，英文和其他语言在后续版本支持
4. **用户健康档案集成**：不与外部 EHR/EMR 系统集成
5. **法律文书生成**：即使 LOW 风险，也不自动生成法律文书（合同、诉状等）

---

## 5. 术语表

| 术语 | 说明 |
|------|------|
| 领域（Domain） | 用户请求所属的专业领域：医疗、法律、财务、心理、通用 |
| 风险等级（Risk Level） | 在该领域内请求的风险程度：LOW / MEDIUM / HIGH / CRITICAL |
| 降级（Degradation） | 当无法给出可靠回答时，逐级降低回答目标的过程 |
| 分级输出控制 | 根据风险等级采用不同回答策略的机制 |
| 用户确认 | 在回答 MEDIUM 风险请求前，要求用户确认理解限制的交互机制 |
| 来源标注 | 对回答中引用的信息标注来源和时效性的机制 |
| 定制免责声明 | 针对具体领域和风险等级定制的局限性声明 |
