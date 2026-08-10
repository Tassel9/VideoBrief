# 部署与运维

日期：2026-07-28

本文档详解 DocFlow 的部署架构、Docker 编排、健康检查、监控告警和问题定位。

---

## 一、部署架构

```text
┌─────────────────────────────────────────────────────┐
│ Docker Compose                                      │
│                                                     │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐          │
│  │ FastAPI  │  │ Redis    │  │ ChromaDB │          │
│  │ :8000    │  │ :6379    │  │ :8000    │          │
│  └──────────┘  └──────────┘  └──────────┘          │
│                                                     │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐          │
│  │ MySQL    │  │Prometheus│  │ DocWorker│          │
│  │ :3306    │  │ :9090    │  │ （线程内）│          │
│  └──────────┘  └──────────┘  └──────────┘          │
│  sag profile: Elasticsearch :9200 + SAG :8091      │
└─────────────────────────────────────────────────────┘
```

---

## 二、Docker Compose 配置

### 2.1. 服务列表

| 服务 | 镜像 | 端口映射 | 用途 |
|---|---|---|---|
| `mysql` | mysql:8.4 | 仅内网 3306 | DocFlow 权威关系库 + MCP Toolbox + SAG 关系数据 |
| `redis` | redis:7-alpine | 6379:6379 | 缓存、队列、上下文 |
| `chromadb` | chromadb/chroma:0.5.23 | 8001:8000 | 向量索引 |
| `prometheus` | prom/prometheus:latest | 9090:9090 | 指标采集 |
| `docflow` | 本地 Dockerfile 构建 | 8010:8000（可配置） | FastAPI 应用 |
| `elasticsearch` | elasticsearch:8.17.6 | 仅 `sag` profile 内网 9200 | SAG 派生向量/实体/事件 |
| `sag-retrieval` | `services/sag_retrieval/Dockerfile` | 仅 `sag` profile 内网 8091 | Scoped vector/multi 候选 |

### 2.2. 启动命令

```bash
# 完整启动
docker compose up -d

# 仅启动依赖服务（本地开发用）
docker compose up -d mysql redis chromadb

# 构建应用镜像
docker compose build docflow

# 构建前/容器内均可执行的 Harness 退役门禁
python scripts/verify_harness_retirement.py

# 启动 SAG/Elasticsearch profile
docker compose --profile sag up -d --build

# 查看日志
docker compose logs -f docflow
docker compose logs -f redis
```

若本机已有由完整 `Dockerfile` 构建的生产镜像，只需要同步当前代码，可使用增量镜像；它会先清空基础镜像中的旧 `/app`，避免已删除文件残留：

```powershell
docker build -f Dockerfile.sync --build-arg DOCFLOW_BASE_IMAGE=docflow-docflow:latest -t docflow-docflow:harness-sync .
```

`Dockerfile.sync` 复用基础镜像的依赖与 ONNX 缓存，只用于本地代码同步和容器验证。CI/Release 仍必须执行完整 production target，不能用增量镜像证明依赖或供应链门禁。

### 2.3. Healthcheck

| 服务 | Healthcheck 方式 |
|---|---|
| MySQL | `mysqladmin ping` |
| Redis | `redis-cli -a {password} ping` |
| ChromaDB | `curl -sf http://localhost:8000/api/v1/heartbeat` |
| SAG | `/health`（存活）与 `/ready`（MySQL + Elasticsearch） |

---

## 三、应用健康检查

`GET /health` 返回 6 个应用组件健康状态。MySQL 不在该 JSON 中；MySQL 由 Compose healthcheck、应用启动期 schema 连接和 `scripts/docflow_smoke.py` 单独验证。SAG 使用自身 `/ready`。

| 组件 | 检查方式 | 说明 |
|---|---|---|
| Redis | PING 命令 | 连接 + 认证 |
| ChromaDB | heartbeat API | 向量库可用性 |
| LLM (DeepSeek) | 轻量 API 调用 | 模型可用性 |
| Qwen (百炼) | 轻量 API 调用 | 多模态可用性 |
| DocumentWorker | 状态检查 | 文档处理 Worker |
| MediaWorker | 状态检查 | 媒体处理 Worker |

