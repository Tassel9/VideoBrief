# DocFlow Agent Harness 统一运行时与变更验证——实施计划

日期：2026-07-28
实施状态：核心工程迁移与单元测试完成；发布运营门禁待执行

> 对应需求：`../requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md`。
> 计划目标：迁移并复用现有 Agent Loop、EvidenceBoard、Tool/HITL 等已验证能力，最终只保留一套 Agent Runtime；不新建第二套 Trace 事实源，并在发布前完成旧代码、旧入口、旧配置和未验证记忆的清退。
> 首发边界：DocFlow 单项目、Python 工具链、现有数据库和 CI；Inspect AI、Promptfoo、LangGraph 等仅作为参考或后续可选 Adapter。

---

## 1. 实施结论

本次升级不从“新建一个总控 Agent”开始，而从资产处置、契约、唯一运行时和门禁开始。迁移期可以保留 base 镜像做隔离对照，但候选制品不能在进程内调用或回退旧 Runtime：

```text
Phase 0  冻结事实、契约、基线与旧资产处置矩阵
Phase 1  构建唯一 AgentHarness Runtime 候选
Phase 2  CapabilitySnapshot + Middleware 迁移
Phase 3  执行策略迁移 + Durable Run/HITL/Trace 收敛
Phase 4  EvalRegistry + 现有评测 Adapter
Phase 5  ChangeSet/ImpactAnalyzer + Plan CLI
Phase 6  Baseline/Candidate Runner + Gate
Phase 7  隔离 Shadow/Canary + 原子切换准备
Phase 8  单运行时切换 + 旧资产/记忆清退
Phase 9  扩展到 Agent/Memory/RAG/Document 与跨项目接口
```

优先顺序的原因：

1. 没有统一 Run/版本快照，Eval 结果无法说明到底验证了哪套运行时能力。
2. 没有 EvalRegistry，Git diff 只能触发散落脚本，无法形成可靠 Gate。
3. 没有 Shadow 数据就直接 Enforce，会把误选 Eval、耗时和兼容性问题带入开发主流程。
4. Prompt/Skill/Tool 的边界最清楚，适合作为首批 change-validation 范围；复杂 RAG 与文档 Release 门禁继续保留独立权威。

---

## 2. 固定架构决策

### 2.1 Runtime Harness 是唯一执行入口，不是旧引擎 Facade

建议新增：

```text
agents/harness/
├── __init__.py
├── contracts.py          # HarnessRequest/Outcome/Snapshot/Decision
├── runtime.py            # canonical AgentHarness runtime
├── preflight.py          # scope/budget/capability validation
├── planner.py             # plan/strategy selection
├── router.py              # capability/agent routing
├── executor.py            # bounded loop and strategy execution
├── middleware.py         # typed lifecycle pipeline
├── capabilities.py       # snapshot builder
├── event_sink.py         # unified Trace adapter interface
└── strategies/
    ├── direct.py
    ├── react.py
    └── evidence_board.py
```

`AgentHarness` 负责：

- 输入归一化；
- Preflight 和版本快照；
- 生命周期 Middleware；
- 选择 Direct、Bounded ReAct 或 EvidenceBoard Strategy；
- 统一 Planner、Router、有界 Loop、Handoff、终止与 HarnessOutcome；
- 发出统一 Trace/Event。

`AgentHarness` 不做：

- 长期复制两套 `_handle_react()`；现有实现应迁移后删除原定义；
- 自己执行 MCP 工具；
- 重新实现 EvidenceBoard WorkItem；
- 维护第二套 HITL Gate/Grant；
- 将所有业务状态塞入新的 `harness_runs` 表；
- import 或动态调用 `agents.orchestrator`、`agents.agent_orchestrator` 等旧 Runtime；
- 提供 `LegacyHarnessAdapter` 或“关闭 Harness 回到旧入口”的生产分支。

### 2.2 HarnessRun 是聚合投影

Run ID 必须统一传播，但各领域事实源保持独立：

| 状态 | 权威来源 |
|---|---|
| 单 Agent/路由执行 | AgentHarness Runtime + 统一 Trace |
| EvidenceBoard 协作 | Coordination Store |
| 人工等待/恢复/副作用 | HITL Store + tool ledger |
| 长任务调度 | TaskManager/Worker Store |
| 执行历史 | 统一 Trace |
| Eval 执行 | Eval Log/Validation Report |

HarnessOutcome 通过稳定投影聚合这些状态，不长期双写另一套状态机。EvidenceBoard/HITL 可以保留领域存储，但只能通过 AgentHarness 进入；旧 Orchestrator 不再是权威源。

### 2.3 Trace 依赖策略

`STRUCTURED_AGENT_TRACE_REQUIREMENT.md` 当前代码未实施，因此：

- Phase 1 可以先定义 `HarnessEventSink` 和仅用于候选测试的 ephemeral sink；
- Phase 1 observe 结果不得被当作 durable release evidence；
- Phase 3 的 durable 事件、完整性和 Enforce 必须依赖统一 Trace 的 R-TRACE01/03/05/06 完成；
- 禁止为赶进度新增 `harness_events` 表，之后再做第二次迁移。

