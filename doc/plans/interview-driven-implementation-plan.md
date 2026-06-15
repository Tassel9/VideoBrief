# VideoBrief 面试问题驱动改进执行计划

> 对应需求：`doc/requirements/interview-driven-improvements.md`  
> 日期：2026-06-15  
> 当前基线：M0 已完成；本计划从 M1 开始推进  
> 目标：把面试问题驱动的改进需求拆成可执行任务、交付物和验收门槛。

---

## 1. 执行原则

1. 先闭环，再增强。优先跑通“上传 -> 建任务 -> 异步解析 -> 结果查询”主链路，再补限流、清理、监控和演示页。
2. 先 mock，再真实接入。ASR/LLM 先提供 mock 实现，保证链路稳定，再替换真实 API。
3. 不把长耗时操作放进事务或分布式锁。MinIO 上传、FFmpeg、ASR、LLM 都不进入数据库事务。
4. 每阶段必须有验收样例。不能只写代码，必须能通过接口、数据库状态和日志证明行为正确。
5. 文档跟随实现更新。`README.md` 只写已完成能力，规划能力放在 `doc/`。

---

## 2. 里程碑总览

| 阶段 | 目标 | 核心交付物 | 验收重点 |
|---|---|---|---|
| M1 | 普通上传 + MinIO + MD5 去重 + 任务创建 | DDL、实体/Mapper/Service、上传接口、MinIO 封装、MQ 投递入口 | 相同 MD5 不重复解析，并发上传幂等 |
| M2 | 分片上传 + 断点续传 + 合并清理 | `upload_session`、分片接口、Redis 进度、合并锁、清理 Job | 中断续传、重复分片幂等、残留可清理 |
| M3 | RabbitMQ 异步消费 + FFmpeg + 重试 | 队列配置、Worker 消费者、状态机、TTL 重试、补偿 Job、状态接口 | 失败可重试，重复消息不重复处理 |
| M4 | ASR/LLM 结果入库 + 检索 + Prompt 约束 | ASR/LLM mock/真实切换、字幕表、摘要表、检索接口、Prompt 版本 | 长视频可分段，摘要可追溯，权限不越权 |
| M5 | 限流 + 降级 + 部署 + 演示 | 限流工具、Redis 降级、Dockerfile、README、最小演示页 | 高成本接口受控，项目可一键演示 |

---

## 3. M1 执行计划：普通上传与内容级去重

### 3.1 任务拆解

| 编号 | 任务 | 涉及模块 | 交付物 |
|---|---|---|---|
| M1-01 | 增加核心 DDL | `video-brief-api/src/test/resources` 或 `doc/sql` | `file_object`、`user_video`、`video_analysis_task` |
| M1-02 | 增加模型对象 | `video-brief-model` | `FileObject`、`UserVideo`、`VideoAnalysisTask`、上传 DTO/VO |
| M1-03 | 增加 Mapper | `video-brief-service` | `FileObjectMapper`、`UserVideoMapper`、`VideoAnalysisTaskMapper` |
| M1-04 | 封装 MinIO 配置与服务 | `video-brief-service` | `MinioProperties`、`MinioService` |
| M1-05 | 实现普通上传 Service | `video-brief-service` | `VideoUploadService#createOrReuseVideo` |
| M1-06 | 接入 Redisson 短锁 | `video-brief-service` | `video:lock:{fileMd5}` 临界区保护 |
| M1-07 | 事务提交后投递 MQ | `video-brief-service` | `TransactionSynchronization.afterCommit()` |
| M1-08 | 增加上传 Controller | `video-brief-api` | `POST /api/videos/upload`、`GET /api/videos` |
| M1-09 | 补权限和校验 | `video-brief-api` / `model` | 文件类型、大小、MD5、当前用户绑定 |
| M1-10 | 补单元/集成测试 | `video-brief-*` | 去重、重复上传、参数校验测试 |

### 3.2 实现顺序

1. 先落 DDL 和实体，保证表关系清楚。
2. 写 Mapper 和基础查询方法：
   - `selectByMd5`
   - `selectByUserIdAndFileId`
   - `insertIgnore` 或唯一索引异常处理。
