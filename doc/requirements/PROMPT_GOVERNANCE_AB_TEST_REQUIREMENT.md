# DocFlow Prompt 版本治理与 A/B 测试需求规格

日期：2026-06-25

> 文档定位：定义 DocFlow 在 prompt 语义版本、评测绑定、发布门禁、线上 A/B 分流、指标采集和统计检验方面的完整需求。
> 何时阅读：准备继续完善 PromptRegistry、引入 prompt 实验平台、或评估某个 prompt 版本能否上线时阅读。
> 不负责：不展开具体代码实现细节；实现步骤见 `../plans/PROMPT_GOVERNANCE_AB_TEST_PLAN.md`。
> 当前状态：Phase 0-4 + R-PAB06.1 请求级隔离已完成。Phase 0（semver/sha256/元数据）、Phase 1（离线评测）、Phase 2（发布门禁）、Phase 3（A/B 分流管理器 + 请求级 prompt 隔离）、Phase 4（统计分析）。Phase 5 业务反馈 UI 待后续接入。

---

## 1. 背景和现状

### 1.1 已有基础

DocFlow 当前已经具备 prompt 版本治理的基础设施：

- `config/prompts/*.yaml` 保存各 Agent 的 prompt 模板。
- `agents/prompt_registry.py` 已支持从 YAML 加载 prompt，按 `PROMPT_VERSION` 或调用参数解析版本。
- `PromptSelection` 已记录 `name/version/requested_version/source/date/changelog/git_sha`。
- `BaseAgent` 家族（General/Technical/Review/Code Agent）、`CriticAgent`、`SupervisorAgent`、`ExecutionRouter` 已接入 PromptRegistry。
- `route_trace["prompts"]` 已记录运行时实际使用的 prompt 版本元数据。
- `PROMPT_STRICT_MODE` 可要求模板包含 `version/date/changelog/template`。
- `PROMPT_REQUIRE_VERSION_BINDING` 可禁止 `latest`，并要求 `DOCFLOW_GIT_SHA` / `GIT_SHA` / `COMMIT_SHA`。
- `evaluation/` 和 `reports/` 已有基线评测、RAG 量化评测、LLMJudge、Recall/Precision/MRR/NDCG/延迟等指标基础。

### 1.2 当前缺口

当前实现还不能支撑“prompt 是代码，用管理代码的标准管理 prompt”的完整闭环：

- prompt 版本号不是严格语义版本，当前多为 `v1.0`，没有 patch/minor/major 规则。
- prompt YAML 没有强制记录变更原因、风险等级、兼容性、评测报告路径和评测摘要。
- 生产模式可禁止 `latest`，但默认仍允许 `latest`，发布门禁还不是强制流程。
- 没有 prompt 专用离线评测入口，现有评测没有和 prompt 版本一一绑定。
- 没有 `PromptExperimentManager` 或等价组件做用户级稳定分流。
- 没有 `90/10`、`50/50` 等实验流量配置。
- 没有线上实验事件记录、业务反馈采集、样本量校验和统计显著性检验。
- 没有实验版本一键回滚、实验暂停、实验晋升默认版本的标准流程。
- 现有 Agent、Critic、Router、Supervisor 的 prompt 选择保存在共享实例字段中，若 A/B 分流通过运行时刷新实例级版本实现，会存在并发请求串组风险。

### 1.3 目标

本需求的目标是补齐从 prompt 修改到生产上线的治理闭环：

```text
prompt 改动
  -> 语义版本 + 元数据
  -> 离线评测
  -> 发布门禁
  -> 小流量 A/B
  -> 指标采集
  -> 统计检验
  -> 晋升或回滚
```

### 1.4 非目标

以下内容不纳入本需求首期范围：

- 自动生成 prompt。
- 用 LLM 自动决定 prompt 是否上线。
- 替换现有 RAG、baseline、LLMJudge 评测体系。
- 替换自动模型路由、模型 fallback 或 provider 选择逻辑。
- 对历史 prompt 版本做完整考古补录，首期只要求新版本遵守新规范。

---

## 2. 需求列表

### R-PAB01：Prompt 语义版本规范

**优先级**：P0

**描述**：所有生产可用 prompt 版本必须使用语义版本号。首期允许兼容旧格式读取，但新增版本必须使用 `MAJOR.MINOR.PATCH`。

**版本含义**：

