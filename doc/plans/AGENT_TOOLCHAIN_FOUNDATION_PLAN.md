# DocFlow Agent 工具链前置底座 — 执行计划

日期：2026-06-11
状态：已完成（2026-06-11）

> 对照 `../requirements/AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md`。
> 本计划用于在 `DG-P1`、`DG-P2`、`R-RAG04/05/06` 开工前，先修复 Agent 工具链和 RAG metadata 的前置问题。

---

## 总览

```text
Phase 0  ✅ 基线复现与防回归
  ATF0-1  复现 ModelRegistry 懒创建 Agent 无工具问题
  ATF0-2  建立工具可见性和文件工具调用测试

Phase 1  ✅ ReAct 工具可见性修复（P0）
  ATF1-1  调整 api/main.py 工具注册与注入顺序
  ATF1-2  _get_or_create_agent() 懒创建后自动注入 tool manager
  ATF1-3  提供 refresh/reinject 机制，避免后注册工具不可见

Phase 2  ✅ 文件工具与权限闭环（P0）
  ATF2-1  文件工具加入 Agent 白名单
  ATF2-2  端到端验证 Agent 写/读 output 文件
  ATF2-3  permission_level 后端接收与工具 context 透传
  ATF2-4  权限审批 API：pending / approve / deny
  ATF2-5  前端审批 UI 最小闭环

Phase 3  ✅ DG-P1 调用稳定性底座（P1）
  ATF3-1  ContextCompactor 四层压缩
  ATF3-2  finish_reason=length 的 max_tokens 升级与续写
  ATF3-3  prompt_too_long reactive compact
  ATF3-4  压缩/恢复 trace 与测试

Phase 4  ✅ Agentic RAG metadata 合同（P1）
  ATF4-1  文档 metadata schema 扩展
  ATF4-2  DocumentKnowledgeBase.search() 透传 metadata
  ATF4-3  Hybrid handler 保留 metadata/raw_similarity_score
  ATF4-4  R-RAG04/05/06 前置测试数据

Phase 5  ✅ per-request Web Search 开关（P2）
  ATF5-1  前端发送 web_search_enabled
  ATF5-2  后端接收并控制 web_search 可用性

Phase 6  ✅ 文档状态校正（P2）
  ATF6-1  统一 DG Phase 0 状态口径
  ATF6-2  确认并维护 tracker 中 ATF 位于 DG-P1 前（入口已完成，状态待实现后更新）
```

---

## 实施摘要（2026-06-11）

| 阶段 | 状态 | 实际落地 |
|---|---|---|
| Phase 0 | ✅ 完成 | 新增 `tests/test_agent_toolchain_foundation.py`，覆盖懒创建注入、文件工具调用、权限审批、web 开关、metadata 合同、length 恢复。 |
| Phase 1 | ✅ 完成 | `api/main.py` 改为工具注册完成后注入；`AgentOrchestrator.refresh_agent_tools()`；`_get_or_create_agent()` 创建后自动注入。 |
| Phase 2 | ✅ 完成 | 文件工具进入 Agent 白名单；`PermissionGate` pending approval 保存可重放上下文；新增 `/permissions/pending`、approve、deny；前端消息内最小审批条。 |
| Phase 3 | ✅ 完成 | 新增 `agents/context_compactor.py`；`BaseAgent._call_llm_with_tools()` 支持 `finish_reason=length` 升级重试、续写和 context length reactive compact。 |
| Phase 4 | ✅ 完成 | `KnowledgeBase` / `DocumentKnowledgeBase` 写入并透传 `metadata`、`raw_similarity_score`、`retrieval_mode`、`source_authority` 等字段；hybrid handler 不裁剪 metadata。 |
| Phase 5 | ✅ 完成 | `webSearchEnabled` 从前端进入 `/documents/chat`；`agents.base.Request`、ReAct planner、function definitions、`ToolManager.call()` 均执行请求级 web search 控制。 |
| Phase 6 | ✅ 完成 | 本计划、需求文档和总 tracker 已同步完成状态；DG-P1/R-RAG 后续开工条件已更新。 |

**验证命令**：

```text
python -m pytest tests -q                    # 501 passed, 9 subtests passed
npm test -- --run                            # 32 passed
npm run build                                # tsc + vite build passed
```

**测试口径**：单元测试以 `tests/` 为准；仓库根目录已配置 `pytest.ini`，直接运行 `python -m pytest` 不会误收集 `scripts/` 下的本地联调脚本。

---

## Phase 0：基线复现与防回归

