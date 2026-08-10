# DocFlow 文档自动生成 — 实施方案

日期：2026-06-11（2026-06-12 更新：Phase 1 全部完成，含 document-generation Skill）

> 文档定位：DocFlow 文档自动生成能力的详细实施方案，包含阶段划分、技术选型、文件级改动清单和测试策略。
> 何时阅读：开始实施 R-DG01 ~ R-DG14 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/DOCUMENT_GENERATION_REQUIREMENT.md`。

---

## 1. 总体策略

### 1.1 实施原则

1. **安全优先**：文件工具和权限系统必须在任何生成能力上线前就绪（P0 先于 P1）。
2. **渐进叠加**：每层能力独立可上线，不依赖后续 Phase。
3. **与 RAG 升级并行**：文档生成 P0 需求与 RAG 升级 Phase 3-5 可独立推进，共享基础设施（Hook 系统、Function Calling）。
4. **循环不变**：所有扩展挂载在现有 `_handle_react()` 循环上，不重写循环。

### 1.2 阶段划分

```text
Phase 0   ✅ 已完成    基础设施        (R-DG01/02/03)    ← tools/file_tools.py(5件) + agents/permission.py + agents/hooks.py（2026-06-11）
Phase 1   ✅ 已完成    生成内核        (R-DG04/05/06/07) ← ContextCompactor + 错误恢复 + Subagent + document-generation Skill（2026-06-12）
Phase 2   🔴 未开始    工作流系统      (R-DG08/09/11/12) ← 任务系统 + 后台 + 协议 + 隔离
Phase 3   🔴 未开始    自动化与生态    (R-DG10/13/14)    ← Cron + 团队 + 外部集成
```

---

## 2. Phase 0：基础设施（文件工具 + 权限 + Hook）

**对应需求**：R-DG01、R-DG02、R-DG03
**目标**：建立文档生成的安全底座——没有这一层，所有写文件操作都是安全隐患。

### 2.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `tools/file_tools.py` | 5 个文件操作工具（write/read/edit/list/export） |
| 新增 | `agents/permission.py` | `PermissionGate` 三道闸门 |
| 新增 | `agents/hooks.py` | `HookRegistry` + 四个事件 |
| 修改 | `agents/base.py` | `_handle_react()` 集成 Hook 触发点 |
| 修改 | `api/main.py` | lifespan 中注册文件工具 + Hook |
| 修改 | `.env.example` | 增加 `DOCFLOW_OUTPUT_DIR`、`PERMISSION_APPROVAL_TIMEOUT` |
| 新增 | `tests/test_file_tools.py` | 文件工具单元测试 |
| 新增 | `tests/test_permission.py` | 权限管线单元测试 |
| 新增 | `tests/test_hooks.py` | Hook 系统单元测试 |

### 2.2 核心设计：PermissionGate

```python
# agents/permission.py

@dataclass
class PermissionRule:
    tools: List[str]                          # 适用的工具名列表
    condition: Callable[[dict], bool]         # 参数 → 是否需要审批
    message: str                              # 审批提示

class PermissionGate:
    """三道闸门权限门：拒绝列表 → 规则匹配 → 用户审批。"""

    DENY_LIST = [
        # 禁止写系统路径
        {"tools": ["write_document", "edit_document"],
         "check": lambda args: any(
             args.get("path", "").startswith(p)
             for p in ["/etc/", "/sys/", "C:\\Windows\\", "C:\\Program Files\\"]
         )},
    ]

    def __init__(self, output_dir: str = "./output"):
        self._output_dir = Path(output_dir).resolve()
        self._rules: List[PermissionRule] = [
            PermissionRule(
                tools=["write_document", "edit_document"],
                condition=lambda args: not self._is_in_output_dir(args.get("path", "")),
                message="Writing outside output directory",
            ),
            PermissionRule(
                tools=["write_document"],
                condition=lambda args: Path(args["path"]).exists(),
                message="Overwriting existing document",
            ),
            PermissionRule(
                tools=["export_document"],
                condition=lambda args: True,  # 导出始终需确认
                message="Document export requested",
            ),
        ]

    def check(self, tool_name: str, args: dict) -> str | None:
        """返回 None=放行，非 None=阻止信息或需审批的消息。"""
        # 闸门 1：拒绝列表
        for deny in self.DENY_LIST:
            if tool_name in deny["tools"] and deny["check"](args):
                return f"BLOCKED: Operation denied by security policy"

        # 闸门 2：规则匹配
        for rule in self._rules:
            if tool_name in rule.tools and rule.condition(args):
                return f"APPROVAL_REQUIRED: {rule.message} — {json.dumps(args, default=str)[:200]}"

        # 闸门 3：未命中 → 直接放行
        return None
