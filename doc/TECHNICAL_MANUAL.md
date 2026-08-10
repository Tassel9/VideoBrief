# DocFlow 技术手册

日期：2026-07-28（AgentHarness + SAG + MySQL-only 架构同步）

本文档是 DocFlow 技术手册的总入口。每个核心模块的详细说明见 `doc/modules/` 目录。

---

## 一、项目概述

DocFlow 是基于大语言模型的智能文档处理助手，面向企业知识文档、制度文件、会议纪要和项目资料等场景。核心闭环：文档上传 → 异步解析 → 向量索引 → RAG 问答 → ReAct 工具调用 → Agent Memory → 可视化工作台。

当前核心是 FastAPI 单体后端 + React/Vite 前端；SAG 是可选的隔离检索 sidecar，默认不参与用户结果。

---

## 二、模块文档索引

| 模块 | 文档 | 一句话职责 |
|---|---|---|
| Agent 框架 | [agent-framework.md](modules/agent-framework.md) | 唯一 AgentHarness、能力快照、ReAct、Middleware 与 durable HITL |
| 上下文压缩 | [context-compaction.md](modules/context-compaction.md) | 四层压缩管线、工具结果持久化、原文回读、自适应学习 |
| RAG 检索 | [rag-retrieval.md](modules/rag-retrieval.md) | 混合检索、BM25+RRF、中文 Embedding、评测体系 |
| 多智能体协作 | [multi-agent.md](modules/multi-agent.md) | Critic/Supervisor/Synthesis/Router/Pipeline 协作模式 |
| 工具框架 | [tool-framework.md](modules/tool-framework.md) | MCP 工具注册、Schema 校验、缓存、熔断、Skill 扫描 |
| 文档处理链路 | [document-pipeline.md](modules/document-pipeline.md) | 上传→解析→切片→索引→摘要→关键词 全链路 |
| 多模态处理 | [multimodal.md](modules/multimodal.md) | 音频 ASR、图片 OCR/VL、媒体入库与 RAG |
| LLM 客户端 | [llm-client.md](modules/llm-client.md) | 统一调用接口、Prompt Cache、租户注入、流式、容错 |
| Memory 管理 | [memory.md](modules/memory.md) | Agent Memory、会话管理、MemoryScopePolicy |
| 部署与运维 | [deployment.md](modules/deployment.md) | Docker Compose、健康检查、Prometheus、问题定位 |

---

## 三、系统架构

### 架构总览

```text
用户 / Web 工作台 / Swagger / API
  → React/Vite frontend（端口 5173）
  → FastAPI（端口 8000）
  → MySQL 8.4（全部权威关系状态）
  → Redis（端口 6379，短期上下文 + 任务队列）
  → DocumentWorker（Redis Stream，异步文档处理）
  → ChromaDB（端口 8000，向量索引）
  → SAG/Elasticsearch（可选 profile，受 scope 约束的派生候选）
  → MCPToolManager（工具注册/校验/缓存/熔断）
  → AgentHarness（统一 Run、能力快照、策略、多智能体、HITL 与 Trace）
  → LLM API（DeepSeek + Qwen 多模态）
```

### 存储边界

| 存储 | 用途 | 可丢失 |
|---|---|---|
| MySQL 8.4 | 长期业务状态、文档/媒体/任务/HITL/EvidenceBoard/审计/发布账本 | 否 |
| Redis | 短期上下文、Skill 缓存、任务队列、实时进度 | 是（重启后重放） |
| ChromaDB | 文档片段向量、媒体抽取向量、Agent Memory 向量 | 可重建 |
| Elasticsearch | SAG chunk/entity/event 派生向量索引 | 可重建 |
| 本地文件 | 原始上传、原始媒体 | 否 |

---

## 四、技术栈

| 层次 | 技术 | 版本 |
|---|---|---|
| Web 框架 | FastAPI | 0.115.x |
| 数据库 | MySQL + PyMySQL | 8.4 / 1.1.1 |
| 缓存/队列 | Redis | 7.x |
| 向量库 | ChromaDB | 0.5.23 |
| 派生检索 | zleap-sag + Elasticsearch | 0.7.1 / 8.17.6 |
| LLM SDK | Anthropic Python SDK | - |
| 中文分词 | jieba | 0.42.x |
| 关键词检索 | rank-bm25 | 0.2.x |
| 中文 Embedding | sentence-transformers | ≥2.7.0 |
| 文档解析 | pypdf / python-docx / python-pptx | - |
| 监控 | prometheus-client | 0.21.x |
| 前端 | React + Vite + Tailwind | - |
| 容器化 | Docker + Docker Compose | - |

