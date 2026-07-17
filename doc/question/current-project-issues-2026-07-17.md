# VideoBrief 当前问题排查报告

> 排查日期：2026-07-17
> 排查基线：`main` / `f1a32ce`
> 排查范围：后端 API、上传链路、RabbitMQ 消费链路、Worker 租约与恢复、V2 Agent 权限、数据库脚本、Vue 演示端、Compose 配置及现有测试。

> 后续状态：本报告保留为基线快照。Q-001 至 Q-012 已在 `project-hardening` 批次关闭，并于 2026-07-18 通过统一门禁；需求、实施状态和逐项验证分别见 `doc/requirements/project-hardening-requirements-2026-07-17.md`、`doc/plans/project-hardening-plan-2026-07-17.md`、`doc/verification/project-hardening-verification-2026-07-17.md`。

## 1. 结论摘要

当前项目可以编译，现有后端单元/集成测试和前端构建能够通过，但仍存在会影响权限隔离、任务可靠性、长视频并发安全和数据完整性的实质问题。

本轮确认的问题共 12 项：

| 级别 | 数量 | 说明 |
|---|---:|---|
| P0 | 1 | 已登录用户可读取、重试其他用户的视频解析任务 |
| P1 | 6 | V2 自定义分析越权、租约过期并发执行、消息丢失后任务永久卡住、普通上传内容完整性、临时文件泄漏、已有用户无法自动续期 |
| P2 | 5 | 旧摘要接口结果不完整、迁移脚本不可重复执行、前端持续全量轮询、全新环境无法从页面完成首次注册、默认 Compose 配置缺少部署安全边界 |

建议优先顺序：`Q-001 -> Q-002 -> Q-003 -> Q-004 -> Q-005 -> Q-006 -> Q-007 -> 其余问题`。

## 2. 已执行验证

| 检查项 | 当前结果 |
|---|---|
| `mvn test`（JDK 17） | 通过；共发现 57 个测试，其中 54 个执行成功，3 个 Testcontainers 测试因 Docker 不可用而跳过 |
| `npm ci` | 通过；npm 报告 0 个已知漏洞 |
| `npm test` | 通过；1 个测试文件、2 个测试 |
| `npm run build` | TypeScript 检查和 Vite 生产构建通过 |
| `docker compose config --quiet` | 通过 |
| Compose 运行态复测 | 未执行；本机 `dockerDesktopLinuxEngine` 未运行 |
| Git 工作区 | 排查开始前为干净状态 |

自动化测试通过不代表下述问题不存在。当前测试没有覆盖旧状态控制器权限、同文件不同用户的自定义 Agent Run 隔离、超过 120 秒的租约续期、消息发布失败补偿、普通上传服务端 MD5 复算和过期分片目录清理。

## 3. 已确认问题

### Q-001 [P0] 旧 `/status` 与 `/retry` 接口可越权读取和修改其他用户任务

**证据**

- `video-brief-api/src/main/java/com/videobrief/api/controller/VideoStatusController.java:30-39` 直接按路径 `id` 查询 `video_analysis_task.id`，失败后再全表查询并匹配 `user_video_id`。
- `VideoStatusController.java:55-82` 虽然取得了 `userId`，但后续完全没有使用，没有查询 `user_video.user_id`。
- `README.md:70` 声称所有视频查询都会校验 `user_video` 归属，和实际代码不一致。

**影响**

任意已登录用户只要枚举递增 ID，就能：

1. 查看其他用户任务的状态、处理步骤、失败原因和重试次数；
2. 将其他用户的 `FAILED` 任务重置为 `WAITING` 并重新投递；
3. 在任务 ID 与用户视频 ID 碰巧相同时读到错误任务。

该控制器还通过 `selectList(null)` 把整张任务表加载到内存，数据量增长后会形成明显性能问题。

**建议**

- 删除“先按任务主键、再全表扫描”的二义性逻辑；路径 `id` 统一定义为 `user_video.id`。
- 在 Service 层通过 `user_video.id + currentUserId` 校验归属，再按 `user_video_id` 精确查询任务。
- 重试使用带状态和版本号的 CAS，并在权限校验通过后投递消息。
- 增加两个用户交叉访问 `/status`、`/retry` 的 MockMvc 回归测试。

