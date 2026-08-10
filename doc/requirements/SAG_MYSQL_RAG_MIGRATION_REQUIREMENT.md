# DocFlow SAG + MySQL RAG 迁移需求规格

日期：2026-07-28
状态：工程实现与本地验证完成；生产默认 `disabled`，正式 Shadow、Canary、Enforce 尚未执行
上游基线：`zleap-sag==0.7.1`，核对仓库修订 `bc03e92613816b62a8b8f6af4d922e5694adb2ea`

## 1. 目标

在不删除 DocFlow 既有上传、解析、多模态、混合检索、证据引用、HITL、Memory、评测和 API 行为的前提下，引入 SAG 的图谱/向量候选召回能力，并把生产关系型状态统一到 MySQL。SAG 是可重建的派生检索层，不接管 DocFlow 的授权、原文 chunk、最终引用和发布门禁。

## 2. 不可破坏的边界

1. DocFlow 的 `DocumentStore`、`MediaStore`、会话、任务、审计、HITL、EvidenceBoard、Workbook 和发布账本继续保留原有业务语义；生产关系后端只能是 MySQL。
2. SQLite 只允许存在于 `core/relational_db.py` 的显式测试分支和测试类型兼容中，不得出现在生产 Compose、MCP、smoke、评测隔离条件或运行时默认值中。
3. ChromaDB 中的 DocFlow chunk 是最终引用的权威证据。SAG 返回的只能是 `source_chunk_id`、分数和派生 metadata；回答前必须通过 `DocumentKnowledgeBase.hydrate_sag_results()` 回填权威文本。
4. `tenant_id` 必填；`user_id`、`conv_id`、`allowed_doc_ids`、`allowed_media_ids` 由服务端已有权限关系派生，客户端参数不能扩大范围。
5. 任何跨租户、跨用户、无 `source_chunk_id` 或超出会话白名单的 SAG 结果都必须整批 fail closed，不能仅静默丢弃违规项后继续回答。
6. 文档/媒体先写 DocFlow 权威索引，再发布 SAG 派生索引；删除时先清理 SAG，`enforce` 或 `SAG_RAG_INDEX_REQUIRED=1` 下派生清理失败必须保留权威数据并返回失败。
7. 工程测试通过只表示具备 Shadow 条件，不等于线上质量门禁通过或已经发布。

## 3. 功能需求

### SAG-MYSQL-01：统一 MySQL 关系数据层

- `DOCFLOW_RELATIONAL_BACKEND` 生产默认值为 `mysql`，并支持 `DOCFLOW_REQUIRE_MYSQL=1` fail closed。
- 使用 `PyMySQL` 提供现有 Store 所需的 qmark、事务、`PRAGMA table_info` 兼容、幂等插入、upsert 和异常边界。
- MySQL 连接只从 `DOCFLOW_MYSQL_HOST/PORT/USER/PASSWORD/DATABASE` 读取；缺失配置必须阻止启动，不能回退 SQLite。
- Google MCP Toolbox 使用同一 MySQL；只读诊断工具显式标记 read，`execute_sql` 必须高风险且要求 HITL。

### SAG-MYSQL-02：SAG 服务固定为 MySQL + Elasticsearch

- SAG 独立进程使用 MySQL 保存 Article/Section/SourceChunk/SourceEvent 和 DocFlow scope 映射，使用 Elasticsearch 保存向量、实体和事件索引。
- 禁止启用上游 SQLite/LanceDB 默认组合。
- 服务入口仅暴露内部 `/health`、`/ready`、`/internal/v1/search`、`/internal/v1/index` 和删除端点；业务 API 不直接暴露 SAG。
- 内部调用必须使用 Bearer service token；错误信息不得回显 token、数据库密码或上游响应正文。

### SAG-MYSQL-03：保留 DocFlow chunk 边界

