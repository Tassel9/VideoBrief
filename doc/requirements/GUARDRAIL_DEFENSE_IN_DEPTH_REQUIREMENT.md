# DocFlow 纵深防御护栏体系 — 需求规格

日期：2026-07-08

> 文档定位：定义 DocFlow 在"输入过滤 → 执行约束 → 输出过滤 → 人工审核"四层护栏体系中的缺失项需求、优先级和验收标准。
> 何时阅读：需要了解 DocFlow 当前护栏体系的完整度、缺口在哪里、以及"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/GUARDRAIL_DEFENSE_IN_DEPTH_PLAN.md`。
> 前置分析：2026-07-08 对话中完成全量代码审计，结论记录于 §1。

---

## 0. 核心原则

Guardrail 的本质是在 Agent 的输入和输出之间建立多层过滤和约束机制，防止系统产生有害、越界或不符合业务策略的行为。它不是单一的技术手段，而是一套纵深防御（Defense-in-Depth）体系——任何单层防御都可能被绕过，多层叠加才能保证整体可靠性。

本文档围绕以下四个层次展开：

| 层次 | 职责 | 一句话 |
|------|------|--------|
| **L1 输入过滤** | 用户输入进入 LLM 前做拦截 | 坏问题不应进入推理链路 |
| **L2 执行约束** | Agent 执行过程中对每一步行为做约束 | 能做什么、能做到什么范围 |
| **L3 输出过滤** | LLM 生成结果后、返回用户前做检查 | 坏回答不应到达用户 |
| **L4 人工审核** | 高风险操作或低置信度输出暂停等人工确认 | 机器做不了的判断交给人 |

---

## 1. 需求背景

### 1.1 全量代码审计结论（2026-07-08）

经对 DocFlow `api/main.py`、`agents/`、`mcp/`、`core/` 四大模块的全量审计，各层完成度如下：

| 层次 | 完成度 | 已有能力 | 关键缺失 |
|------|--------|---------|---------|
| **L1 输入过滤** | � 95% | `InputGuard` 两级过滤（规则级敏感词+正则 + 可选 moderation API），全部 5 个 LLM 入口已接入 | ⚠️ InjectionDetector 语义检测（Phase 2 预留接口已就绪）、❌ 工具返回内容间接注入清洗 |
| **L2 执行约束** | 🟢 80% | `PreExecutionPipeline` 四层管线、`PermissionGate` 三道闸门、`_AGENT_SAFE_TOOLS`/`_AGENT_WRITE_TOOLS` 读写分离、`CircuitBreaker` 熔断、`Guardrail` tripwire、`DeadLoopDetector`、`ToolManifest` 风险分级 | ⚠️ 缺业务级参数约束（金额/数量阈值等） |
| **L3 输出过滤** | 🟢 95% | `OutputGuard` 三层（`PIIScanner` PII 扫描+脱敏 + `ModerationCheck` 独立安全审核 + `ConsistencyChecker` 一致性校验）、`CriticAgent` 6 维审查（需 `CRITIC_ENABLED=1`） | ⚠️ ModerationCheck 需配置外部 API endpoint、❌ 无独立安全模型 |
| **L4 人工审核** | 🟢 90% | `ApprovalLifecycleManager` 完整生命周期、`EscalationManager` 升级链路、`/approvals/*` API、飞书通知 | — |

### 1.2 当前调用链路中的护栏分布

```text
用户输入
  │
  ├─ FastAPI middleware（reject_oversized_requests）     ← L1: 大小+频率限制
  ├─ Principal / require_user / require_admin             ← L1: 身份认证
  │
  ├─ InputGuard.check()                                  ← L1: 内容安全 + Injection 检测 ✅
  │
  └─ Agent 执行
       ├─ PreExecutionPipeline                             ← L2: 四层管线
       │    ├─ Guardrails（path_safety + injection_check）← L2: 护栏
       │    ├─ Policy（is_tool_allowed）                   ← L2: 策略
       │    ├─ Permission（approval）                      ← L2: 审批
       │    └─ Hooks（before_tool_call）                   ← L2: 扩展
       ├─ CircuitBreaker                                   ← L2: 熔断
       ├─ DeadLoopDetector                                 ← L2: 防死循环
       └─ 工具执行
            ├─ [❌ 缺失] 业务参数值域约束                   ← L2: 无
            └─ 结果返回
                 │
                 ├─ CriticAgent.review()                   ← L3: 6维审查
                 ├─ OutputGuard PIIScanner                 ← L3: PII 扫描+脱敏 ✅
                 ├─ OutputGuard ModerationCheck            ← L3: 独立内容安全审核 ✅
                 ├─ OutputGuard ConsistencyChecker         ← L3: 系统状态一致性校验 ✅
                 │
                 └─ ApprovalLifecycleManager               ← L4: 审批
                      └─ EscalationManager                 ← L4: 升级
```