---

## 五、目录结构

```text
DocFlow/
├── api/main.py                    FastAPI 入口和全部 API 路由
├── agents/                        Agent 框架（AgentHarness、BaseAgent、Router、Compactor）
├── core/                          基础设施（LLM Client、Embedding、安全、租户）
├── mcp/                           工具框架（ToolManager、Skills、KnowledgeBase）
├── storage/                       数据持久化（DocumentStore、MediaStore）
├── workers/                       异步任务（DocumentWorker）
├── memory/                        记忆与会话管理
├── monitor/                       监控与告警
├── evaluation/                    R-SE00 与多格式文档评测 Schema/指标/报告
├── gateway/                       飞书渠道适配
├── skills/                        AI Skill 定义文件
├── config/                        配置（Prompt 模板、Prometheus）
├── tools/                         工具集（导出引擎等）
├── frontend/                      React/Vite Web 工作台
├── services/sag_retrieval/        SAG scoped retrieval sidecar
├── tests/                         测试用例（1816 passed，2 skipped）
├── data/                          运行时数据
├── docker-compose.yml             Docker 服务编排
├── Dockerfile                     多阶段构建
└── doc/                           项目文档
    ├── requirements/              需求规格
    ├── plans/                     实施方案
    ├── trackers/                  进度追踪
    ├── analysis/                  架构分析
    ├── modules/                   模块技术详解 ← 新增
    └── TECHNICAL_MANUAL.md        本文档（总入口）
```

---

## 六、快速开始

```bash
# 1. 虚拟环境
python -m venv .venv && .venv\Scripts\activate

# 2. 依赖
pip install -r requirements.txt

# 3. 配置
cp .env.example .env  # 编辑填入 DEEPSEEK_API_KEY

# 4. 启动依赖服务
docker compose up -d redis chromadb

# 5. 启动应用
uvicorn api.main:app --reload --port 8000

# 6. 前端（另一个终端）
cd frontend && npm install && npm run dev
```

---

## 七、API 接口速查

| 分类 | 关键端点 |
|---|---|
| 文档 | `POST /documents/upload` `POST /documents/chat` `GET /documents/{id}` |
| 对话 | `POST /chat` `POST /chat/stream` `GET /conversations` |
| 媒体 | `POST /media/upload` `GET /media/{id}` |
| 系统 | `GET /skills` `GET /health` `GET /metrics` `POST /eval/run` |
| Agent | `GET /a2a/agent-cards` `GET /a2a/agent-card/{type}` |
| 流式 | `POST /documents/chat/stream` |

---

## 八、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | - | 必填 |
| `COMPACT_TOKEN_THRESHOLD` | 50000 | 压缩触发估算阈值 |
| `CONTEXT_COMPACTION_PIPELINE_ENABLED` | 1 | 压缩管线开关 |
| `DOCFLOW_TENANT_RUNTIME_ENABLED` | 0 | 租户运行时（灰度） |
| `DOCFLOW_MEMORY_NAMESPACE` | harness-v1 | AgentHarness Redis/ChromaDB namespace |
| `AGENT_HARNESS_DAG_EXECUTION_MODE` | inline | Supervisor DAG 模式；hardening 推荐 isolated |
| `CRITIC_ENABLED` | 0 | Critic 审查 |

---

## 九、测试

```bash
python -m pytest -q                              # 全量（要求 Python 3.10+）
python -m pytest tests/xxx -q                    # 指定模块
python scripts/verify_harness_retirement.py       # 旧 Runtime/Hook/API/配置退役扫描
python scripts/run_knowledge_evolution_demo.py    # candidate-only 知识闭环与成对评测
cd frontend && npm test                          # 前端
```

---

## 十、相关文档

