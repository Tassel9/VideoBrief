# SAG + MySQL 运维手册

日期：2026-07-28
适用范围：DocFlow production/dev Docker 拓扑；当前生产模式默认 `disabled`

## 1. 数据职责

| 组件 | 职责 | 是否权威 |
|---|---|---|
| MySQL 8.4 | 文档/媒体/任务/会话/HITL/EvidenceBoard/审计/发布账本；SAG 关系与 scope | 业务状态权威 |
| ChromaDB | DocFlow 原始 chunk 和最终引用文本 | 证据权威 |
| Elasticsearch | SAG chunk/entity/event 向量索引 | 可重建派生 |
| Redis | 缓存、任务队列、实时状态 | 非权威 |
| SAG service | 受租户 scope 约束的候选召回 | 非权威 |

生产不使用 SQLite。pytest 可通过显式 `DOCFLOW_RELATIONAL_BACKEND=sqlite` 使用临时库，该分支不得进入部署配置。

## 2. 必需配置

```env
DOCFLOW_RELATIONAL_BACKEND=mysql
DOCFLOW_REQUIRE_MYSQL=1
DOCFLOW_MYSQL_HOST=mysql
DOCFLOW_MYSQL_PORT=3306
DOCFLOW_MYSQL_USER=docflow
DOCFLOW_MYSQL_PASSWORD=<secret>
DOCFLOW_MYSQL_DATABASE=docflow

SAG_RAG_MODE=disabled
SAG_RAG_SERVICE_TOKEN=<long-random-internal-token>
SAG_LLM_API_KEY=<secret>
SAG_LLM_MODEL=<model>
SAG_LLM_MAX_TOKENS=8192
SAG_EMBEDDING_MODEL=<embedding-model>
```

不要把 token/key 写入 Compose、文档、日志或 Git。`SAG_RAG_SERVICE_TOKEN` 必须在 DocFlow 与 SAG 容器中一致。
`SAG_LLM_MAX_TOKENS` 默认 `8192`，用于兼容 OpenAI-compatible Provider 的输出上限；调整前必须先用结构化提取探针验证 Provider 接受该值。DashScope 路径还应显式设置 `LLM_DATA_INSPECTION=true`，避免 SAG 发送“关闭内容检查”的专用 Header。

## 3. 启动

仅运行 DocFlow control：

```powershell
docker compose up -d --build
```

启动 SAG profile 以进行 Shadow/受控验证：

```powershell
docker compose --profile sag up -d --build mysql elasticsearch sag-retrieval docflow
```

首次受控部署可使用 `SAG_SCHEMA_AUTO_CREATE=1`。确认 MySQL 中已存在 SAG 表和 `docflow_sag_chunk_scope` 后，成熟生产环境可将其设为 `0`，此时缺表会 fail fast。

## 4. 健康检查

```powershell
docker compose ps
docker compose --profile sag exec sag-retrieval python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8091/health').read().decode())"
docker compose --profile sag exec sag-retrieval python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8091/ready').read().decode())"
docker compose exec mysql mysqladmin ping -h 127.0.0.1 -u docflow -p
```

`/health` 只表示进程存活；`/ready` 才验证 MySQL 与 Elasticsearch。SAG 没有宿主机端口，外部客户端不应直接访问内部 API。

## 5. 模式切换

| 模式 | 用户结果 | SAG 故障行为 | 适用阶段 |
|---|---|---|---|
| `disabled` | control | 不调用 SAG | 默认/回滚 |
| `shadow` | control | 记录失败并继续 control | 观测 |
| `enforce` | SAG 候选经权威回填 | 按 fallback 配置处理；scope violation 永远 fail closed | Canary 后 |

索引/删除一致性由 `SAG_RAG_INDEX_REQUIRED` 控制。Shadow 应保持 `0`；Enforce 前应评估设为 `1`，确保派生数据失配不会静默扩大。

## 6. 备份与恢复

1. 进入 Shadow/Canary 前分别备份 MySQL、ChromaDB 和 Elasticsearch，并记录 commit、镜像 digest、配置 hash 和 `zleap-sag` 版本。
2. MySQL 是业务状态权威，必须先验证可恢复备份，再升级 schema。
3. ChromaDB source chunks 不得由 SAG 回写或覆盖。
4. Elasticsearch 和 SAG 派生关系数据可从 DocFlow 权威 chunk 重建；重建时仍需逐租户发布并校验数量。

## 7. 事故处理

- scope leak 或授权异常：立即设 `SAG_RAG_MODE=disabled`，保留日志/trace，停止 SAG profile，不删除证据。
- SAG unavailable：Shadow 继续 control；Enforce 按门禁回滚，不要临时关闭 tenant/user 校验。
- index/delete 不一致：在 required 模式下保持权威操作失败状态，修复 SAG 后重试；不要先删除 MySQL/ChromaDB 权威数据。
- ES `source_config_id` 检索为空：确认使用当前 `_id` allowlist 实现，不得退回动态 text 字段的 `term` 过滤。

## 8. 当前验证与发布边界

- 工程验证：后端 `1816 passed, 2 skipped`；MySQL + SAG 焦点 `19 passed`；前端 `45 passed` 且 lint/build 通过；真实 SAG Docker 生命周期通过。
- 发布验证：正式 Shadow、Canary 和 Enforce 未执行。运维人员不得仅凭上述工程结果开启全量 Enforce。