### Q-002 [P1] 同一文件的不同用户可读取或重试对方的自定义 V2 分析

**证据**

- `video-brief-service/src/main/java/com/videobrief/service/AgentAnalysisService.java:54-58` 已经区分默认全局分析和 `USER:{userId}` 自定义分析。
- `AgentAnalysisService.java:65-69` 在 `agent_run` 中保存了 `user_video_id` 和 `request_user_id`。
- 但 `AgentAnalysisService.java:153-157` 的 `requireRun` 只验证当前用户拥有相同 `file_id`，没有验证 `run.request_user_id` 或分析可见性。

**影响**

当用户 A、B 因 MD5 去重而拥有同一个 `file_object` 时，B 只要猜到 A 的 `runId`，就可以读取 A 自定义目标产生的状态和结构化产物，也可以触发 A 的失败运行恢复。自定义 goal 及其产物可能包含用户私有意图，不应因底层文件相同而自动共享。

**建议**

- 为 `agent_run` 增加显式 `visibility`（例如 `GLOBAL_DEFAULT`、`PRIVATE`）。
- 默认产物仅在 `GLOBAL_DEFAULT` 下允许同文件复用；自定义/force 运行必须要求 `request_user_id == currentUserId`。
- 查询和 retry 使用 `runId + fileId + visibility/requestUserId` 的单条授权查询。
- 增加“同一文件、两个用户、默认运行可复用、自定义运行不可互访”的测试矩阵。

### Q-003 [P1] 120 秒 Worker 租约从不续期，长视频会被重复接管

**证据**

- `video-brief-worker/src/main/java/com/videobrief/worker/service/AnalysisTaskService.java:46-49` 只在开始时领取一次解析租约。
- `video-brief-service/src/main/java/com/videobrief/service/mapper/VideoAnalysisTaskMapper.java:42-47` 虽然定义了 `renewLease`，全项目没有调用它。
- `video-brief-worker/src/main/java/com/videobrief/worker/service/AgentWorkflowService.java:55-58` 同样只领取一次 Agent 租约，`AgentRunMapper` 甚至没有续租方法。
- `video-brief-api/src/main/resources/application.yml` 和 Worker 配置默认租约仅为 120 秒。
- 两个 Mapper 的 `finish`、`updatePhase` 都只按 `id` 更新，没有校验 `lease_owner` 或 `version`。

**影响**

FFmpeg、ASR、OCR 或真实模型调用很容易超过 120 秒。租约过期后，重复消息或重投消息可以由第二个 Worker 重新领取；旧 Worker 仍会继续执行并最终无条件写状态。结果可能包括：

- 同一视频重复执行 FFmpeg/ASR/OCR；
- 重复产生真实模型费用；
- 新旧 Worker 相互覆盖状态、证据和产物；
- 一个已失去租约的旧 Worker 把新 Worker 的结果改成 SUCCESS 或 FAILED。

**建议**

- 在处理期间按 `leaseSeconds / 3` 心跳续租，续租失败立即停止后续写入。
- 所有阶段更新和完成更新都带 `id + lease_owner + version/status` 条件。
- Agent Run 增加等价的 `renewLease`。
- 增加租约过期、旧 Worker 晚完成、新 Worker 已接管的并发回归测试；测试必须调用真实 Mapper，而不是手写近似 SQL。

### Q-004 [P1] MQ 发布失败会留下永久 `WAITING/RETRYING` 任务

**证据**

- `video-brief-service/src/main/java/com/videobrief/service/impl/VideoUploadServiceImpl.java:310-325` 在数据库提交后发送解析消息，但发送失败只记录日志并吞掉异常。
- 全项目唯一 `@Scheduled` 任务是 `UploadCleanupJob`，不存在扫描超时 `WAITING` 任务并重新投递的补偿 Job。
- `video-brief-service/src/main/java/com/videobrief/service/AgentAnalysisService.java:60-62` 发现已有请求时直接返回，不会检查并重新发布未消费的 `WAITING` Run。
- `AgentAnalysisService.java:185-188` 在 Run 入库后直接发布；如果发布失败，数据库中的 Run 已存在，下一次相同请求只会复用它而不会补发。
- V2 retry 先把状态 CAS 成 `WAITING` 再发消息；发消息失败后，retry 接口又只接受 `FAILED/RETRYING`，该 Run 无法再次手动恢复。

