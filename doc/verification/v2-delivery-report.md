# VideoBrief V2 交付验证报告

验证日期：2026-07-15

平台：Windows + Docker Desktop，Java 17，默认 Mock Provider

## 1. 自动化门禁

| 门禁 | 结果 | 证据 |
|---|---|---|
| `mvn clean test` | 通过 | 57 tests，0 failure，0 error |
| Testcontainers | 通过 | MySQL 唯一约束/租约 CAS、Redis 令牌桶、RabbitMQ 重投/TTL/DLQ |
| OpenAI-compatible Stub | 通过 | Transcription/Vision/Chat 独立地址、认证和结构化响应 |
| `npm ci` | 通过 | lockfile 可在 Windows 和 Linux 镜像安装 |
| `npm run test` | 通过 | 2 Vitest |
| `npm run typecheck` | 通过 | 无 TypeScript 错误 |
| `npm run build` | 通过 | Vite 生产构建成功 |
| `docker compose config` | 通过 | Compose 配置可展开 |
| Docker build | 通过 | API、Worker、Web 三个镜像 |

## 2. Mock Compose 全链路

测试样本由 FFmpeg 动态生成，时长 8 秒，大小 808,728 bytes，MD5 为 `bd01bada0d14e1ed455a2aa949269900`，样本未提交到 Git。

| 检查项 | 结果 |
|---|---|
| 登录与 JWT | 通过 |
| 分片上传与完整 MD5 | 通过 |
| `VideoParseRequestedV2` 消费 | 通过 |
| FFprobe/FFmpeg | 通过 |
| Mock ASR + OCR | 通过 |
| 30 秒 VideoContext | 1 段，含 1 个 ASR 和 1 个 OCR evidence |
| Agent Run | `SUCCESS` / `DONE` / `PASS` |
| 结构化产物 | `VideoBriefArtifactV1` / `PASS` |
| Checkpoint | 12 行全部 `SUCCESS` |
| Rabbit 队列 | 主队列、重试队列、Agent 队列、DLQ 全部清空 |
| 秒传 | 同 MD5 init 返回 `instantUpload=true`、`userVideoId=1` |

V2 HTTP 查询验证：status、artifact、context 全部在带用户 Token 的情况下返回成功；context 同时返回 ASR/OCR 证据。

## 3. 恢复验证

将已完成 Agent Run 注入为 `FAILED`，通过 `POST /api/videos/1/analyses/1/retry` 恢复：

- 最终状态：`SUCCESS / DONE`
- 本轮新增模型调用：0
- 复用模型阶段：7
- `model_invocation` 总行数恢复前后不增加
- 重复模型调用减少率：`(7 - 0) / 7 = 100%`

恢复测试同时发现并修复了 MyBatis-Plus 通用 `updateById` 的乐观锁参数绑定异常；最终实现使用 `id + status + version` 显式 CAS，并增加并发状态变化回归测试。

## 4. 未执行门禁

### 真实 API

原始 V2 交付时未提供 Transcription、Vision、Chat 三类 API key，因此没有执行真实模型小视频冒烟。2026-07-23 已使用本地 DeepSeek Chat 凭据实际通过 Planner、Executor、Critic、Replanner 四角色结构化契约测试；这证明 Chat 角色链路可用，但不能替代仍缺 Vision/Transcription 凭据的完整真实视频冒烟。三类 Provider 现可分别通过 `VIDEO_BRIEF_AI_CHAT_PROVIDER`、`VIDEO_BRIEF_AI_VISION_PROVIDER`、`VIDEO_BRIEF_AI_TRANSCRIPTION_PROVIDER` 切换。

### 性能基准

尚未在固定供应商与固定模型版本下运行 10/30/60 分钟串/并行各 3 次，因此不报告 p50/p95。`scripts/generate-benchmark-videos.ps1` 可动态生成样本，`scripts/summarize-benchmark.ps1` 可从原始 CSV 计算 p50/p95、恢复成功率和重复调用减少率。大视频与原始结果均不提交到 Git。

### 浏览器点击闭环

本轮内置浏览器没有可用实例，因此没有执行页面级点击和截图验收。HTTP 全链路、Vue 单测、TypeScript 和生产构建均已通过，但不将其表述为浏览器 E2E 已通过。

## 5. 2026-07-17 加固补充验证

后续项目加固已使用 Playwright Chromium 完成首次注册、登录、真实短 TTL Access Token 自动刷新，以及最小视频上传、终态停止轮询、双用户越权和 Checkpoint 恢复 E2E；Maven 回归扩展到 103 tests，前端扩展到 13 tests。该结果不改写 2026-07-15 当次验证事实；最新权限、租约、Outbox、上传、迁移与部署证据统一见 `project-hardening-verification-2026-07-17.md`。
