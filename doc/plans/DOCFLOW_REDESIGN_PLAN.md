# DocFlow 修改计划

日期：2026-06-07

> 2026-07-28 继承说明：本文件是初始改造历史。当前生产关系层已统一 MySQL 8.4，并新增默认 disabled 的 SAG/MySQL/Elasticsearch 派生检索；现行架构与部署以 `../ARCHITECTURE.md` 和 `SAG_MYSQL_RAG_MIGRATION_PLAN.md` 为准。

本文档用于记录 DocFlow 智能文档处理助手的需求拆解和修改顺序。当前结论是：**不推倒重写架构，不上微服务；保留 FastAPI 单体主干，补齐文档业务、Skill 封装、结构化持久化和异步解耦。**

> 文档定位：主改造需求拆解、目标架构和历史设计依据。
> 何时阅读：需要追溯 R1-R15 需求来源、设计边界和验收线时阅读。
> 不负责：不作为当前进度唯一来源；当前状态和下一步以 `IMPLEMENTATION_TRACKER.md` 为准。

## 0. 当前仓库状态

真实 Git 根目录：`DocFlow/`（内层项目目录）

外层目录：包装目录，由 IDE 当前会话占用，未在本次强制移动。

外层只是包装目录，不再执行 `git init`。

当前仓库状态：

| 项 | 状态 |
|---|---|
| 当前分支 | `main` |
| 远端仓库 | `git@github.com:Tassel9/DocFlow.git` |
| 状态口径 | 以 `git status -sb` 为准；提交前必须复核 diff 范围 |
| 规划文档目录 | `doc/` |

近期已完成并提交的关键变更：

- 根目录旧规划文档已迁移到 `doc/`。
- 后端已补齐 MM-6 媒体 RAG 入库、音频证据优先召回、ReAct 短证据上下文、`GET /documents` 前端列表接口和媒体 source 透传。
- 新增并验证 `frontend/` React/Vite/Tailwind Web 工作台 MVP。
- `.env`、运行数据和前端 `node_modules` / `dist` 不进入提交。

处理原则：

1. 后续提交前先检查 `git status -sb` 和 diff 范围。
2. 只提交当前任务相关文件，避免混入 `.env`、运行数据、构建产物和用户临时文件。
3. 改代码前先统一需求边界，避免把项目扩成微服务平台。

## 1. 当前架构判断

当前项目不是微服务，而是：

```text
FastAPI 单体应用
  -> AgentOrchestrator
  -> IntentRecognizer
  -> MCPToolManager
  -> KnowledgeBase
  -> MemoryManager
  -> PerformanceMonitor
  -> EndToEndEvaluator

外部依赖：
Redis + ChromaDB + Prometheus + Nginx + LLM API
```

更准确的定位：

```text
Agentic RAG 单体后端
```

改造成 DocFlow 时，不需要大拆架构。需要动刀的是业务域、接口语义、持久化边界和异步任务流程。

## 2. 目标定位

项目名：

```text
DocFlow：智能文档处理助手
```

一句话：

```text
面向企业知识文档、项目资料和制度文件的轻量级 AI 文档处理系统，支持文档上传、异步解析、摘要生成、关键词抽取、文档纠错、知识库检索问答、多轮追问、AI Skill 编排、运行监控和端到端评测。
```

明确不做：

```text
企业级微服务平台
Spring AI 项目
RabbitMQ + MinIO + MySQL 全家桶第一版
复杂权限系统第一版
多租户企业 SaaS 第一版
```

第一版目标是：**做一个能跑通业务闭环的轻量级文档 Agent 后端**。

## 3. 总体目标架构

第一版目标架构：

```text
用户 / API
  -> FastAPI
  -> SQLite/MySQL 持久化文档、任务、Skill 调用记录
  -> Redis 保存短期上下文、任务进度缓存、Skill 缓存、Redis Stream 队列
  -> Worker 异步处理文档解析、切片、入库、摘要、关键词
  -> ChromaDB 保存文档向量索引
  -> LLM API 执行摘要、关键词、纠错、问答生成
  -> Prometheus / Monitor 采集 Agent 和 Skill 指标
```

边界原则：

| 组件 | 职责 |
|---|---|
| SQLite/MySQL | 长期业务状态：文档、任务、结果、调用记录 |
| Redis | 短期上下文、缓存、任务实时进度、Redis Stream 队列 |
| ChromaDB | 文档片段向量索引，只做语义检索 |
| 本地文件目录 | 第一版保存原始上传文件 |
| Worker | 异步执行耗时文档处理任务 |
| FastAPI | 对外 API 和任务创建，不阻塞做重 AI 处理 |

重要边界：

```text
Redis 不做长期状态持久化。
ChromaDB 不做业务主库。
文档状态和任务状态必须进 SQLite/MySQL。
```

## 4. 需求点拆解

### R1：项目文案与业务域改造

目标：把项目对外定位和运行文案统一为 DocFlow 智能文档处理助手。

改动项：

