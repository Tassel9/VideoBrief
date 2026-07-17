# VideoBrief 项目加固验证报告（2026-07-17）

> 主题：`project-hardening`
> 验证时间：2026-07-18 00:10–00:14（Asia/Hong_Kong）
> 基线：`main` / `f1a32ce`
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
| Maven 干净构建与测试 | 通过 | 31 个 Surefire suite、81 tests、0 failure、0 error、0 skipped；报告位于各模块 `target/surefire-reports` |
| Flyway 真实 MySQL | 通过 | `HardeningMigrationIntegrationTest`；空库到 V4、完整 V2 baseline 到 V4、部分 V2 fail-fast |
| 生产 Mapper/Redis/RabbitMQ | 通过 | `InfrastructureRecoveryTest` 3 tests、0 skipped；真实 `VideoAnalysisTaskMapper`、`RedisTokenBucket`、`VideoAnalysisQueueConfig` |
| 前端单元测试 | 通过 | 3 个 Vitest 文件、6 tests |
| TypeScript / Vite | 通过 | `npm run typecheck`、`npm run build` |
| local/test Compose | 通过 | `docker compose ... config --quiet` |
| production Compose | 通过 | 强凭据正向检查成功；清空全部必填 secret 后负向检查按预期失败 |
| 空库 HTTP 冒烟 | 通过 | `scripts/smoke-registration.ps1`；隔离 project/动态端口/新卷下验证码、注册、登录成功 |
| 浏览器 E2E | 通过 | Playwright Chromium：首次注册、登录、真实 Access Token 过期和单飞 refresh，1/1 passed |

总门禁会显式解析两份基础设施测试 XML；测试未发现或出现 skipped 时即失败，不能仅凭 Maven 退出码放行。

## 2. 问题追踪与验收证据

| 问题 | 需求 | 主要实现 | 验收测试/脚本 | 结论 |
|---|---|---|---|---|
| Q-001 | REQ-HARDEN-SEC-01 | 旧 `/status`、`/retry` 统一把 id 解释为 `user_video.id`；404/403/409；重试 CAS + Outbox | `VideoStatusServiceTest`：missing、other user、same file owners、CAS success/conflict | 通过 |
| Q-002 | REQ-HARDEN-SEC-02 | `agent_run.visibility`；默认非 force 可全局复用，custom/force 使用含 userId 的私有 key | `AgentRequestKeyPolicyTest`；`AgentAnalysisServiceTest.privateRunCannotBeReadByAnotherOwnerOfSameFile`、`globalDefaultRunCanBeReadByAnotherOwnerOfSameFile` | 通过 |
| Q-003 | REQ-HARDEN-LEASE-01 | Parse/Agent 按 lease/3 心跳；owner + version + 未过期条件 fencing；失租停止写入 | `LeaseTokenTest`；`InfrastructureRecoveryTest.productionMapperRejectsOldWorkerAfterLeaseTakeover`；`AgentWorkflowRecoveryTest` | 通过 |
| Q-004 | REQ-HARDEN-MQ-01 | V4 `message_outbox`；业务事务内入队；confirm/return 发布、补偿、重放和保留；旧 Long 兼容 | `OutboxServiceTest`；`OutboxPublisherIntegrationTest`；`InfrastructureRecoveryTest.productionRabbitTopologyAndConverterSupportDuplicatesLegacyAndDeadLetter` | 通过 |
| Q-005 | REQ-HARDEN-UPLOAD-01 | 服务端流式复算完整 MD5、FFprobe、随机本地/MinIO staging、锁内二次去重、失败清理 | `VideoUploadServiceTest.shouldRejectWrongContentMd5` 及首次/同用户/跨用户复用用例；API Compose 镜像实际安装 FFprobe | 通过 |
| Q-006 | REQ-HARDEN-CLEAN-01 | UPLOADING/FAILED/MERGING 可领取清理；Redis、本地分片和 merge 文件回收；lease/version CAS、分页循环与退避 | `UploadCleanupJobTest.cleansExpiredMergingSessionFilesRedisAndMarksDone`；Flyway 历史状态回填验证 | 通过 |
| Q-007 | REQ-HARDEN-AUTH-01 | Axios refresh 单飞、失败统一清理、重放覆盖 Authorization；JSON 401 | `auth-refresh.test.ts`；`AuthenticationEntryPointTest`；Playwright 真实短 TTL refresh | 通过 |
| Q-008 | REQ-HARDEN-COMPAT-01 | Jackson 解析关键词和 V2 chapters，毫秒转秒，单字段坏数据降级 | `VideoContentCompatibilityTest` 2 tests | 通过 |
| Q-009 | REQ-HARDEN-MIGRATE-01 | Flyway V1/V2/V3/V3.1/V3.2/V4；advisory lock + schema preflight；部分迁移拒绝继续 | `HardeningMigrationIntegrationTest` 2 tests，真实 MySQL Testcontainer | 通过 |
| Q-010 | REQ-HARDEN-WEB-01 | await 后递归轮询、终态停止、单 timer/AbortController；Context 首次就绪或版本变化时加载 | `polling.test.ts`：terminal、context version、bounded backoff | 通过 |
| Q-011 | REQ-HARDEN-ONBOARD-01 | 注册/验证码页面；local-only Mock；production 无明文验证码/无 Mock sender | `SmsProfileIsolationTest`；`smoke-registration.ps1`；Playwright onboarding | 通过 |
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
| API | `videobrief-api:hardening-2026-07-17` | `sha256:92e3cc9b919135e6c90611d4d30f83b31d165f2480edfded157cb1d6a62633a5` |
| Worker | `videobrief-worker:hardening-2026-07-17` | `sha256:0e2dc2f5c18dcb0d379b26a071140d41f57e58683eedf321c453d5f1e5e6a48e` |
| Web | `videobrief-web:hardening-2026-07-17` | `sha256:6ad475661f84d722a03b851840b796d6274c4696b2e04a5fa4bfa75a8e57c96c` |

这些 ID 可用于本机回滚和复核；若正式部署使用镜像仓库，仍应推送后记录 registry digest，禁止仅依赖可变标签。

## 5. 独立外部门禁

以下项目未被本轮加固门禁伪报为已完成：

- 三套真实 Transcription/Vision/Chat API 的小视频冒烟，需要用户提供有效密钥。
- 固定供应商、模型、硬件和样本下的 10/30/60 分钟 p50/p95 性能基准。
- 真实供应商 20 次/模态故障注入矩阵。

这些项目不影响 Q-001 至 Q-012 的本地工程修复结论，但仍是切换真实模型生产流量前的独立验收项。
