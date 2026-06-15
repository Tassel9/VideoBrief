# VideoBrief 项目架构分析

> 日期：2026-06-15 · M1-M5 已完成

---

## 1. 架构概览

```
┌─────────────────────────────────────────────────────────┐
│                      前端 (Vue 3, M5 补)                  │
├─────────────────────────────────────────────────────────┤
│                   Nginx :80 (反向代理)                     │
├─────────────────────────────────────────────────────────┤
│              video-brief-api :8080 (Spring Boot)          │
│  ┌──────────┬──────────┬──────────┬──────────────────┐  │
│  │Controller│ Security │  Config  │ GlobalException  │  │
│  │ UserCtrl │VideoCtrl │ChunkCtrl │ StatusCtrl      │  │
│  │ContentCtr│          │          │                  │  │
│  └──────────┴──────────┴──────────┴──────────────────┘  │
├─────────────────────────────────────────────────────────┤
│              video-brief-service (业务层)                 │
│  ┌──────────┬──────────┬──────────┬──────────────────┐  │
│  │  Service │  Mapper  │  MinIO   │  RateLimiter     │  │
│  │ User Svc │Upload Svc│Chunk Svc │ Content Svc     │  │
│  └──────────┴──────────┴──────────┴──────────────────┘  │
├─────────────────────────────────────────────────────────┤
│              video-brief-model (数据层)                   │
│  ┌──────────┬──────────┬──────────┐                     │
│  │  Entity  │   DTO    │    VO    │                     │
│  │  FileObj │ UserVid  │ VTask    │                     │
│  │  UploadS │ Segment  │ Summary  │                     │
│  └──────────┴──────────┴──────────┘                     │
├─────────────────────────────────────────────────────────┤
│              video-brief-common (公共层)                  │
│  ┌──────┬───────────┬──────────┐                        │
│  │  R   │ Exception │   Utils  │                        │
│  └──────┴───────────┴──────────┘                        │
├─────────────────────────────────────────────────────────┤
│           video-brief-worker :8081 (MQ消费者)             │
│  ┌──────────┬──────────┬──────────┬──────────────────┐  │
│  │Consumer  │ FfmpegSvc│ AsrSvc   │ LlmSvc (mock)    │  │
│  │AnalysisT │          │          │                  │  │
│  └──────────┴──────────┴──────────┴──────────────────┘  │
├─────────────────────────────────────────────────────────┤
│                    中间件 (Docker)                        │
│  ┌────────┬────────┬──────────┬────────┐                │
│  │ MySQL  │ Redis  │ RabbitMQ │ MinIO  │                │
│  └────────┴────────┴──────────┴────────┘                │
└─────────────────────────────────────────────────────────┘
```

---

## 2. 核心数据流

```
用户上传
  ├─ 普通上传: POST /api/videos/upload
  │    → MinIO 存储 → Redisson 短锁查重
  │    → 创建 file_object / user_video / video_analysis_task
  │    → afterCommit 投递 MQ
  │
  └─ 分片上传: POST /api/videos/upload/init → chunk → complete
       → MySQL upload_session + Redis chunk 进度
       → 合并锁防重复 → MD5 校验 → MinIO → 复用 M1 建记录

Worker 消费
  → AMQP 手动 ACK → 状态机 WAITING → PROCESSING
  → FFmpeg 音频提取 → ASR 语音识别 → LLM 摘要
  → 写字幕/摘要入库 → SUCCESS
  → 失败 → TTL 重试 (30s/2m/10m) → DLQ

用户查询
  → GET /api/videos/{id}/transcript → 时序字幕
  → GET /api/videos/{id}/summary → 全文摘要 + 关键词 + 章节
  → GET /api/videos/{id}/search → LIKE 检索字幕定位时间点
```

```
video-brief-api ──────→ video-brief-service ──→ video-brief-model
       │                        │                      │
       │                        ↓                      │
       └────────────────→ video-brief-common ←────────┘
                                ↑
              video-brief-worker
```

- `api` 依赖 `service` + `common`
- `service` 依赖 `model` + `common`
- `model` 无内部依赖（仅第三方）
- `common` 无内部依赖（仅第三方）
- `worker` 依赖 `service`（继承其 Mapper + Redis 配置）

---

## 3. 分层职责

| 模块 | 职责 | 当前状态 |
|---|---|---|
| `video-brief-common` | `R<T>` 响应体、`BizException`、`JwtUtils` | ✅ M0 完成 |
| `video-brief-model` | `User`、`RegisterDTO`、`LoginDTO` | ✅ M0 完成 |
| `video-brief-service` | `UserMapper`、`UserService`、`UserServiceImpl` | ✅ M0 完成 |
| `video-brief-api` | `UserController`、`SecurityConfig`、`JwtAuthFilter`、`GlobalExceptionHandler` | ✅ M0 完成 |
| `video-brief-worker` | `VideoBriefWorkerApplication`（骨架） | ⏳ 待 M3 实现 |

---

## 4. 核心设计决策

| 决策 | 说明 |
|---|---|
| **单体多模块** | 不做微服务，5 个 Maven 模块编译隔离、运行期同进程 |
| **短锁临界区** | Redisson 只锁"查MD5+建记录"，不锁长任务 |
| **afterCommit 发 MQ** | `@Transactional` + `TransactionSynchronization.afterCommit()` 发消息，不用 outbox |
| **MySQL 唯一索引兜底** | `file_md5` UNIQUE KEY，即使 Redis 锁失效也能防重 |
| **JWT 无状态** | accessToken 2h + refreshToken 7d，Redis 缓存 refreshToken |
| **Worker 独立进程** | API :8080 和 Worker :8081 分开部署，资源隔离 |

---

## 5. 数据流

```
用户注册/登录:
  POST /api/user/register → UserController → UserService → UserMapper → MySQL
                         ↓
                      Redis (验证码)

JWT 认证:
  Authorization: Bearer <token>
  → JwtAuthFilter → parseToken → SecurityContext

视频上传 (M1 待实现):
  POST /api/videos/upload → MinIO存储 → MySQL写file_object/user_video
  → afterCommit → RabbitMQ → Worker异步消费
```

---

## 6. 技术债务 & 待办

| 项 | 说明 | 计划 |
|---|---|---|
| 集成测试 | UserModuleTest 需要 Redis mock | M3 时补 |
| MinIO Service | 上传/下载/删除封装 | M1 |
| RabbitMQ 配置 | 队列/交换机/绑定 | M3 |
| Worker 消费者 | FFmpeg/ASR/LLM 实现 | M3-M4 |
| 前端演示页 | 最小 Vue 页面 | M5 |