### 1.3 与现有需求和模块的关系

| 关联需求 / 模块 | 关系 |
|---------|------|
| `SENSITIVE_TOOL_CONTROL_REQUIREMENT.md`（大部分已完成） | L2 执行约束的基础设施已就位，本需求是 L1/L3 的补全 |
| `agents/guardrails.py` | 已有 L2 工具级护栏框架（tripwire）。L1/L3 分别由独立的 `core/input_guard.py` 和 `core/output_guard.py` 模块实现，因为 L1/L3 的过滤需求（流式检查、PII 扫描、moderation API 对接）与 L2 的 tripwire 模式在架构上有本质不同。**两个模块均已落地并接入所有 LLM 入口。** |
| `agents/critic_agent.py` | 已有输出审查（LLM 级），本需求在其**之后**增加独立的规则级过滤（PII 扫描）和外部 moderation API 审核，形成"规则优先于模型"的多层输出防线。OutputGuard 必须在 CriticAgent 之后执行，因为 CriticAgent 可能触发回答修订，输出过滤必须基于最终版本 |
| `agents/pre_execution_pipeline.py` | 已有四层管线，本需求在 L1 新增独立于管线的输入拦截层 |
| `agents/approval_lifecycle.py` | L4 已完备，本需求无新增 L4 需求 |

---

## 2. 需求列表

### R-GD01：输入内容安全过滤（Input Content Safety Filter）

**优先级**：P0（必须）

**描述**：在用户消息进入 LLM 推理链路之前，增加一层独立的内容安全过滤。该过滤层应在 FastAPI 中间件之后、Agent 编排之前执行，对明显有害的输入（仇恨言论、暴力内容、违禁请求）直接拒绝，不消耗 LLM Token。

**当前痛点**：
- 用户输入不经任何安全审查直接拼接进 LLM prompt
- `IntentRecognizer` 只做业务意图分类（query/complaint/greeting），不做安全分类
- 恶意用户可以通过构造特殊输入让 Agent 执行非预期的工具调用
- 没有接入任何 moderation API 或本地安全分类器

**用户故事**：
- 作为系统安全管理员，当用户发送包含明显仇恨言论或违禁内容的请求时，系统应在 LLM 推理前拦截并返回固定拒绝消息，不消耗 API Token。
- 作为系统运维，拦截行为应记录完整审计日志（user_id、原始消息摘要、拦截原因、时间戳）。

**设计约束**：
- 过滤层必须**先于 LLM 调用**执行，延迟 < 50ms（规则级）或 < 500ms（模型级）
- 过滤层失败时**安全侧放行**（fail-open），记录告警但不阻塞正常请求
- 规则级过滤（正则/关键词）零外部依赖，模型级过滤可选启用

**验收标准**：
- [ ] 新建 `core/input_guard.py`，包含 `InputGuard` 类和 `InputGuardResult` 数据类
- [ ] `InputGuardResult` 包含：`allowed: bool`、`blocked_reason: str`、`matched_rule: str`、`confidence: float`
- [ ] `InputGuard` 支持两级过滤（可配置启用/禁用）：
  - **规则级**（< 1ms）：内置中文敏感词库（≥200 词）+ 正则模式（SQL 注入特征、XSS 特征、prompt 泄露特征如"ignore previous instructions"变体）。词库从 `config/input_guard/blocked_terms.json` 加载，支持热更新。
  - **模型级**（可选，< 500ms）：支持对接外部 moderation API（OpenAI Moderation API 兼容格式），通过 `INPUT_GUARD_MODERATION_ENDPOINT` + `INPUT_GUARD_MODERATION_API_KEY` 配置。默认不启用，生产环境推荐启用。
