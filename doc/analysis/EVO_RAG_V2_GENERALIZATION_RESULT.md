# EvoRAG 泛化与时序权威性 V2 实测报告

> 结论：V2 工程与合成冻结验证已完成，但 LongMemEval 外部检索门禁失败，Release 继续为 `blocked`。本文结果不能生成项目亮点中的最终 X/Y/Z。

## 1. 本轮落地内容

- 文档 RAG 与 Agent Memory 共用意图分层融合：普通语义/指代使用 `0.65` Evo 权重，最新状态使用 `0.50` Evo 语义权重和 `0.65` Temporal Policy 权重；旧 `EVO_DOCUMENT_WEIGHT/EVO_MEMORY_WEIGHT` 仍是兼容回退。
- 新增确定性 `TemporalAuthorityPolicy`，角色为 `current_authority / historical_authority / superseded / support / invalid / out_of_time`，判定优先级为结构化元数据、明确文本、可靠顺序与相关度；缺少锚点或可靠顺序时回退语义融合。
- 历史/截至时间查询不会被强制改成最新状态；覆盖关系只在已隔离的 stream 内推导。
- Shadow 只记录角色和排序 Diff；Enforce 才过滤被覆盖、无效或超出时间点的候选。Trace 只落 ID、分数、Profile、角色、模型版本、时延和失败类型。
- Eval V2 提供 160 条校准集、160 条一次性冻结验证集、四组消融、真实返回预算、graded relevance、bootstrap CI 和验证 ledger。
- LongMemEval 适配器覆盖 470 条检索问题；500 条答案/拒答在未显式配置独立 Answer/Judge 时 fail closed。

## 2. 合成冻结验证结果

模型：`MiG-NJU/EvoEmbedding-0.8B`，真实本地 GPU 服务。冻结验证集 160 条，960 次请求，0 fallback，Top-K Jaccard 1.0，P95 375 ms。

| 指标 | 目标 | Full 实测 | 结果 |
|---|---:|---:|---|
| 指代 Hit@1 | >= 0.85 | 1.000 | 通过 |
| 指代 MRR | >= 0.90 | 1.000 | 通过 |
| 最新状态准确率 | >= 0.90 | 1.000 | 通过 |
| stale suppression | >= 0.90 | 1.000 | 通过 |
| 历史/as-of 准确率 | >= 0.90 | 1.000 | 通过 |
| Precision@returned | >= 0.60 | 0.797917 | 通过 |
| 正确顺序增益 | >= 10pp | +10.625pp | 通过 |
| 服务 P95 | <= 3 s | 0.375 s | 通过 |

消融宏平均：

| 变体 | 宏平均 |
|---|---:|
| Control | 0.164311 |
| Control + Evo 语义校准 | 0.394392 |
| Control + Temporal Policy | 0.738267 |
| Full Evo + Policy | 0.889675 |

Full 相对 Control 为 `+72.5364pp`，95% CI `[+70.8483pp, +74.2002pp]`；Full 相对 Policy-only 为 `+15.1409pp`，95% CI `[+11.8442pp, +18.6492pp]`。这些数字只证明该合成挑战集上的可分贡献，不能代表生产泛化收益。

## 3. LongMemEval 外部检索结果

首轮发现适配器未把 `question_date` 提供给 Evo。V2 修复后，在不改冻结权重、不增加服务调用的前提下重跑全部 470 条检索问题；同一次 Evo 响应在本地生成四组消融。结果仍未过门禁。

| 变体 | Recall@5 | Hit@1 | MRR@5 |
|---|---:|---:|---:|
| Control | 0.867730 | 0.787234 | 0.847270 |
| Evo 语义校准 | 0.849291 | 0.591489 | 0.717057 |
| Temporal Policy | 0.829787 | 0.712766 | 0.799504 |
| Full | 0.830177 | 0.582979 | 0.707908 |

Full 相对 Control：Recall@5 `-3.7553pp`、Hit@1 `-20.4255pp`、MRR@5 `-13.9362pp`。Top-20 候选召回为 `0.971206`，说明主要缺口不是一阶段没召回，而是二阶段在跨域长会话上的排序泛化不足。

分组看，Full 在 `temporal-reasoning` 的 Hit@1 从 `0.803150` 降至 `0.535433`，在 `knowledge-update` 从 `0.805556` 降至 `0.555556`，在 `multi-session` 从 `0.876033` 降至 `0.644628`。因此不能把合成验证集的高增益外推为 LongMemEval 或生产收益。

本轮不会用 LongMemEval 结果反向调权重。若继续迭代，应创建新的训练/校准版本，并把当前 LongMemEval 结果视为已暴露的诊断集；新的最终泛化门禁需要另一个未见外部集或真实冻结查询。

## 4. 发布判定

- 工程完成：是。
- 合成开发/冻结挑战集门禁：通过。
- LongMemEval 470 检索门禁：失败。
- LongMemEval 500 答案/拒答：未运行，缺少显式且相互独立的 Answer/Judge 配置。
- 200 条真实脱敏查询：缺失。
- 4B、7 天/1000 查询 Shadow、Canary、人工复核与签署：未完成。
- Release：`blocked`；Document 与 Agent Memory 生产默认均保持 `disabled`。

## 5. 原始证据

- [Dev120 V2 JSON](EVO_LOCAL_08B_DEV120_V2_RESULT.json)
- [160 条校准集 JSON](EVO_LOCAL_08B_EVAL_V2_CALIBRATION.json)
- [160 条冻结验证 JSON](EVO_LOCAL_08B_EVAL_V2_VALIDATION.json)
- [冻结验证 ledger](EVO_LOCAL_08B_EVAL_V2_VALIDATION_LEDGER.json)
- [LongMemEval 首轮 JSON](EVO_LOCAL_08B_LONGMEMEVAL_RETRIEVAL.json)
- [LongMemEval V2 四消融 JSON](EVO_LOCAL_08B_LONGMEMEVAL_RETRIEVAL_V2.json)

全部上述 JSON 已做正文键审计，未保存 query、segment、document、memory 或 answer 正文。
