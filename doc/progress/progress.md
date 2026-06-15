# 项目模块开发进度

> 最后更新：2026-06-15

---

## 进度总览

```
M0 ████████████████████ 100%  工程骨架 + 用户模块
M1 ████████████████████ 100%  视频上传 + MinIO + MD5 去重
M2 ████████████████████ 100%  分片上传 + 断点续传
M3 ████████████████████ 100%  RabbitMQ 异步 + 状态机 + TTL 重试
M4 ████████████████████ 100%  字幕摘要 + 内容检索
M5 ████████████████████ 100%  限流 + 清理 + Docker 全栈
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
总体 ████████████████████ ~95%
```

---

## M0 — 工程骨架 + 用户模块 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| T0.1 多模块 Maven 工程 | ✅ | 父 POM + 5 子模块 |
| T0.2 `docker-compose.yml` | ✅ | MySQL/Redis/RabbitMQ/MinIO |
| T0.3 `application.yml` | ✅ | 数据源/Redis/RabbitMQ/MinIO |
| T0.4 统一响应体 + 全局异常 | ✅ | `R<T>` + HTTP 状态对齐的 `GlobalExceptionHandler` |
| T0.5 `tb_user` + MyBatis-Plus | ✅ | Entity/Service/Mapper 分包 |
| T0.6 JWT + Security | ✅ | `JwtUtils`/`JwtAuthFilter`/`SecurityConfig` |
| T0.7 注册/登录/个人信息 | ✅ | `UserController` 5 接口 |
| 单元测试 | ✅ | 12 个测试用例 |

---

## M1 — 视频上传 + MinIO + MD5 去重 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| M1-01 核心 DDL | ✅ | `file_object`、`user_video`、`video_analysis_task` |
| M1-02 模型对象 | ✅ | 3 Entity + 2 DTO + 2 VO |
| M1-03 Mapper | ✅ | `FileObjectMapper`、`UserVideoMapper`、`VideoAnalysisTaskMapper` |
| M1-04 MinIO 封装 | ✅ | `MinioProperties`、`MinioService`、`MinioConfig` |
| M1-05 上传 Service | ✅ | `VideoUploadService#createOrReuseVideo` |
| M1-06 Redisson 短锁 | ✅ | `video:lock:{fileMd5}` 临界区保护 |
| M1-07 afterCommit MQ | ✅ | `TransactionSynchronization` 投递 |
| M1-08 Controller | ✅ | `POST /api/videos/upload`、`GET /api/videos` |
| M1-09 权限校验 | ✅ | 用户归属、文件类型、大小、MD5 |
| M1-10 测试 | ✅ | 9 个服务层测试（去重/越权/搜索） |

---

## M2 — 分片上传 + 断点续传 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| M2-01 upload_session DDL | ✅ | 上传会话表 |
| M2-02 模型对象 | ✅ | `UploadSession`、`ChunkInitDTO`、`ChunkCompleteDTO`、VO |
| M2-03 临时存储配置 | ✅ | `UploadStorageProperties` |
| M2-04 init 接口 | ✅ | `POST /api/videos/upload/init` |
| M2-05 chunk 接口 | ✅ | `POST /api/videos/upload/chunk` |
| M2-06 progress 接口 | ✅ | `GET /api/videos/upload/progress` |
| M2-07 complete 接口 | ✅ | `POST /api/videos/upload/complete` |
| M2-08 合并锁 | ✅ | `upload:lock:{uploadId}` 防重复合并 |
| M2-09 清理 Job | ✅ | `UploadCleanupJob` 每日凌晨 |
| Redis 加速层 | ✅ | `upload:chunk:{uploadId}` / `upload:info:{uploadId}` |

---

## M3 — RabbitMQ 异步消费 + 重试 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| M3-01 队列配置 | ✅ | 主队列 + 3级 TTL 重试 + DLQ |
| M3-02 Worker 消费者 | ✅ | `AnalysisTaskConsumer` 手动 ACK |
| M3-03 状态机 Mapper | ✅ | `markProcessingIfWaiting` 条件更新 |
| M3-04 FFmpeg mock | ✅ | `FfmpegService`（预留真实调用接口） |
| M3-05 ASR mock | ✅ | `AsrService` 产出稳定字幕 |
| M3-06 重试调度 | ✅ | 30s/2m/10m TTL 重试 |
| M3-07 状态查询 | ✅ | `GET /api/videos/{id}/status` |
| M3-08 手动重试 | ✅ | `POST /api/videos/{id}/retry` |

