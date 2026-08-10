# DocFlow 跨天长任务能力 — 执行计划

日期：2026-07-03
状态：Phase 1 ✅ 已完成（2026-07-03）；HITL durable wait/control/recovery 已接入；Phase 2-3 其余能力待实施

> 2026-07-28 存储更新：TaskManager 已通过关系兼容层写 MySQL 8.4；旧 SQLite DDL/锁语义仅作历史参考，不是当前部署步骤。

> **2026-07-14 Trace 边界说明：** 本文的任务调度、断点恢复与 HITL 状态设计继续有效；步骤和运行事件的后续持久化改造改由 [STRUCTURED_AGENT_TRACE_PLAN.md](STRUCTURED_AGENT_TRACE_PLAN.md) 统一实施。`agent_tasks`、`agent_runs` 保留，旧 Trace 载体在完成迁移与切换前也不得提前删除。

> 2026-07-14 HITL 接线：`agents/hitl/` 提供独立于请求线程的 Run、Checkpoint、Gate、Control、lease/heartbeat 与 Resume Worker；`BackgroundRunner` 对非幂等首步残留创建 Recovery Gate。仍未完成本计划 Phase 2 的通用事件总线/凭证管理，以及 Phase 3 全部观测与长上下文治理，因此不得把 HITL Core 标记为整个长任务计划完成。

> 对照 `../requirements/LONG_RUNNING_TASK_REQUIREMENT.md`。
> 本计划基于已完成的 OpenClaw Phase 0-6 底座（`agent_tasks`、`BackgroundRunner`、`Scheduler`、审批生命周期），补齐 ReAct 步骤级持久化、断点恢复、幂等和事件驱动能力。
> 不重复实现：任务级 SQLite 持久化、后台执行器、主动调度、审批管线、Gateway/Session 抽象、Workspace 隔离。

---

## 总览

### Phase 1 实现记录（2026-07-03）

| 编号 | 状态 | 落地内容 |
|---|---|---|
| LT1-1 | ✅ | `agent_task_steps` 表 + `AgentTaskStep`/`ResumeContext` 数据类 + 步骤 CRUD（`create_step`, `update_step`, `get_steps_by_task`, `get_last_succeeded_step`, `get_resume_context`）+ `TaskStatus.PAUSED` 枚举 + `pause_task`/`resume_task` 方法。修改 `agents/task_system.py`。 |
| LT1-2 | ✅ | `BaseAgent` 新增 `inject_task_manager()`、`_begin_react_step()`、`_update_react_step()`、`_complete_react_step()` 步骤持久化钩子。`_handle_react` 接受可选 `task_id` 参数，每步创建/更新 `agent_task_steps` 记录。修改 `agents/base.py`。 |
| LT1-3 | ✅ | `BackgroundRunner._execute_task()` 新增断点恢复逻辑：查询 `get_resume_context()`，处理崩溃残留步骤（纯读安全重试/写工具标记需确认）。新增 `build_resume_messages()` 恢复上下文构建、`inject_task_manager_to_agent()` 注入辅助。修改 `agents/background_runner.py`。 |
| LT1-4 | ✅ | `IdempotencyResult` 枚举（`SAFE_TO_EXECUTE`/`ALREADY_COMPLETED`/`SAFE_TO_RETRY`/`PARAMS_MISMATCH`/`NEEDS_CONFIRMATION`）。`ToolManifest.idempotent` 字段已存在（`read_write=="read"` 自动推导）。`BackgroundRunner` 崩溃恢复时检查工具幂等性。修改 `agents/task_system.py` + `agents/background_runner.py`。 |
| 测试 | ✅ | 新增 `tests/test_long_running_task.py` — 32 个测试覆盖步骤 CRUD、断点恢复、幂等检查、暂停/恢复、重启恢复、状态兼容性。全量回归 1234 passed 无新增失败。 |

```text
python -m pytest tests/ -q                     # 1234 passed, 2 skipped
python -m pytest tests/test_long_running_task.py -q  # 32 passed
python -m pytest tests/test_openclaw_phase3_6.py tests/test_long_running_task.py -q  # 82 passed
```