3. 封装 MinIO 上传、删除、下载基础能力。
4. 实现 `createOrReuseVideo`，只在短锁内做查重和建记录。
5. 增加 `afterCommit` MQ 投递，但 M1 可先投递到已声明的交换机或日志 mock，M3 再接消费者。
6. 暴露上传接口和我的视频列表接口。
7. 补测试和 README 当前能力说明。

### 3.3 验收用例

| 用例 | 步骤 | 期望 |
|---|---|---|
| 普通上传 | 登录后上传 mp4 | MinIO 有对象，DB 有 file/user/task |
| 同用户重复上传 | 同用户上传相同 MD5 | 不新增重复 `user_video` 或返回已有记录 |
| 不同用户重复上传 | 用户 A/B 上传相同 MD5 | 只有一个 `file_object` 和一个 task |
| 并发重复上传 | 并发请求同一 MD5 | 唯一索引兜底，无重复解析任务 |
| 参数非法 | 错误 MD5、超大文件、非法后缀 | 返回明确错误 |
| MinIO 后 DB 失败 | 人为制造 DB 异常 | 临时对象删除或进入待清理 |

### 3.4 文档同步

- 更新 `doc/progress/progress.md` 的 M1 进度。
- 在 `README.md` 当前已完成中加入普通上传能力。
- 在 `doc/log/CHANGELOG.md` 记录 M1 新增功能和验证结果。

---

## 4. M2 执行计划：分片上传与断点续传

### 4.1 任务拆解

| 编号 | 任务 | 涉及模块 | 交付物 |
|---|---|---|---|
| M2-01 | 增加 `upload_session` DDL | `doc/sql` / test schema | 上传会话表 |
| M2-02 | 增加上传会话模型 | `video-brief-model` | `UploadSession`、init/chunk/progress/complete DTO/VO |
| M2-03 | 实现临时文件存储配置 | `video-brief-service` | `UploadStorageProperties` |
| M2-04 | 实现初始化接口 | `api/service` | `POST /api/videos/upload/init` |
| M2-05 | 实现分片上传接口 | `api/service` | `POST /api/videos/upload/chunk` |
| M2-06 | 实现进度查询接口 | `api/service` | `GET /api/videos/upload/progress` |
| M2-07 | 实现合并接口 | `api/service` | `POST /api/videos/upload/complete` |
| M2-08 | 增加合并锁 | `service` | `upload:lock:{uploadId}` |
| M2-09 | 增加清理 Job | `service` 或 `worker` | `UploadCleanupJob` |
| M2-10 | 补断点续传测试 | `api/service` | 中断、重复分片、缺片、重复 complete |

### 4.2 Redis Key

```text
upload:chunk:{uploadId}  -> Set<Integer>
upload:info:{uploadId}   -> Hash
upload:lock:{uploadId}   -> String lock
```

Redis 只作为进度加速层。合并前以 MySQL `upload_session` 和本地分片文件为最终校验依据。

### 4.3 实现顺序

1. `init` 创建 `upload_session`，返回已上传分片集合。
2. `chunk` 校验用户归属、分片序号、大小，再写入本地临时目录。
3. 分片落盘成功后写 Redis Set。
4. `progress` 优先查 Redis，Redis 不存在时从本地目录和 MySQL 恢复。
5. `complete` 获取合并锁，校验全部分片存在后按序合并。
6. 合并后计算完整文件 MD5，与入参 MD5 比对。
7. 上传 MinIO，并复用 M1 `createOrReuseVideo`。
8. 成功后清理本地临时目录和 Redis key。
9. 定时清理超时会话和残留分片。

### 4.4 验收用例

| 用例 | 步骤 | 期望 |
|---|---|---|
| 完整分片上传 | 100MB 文件按 5MB 分片上传 | complete 成功并生成视频记录 |
| 断点续传 | 上传一半后重新 init | 返回已上传分片，只补缺失分片 |
| 重复分片 | 同一 chunk 重复上传 | 进度不超过 100%，最终文件正确 |
| 缺片合并 | 少传一个 chunk 后 complete | 返回缺失分片错误 |
| 重复 complete | 并发 complete 两次 | 只有一次合并成功 |
| MD5 不一致 | 合并后篡改文件 | 标记失败并清理临时文件 |
| 超时清理 | 构造 24h 未更新会话 | 临时目录和 Redis key 被清理 |