**对应需求**：R-ATF01、R-ATF02

### ATF0-1 复现懒创建 Agent 无工具问题

**目标**：把当前风险固化成测试，而不是只靠人工判断。

**建议测试**：

| 测试 | 断言 |
|---|---|
| `test_lazy_created_agent_receives_tool_manager` | `ModelRegistry` 模式下 `_get_or_create_agent()` 返回的 Agent 有 `_tool_manager` |
| `test_lazy_created_agent_has_available_tools` | 懒创建 Agent 的 `_available_tools` 非空并包含白名单工具 |
| `test_reinject_after_late_tool_registration` | 后注册工具后 refresh/reinject 能让 Agent 看到新工具 |

**涉及文件**：
- `tests/test_agent_toolchain_foundation.py`
- `agents/orchestrator.py`
- `agents/base.py`

---

### ATF0-2 建立文件工具调用测试

**目标**：证明 `REACT_LOOP_ENABLED=1` 不是只开配置，而是 Agent 真能触发文件工具。

**建议测试**：
- fake LLM 返回 `write_document` tool call。
- `BaseAgent._handle_react()` 调用 fake tool manager。
- 验证输出 trace 中包含 `write_document`，且结果写入 `DOCFLOW_OUTPUT_DIR` 下的临时文件。

---

## Phase 1：ReAct 工具可见性修复

**对应需求**：R-ATF01

### ATF1-1 调整工具注册与注入顺序

当前 `api/main.py` 的风险是先调用 `_orchestrator.inject_tool_manager(_tool_manager)`，后续才注册 knowledge/web/document/file tools。建议改成：

```text
1. 初始化 _tool_manager
2. 注册 agent_memory_search
3. 注册 knowledge_search
4. 注册 web_search
5. 注册 document skills
6. 注册 file tools
7. 创建 document worker / react executor
8. 最后再按 REACT_LOOP_ENABLED 注入 tool manager
```

这样启动时已有 Agent 可以一次性拿到完整工具列表。

---

### ATF1-2 懒创建 Agent 后自动注入

`agents/orchestrator.py::_get_or_create_agent()` 新建 Agent 后应立即：

```python
if self._tool_manager is not None:
    self._pool[key].inject_tool_manager(self._tool_manager)
```

同时保留旧路径不变。

---

### ATF1-3 refresh/reinject 机制

如果未来运行期动态注册工具，需要有显式刷新入口：

```python
def refresh_agent_tools(self) -> None:
    if self._tool_manager is None:
        return
    for agent in all_agents:
        agent.inject_tool_manager(self._tool_manager)
```

这一步不是必须暴露 API，但需要测试覆盖。

---

## Phase 2：文件工具与权限闭环

**对应需求**：R-ATF02、R-ATF03

### ATF2-1 文件工具加入 Agent 白名单

建议白名单：

| Agent | 文件工具 |
|---|---|
| general | `write_document`、`read_document`、`edit_document`、`list_documents`、`export_document` |
| technical | `read_document`、`list_documents` |
| review | `read_document`、`edit_document`、`list_documents` |
| escalation | 无 |

**修改文件**：
- `mcp/tool_manager.py`
- `tests/test_function_calling.py`
- `tests/test_agent_toolchain_foundation.py`

---

### ATF2-2 端到端验证 Agent 写/读文件

**验收场景**：

```text
用户：帮我生成一份测试报告并保存为 report.md
LLM tool call：write_document(path="report.md", content="...")
系统：文件落到 DOCFLOW_OUTPUT_DIR/report.md
trace：出现 write_document 且 success=true
```

测试中使用临时 output 目录，避免污染真实 `output/`。

---

### ATF2-3 `permission_level` 请求透传

**修改点**：
- `api/main.py::DocumentChatRequest` 增加 `permission_level: str = "default"`。
- `OrcReq` 或 tool call context 中传入 `permission_level`。
- 前端 `chatWithDocument()` 已发送 `permission_level`，后端需要接住。

---

### ATF2-4 权限审批 API

最小 API：

| API | 用途 |
|---|---|
| `GET /permissions/pending` | 查询当前 pending 审批 |
| `POST /permissions/{approval_id}/approve` | 批准 |
| `POST /permissions/{approval_id}/deny` | 拒绝 |

第一阶段可以只支持单进程内存态，文档中明确不是跨重启持久化审批。

pending 审批记录必须包含足够恢复原工具调用的信息：

