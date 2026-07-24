# Changelog

## [Concurrent Task Ingress Hardening] - 2026-07-24

### Added

- `Idempotency-Key`、requestKey singleflight、用户创建锁、全局/用户令牌桶与压力快照准入。
- Flyway V6 并发索引和 Outbox `batch_token`；Prometheus 创建、准入、状态延迟、Outbox/Rabbit/Hikari 指标。
- MySQL/Redis/RabbitMQ Testcontainers 并发与故障测试，以及 Docker k6 创建、状态和 Outbox 脚本。

### Changed

- Outbox 发布改为 `READ COMMITTED + FOR UPDATE SKIP LOCKED` 批量短事务领取，四线程在事务外 Confirm。
- Agent 状态与视频列表改为 Join 查询；Parse/Agent 使用独立 Listener Factory；API/Worker Hikari 显式限制为 10 连接。
- 普通上传和分片合并共享 Redis 容量/磁盘租约。

### Fixed

- 修复 Outbox 两发布者在 MySQL 默认 RR 隔离级别下可能出现的 gap-lock 死锁。
- 修复 Publisher Executor 饱和时仍领取整批事件并产生无意义 PENDING 重试与告警的问题。
- 修复 `shadow` 模式错误旁路 Redis/压力快照不可用；默认 `fail-closed` 现在始终拒绝新建任务。
- 修复强制重跑的重试无稳定幂等键、分片合并绕过全局上传容量以及详情页重复轮询视频详情的问题。

### Verified

- Maven：52 suites、142 tests、0 failure/error；指定基础设施 suite 全部执行且 `skipped=0`。
- 前端：5 个 Vitest 文件、13 tests、typecheck/build；Mock Compose 注册和 Playwright 2/2 通过。
- k6：shadow 创建 p95 6.16ms，enforced 已准入 p95 214.55ms，状态接口 p95 4.35ms，Outbox 发布延迟 p95 1s。
- Hikari timeout、MySQL deadlock/lock-wait timeout、Publisher Executor rejection 和 Outbox publish failure 均为 0。


## [Agent Contract Hardening] - 2026-07-23

### Added

- 四角色独立 Prompt 版本目录，Checkpoint inputHash 与 `model_invocation.prompt_version` 同步记录实际角色版本。
- Chat、Vision、Transcription 分模态 Provider 开关，支持本地 `DeepSeek Chat + Mock Vision/Transcription`。
- Planner 覆盖、逐项 evidence、Replanner 精确替换、依赖失效闭包和 DeepSeek 四角色真实契约测试。

### Fixed

- 修复 Replanner 只靠 Prompt 限制替换范围、可能新增或漏掉 redo 步骤的问题。
- 修复上游步骤重做后仍复用依赖下游结果的问题。
- 修复 ArtifactItem 可不带 evidence，以及缺失计划输出可能得到无可执行 redo 集合的问题。

### Verified

- 聚焦回归：14 tests，0 failure/error/skip。
- DeepSeek `deepseek-v4-flash`：Planner、Executor、Critic、Replanner 四次真实结构化调用通过。

## [Project Hardening] - 2026-07-17

### Added

- Flyway V1–V4、schema preflight/advisory lock、Agent visibility/contextVersion 回填和 `message_outbox`。
- Parse/Agent lease/3 心跳、owner/version fencing 写入、Outbox confirm/return 发布、卡单补偿、maintenance 重放和已发布事件保留。
- 普通上传服务端 MD5、FFprobe、随机本地/MinIO staging、server-side copy、watchdog 锁和数据库失败对象回收。
- 上传 reservation/空间门禁、UPLOADING/FAILED/MERGING 清理状态机、Redis/分片/merge 回收、本地/MinIO orphan 分页扫描和失败重试。
- local-only Mock 验证码、注册页面、Axios 单飞 refresh、JSON 401、终态停止轮询与 contextVersion 增量加载。
- local/prod/test Compose 分层、生产强凭据校验、隔离 HTTP 冒烟、Playwright E2E 和一键加固门禁脚本。

### Changed

- 旧 `/status/{id}`、`/retry/{id}` 的 id 统一解释为 `user_video.id`，并提供 404/403/409 语义。
- Agent Run 仅允许严格默认、非 force 分析按文件全局复用；custom/force Run 按用户隔离。
- 关键 RabbitMQ 投递从业务路径直接发送改为事务 Outbox，API 成功不再依赖 broker 当时在线。
- local 宿主端口全部绑定 `127.0.0.1`；production overlay 清除基础设施宿主端口并拒绝弱/默认 secret。
- API/Worker/Web 与基础设施镜像固定到精确版本；API/Worker 镜像安装固定 FFmpeg/FFprobe `8.0.1-r1`。

