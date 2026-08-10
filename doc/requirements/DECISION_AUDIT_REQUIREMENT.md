# DocFlow 决策可解释性与可审计性 — 需求规格

日期：2026-07-08　|　**实施状态**：Phase 1 ✅ (R-AUD01/R-AUD02/R-AUD08)　|　HITL 决策审计已接入　|　Phase 2-4 🔴

> 2026-07-28 存储更新：现有审计表已由兼容 Store 写入 MySQL 8.4；正文中的 SQLite 事务/文件描述为历史实现基线。

> **2026-07-14 后续方案调整：** 本文继续保留既有 `DecisionRecord`、HITL 和 Action Audit 的实施事实；涉及“完整记录 CoT”、原始 reasoning 持久化/查询以及继续扩展分散 Trace 表的内容，仅作为历史记录。后续统一模型、隐私边界和迁移验收以 [STRUCTURED_AGENT_TRACE_REQUIREMENT.md](STRUCTURED_AGENT_TRACE_REQUIREMENT.md) 为准，原始 reasoning/CoT 不再持久化、迁移或通过 API/SSE 返回。

> 2026-07-14 HITL 同步：新增不可变 Run Event、Gate Decision、Feedback、Grant/Revocation 与副作用 Ledger，并分离 public/internal payload。它们构成 HITL 专项审计证据，但尚未完成与既有 `DecisionRecord` / `ActionAuditLogger` 的统一查询、隐私分层、长期 retention 和不可篡改存储升级，因此不能替代本需求 Phase 2-4。

