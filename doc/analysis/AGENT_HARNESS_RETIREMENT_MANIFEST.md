# Agent Harness 旧资产处置清单

日期：2026-07-28
目标命名空间：`harness-v1`
当前状态：源码处置完成并通过 Retirement Verifier；镜像扫描与运行存储负向验证以最终验证报告为准

本清单是 Agent Harness 原子切换的负向验收依据。候选制品不得携带旧运行时作为动态回退；回滚只部署上一签名镜像及其匹配备份。

| 类别 | 旧资产 | 目标处置 | 验证方式 |
|---|---|---|---|
| Runtime | `agents/orchestrator.py`、`agents/agent_orchestrator.py` | 删除，能力迁入 `agents/harness/runtime.py` | 文件、import 与符号检索为零 |
| 生命周期 | `agents/hooks.py`、`default_hooks.py`、`permission_hooks.py` | 删除，迁入类型化 Middleware | 旧文件/符号检索为零，顺序/超时/fail-closed 单测 |
| 运行开关 | `SUPERVISOR_ENABLED`、`SUBAGENT_DAG_EXECUTION_MODE` | Supervisor/DAG 作为 Harness 内部策略；仅保留 `AGENT_HARNESS_DAG_EXECUTION_MODE` | 配置和候选制品检索 |
| 协作降级 | `EVIDENCE_BOARD_FALLBACK_POLICY` | 删除自动回退；副作用或人工 Gate 后不得切换执行引擎 | 配置检索和路由测试 |
| HITL 接口 | `/permissions/*`、`/approvals/*` 旧批准接口及 Adapter Flag | 删除；只保留 `/human-gates/*` 与 `/agent-runs/*` | OpenAPI 路由负向测试 |
| Redis | 无版本 `wm:*`、`summary:*`、`doc:*:parents` | 新运行时只读写 `harness-v1:*`；旧 namespace 离线清退 | key 构造与旧 key 不可见测试 |
| ChromaDB | `episodic`、`user_profile`、`agent_memory`、`documents`、`knowledge_base` | 新运行时只读写 `harness-v1__*`；向量由权威源重建 | collection 名称测试与重建清单 |
| 记忆内容 | scratchpad、隐藏推理、reflection、cache、旧 checkpoint | 拒绝迁移 | 白名单策略单测与 MigrationManifest |
| 可迁移状态 | 已验证事实、用户偏好、批准 Artifact、审计记录 | 必须具备 owner/scope/source/schema/verification/time 后迁移 | 签名 MigrationManifest |
| 测试/文档 | 旧 Runtime/Hook/批准路由的正向用例与说明 | 删除或改为负向清退验证 | 全仓检索、全量单测和文档复审 |

发布阻断条件：处置脚本发现任一旧路径、导入、符号或 Feature Flag；新运行时可读取无版本 Redis/Chroma 命名空间；迁移清单无审批人、hash 或签名；OpenAPI 仍暴露旧批准路由。

## 当前验证记录

- `python scripts/verify_harness_retirement.py`：PASS；
- 后端全量：`1829 passed, 1 skipped, 9 subtests passed`；
- 旧文件、类、路由和配置均由负向单测覆盖；
- 新 Runtime 的 key/collection 构造由 namespace 单测覆盖；历史物理数据未被自动删除，待备份、审批和生产负向读取验证后处置。
