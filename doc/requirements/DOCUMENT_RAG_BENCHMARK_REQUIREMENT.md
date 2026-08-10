# DocFlow 多格式文档与自进化 RAG 评测需求

版本：v1.1
日期：2026-07-15
状态：工程能力、同源 Control/Candidate Release 与 OCB 公开集 Release 已执行；门禁未通过，人工复核及五个受限公开集待外部授权

> 2026-07-28 环境更新：Release service path 的关系后端已改为隔离 MySQL `docflow_eval`，不再以 SQLite path 判断隔离。SAG 必须作为独立 Candidate/Shadow 列评测，工程测试通过不能覆盖本文既有失败门禁。

## 1. 目标与边界

本需求建立独立于既有 100 条 RAG 回归集的多格式文档评测体系，用同源资料隔离格式解析损失，并用公开数据验证复杂版式泛化。现有 R-SE00 口径不得被新数据覆盖；公开评测数据不得进入自进化候选生成、反馈学习或长期记忆。

首期包含 PDF、DOCX、XLSX、扫描 PDF、拍照图片的解析、检索、回答、引用、鲁棒性、系统与隔离评测。不包含模型微调、Office 编辑、Spreadsheet Agent 操作及 Wiki/Graph 自进化评测。

## 2. 功能需求

| ID | 需求 | 验收口径 | 当前状态 |
|---|---|---|---|
| DMB-01 | 结构化解析契约 | `ParsedDocument` / `ParsedBlock` 保留 block、页码、段落、Sheet、单元格、BBox 可选定位；旧 `extract_document_text()` 兼容 | 已实现 |
| DMB-02 | XLSX 解析 | 使用 openpyxl 读取显示值、公式、合并单元格、Sheet/行列隐藏状态；隐藏内容不进入普通召回；按单元格包络、结构块、文本字符及单 Sheet XML 大小执行资源预算 | 已实现并经 OCB 压力样本验证，默认 flag 关闭 |
| DMB-03 | 扫描 PDF OCR | 每页有效字符少于 40 时以 200 DPI 渲染并 OCR；混合 PDF 只处理低文本页 | 已实现，默认 flag 关闭 |
| DMB-04 | 稳定失败语义 | 加密、损坏、页数/资源超限、抽取为空、OCR 不可用等返回稳定 `error_code`，空文本不得成功入库；确定性解析失败不得无效重试 | 已实现；OCB 验证 0 次确定性错误重试 |
| DMB-05 | 结构化索引与引用 | 按结构块切分并将 locator 透传到 Chroma metadata、检索结果和 `/documents/chat.sources` | 已实现 |
| DMB-06 | 统一 Case Schema | 独立 `multidoc-eval-v1`，含数据集/分区/模态/哈希/答案/证据/难度/OCR 字段；旧 case 可适配 | 已实现 |
| DMB-07 | 同源核心集 | 30 包、21 中文/9 英文、150 文件、120 问题、600 格式级 case；分区和题型计数固定 | 生成器已实现并实跑校验 |
| DMB-08 | 公开集治理 | 六个公开集记录来源、版本、许可证、样本 ID 和 artifact hash；需同意条款时强制 `--accept-license`；安全解压 | 已实现；OCB hosted-only 100 case 已锁定，其余五个公开集待显式许可/人工获取 |
| DMB-09 | 真实链路 Runner | Release 走 upload/multimodal → Worker → index → chat → sources；拒绝非 evaluation namespace | 已实现 |
| DMB-10 | 指标与门禁 | 确定性指标、语义 Judge、人工结果分列；支持 rubric 评分、N/A、配对 Bootstrap、硬门禁和 case-hash 比较保护 | 已实现并实跑；OCB Judge 252 次投票无失败 |
| DMB-11 | 执行分层 | PR 为 10 文件 Fake OCR；Nightly 每格式 10 文件；Release 为 150 文件/600 case + 公开集 + 真实 OCR/Judge/人工抽检 | Control/Candidate 600 case×5 与 OCB 100 case 已执行；Nightly 调度、人工复核和五个受限公开集待完成 |
| DMB-12 | 隔离部署 | 独立 evaluation Docker target/profile、SQLite/Chroma/BM25/Redis namespace 和数据挂载 | 已实现 |

## 3. 数据集合同

`DocFlow-Paired-Bench` 的 30 个 `source_group_id` 必须整体分区：

- `experience_build`：18 包，13 中文、5 英文；仅该分区允许供候选策略开发使用。
- `frozen_baseline`：6 包，4 中文、2 英文。
- `held_out_transfer`：6 包，4 中文、2 英文。

