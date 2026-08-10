# DocFlow 可插拔工具系统完善 — 需求规格

日期：2026-06-27

> 文档定位：对照业界可插拔工具系统五大原则（统一接口契约、注册与发现、运行时解耦、元数据驱动选择、观测与治理），对 DocFlow 当前工具系统进行逐项差距分析，产出补齐需求。
> 何时阅读：需要了解 DocFlow 工具系统在"可插拔性"方面已做到什么程度、还有什么短板时阅读。
> 不负责：不展开技术实现细节；实施方案看 `../plans/PLUGGABLE_TOOL_SYSTEM_PLAN.md`。
> 前置分析：2026-06-27 对话中对 `mcp/tool_manager.py`、`mcp/tool_spec.py`、`mcp/tool_manifest.py`、`mcp/tool_router.py`、`mcp/action_audit.py`、`mcp/mcp_registry.py`、`agents/skill_scanner.py`、`agents/orchestrator.py`、`monitor/performance_monitor.py` 等模块的代码级审查。
> 实施状态：✅ 已完成（2026-06-27），详见 `../plans/PLUGGABLE_TOOL_SYSTEM_PLAN.md` §2.1。

---

## 1. 需求背景

### 1.1 可插拔工具系统的五大原则

一个成熟的可插拔工具系统应满足以下五条原则（依赖倒置在 Agent 系统中的经典应用）：

| # | 原则 | 核心要求 |
|---|------|---------|
| P1 | 统一接口契约 | 每个工具遵守统一的输入输出规范：名称、描述、参数 schema、返回结构、错误结构、权限元数据 |
| P2 | 注册与发现机制 | 工具不写死在核心逻辑里，通过 registry / 配置中心 / 插件机制动态注册；系统知道有哪些工具、适用场景、依赖条件、版本信息 |
| P3 | 运行时解耦 | Agent 只依赖抽象接口不依赖具体实现；底层可从 HTTP API 换成 SDK，本地函数换成远程服务，不改上层规划逻辑 |
| P4 | 元数据驱动选择 | 工具暴露成本、风险、幂等性、权限级别、可并行性、适用域等元数据，帮助调度器合理选工具 |
| P5 | 观测与治理 | 支持 trace、日志、成功率统计、延迟分析、错误分类、灰度发布、版本回滚 |

### 1.2 对照分析结论

经对 DocFlow 工具系统全链路代码审查，五大原则的现状总结如下：

| 原则 | 状态 | 核心实现 | 缺口 |
|------|------|---------|------|
| P1 统一接口契约 | ✅ 已实现 | `Tool` dataclass + `ToolSpec` 声明式规格 + `ToolManifest` 权限元数据 | 无明显缺口 |
| P2 注册与发现 | ✅ 已实现 | 代码注册 + JSON 配置 + MCP 动态发现 + Skill 扫描，四种机制并存 | 缺少显式环境 profile（dev/staging/prod 自动切换不同工具集） |
| P3 运行时解耦 | ✅ 已实现 | Agent → ToolManager(抽象) → Tool(抽象) → handler(Callable)，三层解耦 | 无明显缺口 |
| P4 元数据驱动选择 | ⚠️ 较好 | `ToolManifest` 10 个元数据维度 + `ToolRouter` 确定性预过滤 | 缺少幂等性元数据字段；工具级版本号未纳入 `Tool` 数据结构 |
| P5 观测与治理 | ⚠️ 较好 | 审计日志 + 熔断器 + Prometheus + 异常检测 + 降级 + Prompt 实验分流 | 缺少工具级版本管理与灰度发布；缺少环境 profile 驱动的工具集切换 |

### 1.3 当前工具系统架构总览