### 4.5 文档同步

- 更新 `doc/progress/progress.md` 的 M2 进度。
- 在 `README.md` 标明分片上传是否已完成。
- 在 `doc/analysis/architecture.md` 补分片上传时序。

---

## 5. M3 执行计划：RabbitMQ 异步消费与重试

### 5.1 任务拆解

| 编号 | 任务 | 涉及模块 | 交付物 |
|---|---|---|---|
| M3-01 | RabbitMQ 队列配置 | `api/service/worker` | 主队列、TTL 重试队列、DLQ |
| M3-02 | 定义消息模型 | `model/common` | `AnalysisTaskMessage` |
| M3-03 | 任务状态字段补齐 | DB/model | `current_step`、`progress`、`error_msg` |
| M3-04 | 实现状态机 Mapper | `service` | `markProcessingIfWaiting` 等条件更新 |
| M3-05 | Worker 消费者骨架 | `video-brief-worker` | `@RabbitListener` + 手动 ACK |
| M3-06 | FFmpeg 服务 | `worker/service` | `extractAudio`、音频分段 |
| M3-07 | ASR mock 服务 | `worker/service` | 可稳定产出字幕片段 |
| M3-08 | 重试调度服务 | `worker/service` | 30s/2m/10m TTL 重试 |
| M3-09 | WAITING 补偿 Job | `worker/service` | 超时未消费任务重新投递 |
| M3-10 | 状态查询接口 | `api/service` | `GET /api/videos/{id}/status` |
| M3-11 | 手动重试接口 | `api/service` | `POST /api/videos/{id}/retry` |

### 5.2 队列设计

```text
video.analysis.exchange
video.analysis.queue
video.analysis.retry.30s
video.analysis.retry.2m
video.analysis.retry.10m
video.analysis.dlq
```

TTL 重试队列到期后通过 DLX 回到主队列，不依赖 `x-delay` 插件。

### 5.3 实现顺序

1. 先声明队列、交换机、绑定关系。
2. 让 M1 的 `afterCommit` 正式投递 `taskId`。
3. Worker 消费到 `taskId` 后，使用条件更新把 `WAITING` 改为 `PROCESSING`。
4. 重复消息或非 WAITING 状态直接 ACK。
5. 执行 FFmpeg 音频提取和 ASR mock。
6. 业务异常进入重试调度，安排 TTL 重试后 ACK。
7. 未知异常 NACK 到 DLQ，避免主队列无限重试。
8. 增加 WAITING 补偿 Job。
9. 增加状态查询和手动重试。

### 5.4 验收用例

| 用例 | 步骤 | 期望 |
|---|---|---|
| 正常消费 | 上传视频后启动 Worker | 任务从 WAITING 到 SUCCESS |
| 重复消息 | 手动投递同一 taskId 多次 | 只处理一次，其余 ACK |
| ASR 失败 | mock 抛业务异常 | retry_count 增加，进入 TTL 重试 |
| 超过重试 | 连续失败超过 3 次 | status=FAILED，error_msg 可查 |
| 手动重试 | 对 FAILED 调 retry | 任务重回 WAITING 并重新投递 |
| MQ 发送失败补偿 | 构造 WAITING 超时任务 | 补偿 Job 重新投递 |
| Worker 宕机恢复 | 消费中停止 Worker 后恢复 | 任务状态可解释，不重复写脏数据 |

### 5.5 文档同步

- 更新 RabbitMQ 队列图。
- 在 `README.md` 增加 Worker 启动方式。
- 在 `doc/progress/progress.md` 更新 M3。

---

## 6. M4 执行计划：字幕、摘要、检索与 AI 约束

### 6.1 任务拆解

