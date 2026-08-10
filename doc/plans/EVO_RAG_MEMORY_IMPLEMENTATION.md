# DocFlow EvoRAG + EvoMemory 工程实施说明

## V3 证据可见性与安全融合状态（2026-07-16）

V3 已实现 turn 级 LongMemEval 适配、长 turn 保真窗口、label 隔离、`return_budget`、`protected_top_k` admission 和 subject-safe Temporal Policy。普通语义查询只能重排 Base Top-K 成员；最新/历史查询只有形成同 stream、同 subject 的确定性权威关系时才能排除 stale/invalid 并按 Base 顺序回填。权威 subject 优先取 `entity_id / ticket_id / preference_key / fact_key`；无元数据时需要共享明确 ID 或至少两个查询实体词。隐式锚点必须是状态断言。

V3 校准集选择 0.8B 普通语义权重 `0.80`；最新状态继续使用 Evo `0.50` + Temporal Policy `0.65`。一次性合成冻结验证通过，但 LongMemEval V3 的 evidence payload coverage 只有 `0.858437`，Full 相对 Control 和 Policy-only 均退化，Agent Memory 不具备 Shadow 资格。两个生产模式继续 `disabled`，Release 继续 `blocked`。完整证据见 `../analysis/EVO_RAG_V3_EVIDENCE_SAFETY_RESULT.md`。

## V2 泛化与时序权威性状态（2026-07-16）

V2 已将统一融合拆为普通语义 Profile（默认 Evo `0.65`）与最新状态 Profile（Evo `0.50` + Temporal Policy `0.65`），旧权重变量仅作兼容回退。`TemporalAuthorityPolicy` 按结构化元数据、明确文本、可靠顺序与相关度判定 current/historical/superseded/support/invalid/out-of-time；无权威锚点时不硬判。历史和 as-of 查询单独处理，覆盖关系禁止跨隔离流推导。

160 条合成冻结验证集通过 V2 目标，但 LongMemEval 470 条外部检索中 Full 相对 Control 的 Recall@5/Hit@1/MRR@5 分别下降 3.7553pp/20.4255pp/13.9362pp，因此外部泛化门禁失败。当前代码只能保持 `disabled` 或用于后续受控 Shadow，不得进入 Canary。完整证据见 `../analysis/EVO_RAG_V2_GENERALIZATION_RESULT.md`。

## 当前结论

EvoEmbedding 已作为独立的“时序感知二阶段表示层”接入文档 RAG 和 Agent Memory。代码合入默认状态为：

- `EVO_DOCUMENT_MODE=disabled`
- `EVO_MEMORY_MODE=disabled`
- 不迁移 Chroma embedding，不重建索引，不修改公开 HTTP API。
- 工程回归通过不等于离线门禁、Shadow 或生产启用。
- XLSX 解析、OCR 和结构化定位仍由原链路负责，禁止归因给 EvoEmbedding。

## 运行链路

文档 RAG 的执行顺序为：作用域过滤 → Vector/BM25/RRF → query/metadata/business rerank → Evo 上下文重排 → relevance cutoff → 每文档限额 → Top-K。

Agent Memory 的执行顺序为：Chroma `top_k × 4` 召回 → tenant/user/document/conversation 防御过滤 → `MemoryScopePolicy.allow/rank` → Evo 记忆流重排 → scope budget → Top-K。同步 `search_by_policy()` 保留兼容；`MemoryManager.get_context()` 优先使用异步 `search_by_policy_async()`。

两个 Surface 共用 `evo-rerank-v1` HTTP 契约，但拥有独立 mode、timeout 和融合权重。任何超时、非 2xx、非法 schema、重复 ID 或模型服务异常都不重试，立即保留原排序；连续五次失败后熔断 60 秒。

## 序列规则

- 文档候选按 `doc_id + sheet/table` 分流，最多选择原始排名最高的四个流。
- PDF/DOCX 使用 `chunk_index/page`；XLSX 使用 sheet/table 与 cell row/column 恢复顺序。
- 每流最多 64 段，单请求最多 32 个候选，总预算 12K 估算 token。
- 候选优先保留，再以候选位置为中心向两侧扩展；缺少可靠顺序的流不伪造时序。
- 未进入前四流或无法可靠排序的候选保留原 Policy 分数，不被丢弃。
- Memory 流将 tenant、user、scope 和 conversation/document identity 纳入 stream key，禁止跨主体串联。

