# DocFlow 数据隐私合规 — 需求规格

版本：v0.1
日期：2026-07-08
状态：草案（待评审）

> 2026-07-28 基线更新：生产权威关系状态现为 MySQL 8.4，SAG/Elasticsearch 是可重建派生层；删除、导出、保留期和审计必须同时覆盖二者。正文 SQLite 引用为旧基线。
关联计划：`doc/plans/DATA_PRIVACY_COMPLIANCE_PLAN.md`
相关文档：
- `doc/requirements/MEMORY_ISOLATION_GDPR_REQUIREMENT.md`（已实施：删除权/软删除/恢复）
- `doc/requirements/GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md`（已定义：R-GD03 输出 PII 扫描）
- `doc/requirements/DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md`
- `bugfix_records/BUSINESS_RISK_AUDIT_2026-06-12.md`（DATA-001/DATA-002 已知缺口）

> 文档定位：定义 DocFlow 在"PII 脱敏 → 数据不出境 → 用户权利 → 加密存储 → 审计脱敏"完整隐私合规链路的缺失项需求、优先级和验收标准。覆盖 GDPR 第 5/15/17/20/25/32 条和 PIPL 第 6/13/38/44-47 条的核心技术要求。
> 与现有文档的关系：`MEMORY_ISOLATION_GDPR_REQUIREMENT.md` 已解决**删除权**（R-MI02）；`GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md` 的 R-GD03 覆盖了输出 PII 扫描的**检测部分**。本文档补齐输入 PII 脱敏、数据不出境、访问权/携带权、加密存储和审计脱敏——形成完整的隐私合规闭环。

---

## 0. 核心原则

Agent 系统的数据隐私挑战比传统 Web 应用更复杂：Agent 会主动访问和处理用户的多种数据——对话内容、工具调用参数、外部数据源内容——这些数据在系统各层流动，任何一个环节的泄露都可能造成隐私事故。

隐私保护需要遵循以下核心原则：

| 原则 | 说明 | 对应法规 |
|------|------|---------|
| **数据最小化** | 只收集和处理完成任务必需的数据 | GDPR Art.5(1)(c), PIPL Art.6 |
| **目的限制** | 数据只用于收集时声明的目的 | GDPR Art.5(1)(b), PIPL Art.6 |
| **存储限制** | 数据只保留必要的时长 | GDPR Art.5(1)(e), PIPL Art.20 |
| **技术实现与法律合规对齐** | 技术措施必须满足 GDPR/PIPL 的具体要求 | GDPR Art.25, PIPL Art.51 |
| **Privacy by Design** | 隐私保护在设计阶段就内建，不事后补救 | GDPR Art.25(1) |
| **纵深防御** | PII 保护覆盖输入→处理→输出全链路，单层防御不可靠 | — |

---

## 1. 需求背景

### 1.1 全量隐私审计结论（2026-07-08）

经对 DocFlow 全量代码的隐私合规审计，各维度完成度如下：

