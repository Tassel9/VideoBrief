# DocFlow 多 Agent 上下文隔离加固 — 执行计划

版本：v1.0
日期：2026-07-03
状态：已完成（Phase 0-6 全部落地，Git commit 469367d）
对应需求：`doc/requirements/MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md`

> 2026-07-28 运行时同步：历史实施阶段不改写；现行入口为 `agents/harness/runtime.py`，`SUBAGENT_DAG_EXECUTION_MODE` 已退役并替换为 `AGENT_HARNESS_DAG_EXECUTION_MODE`。

> 本计划把"已有局部隔离能力"升级为"所有多 Agent 路径默认遵守的统一上下文边界"。
>
> **实施完成 (2026-07-03)**：Phase 0 基线测试 → Phase 1 AgentContextPackage → Phase 2 per-agent fork → Phase 3 DAG isolated → Phase 4 scope policy 默认启用 → Phase 5 session 端点策略 → Phase 6 文档同步，全部落地。Git 已推送至 origin/main。

---

## 总览

```text
Phase 0  基线审计与测试锁定
  0.1  固化当前通过的隔离单测
  0.2  新增普通并行 Agent 上下文污染失败用例
  0.3  新增文档 evidence_chunks 当前行为回归用例

Phase 1  AgentContextPackage / ContextBuilder 扩展
  1.1  定义结构化 context package
  1.2  实现按 agent role 的 section 过滤
  1.3  输出 prompt 渲染与 trace metadata

Phase 2  Orchestrator 多 Agent 路径接入
  2.1  run_parallel() per-agent Request fork
  2.2  Critic / revision 保留授权证据边界
  2.3  Synthesis 只合并最终 AgentOutput

Phase 3  Supervisor DAG isolated 推荐运行态
  3.1  hardening profile 设置 isolated
  3.2  isolated DAG 上游结果摘要传递
  3.3  inline 回退和兼容测试

Phase 4  Memory scope policy 与证据注入
  4.1  MEMORY_SCOPE_POLICY_ENABLED 默认化
  4.2  文档聊天 evidence_chunks 校准
  4.3  trace_summary 暴露 context source

Phase 5  会话级端点策略一致化
  5.1  区分 user-scope 管理接口和 session-scope 上下文接口
  5.2  会话检索/聊天/媒体引用强制 session link
  5.3  前端 attach 语义同步

Phase 6  文档、追踪和上线
  6.1  更新 tracker / changelog / 模块文档
  6.2  增加隔离评测 case
  6.3  配置灰度、回滚和发布说明
```

### Phase → 需求映射

| Phase | 对应需求 |
|---|---|
| Phase 0 | 全部（基线固化和失败用例） |
| Phase 1 | R-MACI01（统一 Agent Context Package） |
| Phase 2 | R-MACI02（普通并行 Agent per-agent context fork） |
| Phase 3 | R-MACI03（Supervisor DAG 与 Agent-as-Tool 隔离运行态） |
| Phase 4 | R-MACI04（Memory scope policy 默认化）+ R-MACI05（证据注入链路校准） |
| Phase 5 | R-MACI06（文档端点 session policy 一致化） |
| Phase 6 | R-MACI07（隔离观测与回归评测）+ 全部文档同步 |

---

## Phase 0：基线审计与测试锁定

目标：先把当前事实固化，防止后续重构误伤已有安全边界。

改动文件：

| 文件 | 操作 |
|---|---|
| `tests/test_agent_memory.py` | 保留并扩展 `search_by_policy` 场景 |
| `tests/test_tool_result_store.py` | 保留跨 scope 拒绝测试 |
| `tests/test_agent_toolchain_foundation.py` | 保留工具白名单测试 |
| `tests/test_multimodal_api.py` / `tests/test_api_security.py` | 补会话级文档/媒体拒绝测试 |
| `tests/test_parallel_agent_isolation.py` | 新增 `run_parallel()` 上下文共享失败用例 |

验收命令：

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_agent_memory.py `
  tests/test_tool_result_store.py `
  tests/test_agent_toolchain_foundation.py `
  tests/test_subagent.py `
  tests/test_parallel_agent_isolation.py