> 文档定位：定义 DocFlow 在"决策记录(DecisionRecord)、CoT 推理追踪、分级存储、不可篡改、访问控制"五个维度的完整需求、优先级排序和验收标准。
> 何时阅读：需要了解 DocFlow 当前可解释性/可审计性能力与受监管行业（金融、医疗、法律）要求的差距时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/DECISION_AUDIT_PLAN.md`。
> 前置分析：2026-07-08 对话中完成全量代码审计，结论记录于 §1。

---

## 1. 需求背景

### 1.1 全量代码审计结论（2026-07-08）

经对 DocFlow `agents/react_executor.py`、`agents/base.py`、`mcp/action_audit.py`、`memory/session_log.py`、`memory/agent_memory.py`、`memory/archive_queue.py`、`storage/document_store.py`、`agents/guardrails.py` 的全量审计：

| 维度 | 已有能力 | 完成度 | 核心缺口 |
|------|---------|--------|---------|
| **步骤追踪** | `ToolTrace` dataclass（15 字段）、`react_tool_traces` SQLite 表、`/react/traces` API、`trace_summary` | 🟡 60% | 无统一 DecisionRecord；无 `step_type` 分类；`thought` 截断到 500 字符 |
| **工具审计** | `ActionAuditLogger`（生命周期+审批）、`action_audit_logs` 表 | 🟢 80% | 仅覆盖工具层，不覆盖 LLM 推理层和输入/输出层 |
| **会话日志** | `SessionLog`（消息持久化+content_hash）、`ArchiveQueue`（可靠归档） | 🟢 85% | 仅保证"不丢"，不保证"不篡改" |
| **CoT 推理** | `reasoning_content` 字段（ToolTrace/AgentResponse/OrchestratorResult）、SSE `thinking_delta` 流式输出 | 🟡 50% | 被动收集（依赖模型自行输出）；无 prompt 层 CoT 显式要求；对隐式推理模型（o1/o3）是盲区 |
| **护栏记录** | `GuardrailResult`（allowed/tripwire/reason）、`GuardrailType` 枚举 | 🟡 40% | 护栏结果不写入 trace；仅 2 个内置护栏 |
| **模型版本** | `ModelRegistry` 支持多模型配置 | 🟡 30% | trace 不记录 `model_version`，事后无法确知用了哪个模型 |
| **置信度** | `AgentResponse.confidence` | 🔴 10% | 未系统化写入 trace |
| **分级存储** | 无 | 🔴 0% | 全部数据在同一 SQLite，无热/温/冷分级，无 TTL 自动过期 |
| **不可篡改** | 无 | 🔴 0% | SQLite 可直接修改；无 WORM、无哈希链、无密码学签名 |
| **访问控制** | `/react/traces` admin-only | 🔴 10% | 无审计员角色；无字段级脱敏；无按角色过滤敏感字段 |
| **合规标记** | 无 | 🔴 0% | 无 `compliance_flags` 字段 |

### 1.2 为什么现在是做这件事的时机

DocFlow 当前处于功能完备阶段（2.1 版本），ReAct 循环、多 Agent 协作、审批生命周期、MCP 工具链均已稳定。但以下信号表明可审计性是下一个必须补齐的基础设施：

1. **审批系统已上线但不可追溯**：`ApprovalLifecycleManager` 记录了审批决策，但无法从审批记录反向追溯到完整的 Agent 推理链——审计员看到"某工具被批准了"但不知道为什么。
2. **ReAct 轨迹数据已有但未被结构化**：`react_tool_traces` 表已经存储了每一步的工具调用，但缺少 LLM 推理步骤、护栏检查结果、模型版本等关键上下文，无法回答"Agent 为什么这么做"。
3. **"护栏做了检查但没留下证据"**：`Guardrail` 框架在内存中执行 `check()`，结果不持久化——合规审计时无法证明"系统确实做了安全检查"。
4. **SQLite 裸存储是合规红线**：金融/医疗/法律行业的审计日志必须防篡改。当前任何人都可以通过 `sqlite3` 命令行修改 `action_audit_logs` 表。

### 1.3 与现有需求和模块的关系

| 关联需求 / 模块 | 关系 |
|---------|------|
| `BASELINE_EVAL_AND_TRACE_REQUIREMENT.md` | 本文档是其"可解释性"维度的补全：基线评测关注"答案对不对"，本文档关注"决策过程能不能被审计" |
| `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md` | 本文档要求护栏结果写入 DecisionRecord，形成"护栏执行证据链" |
| `MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md` | 本文档的分级存储需求与 ArchiveQueue 的归档能力互补——ArchiveQueue 解决"不丢"，本文档解决"热温冷分级 + 不可篡改" |
| `SENSITIVE_TOOL_CONTROL_REQUIREMENT.md` | 本文档的访问控制需求与 PermissionGate 互补——PermissionGate 控制"谁能执行"，本文档控制"谁能查看审计记录" |
| `agents/react_executor.py` 的 `ToolTrace` | 本文档将其升级为 `DecisionRecord`，新增 10+ 字段 |
| `mcp/action_audit.py` 的 `ActionAuditLogger` | 本文档将其升级为 `AuditService`，增加哈希链和分级存储 |
| `agents/guardrails.py` | 本文档不改其接口，但要求 `GuardrailResult` 写入 DecisionRecord |
| `core/model_registry.py` | 本文档要求在 DecisionRecord 中记录 `model_version`（从 `ModelConfig.model_id` 读取） |

---

## 2. 需求列表

### R-AUD01：统一 DecisionRecord 数据模型

**优先级**：P0（必须）

**描述**：定义并持久化统一的 `DecisionRecord` 数据结构，聚合一次 Agent 交互的完整决策链路。替代当前分散在 `react_tool_traces`、`action_audit_logs`、`session_message_log` 三张表的碎片化存储。

**DecisionRecord 数据模型**：

```python
@dataclass
class DecisionRecord:
    # ── 唯一标识 ──
    trace_id: str              # 唯一追踪 ID（= request_id），关联同一任务所有步骤
    session_id: str            # 会话 ID（= conv_id）

    # ── 主体信息（原始值，脱敏在 API 访问层执行） ──
    user_id: str               # 用户 ID（原始值，脱敏在 API 访问时由 AuditAccessControl 执行）
    tenant_id: str             # 租户 ID

    # ── 时间 ──
    timestamp: str             # ISO 8601 时间戳（创建时间）
    total_duration_ms: float   # 总耗时

    # ── 步骤序列 ──
    steps: List[DecisionStep]  # 有序步骤列表

    # ── 聚合信息 ──
    final_output: str          # 最终输出文本
    confidence_score: float    # 综合置信度（0.0-1.0）
    human_review_triggered: bool  # 是否触发了人工审核
    model_version: str         # 使用的模型版本（model_id，如 "deepseek-v4-flash"）
    agent_type: str            # 执行 Agent 类型（general/technical/review）

    # ── 护栏与合规 ──
    guardrail_checks: List[GuardrailCheckResult]
    compliance_flags: List[str]  # 合规标签，如 ["gdpr", "sox", "hipaa"]

    # ── 不可篡改 ──
    content_hash: str          # 本条记录的 SHA256 哈希
    prev_record_hash: str      # 上一条 DecisionRecord 的哈希（链式防篡改）
    signature: str             # 可选：HMAC 签名（用服务端密钥）
