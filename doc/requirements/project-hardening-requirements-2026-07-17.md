# VideoBrief 项目加固需求（2026-07-17）

> 状态：已实现并通过本地加固门禁
> 主题：`project-hardening`
> 问题来源：`doc/question/current-project-issues-2026-07-17.md`
> 对应计划：`doc/plans/project-hardening-plan-2026-07-17.md`
> 基线：`main` / `f1a32ce`

> 验证结论：Q-001 至 Q-012 均已关闭；38 个后端测试套件共 103 tests、13 个前端单元测试及 Playwright 2/2 全部通过，基础设施测试 0 skipped。逐项证据见 `doc/verification/project-hardening-verification-2026-07-17.md`。真实模型与固定环境性能基准继续作为 V2 独立外部门禁。

## 1. 目标与范围

本轮目标是关闭问题报告中确认的 12 项缺陷，使 VideoBrief 在权限隔离、异步可靠性、长任务并发安全、上传完整性、资源回收、前端会话和部署边界上达到可发布状态。

本文件定义目标行为和验收标准；问题报告保留事实证据，实施计划定义落地顺序。三者发生表述差异时：当前缺陷以问题报告为准，目标行为以本需求为准，执行顺序以对应实施计划为准。

### 1.1 兼容边界

- 保留现有普通上传、分片上传、视频状态、重试、字幕、摘要、搜索和 V2 Agent URL，不删除旧接口。
- 保留默认 Mock 模式、OpenAI-compatible 真实模型模式、RabbitMQ 现有 exchange/routing key 和旧 `Long taskId` 消息兼容。
- API 响应继续使用 `R<T>`；允许增加响应字段和收紧授权，不进行破坏性字段重命名。
- 数据库迁移必须可从新库和已完成 V2 的旧库安全执行，不自动修复无法判定的部分迁移库。
- V3/权限修复一旦进入生产，阶段 A 的授权与 visibility 实现即成为绝对安全回滚下限；不得回退到会忽略 visibility 授权或恢复旧 status/retry 猜测逻辑的 `f1a32ce`。最终发布还必须预制一个通过全部 P0/P1 门禁的 rollback candidate；阶段 A security-floor 只能用于阻断越权的维护模式，不能在重新开放全部异步/上传能力时冒充完整回滚版本。
- P0/P1 未全部关闭前，不得把本轮状态标记为“发布验收通过”。

### 1.2 非目标

- 不引入 RAG、向量数据库、开放式工具 Agent、Kubernetes 或商业化前端。
- 不更换 RabbitMQ、MinIO、Redis、MySQL 或现有模型供应商抽象。
- 不在本轮接入具体商业短信供应商；生产模式只定义安全失败边界，真实短信接入另行立项。
- 不使用 Mock 结果替代真实模型性能数据。

### 1.3 新增配置及默认值

| 配置 | 默认值 | 约束 |
|---|---:|---|
| `videobrief.outbox.batch-size` | 50 | 单次领取上限 |
| `videobrief.outbox.poll-interval-ms` | 1000 | 发布器固定延迟；上一轮结束后再调度 |
| `videobrief.outbox.lease-seconds` | 60 | 必须大于 confirm timeout |
| `videobrief.outbox.confirm-timeout-seconds` | 10 | 超时按发布失败 |
| `videobrief.outbox.retry-base-seconds` / `retry-max-seconds` | 1 / 600 | Full Jitter 边界 |
| `videobrief.outbox.alert-attempts` | 10 | 只告警，不删除事件 |
| `videobrief.outbox.published-retention-days` | 7 | 仅清理无需再调度的 PUBLISHED |
| `videobrief.outbox.compensation-stale-seconds` | 60 | WAITING/RETRYING 补偿阈值 |
| `videobrief.outbox.compensation-interval-seconds` | 30 | 补偿器固定延迟；禁止轮次重叠 |
| `videobrief.upload.max-concurrent` | 2 | 使用跨 API 实例的分布式许可 |
| `videobrief.upload.temp-capacity` / `temp-reserve` | 10GB / 1GB | 逻辑预留与实际可用空间同时满足 |
| `videobrief.upload.reservation-lease-seconds` | 120 | 心跳周期固定为其 1/3，崩溃后自动释放 |
| `videobrief.upload.cleanup-batch-size` | 100 | 不得超过 100 |
| `videobrief.upload.cleanup-lease-seconds` | 300 | CLEANING 崩溃接管阈值 |
| `videobrief.upload.cleanup-scan-interval-seconds` | 60 | 会话清理固定延迟；禁止轮次重叠 |
| `videobrief.upload.cleanup-retry-base-seconds` / `cleanup-retry-max-seconds` | 60 / 3600 | 清理失败 Full Jitter 边界 |
| `videobrief.upload.orphan-min-age-hours` | 24 | 本地、staging、final orphan 最小存活时间 |
| `videobrief.upload.orphan-scan-interval-minutes` | 60 | orphan 分页扫描固定延迟 |
| `videobrief.upload.ffprobe-path` | `ffprobe` | 启动/调用不可用时明确失败 |
| `videobrief.upload.ffprobe-timeout-seconds` | 30 | 超时强制终止进程，输出按 1MB 截断 |