| 编号 | 任务 | 涉及模块 | 交付物 |
|---|---|---|---|
| M4-01 | 增加结果表 DDL | DB/model | `transcript_segment`、`video_summary` |
| M4-02 | 实现字幕写入 | `worker/service` | `batchUpsert(fileId, segments)` |
| M4-03 | 实现 LLM mock 服务 | `worker/service` | 局部摘要、全文摘要、关键词、章节 |
| M4-04 | 增加 Prompt 模板 | `worker/resources` | prompt 版本化文件 |
| M4-05 | 增加输出 JSON 校验 | `worker/service` | 章节时间、关键词数量、格式校验 |
| M4-06 | 实现摘要入库 | `worker/service` | `video_summary` upsert |
| M4-07 | 字幕查询接口 | `api/service` | `GET /api/videos/{id}/transcript` |
| M4-08 | 摘要查询接口 | `api/service` | `GET /api/videos/{id}/summary` |
| M4-09 | 关键词检索接口 | `api/service` | `GET /api/videos/{id}/search` |
| M4-10 | 权限隔离 | `service` | 所有结果查询先校验 `user_video.user_id` |
| M4-11 | 真实 ASR/LLM 适配 | `worker/service` | 配置开关 mock/real |

### 6.2 实现顺序

1. 落结果表和唯一索引。
2. Worker 在 ASR mock 后写入字幕片段。
3. LLM mock 根据字幕片段生成稳定摘要，先保证链路。
4. 增加 Prompt 模板和版本字段。
5. 增加 LLM JSON 输出校验和失败处理。
6. API 查询字幕、摘要、搜索结果。
7. 搜索接口转义 `%`、`_`、`\`。
8. 补真实 ASR/LLM 适配层，保持配置可切换。

### 6.3 验收用例

| 用例 | 步骤 | 期望 |
|---|---|---|
| 字幕入库 | Worker 处理 mock ASR | `transcript_segment` 按序存在 |
| 摘要入库 | Worker 处理 mock LLM | `video_summary` 有 summary/keywords/chapters |
| 搜索命中 | 搜索字幕中存在的词 | 返回片段、上下文、时间点 |
| 搜索特殊字符 | 搜索 `%`、`_`、`\` | 不误匹配，不 SQL 注入 |
| 越权访问 | 用户 A 查用户 B 视频结果 | 返回无权限 |
| 空字幕 | ASR 返回空 | 不生成编造摘要，任务失败或给出明确状态 |
| JSON 异常 | LLM 返回非 JSON | 重试一次或标记失败 |

### 6.4 文档同步

- 更新 `doc/analysis/architecture.md` 的解析结果数据流。
- 在 `README.md` 展示已完成的输出形式。
- 记录 Prompt 版本和 mock/real 切换方式。

---

## 7. M5 执行计划：限流、清理、部署与演示

### 7.1 任务拆解

| 编号 | 任务 | 涉及模块 | 交付物 |
|---|---|---|---|
| M5-01 | 实现 Redis 限流工具 | `common/service` | Lua 固定窗口限流 |
| M5-02 | 接入高成本接口限流 | `api` | 上传 init/chunk、retry、search |
| M5-03 | Redis 降级策略 | `service` | 状态查询降级 DB，上传保守拒绝 |
| M5-04 | 完善清理 Job | `service/worker` | 上传会话、本地文件、MinIO 临时对象 |
| M5-05 | Worker 线程池配置 | `worker` | 可配置 core/max/queue |
| M5-06 | Dockerfile | 根目录或模块目录 | API/Worker 镜像 |
| M5-07 | docker-compose 全栈 | 根目录 | API、Worker、Nginx 可选 |
| M5-08 | 最小演示页 | `video-brief-web` 或静态页 | 登录、上传、列表、详情、搜索 |
| M5-09 | README 完整化 | 根目录 | 启动、接口、演示、已完成能力 |
| M5-10 | 冒烟测试脚本 | `scripts` 或 docs | 注册、上传、等待解析、查询结果 |

### 7.2 实现顺序

1. 先做限流工具和接口接入，防止上传/搜索被刷。
2. 补 Redis 不可用时的降级分支。
3. 完善清理 Job，把 M1/M2 的残留资源闭环。
4. 配置 Worker 线程池，限制解析并发。
5. 补 Dockerfile 和 compose 全栈启动。
6. 做最小演示页或静态演示页面。
7. README 只写真实已完成能力和启动步骤。
8. 补端到端冒烟脚本或 Postman 流程。

### 7.3 验收用例

| 用例 | 步骤 | 期望 |
|---|---|---|
| 上传限流 | 单用户短时间大量 init/chunk | 返回限流错误 |
| 搜索限流 | 高频搜索 | 返回限流错误，不打满 DB |
| Redis 停止 | 停 Redis 后查状态 | 可降级查 DB 或明确失败 |
| 清理 Job | 构造过期上传会话 | 本地目录、Redis key、临时对象被清理 |
| 线程池压测 | 多任务同时解析 | 不无限创建线程，队列和拒绝策略可见 |
| 全栈启动 | `docker-compose up -d` | 中间件、API、Worker 正常 |
| 演示闭环 | 登录 -> 上传 -> 解析 -> 搜索 | 全流程可演示 |

### 7.4 文档同步

- 更新 `README.md` 启动步骤、端口、演示截图。
- 更新 `doc/progress/progress.md` 总进度。
- 更新 `doc/log/CHANGELOG.md` 验证结果。

---

## 8. 横向任务

### 8.1 测试策略

| 层级 | 重点 |
|---|---|
| 单元测试 | MD5 校验、LIKE 转义、Prompt 输出校验、限流脚本 |
| Service 测试 | createOrReuseVideo、分片状态、任务状态机 |
| 集成测试 | 上传接口、RabbitMQ 消费、MinIO 文件存在性 |
| 冒烟测试 | 注册登录、上传、解析、查询、搜索 |

### 8.2 日志与排查

关键日志必须包含：

- `userId`
- `fileMd5`
- `uploadId`
- `userVideoId`
- `taskId`
- `currentStep`
- `retryCount`

禁止在日志中输出：

- JWT 明文。
- 用户密码。
- 大段字幕全文。
- 大模型 API key。

### 8.3 配置项

建议外置配置：

```yaml
videobrief:
  upload:
    chunk-size: 5MB
    max-file-size: 2GB
    temp-dir: /tmp/videobrief/upload
    cleanup-hours: 24
  analysis:
    audio-segment-minutes: 10
    max-retry-count: 3
  worker:
    core-pool-size: 2
    max-pool-size: 4
    queue-capacity: 50
  ai:
    mode: mock
    model: ""
