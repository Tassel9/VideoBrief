# VideoBrief 高并发任务接入与状态查询加固计划

状态：已实施并通过最终全量门禁
日期：2026-07-24
范围：视频解析任务、Agent 分析任务的创建、投递、状态更新与状态查询控制面

## 1. 结论与改造原则

任务记录继续写 MySQL。MySQL 中的 `video_analysis_task`、`agent_run` 和 `message_outbox` 是“任务已被系统正式接收”的持久化凭证，不能用 Redis 或 RabbitMQ 临时消息替代。

本次缺陷不是“使用了 MySQL”，而是当前实现还没有形成完整的高并发保护：

1. 新建 Agent 分析没有用户级配额和全局积压背压，`force=true` 可以持续创建新任务。
2. 创建分析时会读取整份 `VideoContext` 来判断是否存在，状态页面每 2 秒执行多次 SQL，读放大会先于单条任务写入成为瓶颈。
3. Outbox 每秒单线程扫描一批记录，并逐条同步等待 RabbitMQ Confirm，积压时发布能力受限。
4. 数据源连接池、任务入口、Outbox 和状态查询没有统一容量基线，也没有高并发验收报告。

目标链路如下：

```text
客户端
  -> 幂等键计算/已存在任务复用
  -> Redis 用户级准入 + MySQL Outbox 积压快照背压
  -> MySQL 短事务：任务记录 + Outbox 事件原子提交
  -> 立即返回 202 + runId/taskId
  -> Outbox 批量领取、受控并行发布到 RabbitMQ
  -> Worker 按队列资源类型受控消费，并通过 lease + version CAS 回写状态

状态查询
  -> 单个聚合状态接口/单条 Join 查询
  -> 自适应轮询
  -> 只有压测仍不达标时才增加 Redis 状态快照
```

必须坚持以下边界：

- MySQL 是任务和最终状态的唯一事实源。
- Redis 只负责准入、短期计数或可丢失缓存，不负责证明任务已创建。
- API 只有在“任务记录 + Outbox”事务提交成功后才返回已受理。
- 不先做分库分表、读写分离或把任务创建改成“先发 MQ 后落库”。
- Worker 状态更新继续使用 `id + status + version + lease_owner` 的 fenced CAS。

## 2. 当前实现审计

| 链路 | 当前事实 | 已有保护 | 高并发缺口 |
|---|---|---|---|
| Agent 创建 | `AgentAnalysisService#createAnalysis` 查询 `request_key`，随后在事务内插入 `agent_run` 和 Outbox | `uk_agent_request` 唯一索引；重复键后回查复用 | 无用户/全局准入；`force=true` 无上限；读取全量 Context 判断是否存在 |
| 解析任务创建 | 上传注册事务内插入 `video_analysis_task` 和 Outbox | `uk_task_file` 唯一索引；MD5 去重和文件锁 | 普通上传已有并发 reservation，但分析任务入口没有同等级保护 |
| Outbox | `selectPublishable(50)` 后逐条 claim、发送并等待 Confirm | 事件唯一键、lease、版本 CAS、Publisher Confirm | 单调度线程串行等待 Confirm；多实例会重复扫描并竞争 claim；发布查询与排序索引仍需 EXPLAIN |
| Worker | RabbitMQ 手动 ACK，任务通过 lease + version 领取和回写 | `prefetch=1`、并发 2～4、失败进入 DLQ/任务重试 | Parse 与 Agent 共用全局 listener 并发配置，无法按 CPU/模型配额独立扩缩 |
| 状态查询 | 页面每 2 秒先查视频详情，再查 Agent 状态 | 终态停止轮询；失败时退避 | 一轮会产生多次所有权、文件、解析任务和 Agent Run 查询；活跃任务数增加时线性放大 |
| 视频列表 | 文件批量读取，但任务按 `file_id` 循环查询 | 文件侧已批量化 | 任务侧仍是 N+1 查询 |
| 数据源 | API 和 Worker 使用默认 Hikari 配置 | 短事务为主 | 未显式分配连接预算、等待超时和泄漏检测；没有压测基线 |

额外判断：当前任务状态只在阶段切换时写 MySQL，不是按 Token 或每一帧高频写入，因此本阶段不把进度主存储迁移到 Redis。

## 3. 一致性与降级语义

### 3.1 幂等优先于限流

请求顺序固定为：

