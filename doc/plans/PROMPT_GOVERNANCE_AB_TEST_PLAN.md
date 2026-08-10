# DocFlow Prompt 版本治理与 A/B 测试实施方案

日期：2026-06-25

> 文档定位：把 `../requirements/PROMPT_GOVERNANCE_AB_TEST_REQUIREMENT.md` 拆成可执行工程步骤。
> 何时阅读：准备开始实现 prompt semver、评测绑定、发布门禁、A/B 分流或统计分析时阅读。
> 不负责：不重新定义需求背景；需求定义见 `../requirements/PROMPT_GOVERNANCE_AB_TEST_REQUIREMENT.md`。
> 当前状态：Phase 0-4 + R-PAB06.1 已实现。Phase 0（semver/sha256/元数据）、Phase 1（离线评测 CLI + 报告模型）、Phase 2（发布门禁 CLI）、Phase 3（PromptExperimentManager + 稳定 hash 分流 + 请求级隔离）、Phase 4（统计分析 CLI + z-test）。Phase 5 业务反馈 UI 待后续接入。

---

## 1. 实施总览

```text
Phase 0：文档和 schema 准备
  -> 明确 prompt YAML 新 schema
  -> 兼容旧版本号读取
  -> 给现有 prompt 补迁移路径

Phase 1：离线 prompt 评测
  -> 新增 prompt eval 数据模型和运行脚本
  -> 复用 LLMJudge / baseline case / RAG 指标
  -> 生成 reports/prompt_eval/*.json

Phase 2：发布门禁
  -> 校验 semver、元数据、eval_report 和 prompt hash
  -> 输出 release report
  -> 接入 CI 或发布前脚本

Phase 3：线上 A/B 分流
  -> 新增 PromptExperimentManager
  -> 支持 config/prompt_experiments.yaml
  -> 按 user_id 稳定 hash 分组
  -> 写入 route_trace 和实验事件

Phase 4：统计分析和晋升回滚
  -> 分析实验事件
  -> 校验样本量和 p-value
  -> 输出 promote / rollback 建议

Phase 5：业务反馈增强
  -> 前端赞/踩和任务完成信号
  -> 实验看板或 Markdown 摘要
```

优先级建议：先做 Phase 0 到 Phase 2，形成离线治理闭环；再做 Phase 3 到 Phase 4 的线上实验。否则会出现“有分流、没结论”的半成品。

---

## 2. 架构原则

### 2.1 职责边界

| 模块 | 职责 |
|---|---|
| `PromptRegistry` | 只负责读取、校验、解析 prompt 版本和元数据 |
| `PromptExperimentManager` | 只负责实验配置、稳定分流和版本选择 |
| `AgentOrchestrator` | 在请求开始时调用实验管理器，并把请求级 selection 传给 Agent/组件 |
| `PromptEvalRunner` | 离线运行 prompt 版本评测 |
| `PromptReleaseValidator` | 发布前校验 schema、报告、hash 和门禁 |
| `PromptExperimentAnalyzer` | 读取实验事件，做样本量和统计检验 |

PromptRegistry 不负责 A/B 分流，实验管理器也不直接读取 prompt 模板正文。A/B 分配必须是请求级的：`set_prompt_registry()` 可以用于启动期注入 registry 和默认版本，但不能在请求路径修改共享 Agent 实例状态。

### 2.2 请求路径

```text
Request(user_id, conv_id, message)
  -> AgentOrchestrator
  -> PromptExperimentManager.assign(agent, user_id)
  -> Request.prompt_assignments[agent] = PromptAssignment
  -> PromptRegistry.resolve(agent, prompt_version)
  -> 本次 LLM 调用使用请求级 system_prompt
  -> route_trace["prompts"] + route_trace["prompt_experiment"]
  -> PromptExperimentEvent 写入
```

### 2.3 文件布局

```text
config/
  prompts/*.yaml
  prompt_experiments.yaml

agents/
  prompt_registry.py
  prompt_experiment.py

evaluation/
  prompt_eval_models.py
  prompt_eval_runner.py
  prompt_experiment_stats.py

scripts/
  run_prompt_eval.py
  validate_prompt_release.py
  analyze_prompt_experiment.py

reports/
  prompt_eval/
  prompt_experiments/

tests/
  test_prompt_registry.py 或 test_phase2.py 扩展
  test_prompt_experiment.py
  test_prompt_eval.py
  test_prompt_experiment_stats.py
```