```text
Phase 1  步骤级持久化与恢复（P0，4-6 天）
  LT1-1  agent_task_steps 数据模型
  LT1-2  ReAct 步骤实时写入
  LT1-3  步骤级断点恢复
  LT1-4  步骤级幂等检查

Phase 2  事件驱动与凭证管理（P1，3-5 天）
  LT2-1  外部事件 API + 事件总线        ← 前置：无
  LT2-2  ApprovalLifecycle 持久化回调    ← 前置：LT2-1（依赖 EventBus）
  LT2-3  CredentialManager 凭证生命周期  ← 前置：无（可并行）

Phase 3  可见性与上下文管理（P1，3-4 天）
  LT3-1  前端步骤进度面板升级
  LT3-2  暂停/恢复/取消 API
  LT3-3  长任务分层上下文策略
  LT3-4  任务历史查询与筛选
```

推荐顺序：**Phase 1 是基础前提，必须先完成；Phase 2 和 Phase 3 可并行推进。** 每 Phase 完成后运行全量回归测试。

---

## Phase 1：步骤级持久化与恢复

> 优先级：P0（必须）
> 目标：将 ReAct 循环从纯内存执行升级为每步持久化，支持从任意步骤恢复，支持步骤级幂等。
> 对应需求：R-LT01, R-LT02, R-LT03

### LT1-1：agent_task_steps 数据模型

**涉及文件**：
- **修改** `agents/task_system.py`（追加方法 + 新增 `agent_task_steps` 表）

> 注：`TaskManager` 已存在（OpenClaw OA3-1），本任务在其上追加步骤级方法，不创建新文件。

**数据模型**：

```sql
CREATE TABLE IF NOT EXISTS agent_task_steps (
    step_id         TEXT PRIMARY KEY,              -- step_{uuid}
    task_id         TEXT NOT NULL,                 -- 外键 → agent_tasks.task_id
    step_index      INTEGER NOT NULL,              -- 步骤序号（从 1 开始）
    thought         TEXT NOT NULL DEFAULT '',      -- LLM 推理文本
    tool_name       TEXT NOT NULL DEFAULT '',      -- 调用的工具名（纯文本步骤为空）
    tool_params     TEXT NOT NULL DEFAULT '{}',    -- 工具参数 JSON
    tool_params_hash TEXT NOT NULL DEFAULT '',     -- 参数哈希（用于幂等检查）
    tool_result     TEXT NOT NULL DEFAULT '',      -- 工具返回结果
    observation     TEXT NOT NULL DEFAULT '',      -- 观察/分析文本（thought 和 result 之间）
    status          TEXT NOT NULL DEFAULT 'pending', -- pending/running/succeeded/failed/skipped
    error           TEXT NOT NULL DEFAULT '',      -- 失败原因
    started_at      REAL,                          -- 开始时间戳
    finished_at     REAL,                          -- 完成时间戳
    retry_count     INTEGER NOT NULL DEFAULT 0,    -- 当前步骤重试次数
    max_retries     INTEGER NOT NULL DEFAULT 3,    -- 步骤最大重试次数
    
    FOREIGN KEY (task_id) REFERENCES agent_tasks(task_id)
);

CREATE INDEX IF NOT EXISTS idx_steps_task_id ON agent_task_steps(task_id);
CREATE INDEX IF NOT EXISTS idx_steps_task_step ON agent_task_steps(task_id, step_index);
CREATE UNIQUE INDEX IF NOT EXISTS idx_steps_unique ON agent_task_steps(task_id, step_index);
```

**验收**：
- [ ] SQLite 表创建在 `TaskManager._init_db()` 中
- [ ] `TaskManager` 新增 `create_step()`, `update_step()`, `get_steps_by_task()`, `get_last_succeeded_step()`
- [ ] 单元测试覆盖 CRUD 操作

### LT1-2：ReAct 步骤实时写入

**涉及文件**：
- **修改** `agents/react_executor.py`
- **修改** `agents/base.py`（ReAct 循环主逻辑）
- **新增** `tests/test_long_running_task.py`（步骤持久化测试）

**实施要点**：

1. 在 ReAct 循环的每步执行前后插入持久化钩子：