### 2.4 Change Validation 使用 Python 原生实现

建议新增：

```text
evaluation/harness/
├── __init__.py
├── models.py             # ChangeSet/EvalDescriptor/EvalPlan/Report
├── registry.py           # EvalRegistry
├── impact.py             # path/symbol/config mapping
├── runner.py             # baseline/candidate execution
├── gate.py               # deterministic gate evaluation
├── integrity.py          # evaluator/dataset/threshold protection
└── adapters/
    ├── baseline.py
    ├── prompt_eval.py
    ├── rag_eval.py
    ├── document_benchmark.py
    └── hitl_risk.py

config/harness/
├── runtime.yaml
├── eval_registry.yaml
├── change_mapping.yaml
└── gate_profiles.yaml

scripts/
├── run_harness_eval.py
└── validate_harness_change.py
```

首版不引入 Bun/TypeScript。未来若采用 Inspect AI 或 Promptfoo，只实现 Adapter，不改变 EvalDescriptor 和 GateDecision 契约。

---

## 3. Phase 状态口径与发布模式

| 标记 | 含义 |
|---|---|
| ⚪ 未开始 | 仅有计划 |
| 🟡 工程进行中 | 部分代码/测试完成，未关闭 Phase 验收 |
| 🟢 工程完成 | 代码、测试、文档完成，不代表真实流量启用 |
| 🔵 Observe/Shadow | 真实请求旁路记录，不改变用户结果或产生重复副作用 |
| 🟣 Canary | 稳定分桶的小流量受控执行 |
| ✅ Enforce | 发布门禁通过，成为指定范围默认路径 |

迁移期候选环境开关：

```dotenv
AGENT_HARNESS_MODE=disabled                 # 仅迁移期：disabled|observe|shadow|canary；最终生产固定 enforce
AGENT_HARNESS_CANARY_PERCENT=0
AGENT_HARNESS_RUNTIME_CONFIG=config/harness/runtime.yaml
AGENT_HARNESS_EVAL_REGISTRY=config/harness/eval_registry.yaml
AGENT_HARNESS_CHANGE_MAPPING=config/harness/change_mapping.yaml
AGENT_HARNESS_GATE_PROFILE=pr
AGENT_HARNESS_POLICY_HOOK_FAILURE=closed
AGENT_HARNESS_OBSERVER_HOOK_FAILURE=open
AGENT_HARNESS_REQUIRE_DURABLE_TRACE=0
AGENT_HARNESS_REQUIRE_VALIDATION_GATE=0
```

安全默认：Phase 8 切换前的现网仍运行上一签名镜像，候选环境从 `disabled/observe/shadow/canary` 推进；Shadow 不执行重复外部副作用。最终生产镜像固定为 `enforce`，删除 `disabled` 和旧 Runtime 选择逻辑；回滚通过部署上一镜像和恢复匹配备份完成。

---

## 4. Phase 0：冻结契约、基线与旧资产处置矩阵

状态：⚪ 未开始

### 4.1 工作项

1. 建立当前入口清单：`/chat`、文档聊天、Gateway、Scheduler、Background Worker、Eval Runner。
2. 为每个入口记录：Request 构造、Memory 装配、Router、ToolManager、Hook、HITL、Trace 和 Result 路径。
3. 冻结 Runtime 基线：成功率、P50/P95、token/cost、工具调用、失败/降级、审批率。
4. 冻结 Eval 基线：每套 runner 的 case/dataset hash、命令、输出 schema、阈值、耗时和 owner。
5. 定义 `HarnessRequest/CapabilitySnapshot/HarnessOutcome/MiddlewareDecision` JSON Schema。
6. 定义 `ChangeSet/EvalDescriptor/EvalPlan/ValidationReport/GateDecision` JSON Schema。
7. 建立现有模块到 Harness 的依赖图，明确哪些是权威源、迁移输入或最终依赖。
8. 冻结 base SHA、签名镜像、数据库/索引备份和 parity fixtures，不根据后续实现改写预期行为。
9. 建立 Disposition Matrix，至少覆盖 `agents/agent_orchestrator.py`、`agents/orchestrator.py`、`agents/__init__.py`、旧 Request/Result 类型、Supervisor/DAG、legacy HITL API、Hook、环境变量、Feature Flag、依赖、测试和文档。
10. 盘点 Redis/MySQL/ChromaDB、Checkpoint、Trace/Event、Tool Result 与 Prompt/Skill cache 的 schema、namespace、owner、scope 和数据量，逐项指定 `MIGRATE_DATA/PURGE_DATA/REBUILD/KEEP`。
11. 建立禁用路径/符号/配置清单和 Retirement Verifier 输入；禁止使用全局 `fallback` 关键词误删正常的模型/工具容错。

### 4.2 预计文件

| 文件 | 操作 | 内容 |
|---|---|---|
| `agents/harness/contracts.py` | 新增 | Runtime 契约和枚举 |
| `evaluation/harness/models.py` | 新增 | Change/Eval/Gate 契约 |
| `config/harness/*.yaml` | 新增 | 仅 schema/sample，默认 disabled |
| `tests/fixtures/harness/` | 新增 | 入口、diff、EvalPlan 和 Gate golden fixtures |
| `doc/analysis/AGENT_HARNESS_BASELINE.md` | 新增 | 当前入口/模块/指标基线与漂移边界 |
| `doc/analysis/AGENT_HARNESS_RETIREMENT_MANIFEST.md` | 新增 | 旧资产处置矩阵、禁用清单、数据/记忆迁移范围和 owner |

