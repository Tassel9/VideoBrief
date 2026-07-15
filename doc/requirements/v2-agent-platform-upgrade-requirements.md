# VideoBrief V2 多模态 Agent 平台升级需求

> 状态：实施中  
> 基线：VideoBrief M1-M5（Spring Boot 3.2.6，33 个既有测试）  
> 目标版本：Java 17、Spring Boot 3.5.16、Spring AI 1.1.8

## 1. 目标与边界

V2 将现有“上传 → FFmpeg/ASR/LLM mock → 摘要”的单链路升级为可恢复、可审计的多模态视频理解工作流。系统必须真实支持音频转写、关键帧 OCR、时间轴融合、Planner-Executor-Critic-Replanner 协作、阶段级 Checkpoint、模型限流重试和结构化产物。

本轮不引入向量数据库、RAG、Kubernetes、任意工具自治 Agent 或商业化前端。Spring AI 只承担模型抽象、Prompt 和结构化输出；工作流、权限、状态机与恢复均由 Java 代码控制。

## 2. 多模态 VideoContext

| 编号 | 需求 |
|---|---|
| REQ-V2-CONTEXT-01 | 使用 FFprobe 获取时长、音视频轨、分辨率；使用 FFmpeg 提取 16 kHz 单声道 WAV。 |
| REQ-V2-CONTEXT-02 | 音频按 600 秒切片，ASR 返回片段内时间戳后叠加切片偏移，形成全局毫秒时间戳。 |
| REQ-V2-CONTEXT-03 | 关键帧默认使用场景阈值 0.30、最小间隔 2 秒；静态画面每 30 秒补帧，单视频最多 600 帧。 |
| REQ-V2-CONTEXT-04 | ASR 与 OCR 顶层并行执行；各模态内部默认并发 2，线程池和队列必须有界。 |
| REQ-V2-CONTEXT-05 | 以 30 秒窗口融合字幕与 OCR，生成包含 transcript、ocrText、evidenceIds 的 `VideoContextSegment`。 |
| REQ-V2-CONTEXT-06 | ASR 证据 ID 为 `asr:{fileId}:{segmentIndex}`，OCR 证据 ID 为 `ocr:{fileId}:{frameIndex}`。 |
| REQ-V2-CONTEXT-07 | 天然缺少音轨或视频轨允许单模态成功；存在的模态处理失败时结果必须标记 `DEGRADED`。 |

## 3. Agent 工作流

| 编号 | 需求 |
|---|---|
| REQ-V2-AGENT-01 | Planner 输出最多 8 个步骤，只允许 SUMMARY、CHAPTERS、KEY_POINTS、TIMELINE、ACTION_ITEMS，并校验依赖存在且无环。 |
| REQ-V2-AGENT-02 | Executor 仅使用持久化 VideoContext，独立步骤可并行；所有内容结论必须带合法 evidenceIds。 |
| REQ-V2-AGENT-03 | Critic 先做 Schema、时间范围、证据存在、必填字段和章节覆盖校验，再做低温度模型评审。 |
| REQ-V2-AGENT-04 | Critic 结果只能为 PASS、REVISE、FAIL，并返回需重做的 stepKeys 和明确原因。 |
| REQ-V2-AGENT-05 | Replanner 最多执行 2 轮，仅替换失败或缺失步骤，已通过步骤不得再次调用模型。 |
| REQ-V2-AGENT-06 | 最终产物 `VideoBriefArtifactV1` 包含 overview、chapters、keyPoints、timeline、actionItems、quality 和 schemaVersion。 |
| REQ-V2-AGENT-07 | 默认系统目标可按文件和配置 Hash 跨用户复用；自定义目标必须按用户隔离。 |

## 4. Checkpoint、幂等与恢复

| 编号 | 需求 |
|---|---|
| REQ-V2-RECOVERY-01 | Checkpoint 覆盖 MEDIA_PROBE、ASR_SEGMENT、OCR_BATCH、CONTEXT_FUSE、PLAN、EXECUTE_STEP、CRITIQUE、REPLAN、PUBLISH。 |
| REQ-V2-RECOVERY-02 | `inputHash` 由文件 MD5、阶段输入、Pipeline/Prompt/模型版本和配置快照计算。 |
| REQ-V2-RECOVERY-03 | 成功 Checkpoint 且 Hash 一致时直接复用；Hash 变化仅使当前阶段及下游失效。 |
| REQ-V2-RECOVERY-04 | RabbitMQ 消费使用状态 CAS、处理租约、租约超时接管与手动 ACK；重复消息不得重复执行成功阶段。 |
| REQ-V2-RECOVERY-05 | 模型调用使用唯一 idempotencyKey，记录模型、阶段、延迟、Token、重试次数和 Checkpoint 命中情况。 |
| REQ-V2-RECOVERY-06 | FFmpeg、ASR、OCR、LLM 不得运行在数据库长事务内；事务只包围状态、结果和 Checkpoint 短写入。 |