```text
┌─────────────────────────────────────────────────────────────────┐
│                      Agent Layer                                │
│  BaseAgent._tool_manager (抽象引用)                              │
│  ├─ get_function_definitions_for_agent(agent_type, context)     │
│  │   → Agent 白名单过滤 + Skill 约束 + Manifest 鉴权 + Tenant    │
│  └─ tool_manager.call(name, params, context)                    │
├─────────────────────────────────────────────────────────────────┤
│                   Tool Management Layer                          │
│  MCPToolManager                                                  │
│  ├─ _tools: Dict[str, Tool]          ← 代码注册 (register)      │
│  ├─ _mcp_tool_index: Dict[str, MCPProxyRecord]  ← MCP 动态发现  │
│  ├─ ToolRouter (预过滤)               ← 元数据驱动选择            │
│  ├─ CircuitBreaker (熔断)             ← 观测/治理               │
│  ├─ ActionAuditLogger (审计)          ← 观测/治理               │
│  └─ TTL Cache + Fallback              ← 健壮性                  │
├─────────────────────────────────────────────────────────────────┤
│                    Tool Definition Layer                         │
│  Tool (dataclass)                                                │
│  ├─ name, description, handler, schema, output_schema           │
│  ├─ category, tags, cache_ttl, timeout_s, max_retries           │
│  ├─ supports_rerank, fallback                                   │
│  ├─ manifest: ToolManifest (不可变)                              │
│  │   ├─ tool_name, category, read_write, risk_level             │
│  │   ├─ requires_approval, concurrency_safe                     │
│  │   ├─ allowed_agents, allowed_channels                        │
│  │   ├─ allowed_permission_levels, gateway_exposed              │
│  │   └─ (缺失: idempotent)                                      │
│  ├─ version (缺失)                                               │
│  ├─ stats: ToolStats (total/success/failed/latency)             │
│  └─ breaker: CircuitBreaker (三态)                               │
├─────────────────────────────────────────────────────────────────┤
│                   External Integration Layer                     │
│  MCPServerRegistry → config/mcp_servers.json                     │
│  DocFlowMCPClient → stdio / streamable_http                     │
│  SkillScanner → skills/*/SKILL.md (YAML frontmatter + Markdown) │
└─────────────────────────────────────────────────────────────────┘
```

---

## 2. 需求列表

### R-PTS01：环境 Profile 驱动的工具集切换

**优先级**：P1（应该）

**描述**：当前工具加载依赖多个零散环境变量（`MCP_ENABLED`、`SKILL_LOADING_ENABLED` 等）和单一 `mcp_servers.json` 配置。缺少"一个环境变量切换整套工具集"的能力。典型场景：开发环境加载 mock 工具和本地 Skill，生产环境只加载审计过的 MCP server 和稳定 Skill。

**当前痛点**：
- 切换环境需要手动改 5+ 个环境变量和 JSON 配置文件
- 没有 dev / staging / production 的显式 profile 概念
- 测试环境和生产环境使用同一份 `mcp_servers.json`，容易误配置

**需求详情**：
1. 定义 `DOCFLOW_ENV` 环境变量（dev / staging / production），默认 `production`
2. 支持按 profile 加载不同配置文件：`mcp_servers.{env}.json`、`skill_config.{env}.json`
3. 若 profile 特定文件不存在，回退到默认文件
4. 生产环境强制关闭 MCP ad-hoc 命令（`MCP_ALLOW_ADHOC_COMMANDS` 强制为 false）
5. 开发环境默认启用更多调试工具和 mock server

**验收标准**：
- 设置 `DOCFLOW_ENV=dev` 后启动，自动加载 `mcp_servers.dev.json`（含 mock server），`MCP_ALLOW_ADHOC_COMMANDS=true`
- 设置 `DOCFLOW_ENV=production` 后启动，仅加载 `mcp_servers.json`（不含 mock），`MCP_ALLOW_ADHOC_COMMANDS=false` 且不可被环境变量覆盖
- profile 切换不需要修改代码

---

### R-PTS02：工具幂等性元数据

**优先级**：P2（可以）

**描述**：`ToolManifest` 当前包含 `read_write`（read/write）和 `concurrency_safe` 字段，但没有显式的 `idempotent` 字段。幂等性是调度器做安全重试、并发执行决策的关键元数据。虽然"只读工具通常幂等"可以推断，但部分只读工具有副作用（如触发 webhook 的查询），显式标注更可靠。

**当前痛点**：
- `CircuitBreaker` 重试时不区分幂等/非幂等操作
- `partition_tool_calls()` 仅基于 `concurrency_safe` 做并发分批，不利用幂等性信息
- 工程师注册新工具时没有明确的幂等性标注规范

**需求详情**：
1. `ToolManifest` 新增 `idempotent: bool` 字段，默认值取决于 `read_write`（read→True, write→False）
2. `Tool` 数据类新增 `idempotent` 属性，从 manifest 派生
3. `CircuitBreaker` 在 HALF_OPEN 探测状态时，优先选择幂等工具作为探测请求
4. `partition_tool_calls()` 优化：幂等 + concurrency_safe 的工具可以更激进的并发策略
5. 现有所有 `DEFAULT_TOOL_MANIFESTS` 中的条目补充 `idempotent` 声明

**验收标准**：
- 所有已注册工具的 manifest 包含 `idempotent` 字段
- `list_skills()` API 返回中可看到每个工具的幂等性标注
- 非幂等写操作（如 `write_document`、`edit_document`）的 `idempotent` 为 false