| 隐私维度 | 完成度 | 已有能力 | 关键缺失 |
|----------|--------|---------|---------|
| **删除权（被遗忘权）** | 🟢 85% | `delete_all_for_user()` 统一入口、软删除+恢复、租户级删除 | ⚠️ 向量数据库 embedding 物理删除依赖 ChromaDB 底层，备份介质删除未覆盖 |
| **存储限制（TTL）** | 🟡 60% | Agent 记忆 72h TTL、压缩原文 3600s TTL、陈述性记忆 7d TTL | ❌ 无全局数据保留策略文档、❌ 对话历史无 TTL |
| **审计日志** | 🟡 55% | `ActionAuditLogger` 完整生命周期记录 | ❌ `params_summary` 无字段级 PII 脱敏（DATA-002） |
| **记忆隔离** | 🟢 90% | user_id/tenant_id 强制硬过滤、MemoryScopePolicy | — |
| **PII 检测与脱敏（输入）** | 🔴 0% | 无 | ❌ 无 NER PII 识别、❌ 无脱敏策略（替换/假名化/泛化）、❌ 数据进入 LLM 前无 PII 处理 |
| **PII 检测与脱敏（输出）** | � 80% | `OutputGuard` + `PIIScanner` 已落地：6 类 PII 正则扫描（手机号/身份证/邮箱/银行卡/IP/API Key）、mask/block 双策略、30 条单元测试全部通过。已接入 `/chat` `/chat/stream` `/documents/chat` `/documents/chat/stream` 飞书 webhook 全部 5 个 LLM 入口 | ⚠️ ModerationCheck 需配置外部 API endpoint |
| **数据不出境** | 🔴 0% | 无 | ❌ 无区域化部署架构、❌ 模型路由无境内/境外标签、❌ 工具调用无数据流管控 |
| **用户访问权** | 🔴 0% | 无 | ❌ 无 API 端点查看用户全部数据 |
| **数据携带权** | 🔴 0% | 无 | ❌ 无标准格式数据导出 API |
| **加密存储** | 🔴 5% | 飞书通道 AES-256-CBC 传输加密 | ❌ 落盘数据无加密（DATA-001）、❌ PII 映射表无加密 |
| **数据最小化/目的限制** | 🔴 0% | 无 | ❌ 无数据采集目的声明、❌ 无同意管理 |

### 1.2 当前数据流中的隐私缺口

```text
用户输入
  │
  ├─ [❌ 缺口] PII 明文进入系统，无输入侧识别/脱敏
  │
  ├─ InputGuard.check()              ← L1: 安全过滤（含 harmful/injection 检测）
  │
  ├─ [❌ 缺口] PII 明文传入 LLM API（境外服务器）
  │
  └─ Agent 执行
       ├─ [❌ 缺口] 工具调用参数含 PII 明文，可能传至境外工具服务
       ├─ [❌ 缺口] 工具结果/对话落盘未加密（DATA-001）
       └─ LLM 生成回答
            ├─ CriticAgent.review()  ← L3: 6维审查（含 safety）
            ├─ OutputGuard PIIScanner ← L3: 6 类 PII 扫描+脱敏（mask/block）✅
            ├─ OutputGuard ModerationCheck ← L3: 独立内容安全审核 ✅
            └─ 返回用户
                 ├─ [❌ 缺口] 审计日志 params_summary 无字段级脱敏（DATA-002）
                 └─ [❌ 缺口] 用户无法查看/导出/删除自己的数据（除已实现的删除权外）
```

### 1.3 与现有需求和模块的关系

| 关联需求 / 模块 | 关系 |
|---------|------|
| `MEMORY_ISOLATION_GDPR_REQUIREMENT.md`（R-MI02） | 已实现删除权。本文档不重复，仅引用 |
| `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md`（R-GD03） | 已定义输出 PII 扫描。**OutputGuard + PIIScanner 已落地**（6 类 PII 正则 + mask/block 策略 + 30 tests）。本文档的 R-DP02 直接引用——增加脱敏策略与 R-DP01 共享的 PII 类型定义 |
| `GUARDRAIL_DEFENSE_IN_DEPTH_REQUIREMENT.md`（R-GD01/R-GD02） | L1 InputGuard 已实现。本文档的 R-DP01 是在其**之前**增加 PII 脱敏层 |
| `DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md` | 领域风险分类器。未来可与 PII 脱敏共享 NER 基础设施 |
| `core/model_registry.py`（ModelRegistry） | 已有 `tags` 字段。R-DP03 利用该字段增加 `region:cn` 等境内标签 |
| `core/tenant_runtime.py`（TenantRuntimeConfig） | 已有 `allowed_models`。R-DP03 扩展为支持境内模型约束 |
| `mcp/action_audit.py`（ActionAuditLogger） | R-DP07 增加字段级 PII 脱敏 |
| `bugfix_records/BUSINESS_RISK_AUDIT_2026-06-12.md` | DATA-001（落盘加密）、DATA-002（审计脱敏）——本文档将其正式化为 R-DP06/R-DP07 |
| `memory/conversation_memory.py`（MemoryManager） | R-DP04/R-DP05 基于现有 `get_context()` 等接口构建访问/导出 API |