### 4.3 验收

- 契约能覆盖最终保留的 Direct、ReAct、EvidenceBoard、HITL 和 Eval Run；Supervisor/DAG 必须明确迁移或删除，不得处于未决状态。
- JSON/YAML schema 对未知字段、非法状态和缺版本对象 fail-fast。
- 所有“当前能力”均有代码或现有报告依据；目标能力标记为未实施。
- 不新增数据库表，不改变运行时默认行为。
- Disposition Matrix 无未盘点项，每项有 owner、动作、目标 Phase 和验证方法；旧状态总量与命名空间有可复核快照。

---

## 5. Phase 1：唯一 AgentHarness Runtime 候选

状态：⚪ 未开始

### 5.1 工作项

1. 在隔离候选制品中实现 `AgentHarness.run()`、`run_stream()`、`inspect()` 的最小唯一入口。
2. 从现有 Orchestrator 提取必要的请求归一、路由、预算和结果收口能力，写入 Harness Contract/Planner/Router；候选代码不得 import 或调用旧 Orchestrator。
3. 将 EvidenceBoard 作为复杂任务 Strategy 接入，保留其 WorkItem/Artifact/Review 权威状态，不复制 Coordination Store。
4. 先接一个无外部副作用的离线 Eval Target；此阶段不切换现网 API。
5. 建立 request/run/execution/trace/parent ID 映射，不覆盖领域 ID。
6. 所有公共 API 新字段仅 additive 返回；默认不暴露内部 Snapshot 全文。

### 5.2 调用结构

```python
outcome = await harness.run(
    HarnessRequest.from_agent_request(req),
    strategy="direct",
)
```

运行策略由唯一 Router 选择：

```python
strategy = harness.router.select(request, snapshot)
return await harness.execute(strategy, request, snapshot)
```

### 5.3 测试

- Contract serialization 和公共 API backward compatibility。
- 使用 base/candidate 两个隔离制品，对照输出、Agent、路由、工具调用和错误码；候选不得调用 base 进程或写入同一存储。
- Stream/non-stream 终态一致。
- 候选 `disabled/observe` 行为以及旧模块 import 禁止测试。
- 跨 tenant/session ID 传播和授权边界。

### 5.4 门禁

- Golden fixture 不出现非批准行为差异。
- 候选异常必须返回结构化失败，不能回退原入口或吞掉原错误。
- 候选 import graph、依赖图和 Trace 中不存在旧 Orchestrator/Legacy Adapter。
- 本 Phase 不声明 durable resume 或发布门禁完成。

---

## 6. Phase 2：CapabilitySnapshot 与类型化 Middleware

状态：⚪ 未开始

### 6.1 CapabilitySnapshot

实现 `CapabilitySnapshotBuilder`，从现有组件读取而不是复制配置：

- PromptRegistry selection/hash；
- ModelRegistry/provider/model settings；
- SkillScanner snapshot；
- MCPToolManager tool schema/hash 与 MCP server metadata；
- Router/permission/risk/context/retrieval/review policy hash；
- git SHA、dirty state、镜像/build ID；
- index/dataset/cache namespace；
- feature flags/experiment assignment。

Snapshot 写入 Trace 时只保存 hash、版本和安全标识，不写 Secret、完整 Prompt 或文档正文。

### 6.2 MiddlewarePipeline

将现有 `agents/hooks.py` 的有效 handler 逐项迁移为：

- `MiddlewareSpec`；
- 固定 event enum；
- priority + registration order；
- timeout/cancellation；
- `failure_policy=open|closed`；
- typed Decision merge；
- observer 与 policy handler 分离；
- 事件级输入/输出 schema。

现有 Hook 迁移映射：

| 现有事件 | 新事件 |
|---|---|
| `before_agent_execute` | `on_run_start`/`pre_context`，迁移后删除旧事件 |
| `before_tool_call` | `pre_tool` |
| `after_tool_call` | `post_tool` |
| `before_agent_stop` | `pre_finalize` |
| `after_agent_execute` | `on_run_end` |

新增 Model、Handoff、Checkpoint、Interrupt、Resume 事件。

每个旧 Hook 必须在 Disposition Matrix 中记录目标 Middleware、行为对照证据和删除提交。迁移期间允许 base 镜像继续使用旧 Hook，但候选 Runtime 不注册兼容 Adapter；最终切换前删除旧 Hook API、调用点和仅服务旧事件的测试。

### 6.3 关键安全修正

- 权限/审批 Middleware 异常、超时或非法响应必须 block。
- Metrics/日志 Observer 异常可继续，但 Outcome/Trace 标记 observer gap。
- `post_tool` 脱敏发生在结果进入 LLM 上下文之前。
- 注入 Context 使用受限槽位和引用，不能任意改写 system prompt。
- 多个策略冲突使用最严格决策，不依赖注册顺序碰运气。

