# VideoBrief 开发进度

最后更新：2026-07-15

## 当前结论

V2 工程实现、Mock 回归、Compose 构建和 HTTP 全链路已完成。真实三模型 API 冒烟、10/30/60 分钟固定环境性能基准和浏览器可视化点击测试仍是独立门禁，不能计入已通过项。

## 已落地

| 领域 | 状态 | 仓库事实 |
|---|---|---|
| V2 增量 Schema | 已完成 | `v2-agent-platform.sql` 可在 M1 后独立执行 |
| 上传可靠性 | 已完成 | 秒传、恢复、chunk MD5、原子移动、完整 MD5、短锁与 CAS |
| 多模态解析 | 已完成 | FFprobe/FFmpeg、600 秒 ASR 切片、关键帧、ASR/OCR 并行、30 秒融合 |
| 模型适配 | 已完成 | Transcription/Vision/Chat 三套独立 OpenAI-compatible 配置，默认 Mock |
| Agent 工作流 | 已完成 | Planner、Executor DAG、Critic、最多两轮局部 Replanner |
| Checkpoint | 已完成 | 9 类阶段，输入 Hash 命中复用，租约超时接管 |
| 消息可靠性 | 已完成 | V2 消息、旧 Long 兼容、手动 ACK、TTL、DLQ、安全反序列化 |
| AI 稳定性 | 已完成 | Redis 令牌桶、最多 4 次、Retry-After、Full Jitter、调用审计 |
| V2 API | 已完成 | analyses/status/artifact/context/retry，统一归属校验 |
| Vue 演示端 | 已完成 | 登录、分片上传、列表详情、2 秒轮询、时间轴、产物、恢复入口 |
| Compose | 已完成 | API/Worker 根目录 Maven 多阶段构建、Nginx 代理、默认 Mock |

## 已通过验证

- 后端全套测试：57 个测试，含 Testcontainers 的 MySQL、Redis、RabbitMQ 验证。
- 前端：2 个 Vitest、TypeScript 检查和生产构建。
- Docker：API、Worker、Web 镜像构建成功，`docker compose config` 通过。
- 8 秒动态 MP4 Mock 冒烟：解析 `SUCCESS`，Agent `SUCCESS/PASS`，生成 1 个 VideoContext 和 `VideoBriefArtifactV1`。
- Checkpoint 恢复：注入 Agent `FAILED` 后通过 API 恢复，新增模型调用 0，复用 7 个模型阶段。
- 秒传：同用户相同 MD5 再次 init 返回 `instantUpload=true` 和原 `userVideoId`。

## 未通过或未执行的外部门禁

| 门禁 | 状态 | 原因/下一步 |
|---|---|---|
| 三套真实模型 API 小视频冒烟 | 未执行 | 当前环境未提供三类 API key；提供后设置 `VIDEO_BRIEF_AI_PROVIDER=openai-compatible` 执行 |
| 10/30/60 分钟串/并行各 3 次 p50/p95 | 未执行 | 不写推算值；需在固定硬件、固定供应商和固定模型版本下运行 |
| 20 次/模态故障注入矩阵 | 部分覆盖 | 单元/恢复测试已覆盖关键分支，尚未完成真实供应商 20 次矩阵 |
| 浏览器可视化闭环 | 未执行 | 本轮内置浏览器没有可用实例；HTTP 与前端构建已通过 |

详细证据见 `doc/verification/v2-delivery-report.md`。
