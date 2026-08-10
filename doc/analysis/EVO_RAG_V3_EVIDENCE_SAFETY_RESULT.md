# EvoRAG V3 证据可见性与安全融合实测报告

> 结论：V3 工程和一次性合成冻结验证已完成；LongMemEval 的 session 召回明显改善，但 turn 证据可见性、0.8B 跨域排序和时序 Policy 泛化仍未过门禁。Agent Memory 与 Document 生产模式继续为 `disabled`，Release 继续 `blocked`，本文结果不能生成最终项目亮点 X/Y/Z。

## 1. 本轮落地内容

- LongMemEval 改为 user/assistant turn 级顺序表示，保留 session ID、日期、原始顺序和 turn ID；奇数消息保留为单独 user turn。
- 长 turn 最多 2048 字符，保留首 384、尾 384 和两个查询重叠最高的 640 字符窗口；候选进入 Evo 时最多 256 估算 token，相邻上下文最多 128 token。
- 一阶段对全部 turn 执行 `0.65 dense + 0.35 lexical`，session 分数取最高 turn；选择 Top-20 session，每个 session 取最高 turn，Base 前 12 个 session 再取次高 turn，候选不超过 32。
- 候选先入 payload，再按候选位置向前后逐圈轮询相邻 turn；单请求不超过 11,800 token、64 段。Evo 返回先映射到 turn，再按 session 内最高分聚合，线上等价链路保持单次调用。
- `has_answer` 和 `answer_session_ids` 不进入召回、payload 或排序函数，只在请求完成后计算 coverage 和指标。
- 文档与 Memory 新增 `return_budget` 和 `protected_top_k` admission：普通语义查询只能重排 Base Top-K 成员；时序查询只有形成确定性权威关系时才允许排除 stale/invalid 并按 Base 顺序回填。
- Temporal Policy 在 stream 隔离外增加 subject 隔离，优先使用 `entity_id / ticket_id / preference_key / fact_key`；无元数据时要求共享明确 ID，或共享至少两个去状态词后的查询实体词。查询明确包含 ID 时，只允许匹配该 ID 的权威锚点参与推导。
- 隐式权威锚点必须是状态断言；仅顺序更晚或 Evo 分数更高不构成覆盖关系。Trace 新增 protected/admitted/backfilled ID、authority key hash 和 admission reason，仍不保存正文。

## 2. V3 数据与参数冻结

- 校准集：`evaluation/evo_eval_v3/calibration.jsonl`，160 条、8 类均衡，只用于参数选择。
- 冻结验证集：`evaluation/evo_eval_v3/validation.jsonl`，160 条、8 类均衡，不复用已消费的 V2 验证集。
- 验证集 SHA-256：`218e4211d9112e2a9f889a0e272d7271b10094beb60098684fe00bac59f4f7b9`。
- 一次性 ledger：`evo-v3-08b-20260716-01`，状态 `complete`；dataset/report/implementation hash 全部核对一致。
- 校准选择：`MiG-NJU/EvoEmbedding-0.8B`，普通语义/指代 Evo 权重 `0.80`；最新状态 Evo 权重 `0.50`，Temporal Policy 权重 `0.65`。生产模式仍为 `disabled`。

## 3. 一次性合成冻结验证

真实本地 0.8B GPU 服务，160 条、960 次请求、5 次重复，0 fallback。

| 指标 | 目标 | Full 实测 | 结果 |
|---|---:|---:|---|
| Hit@1 | >= 0.85 | 0.981250 | 通过 |
| MRR | >= 0.90 | 0.990625 | 通过 |
| Recall@5 | 记录值 | 0.895833 | 记录 |
| 最新状态准确率 | >= 0.90 | 1.000000 | 通过 |
| stale suppression | >= 0.90 | 1.000000 | 通过 |
| 历史/as-of 准确率 | >= 0.90 | 1.000000 | 通过 |
| Precision@returned | >= 0.60 | 0.687500 | 通过 |
| 正确顺序增益 | >= 10pp | +40.0000pp | 通过 |
| Top-K Jaccard | >= 0.95 | 1.000000 | 通过 |
| 服务 P95 | <= 3s | 0.453s | 通过 |
| fallback | = 0 | 0 | 通过 |

消融宏平均：

| 变体 | 宏平均 |
|---|---:|
| Control | 0.531808 |
| Control + Evo 语义校准 | 0.661000 |
| Control + Temporal Policy | 0.760526 |
| Full Evo + Policy | 0.898188 |

Full 相对 Control 为 `+36.6380pp`，95% CI `[+33.0870pp, +40.1447pp]`；Full 相对 Policy-only 为 `+13.7663pp`，95% CI `[+10.8513pp, +16.6936pp]`。这些结果证明 V3 合成挑战上的独立贡献，但数据是合成且已用于工程验证，不能外推为生产收益。