## 5. 上传与外部模型稳定性

| 编号 | 需求 |
|---|---|
| REQ-V2-UPLOAD-01 | init 先按 MD5 判断秒传，再恢复同用户、同 MD5、同大小的有效上传会话。 |
| REQ-V2-UPLOAD-02 | 每个分片必须提交 `chunkMd5`；写入 `.part` 后校验，再原子移动为正式分片。 |
| REQ-V2-UPLOAD-03 | 重复上传相同分片返回成功；同序号不同内容拒绝并保留原分片。 |
| REQ-V2-UPLOAD-04 | complete 使用 Redisson 短锁和 UPLOADING/FAILED → MERGING 状态 CAS，校验齐片、大小和完整文件 MD5。 |
| REQ-V2-UPLOAD-05 | `file_object.file_md5`、用户文件关系和解析任务唯一索引继续作为最终幂等兜底。 |
| REQ-V2-AI-01 | 所有 Chat、Vision、Transcription 调用前必须通过 Redis Lua 令牌桶。 |
| REQ-V2-AI-02 | 默认容量/补充速率：Chat 20/2s、Vision 10/1s、Transcription 5/0.5s，可由环境变量覆盖。 |
| REQ-V2-AI-03 | 429、408、5xx、连接/读取超时最多调用 4 次，使用 Full Jitter：`random(0,min(30s,1s*2^retry))`。 |
| REQ-V2-AI-04 | 存在 Retry-After 时优先使用；Redis 不可用时外部 AI 调用 fail-closed，任务进入可恢复重试。 |

## 6. API 契约

### 6.1 上传

- `POST /api/videos/upload/init`
  - 新增请求字段：`autoAnalyze`，默认 `true`。
  - 新增响应字段：`instantUpload`、`resumed`、`userVideoId`。
- `POST /api/videos/upload/chunk`
  - 新增必填表单字段：`chunkMd5`，32 位十六进制。

### 6.2 分析

- `POST /api/videos/{id}/analyses`
  - 请求：`goal`（可选，最大 500）、`artifactTypes`（可选）、`force`（默认 false）。
  - 响应：HTTP 202，返回 `runId/status/parseTaskId/reused`。
- `GET /api/videos/{id}/analyses/{runId}`：返回阶段、进度、重规划次数、调用数、复用数、质量状态和错误。
- `GET /api/videos/{id}/analyses/{runId}/artifact`：返回 `VideoBriefArtifactV1`。
- `GET /api/videos/{id}/context?startMs=&endMs=`：返回时间范围内的融合上下文与证据。
- `POST /api/videos/{id}/analyses/{runId}/retry`：从最近有效 Checkpoint 恢复。

现有 status、transcript、summary、search、retry 接口保持可用，并继续执行用户视频归属校验。

## 7. 数据要求

- 扩展 `video_analysis_task`：pipelineVersion、qualityStatus、leaseOwner、leaseExpiresAt、version。
- 新增 `ocr_segment`、`video_context_segment`、`agent_run`、`agent_step`、`analysis_checkpoint`、`model_invocation`、`structured_artifact`。
- Agent 与 Checkpoint JSON 使用 LONGTEXT；查询字段独立成列并建立状态、范围和唯一索引。
- V2 RabbitMQ 消息为版本化 JSON；V1 Long 消息在旧队列排空前继续兼容。

## 8. 验收与指标

- 现有 33 个测试必须保持通过；Worker 必须新增 VideoContext、Agent、Checkpoint、重试测试。
- 故障注入覆盖 ASR、OCR、Executor、Critic，每阶段至少 20 次；恢复产物 Hash 必须与无故障运行一致。
- 课程、会议、录屏三类视频分别准备 10/30/60 分钟样本；串行/并行各运行 3 次，报告 p50/p95。
- 解析耗时降低率：`(serialP50-parallelP50)/serialP50`。
- 恢复成功率：`成功且产物一致的注入运行数/注入总数`。
- 重复调用减少率：`(无Checkpoint调用数-Checkpoint恢复调用数)/无Checkpoint调用数`。
- Mock 指标只用于回归；简历中的 X/Y 仅可填写真实供应商、固定数据集的最终报告值。

