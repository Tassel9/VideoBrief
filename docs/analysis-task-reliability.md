# 视频分析任务可靠性

提交接口先把任务写入 MySQL，再向 RocketMQ 发送同一 taskId，返回 202。调用方按 taskId 查询进度和结果，视频解析与模型调用在消费线程执行。

首次 MQ 发送使用 `ANALYSIS_INITIAL_SEND_TIMEOUT_MS`，默认 800 ms。发送超时仍返回 202，由补投扫描处理。单实例的新任务入口默认允许 48 个未结束任务，可用 `ANALYSIS_MAX_OUTSTANDING` 配置。容量已满时新任务返回 429，重复提交沿用 409 并接回已有进度。

## 部署和执行边界

同一消费组运行一个 Java 进程，支持多个消费线程。部署时先停止旧进程，再启动新进程。MySQL 的 active_key 唯一索引约束同一媒体、目标和模式的活跃任务。消费者按状态和 execution_version 原子领取任务。

## 内容复用

ASR/OCR 按视频哈希和解析配置版本复用。最终报告在此前提上还匹配目标和模式，来源是已完成任务自己的结果快照。分片上传在合并时流式计算哈希，消费时读取已保存的哈希。

缓存未命中时，消费者在本进程原子登记一个处理者。其余任务写入 `WAITING_REUSE` 后立即确认消息并释放消费线程，保留原来的业务执行次数。处理者退出后，现有补投扫描器唤醒等待任务。已有结果时直接复用，缺少结果时由下一次消费登记新的处理者。重启后进程内登记为空，补投扫描器也会唤醒上一次留下的等待任务。

修改模型、Prompt 或解析参数时，更新 `ANALYSIS_REUSE_PROFILE_VERSION`，例如从 `v1` 改为 `v2`。新版本使用独立的复用键和 Checkpoint。已完成任务的历史结果继续从自己的 `result_json` 读取。

默认通过进程内原子操作抢占。设置 `ANALYSIS_REUSE_COORDINATOR=redisson` 时，报告和素材按各自复用键加 Redis 短锁，事务提交领跑标记后释放锁。等待任务继续由原扫描器调度，部署方式仍为单实例。联调时可通过 `-Danalysis.reuse.coordinator=redisson` 选择相同策略。

真实中间件专项用例 `AnalysisReuseBrokerTest` 覆盖同内容并发、失败接棒、跨目标复用和热点视频对其他任务的影响。它使用真实任务和 Checkpoint 数据库、Redis 缓存及 RocketMQ，仅用测试替身控制 ASR/OCR 和 Agent 耗时。在独立测试中间件中运行，测试会创建临时数据库和 Topic。默认连接本机 MySQL 23367、Redis 26387 和 RocketMQ NameServer 25176，MySQL 密码从 `DOVIDEO_REUSE_TEST_MYSQL_PASSWORD` 读取。

```powershell
mvn "-Danalysis.reuse.integration=true" "-Dtest=AnalysisReuseBrokerTest" test
```

新建视频上下文支持时长可读取且不超过 600 秒的视频，需要 ffmpeg、ffprobe 和 OCR 命令。已有上下文和结果可以复用。

每次业务执行的协作式总预算默认 15 分钟，解析分支默认 10 分钟，MQ 消费超时默认 20 分钟。超出告警阈值的在途任务继续由原消费者负责。进程崩溃时，在途的外部模型调用可能在恢复后重复发生。

## 状态和重试

| 状态 | 含义及后续处理 |
| --- | --- |
| PENDING | 等待首次发送、投递补偿、配额恢复或重启后续跑 |
| QUEUED | 消息已发送，等待消费 |
| RUNNING | 消费者领取成功，持有本轮执行版本 |
| RETRYING | 本次执行异常，等待 MQ 原生重投 |
| WAITING_REUSE | 相同内容正在处理，本任务等待复用或接续 |
| SUCCESS | 最终 AgentState 已保存至本任务的 result_json |
| FAILED | 已记录失败，可查询原因并按需人工处理 |