1. 完成权限校验并计算 `requestKey`。
2. 如果非强制任务已经存在，直接返回原 `runId`，不占用新的准入额度。
3. 对尚不存在的 `requestKey` 使用短租约 singleflight 锁；获得锁后再次查询，防止同一请求的并发副本重复消耗限流额度。
4. 只有二次查询后仍需创建新任务，才按固定顺序取得用户创建锁，并执行系统压力、全局/用户令牌桶和 MySQL 非终态任务数检查。
5. 准入通过后，在同一 MySQL 事务中插入 `agent_run` 与 `message_outbox`。
6. 并发竞态最终仍由 `uk_agent_request` 兜底；重复键统一回查并返回已有任务。

### 3.2 依赖故障语义

| 故障 | 新任务 | 已有任务查询 | 已接收任务处理 |
|---|---|---|---|
| MySQL 不可用 | 返回 503，不得返回 runId/taskId | 返回 503 | Worker 等数据库恢复后继续 |
| Redis 不可用 | 非强制复用请求可返回已有任务；新任务默认返回 503，避免失去费用保护 | 继续查 MySQL | 不受影响 |
| RabbitMQ 不可用 | 在 Outbox 数量/最老事件年龄未越线前仍可受理；越线后返回 503 + `Retry-After` | 正常 | Outbox 保留并在恢复后补发 |
| Worker 饱和 | 达到配置化积压阈值后拒绝新任务，返回 503 + `Retry-After` | 正常 | 已接收任务继续排队，不丢失 |

用户级限流返回 429；系统级过载返回 503。两者都携带 `Retry-After`，但不得把 429/503 计作“任务已创建”。

## 4. 初始容量与验收口径

以下是单机 Mock 环境的初始实验室门槛，不是未经验证的生产 SLA。M0 会记录机器、容器资源和数据规模；如果环境差异明显，以同一压测脚本重新校准。

| 场景 | 初始负载 | 验收门槛 |
|---|---|---|
| 同幂等键并发 | 200 个请求同时创建同一非强制分析 | 仅 1 条 `agent_run`、1 条对应创建事件；所有成功响应返回同一 `runId`；无 5xx |
| 新任务控制面 | 100 并发客户端、50 RPS、持续 10 分钟；使用多用户和预置 Context | 已准入请求 p95 ≤ 300 ms；非预期错误率 < 1%；无死锁、无连接获取超时 |
| 聚合状态查询 | 500 个活跃任务按 2 秒周期查询，即约 250 RPS，持续 10 分钟 | p95 ≤ 200 ms；非预期错误率 < 1%；单次状态请求至多 1 条业务查询 |
| Outbox 健康发布 | RabbitMQ 正常，持续写入 50 event/s | 最老可发布事件年龄 p95 ≤ 3 秒；无重复业务执行；无事件丢失 |
| 过载保护 | 人为暂停消费者或 RabbitMQ | 达到阈值后新任务稳定返回 503；恢复后已接收事件全部投递，拒绝请求不产生任务记录 |

共同门槛：

- Hikari 活跃连接峰值不超过已分配池容量的 80%，连接获取超时为 0。
- MySQL deadlock、lock wait timeout 为 0。
- 所有已返回 202 的请求都能在 MySQL 找到任务与对应 Outbox 事件。
- 压测完成后 `agent_run`、`video_analysis_task`、Outbox 和 RabbitMQ 的数量能够对账。

生产准入阈值不写死为固定数字，使用以下方式从实测吞吐推导：

```text
全局允许积压量 = 稳定完成吞吐/分钟 × 可接受排队分钟数
单用户非终态上限 = 业务允许的同时处理视频数
API/Worker 连接池 = (MySQL max_connections - 运维预留) 按实例和负载比例分配
```

## 5. 分阶段实施

### M0：建立基线和可观测性

- [x] 新增 Docker k6 控制面压测脚本，覆盖创建、状态轮询、强制准入和 Outbox 负载。
- [x] 记录创建结果、状态延迟和准入原因；指标标签不含 `userId`、`runId`、`requestKey`。
- [x] 暴露 Outbox 数量/年龄、RabbitMQ ready/unacked 和 Hikari 指标，并由 Worker 输出发布/失败/Confirm 延迟结构化日志。
- [x] 保存主机、Prometheus、RabbitMQ、MySQL、执行计划和 k6 原始证据到仓库外独立证据目录。

交付物：

- `scripts/k6/*.js`
- `doc/verification/high-concurrency-verification-2026-07-24.md`
- 创建、查询、Outbox 和准入相关 Micrometer 指标

