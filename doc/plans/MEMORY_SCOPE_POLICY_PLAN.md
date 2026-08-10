# DocFlow 记忆作用域与召回策略重构 — 执行计划

版本：v0.1
日期：2026-06-23
状态：已实施（默认灰度关闭）
对应需求：`doc/requirements/MEMORY_SCOPE_POLICY_REQUIREMENT.md`

> 本计划把“当前偏严格的五维过滤”改造成“强权限边界 + 来源记录 + 分层召回策略”。实施时必须先补读取权限，再放宽召回，否则会把过滤参数误当成安全边界。

> 实施结果（2026-06-23）：Phase 0~4 已落地。`agent_memory_search` 权限加固始终启用；跨会话 document/user scope 自动注入通过 `MEMORY_SCOPE_POLICY_ENABLED` 灰度开启，默认关闭。

---

## 总览

```text
Phase 0  读取权限加固（P0）
  0.1  agent_memory_search 绑定 principal / ToolContext
  0.2  工具 handler 继承 ToolContext
  0.3  缓存 scope 纳入 principal 和 conv/doc
  0.4  保持 read_tool_result 强隔离测试

Phase 1  metadata 与去重模型（P0）
  1.1  visibility_scope / sensitivity / source_* 字段
  1.2  canonical key 防作用域漂移
  1.3  旧记录兼容解释

Phase 2  策略层与检索 API（P0）
  2.1  MemoryScopePolicy
  2.2  AgentMemoryStore.search_by_policy()
  2.3  排序、预算和 trace metadata

Phase 3  MemoryManager 分层注入（P0/P1）
  3.1  当前会话优先
  3.2  同文档授权跨会话召回
  3.3  用户偏好低预算注入
  3.4  显式历史语义才查 episodic history

Phase 4  API、配置、观测和文档同步（P1）
  4.1  环境变量和 kill switch
  4.2  trace_summary 展示 scope 命中原因
  4.3  README / tracker / testing 文档同步
```

推荐提交顺序：Phase 0 单独提交；Phase 1+2 可合并；Phase 3 单独提交；Phase 4 收尾提交。

实际落地文件：

- `memory/scope_policy.py`
- `memory/agent_memory.py`
- `memory/conversation_memory.py`
- `api/main.py`
- `mcp/tool_manager.py`
- `.env.example`
- `docker-compose.yml`
- `tests/test_agent_memory.py`
- `tests/test_context_memory_enhance.py`
- `tests/test_api_security.py`
- `tests/test_tool_manager.py`

---

## Phase 0：读取权限加固

### 目标

在任何召回策略放宽前，先确保 Agent Memory 读取入口不信任客户端或模型传入的 `user_id`。

### 涉及文件

- `api/main.py`
- `memory/agent_memory.py`
- `mcp/tool_manager.py`
- `tests/test_agent_memory.py`
- 可新增 `tests/test_agent_memory_api.py`

### 0.1 加固 `/agent-memory/search`

改造前 `AgentMemorySearchInput` 允许传 `user_id`，endpoint 直接 `model_dump()` 后调用工具。改造要求：

1. endpoint 从 `dependencies=[Depends(require_user)]` 改为在函数签名中显式读取 `principal: Principal = Depends(require_user)`。
2. `params["user_id"]` 强制设置为 principal user。
3. `params["tenant_id"]` 强制设置为 principal tenant。
4. 如 body 传入不同 `user_id`，返回 403 或忽略并记录 warning；推荐返回 403，便于暴露调用方错误。
5. 如后续保留或新增 body-level `tenant_id` 字段，也必须用 principal tenant 覆盖，不能信任客户端值。

验收：

- 伪造 `user_id` 查询其他用户记忆失败。
- 伪造 `tenant_id` 查询其他租户记忆失败。
- 未传 `user_id` 时仍能查询当前用户记忆。

### 0.2 加固工具 handler

`AgentMemoryStore.search_handler(params, context)` 应优先从 context 获取当前请求身份。当前 ToolManager 会在 `context["_tool_context"]` 放入 `ToolContext`，所以 handler 要同时兼容 dict context 和 `_tool_context`：