```python
# react_executor.py — 伪代码
async def _execute_react_loop(self, task_id: str, messages: list, tools: list):
    step_index = 0
    while not self._should_stop():
        step_index += 1
        
        # 1. 创建步骤记录（status=pending）
        step = self._tm.create_step(
            task_id=task_id,
            step_index=step_index,
            thought="",
            tool_name="",
            status="pending",
        )
        
        # 2. LLM 推理 → thought + tool_call
        response = await self._call_llm(messages, tools)
        
        # 3. 更新步骤（status=running, thought + tool_name + tool_params）
        self._tm.update_step(step.step_id, status="running",
            thought=response.thought,
            tool_name=response.tool_name,
            tool_params=response.tool_params,
        )
        
        # 4. 幂等检查（LT1-4）
        if not self._is_idempotent_safe(step):
            continue  # 跳过已成功步骤
        
        # 5. 执行工具调用 → observation
        try:
            result = await self._execute_tool(response.tool_name, response.tool_params)
            self._tm.update_step(step.step_id, status="succeeded",
                tool_result=result,
                observation=result.summary,
                finished_at=time.time(),
            )
        except Exception as e:
            self._tm.update_step(step.step_id, status="failed",
                error=str(e),
                finished_at=time.time(),
            )
            # 步骤级重试逻辑
            if step.retry_count < step.max_retries:
                self._tm.update_step(step.step_id, retry_count=step.retry_count + 1)
                step_index -= 1  # 重试当前步骤
                continue
            else:
                raise  # 步骤重试耗尽，升级到任务级失败
```

2. `BaseAgent._handle_react()` 接受可选参数 `task_id`：
   - 若传入 `task_id`：走步骤持久化路径
   - 若未传入：走原内存路径（向后兼容同步调用）

3. `BackgroundRunner` 的 handler 传入 `task_id` 给 Agent

**验收**：
- [ ] 同步 Agent 调用（WebChat 即时对话）不受影响，走原有内存路径
- [ ] 后台任务 Agent 调用每步写入 `agent_task_steps`
- [ ] 步骤写入失败（如磁盘满）时任务标记为 `failed` 并记录原因
- [ ] 测试：模拟 3 步 ReAct 循环，验证 `agent_task_steps` 中有 3 条记录，包含 thought/tool_name/observation

### LT1-3：步骤级断点恢复

**涉及文件**：
- **修改** `agents/background_runner.py`
- **修改** `agents/task_system.py`

**实施要点**：

1. `TaskManager` 新增方法：

```python
def get_resume_context(self, task_id: str) -> ResumeContext:
    """获取断点恢复上下文。
    
    返回：
      - last_succeeded_step_index: 最后成功步骤的序号（0 表示无）
      - completed_steps_summary: 已完成步骤的摘要文本
      - pending_step: 崩溃时正在执行的步骤（可能处于 running 状态）
    """
    steps = self.get_steps_by_task(task_id)
    last_succeeded = max(
        (s.step_index for s in steps if s.status == "succeeded"),
        default=0
    )
    # 检查是否有 running 状态的残留步骤（崩溃时的最后一步）
    pending = next((s for s in steps if s.status == "running"), None)
    
    return ResumeContext(
        last_succeeded_step_index=last_succeeded,
        completed_steps=[s for s in steps if s.status == "succeeded"],
        pending_step=pending,
    )
```

2. `BackgroundRunner._execute_task()` 恢复逻辑：

```python
async def _execute_task(self, task: AgentTask) -> None:
    # 检查是否有断点可恢复
    resume_ctx = self._tm.get_resume_context(task.task_id)
    
    if resume_ctx.last_succeeded_step_index > 0:
        logger.info("task_id=%s 从步骤 %d 恢复", 
            task.task_id, resume_ctx.last_succeeded_step_index + 1)
        
        # 处理残留 pending/running 步骤（崩溃时的最后一步）
        if resume_ctx.pending_step:
            # 委托给 LT1-4 幂等检查逻辑：
            # - running 状态 + 纯读工具 → 安全重试
            # - running 状态 + 写工具  → 标记需人工确认
            result = await self._check_step_idempotency(
                task.task_id,
                resume_ctx.pending_step.step_index,
                resume_ctx.pending_step.tool_name,
                json.loads(resume_ctx.pending_step.tool_params),
            )
            if result == IdempotencyResult.NEEDS_CONFIRMATION:
                self._tm.update_task_status(task.task_id, TaskStatus.BLOCKED,
                    error=f"步骤 {resume_ctx.pending_step.step_index} 崩溃残留需人工确认")
                return  # 不继续执行，等待人工介入
        
        # 重建 messages 上下文
        messages = self._build_resume_messages(resume_ctx, task)
    else:
        messages = self._build_initial_messages(task)
    
    # 从断点之后继续执行
    await self._handler(task, messages, 
        start_step=resume_ctx.last_succeeded_step_index + 1)
```

