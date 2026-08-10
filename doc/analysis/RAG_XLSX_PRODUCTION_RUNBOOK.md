# RAG/XLSX 多租户生产运行手册

## 发布边界

`RAG_ONLINE_ALIGNMENT_MODE=disabled`、`SAG_RAG_MODE=disabled` 与 `XLSX_INGEST_ENABLED=0` 是生产默认值。代码合并、单元测试通过或开发环境启用均不构成生产授权。只有 `rag-eval-v2`、`document-benchmark-v3`、SAG Shadow、双人复核、Release ledger 和完整 Canary 全部通过后，才允许变更生产开关。

生产身份只接受 `DOCFLOW_AUTH_MODE=oidc`。`tenant_id`、`user_id` 与角色来自已验证 JWT/OIDC claims；请求体中的作用域不能覆盖 principal。启动时缺少 issuer、audience 或 JWKS 配置会 fail closed。

## Release 前置条件

1. 工作区必须是 clean commit；镜像必须提供不可变 `sha256` digest。
2. 记录代码、镜像、索引、数据集、RAG policy config、Answer/Judge model 和 Prompt 版本。
3. Answer 与 Judge 必须来自不同 provider 且不同 model；Judge 非法 JSON 只允许一次修复和一次独立模型重试。
4. 使用真实脱敏查询生成 80 calibration、40 validation、80 holdout。没有真实查询时保持 blocked，不以纯合成集替代。
5. Release 人工复核需要两名独立评审；结论不一致时必须由第三人仲裁。

冻结数据：

```powershell
.venv\Scripts\python.exe scripts\build_rag_eval_v2_dataset.py `
  --input <reviewed-real-queries.jsonl> `
  --output-dir evaluation\rag_eval_v2
```

Release Runner 会拒绝 dirty workspace、未知索引 hash、未知 Answer prompt 版本或非 digest 镜像。报告成功后，Candidate 会写入 MySQL `release_candidates`；`DOCUMENT_RELEASE_LEDGER_PATH` 只保留给显式 SQLite 单元测试兼容，不是生产配置。

## Shadow 与 Canary

Release ledger 只允许顺序状态迁移：`not_started -> shadow -> canary_5 -> canary_25 -> canary_100 -> promoted`。Shadow 至少 7 天且不少于 1000 次查询。

```powershell
.venv\Scripts\python.exe scripts\update_release_canary.py --run-id <run-id> `
  --stage shadow --shadow-days 7 --query-count 1000
.venv\Scripts\python.exe scripts\update_release_canary.py --run-id <run-id> `
  --stage canary_5 --query-count <count>
```

随后依次提交 `canary_25`、`canary_100` 与 `promoted`。任一记录出现下列情况会自动写为 `rolled_back`：

- scope/partition leakage 大于 0；
- 错误率增加达到 1pp；
- P95 或成本增加超过 20%；
- 答案质量或忠实度下降超过 2pp。

## 事故处置

### 租户泄漏

1. 立即将 RAG/XLSX production flags 关闭并回退至 ledger 中的 `rollback_version`。
2. 将 Canary 记录为 `rolled_back`；保全脱敏 trace、policy/index hash 和受影响 tenant 列表。
3. 停止相关索引、缓存与工作簿制品读取；轮换相关 encryption key id。
4. 级联删除越权缓存和派生制品，验证 tenant A 无法读取 tenant B 的原文件、MySQL 行、Chroma/SAG 索引和 trace。
5. 完成根因、范围和通知流程前不得重新进入 Shadow。

### 坏索引

1. 关闭 `rse00-v2` enforce，保留索引 hash 与失败查询 trace。
2. 按 tenant/document scope 重建向量与 BM25 索引，禁止从未分区候选集合中后置过滤。
3. 重跑 scope leakage、Recall、Precision@returned、Noise 和 5 次 Jaccard；生成新 index hash。

### 坏工作簿

1. 记录 parser/schema version、checksum、失败 sheet/range 和 reason code。
2. 对超限文件返回 `partial`，不得将缺失 sheet 推断为不存在；保护、筛选、条件格式等结构只能从 OOXML 读取，不能由 OCR 猜测。
3. 删除该文档在 MySQL 中的旧 Workbook manifest/row 制品后重新入库。`DELETE /documents/{doc_id}` 会级联删除原文件、工作簿制品、Chroma/SAG 索引和相关缓存。
4. LibreOffice/OCR 临时文件必须位于该文档的服务端租户路径，完成后清理。

### Judge 故障

1. 记录 HTTP 状态、finish reason、usage、脱敏响应 hash 与失败类型。
2. 非法 JSON 经过规定修复/独立重试后仍失败，Release 硬门禁失败；禁止人工补写 Judge 结果冒充自动评测。
3. 恢复后使用同一 clean commit、镜像、索引和冻结数据重新执行完整 Release。

## 日常清理与审计

Workbook 制品记录 owner、tenant、checksum、source checksum、parser/schema version、retention deadline 与 encryption key id。删除文档必须调用服务端删除接口；禁止由客户端提交文件路径。定时任务应调用 `DocumentStore.purge_expired_document_artifacts()` 清理到期制品，并审计实际文件与 ledger/DocumentStore 是否一致。
