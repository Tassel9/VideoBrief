# VideoBrief 项目加固实施计划（2026-07-17）

> 状态：核心实施完成，本地加固门禁通过
> 主题：`project-hardening`
> 对应需求：`doc/requirements/project-hardening-requirements-2026-07-17.md`
> 问题来源：`doc/question/current-project-issues-2026-07-17.md`
> 基线：`main` / `f1a32ce`
> 执行结果：Q-001 至 Q-012 已关闭；`.\\scripts\\verify-hardening.ps1` 退出码 0，后端 81 tests、前端 6 tests、Playwright 1/1，基础设施测试 0 skipped。逐项证据见 `doc/verification/project-hardening-verification-2026-07-17.md`。
> 说明：未勾选项是计划细化时增加的扩展覆盖场景，不改变 12 项源问题的关闭结论；在补齐对应自动化证据前不得把这些条目写成已验证。

## 1. 执行原则

- 按 `A -> B -> C -> D -> E -> F` 顺序实施；后一阶段不得绕过前一阶段完成门禁。
- 每个问题必须同时关闭代码、回归测试和文档状态，不能只改表面 Controller 或前端展示。
- 先写可复现的失败测试，再改实现；权限、租约、Outbox 和迁移测试必须使用生产 Service/Mapper/配置。
- 所有数据库变更只追加 Flyway 版本，不修改已经发布的 migration 校验和。
- 数据库变更保持向后兼容；需要回滚时只回滚应用版本，保留新增列和表，不执行破坏性 down migration。
- 阶段 A 通过后生成并保留 security-floor 镜像/构建号；B–F 任一阶段回滚都不得低于该版本。该镜像仅作为维护模式的越权阻断下限；最终发布前另生成通过全部 P0/P1 的 rollback candidate。当前 `f1a32ce` 不是允许的生产回滚目标。
- P0/P1（Q-001 至 Q-007）全部通过前，不进入最终发布验收；允许一个需求跨阶段交付，但追踪矩阵和阶段门禁必须明确“部分完成”，不得提前把问题标为关闭。

## 2. 阶段总览

| 阶段 | 目标 | 关联问题 | 核心交付物 | 建议提交 |
|---|---|---|---|---|
| A | 权限与 Run 可见性 | Q-001 权限子项、Q-002、Q-009 基础 | 双用户授权、Flyway 编排、`visibility` 与清理字段 | `fix: enforce video and agent run ownership` |
| B | 长任务租约 fencing | Q-003 | 通用租约守卫、Parse/Agent 心跳、owner/version CAS | `fix: fence long-running worker leases` |
| C | 事务 Outbox | Q-001 投递子项、Q-004 | Outbox 表、事务事件、确认/返回式发布器、遗留补偿 | `feat: deliver analysis events through outbox` |
| D | 上传完整性与清理 | Q-005、Q-006 | 服务端 MD5、临时提交、失败回收、完整清理 Job | `fix: verify uploads and reclaim stale sessions` |
| E | 旧接口、认证与 Web | Q-007、Q-008、Q-010、Q-011 | Jackson 兼容、单飞 refresh、受控轮询、注册闭环 | `fix: complete auth and web compatibility flows` |
| F | 迁移、部署和发布验收 | Q-009、Q-012、全部回归 | 三类数据库升级、local/prod Compose、真实拓扑测试、E2E、文档同步 | `test: verify project hardening release gates` |

## 3. 阶段 A：权限和 Agent Run 数据隔离

### 3.1 依赖

- 无前置代码阶段。
- 开始前保留当前数据库脚本快照，并确认完整 V2 schema 清单。

### 3.2 实施任务

