# DocFlow SAG + MySQL RAG 迁移实施计划

日期：2026-07-28
对应需求：`../requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md`

## 1. 总体路径

采用“权威层不变、派生层可替换”的迁移方式：DocFlow 继续负责上传、解析、chunk、授权、最终证据和回答；SAG 负责可重建的图谱/向量候选。关系型业务状态统一写 MySQL，SAG 向量写 Elasticsearch，ChromaDB 继续保存最终引用文本。

```text
上传/媒体抽取
  -> DocFlow MySQL 状态 + ChromaDB 权威 chunk
  -> SAG index（同一 source_chunk_id）
  -> SAG MySQL scope/graph + Elasticsearch vectors/events

检索
  -> 服务端构造 tenant/user/conversation allowlist
  -> control 与 SAG（按 mode）
  -> SAG 仅返回 source_chunk_id/score
  -> ChromaDB hydrate 权威证据
  -> DocFlow rerank/预算/拒答/引用
```

## 2. 已完成阶段

### Phase 0：上游与边界审计

- 固定 `zleap-sag==0.7.1`，核对上游 MySQL、Elasticsearch、向量、多路检索接口。
- 确认上游 `source_config_id` 动态映射与 `term` 查询不匹配；安全过滤改为服务端 MySQL 授权 UUID + Elasticsearch `_id` allowlist。
- 冻结 DocFlow 权威 chunk、引用、租户和发布门禁不被 SAG 接管。

### Phase 1：MySQL 统一关系层

- 新增 `core/relational_db.py`，为既有同步 Store 提供 MySQL 连接和有限 SQLite 方言翻译。
- 迁移 Document/Media/Session/Audit/Confirmation/Gateway/Task/Scheduler/HITL/Coordination/Workbook/Release Ledger。
- Compose 的 production/dev/evaluation 全部改为 MySQL 8.4；删除 SQLite MCP server，Google MCP Toolbox 固定到 1.6.0 MySQL prebuilt。
- 保留 SQLite 分支仅用于 pytest 临时数据库；生产默认 mysql 且可通过 `DOCFLOW_REQUIRE_MYSQL=1` 拒绝降级。

### Phase 2：SAG 隔离服务

- 新增 `services/sag_retrieval/`，包含 fail-fast 配置、Bearer 边界、Pydantic schema、运行时、scope 表、检索器和 Dockerfile。
- SAG 关系存储固定 MySQL，向量固定 Elasticsearch；直接持久化 DocFlow chunk，不调用 SAG 的文档解析/切片入口。
- 文档与媒体使用独立 resource lifecycle，删除同时清理 scope、关系记录和 ES 索引。

### Phase 3：DocFlow 接入

- `mcp/sag_retrieval.py`：mode/strategy/scope/fingerprint/transport/二次越权检查。
- `mcp/document_skills.py`：在原 RAG policy 中实现 disabled/shadow/enforce，不绕过原阈值、rerank 和引用输出。
- `mcp/document_knowledge_base.py`：发布权威 chunk、按 `source_chunk_id` 回填 ChromaDB 文本。
- `workers/document_worker.py` 与 `api/main.py`：文档、媒体 index/delete/失败清理闭环；required 模式 fail closed。

### Phase 4：验证

- 单元：全量 `1816 passed, 2 skipped`。
- MySQL：真实 8.4 round-trip；最终 MySQL + SAG 焦点 `19 passed`。
- 前端：Vitest `45 passed`，ESLint 与 production build 通过。
- Docker SAG：真实服务健康、ready、两 chunk index、vector/multi、跨租户空结果、delete 后 MySQL/ES 无残留。

### Phase 5：文档与 Docker 同步

- 更新 `.env.example`、根 README、架构、技术手册、项目分析、测试总览、模块文档、运行手册、Tracker 和 Changelog。
- 重建 production/evaluation/SAG 镜像，复核 Compose 配置与容器健康。
- 删除旧 PostgreSQL 容器但保留历史卷，避免不可恢复的数据删除。

## 3. 待执行发布阶段

### Phase 6：Shadow

1. 备份 MySQL/Elasticsearch/ChromaDB，并记录应用 commit、镜像 digest、SAG 版本和配置 hash。
2. 设置 `SAG_RAG_MODE=shadow`、`SAG_RAG_INDEX_REQUIRED=0`、`SAG_RAG_FALLBACK_TO_LEGACY=1`。
3. 至少观察 7 天和 1000 次查询；scope leak 必须为 0。
4. 对比候选覆盖、最终权威回填率、答案质量、忠实度、p95、错误率和成本；指标归属必须区分“候选召回”和“最终回答”。

### Phase 7：Canary 与 Enforce

1. 完成人工复核、独立 Judge、release ledger 签字和回滚演练。
2. 按 5% → 25% → 100% Canary 推进；每阶段只允许顺序升级。
3. 任一 scope leak、错误率增量 `>=1%`、p95/成本增量 `>20%`、答案或忠实度下降超过 2 个百分点时立即回滚到 `disabled`。
4. 只有 Canary 100% 通过后才允许把 `enforce` 作为生产默认；当前计划未到此状态。

## 4. 回滚

- 检索回滚：`SAG_RAG_MODE=disabled`，DocFlow control 链路立即恢复。
- 索引回滚：停止 `sag-retrieval` 与 Elasticsearch profile；ChromaDB 权威证据不受影响。
- 数据回滚：恢复 MySQL 备份；SAG 派生表和 ES 索引可从 DocFlow chunk 重建。
- 禁止通过删除 ChromaDB source chunks 回滚 SAG，也禁止把 SAG 文本反写为权威证据。

## 5. 完成定义

工程迁移已完成；发布迁移只有在 Phase 6/7 证据和签字齐全后才完成。任何文档、简历或对外说明都必须保留这个边界。
