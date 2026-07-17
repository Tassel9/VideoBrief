# VideoBrief V2 多模态 Agent 平台实施计划

对应需求：`doc/requirements/v2-agent-platform-upgrade-requirements.md`

状态：阶段 A–F 工程工作及 2026-07-17 项目加固已完成；真实 API 和性能基准待外部条件满足。

## 阶段 A：稳定 V2 基线

- [x] 在 `feature/v2-agent-platform` 保留并接管原未提交草稿。
- [x] 修复 `VideoUploadServiceImpl` 未定义 `taskId`、事务边界、SQL 与格式问题。
- [x] M1 作为旧基线，V2 作为可独立执行的增量 SQL。
- [x] 统一 Java 17、Spring Boot 3.5.16、Spring AI 1.1.8。
- [x] 提交 `chore: stabilize v2 upgrade baseline`。

## 阶段 B：多模态 VideoContext

- [x] FFprobe 探测与 FFmpeg 音频/切片/关键帧处理。
- [x] ASR/OCR 顶层并行和模态内并发 2。
- [x] 三类独立 OpenAI-compatible 配置与默认 Mock。
- [x] 全局时间戳、固定 evidence ID、30 秒融合和降级语义。
- [x] 上下文成功后以消息驱动 Agent。
- [x] 提交 `feat: build parallel multimodal video context`。

## 阶段 C：多 Agent 工作流

- [x] Agent 队列、运行租约、状态 CAS 和手动 ACK。
- [x] Planner 白名单、8 步上限和 DAG 校验。
- [x] Executor 上下文隔离、DAG wave 并行和证据校验。
- [x] 确定性 Critic + 模型 Critic。
- [x] 最多两轮局部 Replanner。
- [x] `VideoBriefArtifactV1` 与旧摘要兼容回写。
- [x] 提交 `feat: add checkpointed multi-agent workflow`。

## 阶段 D：恢复、幂等与 AI 稳定性

- [x] 9 类 Checkpoint 和配置感知 inputHash。
- [x] V2 消息、旧 Long 兼容、TTL/DLQ、安全反序列化。
- [x] 秒传、恢复、chunk MD5、原子移动、完整 MD5、短锁和 CAS。
- [x] Redis 令牌桶、最多 4 次、Retry-After、Full Jitter 和调用审计。
- [x] 外部媒体/模型调用移出长事务。
- [x] 提交 `feat: harden messaging idempotency and ai retries`。

## 阶段 E：API、Vue 与 Compose

- [x] 五个 V2 API 与上传契约扩展。
- [x] 统一用户视频归属校验。
- [x] Vue 3/TypeScript/Vite/Pinia/Router/Axios 演示端。
- [x] spark-md5 上传、轮询、时间轴、降级、产物和恢复入口。
- [x] Nginx Web 镜像和 API/Worker 根目录 Maven 多阶段构建。
- [x] 提交 `feat: add minimal vue demonstration`。

## 阶段 F：测试、文档与交付

- [x] 时间戳、融合、DAG、证据、Checkpoint、重规划、令牌桶与 Full Jitter 单元测试。
- [x] 上传秒传/恢复/错误 MD5/重复片/并发 complete/完整 MD5 测试。
- [x] Testcontainers 的 MySQL、Redis、RabbitMQ 验证。
- [x] 三类 OpenAI-compatible 地址、认证和结构化响应 Stub 测试。
- [x] Vue Vitest、TypeScript 与生产构建。
- [x] Mock Compose 全链路和 Checkpoint 恢复冒烟。
- [x] 提交 `test: verify v2 recovery and multimodal pipeline`。
- [x] 同步 README、架构、进度、CHANGELOG 和验证报告。
- [ ] 三套真实 API 小视频冒烟：等待密钥。
- [ ] 10/30/60 分钟固定环境串/并行各 3 次：等待基准环境和真实模型配置。
- [x] Playwright 浏览器闭环：首次注册、登录、真实短 TTL Access Token 自动刷新、上传、双用户越权、失败恢复和终态停止轮询通过。
- [x] 提交 `docs: complete v2 delivery documentation`（`f1a32ce`）。

加固批次补充完成了旧 API/Agent 权限隔离、租约 fencing、事务 Outbox、普通上传服务端校验、完整清理、Flyway 和 local/production Compose 边界。实施与证据分别见 `project-hardening-plan-2026-07-17.md` 和 `../verification/project-hardening-verification-2026-07-17.md`。

## 最终 Git 流程

1. 在功能分支完成全部本地门禁与最后文档提交。
2. 将本地 `master` 快进到功能分支并重命名为 `main`。
3. 配置 `origin=https://github.com/Tassel9/VideoBrief.git`。
4. 推送前重新读取远端 `main` OID。
5. 使用 `git push --force-with-lease=main:<fresh-oid> -u origin main` 精确替换远端 `main`。
6. 校验远端 `main` 与本地 HEAD 一致，并确认 `experiment/laptop-h23qk3kf` 未变化。

GitHub 凭证不可用时只停止在推送步骤，本地已验收提交保持完整。按用户明确选择，不创建远端旧 main 的备份分支。
