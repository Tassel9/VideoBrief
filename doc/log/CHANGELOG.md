# 修改日志 (CHANGELOG)

> 格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)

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