```


**DecisionStep 子结构**：

```python
@dataclass
class DecisionStep:
    step_id: int               # 步骤序号（1-based）
    step_type: str             # "llm_inference" | "tool_call" | "user_input" | "system_check" | "final_answer"
    input: str                 # 本步骤输入（脱敏后，截断到 2000 字符）
    reasoning: str             # LLM 推理过程（CoT 输出，截断到 3000 字符）
    output: str                # 本步骤输出（脱敏后，截断到 2000 字符）
    tool_name: str             # 调用的工具名称（step_type=tool_call 时）
    tool_params: str           # 工具参数（脱敏后 JSON，截断到 1000 字符）
    tool_result: str           # 工具返回结果（截断到 2000 字符）
    duration_ms: float         # 本步骤耗时
    model_version: str         # 本步骤使用的模型版本（覆盖 record 级别）
    success: bool              # 本步骤是否成功
    error: str                 # 错误信息（如有）
    cached: bool               # 是否命中缓存
    guardrail_checks: List[GuardrailCheckResult]  # 本步骤的护栏检查结果（Phase 2）
```

**GuardrailCheckResult 子结构**：

```python
@dataclass
class GuardrailCheckResult:
    check_name: str            # 护栏名称
    check_type: str            # "input" | "output" | "tool"
    passed: bool               # 是否通过
    tripwire_triggered: bool   # 是否触发阻断
    reason: str                # 未通过原因
```

**当前痛点**：
- 审计一个 Agent 决策需要 JOIN 4 张表（`react_tool_traces` + `action_audit_logs` + `session_message_log` + `action_audit_logs`），无法一键还原
- 缺少 `step_type` 分类，无法区分 LLM 推理步骤和工具调用步骤
- 护栏检查"做了但没留痕"——`GuardrailResult` 在内存中生成后即丢弃
- `thought` 字段截断到 500 字符，长推理链丢失关键上下文

**验收标准**：
- [ ] `DecisionRecord` dataclass 定义在 `agents/decision_record.py`
- [ ] 包含 `DecisionStep`、`GuardrailCheckResult` 子结构
- [ ] `DecisionRecord` 在 ReAct 循环结束时自动构建
- [ ] 新增 `decision_records` SQLite 表（单表包含所有字段）
- [ ] `GET /audit/records?trace_id=xxx` API 返回完整 DecisionRecord
- [ ] `GET /audit/records?user_id=xxx&date_from=...&date_to=...` API 支持按用户+时间范围查询
- [ ] 20 条单元测试覆盖 DecisionRecord 的构建和查询


### R-AUD02：CoT 推理显式记录

**优先级**：P0（必须）

**描述**：确保每次 LLM 推理的中间思考过程（CoT）被完整记录到 `DecisionStep.reasoning` 中。对使用隐式推理的模型（如 OpenAI o1/o3、DeepSeek-R1），在 prompt 层面要求输出可见的推理摘要。

**当前痛点**：
- `reasoning_content` 被动收集，依赖模型自行输出
- 对于不输出 `reasoning_content` 的模型，trace 中 `thought` 字段为空
- `thought` 字段被硬截断到 500 字符（`base.py:1480`），长推理链被丢弃

**策略**：

| 模型类型 | `reasoning_content` 可用？ | 策略 |
|---------|--------------------------|------|
| DeepSeek-V3/R1（`reasoning_content` 有值） | ✅ | 直接收集，截断到 3000 字符 |
| GPT-4o/Claude（`reasoning_content` 为空） | ❌ | 在 system prompt 中注入 CoT 指令，从 `content` 中解析 `⟨thinking⟩...⟨/thinking⟩` 标签 |
| o1/o3（内部隐式推理，API 不返回） | ❌ | prompt 要求输出 `## 推理摘要` 段落到最终回答中 |

**Prompt 注入示例**（添加到 system prompt）：

```text
## 推理透明度要求

在给出最终回答前，你必须先输出你的推理过程，用以下格式包裹：

⟨thinking⟩
（你的逐步推理过程：你是如何分析这个问题的、考虑了哪些因素、为什么选择这个工具/方法）
⟨/thinking⟩

如果你的模型有内部隐式推理（internal reasoning），请在回答末尾附加 "## 推理摘要" 段落，总结你的关键推理步骤。
```