- **投递补偿**。定时器扫描到期的 PENDING，默认最多发送 5 次，按 30/60/120/240/300 秒退避。同一轮发送的确认和失败回写都匹配执行版本及投递次数，延迟返回的发送结果不会覆盖后续调度。
- **任务领取**。消费者用一条条件 UPDATE 匹配 taskId、旧版本和可领取状态，同时置为 RUNNING 并递增版本。更新一行的消费者取得执行权。业务尝试最多 3 次，重启保留累计次数。
- **模型配额延期**。本地 RPM 或 TPM 拒绝时，任务退回本次执行计数并写入等待所需的 Token 估算。专用扫描按任务 ID 读取队首，结合预计的额度释放时间、当前消费线程和已补投未领取任务，小批量补投。实际模型调用时再次原子检查配额。补投发送异常继续走原有投递补偿；模型执行池繁忙沿用一分钟退避。等待任务与估算保存在 MySQL，进程重启后重新评估额度。
- **结果写入**。写 Agent 检查点、媒体摘要和任务终态时，在同一短事务内核验 RUNNING 和执行版本并锁定任务行。完成校验后再写对应业务表。ASR、OCR、模型推理在这些事务之外执行。
- **状态补写**。若业务已完成或已判定失败，但数据库提交失败，当前进程按 taskId 和版本暂存结果或异常。定时器或后续投递可补写相同版本。重试、配额延期的状态写入失败也按同一版本补偿。失败台账与 FAILED 状态在同一事务提交。

## 启动恢复和结果归属

消费者启动前，AnalysisTaskRecoveryService 将遗留 RUNNING、RETRYING 转回 PENDING，递增执行版本，使旧执行的后续写入失效。新一轮投递从零计数，累计业务执行次数保留。QUEUED 由原 Broker 交付，定时器扫描到期 PENDING。重新领取后，消费者从数据库读取已提交的 Checkpoint，避免 Redis 中的旧修订结果影响续跑。

新修订创建新 taskId，完整修订参数快照和新任务在同一事务提交。人工重放从原任务读取参数，不取后来修订覆盖的共享参数。
消费时先应用本次暂存修订，再检查最终 Checkpoint：

1. 应用前中断：旧结果不能用于认定新修订完成；下一次先清理旧目标 Checkpoint。
2. 应用后中断：沿用已应用标记，保留本次已生成的计划和结果。
3. 最终 Checkpoint 已生成、任务终态尚未提交：重投复用最终结果，不再调用模型。
4. SUCCESS 提交：将 AgentState 保存到本任务 result_json，并在同一事务清理修订标记。

查询已完成任务读取自己的 result_json，不根据共享的 mediaId/goal/mode Checkpoint 推断任务归属。
终态写入失败时保留恢复机会，不把已经生成最终结果的任务改成业务失败。

## 接口和输入完整性

所有路由默认经过鉴权，仅登录、注册、健康检查和错误入口公开。RAG 和显式启用的旧调试接口从服务端会话获取 userId，忽略客户端伪造的身份字段。
旧调试接口默认关闭；任意视频 URL 导入在后端拒绝处理，前端入口同时禁用。尚未实现可验证的下载链路出口控制，不提供重新启用 URL 导入的配置开关。

ASR 只要有分片发生异常，整条转写不会以部分成功返回，最终失败原因保留缺失时间段。允许的单路降级、OCR 缺片、证据图片保存失败会记入 VideoContext.warnings，
经过内容复用和检索后继续保留，并按 taskId 保存到最终结果、展示在报告和 SSE 中。Critic 通过不会隐藏输入缺失提示。
旧 Checkpoint JSON 未包含 warnings 时仍可读取；旧缓存里过去未记录的缺失无法事后推断。

## API

- 原 /analysis/ai 和 /analysis/agent-revise 保持请求和 202 响应习惯。数据库已接单而 Broker 发送失败时仍返回受理，随后补投。
- 原 /analysis/analysis-status 增加可选 taskId，优先显示最近一次持久化任务；没有任务记录的历史结果继续兼容。
- GET /analysis/task?taskId=... 返回状态、执行/发送次数、最近错误和起止时间。按关联视频验证登录用户归属。
- SSE 沿用原机制；重连时初始状态读取 MySQL，Checkpoint 用于阶段细节。连接绑定 taskId，忽略其他任务延迟到达的终态事件。
- 失败台账保留原入口，新增 task_id 关联；人工重放创建新的持久化任务，不覆盖历史失败任务。
- 原 /debug/ai 同样通过持久化提交入口，不另建一条绕过任务记录的发送路径。

## 配置