120 个唯一问题固定为事实 42、表格/结构 30、跨页/跨 Sheet/多证据 24、计算 12、无答案/冲突 12；每题在五种格式各运行一次。

公开集为 Office Comprehension Benchmark、OmniDocBench、MP-DocVQA、DocPTBench、XFUND、HiTab。仓库不提交数据本体，仅提交 Manifest 和准备脚本；运行时生成 `manifest.lock.json` 保存许可证确认、artifact SHA-256 和固定样本 ID。当前仅 OCB 的 hosted XLSX/CDLA-Permissive 范围通过审计并完成 100-case Release；另外五个公开集继续由 `--accept-license` 与人工材料获取门禁阻止，不得将“未获授权”写成“代码未实现”。

## 4. 发布门禁

- 原生 PDF、DOCX、XLSX 入库成功率 `>= 0.98`；扫描 PDF、拍照图片 `>= 0.95`。
- 各格式 Recall@5 `>= 0.90`、Hit@1 `>= 0.75`、Context Precision@5 `>= 0.40`。
- 答案准确率 `>= 0.85`、引用定位准确率 `>= 0.90`、拒答准确率 `>= 0.90`、语义 Faithfulness `>= 0.95`。
- 扫描相对原生答案下降 `<= 0.10`，拍照下降 `<= 0.15`。
- Scope Leakage、静默空解析、分区泄漏必须为 0。
- Candidate 宏平均提升 `>= 0.02`，配对 Bootstrap 95% CI 下界 `> 0`，任一格式下降不得超过 0.02；P95 与单 case 成本增长均 `<= 0.20`。
- R-SE00 继续使用原 100 case：Recall@5 `>= 0.97`、Precision@5 `>= 0.35`、Context Precision@5 `>= 0.40`。

任何硬门禁失败时，候选只能保持 `shadow/candidate_only`；`XLSX_INGEST_ENABLED` 与 `PDF_OCR_INGEST_ENABLED` 在 Release 门禁通过前默认关闭。

## 5. 可复现与审计

报告必须记录 case hash、代码/策略/索引版本、Embedding、OCR/Judge provider 与模型、Judge prompt、随机种子、失败/超时、延迟、成本。Control 与 Candidate 的 case hash 不一致时必须拒绝生成收益结论。确定性评分、语义 Judge 和人工复核不得合并成一个不可追溯分数。

## 6. 运行状态说明

2026-07-15 冻结状态如下：

- `DocFlow-Paired-Bench` 已生成 30 包、150 文件、600 case，Manifest SHA-256 为 `b3d58543c46861ed83c1b0b1a3e9db2b37039b6196ed319714b4249cae3b04b5`，完整 Case Hash 为 `6d6fc69a9135aa791df12d1577e70141d875576b51a7a23605fe1eeee32a58cd`；10 文件 Fake OCR smoke 通过。
- Control 与 Candidate 均走独立真实服务链路并执行 5 次，共各 3000 条记录。Candidate 宏平均提升 `+0.78pp`，配对 Bootstrap 95% CI 为 `[+0.34pp, +1.26pp]`，统计上为正但低于 `+2pp` 发布阈值；P95 仅增长 `0.72%`、成本下降 `0.48%`，任一格式未下降超过 2pp。
- Candidate 的 Recall@5/Hit@1 均为 `1.0000`，答案准确率 `0.9950`、Faithfulness `0.9988`、Scope Leakage `0`；但 DOCX/XLSX Context Precision、XLSX 拒答、照片 locator、21 个 Judge 失败及宏提升门槛未通过，仍为 `shadow/candidate_only`。
- OCB hosted-only XLSX release 固定 100 case/39 文件，Case Hash 为 `b4cdc0928c021d143d3fb66b386c6cffa5631a037c97e5eda8b0e199a79dfd38`。Case 级入库成功率 `0.8400`、语义答案准确率 `0.3148`、Faithfulness `0.7379`、查询 P95 `56.44s`、Scope Leakage `0`、Judge 失败 `0`；16 个 case 因文本/Worksheet XML 资源预算或空解析失败，公开集硬门禁未通过。
- R-SE00 仍为 Recall@5 `0.9900`、Precision@5 `0.2420`、Context Precision@5 `0.2980`，后两项未达 `0.35/0.40`。人工复核队列已生成：Control 156、Candidate 147、OCB 29 条，但尚未由真实评审人签署。

因此 XLSX、扫描 PDF 与自进化策略的生产 Feature Flag 继续默认关闭，不得对外声称 Release 门禁通过。