| 文档 | 路径 |
|---|---|
| 模块详解 | [doc/modules/](modules/) |
| 架构分析 | [PROJECT_ANALYSIS.md](PROJECT_ANALYSIS.md) |
| 实施进度 | [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| 变更记录 | [PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md) |
| 需求规格 | [requirements/](requirements/) |
| 实施方案 | [plans/](plans/) |
| 向量混合检索 | ChromaDB 向量索引 + BM25 关键词检索 + RRF 融合排序 |
| 多模态输入 | 音频 ASR、图片 OCR/VL 已接入，文本抽取进入文档向量索引 |
| RAG 问答 | 文档/媒体检索增强生成，支持 sources 证据追溯 |
| ReAct 工具调用 | LLM 自主决策工具选择，executor 执行并持久化 observation trace |
| Agent Memory | 对话输出写入长期记忆，后续按语义检索注入上下文 |
| 多智能体协作 | Critic 审查修订、Supervisor DAG 分解、SynthesisAgent 综合、ExecutionRouter 策略路由 |
| 上下文压缩 | 四层渐进式压缩管线，工具结果持久化，压缩原文可回读 |
| Web 工作台 | React/Vite/Tailwind 单文档工作台，支持上传、聊天、证据面板 |
| 监控与评测 | Prometheus 指标、100 条固定 R-SE00，以及 30 包/150 文件/600 case 多格式评测；2026-07-15 已完成 Paired Control/Candidate 与 OCB 真实 Release，门禁未通过，候选保持关闭 |

---

## 二、系统架构

### 1. 架构总览

```text
用户 / Web 工作台 / Swagger / API
  → React/Vite frontend（端口 5173）
  → FastAPI（端口 8000）
  → DocumentStore（MySQL）
       documents / document_tasks / document_chunks / react_tool_traces
  → MediaStore（MySQL）
       media_assets / media_extractions
  → Redis（端口 6379）
       短期上下文 / Skill 缓存 / 任务队列（docflow:jobs Stream）
  → DocumentWorker
       解析文档 → 切片 → ChromaDB 索引 → 摘要/关键词
  → ChromaDB（端口 8000）
       documents / knowledge_base / agent_memory
  → MCPToolManager
       Skill 注册、Schema 校验、缓存、熔断、fallback
  → AgentHarness（唯一 Runtime）
       CapabilitySnapshot / Middleware / Direct / ReAct / EvidenceBoard
       CriticAgent / SupervisorAgent / SynthesisAgent / ExecutionRouter
       AgentPipeline / CostTracker / PromptRegistry / AgentTool
  → LLM API
       DeepSeek / Qwen 多模态
```

### 2. 存储边界

| 存储 | 用途 | 数据特征 |
|---|---|---|
| MySQL | 长期业务状态、文档元信息、任务结果、媒体审计记录 | 权威持久化，需备份与 schema 管理 |
| Redis | 短期对话上下文、Skill 缓存、任务队列、实时进度 | 可丢失，重启后重放 |
| ChromaDB | 文档片段向量、媒体抽取文本向量、Agent Memory 向量 | 可重建，索引文件持久化 |
| 本地文件系统 | 原始上传文件（`data/uploads`）、原始媒体文件（`data/media`） | 首版方案 |

### 3. 多智能体协作架构

```text
AgentHarness（共享 canonical run_id + CapabilitySnapshot）
  ├─ ExecutionRouter         两级复杂度评估 → direct / boundedReAct / planSolve
  ├─ SupervisorAgent         LLM 任务分解 + DAG 拓扑执行
  ├─ AgentPipeline           2-5 步顺序执行 + 上下文压缩
  ├─ CriticAgent             5 维度审查（完整性/准确性/安全性/格式/引用）+ 修订闭环
  ├─ SynthesisAgent          并行结果 LLM 综合为单一报告
  ├─ AgentTool               Agent 包装为 MCP Tool（深度 ≤2）
  ├─ CostTracker             Token 成本 + 预算告警
  └─ PromptRegistry          YAML 版本化 prompt + 运行时版本 trace
```

---

## 三、技术选型

| 层次 | 技术 | 版本 | 选型理由 |
|---|---|---|---|
| Web 框架 | FastAPI | 0.115.x | 异步原生、自动 OpenAPI、类型安全 |
| 服务容器 | Uvicorn | 0.32.x | ASGI 高性能服务器 |
| 数据校验 | Pydantic | 2.10.x | FastAPI 原生集成、类型推导 |
| 数据库 | MySQL + PyMySQL | 8.4 / 1.1.1 | 统一租户关系状态、事务与多进程访问 |
| 缓存/队列 | Redis | 7.x | Stream 任务队列、短期上下文、Skill 缓存 |
| 向量数据库 | ChromaDB | 0.5.23 | 嵌入式部署、ONNX 默认 Embedding |
| LLM 客户端 | Anthropic Python SDK | - | 统一 OpenAI/Anthropic 兼容接口 |
| 中文分词 | jieba | 0.42.x | BM25 检索预处理 |
| 关键词检索 | rank-bm25 | 0.2.x | 精确术语匹配，RRF 融合 |
| 中文 Embedding | sentence-transformers | ≥2.7.0 | bge-large-zh-v1.5 等模型支持 |
| 文档解析 | pypdf / python-docx / python-pptx | - | 主流办公文档格式覆盖 |
| 文档导出 | reportlab / python-docx | - | PDF/DOCX 生成 |
| 监控 | prometheus-client | 0.21.x | 标准指标暴露格式 |
| 前端 | React + Vite + Tailwind | - | 轻量工作台 |
| 飞书集成 | lark-oapi | ≥1.6.0 | 飞书服务端 SDK |
| 容器化 | Docker + Docker Compose | - | 标准化部署 |

---

## 四、目录结构

```text
DocFlow/
├── api/main.py                    FastAPI 入口和全部 API 路由
├── agents/                        Agent 框架核心
│   ├── base.py                    BaseAgent（ReAct 循环、LLM 调用、窗口管理）
│   ├── harness/                   唯一 Agent Runtime、能力快照、Middleware、退役门禁
│   ├── context_compactor.py       四层上下文压缩管线
│   ├── general_agent.py           通用对话 Agent
│   ├── critic_agent.py            回答质量审查 Agent
│   ├── execution_router.py        复杂度评估与策略路由
│   └── ...
├── core/                          核心基础设施
│   ├── llm_client.py              LLM 调用客户端
│   ├── context_optimizer.py       Headroom 上下文优化
│   ├── compaction_learner.py      压缩参数自适应学习
│   ├── tool_result_store.py       工具结果持久化存储
│   ├── compressed_origin_store.py 压缩原文存储与回读
│   ├── prompt_cache.py            Prompt 缓存
│   ├── security.py                身份认证（Principal）
│   ├── tenant_runtime.py          租户运行时配置
│   ├── embedding_factory.py       中文 Embedding 工厂
│   └── ...
├── mcp/                           MCP 工具框架
│   ├── tool_manager.py            工具注册、校验、缓存、熔断
│   ├── document_skills.py         文档处理 Skills
│   └── document_knowledge_base.py ChromaDB 向量索引
├── storage/                       数据持久化
│   ├── document_store.py          MySQL 文档状态
│   └── media_store.py             MySQL 媒体资产
├── workers/                       异步任务
│   └── document_worker.py         Redis Stream 文档处理 Worker
├── memory/                        记忆管理
│   └── conversation_memory.py     多轮上下文管理
├── monitor/                       运行监控
│   └── performance_monitor.py     性能监控与告警
├── evaluation/                    端到端与多格式评测
│   ├── evaluator.py               通用评测
│   └── document_benchmark_*.py    多格式 Schema、指标、Judge、报告
├── gateway/                       飞书渠道适配
├── skills/                        AI Skill 定义文件
├── config/                        配置文件
│   ├── prompts/                   YAML 版本化 prompt 模板
│   └── prometheus.yml             Prometheus 配置
├── tools/                         工具集（导出引擎等）
├── frontend/                      React/Vite Web 工作台
├── tests/                         测试用例
├── data/                          运行时数据（uploads / media / chroma / docflow）
├── docker-compose.yml             Docker 服务编排
├── Dockerfile                     多阶段构建
└── doc/                           项目文档
    ├── requirements/              需求规格
    ├── plans/                     实施方案
    ├── trackers/                  进度追踪
    └── analysis/                  架构分析
```

---

## 五、核心模块详解

### 1. LLM 调用链路

LLM 调用统一经过 `core/llm_client.py`，支持以下特性：

- OpenAI 兼容接口（通过 Anthropic SDK 适配）
- Provider Prompt Caching（OpenAI cached token / Anthropic cache read-create）
- 租户级模型参数注入（temperature / max_tokens）
- 流式响应（SSE）
- Context length error 检测与 reactive compact 触发
- 自动 length finish retry（max_tokens 不足时翻倍重试）

调用入口：`BaseAgent._call_llm_with_tools()` → `self._client.messages.create()`

### 2. 上下文压缩管线

压缩入口：`ContextCompactor.compact_message_window()`，每轮 ReAct 循环调用 LLM 前执行。

四层渐进式压缩（便宜 → 昂贵）：

| 层级 | 名称 | 触发条件 | API 成本 | 行为 |
|---|---|---|---|---|
| L3 | tool_result_budget | 工具结果总字节数超 TOOL_RESULT_BUDGET_BYTES | 0 | 大工具结果写入磁盘，原位替换为 `tool_result://` 引用 |
| L1 | snip_compact | 消息条数超 snip_max_messages（默认 50） | 0 | 保留头尾原子 span，裁掉中间消息 |
| L2 | micro_compact | 始终运行 | 0 | 最旧工具结果替换为占位符（保留最近 3 个） |
| L2.5 | headroom_optimize | 估算 token 超 COMPACT_TOKEN_THRESHOLD（默认 50000） | 可选 LLM | Headroom/轻量压缩去冗余 |
| L4 | summary_compact | 消息数 > 12 且估算 token 超阈值 | 1 次 LLM | LLM 摘要中间 span，保留目标、事实和 ref |

回读机制：

- `read_tool_result(ref="tool_result://...")` — 读取持久化工具结果原文
- `read_compressed_content(ref="compressed://...")` — 读取压缩前完整原文
- `logs/transcripts/transcript_*.jsonl` — 压缩前完整历史冷存储

### 3. RAG 检索链路

```text
用户 query
  → IntentRecognizer（意图识别）
  → HybridRetriever
       ├─ ChromaDB 向量检索（语义相似度）
       ├─ BM25 关键词检索（精确术语）
       └─ RRF 融合排序
  → Reranker（可选，metadata 软重排）
  → LLM 生成回答（带 sources 证据）
```

检索范围支持多维度 metadata filter：`tenant_id`、`user_id`、`conv_id`、`doc_id`、`media_id`。

中文 Embedding 默认使用 `bge-large-zh-v1.5`（通过 `core/embedding_factory.py`），也支持 `bge-m3`、`stella-base-zh-v3-1792d`、`gte-Qwen2-7B-instruct`。

### 4. Agent Memory

Agent 输出可写入 `agent_memory` ChromaDB collection，后续按语义检索注入上下文。支持：

- 四级可信等级（`VerifiedLevel`）
- 来源优先级（`source_priority`）
- 去重与 TTL
- `MemoryScopePolicy` 作用域控制（tenant/user/session/doc）

### 5. 多模态处理

```text
音频/图片/视频上传
  → 原始文件保存到 data/media/{media_id}/original{suffix}
  → MySQL 写入 media_assets 审计记录
  → ASR/OCR/VL adapter（Qwen 云端）
  → 抽取文本写入 media_extractions
  → 抽取文本入库 ChromaDB documents collection
  → RAG 检索时按 modality 优先召回
  → SAG 开启时发布相同 source_chunk_id，候选回填 ChromaDB 权威证据
```

### 6. 工具框架

`MCPToolManager` 管理所有 Skill 和 Tool 的注册、Schema 校验、缓存、熔断和 fallback。

工具注册示例：

```python
_tool_manager.register(Tool(
    name="doc_search",
    description="搜索文档知识库",
    category="document",
    tags=["read", "search"],
    handler=_doc_search_handler,
    schema={...},
    output_schema={...},
    cache_ttl=300.0,
))
```

Agent 可见工具列表由 Agent 白名单 + manifest + ActiveSkill + 租户白名单（待实施）共同决定。

---

## 六、部署配置

### 1. 环境要求

- Python 3.12+
- Redis 7.x
- ChromaDB 0.5.23
- Node.js 20.x（MCP 服务器 npx 调用）
- Docker 24+（可选）

### 2. 本地开发

```bash
# 1. 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate   # Windows
source .venv/bin/activate  # Linux/macOS

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置环境变量
cp .env.example .env
# 编辑 .env，至少填入 DEEPSEEK_API_KEY

# 4. 启动依赖服务
docker compose up -d redis chromadb

# 5. 启动应用
uvicorn api.main:app --reload --port 8000

# 6. 启动前端（另一个终端）
cd frontend
npm install
npm run dev
```

### 3. Docker 部署

```bash
# 完整启动
docker compose up -d

# 仅构建应用镜像
docker compose build docflow

# 查看日志
docker compose logs -f docflow
```

### 4. 关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | - | DeepSeek API 密钥（必填） |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | 默认模型 |
| `DASHSCOPE_API_KEY` | - | 阿里云百炼 API 密钥（多模态必填） |
| `REDIS_URL` | `redis://:docflow123@localhost:6379` | Redis 连接 |
| `CHROMA_HOST` | `localhost` | ChromaDB 地址 |
| `CHROMA_PORT` | `8000` | ChromaDB 端口 |
| `COMPACT_TOKEN_THRESHOLD` | `50000` | 压缩触发 token 估算阈值 |
| `CONTEXT_COMPACTION_PIPELINE_ENABLED` | `1` | 压缩管线开关 |
| `DOCFLOW_TENANT_RUNTIME_ENABLED` | `0` | 租户运行时开关（灰度） |
| `DOCFLOW_MEMORY_NAMESPACE` | `harness-v1` | AgentHarness Redis/ChromaDB namespace |
| `AGENT_HARNESS_DAG_EXECUTION_MODE` | `inline` | Supervisor DAG 模式；hardening 推荐 isolated |
| `CRITIC_ENABLED` | `0` | Critic 审查开关 |

### 5. 容器端口映射

| 服务 | 容器端口 | 主机端口 |
|---|---|---|
| FastAPI 应用 | 8000 | 8000 |
| ChromaDB | 8000 | 8001 |
| Redis | 6379 | 6379 |
| MySQL | 3306 | 仅 Compose 内网 |
| SAG | 8091 | 仅 `sag` profile 内网 |
| Elasticsearch | 9200 | 仅 `sag` profile 内网 |
| Prometheus | 9090 | 9090 |

---

## 七、API 接口

### 1. 文档相关

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/documents/upload` | 上传文档文件 |
| GET | `/documents/{doc_id}` | 查询文档详情 |
| GET | `/documents` | 列出全部文档 |
| DELETE | `/documents/{doc_id}` | 删除文档 |
| POST | `/documents/chat` | 文档对话（RAG 问答） |
| POST | `/documents/chat/stream` | 文档对话流式 |
| GET | `/documents/download/{filename}` | 下载生成文件 |

### 2. 对话相关

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/chat` | 通用对话 |
| POST | `/chat/stream` | 通用对话流式 |
| GET | `/conversations` | 列出会话 |
| GET | `/conversations/{conv_id}` | 查询会话详情 |

### 3. 媒体相关

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/media/upload` | 上传媒体文件 |
| GET | `/media/{media_id}` | 查询媒体详情 |

### 4. 系统相关

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/skills` | 列出可用 Skill |
| GET | `/monitor` | 监控面板 |
| GET | `/metrics` | Prometheus 指标 |
| POST | `/eval/run` | 触发评测 |
| GET | `/health` | 健康检查 |

### 5. Agent 间通信

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/a2a/agent-cards` | 列出 Agent 能力卡片 |
| GET | `/a2a/agent-card/{type}` | 查询指定 Agent 卡片 |

---

## 八、测试

### 1. 运行测试

```bash
# 全量测试
.venv\Scripts\python.exe -m pytest -q

# 指定模块
.venv\Scripts\python.exe -m pytest tests/test_context_compactor.py -q

# 带覆盖率
.venv\Scripts\python.exe -m pytest --cov=. --cov-report=term-missing
```

当前验证：后端全量 `1816 passed, 2 skipped`；真实 MySQL + SAG 最终焦点 `19 passed`；前端 `45 passed` 且 lint/build 通过。这些是工程结果，不代表正式 Shadow/Canary 发布门禁已通过。

### 2. 测试分类

| 目录/文件 | 覆盖范围 |
|---|---|
| `tests/test_react_loop.py` | ReAct 循环、窗口管理 |
| `tests/test_context_compactor.py` | 四层压缩管线 |
| `tests/test_compressed_origin_store.py` | 压缩原文存储与回读 |
| `tests/test_multi_agent.py` | 多智能体协作 |
| `tests/test_rag.py` | RAG 检索与评测 |
| `tests/test_sag_*.py` | SAG scope、服务、媒体生命周期和真实检索适配 |
| `tests/test_mysql_relational_integration.py` | MySQL 8.4 全关系 Store round-trip |
| `tests/test_tenant_runtime.py` | 租户运行时配置 |
| `tests/test_context_memory_enhance.py` | 上下文记忆增强 |

### 3. 前端测试

```bash
cd frontend
npm test
```

---

## 九、开发规范

### 1. 环境变量灰度开关

可选业务能力通过明确的 mode/feature flag 控制；Supervisor 由 `AgentHarness` 的 Router 按需创建，不再提供独立全局开关。旧 Runtime 相关开关残留会在启动时 fail fast。

实现模式：

```python
def _flag_enabled(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes", "on")
```

### 2. 需求 → 计划 → 实施 三位一体

每个功能特性对应三份文档：

- `doc/requirements/{FEATURE}_REQUIREMENT.md` — 需求规格（做什么、验收标准）
- `doc/plans/{FEATURE}_PLAN.md` — 实施方案（怎么做、改哪些文件、分几步）
- `doc/trackers/{FEATURE}_TRACKER.md` — 进度追踪（做到哪了、状态如何）

### 3. Prompt 版本管理

所有 Agent system prompt 统一存储在 `config/prompts/*.yaml`，通过 `PromptRegistry` 版本化加载。生产环境可通过 `PROMPT_STRICT_MODE=1` 禁止使用无 changelog 或无 git_sha 的 prompt 版本。

### 4. 安全原则

- 所有明文 token、API key 不得进入普通日志
- 所有跨租户数据读取默认拒绝
- 工具调用执行前须做权限校验
- 生产环境下身份校验必须 fail closed

### 5. 代码风格

- Python 3.12+，使用 `from __future__ import annotations`
- 类型注解全覆盖
- 异步优先（`async def` + `await`）
- 日志使用标准 `logging` 模块，结构化 key=value 格式

---

## 十、问题定位

### 1. 常见问题

| 现象 | 排查方向 |
|---|---|
| LLM 返回 context_length_error | 检查 COMPACT_TOKEN_THRESHOLD 是否过高，查看 `logs/transcripts/` 中压缩前消息量 |
| 工具结果丢失 | 检查 TOOL_RESULT_PERSIST_ENABLED 是否为 1，查看 `data/tool_results/refs/` |
| ChromaDB 连接失败 | 确认 `docker compose up -d chromadb` 已启动，检查 CHROMA_HOST/CHROMA_PORT |
| MySQL 启动失败 | 检查 `DOCFLOW_MYSQL_*`；生产 `DOCFLOW_REQUIRE_MYSQL=1` 不会回退 SQLite |
| SAG `/ready` 失败 | 检查 MySQL、Elasticsearch、SAG model/key 和 `docflow_sag_chunk_scope` schema |
| 文档解析超时 | 检查 Redis Stream 是否有积压，确认 document_worker 进程运行中 |
| 前端构建失败 | 确认 Node.js 20.x 已安装，`cd frontend && npm install` |

### 2. 日志位置

| 日志类型 | 路径 |
|---|---|
| 应用日志 | 标准输出（Docker: `docker compose logs -f docflow`） |
| 压缩转录 | `logs/transcripts/transcript_*.jsonl` |
| 压缩学习 | CompactionLearner 内存状态（`GET /monitor` 可查看） |

### 3. 监控端点

- `GET /health` — 组件健康检查（Redis、ChromaDB、LLM、Qwen）
- `GET /metrics` — Prometheus 指标（请求数、延迟、LLM token 用量、缓存命中率）
- `GET /monitor` — 实时运行状态

---

## 十一、相关文档

| 文档 | 路径 |
|---|---|
| 项目总览 | [README.md](../README.md) |
| 文档入口 | [doc/README.md](README.md) |
| 架构分析 | [doc/PROJECT_ANALYSIS.md](PROJECT_ANALYSIS.md) |
| 实施进度 | [doc/IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) |
| 变更记录 | [doc/PROJECT_CHANGELOG.md](PROJECT_CHANGELOG.md) |
| 需求规格 | [doc/requirements/](requirements/) |
| 实施方案 | [doc/plans/](plans/) |