环境变量映射、local/prod 覆盖值和 README 示例必须与上述名称一致；测试可以缩短时间参数，但不得改变状态语义。

## 2. 权限与数据隔离

### REQ-HARDEN-SEC-01：旧任务接口必须按用户视频授权

关联问题：`Q-001`，优先级：P0。

目标行为：

- `GET /api/videos/{id}/status` 与 `POST /api/videos/{id}/retry` 中的 `id` 只表示 `user_video.id`，不得再兼容或猜测 `video_analysis_task.id`。
- API 必须先使用 `user_video.id + currentUserId` 的 scoped query 校验归属，再通过 `user_video.file_id` 精确查询唯一解析任务；scoped query 未命中时，只允许额外执行一次仅返回存在性/owner 的查询来区分 404 与 403，不得把他人的视频或任务对象带入后续流程。
- `video_analysis_task` 按 file_id 唯一并被秒传用户共享；其中 `user_video_id` 仅表示最初创建任务的来源，不得作为当前请求的授权依据。两个用户分别拥有同一 file 的 user_video 时，都可以通过各自 user_video.id 查看/重试该共享 Parse Task；未拥有该 file 的用户仍不得访问。
- `user_video.id` 不存在时返回 HTTP 404；记录存在但 `user_id != currentUserId` 时返回 HTTP 403；响应体继续使用 `R<T>`。
- 状态查询不得调用 `selectList(null)` 或在内存扫描任务表。
- 手动重试仅允许 `FAILED` 任务，必须使用 `taskId + status + version` CAS；CAS 失败返回 409，不得覆盖并发状态。
- 重试产生的 RabbitMQ 事件必须通过 REQ-HARDEN-MQ-01 的 Outbox 写入，不在控制器直接发送。

可观察结果：用户 A 无法借用用户 B 的 user_video.id 查看或修改任务；分别合法拥有同一 file 的 A、B 可通过各自 user_video.id 访问同一 file-scoped Parse Task；同一个 `{id}` 在所有旧接口中均指向一条 `user_video`。

失败行为：任何授权或 CAS 失败都不得修改任务、写 Outbox 或发送消息。

### REQ-HARDEN-SEC-02：V2 Agent Run 必须显式区分全局与私有可见性

关联问题：`Q-002`，优先级：P1。

目标行为：

- `agent_run` 增加非空字段 `visibility`，合法值仅为 `GLOBAL_DEFAULT`、`PRIVATE`。
- “默认 goal”只指请求未传或只传空白 goal；显式传入任意非空 goal（即使文本恰好等于默认文案）仍视为自定义。“默认 artifactTypes”指未传/空集合，或规范化去重后与完整默认集合相等；输入顺序不得影响判定。同时满足默认 goal、默认 artifactTypes、`force=false` 才写入 `GLOBAL_DEFAULT`，任一条件不满足均写入 `PRIVATE`。
- `GLOBAL_DEFAULT` 可以按 `file_id + request_key` 被拥有同一文件的不同用户复用。
- `PRIVATE` 的 request key 必须包含 `request_user_id`；读取状态、读取产物和 retry 均要求 `request_user_id == currentUserId`。
- 所有 Run 接口仍需先确认当前用户拥有 URL 中的 `user_video.id`，再校验 Run 的 `file_id` 和 visibility。
- `force=true` 创建的新 Run 一律为 `PRIVATE`，不得跨用户复用。
- 默认 artifactTypes 的规范顺序固定为 `SUMMARY,CHAPTERS,KEY_POINTS,TIMELINE,ACTION_ITEMS`，完整默认集合无论输入顺序如何都归一化为该顺序；默认 goal、该顺序和历史 GLOBAL request-key seed 必须固化在同一个纯函数/共享常量中，使新请求与 V3.1 历史分类使用完全相同的 UTF-8 字节输入，不得各自复制一套规则。
- V2 迁移前已有 Run 只有在以下条件全部成立时才可回填为 `GLOBAL_DEFAULT`：goal 与 artifactTypes 可无损解析为严格默认值，并且使用记录中的 `file_id`、goal、artifactTypes、`pipeline_version`、`model_profile` 重算出的“无 force UUID”默认 request key 与原 `request_key` 完全一致。其余记录（包括默认参数但 request key 不匹配的历史 force Run）一律回填为 `PRIVATE`，并把 request key 重写为包含 `request_user_id` 和旧 key 的确定性 legacy-private key，避免历史私有 Run 违反新 key 隔离规则。

可观察结果：同文件的用户 A、B 可以复用默认简报，但 B 无法访问或恢复 A 的自定义/force Run。

失败行为：Run 与 URL 视频不匹配时返回 404；视频属于当前用户但私有 Run 属于其他用户时返回 403。

## 3. 长任务租约与消息可靠性

### REQ-HARDEN-LEASE-01：Parse 与 Agent 必须持续续租并使用 fencing 写入

