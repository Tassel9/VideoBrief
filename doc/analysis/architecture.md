# VideoBrief V2 架构说明

最后更新：2026-07-24。本文只描述已经落地并通过本地门禁的运行链路；未提供真实模型密钥时默认使用 Mock Provider。

## 1. 组件边界

```text
Vue 3 / Nginx
      |
      v
video-brief-api ----> MySQL / Redis / MinIO
      |                  |
      |  business tx     +--> message_outbox
      |                              |
      v                              v confirm/return publisher
RabbitMQ
      |
      v
video-brief-worker --> FFprobe / FFmpeg
      |                    |
      |                    +--> ASR Provider --+
      |                    +--> OCR Provider --+--> VideoContext
      |                                         |
      +<------ AgentRunRequestedV2 <------------+
      |
      +--> Planner -> Executor DAG -> Critic -> Replanner -> Artifact
```

- `video-brief-common`：统一响应、异常和 Hash 等通用能力。
- `video-brief-model`：Entity、DTO、VO 和版本化消息。
- `video-brief-service`：Mapper、上传、归属校验、RabbitMQ/Redis/MinIO 配置和 V2 API 服务。
- `video-brief-api`：JWT/Security、Controller 和 HTTP 进程。
- `video-brief-worker`：无 Web 端口的独立消费者进程，执行媒体与 Agent 工作流。
- `video-brief-web`：最小演示端，Nginx 动态解析 Compose 内部 API 地址并代理 `/api`。

## 2. 上传与消息边界

上传 init 先按完整文件 MD5 查找已有对象，命中时直接返回 `instantUpload=true`；否则恢复同用户、同 MD5、同大小的有效会话，或创建新会话。分片写入 `.part`，完成 MD5 校验后原子移动。complete 使用 Redisson 锁和数据库状态 CAS，齐片、大小与完整 MD5 全部通过后才写入 MinIO。

普通上传不信任客户端 MD5：请求体先落到随机临时文件并流式计算服务端 MD5，FFprobe 确认存在视频轨后上传随机 `staging/uploads/*` 对象；随后以实际 MD5 获取 watchdog 锁、二次查重、server-side copy 到正式 key，并在短事务中写 file/user/task/outbox。数据库失败时只清理本请求创建且仍无数据库引用的正式对象，finally 清理 staging 与本地临时文件。

会话清理通过 version/lease CAS 领取过期 `UPLOADING/FAILED/MERGING` 与可接管 `CLEANING`，按 lease/3 续租并回收 Redis key、分片和 merge 文件。独立 orphan 扫描只处理可信命名的本地直接子文件和超过最小存活时间的 MinIO staging/final 对象；final 删除前获取同一 MD5 锁并再次确认数据库无引用，MinIO 列举按配置页大小遍历全部页。Worker 不装配这些清理 Job。

业务状态和待投递事件在同一个数据库短事务中提交：

```text
VideoParseRequestedV2(
  schemaVersion, taskId, fileId, trigger, idempotencyKey, occurredAt
)
```

Worker 的 Outbox 发布器使用 correlated confirm 与 mandatory return；只有 broker ACK 且消息未被退回才把事件标记为 `PUBLISHED`，失败事件按 owner/version 发布租约回到 `PENDING` 并退避。补偿扫描恢复历史卡单，单 key maintenance runner 支持人工重放；消费者仍以业务 CAS 和 Checkpoint 承受重复投递。

解析消费者兼容旧 Java 序列化 `Long taskId`。自定义 Converter 只允许 `com.videobrief.model.message.*`、`java.lang.*` 和 `java.time.*`，消费者再显式转换原始 AMQP Message，避免任意类反序列化。

## 3. VideoContext 流水线

1. 下载 MinIO 对象到独立工作目录。
2. FFprobe 获取时长、轨道和分辨率，保存 `MEDIA_PROBE` Checkpoint。
3. FFmpeg 提取 16 kHz 单声道音频，按 600 秒切片；场景阈值 0.30、最小间隔 2 秒提取关键帧，静态视频每 30 秒补帧，最多 600 帧。
4. ASR 与 OCR 使用两个顶层 `CompletableFuture` 并行；每个分支由独立 Semaphore 限制为并发 2，并运行在有界 `aiExecutor`。
5. ASR 片段时间加上切片偏移，证据 ID 为 `asr:{fileId}:{segmentIndex}`；OCR 为 `ocr:{fileId}:{frameIndex}`。
6. 按 30 秒窗口融合并持久化 `video_context_segment`。天然缺轨允许单模态成功；已有模态执行失败时质量标记为 `DEGRADED` 并记录原因。
7. 上下文提交后发布 Agent 事件，解析消费者不在同一调用栈执行 Agent。

## 4. Agent 工作流

Planner 仅能生成 `SUMMARY`、`CHAPTERS`、`KEY_POINTS`、`TIMELINE` 和 `ACTION_ITEMS`，最多 8 步，并且必须覆盖每一种请求产物。确定性校验检查 stepKey 唯一、依赖存在和 DAG 无环。