### 6.4 测试

- 顺序、冲突、超时、取消、重复注册和异步 handler。
- policy fail-closed 与 observer fail-open。
- tool block/approval/result redaction。
- Snapshot 版本冻结和 Secret/正文泄漏扫描。
- isolated subagent、Agent-as-Tool 与未来 Agent 继承同一 Pipeline。

---

## 7. Phase 3：执行策略迁移、Durable Run、HITL 与统一 Trace 收敛

状态：⚪ 未开始；依赖结构化 Trace 核心落地

### 7.1 工作项

1. 将 Direct、Bounded ReAct、Handoff、Agent-as-Tool、Subagent 和 EvidenceBoard 调度迁入唯一 Harness Strategy/Executor。
2. 对 Supervisor/DAG 做最终处置：只有确有独立能力且通过对照 Eval 时才迁入明确 Strategy，否则在 Phase 8 删除实现、开关、路由和测试。
3. 实现 `HarnessEventSink` 到统一 Trace 的 Adapter。
4. 将 Run/Model/Tool/Handoff/Checkpoint/Interrupt/Resume/Finalize 映射为固定事件。
5. 将 HITL Run、EvidenceBoard Run、Task Run 映射为 HarnessRun 聚合视图。
6. Checkpoint 固定 CapabilitySnapshot ref、pending action、模型安全消息、Artifact refs 和恢复版本。
7. 恢复时校验版本可用性、principal scope、Grant 与 ledger。
8. 外部副作用完成但 Trace 写入失败时进入 audit recovery，禁止继续高风险动作。
9. 实现 `inspect(run_id)` 的公开/运维/审计三类视图，遵循 Trace 权限要求。
10. 定义新 Runtime 的 cache/index/checkpoint/trace namespace 和 MigrationManifest schema；候选环境不得自动读取旧 namespace。

### 7.2 禁止项

- 不新增第二个事件表；
- 不把 Trace 当作 HITL/WorkItem 业务状态表；
- 不保存隐藏 CoT；
- 不在恢复时直接使用当前最新 Prompt/Skill/Policy；
- 不将未知外部副作用状态猜测为成功或失败；
- 不为迁移便利增加新旧 Runtime 双写、旧 Checkpoint 自动反序列化或无 provenance 的 Memory 导入。

### 7.3 测试

- pause/approve/deny/expire/resume/cancel 全状态链。
- crash at pre-tool、post-side-effect/pre-event、post-event 各故障点。
- ledger exactly-once business effect 验证。
- parent/child run 和 handoff lineage。
- 事件顺序、完整性、SSE cursor 与多 tenant 访问。
- base/candidate 隔离对照、候选旧 namespace 访问失败、MigrationManifest schema 和拒绝原因。

### 7.4 门禁

- 高风险工具关键事件和 ledger 覆盖率 100%。
- 重放测试中重复外部副作用为 0。
- Snapshot 漂移未批准时恢复必须 blocked。
- Structured Trace 依赖未完成时不得进入 Harness canary/enforce。
- 所有目标执行模式均可在不引用旧 Orchestrator 的情况下运行；内部旧契约引用为零。

---

## 8. Phase 4：EvalRegistry 与现有评测 Adapter

状态：⚪ 未开始

### 8.1 Registry 设计

`config/harness/eval_registry.yaml` 只保存声明式 metadata；Python Adapter 负责实际调用。示例：

```yaml
schema_version: 1
evals:
  - eval_id: prompt.agent.critic
    version: 1.0.0
    owner: agent-platform
    status: active
    capabilities: [prompt_governance, critic]
    selectors:
      paths: ["config/prompts/critic.yaml", "agents/critic_agent.py"]
      symbols: ["PromptRegistry", "CriticAgent"]
    adapter: prompt_eval
    dataset_ref: doc/eval_cases
    gate_profile: pr
    limits:
      timeout_seconds: 900
      sample_limit: 100
```

### 8.2 首批 Adapter

| Adapter | 复用入口 | 首批用途 |
|---|---|---|
| `baseline` | `evaluation/baseline_runner.py` / `EndToEndEvaluator` | 路由、答案、轨迹基础回归 |
| `prompt_eval` | `evaluation/prompt_eval_runner.py` | Prompt schema/hash/before-after/release gate |
| `rag_eval` | `scripts/run_rag_quant_eval.py` | retrieval/service-path 对照 |
| `document_benchmark` | `scripts/run_document_benchmark.py` | parser/document/RAG release |
| `hitl_risk` | `scripts/run_hitl_risk_eval.py` | 风险分类、审批和恢复 |

### 8.3 Registry 启动校验

- `eval_id/version/owner/adapter` 必填；
- dataset、scorer、threshold 和 policy 必须版本化或有内容 hash；
- selector 无法解析时禁止 active；
- 重复 ID、循环 depends_on 和互斥 Gate 配置失败；
- Release Eval 不允许引用开发集替代 held-out；
- Adapter 必须声明网络、Secret、sandbox 和副作用策略。

### 8.4 测试

- YAML/schema、重复 ID、依赖拓扑、未知 Adapter。
- 每个 Adapter dry-run 输出统一 realized config。
- 现有报告到统一 EvalLog 摘要的无损映射。
- N/A、零样本、infra error 和 Judge failure 状态。

