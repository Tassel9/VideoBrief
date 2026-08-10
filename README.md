# VideoBrief

VideoBrief 基于原 DocFlow 工作台扩展，是一个使用 FastAPI、MySQL、Redis、RabbitMQ、MinIO、ChromaDB 和大语言模型的视频/文档 Agent 平台。它在保留文档处理能力的同时，补充了视频异步接入、ASR 与关键帧 OCR/caption 并行解析、统一时间轴、长视频分层 Context、时间戳证据和视频评测能力。

当前核心仍是单体后端，SAG 作为隔离的派生检索 sidecar 按 profile 启动，不接管 DocFlow 的业务状态、授权和最终引用。

## 核心能力

| 能力 | 说明 |
|---|---|
| 文档上传 | 支持 `.txt` / `.md` / `.json` / `.pdf` / `.docx` / `.pptx` / `.xlsx` 文件上传；XLSX 与扫描 PDF 能力已落地但默认关闭，门禁通过后再放量。 |
| 异步处理 | 文档沿用 Redis Stream；视频使用 RabbitMQ durable queue，支持有限重试、dead-letter 和 checkpoint 续跑。 |
| 状态持久化 | 生产统一使用 MySQL 8.4 保存文档、媒体、任务、会话、HITL、EvidenceBoard、审计和发布账本；缺少 MySQL 配置时 fail closed。 |
| 媒体持久化 | MySQL 保存媒体、抽取、任务、VideoContext 与 segment；原片可写入本地对象存储或 MinIO。 |
| 视频理解 | ASR 与关键帧 OCR/caption 并行执行，dHash 去重后合并为带时间戳的统一 `VideoContext`。 |
| 长视频 Agent | 使用“全局摘要 + 最近片段 + 目标相关召回”分层 Context，输出证据可跳转回原片时间戳。 |
| 文档混合索引 | ChromaDB `documents` collection 保存权威文档/媒体 chunk，BM25 + RRF 保留为 control；可选 `zleap-sag==0.7.1` 以 MySQL + Elasticsearch 提供 scoped vector/multi 候选，再按 `source_chunk_id` 回填 ChromaDB 证据。 |
| Web 工作台 | React/Vite 浅色工作台支持媒体库、视频任务进度、失败重试、原片播放、统一时间轴、证据跳转、文档聊天和 Trace。 |
| AI Skills | 封装 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread` 等文档处理 Skill。 |
| Agent Harness | 以唯一 `AgentHarness` 统一 Direct/ReAct/Router/Supervisor/EvidenceBoard 的 Run、能力快照、Middleware、Tool/HITL、Trace 与恢复语义；旧 Orchestrator、Hook、审批路由和旧开关已退役。 |
| 变更验证 | 根据 Git/人工 ChangeSet 选择版本化 Eval，在隔离 baseline/candidate 目录执行并输出 PASS/WARN/BLOCK/INSUFFICIENT_EVIDENCE；零样本、基础设施失败和 Eval 自修改不会被判为 PASS。 |
| 知识自更新 | 将 Git diff 与验证证据写入 Experience Ledger，经 Outcome Resolver、Candidate Store 和 Wiki Checker 后生成版本化 STAGED Wiki，再用 Document-only / Document+Wiki 成对评测决定保留或回滚；不自动注入在线 Memory。 |
| 多轮问答 | 使用 Redis 管理短期对话上下文，结合文档 Top-K 片段进行 RAG 问答。 |
| Human-in-the-loop | 支持高风险工具的 durable Gate、加密 checkpoint、原 Agent Run 异步恢复、多阶段职责分离、暂停/恢复/取消、统一 API/SSE 和前端决策面板；工程能力默认关闭，需完成 Shadow/Canary 发布门禁后启用。 |
| 监控评测 | 保留 100 case R-SE00，并新增 30 包/150 文件/600 case 的多格式评测、六个公开集 Manifest、隔离真实链路 Runner、确定性/Judge/人工三层评分和发布门禁。 |
| 联网搜索 | 集成 DuckDuckGo 免费搜索，Agent 可自主调用 `web_search` 工具获取互联网最新信息，适用于实时新闻、外部标准引用和事实核查。 |

## 架构

```text
用户 / Web 工作台 / Swagger / API
  -> React/Vite frontend
  -> FastAPI
  -> MySQL 8.4（业务状态权威）
       documents / document_tasks / document_chunks / skill_invocations / media_assets / media_extractions
  -> Redis
       短期上下文 / Skill 缓存 / 视频幂等与并发协调 / 令牌桶 / docflow:jobs Stream
  -> RabbitMQ + VideoWorker
       视频 durable delivery -> ASR 与关键帧分支 -> VideoContext -> segment 索引
  -> Local ObjectStore / MinIO
       视频原片与关键帧证据
  -> DocumentWorker
       解析文档 -> 切片 -> ChromaDB 索引 -> 摘要/关键词
  -> ChromaDB
       documents collection，保存最终引用的权威文档片段和 media_extraction chunks
  -> SAG sidecar（可选 profile）
       MySQL scope/graph + Elasticsearch vector/entity/event，只返回候选 ID/score
  -> MCPToolManager
       Skill 注册、Schema 校验、缓存、熔断、fallback、统计
  -> AgentHarness
       CapabilitySnapshot -> Router/Direct/ReAct/EvidenceBoard -> Tool/HITL/Checkpoint -> Outcome/Trace
  -> Change Validation Harness
       ChangeSet -> ImpactAnalyzer -> EvalRegistry -> baseline/candidate -> GateDecision
  -> Knowledge Evolution（candidate_only）
       Git diff -> ExperienceEvent -> Candidate -> WikiChecker -> STAGED Wiki -> Paired Eval/Rollback
  -> LLM API
       摘要、关键词、纠错、问答生成
  -> Prometheus / Monitor / Evaluator