3. 上下文重建策略：

```text
系统提示（1 份）
  +
最近 5 步完整 thought/observation（热窗口）
  +
前 N 步摘要（温窗口，≤ 2000 tokens）
  +
当前用户消息
```

**验收**：
- [ ] 模拟中断：在 ReAct 第 3 步抛出异常，恢复后从第 3 步重试
- [ ] 前 2 步的工具调用不被重复执行（配合 LT1-4 幂等检查）
- [ ] 恢复后 LLM 上下文包含前 2 步的摘要信息
- [ ] 连续恢复失败 3 次后任务标记为 `dead_letter`

### LT1-4：步骤级幂等检查

**涉及文件**：
- **修改** `agents/react_executor.py`
- **修改** `mcp/tool_manager.py`（ToolManifest 新增 `idempotent` 字段）

**实施要点**：

1. `ToolManifest` 新增字段：

```python
@dataclass
class ToolManifest:
    # ... 现有字段 ...
    idempotent: bool = False  # 纯读工具为 True，写工具为 False
```

2. 幂等检查逻辑：

```python
def _check_step_idempotency(self, task_id: str, step_index: int, 
                              tool_name: str, tool_params: dict) -> IdempotencyResult:
    """检查步骤是否已成功执行过。"""
    existing = self._tm.get_step_by_task_and_index(task_id, step_index)
    
    if existing is None:
        return IdempotencyResult.SAFE_TO_EXECUTE
    
    if existing.status == "succeeded":
        # 对比参数哈希
        current_hash = self._hash_params(tool_params)
        if current_hash == existing.tool_params_hash:
            return IdempotencyResult.ALREADY_COMPLETED
        else:
            # 同一步骤号但参数不同 → 异常情况，标记需人工确认
            return IdempotencyResult.PARAMS_MISMATCH
    
    if existing.status == "running":
        # 崩溃残留：检查工具是否幂等
        manifest = self._tool_manager.get_manifest(tool_name)
        if manifest and manifest.idempotent:
            return IdempotencyResult.SAFE_TO_RETRY
        else:
            return IdempotencyResult.NEEDS_CONFIRMATION
    
    if existing.status == "failed":
        # 之前失败过，检查重试是否安全
        manifest = self._tool_manager.get_manifest(tool_name)
        if manifest and manifest.idempotent:
            return IdempotencyResult.SAFE_TO_RETRY
        else:
            # 写工具失败后重试需要人工确认（可能部分写入）
            return IdempotencyResult.NEEDS_CONFIRMATION
    
    return IdempotencyResult.SAFE_TO_EXECUTE
```

3. 现有关键工具 `idempotent` 初始赋值：

| 工具 | idempotent | 原因 |
|---|---|---|
| `doc_search` / `knowledge_search` | true | 纯读 |
| `doc_summarize` / `doc_keywords` | true | 纯读 |
| `read_file` / `list_files` / `search_text` | true | 纯读 |
| `web_search` | true | 纯读（外部调用但无副作用） |
| `write_file` / `replace_in_file` | false | 写操作 |
| `write_document` / `edit_document` | false | 写操作 |
| `export_document` | false | 写操作 + 外部输出 |
| `run_command` | false | 执行命令 |
| `send_feishu_message` | false | 外部发送 |
| `create_directory` | false | 写操作（但可安全重试） |

> 注：`create_directory` 虽然标记为 `idempotent=false`，但其实际行为是幂等的（目录已存在时不报错）。后续可引入 `idempotent=soft` 表示"无副作用但非纯读"。