```python
{
  "approval_id": "...",
  "tool_name": "write_document",
  "params": {...},
  "context": {...},
  "request_id": "...",
  "user_id": "...",
  "conv_id": "...",
  "status": "pending|approved|denied|expired",
  "created_at": "...",
  "expires_at": "..."
}
```

否则 approve API 只能改变审批状态，不能继续或重放原工具动作。第一阶段可选择：

| 策略 | 行为 | 约束 |
|---|---|---|
| replay-on-approve | approve 后后端立即重放原工具调用 | P0 正式验收策略；需要保存完整 `tool_name/params/context` |
| retry-by-user | approve 后返回“已批准，请重新发送/继续执行” | 仅作为临时降级体验，不满足完整 R-ATF03 验收 |

无论采用哪种策略，deny/expire 都必须写入 trace 或等价审计记录。

---

### ATF2-5 前端审批 UI 最小闭环

前端最小实现：
- 当 chat response 或 SSE 中出现 `approval_id` 时，在消息下方显示审批条。
- 提供“允许”“拒绝”两个按钮。
- 调用 approve/deny API。
- 审批后根据后端策略展示结果：P0 目标是 `replay-on-approve` 显示执行结果；`retry-by-user` 只能作为临时降级提示。

---

## Phase 3：DG-P1 调用稳定性底座

**对应需求**：R-ATF04

### ATF3-1 `ContextCompactor`

新增 `agents/context_compactor.py`：

| 层级 | 行为 | API 成本 |
|---|---|---|
| L1 | snip compact：保留头部和尾部，裁掉中间旧消息 | 0 |
| L2 | micro compact：旧 tool result 替换为占位摘要 | 0 |
| L3 | summary compact：轻量 LLM 总结旧上下文 | 1 次 |
| L4 | reactive compact：prompt_too_long 后激进裁剪 | 0 |

`BaseAgent._manage_message_window()` 改为委托 compactor。

---

### ATF3-2 `finish_reason=length` 恢复

`BaseAgent._call_llm_with_tools()`：
- 第一次 `finish_reason == "length"`：提升 `max_tokens` 后重试。
- 第二次仍截断：追加续写提示，最多 3 次。
- 不把半截输出作为最终答案写入 memory。

---

### ATF3-3 `prompt_too_long` 恢复

捕获 context length / prompt_too_long 类错误：
- 执行 L4 reactive compact。
- 重试一次。
- 仍失败则友好降级，不返回裸异常。

---

### ATF3-4 Trace 与测试

新增测试：
- 长 tool result 被 L2 压缩。
- `finish_reason=length` 触发 max_tokens 升级。
- `prompt_too_long` 触发 reactive compact。
- 压缩/恢复事件出现在日志或 trace summary 中。

---

## Phase 4：Agentic RAG metadata 合同

**对应需求**：R-ATF05

### ATF4-1 扩展索引 metadata

metadata 合同必须覆盖两条检索路径：

| 路径 | 入口 | 需要处理 |
|---|---|---|
| 全局知识库 | `knowledge_search` → `KnowledgeBase` / `knowledge_hybrid_handler` | `mcp/knowledge_base.py`、`api/main.py::knowledge_hybrid_handler` |
| 用户上传文档 | `doc_search` → `DocumentSkillService.search_handler` → `DocumentKnowledgeBase` | `mcp/document_knowledge_base.py`、`mcp/document_skills.py` |

`DocumentKnowledgeBase.index_document()` 和 `KnowledgeBase.add_documents()` 写入：

```text
doc_id
title
file_type
chunk_index
total_chunks
created_at
doc_date
version
status
source_authority
```

默认值：

| 字段 | 默认 |
|---|---|
| `doc_date` | `created_at` |
| `version` | `unknown` |
| `status` | `unknown` |
| `source_authority` | `unknown` |

---

### ATF4-2 检索结果透传 metadata

`DocumentKnowledgeBase.search()` 与 `KnowledgeBase.search()` 返回项增加：

```python
{
  "content": "...",
  "score": 0.82,
  "raw_similarity_score": 0.82,
  "metadata": {...},
  "source_authority": "official|draft|archived|unknown",
}
```

保留现有展开字段，避免破坏前端和测试。

---

### ATF4-3 Hybrid handler 不丢 metadata

`api/main.py::knowledge_hybrid_handler()` 当前只返回少数字段。需要保留：

```text
metadata
raw_similarity_score
retrieval_mode
source_authority
doc_id/title/chunk
```

这一步是 R-RAG04 加权和 R-RAG06 缺口检测的直接前置。

