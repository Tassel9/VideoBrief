# VideoBrief V2 多模态长视频理解 Agent 平台

VideoBrief 面向课程、会议、培训和录屏等长视频场景，将视频上传、媒体解析、多模态时间轴融合与多 Agent 分析拆成可恢复的异步流水线。V2 保留原有字幕、摘要、搜索和重试接口，同时增加 `VideoContext`、结构化产物、阶段级 Checkpoint 与最小 Vue 演示端。

## 核心能力

- FFprobe 探测媒体元数据，FFmpeg 提取 16 kHz 单声道音频、600 秒音频片段和关键帧。
- ASR 与 OCR 顶层并行，各模态内部最多并发 2；按时间戳合并为 30 秒 `VideoContextSegment`。
- Planner–Executor–Critic–Replanner 工作流，计划最多 8 步，Executor 仅使用已持久化上下文且必须引用合法 evidence ID。
- `MEDIA_PROBE`、`ASR_SEGMENT`、`OCR_BATCH`、`CONTEXT_FUSE`、`PLAN`、`EXECUTE_STEP`、`CRITIQUE`、`REPLAN`、`PUBLISH` 阶段 Checkpoint。
- RabbitMQ 手动 ACK、租约与状态 CAS、TTL 重试和 DLQ；同时兼容旧 `Long taskId` 消息。
- Redis Lua 令牌桶、`Retry-After`、Full Jitter 指数退避，以及 `model_invocation` 调用审计。
- MD5 秒传、分片 MD5、断点续传、`.part` 原子移动、完整文件 MD5 校验和 Redisson 合并短锁。
- Vue 3 演示端展示上传状态、ASR/OCR 时间轴、质量降级原因、Agent 阶段和 `VideoBriefArtifactV1`。

## 技术栈

- Java 17、Spring Boot 3.5.16、Spring AI 1.1.8、MyBatis-Plus 3.5.5
- MySQL 8、Redis 7、Redisson 3.52、RabbitMQ 3.12、MinIO、FFmpeg
- Vue 3、TypeScript、Vite、Pinia、Vue Router、Axios、Vitest、Nginx

## 一键启动

默认是无密钥、可复现的 Mock 模式：

```bash
docker compose up -d --build
```

启动后访问：

- 演示端：`http://localhost`
- API：`http://localhost:8080`
- Knife4j：`http://localhost:8080/doc.html`
- RabbitMQ：`http://localhost:15672`
- MinIO Console：`http://localhost:9001`

端口占用时可先设置 `VIDEO_BRIEF_WEB_PORT`、`VIDEO_BRIEF_API_PORT`、`VIDEO_BRIEF_MYSQL_PORT`、`VIDEO_BRIEF_REDIS_PORT`、`VIDEO_BRIEF_RABBITMQ_PORT`、`VIDEO_BRIEF_RABBITMQ_MANAGEMENT_PORT`、`VIDEO_BRIEF_MINIO_PORT` 和 `VIDEO_BRIEF_MINIO_CONSOLE_PORT`。

## 数据库升级

项目继续使用显式 SQL，不使用 Flyway。

- 新环境：依次执行 `doc/sql/m1-schema.sql`、`doc/sql/v2-agent-platform.sql`。
- 已有 M1–M5 环境：只执行 `doc/sql/v2-agent-platform.sql`。
- Compose 新数据卷会按上述顺序自动初始化；SQL 均可重复执行。

## 真实模型模式

复制 `.env.example` 并设置 `VIDEO_BRIEF_AI_PROVIDER=openai-compatible`。三类 API 独立配置，密钥不得提交到 Git：

```dotenv
VIDEO_BRIEF_AI_TRANSCRIPTION_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_TRANSCRIPTION_API_KEY=...
VIDEO_BRIEF_AI_TRANSCRIPTION_MODEL=whisper-1

VIDEO_BRIEF_AI_VISION_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_VISION_API_KEY=...
VIDEO_BRIEF_AI_VISION_MODEL=gpt-4o-mini

VIDEO_BRIEF_AI_CHAT_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_CHAT_API_KEY=...
VIDEO_BRIEF_AI_CHAT_MODEL=gpt-4o-mini
```

Base URL 应指向服务根地址，适配器会请求 OpenAI-compatible 的音频转写和 Chat Completions 契约。真实模式下 Redis 不可用会 fail-closed，调用转为可恢复失败，避免绕过限流继续产生费用。

## V2 API

所有视频查询都会校验当前用户对 `user_video` 的归属关系。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/videos/{id}/analyses` | 创建或复用分析运行，返回 HTTP 202 |
| GET | `/api/videos/{id}/analyses/{runId}` | 查询 Agent 阶段、调用数与质量状态 |
| GET | `/api/videos/{id}/analyses/{runId}/artifact` | 获取 `VideoBriefArtifactV1` |
| GET | `/api/videos/{id}/context?startMs=&endMs=` | 查询时间范围内的多模态上下文 |
| POST | `/api/videos/{id}/analyses/{runId}/retry` | 从有效 Checkpoint 恢复失败运行 |
| POST | `/api/videos/upload/init` | 秒传判断或创建/恢复分片会话 |
| POST | `/api/videos/upload/chunk` | 上传带 `chunkMd5` 的分片 |
| POST | `/api/videos/upload/complete` | 合并并校验完整文件 |

旧 `/status`、`/retry`、`/transcript`、`/summary` 和 `/search` 接口继续可用。

## 本地开发与验证

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
mvn clean test

Set-Location video-brief-web
npm ci
npm run test
npm run typecheck
npm run build

Set-Location ..
docker compose config
```

真实 API 冒烟仅在三类密钥均通过环境变量显式提供时执行。详细结果见 `doc/verification/v2-delivery-report.md`。

## 故障恢复

解析与 Agent 消费者先通过状态 CAS 获取带过期时间的租约。进程重启或消息重投时，新的消费者只接管过期租约，并按文件 MD5、阶段输入、Pipeline/Prompt/模型版本和配置快照计算 `inputHash`。Hash 命中的成功阶段直接复用；输入变化只重做当前阶段及其下游。

运行失败时先查看 `video_analysis_task`、`agent_run`、`analysis_checkpoint` 和 `model_invocation`，再调用对应 retry API。未知消息会 NACK 至 DLQ，业务可恢复错误进入 TTL 重试队列。

## 范围边界

本轮不包含 RAG、向量数据库、开放式工具 Agent、Kubernetes 或商业化前端。性能 p50/p95 只允许写入固定环境下的实测数据，不使用 Mock 推算值替代真实供应商结果。