```

### 2.3 核心设计：Hook 系统

```python
# agents/hooks.py

HookCallback = Callable[..., Optional[str]]
# 返回 None → 继续；返回非 None → 阻止/中断

class HookRegistry:
    def __init__(self):
        self._hooks: Dict[str, List[HookCallback]] = {
            "UserPromptSubmit": [],
            "PreToolUse": [],
            "PostToolUse": [],
            "Stop": [],
        }

    def register(self, event: str, callback: HookCallback) -> None:
        if event not in self._hooks:
            raise ValueError(f"Unknown hook event: {event}")
        self._hooks[event].append(callback)

    def trigger(self, event: str, *args) -> Optional[str]:
        """触发回调链，返回第一个非 None 值。"""
        for cb in self._hooks.get(event, []):
            result = cb(*args)
            if result is not None:
                return result
        return None
```

### 2.4 _handle_react() 集成点

```python
# agents/base.py — 在 _handle_react() 中插入 Hook 触发点

async def _handle_react(self, req: Request) -> AgentResponse:
    # ... 现有代码 ...

    for step in range(self._max_react_steps):
        # ... LLM call ...

        if response["tool_calls"]:
            for tc in response["tool_calls"]:
                # ── PreToolUse Hook ──
                blocked = self._hooks.trigger(
                    "PreToolUse", tc["name"], tc["arguments"],
                    req.user_id, req.conv_id,
                )
                if blocked:
                    observation = str(blocked)
                    # ... 记录 trace，跳过实际执行 ...
                    continue

                result = await self._tool_manager.call(...)

                # ── PostToolUse Hook ──
                self._hooks.trigger(
                    "PostToolUse", tc["name"], tc["arguments"],
                    result, req.user_id,
                )
```

---

## 3. Phase 1：生成内核（压缩 + 恢复 + 子Agent + 自规划）

**对应需求**：R-DG04、R-DG05、R-DG06、R-DG07
**目标**：使 Agent 能够可靠地生成长文档。

### 3.1 R-DG04 四层上下文压缩

> 📎 **交叉引用**：本模块的主要消费者是 RAG 升级方案（`RAG_UPGRADE_PLAN.md` §7.4）。混合检索（Phase 3）上线后 ReAct 循环中 tool_result 数量翻倍，L1+L2 零成本压缩可防止 message window 溢出。

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `agents/context_compactor.py` | 四层压缩管线 |
| 修改 | `agents/base.py` | `_manage_message_window()` 替换为 Compactor |

```python
# agents/context_compactor.py

class ContextCompactor:
    def __init__(self, max_messages: int = 50, keep_recent_tool_results: int = 3):
        self._max_messages = max_messages
        self._keep_recent = keep_recent_tool_results

    def compact(self, messages: list, estimated_tokens: int, max_tokens: int) -> list:
        """四层压缩管线，便宜的先跑，贵的后跑。"""
        # L1: 裁掉中间旧对话（0 API）
        messages = self._snip_compact(messages)
        if self._estimate_tokens(messages) <= max_tokens:
            return messages

        # L2: 旧工具结果占位（0 API）
        messages = self._micro_compact(messages)
        if self._estimate_tokens(messages) <= max_tokens:
            return messages

        # L3: LLM 摘要（1 API）— 调用轻量模型
        messages = self._summary_compact(messages)
        return messages  # L3 后不再检查，L4 在 API 报错时触发

    def reactive_compact(self, messages: list) -> list:
        """L4: 应急裁剪 — API 报 prompt_too_long 时触发。"""
        return messages[:2] + messages[-5:]  # 激进：只保留头部 2 + 尾部 5