`mcp/document_skills.py::DocumentSkillService.search_handler()` 也必须保持 `DocumentKnowledgeBase.search()` 返回的 metadata 不被二次裁剪。

---

### ATF4-4 前置测试数据

准备最少 3 类测试数据：
- 同主题正式版与草稿版，ATF 阶段只验证 metadata 字段和透传，不验证排序。
- 同指标两个不同数值，供 R-RAG05 冲突检测。
- 低分/无结果/单一来源，供 R-RAG06 缺口检测。

职责边界：

| 阶段 | 验证内容 |
|---|---|
| ATF4 | `metadata` 存在、默认值正确、检索和 hybrid handler 不丢字段 |
| R-RAG04 | 正式版优先、草稿降权、过期文档降权等排序/加权行为 |

---

## Phase 5：per-request Web Search 开关

**对应需求**：R-ATF06

### ATF5-1 前端发送 `web_search_enabled`

`frontend/src/api/docflow.ts::chatWithDocument()` 增加字段：

```ts
web_search_enabled: args.webSearchEnabled ?? false
```

`App.tsx` 调用时传入 `webSearchEnabled`。

---

### ATF5-2 后端控制 web search 可用性

`DocumentChatRequest` 增加：

```python
web_search_enabled: bool = False
```

`agents.base.Request` 同步增加：

```python
web_search_enabled: bool = False
```

当关闭时：
- `BaseAgent._handle_react(req)` 每次请求复制一份 `self._available_tools`，再按 `req.web_search_enabled` 过滤掉 `web_search`，让 LLM 看不到该工具。
- 不得修改全局 `self._available_tools` 或 `MCPToolManager._AGENT_TOOL_WHITELIST`，避免跨会话开关串扰。
- planner fallback 不主动加入 `web_search`。
- `ToolManager.call()` 或等价执行入口按 request context 做防御性拒绝，防止模型或后续代码绕过前置过滤。

当开启时：
- R-RAG06 缺口检测可选择 `web_search` 作为补充工具。

建议测试：

| 场景 | 预期 |
|---|---|
| `web_search_enabled=false` + 时效关键词 | function definitions 不含 `web_search`，planner 不规划，直接 call 被拒绝 |
| `web_search_enabled=true` + 时效关键词 | `web_search` 可见且可被 planner/LLM 调用 |

---

## Phase 6：文档状态校正

**对应需求**：R-ATF07

修改：
- `doc/IMPLEMENTATION_TRACKER.md`
- `doc/plans/DOCUMENT_GENERATION_PLAN.md`
- `doc/requirements/DOCUMENT_GENERATION_REQUIREMENT.md`

目标：
- DG Phase 0 统一表述为“文件工具/权限/Hook 骨架完成，端到端产品闭环仍需 ATF”。
- `ATF-P0` 保持排在 `DG-P1` 之前；该入口已在总跟踪表中完成，后续实现时只更新状态。
- `DG-P1` 开工条件引用本计划验收结果。

---

## 推荐执行顺序

| 顺序 | 任务 | 原因 |
|---|---|---|
| 1 | ATF0-1/0-2 | 先把当前问题固化成测试，避免修完又回退 |
| 2 | ATF1-1/1-2 | 没有工具可见性，后续 DG/RAG 都不可验证 |
| 3 | ATF2-1/2-2 | 文件工具必须能被 Agent 调用，DG-P1 才有意义 |
| 4 | ATF2-3/2-4 | 写工具上线必须配审批闭环 |
| 5 | ATF3 | DG-P1 长文档生成的稳定性底座 |
| 6 | ATF4 | R-RAG04/05/06 的 metadata 前置 |
| 7 | ATF5/6 | 补齐体验开关和文档口径 |

---

## 完成标准

```text
1. ModelRegistry 懒创建 Agent 后有 tool manager 和可见工具。
2. REACT_LOOP_ENABLED=1 时，Agent 可实际调用 write_document/read_document。
3. 文件写入、覆盖、导出至少有 replay-on-approve 审批闭环和 trace。
4. 长上下文/截断/上下文超限有可测试恢复路径。
5. knowledge_search/doc_search 检索结果均包含 metadata、raw_similarity_score、source_authority。
6. 总跟踪表中 ATF-P0 位于 DG-P1 之前。
```

进入后续路线的条件：

```text
DG-P1：完成 R-ATF01/02/03/04 后可进入，不要求 ATF4/5/6 全部完成。
DG-P2：任务系统 + 后台执行 + 团队协议
R-RAG04/05/06：完成 R-ATF05 后可进入。
```
