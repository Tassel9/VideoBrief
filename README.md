# VideoBrief V2 多模态长视频理解 Agent 平台

## 高并发任务控制面

- MySQL 是任务与最终状态的唯一事实源；`agent_run` 与 `message_outbox` 在同一短事务中提交。
- `POST /api/videos/{id}/analyses` 先复用、后准入；`force=true` 可使用 8～128 位 `Idempotency-Key` 稳定复用。
- Redis 负责 requestKey singleflight、用户串行创建与令牌桶；准入链路故障时拒绝新建，已存在 Run 查询和复用不受影响。
- Outbox 以 `FOR UPDATE SKIP LOCKED` 批量领取，在 `READ COMMITTED` 短事务提交后由四线程在事务外发送并等待 Confirm。
- Parse 与 Agent 分别使用 `2/2` 和 `2/4` 的独立 Listener Factory，两者均保留手动 ACK、DLQ、lease 和 fenced CAS。
- API Prometheus 指标覆盖创建结果、准入原因、状态延迟、Outbox 数量/年龄、RabbitMQ 队列深度与 Hikari；标签不包含用户或任务 ID。

准入默认为 `shadow`，可用 `VIDEO_BRIEF_ADMISSION_MODE=enforced` 切换为强制模式。拒绝响应使用 409/429/503，同时返回稳定 `reason` 和整数秒 `Retry-After`。

并发门禁脚本位于 `scripts/k6/`，多用户 Outbox 压测账号由 `scripts/prepare-k6-actors.ps1` 在隔离环境中准备；测试口径、SQL 执行计划与结果见 `doc/verification/high-concurrency-verification-2026-07-24.md`。压测 token 与原始运行证据不得提交到仓库。

VideoBrief 面向课程、会议、培训和录屏等长视频场景，将视频上传、媒体解析、多模态时间轴融合与多角色 Agent 分析拆成可恢复的异步流水线。V2 保留原有字幕、摘要、搜索和重试接口，同时增加 `VideoContext`、结构化产物、阶段级 Checkpoint 与最小 Vue 演示端。

## 核心能力

- FFprobe 探测媒体元数据，FFmpeg 提取 16 kHz 单声道音频、600 秒音频片段和关键帧。
- ASR 与 OCR 顶层并行，各模态内部最多并发 2；按时间戳合并为 30 秒 `VideoContextSegment`。
- 单编排器驱动 Planner–Executor–Critic–Replanner 工作流：计划最多 8 步并覆盖全部请求产物；Executor 仅使用已持久化上下文且每个内容项必须引用合法 evidence ID；重做上游步骤会自动使依赖结果失效。
- `MEDIA_PROBE`、`ASR_SEGMENT`、`OCR_BATCH`、`CONTEXT_FUSE`、`PLAN`、`EXECUTE_STEP`、`CRITIQUE`、`REPLAN`、`PUBLISH` 阶段 Checkpoint。
- RabbitMQ 手动 ACK、事务 Outbox、确认式发布、租约心跳与 fencing CAS、TTL 重试和 DLQ；同时兼容旧 `Long taskId` 消息。
- Redis Lua 令牌桶、`Retry-After`、Full Jitter 指数退避，以及 `model_invocation` 调用审计。
- MD5 秒传、分片 MD5、断点续传、`.part` 原子移动、普通上传服务端完整 MD5/FFprobe 校验、MinIO staging 提交、Redisson watchdog 锁和本地/对象 orphan 回收。
- Vue 3 演示端提供首次注册、单飞 Token 刷新、终态停止轮询，并展示 ASR/OCR 时间轴、质量降级原因、Agent 阶段和 `VideoBriefArtifactV1`。

## 技术栈

- Java 17、Spring Boot 3.5.16、Spring AI 1.1.8、MyBatis-Plus 3.5.5
- MySQL 8、Redis 7、Redisson 3.52、RabbitMQ 3.12、MinIO、FFmpeg
- Vue 3、TypeScript、Vite、Pinia、Vue Router、Axios、Vitest、Nginx

## 一键启动

默认是无模型密钥、可复现的 local Mock 模式。所有宿主端口只绑定 `127.0.0.1`：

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

首次使用可直接在页面点击“注册”。local profile 会返回可见的 Mock 验证码；production profile 不会装配 Mock 短信实现，也不会在响应或日志输出明文验证码。

## 数据库升级

数据库变更由 API 进程统一通过 Flyway 管理，Worker 禁用 Flyway。V1/V2 固化 M1 与 V2 基线，V3/V3.1/V3.2/V4 增加权限可见性、Context 版本、清理状态和事务 Outbox，V5 增加角色 Prompt 版本审计，V6 增加任务准入、补偿扫描、Outbox 批量领取与租约清理索引。

- 空库：直接执行 V1–V6。
- 纯 M1：只读预检通过后 baseline 到 1，再执行 V2–V6。
- 完整 V2：只读预检通过后 baseline 到 2，再执行 V3–V5。
- 部分 V2、列类型/索引漂移或未知状态：应用 fail-fast，不自动猜测或继续写 schema。