**验收**：
- [ ] 已成功步骤恢复时被跳过，日志包含 `[SKIPPED - already completed]`
- [ ] 崩溃残留的 running 步骤：纯读工具自动重试，写工具标记需人工确认
- [ ] 参数哈希不一致的步骤标记为异常并记录 WARNING 日志
- [ ] `ToolManifest` 的 `idempotent` 字段有默认值，未声明工具按 `false` 处理（安全默认）

---

## Phase 2：事件驱动与凭证管理

> 优先级：P1（重要）
> 目标：从轮询驱动升级为事件驱动，处理跨天任务中的凭证过期问题。
> 对应需求：R-LT04, R-LT05

### 前置类型定义

以下类型在 Phase 1 和 Phase 2 的伪代码中引用，需在对应模块中定义：

```python
# agents/task_system.py — 恢复上下文
@dataclass
class ResumeContext:
    last_succeeded_step_index: int          # 最后成功步骤序号（0 表示无）
    completed_steps: List[AgentTaskStep]    # 已完成步骤列表
    pending_step: Optional[AgentTaskStep]   # 崩溃残留步骤（status=running）

# agents/react_executor.py — 幂等检查结果
class IdempotencyResult(str, Enum):
    SAFE_TO_EXECUTE = "safe_to_execute"        # 可以执行
    ALREADY_COMPLETED = "already_completed"    # 已成功，跳过
    SAFE_TO_RETRY = "safe_to_retry"            # 幂等工具，可安全重试
    PARAMS_MISMATCH = "params_mismatch"        # 参数不一致，异常
    NEEDS_CONFIRMATION = "needs_confirmation"  # 需人工确认

# agents/event_bus.py — 任务事件
@dataclass
class TaskEvent:
    event_id: str
    event_type: str         # user_approved / timer_fired / webhook_callback / ...
    task_id: str
    event_payload: Dict[str, Any]
    source: str             # feishu / webhook / system
    timestamp: float

# agents/task_system.py — 步骤记录
@dataclass
class AgentTaskStep:
    step_id: str
    task_id: str
    step_index: int
    thought: str
    tool_name: str
    tool_params: str        # JSON string
    tool_params_hash: str
    tool_result: str
    observation: str
    status: str             # pending/running/succeeded/failed/skipped
    error: str
    started_at: Optional[float]
    finished_at: Optional[float]
    retry_count: int
    max_retries: int
```

### LT2-1：外部事件 API + 事件总线

**涉及文件**：
- **新增** `api/events.py`（事件 API 路由）
- **新增** `agents/event_bus.py`（内部事件总线）
- **修改** `api/main.py`（注册路由）

**事件 API**：

```text
POST /api/tasks/{task_id}/events
  → 接收外部事件，触发等待中的任务继续执行

请求体：
{
  "event_type": "user_approved" | "user_replied" | "webhook_callback" | "condition_met",
  "event_payload": { ... },
  "source": "feishu" | "webhook" | "system"
}

响应：
{
  "accepted": true,
  "task_id": "...",
  "task_status": "queued"  // 任务已被重新入队
}
```

**事件总线**：

```python
# agents/event_bus.py
class EventBus:
    """内部事件总线：发布-订阅模式，解耦事件产生者和消费者。"""
    
    def __init__(self):
        self._subscribers: dict[str, list[callable]] = {}
    
    def subscribe(self, event_type: str, handler: callable) -> None: ...
    async def publish(self, event: TaskEvent) -> None: ...
    def unsubscribe(self, event_type: str, handler: callable) -> None: ...
```

**实施要点**：
1. `Scheduler` 的触发从纯内部轮询改为：到期时 `publish(TaskEvent("timer_fired", ...))`
2. `ApprovalLifecycleManager.approve()` 批准时 `publish(TaskEvent("user_approved", ...))`
3. `BackgroundRunner` 订阅 `user_approved` / `timer_fired` / `webhook_callback` 事件
4. 保留 heartbeat 轮询作为兜底（间隔延长到 600s）

