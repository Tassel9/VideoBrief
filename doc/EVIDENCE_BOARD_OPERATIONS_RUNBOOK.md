# EvidenceBoard 多 Agent 协作运维手册

日期：2026-07-28
适用范围：DocFlow 单主机 MySQL 8.4 首发拓扑；开发 Shadow、受控 Canary 与 Enforce 前检查。
当前发布状态：核心工程完成，开发 Compose 默认 Shadow；生产与评测默认 disabled，尚无正式 Shadow/Canary 发布证据。

---

## 1. 组件与权威状态

- `DOCFLOW_MYSQL_*` 指向的 MySQL 是 Run、WorkItem、ProgressLedger、ArtifactRevision、ReviewDecision、Event/Delivery 和 Gate 的权威事实源。
- `agents/harness/runtime.py` 是唯一 Agent Runtime；EvidenceBoard 是其复杂任务 Strategy，必须沿用 Harness 创建的 `run_id` 和 CapabilitySnapshot。
- `agents/coordination/` 实现状态机、Store、claim、事件、Artifact、Review、Coordinator 与恢复；`agents/hitl/` 提供 durable Run/Checkpoint/Gate 和加密物理 ArtifactStore。
- Event/Queue/SSE 只是通知或投影，不得用来覆盖 Board 状态。
- 物理 blob 可用不代表审查通过；review accepted 也不代表已采纳。最终输出只读取 Coordinator 标记为 adopted 的指定 revision。
- 当前 MySQL Store 已通过真实 8.4 round-trip，但首发仍只承诺单主机有限 worker。多主机 Enforce 前必须补跨主机 lease/故障注入证据，不能只凭换库宣称完成。

## 2. Feature mode 与必要配置

| Mode | 行为 | 当前建议 |
|---|---|---|
| `disabled` | 不创建 EvidenceBoard 协作状态，由同一 AgentHarness 选择 Direct/ReAct 路径 | 生产/评测默认 |
| `shadow` | 创建独立 shadow Run/WorkItem，只记录计划；不 claim、不执行工具、不创建 Artifact/Gate、不返回用户 | 开发默认 |
| `canary` | 对稳定 hash 分桶内的复杂任务真实执行 | 仅在 Shadow 报告签字后 |
| `enforce` | 对目标 task class 使用协作路径 | 仅在全部发布门禁关闭后 |

关键环境变量：

```dotenv
EVIDENCE_BOARD_MODE=disabled
EVIDENCE_BOARD_CANARY_PERCENT=0
EVIDENCE_BOARD_EVENT_TRANSPORT=mysql_outbox
EVIDENCE_BOARD_MAX_ROUNDS=12
EVIDENCE_BOARD_MAX_REPLANS=2
EVIDENCE_BOARD_WORK_ITEM_LEASE_SECONDS=120
EVIDENCE_BOARD_MAX_REWORKS=2
EVIDENCE_BOARD_REVIEW_POLICY_PATH=config/coordination/review_policies.yaml
EVIDENCE_BOARD_AGENT_REGISTRY_PATH=config/coordination/agent_registry.yaml
EVIDENCE_BOARD_RETENTION_POLICY_PATH=config/coordination/retention.yaml
HITL_CURSOR_SIGNING_KEY=<secret>
DOCFLOW_ENCRYPTION_ENABLED=1
DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID=<active-key-id>
DOCFLOW_DATA_ENCRYPTION_KEYS_PATH=<mounted-keyring-path>
```

`canary` 要求 `EVIDENCE_BOARD_CANARY_PERCENT=1..100`。Canary/Enforce 还要求统一 HITL API、checkpoint、签名 cursor、加密 keyring、review/registry/retention 配置和单主机拓扑就绪；缺项必须启动失败或报告 degraded，不允许 fail-open。

## 3. 启动前检查

在仓库根目录执行：

```powershell
docker info
docker compose config --quiet
docker compose -f docker-compose.dev.yml config --quiet
docker compose -f docker-compose.evaluation.yml config --quiet
```

