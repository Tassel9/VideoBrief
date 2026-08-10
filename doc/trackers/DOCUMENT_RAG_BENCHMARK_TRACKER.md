# 多格式文档与自进化 RAG 评测 Tracker

日期：2026-07-15

| 工作项 | 状态 | 证据 |
|---|---|---|
| 结构化解析与兼容包装 | 完成 | `core/document_text_extractor.py` |
| XLSX 解析与隐藏内容隔离 | 完成，默认关闭 | `XLSX_INGEST_ENABLED=0` |
| 扫描/混合 PDF 逐页 OCR | 完成，默认关闭 | `PDF_OCR_INGEST_ENABLED=0` |
| 稳定错误码与资源预算 | 完成并实跑 | cell/block/text/worksheet-XML 四重预算；确定性 `DocumentParseError` 不重试 |
| 结构化索引与 source locator | 完成 | page/paragraph/sheet/cell/block/bbox metadata |
| 30 包/150 文件/600 case 生成 | 完成 | manifest SHA-256 `b3d58543...3b04b5`；Case Hash `6d6fc69a...a58cd` |
| 六个公开集 Manifest 与许可门禁 | 完成 | OCB ready；其余五个 blocked_requires_explicit_acceptance；数据本体未提交 |
| 指标、门禁、N/A、Bootstrap | 完成 | `document_benchmark_metrics.py` |
| 隔离 service runner 与报告 | 完成 | `run_document_benchmark.py` |
| 10 文件 PR Fake OCR smoke | 通过 | 2 包 × 5 格式，40 格式级 case |
| Paired Control Release | 已执行，门禁失败 | 600 case×5；29 failures；P95 24.70s；Judge failures 21 |
| Paired Candidate Release | 已执行，门禁失败 | 600 case×5；宏提升 +0.78pp，95% CI +0.34pp~+1.26pp，低于 +2pp |
| OCB hosted XLSX Release | 已执行，门禁失败 | 100 case/39 文件；入库 0.84；语义答案 0.3148；Faithfulness 0.7379；Judge failures 0 |
| 专项单元测试 | 通过 | 最新评测/解析/Worker 专项 41 passed；此前受影响回归 65 passed |
| 后端/前端全量测试 | 通过 | 后端 1630 passed, 2 skipped；前端 43 passed；production build 通过 |
| Docker evaluation profile | 通过 | 独立 `docflow-evaluation` project、真实 OCB 上传→Worker→索引→问答→Judge 完整运行 |
| Docker 最终同步 | 核心链路通过 | production/evaluation 镜像已重建；docflow-app 使用 latest 且 `/health` healthy、`/models` 5 项；宿主 80 端口被其他项目占用，nginx 未启动 |
| 五个受限公开集 Release | 阻塞 | 需显式许可证接受与合法材料获取，不自动代签 |
| 人工抽检 | 阻塞 | 队列已生成：Control 156、Candidate 147、OCB 29；需真实评审人签署 |
| Feature Flag 放量 | 阻止 | 完整硬门禁未通过前保持关闭 |
