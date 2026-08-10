# Agent Harness 运维与发布手册

日期：2026-07-28
当前状态：唯一 Runtime 核心工程完成；生产 Shadow/Canary、性能基线和回滚演练待执行

本手册覆盖 AgentHarness 构建门禁、配置、运行态检查、Change Validation、记忆 namespace、发布和回滚。EvidenceBoard 领域状态操作另见 `EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md`。

---

## 1. 不变量

1. `agents/harness/runtime.py` 是唯一 Agent Runtime；API、Worker、Gateway 和 Eval 不得 import 旧 Orchestrator。
2. 所有工具调用经过 `MCPToolManager`；高风险工具缺少 durable HITL/ledger 时 fail-closed。
3. 一次业务执行只使用一个 canonical `run_id`；interrupt/resume 不创建替代 Run。
4. CapabilitySnapshot 只保存版本/hash/安全引用，不保存密钥、原文 Prompt、正文或隐藏 CoT。
5. 新 Runtime 只读写 `DOCFLOW_MEMORY_NAMESPACE` 下的 Redis/ChromaDB 状态。
6. 当前镜像不保留旧 Runtime fallback；回滚使用上一签名镜像及匹配备份。

---

## 2. 必要配置

```dotenv
DOCFLOW_MEMORY_NAMESPACE=harness-v1
AGENT_HARNESS_DAG_EXECUTION_MODE=isolated
DOCFLOW_RELATIONAL_BACKEND=mysql
DOCFLOW_REQUIRE_MYSQL=1
```

可选增强仍由 `CRITIC_ENABLED`、`SYNTHESIS_ENABLED`、`AGENT_TOOLS_ENABLED` 和 `EVIDENCE_BOARD_MODE` 控制。Router 默认启用，选择 plan-and-solve 时按需创建 Supervisor。

以下变量已经退役，环境中存在任意一项都会导致启动失败：

```text
SUPERVISOR_ENABLED
SUBAGENT_DAG_EXECUTION_MODE
EVIDENCE_BOARD_FALLBACK_POLICY
HITL_LEGACY_APPROVAL_ADAPTER_ENABLED
```

---

## 3. 构建前检查

```powershell
python scripts/verify_harness_retirement.py
python scripts/validate_harness_change.py --file agents/harness/runtime.py
python -m pytest -q
docker compose config --quiet
docker compose build docflow
```

`Dockerfile` 在 production/development target 中执行 Retirement Verifier。发现旧文件、类、路由或开关时必须修复源代码，不能跳过构建步骤。

本地已有完整生产基础镜像时，可用 `Dockerfile.sync` 快速同步代码并验证容器。它会清空基础镜像内旧 `/app` 后复制当前仓库，防止删除文件在覆盖式 COPY 后残留；它不重新解析依赖，因此不能替代 CI/Release 冷构建证据。

---

## 4. Change Validation Harness

变更计划：

```powershell
python scripts/validate_harness_change.py --base-ref origin/main --head-ref HEAD
```

执行隔离对照前准备两个只读、内容独立的根目录；baseline 和 candidate 不能复用数据库、Redis/Chroma namespace 或外部副作用目标：

```powershell
python scripts/run_harness_eval.py --help
```

报告必须保留 ChangeSet、selected/skipped/fallback 原因、EvalDescriptor 版本、dataset/scorer hash、命令退出码、样本数和 GateDecision。下列情况不能 PASS：

- required Eval 缺结果；
- 零样本或基础设施失败；
- candidate 指标失败或越过允许回退阈值；
- Eval/阈值/数据/评分器发生变化但没有独立 integrity 结果。

---

## 5. 运行态检查与控制

使用正常鉴权并保持 tenant/user principal 一致：

```text
GET  /agent-runs/{run_id}
GET  /agent-runs/{run_id}/events
POST /agent-runs/{run_id}/pause
POST /agent-runs/{run_id}/resume
POST /agent-runs/{run_id}/cancel

GET  /human-gates
GET  /human-gates/{gate_id}
POST /human-gates/{gate_id}/decide
POST /human-gates/{gate_id}/revoke
```

EvidenceBoard Run 还可查询 board/work-items/artifacts/reviews。旧 `/permissions/*` 与 `/approvals/*` 应返回 404 且不得出现在 OpenAPI。

恢复前核对：run_version、principal、checkpoint 完整性、CapabilitySnapshot、Gate/Grant 状态与 tool ledger。快照不兼容或副作用状态未知时进入 Recovery Gate，不自动重新执行。

---

## 6. Memory namespace 与迁移

默认命名：

```text
Redis:    harness-v1:<logical-key>
ChromaDB: harness-v1__<collection>
```

迁移步骤：

1. 盘点源记录，不把无来源摘要、scratchpad、reflection 或 checkpoint 当作知识；
2. 用 `MemoryMigrationPlanner` 生成 MIGRATE/REBUILD/REJECT 决策；
3. 校验 owner、scope、source、schema、verified_at 和 verification level；
4. 生成带内容 hash、scope、审批人与 HMAC 签名的 MigrationManifest；
5. 只向新 namespace 写入白名单记录，派生向量从权威源重建；
6. 执行跨 tenant 与旧 namespace 负向读取测试；
7. 保留源备份，物理删除另行审批。

切勿通过临时改回空 namespace 来“找回”历史数据，这会绕过迁移门禁。

---

## 7. Shadow 与 Canary

Shadow 至少记录：任务成功/质量、策略选择、工具次数、HITL 次数、恢复一致性、P95、Token/成本、Impact 选测召回和过度执行率。Shadow 不得执行真实副作用或消费真实批准。

Canary 前必须具备：

- 冻结的 base/candidate 镜像 digest、配置/数据/评分器 hash；
- 正式 Shadow 样本与人工签字；
- tenant/scope leak 为零；
- crash/resume 与 ledger 防重故障注入通过；
- 上一签名镜像、数据库/Artifact/keyring/namespace 匹配备份的恢复演练；
- 告警、值班人与人工 override 过期策略。

任一跨租户、重复副作用、未授权工具、快照漂移或 Eval Integrity 失败均立即 BLOCK。

---

## 8. 回滚

1. 停止新流量与新 claim，保留进行中的 run_id、Gate、checkpoint 和 ledger；
2. 对已开始或状态未知的副作用 Run，在原 run_id 恢复、取消或进入 Recovery Gate；
3. 部署上一签名镜像，并恢复与该镜像兼容的关系库、Artifact/keyring 和 namespace 备份；
4. 以 disabled 模式启动，执行 migration checksum、Retirement Verifier、只读 Run/Board 查询和负向权限测试；
5. 验证无 active lease、required delivery、unknown ledger 或 adopted revision 漂移后再恢复流量。

禁止在当前候选进程中动态 import 旧 Orchestrator，禁止通过关闭 Harness 开关回滚。

---

## 9. 当前验证边界

2026-07-28 后端全量：`1829 passed, 1 skipped, 9 subtests passed`；Retirement Verifier 和 change-plan CLI 通过。Docker、前端与 Compose 最终组合结果记录在 `analysis/AGENT_HARNESS_VERIFICATION_REPORT.md`。

这些结果不等于真实 Shadow/Canary、性能/成本门禁、CI Enforce、物理旧存储清理或生产回滚演练已经完成。