```python
tool_context = (context or {}).get("_tool_context")
effective_user_id = (context or {}).get("user_id") or getattr(tool_context, "user_id", "") or params.get("user_id")
effective_tenant_id = (context or {}).get("tenant_id") or getattr(tool_context, "tenant_id", "") or params.get("tenant_id")
effective_conv_id = (context or {}).get("conv_id") or getattr(tool_context, "conv_id", "") or params.get("conv_id")
effective_doc_id = (context or {}).get("doc_id") or getattr(tool_context, "doc_id", None) or params.get("doc_id")
```

但如果 context 中已有 `user_id/tenant_id`，params 中不允许覆盖为其他用户或租户。

验收：

- ReAct planner 仍可传 query/top_k。
- 模型不能通过 tool args 改写 user_id。
- subagent 调用继承父请求 user_id/conv_id/doc_id。

### 0.3 缓存 scope 修正

改造前 `MCPToolManager._cache_params()` 已经会给 `doc_search`、`doc_summarize`、`doc_keywords`、`doc_proofread` 合入 `_scope_user_id/_scope_tenant_id/_scope_conv_id/_scope_doc_id`，但不覆盖 `agent_memory_search`。Phase 0 已把身份从 params 移到 context，并同步把 `agent_memory_search` 纳入 scoped cache，避免同 query 复用错误用户或会话的缓存结果。

`agent_memory_search` cache key 至少包括：

- user_id
- tenant_id
- conv_id
- doc_id
- visibility policy version

验收：

- 用户 A 和用户 B 同 query 不共享 agent memory search 缓存结果。
- 同用户不同 doc_id 的 document-scope 查询不串结果。
- 未传 `doc_id` 的普通记忆查询和带 `doc_id` 的文档记忆查询不共享缓存。

### 0.4 保持 tool result 安全回归

不修改 `core/tool_result_store.py` 的授权语义，只补测试确保后续重构不会误放宽。

命令：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_tool_result_store.py -q
```

---

## Phase 1：metadata 与去重模型

### 目标

让一条长期记忆同时表达来源、权限和可见范围，避免用 `conv_id` 精确匹配替代策略判断。

### 涉及文件

- `memory/agent_memory.py`
- `memory/conversation_memory.py`
- `tests/test_agent_memory.py`

### 1.1 新增 metadata 字段

在 `AgentMemoryStore.add_record()` 写入 metadata 时新增：

```python
"visibility_scope": ...,
"sensitivity": ...,
"source_conv_id": conv_id,
"source_doc_id": doc_id or "",
"policy_version": "msp_v1",
```

推荐默认推导：

| 条件 | visibility_scope |
|---|---|
| `memory_type in {"tool_output", "request_trace"}` | `request` |
| 有 `doc_id` 且 `source_type in {"agent_conclusion", "auto_archive"}` | `document` |
| `memory_type in {"user_preference", "profile_preference"}` | `user` |
| `memory_type in {"session_archive", "risk_archive"}` 且无 doc_id | `conversation` |
| 未知 | `conversation` |

注意：`request` scope 不应进入常规 Agent Memory 自动注入；工具原文仍走 `tool_result_store`。

### 1.2 旧字段兼容

保留现有 metadata 字段：

- `user_id`
- `conv_id`
- `doc_id`
- `agent_type`
- `memory_type`

但新代码读取时优先使用：

- `source_conv_id`，缺失时回退 `conv_id`
- `source_doc_id`，缺失时回退 `doc_id`
- `visibility_scope`，缺失时按兼容规则推导

### 1.3 修正 canonical key

改造前 `_make_canonical_key(user_id, doc_id, agent_type, content)` 不含 `memory_type` 和 scope。已改为：

```python
_make_canonical_key(user_id, visibility_scope, doc_id, agent_type, memory_type, content)
```

或保留旧 key，但更新时不得覆盖 source/scope 字段，而是追加 `sources_json`。

推荐第一版采用“新 key + 旧记录兼容查询”，避免复杂的 sources 合并。

验收：

- 同一 `doc_id`、同一 agent、同一内容、不同 conv 写入不会把记录 scope 从旧会话移动到新会话。
- 同一内容不同 `memory_type` 不互相覆盖。
- 旧记录仍能被 search 读出。

---

## Phase 2：策略层与检索 API

### 目标

把“是否允许召回”和“如何排序注入”集中到一个策略层，避免散落在 `get_context()` 和 `search()` 参数拼接中。

### 涉及文件

- 可新增 `memory/scope_policy.py`
- `memory/agent_memory.py`
- `memory/conversation_memory.py`
- `tests/test_agent_memory.py`
- `tests/test_context_memory_enhance.py`

### 2.1 新增 `MemoryScopePolicy`

建议接口：

```python
@dataclass
class MemoryScopeRequest:
    user_id: str
    conv_id: str
    doc_id: Optional[str]
    tenant_id: str = ""
    explicit_history: bool = False
    allowed_doc_ids: Optional[list[str]] = None

