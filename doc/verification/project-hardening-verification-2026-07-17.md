# VideoBrief 项目加固验证报告（2026-07-17）

> 主题：`project-hardening`
> 验证时间：2026-07-18 01:24–01:30（Asia/Hong_Kong）
> 实施起点：`main` / `7cd7064`
> 结论：问题报告中的 Q-001 至 Q-012 已关闭，本地加固门禁通过；真实模型与固定环境性能基准仍属于 V2 外部门禁，不由 Mock 结果替代。

## 1. 总门禁结果

执行命令：

```powershell
$env:JAVA_HOME='C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
.\scripts\verify-hardening.ps1
```

最终退出码为 `0`，脚本输出 `VideoBrief hardening verification passed.`。

| 门禁 | 结果 | 证据 |
|---|---|---|
| Maven 干净构建与测试 | 通过 | 38 个 Surefire suite、103 tests、0 failure、0 error、0 skipped；报告位于各模块 `target/surefire-reports` |
| Flyway 真实 MySQL | 通过 | `HardeningMigrationIntegrationTest` 6 tests；空库、纯 M1、完整 V2、已有 history、部分/漂移 V2 fail-fast、双 API 并发 bootstrap |
| 生产基础设施 | 通过 | MySQL、Redis、RabbitMQ、MinIO Testcontainers；`InfrastructureRecoveryTest` 4 tests 及上传/迁移关键套件全部 0 skipped |
| 前端单元测试 | 通过 | 5 个 Vitest 文件、13 tests |
| TypeScript / Vite | 通过 | `npm run typecheck`、`npm run build` |
| local/test Compose | 通过 | `docker compose ... config --quiet` |
| production Compose | 通过 | 强凭据正向检查成功；清空全部必填 secret 后负向检查按预期失败 |
| 空库 HTTP 冒烟 | 通过 | `scripts/smoke-registration.ps1`；隔离 project/动态端口/新卷下验证码、注册、登录成功 |
| 浏览器 E2E | 通过 | Playwright Chromium：注册登录/真实 refresh；上传、双用户 403、失败恢复、失败与成功终态停止轮询，2/2 passed |

总门禁会显式解析五份关键基础设施测试 XML（迁移、清理 Mapper、上传 reservation、MinIO orphan、生产恢复）；测试未发现、`tests=0` 或出现 skipped 时即失败，不能仅凭 Maven 退出码放行。统一脚本本轮退出码为 `0`，总耗时 329.5 秒。

## 2. 问题追踪与验收证据

