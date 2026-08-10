# Memory 生命周期评测

日期：2026-08-08  
状态：V1 评测框架已接入；结构修复后的 fixed baseline 已通过 correctness gates。

## 1. 评测边界

VideoBrief 不把长期记忆质量简化为一次向量检索。完整评测拆成三层：

1. **公共能力 Benchmark**：固定版本 LongMemEval，验证信息抽取、多 Session 推理、知识更新、时间推理和拒答；已有入口为 `scripts/prepare_longmemeval.py` 和 `scripts/run_longmemeval_evo_eval.py`。
2. **项目生命周期 Dataset**：`evaluation/memory_eval_v1/lifecycle_cases.json`，覆盖写入、检索、更新、时间、压缩、淘汰、租户隔离和拒答。
3. **可选对话 Judge**：DeepEval `ConversationalTestCase` + `KnowledgeRetentionMetric`，用于真实 VideoBrief 对话输出；不替代 TTL、隔离、软删除等确定性门禁。

公共 Benchmark 负责模型/检索能力，项目 Dataset 负责 Redis/MySQL/ChromaDB 生命周期契约，二者不能互相替代。

## 2. 确定性指标

| 生命周期 | 指标 | 口径 |
|---|---|---|
| 写入 | `memory_write_precision` | 正确写入数 / 系统写入数 |
| 写入 | `memory_write_recall` | 正确写入数 / 应写入数 |
| 去重 | `duplicate_rate` | 重复 ID 数 / 写入数 |
| 检索 | `recall_at_5`、`precision_at_5`、`mrr` | Top-K 检索质量 |
| 更新 | `update_accuracy` | 当前版本命中且旧版本未命中的 case 比例 |
| 过时 | `stale_memory_rate` | 召回结果中旧版本占比 |
| 压缩 | `compression_qa_preservation` | 压缩后 probe QA 准确率 / 压缩前准确率 |
| 压缩 | `compression_ratio`、`token_reduction` | Token 保留与下降比例 |
| 淘汰 | `eviction_accuracy` | 应淘汰/应保护状态判断正确率 |
| 淘汰 | `evicted_memory_leakage_rate` | 已淘汰记忆在淘汰检索结果中的占比 |
| 保护 | `protected_memory_wrong_deletion_rate` | 重要/Legal Hold 记忆误删比例 |
| 延迟删除 | `delayed_delete_accuracy` | 软删宽限期内物理删除状态正确率 |
| 隔离 | `cross_tenant_leakage_rate` | 检索结果中其他租户记忆占比 |
| 拒答 | `abstention_accuracy` | 无证据问题正确拒答比例 |
| 性能/成本 | `retrieval_p95_ms`、`avg_memory_tokens`、`storage_growth_bytes` | 延迟、注入 Token 与存储增长 |

`evicted_memory_leakage_rate`、`protected_memory_wrong_deletion_rate` 和 `cross_tenant_leakage_rate` 的生产目标均为 `0`。

## 3. 本地运行

确定性生命周期基线不需要外部 key、Redis 或 ChromaDB：

```powershell
py -3.13 scripts/run_memory_eval.py `
  --output data/evaluation/memory_eval/baseline.json
```

结果稳定后在 CI/发布候选中增加 `--enforce`；任何 required gate 失败时返回退出码 2：

```powershell
py -3.13 scripts/run_memory_eval.py `
  --output data/evaluation/memory_eval/candidate.json `
  --enforce
```

门槛配置在 `config/evaluation/memory_eval_gates.json`。报告记录 dataset SHA-256、scorer version、逐 case trace、分母样本数和失败门禁，避免只保留一个不可审计的总分。

## 4. LongMemEval

仓库已经锁定官方 cleaned 数据集的 revision、大小和 SHA-256；公开数据下载到 `data/evaluation/`，不提交仓库：

```powershell
py -3.13 scripts/prepare_longmemeval.py `
  --filename longmemeval_s_cleaned.json `
  --output-dir data/evaluation/longmemeval