**影响**

RabbitMQ 短时不可用、网络抖动或路由错误都可能让数据库记录永久停在 `WAITING` 或 `RETRYING`。前端会持续轮询，但系统没有自动恢复路径；旧 retry 还只接受 `FAILED`。

**建议**

- 首选事务 Outbox：业务事务内写 outbox，独立发布器带 confirm 投递并记录发送状态。
- 至少补充 `WAITING/RETRYING + gmt_modified` 超时扫描、发布确认和幂等补发。
- 对已存在的 `WAITING` Run，不应只返回 reused；应确认消息已发布或触发补偿。
- 覆盖“DB 成功、MQ 失败、MQ 恢复后自动补发”的测试。

### Q-005 [P1] 普通上传信任客户端 MD5，可能产生错误去重和对象覆盖

**证据**

- `VideoUploadServiceImpl.java:68-77` 只校验 MD5 字符串格式，然后直接用客户端 MD5 生成 MinIO object key 并上传。
- `VideoUploadServiceImpl.java:268-295` 没有对输入流复算 MD5，也没有校验文件魔数。
- 上传发生在加锁和数据库事务之前（`VideoUploadServiceImpl.java:75-81`）。并发请求可在同一 object key 上同时写入不同内容。
- 数据库失败时没有调用现有的 `MinioService.delete` 回滚刚上传的对象。
- 普通上传控制器手工构造 DTO，没有触发 DTO 上的 `@Size` 校验；`VideoController.java:57-61` 的重复 setter 不是参数校验。

**影响**

- 客户端错误或伪造 MD5 会让 `file_object.file_md5` 与实际内容不一致，后续秒传复用错误内容。
- 两个并发请求用同一伪造 MD5 上传不同内容时，MinIO 最终对象内容不确定，而数据库只保留一份元数据。
- MinIO 成功、数据库失败会产生无主对象。
- 超长文件名/标题可能绕过 Bean Validation，直到数据库写入时才失败。

分片上传会在合并后复算完整 MD5，问题主要存在于旧普通上传接口 `/api/videos/upload`。

**建议**

- 服务端边上传边计算摘要，结束后必须与客户端 MD5 比对；客户端 MD5 只能用于预检。
- 对媒体文件增加最小魔数/FFprobe 校验。
- 先写临时 object key，校验成功后再原子化登记/复制到内容地址；数据库失败时删除临时对象。
- 对普通上传请求使用真正的 `@Valid` DTO，并统一普通上传与分片上传的校验规则。

### Q-006 [P1] 上传清理任务不删除分片目录，崩溃后的 `MERGING` 会话永不清理

**证据**

- `video-brief-service/src/main/java/com/videobrief/service/config/UploadCleanupJob.java:27-37` 只更新数据库并删除 Redis key，没有删除 `videobrief.upload.temp-dir/{uploadId}`。
- `UploadSessionMapper.java:50-59` 只选择 `UPLOADING` 和 `FAILED`，不包含 `MERGING`。
- `ChunkUploadServiceImpl.java:258` 在合并前把会话改为 `MERGING`。如果进程随后崩溃，该状态没有恢复或清理路径。
- `UploadStorageProperties.cleanupHours` 可配置，但 SQL 固定使用 24 小时；配置项没有参与查询。
- 每天只取一次最多 100 条，不循环处理，积压超过 100 条时会持续滞后。

**影响**

未完成分片和崩溃中的合并会持续占用 API 容器本地磁盘。长时间运行或被恶意创建大量会话时，最终可能耗尽磁盘并影响正常上传。

**建议**