---

## 9. Phase 5：ChangeSet、ImpactAnalyzer 与 Plan CLI

状态：⚪ 未开始

### 9.1 ChangeSet 构建

实现安全、只读的 Git 适配器：

- 支持 base/head commit、staged diff 和显式文件清单；
- 处理 rename/delete/submodule/config/lockfile；
- 记录 changed lines 摘要和 symbol diff，不把 Secret 内容写入报告；
- 工作区 dirty 时显式标记，不假装 commit 可复现。

### 9.2 ImpactAnalyzer 三层规则

```text
Layer 1：path/config 明确映射（确定性）
Layer 2：Python import/symbol/registry 依赖（确定性）
Layer 3：LLM 风险/语义补充（可选，只能增加任务或解释）
```

选任务逻辑：

1. 合并所有直接 selector 命中；
2. 展开 `depends_on` 和 hard gate；
3. 根据 change risk 加入 security/isolation fallback；
4. 若修改 Eval/数据/阈值，强制加入 integrity gate；
5. 未识别高风险变更选择 fallback suite 或 BLOCK；
6. 在预算不足时，不能静默删任务，只能输出 plan blocked/partial 并说明缺口。

### 9.3 CLI

```powershell
.venv\Scripts\python.exe scripts\validate_harness_change.py `
  --base origin/main `
  --head HEAD `
  --profile pr `
  --plan-only `
  --output reports/harness/plan.json
```

### 9.4 Frozen Diff Fixtures

至少建立以下 fixtures：

- 单个 Prompt 变更；
- Skill metadata/正文变更；
- Tool schema/permission 变更；
- Agent Loop 变更；
- Memory scope 变更；
- Document parser/RAG policy 变更；
- Eval scorer/threshold 同时变更；
- 未知 Shell/网络能力；
- 纯文档变更。

每个 fixture 固定 selected/skipped/fallback task 及原因。

---

## 10. Phase 6：对照 Runner、ValidationReport 与 Gate

状态：⚪ 未开始

### 10.1 Baseline/Candidate 执行

- 基线默认使用 base SHA 的代码/配置/Prompt/Skill，不只读取历史汇总数字。
- 若成本过高允许使用签名基线报告，但必须校验 code/config/dataset/model/index hash 兼容。
- control/treatment 使用相同 case、权限、模型、索引、缓存策略、种子和预算。
- 不可冻结变量进入 `uncontrolled_variables`，Gate 根据风险决定 WARN 或 INSUFFICIENT_EVIDENCE。
- 支持分片、断点恢复、重试和合并，但报告保留每个样本的 provenance。

### 10.2 GateEngine

执行顺序：

```text
Schema/Integrity
  → Security/Isolation/Idempotency hard gates
  → Correctness/Regression gates
  → Quality/Latency/Cost soft or statistical gates
  → Evidence sufficiency
  → Final GateDecision