## 4. LongMemEval V3 诊断

数据为官方 cleaned 500 题中的 470 条有证据检索问题。运行 940 次 Evo 请求用于两次重复稳定性；500 条答案/拒答未运行，因为未配置相互独立的 Answer/Judge。

### 4.1 证据可见性

| 指标 | 目标 | V3 实测 | 结果 |
|---|---:|---:|---|
| evidence payload coverage | >= 0.90 | 0.858437 | 失败 |
| turn candidate Recall@32 | 记录值 | 0.775284 | 记录 |
| session candidate Recall@20 | >= 0.97 | 0.992553 | 通过 |
| protected-pool 成员一致率 | 记录值 | 0.983722 | 记录 |
| source turn 压缩比例 | 记录值 | 0.481352 | 记录 |
| 最大 payload | <= 11,800 token / 64 段 / 32 候选 | 11,800 / 64 / 32 | 通过 |

相较 V3 立项时发现的 61.4% evidence coverage，turn 级适配把覆盖率提高到 85.84%，Top-20 session 召回达到 99.26%。当前主要缺口已经从“找不到证据 session”收敛为“证据 turn 没有进入 Top-32”：turn Recall@32 只有 77.53%。

全量后审计发现初版只加入候选的直接前后 turn，未完整执行逐圈向外轮询。该工程缺口已修复并新增单测；在旧报告 coverage 最低的 20 条上，label-free 定向 smoke 从 0 提升到 4.35%，但 turn Recall@32 仍为 0，证明继续扩展相邻上下文无法解决一阶段 turn 排名不足。按既定边界，本轮不利用标签补候选、不放宽 32/12K/单次调用，也不再针对已暴露的 LongMemEval 调权重。上表 470 条全量数值对应逐圈修复前的完整 V3 运行，最终代码额外包含该保守扩展修复。

### 4.2 四组检索指标

| 变体 | Recall@5 | Hit@1 | MRR@5 |
|---|---:|---:|---:|
| Control | 0.951454 | 0.887234 | 0.927518 |
| Evo-only | 0.951454 | 0.812766 | 0.885532 |
| Policy-only | 0.941099 | 0.842553 | 0.903511 |
| Full | 0.941099 | 0.810638 | 0.884291 |

Full 相对 Control：Recall@5 `-1.0355pp`、Hit@1 `-7.6596pp`、MRR@5 `-4.3227pp`。Full 相对 Control 的宏平均为 `-4.3392pp`，95% CI `[-6.2648pp, -2.5615pp]`；Full 相对 Policy-only 为 `-1.7045pp`，95% CI `[-3.1501pp, -0.3038pp]`。因此收益不能归因到 EvoEmbedding，Agent Memory 不具备 Shadow 资格。

服务侧门禁本身通过：P95 `2.156s`、0 fallback、两次重复 Top-5 Jaccard `1.0`。失败来自质量与证据覆盖，不是服务不稳定。

## 5. 发布判定

- 工程实现：完成。
- V3 合成校准/一次性冻结验证：通过。
- LongMemEval evidence coverage / 非劣化 / 归因门禁：失败。
- Agent Memory Shadow 资格：否，保持 `disabled`。
- Document 生产模式：保持 `disabled`；合成验证不能替代真实查询门禁。
- 500 条答案/拒答：未运行，缺少显式且独立的 Answer/Judge。
- 200 条真实脱敏查询、4B、7 天/1000 查询 Shadow、Canary、人工复核和签署：未完成。
- Release：`blocked`；不得填写最终项目亮点 X/Y/Z。

## 6. 验证与原始证据

```text
V3/相邻专项：75 passed
后端全量 pytest：1743 passed
Python compileall：passed
6 组 Compose config：passed
真实 GPU health：MiG-NJU/EvoEmbedding-0.8B / healthy
V3 冻结验证：160 case / 960 请求 / 0 fallback / P95 453ms
LongMemEval V3：470 case / 940 请求 / 0 fallback / P95 2156ms
报告正文键审计：3 files / 0 forbidden keys
manifest / ledger / report / implementation hash：全部一致
```

- [V3 校准 JSON](EVO_LOCAL_08B_EVAL_V3_CALIBRATION.json)
- [V3 一次性冻结验证 JSON](EVO_LOCAL_08B_EVAL_V3_VALIDATION.json)
- [V3 验证 ledger](EVO_LOCAL_08B_EVAL_V3_VALIDATION_LEDGER.json)
- [LongMemEval V3 全量诊断 JSON](EVO_LOCAL_08B_LONGMEMEVAL_RETRIEVAL_V3.json)
- [V2 历史报告](EVO_RAG_V2_GENERALIZATION_RESULT.md)

上述报告只保存 ID、哈希、模型身份、时延和数值指标，不保存 query、文档、记忆或答案正文。