```

边界原则：

```text
MySQL：生产唯一的长期业务状态和任务结果
Redis：短期上下文、缓存、幂等协调、令牌桶和实时进度
RabbitMQ：视频任务 durable delivery、重试与 dead-letter
MinIO / 本地 ObjectStore：视频原片和关键帧证据
ChromaDB：最终引用的文档/媒体片段向量索引
Elasticsearch：SAG 可重建的派生向量、实体和事件索引
本地 data/uploads：第一版文档原始文件存储
本地 data/media：第一版媒体原始文件存储
```

## 目录结构

```text
DocFlow/
├── api/main.py                         # FastAPI 入口和 API 路由
├── agents/harness/                     # 唯一 Agent Runtime、Middleware、能力快照与退役门禁
├── agents/base.py                      # Function Calling / ReAct 执行主链路与 trace
├── agents/execution_router.py           # 请求复杂度评估与策略路由
├── core/intent_recognizer.py           # 任务意图识别
├── core/multimodal_input.py            # 多模态输入归一化
├── core/multimodal_extraction.py       # ASR/OCR/caption 适配器
├── core/video_context.py               # 统一时间轴与长视频分层 Context
├── core/video_processing.py            # FFmpeg、ASR、OCR/caption 并行处理
├── core/video_evidence.py              # 时间戳证据校验
├── core/document_text_extractor.py     # 结构化 PDF/DOCX/XLSX/PPTX 解析与扫描 PDF OCR
├── mcp/tool_manager.py                 # AI Skill/Tool 调用框架
├── mcp/document_skills.py              # 文档处理 Skills
├── mcp/document_knowledge_base.py      # ChromaDB 文档向量索引
├── mcp/sag_retrieval.py                # SAG 模式、scope、HTTP 边界与二次越权校验
├── services/sag_retrieval/             # MySQL + Elasticsearch SAG sidecar
├── core/relational_db.py               # MySQL 关系层；SQLite 仅测试兼容
├── storage/document_store.py           # MySQL 文档状态持久化
├── storage/media_store.py              # MySQL 媒体资产和抽取记录持久化
├── storage/object_store.py             # 本地/MinIO 对象存储
├── workers/document_worker.py          # Redis Stream 文档处理 Worker
├── workers/video_worker.py             # RabbitMQ 视频 Worker 与 checkpoint 恢复
├── memory/conversation_memory.py       # 多轮上下文管理
├── monitor/performance_monitor.py      # 运行监控
├── evaluation/evaluator.py             # 端到端评测
├── evaluation/harness/                 # ChangeSet、EvalRegistry、Runner 与 GateDecision
├── evaluation/document_benchmark_*.py  # 多格式 Schema、指标、Judge 与报告
├── knowledge_evolution/                # Experience/Candidate/Checker/Wiki/Eval 闭环
├── api/knowledge_evolution_routes.py   # 认证知识自更新 API
├── scripts/run_document_benchmark.py   # 隔离 parser/service 评测 Runner
├── scripts/run_knowledge_evolution_demo.py # 可复现离线闭环演示
├── frontend/                           # React/Vite Web 工作台
├── data/uploads/                       # 原始上传文件
├── data/media/                         # 原始媒体文件
├── data/chroma/                        # ChromaDB 本地运行数据
├── docker-compose.yml
├── docker-compose.dev.yml              # 能力隔离开发栈（独立端口/卷/网络）
├── Dockerfile
├── Dockerfile.sync                      # 复用既有生产基线的本地代码同步镜像（不用于 Release 冷构建）
└── doc/                                # 项目分析、计划、跟踪和变更记录
```

## 环境变量

复制示例配置：

```bash
cp .env.example .env
```

最少需要配置：

```env
DEEPSEEK_API_KEY=your_deepseek_api_key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
```

DocFlow 相关配置：

```env
DOCFLOW_RELATIONAL_BACKEND=mysql
DOCFLOW_REQUIRE_MYSQL=1
DOCFLOW_MYSQL_HOST=localhost
DOCFLOW_MYSQL_PORT=3306
DOCFLOW_MYSQL_USER=docflow
DOCFLOW_MYSQL_PASSWORD=change_me
DOCFLOW_MYSQL_DATABASE=docflow
DOCFLOW_MEMORY_NAMESPACE=harness-v1
AGENT_HARNESS_DAG_EXECUTION_MODE=isolated
AGENT_EVOLUTION_MODE=candidate_only
AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED=0
DOCFLOW_UPLOAD_DIR=./data/uploads
DOCFLOW_MEDIA_DIR=./data/media
DOCFLOW_MEDIA_MAX_BYTES=500MB
VIDEO_PROCESSING_ENABLED=1
VIDEO_QUEUE_BACKEND=rabbitmq
RABBITMQ_URL=amqp://videobrief:change_me@rabbitmq:5672/
DOCFLOW_OBJECT_STORE=minio
MINIO_ENDPOINT=minio:9000
MINIO_ACCESS_KEY=videobrief
MINIO_SECRET_KEY=change_me
```

## 隔离开发环境

需要联调 HITL Core、Context Fork、Context Package、Dead-loop、MCP、RAG Online Alignment 和候选态知识自更新时，使用独立开发栈：

```powershell
python scripts/bootstrap_dev_features.py
docker compose --env-file .env.dev.local -f docker-compose.dev.yml up --build
docker exec docflow-development-docflow-dev-1 python scripts/verify_dev_mcp_hitl.py
```

- 后端：`http://localhost:18011`
- 前端：`http://localhost:15173`
- 有效能力和依赖状态：`GET /admin/runtime-capabilities`（需要 admin token）
- 开发栈使用独立 MySQL、Redis、ChromaDB、可选 Elasticsearch/SAG、数据卷和网络；`.env.dev.local` 与 `.dev-secrets/` 禁止提交。
- `verify_dev_mcp_hitl.py` 会通过 Google MCP Toolbox 1.6.0 执行 MySQL 只读工具，并验证 `execute_sql` 写调用暂停、批准和原动作重放；脚本拒绝在非开发环境运行。
- 知识自更新在开发栈使用 `demo`，生产栈默认 `candidate_only`；二者都只允许显式进入 STAGED Wiki。HITL 在线知识发布、自动晋升和在线 Wiki 注入仍关闭。