| 类型 | 示例 | 含义 |
|---|---|---|
| patch | `1.0.1` | 措辞微调、格式提示增强、不改变能力边界 |
| minor | `1.1.0` | 新增或减少非破坏性能力，例如增加输出字段、强化某类审查 |
| major | `2.0.0` | 破坏性变更，例如输出结构改变、工具使用策略改变、兼容性风险上升 |

**验收标准**：

- 新增 prompt 版本必须通过 semver 校验。
- `PROMPT_STRICT_MODE=1` 时，非法版本号必须启动失败。
- 旧 `v1.0` 版本在迁移期可读取，但不得作为新增版本格式。
- 每次 major 版本必须显式填写兼容性说明和回滚方案。

### R-PAB02：Prompt 元数据扩展

**优先级**：P0

**描述**：每个 prompt 版本必须记录可审计元数据，支持定位“为什么改、改了什么、评测结果是什么、能否回滚”。

**新增字段**：

```yaml
versions:
  - version: "1.1.0"
    change_type: "minor"
    date: "2026-06-25"
    owner: "docflow"
    reason: "增强 Critic 对幻觉回答的拦截"
    changelog: "增加 evidence-bound 约束和 JSON 输出失败说明"
    compatibility: "backward_compatible"
    risk_level: "medium"
    eval_report: "reports/prompt_eval/critic_1.1.0.json"
    template: |
      ...
```

`prompt_sha256` 不要求手写进 YAML，必须由加载或评测流程基于 `template` 计算，并写入 trace、评测报告和发布门禁结果。

**验收标准**：

- 严格模式下缺少 `change_type/reason/eval_report/risk_level` 的生产 prompt 不可加载。
- `change_type` 只能为 `patch/minor/major`。
- `compatibility` 只能为 `backward_compatible/breaking/unknown`。
- `risk_level` 只能为 `low/medium/high`。
- `route_trace["prompts"]` 至少包含 `version/source/changelog/git_sha/eval_report/risk_level/prompt_sha256`。

### R-PAB03：生产环境不可运行时热改 prompt

**优先级**：P0

**描述**：生产环境必须按部署时确定的版本读取 prompt，不允许通过普通运行时 API 直接修改生产 prompt。

**要求**：

- 生产环境必须固定具体版本，禁止 `latest`。
- 发布流水线必须注入代码 SHA。
- prompt 文件只能随代码或部署包发布。
- 如果未来提供 prompt 管理 UI，只能创建候选版本，不能直接覆盖生产生效版本。

**验收标准**：

- `PROMPT_REQUIRE_VERSION_BINDING=1` 时，`PROMPT_VERSION=latest` 必须失败。
- 未设置代码 SHA 时，生产绑定模式必须失败。
- 生产模式下不存在“保存即生效”的 prompt 修改路径。
- 回滚只通过版本选择或部署回滚完成。

### R-PAB04：每个 prompt 版本绑定离线评测

**优先级**：P0

**描述**：每个准备上线的 prompt 版本必须先运行离线评测，并把报告路径写回 prompt 元数据。

**评测报告必须包含**：

- agent 名称。
- prompt 版本。
- prompt 内容 hash。
- 代码 git SHA。
- 评测数据集版本。
- 运行时间。
- 格式合规率。
- LLMJudge 质量分。
- grounding / accuracy / completeness / helpfulness。
- 延迟。
- token 成本。
- 回归用例通过率。
- 与上一版本的指标差异。

**验收标准**：

- `eval_report` 指向的报告不存在时，生产发布校验失败。
- 报告中的 `prompt_version` 必须和 YAML 中的版本一致。
- 报告中的 `prompt_sha256` 必须和实际模板内容一致。
- 评测报告必须可被脚本读取并生成 Markdown 摘要。

### R-PAB05：Prompt 发布门禁

**优先级**：P0

**描述**：上线前必须通过自动发布门禁，防止缺元数据、缺评测、质量下降或成本异常的 prompt 进入生产。

**最低门禁**：

| 指标 | 默认规则 |
|---|---|
| 格式合规率 | 不低于上一版本 |
| 关键质量分 | 不低于上一版本；若声明质量提升，至少提升 2% |
| 回归用例通过率 | 不低于 95% |
| 平均延迟 | 不高于上一版本 10% |
| 平均 token 成本 | 不高于上一版本 15% |
| high risk 版本 | 必须要求人工确认 |

**验收标准**：

- 新增 `validate_prompt_release` 或等价入口。
- 失败时输出明确原因，而不是只返回非零退出码。
- CI 可在无线上服务的情况下执行 schema 和报告一致性校验。
- 门禁结果写入评测报告或独立 release report。

### R-PAB06：Prompt A/B 实验配置