Executor 只读取数据库中的 VideoContext。无依赖步骤按 DAG wave 在 `agentExecutor` 并行，每个输出必须保持步骤身份，顶层输出和每个内容项都必须引用存在的 evidence ID。Critic 先执行 Schema、计划步骤覆盖、必填字段、时间范围、证据和产物覆盖校验，再进行低温模型评审，结果只能是 `PASS`、`REVISE` 或 `FAIL`；`REVISE` 必须提供可执行的 stepKey。

Replanner 最多两轮。编排器先把失败步骤扩展为依赖闭包，防止上游变化后复用陈旧的下游结果；Replanner 必须原样保留 stepKey/stepType，并且返回集合与 `redoStepKeys` 完全一致。独立且已通过的步骤继续复用。最终写入 `structured_artifact`，Schema 为 `VideoBriefArtifactV1`，同时回写旧 `video_summary` 保持兼容。

## 5. Checkpoint 与租约

Checkpoint 主键语义为 `scopeType + scopeId + stageKey + itemKey`，并保存 `inputHash`、状态、输出 JSON/对象键和输出 Hash。`inputHash` 包含文件 MD5、阶段输入、Pipeline/Prompt/模型版本与影响本阶段的配置快照。

解析与 Agent Run 通过 SQL CAS 获取租约：`WAITING/RETRYING` 可直接领取，`PROCESSING` 仅在租约过期后接管。领取后按 `max(1s, floor(leaseSeconds/3))` 心跳；所有阶段/旁表/终态写入都在短事务中校验 `lease_owner + version + lease_expires_at > DB NOW()`。失租后停止创建新 Future，已返回的外部结果也不能落库。成功阶段 Hash 命中时不调用外部模型。手动恢复先以 `id + status + version` CAS 重置状态，并在同一事务写 Outbox。

## 6. AI 稳定性

Transcription、Vision、Chat 具有独立 Provider 模式以及 base URL、key 和 model，因此可以运行 `DeepSeek Chat + Mock Vision/Transcription`，也可以三类全部切换为 OpenAI-compatible。四个 Agent 角色仍共用 Chat Provider，但拥有独立、可审计的 Prompt 版本。所有 Provider 调用统一经过 `AiCallExecutor`：

- Redis Lua 令牌桶在调用前授权；Redis 不可用时 fail-closed。
- 429、408、5xx、连接/读取超时最多调用 4 次。
- 优先遵循 `Retry-After`，否则使用上限 30 秒的 Full Jitter 指数退避。
- `model_invocation` 记录阶段、Provider、模型、角色 Prompt 版本、延迟、重试、幂等键、错误和 Checkpoint 复用状态；Token 字段为兼容预留，当前 Spring AI 实体转换路径尚不回填用量。

FFmpeg、ASR、OCR 和 Chat 均在数据库长事务之外运行，事务只用于 CAS、产物和 Checkpoint 短写入。

## 7. 权限、迁移与部署边界

旧 status/retry URL 保留，但 id 唯一解释为 `user_video.id`。Agent Run 通过 `visibility=GLOBAL_DEFAULT|PRIVATE` 隔离：只有严格默认且非 force 的分析可按 file 复用，custom/force 的查询、产物和 retry 均要求 `request_user_id` 匹配。

数据库由 API 的自定义 Flyway strategy 单点迁移：advisory lock 覆盖 preflight/baseline/migrate，支持空库、纯 M1、完整 V2 和已有合法 history；部分 V2 或漂移库在写 schema 前 fail-fast。Worker 禁用 Flyway，Compose 以 API 内部 readiness 为启动依赖，RabbitMQ 不属于 API readiness。

`docker-compose.yml` 仅用于 local，宿主端口绑定 `127.0.0.1`。`docker-compose.prod.yml` 激活 production profile、清除基础设施宿主端口并强制强凭据。Mock 是默认回归模式，真实 API 必须通过环境变量显式启用。
# 2026-07-24 高并发控制面补充

```text
Client
  -> API: 权限/归一化/请求键
  -> MySQL: 先查已有 Run（命中即复用）
  -> Redis: requestKey singleflight -> user create lock -> pressure/token admission
  -> MySQL TX: agent_run + message_outbox
  -> Worker Outbox: SKIP LOCKED batch claim -> commit -> Rabbit Confirm
  -> Parse/Agent listener: manual ACK -> lease/version/fenced CAS
```

状态查询通过 `user_video + agent_run + video_analysis_task` 单条 Join 同时完成归属、可见性、Parse 和 Agent 状态读取。视频列表使用 `user_video + file_object + video_analysis_task` 分页 Join，不再逐行查解析任务。

失效边界：Redis 准入失效时新建 fail-closed；RabbitMQ 失效时 Run/Outbox 仍原子持久化；发布后标记前崩溃允许重投，消费者依靠状态 CAS 和租约避免重复执行。