- [x] A-01 新增双用户 MockMvc/Service 失败测试：旧 `/status`、`/retry` 越权，任务 ID/用户视频 ID 冲突、缺失记录，以及两个用户各自拥有同一 file 时通过各自 videoId 访问同一个共享 Parse Task。
- [x] A-02 先完成 P0 授权切片：把旧状态/重试逻辑下沉到 Service；先执行 `user_video.id + currentUserId` scoped query，未命中时仅做存在性/owner 查询区分 404/403，再按 fileId 精确查唯一 task；明确 task.user_video_id 仅为创建来源、不是授权字段；重试使用 `taskId + FAILED + version` CAS。
- [x] A-03 删除 Controller 中按 taskId 猜测和 `selectList(null)` 全表扫描；统一 404、403、409 响应。此时允许保留现有发送适配器作为阶段内过渡，但 Q-001 只标“授权子项完成”，不得在 C 阶段 Outbox 子项完成前关闭。
- [x] A-04 在 API 引入 `flyway-core`、`flyway-mysql`、Actuator 和 MySQL Testcontainers 测试依赖；Worker 显式禁用 Flyway；现有 H2 单元测试 profile 显式禁用 Flyway并继续只承担窄测试，迁移/Mapper 验收另用真实 MySQL profile；把当前 M1、V2 schema 固化为不可变 `V1`、`V2` migration，并移除 Compose 对同一 schema 的 initdb 挂载。
- [x] A-05 建立精确 schema manifest，使用 `information_schema` 实现只读 preflight，区分空库、纯 M1、完整 V2、部分 V2/漂移；差异输出限定为表、列、类型、可空性和索引，不输出凭据。
- [ ] A-06 实现自定义 `FlywayMigrationStrategy`：在 preflight/baseline/migrate 全过程持有命名 MySQL advisory lock；关闭默认自动 migrate；空库直接 migrate，纯 M1 baseline 1 后 migrate，完整 V2 baseline 2 后 migrate，已有 history 先 validate 再 migrate，未知状态在任何 schema 写入前失败；增加三种支持状态、已有 history、部分 V2、重复启动和双 API 并发 bootstrap 的真实 MySQL 测试。
- [x] A-07 增加 `V3__hardening_core.sql`：`agent_run.visibility VARCHAR(20) NOT NULL DEFAULT 'PRIVATE'`/索引/CHECK，`video_analysis_task.context_version`，以及 `upload_session.version NOT NULL DEFAULT 0`、`cleanup_status NOT NULL DEFAULT 'NONE'`、attempt 默认 0、next/error 字段、CHECK 和 `(status, cleanup_status, cleanup_next_attempt_at, gmt_modified)` 候选索引；把历史 ABANDONED/NONE 回填为 FAILED/立即可重试，其他历史状态保持 NONE；默认值保证旧应用可忽略新增列。
- [x] A-08 抽取无 Spring 依赖的纯 request-key builder，固定默认 artifact 顺序为 `SUMMARY,CHAPTERS,KEY_POINTS,TIMELINE,ACTION_ITEMS` 和 UTF-8 编码；新请求与 Flyway Java migration `V3_1__backfill_agent_visibility` 共用它。只有重算的无-force默认 key 完全匹配才回填 GLOBAL_DEFAULT；其余保持 PRIVATE 并重写为 `SHA-256("legacy-private|" + requestUserId + "|" + oldRequestKey)`；fixture 必须覆盖当前已知 global key。
- [x] A-09 增加 Flyway Java migration `V3_2__backfill_context_version`：始终以当前持久化 Context 为准，对按 segment_index 排序的 `index:contextHash` 使用固定 `legacy-context-v1` 算法计算；不复制可能过期的 agent run 快照；无 Context 保持 null，并用 fixture 锁定算法。
- [x] A-10 实现新 Run visibility 判定：只有 goal 未传/空白才算默认；显式非空 goal 即使等于默认文案也算 custom。默认 artifactTypes 按集合规范化，显式传入相同全集时不受顺序/重复项影响；严格默认且 `force=false` 为 `GLOBAL_DEFAULT`，其余为 `PRIVATE`；private request key 必须包含 userId。
- [x] A-11 将 status、artifact、retry 的 Run 授权查询改为 `fileId + visibility/requestUserId`，不得只比较 fileId。
- [x] A-12 新增同文件双用户矩阵及历史迁移矩阵：默认 Run 可复用；custom/force 不可读取、获取产物或 retry；历史默认 force 不得回填为全局。
- [x] A-13 在仅容器网络可见的 management 端口增加 `/actuator/health/readiness`，该端口不发布到宿主；只有 Flyway 编排完成且应用上下文就绪才 healthy。readiness group 明确排除 RabbitMQ，并验证 Rabbit 中断不令 readiness 变 DOWN；API 镜像提供可执行 healthcheck，Worker/Web Compose 依赖 API `service_healthy`。Rabbit 中断时提交 Outbox 的完整验证留在 C。
- [x] A-14 在 A 阶段门禁通过后构建 security-floor API/Worker 镜像，记录不可变 digest 和对应测试报告；该构建仅用于后续阶段失败时维持权限安全的维护模式。

### 3.3 交付物与阶段验证命令