**验收标准**：
- [ ] `CoTInjectionPolicy` 类实现上述三种策略
- [ ] system prompt 自动注入 CoT 要求
- [ ] `DecisionStep.reasoning` 截断阈值从 500 字符提升到 3000 字符
- [ ] `⟨thinking⟩...⟨/thinking⟩` 标签在最终输出中被过滤（不展示给用户，仅存于 DecisionRecord）
- [ ] 对 DeepSeek-R1 的 `reasoning_content` 有专门的收集逻辑
- [ ] 10 条单元测试覆盖三种策略


### R-AUD03：护栏结果内嵌到 DecisionRecord

**优先级**：P0（必须）

**描述**：将 `Guardrail` 框架的执行结果（`GuardrailResult`）内嵌到 `DecisionRecord.guardrail_checks` 中，形成"护栏执行证据链"。

**当前痛点**：
- `Guardrail.check()` 在 `PreExecutionPipeline` 中执行，结果为内存对象，不持久化
- 护栏拦截了一个危险操作，但审计日志中没有记录"哪个护栏、因为什么原因拦截了"
- 合规审计时无法证明"系统确实执行了安全检查"

**改动范围**：
- `agents/guardrails.py`：`GuardrailResult` 增加序列化方法
- `agents/base.py`：在 `_react_traces.append()` 时同步记录护栏结果
- 不影响现有 `Guardrail` 接口

**验收标准**：
- [ ] `GuardrailResult` 增加 `to_dict()` 方法
- [ ] 每次护栏检查的结果写入当前 `DecisionStep` 或 `DecisionRecord.guardrail_checks`
- [ ] `GET /audit/records/{trace_id}` 的返回中包含 `guardrail_checks` 数组
- [ ] 护栏触发阻断时，审计日志中可追溯到具体护栏名称和原因


### R-AUD04：分级存储（热/温/冷）

**优先级**：P1（重要）

**描述**：根据数据的时间敏感性和访问频率，将 DecisionRecord 分为三级存储：

| 层级 | 时间范围 | 存储介质 | 访问延迟 | 用途 |
|------|---------|---------|---------|------|
| **热存储** | 近 30 天 | SQLite（现有 `docflow.sqlite3`） | < 10ms | 实时监控、问题排查、前端展示 |
| **温存储** | 30 天 - 2 年 | 压缩归档（JSONL.gz + SQLite 元数据索引） | < 500ms | 合规审计、月度/季度审查 |
| **冷存储** | 2 年以上 | WORM 介质或对象存储（S3/MinIO + Object Lock） | < 5s | 法律诉讼、监管检查、长期留痕 |

**数据迁移策略**：
- 热→温：每天凌晨自动扫描 `created_at > 30 天` 的记录，导出为 JSONL.gz，从热存储中删除
- 温→冷：每月自动扫描 `created_at > 2 年` 的记录，上传到 S3/MinIO（带 Object Lock），从温存储中删除索引

**降级策略**：
- 如果未配置 S3/MinIO，冷存储降级为本地压缩归档（`data/audit/cold/`）
- 如果未配置任何温存储路径，温存储降级为热存储的 `audit_archive_status` 标记

**验收标准**：
- [ ] `AuditStorageManager` 类实现三级存储逻辑
- [ ] `AuditStorageManager.migrate_hot_to_warm()` 定时任务（cron 或 asyncio 定时器）
- [ ] `AuditStorageManager.migrate_warm_to_cold()` 定时任务
- [ ] `GET /audit/records` 支持 `?tier=hot|warm|cold` 参数
- [ ] 冷存储查询返回时自动解压
- [ ] 降级模式下系统正常运行（所有数据留在热存储）


### R-AUD05：不可篡改存储

**优先级**：P0（必须）

**描述**：确保审计日志一旦写入就不能被事后修改或删除。采用三层递进策略：

**Layer 1 — 哈希链（SQLite 内建）**：
- 每条 `DecisionRecord` 写入时计算 `content_hash = SHA256(序列化内容)`
- 下一条记录的 `prev_record_hash` 指向上一条的 `content_hash`
- 提供 `/audit/verify-chain?from=xxx&to=yyy` API 验证哈希链完整性

