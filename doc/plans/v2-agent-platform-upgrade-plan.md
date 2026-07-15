# VideoBrief V2 多模态 Agent 平台实施计划

> 对应需求：`doc/requirements/v2-agent-platform-upgrade-requirements.md`

## 1. 基线修正

- 将 Spring Boot 3.2.6 升至 3.5.16，引入 Spring AI BOM 1.1.8，保留 Java 17。
- Worker 提供 `mock` 与 `openai-compatible` 两种 Provider Profile；默认 mock，避免无密钥启动失败。
- 将现有 `AnalysisTaskService.executeAnalysis()` 的长事务拆为短状态事务和事务外执行。
- 将已声明但未使用的 `analysisExecutor` 拆为有界 media/ai/agent 执行器并实际注入工作流。
- 修复上传事务提交后只记录日志但未真实投递 RabbitMQ 的缺口。

## 2. 里程碑

### M0 — 依赖、配置与数据库

1. 升级父 POM，增加 Spring AI、Spring Retry 和测试依赖。
2. 新增 V2 增量 DDL，并同步 H2 测试 Schema。
3. 增加实体、Mapper、DTO/VO、枚举和配置属性。
4. 验收：`mvn clean test` 通过，API/Worker 均可在 mock profile 启动。

### M1 — 上传可靠性

1. init 查询秒传与可恢复会话，恢复 Redis 快照和本地分片清单。
2. chunk 使用 `.part`、MD5 校验和原子移动，实现分片幂等。
3. complete 增加状态 CAS、完整 MD5 校验和重复合并保护。
4. 验收：重传、断点、并发 complete、错误 chunkMd5、秒传均有测试。

### M2 — 多模态 VideoContext

1. FFprobe 获取媒体元数据；FFmpeg 提取音频、音频切片和关键帧。
2. 实现 ASR/OCR Provider、Mock 夹具和 OpenAI-compatible Spring AI 适配。
3. 使用 `CompletableFuture` 在 aiExecutor 上并行 ASR/OCR，并逐片 Checkpoint。
4. 融合为 30 秒 VideoContext，持久化证据和 DEGRADED 原因。
5. 验收：并行与串行产物等价、全局时间戳正确、缺失模态语义正确。

### M3 — Agent、Checkpoint 与恢复

1. 实现 Planner、Executor、Critic、Replanner 的结构化输入输出。
2. 实现计划白名单、DAG 校验、证据校验、最多两轮局部重规划。
3. 实现 Checkpoint Hash、模型调用幂等、任务租约和超时接管。
4. 发布 `VideoBriefArtifactV1`，同步旧 summary 表用于兼容查询。
5. 验收：重复消息、进程重启、Executor/Critic 注入失败后不重做成功步骤。

### M4 — 令牌桶与退避

1. Redis Lua 实现浮点补充速率令牌桶，返回 retryAfterMs。
2. 所有 Provider 经统一 AiCallExecutor 调用，记录 invocation 审计。
3. 实现 429/408/5xx/超时分类、Retry-After 和 Full Jitter。
4. 验收：并发令牌不超发、固定随机种子退避可测试、Redis 故障 fail-closed。

### M5 — API 与 Vue

1. 增加 analyses、artifact、context、retry API，统一权限校验。
2. 新增 Vue 3 + TypeScript + Vite 工程：登录、上传续传、视频详情三类页面。
3. 视频详情每 2 秒轮询，展示 ASR/OCR 时间轴、Agent 阶段和结构化产物。
4. 验收：旧接口无破坏，新接口越权返回 403，前端可完成演示闭环。

### M6 — 灰度、指标与收尾

1. `videobrief.analysis.engine=legacy|agent` 控制新任务入口；数据库变更只做增量。
2. 运行确定性故障矩阵和真实供应商性能数据集，生成基准报告。
3. 同步 README、架构、进度和 CHANGELOG；X/Y 只取真实报告。
4. 完成全量 Maven 测试、前端构建、Docker Compose 配置校验。

## 3. 数据流与恢复顺序

```text
上传/秒传
  -> ParseTask(V2 JSON MQ)
  -> claim lease
  -> MEDIA_PROBE checkpoint
  -> [ASR_SEGMENT:* || OCR_BATCH:*] checkpoints
  -> CONTEXT_FUSE checkpoint
  -> AgentRun
  -> PLAN
  -> EXECUTE_STEP:* (DAG parallel)
  -> CRITIQUE
  -> REPLAN(最多2轮，仅失败步骤)
  -> PUBLISH VideoBriefArtifactV1
  -> ACK
```

Worker 重启后重新 claim 已过期租约，按 inputHash 读取最近成功 Checkpoint。业务失败在数据库落状态并投递 TTL 重试队列后 ACK；未知消费者异常 NACK 到 DLQ。

## 4. 测试与交付门槛

- 单元测试：计划校验、上下文融合、证据校验、Hash、退避、令牌桶结果解释。
- 数据库测试：唯一索引、CAS、租约接管、Checkpoint 命中与失效。
- 消息测试：V1/V2 消息兼容、重复投递、重试和 DLQ。
- API 测试：创建/查询/重试分析、上下文范围、产物、全链路权限。
- 前端：`npm run build` 通过，无 TypeScript 错误。
- 后端：`mvn clean test` 通过；不得以关闭测试、删除旧测试或静默降级换取通过。
- 指标：报告串行/并行 p50/p95、80 次故障注入恢复结果和模型调用复用统计，不预设或伪造 X/Y。

