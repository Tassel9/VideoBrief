# VideoBrief 开发进度

最后更新：2026-07-24

## 当前结论

V2 工程实现、2026-07-17 项目加固、2026-07-23 Agent 契约加固和 2026-07-24 高并发控制面加固均已完成。DeepSeek 真实覆盖 Planner、Executor、Critic、Replanner 四角色；高并发门禁覆盖幂等准入、Outbox、状态查询和故障恢复。完整三模态真实视频冒烟、10/30/60 分钟模型流水线基准仍是独立外部门禁，不能计入已通过项。

## 已落地

| 领域 | 状态 | 仓库事实 |
|---|---|---|
| Flyway Schema | 已完成 | V1–V6；V5 增加角色 Prompt 版本审计，V6 增加任务准入、Outbox 批量领取和补偿/租约索引；真实 MySQL 迁移验证 |
| 权限隔离 | 已完成 | 旧接口按 user_video 授权；Agent Run GLOBAL_DEFAULT/PRIVATE 可见性 |
| 上传可靠性 | 已完成 | 服务端 MD5、FFprobe、staging/copy、秒传、chunk MD5、CAS 与失败回收 |
| 多模态解析 | 已完成 | FFprobe/FFmpeg、600 秒 ASR 切片、关键帧、ASR/OCR 并行、30 秒融合 |
| 模型适配 | 已完成 | Transcription/Vision/Chat 可独立选择 Mock/OpenAI-compatible；本地启用 DeepSeek Chat，Vision/ASR 保持 Mock |
| Agent 工作流 | 已完成 | 单编排器多角色工作流；计划覆盖、逐项证据、依赖失效、严格局部 Replanner 和角色 Prompt 版本均由代码强制 |
| Checkpoint/租约 | 已完成 | 9 类阶段、lease/3 心跳、owner/version fencing、失租停止写入 |
| 消息可靠性 | 已完成 | 事务 Outbox、SKIP LOCKED 批量领取、有界四线程 Confirm、补偿/重放/保留、旧 Long 兼容、TTL/DLQ |
| 高并发准入 | 已完成 | requestKey singleflight、用户创建锁、全局/用户令牌桶、MySQL 非终态计数、压力快照和 409/429/503 |
| AI 稳定性 | 已完成 | Redis 令牌桶、最多 4 次、Retry-After、Full Jitter、调用审计 |
| V2 API | 已完成 | analyses/status/artifact/context/retry，统一归属校验 |
| Vue 演示端 | 已完成 | 注册、登录、单飞 refresh、受控轮询、时间轴、产物、恢复入口 |
| Compose | 已完成 | local 仅 127.0.0.1；production 强 secret/无基础设施宿主端口；固定镜像版本 |

## 已通过验证

- 后端全套测试：52 个 suite、142 个测试、0 失败/错误；唯一 skip 为默认关闭的 DeepSeek live 测试，指定 MySQL/Redis/RabbitMQ/MinIO Testcontainers 均 `skipped=0`。
- 前端：5 个 Vitest 文件、13 个测试、TypeScript 检查和生产构建。
- Docker：API、Worker、Web 镜像构建成功；local/test/prod Compose 正向检查和 production 缺 secret 负向检查通过。
- 空卷 HTTP 冒烟：local Mock 验证码、注册、登录通过，独立 project/动态端口在 finally 清理。
- Playwright Chromium：注册登录/真实短 TTL refresh，以及最小视频上传、失败与成功终态停止轮询、双用户 403、Checkpoint 恢复，2/2 通过。
- 8 秒动态 MP4 Mock 冒烟：解析 `SUCCESS`，Agent `SUCCESS/PASS`，生成 1 个 VideoContext 和 `VideoBriefArtifactV1`。
- Checkpoint 恢复：注入 Agent `FAILED` 后通过 API 恢复，新增模型调用 0，复用 7 个模型阶段。
- 秒传：同用户相同 MD5 再次 init 返回 `instantUpload=true` 和原 `userVideoId`。
- DeepSeek Chat：四次真实调用覆盖 Planner、Executor、Critic、Replanner，结构化输出和加固后契约测试通过。
- 高并发：shadow 创建 p95 6.16ms，enforced 已准入 p95 214.55ms，状态接口 250 RPS p95 4.35ms，Outbox 50 event/s 发布延迟 p95 1s；无 Hikari timeout、MySQL deadlock 或 lock-wait timeout。

## 未通过或未执行的外部门禁

| 门禁 | 状态 | 原因/下一步 |
|---|---|---|
| DeepSeek Chat 四角色契约 | 已执行 | Planner、Executor、Critic、Replanner 真实结构化调用通过 |
| 三套真实模型 API 小视频冒烟 | 未执行 | 当前仅有 Chat key；Vision/Transcription 凭据提供后分别设置对应 `*_PROVIDER=openai-compatible` 执行 |
| 10/30/60 分钟串/并行各 3 次 p50/p95 | 未执行 | 不写推算值；需在固定硬件、固定供应商和固定模型版本下运行 |
| 20 次/模态故障注入矩阵 | 部分覆盖 | 单元/恢复测试已覆盖关键分支，尚未完成真实供应商 20 次矩阵 |
| 浏览器加固闭环 | 已执行 | Playwright 已验证注册、登录、真实 401 refresh、上传、双用户越权、失败恢复和两类终态停止轮询 |

详细证据见 `doc/verification/project-hardening-verification-2026-07-17.md`；V2 既有全链路证据见 `doc/verification/v2-delivery-report.md`。
# 2026-07-24 高并发加固

- [x] Agent 角色契约独立提交并真实 DeepSeek 四角色验证。
- [x] 任务幂等、singleflight、用户串行准入、压力快照和 409/429/503 语义。
- [x] Run+Outbox 短事务、V6 索引、状态/列表 Join 和 Hikari 显式配置。
- [x] Outbox `SKIP LOCKED` 批量领取、`READ COMMITTED` 死锁修复、并行 Confirm 和分类 Listener Factory。
- [x] 普通上传/分片合并共享容量租约，前端强制重跑幂等键与单次详情加载。
- [x] 容器化并发、Redis 故障、RabbitMQ 恢复、迁移与前端回归测试。
- [x] 最终 Compose/E2E/k6 原始证据与第二提交门禁（以验证报告为准）。