**优先级**：P1

**描述**：支持为指定 Agent 配置 prompt 实验，不改变模型路由和业务请求结构。

**配置示例**：

```yaml
experiments:
  critic_prompt_ab_20260625:
    status: "running"
    agent: "critic"
    control_version: "1.0.0"
    treatment_version: "1.1.0"
    traffic:
      control: 90
      treatment: 10
    unit: "user_id"
    start_at: "2026-06-25T00:00:00+08:00"
    min_samples_per_variant: 1000
    primary_metric: "critic_pass_rate"
    guardrail_metrics:
      - "latency_ms"
      - "avg_tokens"
      - "user_negative_feedback_rate"
```

**验收标准**：

- 实验状态至少包含 `draft/running/paused/stopped/promoted`。
- 同一 Agent 同一时间只能有一个 running 实验，除非明确支持互斥层。
- control/treatment 版本必须都能被 PromptRegistry 解析。
- traffic 比例总和必须为 100。
- 实验版本选择不得通过运行时修改共享 Agent 实例的 `_prompt_version`、`system_prompt` 或等价字段完成。

### R-PAB06.1：请求级 Prompt 版本隔离

**优先级**：P0

**描述**：A/B 选中的 prompt 版本必须限定在单次请求或单次组件调用内生效，不能污染同一个进程内复用的 Agent、Critic、Router、Supervisor 实例。

**要求**：

- 请求上下文必须携带实验分配结果或 prompt selection。
- `BaseAgent` 在构造本次 LLM 调用的 system prompt 时，必须优先使用请求级 selection。
- `CriticAgent`、`SupervisorAgent`、`ExecutionRouter` 等共享组件必须通过参数、上下文或 scoped helper 使用本次 selection，不能在请求路径调用 `set_prompt_registry(version=...)` 切换实例状态。
- `set_prompt_registry()` 只用于启动期注入 registry 或默认版本，不作为 A/B 请求分配入口。
- `route_trace["prompts"]` 必须记录本次请求真实使用的 prompt version、source 和 hash。

**验收标准**：

- 同一共享 Agent 实例连续处理 control 和 treatment 请求时，两个请求的 trace 和实际 system prompt 互不覆盖。
- 并发请求命中不同 variant 时，不会因共享字段写入顺序导致 treatment 请求使用 control prompt，或反向串组。
- 单元测试必须覆盖同一实例上交替 variant 和并发 variant 的场景。

### R-PAB07：用户级稳定分流

**优先级**：P1

**描述**：A/B 分流必须按稳定 key 哈希，确保同一用户始终进入同一实验组，避免体验割裂。

**要求**：

- 默认分流单位为 `user_id`。
- 使用 `experiment_id + user_id` 做稳定 hash。
- 日志只保存 `user_id_hash`，不保存明文用户 ID。
- 同一用户在同一实验周期内不能随机漂移。
- 支持强制指定 variant，便于测试和回放。

**验收标准**：

- 相同 `experiment_id/user_id` 多次分配结果一致。
- 90/10 配置在足够样本下接近配置比例。
- 缺少 user_id 时必须走明确 fallback，例如进入 control 或拒绝进入实验。
- `route_trace["prompt_experiment"]` 记录实验 ID、variant、bucket、分配原因。
- 分配结果必须写入请求上下文，供后续组件按请求级 selection 使用。

### R-PAB08：实验指标采集

**优先级**：P1

**描述**：线上实验必须采集技术指标和业务指标。只看技术指标不足以决定 prompt 是否全量。

**技术指标**：

- 格式合规率。
- LLMJudge 质量分。
- critic 通过率。
- answer correctness / citation accuracy / faithfulness。
- 延迟。
- token 成本。
- 错误率。
- fallback 率。

**业务指标**：

- 用户赞/踩。
- 用户是否继续追问同一问题。
- 用户是否点击复制、下载、引用结果。
- 任务完成率。
- 人工复核通过率。

**验收标准**：

- 每条实验事件至少记录 `experiment_id/variant/agent/prompt_version/request_id/user_id_hash/latency_ms/tokens/status`。
- 指标采集不得把原始 prompt、完整用户输入或敏感文档内容写入实验日志。
- 业务反馈可以后续接入，但事件模型必须预留字段。
- JSONL 或数据库事件写入必须是并发安全的；事件写入失败时记录告警，但不能阻断用户请求。

### R-PAB09：样本量和统计显著性检验

**优先级**：P1

**描述**：达到预设样本量后才能分析实验结果，不能看到实验组指标略高就全量发布。