## 安全与隐私

生产部署必须使用私网 HTTPS/mTLS ingress 和 bearer token。主应用只向外部 GPU 服务发送已经授权的 query 与序列段；access log 关闭。DocFlow trace 和评测报告只保存 ID、哈希、模型身份、时延、截断标记和真实失败类型，不保存 query、文档正文或记忆正文。

服务端证书由 `docker-compose.mtls.yml` 挂载；DocFlow 客户端证书由 `docker-compose.docflow-client-mtls.yml` opt-in overlay 挂载。默认 disabled 环境不依赖证书文件，启用 Shadow/Enforce 时必须叠加对应证书配置。

服务源码、模型和 tokenizer revision 固定在 `services/evo_reranker/upstream.lock.json`。模型首次下载后计算完整 snapshot SHA-256；正式发布必须把已验证哈希写入 `EVO_MODEL_SHA256` 和 Release ledger，之后不匹配即拒绝启动。

## 配置

核心变量见 `.env.example`：

```text
EVO_DOCUMENT_MODE=disabled|shadow|enforce
EVO_MEMORY_MODE=disabled|shadow|enforce
EVO_RERANK_URL=https://private-evo.example
EVO_RERANK_TOKEN=...
EVO_DOCUMENT_WEIGHT=0.50
EVO_MEMORY_WEIGHT=0.50
EVO_DOCUMENT_SEMANTIC_WEIGHT=0.80
EVO_MEMORY_SEMANTIC_WEIGHT=0.80
EVO_DOCUMENT_TEMPORAL_EVO_WEIGHT=0.50
EVO_MEMORY_TEMPORAL_EVO_WEIGHT=0.50
EVO_DOCUMENT_TEMPORAL_WEIGHT=0.65
EVO_MEMORY_TEMPORAL_WEIGHT=0.65
EVO_DOCUMENT_ADMISSION_POLICY=protected_top_k
EVO_MEMORY_ADMISSION_POLICY=protected_top_k
EVO_RERANK_CA_CERT=/run/secrets/evo/ca.crt
EVO_RERANK_CLIENT_CERT=/run/secrets/evo/client.crt
EVO_RERANK_CLIENT_KEY=/run/secrets/evo/client.key
```

Shadow 会完整调用服务并记录 control/treatment Diff，但不改变返回顺序；只有 Enforce 会让融合分数参与 cutoff 和最终 Top-K。

V3 Profile 使用独立 160 条校准集锁定：普通语义/指代为 Evo `0.80`，最新状态为 Evo `0.50` 和 Temporal Policy `0.65`。旧 `EVO_DOCUMENT_WEIGHT/EVO_MEMORY_WEIGHT` 仅在新 Profile 变量缺失时回退。合成冻结验证通过，但 LongMemEval 外部门禁失败，因此这些参数不是生产 Release 参数。

## 模型服务部署

服务目录为 `services/evo_reranker/`。生产必须叠加 mTLS Compose：

```powershell
$env:EVO_SERVICE_TOKEN='<secret>'
$env:EVO_TLS_CERT_DIR='C:\secure\evo-tls'
docker compose `
  -f services/evo_reranker/docker-compose.yml `
  -f services/evo_reranker/docker-compose.mtls.yml `
  up -d --build