知识自更新演示：

```powershell
python scripts/run_knowledge_evolution_demo.py
```

详见 [模块说明](doc/modules/knowledge-evolution.md) 和 [验证结果](doc/analysis/KNOWLEDGE_EVOLUTION_RESULT.md)。

RAG 对齐灰度配置：

```env
# disabled=旧 BM25+Vector+RRF；shadow=双跑但仍返回旧结果；enforce=选择共享策略
RAG_ONLINE_ALIGNMENT_MODE=disabled
RAG_RETRIEVAL_POLICY_VERSION=rse00-v1
RAG_POLICY_CANDIDATE_MULTIPLIER=4
RAG_POLICY_MAX_PER_DOCUMENT=2
```

2026-07-28 已删除旧 RAG 基线并按四臂同源契约重新评测。`policy_control / sag_vector / sag_multi` 的 Recall@5 分别为 `0.9800 / 0.9850 / 0.9750`；SAG 相对同策略控制臂没有形成可发布的质量/延迟优势，生产环境不应切换为 `enforce`。详见 `reports/sag_rag_comparison.md`。

SAG 派生检索默认关闭：

```env
SAG_RAG_MODE=disabled
SAG_RAG_URL=http://sag-retrieval:8091
SAG_RAG_SERVICE_TOKEN=<internal-token>
SAG_RAG_STRATEGY=multi
SAG_RAG_FALLBACK_TO_LEGACY=1
SAG_RAG_INDEX_REQUIRED=0
```