```

### 3.2 R-DG05 API 调用层错误恢复

> 📎 **交叉引用**：本模块的直接受益者是 RAG 升级方案（`RAG_UPGRADE_PLAN.md` §7.5）。复杂 RAG 回答（多文档对比 + 冲突分析）常被 `max_tokens=1024` 截断，本模块的截断升级策略零成本解决。
> 
> ⚠️ **与现有 R-EH01/R-EH02 分工**：R-EH01/EH02 负责 HTTP 调用层重试 + Provider 切换（`core/llm_client.py`），本模块负责 Agent 循环内 `max_tokens` 升级 + 续写 + `prompt_too_long` 恢复（`agents/base.py:_call_llm_with_tools()`）。详见 `EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md`。
>
> ⚠️ **前置依赖 `LLMResponse.finish_reason` 字段**：本模块代码使用 `response.choices[0].finish_reason == "length"` 检测截断。当前 `LLMResponse`（`core/llm_client.py`）未包含此字段——实施前需先在 `LLMResponse` 和 `from_raw()` 中新增 `finish_reason: Optional[str]` 字段（+5 行），并修改 `_parse_tool_response()` 透传该字段（+2 行）。详见 `EXCEPTION_HANDLING_RECOVERY_PLAN.md` Phase D-1 §6.1。
>
> ⚠️ **本模块取代 EH Plan Phase D**：`EXCEPTION_HANDLING_RECOVERY_PLAN.md` Phase D（D1/D2）的截断恢复和上下文超限恢复由本模块的一体化实现取代。EH Plan 的验收标准和测试策略仍有效，但代码以本模块为准。

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 修改 | `agents/base.py` | `_call_llm_with_tools()` 增加恢复逻辑 |
| 修改 | `core/llm_client.py` | 增加 `max_tokens_escalation` 和 `model_fallback` |

```python
# agents/base.py — _call_llm_with_tools() 增强

async def _call_llm_with_tools(self, system_prompt, messages, tools,
                                max_tokens=1024, model=None):
    model = model or self._model
    escalated = False
    continuation_count = 0

    for attempt in range(3):  # 最多 3 次尝试（含重试 + 升级）
        try:
            response = await self._client.messages.create(
                model=model, system=system_prompt,
                messages=messages, tools=tools, max_tokens=max_tokens,
            )
            # max_tokens 截断处理
            if response.stop_reason == "max_tokens" or (
                hasattr(response, 'choices') and
                response.choices[0].finish_reason == "length"
            ):
                if not escalated:
                    max_tokens = 8192  # 升级到 8 倍
                    escalated = True
                    continue  # 不追加截断输出，重试同一请求
                if continuation_count < 3:
                    continuation_count += 1
                    messages.append({"role": "user", "content":
                        "Output truncated. Continue directly — no recap."})
                    continue
            return self._parse_response(response)

        except Exception as e:
            error_str = str(e).lower()
            # prompt_too_long → reactive compact
            if "prompt_too_long" in error_str or "context length" in error_str:
                messages = self._compactor.reactive_compact(messages)
                continue
            # 429/529 → 退避重试
            if any(code in error_str for code in ["429", "529", "overloaded"]):
                if attempt < 2:
                    wait = (2 ** attempt) + random.uniform(0, 0.5)
                    await asyncio.sleep(wait)
                    continue
                # 最后一次尝试切换模型
                if model == self._model:
                    model = self._fallback_model
                    continue
            raise  # 不可恢复，向上抛出

    raise RuntimeError("LLM call failed after all recovery attempts")
```

### 3.3 R-DG06 子 Agent 分段生成

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `agents/subagent.py` | `spawn_subagent()` 实现 |
| 修改 | `agents/base.py` | 注册 `spawn_subagent` 为可用工具 |

```python
# agents/subagent.py

async def spawn_subagent(
    description: str,
    tools: List[Dict],
    tool_manager: MCPToolManager,
    hooks: HookRegistry,
    max_steps: int = 10,
    model: str = "deepseek-v4-flash",
) -> str:
    """启动子 Agent，独立上下文，只回传文本结论。"""
    messages = [{"role": "user", "content": description}]

    for step in range(max_steps):
        response = await _call_llm(messages, tools, model)

        if not response.get("tool_calls"):
            # 无工具调用 → 返回最终文本
            return response.get("content", "")

        for tc in response["tool_calls"]:
            # PreToolUse hook
            blocked = hooks.trigger("PreToolUse", tc["name"], tc["arguments"])
            if blocked:
                messages.append({"role": "tool", "content": str(blocked)})
                continue

            result = await tool_manager.call(tc["name"], tc["arguments"])
            messages.append({"role": "tool", "content": str(result)})

    return "Subagent: max steps reached without final answer."
```

### 3.4 R-DG07 文档生成自规划

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `tools/planning_tools.py` | `plan_document` 工具 |
| 修改 | `api/main.py` | lifespan 中注册 |

```python
# tools/planning_tools.py