开发 Compose 要求 `HITL_CURSOR_SIGNING_KEY`。只做静态解析时可使用命令级临时值，不写入文件：

```powershell
$env:HITL_CURSOR_SIGNING_KEY = 'compose-validation-only'
docker compose -f docker-compose.dev.yml config --quiet
Remove-Item Env:HITL_CURSOR_SIGNING_KEY
```

启动前还需确认：

1. `DOCFLOW_RELATIONAL_BACKEND=mysql`、`DOCFLOW_REQUIRE_MYSQL=1`，`DOCFLOW_MYSQL_*` 指向健康的持久化 MySQL，备份空间充足；
2. keyring 文件已只读挂载、active key 存在，旧 key 在仍有未过期密文时不可删除；
3. `config/coordination/*.yaml` 随镜像发布且 review policy/registry 版本可读取；
4. 生产 mode 默认为 `disabled`，变更为 Canary/Enforce 必须绑定发布记录；
5. API capability endpoint 报告 EvidenceBoard 的 implemented/enabled/degraded/disabled 及依赖状态，而不只检查 `/health`。

## 4. 数据库迁移、备份与恢复

迁移由应用启动时执行，使用独立 component/version/checksum，不能修改已登记 migration 文本。

升级前：

1. 将 mode 设为 `disabled`，停止接收新的协作 Run；
2. 等待已执行 Run 完成，或按 run_id 保留其 checkpoint/lease 后停机；
3. 停止 API/worker，确认没有进程写入数据库；
4. 使用受控 MySQL 备份方案导出一致性备份，并记录备份 hash、GTID/binlog 坐标（如启用）、应用 commit、schema migration 列表和 key ID；
5. 在备份副本上执行恢复演练，再启动新版本。

恢复时必须同时恢复数据库、仍被引用的 Artifact blob 和对应 keyring。恢复后先保持 `disabled`，运行 migration/checksum、自检和只读 Board 查询；确认未完成 Run、Gate、必需 delivery 和 final adoption 一致后再恢复原 mode。

禁止通过删除 migration 记录、编辑 checksum 或清空新表来“修复”启动失败。遇到 drift 时回滚二进制并从备份恢复，保留现场副本做审计。

## 5. 日常观察

使用正常登录态和相同 tenant/user principal 查询：

```text
GET /agent-runs/{run_id}/board
GET /agent-runs/{run_id}/work-items
GET /agent-runs/{run_id}/artifacts
GET /agent-runs/{run_id}/reviews
GET /agent-runs/{run_id}/events
```

事件 cursor 必须由服务签名并绑定 principal/run；不要手工拼接或跨用户复用。公开接口不会返回 Artifact 内容引用、凭证、Prompt 或隐藏 CoT。

重点告警：claim conflict、lease expiry、review abstain/escalate、rework 上限、stall、event retry/dead-letter、delivery lag、Gate 超时、Run duration 和 capability degraded。run_id/work_item_id/artifact_id 只进入日志/Trace，不作为 Prometheus label。

## 6. Lease、Worker 与停机排空

- WorkItem heartbeat 必须携带 `agent_id/version + lease_epoch`；过期 Owner 的 heartbeat、Artifact 发布和状态回写必须拒绝。
- Coordinator 的 Run lease 与 WorkItem lease 独立；丢失任一 fence 后立即停止写入。
- Worker 崩溃后由 `requeue_expired_work_items()` 有界回收只读/可重试任务；未知外部副作用不得自动重放。
- 停机时先关闭新流量和新 claim，再等待当前 heartbeat/事务收口。不能通过直接删除 Owner/lease 字段强制接管。
- 用户取消通过带 `run_version` 的控制接口执行；系统先停止新任务并对账已开始副作用，存在未知状态时进入 Recovery Gate，之后才能终态 cancelled。

## 7. Dead-letter 与重放

处理顺序：