1. 修改 FastAPI title：`DocFlow 智能文档处理` -> `DocFlow 智能文档处理助手`。
2. 修改启动 banner。
3. 修改核心注释和默认 prompt 中的旧对话场景表述。
4. 保留旧接口兼容，但新增文档语义接口。
5. 默认知识库从旧样例知识库改成文档处理样例。

验收标准：

- Swagger 中显示 DocFlow 文档处理助手。
- `/health` 正常。
- 旧接口不因文案改造失效。

### R2：结构化持久化设计

目标：新增业务数据库，持久化文档和任务状态。

第一版建议：

```text
SQLite 优先，后续可平滑换 MySQL。
```

原因：

- 当前项目还没有数据库依赖。
- SQLite 可用 Python 标准库快速落地。
- 简历可表述为“关系型数据库持久化文档元信息和任务状态”，后续再扩 MySQL。

建议表结构：

```text
documents
  id
  title
  original_filename
  file_type
  file_path
  status              uploaded / parsing / indexing / ready / failed
  chunk_count
  summary
  keywords_json
  error_message
  created_at
  updated_at

document_chunks
  id
  doc_id
  chunk_index
  chroma_id
  text_preview
  created_at

document_tasks
  id
  doc_id
  task_type           ingest / summarize / keywords / proofread
  status              queued / running / success / failed / retrying
  progress
  attempts
  result_json
  error_message
  created_at
  updated_at

skill_invocations
  id
  task_id
  skill_name
  input_hash
  status
  latency_ms
  error_message
  created_at

conversations
  id
  user_id
  doc_id
  summary
  created_at
  updated_at
```

验收标准：

- 上传文档后 `documents` 有记录。
- 文档处理任务在 `document_tasks` 有状态流转。
- 服务重启后仍能查询文档和任务状态。

### R3：文件存储设计

目标：保存原始上传文件，避免只把文本塞进向量库。

第一版方案：

```text
data/uploads/{doc_id}/original.{ext}
```

数据库保存：

```text
file_path
original_filename
file_type
```

暂不做：

```text
MinIO
分布式文件存储
文件权限 ACL
```

验收标准：

- `/documents/upload` 后本地能找到原始文件。
- 数据库能查到文件路径。
- 删除或重跑时不会覆盖其他文档文件。

### R4：ChromaDB 文档向量索引

目标：ChromaDB 只承担文档片段语义检索。

建议 collection：

```text
documents
```

每个 chunk 的 metadata：

```json
{
  "doc_id": "uuid",
  "title": "文档标题",
  "file_type": "md",
  "chunk_index": 0,
  "total_chunks": 10,
  "created_at": "2026-06-06T00:00:00"
}
```

处理方式：

1. 文档解析为纯文本。
2. 文本按长度和段落切片。
3. 每片写入 ChromaDB。
4. `document_chunks` 保存 `doc_id`、`chunk_index`、`chroma_id`、`text_preview`。

验收标准：

- 可按 `doc_id` 限定检索。
- 可返回片段标题、片段内容、chunk 序号和相似度。
- ChromaDB 中不保存任务状态。

### R5：Redis 短期存储与上下文管理

目标：明确 Redis 只做短期上下文、缓存和队列。

Redis key 设计：

| Key | 用途 | TTL |
|---|---|---|
| `ctx:{session_id}` | 最近多轮对话 | 24h / 7d |
| `summary:{session_id}` | 长对话压缩摘要 | 24h / 7d |
| `task:progress:{task_id}` | 任务实时进度缓存 | 1h |
| `skill:cache:{hash}` | Skill 调用结果缓存 | 5min / 30min |
| `docflow:jobs` | Redis Stream 文档任务队列 | 消费后 ack |
| `docflow:jobs:dead` | 失败任务死信队列 | 保留排查 |

上下文组装规则：

```text
Context =
  Redis 最近 N 轮对话
  + Redis/DB 会话摘要
  + DB 当前文档状态
  + DB 当前任务状态
  + ChromaDB Top-K 相关片段
  + 用户偏好或历史画像
```

验收标准：

- 对同一 `session_id` 的多轮文档问答有上下文。
- 长对话不会无限塞 prompt。
- Redis 清空后，文档和任务状态不会丢失。

### R6：异步解耦设计

目标：上传文档后不阻塞等待解析、向量化和 AI 处理。

第一版使用：

```text
Redis Stream + 独立 Worker
```

任务流：

```text
/documents/upload
  -> 保存原始文件
  -> documents 插入 status=uploaded
  -> document_tasks 插入 status=queued
  -> XADD docflow:jobs
  -> 返回 doc_id + task_id

Worker
  -> XREADGROUP docflow:jobs
  -> document_tasks.status=running
  -> 解析文档
  -> 切片
  -> 写 ChromaDB
  -> 写 document_chunks
  -> 生成摘要/关键词
  -> documents.status=ready
  -> document_tasks.status=success
  -> XACK
```

失败处理：

```text
attempts + 1
attempts < 3 -> retrying -> 重新入队
attempts >= 3 -> failed -> XADD docflow:jobs:dead
```