---

## 3. Phase 0：Prompt schema 和迁移

### 3.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/prompt_registry.py` | 修改 | 扩展 PromptSelection 元数据、计算 prompt_sha256 并加强 YAML 校验 |
| `config/prompts/*.yaml` | 修改 | 为现有 prompt 补新 schema 或迁移说明 |
| `tests/test_phase2.py` | 修改 | 扩展 PromptRegistry 测试 |
| `doc/analysis/TESTING_OVERVIEW.md` | 可选修改 | 记录新增测试覆盖 |

### 3.2 Schema 设计

新增 prompt version 字段（在现有 `versions:` 列表的每个条目中扩展）：

```yaml
versions:
  - version: "1.0.0"
    change_type: "patch"
    date: "2026-06-25"
    owner: "docflow"
    reason: "迁移现有 prompt 到 semver schema"
    changelog: "保持模板内容不变，仅补充元数据"
    compatibility: "backward_compatible"
    risk_level: "low"
    eval_report: "reports/prompt_eval/general_1.0.0.json"
    template: |
      ...
```

实现时 `prompt_sha256` 由 `PromptRegistry` 基于模板内容计算，不写入 YAML，避免人工维护 hash 和模板内容漂移。

### 3.3 兼容策略

- 读取期兼容旧 `v1.0`。
- 新增版本必须使用 `1.0.0` 格式。
- 非严格读取期可以对旧版本缺新字段只记录 warning，保证历史模板可被读取。
- `PROMPT_STRICT_MODE=1` 或发布门禁运行时，缺少必填新字段的生产候选版本必须失败。
- 文档中明确 `v1.0` 是 legacy 版本，不作为后续新增格式。

### 3.4 测试

```powershell
python -m pytest tests/test_phase2.py -q
```

新增测试点：

- semver 合法和非法样例。
- change_type 枚举。
- compatibility 枚举。
- risk_level 枚举。
- eval_report 字段进入 trace。
- prompt_sha256 由 template 稳定计算，并进入 trace / eval report。
- legacy `v1.0` 可读取但会被标记为 legacy。

---

## 4. Phase 1：离线 prompt 评测

### 4.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/prompt_eval_models.py` | 新增 | PromptEvalReport、PromptEvalMetric、PromptEvalComparison |
| `evaluation/prompt_eval_runner.py` | 新增 | 运行单个 agent/prompt version 的评测 |
| `scripts/run_prompt_eval.py` | 新增 | CLI 包装入口 |
| `reports/prompt_eval/` | 新增目录 | 保存 prompt 评测报告 |
| `tests/test_prompt_eval.py` | 新增 | 离线评测模型和报告生成测试 |

### 4.2 CLI

```powershell
python scripts/run_prompt_eval.py --agent critic --prompt-version 1.1.0
python scripts/run_prompt_eval.py --agent general --prompt-version 1.0.1 --compare 1.0.0
python scripts/run_prompt_eval.py --all --dry-run
```

### 4.3 报告格式

```json
{
  "agent": "critic",
  "prompt_version": "1.1.0",
  "prompt_sha256": "abc123",
  "git_sha": "commit-sha",
  "dataset": "doc/eval_cases",
  "dataset_version": "2026-06-25",
  "timestamp": "2026-06-25T00:00:00+08:00",
  "metrics": {
    "format_valid_rate": 0.98,
    "judge_overall": 0.86,
    "grounding": 0.88,
    "accuracy": 0.87,
    "completeness": 0.84,
    "helpfulness": 0.85,
    "avg_latency_ms": 1200.0,
    "avg_tokens": 900.0,
    "regression_pass_rate": 0.96
  },
  "comparison": {
    "baseline_version": "1.0.0",
    "judge_overall_delta": 0.02,
    "avg_latency_delta_pct": 0.04
  }
}
```

### 4.4 复用现有能力