`shadow` 双跑但仍返回 control；`enforce` 才采用 SAG 候选。所有 SAG 候选必须先经过 tenant/user/conversation allowlist，再用 `source_chunk_id` 从 ChromaDB 回填权威文本。工程测试通过不代表 Shadow/Canary 已完成，详见 [需求](doc/requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md)、[计划](doc/plans/SAG_MYSQL_RAG_MIGRATION_PLAN.md) 和 [运维手册](doc/SAG_MYSQL_OPERATIONS_RUNBOOK.md)。

多格式解析灰度配置：

```env
XLSX_INGEST_ENABLED=0
DOCUMENT_XLSX_MAX_CELLS=500000
DOCUMENT_XLSX_MAX_BLOCKS=10000
DOCUMENT_XLSX_MAX_TEXT_CHARS=1000000
DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES=8000000
PDF_OCR_INGEST_ENABLED=0
PDF_OCR_MIN_TEXT_CHARS_PER_PAGE=40
PDF_OCR_DPI=200
DOCUMENT_MAX_PAGES=500
DOCUMENT_EVAL_JUDGE_BASE_URL=
DOCUMENT_EVAL_JUDGE_API_KEY=
DOCUMENT_EVAL_JUDGE_MODEL=
DOCUMENT_EVAL_JUDGE_MAX_TOKENS=1024
```

XLSX 会保留 Sheet、单元格范围、公式、显示值、合并单元格与隐藏状态；扫描/混合 PDF 只 OCR 低文本页。两项默认关闭，完整 Release 门禁通过前不得在生产开启。

### 多格式文档评测

生成 30 个同源资料包、150 个文件和 600 条格式级 case：

```powershell
.venv\Scripts\python.exe scripts\generate_document_paired_bench.py --force
```

评测必须设置 `DOCFLOW_EVALUATION_MODE=1`、`DOCFLOW_RELATIONAL_BACKEND=mysql`，且 `DOCFLOW_MYSQL_DATABASE`、Chroma、BM25、Redis 路径或 namespace 必须含 `evaluation/eval`，否则 Runner 会拒绝运行。Release 只能使用 `--mode service` 走真实上传、Worker、索引、问答和 sources 链路。公开集数据不提交仓库；通过 `scripts/prepare_public_document_benchmark.py` 登记许可证、SHA-256 和固定样本 ID。

2026-07-15 已完成 Paired Control/Candidate、R-SE00 当前基线和 Office Comprehension Benchmark 100 case 的真实链路运行。Paired Candidate 宏平均相对 Control 提升 `0.78` 个百分点，低于 `2` 个百分点门槛；OCB 仅 35/39 个 XLSX 文件成功入库，语义答案准确率 `0.3148`、忠实度 `0.7379`。两项均未通过发布门禁，XLSX、扫描 PDF 和 RAG Candidate 继续默认关闭。其余五个公开集仍需显式接受许可证，人工复核队列也未签字。详见 [评测需求](doc/requirements/DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md)、[实施计划](doc/plans/DOCUMENT_RAG_BENCHMARK_PLAN.md)、[Ragas 评测接入](doc/modules/ragas-evaluation.md) 与 [结果 Tracker](doc/trackers/DOCUMENT_RAG_BENCHMARK_TRACKER.md)。

多模态抽取相关配置：

```env
DASHSCOPE_API_KEY=your_dashscope_api_key
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
ASR_PROVIDER=qwen_asr
ASR_MODEL=qwen3-asr-flash
ASR_LANGUAGE=zh
ASR_ENABLE_ITN=false
ASR_FALLBACK_PROVIDER=
ASR_FALLBACK_MODEL=medium
OCR_PROVIDER=qwen_ocr
OCR_MODEL=qwen-vl-ocr
CAPTION_PROVIDER=qwen_vl
CAPTION_MODEL=qwen3-vl-plus
```