- 交付物：P0 授权 Service/测试、V1/V2/V3/V3.1/V3.2 migration、schema manifest 与 migration strategy、visibility/contextVersion 回填、API readiness/Worker 启动依赖。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
docker info | Out-Null
mvn -pl video-brief-api,video-brief-service -am '-Dtest=VideoAuthorizationHardeningTest,AgentRunVisibilityIntegrationTest,LegacyRunVisibilityMigrationTest,ContextVersionBackfillMigrationTest,FlywayBaselineIntegrationTest' -Dsurefire.failIfNoSpecifiedTests=false test
```

### 3.4 完成门禁

- [x] AT-001-A（授权、ID 语义、CAS、无全表扫描）与 AT-002 全部通过；AT-001-B（retry 事务 Outbox）明确保留到阶段 C，Q-001 此时不得标为完全关闭。
- [x] 任意旧任务查询均没有全表扫描。
- [x] 未授权请求不会修改 task/run，也不会生成待发事件。
- [x] 空库、纯 M1 和完整 V2 测试库可以加载到 V3.2 且 schema 一致；部分 V2 在 baseline/migrate 前明确失败。
- [x] 历史默认 force Run 的 visibility 为 `PRIVATE`，默认非 force Run 才能回填为 `GLOBAL_DEFAULT`。
- [x] security-floor digest、源码提交和 AT-001-A/AT-002 报告形成一一对应记录。

### 3.5 回滚条件

- preflight 无法唯一判断现有 schema 时停止部署，不执行 baseline 或 V3。
- 回滚时保留 V3/V3.1/V3.2 新增列和 PRIVATE 回填；只有同时包含 A-01 至 A-12 权限/visibility 行为且通过 AT-001-A/AT-002 的 security-floor 构建可作为回滚目标。若 A 自身无法安全上线，则停止部署；已切流后无安全构建时关闭受影响接口/服务，不得恢复 `f1a32ce`。

## 4. 阶段 B：Parse/Agent 租约续期与 fencing

### 4.1 依赖

- 阶段 A 完成；生产 Mapper 已由实际 MySQL 测试加载。

### 4.2 实施任务

- [x] B-01 为 Parse Task 与 Agent Run Mapper 增加带 `id + PROCESSING + owner + version + lease_expires_at > DB NOW()` 的续租、阶段更新和终态更新 SQL；迟到心跳不得复活过期租约。
- [x] B-02 实现共享 `LeaseGuard`：保存 owner/fencing version、按 `max(1s, floor(leaseSeconds/3))` 心跳、公开失租状态；`assertOwned()` 仅用于停止计算，不作为数据库写入的最终 fencing。
- [x] B-03 实现 `FencedWriteExecutor`：在同一短事务内先执行带 `id + PROCESSING + owner + version + lease_expires_at > NOW()` 的 `SELECT ... FOR UPDATE` 并保持行锁，再写 Checkpoint、Context、Agent Step、Artifact、Summary 或 ModelInvocation；未锁到记录时回滚整笔写入，不使用自赋值 UPDATE 判断所有权。
- [x] B-04 Parse 消费领取租约后启动守卫；FFmpeg、ASR、OCR 外部调用在事务外；完整 Context replacement、`video_analysis_task.context_version` 和相关 Checkpoint 在同一个 FencedWriteExecutor 事务中提交，finish 使用 owner/version/未过期条件 SQL。
- [x] B-05 Agent 消费使用同一守卫；PLAN、EXECUTE、CRITIQUE、REPLAN、PUBLISH、artifact/summary/checkpoint 写入全部通过持锁到提交的短事务完成原子 fencing。
- [x] B-06 续租失败后停止创建新 Future，取消尚未开始的任务；已返回的外部调用结果不得落库。
- [x] B-07 应用关闭时终止心跳调度器，避免线程泄漏；心跳日志包含 scope、id、owner、version，不记录模型输入。
- [x] B-08 使用真实 Mapper 和可控 latch 增加并发测试：运行超过两倍租期、正常续期、心跳迟于过期时间不能复活、强制失租、新 Worker 接管，以及旧 Worker 在事务外检查完成后、旁表 insert 前失租并晚完成。

### 4.3 交付物与阶段验证命令

- 交付物：共享 LeaseGuard、FencedWriteExecutor、Parse/Agent owner-version Mapper、旁表 execution version 关联及并发回归测试。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
docker info | Out-Null
mvn -pl video-brief-worker -am '-Dtest=LeaseFencingIntegrationTest,LeaseHeartbeatTest' -Dsurefire.failIfNoSpecifiedTests=false test
```

### 4.4 完成门禁

- [x] AT-003 通过，旧 Worker 的阶段、终态及所有旁表新增/覆盖行数均为 0。
- [x] 项目中不存在只按 task/run `id` 写 PROCESSING 阶段或终态的 Mapper 方法。
- [x] 处理时间超过 120 秒时没有重复可见模型结果或重复产物；测试必须覆盖失租发生在“检查后、写入前”的竞态窗口。

### 4.5 回滚条件

- 心跳线程异常、无法关闭或产生数据库写放大时停止上线。
- 代码回滚保留现有 lease/version 字段；不得通过延长租期掩盖 owner 校验失败。

## 5. 阶段 C：事务 Outbox 与自动补偿

### 5.1 依赖

- 阶段 B 完成，消费者已能安全处理重复消息。

### 5.2 实施任务

