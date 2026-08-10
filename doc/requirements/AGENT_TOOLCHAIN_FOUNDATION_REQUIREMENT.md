# DocFlow Agent 工具链前置底座 — 需求规格

日期：2026-06-11
状态：已实现（2026-06-11）

> 文档定位：记录在启动 `DG-P1`、`DG-P2`、`R-RAG04/05/06` 之前必须先修复的 Agent 工具链、文件工具、权限审批和 RAG metadata 底座问题。
> 何时阅读：准备做文档生成 Phase 1/2、Agentic RAG、OpenClaw 式安全 Action Loop，或发现 ReAct/文件工具“配置已开但实际不可用”时阅读。
> 不负责：不展开 DG-P1/DG-P2/R-RAG04/05/06 的完整业务实现；执行步骤看 `../plans/AGENT_TOOLCHAIN_FOUNDATION_PLAN.md`。

---

## 1. 背景结论

当前总表中 `DG-P1`、`DG-P2`、`R-RAG04/05/06` 都标记为未开始。2026-06-11 已先完成这些功能开工前的底层链路修复：

```text
ReAct / ToolManager / File Tools / Permission / RAG Metadata
```

这些问题在实现前会导致：

- 文件工具注册了，但 Agent 的 function calling 工具列表里看不到。
- `REACT_LOOP_ENABLED=1` 和 `FILE_TOOLS_ENABLED=1` 已配置，但实际对话仍不能稳定调用文件工具。
- 权限门已有内存骨架，但没有可审批、可拒绝、可追踪的产品闭环。
- DG-P1 需要长上下文压缩和截断恢复，但当前仅有简化消息窗口管理。
- Agentic RAG 需要源日期、状态、权威性和完整 metadata，但检索结果目前没有稳定透传这些字段。

所以本需求是 `DG-P1`、`DG-P2`、`R-RAG04/05/06` 的前置安全底座。当前代码实现已达到本文的 ATF 验收线；后续 `DG-P1` 可在 R-ATF01/02/03/04 基础上继续推进，`R-RAG04/05/06` 可在 R-ATF05 基础上继续推进。

---

## 2. 已处理的真实差距

| 方向 | 当前事实 | 风险 | 前置等级 |
|---|---|---|---|
| ToolManager 注入 | 已改为工具注册完成后统一注入；`ModelRegistry` 懒创建 Agent 会立即继承 tool manager | ReAct 开启后 Agent 可见当前白名单工具 | P0 |
| 文件工具可见性 | 文件工具已进入 Agent 白名单，并新增 ReAct 写入临时 output 的回归测试 | 文档生成可通过 Agent tool call 创建 artifact | P0 |
| 权限审批闭环 | 已新增 pending / approve / deny API、前端最小审批条、`permission_level` 透传、`replay-on-approve` | 写入类文件工具可审批、可拒绝、可重放、可审计 | P0 |
| 上下文压缩与 LLM 恢复 | 已新增 `ContextCompactor`，`_call_llm_with_tools()` 支持 length 重试、续写和 prompt_too_long reactive compact | DG-P1 长文档生成具备底层恢复路径 | P1 |
| RAG metadata | `KnowledgeBase` / `DocumentKnowledgeBase` 已写入并透传 metadata 合同；hybrid handler 保留 metadata/raw score | R-RAG04/05/06 可基于 metadata 做后续加权、冲突和缺口判断 | P1 |
| Web 搜索请求开关 | 前端 `webSearchEnabled` 已发送到后端；`Request`、function definitions 和 `ToolManager.call()` 均做请求级控制 | R-RAG06 可按用户选择决定是否允许外部搜索 | P2 |
| 文档状态一致性 | 本文、执行计划和总 tracker 已同步 ATF 完成状态 | 后续接手可从 tracker 直接判断 DG-P1/R-RAG 前置条件 | P2 |

---

## 3. 需求列表

### R-ATF01：修复 ToolManager 注入时序与懒创建 Agent 工具可见性

**优先级**：P0

**描述**：确保所有已注册工具在 ReAct Agent 的 function calling 工具列表中稳定可见，尤其是 `ModelRegistry` 模式下 `_get_or_create_agent()` 懒创建的 Agent。