```

GateEngine 必须区分：

- 测试失败；
- 确定性回归；
- LLM Judge 回退；
- 统计不显著；
- 样本不足；
- 基础设施失败；
- 缺人工签字；
- 配置/版本不兼容。

### 10.3 Eval Integrity

当 ChangeSet 触及以下对象时启动独立验证：

- dataset/cases/fixture；
- scorer/Judge prompt；
- metric reducer；
- threshold/gate profile；
- report conversion；
- Eval Adapter 本身。

保护策略按优先级：

1. 使用 base SHA 的旧 scorer/gate 对候选输出重评分；
2. 使用受保护 golden cases；
3. 要求独立人工复核；
4. 无法完成时返回 INSUFFICIENT_EVIDENCE/BLOCK。

### 10.4 报告产物

```text
reports/harness/<change_id>/
├── changeset.json
├── eval_plan.json
├── realized_config.json
├── baseline/
├── candidate/
├── comparison.json
├── validation_report.json
└── summary.md
```

报告必须展示：选择原因、未执行项、基线来源、指标归属、样本量、置信区间/确定性判定、成本、风险、Gate 和 override。

---

## 11. Phase 7：隔离 Shadow、Canary 与原子切换准备

状态：⚪ 未开始

### 11.1 CI 分层

| Profile | 触发 | 内容 | 初始行为 |
|---|---|---|---|
| `pr-fast` | PR | schema、impact plan、单元/小型相关 Eval | Shadow report，不阻断 |
| `pr` | 高风险或显式标签 | 相关 baseline/candidate + hard gate | 先 Shadow，稳定后 Enforce |
| `nightly` | 定时 | 扩展 Eval、稳定性、成本、漂移 | 告警/趋势 |
| `release` | 手工/发布 | held-out、人工签字、完整 release gate | 必须 Enforce |

### 11.2 首批 Enforce 顺序

1. Prompt schema/hash/release metadata；
2. Skill metadata/触发/冲突/安全；
3. Tool schema/permission/HITL/结构化错误；
4. Agent routing/trajectory；
5. Memory/context；
6. RAG/document release（继续服从原独立门禁）。

这里的 Enforce 首先指 Change Validation Gate；Runtime Canary 必须部署独立候选制品。禁止同一进程按 Feature Flag 在新旧 Orchestrator 之间切换，也禁止对有副作用请求同时执行 base/candidate。

### 11.3 Shadow 观察项

- 必跑任务漏选率；
- 无关任务过度执行率；
- PR 时长与成本；
- Gate 与人工结论一致性；
- infra error 比例；
- baseline cache 命中与错误复用；
- 开发者 override 原因。

Threshold 只能在 Shadow 基线冻结后写入 gate profile，不能根据某个候选临时调低。

### 11.4 回滚

- 切换前：当前生产镜像保持不变，候选失败直接停止晋级，不修改线上入口。
- 切换后：回滚部署上一签名镜像，并恢复与其 schema/index/namespace 匹配的备份；禁止在新镜像中关闭 Harness 后调用旧 Runtime。
- Eval Log、Trace、MigrationManifest 和 override 审计按 retention 保留，但旧运行时数据不得重新挂载给新 Runtime。
- 已开始的高风险 Run 必须在对应版本恢复、取消或人工对账，不能通过切镜像/开关绕过 ledger。
- Phase 7 必须完成一次隔离回滚演练和数据恢复演练，记录 RTO/RPO、制品 digest、备份 hash 和未恢复项。

---

## 12. Phase 8：单运行时切换、旧资产清退与记忆去污染

状态：⚪ 未开始；这是 Runtime Enforce 和专题完成的强制门禁，不是可延期收尾

### 12.1 原子切换

1. 冻结候选 code/config/prompt/skill/tool/policy/schema/index digest 和最终 MigrationManifest。
2. 停止旧版本接收新 Run；等待、取消或按 ledger 对账非终态高风险 Run。
3. 执行数据库 migration、cache/index namespace 切换和白名单数据迁移。
4. 部署只包含 AgentHarness Runtime 的签名镜像；所有 API、Worker、Scheduler 和 Eval Target 一次性指向唯一入口。
5. 运行 smoke、scope、HITL、幂等、Trace 和关键业务 Gate；失败则按 Phase 7 演练流程回滚镜像与匹配备份。

### 12.2 源码、配置和接口清退

至少处理以下候选资产，最终动作以 Phase 0 Disposition Matrix 为准：

- 删除 `agents/agent_orchestrator.py`、被替换的 `agents/orchestrator.py` 及其 deprecated alias；
- 删除重复的 `Request/AgentResponse/OrchestratorResult/AgentType` 等契约与旧导入；
- 删除未迁入目标 Strategy 的 Supervisor/DAG 实现、路由和 `SUPERVISOR_ENABLED`、`SUBAGENT_DAG_EXECUTION_MODE` 等开关；
- 删除 `LegacyHarnessAdapter`、旧 Hook 事件 API、双注册和兼容 Fixture；
- 客户端完成迁移后删除 legacy HITL API/adapter 与 `HITL_LEGACY_APPROVAL_ADAPTER_ENABLED`；
- 删除旧 Runtime fallback policy、API 分支、Compose/env 示例、仅服务旧行为的测试和文档；
- 移除不再使用的依赖、模块导出、数据库 migration 兼容代码和构建产物。

删除不是按名称机械执行。正常的模型/provider 重试、MCP 超时、限流、熔断和批准的降级策略属于新 Runtime 可靠性能力，应在新策略中保留并测试；禁止的是旧架构回退。

### 12.3 状态与记忆去污染

| 数据域 | 最终要求 |
|---|---|
| MySQL 会话/摘要/任务/HITL/Evidence/Trace | 按新 schema 迁移有 owner、scope、provenance 的权威记录；删除旧双写、孤儿关联和运行时兼容读取 |
| Redis 短期记忆/声明式记忆/cache | 使用新 prefix/version；只迁移通过 TTL、scope、source、hash 校验的条目，旧 prefix 清零或隔离到运行时不可达实例 |
| ChromaDB episodic/profile/agent/document collection | 用户确认或权威来源可验证的数据才迁移；文档索引优先从源 chunk 重建，孤儿向量和无来源反思删除 |
| Checkpoint/Tool Result/Artifact | 只迁移可安全恢复的非终态 Run 和仍被引用的 Artifact；未知副作用状态进入人工处置，不自动恢复 |
| Prompt/Skill/Model/Policy cache | 从版本化 Registry 重建，不复制无版本缓存或旧进程内选择结果 |
| 备份 | 加密、只读、离线、限期保留；不挂载到新 Runtime，也不作为日常查询 fallback |

MigrationManifest 必须逐域记录：source/target、schema、namespace、scope、输入数、迁移数、拒绝数、重建数、删除数、hash、执行人、审批人和验证结果。无清单等同未迁移。

### 12.4 Retirement Verifier

最终 Release Gate 至少执行：

- 指定旧文件、符号、import、路由、环境变量和 Feature Flag 检索为零；
- 构建后的 wheel/image 中旧模块为零，且显式 import 旧模块失败；
- OpenAPI、CLI help、配置 schema 和 Compose 中无旧入口；传入退役配置时启动失败；
- 数据库无旧表/字段双写或孤儿状态，Fresh Install 与 Upgrade Install 的最终 schema 一致；
- Redis 旧 prefix 为零，旧 Chroma collection 不存在或对新凭据不可见；
- 新 Runtime 尝试读取旧 Checkpoint/Memory namespace 时 fail-closed；
- 每个 Disposition 项都有删除、迁移、重建或保留证据，未决项为零；
- 生产 Trace 采样证明所有 Agentic 请求仅经过 AgentHarness。

### 12.5 Phase 门禁

- 以上任一项失败均为 `BLOCK`，不得把 Phase 8 标记完成。
- 旧文件被删除但仍可通过备份挂载、动态 import、配置开关或旧 namespace 访问，仍视为未清退。
- 只有 Phase 8 完成后才能删除迁移期 `AGENT_HARNESS_MODE` 多模式开关，并对外描述为“统一 Agent Harness 已上线”。

---

## 13. Phase 9：扩展与跨项目边界

状态：⚪ 未开始

仅在 DocFlow 完成 Phase 8 零残留门禁并证明稳定后考虑：

- 独立 `EvalAdapter` Python Protocol；Runtime 跨项目接口只能表达稳定 Harness Contract，不能复活旧 DocFlow Runtime Adapter；
- VideoBrief 等项目通过 manifest 注册能力，不复制 DocFlow 业务模型；
- 可选 Inspect AI Adapter 承接 sandbox/task/scorer/log；
- 可选 Promptfoo Adapter 承接外部 Prompt/Red Team，但保持 Gate 契约一致；
- 多仓库 ChangeSet 和跨服务 release gate；
- 远程 Eval Worker/Queue。

进入条件：DocFlow 完成 Phase 8、至少两个能力域的 Enforce、持续 Shadow/Canary 报告、回滚演练和维护 Owner 指定。

---

## 14. 需求到 Phase 映射

| 需求 | Phase |
|---|---|
| R-HAR01 唯一 Runtime | 0-3，8 收口 |
| R-HAR02 Preflight/Snapshot | 0-2 |
| R-HAR03 Middleware | 2，8 删除旧 Hook |
| R-HAR04 有界 Loop/Strategy | 1-3，8 收口 |
| R-HAR05 Durable/幂等 | 3 |
| R-HAR06 Session/Context/Memory migration | 0、2-3、8 |
| R-HAR07 Tool/权限/隔离 | 2-3 |
| R-HAR08 Trace/Artifact | 3 |
| R-HAR09 EvalRegistry | 4 |
| R-HAR10 ImpactAnalyzer | 5 |
| R-HAR11 对照 Eval | 6 |
| R-HAR12 Gate/Integrity | 6 |
| R-HAR13 CLI/CI | 5-7 |
| R-HAR14 模式/迁移 | 全阶段，8 收口 |
| R-HAR15 安全/供应链 | 全阶段 |
| R-HAR16 退役/去污染 | 0 建账，1-7 准备，8 强制收口 |

---

## 15. 测试与验收矩阵

| 层级 | 必测内容 |
|---|---|
| Contract | schema、枚举、序列化、公共 API 兼容、非法状态 |
| Runtime Unit | preflight、snapshot、middleware merge、budget、strategy；禁止旧 Runtime import |
| Runtime Integration | API/Gateway/Worker、Direct/ReAct/EvidenceBoard、stream |
| Durable | checkpoint、HITL、resume、crash、ledger、parent-child |
| Security | scope、secret/正文/CoT 扫描、permission fail-closed、sandbox |
| Registry | selector、依赖、owner、dataset/scorer/gate version |
| Impact | frozen diff selected/skipped/fallback recall |
| Eval | baseline/candidate、N/A、零样本、Judge failure、resume/shard |
| Integrity | evaluator/threshold/dataset 变更不可自证 |
| Gate | PASS/WARN/BLOCK/INSUFFICIENT_EVIDENCE/INFRA_ERROR golden reports |
| CI | plan-only、PR shadow、artifact retention、summary redaction |
| Release | Shadow/Canary、回退、备份恢复、人工 override 审计 |
| Retirement | Disposition 零未决、禁用符号/路由/配置为零、制品扫描、依赖清理、Fresh/Upgrade schema 一致 |
| Memory Migration | manifest、scope/provenance/hash、拒绝/隔离/重建、旧 namespace 不可达、备份不可挂载 |

每个 Phase 的验证记录必须写明：执行命令、环境、代码 SHA、配置 hash、case hash、结果、未执行项和原因。不得用“相关测试通过”代替明确范围。

---

## 16. 风险与控制

| 风险 | 影响 | 控制 |
|---|---|---|
| Harness 演变为第二个 Orchestrator | 职责重复、迁移失控 | 迁移已验证能力后删除旧壳；候选禁止 import/call 旧 Runtime |
| 新建第二套 Run/Event Store | 状态冲突 | HarnessRun 只读聚合；依赖统一 Trace |
| Hook 过多增加延迟 | P95 上升 | 分类 observer/policy、并发 observer、超时和基线门禁 |
| 安全 Hook fail-open | 未授权副作用 | policy failure closed；高风险无 Trace/ledger 即阻断 |
| Snapshot 过大或泄密 | 存储/安全风险 | 只存版本/hash/安全引用；Secret/正文扫描 |
| Impact 漏选 Eval | 回归进入发布 | 规则优先、依赖展开、高风险 fallback、Shadow 统计 |
| Impact 过度选择 | CI 太慢太贵 | capability 标签、分层 profile、缓存与增量执行 |
| 候选修改评分规则自证 | Gate 失真 | base scorer/golden/human independent gate |
| 历史报告被错误复用 | 基线不可比 | code/config/dataset/model/index hash compatibility |
| LLM Judge 不稳定 | 误判 | 确定性指标分列、重复/多数、置信区间、人工复核 |
| 外部框架侵入领域契约 | 锁定供应商 | Adapter 隔离，核心只依赖 Python Protocol/schema |
| 同进程新旧双跑 | 双副作用、状态污染 | base/candidate 独立制品与存储；有副作用流量不做双执行 |
| 旧代码或开关被当作回滚 | 永久双运行时 | 回滚上一签名镜像和匹配备份；新镜像不含旧实现 |
| 无差别复制历史记忆 | 错误摘要、跨 scope 或失效偏好污染 Context | 白名单 MigrationManifest、向量重建、旧 namespace 隔离与负向读取测试 |
| 清退误删正常容错 | 可靠性下降 | 以资产/符号矩阵识别旧架构路径，保留并测试新 Runtime 的 provider/tool 重试、熔断和批准降级 |
| 原子切换范围大 | 回归或恢复时间上升 | 切换前独立 Shadow/Canary、冻结 manifest、维护窗口、RTO/RPO 演练与签名制品回滚 |

---

## 17. 完成定义

该专题只有同时满足以下条件才可标记“完整完成”：

1. 所有 Agentic 入口均通过唯一 AgentHarness Runtime；生产制品、import graph、OpenAPI 和运行 Trace 中不存在旧 Runtime 或绕行入口。
2. CapabilitySnapshot 覆盖 model/prompt/skill/tool/policy/code/data 关键版本。
3. Policy Middleware fail-closed、Tool/HITL/Trace/ledger 路径无旁路。
4. 暂停恢复和崩溃注入证明无重复高风险副作用。
5. EvalRegistry 覆盖现有主要评测，Adapter 报告可复现。
6. ImpactAnalyzer 对 frozen diffs 的必跑任务漏选为零；实际阈值以 Phase 0 冻结为准。
7. Eval Integrity 能阻止候选通过修改评分器/阈值自证。
8. CI 已完成 Shadow、Canary 和至少 Prompt/Skill/Tool 三类 Enforce。
9. Disposition Matrix 无未决项；旧代码、重复契约、路由、配置、开关、测试、文档和无用依赖已删除，Retirement Verifier 全部通过。
10. MigrationManifest 完整；未经验证的记忆/摘要/向量/Checkpoint/Tool Result 未进入新 Runtime，旧 namespace 不可达，Fresh/Upgrade 最终 schema 一致。
11. 备份、恢复、基于上一签名镜像的回滚、override 和 incident runbook 完成演练；新镜像不依赖旧代码回滚。
12. README、Tracker、Changelog 与代码状态同步，生产开关和未通过门禁明确披露。

在这些条件完成前，对外只能描述为“已规划”或按实际 Phase 描述，不能写成“已实现 Agent Harness”或“形成自动自更新闭环”。

---

## 18. 实施结果与后续发布切片

截至 2026-07-28，原建议切片已完成并扩展到核心迁移：

```text
已完成（Runtime Retirement）
  唯一 AgentHarness 入口
  → 旧 Runtime/Hook/API/配置删除
  → Retirement Manifest + 源码/镜像构建扫描