```

### 8.4 安全边界

- 所有 `/api/videos/{id}` 中的 `id` 都指 `user_video.id`，不能直接暴露 `file_id` 查询结果。
- 所有结果查询先校验 `user_video.user_id == currentUserId`。
- 上传文件必须校验类型、大小、MD5 格式、分片序号范围。
- 搜索词限制最大长度，并转义 LIKE 通配符。
- `${}` 不接收用户输入，排序字段必须白名单。

---

## 9. 提交与文档节奏

建议每个阶段单独提交：

```text
feat(upload): add normal video upload and md5 dedup
feat(upload): add chunk upload resume and cleanup
feat(worker): add rabbitmq analysis consumer and retry
feat(ai): add transcript summary and search flow
feat(ops): add rate limit deployment and demo flow
```

每个阶段完成后同步：

1. 更新 `doc/progress/progress.md`。
2. 更新 `doc/log/CHANGELOG.md`。
3. 更新 `README.md` 已完成能力。
4. 如架构链路变化，更新 `doc/analysis/architecture.md`。

---

## 10. 不进入本轮计划的内容

以下内容不进入 M1-M5，避免过度设计：

- 向量数据库和 embedding 检索。
- 完整 RAG 问答系统。
- Function Calling 工具编排。
- 多租户权限体系。
- 微服务拆分和 Spring Cloud。
- Kubernetes 部署。
- 复杂可观测性平台。

这些可以作为 V2 展望，但不能影响 MVP 闭环。