---

## 2. 需求列表

### R-DP01：输入 PII 检测与脱敏（Input PII Sanitizer）

**优先级**：P0（必须）

**描述**：在用户输入进入 LLM 推理或工具调用之前，用 NER 模型 + 正则规则识别并脱敏 PII 实体。脱敏必须在数据进入任何外部服务（LLM API、工具调用）之前完成。脱敏映射表本身也是敏感数据，需要加密存储。

**PII 类型覆盖**（中英文）：

| PII 类型 | 检测方式 | 示例 |
|----------|---------|------|
| 姓名（中文） | NER 模型 | 张三 → `[PERSON_1]` |
| 姓名（英文） | NER 模型 | John Smith → `[PERSON_1]` |
| 手机号（中国大陆） | 正则 | 13812345678 → `[PHONE_1]` |
| 身份证号（中国大陆） | 正则 + 校验位 | 330102199001011234 → `[ID_CARD_1]` |
| 银行卡号 | 正则 + Luhn 校验 | 6222021234567890 → `[BANK_CARD_1]` |
| 电子邮箱 | 正则 | user@example.com → `[EMAIL_1]` |
| 地址（中文） | NER 模型 | 北京市海淀区xx路xx号 → `[ADDRESS_1]` |
| IP 地址 | 正则 | 192.168.1.1 → `[IP_ADDRESS_1]` |
| API Key / Token | 正则 | sk-xxx → `[API_KEY_1]` |
| 医疗记录号 | 正则（可配置） | MRN-12345678 → `[MEDICAL_ID_1]` |

**脱敏策略**（通过环境变量 `PII_SANITIZE_STRATEGY` 配置）：

| 策略 | 说明 | 适用场景 |
|------|------|---------|
| `substitution` | 用类型占位符替换（如 `[PHONE_1]`），不可逆 | 不需要还原，只需隐藏原始值 |
| `pseudonymization` | 用一致的假名替换（同一手机号始终替换为同一假名），可逆（通过加密映射表） | 需要追踪同一实体，处理后可以映射回原值 |
| `generalization` | 精确值替换为范围（如 "35岁" → "30-40岁"） | 统计分析场景 |

默认策略：`substitution`（最安全，不可逆）。

**用户故事**：
- 作为系统，当用户输入中包含手机号 `13812345678` 时，我应在 LLM 调用前将其替换为 `[PHONE_abc123]`，确保 LLM 提供商永远不会看到真实手机号。
- 作为系统管理员，PII 脱敏映射表应使用 AES-256-GCM 加密存储，且设置 24 小时 TTL。

**设计约束**：
- NER 模型延迟 < 200ms，正则扫描 < 5ms，总延迟 < 300ms（与基准测试目标一致）
- 脱敏必须在 InputGuard 之前执行（先脱敏再安全检查，避免敏感词误判 PII 占位符）
- NER 模型使用轻量中文模型（如 `bert-base-chinese-ner` 或项目已有 embedding 基础设施）
- 映射表加密密钥通过环境变量 `PII_MAPPING_ENCRYPTION_KEY` 注入
- 无 NER 模型可用时降级为纯正则模式（覆盖手机号/身份证/邮箱/银行卡/IP/API Key）