class MemoryScopePolicy:
    def candidate_filters(self, req: MemoryScopeRequest) -> list[dict]: ...
    def allow(self, metadata: dict, req: MemoryScopeRequest) -> bool: ...
    def rank(self, item: dict, req: MemoryScopeRequest) -> float: ...
```

第一版可以不把所有逻辑做成复杂类，但必须有单一入口，避免策略散落。

### 2.2 新增 `search_by_policy()`

`AgentMemoryStore.search()` 保持兼容；新增：

```python
search_by_policy(query, top_k, scope_request, include_scopes=None)
```

实现建议：

1. 先用 `user_id` 作为最小 Chroma where，必要时加 `doc_id` 粗过滤。
2. 取比 top_k 更大的候选，例如 `top_k * 4`。
3. 在 Python 层用 `MemoryScopePolicy.allow()` 做二次过滤。
4. 用 `rank()` 重排后返回 top_k。

这样可以支持 OR 语义：当前 conv、同 doc、user preference 不是单个 Chroma `$and` 能表达的。

### 2.3 排序和预算

排序信号：

- 语义 score
- `visibility_scope` 优先级：current conversation > document > user > project > global_template
- `verified_level`
- `source_priority`
- `importance`
- freshness / expires_at

注入预算建议：

| 类型 | 默认上限 |
|---|---|
| 当前会话 agent memory | 3 |
| document-scope memory | 2 |
| user-scope preference | 1 |
| explicit history episodic | 3 |

---

## Phase 3：MemoryManager 分层注入

### 目标

替换当前“一次 search 带 `conv_id/doc_id` 精确过滤”的自动注入方式，改为分层策略。

### 涉及文件

- `memory/conversation_memory.py`
- `api/main.py`
- `agents/react_planner.py`
- `tests/test_context_memory_enhance.py`
- `tests/test_reasoning_streaming_api.py`

### 3.1 `get_context()` 输入补充

`MemoryManager.get_context()` 当前签名已有 `user_id, conv_id, query, doc_id, include_history`。如需文档权限上下文，可增加可选参数：

```python
allowed_doc_ids: Optional[list[str]] = None
tenant_id: str = ""
```

或由 `api/main.py` 在调用前完成 doc access 校验，只把当前合法 `doc_id` 传入。

### 3.2 自动注入流程

建议顺序：

1. 读当前 working memory。
2. 判断 explicit_history。
3. 构造 `MemoryScopeRequest`。
4. 调用 `AgentMemoryStore.search_by_policy()`。
5. 按 scope 分组格式化到 `MemoryContext.agent_memories`。
6. explicit_history 为 true 时再查 episodic history。

prompt 格式建议：

```text
[相关分析结论]
- scope=document source_doc=... source_conv=... verified=evidence_bound: ...
- scope=user preference verified=human_verified: ...

