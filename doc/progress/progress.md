# VideoBrief 开发进度

最后更新：2026-07-23

## 当前结论

V2 工程实现和 2026-07-17 项目加固已完成，问题报告 Q-001 至 Q-012 均有实现与自动化证据。2026-07-23 又完成 Agent 契约加固，并使用本地 DeepSeek 凭据实际通过 Planner、Executor、Critic、Replanner 四角色调用。完整三模态真实视频冒烟、10/30/60 分钟固定环境性能基准仍是独立外部门禁，不能计入已通过项。

## 已落地

| 领域 | 状态 | 仓库事实 |
|---|---|---|
| Flyway Schema | 已完成 | V1–V5；V5 增加角色 Prompt 版本审计，历史空库/完整 V2 升级和部分 V2 fail-fast 由真实 MySQL 验证 |
| 权限隔离 | 已完成 | 旧接口按 user_video 授权；Agent Run GLOBAL_DEFAULT/PRIVATE 可见性 |
| 上传可靠性 | 已完成 | 服务端 MD5、FFprobe、staging/copy、秒传、chunk MD5、CAS 与失败回收 |
| 多模态解析 | 已完成 | FFprobe/FFmpeg、600 秒 ASR 切片、关键帧、ASR/OCR 并行、30 秒融合 |
| 模型适配 | 已完成 | Transcription/Vision/Chat 可独立选择 Mock/OpenAI-compatible；本地启用 DeepSeek Chat，Vision/ASR 保持 Mock |
| Agent 工作流 | 已完成 | 单编排器多角色工作流；计划覆盖、逐项证据、依赖失效、严格局部 Replanner 和角色 Prompt 版本均由代码强制 |
| Checkpoint/租约 | 已完成 | 9 类阶段、lease/3 心跳、owner/version fencing、失租停止写入 |
| 消息可靠性 | 已完成 | 事务 Outbox、confirm/return、补偿/重放/保留、旧 Long 兼容、TTL/DLQ |
| AI 稳定性 | 已完成 | Redis 令牌桶、最多 4 次、Retry-After、Full Jitter、调用审计 |
| V2 API | 已完成 | analyses/status/artifact/context/retry，统一归属校验 |
| Vue 演示端 | 已完成 | 注册、登录、单飞 refresh、受控轮询、时间轴、产物、恢复入口 |
| Compose | 已完成 | local 仅 127.0.0.1；production 强 secret/无基础设施宿主端口；固定镜像版本 |

## 已通过验证

- 后端全套测试：38 个 suite、103 个测试、0 失败/错误/跳过，含生产 Mapper/配置的 MySQL、Redis、RabbitMQ、MinIO Testcontainers。
- 前端：5 个 Vitest 文件、13 个测试、TypeScript 检查和生产构建。
- Docker：API、Worker、Web 镜像构建成功；local/test/prod Compose 正向检查和 production 缺 secret 负向检查通过。
- 空卷 HTTP 冒烟：local Mock 验证码、注册、登录通过，独立 project/动态端口在 finally 清理。
- Playwright Chromium：注册登录/真实短 TTL refresh，以及最小视频上传、失败与成功终态停止轮询、双用户 403、Checkpoint 恢复，2/2 通过。
- 8 秒动态 MP4 Mock 冒烟：解析 `SUCCESS`，Agent `SUCCESS/PASS`，生成 1 个 VideoContext 和 `VideoBriefArtifactV1`。
- Checkpoint 恢复：注入 Agent `FAILED` 后通过 API 恢复，新增模型调用 0，复用 7 个模型阶段。
- 秒传：同用户相同 MD5 再次 init 返回 `instantUpload=true` 和原 `userVideoId`。
- DeepSeek Chat：四次真实调用覆盖 Planner、Executor、Critic、Replanner，结构化输出和加固后契约测试通过。

## 未通过或未执行的外部门禁

| 门禁 | 状态 | 原因/下一步 |
|---|---|---|
| DeepSeek Chat 四角色契约 | 已执行 | Planner、Executor、Critic、Replanner 真实结构化调用通过 |
| 三套真实模型 API 小视频冒烟 | 未执行 | 当前仅有 Chat key；Vision/Transcription 凭据提供后分别设置对应 `*_PROVIDER=openai-compatible` 执行 |
| 10/30/60 分钟串/并行各 3 次 p50/p95 | 未执行 | 不写推算值；需在固定硬件、固定供应商和固定模型版本下运行 |
| 20 次/模态故障注入矩阵 | 部分覆盖 | 单元/恢复测试已覆盖关键分支，尚未完成真实供应商 20 次矩阵 |
| 浏览器加固闭环 | 已执行 | Playwright 已验证注册、登录、真实 401 refresh、上传、双用户越权、失败恢复和两类终态停止轮询 |

详细证据见 `doc/verification/project-hardening-verification-2026-07-17.md`；V2 既有全链路证据见 `doc/verification/v2-delivery-report.md`。