**验收标准**：
- [x] `ModelRegistry` 模式下，懒创建 Agent 后 `agent._tool_manager is not None`。
- [x] 懒创建 Agent 后 `agent._available_tools` 包含当前白名单允许的工具。
- [x] 工具注册发生在注入前，或注册后有明确的 refresh/reinject 机制。
- [x] 新增测试覆盖“启动时注入”和“懒创建后注入”两条路径。
- [x] 不破坏无 `ModelRegistry` 的旧一维 Agent 池路径。

---

### R-ATF02：文件工具进入 Agent 白名单并完成端到端调用

**优先级**：P0

**描述**：`write_document`、`read_document`、`edit_document`、`list_documents`、`export_document` 注册后，应按 Agent 类型进入受控白名单，使文档生成链路能真正创建和读取 artifact。

**验收标准**：
- [x] `general` Agent 可见 `write_document`、`read_document`、`edit_document`、`list_documents`、`export_document`。
- [x] `technical` Agent 至少可见 `read_document`、`list_documents`。
- [x] `review` Agent 至少可见 `read_document`、`edit_document`、`list_documents`。
- [x] `escalation` Agent 仍默认无工具。
- [x] 有端到端测试证明 `REACT_LOOP_ENABLED=1` 时 Agent 可通过 tool call 触发文件工具。
- [x] 文件工具仍受 `DOCFLOW_OUTPUT_DIR` 限制，不允许路径穿越。

---

### R-ATF03：权限审批形成后端闭环并透传前端权限级别

**优先级**：P0

**描述**：把当前内存态 `PermissionGate` 从“返回 approval_id”推进到可操作的审批闭环，至少支持查询 pending 审批、批准、拒绝，并让前端的 `permissionLevel` 真正进入后端请求。

**验收标准**：
- [x] `DocumentChatRequest` 接收 `permission_level` 字段。
- [x] 前端 `permissionLevel` 请求体被后端接收并进入工具调用 context。
- [x] 新增审批 API：查询 pending、approve、deny。
- [x] pending 审批必须保存 `tool_name`、`params`、`context`、`request_id`、`user_id`、`conv_id`，否则 approve 后无法恢复原工具调用。
- [x] P0 验收必须采用 `replay-on-approve`：审批批准后由后端继续或重放原工具动作；拒绝后 trace 记录拒绝原因。
- [x] `retry-by-user` 只能作为临时降级体验，不满足完整 R-ATF03 验收。
- [x] 审批请求有超时策略，超时默认拒绝。
- [x] `ToolTrace` 或等价审计记录中可看到 `approval_id`、审批状态、拒绝原因。

---

### R-ATF04：补齐 DG-P1 所需的上下文压缩与 LLM 截断恢复底座

**优先级**：P1

**描述**：在启动子 Agent、自规划和长文档生成前，先让 Agent 循环具备稳定的 message window 压缩、截断恢复和上下文超限恢复。

**验收标准**：
- [x] 新增或落地 `ContextCompactor`，至少包含 L1 snip、L2 tool result micro compact、L3 summary、L4 reactive compact。
- [x] `_call_llm_with_tools()` 检测 `finish_reason == "length"` 后可升级 `max_tokens` 重试。
- [x] 截断后支持续写，且不会把半截输出误当成最终答案。
- [x] `prompt_too_long` 或 context length 类错误可触发 reactive compact 后重试。
- [x] trace 或日志记录压缩层级、压缩前后消息数、是否发生 max_tokens 升级。

---

### R-ATF05：建立 Agentic RAG metadata 合同

**优先级**：P1

**描述**：R-RAG04/05/06 依赖源日期、状态、权威性、原始相似度、文档/片段来源等字段。先定义并透传统一 metadata 合同，再实现加权、冲突和缺口判断。

**验收标准**：
- [x] 文档索引 metadata 至少包含 `doc_id`、`title`、`file_type`、`created_at`、`doc_date`、`version`、`status`、`source_authority`。
- [x] 检索结果返回 `metadata` 原始字段或等价展开字段。
- [x] Hybrid handler 不丢弃 `metadata`、`raw_similarity_score`、`retrieval_mode`。
- [x] metadata 合同同时覆盖 `KnowledgeBase`、`DocumentKnowledgeBase`、`doc_search` 和 `knowledge_search` 两条检索路径。
- [x] 上传端无法提取 `doc_date/status` 时有稳定默认值，不影响索引。
- [x] 测试覆盖字段存在、默认值、透传和 `metadata` 缺失降级为 `unknown`。
- [x] 不在 ATF 阶段实现“正式版优先”“草稿降权”等排序行为；这些属于 R-RAG04 的源权威性加权。