验收标准：

- 上传接口快速返回。
- 可通过 `/documents/tasks/{task_id}` 查询任务状态。
- Worker 失败不会导致文档记录消失。
- 重启 Worker 后能继续消费队列。

### R7：AI Skill 封装增强

目标：把现有 Tool 框架升级成可合理表述的 AI Skill 封装层。

当前已有：

```text
name / description / handler / schema / cache_ttl / timeout_s / fallback
register / unregister / call
参数校验 / 缓存 / 熔断 / 降级 / 统计
```

建议增强：

```text
category
tags
output_schema
list_skills()
```

第一版 Skill：

| Skill | 功能 |
|---|---|
| `doc_search` | 文档知识库检索 |
| `doc_summarize` | 文档摘要 |
| `doc_keywords` | 关键词/实体抽取 |
| `doc_proofread` | 文档纠错与表达优化 |

验收标准：

- `/skills` 能列出已注册 Skill。
- 每个 Skill 有输入 schema。
- Skill 调用失败有 fallback 或明确错误。
- Monitor 能统计 Skill 调用次数、成功率和平均延迟。

### R8：文档 API 设计

目标：新增文档处理接口，旧知识库接口暂时兼容。

新增接口：

| 接口 | 方法 | 说明 |
|---|---|---|
| `/documents/upload` | `POST` | 上传文档，创建异步处理任务 |
| `/documents/{doc_id}` | `GET` | 查询文档元信息和处理状态 |
| `/documents/tasks/{task_id}` | `GET` | 查询任务状态 |
| `/documents/search` | `POST` | 检索文档片段 |
| `/documents/summarize` | `POST` | 生成或查询摘要 |
| `/documents/keywords` | `POST` | 抽取或查询关键词 |
| `/documents/proofread` | `POST` | 文档纠错与优化建议 |
| `/documents/chat` | `POST` | 围绕文档多轮问答 |
| `/skills` | `GET` | 查看 Skill 列表 |

第一版文件类型：

```text
txt / md / json / pdf / docx / pptx
```

后续扩展：

```text
扫描版 PDF OCR / 旧版 doc、ppt / xlsx
```

验收标准：

- 上传、查状态、检索、摘要、关键词、问答都可通过 Swagger 调用。
- API 命名不再围绕旧对话场景。

### R9：Agent 与任务路由

目标：从文档处理意图路由改成文档任务路由。

当前 Agent：

```text
GeneralAgent
TechnicalAgent
ReviewAgent
```

第一版建议保守改造：

| 新角色 | 可先复用的旧类 | 职责 |
|---|---|---|
| `DocumentAgent` | `GeneralAgent` | 文档问答、摘要生成 |
| `AnalysisAgent` | `TechnicalAgent` | 结构分析、关键词、待办抽取 |
| `ReviewAgent` | `ReviewAgent` | 纠错、风险点、表达优化 |

任务类型：

```text
search
summarize
keywords
proofread
chat
```

策略：

```text
简单文档问答 -> RAG + Answer
多步骤文档处理 -> Plan-Execute
需要工具调用的任务 -> Skill 调用
```

验收标准：

- 不再出现 legacy route labels 这类旧任务路由。
- 文档任务能路由到对应 Skill 或 Agent。

### R10：评测与监控

目标：让文档处理能力有可验证结果。

评测用例：

| 类型 | 评测内容 |
|---|---|
| 摘要 | 是否覆盖核心观点、是否有幻觉 |
| 关键词 | 是否抽取主题词、实体、风险点 |
| 文档问答 | 是否引用相关片段、回答是否准确 |
| 纠错 | 是否定位错别字、病句、表达问题 |

监控指标：

```text
agent_success_rate
agent_latency_ms
skill_success_rate
skill_latency_ms
task_success_rate
task_duration_ms
document_ingest_failures
```

验收标准：

- `/monitor` 能看到 Skill 统计。
- `/eval/run` 能跑文档场景默认用例。
- 文档处理失败能在任务状态中体现。

### R11：仓库卫生与安全

目标：避免敏感文件和运行数据继续被 Git 跟踪。

需要处理：

```text
.env
.env.example.env
data/chroma/chroma.sqlite3
```

建议动作：

1. 先确认 `.env` 中是否有真实密钥。
2. 如有真实密钥，立即轮换。
3. 后续使用 `git rm --cached` 取消跟踪敏感文件和运行数据。
4. 保留 `.env.example`，但只放占位符。
5. `data/demo_docs` 可以保留，`data/chroma` 不应提交。

验收标准：

- `git status` 不再显示 `.env` 和 ChromaDB 运行数据被跟踪。
- 示例配置不包含真实密钥。
- `DEEPSEEK_API_KEY` 与 `OPENAI_API_KEY` 不混用；DeepSeek 主 LLM 调用使用 DeepSeek key，OpenAI key 只给 OpenAI 可选 ASR / Vision 路径。

2026-06-07 当前记录：