**验收标准**：
- [ ] 新建 `core/pii_sanitizer.py`，包含 `PIISanitizer` 类、`PIISanitizeResult` 数据类、`PIIEntity` 数据类
- [ ] `PIIEntity` 包含：`type`、`original_text`、`placeholder`、`start_pos`、`end_pos`、`confidence`
- [ ] `PIISanitizeResult` 包含：`sanitized_text`、`entities: List[PIIEntity]`、`mapping_id`（映射表 key）
- [ ] `PIISanitizer.sanitize(text)` 方法：正则扫描 → NER 扫描 → 去重合并 → 替换 → 存储映射表
- [ ] `PIISanitizer.restore(sanitized_text, mapping_id)` 方法：从加密映射表恢复原始文本
- [ ] 三种脱敏策略均可通过 `PII_SANITIZE_STRATEGY` 切换
- [ ] 映射表使用 AES-256-GCM 加密，存储于 Redis（key 格式 `pii_map:{mapping_id}`，TTL 24h）
- [ ] 在 `api/main.py` 中，`chat()`、`_stream_chat()`、`_document_chat_impl()` 入口处，在 `InputGuard.check()` **之前**调用 `PIISanitizer.sanitize()`
- [ ] 单元测试覆盖所有 10 种 PII 类型 + 三种脱敏策略 + 加密映射表读写 + NER 降级场景
- [ ] 延迟基准测试：10KB 文本 < 300ms

---

### R-DP02：LLM 输出 PII 扫描与脱敏（Output PII Scanner）

**优先级**：P0（必须）

**描述**：LLM 可能在回答中无意间输出 PII（从训练数据记住的信息，或从工具调用结果中提取的信息）。需要对 LLM 输出做与 R-DP01 同等强度的 PII 扫描，检测到 PII 后按策略处理。

**与 R-GD03 的关系**：
- R-GD03 已定义了 `OutputGuard`、`PIIScanFinding` 和 `OutputGuardResult` 的数据结构
- 本需求在此基础上增加：
  - 与 R-DP01 共享同一套 PII 类型定义和正则规则（避免两套规则不一致）
  - 输出侧特有脱敏策略（`mask` 部分遮蔽，如 `138****1234`，因为输出是要给用户看的）
  - 与 R-DP01 共享 NER 模型实例（减少资源占用）

**输出侧脱敏策略**（与输入侧不同——输出是给用户看的，不能用占位符）：

| 策略 | 说明 | 示例 |
|------|------|------|
| `mask` | 部分遮蔽（保留首尾少量字符） | `138****1234`、`3301**********1234`、`u***@domain.com` |
| `redact` | 完全移除，替换为 `[已隐藏]` | `[已隐藏]` |
| `block` | 检测到 PII 时拒绝返回整个回答 | 返回 "回答中包含敏感信息，已被拦截" |

默认策略：`mask`。

**用户故事**：
- 作为用户，当 Agent 从文档中提取并输出了我的身份证号时，系统应自动将其遮蔽为 `3301**********1234` 后再展示。
- 作为安全管理员，PII 扫描应独立于 LLM 自审（CriticAgent），使用确定性正则规则，零假阴性。

**设计约束**：
- 输出 PII 扫描在 CriticAgent 审查**之后**、SSE 流式输出**之前**执行
- 与 R-DP01 共享 PII 正则规则和 NER 模型实例
- 处理策略通过 `OUTPUT_GUARD_PII_POLICY` 环境变量配置（默认 `mask`）

**验收标准**：
- [ ] 在 `core/output_guard.py` 中实现 `PIIScanner` 类（引用 R-DP01 的 PII 规则定义）
- [ ] `PIIScanner.scan(text)` → `List[PIIScanFinding]`
- [ ] `PIIScanner.mask(text, findings)` → `str`（部分遮蔽）
- [ ] `PIIScanner.redact(text, findings)` → `str`（完全移除）
- [ ] 在 `_document_chat_impl()` 和 `_stream_chat()` 的响应构建处调用 `OutputGuard.check()`
- [ ] SSE 流式场景：先累积完整响应，扫描后再逐 chunk 返回（或先扫描再流式输出，用缓冲区）
- [ ] 扫描发现 PII 时记录到 `ActionAuditLogger`（`audit_type="output_guard_pii"`）
- [ ] 单元测试覆盖：mask/redact/block 三种策略、多 PII 混合文本、边界情况（无 PII、全 PII、PII 跨 chunk）

---

### R-DP03：数据不出境架构（Data Residency）

**优先级**：P1（重要）