```

---

## Phase 1：AgentContextPackage / ContextBuilder 扩展

目标：让上下文构建从“字符串拼接”升级为“结构化授权包”。

新增文件：

| 文件 | 操作 |
|---|---|
| `agents/context_package.py` | 新增 `ContextSection`、`AgentContextPackage`、`ContextPackageTrace` |
| `agents/context_builder.py` | 扩展 request-scoped package builder，不替换现有压缩能力 |
| `tests/test_context_package.py` | 覆盖 role filter、scope filter、trace render |

关键规则：

- `ContextSection.scope` 只能取 `request`、`conversation`、`document`、`user`、`tool_ref`、`system`。
- `ContextSection.authorized_by` 必须记录授权来源；允许取值见需求文档 R-MACI01 字段取值规范（`session_link` / `principal` / `memory_policy` / `tool_result_ref` / `doc_link` / `media_link` / `explicit_user` / `system_default`）。
- prompt 渲染只包含 section 内容，trace 记录 section metadata。
- 长文本只注入摘要或 readback ref。

回滚策略：通过 `CONTEXT_PACKAGE_ENABLED` feature flag 控制；关闭后所有 Agent 调用回到旧字符串拼接模式，不影响功能正确性。

---

## Phase 2：Orchestrator 多 Agent 路径接入

目标：普通并行 Agent 不再共享同一个 `Request`。

改动文件：

| 文件 | 操作 |
|---|---|
| `agents/orchestrator.py` | `run_parallel()` 调用 context package builder，为每个 Agent fork Request |
| `agents/base.py` | 接受已经渲染的 request context，不再追加未经授权的共享 scratchpad |
| `agents/synthesis_agent.py` | 确认只消费 `AgentOutput.content` 和安全 metadata |
| `tests/test_orchestrator_context_isolation.py` | 新增 per-agent fork 回归 |

实施注意：

- `request_id` 可以共享父请求前缀，但每个 Agent 应有独立子后缀，便于 trace。
- `scratchpad` 必须深复制（`copy.deepcopy`）或重新创建；禁止多个 Agent 引用同一个 dict 或其内部可变子对象。
- `route_trace` 可以汇总，但每个 Agent 的 prompt/context trace 要分 key 存储。

回滚策略：保留旧共享 Request 代码路径，通过 `PARALLEL_AGENT_CONTEXT_FORK_ENABLED` feature flag 切换；关闭后 `run_parallel()` 回到共享 Request 模式。

---

## Phase 3：Supervisor DAG isolated 推荐运行态

目标：让复杂任务默认采用 isolated subagent，保留 inline 作为兼容回退。

> "hardening profile" 指 `.env.example` 中以注释块标注的一组生产推荐配置值（非独立文件），供部署时参考。本 Phase 将其中 `SUBAGENT_DAG_EXECUTION_MODE` 的推荐值从 `inline` 改为 `isolated`。

改动文件：

| 文件 | 操作 |
|---|---|
| `.env.example` | 将 hardening 推荐值记录为 `SUBAGENT_DAG_EXECUTION_MODE=isolated`，保留 inline 注释 |
| `docker-compose.yml` | 通过环境变量透传，不硬编码覆盖用户配置 |
| `agents/supervisor_agent.py` | 确认上游结果摘要不会带入完整 messages；若当前会带入，则修改为只传递结构化摘要（task description + AgentOutput.content），不传递原始 messages 列表 |
| `tests/test_subagent.py` | 扩展 DAG isolated 上游依赖、并发、取消测试 |

回滚策略：

- 保留 `SUBAGENT_DAG_EXECUTION_MODE=inline` 作为回退值，改回即可恢复旧行为，无需代码回滚。
- 若 isolated 模式工具依赖缺失，返回结构化错误，不自动升级为全权限 inline。

---

## Phase 4：Memory scope policy 与证据注入

目标：让长期记忆和文档证据都通过明确授权进入上下文。

> 前置状态：`memory/scope_policy.py`、`MemoryManager.get_context()` 分层召回、`agent_memory_search` 权限加固等已在 MEMORY_SCOPE_POLICY_PLAN 中完整实现。本 Phase 不重新实现 scope policy，只改变默认运行态（将 `MEMORY_SCOPE_POLICY_ENABLED` 从 `0` 改为 `1`）并补全 trace 和证据注入链路。

改动文件：

| 文件 | 操作 |
|---|---|
| `memory/conversation_memory.py` | 在 trace 中暴露 scope policy 命中和过滤原因 |
| `api/main.py` | 校准 `/documents/chat`、`/documents/chat/stream` 的 evidence source |
| `agents/orchestrator.py` | Critic/Supervisor 只接收授权 evidence_chunks |
| `tests/test_context_memory_enhance.py` | 增加默认启用 scope policy 的回归测试 |
| `tests/test_reasoning_streaming_api.py` | 覆盖流式文档聊天 evidence trace |

实施注意：

- 如果采用 Agent 内部 ReAct 检索作为唯一证据来源，Critic 要从 tool trace / readback ref 中构建 evidence，而不是从空列表继续透传。
- `trace_summary.evidence_source` 至少区分 `pre_search`、`react_tool`、`agent_memory`、`none`。
- `agent_memory` 永远标记为辅助，不作为事实证据唯一来源。

### 4.2 evidence_chunks 校准操作定义

当前行为：`orchestrator.py` 中 `chunks = evidence_chunks or []`，若调用方未传入则 Critic 收到空列表。

目标行为：
1. 若 Agent 走 `pre_search` 模式（Orchestrator 调用前已 RAG 检索），evidence_chunks 直接使用检索结果。
2. 若 Agent 走 ReAct 内部检索模式，从 Agent 完成后的 tool trace 中提取被 `AgentOutput.content` 引用的 chunk 子集，构造 evidence_chunks 传给 Critic。
3. 若以上两者皆无，evidence_chunks 保持空列表且 `trace_summary.evidence_source=none`，Critic 跳过证据审查维度。
4. 禁止无证据时伪造内容填充 evidence_chunks。

**Phase 4 回滚策略：**

- 将 `MEMORY_SCOPE_POLICY_ENABLED` 设回 `0` 即恢复旧精确过滤行为。
- 证据注入链路变更属于 bugfix 性质，不设独立 feature flag；若 evidence 校准引入问题，需整体回滚 Phase 4。


---

## Phase 5：会话级端点策略一致化

目标：消除“某些接口是 user-scope、某些接口是 session-scope”但没有文档说明的混乱。

策略：

| 接口类别 | 策略 |
|---|---|
| 文档列表、详情、下载 | 可为 user-scope，但必须明确不会自动加入当前会话 |
| 文档聊天、文档会话检索 | 必须 session-scope，要求 `document_session_links` |
| 媒体读取、媒体抽取用于聊天 | 必须 session-scope，要求 `media_session_links` |
| attach 接口 | user-scope 授权后创建 session link |

改动文件：

| 文件 | 操作 |
|---|---|
| `api/main.py` | 对 session-scope endpoint 统一 `require_session_link=True` |
| `frontend` 相关 attach 调用 | 确认发送聊天前 attach 当前文档。涉及组件：文档选择器（`DocumentSelector`）、对话输入框（`ChatInput`）、附件面板（`AttachmentPanel`）。确保 `POST /documents/{doc_id}/attach` 在 `POST /documents/chat` 之前完成，且 session link 已生效。若 attach 未完成，聊天请求返回明确错误而非静默缺少上下文。 |
| `doc/modules/document-pipeline.md` | 补 user-scope 与 session-scope 说明 |
| `tests/test_api_security.py` | 增加跨会话伪造 doc/media id 测试 |

回滚策略：session link 强制通过 `REQUIRE_SESSION_LINK_STRICT` feature flag 控制；关闭后端点回到旧宽松模式，不影响已有功能。

---

## Phase 6：文档、追踪和上线

目标：让实现状态、默认配置和验证结果同步到文档。

需要同步：

| 文件 | 内容 |
|---|---|
| `doc/trackers/MA_IMPLEMENTATION_TRACKER.md` | 更新 R-MA11 状态 |
| `doc/PROJECT_CHANGELOG.md` | 记录加固完成项和验证命令 |
| `doc/modules/multi-agent.md` | 更新运行态说明 |
| `doc/modules/memory.md` | 更新 scope policy 默认值 |
| `bugfix_records/BUGFIX_LOG.md` | 若修复跨会话问题，补 bugfix 记录 |
| `.env.example` | 新增本计划引入的 feature flag：`CONTEXT_PACKAGE_ENABLED`、`PARALLEL_AGENT_CONTEXT_FORK_ENABLED`、`REQUIRE_SESSION_LINK_STRICT`，默认值及说明 |

发布前验证：

```powershell
# Phase 0-1 基线 + context package
.\\.venv\Scripts\python.exe -m pytest tests/test_agent_memory.py tests/test_tool_result_store.py tests/test_agent_toolchain_foundation.py tests/test_context_package.py
# Phase 2 并行 Agent 隔离
.\\.venv\Scripts\python.exe -m pytest tests/test_parallel_agent_isolation.py tests/test_orchestrator_context_isolation.py
# Phase 3-4 DAG isolated + memory scope + evidence
.\\.venv\Scripts\python.exe -m pytest tests/test_subagent.py tests/test_supervisor_agent.py tests/test_context_memory_enhance.py tests/test_reasoning_streaming_api.py
# Phase 5 会话级 API 安全
.\\.venv\Scripts\python.exe -m pytest tests/test_api_security.py tests/test_multimodal_api.py
# Phase 6 trace 快照
.\\.venv\Scripts\python.exe -m pytest tests/test_context_trace_snapshot.py
```


---

## 与已完成 R-MA10 的关系

R-MA10 子 Agent 上下文隔离专项已提供以下能力；旧专项文档于 2026-08-09 清理，其有效能力与验收结论由本计划和关联需求承接：

| R-MA10 能力 | 本计划处理方式 |
|---|---|
| `spawn_subagent()` 隔离入口 | 复用，Phase 3 DAG isolated 调用它 |
| 工具白名单（BASE_SAFE_TOOLS + deny set） | 复用，不修改白名单规则 |
| `SubagentResult.content` 结果契约 | 复用，Phase 2.3 Synthesis 已遵守 |
| `AgentTool(isolated=True)` | 复用，Phase 3 补统一 context package 授权 |
| 结构化失败码 | 复用，不新增失败码 |

本计划新增/修改的层面（R-MA10 未覆盖）：

| 层面 | R-MA10 状态 | 本计划动作 |
|---|---|---|
| 普通并行 Agent context fork | 未覆盖（`run_parallel` 共享 Request） | Phase 2 新增 per-agent fork |
| 统一 Context Package 模型 | 不存在 | Phase 1 新增 `AgentContextPackage` |
| Memory scope policy 默认运行态 | 代码已实现但 `ENABLED=0` | Phase 4 改为默认启用 |
| evidence_chunks 证据注入 | 字段存在但部分路径空列表透传 | Phase 4 校准注入链路 |
| 会话级端点策略一致化 | 部分端点 user-scope | Phase 5 统一 session-scope |

---

## 性能与成本影响评估

| 变更 | 预估影响 | 缓解措施 |
|---|---|---|
| Phase 1: ContextPackage 装配 | 每次 Agent 调用增加 ~50-200ms（section 过滤 + 渲染）；不增加 LLM token（package 只注入摘要和 readback ref，token 量可能反而下降） | trace 记录装配耗时；若超阈值告警 |
| Phase 2: per-agent Request fork | N 个并行 Agent 从共享 1 个 Request 变为 N 个独立 Request；scratchpad 深复制增加内存开销（但单个 scratchpad 通常 < 10KB，影响可忽略） | 限制并行 Agent 数量（已有 `SUBAGENT_MAX_PARALLEL=5`） |
| Phase 3: DAG isolated 默认 | 每个 DAG 子任务从 inline 函数调用变为独立 subagent 进程，启动开销约 100-500ms/子任务；但任务级并行度不变 | trace 记录每个子任务耗时；保留 inline 回退 |
| Phase 4: scope policy 默认启用 | 每次记忆召回增加一次 policy 过滤（O(n) 扫描，n 为候选记忆数，通常 < 50）；不增加 LLM token（只注入命中记忆的摘要） | 已有 `MEMORY_USER_SCOPE_INJECT_BUDGET` 限制 user-scope 注入量 |
| Phase 5: session link 强制 | 几乎无性能影响（已有索引）；可能增加前端一次 API 调用（attach） | 前端可合并 attach+chat 为一次调用 |

总体评估：**CPU/内存开销 < 5%，延迟增加 < 500ms/请求**。LLM token 消耗可能因上下文精简而下降。

---

## 各 Phase 回滚策略

| Phase | 回滚方式 | 影响范围 |
|---|---|---|
| Phase 1 | ContextPackage 通过 feature flag 控制（`CONTEXT_PACKAGE_ENABLED`），关闭后回到旧字符串拼接模式 | 所有 Agent 调用 |
| Phase 2 | 若 per-agent fork 出问题，可恢复旧的共享 Request 分支（保留旧代码路径，通过 `PARALLEL_AGENT_CONTEXT_FORK_ENABLED` 切换） | `run_parallel()` |
| Phase 3 | `SUBAGENT_DAG_EXECUTION_MODE=inline` 恢复旧行为；无需代码回滚 | Supervisor DAG 子任务 |
| Phase 4 | `MEMORY_SCOPE_POLICY_ENABLED=0` 恢复旧精确过滤；证据注入校准属于 bugfix，不回滚 | Agent Memory 召回 + 证据注入 |
| Phase 5 | session link 强制通过 `REQUIRE_SESSION_LINK_STRICT` 控制，关闭后回到旧宽松模式 | API 端点 |
| Phase 6 | 文档更新无运行时影响，无需回滚 | — |


---

## 风险与缓解

| 风险 | 缓解 |
|---|---|
| isolated 默认后复杂任务成本上升 | 先 profile 灰度，trace 记录步骤和耗时 |
| role-specific context 太窄导致回答质量下降 | 引入 context package trace，允许按 role 调整 section budget |
| scope policy 默认启用后召回旧结论 | 文档 scope 必须绑定 allowed_doc_ids；user scope 低预算且明确辅助 |
| 端点 session policy 收紧影响旧前端 | 先补 attach 调用和错误提示，再切严格模式 |
| 文档状态与代码再次漂移 | tracker 中单独列 R-MA11，不把 hardening 状态并入 R-MA10 已完成项 |
| 证据注入校准无法单独回滚 | 证据注入链路变更属于 bugfix 性质，不设独立 feature flag；若出问题需整体回滚 Phase 4 |