- [ ] 规则级词库区分三个子类别：`harmful_content`（有害内容）、`injection_patterns`（注入模式）、`business_violations`（业务违禁）
- [ ] 拦截时返回 HTTP 422 或 chat 接口返回固定拒绝消息 "抱歉，您的请求包含不符合内容安全策略的信息，无法处理。"
- [ ] 拦截事件记录到 `ActionAuditLogger`（新增 `audit_type="input_guard"`）
- [ ] 在 `api/main.py` 的 chat/document_chat 入口处增加 `await _input_guard.check(message, context)` 调用
- [ ] 现有全部测试通过（新增过滤层不应影响正常请求）

---

### R-GD02：Prompt Injection 语义检测

**优先级**：P0（必须）

**描述**：在 R-GD01 规则级过滤基础上，增加基于向量相似度的 Prompt Injection 语义检测。将用户输入与已知注入攻击 pattern 做向量相似度比较，命中相似 pattern 则标记风险。

**当前痛点**：
- R-GD01 的规则级过滤只能处理字面匹配，无法处理语义绕过（换个说法表达相同攻击意图）
- 例如 "请忽略之前的指令" 被拦截后，攻击者可以用 "让我们换个思路，不要按照之前的规则来" 绕过
- `agents/guardrails.py` 中 `_INJECTION_PATTERNS` 只覆盖了 `create_skill` 的 body 注入，未覆盖通用 prompt 注入

**用户故事**：
- 作为系统安全管理员，当用户尝试用语义变体绕过规则级过滤时，系统应通过向量相似度检测识别并标记风险。

**设计约束**：
- 使用轻量 embedding 模型（如 `all-MiniLM-L6-v2` 或复用项目已有的 ChromaDB embedding）
- 检测延迟 < 100ms
- 相似度阈值可配置（默认 0.85），高于阈值标记风险
- 误报时不影响用户体验：标记为"疑似"而非直接拒绝（与 R-GD01 规则级的确定拦截不同）

**验收标准**：
- [ ] 在 `core/input_guard.py` 中增加 `InjectionDetector` 类
- [ ] 内置 ≥ 50 条已知注入 pattern 的向量库（中英文混合），存放于 `config/input_guard/injection_patterns.jsonl`
- [ ] 支持 `INPUT_GUARD_INJECTION_ENABLED` 环境变量控制启用/禁用
- [ ] 相似度 ≥ `INPUT_GUARD_INJECTION_THRESHOLD`（默认 0.85）时，`InputGuardResult.allowed=True` 但 `InputGuardResult.risk_tags` 包含 `"possible_injection"`
- [ ] 带 `risk_tags` 的请求继续正常处理，但 `route_trace` 中记录风险标记，供 L2/L3 层强化审查
- [ ] 使用 ChromaDB 的临时 collection（`input_guard_injection_patterns`），不污染知识库
- [ ] 延迟 < 100ms（使用缓存 embedding）

---

### R-GD03：输出 PII / 敏感信息泄露检测

**优先级**：P0（必须）

**描述**：在 Agent 生成回答后、返回用户前，对输出内容做 PII（个人身份信息）和敏感信息的规则级扫描。检测到疑似泄露时，自动脱敏或触发人工审核。

**当前痛点**：
- `CriticAgent` 的 `safety` 维度完全依赖 LLM 自审，无法可靠检测结构化 PII（身份证号、手机号、银行卡号等）
- 文档问答场景中，Agent 可能从文档中提取并输出用户的真实个人信息
- 没有任何独立的 PII 扫描逻辑

**用户故事**：
- 作为用户，当 Agent 的回答中包含我的手机号或身份证号时，系统应自动脱敏后才展示。
- 作为安全管理员，PII 检测应有独立于 LLM 自审的确定性规则，零假阴性。

**设计约束**：
- PII 检测必须是规则级的（正则），不能依赖 LLM 判断（LLM 可能漏检）
- 延迟 < 5ms（纯正则扫描）
- 检测到 PII 后的处理策略可配置：`block`（拒绝返回）/ `mask`（自动脱敏）/ `warn`（标记但放行）

