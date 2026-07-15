# Changelog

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