### Fixed

- 修复跨用户读取/重试旧解析任务和同文件自定义 Agent Run 的越权问题。
- 修复长任务租约不续期导致重复接管、旧 Worker 晚到结果覆盖的问题。
- 修复数据库提交成功但 MQ 投递失败造成任务永久卡单的问题。
- 修复普通上传信任客户端 MD5、失败对象残留，以及 MERGING/分片/Redis 临时资源无法完整回收的问题。
- 修复 Access Token 到期中断会话、旧摘要 JSON/章节解析、详情页永久全量 Context 轮询和空环境无法注册的问题。

### Verified

- `.\scripts\verify-hardening.ps1`：通过。
- Maven：38 suites、103 tests、0 failure、0 error、0 skipped。
- 前端：5 个 Vitest 文件、13 tests；TypeScript、Vite build、Playwright 2/2 通过。
- Flyway 真实 MySQL和生产 Mapper/Redis/RabbitMQ Testcontainers：通过且基础设施测试 0 skipped。
- local/test/prod Compose、production secret 正反检查、空卷注册登录 smoke：通过。

详细追踪见 `doc/verification/project-hardening-verification-2026-07-17.md`。

## [V2 Agent Platform] - 2026-07-15

### Added

- 增量数据库迁移：OCR、VideoContext、Agent Run/Step、Checkpoint、模型调用和结构化产物。
- FFprobe/FFmpeg 媒体流水线，以及并行 ASR/OCR、全局毫秒时间戳与 30 秒上下文融合。
- 三套独立 OpenAI-compatible Transcription、Vision、Chat 适配器和默认 Mock Provider。
- Planner–Executor–Critic–Replanner 工作流、DAG 校验、证据校验和 `VideoBriefArtifactV1`。
- 阶段级 Checkpoint、运行租约、版本化 RabbitMQ 消息、TTL 重试和 DLQ。
- Redis Lua 令牌桶、`Retry-After`、Full Jitter 退避和 `model_invocation` 审计。
- 上传秒传、断点续传、chunk MD5、原子移动、完整文件 MD5 和合并状态 CAS。
- V2 analyses、artifact、context、retry API，以及 Vue 3 + TypeScript 演示端。
- Testcontainers 基础设施测试、独立三 API Stub 测试、恢复测试和 Compose Mock 冒烟。

### Changed

- 统一到 Java 17、Spring Boot 3.5.16、Spring AI 1.1.8 和 Redisson 3.52。
- API 与 Worker 镜像改为从仓库根目录执行 Maven 多阶段构建，并缓存 Maven 依赖。
- Worker 改为非 Web 进程；Web Nginx 使用 Docker DNS 动态解析 API 服务。
- 旧摘要接口由 V2 产物回写，原 M1–M5 API 保持兼容。

### Fixed

- 修复 V2 草稿中上传服务未定义 `taskId` 导致的编译失败。
- 修复 Spring AMQP 反序列化白名单升级后版本化消息无法消费的问题。
- 修复 MyBatis-Plus 通用 `updateById` 在 Agent 恢复路径上的乐观锁参数绑定异常，改为显式版本 CAS。
- 修复旧 Redisson 与 Spring Data Redis 3.5 组合造成的运行期递归异常。
- 修复 Linux Web 镜像缺少可选原生依赖，以及 API 重建后 Nginx 缓存旧容器地址的问题。

### Verified

- `mvn clean test`：57 个测试通过。
- `npm ci && npm run test && npm run typecheck && npm run build`：通过。
- `docker compose config` 和 API/Worker/Web 镜像构建：通过。
- Mock Compose 上传、解析、Agent、产物、秒传和失败恢复：通过。

### External gates

- 当前环境未提供三类真实模型密钥，因此真实 API 小视频冒烟未执行。
- 固定环境 10/30/60 分钟串/并行性能报告尚未生成，不在文档中填入推算数据。
- 内置浏览器无可用实例，未执行可视化点击测试。

## [M1–M5] - 2026-06-15

- 完成用户/JWT、普通与分片上传、MinIO、RabbitMQ 异步解析、字幕/摘要/搜索、限流、清理任务和初版 Docker 部署。
- 该版本是 V2 的兼容基线；详细历史可从 Git 提交记录查看。