**验收**：
- [ ] `POST /api/tasks/{task_id}/events` 可接收 webhook 回调
- [ ] 审批通过后事件总线通知 `BackgroundRunner` 继续执行
- [ ] 定时任务到期后事件总线触发，不依赖高频轮询
- [ ] `EventBus` 在服务重启后丢失订阅（可接受——重启后走 heartbeat 兜底重连）
- [ ] 事件 API 有签名校验（复用 Gateway 安全包络）

### LT2-2：ApprovalLifecycle 持久化回调

**涉及文件**：
- **修改** `agents/approval_lifecycle.py`

**当前问题**：
`ApprovalRecord.replay_callback` 是内存中的 `Callable` 对象，服务重启后丢失。

**改造方案**：
1. `replay_callback` 不再直接存储 Callable，而是存储 `(task_id, step_index)` 元组
2. 审批通过后，`ApprovalLifecycleManager` 通过 `EventBus` 发布 `user_approved` 事件
3. `BackgroundRunner` 收到事件后，查询对应 task 并从断点恢复

```python
# 改造后
class ApprovalRecord:
    # 移除: replay_callback: Optional[Callable]
    # 新增:
    task_id: str = ""         # 关联的任务 ID
    step_index: int = 0       # 关联的步骤序号
```

**兼容性影响**：
- `PermissionGate` 中创建审批的代码（`approval_lifecycle.request_approval(replay_callback=...)` 需同步改为传 `task_id` + `step_index`
- 同步 Agent 调用路径（WebChat 即时对话）的审批不涉及长任务恢复，可传空 `task_id`，审批通过后走原内存重播路径
- 仅后台长任务的审批使用新的 `task_id + EventBus` 路径

**验收**：
- [ ] 审批记录持久化 `task_id` + `step_index`
- [ ] 服务重启后审批通过能正确恢复任务
- [ ] `ApprovalLifecycleManager` 不再持有 Callable 引用（可序列化到 SQLite）
- [ ] 同步 Agent 审批流程不受影响（向后兼容）

### LT2-3：CredentialManager 凭证生命周期

**涉及文件**：
- **新增** `agents/credential_manager.py`
- **新增** SQLite 表 `agent_credentials`

**数据模型**：

```sql
CREATE TABLE IF NOT EXISTS agent_credentials (
    credential_id   TEXT PRIMARY KEY,
    owner_agent_id  TEXT NOT NULL,
    credential_type TEXT NOT NULL,  -- api_key / oauth_token / custom
    value_encrypted TEXT NOT NULL,  -- AES 加密存储
    expires_at      REAL,           -- NULL 表示永不过期
    refresh_url     TEXT NOT NULL DEFAULT '',
    refresh_method  TEXT NOT NULL DEFAULT 'POST',
    status          TEXT NOT NULL DEFAULT 'active',  -- active/expired/revoked
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
```

**实施要点**：
1. `BackgroundRunner._execute_task()` 恢复前调用 `CredentialManager.validate_task_credentials(task_id)`
2. 凭证有效 → 继续执行
3. OAuth token 过期且有 `refresh_url` → 自动刷新，记录审计日志
4. 刷新失败或 API key 过期 → 任务标记为 `blocked`，生成用户通知
5. 加密存储：使用 `cryptography.fernet` 或环境变量中的 `CREDENTIAL_ENCRYPTION_KEY` 做 AES 加密

**验收**：
- [ ] 凭证过期检测在任务恢复前触发
- [ ] OAuth 刷新成功后任务继续执行，对用户透明
- [ ] 刷新失败或 API key 过期后任务标记 `blocked` + 通知用户
- [ ] 凭证值以加密形式存储，日志中不输出明文
- [ ] 刷新成功/失败写入审计日志

---

## Phase 3：可见性与上下文管理

> 优先级：P1（重要）
> 目标：为长任务提供完整的可观测性和上下文管理能力。
> 对应需求：R-LT06, R-LT07

### LT3-1：前端步骤进度面板升级

**涉及文件**：
- **修改** `frontend/src/components/TaskPanel.tsx`
- **修改** `frontend/src/components/TaskPanel.css`
- **新增** `frontend/src/components/StepTimeline.tsx`

**UI 设计**：