### M1：先消除 SQL 读放大

- [x] 使用解析任务 `status + contextVersion` 判断 Context 是否可用，不再读取整份 Segment。
- [x] 聚合状态查询以一次 Join 完成所有权、解析状态和 Agent Run 查询。
- [x] 前端仅在初始化加载一次视频详情，后续只轮询聚合状态，并保留自适应退避和终态停止。
- [x] 视频列表改为三表分页 Join，删除任务侧 N+1。
- [x] 对状态、列表、非终态计数、Outbox 领取/清理和补偿扫描执行并留存 `EXPLAIN ANALYZE`。
- [x] API/Worker Hikari 显式配置 `10/2/1s/500ms/10m/30m` 边界。

建议的下一条 Flyway 为 `V6__task_ingress_concurrency.sql`，避免覆盖当前已有的 V5。候选索引包括：

- `agent_run(status, gmt_modified, id)`，服务补偿扫描。
- `agent_run(request_user_id, status, id)`，仅在非终态数量仍需回源数据库时使用。
- Outbox 针对 PENDING 与过期 SENDING 拆分查询后的覆盖索引。
- 不重复创建已有的 `uk_agent_request`、`uk_task_file` 和 `uk_outbox_event`。

M1 完成门槛：创建分析不再读取 Context 大字段；一轮状态查询从多条 SQL 收敛为 1 条业务 SQL；视频列表不再随分页条数增加任务查询次数。

### M2：增加任务准入和全局背压

- [x] `AnalysisAdmissionService` 只保护新任务，不阻断状态查询和已有任务复用。
- [x] `RedisTokenBucket` 支持命名空间，供 AI Provider 与 API 准入分别使用。
- [x] requestKey 使用 Redisson singleflight；等待者两秒内回查，数据库唯一索引最终兜底。
- [x] `force=true` 同样受用户速率、突发容量和非终态上限保护。
- [x] 非终态数直接读取 MySQL，并在用户创建锁内完成“计数 + 创建”；不引入 Redis Active Set。
- [x] 定时采样 Outbox 数量/年龄与 RabbitMQ ready/unacked，并拒绝过期快照。
- [x] 409/429/503 使用稳定 reason 和整数秒 `Retry-After`；依赖故障默认 fail-closed。
- [x] 准入支持 `disabled/shadow/enforced`，默认 `shadow`。

建议配置前缀：

```yaml
videobrief:
  admission:
    mode: shadow
    fail-closed: true
    user-capacity: 3
    user-refill-per-minute: 1
    max-non-terminal-per-user: 3
    max-pending-outbox: ${按M0结果填写}
    max-oldest-outbox-seconds: ${按M0结果填写}
    snapshot-interval-ms: 2000
```

这里的 `3/1/3` 只是首轮演示环境的保守默认值；全局阈值必须在 M0 后填写，不能凭空承诺。

### M3：扩展 Outbox 发布能力

- [x] 使用 MySQL 8 `FOR UPDATE SKIP LOCKED` 在 `READ COMMITTED` 短事务中批量领取，过期 SENDING 每批最多 5 条。
- [x] RabbitMQ 发送与 Confirm 均在领取事务提交后执行。
- [x] 四线程有界 Publisher 并行发送，同一 aggregate 按 `(aggregate_version,id)` 严格全序。
- [x] 进程级 owner 与批次级 token 共同 fencing。
- [x] 批量 20、线程 4、轮询 250ms、lease 90s、Confirm 10s 配置化，并在启动时校验最坏发送时间。
- [x] PENDING 与过期 SENDING 分开领取，查询计划由 V6 索引支撑。
- [x] 终态 Outbox 每批删除 1000 条，单轮最多 50 批。

M3 完成门槛：两个 Publisher 实例同时运行时不会重复领取同一事件；RabbitMQ Confirm 变慢时不会占用数据库事务；健康场景达到 Outbox 验收吞吐。

### M4：按资源类型隔离 Worker 并发

- [x] Parse/Agent 使用独立 Listener Factory：`2/2/1` 与 `2/4/1`。
- [x] Parse 并发与 CPU/磁盘边界一致，Agent 并发不超过既有 Agent Executor 边界。
- [x] 保留手动 ACK、DLQ、lease 接管、Checkpoint 和 fenced CAS 语义。

### M5：条件性状态缓存

状态接口实测 p95 远低于 200ms，因此本轮明确不实施状态缓存：