- 复用 `evaluation.evaluator.LLMJudge` 做质量评分。
- 复用 `evaluation.eval_loader.EvalCaseLoader` 加载 YAML 用例。
- 复用 `reports/rag_quant_*` 的指标口径作为 RAG prompt 评测参考。
- 不直接修改 `scripts/run_rag_quant_eval.py`，避免把 RAG 检索变体和 prompt 版本实验混在一起。

### 4.5 测试

```powershell
python -m pytest tests/test_prompt_eval.py -q
```

测试用 mock LLM 或 fixture，不依赖真实 API key。

---

## 5. Phase 2：发布门禁

### 5.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `scripts/validate_prompt_release.py` | 新增 | 发布前校验入口 |
| `evaluation/prompt_eval_models.py` | 修改 | 增加 release gate 结果结构 |
| `tests/test_prompt_release_gate.py` | 新增 | 门禁规则测试 |

### 5.2 CLI

```powershell
python scripts/validate_prompt_release.py --agent critic --prompt-version 1.1.0
python scripts/validate_prompt_release.py --all
```

### 5.3 校验项

- YAML schema 完整。
- semver 合法。
- `eval_report` 存在。
- `eval_report.prompt_version` 等于 YAML 版本。
- `prompt_sha256` 与当前模板一致。
- `git_sha` 存在。
- 回归通过率、延迟、token 成本满足阈值。
- high risk 或 breaking 版本输出人工确认要求。

### 5.4 CI 接入建议

首期只接 schema 和报告一致性，不强依赖真实 LLM：

```powershell
python scripts/validate_prompt_release.py --all --offline
```

真实 LLM 评测可作为手动发布前步骤，避免普通 PR CI 消耗模型额度。

---

## 6. Phase 3：线上 A/B 实验分流

### 6.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `agents/prompt_experiment.py` | 新增 | PromptExperimentManager、配置加载、稳定 hash |
| `config/prompt_experiments.yaml` | 新增 | 实验配置 |
| `agents/orchestrator.py` | 修改 | 请求开始时选择实验版本 |
| `agents/base.py` | 修改 | 支持请求级 prompt selection，不通过共享实例字段切换版本 |
| `agents/critic_agent.py` | 修改 | review 调用接受请求级 prompt selection 或 system prompt |
| `agents/supervisor_agent.py` | 修改 | decompose 调用接受请求级 prompt selection 或 system prompt |
| `agents/execution_router.py` | 修改 | evaluate 调用接受请求级 prompt selection 或 complexity prompt |
| `tests/test_prompt_experiment.py` | 新增 | 分流、状态、trace 测试 |

### 6.2 PromptExperimentManager 接口

```python
class PromptExperimentManager:
    def assign(
        self,
        *,
        agent: str,
        user_id: str,
        request_id: str,
        forced_variant: str | None = None,
    ) -> PromptAssignment:
        ...
```

`PromptAssignment` 字段：

```python
experiment_id: str | None
agent: str
variant: str
prompt_version: str
bucket: int | None
reason: str
```

### 6.3 请求级隔离设计

当前 `BaseAgent`、`CriticAgent`、`SupervisorAgent`、`ExecutionRouter` 都会在实例字段里缓存 prompt selection 或 prompt 文本，而这些实例会被 `AgentOrchestrator` 复用。Phase 3 的实现必须避免在请求路径修改这些共享字段。

建议实现方式：

```python
@dataclass
class Request:
    ...
    prompt_assignments: dict[str, PromptAssignment] = field(default_factory=dict)
```

调用约束：

- `AgentOrchestrator` 在请求开始时为涉及的 agent 写入 `request.prompt_assignments`。
- `BaseAgent` 构造 LLM system prompt 时，从请求级 assignment 解析 `PromptSelection`，只在本次调用栈内使用。
- `CriticAgent.review()`、`SupervisorAgent.decompose()`、`ExecutionRouter.evaluate()` 增加可选 `prompt_selection`、`prompt_version` 或 `system_prompt` 参数，由 orchestrator 传入本次请求的选择。
- `_record_prompt_trace()` 记录本次请求的 selection，而不是读取可能已被其他请求刷新过的实例字段。
- 请求路径禁止调用 `set_prompt_registry(version=...)`；该方法只保留给启动期或测试注入默认版本。