- 清理数据库、Redis 的同时按经过校验的 uploadId 删除对应分片目录和 merge 临时文件。
- 为超时 `MERGING` 增加恢复为 `FAILED` 或安全清理策略。
- 查询使用配置化阈值并循环分页处理，直到本批没有更多记录。
- 增加真实临时目录的清理测试。

### Q-007 [P1] 前端保存 refresh token 但从不刷新，Access Token 到期后会话中断

**证据**

- `video-brief-web/src/stores/auth.ts:13-16` 将 refresh token 保存到 localStorage。
- `video-brief-web/src/api.ts` 没有调用 `/api/user/refresh` 的方法。
- `api.ts:33-38` 收到 401 后直接删除 access/refresh token 并跳到登录页。
- API 默认 access token 有效期 2 小时，refresh token 有效期 7 天。

**影响**

长视频上传、分析或长时间打开详情页时，Access Token 在 2 小时后过期，后续受保护请求会失败；服务端返回 401 时前端直接清空会话并跳转登录。已经下发的 7 天 refresh token 完全没有发挥作用。前端展示的是“支持 refresh token”的半成品状态。

**建议**

- 增加单次刷新队列，多个并发 401 只触发一次 refresh，其余请求等待并重放。
- refresh 失败才清理本地会话。
- 后端考虑 refresh token 轮换和服务端注销；目前页面“退出”只清理浏览器存储，不撤销服务端 token。

### Q-008 [P2] 旧 `/summary` 接口始终丢失章节，关键词 JSON 解析不可靠

**证据**

- `video-brief-service/src/main/java/com/videobrief/service/impl/VideoContentServiceImpl.java:119-128` 的 `parseChapters` 明确是 Mock，始终返回空列表。
- `VideoContentServiceImpl.java:102-116` 通过去引号和逗号切分“解析” JSON，不能正确处理逗号、转义字符或空数组。
- `AgentWorkflowService.java:277-291` 已经把真实章节和关键点以 JSON 写入 `video_summary`。
- README 声称旧 `/summary` 接口继续可用。

**影响**

V2 分析已经产生章节，但旧接口仍返回空章节；关键词文本包含逗号或引号时会被拆坏。依赖旧接口的客户端得到不完整或错误结果。

**建议**

使用项目已有的 Jackson `ObjectMapper` 按明确 DTO 反序列化，并为正常 JSON、空数组、包含逗号/引号、非法历史数据补测试。

### Q-009 [P2] V2 数据库脚本与“可重复执行”说明不一致

**证据**

- `README.md:46` 声称 SQL 均可重复执行。
- `doc/sql/v2-agent-platform.sql:5-13` 对两张旧表直接执行 `ADD COLUMN`，没有存在性判断或版本记录。
- 后续新表使用 `CREATE TABLE IF NOT EXISTS`，但脚本会先在重复列处失败，无法继续到后续语句。

**影响**

已执行过 V2 的环境再次运行脚本会遇到 duplicate column；部分执行过的环境也难以安全恢复。项目没有 Flyway/Liquibase 版本表，运维无法可靠判断数据库处于哪一步。

**建议**

- 引入 Flyway/Liquibase，并把当前脚本拆成有版本、只执行一次的迁移。
- 如果继续手工 SQL，至少使用 `information_schema` 条件过程实现幂等列迁移，并增加从纯 M1、完整 V2、部分 V2 三种状态升级的 MySQL 测试。

### Q-010 [P2] 详情页每 2 秒永久拉取整条 VideoContext

**证据**

- `video-brief-web/src/views/VideoView.vue:19` 定义了 `finished`，但从未使用。
- `VideoView.vue:40-47` 每次 poll 都重新请求视频、Run 和完整 Context。
- `VideoView.vue:60-64` 无论 Run 是否 SUCCESS/FAILED，都每 2 秒继续轮询，且没有请求互斥。
- `video-brief-web/src/api.ts:70-71` 默认把 `endMs` 设为 `Number.MAX_SAFE_INTEGER`，即每次请求全部时间窗口。

**影响**

长视频可能有大量 30 秒窗口。一个已完成详情页仍会每分钟发送约 90 个请求，其中约 30 次传输完整 Context；慢请求超过 2 秒时还会相互重叠。多用户同时打开页面会给 API 和数据库带来持续无意义负载。