关联问题：`Q-003`，优先级：P1。

目标行为：

- Parse Task 与 Agent Run 领取租约时生成唯一 `lease_owner`，并把递增后的 `version` 作为本次执行的 fencing token。
- 心跳周期固定为 `max(1 秒, floor(leaseSeconds / 3))`，每次续租仅在 `id + status=PROCESSING + lease_owner + version + 当前 lease_expires_at > DB NOW()` 全部匹配时成功；已经过期的 owner 不得通过迟到心跳复活租约。
- 阶段进度、错误状态和最终 SUCCESS/FAILED 更新必须在 SQL `WHERE` 中携带相同 `lease_owner + version + lease_expires_at > DB NOW()`。
- Checkpoint、Context、Agent Step、Artifact、Summary 和模型调用结果等旁表写入，必须与一次 `SELECT ... WHERE id + status=PROCESSING + lease_owner + version + lease_expires_at > NOW() FOR UPDATE` 放在同一个短事务中；未锁到当前租约行时整个事务回滚。行锁必须保持到旁表写入提交，防止新 Worker 在检查和插入之间接管。禁止使用可能因 MySQL changed-rows 语义返回 0 的“自赋值 UPDATE”，也禁止把事务外的 `assertOwned()` 当作唯一 fencing。
- 续租返回 0、数据库连接失败或当前线程被中断时，执行实例立即进入“失租”状态：停止调度新步骤、尽力取消未开始的 Future，并禁止后续业务写入。
- 无法取消的外部调用可以结束，但其返回值不得在失租后写入数据库或覆盖新 Worker 结果。
- 只有当前 owner 可以清空租约并写终态；旧 Worker 晚完成时更新行数必须为 0。
- Parse 与 Agent 使用同一租约执行器/守卫抽象，应用关闭时必须停止心跳线程。

可观察结果：执行时间超过 120 秒不会被第二个 Worker 接管；租约过期并被新 Worker 接管后，旧 Worker 无法再修改状态和产物。

失败行为：失租作为可恢复并发事件记录 WARN，不把新 Worker 的运行标记为失败。

### REQ-HARDEN-MQ-01：业务状态和 RabbitMQ 事件必须通过事务 Outbox 一致提交

关联问题：`Q-004`，优先级：P1。

目标行为：

- 新增 `message_outbox` 表，至少包含：`id`、`event_key`、`aggregate_type`、`aggregate_id`、`aggregate_version`、`event_type`、`exchange_name`、`routing_key`、`payload_json`、`status`、`attempt_count`、`next_attempt_at`、`lease_owner`、`lease_expires_at`、`version`、`published_at`、`last_error`、`gmt_create`、`gmt_modified`。
- `event_key` 全局唯一；运行态状态为 `PENDING`、`SENDING`、`PUBLISHED`。可重试失败回到 `PENDING`，不得因达到次数上限而删除或伪装为成功；连续失败达到告警阈值后仍保留原事件，并通过指标/日志进入人工检查和重放流程。
- 创建任务、创建 Run、自动/手动重试、Context Ready 等业务状态变化，必须在同一个 MySQL 事务内递增/确定业务 `aggregate_version` 并写入对应 Outbox 事件；`event_key = SHA-256(aggregate_type + aggregate_id + event_type + aggregate_version)`，不得使用时间戳或随机数。
- API 成功只表示业务记录和 Outbox 已提交，不依赖 RabbitMQ 当时是否可用。
- API 启动和 readiness 同样不得依赖 RabbitMQ 在线；RabbitMQ 冷启动不可用或运行中断时，非消息型 API 和事务 Outbox 提交仍可工作。Worker/发布器可以等待或重连 RabbitMQ，但不能反向阻止 API 启动。
- Outbox 发布器按 `next_attempt_at` 分批领取事件，使用 `id + status + lease_owner + version` 数据库租约避免多实例并发发送；领取租约超时后允许接管。
- RabbitMQ 必须启用 correlated publisher confirm、`mandatory=true` 和 returned-message 回调。只有收到 broker ACK 且在确认窗口内没有 returned-message 时才可标记 `PUBLISHED`；NACK、超时、连接异常和不可路由返回均按发布失败处理。
- 发布失败增加 `attempt_count`、记录最长 1000 字符且经过凭据/URI userinfo 脱敏的 `last_error`，使用 Full Jitter 退避，最大间隔 10 分钟并持续重试；日志和错误字段不得复制完整 payload、token、密码或模型内容。
- RabbitMQ 消息继续使用现有 V2 类型和路由：`VideoParseRequestedV2.idempotencyKey` 承载 `event_key`，`AgentRunMessage` 兼容增加可选 `eventKey`；旧消息缺少该字段时仍按现有 taskId/runId 状态 CAS 消费，旧 `Long taskId` 消费兼容不删除。
- 消费者继续依赖状态 CAS 和 Checkpoint 保证重复投递安全，不能假定 RabbitMQ exactly-once。
- 增加兼容补偿：扫描迁移前遗留或消费后仍超时的 `WAITING/RETRYING` 记录并计算确定性 `event_key`。不存在该 key 时补建；已为 `PENDING/SENDING` 时不重复处理；已为 `PUBLISHED` 但 aggregate 仍满足补偿条件时，CAS 把同一行重置为 `PENDING` 后重发，不能因唯一键冲突让卡单失去补偿路径。
- 对历史 `agent_run.WAITING_CONTEXT`，当对应 Parse Task 已 SUCCESS 且当前 context_version 非空时，补偿器必须用 run status/version CAS 转为 WAITING，并在同一事务写 Agent dispatch Outbox；Context 尚未就绪时保持原状。不得只扫描已经是 WAITING 的记录。
- 同一 aggregate 的事件按业务版本生成 `event_key` 并按创建序/版本发布，后继事件不得越过同一 aggregate 尚未发布的前置事件；不同 aggregate 允许并行。
- `PUBLISHED` 记录至少保留 7 天，且只有对应 aggregate 已进入终态或不再需要该事件时才能清理；`PENDING/SENDING` 永不由保留任务删除。运维文档必须给出 pending age、连续失败告警和按 `event_key` 重放方式。
- 人工重放使用 Worker 的独立 `maintenance` profile：禁用 MQ listener、Outbox scheduler 和业务 Job，只接受一个完整 event key；PENDING 为幂等成功，未过期 SENDING 拒绝，过期 SENDING 或 PUBLISHED 通过 version CAS 重置为 PENDING 后退出。不得增加匿名 HTTP 重放入口。

