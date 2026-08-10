# Agent Harness 与 Agent 框架

日期：2026-07-28

本文说明 DocFlow 当前唯一 Agent Runtime、BaseAgent 执行循环、类型化 Middleware、工具/HITL 边界和能力快照。历史 `AgentOrchestrator` 与 Hook API 已退役，不再是可用入口。

---

## 一、模块职责

| 文件 | 职责 |
|---|---|
| `agents/harness/runtime.py` | 唯一 `AgentHarness`；创建/恢复 Run、构建能力快照、选择执行策略、聚合结果 |
| `agents/harness/contracts.py` | `CapabilitySnapshot`、`ActiveHarnessRun`、运行状态和 inspect 投影 |
| `agents/harness/capabilities.py` | 模型、Prompt、Skill、Tool、Policy、代码与记忆 namespace 的安全指纹 |
| `agents/harness/middleware.py` | 类型化生命周期事件、稳定排序、超时与 fail-open/fail-closed 策略 |
| `agents/harness/permission_middleware.py` | 文件/工具策略适配；高风险操作只接受 durable HITL 授权 |
| `agents/base.py` | BaseAgent、Direct/ReAct、LLM 调用、窗口管理、ToolManager 调用 |
| `agents/execution_router.py` | direct / bounded ReAct / plan-and-solve 策略选择 |
| `agents/coordination/` | EvidenceBoard 的 WorkItem、Artifact、Review 与动态协作 |
| `agents/hitl/` | durable Gate、Grant、checkpoint、恢复和副作用 ledger |

`AgentHarness` 是控制面，不直接执行 MCP 工具，也不复制 EvidenceBoard 或 HITL 的领域状态。工具始终经过 `MCPToolManager`，复杂协作状态仍由 Coordination Store 持有，人工等待与副作用幂等仍由 HITL Store/ledger 持有。

---

## 二、统一运行链路

```text
API / Gateway / Worker / Eval
  -> AgentHarness.run() / run_stream() / resume()
  -> canonical run_id
  -> CapabilitySnapshot
  -> ON_RUN_START / PRE_CONTEXT
  -> ExecutionRouter
       direct | bounded ReAct | plan-and-solve | EvidenceBoard
  -> PRE_MODEL / POST_MODEL
  -> PRE_TOOL
       Guardrails -> Policy -> Permission -> Middleware
  -> MCPToolManager.call()
  -> POST_TOOL
  -> PRE_CHECKPOINT / ON_INTERRUPT / ON_RESUME
  -> PRE_FINALIZE / ON_RUN_END
  -> Outcome + route_trace + artifact/checkpoint refs
```

Router、Supervisor、ReAct 与 EvidenceBoard 均接收同一个 `run_id`。恢复不会创建第二个业务 Run；checkpoint 保存安全能力快照，resume 事件进入同一生命周期。

---

## 三、CapabilitySnapshot

每个 Run 在实际执行前冻结以下可比较字段：

| 维度 | 内容 |
|---|---|
| model | provider/model/config hash；不含 API key 与 base URL |
| prompt | PromptRegistry 版本和实验分配 hash；不保存完整 Prompt |
| skill | 选中 Skill 路径与内容 hash |
| tool | 工具 schema、风险级别、审批要求 hash |
| policy | 关键策略开关和权限规则 hash |
| code | Git/code version |
| memory | `DOCFLOW_MEMORY_NAMESPACE` |

快照只保存版本、hash 和安全引用，不保存文档正文、密钥、用户敏感内容或隐藏思维链。`inspect(run_id)` 返回活跃 Run 或经 tenant/user 授权的 durable Run 投影。

---

## 四、类型化 Middleware

当前事件定义：

```text
ON_RUN_START
PRE_CONTEXT
PRE_MODEL / POST_MODEL
PRE_TOOL / POST_TOOL
PRE_CHECKPOINT
ON_INTERRUPT / ON_RESUME
PRE_FINALIZE
ON_RUN_END
```

执行规则：

- handler 以 priority 和注册顺序稳定排序；
- 每个 handler 有独立 timeout；
- `PRE_TOOL` 与 `PRE_CHECKPOINT` 默认 fail-closed；
- 观测事件默认 fail-open，但会记录异常；
- `PRE_TOOL` 返回拒绝后，ToolManager 不执行真实工具；
- `PRE_FINALIZE` 可返回替换后的最终文本。

旧 `agents/hooks.py`、`default_hooks.py`、`permission_hooks.py` 已删除。禁止重新引入旧事件名或双注册兼容层，Docker 构建中的 Retirement Verifier 会阻断这些资产。

---

## 五、工具与 durable HITL

工具执行前顺序固定为：

```text
Guardrails -> Policy -> Permission/durable HITL -> Middleware -> MCPToolManager -> Tool
```