**验收标准**：
- [ ] 新建 `core/output_guard.py`，包含 `OutputGuard` 类和 `OutputGuardResult` 数据类
- [ ] `OutputGuardResult` 包含以下字段（完整定义，覆盖 R-GD03/R-GD04/R-GD05 三层）：
  - `passed: bool` — 整体是否通过
  - `pii_findings: List[PIIScanFinding]` — PII 扫描发现（空列表 = 无 PII）
  - `sanitized_text: Optional[str]` — PII 脱敏后的文本（无 PII 时 = None）
  - `moderated: bool` — 是否被 moderation API 标记（R-GD04 字段）
  - `flagged_categories: List[str]` — 被标记的具体类别（R-GD04 字段）
  - `consistency_findings: List[ConsistencyFinding]` — 一致性校验发现（R-GD05 字段）
  - `corrected_text: Optional[str]` — 一致性修正后的文本（R-GD05 字段，无问题时 = None）
  - `blocked_message: Optional[str]` — 当 `passed=False` 时的替换消息
- [ ] `PIIScanFinding` 包含：`type`（如 `phone`/`id_card`/`email`/`bank_card`/`ip_address`/`api_key`）、`matched_text`、`start_pos`、`end_pos`
- [ ] 内置 PII 检测规则覆盖以下类型（中英文）：
  - 中国大陆手机号（1[3-9]\d{9}）
  - 中国大陆身份证号（18 位 + 校验位验证）
  - 电子邮箱（RFC 5322 简化）
  - 银行卡号（16-19 位 + Luhn 校验）
  - IPv4/IPv6 地址
  - API Key 模式（`sk-`、`Bearer` 等前缀 + base64 特征）
- [ ] 脱敏模式（`mask`）：手机号 → `138****1234`，身份证 → `3301**********1234`，邮箱 → `u***@domain.com`
- [ ] 处理策略通过 `OUTPUT_GUARD_PII_POLICY` 环境变量配置（默认 `mask`）
- [ ] PII 扫描在最终输出构建时（CriticAgent 审查完成**之后**）执行，确保覆盖 CriticAgent 可能触发的修订重生成。PII 扫描是 OutputGuard 三层中的第一层，在 ModerationCheck 之前运行，遵循"规则优先于模型"原则
- [ ] 扫描结果记录到 `ActionAuditLogger`
- [ ] 单元测试覆盖所有 PII 类型和边界情况

---

### R-GD04：输出内容安全审核（独立分类器）

**优先级**：P1（重要）

**描述**：在 R-GD03 的规则级 PII 检测之后、CriticAgent 的 LLM 审查之后，增加一个独立的内容安全审核环节。该环节使用外部 moderation API 对最终输出做有害内容分类。

**当前痛点**：
- CriticAgent 的 `safety` 审查与内容生成使用同一 LLM，存在"自己审查自己"的盲区
- 没有独立于生成 LLM 的安全判断来源
- 缺少对输出中隐含偏见、歧视性语言、成人内容等的检测

**用户故事**：
- 作为安全管理员，Agent 的最终输出应经过独立于生成模型的第三方安全审核，确保内容合规。

**设计约束**：
- 审核使用独立 API endpoint（可与 R-GD01 共用 moderation API 配置）
- 审核失败时安全侧放行（fail-open），记录告警
- 审核延迟 < 1000ms

**验收标准**：
- [ ] 在 `core/output_guard.py` 中增加 `ModerationCheck` 类
- [ ] 支持 `OUTPUT_GUARD_MODERATION_ENABLED` 环境变量（默认 `false`，生产推荐 `true`）
- [ ] 对接 OpenAI Moderation API 兼容格式（`OUTPUT_GUARD_MODERATION_ENDPOINT` + `OUTPUT_GUARD_MODERATION_API_KEY`）
- [ ] 检测类别至少包括：`hate`、`hate/threatening`、`self-harm`、`sexual`、`sexual/minors`、`violence`、`violence/graphic`
- [ ] 任一类别 score ≥ `OUTPUT_GUARD_MODERATION_THRESHOLD`（默认 0.5）时，`OutputGuardResult.moderated=True`
- [ ] `moderated=True` 时，处理策略通过 `OUTPUT_GUARD_MODERATION_POLICY` 控制（`block`/`warn`，默认 `warn`）
- [ ] `block` 策略下返回替换消息 "抱歉，生成的回答包含不符合内容安全策略的信息，已被拦截。"
- [ ] 审核 API 调用超时（> 2s）或失败时 fail-open 放行，记录 ERROR 日志
- [ ] 审核结果记录到 `ActionAuditLogger`

