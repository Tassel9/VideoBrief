# VideoBrief V2 多模态 Agent 平台需求

状态：工程实现与项目加固完成，本地统一门禁 103 个后端测试、13 个前端测试和 Playwright 2/2 通过；真实模型、性能基准等外部门禁待执行

基线：VideoBrief M1–M5

目标版本：Java 17、Spring Boot 3.5.16、Spring AI 1.1.8

## 1. 范围

V2 将“上传 → 单链路 Mock 摘要”升级为可恢复、可审计的长视频多模态 Agent 流水线。必须保留旧上传、字幕、摘要、搜索和重试接口。本轮不引入 RAG、向量数据库、开放式工具 Agent、Kubernetes 或商业化前端。

Mock 是默认可复现模式；真实模式由环境变量显式启用，密钥不得进入 Git。历史 M1/V2 SQL 已固化为 Flyway V1/V2，后续变更只追加 migration；详细治理要求见 `project-hardening-requirements-2026-07-17.md`。

## 2. VideoContext

| 编号 | 需求 | 状态 |
|---|---|---|
| CONTEXT-01 | FFprobe 获取时长、轨道、分辨率；FFmpeg 提取 16 kHz 单声道音频 | 已实现 |
| CONTEXT-02 | 音频按 600 秒切片，ASR 局部时间加切片偏移成为全局毫秒时间 | 已实现 |
| CONTEXT-03 | 场景阈值 0.30、最小间隔 2 秒；静态视频每 30 秒补帧，最多 600 帧 | 已实现 |
| CONTEXT-04 | ASR/OCR 顶层并行，各模态内部并发 2，使用有界执行器 | 已实现 |
| CONTEXT-05 | 按 30 秒窗口融合 transcript、ocrText 和 evidenceIds | 已实现 |
| CONTEXT-06 | 证据 ID 固定为 `asr:{fileId}:{segmentIndex}`、`ocr:{fileId}:{frameIndex}` | 已实现 |
| CONTEXT-07 | 天然缺轨允许单模态成功；已有模态失败标记 `DEGRADED` 并记录原因 | 已实现 |
| CONTEXT-08 | 上下文持久化后发送 Agent 事件，不在解析消费者内同步执行 Agent | 已实现 |

## 3. Agent 工作流

| 编号 | 需求 | 状态 |
|---|---|---|
| AGENT-01 | Planner 最多 8 步，只允许五类产物且覆盖全部请求类型；stepKey 唯一、依赖存在、DAG 无环 | 已实现并加固 |
| AGENT-02 | Executor 只读取持久化 VideoContext，无依赖步骤并行 | 已实现 |
| AGENT-03 | 顶层输出和每个内容项都引用至少一个合法 evidence ID | 已实现并加固 |
| AGENT-04 | Critic 先做 Schema、必填、时间、证据和章节覆盖校验，再做模型评审 | 已实现 |
| AGENT-05 | Critic 结果只能是 `PASS`、`REVISE`、`FAIL` | 已实现 |
| AGENT-06 | Replanner 最多两轮；替换集合严格等于 redoStepKeys，上游重做自动失效依赖步骤，独立已通过步骤复用 | 已实现并加固 |
| AGENT-07 | 产物为 `VideoBriefArtifactV1`，含 overview、chapters、keyPoints、timeline、actionItems、quality、schemaVersion | 已实现 |
| AGENT-08 | 同时回写旧摘要表，保证旧查询接口兼容 | 已实现 |

## 4. Checkpoint、幂等与消息