- 文档 Worker 使用 `get_document_chunks_for_sag()` 发布已经完成的 DocFlow chunk，不允许 SAG 再次解析或重新切片。
- 媒体抽取使用 `get_media_chunks_for_sag()`，以独立 `resource_id` 管理生命周期，同时保留权威 `doc_id/media_id/extraction_id`。
- 每条派生记录必须携带 `source_chunk_id`、`tenant_id`、`user_id`、`doc_id` 或 `media_id`。

### SAG-MYSQL-04：检索范围和租户隔离

- `SagRetrievalScope` 必须包含租户，并可收窄到用户、会话、显式文档、文档白名单和媒体白名单。
- SAG 服务先从 MySQL `docflow_sag_chunk_scope` 得到授权 chunk UUID，再把精确 `_id` allowlist 与 tenant routing 传给 Elasticsearch 的 vector/entity/event 阶段。
- 禁止依赖 SAG 0.7.1 对动态 `source_config_id` 文本字段的 `term` 过滤作为安全边界。
- DocFlow 客户端对返回 metadata 再做 tenant/user/doc/media 二次校验。

### SAG-MYSQL-05：路由、回填和回退

- `disabled`：不调用 SAG，完整保留现有 BM25 + ChromaDB + RRF/control 链路。
- `shadow`：SAG 与 control 双跑、记录候选差异，用户仍接收 control 结果；SAG 故障不得影响请求。
- `enforce`：采用 SAG 候选，经 ChromaDB 权威回填后继续执行 DocFlow 的阈值、rerank、上下文预算、拒答和引用逻辑。
- `SAG_RAG_FALLBACK_TO_LEGACY=1` 只允许在配置的可回退故障中回到 control；scope violation 永远不能回退放行。

### SAG-MYSQL-06：生命周期一致性

- 文档 ingest 成功后发布派生索引；终态失败必须清理已产生的 SAG 数据。
- 媒体 `success/skipped` 且文本非空时同步发布 SAG，并在 API 返回 `sag_indexed`。
- 删除文档或媒体派生资源必须清理 MySQL scope、SAG 关系记录和 Elasticsearch chunk/entity/event；返回可审计的 `sag_deleted`。
- 重复 index/delete 必须幂等，同一 DocFlow 资源不得残留旧版本派生 chunk。

### SAG-MYSQL-07：验证和发布门禁

- 全量单元测试必须零失败；生产 Store 必须在真实 MySQL 8.4 上进行 round-trip 集成测试。
- SAG 必须以真实 `zleap-sag`、MySQL 和 Elasticsearch 验证 index → vector/multi search → cross-tenant empty → delete。
- 正式 Enforce 前必须完成固定数据集 Shadow、scope leak=0、答案/忠实度不退化、延迟/成本阈值、人工签字、Canary 和回滚演练。

## 4. 当前验收记录

| 验收项 | 结果 |
|---|---|
| 后端全量单元测试 | `1816 passed, 2 skipped` |
| MySQL + SAG 最终焦点回归 | `19 passed` |
| 前端回归 | `45 passed`；ESLint / production build 通过 |
| MySQL Store round-trip | MySQL 8.4，覆盖文档、媒体、会话、任务、调度、HITL、EvidenceBoard、Workbook、审计和长路径 |
| 真实 SAG 生命周期 | 两个权威 chunk 索引成功；vector/multi 可召回；跨租户为空；删除后 MySQL scope 和 ES 均为 0 |
| 生产模式 | `SAG_RAG_MODE=disabled`，未宣称 Shadow/Canary/Enforce 已发布 |

## 5. 尚未满足的发布条件

- 尚无持续至少 7 天、1000 次真实查询的 Shadow 报告。
- 尚未完成正式质量/延迟/成本阈值签字和 Canary 5% → 25% → 100%。
- 当前 `SAG_SCHEMA_AUTO_CREATE=1` 适用于首版受控部署；成熟生产环境应在预建 schema 后设为 `0` 并执行备份/回滚演练。