```text
┌─────────────────────────────────────────────┐
│  📋 文档合规审查                              │
│  ━━━━━━━━━━━━━━━━━━━━━━ 60% (12/20 步)      │
│  当前：正在分析第 3 章条款                     │
│  预估剩余：约 3 分钟                           │
│                                              │
│  ● 步骤 1  ✅ 检索文档结构       0.8s         │
│  ● 步骤 2  ✅ 提取条款列表       1.2s         │
│  ● 步骤 3  ✅ 分析条款 3.1       2.1s         │
│  ...                                         │
│  ● 步骤 12 🔄 分析条款 8.3      进行中...     │
│  ○ 步骤 13  ⏳ 生成合规报告      等待中        │
│                                              │
│  [⏸ 暂停]  [⏹ 取消]                         │
└─────────────────────────────────────────────┘
```

**实施要点**：
1. `TaskPanel.tsx` 新增 `expanded` 状态，点击展开步骤时间线
2. `StepTimeline.tsx` 组件：垂直时间线，每步显示图标（✅/❌/🔄/⏳）、工具名、耗时
3. 进度条：`succeeded_steps / total_steps * 100`（total_steps 由 Supervisor 提供，无 Supervisor 时显示不确定进度）
4. 预估剩余时间：`avg_step_duration * remaining_steps`

**验收**：
- [ ] 现有任务面板功能不变（向后兼容）
- [ ] 点击任务行展开步骤时间线
- [ ] 进度条正确反映步骤完成比例
- [ ] 正在执行的步骤显示动画指示器

### LT3-2：暂停/恢复/取消 API

**涉及文件**：
- **修改** `api/main.py`（新增路由）
- **修改** `agents/background_runner.py`（暂停/恢复/取消逻辑）

**API 设计**：

```text
POST /api/tasks/{task_id}/pause
  → 暂停运行中的任务（等待当前步骤完成后暂停）
  → 响应: {task_id, status: "paused", paused_at_step: 12}

POST /api/tasks/{task_id}/resume
  → 恢复暂停的任务
  → 响应: {task_id, status: "queued"}

POST /api/tasks/{task_id}/cancel
  → 取消任务（等待当前步骤完成或超时强制终止）
  → 请求体: {force: false}  // force=true 时立即终止
  → 响应: {task_id, status: "cancelled"}
```

**实施要点**：
1. `TaskStatus` 枚举新增 `PAUSED = "paused"`（非终态），`TERMINAL_STATUSES` 不包含 `paused`
2. `AgentTask` 新增字段 `paused_at_step: int = 0`，记录暂停时所在步骤
3. `BackgroundRunner` 在执行循环中检查 `_should_pause(task_id)` 和 `_should_cancel(task_id)`
3. 优雅暂停：等待当前步骤完成（最多 `graceful_timeout_seconds`，默认 30s）
4. 强制取消：`asyncio.Task.cancel()` + 捕获 `CancelledError`
5. 暂停/取消操作写入审计日志

**验收**：
- [ ] 暂停后当前步骤完成后任务进入 `paused` 状态
- [ ] 恢复后从下一步继续（不重跑已暂停的步骤）
- [ ] 取消后任务标记 `cancelled`，不再被 BackgroundRunner 拉取
- [ ] 强制取消在超时后生效

### LT3-3：长任务分层上下文策略

**涉及文件**：
- **修改** `agents/context_compactor.py`（新增长任务压缩策略）
- **新增** `agents/long_task_context.py`（长任务专用上下文管理）

**分层模型**：

```text
┌──────────────────────────────────────────────────────┐
│  🔥 热窗口（Hot Window）                              │
│  最近 5 步完整 thought + tool_call + observation     │
│  ~3000 tokens                                        │
├──────────────────────────────────────────────────────┤
│  🌡️ 温窗口（Warm Window）                             │
│  第 6-25 步 LLM 摘要（每步 ~80 tokens）               │
│  ~1600 tokens                                        │
├──────────────────────────────────────────────────────┤
│  ❄️ 冷存储（Cold Storage）                            │
│  第 26+ 步完整记录在 SQLite agent_task_steps          │
│  通过 agent_memory_search 按需检索                    │
└──────────────────────────────────────────────────────┘
```