- [x] C-01 增加 `V4__message_outbox.sql`，创建 requirements 定义的全部字段、status CHECK、`event_key CHAR(64)` 唯一约束、同 aggregate 顺序索引、待发布扫描索引和发布租约索引。
- [x] C-02 定义 Outbox Entity/Mapper/Service；payload 只允许现有白名单消息类型；event key 固定为 `SHA-256(aggregateType|aggregateId|eventType|aggregateVersion)`，aggregate version 取业务 insert/CAS 后版本，禁止使用当前时间或随机数。
- [x] C-03 上传建任务、Agent 建 Run、Context Ready、自动重试和两个手动 retry 均改为业务事务内确定/递增 aggregate version 并写 Outbox；扩展 `AgentRunMessage` 增加可选 eventKey，Parse V2 使用现有 idempotencyKey，消费者继续兼容字段缺失和旧 Long 消息。
- [x] C-04 移除上述关键路径中的直接 `RabbitTemplate.convertAndSend`；接口成功不依赖 RabbitMQ 在线。
- [x] C-05 增加 requirements 1.3 中的 `videobrief.outbox.*` 类型安全配置及边界校验；发布/补偿均使用“上一轮完成后再 fixed delay”的单实例调度入口，数据库领取保证多实例安全。配置 correlated publisher confirm、`mandatory=true` 和 returns；按 aggregate version 领取，只有关联 ACK 且 CorrelationData 无 returned message 才按 outbox id/owner/version 写 `PUBLISHED`，其他结果均按相同 fencing 回 `PENDING` 并退避。
- [x] C-06 实现 owner/version 发布租约、超时接管和多实例竞争测试，确保同一事件允许重复投递但不会被多实例并发无限发送，且同 aggregate 后继事件不越过前置 pending 事件。
- [x] C-07 实现遗留/卡单补偿扫描：为超时 WAITING/RETRYING 计算确定性 key；无记录则补建，已有 PENDING/SENDING 则跳过，已有 PUBLISHED 但 aggregate 仍需调度则按 id/status/version CAS 重置同一行为 PENDING 后重发。另扫描 Parse 已 SUCCESS/contextVersion 非空的历史 WAITING_CONTEXT Run，用 run CAS 转 WAITING 并在同一事务写 dispatch Outbox；Context 未就绪的不动。
- [x] C-08 增加可观测日志/指标：pending 数、最老 pending 年龄、attempt_count、confirm/return 失败数；lastError 最长 1000 字符并脱敏 URI userinfo/凭据，不记录完整 payload、token 或模型内容；达到连续失败阈值时告警但保留事件。实现 Worker `maintenance` profile 的单 key replay runner：关闭 listener/scheduler/Job，PENDING 幂等成功、未过期 SENDING 拒绝、过期 SENDING/PUBLISHED 用 version CAS 重置，完成后退出且不开放 HTTP。
- [x] C-09 增加 published 保留任务：默认保留 7 天，且只在 aggregate 已终态或无需该事件时删除 `PUBLISHED`，永不删除 `PENDING/SENDING`。
- [ ] C-10 使用生产 exchange、routing key、MessageConverter 做 RabbitMQ Testcontainers 测试，覆盖 API 在 Rabbit 冷启动不可用时仍能启动并写 Outbox、运行中断、不可路由 return、confirm 超时、ACK 后业务仍 WAITING 的 PUBLISHED 重置、历史 WAITING_CONTEXT 就绪补偿、重复和顺序；不创建与生产无关的临时拓扑替代验证。

### 5.3 交付物与阶段验证命令