返回格式：

```json
{
  "status": "healthy",
  "components": {
    "redis": {"status": "healthy", "latency_ms": 1.2},
    "chromadb": {"status": "healthy", "latency_ms": 3.5},
    "llm_api": {"status": "healthy", "latency_ms": 250},
    "worker": {"status": "healthy"},
    "qwen_provider": {"status": "healthy", "latency_ms": 180},
    "media_worker": {"status": "healthy"}
  }
}
```

---

## 四、监控

### 4.1. Prometheus 指标

`GET /metrics` 暴露 Prometheus 标准格式指标：

| 指标 | 说明 |
|---|---|
| `http_requests_total` | HTTP 请求总数（按 method/path/status） |
| `http_request_duration_seconds` | HTTP 请求延迟分位数 |
| `llm_calls_total` | LLM 调用总数（按 model/provider） |
| `llm_tokens_total` | Token 用量（input/output） |
| `cache_hit_ratio` | Prompt Cache 命中率 |
| `tool_calls_total` | 工具调用总数（按 tool_name） |
| `tool_call_duration_seconds` | 工具调用延迟 |
| `task_queue_length` | Redis Stream 任务队列长度 |
| `active_connections` | 活跃连接数 |

### 4.2. 实时监控面板

`GET /monitor` 返回 JSON 格式的实时运行状态：

```json
{
  "uptime_seconds": 86400,
  "active_requests": 3,
  "total_requests": 1523,
  "llm_usage_today": {"calls": 450, "tokens": 1250000},
  "tool_stats": {"doc_search": 89, "web_search": 12},
  "compaction_stats": {"snip": 45, "summary": 8, "reactive": 2},
  "queue_stats": {"pending": 5, "processing": 2}
}
```

### 4.3. 告警规则

`config/alerts/` 目录下的告警规则：

- LLM 调用延迟 > 5 秒
- LLM 错误率 > 5%
- Redis 连接断开
- ChromaDB 不可用
- 任务队列积压 > 100

---

## 五、Dockerfile 多阶段构建

```text
阶段 1: base（python:3.12-slim + Node.js 20.x）
  → 安装系统依赖 + curl + Node.js（MCP npx 调用）

阶段 2: dependencies
  → pip install requirements.txt
  → 预下载 ChromaDB ONNX 模型

阶段 3: production
  → 从 dependencies 复制 site-packages
  → 复制应用代码
  → 执行 Harness Retirement Verifier，发现旧 Runtime/Hook/API/配置即构建失败
  → 创建运行时目录
```

---

## 六、数据目录

| 目录 | 内容 | 持久化 |
|---|---|---|
| `mysql-data` | MySQL 业务状态和 SAG 关系/scope | Docker named volume |
| `elasticsearch-data` | SAG 派生向量/实体/事件 | Docker named volume（`sag` profile） |
| `data/chroma/` | ChromaDB 向量索引 | Docker volume |
| `data/uploads/` | 原始上传文件 | 本地 |
| `data/media/` | 原始媒体文件 | 本地 |
| `data/tool_results/` | 持久化工具结果 | 本地 |
| `data/compressed_origins/` | 压缩原文 | 本地 |
| `logs/transcripts/` | 压缩转录 | 本地 |
| `logs/` | 应用日志 | 本地 |

---

## 七、问题定位

### 7.1. 常见问题