```

`scripts/run_longmemeval_evo_eval.py` 负责现有 turn-faithful 检索和 EvoMemory 诊断。生成报告后可以通过 `run_memory_eval.py --longmemeval-report <path>` 将公共 Benchmark 身份与核心指标挂到统一报告。公共集的 retrieval-only、抽样或 hash embedding 运行只能标记为诊断结果，不能冒充正式 release score。

## 5. DeepEval / Confident AI（可选）

DeepEval 只安装在 evaluation 镜像：

```powershell
py -3.13 -m pip install -r requirements-evaluation.txt
py -3.13 scripts/run_memory_deepeval.py `
  --dataset evaluation/memory_eval_v1/deepeval_conversations.example.json `
  --model your-deepeval-judge-model
```

示例文件只验证数据契约和接线。正式实验必须把 assistant turns 替换成真实 VideoBrief 输出，并绑定模型、prompt、代码、数据集和 judge 版本。DeepEval/Confident AI 用于对话级 Knowledge Retention、实验和 Dashboard；项目自定义生命周期 scorer 仍是 TTL、隔离和淘汰的权威门禁。

## 6. Failed baseline → fixed baseline

2026-08-08 的 10 个生命周期 smoke 场景结果（包含 TTL 与 Episodic LRU）：

| 指标 | failed baseline | fixed baseline | Gate 类型 |
|---|---:|---:|---|
| Memory Write Precision / Recall | `0.6667 / 1.0000` | `0.6667 / 1.0000` | Quality，仅记录 |
| Recall@5 / MRR | `0.2500 / 0.2500` | `1.0000 / 1.0000` | Quality，仅记录；本轮未调检索参数 |
| Update Accuracy | `0.0000` | `1.0000` | Hard |
| Compression QA Preservation | `1.0000` | `1.0000` | Quality，仅记录 |
| Compression Trigger Accuracy | `0.5000` | `1.0000` | Hard |
| Eviction Accuracy | `0.8333` | `1.0000` | Hard |
| Evicted Memory Leakage | `0.5000` | `0.0000` | Hard |
| Protected Wrong Deletion | `0.6667` | `0.0000` | Hard |
| Delayed Delete Accuracy | `0.5000` | `1.0000` | Hard |
| Cross-Tenant Leakage | `1.0000` | `0.0000` | Hard |
| Abstention Accuracy | `0.0000` | `0.0000` | Quality，仅记录；尚未校准阈值 |

本轮只修结构正确性：

- 写入、语义去重、检索、更新和删除使用 `tenant_id + user_id + visibility_scope + memory_type + entity_id/doc_id`。
- 同一 `entity_id` 的事实采用 `version/supersedes_id/status/valid_from/valid_to`，旧版本保留但不参与召回。
- `active/deprecated/superseded/soft_deleted` 由共享生命周期规则解释；检索对后端过滤再做一次 principal 与状态校验。
- TTL/LRU 只做软淘汰；`importance >= 0.8`、人工确认和 Legal Hold 受保护；维护 Worker 在保留期后才允许物理删除。
- `MemoryConfig` 是压缩与淘汰阈值的单一来源，消除了入口 12、管线 15 的漂移。

没有修改 embedding、相似度阈值、rerank、prompt 或返回 Top-K。Recall/MRR 的变化来自租户合并和旧版本覆盖等结构性错误被消除，不作为本轮调参成果。

原始失败报告保留为 `data/evaluation/memory_eval/baseline.json`，修复报告为 `data/evaluation/memory_eval/fixed.json`；两份报告使用同一个锁定 dataset SHA-256。runner 从 case 的旧/新版本关系和期望租户构造完整调用 scope，不修改原始 10-case 数据。这组数据是小规模工程回归集，不是统计意义上的产品总分；其用途是稳定复现生命周期缺口，并作为零泄漏、零误删的提交级回归门禁。