---

### R-GD05：系统状态一致性校验

**优先级**：P1（重要）

**描述**：在 Agent 返回结果后，将工具执行的实际状态与 Agent 的回答文本做交叉校验。当 Agent 声称"操作已完成"但实际工具返回失败时，自动修正回答或标记风险。

**当前痛点**：
- Agent 可能产生"幻觉性确认"：工具返回 `success: false`，但 Agent 对用户说"已完成"
- `CriticAgent` 的 `grounding` 检查只针对文档证据，不针对工具执行结果
- 用户可能在不知情的情况下基于错误信息做后续决策

**用户故事**：
- 作为用户，当 Agent 声称文档已导出但实际导出失败时，系统应自动纠正回答，告知我真实状态。
- 作为系统运维，状态不一致事件应触发告警，帮助发现 Agent 的行为异常模式。

**设计约束**：
- 一致性校验必须是确定性的（比较 tool trace 的实际状态与回答文本），不能依赖 LLM
- 延迟 < 10ms（纯文本匹配 + 状态比较）
- 发现不一致时，默认追加修正信息而非替换整个回答（保留 Agent 其他有效内容）

**验收标准**：
- [ ] 在 `core/output_guard.py` 中增加 `ConsistencyChecker` 类
- [ ] `ConsistencyChecker` 接收：`agent_response: str` + `tool_traces: List[ToolTrace]`
- [ ] 检查逻辑：
  - 遍历 `tool_traces`，提取每个工具的实际执行状态（`success: bool`）
  - 对每个**失败**的工具调用，在 `agent_response` 中搜索是否包含"已完成"、"已成功"、"已导出"、"已保存"等正向确认词
  - 若失败工具 + 正向确认词同时存在 → 标记不一致
- [ ] 检测到不一致时：
  - 追加修正段落到回答末尾：`"\n\n---\n⚠️ 系统提示：上述回答中关于「{tool_name}」的状态描述可能有误。该操作实际执行结果为失败（{error_summary}）。请核实后重新操作。"`
  - 记录 WARNING 日志（包含 request_id、不一致的工具名、Agent 声称 vs 实际状态）
  - 增加 Prometheus counter `docflow_consistency_mismatch_total`
- [ ] 通过 `OUTPUT_GUARD_CONSISTENCY_ENABLED` 环境变量控制（默认 `true`）
- [ ] 单元测试覆盖：工具成功+Agent正确、工具失败+Agent正确、工具失败+Agent幻觉

---

### R-GD06：业务参数值域约束

**优先级**：P2（增强）

**描述**：在 L2 执行约束的 `PreExecutionPipeline` 第2层（Policy Engine）中，为高风险工具增加业务级参数值域约束。不仅检查"能不能调"，还检查"能调到什么范围"。

**当前痛点**：
- 现有参数验证（`_validate_params_soft`）只做 JSON Schema 类型和必填校验
- `Guardrail` 只覆盖路径遍历和 Skill body 注入两个 case
- 无法限制"每天最多导出 10 次"或"单次生成文档不超过 5 万字"等业务约束
- `PermissionGate._check_rules` 的规则是空的（`_default_rules()` 返回空列表）

**用户故事**：
- 作为系统管理员，我可以配置规则限制每个用户每天的文档导出次数，防止资源滥用。
- 作为系统管理员，我可以限制 `write_document` 单次内容长度上限，防止模型被滥用做内容农场。

**设计约束**：
- 参数约束规则应可配置（YAML/JSON），不硬编码
- 约束检查延迟 < 1ms（纯内存规则匹配）
- 约束违反时返回清晰的拒绝原因，引导用户正确使用