默认多模态路径使用阿里云百炼 Qwen 云端能力，适合 GitHub 开源后的 BYOK 部署。`ASR_PROVIDER=qwen_asr` 使用 Qwen-ASR，`OCR_PROVIDER=qwen_ocr` 使用 Qwen OCR，`CAPTION_PROVIDER=qwen_vl` 使用 Qwen-VL。没有配置外部 key 时，抽取 adapter 会返回 `unavailable`，不会影响服务启动和离线单测。

`/multimodal/extract` 对音频和图片继续执行同步抽取。视频上传则流式写入本地或 MinIO，并立即返回 `media_id/task_id/status`；RabbitMQ Worker 在后台调用 FFmpeg/ffprobe，按时间窗并行执行 ASR 与关键帧 OCR/caption，合并并持久化 `VideoContext` 时间轴，再把摘要和带 `start_ms/end_ms` 的 segment 写入 ChromaDB。`/documents/chat` 的 sources 会保留媒体、抽取记录和时间戳，可由前端证据卡片跳回原片播放位置。同租户、同用户、同 pipeline 的相同内容通过 Redis MD5 协调与关系库幂等键复用已有任务，重复消息不会再次执行昂贵解析。

仓库提供真实媒体基础设施验收脚本 `scripts/run_video_platform_e2e.py`。它使用真实 MP4、FFmpeg/ffprobe、RabbitMQ、Redis、MinIO 和 ChromaDB，验证异步消费、时间轴、segment RAG、长视频分层召回、时间戳证据、原片回读、重复投递幂等和原子令牌桶。脚本中的 ASR/OCR/caption 是确定性适配器，便于离线复现；正式部署仍需配置至少一组真实 provider，单独完成识别质量和 live Agent 输出验收。最近一次本地报告写入 `data/e2e/platform-report.json`（`data/` 默认不提交）。

如果需要本地 fallback，可显式配置：

```env
ASR_FALLBACK_PROVIDER=faster_whisper
OCR_PROVIDER=paddleocr
```

如果需要继续使用 OpenAI 多模态接口，可显式配置：

```env
OPENAI_API_KEY=your_openai_api_key
OPENAI_BASE_URL=https://api.openai.com/v1
ASR_PROVIDER=openai
ASR_MODEL=gpt-4o-mini-transcribe
CAPTION_PROVIDER=openai_vision
CAPTION_MODEL=your_openai_vision_model
```

## 启动

推荐使用 Docker Compose：

```bash
docker compose up -d --build
```

需要运行 SAG/Elasticsearch 时：

```bash
docker compose --profile sag up -d --build
```

服务端口：

| 服务 | 端口 |
|---|---|
| FastAPI | `8000` |
| Swagger | `http://localhost:8000/docs` |
| ChromaDB | `8001` |
| Redis | `6379` |
| MySQL | 仅 Compose 内网 `3306` |
| SAG / Elasticsearch | 仅 `sag` profile 内网 `8091` / `9200` |
| Prometheus | `9090` |
| Nginx | `80` |

健康检查：

```bash
curl http://localhost:8000/health
```

MySQL 服务启动后可运行轻量 smoke，验证权威关系库的文档/任务/chunk 往返与清理：

```bash
python scripts/docflow_smoke.py
```

前端工作台本地开发：

```bash
cd frontend
npm install
npm run dev
```

本地前后端分离运行时，可在 `frontend/.env` 中设置：

```env
VITE_DOCFLOW_API_BASE_URL=http://localhost:8000
```

## API

### 知识自更新

```bash
curl -X POST http://localhost:8000/knowledge-evolution/git-diff \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{
    "diff_text":"diff --git a/doc/rule.md b/doc/rule.md\n+++ b/doc/rule.md\n+## Rule\n+Candidate knowledge must retain Git evidence.",
    "source_ref":"commit:abc123",
    "evidence":[{"kind":"deterministic_test","ref":"pytest:full","verified_level":"deterministic_test"}],
    "reported_outcome":"success",
    "scope_id":"docflow"
  }'
```

返回 ExperienceEvent、Outcome 判定、Candidate 和 Wiki Checker 报告。校验通过后调用 `POST /knowledge-evolution/candidates/{candidate_id}/stage` 显式写入 STAGED Wiki；`GET /knowledge-evolution/wiki/search` 只检索当前 tenant 的实验 Wiki。