必须新增并发隔离测试：同一个共享实例同时处理 control 和 treatment 请求时，两个请求实际发送给 LLM 的 system prompt 和 trace 必须分别对应自己的 variant。

### 6.4 分流规则

```text
hash_input = f"{experiment_id}:{user_id}"
bucket = sha256(hash_input).int % 100

0 <= bucket < 90  -> control
90 <= bucket < 100 -> treatment
```

比例从配置读取，不写死 90/10。

### 6.5 route_trace

新增：

```json
{
  "prompt_experiment": {
    "experiment_id": "critic_prompt_ab_20260625",
    "agent": "critic",
    "variant": "treatment",
    "prompt_version": "1.1.0",
    "bucket": 94,
    "reason": "stable_hash"
  }
}
```

### 6.6 实验事件

首期可以写 JSONL，生产增强再迁移数据库：

```text
data/prompt_experiments/events_YYYYMMDD.jsonl
```

事件字段：

```json
{
  "timestamp": "2026-06-25T00:00:00+08:00",
  "request_id": "req",
  "experiment_id": "critic_prompt_ab_20260625",
  "agent": "critic",
  "variant": "treatment",
  "prompt_version": "1.1.0",
  "user_id_hash": "hash",
  "latency_ms": 1234,
  "input_tokens": 500,
  "output_tokens": 300,
  "status": "success",
  "format_valid": true,
  "critic_passed": true,
  "user_feedback": null,
  "task_completed": null
}
```

事件写入要求：

- 写入 JSONL 时使用进程内锁或队列，避免并发写入打散 JSON 行。
- 事件写入失败时只记录告警和内部指标，不阻断正常回答。
- 事件内容不得包含完整 prompt、完整用户输入或文档正文。

### 6.7 测试

```powershell
python -m pytest tests/test_prompt_experiment.py -q
```

测试点：

- 相同 user_id 稳定进入同组。
- 90/10 在 10000 个模拟用户上近似正确。
- paused 实验全部进入 control。
- missing user_id 默认进入 control。
- route_trace 包含实验字段。
- 同一共享 Agent 实例交替处理 control/treatment，不发生 prompt selection 串组。
- 并发 control/treatment 请求的 system prompt 和 trace 分别对应各自 variant。

---

## 7. Phase 4：统计分析和晋升回滚

### 7.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/prompt_experiment_stats.py` | 新增 | 样本量、p-value、置信区间 |
| `scripts/analyze_prompt_experiment.py` | 新增 | 实验分析 CLI |
| `reports/prompt_experiments/` | 新增目录 | 保存分析报告 |
| `tests/test_prompt_experiment_stats.py` | 新增 | 统计边界测试 |

### 7.2 CLI

```powershell
python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625
python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625 --format markdown
```

### 7.3 统计规则

| 指标类型 | 检验 |
|---|---|
| 通过率、格式合规率、满意率 | z-test 或 chi-square |
| 小样本二分类 | Fisher exact test |
| 延迟、token 成本 | t-test 或 Mann-Whitney U |
| 多 guardrail | 单独展示，不做合并掩盖 |

默认晋升条件：

```text
primary_metric p < 0.05
primary_metric treatment > control
guardrail metrics 无显著变差
min_samples_per_variant 已满足
```

### 7.4 报告格式

```json
{
  "experiment_id": "critic_prompt_ab_20260625",
  "status": "analyzed",
  "samples": {
    "control": 9000,
    "treatment": 1000
  },
  "primary_metric": {
    "name": "critic_pass_rate",
    "control": 0.91,
    "treatment": 0.94,
    "delta": 0.03,
    "p_value": 0.0014,
    "confidence_interval": [0.012, 0.048],
    "significant": true
  },
  "guardrails": [
    {
      "name": "latency_ms",
      "control": 1200,
      "treatment": 1260,
      "p_value": 0.12,
      "worse": false
    }
  ],
  "recommendation": "promote"
}
```

### 7.5 晋升和回滚

首期建议不做自动写配置，由脚本输出建议：

```powershell
python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625
```

人工确认后再修改：