高风险工具不能用请求上下文中的布尔值或进程内 pending record 直接放行。需要人工确认时，系统创建 durable Gate/Grant/checkpoint；批准后由恢复 worker 在原 Run 上继续，副作用使用 ledger/idempotency key 防重。缺少统一 HITL 服务或 `run_id` 时，高风险调用 fail-closed。

对外只保留 `/human-gates/*`、`/agent-runs/*` 等统一接口。旧 `/permissions/*` 与 `/approvals/*` 已从 OpenAPI 和代码中移除。

---

## 六、BaseAgent 与 ReAct

`BaseAgent` 继续提供角色 Agent 的可复用执行能力：

```text
构建消息与授权上下文
  -> ToolRouter 过滤候选工具
  -> 上下文窗口/Tool Result 管理
  -> 自动激活 Skill
  -> PRE_MODEL
  -> LLM Function Calling
  -> POST_MODEL
  -> 无工具时返回
     或经统一工具管道执行后继续有界循环
```

循环仍由 `MAX_REACT_STEPS` 限制，并保留 context-length 恢复、模型 provider fallback、死循环检测和预算约束。这里的 provider/tool 重试属于唯一 Runtime 内的正常可靠性机制，不是回退到旧 Orchestrator。

---

## 七、记忆与命名空间

Agent Harness 使用 `DOCFLOW_MEMORY_NAMESPACE=harness-v1` 生成 Redis key 和 ChromaDB collection 名。新 Runtime 不读取无 namespace 的旧 key/collection。

迁移策略：

- 仅迁移具备 owner、scope、source、schema、verification 的已验证事实、用户偏好、批准制品和审计记录；
- 文档向量与其他派生索引从权威源重建；
- scratchpad、reflection、hidden reasoning、缓存、旧 checkpoint 等拒绝迁移；
- 每次迁移先生成带 hash、scope 和 HMAC 签名的 `MigrationManifest`，不自动删除源数据。

---

## 八、变更验证 Harness

`evaluation/harness/` 将运行时代码变更与验证任务连接起来：

```text
Git diff / Manual ChangeSet
  -> ImpactAnalyzer
  -> EvalRegistry
  -> selected / skipped / fallback
  -> isolated baseline + candidate command
  -> GateDecision
```

未知可执行代码或配置变化会选择 security fallback；修改 Eval 定义、数据、评分器或阈值时还必须通过独立 integrity 任务。零样本、缺失结果或基础设施失败不能映射为 PASS。

常用命令：

```powershell
python scripts/validate_harness_change.py --file agents/harness/runtime.py
python scripts/run_harness_eval.py --help
python scripts/verify_harness_retirement.py
```

---

## 九、关键配置

| 变量 | 推荐值 | 说明 |
|---|---:|---|
| `DOCFLOW_MEMORY_NAMESPACE` | `harness-v1` | Redis/ChromaDB 新 Runtime namespace |
| `AGENT_HARNESS_DAG_EXECUTION_MODE` | `isolated` | Supervisor DAG 子任务隔离模式 |
| `MAX_REACT_STEPS` | `30` | ReAct 最大步数 |
| `REACT_SNIP_MAX_MESSAGES` | `50` | snip 压缩触发消息数 |
| `MAX_REACTIVE_RETRIES` | `1` | 上下文超长压缩重试 |
| `REACT_COMPACT_TOOL_ENABLED` | `0` | 是否向模型暴露 compact 工具 |
| `SKILL_AUTO_UNLOAD_IDLE_ROUNDS` | `5` | Skill 空闲卸载轮数 |

旧 `SUPERVISOR_ENABLED`、`SUBAGENT_DAG_EXECUTION_MODE`、`EVIDENCE_BOARD_FALLBACK_POLICY` 和 `HITL_LEGACY_APPROVAL_ADAPTER_ENABLED` 不再受支持；若残留在部署环境中，应用启动会 fail fast。

---

## 十、验证与发布边界

后端全量单元测试记录为 `1829 passed, 1 skipped, 9 subtests passed`，源码退役扫描已通过。这证明核心工程迁移和回归覆盖，不代表生产 Shadow/Canary、性能/成本门禁、物理旧存储处置或签名镜像回滚演练已经完成。

相关文档：

- [Agent Harness 需求](../requirements/AGENT_HARNESS_UPGRADE_REQUIREMENT.md)
- [Agent Harness 计划](../plans/AGENT_HARNESS_UPGRADE_PLAN.md)
- [Agent Harness 运维手册](../AGENT_HARNESS_OPERATIONS_RUNBOOK.md)
- [多 Agent 协作](multi-agent.md)
- [工具框架](tool-framework.md)
- [Memory](memory.md)
- [上下文压缩](context-compaction.md)