**描述**：中国 PIPL、欧盟 GDPR 等法规对数据跨境传输有严格限制。Agent 系统中，用户对话数据可能通过 LLM API 调用和工具调用传输到境外服务器。需要在架构层面实现数据不出境的管控。

**三个核心控制点**：

1. **模型路由境内标签**：`ModelRegistry` 的 `ModelConfig` 增加 `region` 字段（`cn`/`eu`/`global`），敏感数据自动路由到境内模型
2. **工具调用数据流管控**：工具注册时声明 `data_region`，对每个工具调用评估数据传输是否合规
3. **区域化部署支持**：通过环境变量 `DOCFLOW_DATA_REGION` 声明当前部署区域

**用户故事**：
- 作为系统管理员，当配置了境内模型（如 Qwen/GLM 的境内节点）后，含 PII 的请求应自动路由到境内模型而非 DeepSeek/OpenAI 的境外 API。
- 作为合规官，每个工具调用应可审计其数据处理位置，禁止将个人数据传递给境外部署的工具服务。

**设计约束**：
- 不强制要求用户部署境内模型——无境内模型可用时记录告警但放行（fail-open + audit）
- 模型路由决策记录到 `route_trace`
- 工具 `data_region` 默认为 `global`，需显式配置为境内

**验收标准**：
- [ ] `ModelConfig` 新增 `region: str = "global"` 字段
- [ ] `ModelRegistry` 新增 `get_domestic_models()` 方法，返回 `region="cn"` 的模型列表
- [ ] `ModelRegistry` 新增 `get_model_by_region(region)` 方法
- [ ] 环境变量 `DOCFLOW_DATA_REGION` 支持 `cn`（中国）、`eu`（欧盟）、`global`（无限制）
- [ ] `TenantRuntimeConfig` 新增 `require_domestic_model: bool = False` 字段
- [ ] `ProviderRouter` 新增 `route_by_region()` 方法：当输入含 PII（已被 R-DP01 标记）或租户要求境内模型时，优先选择 `region="cn"` 的模型
- [ ] `ToolManifest` / `ToolSpec` 新增 `data_region: str = "global"` 字段
- [ ] `PreExecutionPipeline` 在工具调用前检查 `data_region`：若 `DOCFLOW_DATA_REGION=cn` 且工具 `data_region=global` 且参数含 PII，则拒绝调用并记录审计
- [ ] `route_trace` 新增 `data_region` 字段，记录每次 LLM 调用和工具调用的数据地域
- [ ] 文档：`.env.example` 增加 `DOCFLOW_DATA_REGION` 和模型 `region` 配置示例
- [ ] 单元测试：境内模型路由、工具数据地域拦截、无境内模型降级

---

### R-DP04：用户访问权 API（Right of Access）

**优先级**：P1（重要）

**描述**：GDPR 第 15 条和 PIPL 第 44 条赋予用户访问自己数据的权利。需要提供 API 端点让用户查看系统存储的关于自己的所有数据。

**可访问的数据范围**：

| 数据类型 | 存储位置 | 访问接口 |
|----------|---------|---------|
| 对话历史 | SQLite `session_log` | `GET /api/user/{user_id}/conversations` |
| 短期记忆 | Redis `stm:{user_id}:*` | `GET /api/user/{user_id}/memory/short-term` |
| Agent 长期记忆 | ChromaDB `agent_memory` | `GET /api/user/{user_id}/memory/agent` |
| 用户偏好 | Redis `dm:user:{user_id}:pref:*` | `GET /api/user/{user_id}/preferences` |
| 陈述性事实 | Redis `dm:user:{user_id}:fact:*` | `GET /api/user/{user_id}/facts` |
| 用户画像 | ChromaDB `user_profile` | `GET /api/user/{user_id}/profile` |
| 工具调用审计 | SQLite `action_audit_logs` | `GET /api/user/{user_id}/audit-log` |