application.properties 与 .env.example 提供 ANALYSIS_MAX_DISPATCHES、ANALYSIS_DISPATCH_RETRY_SECONDS、
ANALYSIS_MAX_VIDEO_SECONDS、ANALYSIS_CONTEXT_TIMEOUT_SECONDS、ANALYSIS_MAX_DURATION_MS、
ANALYSIS_CONSUME_TIMEOUT_MINUTES，配额等待队列的扫描周期通过 ANALYSIS_QUOTA_SCAN_INTERVAL_MS 设置，默认 2000 毫秒。Flyway V4 建立任务表，V5 增加 execution_version，V6 增加配额估算列和索引。

## 验证方法和证据范围

在 server 目录使用 JDK 21 运行：

    mvn -B -ntp test

新增测试直接执行 MyBatis SQL 和事务，使用 H2 MySQL 模式；MQ、Redis 和模型调用使用可控替身。
模拟进程崩溃通过 Error 中断当前消费，再创建新消费者、执行启动恢复；这不是操作系统 kill 后的实测。

2026-11-21 使用 JDK 21 执行 `mvn -o "-Danalysis.load=true" package`，后端 102 项测试全部通过，包含混合流量模拟。

AnalysisExecutionVersionTest 使用 16 个线程同时领取同一任务，并验证过期版本的写入与延迟投递确认。AnalysisTaskRecoveryTest 模拟首次投递失败，驱动定时补投和消费直至 SUCCESS。

测试涵盖唯一约束、生产者/消费者状态竞态、事务回滚、有限补投、重复消费、同进程遗留 RUNNING、
中断恢复、结果生成后终态写入失败、新修订与旧结果隔离、超时配置及运行中只告警。

真实 MySQL 迁移、Broker 消费超时重投、Redis 锁过期及操作系统进程重启仍需在隔离环境联调。
本次本地 Docker 引擎未启动，不能把上述自动化测试写成这些真实场景已经通过。

2026-11-09 本地结果：JDK 21 下 mvn package 成功，后端 50 项测试全部通过（含本次新增 26 项）；
前端 npm test 的 2 项现有测试全部通过。没有执行付费模型请求或真实视频端到端压测。

2026-11-09 后续漏洞修复验证：后端累计 75 项测试全部通过，本轮新增 25 项；mvn package 成功。
前端 npm test 的 2 项测试及 npm run build 均通过。新增验证包括：

- EndpointSecurityTest：真实 MVC 拦截器配置下的匿名访问、伪造用户、RAG 配额、跨域、默认关闭调试路由，以及后端拒绝任意 URL 导入。
- TaskTerminalConfirmationTest：模拟最后一次投递后不再补发消息，仅补写已知成功或失败终态；验证正在执行的任务不会被核对器接管、事务回滚不会丢失待确认项、失败台账不会独立提交。
- AnalysisCompletenessTest：ASR 缺片明确失败、缺失时间段可追踪、允许的降级携带告警、Critic 通过仍显示输入缺失，以及旧 JSON 的兼容读取。

上述状态与事务验证使用 H2 和受控依赖替身，没有宣称真实 Broker 的 DLQ、系统级进程重启或模型质量已经验收。

## 构建兼容修复

改动前构建已因缺失腾讯 ASR SDK 失败。继续编译后还发现既有 MediaFile 缺少 RAG 字段、DeepSeekUtils
缺少旧调用入口，以及调试接口/控制器测试仍引用旧方法。本次仅补齐兼容，不新增这些业务能力。

### 单实例并发调度验证

视频任务在 RocketMQ 消费线程内同步执行，`ANALYSIS_TASK_WORKERS` 同时设置消费线程下限和上限，默认 4。在线追问和证据搜索使用独立的 `interactiveExecutor`，通过 `ANALYSIS_INTERACTIVE_WORKERS` 和 `ANALYSIS_INTERACTIVE_QUEUE_CAPACITY` 配置。异步转写和索引使用后台线程池。执行模型调用仍共享模型池及 RPM/TPM 配额。

在 server 目录执行 `mvn "-Danalysis.load=true" "-Dtest=AnalysisConcurrencyLoadTest" test` 可复现混合流量测试。每轮提交 24 个模拟视频、48 个模拟索引任务和 32 次追问。在 2、4、8 个视频 worker 下分别按共享、隔离、隔离、共享的顺序测试。日志输出模拟视频完成速率，以及视频完成、追问排队、追问完成的 P95。测试经过实际的追问控制器和 Spring 线程池，消费调度由本地 worker 模拟，ASR、OCR、索引与模型用固定耗时模拟。