可观察结果：RabbitMQ 停止期间创建的任务保持可查询；RabbitMQ 恢复后自动发布并继续处理，无需用户重复提交。

失败行为：Outbox 发布异常不得回滚已经提交的业务事务；错误必须通过日志和待发送记录可观测。

## 4. 上传完整性与资源回收

### REQ-HARDEN-UPLOAD-01：普通上传必须验证服务端真实内容摘要

关联问题：`Q-005`，优先级：P1。

目标行为：

- `/api/videos/upload` 使用真实 Bean Validation DTO；文件名、标题、大小、MD5、MIME 和扩展名规则与分片上传保持一致。
- 服务端优先复用 Multipart 已落盘内容；确需复制时才写入随机本地临时文件，并在单次顺序读取中计算完整 MD5。在校验完成前不得写最终 MinIO object key 或创建 `file_object`。
- 实际 MD5 与请求 MD5 不一致时返回 400，并删除本地临时文件；不得创建用户视频、任务或 Outbox。
- 校验通过后执行最小媒体验证：扩展名/MIME 白名单和 FFprobe 至少识别一个视频轨道。FFprobe 使用参数数组而非拼接 shell 命令，限制 stdout/stderr 大小并在配置化超时后终止进程；校验失败或超时返回 400。
- 本地校验通过后先上传到随机、不可预测的 MinIO staging key，再取得 `video:lock:{actualMd5}` 并查询 `file_object`：已存在则删除本请求 staging object，只创建/复用 `user_video`；不存在才从 staging server-side copy 到内容寻址的最终 object key 并登记数据库。该锁使用有界等待和 Redisson watchdog 自动续租，不得继续使用可能在 2GB copy/登记完成前到期的固定 30 秒 lease；锁丢失时停止后续数据库登记并进入安全清理。
- MinIO copy 成功但数据库事务失败时，在仍持有 MD5 锁的情况下再次确认数据库不存在该 MD5，然后删除本请求创建的最终对象；staging object 无论成功失败都在 finally 删除。不得删除并发请求已经登记的共享对象。
- 对进程崩溃遗留的 staging object 按固定前缀、配置化最小存活时间和分页批次执行 orphan cleanup；删除前不得把 staging key 当作正式对象，且不得扫描/删除该前缀之外的对象。
- 对“final copy 已完成但数据库尚未提交”时进程崩溃形成的 final orphan，按内容寻址 key 格式和最小存活时间分页扫描；删除前必须解析实际 MD5、取得同一 MD5 锁并再次确认 `file_object` 不存在该 MD5/object key。格式异常、锁获取失败或数据库不可用时只记录并跳过，不得猜测删除。
- 无论成功或失败都在 finally 清理本地临时文件。
- API 运行环境必须提供可执行 FFprobe；容器镜像安装固定版本并配置 `videobrief.upload.ffprobe-path`。本地开发缺少 FFprobe 时启动或上传校验必须给出明确错误，不得静默跳过。
- `spring.servlet.multipart.location` 与普通上传工作目录必须落在同一独立、可配置的 Compose volume。普通上传入口在 Multipart 解析前通过 Filter 调用原子 Redis 脚本：按 Redis 时间清除过期 reservation，检查活动数量与预留字节总量，再写入带租约的 requestId/bytes reservation；心跳按租约 1/3 续期，finally 主动释放，进程崩溃则由租约自动回收。Filter 同时校验 Content-Length/最大请求值、配置化逻辑容量和实际可用空间（按最坏两份本地副本加安全余量计算）后才继续 FilterChain；缺少 Content-Length、空间不足、Redis 不可用或无法取得许可时分别返回 411/507/503/429，响应 Content-Type 和 body 仍使用 JSON `R<T>` 契约。不得等到 Controller 已完成 2GB 落盘后才做容量保护。
- `spring.servlet.multipart.max-request-size` 必须比 `max-file-size` 预留明确的 multipart 元数据开销，确保声明允许的最大文件不会因边界/表单字段额外字节被容器提前拒绝。
- 分片上传保留现有 chunk MD5 与完整文件 MD5 行为。