**用户故事**：
- 作为用户，我可以通过 API 查看 DocFlow 存储的关于我的所有数据，包括对话历史、记忆、偏好和决策记录。
- 作为管理员，我可以通过 admin API 查看任何用户的数据（用于处理用户请求）。

**设计约束**：
- 所有访问 API 返回的 PII 必须脱敏（通过 R-DP02 的 mask 策略）
- 访问 API 必须鉴权（`require_user` 或 `require_admin`）
- 支持分页（大数据量场景）
- 响应延迟 < 2s

**验收标准**：
- [ ] 新建 `api/data_access.py`，包含 `get_user_conversations()`、`get_user_memory()`、`get_user_preferences()` 等端点
- [ ] `GET /api/user/{user_id}/data/summary` — 返回各数据类型的统计摘要（记录数、存储量、最早/最晚时间）
- [ ] `GET /api/user/{user_id}/conversations?page=1&size=20` — 分页返回对话历史（PII 已脱敏）
- [ ] `GET /api/user/{user_id}/memory/agent?query=&top_k=10` — 返回 Agent 长期记忆（PII 已脱敏）
- [ ] `GET /api/user/{user_id}/preferences` — 返回用户偏好（无需脱敏，偏好本身不含 PII）
- [ ] `GET /api/user/{user_id}/audit-log?page=1&size=50` — 分页返回审计日志（PII 已脱敏，见 R-DP07）
- [ ] 所有端点通过 `Principal` 鉴权：普通用户只能访问自己的数据，admin 可以访问任何用户
- [ ] 单元测试覆盖：鉴权拒绝、分页边界、空数据、PII 脱敏验证

---

### R-DP05：数据携带权 API（Right to Portability）

**优先级**：P2（增强）

**描述**：GDPR 第 20 条和 PIPL 第 45 条赋予用户以结构化、通用、机器可读格式导出自己数据的权利。需要提供标准格式的导出 API。

**导出格式**：

| 数据类型 | 导出格式 | 说明 |
|----------|---------|------|
| 对话历史 | JSON Lines（`.jsonl`） | 每条对话一行 JSON，含时间戳、角色、内容（脱敏后） |
| Agent 记忆 | JSON（`.json`） | 结构化数组，含元数据 |
| 用户偏好 | JSON（`.json`） | 键值对 |
| 完整导出 | ZIP（`.zip`） | 包含以上所有文件的 ZIP 压缩包 |

**用户故事**：
- 作为用户，我可以通过 API 将我的全部对话历史和偏好导出为一个 ZIP 文件，方便迁移到其他平台。
- 作为系统，导出操作应异步执行（大数据量时不阻塞），完成后通知用户下载。

**设计约束**：
- 导出内容中 PII 已脱敏（通过 R-DP02 的 mask 策略）
- 导出请求异步执行，返回 `task_id` 供查询进度
- 导出文件 24 小时后自动删除
- 导出操作记录审计日志

**验收标准**：
- [ ] `POST /api/user/{user_id}/export` — 发起异步导出，返回 `{"task_id": "...", "status": "processing"}`
- [ ] `GET /api/user/{user_id}/export/{task_id}/status` — 查询导出进度
- [ ] `GET /api/user/{user_id}/export/{task_id}/download` — 下载导出文件（ZIP）
- [ ] 导出文件 24h TTL（定时清理）
- [ ] 单元测试：导出内容完整性、PII 脱敏、文件 TTL 清理

---

### R-DP06：敏感数据加密存储（Encryption at Rest）

**优先级**：P1（重要）

**描述**：根据 GDPR 第 32 条和 PIPL 第 51 条，需要采取适当的技术措施保护个人数据安全。当前已知缺口（DATA-001）：工具结果落盘、对话历史落盘和上下文压缩持久化内容未加密。

**加密范围**：