1. 读取 run Board、event sequence、consumer group、handler version、retry count 和 last error；
2. 确认 handler 修复已部署，且重放不会重复外部副作用；
3. 对外部操作先核对 tool execution ledger/idempotency key；状态未知时创建 Recovery Gate，不重放；
4. 由受控管理脚本调用 `CoordinationEventBus.replay_delivery(run_id, consumer_group, event_id, principal)`；不得修改全局 `agent_run_events.processed_at`，也不得把已 processed delivery 重置；
5. 观察新的 claim epoch、ack 和 Board 派生状态。必需 delivery 未处理前 Run 不得成功完成。

当前没有公开 dead-letter replay API；这是有意的管理边界。不要直接用 SQL 把 delivery 标记为 processed。

## 8. Artifact orphan、保留期与密钥

- 物理内容写入成功但逻辑 revision 事务失败时标记 quarantine/orphan；只允许保留期任务在确认无 `agent_artifact_revisions.storage_artifact_id`、无未完成 Run/Gate 和无法律保留后清理。
- 逻辑 ArtifactRevision、ReviewDecision 和 adoption audit 不因 blob 清理而改写历史；删除/撤权必须使后续读取 fail closed，并触发重新核验或 Gate。
- Event、Delivery、Evidence、逻辑 revision 与物理 blob 使用独立 retention；非终态 Run 所需内容、未处理必需 delivery 和 legal hold 内容不得过期。
- 密钥轮换先新增 key、切换 active key、验证新写入，再按保留期重加密或等待旧密文过期；旧 key 只有在引用计数和恢复演练均确认后才能移除。

## 9. Shadow、Canary 与发布门禁

Shadow 报告至少比较同一 AgentHarness 下的 Direct/Bounded ReAct、plan-and-solve 和 EvidenceBoard 的角色选择、任务数、停止判断、质量、延迟、成本、工具次数、错误和人工介入。必须证明：零重复副作用、零授权消费、零真实 Gate、零跨租户/敏感泄漏、状态有界收敛。

Canary 前必须完成：

- 正式 Shadow 样本量与人工签字；
- 数据库/Artifact/keyring 备份恢复和回滚演练；
- claim 竞争、事件重放、崩溃恢复、tenant 隔离与 prompt-injection 安全评测；
- 只读 task class 白名单和稳定 hash 分桶；
- capability/metrics/alerts 值班确认。

Canary 任一零容忍错误立即把新请求 mode 改为 `disabled`。已产生副作用或 Gate 的 Run 不得创建另一个 Run 重试，必须继续恢复原 Run 或人工处置。

## 10. 回滚

1. 将新请求的 `EVIDENCE_BOARD_MODE` 改为 `disabled` 并重启/滚动更新 API；
2. 保留 Board、Event、ArtifactRevision、Gate 和数据库 migration，不删除数据；
3. 对尚未发生副作用/Gate 的新请求，只能由回滚后的签名镜像重新接收；当前候选进程不存在旧 Runtime fallback；
4. 对已执行或状态未知的 Run，禁止自动双跑，按原 run_id 恢复、取消或转 Recovery Gate；
5. 如需回滚 Agent Runtime，部署上一签名镜像及匹配数据库/namespace 备份，不在当前镜像内切换旧 Orchestrator；
6. 回滚后核对 active Run、expired lease、required delivery、unknown tool ledger 和 adopted revision，再关闭事故。

## 11. 事故取证清单

保留：应用 commit/image digest、mode/canary 配置、MySQL 一致性备份与 binlog/GTID 信息、migration checksum、key ID（不含密钥内容）、run/work-item/artifact/review/gate/event/delivery ID、lease epoch/version、policy/registry hash、tool ledger、公开决策摘要、错误日志和时间线。

不得导出：原始密钥、凭证、隐藏 CoT、未授权 Artifact 内容或跨 tenant 数据。对外复盘只使用脱敏摘要。

## 12. 当前验证记录

2026-07-28：AgentHarness 迁移后的后端全量 `1829 passed, 1 skipped, 9 subtests passed`，旧 Runtime/Hook/API/配置源码扫描通过。该记录不替代 EvidenceBoard 正式 Shadow/Canary、性能门禁或回滚演练；Docker 与前端最终结果以 `analysis/AGENT_HARNESS_VERIFICATION_REPORT.md` 为准。