可观察结果：数据库 MD5、最终对象内容和 Worker 实际解析内容一致；并发同 MD5 不会产生不确定对象覆盖。

失败行为：校验、MinIO、数据库任一阶段失败都返回明确业务错误，并留下可重试但不污染正式数据的状态。

### REQ-HARDEN-CLEAN-01：过期上传会话必须完整、可配置地回收

关联问题：`Q-006`，优先级：P1。

目标行为：

- 清理阈值只读取 `videobrief.upload.cleanup-hours`，SQL 不再硬编码 24 小时。
- `upload_session` 增加 `version`、`cleanup_status`、`cleanup_attempt_count`、`cleanup_next_attempt_at` 和 `cleanup_error`；`cleanup_status` 取值为 `NONE/CLEANING/FAILED/DONE`，`cleanup_next_attempt_at` 在 CLEANING 时表示清理租约到期时间，在 FAILED 时表示退避后的重试时间。
- V3 迁移把历史 `status=ABANDONED, cleanup_status=NONE` 回填为 `cleanup_status=FAILED, cleanup_next_attempt_at=NOW()`，使旧 Job 已标记但未删除磁盘的记录进入幂等重试；其他历史状态保持 NONE。
- 首次扫描覆盖 `UPLOADING`、`FAILED`、`MERGING` 且 `gmt_modified` 早于阈值、`cleanup_status=NONE` 的记录；重试/接管扫描覆盖 `status=ABANDONED` 且 cleanup 为“到期 FAILED”或“租约已过期的 CLEANING”。
- 首次领取使用 `upload_id + 原 status + version` CAS 转为 `status=ABANDONED, cleanup_status=CLEANING, cleanup_next_attempt_at=DB NOW()+cleanupLease, version=version+1`；FAILED 重试或过期 CLEANING 接管同样按当前 status/cleanup/version CAS 领取并递增 version，避免并发 Job 清理同一会话。
- 清理期间按 `cleanupLease / 3` 使用 `upload_id + ABANDONED + CLEANING + version` 续期；续期失败后停止启动后续删除步骤，并禁止用旧 version 写 DONE/FAILED。单个已开始的文件删除无法取消时允许结束，但所有删除都必须保持幂等和限定路径。
- 清理对象包括 Redis `upload:chunk:*`、`upload:info:*`、本地分片目录、随机 `.part` 文件和 merge 临时文件。
- 与上传会话无关联的普通上传 `.part` 崩溃残留由独立 orphan scan 按可信文件名前缀和配置化最小存活时间回收；扫描只遍历普通上传 temp root 的直接子文件，不跟随符号链接，不把会话 cleanup 状态作为前提。
- 所有文件路径必须从受信任 temp root 和通过格式校验的 uploadId 解析，归一化后仍位于 temp root 内才能删除。
- Job 每批最多 100 条并循环执行，直到本轮无“当前可领取”记录；单条成功/失败更新都必须携带领取后的 version，成功写 `cleanup_status=DONE`，失败写 `FAILED`、递增次数、截断错误并使用配置化退避设置下一次时间。失败记录不会在同一轮形成热循环；进程在 CLEANING 中崩溃时可在 cleanup lease 到期后由新实例接管，旧实例的晚到状态更新因 version 不匹配而失败。
- 会话清理和本地/MinIO orphan scan 只在挂载上传临时卷的 API 进程启用；Worker 必须通过配置显式禁用这些 scheduler。多个 API 实例必须挂载同一受控上传卷并依赖数据库 CAS/Redis reservation 协调，不能让未挂载该卷的进程把“路径不存在”误判为清理成功。
- 过期 `MERGING` 统一转为 `ABANDONED` 并清理，用户下一次 init 创建新会话，不复用可能不完整的旧分片。

可观察结果：超过阈值的会话在一次 Job 周期内完成数据库 cleanup 状态收敛、Redis 和本地磁盘回收；超过 100 条时不会等待下一天。

失败行为：删除失败保留可定位日志并允许下轮重试；不得递归删除 temp root 之外的任何路径。

## 5. 旧接口、认证与前端体验

### REQ-HARDEN-AUTH-01：前端必须使用现有 refresh token 延续会话

关联问题：`Q-007`，优先级：P1。

目标行为：