| 编号 | 需求 | 状态 |
|---|---|---|
| RECOVERY-01 | 覆盖 MEDIA_PROBE、ASR_SEGMENT、OCR_BATCH、CONTEXT_FUSE、PLAN、EXECUTE_STEP、CRITIQUE、REPLAN、PUBLISH | 已实现 |
| RECOVERY-02 | inputHash 包含文件 MD5、阶段输入、Pipeline/Prompt/模型版本和配置快照 | 已实现 |
| RECOVERY-03 | Hash 命中直接复用；变化仅重做当前阶段及下游 | 已实现 |
| RECOVERY-04 | 解析和 Agent 使用状态 CAS、lease/3 心跳、owner/version fencing、超时接管和手动 ACK | 已加固 |
| RECOVERY-05 | 使用版本化 V2 消息，同时兼容解析队列的旧 Long 消息 | 已实现 |
| RECOVERY-06 | 未知消息进入 DLQ，可恢复错误进入 TTL 重试队列 | 已实现 |
| RECOVERY-07 | model_invocation 记录模型、阶段、延迟、Token、重试、幂等键与复用状态 | 已实现 |
| RECOVERY-08 | FFmpeg/AI 在长事务外执行，事务只做状态、产物和 Checkpoint 短写入 | 已实现 |

消息契约：

```text
VideoParseRequestedV2(schemaVersion, taskId, fileId, trigger, idempotencyKey, occurredAt)
AgentRunRequestedV2(schemaVersion, runId, fileId, trigger, idempotencyKey, occurredAt)
```

代码中的 Agent 消息类名为 `AgentRunMessage`，字段与上述 V2 契约一致。

## 5. 上传与 AI 稳定性

| 编号 | 需求 | 状态 |
|---|---|---|
| UPLOAD-01 | init 先秒传，再恢复同用户、同 MD5、同大小会话 | 已实现 |
| UPLOAD-02 | 每片提交 chunkMd5，写 `.part`、校验后原子移动 | 已实现 |
| UPLOAD-03 | 相同重复片幂等成功；同序号不同内容拒绝 | 已实现 |
| UPLOAD-04 | complete 使用 watchdog 锁、状态 CAS、齐片/大小/完整 MD5 校验；普通上传复算服务端 MD5 | 已加固 |
| UPLOAD-05 | 文件、用户文件关系和任务唯一约束作为最终兜底 | 已实现 |
| AI-01 | Chat/Vision/Transcription 使用独立 base URL、key、model | 已实现 |
| AI-02 | 所有模型调用前经过 Redis Lua 令牌桶 | 已实现 |
| AI-03 | 429/408/5xx/连接与读取超时最多调用 4 次 | 已实现 |
| AI-04 | 优先 Retry-After，否则使用上限 30 秒 Full Jitter | 已实现 |
| AI-05 | Redis 不可用时 fail-closed，任务进入可恢复失败 | 已实现 |

## 6. API 与演示端

- `POST /api/videos/{id}/analyses`
- `GET /api/videos/{id}/analyses/{runId}`
- `GET /api/videos/{id}/analyses/{runId}/artifact`
- `GET /api/videos/{id}/context?startMs=&endMs=`
- `POST /api/videos/{id}/analyses/{runId}/retry`

上传 init 增加 `autoAnalyze`，chunk 增加必填 `chunkMd5`，响应增加 `instantUpload`、`resumed` 和 `userVideoId`。所有查询与恢复接口必须做用户视频归属校验。

Vue 演示端必须支持注册、登录/Token 单飞刷新、spark-md5 分片上传、断点与秒传提示、视频列表详情、受控阶段轮询、ASR/OCR 时间轴、降级原因、结构化产物和失败恢复。

## 7. 验收门禁

工程门禁：

- `mvn clean test`
- `npm ci && npm run test && npm run typecheck && npm run build`
- `docker compose config`
- Mock Compose 上传、解析、Agent、产物、秒传与恢复冒烟
- `scripts/verify-hardening.ps1`：基础设施测试 0 skipped、local/prod Compose 正反检查、空库注册登录和 Playwright E2E

外部门禁：

- 通过环境变量提供三类 API key 后执行真实模式小视频冒烟。
- 固定供应商、模型版本、硬件和样本，动态生成 10/30/60 分钟视频，串/并行各运行 3 次并报告 p50/p95。
- 对 ASR、OCR、Executor、Critic 执行故障注入矩阵，验证恢复产物 Hash 一致和重复模型调用减少率。

Mock 结果只用于回归，不得替代真实供应商性能数据；未执行项必须明确标记，不允许填写推算数字。