---

### R-PTS03：工具版本管理与灰度发布

**优先级**：P2（可以）

**描述**：当前系统缺少工具级版本管理。当需要升级某个工具的行为（如更换底层实现、调整参数 schema）时，只能直接替换，无法灰度切换或快速回滚。Prompt 已有版本管理和 A/B 实验能力，工具应具备同等治理能力。

**当前痛点**：
- 工具升级是"硬切换"，无法逐步放量
- 出问题时无法快速回滚到上一个工具版本
- 同一个工具名只能有一个 handler，无法同时运行 v1 和 v2
- Skill 系统有 `version` 字段，但 `Tool` 数据结构没有

**需求详情**：
1. `Tool` 数据类新增 `version: str = "0.0.0"` 字段
2. `MCPToolManager` 支持同名的多版本工具共存，通过 `name@version` 或最新版本调用
3. `get_function_definitions_for_agent()` 支持按版本选择暴露哪些工具
4. 版本切换通过环境变量或配置中心控制，不重启服务即可切换（热更新）
5. 灰度发布：通过 `PromptExperimentManager` 相同机制，按 user_id hash 将部分流量路由到新版工具

**验收标准**：
- 可注册 `my_tool@1.0.0` 和 `my_tool@1.1.0` 两个版本
- 环境变量 `TOOL_VERSION_my_tool=1.0.0` 可指定使用的版本
- 版本切换不重启服务（通过 `MCPServerRegistry.reload()` 同类机制）
- 灰度流量路由可配置

---

### R-PTS04：工具开发者指南

**优先级**：P2（可以）

**描述**：当前缺少面向新开发者的工具系统上手文档。虽然有 `TECHNICAL_MANUAL.md` 和 `ARCHITECTURE.md`，但没有专门描述"如何新增一个工具"、"工具注册的几种方式及其适用场景"、"如何在 dev 环境调试工具"的操作手册。此文档独立于具体需求，可作为新人 onboarding 的必读材料。

**需求详情**：
1. 在 `doc/` 下新增 `TOOL_DEVELOPER_GUIDE.md`，内容包括：
   - 工具注册的 4 种方式（代码直接注册、ToolSpec 声明式、MCP 外部接入、Skill 包装）及选择指南
   - 如何定义 `ToolManifest` 各字段
   - 如何为工具编写测试（参考 `tests/test_mcp_agent_refresh.py`）
   - 如何在 dev 环境调试 MCP 工具
   - 工具元数据填写规范（description、tags、category、risk_level、idempotent 等）
2. `README.md` 补充指向该文档的链接

**验收标准**：
- 新开发者按照文档可在 10 分钟内新增一个本地工具并验证可用
- 文档覆盖所有 4 种注册方式
- 文档包含可复制粘贴运行的代码示例

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 预估工时 | 依赖 |
|------|------|--------|---------|------|
| R-PTS01 | 环境 Profile 驱动的工具集切换 | P1 | 1-2d | 无 |
| R-PTS02 | 工具幂等性元数据 | P2 | 0.5-1d | 无 |
| R-PTS03 | 工具版本管理与灰度发布 | P2 | 2-3d | R-PTS01（共用 profile 切换机制） |
| R-PTS04 | 工具开发者指南 | P2 | 0.5d | 无 |

---

## 4. 不改的范围

以下内容经审查已达标，不纳入本次需求：

| 项目 | 现状 | 结论 |
|------|------|------|
| 统一接口契约 | `Tool` + `ToolSpec` + `ToolManifest` 三层抽象，覆盖名称/描述/schema/返回结构/错误结构/权限元数据 | 无需改动 |
| 注册与发现核心机制 | 代码注册 + JSON 配置 + MCP 动态发现 + Skill 扫描 | 无需改动 |
| 运行时解耦 | Agent → ToolManager → Tool → handler 三层抽象 | 无需改动 |
| 元数据驱动选择（除幂等性外） | `ToolManifest` 覆盖风险/读写/审批/并发安全/Agent 可见性/Channel 可见性/权限级别 | 无需改动 |
| 观测核心链路 | 审计日志 + 熔断器 + Prometheus + 异常检测 + 降级 + CostTracker | 无需改动 |
| ToolRouter 预过滤 | 关键词+实体识别 → 候选工具 3-5 个 → LLM 精挑 | 无需改动 |
| Agent 工具白名单 | `_AGENT_TOOL_WHITELIST` + `ToolManifest` + Tenant 过滤 | 无需改动 |
| Skill 按需加载 | 两级加载 + 冲突仲裁 + 启用/禁用持久化 | 无需改动 |