[相关历史]
- ...
```

### 3.3 历史触发保持保守

`_history_requested()` 仍用于 episodic history。不要因为本计划放宽 document/user Agent Memory，就默认把所有旧对话摘要灌入 prompt。

验收：

- “帮我写周报”不会自动注入旧合同文档风险结论。
- “继续看这个合同”在当前 doc_id 合法时可以召回同文档旧结论。
- “上次那个文档的问题”触发 explicit history，并可结合 document-scope 记忆。

---

## Phase 4：配置、观测和文档同步

### 4.1 环境变量

新增到 `.env.example`：

```env
MEMORY_SCOPE_POLICY_ENABLED=0
MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED=1
MEMORY_USER_SCOPE_INJECT_ENABLED=1
MEMORY_PROJECT_SCOPE_INJECT_ENABLED=0
MEMORY_SCOPE_TRACE_ENABLED=1
MEMORY_SCOPE_CANDIDATE_MULTIPLIER=4
```

默认建议：

- `MEMORY_SCOPE_POLICY_ENABLED=0`：代码先落地，灰度开启。
- 如果决定默认开启，则 document/user 自动注入预算必须保守。

### 4.2 trace 观测

自动注入的每条记忆应在 trace 中记录：

- `memory_id`
- `visibility_scope`
- `source_conv_id`
- `source_doc_id`
- `score`
- `rank_score`
- `verified_level`
- `inject_reason`

不得记录长原文全文。

### 4.3 文档同步

实施完成后同步：

- `doc/README.md`
- `doc/IMPLEMENTATION_TRACKER.md`
- `doc/PROJECT_CHANGELOG.md`
- `doc/analysis/TESTING_OVERVIEW.md`
- 必要时更新 `doc/plans/AGENT_MEMORY_RAG_PLAN.md` 的生命周期阶段状态

---

## 测试计划

### 必跑单元测试

```powershell
.venv\Scripts\python.exe -m pytest tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_tool_result_store.py -q
```

### 建议新增/扩展用例

| 用例 | 断言 |
|---|---|
| `test_agent_memory_search_cannot_spoof_user` | body/tool args 伪造 user_id 不可读取其他用户记忆 |
| `test_document_scope_memory_cross_conv_when_doc_authorized` | 同用户同 doc 不同 conv 可召回 document-scope 结论 |
| `test_no_doc_chat_does_not_inject_document_memory` | 普通聊天不注入旧文档结论 |
| `test_user_scope_preference_low_budget` | 用户偏好最多注入 1 条且带 scope 标签 |
| `test_canonical_key_keeps_scope_stable` | 跨会话重复写入不改变旧记录 scope |
| `test_tool_result_scope_still_strict` | read_tool_result 跨会话仍拒绝 |

### 回归范围

如果改动 `api/main.py` 的文档聊天上下文：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_reasoning_streaming_api.py tests/test_document_chat_sources.py -q
```

如果改动 ToolManager cache key：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_tool_manager.py tests/test_tool_concurrency.py -q
```

### 2026-06-23 实测结果

```text
tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_tool_result_store.py: 39 passed
tests/test_api_security.py tests/test_tool_manager.py tests/test_tool_concurrency.py: 25 passed
tests/test_reasoning_streaming_api.py tests/test_document_chat_sources.py: 9 passed
tests/test_react_planner.py tests/test_react_loop.py tests/test_react_executor.py: 29 passed
backend pytest full: 954 passed, 1 skipped
frontend vitest: 41 passed
```

---

## 回滚策略

1. 第一层回滚：设置 `MEMORY_SCOPE_POLICY_ENABLED=0`，回到当前 `conv_id/doc_id` 精确过滤行为。
2. 第二层回滚：关闭 `MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED`，仅保留当前会话和 user preference。
3. 第三层回滚：恢复 `agent_memory_search` schema 兼容，但必须保留 principal 绑定，不允许回退安全修复。
4. 不允许回滚 `read_tool_result` 授权校验。

---

## 完成审查清单

- [x] requirement 中 R-MSP00~R-MSP08 全部有对应代码或明确非目标说明。
- [x] `agent_memory_search` 读取权限由 principal/context 控制。
- [x] `tool_result_store` 跨 scope 拒绝测试仍通过。
- [x] 同文档跨会话召回只在当前请求有 doc access 时发生。
- [x] 普通无 doc 聊天不注入旧文档结论。
- [x] prompt 中每条长期记忆带 scope/source/verified 标签。
- [x] 新增环境变量已写入 `.env.example`。
- [x] README、tracker、changelog、testing overview 已同步。