```

默认 4B；外部 GPU 小于 24GB 时用 0.8B requirements/model/revision。4B 只有在所有硬门禁通过且相对 0.8B 的质量宏平均至少增加 2pp 时才会被自动选为 Candidate，否则优先 0.8B。

`python -m services.evo_reranker.model_selection` 会读取 `nvidia-smi` 可见显存并生成 Compose env：显存不少于 24 GiB 选择 4B，否则自动选择 0.8B。本机 16 GiB 运行验证选择结果为 0.8B。

## 评测与冻结

- `evaluation/evo_dev_120.jsonl`：120 条确定性合成开发集，仅用于模型、权重和 token budget 选择，不能进入 Release 成绩。
- `evaluation/evo_eval_v2/calibration.jsonl`：160 条 V2 校准集，只允许用于 Profile、token budget 和模型档位选择。
- `evaluation/evo_eval_v2/validation.jsonl`：160 条冻结合成验证集，manifest 固定 SHA-256，正式 Candidate 默认只允许运行一次；仍不具备生产 Release 资格。
- `evaluation/evo_eval_v3/calibration.jsonl`：独立 160 条 V3 校准集，覆盖晚位置证据、长 turn、查询改写、同流不同 subject、更新、历史时间点和多证据问题。
- `evaluation/evo_eval_v3/validation.jsonl`：独立 160 条 V3 一次性冻结验证集，不复用已消费的 V2 validation，selection-ineligible 且只允许一次正式 Candidate ledger。
- `config/evaluation/evo_real_queries.manifest.json`：200 条真实脱敏查询的 fail-closed 冻结清单。当前为空，因此 Release 必须保持 blocked。
- `config/evaluation/evo_release_plan.json`：R-SE00、Paired 600、真实 200、LongMemEval 和 LoCoMo 许可边界。
- `scripts/run_evo_rerank_eval.py`：运行模型档位，记录模型 revision/hash、正确/打乱顺序、五次 Top-K 稳定性、bootstrap CI 和 P95；报告不落正文。
- `scripts/run_longmemeval_evo_eval.py`：按官方 user/assistant turn 构建顺序序列，对全部 turn 做 dense+lexical 召回，Top-20 session/Top-32 turn 进入单次 Evo 调用，再复用为 Control/Evo-only/Policy-only/Full 四消融；检索模式覆盖 470 条，答案模式未显式配置不同 Answer/Judge 时拒绝运行。
- `scripts/select_evo_parameters.py`：只接收 120 条开发集报告；先执行 Recall、fallback、P95 和稳定性门禁，再按质量宏平均选参数，质量并列时选择更小模型和更低权重。
- `config/evaluation/longmemeval_cleaned.lock.json` 与 `scripts/prepare_longmemeval.py`：按固定 Hugging Face revision、文件大小和 SHA-256 下载 cleaned 数据，并强校验 500 条答案问题与排除 30 条 abstention 后的 470 条检索问题。
- `scripts/render_evo_release_report.py`：生成固定列的 Control/目标/0.8B/4B/最终 Candidate 报告。缺失任一实测硬门禁即 blocked。
- `evaluation/evo_release_ledger.py`：按 document/agent_memory 分开记录 Shadow 和 5% → 25% → 100% Canary；任一 Surface 失败只回退对应 Surface。

开发集重建和报告渲染：

```powershell
.venv\Scripts\python.exe scripts\build_evo_dev_dataset.py
.venv\Scripts\python.exe scripts\run_evo_rerank_eval.py `
  --url https://private-evo.example `
  --token '<secret>' `
  --expected-model-revision '<locked-revision>' `
  --output data/evaluation/evo-0.8b-dev.json
.venv\Scripts\python.exe scripts\select_evo_parameters.py `
  data/evaluation/evo-*.json `
  --output data/evaluation/evo-parameter-freeze.json
.venv\Scripts\python.exe scripts\prepare_longmemeval.py
.venv\Scripts\python.exe scripts\render_evo_release_report.py
```

最终项目亮点只有在状态为 `production_enabled`、真实查询已冻结、独立 Judge/人工复核/Release ledger 全部签署且所有硬门禁通过时才自动生成；目标值不会复制到实测列。

## 发布顺序

1. 两个模式 disabled 合入。
2. 运行 Control、0.8B、4B、Paired、真实 200 和 LongMemEval，并冻结参数与全部哈希。
3. document 与 agent_memory 分别 Shadow，至少 7 天且不少于 1000 次查询。
4. 两个 Surface 分别执行 5% → 25% → 100% Canary。
5. 质量、安全、P95、成本、稳定性或可用性失败时，单独回退对应 Surface。
6. 独立 Judge、人工复核、Release ledger 全部签署后才可标记生产启用。