**要求**：

- 每个实验配置 `min_samples_per_variant`。
- 比例类指标支持 z-test / chi-square / Fisher exact test。
- 连续类指标支持 t-test 或 Mann-Whitney U test。
- 输出 p-value 和置信区间。
- 默认 `p < 0.05` 才能认为主指标显著。
- guardrail 指标显著变差时禁止晋升。

**验收标准**：

- 样本量不足时分析脚本必须返回 `insufficient_samples`。
- p-value 不达标时不得输出 `promote_recommended=true`。
- 报告必须同时展示绝对值、差值、相对变化和置信区间。
- 统计检验实现必须有单元测试覆盖边界样本和零样本。

### R-PAB10：实验晋升、暂停和回滚

**优先级**：P1

**描述**：A/B 实验必须支持明确的生命周期操作，避免实验版本异常时只能改代码止血。

**操作**：

- `pause`：停止继续分配 treatment，新请求全部进入 control。
- `stop`：结束实验并保留结果。
- `promote`：把 treatment 晋升为默认版本。
- `rollback`：回到 control 或指定历史版本。

**验收标准**：

- 暂停实验后新请求不得进入 treatment。
- 晋升必须要求统计报告通过。
- 回滚操作必须写入审计日志。
- 所有操作必须能从配置或脚本重放，不依赖临时内存状态。

### R-PAB11：测试覆盖

**优先级**：P0/P1

**描述**：治理和实验逻辑必须有可重复测试，避免 prompt 发布链路本身不可验证。

**测试范围**：

- semver 和元数据校验。
- `PROMPT_REQUIRE_VERSION_BINDING` 行为。
- eval report 与 prompt 内容 hash 一致性。
- A/B hash 分流稳定性和比例。
- 请求级 prompt selection 隔离，不因共享实例复用发生串组。
- route_trace 写入。
- 实验事件脱敏。
- 样本量不足和 p-value 不显著时禁止晋升。
- 回滚和暂停状态。

**验收标准**：

- 新增后端单元测试。
- 对发布门禁和统计分析脚本提供离线 fixture。
- 不依赖真实 LLM 即可验证 schema、分流和统计逻辑。

---

## 3. 分阶段完成标准

| 阶段 | 范围 | 完成标准 |
|---|---|---|
| P0 离线治理闭环 | R-PAB01 到 R-PAB05、R-PAB11 的离线部分 | prompt 新版本有 semver、元数据、评测报告和发布门禁 |
| P1 线上实验闭环 | R-PAB06 到 R-PAB10、R-PAB11 的实验部分，含 R-PAB06.1 | 可按用户稳定分流，按请求隔离 prompt 版本，采集指标，做统计检验，支持晋升和回滚 |
| P2 体验和运营增强 | 业务反馈 UI、实验看板、长期漂移检测 | 实验结论可视化，支持持续运营 |

---

## 4. 与现有体系的关系

| 现有模块 | 关系 |
|---|---|
| `agents/prompt_registry.py` | 继续作为 prompt 版本解析和元数据 trace 的唯一入口 |
| `config/prompts/*.yaml` | 扩展 schema，不迁移到数据库作为首选路径 |
| `AgentOrchestrator` | 在请求开始时接入实验版本选择，把 selection 写入请求上下文并记录 trace |
| `BaseAgent` / `CriticAgent` / `SupervisorAgent` / `ExecutionRouter` | 使用请求级 prompt selection，避免通过共享实例字段切换 A/B 版本 |
| `evaluation/evaluator.py` | 复用 LLMJudge 作为 prompt 离线评测的一部分 |
| `evaluation/baseline_runner.py` | 可复用 case loader 和报告模型，但 prompt eval 应有独立入口 |
| `scripts/run_rag_quant_eval.py` | 继续用于 RAG 变体评测，不直接承担 prompt A/B |
| `reports/` | 新增 `reports/prompt_eval/` 和 `reports/prompt_experiments/` |

---

## 5. 风险和约束

- A/B 首期必须默认关闭，避免未验证实验影响生产。
- 实验日志不能保存明文用户 ID、完整用户输入、完整文档内容或完整 prompt。
- 业务指标接入可能滞后，但事件模型不能只设计技术指标。
- 统计显著不等于产品可上线，guardrail 指标和人工风险确认仍必须保留。
- PromptRegistry 不应承担分流职责，避免把“版本解析”和“实验策略”混在一起。
- A/B 请求路径不得把 `set_prompt_registry()` 当成版本切换接口，避免同一进程内的并发请求互相污染 prompt。