| 现象 | 排查方向 |
|---|---|
| LLM 返回 context_length_error | `COMPACT_TOKEN_THRESHOLD` 是否过高；查看 `logs/transcripts/` 消息量 |
| 工具结果丢失 | `TOOL_RESULT_PERSIST_ENABLED` 是否为 1；查看 `data/tool_results/refs/` |
| ChromaDB 连接失败 | `docker compose up -d chromadb`；检查 `CHROMA_HOST`/`CHROMA_PORT` |
| 文档解析超时 | 检查 Redis Stream 积压；确认 document_worker 运行中 |
| 容器启动失败 | `docker compose logs docflow`；检查 `.env` 和 OIDC/MySQL 必填配置 |
| 启动时报 retired config | 删除旧 `SUPERVISOR_ENABLED`、`SUBAGENT_DAG_EXECUTION_MODE`、`EVIDENCE_BOARD_FALLBACK_POLICY`、`HITL_LEGACY_APPROVAL_ADAPTER_ENABLED`；这些变量不再兼容 |
| SAG ready 失败 | 检查 `docker compose --profile sag logs sag-retrieval elasticsearch mysql`；核对 model/key/token 和 schema |
| Redis 认证失败 | 确认 `REDIS_PASSWORD` 与 `docker-compose.yml` 一致 |

### 7.2. 日志位置

| 日志 | 路径 |
|---|---|
| 应用日志 | stdout（Docker: `docker compose logs -f docflow`） |
| 压缩转录 | `logs/transcripts/transcript_*.jsonl` |
| CompactionLearner | 内存（`GET /monitor` 查看） |

### 7.3. 调试命令

```bash
# 查看 Redis Stream 积压
docker compose exec redis redis-cli -a docflow123 XLEN docflow:jobs

# 查看 ChromaDB collection
curl http://localhost:8001/api/v1/collections

# 检查 MySQL 与 DocFlow Store 往返（不输出密码）
docker compose exec docflow python scripts/docflow_smoke.py

# 检查候选镜像不包含已退役 Harness 资产
docker compose exec docflow python scripts/verify_harness_retirement.py

# 检查 SAG ready（仅 profile 启动后）
docker compose --profile sag exec sag-retrieval python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8091/ready').read().decode())"

# 查看 Prometheus 目标状态
curl http://localhost:9090/api/v1/targets
```

---

## 八、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DOCFLOW_RELATIONAL_BACKEND` | mysql | 生产关系后端；不得改为 SQLite |
| `DOCFLOW_REQUIRE_MYSQL` | 1 | 禁止关系后端降级 |
| `DOCFLOW_MYSQL_*` | - | MySQL host/port/user/password/database |
| `DOCFLOW_MEMORY_NAMESPACE` | harness-v1 | AgentHarness 的 Redis/ChromaDB namespace；升级不得留空复用旧空间 |
| `AGENT_HARNESS_DAG_EXECUTION_MODE` | inline | Supervisor DAG 模式；生产 hardening 推荐 isolated |
| `REDIS_PASSWORD` | docflow123 | Redis 密码 |
| `DEEPSEEK_API_KEY` | - | 必填 |
| `DEEPSEEK_BASE_URL` | https://api.deepseek.com | DeepSeek API 地址 |
| `DASHSCOPE_API_KEY` | - | 阿里云百炼（多模态） |
| `CHROMA_HOST` | localhost | ChromaDB 地址 |
| `CHROMA_PORT` | 8000 | ChromaDB 端口 |
| `SAG_RAG_MODE` | disabled | disabled/shadow/enforce |
| `SAG_RAG_SERVICE_TOKEN` | - | DocFlow ↔ SAG 内部 Bearer token |
| `SAG_LLM_*` / `SAG_EMBEDDING_*` | - | SAG 模型与 embedding 配置 |

---

## 九、相关文档

| 文档 | 说明 |
|---|---|
| [README.md](../../README.md) | 项目总览 |
| [TECHNICAL_MANUAL.md](../TECHNICAL_MANUAL.md) | 技术手册总入口 |
| [SAG_MYSQL_OPERATIONS_RUNBOOK.md](../SAG_MYSQL_OPERATIONS_RUNBOOK.md) | MySQL/SAG 启动、健康、回滚和发布边界 |
| [AGENT_HARNESS_OPERATIONS_RUNBOOK.md](../AGENT_HARNESS_OPERATIONS_RUNBOOK.md) | Harness 构建门禁、namespace、Shadow/Canary 与回滚 |
