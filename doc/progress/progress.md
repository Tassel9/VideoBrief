# 项目模块开发进度

> 最后更新：2026-06-15

---

## 进度总览

```
M0 ████████████████████ 100%  工程骨架 + 用户模块
M1 ░░░░░░░░░░░░░░░░░░░░   0%  视频上传 + MinIO + MD5 秒传
M2 ░░░░░░░░░░░░░░░░░░░░   0%  分片上传 + 断点续传
M3 ░░░░░░░░░░░░░░░░░░░░   0%  RabbitMQ 异步 + FFmpeg + 任务状态机
M4 ░░░░░░░░░░░░░░░░░░░░   0%  ASR 转写 + 分段摘要 + 内容检索
M5 ░░░░░░░░░░░░░░░░░░░░   0%  限流 + 部署 + 演示页
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
总体 ████░░░░░░░░░░░░░░░░  ~8%
```

---

## M0 — 工程骨架 + 用户模块 ✅ 100%

| 任务 | 状态 | 产出 |
|---|---|---|
| T0.1 多模块 Maven 工程 | ✅ | 父 POM + 5 子模块 |
| T0.2 `docker-compose.yml` | ✅ | MySQL/Redis/RabbitMQ/MinIO |
| T0.3 `application.yml` | ✅ | 数据源/Redis/RabbitMQ/MinIO |
| T0.4 统一响应体 + 全局异常 | ✅ | `R<T>` + HTTP 状态对齐的 `GlobalExceptionHandler` |
| T0.5 `tb_user` + MyBatis-Plus | ✅ | Entity/Service/Mapper 分包，时间字段使用 `gmt_create/gmt_modified` |
| T0.6 JWT + Security | ✅ | `JwtUtils`/`JwtAuthFilter`/`SecurityConfig`，JWT 密钥配置外置 |
| T0.7 注册/登录/个人信息 | ✅ | `UserController` 5 接口，返回 VO 并脱敏 |
| 单元测试 | ⚠️ | 已补充 12 个测试用例；当前 shell 未安装 Maven，待本地执行 |
| Git 初始化 | ✅ | 首次 commit |

---

## M1 — 视频上传 + MinIO + MD5 秒传 ⏳ 0%

| 任务 | 状态 | 产出 |
|---|---|---|
| T1.1 核心 DDL | ⏳ | `file_object`、`user_video`、`video_analysis_task` |
| T1.2 MinIO Service | ⏳ | `uploadFile` / `removeObject` |
| T1.3 普通上传接口 | ⏳ | `POST /api/videos/upload` |
| T1.4 MD5 秒传 | ⏳ | `file_object.file_md5` UNIQUE |
| T1.5 Redisson 短锁 | ⏳ | `video:lock:{fileMd5}` |
| T1.6 afterCommit 发 MQ | ⏳ | `TransactionSynchronization` |
| T1.7 我的视频列表 | ⏳ | `GET /api/videos` |

---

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