PLAN_SYSTEM_PROMPT = """你是文档生成规划专家。根据用户需求生成结构化文档大纲。

返回 JSON 格式：
{
  "title": "文档标题",
  "sections": [
    {
      "id": 1,
      "title": "章节标题",
      "description": "本章节要覆盖的内容",
      "search_queries": ["检索query1", "检索query2"],
      "depends_on": []
    }
  ],
  "estimated_length": "约5000字",
  "strategy": "sequential"
}"""
```

---

## 4. Phase 2：工作流系统

**对应需求**：R-DG08、R-DG09、R-DG11、R-DG12
**目标**：复杂文档生成的管理和协作能力。

### 4.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `agents/task_system.py` | Task CRUD + DAG 依赖 + 持久化 |
| 新增 | `agents/background_worker.py` | 后台任务调度 + 通知注入 |
| 新增 | `agents/protocols.py` | ProtocolState 状态机 |
| 新增 | `agents/worktree_manager.py` | Workspace 目录隔离 |
| 修改 | `agents/supervisor_agent.py` | 集成 TaskSystem |
| 新增 | `tests/test_task_system.py` | 任务系统测试 |
| 新增 | `tests/test_protocols.py` | 协议测试 |

（详细实现代码在后续 Phase 启动时展开，此处预留在方案中。）

---

## 5. Phase 3：自动化与生态

**对应需求**：R-DG10、R-DG13、R-DG14
**目标**：定时调度、多 Agent 团队、外部平台集成。

### 5.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `agents/cron_scheduler.py` | Cron 调度线程 + 任务队列 |
| 新增 | `agents/team_agents.py` | Researcher/Writer/Reviewer/Formatter 专用 Agent |
| 修改 | `agents/orchestrator.py` | 集成 Team Agents + 消息总线 |
| 修改 | `mcp/tool_manager.py` | 增加外部 MCP Server 连接器 |

（详细实现代码在后续 Phase 启动时展开。）

---

## 6. 文件变更总览

| Phase | 新增文件 | 修改文件 | 测试文件 |
|---|---|---|---|
| Phase 0 | `tools/file_tools.py`、`agents/permission.py`、`agents/hooks.py` | `agents/base.py`、`api/main.py`、`.env.example` | `test_file_tools.py`、`test_permission.py`、`test_hooks.py` |
| Phase 1 | `agents/context_compactor.py`、`agents/subagent.py`、`tools/planning_tools.py`、`skills/document-generation/SKILL.md` | `agents/base.py`、`core/llm_client.py`、`api/main.py`、`tools/file_tools.py` | `test_context_compactor.py`、`test_subagent.py`、`test_planning_tools.py` |
| Phase 2 | `agents/task_system.py`、`agents/background_worker.py`、`agents/protocols.py`、`agents/worktree_manager.py` | `agents/supervisor_agent.py` | `test_task_system.py`、`test_protocols.py` |
| Phase 3 | `agents/cron_scheduler.py`、`agents/team_agents.py` | `agents/orchestrator.py`、`mcp/tool_manager.py` | `test_cron.py`、`test_team.py` |

---

## 7. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 文件工具绕过权限直接写盘 | 严重 | 权限检查在 PreToolUse Hook 中，循环体内工具执行前强制检查 |
| 子 Agent 无限循环耗尽 token | 高 | max_steps=10 硬上限；超时 120s |
| 四层压缩 L3 LLM 摘要引入额外延迟 | 中 | L1+L2（0 API）先跑，大概率满足；L3 仅极端情况触发 |
| 后台生成结果丢失 | 中 | 结果先写文件再通知注入；定期清理孤儿任务 |
| Hook 回调异常中断主流程 | 中 | trigger_hooks 包裹 try/except，单个回调异常不影响其他回调 |
| 与 RAG 升级并行推进冲突 | 高 | 共享文件按严格顺序合并。**当前基线**：RAG §5.7 并发执行已落地（`partition_tool_calls()` 就绪）。**未来合并顺序**：(1) DG Phase 0 Hook 集成→(2) DG Phase 1 Compactor+恢复→(3) RAG Phase 5 模型路由。DG 实施时必须基于 RAG 并发逻辑已就绪的基线，Hook 触发点需嵌入 `partition_tool_calls()` 的分批并发结构中。详见 RAG Plan §8。 |