**建议**

- 终态后停止高频轮询或降为低频手动刷新。
- Context 只在版本变化时刷新，或按时间范围分页/增量加载。
- 使用单飞锁或 AbortController，禁止同一 poll 重叠。

### Q-011 [P2] 全新 Compose 环境无法从页面完成首次用户创建

**证据**

- `doc/sql/m1-schema.sql` 只建表，不写入演示用户。
- Vue 路由只有登录、工作台和详情页，没有注册/验证码页面。
- `UserServiceImpl.java:63-64` 的验证码仍是 Mock，只输出到 API 日志。
- README 的“一键启动”没有说明如何发送验证码、读取日志验证码并调用注册接口。

**影响**

在干净数据卷执行 `docker compose up -d --build` 后，浏览器只显示登录页，但数据库没有可登录账号。不了解内部接口的使用者无法进入演示端，“一键启动”没有形成可操作闭环。

**建议**

- 二选一：补最小注册/验证码 UI；或在仅开发 profile 下提供明确的演示账号初始化。
- README 给出开发模式注册步骤，并明确 Mock 验证码的获取方式。
- 生产 profile 禁止把验证码写入日志。

### Q-012 [P2] Compose 默认配置只适合本机开发，但没有强制部署边界

**证据**

- Compose 对 MySQL、Redis、RabbitMQ、MinIO 控制台和 API 都直接发布宿主机端口。
- 默认凭据是 `root/root`、`guest/guest`、`minioadmin/minioadmin`，Redis 无密码。
- JWT 在未设置环境变量时使用仓库中公开的固定字符串。
- MinIO 使用未固定版本的 `minio/minio:latest`。

**影响**

如果直接在可被其他机器访问的主机上执行 README 的启动命令，基础设施和签名密钥都使用可预测默认值；`latest` 还会造成不同时间构建结果漂移。该配置可用于本地演示，但不应被误用为部署配置。

**建议**

- 明确标注 Compose 为 local-only，并默认只绑定 `127.0.0.1`，内部组件非必要不发布端口。
- 非 dev profile 缺少强随机密码/JWT secret 时启动失败。
- 固定所有镜像 digest 或精确版本。

## 4. 测试与验证缺口

以下项目本轮没有计为“已确认代码缺陷”，但在发布前仍需关闭：

1. **基础设施测试当前被跳过**：Docker Desktop 引擎未运行，`InfrastructureRecoveryTest` 的 MySQL、Redis、RabbitMQ 3 个测试全部 skipped。
2. **现有基础设施测试没有直接验证生产实现**：MySQL 用例自行创建 `agent_run_test` 并手写近似 SQL，RabbitMQ 用例也自行创建临时拓扑，没有加载生产 Mapper 与 `VideoAnalysisQueueConfig`，因此无法发现 Q-003/Q-004。
3. **真实模型门禁未执行**：三类 OpenAI-compatible API 冒烟、10/30/60 分钟基准和真实供应商故障注入仍未执行；现有文档已经如实标记这一点。
4. **浏览器 E2E 未执行**：前端只有 2 个工具函数测试，没有覆盖登录、首次注册、断点续传、终态停止轮询、401 refresh、失败恢复及跨用户权限。

## 5. 建议的修复批次

### 批次 A：权限和数据隔离

- 修复 Q-001、Q-002。
- 新增所有视频/Run/Artifact/Retry 接口的双用户越权测试。

### 批次 B：异步可靠性

- 修复 Q-003、Q-004。
- 使用真实 Mapper 和生产 RabbitMQ 拓扑验证租约续期、旧 Worker 防写、Outbox/补偿投递。

### 批次 C：上传完整性与资源回收

- 修复 Q-005、Q-006。
- 覆盖错误整文件 MD5、并发同 MD5、MinIO 后 DB 失败、超时 MERGING、超过 100 个过期会话。

### 批次 D：接口、前端与交付基线

- 修复 Q-007 至 Q-012。
- 运行完整 Compose HTTP + 浏览器 E2E，再执行真实模型和长视频基准门禁。