- `.env.example` 已恢复为 `DEEPSEEK_API_KEY=your_deepseek_api_key_here` 占位符。
- `docflow-app` 已通过 `docker compose up -d --force-recreate --no-deps docflow` 重建并读取新的 `.env`。
- DeepSeek `/chat/completions` 直连验证返回 `HTTP 200`，`/documents/chat` 已恢复正常 agent 响应和 sources。

### R12：README 与简历表达

目标：最后形成可展示项目。

README 需要包含：

1. 项目介绍。
2. 架构图。
3. API 列表。
4. 本地启动方式。
5. 文档上传和问答示例。
6. Skill 列表。
7. 监控和评测说明。

简历稳妥表述：

```text
DocFlow 智能文档处理助手        后端开发 / 大模型应用

基于 FastAPI、Redis、ChromaDB 和大语言模型构建面向企业文档处理场景的 AI 助手，
支持文档上传、异步解析、自动摘要、关键词抽取、文档纠错、知识库检索问答和多轮追问。
系统通过统一 AI Skill 抽象封装文档检索、摘要生成、关键词抽取和纠错优化等能力，
并结合 Redis Stream 实现文档处理任务异步解耦，使用关系型数据库持久化文档元信息和任务状态。
```

避免表述：

```text
Spring AI
微服务平台
RabbitMQ / MinIO / MySQL 已完整落地
服务可用性 99.95%
准确率 93%
人工验收通过率 91%
```

除非后续真实实现并有可复现实验数据。

## 5. 建议修改顺序

优先顺序如下：

| 顺序 | 需求点 | 原因 |
|---|---|---|
| 1 | R11 仓库卫生与安全 | 先处理密钥和运行数据风险 |
| 2 | R1 项目文案与业务域改造 | 让项目语义先变成 DocFlow |
| 3 | R2 结构化持久化设计 | 文档和任务必须有主状态 |
| 4 | R3 文件存储设计 | 上传文档需要落盘 |
| 5 | R6 异步解耦设计 | 上传后异步处理，形成工程亮点 |
| 6 | R4 ChromaDB 文档向量索引 | 实现文档 RAG |
| 7 | R7 AI Skill 封装增强 | 把 Tool 能力升级成 Skill 表述 |
| 8 | R8 文档 API 设计 | 对外形成完整功能闭环 |
| 9 | R5 Redis 上下文管理 | 补多轮文档问答体验 |
| 10 | R9 Agent 与任务路由 | 从旧任务路由迁到文档任务路由 |
| 11 | R10 评测与监控 | 最后补验证能力 |
| 12 | R12 README 与简历表达 | 代码稳定后再写展示材料 |

第一轮实际开发建议只做：

```text
R11 + R1 + R2 + R3 + R6 + R4 + R7 + R8
```

也就是先完成：

```text
仓库清理
项目文案改造
文档元数据持久化
文件上传落盘
Redis Stream 异步任务
ChromaDB 文档索引
基础 AI Skills
/documents/* API
```

## 6. 暂缓项

这些能力先不要急着做：

| 暂缓项 | 原因 |
|---|---|
| 扫描版 PDF OCR / 旧版 Office / XLSX 支持 | 会引入 OCR、版式还原或表格结构解析复杂度，基础 PDF/DOCX/PPTX 文本抽取先跑通 |
| RabbitMQ | Redis Stream 足够第一版异步解耦 |
| MinIO | 本地文件目录足够第一版 |
| MySQL 强依赖 | SQLite 先跑通业务模型，后续再切 |
| 多租户权限 | 范围会扩大 |
| 完整插件市场 | 当前只需要可注册 Skill |
| 复杂 UI | 当前项目是后端项目，Swagger 演示即可 |

## 7. 当前需要确认的问题

后续动代码前，需要确认：

1. 第一版数据库用 SQLite 是否可以接受。
2. 扫描件 OCR、旧版 Office 和 XLSX 是否进入下一阶段。
3. 是否立刻处理 `.env`、`.env.example.env` 和 `data/chroma/chroma.sqlite3` 的 Git 跟踪问题。
4. 原 `README.md` 和 `wiki/` 是恢复后重写，还是保持删除后新写 README。
5. 是否按上面的顺序先做 R11、R1、R2、R3、R6。

## 8. 本轮实施记录

本轮已按第一版默认方案开始实施：