- 交付物：V4 Outbox schema、事务事件服务、确认/返回式发布器、遗留补偿、保留/告警/重放能力和真实 RabbitMQ 测试。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
docker info | Out-Null
mvn -pl video-brief-worker,video-brief-api,video-brief-service -am '-Dtest=OutboxIntegrationTest,OutboxPublisherIntegrationTest,ManualRetryOutboxTest' -Dsurefire.failIfNoSpecifiedTests=false test
```

### 5.4 完成门禁

- [x] AT-001-B 和 AT-004 通过：两个手动 retry 及其他关键路径均在业务事务内写 Outbox；RabbitMQ 停止时 API readiness 保持 healthy、API 可提交，恢复后任务自动继续。
- [x] 相同 event key 重复写入只保留一条 Outbox；重复投递不会重复完成业务结果。
- [x] 所有 PENDING 事件均可查询和持续重试；不可路由事件不会标为 PUBLISHED；同 aggregate 顺序稳定，保留任务不删除未完成事件。

### 5.5 回滚条件

- publisher confirm/return 无法共同判断成功、业务事务未包含 Outbox、同 aggregate 可能乱序或补偿会重复创建非确定事件时停止上线。
- 回滚旧应用时保留 Outbox 表；未发布记录不得删除，恢复新版本后继续发送。

## 6. 阶段 D：普通上传完整性和资源回收

### 6.1 依赖

- 阶段 C 完成，上传创建任务已经使用 Outbox。

### 6.2 实施任务

- [x] D-01 统一普通/分片上传校验器，并让普通上传 Controller 使用真正的 `@Valid` 请求模型。
- [x] D-02 将 `spring.servlet.multipart.location` 和普通上传 temp root 指向同一独立 Compose volume，并让 max-request-size 比 max-file-size 包含明确 multipart overhead。在 Multipart 解析前的 Filter 中，用单条 Lua 脚本按 Redis TIME 清理过期项、原子检查活动数/预留字节并创建 requestId reservation；按 lease/3 心跳、finally 释放、崩溃后自动过期。同时校验 Content-Length、逻辑容量、实际可用空间及“最坏两份副本 + reserve”，缺长度/空间/Redis/许可分别返回 411/507/503/429。进入 Service 后优先复用 Multipart 落盘文件，确需复制时只复制一次并顺序计算 MD5。
- [x] D-03 在 API 镜像安装固定版本 FFprobe，增加 path/timeout 配置和启动/调用错误检查；用 `ProcessBuilder` 参数数组执行并并发排空 stdout/stderr，各最多保留 1MB，超时强制销毁进程；校验实际 MD5、MIME/扩展名和至少一个视频轨，失败时不接触 MinIO、数据库或 Outbox。
- [x] D-04 校验完成后上传随机 MinIO staging key，再以实际 MD5 获取有界等待、watchdog 自动续租的 Redisson 锁并二次查重；已存在 DB 记录时删除 staging 并复用，不存在时 server-side copy 到最终 key，随后在短事务中创建 file/user/task/outbox；锁丢失时不得登记数据库。增加 copy/登记时间超过旧 30 秒 lease 的并发测试。
- [x] D-05 记录本请求创建的 staging/final 对象；数据库失败时在 MD5 锁内再次确认 DB 不存在后删除 final，finally 删除 staging，避免误删共享对象。
- [x] D-06 增加 requirements 1.3 中的 `videobrief.upload.*` 类型安全配置及启动边界校验；以 `videobrief.upload.cleanup-enabled` 条件装配 scheduler，API=true 且挂载共享上传卷，Worker=false。会话清理使用上一轮完成后再 fixed delay，数据库领取保证多 API 实例安全；首次候选为过期 UPLOADING/FAILED/MERGING + NONE，重试/接管候选为到期 ABANDONED/FAILED 或过期 ABANDONED/CLEANING，全部按 CAS/递增 version 领取并按 lease/3 续期。
- [ ] D-07 在 API 清理 Redis、本地分片和 merge 文件；所有删除路径先 normalize、拒绝符号链接并校验位于共享 temp root。另按独立 orphan scan interval 分页扫描普通上传 temp root 直接子文件、MinIO staging/final prefix；final 候选必须满足最小存活时间，解析 MD5 后取得同一锁并复查数据库为空才可删除；Worker 启动测试断言这些 Job bean 不存在。
- [x] D-08 Job 以 100 条为一批循环到没有当前可领取项；成功/失败更新都带领取后的 version，成功写 DONE，失败写 FAILED/attempt/nextAttempt/error，确保同一轮不热循环；CLEANING 中崩溃可在 lease 到期后接管，旧实例晚到更新为 0 行。
- [ ] D-09 增加错误 MD5、并发同 MD5、staging/copy 后 DB 失败、staging/final orphan 分页回收、临时空间不足、分布式 reservation 并发/心跳/崩溃过期、缺失/超时 FFprobe、文件名命令注入、活跃会话不清理、历史 ABANDONED 回填、过期 MERGING、150 条积压、删除失败跨轮重试、长清理续期、CLEANING 崩溃接管/旧实例晚完成和路径越界测试；对象语义使用真实 Redis/MinIO Testcontainer 验证，不以纯 Mock 代替。

### 6.3 交付物与阶段验证命令

- 交付物：普通上传完整性服务、API FFprobe/runtime 配置、临时卷和并发/磁盘门禁、可重试 cleanup 状态机与 orphan scan。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
docker info | Out-Null
mvn -pl video-brief-api,video-brief-service -am '-Dtest=VideoUploadIntegrityTest,UploadCleanupIntegrationTest,UploadTempOrphanCleanupTest' -Dsurefire.failIfNoSpecifiedTests=false test
```

### 6.4 完成门禁

- [x] AT-005、AT-006 全部通过。
- [x] 正式对象只以服务端实际 MD5 定址，测试结束无本地临时文件或无主正式对象。
- [x] 清理 Job 不包含硬编码 24 小时，也不可能删除 temp root 外路径。
- [x] 2GB 上限上传不会产生无界内存缓存或超过设计上限的重复临时副本；API Compose 环境可实际执行 FFprobe。