| 数据 | 存储位置 | 加密方式 | 密钥管理 |
|------|---------|---------|---------|
| PII 脱敏映射表 | Redis | AES-256-GCM（R-DP01 已要求） | 环境变量 `PII_MAPPING_ENCRYPTION_KEY` |
| 工具调用结果 | `tool_result_store`（SQLite） | AES-256-GCM 字段级加密 | 环境变量 `DOCFLOW_DATA_ENCRYPTION_KEY` |
| 会话日志（含对话内容） | SQLite `session_log` | SQLCipher 或 AES-256-GCM 字段级加密 | 同上 |
| 上下文压缩持久化 | `compressed_origin_store` | AES-256-GCM | 同上 |

**用户故事**：
- 作为安全管理员，即使数据库文件被非法访问，对话内容和 PII 映射表也无法被读取。
- 作为运维，加密密钥支持通过环境变量注入，便于密钥轮换。

**设计约束**：
- 使用 AES-256-GCM（认证加密，防篡改）
- 加密密钥通过环境变量注入（`DOCFLOW_DATA_ENCRYPTION_KEY`），不硬编码
- 加密对上层调用透明——`ToolResultStore`、`SessionLog` 内部完成加解密
- 支持通过 `DOCFLOW_ENCRYPTION_ENABLED` 开关（默认关闭以兼容现有部署，生产环境必须开启）

**验收标准**：
- [ ] `core/encryption.py` 新建，提供 `encrypt_aes_gcm(plaintext, key)` / `decrypt_aes_gcm(ciphertext, key)` 方法
- [ ] `mcp/tool_result_store.py` 存储时加密 `params` 和 `observation` 字段
- [ ] `memory/session_log.py` 存储时加密 `content` 字段
- [ ] `core/compressed_origin_store.py` 存储时加密压缩后的内容
- [ ] 加密开关 `DOCFLOW_ENCRYPTION_ENABLED`（默认 `0`，生产设为 `1`）
- [ ] 单元测试：加密/解密往返、错误密钥解密失败、开关关闭时不加密

---

### R-DP07：审计日志 PII 字段级脱敏（Audit Log PII Masking）

**优先级**：P1（重要）

**描述**：当前 `ActionAuditLogger.record()` 将完整 `params` JSON 截断到 1000 字符后写入 `params_summary`，但没有字段级 PII 脱敏（DATA-002）。如果工具参数包含手机号、身份证号等 PII，这些信息会以明文写入审计日志——这与"审计日志本身不引入新的隐私风险"的安全原则相悖。

**用户故事**：
- 作为安全管理员，审计日志中不应该出现任何明文 PII——工具参数中的手机号和身份证号应在写入前脱敏为 `138****1234` 格式。
- 作为合规官，审计日志的脱敏策略应与输出 PII 策略（R-DP02）一致。

**设计约束**：
- 复用 R-DP02 的 `PIIScanner.mask()` 方法
- 脱敏在 SQL INSERT 之前执行，不在查询时执行（防止原始值落盘）
- 审计日志脱敏不能影响审计追溯能力——脱敏后的值仍需具备可辨识性（mask 而非 redact）

**验收标准**：
- [ ] `ActionAuditLogger.record()` 对 `params` 中的每个字符串值执行 `PIIScanner.mask()`
- [ ] `ActionAuditLogger.record()` 对 `result_summary` 同样执行 PII 扫描
- [ ] 新增日志级别：原始值（仅内存，不落盘）vs 脱敏值（落盘）——脱敏日志中记录 `"pii_masked": true`
- [ ] 环境变量 `AUDIT_LOG_PII_MASK_ENABLED`（默认 `1`）
- [ ] 单元测试：参数含手机号/身份证 → 审计日志中已脱敏、纯文本参数 → 审计日志中不变

---

### R-DP08：数据最小化与目的限制（Data Minimization & Purpose Limitation）

**优先级**：P2（增强）

**描述**：GDPR 第 5(1)(c) 条和 PIPL 第 6 条要求只收集和处理完成任务必需的数据，且数据只用于收集时声明的目的。需要在系统层面建立数据采集目的声明和最小化检查机制。