- Axios 增加 `/api/user/refresh` 调用和全局单飞 refresh Promise；同一时间多个 401 只能发送一次 refresh 请求。
- login、register、send-code、refresh 请求不得触发递归刷新。
- 首次 401 的原请求标记一次 `_retry`，刷新成功后原子更新 access token，以及响应中非空的新 refresh token；重放前必须覆盖原请求已有的 Authorization header，同批等待请求使用同一个新 token。
- refresh 失败或重放后再次 401 才清除 access/refresh token、拒绝全部等待请求并跳转登录；同一失败批次只能清理和跳转一次，跳转保留原目标路径。
- 后端受保护接口在未认证、Access Token 过期或签名无效时统一返回 HTTP 401 和 `R.unauthorized`，不得返回 HTML 或登录重定向。
- 本轮不新增认证 URL，也不要求 refresh token 轮换或服务端 logout。

可观察结果：Access Token 到期时页面无感刷新一次，正在轮询的其他请求不会造成刷新风暴。

失败行为：无效/过期 refresh token 只触发一次会话清理和一次登录跳转。

### REQ-HARDEN-COMPAT-01：旧摘要接口必须正确读取 V2 JSON

关联问题：`Q-008`，优先级：P2。

目标行为：

- 使用共享 Jackson `ObjectMapper` 解析 `video_summary.keywords` 为 `List<String>`，不得使用去引号和逗号切分。
- 解析 `chapters` 时兼容当前 `VideoBriefArtifactV1.Chapter` JSON，并映射为旧 `ChapterVO`；`startMs/endMs` 除以 1000 转换为旧接口的秒值 `start/end`。
- 空字符串、NULL 和 `[]` 返回空列表。
- 非法历史 JSON 记录 WARN（只记录 fileId/summaryId，不输出全部内容），该字段降级为空列表，摘要主体仍正常返回。

可观察结果：V2 已生成的章节和包含逗号、引号、Unicode 的关键词可从旧 `/summary` 原样读取。

失败行为：单个兼容字段解析失败不得令整个摘要接口返回 500。

### REQ-HARDEN-WEB-01：详情页轮询必须终止、单飞并避免重复全量 Context

关联问题：`Q-010`，优先级：P2。

目标行为：

- 同一页面最多存在一个进行中的 poll；使用“请求完成后再递归 `setTimeout`”而非 `setInterval`，下一轮开始前必须等待上一轮结束，路由离开时通过 AbortController 取消请求和计时器。
- Run 进入 `SUCCESS` 或 `FAILED` 后立即停止 2 秒轮询，保留手动刷新入口。
- `video_analysis_task` 增加可空 `context_version` 作为该 file 当前完整 Context 集合的版本；Parse 在原子替换全部 Context segment 的同一 fenced 事务中写入 pipeline 计算出的版本。`AnalysisRunVO` 增加可选 `contextVersion`，状态接口通过 URL 视频的 fileId 读取 Parse Task 当前值（无 Context 时为 null），不得只返回 Run 创建/完成时保存的旧快照；字段增加保持向后兼容。
- Context 仅在首次就绪、`contextVersion` 变化或用户手动刷新时请求；普通状态轮询不得每次全量请求 Context。
- 只有 Context 请求成功后才更新前端已加载版本；请求失败保留旧版本，使后续受控轮询能够重试，不得把失败版本误记为已加载。
- retry 成功后清空前端终态和 contextVersion 缓存并恢复轮询。

可观察结果：终态页面不再产生周期请求；处理中不会出现重叠 poll；Context 版本不变时不重复传输。

失败行为：网络错误/429/5xx 使用 2 秒起、最高 30 秒的 Full Jitter 退避并保持单一计时器；403/404 停止自动轮询并显示不可访问/不存在，401 交给 REQ-HARDEN-AUTH-01，任何失败都不得创建额外定时器。

### REQ-HARDEN-ONBOARD-01：全新本地环境必须能从页面完成首次注册

关联问题：`Q-011`，优先级：P2。

目标行为：

- Vue 增加 `/register` 页面及登录页注册链接，支持手机号、密码、验证码、发送验证码倒计时和注册成功后跳转登录。
- 前端复用现有 `/api/user/send-code`、`/api/user/register`，不新增 URL。
- send-code 响应由 `R<Void>` 兼容扩展为 `R<SendCodeVO>`；`SendCodeVO.mockCode` 只允许在 Spring `local` profile 且显式 `videobrief.sms.mode=mock` 时返回。
- local Compose 必须显式激活 Spring `local` profile，并显式配置 `videobrief.sms.mode=mock` 和固定、可覆盖的 Mock 验证码；注册页只在响应确实包含 `mockCode` 时展示。
- 短信实现通过明确的发送端口/策略选择：local mock 实现可以返回验证码；非 local 环境禁止装配该实现，不返回、不记录明文验证码，未配置真实短信实现时 `/send-code` 返回明确的 HTTP 503。
- README 必须记录 local 注册流程、Mock 边界和生产限制。

可观察结果：新建空数据卷后，用户只通过浏览器即可注册、登录并进入工作台。

失败行为：非 local 环境不得因错误配置泄露 Mock 验证码；短信能力不可用时不得伪装发送成功。

## 6. 数据库迁移与部署边界