**实施要点**：
1. 每完成一步，`LongTaskContext` 检查上下文总大小
2. 超过热窗口大小（5 步）→ 最旧的步骤移入温窗口（生成摘要）
3. 温窗口超过 20 步 → 最旧的摘要移入冷存储
4. 步骤摘要生成使用规则模板（不消耗 LLM token）：

```python
def _summarize_step(step: AgentTaskStep) -> str:
    """规则引擎生成步骤摘要，不调用 LLM。"""
    if step.tool_name:
        return (
            f"Step {step.step_index}: Called `{step.tool_name}` "
            f"→ {_truncate(step.observation, 120)}"
        )
    else:
        return f"Step {step.step_index}: {_truncate(step.thought, 120)}"
```

5. 冷存储检索：`agent_memory_search` 工具的关键词自动匹配历史步骤

**验收**：
- [ ] 50 步长任务上下文总大小不超过 8000 tokens
- [ ] 热窗口始终包含最近 5 步完整信息
- [ ] 步骤摘要生成不调用 LLM
- [ ] `agent_memory_search` 可检索冷存储中的历史步骤

### LT3-4：任务历史查询与筛选

**涉及文件**：
- **修改** `api/main.py`（增强 `GET /api/tasks`）
- **修改** `agents/task_system.py`（新增查询方法）

**API 增强**：

```text
GET /api/tasks
  ?status=succeeded,failed
  &agent_id=review
  &created_after=2026-07-01T00:00:00Z
  &created_before=2026-07-03T23:59:59Z
  &limit=20
  &offset=0
  &sort_by=created_at
  &sort_order=desc

响应：
{
  "tasks": [ ... ],
  "total": 142,
  "limit": 20,
  "offset": 0
}

GET /api/tasks/{task_id}
  → 返回任务详情 + 完整步骤列表
```

**实施要点**：
1. `TaskManager.list_tasks()` 支持多条件筛选 + 分页 + 排序
2. SQL 查询使用参数化，避免注入
3. 返回 `total` 用于前端分页

**验收**：
- [ ] 按状态/Agent/时间范围筛选正确
- [ ] 分页正确，offset+limit 不重复不遗漏
- [ ] `GET /api/tasks/{task_id}` 返回完整步骤列表

---

## 回归测试策略

| Phase | 测试文件 | 覆盖内容 |
|---|---|---|
| Phase 1 | `tests/test_long_running_task.py` | 步骤 CRUD、步骤实时写入、断点恢复、幂等检查 |
| Phase 2 | `tests/test_event_bus.py`、`tests/test_credential_manager.py` | 事件发布订阅、凭证验证/刷新 |
| Phase 3 | `tests/test_long_task_context.py` | 分层上下文压缩、历史查询 |

每 Phase 完成后运行：

```bash
python -m pytest tests/ -q              # 全量回归
python -m pytest tests/test_long_running_task.py -q  # Phase 专项
cd frontend && npm test -- --run        # 前端回归
cd frontend && npm run build            # 前端构建
```

---

## 风险与应对

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| 步骤写入延迟影响 ReAct 性能 | 每步增加 ~5ms SQLite 写入 | 使用 WAL 模式，异步写入队列 |
| 上下文重建不完整导致 LLM 质量下降 | 恢复后回答质量下降 | 热窗口保留 5 步完整上下文；评测恢复前后的回答质量 |
| 幂等检查误判（参数哈希碰撞） | 跳过应执行的步骤 | 哈希碰撞概率极低（SHA256），但增加 `step_index + tool_name` 联合唯一约束 |
| 凭证加密密钥丢失 | 所有已存储凭证不可用 | 密钥持久化到环境变量 + 备份；支持重新授权流程 |

---

## 不做什么

| 内容 | 原因 |
|---|---|
| 步骤级并行执行 | ReAct 循环步骤有因果依赖，不可并行 |
| 通用 Saga/补偿事务 | 复杂度高、需求不明确；步骤级幂等跳过已足够 |
| 任务执行节点动态分配 | 当前单实例部署，无此需求 |
| 步骤流式持久化（边执行边写 partial observation） | 增加复杂度，observation 通常 < 5KB，写完再记录即可 |