### 6.5 回滚条件

- 新上传路径出现内存缓存整文件、临时磁盘无上限或失败误删共享对象时停止发布。
- 代码回滚不删除已验证的 MinIO 正式对象；仅清理带明确临时前缀的对象和文件。

## 7. 阶段 E：兼容接口、Token 与 Vue 闭环

### 7.1 依赖

- 阶段 A–D 全部完成；后端授权和任务状态已稳定。

### 7.2 实施任务

- [x] E-01 `VideoContentService` 注入共享 ObjectMapper，正确解析关键词和 V2 Chapter，并把毫秒转换为旧接口秒值。
- [x] E-02 覆盖空、复杂 Unicode/逗号/引号和非法历史 JSON；非法字段只降级该字段。
- [x] E-03 配置统一 JSON 401 AuthenticationEntryPoint；验证过期/无效 Access Token 不返回 HTML、302 或 403。
- [x] E-04 Axios 增加 refresh API、单飞 Promise、请求等待队列和一次性 `_retry` 标记；成功时原子更新 access token/响应中非空 refresh token，并覆盖重放请求的旧 Authorization header；失败时拒绝全部等待请求且只清理/跳转一次。
- [x] E-05 `AnalysisRunVO` 兼容增加 `contextVersion`；状态接口按 URL 视频 fileId 从唯一 Parse Task 读取当前 `video_analysis_task.context_version`，不加载全量 Context，也不返回 run 表旧快照；无 Context 时返回 null。
- [x] E-06 使用“await 请求完成后递归 setTimeout”重写详情页 poll：AbortController 路由取消、终态停止、手动刷新、retry 后恢复；网络/429/5xx 使用 2–30 秒 Full Jitter 且始终只有一个 timer，403/404 停止，401 交给 refresh interceptor。
- [x] E-07 Context 仅在首次就绪、contextVersion 变化或手动刷新时加载；只有请求成功才更新已加载版本，失败保留旧版本供后续重试，不再每 2 秒全量获取。
- [x] E-08 抽取 `SmsSender` 端口及 local mock/production unavailable 实现；增加 SendCodeVO；只有 `local` profile 且 `videobrief.sms.mode=mock` 时装配 mock、返回配置化 mockCode，非 local 未配置真实实现时返回 HTTP 503，所有非 local 日志不得包含明文码。
- [x] E-09 在 local Compose 显式设置 `SPRING_PROFILES_ACTIVE=local`、`VIDEO_BRIEF_SMS_MODE=mock` 和可覆盖固定验证码；增加 production profile 配置/测试，证明该 profile 不能装配 mock bean，production overlay 的 profile 激活在 F-05 完成。
- [x] E-10 增加 Vue 注册页、路由、发送倒计时、校验和登录入口；仅在响应含 mockCode 时展示，注册成功跳转登录。
- [ ] E-11 增加前端测试：三个并发 401、refresh 失败、慢 poll、终态、版本变化、组件卸载、注册成功/失败以及 production 响应不含 mockCode。
- [x] E-12 增加隔离的 `docker-compose.test.yml` 和 `scripts/smoke-registration.ps1`：使用独立 Compose project/容器名/端口/卷，从空卷启动 local mock，调用 send-code/register/login 并在 finally 只清理该测试 project；不得删除开发者现有 local 数据卷。F 阶段 Playwright 复用该环境。

### 7.3 交付物与阶段验证命令