### REQ-HARDEN-MIGRATE-01：数据库变更必须纳入 Flyway 版本治理

关联问题：`Q-009`，优先级：P2。

目标行为：

- 引入 Flyway MySQL 支持，把 M1 基线、V2 Agent 结构和本轮 hardening 增量纳入不可变版本脚本。
- 新环境从空库依次执行 `V1` M1、`V2` Agent、`V3` hardening 字段、`V3.1` visibility 数据回填、`V3.2` context version 回填、`V4` Outbox；后续脚本只追加，不修改已发布校验和。
- V3 为 `video_analysis_task` 增加可空 `context_version`；V3.2 Java migration 对当前实际持久化的 Context segments 使用固定算法 `SHA-256("legacy-context-v1|" + 按 segment_index 排序的 "index:contextHash" 列表)` 计算稳定版本，无 Context 时保持 null。不得以可能属于旧一轮 Context 的 `agent_run.context_version` 代替当前集合；回填算法和测试 fixture 必须固化，后续不得静默改写历史版本。
- 已完整执行 V2 且不存在 `flyway_schema_history` 的环境，先运行只读 preflight；结构与 V2 清单完全一致时 baseline 到版本 2，再执行 V3/V4。
- 纯 M1 环境经 preflight 确认后 baseline 到版本 1，再执行 V2–V4；空库才从 V1 开始执行，禁止对已有 M1 表重复运行 V1。
- 检测到“部分 V2”或字段类型/索引不一致时启动失败并输出差异，不自动 baseline、不继续迁移。
- Compose 不得同时通过 MySQL initdb 挂载和应用 Flyway 重复执行同一脚本。
- API 使用自定义 `FlywayMigrationStrategy` 作为唯一迁移编排入口，并在 preflight/baseline/migrate 全过程持有数据库级 bootstrap advisory lock，超时则启动失败，避免多个 API 首次启动竞态。不存在 history 时先关闭自动 migrate，读取 schema metadata 执行只读 preflight，再根据分类执行“空库 migrate”“纯 M1 baselineVersion=1 后 migrate”或“完整 V2 baselineVersion=2 后 migrate”；任何未知分类在调用 baseline/migrate 前失败。已存在 `flyway_schema_history` 时必须先 `validate` 已应用版本和 checksum，再执行 pending migrate，validate 失败不得自动 repair。禁止依赖一个固定的 `baseline-on-migrate` 配置同时处理 M1 和 V2。
- Flyway 只由 API 执行，Worker 显式禁用 Flyway。API 增加不依赖外部公开端口的健康端点和容器 healthcheck，只有 migration 成功且应用就绪才返回 healthy；readiness 不得因 RabbitMQ 暂时离线而变为 DOWN，否则会破坏“MQ 中断时 API 仍接受 Outbox”的保证。Worker 必须等待 API healthy 后启动，确保迁移失败前不消费业务消息。

可观察结果：空库、纯 M1、完整 V2 三种受支持状态均得到相同 V4 schema；重复启动不会出现 duplicate column。

失败行为：未知或部分迁移状态 fail-fast，数据库不执行破坏性回滚；应用回滚不得越过阶段 A 安全下限，若没有兼容安全构建则保持服务下线/阻断受影响接口而不是恢复脆弱基线。

### REQ-HARDEN-DEPLOY-01：Compose 必须区分本地演示与生产部署边界

关联问题：`Q-012`，优先级：P2。

目标行为：

- `docker-compose.yml` 明确标注 local-only，宿主端口默认绑定 `127.0.0.1`。
- 提供 production overlay；生产仅按需要暴露 Web/API，MySQL、Redis、RabbitMQ、MinIO 和管理控制台只在内部网络可见。由于 Compose 合并默认会保留基础文件 ports，overlay 必须使用经最低版本检查支持的 `!reset []`/`!override` 明确清空基础设施端口，或采用不加载 local ports 文件的等价分层；仅在 overlay 中省略 `ports` 不算满足要求。
- production 不允许数据库、RabbitMQ、MinIO、Redis 或 JWT 使用仓库默认值；overlay 使用 `${VAR:?message}` 必填插值，应用侧 production profile 和发布校验脚本同时执行 fail-fast：JWT secret 至少 32 字节，其余密码/secret 至少 16 字符，拒绝仓库已知默认值；数据库应用用户名不得为 root，RabbitMQ 用户不得为 guest，MinIO access key 不得为 minioadmin。
- production Redis 必须启用认证；API、Worker 增加 `spring.data.redis.password` 环境变量映射，Redis 启动命令和 healthcheck 使用同一 secret。RabbitMQ、MySQL、MinIO 的 healthcheck 同样不得依赖仓库弱默认值。
- local 可以保留可复现默认值，但 README 必须说明不得直接用于公网部署。
- Compose service 镜像以及 API/Worker/Web Dockerfile 的所有 `FROM` 基础镜像均使用精确版本或已验证 digest，禁止 `latest` 和浮动 major/minor 标签；更新 digest 时记录验证日期和来源版本。
- Flyway 迁移、API、Web、Worker 的启动依赖必须保证迁移成功后才开放业务流量和消费者；API 不得以 RabbitMQ `service_healthy` 作为启动前置，确保 MQ 冷启动故障时仍能接收并提交 Outbox。