### 查看 Skills

```bash
curl http://localhost:8000/skills
```

### 上传文档

```bash
curl -X POST http://localhost:8000/documents/upload \
  -F "file=@examples/docflow_project_review.md"
```

响应示例：

```json
{
  "doc_id": "uuid",
  "task_id": "uuid",
  "status": "queued",
  "title": "troubleshooting",
  "file_type": "md"
}
```

### 查询任务状态

```bash
curl http://localhost:8000/documents/tasks/{task_id}
```

任务状态流：

```text
queued -> running -> success
              -> retrying
              -> failed
```

### 查询文档状态

```bash
curl http://localhost:8000/documents/{doc_id}
```

文档状态流：

```text
uploaded -> parsing -> indexing -> ready
                          -> failed
```

### 文档检索

```bash
curl -X POST http://localhost:8000/documents/search \
  -H "Content-Type: application/json" \
  -d '{"query":"文档里有哪些风险点？","doc_id":"your_doc_id","top_k":3}'
```

### 文档摘要

```bash
curl -X POST http://localhost:8000/documents/summarize \
  -H "Content-Type: application/json" \
  -d '{"doc_id":"your_doc_id"}'
```

也可以直接传文本：

```bash
curl -X POST http://localhost:8000/documents/summarize \
  -H "Content-Type: application/json" \
  -d '{"content":"这是一份项目复盘文档..."}'
```

### 关键词抽取

```bash
curl -X POST http://localhost:8000/documents/keywords \
  -H "Content-Type: application/json" \
  -d '{"doc_id":"your_doc_id"}'
```

### 文档纠错

```bash
curl -X POST http://localhost:8000/documents/proofread \
  -H "Content-Type: application/json" \
  -d '{"content":"这个文档主要讲解了系统的架构和后续待办，但是表达有一些不清楚"}'
```

### 文档多轮问答

```bash
curl -X POST http://localhost:8000/documents/chat \
  -H "Content-Type: application/json" \
  -d '{
    "message":"这份文档的核心风险是什么？",
    "user_id":"demo_user",
    "conv_id":"demo_session",
    "doc_id":"your_doc_id"
  }'
```

### 多模态抽取

归一化调试：

```bash
curl -X POST http://localhost:8000/multimodal/normalize \
  -H "Content-Type: application/json" \
  -d '{"text":"请总结这张图片","uploads":[{"filename":"chart.png","content_type":"image/png","content":"demo"}]}'
```

上传单个音频或图片并抽取文本证据：

```bash
curl -X POST http://localhost:8000/multimodal/extract \
  -F "file=@examples/chart.png" \
  -F "user_id=demo_user" \
  -F "doc_id=optional_doc_id"
```

响应示例：

```json
{
  "media_id": "uuid",
  "extraction_id": "uuid",
  "block": {
    "modality": "image",
    "status": "ready",
    "text": "[OCR]\n...\n\n[Caption]\n...",
    "filename": "chart.png",
    "content_type": "image/png",
    "size_bytes": 12345,
    "digest": "sha256",
    "metadata": {
      "media_id": "uuid",
      "doc_id": "optional_doc_id",
      "user_id": "demo_user",
      "required_pipeline": "ocr_caption",
      "extraction": {
        "status": "success",
        "provider": "composite_image",
        "pipeline": "ocr_caption"
      }
    }
  },
  "extraction": {
    "modality": "image",
    "pipeline": "ocr_caption",
    "provider": "composite_image",
    "model": "",
    "status": "success",
    "text": "[OCR]\n...\n\n[Caption]\n...",
    "confidence": null,
    "metadata": {
      "children": []
    },
    "error": ""
  },
  "context": "[Multimodal input summary]\n..."
}
```

调试查询：

```bash
curl http://localhost:8000/media/{media_id}
curl http://localhost:8000/media/{media_id}/extractions
```

## AI Skills

| Skill | 功能 |
|---|---|
| `doc_search` | 检索文档知识库片段，支持 `doc_id` 限定单篇文档。 |
| `doc_summarize` | 生成结构化摘要、核心要点和待办事项。 |
| `doc_keywords` | 抽取关键词、实体和主题。 |
| `doc_proofread` | 检查错别字、病句、表达不清和格式问题。 |
| `knowledge_search` | 兼容旧知识库检索接口。 |

每个 Skill 都通过统一 `Tool` 抽象注册，支持：