- `config/prompts/*.yaml` 的最新版本顺序。
- `PROMPT_VERSION` 或后续 per-agent version 配置。
- `config/prompt_experiments.yaml` 状态为 `promoted` / `stopped`。

---

## 8. Phase 5：业务反馈增强

### 8.1 改动文件

| 文件 | 操作 | 说明 |
|---|---|---|
| `frontend/src/App.tsx` | 修改 | 回复气泡增加赞/踩或复用现有操作区 |
| `frontend/src/api/docflow.ts` | 修改 | 增加 feedback API |
| `api/main.py` | 修改 | 接收 feedback 事件 |
| `storage/prompt_experiment_store.py` | 新增或修改 | 合并业务反馈 |

### 8.2 首期业务指标

先做最小闭环：

- thumbs up。
- thumbs down。
- copied。
- downloaded。
- continued same topic。

后续再做 task completion 和人工复核指标。

---

## 9. 发布顺序

| 顺序 | 工作 | 是否影响线上请求 |
|---|---|---|
| 1 | Phase 0 schema 和测试 | 否 |
| 2 | Phase 1 prompt eval | 否 |
| 3 | Phase 2 release gate | 否 |
| 4 | Phase 3 实验管理器，默认关闭 | 否 |
| 5 | 开启单 Agent 10% treatment | 是，小流量 |
| 6 | Phase 4 分析报告 | 否 |
| 7 | 人工晋升或回滚 | 是，受控 |

---

## 10. 风险控制

| 风险 | 控制 |
|---|---|
| 实验影响用户体验 | 默认 control，treatment 从 10% 或更低开始 |
| 小样本误判 | 强制 min samples 和 p-value |
| 指标提升但体验下降 | guardrail 加用户反馈、延迟、token 成本 |
| 日志泄露敏感信息 | 只存 hash、指标和状态，不存完整输入和文档正文 |
| PromptRegistry 复杂化 | 分流逻辑放在 PromptExperimentManager |
| 生产误用 latest | 继续使用 `PROMPT_REQUIRE_VERSION_BINDING=1` |
| 并发请求 prompt 串组 | prompt assignment 写入请求上下文，LLM 调用按请求级 selection 解析 |

---

## 11. 验证清单

### Phase 0 到 Phase 2

```powershell
python -m pytest tests/test_phase2.py tests/test_prompt_eval.py tests/test_prompt_release_gate.py -q
python scripts/run_prompt_eval.py --agent critic --prompt-version 1.1.0 --dry-run
python scripts/validate_prompt_release.py --agent critic --prompt-version 1.1.0 --offline
```

### Phase 3 到 Phase 4

```powershell
python -m pytest tests/test_prompt_experiment.py tests/test_prompt_experiment_stats.py -q
python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625 --fixture tests/fixtures/prompt_experiment_events.jsonl
```

### 人工验收

- 打开 `/documents/chat` 或 `/documents/chat/stream`，确认 `route_trace["prompts"]` 和 `route_trace["prompt_experiment"]` 同时存在。
- 同一 user_id 连续请求命中同一 variant。
- 同一进程内交替或并发请求不同 variant 时，trace 和实际 system prompt 不串组。
- 暂停实验后新请求全部进入 control。
- 分析报告样本量不足时不允许晋升。
- p-value 不显著时不允许晋升。

---

## 12. 首个建议实验

建议不要先拿 GeneralAgent 做大流量实验。更稳妥的第一个实验是 CriticAgent：

```yaml
experiments:
  critic_prompt_ab_20260625:
    status: "draft"
    agent: "critic"
    control_version: "1.0.0"
    treatment_version: "1.1.0"
    traffic:
      control: 90
      treatment: 10
    unit: "user_id"
    min_samples_per_variant: 1000
    primary_metric: "critic_pass_rate"
    guardrail_metrics:
      - "latency_ms"
      - "avg_tokens"
      - "json_parse_failure_rate"
      - "user_negative_feedback_rate"
```

原因：

- CriticAgent 已经有明确 JSON 输出格式。
- 现有 `tests/test_critic_agent.py` 覆盖基础行为。
- 可先观察质量审查通过率、JSON parse failure 和延迟。
- 即使 treatment 有问题，也可以通过暂停实验回到 control。