| 需求点 | 状态 | 说明 |
|---|---|---|
| R11 仓库卫生与安全 | 已开始 | `.env`、`.env.example.env`、`data/chroma/chroma.sqlite3` 已从 Git 索引移除，本地文件未删除；`.gitignore` 已补充 `.env.example.env`。 |
| R1 项目文案与业务域改造 | 已开始 | FastAPI 标题、启动 Banner、Agent prompt、默认知识库内容已改为 DocFlow 文档处理语义。 |
| R2 结构化持久化设计 | 已开始 | 新增 SQLite 文档状态库 `DocumentStore`，包含 documents、document_tasks、document_chunks、skill_invocations、conversations。 |
| R3 文件存储设计 | 已开始 | `/documents/upload` 会保存原始文件到 `data/uploads/{doc_id}/original.{ext}`。 |
| R4 ChromaDB 文档向量索引 | 已开始 | 新增 `DocumentKnowledgeBase`，使用 `documents` collection 保存文档片段向量和 doc_id metadata。 |
| R6 异步解耦设计 | 已开始 | 新增 `DocumentWorker`，基于 Redis Stream `docflow:jobs` 异步执行文档解析、切片、索引、摘要和关键词任务。 |
| R7 AI Skill 封装增强 | 已开始 | `Tool` 新增 category、tags、output_schema，`MCPToolManager` 新增 `list_skills()`；已注册 doc_search、doc_summarize、doc_keywords、doc_proofread。 |
| R8 文档 API 设计 | 已开始 | 新增 `/documents/upload`、`/documents/search`、`/documents/summarize`、`/documents/keywords`、`/documents/proofread`、`/documents/chat`、`/documents/tasks/{task_id}`、`/skills`。 |
| R10 评测与监控 | 已开始 | LLM-as-Judge prompt 和默认评测用例已改为文档处理场景。 |
| R12 README 与简历表达 | 已开始 | 已重写 README，补充架构、API、Skill、启动方式和简历表述；已新增 `examples/docflow_project_review.md`。 |
| R16 文档格式基础解析 | 已完成 | 新增统一文本抽取器，支持 PDF、Word DOCX 和 PowerPoint PPTX 基础正文抽取。 |

本轮默认决策：

```text
数据库：SQLite
文件类型：txt / md / json / pdf / docx / pptx
异步队列：Redis Stream
文件存储：本地 data/uploads
向量库：ChromaDB documents collection
```

尚未完成：

```text
扫描版 PDF OCR、旧版 doc/ppt、XLSX 支持
完整启动联调
原 README/wiki 删除状态的最终处理
```

新增验证：

```text
python scripts/docflow_smoke.py
python -m compileall api agents core mcp evaluation storage workers scripts
```

## 9. R13 Agent Memory RAG 上下文增强

本轮新增需求：

```text
多 Agent 对话和协作输出自动切片/结构化后写入 RAG，
后续 Agent 执行前可以通过语义检索读取相关历史判断，
实现 Agent 间的过程记忆复用。
```

单独计划文档：

```text
AGENT_MEMORY_RAG_PLAN.md
```

本轮实施记录：

| 需求点 | 状态 | 说明 |
|---|---|---|
| Agent 记忆独立建模 | 已完成 | 新增 `memory/agent_memory.py`，封装 `AgentMemoryStore`。 |
| 独立向量集合 | 已完成 | 使用 ChromaDB `agent_memory` collection，不混入 `documents` 或 `knowledge_base`。 |
| 多 Agent 输出可追踪 | 已完成 | `OrchestratorResult` 新增 `agent_outputs`，保留单 Agent 和并行 Agent 的独立输出。 |
| 上下文注入 | 已完成 | `/chat` 与 `/documents/chat` 执行前检索 Agent memory，并作为辅助上下文传入 Agent。 |
| 自动写回 | 已完成 | Agent 执行后将输出写入结构化记忆卡片，metadata 包含 trace、user、conv、doc、agent、source。 |
| 结构化摘要 | 已完成 | Agent 长输出会被整理为 finding/risk/todo/decision 记忆内容。 |
| 证据绑定 | 已完成基础绑定 | Agent memory metadata 绑定 ReAct trace ids、tool/document evidence 和 `verified` 字段；自动 verified 判定策略未完成。 |
| Skill/API 暴露 | 已完成 | 新增 `agent_memory_search` Skill 和 `/agent-memory/search` 调试接口。 |
| 单元测试 | 已完成 | 新增 `tests/test_agent_memory.py`，使用 fake collection 离线验证。 |

边界原则：

```text
Agent memory 只作为辅助上下文。
文档原文片段和工具结果仍然是更高优先级证据。
第一版不保存无限制原始流水，不做跨用户共享，不做复杂 TTL/importance 评分。
```

新增验证：

```text
python -m unittest tests.test_agent_memory
python -m compileall api agents core mcp memory evaluation storage workers scripts
```

## 10. R14 多模态输入与 ReAct 工具规划

本轮新增需求：

```text
用户输入不只局限于文字，还可以包含语音、图片、视频；
Agent 不再完全依赖 API 层硬编码检索逻辑，而是通过 ReAct 风格规划器
自主判断是否查知识库、查 Agent memory 或调用文档处理工具。
```

单独计划文档：

```text
MULTIMODAL_REACT_PLAN.md
```

本轮实施记录：