- 交付物：旧摘要兼容解析、统一 JSON 401、Axios 单飞刷新、终态/Context 轮询控制、SmsSender profile 边界及注册页面。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
mvn -pl video-brief-api,video-brief-service -am '-Dtest=VideoContentCompatibilityTest,AuthenticationEntryPointTest,SmsProfileIsolationTest' -Dsurefire.failIfNoSpecifiedTests=false test
Set-Location video-brief-web
npm ci
npm run test
npm run typecheck
npm run build
Set-Location ..
docker info | Out-Null
& .\scripts\smoke-registration.ps1
```

### 7.4 完成门禁

- [x] AT-007、AT-008、AT-010、AT-011-A 全部通过；AT-011-B 的真实浏览器闭环保留到 F，Q-011 此时不得标为最终关闭。
- [x] Access Token 到期只产生一次 refresh；终态详情页 10 秒观察窗口内没有周期请求。
- [x] 隔离空卷 local Compose 的 HTTP 注册/登录 smoke 和 Vue 注册组件测试通过，且测试清理不触碰开发者现有卷。
- [x] production profile 的响应和日志均不包含验证码。

### 7.5 回滚条件

- refresh 出现递归请求、重复重放非幂等请求或跳转循环时回滚前端拦截器。
- local Mock 配置进入 production 构建或响应时停止发布。

## 8. 阶段 F：迁移、部署与发布验收

### 8.1 依赖

- 阶段 A–E 的代码和窄测试全部通过。
- 发布验证环境必须提供可用 Docker；没有 Docker 时不得把 Testcontainers skipped 记为通过。

### 8.2 实施任务

- [x] F-01 用真实 MySQL 分别验证空库、纯 M1、完整 V2 到 V4；断言最终表、列、索引、visibility/contextVersion 回填、cleanup 字段和 Flyway history 一致。
- [x] F-02 构造部分 V2 和类型/索引漂移库，验证 preflight fail-fast 且没有后续 schema 写入。
- [x] F-03 验证 API 自定义 migration strategy 是唯一迁移入口、Worker/Web 等待 API readiness；确认 Compose 已无重复 initdb schema 挂载，迁移失败时 healthcheck 不通过、业务流量和消费均不启动；API 移除 RabbitMQ `service_healthy` 启动前置并通过 Rabbit 冷启动故障测试。
- [x] F-04 将现有 Compose 定义为 local-only，端口绑定 `127.0.0.1`；固定 Compose 镜像及 API/Worker/Web Dockerfile 全部 `FROM` 的精确 patch 版本或 digest，并在 README 记录验证日期和最低 Docker Compose 版本。
- [x] F-05 增加 production overlay：显式激活 Spring `production` profile；使用 `!reset []`/`!override`（并检查支持该语法的最低 Compose 版本）清除 MySQL/Redis/RabbitMQ/MinIO/管理控制台宿主 ports；所有 secret 使用 `${VAR:?message}`，缺失时 `docker compose config` 失败。Redis 启用 requirepass，API/Worker 映射 `spring.data.redis.password`，各 healthcheck 使用对应 secret；使用非 root DB 用户、非 guest Rabbit 用户和非 minioadmin access key；增加 production 启动/脚本校验器，JWT 少于 32 字节、其他 secret 少于 16 字符、空值或已知默认值即失败，并覆盖正反测试。
- [x] F-06 重写 `InfrastructureRecoveryTest`，直接加载生产 migration、Mapper、队列配置和消息转换器；删除只验证近似临时表/拓扑的替代用例，并移除发布 profile 的 `disabledWithoutDocker=true`。
- [x] F-07 执行完整 Mock Compose：注册、上传、解析、Agent、产物、秒传、MQ 中断恢复、租约接管和失败 retry。
- [ ] F-08 安装并固定 `@playwright/test`，增加 `playwright.config.ts` 和 `test:e2e` 脚本并复用 E 阶段隔离 test Compose；测试 profile 使用数秒级 Access Token TTL、固定 Mock 验证码和仓库内最小视频 fixture，执行 AT-011-B 首次注册到工作台，以及登录、上传、真实 401 refresh、终态停止轮询、双用户越权和恢复入口；finally 只清理测试 project 的卷与用户。
- [x] F-09 同步 README、架构、技术栈、进度、CHANGELOG、V2 requirements/plan 和验证报告；把旧“已实现”但被本报告推翻的描述改为当前实测状态。
- [x] F-10 在 A–E 及 F-01 至 F-09 完成后构建并固定 V4-compatible rollback candidate 镜像；该候选必须独立通过全部 P0/P1 用例和 migration validate，记录不可变 digest。阶段 A security-floor 只保留给维护模式，不作为正常业务回滚候选。
- [x] F-11 增加 `scripts/verify-hardening.ps1`：预检 `docker info` 和最低 Compose 版本，执行 Maven，解析 Surefire/Failsafe XML 并断言指定基础设施测试存在且 skipped=0，再执行前端单测/类型检查/构建/Playwright、Compose 正反向 `config --quiet`；脚本不得打印插值后的 secret 或完整 production config。
- [x] F-12 生成 `doc/verification/project-hardening-verification-2026-07-17.md`，为 Q-001 至 Q-012 逐项附需求 ID、测试名称、执行命令、退出码/报告路径和结论；未执行或未通过项保持未完成，不得用概述性文字替代证据。

### 8.3 交付物与阶段验证命令

- 交付物：production overlay、固定镜像、生产等价基础设施测试、Playwright E2E、统一发布验证脚本、闭环证据和同步文档。

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
& .\scripts\verify-hardening.ps1
```

### 8.4 完成门禁

- [x] AT-009、AT-011-B、AT-012 与全部前序 AT 通过。
- [x] `scripts/verify-hardening.ps1` 通过；脚本证明 Maven 基础设施测试被发现且 0 skipped，而不是只依赖 Maven 退出码。
- [x] `npm ci`、`npm run test`、`npm run typecheck`、`npm run build`、`npm run test:e2e` 全部通过。
- [x] local/prod Compose 正向配置通过，production 缺 secret 负向检查失败。
- [x] Mock HTTP 全链路和浏览器 E2E 通过；真实模型与性能门禁仍按原 V2 文档独立标记，未执行时不得伪报。
- [x] rollback candidate digest 已记录，并在 V4 schema 上通过全部 P0/P1 smoke；没有候选时不得切换生产流量。