**Layer 2 — WORM 标记（SQLite 表级）**：
- `decision_records` 表的行一旦状态变为 `finalized`（即 ReAct 循环完成），应用层禁止 UPDATE/DELETE
- 在 `DocumentStore` 中增加 `_assert_not_finalized()` 守卫

**Layer 3 — 外部不可变存储（可选，冷存储启用时自动生效）**：
- 冷存储使用 S3 Object Lock（Compliance mode）或 MinIO WORM
- 写入时设置 `RetentionUntilDate`

**验收标准**：
- [ ] `DecisionRecord` 写入时自动计算 `content_hash` 和链式 `prev_record_hash`
- [ ] `GET /audit/verify-chain?from_trace_id=xxx&to_trace_id=yyy` 返回 `{valid: true/false, broken_at: ...}`
- [ ] `decision_records` 表 `finalized` 状态的行禁止 UPDATE/DELETE
- [ ] `PUT /audit/records/{trace_id}` 和 `DELETE /audit/records/{trace_id}` 对 finalized 记录返回 403
- [ ] 15 条单元测试覆盖：正常链、断链检测、防篡改拒绝、链验证


### R-AUD06：审计访问控制与脱敏

**优先级**：P1（重要）

**描述**：对 DecisionRecord 的访问实施严格的权限控制和字段级数据脱敏。

**角色定义**：

| 角色 | 权限 | 可见字段 |
|------|------|---------|
| **普通用户** | 查看自己的 DecisionRecord 摘要 | `trace_id`、`timestamp`、`final_output`、`confidence_score`、`model_version`（不暴露 `reasoning`、`tool_params`、`guardrail_checks`） |
| **审计员** (`auditor`) | 查看完整 DecisionRecord（含脱敏字段） | 全部字段，但 `user_id` 为脱敏后（前4+hash后4）、`tool_params` 中敏感 key 脱敏 |
| **管理员** (`admin`) | 查看全部 DecisionRecord + 哈希链验证 + 导出 | 全部字段（不含脱敏，用于内部调查） |

**脱敏规则**：
- `user_id`：保留前 4 位 + "****" + SHA256 后 4 位（如 `user_****_a3f2`）
- `tool_params`：递归扫描 key 名，匹配 `api_key|token|password|secret|credential` 的值替换为 `***REDACTED***`
- `input` / `output`：不脱敏内容（用户自己的数据），但截断到 2000 字符
- `reasoning`：不脱敏，但仅审计员/管理员可见

**验收标准**：
- [ ] `AuditAccessControl` 类实现三种角色的字段可见性过滤
- [ ] `GET /audit/records/{trace_id}` 根据调用者角色返回不同字段集
- [ ] `_redact_pii()` 函数实现 `user_id` 和敏感参数脱敏
- [ ] 管理员默认获取未脱敏完整记录（通过 `AuditAccessControl._get_role()` 返回 "admin" → `redact=False`），审计员获取脱敏后的完整记录，普通用户仅获取摘要字段
- [ ] 10 条单元测试覆盖三种角色的字段可见性


### R-AUD07：合规标记与导出

**优先级**：P2（建议）

**描述**：支持为 DecisionRecord 打上合规标签，并提供合规审计报告导出功能。

**compliance_flags 标签体系**：

| 标签 | 含义 | 自动/手动 |
|------|------|----------|
| `gdpr` | 涉及 GDPR 管辖的个人数据 | 自动（检测 user_id 属地） |
| `sox` | 涉及 SOX 财务合规 | 手动（管理员标记） |
| `hipaa` | 涉及 HIPAA 医疗数据 | 手动（管理员标记） |
| `pii_detected` | 输出中检测到 PII | 自动（L3 输出过滤检测到 PII 时标记） |
| `human_reviewed` | 已经过人工审核 | 自动（ApprovalLifecycle 完成后标记） |
| `high_risk_tool` | 使用了高风险工具 | 自动（ToolManifest risk_level=high 时标记） |

**导出格式**：
- JSON：完整机器可读格式（用于系统间对接）
- PDF：人类可读审计报告（含时间线、决策链可视化）
- CSV：扁平化表格（用于 Excel 分析）