---

## M4 — 字幕、摘要与检索 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| M4-01 结果表 DDL | ✅ | `transcript_segment`、`video_summary` |
| M4-02 LLM mock | ✅ | `LlmService`（mock 摘要/关键词/章节） |
| M4-03 字幕查询 | ✅ | `GET /api/videos/{id}/transcript` |
| M4-04 摘要查询 | ✅ | `GET /api/videos/{id}/summary` |
| M4-05 关键词检索 | ✅ | `GET /api/videos/{id}/search` |
| M4-06 权限隔离 | ✅ | 所有结果先校验 user_video.user_id |
| M4-07 LIKE 转义 | ✅ | `%`、`_`、`\` 安全转义 |

---

## M5 — 限流、清理与部署 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| M5-01 Redis 限流 | ✅ | Lua 脚本固定窗口限流 |
| M5-02 清理 Job | ✅ | 每日凌晨清理超时上传会话 |
| M5-03 Worker 线程池 | ✅ | core=2/max=4/queue=50 |
| M5-04 Dockerfile | ✅ | API + Worker 独立镜像 |
| M5-05 docker-compose | ✅ | API + Worker + 中间件全栈 |
| M5-06 README | ✅ | 完整启动步骤和接口清单 |

---

## 测试覆盖统计

| 模块 | 测试数 | 覆盖重点 |
|---|---|---|
| common | 7 | R 响应体、BizException |
| model | 13 | DTO 校验、VO 脱敏/显示 |
| api | 13 | 上传去重、重复上传、越权访问、关键词搜索 |
| **合计** | **33** | |

## M2 — 分片上传 + 断点续传 ⏳ 0%

| 任务 | 状态 | 产出 |
|---|---|---|
| T2.1 `upload_session` 表 | ⏳ | 上传会话记录 |
| T2.2 初始化上传 | ⏳ | `POST /api/videos/upload/init` |
| T2.3 上传分片 | ⏳ | `POST /api/videos/upload/chunk` |
| T2.4 Redis 分片记录 | ⏳ | `SADD upload:chunk:{uploadId}` |
| T2.5 进度查询 | ⏳ | `GET /api/videos/upload/progress` |
| T2.6 合并分片 | ⏳ | `POST /api/videos/upload/complete` |

---

## M3 — RabbitMQ 异步 + FFmpeg + 重试 ⏳ 0%

| 任务 | 状态 | 产出 |
|---|---|---|
| T3.1 RabbitMQ 配置 | ⏳ | 主队列 + TTL 重试队列 + DLQ |
| T3.2 消费者骨架 | ⏳ | 手动 ACK + 状态机幂等 |
| T3.3 FFmpeg 音频提取 | ⏳ | `ffmpeg -y -i input.mp4 -vn -ac 1 output.wav` |
| T3.4 ASR 转写 | ⏳ | 第三方 API → `transcript_segment` |
| T3.5 分段摘要 | ⏳ | 10min 分段 → 局部摘要 → 二级汇总 |
| T3.6 失败重试 | ⏳ | retry_count < 3 → TTL 队列 |

---

## M4 — 结果查看 + 内容检索 ⏳ 0%

| 任务 | 状态 | 产出 |
|---|---|---|
| T4.1 视频详情+状态 | ⏳ | `GET /api/videos/{id}` |
| T4.2 字幕查询 | ⏳ | `GET /api/videos/{id}/transcript` |
| T4.3 摘要查询 | ⏳ | `GET /api/videos/{id}/summary` |
| T4.4 关键词检索 | ⏳ | `GET /api/videos/{id}/search?keyword=xxx` |
| T4.5 权限校验 | ⏳ | `user_video.user_id` 校验 |

---

## M5 — 限流 + 部署 + 演示页 ⏳ 0%

| 任务 | 状态 | 产出 |
|---|---|---|
| T5.1 上传限流 | ⏳ | Redis 固定窗口 5次/分钟 |
| T5.2 解析并发控制 | ⏳ | Worker 线程池 4 + 用户并发 2 |
| T5.3 定时清理 | ⏳ | `@Scheduled` 清理分片临时文件 |
| T5.4 Dockerfile | ⏳ | API + Worker 镜像 |
| T5.5 Docker Compose 全栈 | ⏳ | 完整部署脚本 |
| T5.6 README 完善 | ⏳ | 启动指南 + 截图 |
| T5.7 最小 Vue 演示页 | ⏳ | 登录/上传/列表/搜索 |
