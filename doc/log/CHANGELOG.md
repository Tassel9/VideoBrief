# 修改日志 (CHANGELOG)

> 格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)

---

## [Unreleased]

### Added — M1-M5 全链路闭环 (2026-06-15)
- **视频上传闭环**：普通上传 `POST /api/videos/upload` + 分片上传 `init/chunk/complete` 四接口
- **MD5 去重**：`file_object.file_md5` UNIQUE + Redisson 短锁 `video:lock:{fileMd5}`
- **MinIO 封装**：`MinioService`（上传/下载/删除/预签名/存在检查）
- **分片断点续传**：`upload_session` MySQL 主记录 + Redis `upload:chunk:{uploadId}` 加速
- **RabbitMQ 异步消费**：`AnalysisTaskConsumer` 手动 ACK + 状态机幂等
- **TTL 三级重试**：30s/2m/10m 延迟队列 → DLQ
- **FFmpeg/ASR/LLM mock 链路**：`FfmpegService`/`AsrService`/`LlmService`
- **任务状态追踪**：`GET /api/videos/{id}/status`（current_step + progress）
- **手动重试**：`POST /api/videos/{id}/retry`
- **字幕/摘要/检索**：`transcript` / `summary` / `search` 三查询接口
- **Redis Lua 限流**：`RedisRateLimiter` 固定窗口原子化
- **上传清理 Job**：`UploadCleanupJob` 每日凌晨清理 24h 未完成会话
- **Worker 线程池**：`ThreadPoolTaskExecutor` core=2/max=4/queue=50
- **Docker 全栈**：API + Worker Dockerfile，compose 一键启动
- **33 个单元测试**：DTO 校验、VO 显示、去重、越权、搜索

### Changed
- `pom.xml` 新增 `io.minio:minio:8.5.7` 依赖
- `docker-compose.yml` 新增 api/worker 服务定义
- `README.md` 重构为完整启动指南和接口清单
- `doc/progress/progress.md` 更新 M1-M5 全部为 100%

### Verification
- `mvn clean test`：33 个测试用例全部通过，BUILD SUCCESS
- 全部 6 个模块编译通过

---

## [v4.1] — 2026-06-15

### Added (M0 完成)
- 多模块 Maven 工程骨架（common / model / service / api / worker）
- `docker-compose.yml`：MySQL 8.0 + Redis 7 + RabbitMQ 3.12 + MinIO
- 统一响应体 `R<T>`：`ok()` / `fail()` / `unauthorized()`
- 业务异常 `BizException` + 全局异常处理器 `GlobalExceptionHandler`
- JWT 工具类：`createAccessToken` / `createRefreshToken` / `parseToken`
- 用户实体 `User` + `UserMapper` + `UserService` / `UserServiceImpl`
- 注册（Redis 验证码）、登录（JWT）、Token 刷新、个人信息接口
- Spring Security 无状态配置 + `JwtAuthFilter`
- 11 个单元测试：`RTest(5)` + `BizExceptionTest(2)` + `JwtUtilsTest(4)`
- `README.md` 项目说明
- Git 初始化 + 首次 commit（33 files, 2138 lines）

### Changed
- 从 "VideoBrief 平台" 更名为 "VideoNote 智能视频笔记系统"
- 数据模型：`file_object` + `user_video` 拆分（MD5去重 + 用户归属解耦）
- 分布式锁策略：从长锁改为仅短临界区锁
- 去掉 outbox 模式，改用 `afterCommit` 发 MQ
- 去掉熔断器四组件、Function Calling、向量检索等过度设计

### Doc
- `doc/analysis/architecture.md` — 架构分析
- `doc/analysis/tech-stack.md` — 技术栈分析
- `doc/log/CHANGELOG.md` — 本文件
- `doc/progress/progress.md` — 模块进度

---

## [v3.0] — 2026-06-14

### Changed
- MVP 范围收敛：砍掉 URL 导入、智能问答、章节分割、多格式导出
- 拆离 `AsrProvider` 和 `LlmAnalysisStrategy` 接口
- 新增 `tb_video_task` 任务编排表
- Redisson 短锁 + WatchDog 设计
- S3 Multipart 分片上传协议设计

---

## [v2.0] — 2026-06-14

### Added
- URL 视频导入、智能问答、章节分割、多格式导出
- Redisson WatchDog、LangChain4j、AI 策略模式

---

## [v1.0] — 2026-06-14

### Added
- 初始需求文档和执行计划
- 技术栈选型（对齐黑马点评）
- 三大痛点定义