```text
name / description / input schema / output schema / category / tags
handler / timeout / cache / circuit breaker / fallback / stats
```

## 监控和评测

监控摘要：

```bash
curl http://localhost:8000/monitor
```

Prometheus 指标：

```bash
curl http://localhost:8000/metrics
```

端到端评测：

```bash
curl -X POST http://localhost:8000/eval/run
```

候选知识闭环评测：

```powershell
python scripts/run_knowledge_evolution_demo.py
```

评测包含：

```text
文档处理意图识别
文档问答质量
摘要/关键词/纠错任务的响应质量
LLM-as-Judge 四维评分
历史 baseline 回归检测
```

长期记忆生命周期评测：

```powershell
py -3.13 scripts/run_memory_eval.py `
  --output data/evaluation/memory_eval/baseline.json
```

该评测覆盖写入精确率、Recall@5、知识更新、压缩 QA 保真、TTL/LRU、软删除泄漏、保护记忆误删、跨租户泄漏、拒答、延迟和 Token 成本；固定版本 LongMemEval 与可选 DeepEval 接入方式见 [Memory 生命周期评测](doc/modules/memory-evaluation.md)。

Tool Calling Trace 级评测：

```powershell
# 只验证 Eval Harness，不构成模型效果证据
py -3.13 scripts/run_tool_calling_eval.py --oracle-smoke

# 对真实模型/Agent 已记录的 UnifiedTrace 评分
py -3.13 scripts/run_tool_calling_eval.py `
  --trace-input data/evaluation/tool_calling/candidate_traces.jsonl `
  --model your-model-name
```

该评测分别统计是否应调用、工具选择、参数 Schema/语义、依赖 DAG、缺参澄清、故障恢复、任务完成和效率；数据集、工具快照、故障注入、确定性 Grader、锁文件与 Release Gate 详见 [Tool Calling Eval](evaluation/tool_calling/README.md)。

## 当前限制

第一版有意控制范围：

```text
文档上传支持 txt / md / json / pdf / docx / pptx 的基础文本抽取
原始文件使用本地 data/uploads
异步队列使用 Redis Stream
生产数据库强制使用 MySQL；SQLite 仅用于 hermetic 单元测试
扫描版 PDF OCR、旧版 doc / ppt 和复杂版式/表格还原尚未完成
音频/图片抽取已接 adapter，但真实调用依赖外部 key 或本地可选依赖
媒体文件和抽取记录已持久化；成功/跳过且文本非空的媒体抽取已进入 RAG 索引并刷新 documents BM25
视频抽取 worker 未完成
Web 工作台是单文档 MVP，不是完整文档库、多工作区或桌面应用
租户/用户/会话隔离已接入文档与 SAG 检索；正式 Shadow/Canary 证据仍待采集
Agent Harness 核心工程和退役扫描已通过单元测试；真实流量 Shadow/Canary、P95/成本基线和签名镜像回滚演练仍待完成
知识自更新当前只覆盖 Git diff 入口、确定性提取、STAGED Wiki 和离线评测；未接入全量运行事件、在线 Wiki 注入和自动 ACTIVE 发布
```

后续可扩展：

```text
扫描版 PDF OCR / 旧版 Office 格式 / XLSX 解析
对象存储与跨主机数据库高可用
MinIO 文件存储
RabbitMQ / Kafka
文档权限控制
完整文档库管理 / 多工作区 / 桌面壳
```

## 简历表述参考

```text
DocFlow 智能文档处理助手

基于 FastAPI、MySQL、Redis、ChromaDB、SAG/Elasticsearch 和大语言模型构建面向企业文档处理场景的 AI 助手，
支持文档上传、异步解析、自动摘要、关键词抽取、文档纠错、知识库检索问答和多轮追问。
系统通过统一 AI Skill 抽象封装文档检索、摘要生成、关键词抽取和纠错优化等能力，
以 AgentHarness 统一 Agent Run、能力快照、工具权限、durable HITL 和 EvidenceBoard 协作，并通过变更影响分析自动选择隔离 Eval；
新增 Git diff → Candidate → Wiki Checker → 版本化 Wiki → 成对离线评测/回滚的知识自更新闭环；
结合 Redis Stream 实现文档处理任务异步解耦，使用 MySQL 持久化权威业务状态；SAG 只提供租户隔离的派生候选，最终引用仍回填 DocFlow 原始 chunk。
```