| 需求点 | 状态 | 说明 |
|---|---|---|
| 多模态输入归一化 | 已完成 | 新增 `core/multimodal_input.py`，将 text/audio/image/video 归一为 `ContentBlock`。 |
| 多模态处理边界 | 已完成 | 文本直接 ready；音频、图片、视频标记 `needs_extraction`，分别对应 ASR、OCR/caption、音轨转写+抽帧。 |
| ASR/OCR/caption 适配器 | 适配器已完成 | 新增 `core/multimodal_extraction.py`，默认支持阿里云百炼 Qwen ASR、Qwen OCR 和 Qwen-VL caption；OpenAI ASR、OpenAI vision、PaddleOCR 与 faster-whisper 保留为可选路径。 |
| 媒体文件持久化 | 已完成 | 新增 `storage/media_store.py`，原始媒体保存到 `data/media/{media_id}/original{suffix}`。 |
| 媒体元数据表 | 已完成 | SQLite 新增 `media_assets` / `media_extractions`，成功、失败、`unavailable`、`skipped` 抽取记录都会落库。 |
| ReAct 工具规划 | 已完成 | 新增 `agents/react_planner.py`，输出 bounded `ToolDecision` 列表。 |
| Chat 链路接入 | 已完成 | `/chat` 使用 planner + executor 执行工具，并把 observations 注入 Agent 上下文。 |
| Document chat 链路接入 | 已完成 | `/documents/chat` 使用 planner + executor 执行文档检索、Agent memory 和文档工具。 |
| ReAct 执行闭环 | 已完成 | 新增 `agents/react_executor.py`，`ToolDecision[]` 可执行为 tool trace。 |
| Tool trace 持久化 | 已完成 | 新增 SQLite `react_tool_traces` 表和 `/react/traces` 查询接口。 |
| 媒体 RAG 入库 | 已完成并复测 | 成功/跳过且文本非空的媒体抽取会写入 `documents` collection；媒体 chunk 按 `extraction_id` 替换，不清理同 `doc_id` 的原文档 chunk。 |
| 媒体证据透传 | 已完成 | `doc_search` 和 `/documents/chat` sources 保留 `source_type=media_extraction`、`media_id`、`extraction_id`、`tool_name`、`trace_id` 等审计字段。 |
| 音频证据优先召回 | 已完成并验证 | 音频/媒体类 query 会扩大召回窗口并优先返回 `media_extraction/audio`；重复上传的相同媒体转写会去重。 |
| ReAct 证据上下文压缩 | 已完成并验证 | `format_context()` 使用短证据列表替代长 JSON observation，媒体类问题优先把音频转写注入 agent 上下文，避免被长文档片段截断。 |
| 调试接口 | 已完成 | 新增 `/react/plan`、`/react/execute`、`/react/traces`、`/multimodal/normalize`、`/multimodal/extract`、`/media/{media_id}` 与 `/media/{media_id}/extractions`。 |
| 单元测试 | 已完成 | 新增 `tests/test_multimodal_input.py`、`tests/test_multimodal_extraction.py`、`tests/test_media_store.py`、`tests/test_multimodal_api.py`、`tests/test_document_knowledge_base.py`、`tests/test_document_chat_sources.py`、`tests/test_react_planner.py`、`tests/test_react_executor.py` 和 `tests/test_tool_manager.py`。 |

边界原则：

```text
ASR/OCR/caption 已有可配置适配器；真实外部服务调用依赖 key 和本地可选依赖。
真实录音样例已验证 ASR、RAG 入库和文档聊天 sources 追溯；图片真实样例和视频 worker 仍未完成，不能表述为完整多模态生产能力。
ReAct 第一版是有边界的工具规划器，不是无限循环 Agent。
IntentRecognizer 继续保留，用于粗路由和兜底。
MCPToolManager 继续承担工具注册、schema 校验、缓存、熔断和 fallback。
```

新增验证：

```text
python -m unittest tests.test_multimodal_input tests.test_multimodal_extraction tests.test_react_planner
python -m unittest tests.test_media_store tests.test_multimodal_api
python -m unittest discover -s tests
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
python scripts/docflow_smoke.py
```

## 11. R15 Web 工作台 MVP

本轮新增需求：

```text
把 DocFlow 从 Swagger/API 演示推进到 WorkBuddy 风格的可视化工作台，
但第一版保持单文档上下文，不做完整文档库、多工作区或桌面壳。
```

本轮实施记录：

| 需求点 | 状态 | 说明 |
|---|---|---|
| 前端骨架 | P0 已完成 | 新增 `frontend/`，使用 React、Vite、TypeScript、Tailwind CSS 和 `lucide-react`。 |
| API client | 已完成 | 所有前端请求集中在 `frontend/src/api/docflow.ts`，统一文档、媒体、chat、source 和 trace 类型。 |
| 文档列表接口 | 已完成 | 新增 `GET /documents`，只返回工作台需要的轻量字段，不扩展为完整文档库管理。 |
| 单文档工作台 | P0 已完成 | 用户选择或上传一个当前 `doc_id`，所有媒体上传和 `/documents/chat` 都绑定该文档；刷新后会从 `/documents` 自动恢复已有 ready 文档，媒体上传前也会兜底恢复当前文档。 |
| 证据面板 | P0 已完成 | 固定展示 sources 和 tool traces；只展示工具、参数摘要、状态、observation 和来源，不展示模型 thought。 |
| 上传边界提示 | 已完成 | 前端显性提示当前支持 `.txt` / `.md` / `.json` / `.pdf` / `.docx` / `.pptx`；扫描版 PDF OCR、旧版 `.doc` / `.ppt` 和复杂版式还原尚未接入；媒体默认 25MB，视频 worker 未启用。 |