**验收标准**：
- [ ] `POST /audit/records/{trace_id}/flag` API 支持添加合规标签
- [ ] 自动标记 `high_risk_tool`、`human_reviewed`、`pii_detected`
- [ ] `GET /audit/export?format=json|pdf|csv&date_range=...` API 导出审计报告
- [ ] PDF 导出包含时间线可视化和决策链路图


### R-AUD08：Prompt 层 CoT 注入策略

**优先级**：P0（必须）

**描述**：在 system prompt 中注入 CoT 推理要求，确保即使模型不支持 `reasoning_content` 也能收集推理过程。

**实现方案**：
- 新增 `agents/cot_policy.py`，提供 `CoTInjectionPolicy` 类
- 在 `BaseAgent._build_system_prompt()` 中根据模型类型注入不同的 CoT 要求
- 模型类型从 `ModelConfig.api_type` 和 `reasoning_content` 能力推断

**验收标准**：
- [ ] `CoTInjectionPolicy` 类实现三种策略（native / tag-based / summary-based）
- [ ] system prompt 根据模型类型自动注入 CoT 要求
- [ ] `⟨thinking⟩...⟨/thinking⟩` 在输出中被过滤（通过 `_strip_cot_tags()` 函数）
- [ ] 5 条单元测试覆盖三种策略


## 3. 非功能需求

### NFR-AUD01：性能
- DecisionRecord 构建不增加超过 50ms 的请求延迟
- 哈希计算使用 SHA256（硬件加速），单条记录 < 1ms
- 热存储查询（30 天内）P99 < 50ms

### NFR-AUD02：存储
- 每条 DecisionRecord 序列化后大小 < 100KB（含所有 steps）
- 热存储保留最近 30 天，预估日活 1000 请求 → 热存储 ~3GB
- 温存储 JSONL.gz 压缩比 > 5:1

### NFR-AUD03：安全
- 哈希链基于 SHA256，抗碰撞
- HMAC 签名密钥通过环境变量 `AUDIT_HMAC_SECRET` 注入，不硬编码
- 冷存储 S3 Object Lock Retention 模式，保留期 7 年

### NFR-AUD04：向后兼容
- 现有 `react_tool_traces` 表不删除，保留为原始数据源
- `DecisionRecord` 是 `react_tool_traces` 的聚合视图，不替代
- 现有 `/react/traces` API 保持可用


## 4. 优先级汇总

| 编号 | 需求 | 优先级 | 预计工作量 |
|------|------|--------|-----------|
| R-AUD01 | 统一 DecisionRecord 数据模型 | P0 | 3-4 天 |
| R-AUD02 | CoT 推理显式记录 | P0 | 2-3 天 |
| R-AUD03 | 护栏结果内嵌 | P0 | 1-2 天 |
| R-AUD04 | 分级存储 | P1 | 3-4 天 |
| R-AUD05 | 不可篡改存储 | P0 | 2-3 天 |
| R-AUD06 | 审计访问控制与脱敏 | P1 | 2-3 天 |
| R-AUD07 | 合规标记与导出 | P2 | 2-3 天 |
| R-AUD08 | Prompt 层 CoT 注入 | P0 | 1-2 天 |

**P0 总工作量**：7-10 天（Phase 1: 4-5 + Phase 2: 3-5）
**全部总工作量**：14-20 天（Phase 1+2+3+4: 4-5 + 3-5 + 5-7 + 2-3）

---

## 5. 与受监管行业要求的对照

| 监管要求 | 对应需求 | 说明 |
|---------|---------|------|
| 能够重现 Agent 在特定时间做出特定决策的完整过程 | R-AUD01 + R-AUD02 | DecisionRecord 包含完整的 step-by-step 推理链 |
| 能够证明决策过程符合规定的流程 | R-AUD03 + R-AUD08 | 护栏结果内嵌 + CoT 显式记录 = 流程合规证据 |
| 能够识别和追责错误决策的责任链路 | R-AUD01 + R-AUD05 | trace_id → session_id → user_id 链路 + 不可篡改保证无法事后修改 |
| 审计日志防篡改 | R-AUD05 | SHA256 哈希链 + WORM 标记 + S3 Object Lock |
| 数据分级保留 | R-AUD04 | 热 30 天 / 温 2 年 / 冷 7 年+ |
| 访问控制和数据脱敏 | R-AUD06 | 三角色权限模型 + 字段级 PII 脱敏 |
| 合规报告导出 | R-AUD07 | JSON/PDF/CSV 多格式导出 |