- 未实施 Worker Redis 状态快照。
- 未实施 API Redis 状态读取或终态缓存。
- 保持 MySQL 为唯一状态事实源。
- 状态接口压测已达标，不增加状态缓存或 SSE 复杂度。

### M6：故障注入、回归与发布

- [x] Testcontainers 验证 200 并发同键创建只产生一条 Run 和一条创建事件。
- [x] 两个 Publisher 并发领取无重复、aggregate 不乱序，并覆盖发送后标记前崩溃重投。
- [x] 覆盖 Redis/RabbitMQ 中断、恢复补发、背压拒绝和 MySQL 迁移/并发行为。
- [x] 执行并保存 Prometheus/Hikari/MySQL/RabbitMQ 与 k6 原始证据。
- [x] 执行 Maven 全量测试、前端测试/typecheck/build、Compose Mock 全链路和现有恢复用例。
- [x] 同步 README、架构文档、技术栈、进度、CHANGELOG 和独立验证报告。

## 6. 预计代码改动面

| 模块 | 计划改动 |
|---|---|
| `video-brief-service` | 准入服务与配置、聚合状态查询、批量任务查询、Context 存在性优化、Outbox 批量领取 Mapper |
| `video-brief-api` | 聚合状态接口、429/503 与 `Retry-After`、Hikari/准入配置、V6 索引迁移 |
| `video-brief-worker` | Outbox 有界并行发布、独立 Listener 工厂、压力快照/指标、状态快照的条件性写入 |
| `video-brief-web` | 单状态接口、自适应轮询、429/503 的可重试提示 |
| `scripts/load` | 创建、状态、幂等、过载四类控制面压测 |
| `doc/verification` | 基线、阶段对比、故障注入和最终验收证据 |

## 7. 测试矩阵

| 编号 | 场景 | 核心断言 |
|---|---|---|
| HC-01 | 同一用户同一请求键并发创建 | 1 个 Run、1 个创建 Outbox、同一 runId |
| HC-02 | 不同用户/请求键并发创建 | 所有已受理请求均有任务和 Outbox；无连接超时 |
| HC-03 | `force=true` 突发 | 受用户速率和非终态上限保护 |
| HC-04 | Redis 故障 | 已有任务可查询/复用；新任务按配置返回 503 |
| HC-05 | RabbitMQ 故障 | 阈值前 Outbox 持久化；阈值后拒绝；恢复后补发 |
| HC-06 | 两个 Publisher 抢占同批事件 | 单事件单 lease；不同 aggregate 可并行 |
| HC-07 | Publisher 发送后、标记前崩溃 | 允许消息至少一次投递；Worker 幂等/CAS 阻止重复执行 |
| HC-08 | 状态轮询 250 RPS | 单请求 1 条业务 SQL，达到延迟和连接池门槛 |
| HC-09 | 视频列表分页 | 查询数量不随 page size 线性增长 |
| HC-10 | 终态和重试竞态 | 原有 lease、version、Checkpoint 恢复语义不回退 |

## 8. 发布与回滚

1. 先发布 M1 查询优化和指标，不启用拒绝逻辑。
2. 准入以 `shadow` 模式运行一轮压测和 Mock 全链路，确认阈值不会误伤正常任务。
3. 切换到 `enforced`；先启用用户限流，再启用全局背压。
4. Outbox 发布并发从 1 -> 2 -> 4 逐级提升，每级观察最老事件年龄、Confirm 延迟和重复消费。
5. 回滚优先使用功能开关：准入退回 `shadow/disabled`、Outbox 并发退回 1、前端退回旧接口；已添加的兼容索引和 Outbox 数据不做破坏性回退。
6. 任一阶段出现已受理任务丢失、同一任务并发执行、aggregate 乱序或数据库锁等待持续上升，立即停止该阶段发布。

## 9. 实施顺序与完成定义

实施顺序固定为：`M0 -> M1 -> M2 -> M3 -> M4 -> M6`，M5 仅在 M1 压测不达标时插入。

本缺陷只有同时满足以下条件才算关闭：

- MySQL 仍能原子证明“任务 + 待投递事件”已接收。
- 重复请求、用户突发和系统积压都有明确且经过测试的处理结果。
- 状态轮询和视频列表不再产生已知读放大。
- Outbox 可以安全横向扩展，且 RabbitMQ 故障时不会无限接收新任务。
- 通过第 4 节容量门槛和第 7 节故障矩阵，并生成可复查的验证报告。