已完成（Runtime Contract）
  CapabilitySnapshot + ActiveHarnessRun
  → 类型化 Middleware
  → Direct/ReAct/Router/EvidenceBoard 共享 run_id
  → durable HITL resume + checkpoint snapshot

已完成（Change Validation Core）
  EvalRegistry schema
  → 注册 Runtime/HITL/Memory/Evidence/RAG/Security/Integrity Eval
  → Git/Manual ChangeSet
  → deterministic ImpactAnalyzer
  → 隔离 baseline/candidate Runner + GateDecision
```

工程验证：`python -m pytest -q` 得到 `1829 passed, 1 skipped, 9 subtests passed`；`python scripts/verify_harness_retirement.py` 和变更计划 CLI 通过。以上证明代码迁移与回归覆盖，不代替真实流量发布证据。

下一批只执行运营门禁，不再恢复旧 Runtime：

1. 在隔离 base/candidate 制品和独立 namespace 上冻结 P95、成本、任务质量及 Impact 选择基线；
2. 对无副作用流量执行 Shadow，核对 Snapshot、Trace、selected/skipped/fallback 和 Gate 报告完整性；
3. 完成 Canary、上一签名镜像 + 匹配备份回滚演练以及 RTO/RPO 记录；
4. 经审批后处理旧物理 namespace：可重建索引重建，白名单记录按签名 MigrationManifest 迁移，其余隔离或拒绝；
5. 只有上述记录通过后，才可把 CI/Release Gate 从报告模式提升为 Enforce，并更新“完整完成”状态。