可观察结果：local 一键启动仍可使用；production 配置在缺少 secret 时无法启动，且宿主机看不到内部基础设施端口。

失败行为：配置不完整时 fail-fast，不回退到弱默认值。

## 7. 验收门禁

### 7.1 自动化门禁

- 后端：先执行 Docker 可用性预检，再运行 `mvn clean test`；发布 profile 下 Testcontainers 禁止 `disabledWithoutDocker`，并解析 Surefire/Failsafe XML，任一基础设施测试 skipped 或未发现均令门禁失败。
- 前端：`npm ci`、`npm run test`、`npm run typecheck`、`npm run build`；浏览器 E2E 固定使用 Playwright，提供 `npm run test:e2e`，不得以 Vitest 组件测试替代。
- Compose：local 与 production 配置均执行 `docker compose ... config --quiet`；production 缺失 secret 的负向检查必须失败。发布脚本不得把插值后的完整 Compose 配置或 secret 输出到 CI 日志。
- 数据库：实际加载生产 Flyway 脚本和 Mapper，不允许只用手写近似测试表代替。
- 浏览器：Playwright 在由专用测试 Compose 启动的确定性 local/mock 环境中验证注册、登录、上传、自动刷新、轮询终止、失败恢复和双用户越权；E2E 命令、数据初始化和清理方式必须可重复执行。

### 7.2 发布阻断条件

出现以下任一情况不得宣布完成：

- 任一 P0/P1 对应验收用例未通过。
- 仍存在不校验 owner/version 的 Worker 终态写入。
- 仍存在只做事务外所有权检查、但没有原子 fencing 的旁表写入。
- RabbitMQ 停止再恢复后，任务不能自动继续。
- 普通上传错误 MD5 可以进入正式对象或数据库。
- Flyway 对完整 V2 环境不能安全 baseline，或部分 V2 环境未能 fail-fast。
- production Compose 仍可使用公开默认 secret 启动。

## 8. 问题—需求—验收追踪矩阵

| 问题 | 需求 | 验收用例 | 预期结果 |
|---|---|---|---|
| Q-001 | REQ-HARDEN-SEC-01 | AT-001-A 不同/相同 file 双用户、ID 冲突和 CAS；AT-001-B retry 事务 Outbox | 他人 videoId 403；同 file 各自 videoId 可用；授权 retry 原子写事件 |
| Q-002 | REQ-HARDEN-SEC-02 | AT-002 同文件双用户访问默认、custom、force Run；历史默认/force 回填 | 默认可复用，custom/force 只对创建用户可见，历史 force 不被公开 |
| Q-003 | REQ-HARDEN-LEASE-01 | AT-003 处理超过两倍租期；旧 Worker 在检查后、写入前失租并晚完成 | 正常续租；失租 Worker 对主表和所有旁表写入数均为 0 |
| Q-004 | REQ-HARDEN-MQ-01 | AT-004 DB 提交后停止 RabbitMQ再恢复；不可路由返回、重复与顺序 | Outbox 保留并自动发布；不可路由不标成功；任务最终继续 |
| Q-005 | REQ-HARDEN-UPLOAD-01 | AT-005 错误 MD5、并发同 MD5、长 copy、DB 失败和 staging/final orphan | 无错误去重、无锁过期覆盖、无无主正式对象 |
| Q-006 | REQ-HARDEN-CLEAN-01 | AT-006 过期三状态/历史 ABANDONED、150 条、FAILED/CLEANING 接管、越界路径 | 可领取项单轮处理；失败/崩溃可重试且不热循环；只删可信路径 |
| Q-007 | REQ-HARDEN-AUTH-01 | AT-007 三个并发 401 和 refresh 失败 | 成功时只刷新一次并重放；失败时只跳转一次 |
| Q-008 | REQ-HARDEN-COMPAT-01 | AT-008 复杂关键词、V2 章节、空/非法 JSON | 正确映射；非法字段降级但接口不 500 |
| Q-009 | REQ-HARDEN-MIGRATE-01 | AT-009 空库、纯 M1、完整 V2、部分 V2；重复启动 | 前三者到同一 V4；部分 V2 在写 schema 前 fail-fast |
| Q-010 | REQ-HARDEN-WEB-01 | AT-010 慢请求、终态、Parse Task contextVersion 不变/变化 | 无重叠；终态停止；版本不变不拉 Context |
| Q-011 | REQ-HARDEN-ONBOARD-01 | AT-011-A 空卷 HTTP/组件注册；AT-011-B 浏览器注册到工作台 | local 全流程可完成，生产不泄露验证码 |
| Q-012 | REQ-HARDEN-DEPLOY-01 | AT-012 local/prod Compose 正反向配置、Redis 认证、镜像固定 | local 可启动；prod 缺 secret 失败且内部端口不暴露 |