边界原则：

```text
前端 MVP 只服务真实上传、轮询、检索、问答和证据追溯闭环。
演示模式不能硬编码假 sources。
视觉 polish 排在真实媒体 RAG 演示流之后。
```

新增验证：

```text
python -m unittest tests.test_document_list_api
npm run build
Playwright 打开 http://127.0.0.1:5173 检查桌面和移动布局
```

2026-06-07 音频证据问答闭环新增验证：

```text
python -m pytest
npm run build
docker compose up -d --build docflow
/documents/search: 音频类 query 首位返回 source_type=media_extraction, modality=audio
/react/execute: context 首条 observation 为 media_extraction audio
/documents/chat: sources[0].source_type=media_extraction, sources[0].modality=audio
```

## 12. 机制增强 P1：评测先行小闭环

本节替代此前“先补大而全机制”的推进方式。P1 不做从零架构升级，而是在现有 P0 主链路上补最小可验证闭环：先建基线评测，再逐步增强检索、memory、执行路由和健康状态。

### 12.1 Review 结论

已存在能力：

| 方向 | 代码现实 | P1 口径 |
|---|---|---|
| 调度 Agent | 已有 `IntentRecognizer`、`AgentOrchestrator`、`ReActToolPlanner` 和 `ReActToolExecutor`；`/chat`、`/documents/chat` 已接 bounded ReAct 工具执行。 | 不从零做调度 Agent；P1 只新增 `ExecutionRouter`，让简单任务直调 tool，中等任务走 bounded ReAct，复杂任务走 Plan-and-Solve。 |
| 文档/媒体 RAG | `DocumentKnowledgeBase` 将文档 chunk、媒体 ASR/OCR/caption 抽取文本写入 ChromaDB `documents` collection；`/documents/chat` sources 可透传 `source_type=media_extraction`、`media_id`、`extraction_id` 等字段。 | P1.1 补 hybrid retrieval；不能用 `document_chunks.text_preview` 直接做 BM25，因为它只是 240 字预览，不是完整 chunk。 |
| 文档状态库 | SQLite 已有 `documents`、`document_tasks`、`document_chunks`、`react_tool_traces`；`document_chunks` 当前只保存 `text_preview` 和 `chroma_id`。 | 需要新增完整文本 lexical index，将文档正文、OCR、ASR、caption 统一写入后再做 vector + lexical 融合。 |
| Agent memory | `AgentMemoryStore` 已有结构化卡片、ChromaDB `agent_memory` collection、上下文注入、tool/document evidence metadata 和 `verified` 布尔字段。 | P1.2 补 `verified_level`、`content_hash`、`canonical_key`、`importance`、`expires_at`、`source_priority`，并做去重/过期/优先级测试。 |
| 监控 | 已有 `/health`、`/monitor`、`PerformanceMonitor`、tool stats、agent stats 和 routing penalty 反馈。 | P1.4 扩展为 Agent/Tool/Worker/Provider 心跳，不重做监控系统。 |
| 评测 | 已有 `evaluation/evaluator.py`、`/eval/run` 和若干单元测试；当前更偏意图识别和 LLM-as-Judge 对话质量。 | P1.0 必须先建立 20-30 条固定金标/回归 case，并记录当前 Recall@K、tool 成功率、memory 命中率和策略路由命中。 |

真实缺口：

1. 缺可重复 P1 基线评测数据集和脚本，现有 `/eval/run` 不覆盖 hybrid retrieval、memory 可信等级、策略路由和 worker/provider 健康。
2. 缺完整文本 lexical index；现有 SQLite `document_chunks.text_preview` 不可作为 BM25 主语料。
3. memory 可信治理仍是 `verified=true/false`，不能表达模型输出、证据绑定、工具验证和人工验证的差异。
4. 缺 `ExecutionRouter` 统一输出 strategy trace；当前 API 直接调用 ReAct planner/executor。
5. 健康状态未覆盖 Redis、Chroma、SQLite、DeepSeek、Qwen、document worker、media worker 的 `last_seen` / `last_call_at` / `last_success_at` / `last_error` / `avg_latency_ms`。
6. 图片 OCR、音频 ASR、文档正文的统一演示闭环还缺固定评测用例，不能靠硬编码 fake sources 证明。

### 12.2 P1 阶段拆分

P1 的每一步都必须有验收入口。没有对应测试或 eval 的机制不进入“已完成”。