| 问题 | 需求 | 主要实现 | 验收测试/脚本 | 结论 |
|---|---|---|---|---|
| Q-001 | REQ-HARDEN-SEC-01 | 旧 `/status`、`/retry` 统一把 id 解释为 `user_video.id`；404/403/409；重试 CAS + Outbox | `VideoStatusServiceTest`：missing、other user、same file owners、CAS success/conflict | 通过 |
| Q-002 | REQ-HARDEN-SEC-02 | `agent_run.visibility`；默认非 force 可全局复用，custom/force 使用含 userId 的私有 key | `AgentRequestKeyPolicyTest`；`AgentAnalysisServiceTest.privateRunCannotBeReadByAnotherOwnerOfSameFile`、`globalDefaultRunCanBeReadByAnotherOwnerOfSameFile` | 通过 |
| Q-003 | REQ-HARDEN-LEASE-01 | Parse/Agent 按 lease/3 心跳；owner + version + 未过期条件 fencing；失租停止写入 | `LeaseTokenTest`；`InfrastructureRecoveryTest.productionMapperRejectsOldWorkerAfterLeaseTakeover`；`AgentWorkflowRecoveryTest` | 通过 |
| Q-004 | REQ-HARDEN-MQ-01 | V4 `message_outbox`；业务事务内入队；confirm/return 发布、补偿、重放和保留；旧 Long 兼容 | `OutboxPublisherIntegrationTest` 4 tests（ACK/NACK/return/timeout）；`OutboxCompensationJobTest` 2 tests；`InfrastructureRecoveryTest` 真实 RabbitMQ/生产 Mapper | 通过 |
| Q-005 | REQ-HARDEN-UPLOAD-01 | 服务端流式复算完整 MD5、FFprobe、随机本地/MinIO staging、锁内二次去重、失败清理 | `VideoUploadIntegrityTest`；`VideoMediaValidatorTest`；`UploadReservationFilterIntegrationTest`；`UploadOrphanCleanupIntegrationTest.sameMd5RedisLockSerializesConcurrentCommitSections` | 通过 |
| Q-006 | REQ-HARDEN-CLEAN-01 | UPLOADING/FAILED/MERGING 可领取清理；Redis、本地分片/merge、普通上传 staging/final orphan 回收；lease/version CAS、分页与退避 | `UploadCleanupJobTest` 4 tests；`UploadCleanupMapperIntegrationTest`；`UploadOrphanCleanupIntegrationTest` 真实 MinIO/Redis 2 tests；历史 ABANDONED 回填 | 通过 |
| Q-007 | REQ-HARDEN-AUTH-01 | Axios refresh 单飞、失败统一清理、重放覆盖 Authorization；JSON 401 | `auth-refresh.test.ts`：三个并发成功/失败后复位；`AuthenticationEntryPointTest`；Playwright 真实短 TTL refresh | 通过 |
| Q-008 | REQ-HARDEN-COMPAT-01 | Jackson 解析关键词和 V2 chapters，毫秒转秒，单字段坏数据降级 | `VideoContentCompatibilityTest` 2 tests | 通过 |
| Q-009 | REQ-HARDEN-MIGRATE-01 | Flyway V1/V2/V3/V3.1/V3.2/V4；advisory lock + 精确 schema preflight；部分迁移拒绝继续 | `HardeningMigrationIntegrationTest` 6 tests，真实 MySQL Testcontainer | 通过 |
| Q-010 | REQ-HARDEN-WEB-01 | await 后递归轮询、终态停止、单 timer/AbortController；Context 首次就绪或版本变化时加载 | `polling.test.ts`；`VideoView.test.ts` 慢请求不重叠/卸载中止/终态；Playwright 两类终态各观察 5 秒无新状态请求 | 通过 |
| Q-011 | REQ-HARDEN-ONBOARD-01 | 注册/验证码页面；local-only Mock；production 无明文验证码/无 Mock sender | `RegisterView.test.ts` 成功/失败/无 mockCode；`SmsProfileIsolationTest`；隔离 smoke；Playwright onboarding | 通过 |
| Q-012 | REQ-HARDEN-DEPLOY-01 | local 仅绑定 127.0.0.1；production 清除基础设施宿主端口、强 secret、production profile、固定镜像版本 | `ProductionSecurityValidatorTest`；`validate-production-env.ps1 -ComposeCheck`；总门禁 production 正/负检查 | 通过 |

## 3. 数据库与消息兼容结论

- 空库由 Flyway 依次执行 V1–V4；完整 V2 库经只读 preflight 后 baseline 到 2，再执行 V3–V4。
- 部分 V2 或未知漂移库在 schema 写入前失败，不尝试自动猜测或破坏性修复。
- `VideoParseRequestedV2.idempotencyKey` 与 `AgentRunMessage.eventKey` 承载稳定事件键；消费者仍接受旧 Long taskId 和缺少 eventKey 的历史消息。
- 默认 Run 才允许同文件跨用户复用；PRIVATE Run 的查询、产物和恢复均要求请求用户一致。

## 4. 部署与回滚候选

完整门禁通过后固定了本地内容寻址候选：

| 镜像 | 本地标签 | SHA-256 image ID |
|---|---|---|
| API | `videobrief-api:hardening-2026-07-17` | `sha256:0ca1601221f0a1bea3b03db345333f261be0b5fe16395ca1a16916e0aef7c72c` |
| Worker | `videobrief-worker:hardening-2026-07-17` | `sha256:0d355fa81f625e919e649eaaeaca1a42b1374e5d0ce70587f4732ffaf836dd00` |
| Web | `videobrief-web:hardening-2026-07-17` | `sha256:baeba0df3028d61fb60235020678675c47871074a4b5bdb9070809394937e427` |

这些 ID 可用于本机回滚和复核；若正式部署使用镜像仓库，仍应推送后记录 registry digest，禁止仅依赖可变标签。

## 5. 独立外部门禁

以下项目未被本轮加固门禁伪报为已完成：

- 三套真实 Transcription/Vision/Chat API 的小视频冒烟，需要用户提供有效密钥。
- 固定供应商、模型、硬件和样本下的 10/30/60 分钟 p50/p95 性能基准。
- 真实供应商 20 次/模态故障注入矩阵。

这些项目不影响 Q-001 至 Q-012 的本地工程修复结论，但仍是切换真实模型生产流量前的独立验收项。