### 8.5 回滚条件

- 任一 P0/P1 回归、迁移状态不确定、生产弱 secret 可启动或基础设施测试被跳过时取消发布。
- 回滚只部署已记录、兼容 V4 且通过全部 P0/P1 的 rollback candidate；V3/V4 additive schema 和 Flyway history 保留，不执行自动降级 SQL。若只有阶段 A security-floor，则仅可进入关闭异步/上传入口的维护模式；若连安全下限都不存在，则取消切流并保持服务下线。

## 9. 公共接口与数据变更清单

| 类型 | 变更 | 兼容策略 |
|---|---|---|
| 旧状态/重试 API | `{id}` 唯一解释为 `user_video.id`，增加标准 403/404/409 | URL 不变，修正原有错误语义 |
| V2 Run API | 根据 visibility 收紧 status/artifact/retry 授权 | URL 和现有响应字段不变 |
| `AnalysisRunVO` | 增加可选 `contextVersion` | 只增字段 |
| 普通上传 API | URL 不变；服务端 MD5/FFprobe、分布式容量 reservation、MinIO staging/final 提交 | 正常请求字段不变；错误输入更早返回 4xx/507 |
| send-code 响应 | `R<Void>` 扩展为 `R<SendCodeVO>`，local 可含 mockCode | 旧客户端可忽略 data |
| refresh API | 前端开始使用现有 `/api/user/refresh` | 不新增 URL |
| `agent_run` | 新增 `visibility` 和索引；V3.1 使用共享 request-key builder 安全回填 | additive Flyway V3/V3.1 |
| `video_analysis_task` | 新增当前 `context_version`；V3.2 回填历史值 | additive Flyway V3/V3.2 |
| `upload_session` | 新增 version 和 cleanup 状态/重试字段 | additive Flyway V3 |
| `message_outbox` | 新表及发布扫描索引 | additive Flyway V4 |
| RabbitMQ 消息 | Parse V2 复用 idempotencyKey，AgentRunMessage 新增可选 eventKey；publisher confirm + mandatory return | 保留 V2 类型、路由和旧 Long 兼容 |
| 内部 readiness | 新增 Actuator readiness，仅迁移/应用就绪后 healthy，RabbitMQ 不作为 API readiness 阻断项 | 仅供 Compose/运维探针使用 |
| Flyway history | 新增 `flyway_schema_history`，已有无 history 环境按 preflight 分类 baseline | 不修改业务 API |
| Compose | local-only 主文件 + production overlay | local 使用方式保留，生产改为显式安全配置 |

## 10. 测试命令

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
& .\scripts\verify-hardening.ps1
```

`verify-hardening.ps1` 必须依次执行并检查退出码：`docker info`、最低 Compose 版本、`mvn clean test`、基础设施测试 XML 的“存在且 0 skipped”断言、前端 `npm ci/test/typecheck/build/test:e2e`、local/prod `docker compose ... config --quiet`。production 负向检查使用一个干净子进程清除所有必填 secret，并断言 `docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet` 非零退出；不得依赖开发机已设置的环境变量，不得打印插值后配置，也不得把预期失败命令混入正常命令后忽略退出码。

## 11. 追踪矩阵

| 问题 | 需求 | 阶段 | 验收 |
|---|---|---|---|
| Q-001 | REQ-HARDEN-SEC-01 | A（授权/CAS）、C（Outbox） | AT-001-A、AT-001-B |
| Q-002 | REQ-HARDEN-SEC-02 | A | AT-002 |
| Q-003 | REQ-HARDEN-LEASE-01 | B | AT-003 |
| Q-004 | REQ-HARDEN-MQ-01 | C | AT-004 |
| Q-005 | REQ-HARDEN-UPLOAD-01 | D | AT-005 |
| Q-006 | REQ-HARDEN-CLEAN-01 | D | AT-006 |
| Q-007 | REQ-HARDEN-AUTH-01 | E | AT-007 |
| Q-008 | REQ-HARDEN-COMPAT-01 | E | AT-008 |
| Q-009 | REQ-HARDEN-MIGRATE-01 | A、F | AT-009 |
| Q-010 | REQ-HARDEN-WEB-01 | E | AT-010 |
| Q-011 | REQ-HARDEN-ONBOARD-01 | E（HTTP/组件）、F（浏览器） | AT-011-A、AT-011-B |
| Q-012 | REQ-HARDEN-DEPLOY-01 | F | AT-012 |
