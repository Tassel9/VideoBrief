# DocFlow 多格式文档与自进化 RAG 评测实施计划

版本：v1.1
日期：2026-07-15
状态：代码与首轮 Release 实跑完成；质量门禁未通过，人工复核和五个受限公开集待授权

> 2026-07-28 环境更新：`scripts/run_document_benchmark.py` 现在要求 `DOCFLOW_RELATIONAL_BACKEND=mysql` 且 `DOCFLOW_MYSQL_DATABASE` 含 `eval`；旧 `DOCFLOW_DB_PATH` 命令只属于历史记录。SAG Shadow/Canary 仍需新一轮真实 service-path 报告。

## 1. 实施结果

| Phase | 交付 | 状态 |
|---|---|---|
| 0 | 现有解析、Worker、索引、chat sources、R-SE00 与多模态边界核对 | 完成 |
| 1 | `ParsedDocument` / `ParsedBlock`、XLSX、低文本页 OCR、错误码、结构化索引与 locator | 完成 |
| 2 | `multidoc-eval-v1`、旧 case adapter、分区隔离、30 包生成器、公开集 Manifest/许可证/校验和/安全解压 | 完成 |
| 3 | 确定性评分、N/A、门禁、Bootstrap、语义 Judge 三次多数接口、人工抽检清单、报告与 hash 比较保护 | 完成 |
| 4 | parser/service Runner、隔离保护、PR/Nightly/Release profile、evaluation Docker、GitHub Actions smoke | 完成 |
| 5 | 真实公开数据准备、完整 600 case、真实 OCR/Judge、10% 人工抽检、Control/Candidate 发布裁决 | 部分完成：配对 Control/Candidate 与 OCB 已裁决为 blocked；人工复核及五个受限公开集待授权 |

## 2. 关键代码映射

- 解析与错误：`core/document_text_extractor.py`
- Worker/状态：`workers/document_worker.py`、`storage/document_store.py`
- 结构化索引/引用：`mcp/document_knowledge_base.py`、`agents/react_executor.py`、`api/main.py`
- Schema/指标/报告：`evaluation/document_benchmark_*.py`
- 同源集：`evaluation/paired_bench_spec.py`、`scripts/generate_document_paired_bench.py`
- 公开集治理：`config/evaluation/public_document_benchmarks.json`、`scripts/prepare_public_document_benchmark.py`
- OCB hosted-only 适配：`scripts/prepare_office_comprehension_benchmark.py`
- 公开集就绪审计：`scripts/audit_public_document_benchmarks.py`
- Runner：`scripts/run_document_benchmark.py`
- 部署：`Dockerfile` evaluation target、`docker-compose.evaluation.yml`
- CI：`.github/workflows/document-benchmark.yml`

## 3. 执行命令

生成完整同源集：

```powershell
.venv\Scripts\python.exe scripts\generate_document_paired_bench.py --force
```

登记公开数据；受限数据必须显式接受条款：

```powershell
.venv\Scripts\python.exe scripts\prepare_public_document_benchmark.py XFUND `
  --artifact D:\datasets\xfund-normalized.jsonl `
  --expected-sha256 <sha256> `
  --accept-license
```

PR 10 文件离线 smoke：

```powershell
$env:DOCFLOW_EVALUATION_MODE='1'
$env:DOCFLOW_DB_PATH='data/evaluation/runtime/docflow-eval.sqlite3'
$env:CHROMA_PATH='data/evaluation/runtime/chroma-eval'
$env:BM25_INDEX_PATH='data/evaluation/runtime/bm25-eval'
$env:REDIS_STREAM='docflow:evaluation:jobs'
$env:XLSX_INGEST_ENABLED='1'
$env:PDF_OCR_INGEST_ENABLED='1'
.venv\Scripts\python.exe scripts\run_document_benchmark.py `
  --cases data/evaluation/ci-paired/cases.jsonl --profile pr --mode parser --fake-ocr
```

完整 Release 必须通过独立服务链路：

```powershell
$env:DOCUMENT_BENCHMARK_PROFILE='release'
docker compose -f docker-compose.evaluation.yml --profile evaluation up --build --abort-on-container-exit
```

## 4. Release 执行清单

1. 固定代码 SHA、策略版本、Embedding、OCR/Judge 模型和 prompt 版本。
2. 生成/校验完整 paired case manifest；准备六个公开集 release 子集和 lock manifest。
3. 确认 evaluation SQLite、Chroma、BM25、Redis namespace 与生产完全隔离。
4. 先跑 Control，再在相同 case hash 上跑 Candidate；运行五次稳定性。
5. 导入温度 0、三次多数的语义 Judge 结果，生成每格式 10% + 全部分歧/失败/拒答的人工复核清单。
6. 执行硬门禁与 R-SE00 regression_forgetting；失败则保持 `shadow/candidate_only`。
7. 归档 `summary.json`、`summary.md`、`cases.jsonl`、`failures.jsonl`、`comparison.md`，再决定是否打开 Feature Flag。

## 5. 2026-07-15 Release 实跑结论

- Paired Control：600 case×5，29 条链路失败；总体 Context Precision@5 `0.7270`、答案准确率 `0.9815`、Faithfulness `0.9965`。
- Paired Candidate：600 case×5，24 条链路失败；总体 Context Precision@5 `0.7312`、答案准确率 `0.9950`、Faithfulness `0.9988`。相对 Control 宏提升 `+0.78pp`，95% CI `[+0.34pp, +1.26pp]`，低于 `+2pp` 门槛。
- OCB：100 case/39 hosted XLSX，84 条成功、16 条失败；语义答案准确率 `0.3148`、Faithfulness `0.7379`、P95 `56.44s`、Judge 失败 `0`。资源预算分别稳定返回 `DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED`、`DOCUMENT_XLSX_WORKSHEET_XML_LIMIT_EXCEEDED` 与 `DOCUMENT_EMPTY`，确定性错误不重试。
- R-SE00：Recall@5 `0.9900` 通过，Precision@5 `0.2420` 与 Context Precision@5 `0.2980` 未通过。
- 结论：所有候选保持 `shadow/candidate_only`，XLSX/扫描 PDF flags 继续关闭。后续优先修复 DOCX/XLSX Context Precision、XLSX 拒答、照片 locator、复杂 Excel 问答质量和查询 P95，再使用相同 Case Hash 回归。

## 6. 未完成不等于实现缺失

公开数据下载受各数据集许可证和原始文件条款约束，人工抽检需要真实评审人。当前 OCB 已完成，OmniDocBench、MP-DocVQA、DocPTBench、XFUND、HiTab 仍需显式授权/材料获取；人工队列只生成、不伪造签名。README、简历和对外说明可以表述“完成配对与 OCB Release 评测并定位失败项”，不能表述“门禁已通过”。