| 阶段 | 状态 | 目标 | 最小验收 |
|---|---|---|---|
| P1.0 基线评测 | 下一步 | 建 20-30 条固定 case，覆盖制度编号、人名、关键词、音频转写关键词、OCR 文字、跨轮 memory、复杂任务路由。记录当前 Recall@K、tool 成功率、memory 命中率、策略路由命中。 | 新增可重复运行的 eval 脚本或测试入口，例如 `python -m evaluation.p1_baseline` 或 `python -m unittest tests.test_p1_eval_baseline`；输出 JSON/Markdown 报告并能在无外部 LLM 时跑离线路由/检索 stub。 |
| P1.1 混合检索 | 未开始 | 新增完整文本 lexical index，文档 chunk 与媒体 extraction 统一写入；查询时执行向量召回 + FTS/BM25 召回；用 RRF 或加权融合；结果标出 `retrieval_mode=vector|lexical|hybrid`。 | P1.0 case 中制度编号、人名、OCR/ASR 关键词 Recall@K 相比基线不下降，至少一类 lexical 精确词 case 提升；sources 可追溯真实 document chunk / ASR / OCR/caption evidence。 |
| P1.2 Memory 可信治理 | 未开始 | 增加 `content_hash`、`canonical_key`、`importance`、`expires_at`、`verified_level`、`source_priority`；可信等级至少包含 `unverified_model_output`、`evidence_bound`、`tool_verified`、`human_verified`。 | 单测覆盖去重、过期过滤、importance 排序、verified_level 优先级；回答证据优先级保持“原始 evidence > tool result > verified memory > unverified memory”。 |
| P1.3 执行策略路由 | 未开始 | 保留 `IntentRecognizer` 和 `ReActToolPlanner`，新增 `ExecutionRouter`。简单查询直调检索/摘要工具，多证据/多动作/多轮依赖走 bounded ReAct，需要拆步骤的复杂任务走 Plan-and-Solve。 | 路由测试覆盖 simple/direct、react、plan_and_solve；每次返回 strategy trace，包含 strategy、reason、selected_tools、max_steps、fallback。 |
| P1.4 Agent/Tool/Worker/Provider 健康状态 | 未开始 | 在现有 `/monitor`、`PerformanceMonitor` 和 tool stats 上扩展心跳，不重复造系统。覆盖 Redis、Chroma、SQLite、DeepSeek、Qwen、document worker、media worker。 | `/health` 或 `/monitor` 返回组件级 `last_seen`、`last_call_at`、`last_success_at`、`last_error`、`avg_latency_ms`；单测覆盖健康聚合和故障降级显示。 |
| P1.5 图片/音频/文档统一演示闭环 | 未开始 | 每完成一个机制，都用图片 OCR、音频 ASR、文档正文混合 case 验证一次。最终 `/documents/chat` sources 必须能追溯真实文档 chunk、ASR、OCR/caption evidence。 | 不允许硬编码 fake sources；端到端 demo 报告列出上传样本、抽取记录、lexical/vector/hybrid 命中、tool traces、最终 sources。 |

### 12.3 P1 实施规则

1. 先做 P1.0，再进入 P1.1；后续阶段不得跳过对应验收。
2. P1.1 不基于 `document_chunks.text_preview` 做 BM25，只能基于新增完整文本 lexical index。
3. P1.2 不再新增只用 `verified` 布尔值的逻辑；兼容旧字段时必须映射到 `verified_level`。
4. P1.3 不替换现有 `IntentRecognizer`、`AgentOrchestrator`、`ReActToolPlanner`，只在它们前面增加可审计执行策略选择。
5. P1.4 扩展现有 monitor/tool stats；不新建一套孤立监控系统。
6. P1.5 的 sources 必须来自真实上传、抽取、索引、检索链路；不能为了演示硬编码 fake source。
7. 文档和 README 只能说 P1 是“机制增强进行中”，不能写成完整生产能力。

## 13. 总交付跟踪规则

为避免后续开发忘记未完成项，新增总跟踪文档：

```text
IMPLEMENTATION_TRACKER.md
```

后续继续开发时，执行顺序为：

```text
先看 IMPLEMENTATION_TRACKER.md
再看对应专题文档
最后改代码和测试
```

当前状态口径：

| 方向 | 当前状态 | 不能误写成 |
|---|---|---|
| DocFlow 主链路 | 进行中 | 完整生产级文档平台 |
| Agent Memory RAG | 已完成基础闭环 | 完整可靠协作记忆系统 |
| 多模态输入 | 音频/图片适配器、媒体持久化和媒体 RAG 入库已完成基础链路；真实音频样例已验证 | 视频 worker 已完成、图片/视频真实样例均已验收 |
| ReAct 工具调用 | 已完成基础闭环 | 完整自主 ReAct Agent |
| Web 工作台 | 单文档 MVP 已完成 | 完整文档库、多工作区或桌面应用 |

硬性原则：

```text
P0 已完成只表示工程骨架可测试，不表示完整需求 Done。
所有未完成项必须在 IMPLEMENTATION_TRACKER.md 中保留编号和状态。
简历、README、汇报材料只能描述已实现能力，不能把计划能力当成既成事实。
```
