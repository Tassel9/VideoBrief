# VideoBrief 高并发加固验证报告

日期：2026-07-24
环境：Windows + Docker Desktop Linux Engine，MySQL 8.0.43、Redis 7.4.7、RabbitMQ 3.13.7，Java 17，Docker `grafana/k6:0.54.0`

## 1. 交付边界

MySQL 继续作为任务与最终状态的唯一事实源；Redis 只承担准入、singleflight 和短租约；RabbitMQ 只承担异步调度。`agent_run` 与 `message_outbox` 在同一短事务中提交。Redis/准入依赖不可用时按 `fail-closed` 拒绝新任务，已有任务查询与 requestKey 复用不受影响。

本轮没有引入状态缓存、SSE、分库分表或读写分离。状态接口在 MySQL Join 查询下已经达到门槛，因此没有启动条件性状态缓存阶段。

## 2. 自动化与故障验证

- `mvn clean test`：52 个 suite、142 个测试，0 failure、0 error。唯一 1 个 skip 是默认关闭的 `DeepSeekAgentProviderLiveTest`；该测试已在第一个提交门禁中显式启用并真实覆盖 Planner、Executor、Critic、Replanner 四角色。
- 指定 Testcontainers：迁移 6、并发创建 5、上传 reservation 2、上传 orphan 2、Redis 中断 1、RabbitMQ/MySQL/Redis 恢复 6，全部执行且 `skipped=0`。
- 并发创建：200 个相同请求只生成 1 个 Run 和 1 条创建 Outbox；两用户同文件 `GLOBAL_DEFAULT` 只生成 1 个共享 Run。
- 幂等：`force=true` 相同 `Idempotency-Key` 复用，不同 Key 隔离；409/429/503 均验证不写入 Run/Outbox。
- 准入：覆盖用户速率、非终态上限、系统积压、压力快照过期、RabbitMQ 管理探针不可用与真实 Redis 容器中断；shadow 只旁路容量决策，不旁路默认 fail-closed。
- Outbox：两个 Publisher 使用 `READ COMMITTED + FOR UPDATE SKIP LOCKED` 无重复领取，同 aggregate 按 `(aggregate_version,id)` 有序；RabbitMQ 离线、NACK、mandatory return、发送后标记前崩溃重投均已覆盖。
- 上传：普通上传与分片完成共享同一 Redis 容量/磁盘租约；分片在合并前获取租约，拒绝时会话不进入 MERGING。
- 查询：正常 Agent 状态只执行一次联表 Mapper；视频列表为三表分页 Join，不再逐条查询任务。
- Worker：Parse `2/2/1`、Agent `2/4/1` 独立 Listener Factory，均为手动 ACK。
- 前端：5 个 Vitest 文件、13 个测试、typecheck、生产构建通过。
- Compose：local/test/perf 正向、prod 强 Secret 正向、prod 缺失 Secret 负向均通过。
- Mock 链路：注册/登录冒烟通过；Playwright 2/2 通过，覆盖真实短 TTL refresh、上传解析、Agent 失败终态、跨用户 403、Checkpoint 恢复和成功终态。

## 3. k6 性能结果

| 场景 | 实际负载 | 结果 | 门槛 |
|---|---:|---:|---:|
| shadow 创建 | 30,000 请求，50.00 RPS，10 分钟 | 30,000 个 202；accepted p95 `6.16ms`；非预期错误 `0%` | p95 ≤ 300ms；错误率 < 1% |
| enforced 突发 | 100 VU，各 1 次 | 2 个 202、98 个受控拒绝；accepted p95 `214.55ms`；拒绝均含整数 `Retry-After` 与稳定 reason | p95 ≤ 300ms；拒绝可对账 |
| 状态接口 | 150,001 请求，250.02 RPS，10 分钟 | p95 `4.35ms`；非预期错误 `0%` | p95 ≤ 200ms；错误率 < 1% |
| Outbox | 30,000 请求，50.00 event/s，10 分钟 | 30,000/30,000 创建成功；HTTP p95 `66.32ms`；发布延迟 p95 `1s` | 错误率 < 1%；发布 p95 ≤ 3s |

对账结果：

- shadow 的 30,000 个重复请求全部复用同一已有 Run，不新增任务或消耗准入配额。
- enforced 前后由 2 Run/4 Outbox 增加到 4 Run/6 Outbox，恰好对应 2 个 202；98 个拒绝未产生任务。
- 最终 Outbox 基线为 2,545 Run/0 Outbox；压测后为 32,545 Run，新增量恰好 30,000；`AGENT_CREATED=30,000`。
- 观察窗口内补偿扫描另生成 480 条 `AGENT_COMPENSATION`。这是队列积压超过补偿阈值后的至少一次重投；消费者仍由任务 lease/version CAS 阻止重复执行，不计作新建请求事件。
- 最终未发布 Outbox 为 0；Publisher Executor rejection 为 0，Outbox publish failure 为 0。
- Hikari `max=10`、`min=2`、`pending=0`、`timeout_total=0`。MySQL `ER_LOCK_WAIT_TIMEOUT=0`、`ER_LOCK_DEADLOCK=0`、最大连接错误为 0。
- RabbitMQ 指标分别暴露 ready/unacked；Outbox 压测末尾 Agent 队列积压会触发 shadow 观测，但不影响 Outbox 发布门槛。该负载不是“Agent 业务完成 50/s”的吞吐声明。

## 4. SQL 与原始证据

真实 3 万级数据上已保存状态 Join、视频列表 Join、用户非终态计数、Outbox 待发布/最老事件、过期 SENDING、PENDING、批次回读、补偿扫描与终态清理的 `EXPLAIN ANALYZE`。批次回读实际命中 `idx_outbox_claim_batch`，终态清理命中 `idx_outbox_terminal_retention`。

原始证据保存在仓库外：`E:\JavaProject\VideoBrief-evidence\2026-07-24-high-concurrency`。目录包含 k6 JSON/console、Prometheus、Hikari、RabbitMQ、MySQL 对账、锁错误、SQL 执行计划和主机/Docker 资源快照。账号 token 文件仅存在于该隔离证据目录，不进入 Git。

两次未计入通过的诊断运行也被保留：调度器未启用导致的 enforced 503，以及单用户 Outbox 压测触发用户创建锁。它们分别促成 `@EnableScheduling` 修复和多用户压测夹具，不用于最终性能结论。

## 5. 结论与剩余边界

本计划规定的后端、前端、Compose、Mock E2E、DeepSeek 四角色、故障注入、SQL 计划和四类 k6 门禁均已执行并通过。项目级“三套真实 Vision/Transcription/Chat 供应商联合视频冒烟”不属于本次控制面加固门禁，当前仍只确认 DeepSeek Chat 四角色；本报告不把 Mock Vision/Transcription 写成真实供应商验证。