**核心能力**：
1. **数据采集目的注册**：每个数据采集点声明目的、法律依据和保留期限
2. **最小化检查**：新增数据采集点时自动检查是否必需
3. **目的兼容性检查**：数据复用时检查新用途是否与原目的兼容

**用户故事**：
- 作为合规官，我可以查看系统中所有数据采集点的目的声明、法律依据和保留期限。
- 作为开发者，当我新增一个数据采集点时，系统会提示我声明采集目的和保留期限。

**设计约束**：
- 本期只实现目的声明机制（YAML 配置 + API 查询），不实现自动阻止
- 日后可扩展为强制执行

**验收标准**：
- [ ] 新建 `config/data_purposes.yaml`，声明所有数据采集点的目的
- [ ] `GET /api/admin/data-purposes` — 返回数据目的清单
- [ ] 数据目的清单包含：`data_type`、`purpose`、`legal_basis`、`retention_period`、`collector_module`
- [ ] 新建 `core/data_minimization.py`，提供 `register_purpose()` 和 `validate_purpose()` 方法
- [ ] 在现有关键数据采集点（对话记录、Agent 记忆、用户偏好）调用 `register_purpose()` 进行自声明
- [ ] 单元测试：目的注册、查询、重复注册检测

---

## 3. 需求优先级汇总

| 优先级 | 需求编号 | 需求名称 | 工作量估计 |
|--------|---------|---------|-----------|
| **P0** | R-DP01 | 输入 PII 检测与脱敏 | 3d |
| **P0** | R-DP02 | LLM 输出 PII 扫描与脱敏 | 2d（与 R-DP01 共享规则） |
| **P1** | R-DP03 | 数据不出境架构 | 2d |
| **P1** | R-DP04 | 用户访问权 API | 1.5d |
| **P1** | R-DP06 | 敏感数据加密存储 | 2d |
| **P1** | R-DP07 | 审计日志 PII 字段级脱敏 | 0.5d（复用 R-DP02） |
| **P2** | R-DP05 | 数据携带权 API | 1.5d |
| **P2** | R-DP08 | 数据最小化与目的限制 | 1d |

> 总工作量：约 13.5 人天。建议分两期交付：第一期（P0+P1，约 11d），第二期（P2，约 2.5d）。

---

## 4. 与其他需求的接口约定

### 4.1 与 R-GD03（输出 PII 扫描）的接口

```
R-DP02 的 PIIScanner
  ├── 共享 R-DP01 的 PII_TYPE_PATTERNS（正则规则集）
  ├── 共享 R-DP01 的 NER 模型实例（单例）
  ├── 输出到 OutputGuardResult.pii_findings: List[PIIScanFinding]（R-GD03 定义的数据结构）
  └── 输出到 OutputGuardResult.sanitized_text: Optional[str]（R-GD03 定义的字段）
```

### 4.2 与 R-MI02（GDPR 删除）的接口

```
R-DP01 的 PII 映射表
  └── delete_all_for_user() 调用时，同时清理 pii_map:{mapping_id}:* 键
```

### 4.3 与 ModelRegistry 的接口

```
R-DP03 的 region 字段
  └── ModelConfig.region: str = "global"  ← 新增字段
  └── MODELS 环境变量格式扩展: name:provider:model_id:cost:caps:tokens:region
```

---

## 5. 验收总清单

- [ ] R-DP01：输入 PII 检测与脱敏上线，10 种 PII 类型全覆盖
- [ ] R-DP02：输出 PII 扫描与脱敏上线，与 R-DP01 共享规则
- [ ] R-DP03：模型路由支持境内/境外标签，工具调用数据地域管控
- [ ] R-DP04：用户可通过 API 查看自己的全部数据
- [ ] R-DP05：用户可通过 API 导出数据为 JSON/ZIP 格式
- [ ] R-DP06：落盘敏感数据加密存储
- [ ] R-DP07：审计日志中 PII 已脱敏
- [ ] R-DP08：数据采集目的声明机制就绪
- [ ] 全量回归测试通过（不破坏现有功能）
- [ ] 新增专项测试 ≥ 60 条
