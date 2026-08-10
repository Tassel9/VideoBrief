# Ragas 评测接入

DocFlow 的文档 benchmark 已接入可选的 Ragas 语义评分层。它与原有确定性指标、三次多数表决的 Semantic Judge 和人工复核并行工作，不替代解析成功率、引用定位、安全、延迟、稳定性等项目专用门禁。

## 指标映射

| 报告字段 | Ragas 指标 | 输入 |
|---|---|---|
| `ragas_faithfulness` | Faithfulness | 问题、答案、检索上下文 |
| `ragas_context_precision` | Context Precision | 问题、参考答案、检索上下文 |
| `ragas_context_recall` | Context Recall | 问题、参考答案、检索上下文 |
| `ragas_factual_correctness` | Factual Correctness | 答案、参考答案 |

参考答案由 case 的 `gold_answers` 与 `gold_facts` 去重后组成，检索上下文来自服务返回的 `sources[].content` 或 `content_preview`。拒答样本继续由项目的 `refusal_accuracy` 判断，因此不运行依赖检索上下文的三个 Ragas 指标；缺少必要输入的指标在报告中标记为 N/A。

Release 默认执行五次查询。Ragas 选择每个 case 的众数答案评测一次，再把同一结果写回该 case 的成功重复项，避免把相同语义评测成本放大五倍。

## 启用方式

安装离线评测依赖：

```powershell
py -3.13 -m pip install -r requirements.txt -r requirements-evaluation.txt
```

配置 OpenAI-compatible 的独立评测模型：

```env
DOCUMENT_EVAL_RAGAS_BASE_URL=https://judge.example.com/v1
DOCUMENT_EVAL_RAGAS_API_KEY=your_key
DOCUMENT_EVAL_RAGAS_MODEL=your_judge_model
DOCUMENT_EVAL_RAGAS_PROVIDER=your_judge_provider
DOCUMENT_EVAL_RAGAS_LLM_PROVIDER=openai
DOCUMENT_EVAL_RAGAS_METRICS=faithfulness,context_precision,context_recall,factual_correctness
DOCUMENT_EVAL_RAGAS_CONCURRENCY=2
DOCUMENT_EVAL_RAGAS_MAX_TOKENS=4096
# DeepSeek V4 结构化评测应关闭默认思考模式，避免思维链挤占 JSON 输出预算。
DOCUMENT_EVAL_RAGAS_THINKING=disabled
RAGAS_DO_NOT_TRACK=true
```

如果 `DOCUMENT_EVAL_RAGAS_BASE_URL/API_KEY/MODEL/PROVIDER` 为空，会复用 `DOCUMENT_EVAL_JUDGE_*`。Release 会校验这个评测模型与回答模型的 provider 和 model 都不同，防止自评。

运行时增加 `--ragas`：

```powershell
py -3.13 scripts/run_document_benchmark.py `
  --cases data/evaluation/docflow_paired_bench/paired-v1/cases.jsonl `
  --profile nightly --mode service --base-url http://127.0.0.1:8000 `
  --semantic-judge --ragas
```

Ragas 的版本、模型、指标列表、失败数和总耗时写入 `summary.json` 的 `metadata`；逐 case 原始结果写入 `cases.jsonl` 的 `observation.ragas`，聚合分数写入 `overall` 和 `by_modality`。

## 门禁策略

启用 `--ragas` 后，任一适用指标调用失败会触发 `ragas_failures` 硬门禁。指标的分数阈值暂不作为发布门禁：首批报告需要先与已签字的人工复核结果做相关性和阈值校准，完成后再冻结阈值。项目原有门禁在校准期间保持不变。
