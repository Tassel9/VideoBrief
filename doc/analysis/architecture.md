# VideoBrief V2 架构说明

最后更新：2026-07-15。本文只描述已经落地的运行链路；未提供真实模型密钥时默认使用 Mock Provider。

## 1. 组件边界

```text
Vue 3 / Nginx
      |
      v
video-brief-api ----> MySQL / Redis / MinIO
      |
      v  VideoParseRequestedV2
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

上传 init 先按完整文件 MD5 查找已有对象，命中时直接返回 `instantUpload=true`；否则恢复同用户、同 MD5、同大小的有效会话，或创建新会话。分片写入 `.part`，完成 MD5 校验后原子移动。complete 使用 Redisson 短锁和数据库状态 CAS，齐片、大小与完整 MD5 全部通过后才写入 MinIO。

提交数据库短事务后发送：

```text
VideoParseRequestedV2(
  schemaVersion, taskId, fileId, trigger, idempotencyKey, occurredAt
)
```

解析消费者暂时兼容旧 Java 序列化 `Long taskId`。自定义 Converter 只允许 `com.videobrief.model.message.*`、`java.lang.*` 和 `java.time.*`，消费者再显式转换原始 AMQP Message，避免任意类反序列化。

## 3. VideoContext 流水线

1. 下载 MinIO 对象到独立工作目录。
2. FFprobe 获取时长、轨道和分辨率，保存 `MEDIA_PROBE` Checkpoint。
3. FFmpeg 提取 16 kHz 单声道音频，按 600 秒切片；场景阈值 0.30、最小间隔 2 秒提取关键帧，静态视频每 30 秒补帧，最多 600 帧。
4. ASR 与 OCR 使用两个顶层 `CompletableFuture` 并行；每个分支由独立 Semaphore 限制为并发 2，并运行在有界 `aiExecutor`。
5. ASR 片段时间加上切片偏移，证据 ID 为 `asr:{fileId}:{segmentIndex}`；OCR 为 `ocr:{fileId}:{frameIndex}`。
6. 按 30 秒窗口融合并持久化 `video_context_segment`。天然缺轨允许单模态成功；已有模态执行失败时质量标记为 `DEGRADED` 并记录原因。
7. 上下文提交后发布 Agent 事件，解析消费者不在同一调用栈执行 Agent。

## 4. Agent 工作流

Planner 仅能生成 `SUMMARY`、`CHAPTERS`、`KEY_POINTS`、`TIMELINE` 和 `ACTION_ITEMS`，最多 8 步。确定性校验检查 stepKey 唯一、依赖存在和 DAG 无环。

Executor 只读取数据库中的 VideoContext。无依赖步骤按 DAG wave 在 `agentExecutor` 并行，每个输出必须保持步骤身份并引用存在的 evidence ID。Critic 先执行 Schema、必填字段、时间范围、证据和章节覆盖校验，再进行低温模型评审，结果只能是 `PASS`、`REVISE` 或 `FAIL`。

Replanner 最多两轮，仅移除并重做 Critic 指定的失败步骤；已通过步骤继续复用。最终写入 `structured_artifact`，Schema 为 `VideoBriefArtifactV1`，同时回写旧 `video_summary` 保持兼容。

## 5. Checkpoint 与租约

Checkpoint 主键语义为 `scopeType + scopeId + stageKey + itemKey`，并保存 `inputHash`、状态、输出 JSON/对象键和输出 Hash。`inputHash` 包含文件 MD5、阶段输入、Pipeline/Prompt/模型版本与影响本阶段的配置快照。

解析与 Agent Run 通过 SQL CAS 获取租约：`WAITING/RETRYING` 可直接领取，`PROCESSING` 仅在租约过期后接管。成功阶段 Hash 命中时不调用外部模型。手动恢复也先以 `id + status + version` CAS 重置状态，防止并发恢复重复投递。

## 6. AI 稳定性

三类 OpenAI-compatible 客户端具有独立 base URL、key 和 model。所有 Provider 调用统一经过 `AiCallExecutor`：

- Redis Lua 令牌桶在调用前授权；Redis 不可用时 fail-closed。
- 429、408、5xx、连接/读取超时最多调用 4 次。
- 优先遵循 `Retry-After`，否则使用上限 30 秒的 Full Jitter 指数退避。
- `model_invocation` 记录阶段、Provider、模型、延迟、Token、重试、幂等键、错误和 Checkpoint 复用状态。

FFmpeg、ASR、OCR 和 Chat 均在数据库长事务之外运行，事务只用于 CAS、产物和 Checkpoint 短写入。

## 7. 灰度与兼容

`VIDEO_BRIEF_ANALYSIS_ENGINE=agent` 启用 V2 入口；旧接口与旧表保留。数据库升级使用 M1 基线 SQL 加 V2 增量 SQL，不引入 Flyway。Mock 是默认回归模式，真实 API 必须通过环境变量显式启用。