`doc/sql/m1-schema.sql` 和 `doc/sql/v2-agent-platform.sql` 仅作为历史基线参考，不再由 Compose initdb 重复执行。

## 生产部署边界

生产配置要求 Docker Compose `2.24.4+`。先在独立 secret 管理渠道设置所有 `VIDEO_BRIEF_*` 强凭据，再执行：

```powershell
.\scripts\validate-production-env.ps1 -ComposeCheck
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

production overlay 会清除 MySQL、Redis、RabbitMQ、MinIO 和管理控制台的宿主端口，启用非默认账户、Redis 密码及 production profile；缺少必填 secret、弱 JWT 或已知默认凭据都会在配置或启动阶段失败。不要把生产 secret 写入仓库或复用 local 默认值。

## 真实模型模式

三类 Provider 可以独立选择。只有 DeepSeek Chat key 时，保持全局 Mock，并只启用真实 Chat；Vision 与 Transcription 继续使用可复现 Mock：

```dotenv
VIDEO_BRIEF_AI_PROVIDER=mock
VIDEO_BRIEF_AI_CHAT_PROVIDER=openai-compatible
VIDEO_BRIEF_AI_CHAT_BASE_URL=https://api.deepseek.com
VIDEO_BRIEF_AI_CHAT_API_KEY=...
VIDEO_BRIEF_AI_CHAT_MODEL=deepseek-v4-flash
```

完整真实多模态模式需要分别启用三类 Provider 并提供对应凭据：

```dotenv
VIDEO_BRIEF_AI_TRANSCRIPTION_PROVIDER=openai-compatible
VIDEO_BRIEF_AI_TRANSCRIPTION_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_TRANSCRIPTION_API_KEY=...
VIDEO_BRIEF_AI_TRANSCRIPTION_MODEL=whisper-1

VIDEO_BRIEF_AI_VISION_PROVIDER=openai-compatible
VIDEO_BRIEF_AI_VISION_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_VISION_API_KEY=...
VIDEO_BRIEF_AI_VISION_MODEL=gpt-4o-mini

VIDEO_BRIEF_AI_CHAT_PROVIDER=openai-compatible
VIDEO_BRIEF_AI_CHAT_BASE_URL=https://provider.example
VIDEO_BRIEF_AI_CHAT_API_KEY=...
VIDEO_BRIEF_AI_CHAT_MODEL=gpt-4o-mini
```

`VIDEO_BRIEF_AI_PROVIDER` 仍作为未显式设置分模态 Provider 时的兼容默认值。Base URL 应指向服务根地址，适配器会请求 OpenAI-compatible 的音频转写和 Chat Completions 契约。真实模式下 Redis 不可用会 fail-closed，调用转为可恢复失败，避免绕过限流继续产生费用。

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

旧 `/status/{id}` 与 `/retry/{id}` 的 `id` 统一表示 `user_video.id`：记录不存在返回 404，属于其他用户返回 403，并发重试冲突返回 409。Agent Run 仅允许严格默认、非 force 分析按文件跨用户复用；自定义和 force Run 始终为 PRIVATE。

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

# 完整加固门禁（需要 Docker Desktop）
.\scripts\verify-hardening.ps1
```

历史完整门禁包含 103 个后端测试、13 个前端单元测试、类型检查/构建、真实 MySQL/Redis/RabbitMQ/MinIO Testcontainers、local/prod Compose 正反向检查、空库注册登录烟测和 2 个 Playwright E2E。浏览器闭环覆盖注册登录、真实 401 refresh、最小视频上传、失败/成功终态停止轮询、双用户越权和 Checkpoint 恢复。详细结果见 `doc/verification/project-hardening-verification-2026-07-17.md`；2026-07-23 已额外通过 DeepSeek Chat 四角色真实契约测试，完整三模态真实视频门禁仍需 Vision/Transcription 凭据。

## 故障恢复

解析与 Agent 消费者先通过状态 CAS 获取带 owner/version 的租约，并按 `leaseSeconds / 3` 续租。阶段与终态写入同时校验 owner、version 和数据库时间下仍未过期；失租实例停止调度且不能再提交旁表或最终结果。进程重启或消息重投时，新的消费者只接管过期租约，并按文件 MD5、阶段输入、Pipeline、角色 Prompt、模型版本和配置快照计算 `inputHash`。Hash 命中的成功阶段直接复用；输入变化只重做当前阶段及其下游。

创建任务、创建/恢复 Run 和 Context Ready 均在业务事务内写入 `message_outbox`，因此 RabbitMQ 暂时不可用不会留下已提交但永久无消息的任务。运行失败时先查看 `video_analysis_task`、`agent_run`、`analysis_checkpoint`、`message_outbox` 和 `model_invocation`，再调用对应 retry API。未知消息会 NACK 至 DLQ，业务可恢复错误进入 TTL 重试队列。

## 范围边界

本轮不包含 RAG、向量数据库、开放式工具 Agent、Kubernetes 或商业化前端。性能 p50/p95 只允许写入固定环境下的实测数据，不使用 Mock 推算值替代真实供应商结果。
