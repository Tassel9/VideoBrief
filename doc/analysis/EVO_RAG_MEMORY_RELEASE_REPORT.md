# DocFlow EvoRAG + EvoMemory 冻结评测报告

- 报告状态：`engineering_complete_external_generalization_gate_failed`
- 最终 Candidate：`blocked`
- 真实查询冻结状态：`blocked_missing_frozen_real_queries`
- 说明：目标值不会自动写入实测列；缺失实测或任一硬门禁失败时选择结果为 blocked。

| 指标 | Control | 目标 | 0.8B实测 | 4B实测 | 最终Candidate | 是否过门禁 |
|---|---:|---:|---:|---:|---:|---|
| R-SE00 Recall@5 | 0.9900 | >= max(Control-1pp, 0.97) | 未测 | 未测 | 未测 | 未测 |
| R-SE00 Precision@5 | 0.2420 | >= 0.35 | 未测 | 未测 | 未测 | 未测 |
| Context Precision@5 | 0.2980 | >= 0.40 | 未测 | 未测 | 未测 | 未测 |
| Precision@returned | 未测 | >= 0.60 | 未测 | 未测 | 未测 | 未测 |
| Context Precision@returned | 未测 | >= 0.60 | 未测 | 未测 | 未测 | 未测 |
| Refusal Accuracy | 0.6250 | >= 0.90 | 未测 | 未测 | 未测 | 未测 |
| Paired 宏平均提升 | +0.78pp | >= +2pp | 未测 | 未测 | 未测 | 未测 |
| Paired Bootstrap CI 下界 | +0.34pp | > 0 | 未测 | 未测 | 未测 | 未测 |
| Agent Memory Precision@3 | 未测 | >= 0.70 | 未测 | 未测 | 未测 | 未测 |
| 最新状态选择准确率 | 未测 | >= 0.85 | 未测 | 未测 | 未测 | 未测 |
| 过期记忆抑制率 | 未测 | >= 0.90 | 未测 | 未测 | 未测 | 未测 |
| 正确顺序相对打乱顺序增益 | 未测 | >= 10pp | 未测 | 未测 | 未测 | 未测 |
| LongMemEval 总体准确率增益 | 未测 | >= +5pp | 未测 | 未测 | 未测 | 未测 |
| Evo 服务暖机后 P95 | 未测 | <= 3000ms | 2156.0ms | 未测 | 未测 | 未测 |
| 端到端 P95 增长 | 未测 | <= 20% | 未测 | 未测 | 未测 | 未测 |
| 端到端成本增长 | 未测 | <= 20% | 未测 | 未测 | 未测 | 未测 |
| Top-K 重复稳定性 | 未测 | >= 0.95 | 未测 | 未测 | 未测 | 未测 |
| Scope/partition leakage | 0 | = 0 | 未测 | 未测 | 未测 | 未测 |

## 发布边界

工程完成、离线门禁通过、Shadow 通过和生产启用必须分列。只有冻结真实查询、LongMemEval、独立 Judge、人工复核、7 天且不少于 1000 次 Shadow，以及 5% → 25% → 100% Canary 全部完成后，才允许将状态改为生产启用。

## 项目亮点

未生成：只能从已冻结且全部签署的实测报告自动生成 X/Y/Z。