---

### R-ATF06：补齐 per-request Web Search 开关

**优先级**：P2

**描述**：前端“网页搜索”开关应当进入后端请求，使 Agentic RAG 缺口补充检索可以按用户选择决定是否允许外部搜索。

**验收标准**：
- [x] 前端 `webSearchEnabled` 发送到 `/documents/chat`。
- [x] `DocumentChatRequest` 接收 `web_search_enabled` 字段。
- [x] `agents.base.Request` 增加 `web_search_enabled: bool = False`，让 Agent 内部能读取请求级开关。
- [x] 生成 function calling tool definitions 前按 `web_search_enabled` 过滤 `web_search`，避免关闭时仍暴露给 LLM。
- [x] `BaseAgent._handle_react(req)` 每次请求复制一份 tools 后过滤，不得修改全局 `_available_tools`，避免跨会话开关串扰。
- [x] `ToolManager.call()` 或等价执行入口按 request context 做防御性拒绝，避免模型绕过前置过滤直接调用 `web_search`。
- [x] ReAct planner fallback 能读取该字段，决定是否规划 `web_search`。
- [x] 关闭时，即使 query 命中时效关键词，也不调用 web search。
- [x] 开启时，缺口检测可选择 web search 作为补充工具。

---

### R-ATF07：校正文档状态口径

**优先级**：P2

**描述**：需求文档、计划文档、总跟踪表需要统一“骨架完成”和“产品闭环完成”的状态口径。

**验收标准**：
- [x] DG Phase 0 明确标注为“基础设施骨架完成”，而非完整文档生成闭环完成。
- [x] `DG-P1` 开工前必须完成 R-ATF01/02/03/04；不要求 R-ATF05/06/07 全部完成。
- [x] 总跟踪表的下一步顺序已把本前置线放在 `DG-P1` 之前，并已在代码实现后更新状态。

---

## 4. 与现有路线的关系

| 现有路线 | 关系 |
|---|---|
| `DG-P1` | 依赖 R-ATF01/02/03/04。没有可见文件工具、审批闭环和压缩恢复，长文档生成不可稳定上线。 |
| `DG-P2` | 依赖 R-ATF03，后续任务系统和后台执行必须继承审批、trace 和 workspace 约束。 |
| `R-RAG04/05/06` | 依赖 R-ATF05，先有 metadata 合同再做源权威性、冲突检测和缺口感知。 |
| `OA-P0` | 与 R-ATF01/02/03 高度重合；本需求可作为 OpenClaw 式安全 Action Loop 的前半段。 |
| `MODEL_SWITCHING` | 依赖 R-ATF01；`ModelRegistry` 懒创建 Agent 必须拿到 tool manager。 |

---

## 5. 不允许遗漏的验收线

```text
1. 不能只在 docker-compose 中打开开关，必须验证实际 Agent 可见并可调用工具。
2. 文件写入工具上线前必须经过权限门，且审批结果可审计。
3. ModelRegistry 懒创建 Agent 不能绕过 tool manager 注入。
4. RAG 检索结果必须保留足够 metadata，不能只返回 title/content/score。
5. 文档中必须区分“基础设施骨架完成”和“端到端产品闭环完成”。
```

## 6. 实施与验证记录

**完成日期**：2026-06-11

**核心落地文件**：
- `agents/orchestrator.py`：注册完成后刷新工具；ModelRegistry 懒创建 Agent 自动注入 tool manager。
- `agents/base.py`、`agents/context_compactor.py`：请求级工具过滤、上下文压缩、length/prompt_too_long 恢复。
- `mcp/tool_manager.py`：文件工具白名单、`web_search` 防御性执行开关。
- `agents/permission.py`、`api/main.py`：可恢复 pending approval、approve/deny API、`replay-on-approve`。
- `mcp/knowledge_base.py`、`mcp/document_knowledge_base.py`：统一 metadata 合同和检索结果透传。
- `frontend/src/App.tsx`、`frontend/src/api/docflow.ts`：`webSearchEnabled` 请求透传和最小审批 UI。

**验证命令**：

```text
python -m pytest tests -q                    # 501 passed, 9 subtests passed
npm test -- --run                            # 32 passed
npm run build                                # tsc + vite build passed
```

**说明**：仓库根目录已配置 `pytest.ini`，正式单元测试收集范围为 `tests/`；直接执行 `python -m pytest` 不会再误收集 `scripts/` 下的本地联调脚本。