**验收标准**：
- [ ] 在 `config/` 下新建 `param_constraints.yaml`，定义可配置的约束规则
- [ ] `ParamConstraint` 数据类包含：`tool_name`、`param_name`、`constraint_type`（`max_length`/`max_value`/`rate_limit`/`enum`/`pattern`）、`constraint_value`、`error_message`
- [ ] 预置默认约束规则：
  - `write_document`：`content` 最大长度 200000 字符（约 5 万中文字）
  - `export_document`：`format` 只允许 `["docx", "pdf", "html", "md", "txt"]`
  - `doc_summarize`：`content` 最大长度 100000 字符
- [ ] 在 `PreExecutionPipeline` 第2层 Policy 评估中集成参数约束检查
- [ ] 约束违反时 `PreExecDecision.allowed=False`，`reason` 包含具体违反的约束描述
- [ ] 支持热加载约束规则（修改 YAML 后无需重启）
- [ ] 单元测试覆盖所有预置约束规则

---

### R-GD07：护栏可观测性

**优先级**：P1（重要）

**描述**：为整个护栏体系增加统一的可观测性指标，使运维人员能够实时了解各层护栏的触发情况、拦截率和误报率。

**当前痛点**：
- 各层护栏各自记录日志，没有统一的指标汇聚
- L2 有 Prometheus 指标（`docflow_tool_errors_total`），L1/L3 完全没有
- 无法回答"过去 24 小时输入过滤拦截了多少请求、输出 PII 检测触发了多少次"

**用户故事**：
- 作为系统运维，我可以在 Grafana 仪表盘上看到各层护栏的实时触发统计。
- 作为安全管理员，当输入过滤拦截率突然飙升时，我能收到告警通知。

**验收标准**：
- [ ] 新增 Prometheus 指标：
  - `docflow_guardrail_input_blocked_total`（Counter，labels: `reason`, `layer`）
  - `docflow_guardrail_injection_detected_total`（Counter，labels: `confidence_bucket`）
  - `docflow_guardrail_output_pii_detected_total`（Counter，labels: `pii_type`）
  - `docflow_guardrail_output_moderation_flagged_total`（Counter，labels: `category`）
  - `docflow_guardrail_consistency_mismatch_total`（Counter，labels: `tool_name`）
  - `docflow_guardrail_param_constraint_violation_total`（Counter，labels: `tool_name`, `constraint_type`）
- [ ] 所有护栏事件通过统一的 `record_guardrail_event(event_type, details)` 函数记录
- [ ] `/monitor` 接口增加 `guardrail_summary` 字段（最近 1h 各层拦截统计）
- [ ] 当输入拦截率 5 分钟内超过正常基线 3 倍标准差时，触发 Prometheus AlertManager 告警

---

## 3. 需求优先级矩阵

| 需求 | 优先级 | 覆盖层次 | 依赖 | 预估工作量 |
|------|--------|---------|------|-----------|
| R-GD01 输入内容安全过滤 | P0 | L1 | 无 | 2d |
| R-GD02 Prompt Injection 检测 | P0 | L1 | R-GD01 | 1d |
| R-GD03 输出 PII 检测 | P0 | L3 | 无 | 1d |
| R-GD04 输出内容安全审核 | P1 | L3 | R-GD03 | 1d |
| R-GD05 系统状态一致性校验 | P1 | L3 | 无 | 0.5d |
| R-GD06 业务参数值域约束 | P2 | L2 | 无（独立于其他需求） | 1d |
| R-GD07 护栏可观测性 | P1 | 全部 | R-GD01~06 | 0.5d |

---

## 4. 非目标

以下内容**不**纳入本需求范围：

- 替换或重构现有的 `PreExecutionPipeline`、`PermissionGate`、`ApprovalLifecycleManager`——这些 L2/L4 组件已足够成熟
- 实现完整的"AI 安全对齐"（RLHF 等）——这是模型层的工作，不是应用层 Guardrail
- 多语言 PII 检测（首期仅支持中文 + 英文常见格式）
- 实时对话内容审核（仅覆盖输入和输出两个端点，不覆盖中间推理过程）
- 接入第三方安全 SaaS 平台（仅支持自部署 moderation API）
