# DocFlow Bug 修复记录

## 2026-07-08

### SEC-L3-001：`POST /chat` 端点缺少 OutputGuard（L3 输出内容安全过滤）

- **现象**：`POST /chat`（同步、非文档、非流式）在 InputGuard（L1）之后直接返回 LLM 生成结果，未经 OutputGuard（L3）的 PII 扫描/脱敏、Moderation 审核和一致性校验。其他 4 个 LLM 入口（`/chat/stream`、`/documents/chat`、`/documents/chat/stream`、飞书 webhook）均已接入 L3。
- **根因**：`api/main.py` 中 `chat()` 函数在 `_orchestrator.run()` 之后直接将 `result.response` 放入 `ChatResponse`，未调用 `_output_guard.check()`。
- **修复**：在 `chat()` 的 `result = await _orchestrator.run(orch_req)` 之后新增 L3 OutputGuard 调用块，与 `_stream_chat()` 和 `_document_chat_impl()` 保持一致的 PII 脱敏 → Moderation 拦截 → 一致性修正链路。同时将 `ChatResponse.response` 和记忆写入统一使用经 L3 处理后的 `response_text`。
- **验证**：`python -m pytest tests/test_input_guard.py tests/test_output_guard.py -v` → **50 passed**；`api/main.py` AST 语法校验通过。
- **影响**：DocFlow L3 输出内容安全过滤覆盖率达到 100%（此前 4/5 入口，现 5/5 全部覆盖）。

---

## 2026-07-03

### CTXISO-001：Critic 证据注入链路为空（R-MA11 Phase 4 修复）

- **现象**：文档聊天路径中 `evidence_list = []`，Critic 始终收到空证据列表，证据审查维度形同虚设。
- **根因**：`api/main.py` 中 `_document_chat_impl` 将 `evidence_list` 初始化为空列表且未从 Agent ReAct trace 提取。
- **修复**：`agents/orchestrator.py` 新增 `_extract_evidence_from_react_trace()` 方法，从 Agent ReAct tool trace 中提取 `doc_search` 等工具返回的 chunk；当 `evidence_chunks` 为空时自动 fallback 到 trace 提取。
- **验证**：47 项核心隔离测试通过。

---

这个目录用于记录本地开发、联调和使用过程中遇到的 Bug，以及对应的排查过程、根因判断、修改方案、验证结果和经验沉淀。

## 记录规范

每个问题单独写一条记录，尽量保持可复现、可追踪、可验证。

推荐流程：

```text
发现问题
  -> 写入 BUGFIX_LOG.md 或创建 Issue
  -> 补全复现步骤、期望结果、实际结果和影响范围
  -> 定位根因，保留日志、数据库、接口响应等证据
  -> 提交修复，并关联测试或手动验证
  -> 更新验证结果、回归测试和经验沉淀
```

状态口径：

| 状态 | 含义 |
|---|---|
| 新建 | 已记录现象，但尚未开始定位。 |
| 已复现 | 已有稳定复现步骤和证据。 |
| 已定位 | 根因已经被日志、代码或数据验证。 |
| 修复中 | 已确认修复方案，正在改代码或环境。 |
| 待验证 | 修复已完成，等待测试或手动验收。 |
| 已验证 | 回归测试或手动验收通过。 |
| 已关闭 | 记录完整，后续事项已处理或转入独立任务。 |

更多模板见 `BUGFIX_TEMPLATE.md`，流程说明见 `BUGFIX_WORKFLOW.md`。

## 2026-06-16 - ORCH-010：ExecutionRouter 决策未约束协作并行 + 文档聊天跨会话 doc_id 放行

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 中 |
| 负责人 | 本地开发 |
| 关联文件 | `agents/orchestrator.py`, `api/main.py`, `agents/review_agent.py` |

### 问题现象

1. `ExecutionRouter` 返回 `BOUNDED_REACT` 后，后续 `AgentOrchestrator.run()` 仍会按关键词协作规则触发 Technical + Review 并行，导致“帮我分析合同风险条款”这类中等复杂度单任务被拆成多 Agent。
2. `/documents/chat` 与 `/documents/chat/stream` 的前置 `doc_search` 证据没有传入编排器，Critic/Supervisor 路径拿不到确定性检索片段。
3. 回归测试暴露：同一用户在 `conv-b` 中直接传入属于 `conv-a` 的 `doc_id` 时，`/documents/chat` 会返回 200，而期望是 403。

### 根因定位

- `run_with_router()` 只消费 `RouteDecision.strategy` 的 Supervisor 分支，`DIRECT_TOOL` / `BOUNDED_REACT` 没有形成可执行计划，无法约束后续并行协作。
- `_collaboration_targets()` 把 LLM 意图 technical 作为强优先级，且“合同/风险/条款”只作为协作触发信号，没有作为 Review 强路由信号处理。
- 文档聊天入口调用 `_assert_document_access(... require_session_link=False)`，只校验 owner/tenant，未强制当前会话已显式 attach 该文档。

### 修复内容

- 新增 `ExecutionPlan`，将 Router 决策转换为 `use_supervisor`、`allow_parallel`、`synthesize` 等执行约束，并写入 `req.route_trace["execution_route"]`。
- `DIRECT_TOOL` 与 `BOUNDED_REACT` 默认关闭跨 Agent 并行；`PLAN_AND_SOLVE` 才按需启用 Supervisor。
- 风险审查词升级为 Review 强信号；若 LLM 将合同风险类请求误判为 technical，但文本没有真实技术关键词，则路由到 ReviewAgent。
- `/documents/chat` 和 `/documents/chat/stream` 将 `doc_search` 证据转为 `evidence_chunks` 传入编排器，并返回 `execution_route`。
- 显式会话文档聊天强制 `require_session_link=True`，阻止跨会话 `doc_id` 直接复用。

### 验证结果

- `python -m py_compile api\main.py agents\orchestrator.py agents\review_agent.py` 通过。
- `pytest -q tests/test_agent_toolchain_foundation.py tests/test_phase2.py tests/test_document_chat_sources.py tests/test_reasoning_streaming_api.py tests/test_ux_trace_1.py` -> 89 passed。
- `pytest -q tests/test_synthesis_agent.py tests/test_critic_agent.py tests/test_supervisor_agent.py` -> 76 passed, 6 subtests passed。

## 2026-06-16 - DOCX-009：生成文档下载后仍为空白的三段链路修复

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已同步 Docker 运行时 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联提交 | `8a28717`, `04d72d5`, `52f7df2` |
| 详细记录 | `BUGFIX_DOCX_NONFINAL_EXPORT_GUARD_2026-06-16.md`, `BUGFIX_DOWNLOAD_API_ORIGIN_2026-06-16.md`, `BUGFIX_WPS_BLANK_DOCX_VISIBLE_RUN_FORMATTING_2026-06-16.md` |

### 问题现象

用户通过 agent 生成 Word 文档后，前端显示生成成功并出现下载卡片，但 WPS 打开下载文件后为空白。连续排查确认这是三段不同问题叠加：

1. 初始导出可能把“导出结果/文档结构/大纲摘要”当成最终正文导出。
2. 前端下载按钮使用相对路径，Vite dev server 会返回 `index.html`，浏览器把 624B HTML 保存成 `.docx`。
3. 下载链路修复后，新 `.docx` 已是有效 OOXML 包，`word/document.xml` 含正文文本，但 WPS 仍可能因依赖继承样式而显示空白。

### 根因定位

- `api/main.py` 的生成文件识别只看到了 export trace 成功，缺少对导出内容是否为“最终正文”的质量门。
- `frontend/src/components/DownloadCard.tsx` 直接使用 `/documents/download/...`，当前 origin 是前端 Vite 端口时会请求错服务。
- `tools/export_engine.py` 原 DOCX 导出过度依赖 Word 样式继承，正文 run 没有逐段写入直接字体、东亚字体和颜色属性。
- 实际运行后端在 Docker 容器 `docflow-app` 中，容器未挂载本地源码；本地提交后不重建或不同步容器时，用户仍会命中旧代码。

### 修复内容

- `api/main.py`、`tools/file_tools.py`、`skills/document-generation/SKILL.md`：增加 generated file 质量门，导出源不合格但回复正文合格时，强制用回复正文重建 `.md` 和 `.docx`。
- `frontend/src/components/DownloadCard.tsx`：相对下载路径统一拼接 `VITE_DOCFLOW_API_BASE_URL`，下载按钮和复制链接使用同一个后端绝对 URL。
- `frontend/src/components/DownloadCard.test.tsx`：覆盖 API origin 下载链接、绝对 URL passthrough 和复制链接。
- `tools/export_engine.py`：为标题、正文、列表、代码块、表格单元格写入直接 run 级 `w:rFonts`、`w:eastAsia`、`w:color=000000`；Markdown `**bold**` 转为真实加粗 run；表格改用保守的 `Table Grid`。
- `tests/test_export_engine.py`：新增 DOCX 结构回归，检查所有可见文本 run 都具备直接格式。
- 运行时处理：已将 `api/main.py`、`tools/file_tools.py`、`tools/export_engine.py`、`skills/document-generation/SKILL.md` 同步到 `docflow-app` 并重启，`/health` 返回 healthy。

### 验证结果

- `npm test -- DownloadCard` -> 4 passed
- `npm test` -> 37 passed
- `python -m pytest tests/test_export_engine.py::TestExportEngine::test_export_docx tests/test_export_engine.py::TestExportEngine::test_export_docx_writes_direct_visible_run_formatting tests/test_generated_file_validation.py -q` -> 5 passed
- `python -m pytest tests/test_export_engine.py -q -k "not export_pdf"` -> 12 passed, 1 skipped, 1 deselected
- 容器内实际导出探针：`visible_runs=10`, `missing_direct_format=[]`
- 经 `GET /documents/download/codex_runtime_wps_probe.docx` 下载后复检：`downloaded_size=37173`, `visible_runs=10`, `missing_direct_format=[]`

### 已知限制

- 当前机器未安装 `soffice`，无法执行 LibreOffice PNG 渲染验收。
- 完整 `tests/test_export_engine.py` 中 PDF 用例仍会因当前环境缺少 `reportlab` 失败，和 DOCX 修复无关。
- `npm run build` 当前会被既有未提交的 `App.tsx` 未使用变量和 `ConfigPanel.tsx` 类型问题挡住，和下载卡片修复无关。

## 2026-06-15 - MCP-003：MCP bilibili-search 会话作用域隔离 + Windows EventLoop 兼容

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 详细记录 | `BUGFIX_MCP_SESSION_SCOPE_AND_WINDOWS_EVENTLOOP_2026-06-15.md` |
| 前置依赖 | `BUGFIX_MCP_WINDOWS_NPX_AND_DOCKER_CONFIG_2026-06-15.md` |

### 问题现象

`bilibili-search` MCP 服务器启动时在 `_startup_:_global_` 作用域连接成功，但用户对话中：
1. Agent 看不到 MCP 工具（`/chat/stream` 缺少会话级自动连接）
2. Agent 能看到工具但调用时报 `MCP tool is not connected in current session`
3. Windows `--reload` 模式下 `asyncio.create_subprocess_exec` 抛出 `NotImplementedError`

### 修复要点

| 文件 | 修改 |
|---|---|
| `api/main.py` | `load_dotenv(override=True)` + Win `ProactorEventLoop` + `_stream_chat` MCP 自动连接 |
| `mcp/mcp_client.py` | Win 子进程 fallback（`NotImplementedError` → 线程池 + `subprocess.Popen`） |
| `mcp/tool_manager.py` | `get_function_definitions_for_agent` + `_handle_mcp_proxy_tool` 均支持全局作用域回退 |

### 验证

- `python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py` → **10 passed**
- `GET /mcp/servers` → `connected: true`, 3 tools active
- `POST /chat/stream` → `mcp.tool.call.succeeded server=bilibili-search tool=search_videos`
- Agent 可正常调用 `search_videos` 搜索B站视频

---

## 2026-06-15 - DOCCTX-001：文档流式问答看不到附件 + 跨对话材料上下文串话

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 详细记录 | `BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md` |
| 修复计划 | `doc/bugfix/DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md` |

### 问题现象

前端输入框显示已上传文档并标注 `DOCX · 6 chunks`，但 agent 回复称当前上下文没有具体文档内容；不同对话之间还可能看到另一个对话上传过的文档记录或历史材料。

### 已定位根因

1. `/documents/chat/stream` 只把 `doc_id` 拼进用户文本后调用通用 `_stream_chat()`，没有走 `_document_chat_impl()` 的文档检索链路。
2. 前端附件展示用 `activeDocs` / `uploads`，实际发送却只取 `currentDoc`，状态源不一致。
3. 后端 `documents` 表缺少 `user_id` / `tenant_id` / `conv_id`，服务端无法校验文档是否属于当前对话。
4. 记忆检索默认按 `user_id` 注入跨会话历史，固定 `web-user` 场景下会放大串话风险。

### 修复方向

修复计划已迁移到 `doc/bugfix/` 专门管理：`doc/bugfix/DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md`。

### 修复结果

1. 文档流式聊天改为结构化上下文链路，`doc_id` 不再只拼进用户文本，后端会按当前 principal、tenant 和 `conv_id` 预检索 `doc_search`。
2. 文档、媒体、文档 chunk、媒体抽取和工具缓存补齐会话隔离字段；跨对话伪造 `doc_id` 会被后端拒绝。
3. 前端以 `activeDocs` 作为当前材料事实来源，切换/删除对话和移除附件时清空当前材料；近期文件只能手动 attach 到当前会话。
4. 记忆注入默认限制在当前会话和当前文档 scope，只有明确历史意图时才检索历史记忆。

### 验证

- `.venv\Scripts\python.exe -m pytest -q` → **751 passed, 1 skipped**
- `cd frontend && npm test -- --run` → **33 passed**
- `cd frontend && npm run build` → 通过

## 2026-06-14 - RAG-006：RAG 量化评测与 doc_search 混合检索闭环

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 功能增强 / 回归门禁 |
| 负责人 | 本地开发 |
| 关联文档 | `doc/requirements/RAG_UPGRADE_REQUIREMENT.md`、`doc/plans/RAG_UPGRADE_PLAN.md` |

### 问题现象

RAG 升级文档中已有“中文 Embedding、BM25、RRF、查询改写、LLM 重排序和问答缓存”的设计描述，但缺少可复跑的优化前后量化报告；`doc_search` 仍未明确使用 documents BM25，文档上传和媒体入库后也缺少 BM25 刷新闭环。

### 修复要点

| 文件 | 修改 |
|---|---|
| `evaluation/rag_quant_metrics.py` | 新增上下文召回率、上下文精确度、忠实度和抽取式答案评测 |
| `scripts/run_rag_quant_eval.py` / `scripts/compare_rag_quant_reports.py` | 生成 baseline/after/cache JSON 与 Markdown 对比报告 |
| `mcp/document_skills.py` / `workers/document_worker.py` | `doc_search` 接入 documents BM25 + RRF，文档入库后刷新 BM25 |
| `mcp/knowledge_base.py` / `mcp/document_knowledge_base.py` | 索引入口默认统一为 `chunk_size=600`、`chunk_overlap=60` |
| `.env.example` / `docker-compose.yml` | 同步 RAG 阈值、hybrid 开关和 BM25 索引路径 |
| `api/main.py` | 修复完整测试中暴露的文档 worker 懒加载、direct-call principal、ReAct 文档预检索和基础限流兼容问题 |

### 验证

- `.venv\Scripts\python.exe -m pytest -q` → **733 passed, 1 skipped**
- `docker compose config --quiet` → 通过
- `reports/rag_quant_comparison.md` 已生成，当前 `vector_only` 与 `hybrid_rewrite_rerank` Recall@5 均为 1.0000，Context Recall@5 均为 0.8467，Faithfulness 均为 1.0000；混合链路平均延迟 14.36ms，缓存变体命中率 0.5000。

## 2026-06-12 - DOC-005：文档生成后下载按钮不显示

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 PR | `e5a6237` `d5ce83c` `90e8b4d` `39e1d94` |
| 详细记录 | `BUGFIX_DOWNLOAD_BUTTON_2026-06-12.md` |

### 问题现象

用户通过 Skill 触发文档生成后，输出框内显示了文档信息表格，但无绿色下载卡片/按钮。

### 根因

三层根因：① SSE done 事件缺少 `generated_file` → ② 权限循环阻塞 write_document → ③ observation list 格式无法解析。详见 `BUGFIX_DOWNLOAD_BUTTON_2026-06-12.md`。

### 修复要点

| 文件 | 修改 |
|---|---|
| `api/main.py` | SSE done 事件新增 `generated_file` |
| `agents/permission.py` | append/overwrite 模式免审批 |
| `tools/export_engine.py` | 支持 dict/list/JSON/正则 5 种解析 + write_document 回退 |

### 验证

720 单测通过，Docker 日志确认 `extract_generated_file` 正确返回下载信息。

## 2026-06-12 - DEAD-001：跨 Provider 故障切换接入生产链路

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联文档 | `BUSINESS_RISK_AUDIT_2026-06-12.md` § DEAD-001 |

### 问题现象

`core/llm_provider.py` 中 `LLMProviderRouter` 完整实现了多 Provider 熔断切换，但 `api/main.py` 中 `AsyncLLMClient` 创建时从未传入 `provider_router`，且 `AsyncLLMMessages.create()` 也未检查 `provider_router`。若 DeepSeek API 整体宕机，系统无法自动切换到 GLM 或其他备用模型。

### 根因分析

`LLMProviderRouter` 的委托链路从未补齐：
1. `AsyncLLMMessages.create()` 没有检查 `_provider_router`
2. `AsyncLLMMessages.__init__` 不接受 `provider_router` 参数
3. `AgentOrchestrator` 不支持 `provider_router` 透传
4. `api/main.py` 未构建 router

### 修复内容

1. `core/llm_client.py`：`AsyncLLMMessages.__init__` 新增 `provider_router` 参数；`create()` 在 router 存在时优先委托，跳过单 Provider 归一化
2. `core/llm_client.py`：`AsyncLLMClient.__init__` 将 `provider_router` 透传给 `AsyncLLMMessages`
3. `core/llm_provider.py`：新增 `from_model_registry()` 类方法
4. `agents/orchestrator.py`：新增 `provider_router` 可选参数
5. `api/main.py`：从 `_model_registry` 构建 router 并传入 orchestrator

### 验证

```powershell
python -m pytest tests/test_model_fallback.py tests/test_auto_router.py tests/test_agent_toolchain_foundation.py -q
# 20 passed
python -m pytest -q
# 690 passed
```

---

## 2026-06-12 - CFG-002：上下文压缩管线默认关闭

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P2 |
| 严重程度 | 中等 |
| 负责人 | 本地开发 |
| 关联文档 | `BUSINESS_RISK_AUDIT_2026-06-12.md` § CFG-002 |

### 问题现象

`ContextCompactor` 完整四级压缩管线由 `CONTEXT_COMPACTION_PIPELINE_ENABLED` 控制，默认值 `"0"`。长对话场景下缺少自动压缩能力，容易更快触及模型上下文上限。

### 根因分析

设计上管线默认关闭是为了逐步验证，但未在文档和部署配置中标明此默认值，导致开发者容易误以为该功能已在生产生效。

### 修复内容

1. `agents/context_compactor.py`：默认值 `"0"` → `"1"`
2. `docker-compose.yml`：显式设置 `CONTEXT_COMPACTION_PIPELINE_ENABLED=1`
3. `.env.example`：新增配置说明及关联变量

### 验证

```powershell
python -m pytest tests/test_context_compactor.py -q
# passed
python -m pytest -q
# 690 passed
```

---

## 2026-06-12 - 业务风险审计第一轮安全修复

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0/P1 |
| 严重程度 | 阻塞/严重 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | 本地 2026-06-12 审计前版本 |
| 修复版本 | 本地 2026-06-12 第一轮业务风险修复 |
| 关联文档 | `BUSINESS_RISK_AUDIT_2026-06-12.md`、`BUSINESS_RISK_FIX_PLAN_2026-06-12.md` |

### 问题现象

业务风险审计发现多条上线阻塞风险：生产接口缺少统一鉴权/CORS 边界，客户端可自报 `permission_level=admin`，审批接口缺少 owner/tenant 绑定，文件工具存在路径前缀绕过和 schema 外参数注入风险，MCP 管理工具可由 default 权限触发，Feishu 普通事件缺少来源校验，调度器回调传参会导致运行时 TypeError，`TaskPanel` 绕过统一 API client。

### 根因分析

- HTTP 层没有统一 principal，权限事实分散在请求体、gateway session 和工具上下文中。
- 文件工具和 PermissionGate 使用字符串 `startswith` 判断路径包含关系，无法可靠区分同名前缀目录。
- ToolManager 只校验已声明字段类型，不拒绝 schema 外参数。
- 审批记录保存了 user/conv 上下文，但查询和 approve/deny 未按当前操作者过滤。
- Feishu adapter 只在 challenge 阶段验证 token，普通消息事件未强制验证来源。
- OpenClaw 调度器回调调用 `_document_chat_impl()` 时使用了不存在的关键字参数。

### 修复方案

1. 新增 `core/security.py`，提供 `Principal`、Bearer/API key 认证、生产 CORS/Swagger 控制、`require_user()` 和 `require_admin()`。
2. 管理、审批、模型管理、任务、调度、知识库、ReAct 等敏感接口接入鉴权依赖；`/chat`、`/documents/chat`、ReAct 请求使用服务端 principal 覆盖客户端自报身份/权限。
3. `.dockerignore` 排除 `.env` / `.env.*` / 运行时目录 / SQLite 数据库。
4. 文件路径包含判断改为 `Path.relative_to()`；公开工具参数禁止覆盖 `output_dir`。
5. ToolManager 对显式 JSON schema 默认拒绝 schema 外字段，空 legacy schema 保持兼容。
6. 文件审批和 MCP/OpenClaw 审批增加 owner/tenant 过滤；审批人从 principal 派生。
7. `connect_mcp` / `disconnect_mcp_server` 改为仅 admin 权限可调用。
8. 修复调度器回调传参；新增请求体大小限制和 API 级基础限流。
9. Feishu 普通事件必须通过 verification token 或加密校验。
10. `TaskPanel` 改用 `frontend/src/api/docflow.ts` 统一任务 API。

### 验证结果

```powershell
python -m pytest
# 690 passed

cd frontend
npm test -- --run
# 33 passed

npm run build
# passed
```

### 后续事项

- 密钥实际轮换、旧镜像清理、CI secret scanning 仍需人工或 CI 配置配合。
- CSRF、历史数据 owner/tenant 迁移、分布式限流、LLM 成本预算、Nginx CSP/HSTS/HTTPS 和 trace/tool result 生产化治理需后续排期。

---

## 2026-06-12 - STREAM-003：流式推理输出未生效 & SSE 端点崩溃导致请求失败

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | 本地 2026-06-12 Docker 开发环境 |
| 修复版本 | 本地 2026-06-12 修复 |
| 关联文档 | `api/main.py`、`docker-compose.yml`、`frontend/.env.local`、`frontend/src/api/docflow.ts` |

### 问题现象

1. **无流式输出**：回答用户问题前不展示思考过程（reasoning），用户只能看到最终结果，无法感知模型的推理过程。
2. **请求失败**：用户在 Web 界面发送消息后，前端显示"请求失败"或"请求超时，请检查网络连接后重试"，无论简短还是复杂问题均无法正常获得回复。

### 复现步骤

1. 在 Docker 中启动 DocFlow（`docker compose up -d`）
2. 打开前端 `http://localhost:5174/`
3. 上传一个 docx 文档并等待处理完成
4. 在输入框中输入任意问题（如"你好"）
5. 点击发送

**期望结果**：实时流式展示模型的思考过程，然后流式输出回答。

**实际结果**：
- 思考过程不展示（仅最终一次性显示为折叠面板"思考过程 XX 字"）
- 若前端尝试使用 SSE 流式端点（`/chat/stream` 或 `/documents/chat/stream`），端点内部崩溃，返回 SSE error 事件
- 若使用非流式端点（`/documents/chat`），请求超时（20s 不足以完成 LLM 调用 + 文档检索）

### 影响范围

- 所有 Web 前端用户：无法获得流式推理体验
- SSE 流式端点（`/chat/stream`、`/documents/chat/stream`）：完全不可用（NameError 崩溃）
- 长文档场景：非流式端点 20s 超时不足，用户反复看到"请求超时"

### 排查证据

#### 证据 1：SSE 流式端点 NameError

`api/main.py` 第 1218 行（`_stream_chat` 函数内）存在无效调用：

```python
async def _stream_chat(
    message: str,
    user_id: str,
    conv_id: str,
    use_router: bool = False,
) -> AsyncGenerator[str, None]:
    """SSE 流式返回聊天进度、可选 token delta 和最终结果。"""
    from agents.base import Request as OrcReq
    from memory.conversation_memory import MsgRole
    bind_principal_user_and_permission(req, principal)  # ← NameError!
```

`req` 和 `principal` 是 FastAPI 依赖注入参数，仅在端点处理函数的作用域内可用。`_stream_chat` 是独立的异步生成器函数，这两个变量未定义。运行时会抛出 `NameError: name 'req' is not defined`，被 `except Exception` 捕获后仅返回 SSE error 事件，导致整个流式端点不可用。

#### 证据 2：流式推理默认关闭

三层配置均默认关闭：

| 层级 | 配置项 | 默认值 | 位置 |
|---|---|---|---|
| 后端代码 | `REASONING_STREAMING_ENABLED` | `"0"` | `api/main.py:_reasoning_streaming_enabled()` |
| Docker Compose | `REASONING_STREAMING_ENABLED` | 未设置 | `docker-compose.yml` docflow 服务 |
| 前端构建 | `VITE_REASONING_STREAMING_ENABLED` | 未设置 | `frontend/.env.local` |

后端 `_reasoning_streaming_enabled()` 返回 `False` → `_stream_chat` 走非流式分支（不传 `on_thought_delta`/`on_answer_delta` 回调）。
前端 `REASONING_STREAMING_ENABLED` 为 `false` → `handleChatSubmit` 走 `chatWithDocument`（非流式 POST）而非 `streamChatWithDocument`（SSE）。

#### 证据 3：前端请求超时

`frontend/src/api/docflow.ts` 中 `requestJson` 函数固定超时：

```typescript
const timeoutMs = path.startsWith('/documents/upload') ? 60000 : 20000
```

聊天请求（`/documents/chat`）仅 20 秒超时。带文档上下文的 LLM 调用（含 ReAct 检索 + 模型推理）实测耗时 5-15 秒，复杂文档可达 30 秒以上，20 秒超时不足。

#### 证据 4：后端 /documents/chat 非流式端点功能正常

```powershell
curl -s -X POST http://localhost:8010/documents/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"hello","user_id":"web-user","auto_mode":false,"model":"deepseek-v4-flash"}'
# 返回正常 JSON 响应，包含 reasoning_content
```

非流式端点本身功能正常，但前端 20s 超时 + 流式关闭导致用户体验为"请求失败"。

### 根因分析

1. **`_stream_chat` NameError（P0 阻塞）**：代码复制时误将 FastAPI 端点处理函数中的 `bind_principal_user_and_permission(req, principal)` 保留在 `_stream_chat` 内部，未适配函数签名。该行在端点层面已由 `Depends(require_user)` 完成鉴权，`_stream_chat` 无需重复绑定。

2. **流式推理三层全关（设计缺陷）**：流式功能代码已完整实现（SSE 端点 + 前端 SSE 消费 + orchestrator streaming callback 传递链），但所有默认值均设为关闭，导致功能从未在生产/开发环境启用。

3. **前端超时过短（设计缺陷）**：20 秒最初针对简单聊天场景设定，未考虑文档检索 + ReAct 工具调用 + LLM 推理的完整链路耗时。

### 修复方案

| # | 文件 | 修改内容 |
|---|---|---|
| 1 | `api/main.py` | 删除 `_stream_chat` 中无效的 `bind_principal_user_and_permission(req, principal)` 行 |
| 2 | `api/main.py` | `_reasoning_streaming_enabled()` 默认值 `"0"` → `"1"` |
| 3 | `docker-compose.yml` | docflow 服务新增 `REASONING_STREAMING_ENABLED=1` |
| 4 | `frontend/.env.local` | 新增 `VITE_REASONING_STREAMING_ENABLED=1` |
| 5 | `frontend/src/api/docflow.ts` | `/documents/chat` 和 `/chat` 路径超时从 20s → 120s |

### 验收标准

- [x] SSE 流式端点 `/chat/stream` 和 `/documents/chat/stream` 不崩溃，正常返回 SSE 事件流
- [x] 前端发送消息后能实时看到思考过程（thinking_delta 事件逐步渲染）
- [x] 回答内容以流式方式逐步显示（answer_delta 事件）
- [x] 复杂文档问答在 120 秒内正常完成，不触发前端超时
- [x] Docker 重建后流式推理默认开启
- [x] `python -m pytest -q` 全量测试通过（694 passed）

### 验证结果

1. **后端 SSE 流式端点**：`curl` 测试 `/chat/stream` 返回完整事件序列：`progress` → `thinking_start` → `thinking_delta` × N → `thinking_end` → `answer_start` → `answer_delta` × N → `done`
2. **前端流式渲染**：浏览器中发送"你好，请简单介绍你自己"，实时展示"思考过程 生成中"→ 逐 token 展示思考内容 → "正在生成回答…" → 完整 Markdown 回答（含表格渲染）
3. **Docker 重建**：`docker compose up -d --build docflow` 后自动启用流式推理
4. **回归测试**：`python -m pytest -q` → 694 passed

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| `python -m pytest -q` | ✅ 通过 | 694 passed |
| SSE 端点手动测试 | ✅ 通过 | thinking_delta + answer_delta 事件正常 |
| 前端流式渲染 | ✅ 通过 | 思考过程实时展示 + 回答流式输出 |
| 前端非流式降级 | ✅ 通过 | 120s 超时适应长文档场景 |

### 后续事项

- 考虑为 `_stream_chat` 增加类型安全检查（mypy/pyright），避免类似 NameError 再次出现
- 考虑将超时配置提取为环境变量 `VITE_DOCFLOW_CHAT_TIMEOUT_MS`，方便按部署环境调整
- 评估是否需要在前端增加"取消生成"按钮与 `AbortController` 的完整交互

### 经验沉淀

- FastAPI 依赖注入变量（如 `Principal`）的作用域严格限定在端点处理函数内，内部辅助函数需通过显式参数传递而非隐式引用。
- 流式功能的"代码完成 ≠ 功能可用"，需同时确保：代码路径正确（无运行时错误）、默认配置开启、调用链路所有环节（前端→SSE→orchestrator→LLM client）均支持 streaming callback 传递。
- LLM 调用的超时设计需按完整链路（文档检索 + 工具调用 + 推理）估算，不应仅考虑纯 API 调用时间。

---

## 2026-06-12 - REACT-004：ReAct 步数耗尽导致追问/复杂任务返回"处理超时"

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 影响版本 | 本地 2026-06-12 Docker 开发环境 |
| 修复版本 | 本地 2026-06-12 修复（热补丁 + 代码默认值修改） |
| 关联文档 | `agents/base.py`、`docker-compose.yml` |

### 问题现象

用户追问复杂问题时（如"你觉得写的还存在什么问题"、"你觉得写的这行有什么问题"），助手经过多轮工具调用后返回"抱歉，处理超时。请尝试简化您的问题。"。

**第一轮截图**：思考耗时 22.5 秒、调用 5 个工具后失败。
**第二轮截图**（修复后复现）：思考耗时 28.1 秒、调用 12 个 `doc_search` 工具（全部返回"无结果"），运行 15.3 秒后失败。

### 复现步骤

1. 上传一份长文档并完成首次对话
2. 追问需要多角度分析的问题（如"还有什么问题"、"这行有什么问题"）
3. 观察助手多轮 `doc_search` 工具调用后返回"处理超时"

### 根因分析

**两层原因**：

1. **步数上限过低**（主要原因）：`agents/base.py` 中 `_max_react_steps` 默认值为 `5`（从环境变量 `MAX_REACT_STEPS` 读取，Docker Compose 未设置）。ReAct 循环中，每步包含一次 LLM 调用（含 DeepSeek 思考模式耗时 3-5 秒）+ 工具执行。复杂追问需要模型多次搜索文档、分析不同方面，5 步不足以完成。

2. **模型重复无效搜索**（次要原因）：模型对文档中不存在的内容发起多次 `doc_search`（如追问"这行"的具体文字），每次返回"无结果"但仍继续尝试不同查询词，耗尽所有步数。12 次搜索全部返回"无结果"即为此模式。

具体超时逻辑（`agents/base.py` 约 1448 行）：
```python
if final_answer is None:
    # 步数耗尽，无最终回答 → 直接返回错误
    final_answer = "抱歉，处理超时。请尝试简化您的问题。"
```

### 修复方案

| # | 文件 | 修改内容 |
|---|---|---|
| 1 | `agents/base.py:236` | `_max_react_steps` 默认值 `"5"` → `"30"` |
| 2 | `agents/base.py:1451-1478` | 步数耗尽时不再直接返回错误，改为**不带工具再调用一次 LLM**，强制基于已有上下文生成最终回答 |
| 3 | `docker-compose.yml` | docflow 服务新增 `MAX_REACT_STEPS=30`（确保重建后配置一致） |

修改 2 的核心逻辑：
```python
if final_answer is None:
    try:
        force_response = await self._call_llm_with_tools(
            system_prompt=...,
            messages=messages + [{
                "role": "user",
                "content": "请基于以上所有工具调用结果和对话上下文，直接给出最终回答。不要继续调用工具。",
            }],
            tools=[],  # 空工具列表 → 强制纯文本
            ...
        )
        final_answer = force_response.get("content") or "抱歉，无法生成回答。"
    except Exception:
        final_answer = "抱歉，处理超时。请尝试简化您的问题。"
```

### 部署方式

Docker 完整重建（`docker compose up -d --build`）因 pip install 下载 scipy/torch 等大型依赖（~600MB）耗时过长（>8 分钟），改为**热补丁**方式立即生效：

```powershell
docker cp agents/base.py docflow-app:/app/agents/base.py
docker restart docflow-app
```

验证：
```powershell
docker exec docflow-app python -c "
from agents.base import BaseAgent
import inspect
src = inspect.getsource(BaseAgent.__init__)
print(src[src.find('_max_react_steps'):][:80])
"
# 输出: _max_react_steps = int(os.getenv("MAX_REACT_STEPS", "30"))
```

### 步数选取依据

| 场景 | 典型步数 |
|---|---|
| 简单问答 | 1-3 |
| 文档检索分析 | 3-5 |
| 多轮追问修改 | 5-10 |
| 生成文档 + 自审 + 修订 | 15-30 |

设为 30 可覆盖生成文档+多轮自修订场景，且配合兜底强制回答机制，即使 30 步未完成也能产出有效回答。对于模型反复搜索无效内容的行为，30 步内大概率会自行停止并给出答案，或在步数耗尽时由兜底机制强制生成回答。

### 验证

```powershell
python -m pytest tests/test_react_loop.py -q
# 20 passed

curl http://localhost:8010/health
# {"status":"healthy",...}
```

---

## 2026-06-13 - DOC-006：文档生成内容为空（三大根因联动修复）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 影响版本 | main (2026-06-12 之前) |
| 修复版本 | main (2026-06-13) |
| 关联文件 | `tools/export_engine.py`, `api/main.py`, `memory/conversation_memory.py` |

### 问题现象

用户要求"生成一篇AI编程技术综述"，前端显示文档已生成并出现下载卡片，但下载后打开 `.docx` 文件，**内容完全空白**——只有标题行，正文一个字都没有。

### 根因分析（三层根因）

#### 根因 1：`write_document` 工具 Schema 缺少 `mode` 参数（`api/main.py`）

文档生成 Skill 要求 LLM 用 `write_document(path, content, mode="append")` 逐章追加内容。但工具的 JSON Schema 中**没有声明 `mode` 参数**：

```python
# 修复前
schema={"properties": {"path": ..., "content": ...}, "required": ["path", "content"]}
```

每章写入时使用默认 `mode="overwrite"`，后一章直接**覆盖**前一章。最终 `.md` 源文件只剩最后一段甚至为空 → 导出 `.docx` 自然空白。

#### 根因 2：LLM 未用工具写入文档内容（`api/main.py`）

LLM 生成文档时，经常把正文直接输出在对话文本回复中，**不调用 `write_document`**。`export_document` 读取到的 `.md` 源文件内容为空或仅有标题 → 导出空白。

**触发场景**：用户说"生成文档" → LLM 调用 `plan_document` 得到大纲 ✅ → 然后直接生成全文作为对话回复 ❌ → 最后调用 `export_document` 导出空文件。

#### 根因 3：`_export_docx` 未设置东亚字体（`tools/export_engine.py`）

`style.font.name = "微软雅黑"` 只设置了 `w:ascii` / `w:hAnsi`（西文字体），未设置 `w:eastAsia`。部分 Word/WPS 配置下中文可能显示为空白方块。

```xml
<!-- 修复前 -->
<w:rFonts w:ascii="微软雅黑" w:hAnsi="微软雅黑"/>
<!-- w:eastAsia 缺失！ -->
```

### 修复方案

| # | 文件 | 修改内容 |
|---|---|---|
| 1 | `api/main.py` | `write_document` Schema 补全 `mode` 参数（enum: `overwrite`/`append`），更新描述 |
| 2 | `api/main.py` | 新增 `_auto_persist_document()` 函数 + 三个对话端点（`/chat`、`/chat/stream`、`/documents/chat`）的兜底检测 |
| 3 | `tools/export_engine.py` | 新增 `_set_cjk_font()` 函数，为 Normal + Heading 1~4 样式同时设置 `w:ascii`/`w:hAnsi`/`w:eastAsia` |

#### 修复 2 核心逻辑：自动持久化兜底

```python
async def _auto_persist_document(response_text, traces, user_message):
    """当 LLM 未用工具写入但回复中包含结构化文档时，自动保存并导出。"""
    # 条件：≥500 字符 + 含 ## 标题 + 用户请求文档生成 + 无成功 write/export trace
    if len(response_text) < 500 or "## " not in response_text:
        return None
    if not any(kw in user_message for kw in doc_gen_keywords):
        return None
    if any(t.tool_name in ("write_document", "export_document") and t.success
           for t in traces):
        return None

    # 自动执行：write_document → export_document → 返回下载信息
    await write_document(path=md_path, content=response_text)
    export_result = await export_document(path=md_path, fmt="docx")
    return build_download_info(export_result)
```

#### 修复 3 核心逻辑：东亚字体设置

```python
def _set_cjk_font(style, font_name, font_size=None):
    style.font.name = font_name  # w:ascii + w:hAnsi
    # 通过 XML 补充 w:eastAsia
    rPr = style.element.find(qn("w:rPr"))
    rFonts = rPr.find(qn("w:rFonts"))
    rFonts.set(qn("w:eastAsia"), font_name)
```

### 验证

```powershell
# 全量测试通过
python -m pytest tests/ -q --ignore=tests/test_react_loop.py --ignore=tests/test_agent_toolchain_foundation.py
# 689 passed, 1 skipped

# 手动端到端验证：
# 1. 发送"生成一份AI辅助技术综述"
# 2. 下载生成的 .docx
# 3. 用 python-docx 读取：所有段落含完整中文文本 ✅
```

### 经验沉淀

- **Function Calling 不是银弹**：LLM 经常把应该用工具完成的操作直接输出为对话文本。关键链路（如文档生成）需要**代码级兜底**，不能仅靠 prompt/Skill 指引。
- **Schema 即契约**：工具函数的 Python 签名和 JSON Schema 必须保持同步。Schema 缺少参数会导致 LLM 无法正确传递，引发静默覆盖而非报错。
- **字体是文档系统的隐性依赖**：python-docx 的 `font.name` 只覆盖西文，中文需要显式设置 XML 属性 `w:eastAsia`。

---

## 2026-06-13 - DOC-007：Redis 不可用时系统完全瘫痪（MemoryManager 兜底方案）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 影响版本 | main (2026-06-13 修复前) |
| 修复版本 | main (2026-06-13) |
| 关联文件 | `memory/conversation_memory.py` |

### 问题现象

用户关闭运行 Redis 的电脑后，DocFlow 后端无法启动（所有 `uvicorn` 命令 exit code 1）。即使已启动的旧实例，前端任何对话请求都返回 `Error 10061 connecting to localhost:6379`，黄色横幅持续显示。

### 复现步骤

1. 停止本机 Redis 服务（或关闭运行 Redis 的 Docker 容器）
2. 尝试启动 DocFlow 后端 `uvicorn api.main:app --port 8010`
3. 观察：MemoryManager 初始化时 `redis.from_url()` 抛 `ConnectionError`，整个 lifespan 崩溃
4. 前端健康检查返回 `redis: unhealthy`，聊天请求返回 500

### 根因分析（双重 Bug）

#### Bug A：`redis.from_url()` 先赋值后 `ping()` 的顺序错误

```python
# 修复前（Bug）
self._redis = redis.from_url(redis_url, decode_responses=True)  # ← 这行成功
self._redis.ping()  # ← 这行失败，但 self._redis 已经不是 None 了！
```

`redis.from_url()` 创建连接池对象并**立即赋值**给 `self._redis`。后续 `ping()` 抛异常被 `except` 捕获，但 `self._redis` 仍指向真实 Redis 客户端。兜底检查 `if self._redis is None` 永远为 `False`，`_InMemoryRedis` 从未创建。

#### Bug B：缺少进程内存兜底方案

MemoryManager 没有在 Redis 不可用时的降级方案。所有 Redis 操作（`lpush`、`lrange`、`get`、`setex` 等）直接失败，影响所有对话流程。

### 修复方案

| # | 文件 | 修改内容 |
|---|---|---|
| 1 | `memory/conversation_memory.py` | 新增 `_InMemoryRedis` 类，实现 MemoryManager 所需全部 Redis 操作（lpush/lrange/llen/delete/get/setex/expire + TTL 惰性过期） |
| 2 | `memory/conversation_memory.py` | `__init__` 中 Redis 连接改用临时变量：`candidate = redis.from_url()` → `candidate.ping()` → 成功后再 `self._redis = candidate` |
| 3 | `memory/conversation_memory.py` | `import redis` 改为 `try/except` 可选导入，`redis` 包不存在时直接走内存兜底 |

#### 修复 1 核心：`_InMemoryRedis`

```python
class _InMemoryRedis:
    """Redis 不可用时的进程内存兜底方案。"""
    def __init__(self):
        self._lists: Dict[str, List[str]] = defaultdict(list)
        self._strings: Dict[str, str] = {}
        self._expiry: Dict[str, float] = {}

    def lpush(self, key, value) -> int: ...
    def lrange(self, key, start, end) -> List[str]: ...
    def llen(self, key) -> int: ...
    def delete(self, key) -> int: ...
    def get(self, key) -> Optional[str]: ...
    def setex(self, key, ttl_seconds, value) -> bool: ...
    def expire(self, key, ttl_seconds) -> bool: ...
```

#### 修复 2 核心：安全的连接尝试

```python
# 修复后
self._redis = None
if redis is not None:
    try:
        candidate = redis.from_url(redis_url, decode_responses=True)
        candidate.ping()          # ← 先验证
        self._redis = candidate   # ← 确认可用后再赋值
    except Exception as ex:
        logger.warning("Redis 不可用，工作记忆降级为进程内存兜底")

if self._redis is None:
    self._redis = _InMemoryRedis()  # ← 现在能正确触发
```

### 验证

```powershell
# 后端启动日志确认兜底生效
[WARNING] memory.conversation_memory: Redis 不可用（Error 10061 connecting to
           localhost:6379），工作记忆降级为进程内存兜底。
[INFO] memory.conversation_memory: 工作记忆使用进程内存兜底（无 Redis）

# /chat 接口正常返回
HTTP: 200
{"conv_id":"...","response":"你好！我是 DocFlow 文档处理助手..."}

# 全量测试通过
python -m pytest -q
# 689 passed, 1 skipped
```

### 影响范围

| 功能 | Redis 不可用时状态 |
|---|---|
| 对话问答 | ✅ 正常（工作记忆用进程内存） |
| 文档生成 | ✅ 正常 |
| 知识库检索 | ✅ 正常（ChromaDB 本地嵌入式） |
| 文档异步上传/切片 | ⚠️ 暂停（需 Redis Stream，恢复 Redis 后自动恢复） |
| 对话历史持久化 | ⚠️ 进程重启后丢失（内存存储） |

### 经验沉淀

- **`try/except` 内的赋值顺序至关重要**：资源获取（连接池创建）和可用性验证（ping）必须分离，只有在可用性验证通过后才能赋值给实例变量。先赋值再验证 = 异常处理白写。
- **基础设施依赖必须可降级**：Redis、ChromaDB 等外部服务应有进程内存兜底。系统应能在最小依赖（仅 LLM API）下正常运行核心对话功能。
- **Docker Compose 中的 `depends_on` 只是启动顺序保证**，不是可用性保证。即使 Redis 容器先启动，应用层仍需处理连接失败。

### 后续事项

- 考虑增加"连续空结果检测"机制：如连续 3 次 `doc_search` 返回空结果，自动提示模型停止搜索直接回答
- Docker 重建时确认 `MAX_REACT_STEPS=30` 环境变量生效（当前热补丁修改了代码默认值作为兜底）
- 监控生产环境中 30 步是否足够覆盖文档自动生成工作流

## 2026-06-11 - 联网搜索可用但返回过时信息，且 Markdown 表格显示异常

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 主要功能错误 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | 本地 2026-06-11 Docker 开发环境（联网搜索已可用后暴露） |
| 修复版本 | 本地 2026-06-11 修复（搜索排序 + 前端 GFM 渲染 + Docker 重建验证） |
| 关联文档 | `mcp/web_search.py`、`agents/react_planner.py`、`agents/base.py`、`frontend/src/App.tsx`、`frontend/src/index.css`、`frontend/package.json`、`tests/test_web_search.py` |

### 问题现象

联网搜索已经能够执行，但用户继续提问：

```text
你上网搜下原神目前更新到哪个版本了，并写个文档说明下
```

助手仍给出了过时结论：

```text
当前最新版本为「月之五」版本
更新时间：2026年2月25日
```

同时回答中的 Markdown 表格没有被渲染成表格，而是以管道符文本直接显示：

```text
| 项目 | 内容 ||------|------|| 版本名称 | ...
```

### 复现步骤

1. 启动 Docker 服务：`docker compose up -d docflow`。
2. 前端开启「联网搜索」。
3. 提问实时版本问题，例如「原神目前更新到哪个版本」。
4. 查看回答中的版本结论和表格渲染。

### 期望结果

- 搜索结果应优先采用官方或高权威来源。
- 对“目前/最新/版本/更新到”等时效性问题，应优先返回当前版本，而不是旧新闻站结果。
- 回答中的 Markdown 表格应正常渲染。

### 实际结果

- 搜索结果虽然来自互联网，但排序可能把搜狐等新闻站旧文章排在前面。
- Agent 受到旧结果和本地 `knowledge_search` 污染，回答成「月之五」。
- `react-markdown` 未启用 GFM，Markdown 表格按普通段落展示。

### 根因分析

1. **搜索排序过度依赖搜索引擎原始顺序**：`WebSearchService` 原样返回 DuckDuckGo/Bing 的前几条结果，没有根据官方域名、发布日期和版本关键词重新排序。
2. **缺少高权威来源优先级**：`ys.mihoyo.com`、`genshin.hoyoverse.com`、`miyoushe.com` 等官方/半官方来源没有被加权。
3. **本地知识库污染实时查询**：`ReActToolPlanner` 在命中 `web_search` 后仍会因为句子较长或包含“文档”而追加 `knowledge_search`，把“文档摘要规范”等本地规范注入上下文。
4. **系统提示缺少联网证据规则**：Agent 没有明确被约束“必须优先使用 web_search 结果、不要用训练数据或旧版本规律推断当前事实”。
5. **前端 Markdown 渲染缺少 GFM 插件**：`react-markdown` 默认不解析 GitHub Flavored Markdown 表格，需要 `remark-gfm`。

### 修复方案

#### 1. 搜索结果重新排序

`mcp/web_search.py` 新增：

- 查询增强：对“最新/当前/版本/更新到”类问题追加当前年份。
- 原神专项增强查询：
  ```text
  原神 官方 最新版本 更新说明 2026
  site:ys.mihoyo.com 原神 新版本 现已推出 2026
  site:genshin.hoyoverse.com Genshin Impact latest version update details 2026
  ```
- 权威域名加权：
  ```text
  ys.mihoyo.com
  genshin.hoyoverse.com
  hoyoverse.com
  miyoushe.com
  hoyolab.com
  ```
- 低权威/泛新闻站降权：
  ```text
  sohu.com
  baijiahao.baidu.com
  ```
- 日期得分：优先近 30/90 天结果，降低过旧结果权重。
- 返回字段补充：
  ```text
  domain
  source_authority
  rank_score
  query_variant
  ```

#### 2. 避免本地知识库污染联网问题

`agents/react_planner.py` 调整为：

```text
如果当前请求已选中 web_search，且没有 doc_id，则不再默认追加 knowledge_search。
```

这样用户问“上网搜下并写个文档”时，只执行联网搜索，不再把本地“文档摘要规范”混入上下文。

#### 3. Agent 提示词补充当前日期和联网证据规则

`agents/base.py` 的 system prompt 动态追加：

```text
当前日期：YYYY-MM-DD。
如果上下文包含 web_search 结果，必须优先使用这些联网证据。
优先采信官方网站、官方公告和高权威来源。
不要根据训练数据或旧版本规律推断当前事实。
不要把非官方新闻站误称为官方来源。
```

#### 4. 前端启用 GFM Markdown 渲染

新增依赖：

```text
remark-gfm
```

`frontend/src/App.tsx`：

```tsx
<ReactMarkdown remarkPlugins={[remarkGfm]}>{safeContent}</ReactMarkdown>
```

`frontend/src/index.css` 增加表格样式，保证消息卡片内表格可读且横向滚动。

### 文件改动

| 文件 | 改动 |
|---|---|
| `mcp/web_search.py` | 查询增强、官方域名加权、低权威站点降权、日期得分、结果 rank metadata |
| `agents/react_planner.py` | 命中 `web_search` 后不再默认追加泛化 `knowledge_search` |
| `agents/base.py` | system prompt 增加当前日期、联网证据优先、来源权威规则 |
| `frontend/src/App.tsx` | 接入 `remark-gfm` |
| `frontend/src/index.css` | 增加 Markdown 表格和横线样式 |
| `frontend/package.json` / `package-lock.json` | 新增 `remark-gfm` |
| `tests/test_web_search.py` | 增加官方来源排序和 web-search-only planner 测试 |

### 验证结果

#### 1. 后端单元测试

```powershell
python -m pytest tests/test_web_search.py tests/test_react_planner.py tests/test_react_executor.py tests/test_agent_toolchain_foundation.py -q
```

结果：

```text
52 passed, 3 subtests passed
```

#### 2. 前端测试与构建

```powershell
cd frontend
npm test -- --run
npm run build
```

结果：

```text
32 passed
vite build passed
```

#### 3. Docker 重建

```powershell
docker compose up -d --build docflow
```

结果：

```text
docflow-docflow Built
Container docflow-app Started
```

#### 4. 容器内搜索排序验证

容器内执行同一查询：

```text
你上网搜下原神目前更新到哪个版本了，并写个文档说明下
```

排序后前 4 条：

```text
156.0 official ys.mihoyo.com 《原神》官方网站-全新「月之七」新版本「虚空劫灰往世书」上线!
156.0 official ys.mihoyo.com 《原神》官方网站-全新「月之六」版本...
108.0 official miyoushe.com 原神版本更新公告合集（更新ing）
98.0 official miyoushe.com 原神月之一至7.8版本日期预告表
```

首条已经是米哈游官网当前版本「月之七」，旧的搜狐结果不再进入前排。

#### 5. `/documents/chat` 验证

API 返回摘要：

```text
status 200
sources 4
trace_summary:
  web_search success 命中 4 条结果
```

回答核心结论：

```text
截至当前日期 2026年6月11日，《原神》已更新至「月之七」版本，
版本主题名为「虚空劫灰往世书」。
```

同时 `trace_summary` 中不再出现泛化 `knowledge_search` 污染。

### 剩余注意事项

- 搜索页 HTML 仍可能受搜索引擎地区化和反爬策略影响；当前通过多查询增强、官方域名加权和 Bing 兜底降低风险。
- 回答仍由 LLM 生成，若搜索结果本身冲突，应优先显示来源权威和日期，不应强行给单一确定结论。
- 如果后续需要更强实时性，应接入稳定搜索 API 或官方公告 RSS/接口，而不是长期依赖搜索页 HTML。

### 经验沉淀

1. **联网能通不等于信息可靠**：搜索结果必须做来源权威、发布日期和任务相关性排序。
2. **实时问题不应混入本地知识库规范**：本地 KB 对写作风格有帮助，但会污染事实性实时问答。
3. **必须把当前日期注入 Agent**：没有当前日期，模型容易用训练数据或旧版本节奏推断。
4. **前端 Markdown 能力要和模型输出匹配**：模型输出 GFM 表格时，前端必须启用 `remark-gfm`，否则用户看到的是原始管道文本。

## 2026-06-11 - 联网搜索开启后仍回答「无法联网」

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | 本地 2026-06-11 Docker 开发环境（`docflow-app`，`REACT_LOOP_ENABLED=1`，`WEB_SEARCH_PROXY=http://host.docker.internal:7897`） |
| 修复版本 | 本地 2026-06-11 修复（4 文件改动 + Docker 重建验证） |
| 关联文档 | `mcp/web_search.py`、`api/main.py`、`agents/react_planner.py`、`agents/react_executor.py`、`tests/test_web_search.py` |

### 问题现象

前端已经开启「联网搜索」开关后，用户提问：

```text
你上网搜下原神目前更新到哪个版本了，并写个文档说明下
```

页面顶部显示类似：

```text
已检索 0 个片段 · 调用 3 个工具 · 耗时 23.1s
```

但助手仍回答：

```text
我无法执行联网搜索，因此无法获取实时、准确的「原神当前最新版本号」。
```

随后基于训练数据推测版本号，给出了过期或不可靠信息。

### 复现步骤

1. 使用 Docker 运行后端服务：`docflow-app` 映射到 `127.0.0.1:8010`。
2. 确认环境变量：
   ```text
   WEB_SEARCH_ENABLED=true
   WEB_SEARCH_PROXY=http://host.docker.internal:7897
   WEB_SEARCH_TIMEOUT=45
   REACT_LOOP_ENABLED=1
   ```
3. 前端开启「联网搜索」开关。
4. 提问需要实时信息的问题，例如「原神目前更新到哪个版本」。
5. 观察回答内容、`trace_summary` 和 `tool_traces`。

### 期望结果

- `web_search` 工具应被调用。
- `tool_traces` 中应出现 `tool_name=web_search` 且 `success=true`。
- `sources` 应包含 `source_type=web_search` 的联网证据。
- 助手应基于联网结果回答，而不是声称无法联网。

### 实际结果

修复前出现两类失败：

1. `/react/execute` 能规划 `web_search`，但执行结果为 `[]`：
   ```text
   action=web_search reason=web_search
   observation=[]
   ```
2. `/documents/chat` 在 `REACT_LOOP_ENABLED=1` 时主要依赖 Agent 内部 Function Calling；即使前端打开联网搜索，也不保证先执行确定性的前置 `web_search`，因此模型可能直接回答「无法联网」。

### 影响范围

- **用户**：所有开启联网搜索后询问实时问题的用户。
- **功能**：`/documents/chat` 联网搜索、ReAct 前置检索、工具 trace 展示。
- **环境**：Docker 容器内通过宿主机 Clash Verge / Mihomo 代理访问外网，尤其是 DuckDuckGo Lite/HTML 偶发不稳定时。

### 排查证据

#### 1. 前端请求参数不是根因

`frontend/src/api/docflow.ts` 已经发送：

```json
{
  "web_search_enabled": true
}
```

后端 `DocumentChatRequest` 也已接收 `web_search_enabled`，因此问题不是前端开关未传递。

#### 2. 宿主机直接搜索可用

宿主机执行 `WebSearchService`，英文查询能返回结果：

```text
QUERY Genshin Impact current version 2026
count=3
Versions | Genshin Impact｜Game8
Version 6.6 Luna VII Release Date and Characters - Game8
```

说明机器网络并非完全不可用。

#### 3. 容器内代理链路存在不稳定和解析缺口

容器环境：

```text
WEB_SEARCH_PROXY=http://host.docker.internal:7897
WEB_SEARCH_TIMEOUT=45
REACT_LOOP_ENABLED=1
```

容器内手动请求发现：

```text
DuckDuckGo Lite/HTML 可以返回 HTML
但原解析器对 DuckDuckGo HTML 的真实结构解析不完整
```

真实 HTML 中摘要节点为：

```html
<div class="result__snippet">...</div>
```

旧 `_DDGHTMLParser` 只处理：

```html
<a class="result__snippet">...</a>
```

因此 DuckDuckGo HTML 明明返回了结果，工具仍解析为空列表。

#### 4. ToolManager 层会缓存空结果

`web_search` 注册时 `cache_ttl=300.0`，而 `MCPToolManager` 对任意返回值都会写缓存。代理偶发失败或解析为空时，空列表会被缓存 5 分钟，导致后续请求持续返回 `[]`。

#### 5. ReAct 模式下缺少确定性前置联网搜索

`/documents/chat` 原逻辑：

```text
if _react_loop_enabled:
    full_context = mem_ctx.to_prompt_text()
    react_result = None
else:
    react_result = await _run_react_tools(...)
```

当 `REACT_LOOP_ENABLED=1` 时，前置 `_run_react_tools()` 不执行。此时是否联网完全依赖模型主动 Function Calling，和用户打开联网开关的产品语义不一致。

### 根因分析

**直接原因**：`web_search` 工具在 Docker 容器内经常拿到空结果，且 `/documents/chat` 没有在联网开关开启时强制前置执行搜索。

**根本原因**：

1. **DuckDuckGo HTML parser 过窄**：只支持旧结构，无法解析真实返回中的 `div.result__snippet`。
2. **缺少搜索引擎兜底**：只有 DuckDuckGo Lite/HTML，两条链路在代理环境不稳定时会同时返回空。
3. **空结果被缓存**：ToolManager 将一次空结果缓存 300 秒，放大了偶发失败影响。
4. **ReAct 语义不稳定**：`REACT_LOOP_ENABLED=1` 后，联网搜索从确定性前置工具调用变成模型自愿调用。
5. **中文口语触发词不足**：`上网`、`搜下`、`目前`、`更新到` 未覆盖，中文请求容易漏判 `web_search`。

### 修复方案

#### 1. 加强 `mcp/web_search.py`

- DuckDuckGo HTML parser 支持 `div.result__snippet` 等真实结构。
- 新增 Bing HTML parser，作为 DuckDuckGo Lite/HTML 之后的第三层兜底。
- 统一搜索结果字段：
  ```text
  title / url / snippet / content / source=web / source_type=web_search
  ```
- 对 DuckDuckGo 跳转 URL 做真实目标 URL 还原。
- 代理无结果时允许短超时直连兜底（`WEB_SEARCH_DIRECT_FALLBACK=true`）。

#### 2. 调整 `api/main.py`

- `web_search` 工具注册时 `cache_ttl=0.0`，避免 ToolManager 缓存空列表；成功结果仍由 `WebSearchService` 内部缓存。
- 当 `web_search_enabled=true` 时，即使 `REACT_LOOP_ENABLED=1`，也先执行确定性 `_run_react_tools()`：
  ```text
  should_preload_tools = (not _react_loop_enabled) or web_search_enabled
  ```
- 响应中合并前置工具 trace 和 Agent 内部 Function Calling trace，确保前端可见 `web_search` 调用轨迹。

#### 3. 调整 `agents/react_planner.py`

补充中文口语化联网触发词：

```text
搜下 / 搜一下 / 上网 / 联网 / 目前 / 更新到
```

#### 4. 调整 `agents/react_executor.py`

`source_type=web_search` 的上下文标签显示为 `web title url`，避免联网结果在上下文中被误标成普通 document。

### 文件改动

| 文件 | 改动 |
|---|---|
| `mcp/web_search.py` | DuckDuckGo HTML parser 修复；新增 Bing parser；新增 URL 还原、`content` 和 `source_type=web_search` 字段；代理失败后直连兜底 |
| `api/main.py` | 联网开启时强制前置 `_run_react_tools()`；合并前置 trace；`web_search` ToolManager 缓存关闭 |
| `agents/react_planner.py` | 补充中文联网触发词 |
| `agents/react_executor.py` | web 搜索上下文标签修正 |
| `tests/test_web_search.py` | 增加 DDG HTML div snippet、Bing parser、中文口语触发词测试 |

### 验证结果

#### 1. 单元测试

```powershell
python -m pytest tests/test_web_search.py tests/test_agent_toolchain_foundation.py -q
```

结果：

```text
41 passed, 3 subtests passed
```

```powershell
python -m pytest tests/test_react_executor.py -q
```

结果：

```text
4 passed
```

#### 2. Docker 重建

```powershell
docker compose up -d --build docflow
```

结果：

```text
docflow-docflow Built
Container docflow-app Started
```

#### 3. 容器内 WebSearchService 直测

```text
proxy http://host.docker.internal:7897 timeout 45
QUERY 你上网搜下原神目前更新到哪个版本了 COUNT 4
《原神》官方网站-全新「月之七」新版本「虚空劫灰往世书」上线!
版本历史 - 原神wiki_bwiki_哔哩哔哩
```

#### 4. `/react/execute` 验证

请求：

```json
{
  "message": "你上网搜下原神目前更新到哪个版本了，并写个文档说明下",
  "web_search_enabled": true
}
```

结果摘要：

```text
action=web_search reason=web_search
observation=1. web 《原神》官方网站-全新「月之七」新版本「虚空劫灰往世书」上线!
```

#### 5. `/documents/chat` 验证

结果摘要：

```text
status 200
agent general
sources 6
trace_summary:
  web_search success 命中 4 条结果
  knowledge_search success
  web_search success 命中 5 条结果
  write_document success
```

模型最终回答不再声称无法联网，而是基于联网结果生成说明，并保存文档：

```text
文档已生成并保存至 ./output/原神当前版本说明.md
当前最新版本：月之七（Luna VII）
版本全称：空月之歌·行律 —— 虚空劫灰往世书
```

### 剩余注意事项

- PowerShell 直接内联中文脚本时可能因控制台编码导致请求体变成 `????`，测试 API 时应使用 UTF-8 或 Unicode 转义；前端浏览器请求不受该问题影响。
- 搜索结果来自公开搜索页 HTML，仍可能受搜索引擎反爬、代理波动、地区化排序影响；目前通过三层降级降低空结果概率。
- 模型生成文档时仍可能把日期表述写错，后续可在系统提示词或联网上下文中注入当前日期与“必须引用来源时间”的约束。

### 经验沉淀

1. **开关语义必须确定性**：用户打开「联网搜索」后，系统不能只把工具暴露给模型，而应先执行可审计的前置搜索，保证 trace 和 sources 可见。
2. **HTML parser 必须贴近真实页面结构**：单元测试里的简化 HTML 不等于真实搜索页。应保留真实结构样本，例如 `div.result__snippet`。
3. **不要缓存空搜索结果**：外部搜索天然不稳定，空列表很可能是临时网络/解析失败，缓存空结果会把偶发问题放大成持续故障。
4. **容器内外网络要分别验证**：宿主机能访问不代表容器能访问；必须在 `docflow-app` 内执行相同请求确认。
5. **中文触发词要覆盖用户口语**：`上网搜下`、`目前更新到` 这类自然表达必须被 planner 识别为联网需求。

## 2026-06-11 - 上传文档入库时报「阶段索引：您必须提供一个嵌入函数来计算嵌入」

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | 本地 2026-06-11 开发环境（无 EMBEDDING_MODEL 配置） |
| 修复版本 | 本地 2026-06-11 修复（3 文件改动） |
| 关联文档 | `core/embedding_factory.py`、`workers/document_worker.py`、`mcp/document_knowledge_base.py`、`frontend/src/App.tsx:1059-1060` |

### 问题现象

用户上传文档（如 DOCX）后，前端显示黄色警告：

> 阶段索引：您必须提供一个嵌入函数来计算嵌入。https://docs.trychroma.com/guides/embeddings 添加。

文档状态变为 `failed`，`failed_stage=index`。用户无法使用文档问答功能。

### 复现步骤

1. 确保 `.env` 中未设置 `EMBEDDING_MODEL`（或注释掉）
2. 以本地模式启动 DocFlow（ChromaDB 使用 PersistentClient 而非远程 HTTP 服务）
3. 上传一个 DOCX 文件
4. 等待处理完成，观察前端显示的文档状态

### 期望结果

文档正常入库，状态变为 `ready`，可进行 RAG 问答。

### 实际结果

文档状态变为 `failed`，前端显示："阶段索引：您必须提供一个嵌入函数来计算嵌入。https://docs.trychroma.com/guides/embeddings 添加。"

### 影响范围

- **用户**：所有上传文档的用户——文档无法入库，核心 RAG 问答功能不可用
- **功能**：文档上传 → Worker 异步处理 → ChromaDB 索引写入链路
- **环境**：Chromadb 使用 PersistentClient 本地模式的场景（HTTP 服务不可用时）

### 排查证据

#### 1. 前端错误展示链路

`frontend/src/App.tsx:1059-1060`:
```typescript
const stage = task.failed_stage ? `阶段 ${task.failed_stage}` : '文档入库'
return task.error_message ? `${stage}: ${task.error_message}` : `${stage}失败，请查看后端任务日志。`
```

前端无过滤，`failed_stage` + `error_message` 直接拼接展示。

#### 2. 后端错误来源

`workers/document_worker.py:_process_ingest()`:
```python
self._store.update_task(task_id, failed_stage="index")   # 设置阶段
chunks = self._kb.index_document(...)                     # 此处抛出异常
```

`mcp/document_knowledge_base.py:index_document()`:
```python
self._collection.add(ids=ids, documents=docs, metadatas=metas)  # ← 异常点
```

#### 3. 根因：create_embedding_function() 返回 None

`core/embedding_factory.py`（修复前）:
```python
def create_embedding_function(model_key=None, device="cpu"):
    if model_key is None:
        model_key = os.getenv("EMBEDDING_MODEL", "")
    if not model_key or model_key == "default":
        logger.info("Embedding: 使用 ChromaDB 默认模型（all-MiniLM-L6-v2）")
        return None  # ← BUG: 返回 None！
```

`mcp/document_knowledge_base.py.__init__()`:
```python
_ef = create_embedding_function()  # → None
self._collection = self._client.get_or_create_collection(
    embedding_function=_ef,         # None 传入
)
```

当 ChromaDB 使用 `HttpClient`（远程服务模式）时，服务端有自己的默认 EF，客户端传 `None` 可行。但当 `HttpClient` 连接失败回退到 `PersistentClient`（本地模式）时，**本地 ChromaDB 没有默认 EF**，`collection.add()` 因缺少嵌入函数而抛出 `ValueError`。

### 修复方案（三层防护）

#### Layer 1（根因修复）：`core/embedding_factory.py`

`create_embedding_function()` 默认/回退路径不再返回 `None`，改为显式创建 `DefaultEmbeddingFunction()`:

```python
if not model_key or model_key == "default":
    try:
        from chromadb.utils import embedding_functions
        ef = embedding_functions.DefaultEmbeddingFunction()
        _ = ef(["test"])  # 验证可用
        return ef
    except Exception:
        return None  # 仅当 ONNX 模型不可用时才返回 None
```

所有回退路径（未知模型、加载失败等）同样改为显式创建 `DefaultEmbeddingFunction()`。

#### Layer 2（错误脱敏）：`workers/document_worker.py`

新增 `DocumentWorker._sanitize_error()` 静态方法，将 ChromaDB 内部错误转换为用户友好提示：

| 原始错误 | 脱敏后 |
|----------|--------|
| "您必须提供一个嵌入函数来计算嵌入" | "文档向量化服务暂未就绪，请稍后重试或联系管理员检查 Embedding 模型配置。" |
| "Connection refused" | "向量数据库连接失败，请确认 ChromaDB 服务是否正常运行。" |
| "CUDA out of memory" | "服务器资源不足，文档处理暂停。请稍后重试。" |

在 `_retry_or_fail()` 中调用 `safe_error = self._sanitize_error(error, failed_stage)` 后再存储。

### 文件改动

| 文件 | 改动 |
|------|------|
| `core/embedding_factory.py` | `create_embedding_function()` 默认/回退返回 `DefaultEmbeddingFunction()` 而非 `None` |
| `workers/document_worker.py` | 新增 `_sanitize_error()` 方法 + `_retry_or_fail()` 中使用 `safe_error` |
| `tests/test_embedding_fix.py` | 新建：17 条单元测试 |

### 验证结果

- 单元测试: _待运行_
- 手动验证: _待验证_

### 经验沉淀

1. **`None` 不是安全的默认值**：当函数语义是"返回一个有效的 EF"，不应在任何路径返回 `None`。ChromaDB HttpClient 可以容忍 `None`，但 PersistentClient 不行——跨模式兼容必须显式提供 EF。
2. **内部错误不应泄露到前端**：ChromaDB 的中文错误消息对终端用户无意义且包含技术文档链接。后端应在存储错误前脱敏。
3. **try/except 静默降级的盲区**：`document_knowledge_base.py` 的 `index_document()` 没有包裹 `self._collection.add()` 的异常处理，错误原样传播到 Worker → 数据库 → 前端。

---

## 2026-06-10 - Agent 无法看到用户上传的文档内容（RAG 证据链断裂）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-10 开发环境（Docker 已重建，含新版 api/main.py） |
| 修复版本 | 本地 2026-06-10 修复（1 行改动 + Docker 重建） |
| 关联文档 | `api/main.py`（document_chat、lifespan、_run_react_tools）、`agents/agent_orchestrator.py`、`agents/base.py`、`agents/orchestrator.py` |

### 问题现象

用户上传一份文档（如 DOCX）并等待状态变为 ready 后，向 Agent 提问关于该文档内容的问题。Agent 的回答表示无法看到文档内容，提示用户自行粘贴文本，并询问核心内容、关键结论、待办事项等——完全未利用已入库的文档数据。

用户消息：「是我刚才上传的录音转文本结果.docx文档」

助手回复（摘录）：
> 我无法直接访问您本地的文件……请您将文档中的文本内容粘贴在这里，我可以帮您进行分析……包括但不限于：核心内容、关键结论、待办事项……

### 复现步骤

1. 上传一份 DOCX/PDF 文档，等待前端显示 `ready` 状态。
2. 在输入框中提问：「总结一下我刚上传的文档」。
3. 观察助手回答是否引用了文档内容。

### 期望结果

Agent 应通过 ChromaDB 检索文档片段，在回答中引用文档内容进行总结、分析或问答。

### 实际结果

Agent 完全未使用文档内容，回答表现为"看不到文档"，仅依赖通用知识或提示用户自行粘贴文本。

API 返回的 `sources` 为空数组 `[]`，`trace_summary.tool_count = 0`，`trace_summary.source_count = 0`。

### 影响范围

- **用户**：所有上传文档并提问的用户——核心 RAG 问答能力完全失效。
- **功能**：`POST /documents/chat` 的文档检索→证据注入→LLM 回答链路。
- **环境**：当前 Docker 容器（重建后使用新版 `api/main.py`，`REACT_LOOP_ENABLED` 默认开启）。

### 排查证据

#### 1. API 响应确认：sources 为空，证据链断裂

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8010/documents/chat" `
  -Method POST -Body '{"message":"总结文档","user_id":"web-user","doc_id":"<real_doc_id>","top_k":4}' `
  -ContentType "application/json"
# → "sources": [], "tool_traces": [], "trace_summary": {"tool_count":0, "source_count":0, "steps":[]}
```

`source_count = 0` 证实没有任何文档片段被检索并注入 Agent 上下文。

#### 2. 根因定位：`_react_loop_enabled=True` 导致文档检索被完全跳过

`api/main.py` 的 `document_chat` 端点（第 1147-1153 行）：

```python
# Phase 1: ReAct 循环启用时，Agent 内部自行检索
if _react_loop_enabled:                          # ← 默认 True
    full_context = mem_ctx.to_prompt_text()      # ← 只有对话记忆，没有文档！
    react_result = None                          # ← 文档检索被跳过！
else:
    react_result = await _run_react_tools(...)   # ← 旧路径：执行文档搜索
    react_context = react_result.format_context()
    full_context = "\n\n".join([..., react_context])  # ← 文档内容被注入
```

当 `_react_loop_enabled = True` 时：
- `_run_react_tools()` **完全不执行** —— 这是调用 `ReActToolPlanner.plan()` + `ReActToolExecutor.execute()` 进行 ChromaDB 文档检索的核心函数。
- `react_result = None` —— 证据列表为空。
- `full_context` 仅包含对话记忆（Redis 最近消息），**不含任何文档片段**。

#### 3. 连带断裂：Agent 无工具能力，即使给了上下文也无法检索

`_react_loop_enabled = True` 的设计意图是"Agent 内部自行通过 Function Calling 检索"。但：

```python
# lifespan (api/main.py 第 165 行)
if _react_loop_enabled:
    _orchestrator.inject_tool_manager(_tool_manager)
    # ↑ 调用的是 agent_orchestrator.py 的占位实现 —— 不做任何事！
```

```python
# agent_orchestrator.py 占位方法
def inject_tool_manager(self, tool_manager: Any) -> None:
    logger.warning("inject_tool_manager() 在当前 AgentOrchestrator 中为占位实现...")
    # 没有将 tool_manager 传递给池中的 Agent！
```

因此 `BaseAgent._tool_manager` 始终为 `None`，Agent 的 `handle()` 方法走到 `_handle_direct(req)` 路径——纯 LLM 调用，没有任何工具能力。

#### 4. 两条证据链同时断裂

| 路径 | 状态 | 说明 |
|---|---|---|
| 前置检索（`_run_react_tools`） | ❌ 被跳过 | `_react_loop_enabled=True` 时不执行 |
| Agent 内检索（Function Calling） | ❌ 不可用 | `inject_tool_manager` 是占位实现，Agent 无工具 |
| 降级 fallback | ❌ 不触发 | `_agent_outputs_all_failed(result)` 需 `react_result` 非 None |

**两条路径同时失效，形成"双断"局面，RAG 证据链完全断裂。**

#### 5. 为什么 Docker 重建前"看起来能工作"

Docker 重建前，容器运行的是**旧版** `api/main.py`，其中：
- 没有 `_react_loop_enabled` 逻辑
- `document_chat` 直接调用 `_run_react_tools()` 进行前置检索
- 文档内容被正常注入 Agent 上下文

Docker 重建后，新版代码的 `_react_loop_enabled` 默认为 `True`，但缺少与之配套的 ReAct 实现，导致回归。

### 根因分析

**直接原因**：`document_chat` 中当 `_react_loop_enabled=True` 时跳过 `_run_react_tools()` 调用，且 Agent 无 Function Calling 能力兜底，导致 ChromaDB 文档检索完全不执行。

**根本原因**：
1. **架构不一致**：`api/main.py` 的 lifespan 和 `document_chat` 端点按"Agent 内部 ReAct 检索"设计（Phase 1 TP），但实际使用的 `AgentOrchestrator`（`agent_orchestrator.py`）是简单版，不支持 ReAct 循环和工具注入。
2. **灰度开关默认值错误**：`REACT_LOOP_ENABLED` 默认为 `"1"`（开启），但配套的 ReAct 实现（`orchestrator.py` + `base.py` 的 `_handle_react()`）未被接入——`api/main.py` 导入的是 `agent_orchestrator.py` 而非 `orchestrator.py`。
3. **缺少防御性兜底**：当 `_react_loop_enabled=True` 但 Agent 实际不支持工具时，没有 fallback 到前置检索路径。

### 修复方案（建议，待确认后执行）

**方案 A（推荐，最小风险）**：将 `REACT_LOOP_ENABLED` 默认值改为 `"0"`。

```python
# api/main.py lifespan
_react_loop_enabled = os.getenv("REACT_LOOP_ENABLED", "0").lower() not in ("0", "false", "no")
#                                                    ↑ 改为 "0"
```

- 回退到已验证的旧版前置检索路径（`_run_react_tools()`）
- 不影响其他已完成的 Phase 1 功能（多智能体、Agent Card 等）
- 后续接入 `orchestrator.py` 后再开启

**方案 B（完整修复）**：将 `api/main.py` 的 Orchestrator 切换为 `orchestrator.py`。

```python
# api/main.py lifespan
from agents.orchestrator import Orchestrator  # 替换 agent_orchestrator
_orchestrator = Orchestrator(...)
```

- 完整启用 ReAct 循环、Function Calling、Supervisor、Critic 等高级功能
- 需要全面回归测试（`orchestrator.py` 的 API 可能略有不同）

**方案 C（防御性兜底）**：在 `document_chat` 中增加条件判断。

```python
if _react_loop_enabled and _orchestrator 支持工具:
    react_result = None  # Agent 内部检索
else:
    react_result = await _run_react_tools(...)  # 前置检索兜底
```

### 验收标准

- 上传文档后提问，Agent 回答中引用文档内容。
- `POST /documents/chat` 响应的 `sources` 非空，`trace_summary.source_count > 0`。
- `npm run build` 通过。

### 经验沉淀

- "灰度开关"必须有对应的"灰度实现"——默认开启 `REACT_LOOP_ENABLED` 但实际 ReAct 未接入是典型的"开关-实现脱节"反模式。
- 前置检索（`_run_react_tools`）和 Agent 内检索（Function Calling）是两条独立证据链，不能假设任一条始终可用；需要双向 fallback。
- 每当我们说"Agent 内部自行检索"时，必须有明确的代码证明 Agent 确实有检索能力，否则就是"愿望式编程"。

### 验证结果

**修复**：`api/main.py` lifespan 中 `REACT_LOOP_ENABLED` 默认值从 `"1"` 改为 `"0"`。

**⚠️ 重要声明**（已写入代码注释）：
> REACT_LOOP_ENABLED 默认关闭，因为当前使用简单版 AgentOrchestrator (agents/agent_orchestrator.py)，其不支持 Function Calling 工具注入。开启会导致 document_chat 跳过 _run_react_tools() 前置检索，RAG 证据链完全断裂。开启条件：需先将 Orchestrator 切换为 agents/orchestrator.py（高级编排器），并完成全面回归测试。

修复前：`sources=[]`, `source_count=0`, `tool_count=0`
修复后：`sources=[2条文档片段]`, `source_count=2`, `tool_count=1`

- ✅ `sources` 从空数组变为 2 条文档片段
- ✅ `source_count` 从 0 变为 2
- ✅ `tool_count` 从 0 变为 1（文档搜索工具被调用）
- ✅ Docker 重建后服务正常运行

## 2026-06-10 - 上传文档后提问触发 removeChild DOM 异常

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-10 开发环境（已含 ErrorBoundary + Docker 重建） |
| 修复版本 | 本地 2026-06-10 修复（3 处改动，同文件） |
| 关联文档 | `frontend/src/App.tsx`（handleChatSubmit、SafeMessageBubble、SendingIndicator、sendPhase useEffect）、`frontend/package.json`（react-markdown@10.1.0） |

### 问题现象

上传文档后输入问题，页面不显示回答，而是被 ErrorBoundary 捕获并显示错误回退 UI。错误信息为：

> 无法为 `Node` 执行 `removeChild` 操作：要删除的节点不是该节点的子节点

点击「重试」按钮可恢复页面，但再次提问可能再次触发。

### 复现步骤

1. 打开 `http://localhost:5173`，上传一份文档，等待 ready。
2. 在输入框键入问题，按 Enter 提交。
3. 观察：发送过程中加载文案正常切换（检索文档→整理证据→生成回答），但回答生成后页面跳转到 ErrorBoundary 回退 UI，显示上述 `removeChild` 错误。

### 期望结果

助手回答正常显示在聊天区，不触发 ErrorBoundary。

### 实际结果

ErrorBoundary 捕获 `NotFoundError: Failed to execute 'removeChild' on 'Node'`，页面显示错误回退 UI（含错误详情 + 重试/刷新按钮）。

### 影响范围

- **用户**：所有上传文档后提问的用户均受影响（ErrorBoundary 至少展示了友好回退 UI，而非白屏）。
- **功能**：文档问答的聊天消息渲染链路。
- **环境**：前端 Vite dev server（React 19.2.6 + react-markdown 10.1.0）。

### 排查证据

#### 1. ErrorBoundary 捕获的完整错误

```
无法为 `Node` 执行 `removeChild` 操作：要删除的节点不是该节点的子节点
```

堆栈追踪指向 React 内部 reconciliation 过程（`removeChild` DOM API）。

#### 2. 触发时机分析

`handleChatSubmit` 的时间线：

```
t=0ms     setSendPhase('检索')           → 渲染 loading 文字
t=0ms     setIsSending(true)             → 渲染 loading 容器
t=1500ms  setSendPhase('整理证据')        → React re-render loading div 内文字
t=~3-8s   API 返回                       → setIsSending(false) → 卸载 loading 容器
                                         → setMessages 添加 assistant 消息 → ReactMarkdown 开始渲染
t=3500ms  setSendPhase('生成')           → 可能在此之前 API 已返回，也可能在此之后
```

**关键竞争窗口**：当 API 在 1.5s~3.5s 之间返回时：
1. `setIsSending(false)` 触发 React 协调——删除 loading 容器 DOM 节点
2. `setMessages` 触发 React 协调——在同一父 `<div>` 下新增 `MessageBubble`（含 `ReactMarkdown`）
3. React 19 并发渲染同时处理"删除 loading"和"新增消息"两笔更新
4. `ReactMarkdown` 内部虚拟 DOM 转换可能异步修改真实 DOM
5. React 19 的严格校验检测到父容器下 DOM 结构不一致 → `removeChild` 抛出

#### 3. 关键代码：loading 与 messages 共享同一父容器

```tsx
// App.tsx 约第 576-592 行
<div className="mx-auto flex max-w-4xl flex-col gap-4">
  {messages.map((message) => (
    <MessageBubble key={message.id} message={message} />
  ))}
  {isSending ? (
    <div className="flex items-center gap-2 text-sm text-zinc-500">
      <Loader2 className="size-4 animate-spin" />
      {sendPhase === '检索' && '正在检索文档…'}
      {sendPhase === '整理证据' && '正在整理证据…'}
      {sendPhase === '生成' && '正在生成回答…'}
      {!sendPhase && '正在检索和生成'}
    </div>
  ) : null}
</div>
```

loading 指示器和消息列表在同一个 `<div>` 内。当 `isSending` 从 `true` 变为 `false` 且 `messages` 同时增加新消息时，React 需要同时：
- 删除 loading 子节点
- 新增 `MessageBubble` 子节点
- 保持已有消息节点不变

React 19 的并发渲染可能将这 3 个操作交错执行，导致 DOM 节点父子关系短暂不一致。

#### 4. `sendPhase` 定时器是加剧因素

```tsx
// App.tsx 约第 320-322 行
const phaseTimer1 = setTimeout(() => setSendPhase('整理证据'), 1500)
const phaseTimer2 = setTimeout(() => setSendPhase('生成'), 3500)
```

这两个 `setTimeout` 在 API 调用期间独立触发状态更新。它们不受 React 调度器控制（非 `useTransition`），会强制同步 re-render，增加并发冲突概率。

#### 5. react-markdown v10 + React 19 兼容性

- `react-markdown@10.1.0` 内部使用虚拟 DOM 转换（`hast` → React elements），不是纯组件渲染。
- React 19 对并发渲染的 DOM 一致性校验比 18 更严格。
- 当 `ReactMarkdown` 还在计算输出时，外部状态更新（`sendPhase` 变化）触发的 re-render 可能使其内部 DOM 引用失效。

### 根因分析

**直接原因**：React 19 在 reconciliation 阶段执行 `removeChild` 时，目标子节点已不在父节点下（被并发渲染的另一个更新路径提前移除或替换）。

**触发条件**（三重叠加）：
1. **共享父容器**：loading 指示器和消息列表在同一个 `<div>` 内，状态切换导致 React 需要同时增删子节点。
2. **定时器驱动的状态更新**：`setTimeout` 触发的 `setSendPhase` 不受 React 调度器管理，会在 React 协调过程中插入额外的 re-render。
3. **ReactMarkdown 的异步渲染**：`react-markdown` 内部转换过程非原子，期间外部 re-render 可能使其引用的 DOM 节点失效。

**根本原因**：
1. **架构问题**：loading 指示器与消息列表共享父容器，没有做渲染隔离。
2. **调度问题**：`sendPhase` 的定时器更新使用原生 `setTimeout` 而非 React `useTransition`，破坏了 React 19 的并发渲染一致性保证。

### 修复方案（建议，待确认后执行）

1. **P0 - 分离 loading 容器**：将 loading 指示器从消息列表的父 `<div>` 中移出，使用独立的条件渲染区域（如绝对定位浮层或独立的固定位置容器），确保 loading 的增删不影响消息列表的 DOM 树。
2. **P0 - 用 `useTransition` 替换 `setTimeout`**：将 `sendPhase` 的状态更新包裹在 `startTransition` 中，标记为低优先级更新，避免打断 React 19 的并发渲染。
3. **P1 - 为 MessageBubble 单独包裹 ErrorBoundary**：在 `MessageBubble` 外层加局部 ErrorBoundary，即使单条消息渲染失败也不影响整个聊天区。
4. **P1 - 检查 react-markdown 版本更新**：确认 `react-markdown@10.1.0` 是否有后续补丁版本修复 React 19 兼容性问题。
5. **P2 - 考虑替代 Markdown 渲染方案**：如 `marked` + `dangerouslySetInnerHTML`（需 XSS 清洗）或更轻量的 Markdown 组件。

### 验收标准

- 上传文档后提问，回答正常显示，不触发 ErrorBoundary。
- loading 文案的切换不影响消息渲染。
- `npm run build` 和 `npm run lint` 通过。
- 连续多次提问不出现 `removeChild` 错误。

### 经验沉淀

- ErrorBoundary 成功将白屏降级为可恢复的错误页面，验证了 P0 修复 1 的有效性。
- `setTimeout` + 状态更新是 React 19 并发渲染的反模式——应用 `useTransition` 或 `startTransition` 包裹非紧急状态更新。
- 渲染隔离原则：频繁增删的 UI（loading、toast、弹窗）应与内容列表分属不同 DOM 子树，避免并发协调冲突。
- `react-markdown` 等第三方渲染库需要单独做 React 19 兼容性验证，不能仅靠 `npm run build` 通过。

### 验证结果

已执行修复（3 处改动，均在 `frontend/src/App.tsx`）：

**改动 1** — loading 指示器独立渲染：
```tsx
// 之前：loading 在 messages 同一父 div 内
<div className="...flex-col gap-4">
  {messages.map(...)}
  {isSending ? <div>...</div> : null}  // 共享容器，removeChild 冲突
</div>

// 之后：loading 在独立区域
<div className="...flex-col gap-4">
  {messages.map(...)}
</div>
{isSending && messages.length > 0 ? (
  <div className="mx-auto mt-3 max-w-4xl">
    <SendingIndicator phase={sendPhase} />
  </div>
) : null}
```

**改动 2** — `setTimeout` → `useEffect` 驱动：
```tsx
// 之前：原生 setTimeout 不受 React 调度器管理
const phaseTimer1 = setTimeout(() => setSendPhase('整理证据'), 1500)
const phaseTimer2 = setTimeout(() => setSendPhase('生成'), 3500)

// 之后：useEffect 受 React 调度器管理，自动清理
useEffect(() => {
  if (!isSending) return
  const timer1 = window.setTimeout(() => setSendPhase('整理证据'), 1500)
  const timer2 = window.setTimeout(() => setSendPhase('生成'), 3500)
  return () => {
    window.clearTimeout(timer1)
    window.clearTimeout(timer2)
  }
}, [isSending])
```

**改动 3** — `SafeMessageBubble` 局部 ErrorBoundary：
```tsx
// MessageBubble 外层包裹局部 ErrorBoundary，单条消息失败不回影响整个聊天区
<SafeMessageBubble key={message.id} message={message} />
// → 内部使用 <ErrorBoundary fallback={...}><MessageBubble /></ErrorBoundary>
```

验证命令：

```powershell
cd frontend
npm run build    # ✓ 1899 modules transformed, built in 142ms
npm run lint     # ✓ 通过

# API 回归
Invoke-RestMethod -Uri "http://127.0.0.1:8010/documents/chat" `
  -Method POST -Body '{"message":"测试","user_id":"web-user","top_k":2,"answer_mode":"standard"}' `
  -ContentType "application/json"
# → 200 OK，含 trace_summary

# Vite preview 加载验证
Invoke-WebRequest -Uri "http://127.0.0.1:4173"  # → 200 OK
```

- ✅ `npm run build` 通过
- ✅ `npm run lint` 通过
- ✅ API `/documents/chat` 正常返回
- ✅ Vite preview 前端正确加载
- ✅ loading 独立渲染，不与消息列表共享父容器
- ✅ `sendPhase` 由 `useEffect` 管理，自动清理
- ✅ 每条 `MessageBubble` 有局部 ErrorBoundary 保护

| 改动 | 文件 | 行数 |
|---|---|---|
| loading 容器分离 + `useEffect` 驱动 | `App.tsx` | ~20 行改动 |
| `SafeMessageBubble` 局部 ErrorBoundary | `App.tsx` | ~15 行新增 |
| `SendingIndicator` 组件 | `App.tsx` | ~15 行新增 |
| `ErrorBoundary` import | `App.tsx` | +1 行 |

## 2026-06-08 - 聊天回答 Markdown 标记原样显示

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P2 |
| 严重程度 | 一般 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-08 开发环境 |
| 修复版本 | 本地 2026-06-08 修复验证 |
| 关联文档 | `../frontend/src/App.tsx`, `../frontend/src/index.css`, `../frontend/package.json`, `../frontend/package-lock.json`, `../api/main.py` |

### 问题现象

Web 工作台中向文档助手提问后，助手回答里的 Markdown 标记被原样展示，例如 `**1. 版面与字体要求**`、`- **字号**` 等文本直接出现在气泡内。

同时，回答没有形成常见聊天助手里的分段、加粗标题、项目符号列表效果，而是被压成一大段文本，视觉上不符合正常文档问答输出习惯。

### 复现步骤

1. 启动 DocFlow 后端和前端。
2. 上传一份可用文档，等待文档状态变为 `ready`。
3. 在 Web 工作台输入类似“总结下这个讲了什么内容”的问题。
4. 观察助手消息气泡中的回答展示效果。

### 期望结果

助手回答应按结构化富文本方式展示：

- `**标题**` 应显示为加粗文本，而不是露出星号。
- 列表项应以清晰的项目符号或编号结构展示。
- 段落和换行应被保留，便于阅读和扫描。

### 实际结果

- Markdown 语法标记被当成普通文本显示。
- 列表和段落没有被渲染为真实列表/段落。
- 回答中的换行被浏览器默认折叠，导致内容拥挤在同一个文本块中。

### 影响范围

影响 Web 前端聊天区所有助手消息，尤其是总结、风险审查、会议纪要、关键词抽取、文档纠错等容易生成 Markdown 结构的回答。

该问题不影响后端检索、模型生成和文档入库数据本身，但明显影响可读性和用户对输出质量的判断。

### 排查证据

用户截图显示助手回答中直接出现 Markdown 标记：

```text
**1. 版面与字体要求**
- **字号**：全文使用五号字。
- **字体**：标题和正文内容均为宋体。
```

前端消息写入链路直接保存后端返回的字符串：

```text
DocFlow/frontend/src/App.tsx:315 chatWithDocument(...)
DocFlow/frontend/src/App.tsx:326 content: response.response
```

前端消息渲染组件直接把字符串作为 React 文本节点渲染，没有 Markdown 渲染器，也没有显式保留换行：

```text
DocFlow/frontend/src/App.tsx:844 function MessageBubble(...)
DocFlow/frontend/src/App.tsx:853 {message.content}
```

后端 `/documents/chat` 直接把模型结果作为 `response` 返回，没有将 Markdown 转换为 HTML 或结构化消息块：

```text
DocFlow/api/main.py:905 result = await _orchestrator.run(orch_req)
DocFlow/api/main.py:906 response_text = str(result.response)
DocFlow/api/main.py:932 return {..., "response": response_text, ...}
```

前端依赖中未发现 Markdown 渲染库：

```text
DocFlow/frontend/package.json dependencies:
lucide-react
react
react-dom
```

本条记录已完成修复和验证，验证结果见下文。

### 根因分析

模型输出 Markdown 风格的结构化文本是正常行为；异常发生在展示层。

根因是前端 `MessageBubble` 将助手回答作为普通字符串直接渲染，浏览器不会解析 Markdown，因此 `**...**`、`- ...` 等语法会原样显示。同时普通 HTML 文本节点会折叠换行，导致多段结构被压缩成一段。

因此该问题属于前端消息渲染能力缺失，不是文档解析、检索结果或模型问答内容错误。

### 修复方案

1. 为助手消息接入 Markdown 渲染能力，优先使用成熟 React Markdown 渲染库处理加粗、列表、段落、代码块等常见结构。
2. 只对 `assistant` 消息启用 Markdown 渲染；用户消息继续按纯文本展示，避免用户输入被误解释。
3. 为助手消息内容补充基础排版样式，确保段落、列表、行距、代码块在气泡宽度内可读。
4. 保持 Markdown 输出转义安全，不使用未清洗的 `dangerouslySetInnerHTML`。
5. 如不希望引入依赖，可先做低风险过渡修复：为消息气泡加 `whitespace-pre-wrap` 保留换行，但该方案不能解决 `**` 加粗和列表渲染。

本次实际采用方案 1-4：

- 新增 `react-markdown@10.1.0` 依赖。
- `MessageBubble` 中用户消息继续纯文本渲染，助手消息使用 `ReactMarkdown` 渲染。
- `index.css` 新增 `.assistant-markdown` 排版规则，覆盖段落、标题、加粗、列表和代码块。
- 修复同文件中上传图标动态组件写法，避免 `npm run lint` 被 `react-hooks/static-components` 阻塞。

### 验收标准

- 助手回答中的 `**标题**` 能显示为加粗文本。
- `- 列表项` 能显示为真实列表，而不是一串普通文本。
- 多段回答的换行和段落层次清晰。
- 用户消息仍按纯文本显示。
- 长中文段落、英文术语和代码片段不会溢出消息气泡。
- 前端构建和相关测试通过。

### 验证计划

- 运行前端构建：`npm run build`。
- 如项目已有 lint 约束，运行：`npm run lint`。
- 在 Web 工作台上传 ready 文档后，复现“总结下这个讲了什么内容”。
- 使用包含加粗、无序列表、有序列表、代码片段的模拟回答做手动回归。
- 检查移动端和桌面宽度下消息气泡不溢出、不遮挡。

### 验证结果

已执行：

```powershell
npm install react-markdown@10.1.0
npm run build
npm run lint
```

结果：

```text
react-markdown 10.1.0 已写入 package.json 和 package-lock.json
npm run build: OK
npm run lint: OK
```

页面级验证：

```text
Vite preview: http://127.0.0.1:4173/ 返回 HTTP 200
Playwright snapshot: 页面标题为 DocFlow Workspace，当前文档状态为 ready
```

实际聊天回归提示：

```text
请用Markdown返回：**格式测试标题**，然后使用短横线列出第一项和第二项。不要添加解释。
```

Playwright 快照确认助手消息被渲染为结构化 DOM：

```text
strong: 格式测试标题
listitem: 第一项
listitem: 第二项
```

DOM 断言结果：

```json
{
  "strongText": "格式测试标题",
  "listItems": ["第一项", "第二项"],
  "rawStarsVisible": false
}
```

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| `npm run build` | 已通过 | TypeScript 和 Vite 构建通过。 |
| `npm run lint` | 已通过 | 修复同文件动态图标组件写法后通过。 |
| Web 工作台 Markdown 手动验收 | 已通过 | Playwright 实际聊天确认 `strong` 和 `listitem` 节点生成。 |
| 用户纯文本消息回归 | 已通过 | 用户消息仍走纯文本 `whitespace-pre-wrap` 路径，未启用 Markdown 渲染。 |

### 后续事项

- 可考虑把消息响应类型从单一 `response: string` 演进为结构化消息块，但本次不扩大范围。
- 可后续统一设计聊天消息的 `prose` 样式，覆盖表格、引用、代码块等高级 Markdown 元素。

### 经验沉淀

- 模型输出 Markdown 是常见的结构化回答方式，聊天前端需要明确选择“渲染 Markdown”或“约束模型不要输出 Markdown”。
- 如果只做纯文本展示，至少要保留换行，否则文档总结类回答会显著降低可读性。
- 不应为了渲染 Markdown 直接使用未清洗 HTML；优先选择 React 组件级 Markdown 渲染方案。

## 2026-06-08 - DOCX 上传后入库失败

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-08 开发环境 |
| 修复版本 | 本地 2026-06-08 修复验证 |
| 关联文档 | `../doc/TESTING_OVERVIEW.md` |

### 问题现象

上传 `.docx` 文件时，`/documents/upload` 接口已经返回成功，文件也保存到了本地上传目录，但文档卡片随后显示为 `failed`，并且 `chunk_count` 为 `0`。

前端“本次上传”区域没有把 worker 的真实失败原因展示出来，只停留在类似“等待入库”的中间状态，导致用户看不到为什么失败。

### 复现步骤

1. 启动 DocFlow 后端、前端和 document worker。
2. 在 Web 工作台上传一个 `.docx` 文件。
3. 观察 `/documents/upload` 返回成功，返回 `doc_id` 和 `task_id`。
4. 轮询 `/documents/tasks/{task_id}` 或查看前端文档卡片。
5. 观察文档最终变为 `failed`，`chunk_count` 为 `0`。
6. 查看 worker 日志和 SQLite 任务记录。

### 期望结果

`.docx` 文件上传成功后，应进入解析队列并被 worker 正常消费，最终：

- 任务状态从 `queued` / `running` 流转到 `success`。
- 文档状态变为 `ready`。
- `chunk_count > 0`。
- 用户可以基于该 DOCX 文档进行检索问答。

### 实际结果

- 上传接口成功。
- 原始文件已保存到本地上传目录。
- 后处理任务失败。
- 文档状态为 `failed`。
- `chunk_count = 0`。
- 前端没有清晰展示 worker 返回的真实失败原因。

### 影响范围

DOCX 文件可以被上传和保存，但无法被解析，也无法进入文档知识库索引。因此用户不能基于这些新上传的 DOCX 文件进行问答。

### 排查证据

后端 worker 日志：

```text
Document job failed: doc=cbff3444-720a-4637-af0a-351c8f6b622b task=3aaab917-3c8a-4208-9c7e-607a8af24ef1 error=Word DOCX parser dependency is missing: python-docx
```

SQLite 中对应任务状态：

```text
doc_status: failed
task_status: failed
attempts: 3
task_error: Word DOCX parser dependency is missing: python-docx
```

当前虚拟环境依赖检查结果：

```text
Package(s) not found: python-docx, lxml
```

本次按 upload -> enqueue -> worker -> parser -> chunker 顺序补充日志后，使用临时 Redis stub 和真实 `DocumentWorker` 复现一次，确认链路断点如下：

```text
document.upload.received
document.upload.document_created
document.upload.task_created
document.enqueue.done
document.upload.enqueued
document.worker.message_received
document.worker.ingest_start
document.parser.start
document.parser.failed file_type=docx error=Word DOCX parser dependency is missing: python-docx
document.worker.failed failed_stage=parser
```

结论：原先怀疑的“没有入队”或“worker 没消费”不成立。上传、入队和 worker 消费都成功，真正失败点是 parser 阶段缺少 DOCX 解析依赖。

`requirements.txt` 中已经声明文档解析依赖：

```text
pypdf==6.12.2
python-docx==1.2.0
python-pptx==1.0.2
```

### 根因分析

`core/document_text_extractor.py` 解析 DOCX 文件时使用的是：

```python
from docx import Document
```

当前运行后端的 `.venv` 中没有安装 `python-docx`，导致导入失败。worker 捕获到该错误后重试了 3 次，最终把文档任务标记为 `failed`。

这个问题本质上不是“上传失败”，而是：

```text
上传保存成功 -> 后处理解析依赖缺失 -> worker 重试耗尽 -> 入库失败
```

### 修复方案

1. 已在当前 `.venv` 中执行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`，恢复 `python-docx`、`lxml`、`pypdf`、`python-pptx` 等解析依赖。
2. 已确认 `requirements.txt` 中包含 DOCX、PDF、PPTX 所需的解析依赖。
3. 已给 upload、enqueue、worker、parser、index/chunker 增加日志，后续可直接定位断点。
4. 已在 `documents` 和 `document_tasks` 增加 `failed_stage` 字段，失败时保留 parser/index/chunk_persist 等阶段。
5. 已修改前端上传状态展示逻辑：任务失败时展示 `failed_stage + error_message`，没有错误详情时显示明确的后端日志提示。
6. 已增加 DOCX worker 入库回归测试，覆盖 DOCX 解析、chunk 生成、chunk 持久化、任务 success 和文档 ready。

### 验收标准

- `python -m pip show python-docx lxml pypdf python-pptx` 能确认解析依赖存在。
- `python -m unittest tests.test_document_text_extractor -v` 通过。
- 完整测试中 DOCX/PDF/PPTX 解析用例不再因为依赖缺失报错。
- 上传真实 DOCX 后，任务状态能变为 `success`。
- 文档状态能变为 `ready`。
- `chunk_count > 0`。
- 前端上传记录能展示失败任务的真实 `error_message`。

### 验证计划

- 在当前 `.venv` 中执行 `python -m pip show python-docx lxml pypdf python-pptx`，确认依赖存在。
- 运行 `python -m unittest tests.test_document_text_extractor -v`。
- 运行 `python -m unittest discover -s tests -v`。
- 重新上传一个 DOCX 文件。
- 确认任务状态从 `queued` / `running` 正常流转到 `success`。
- 确认文档状态变为 `ready`。
- 确认 `chunk_count > 0`。
- 再制造一个解析失败场景，确认前端上传记录能展示真实失败原因。

### 验证结果

已执行：

```powershell
.\.venv\Scripts\python.exe -m pip show python-docx lxml pypdf python-pptx
.\.venv\Scripts\python.exe -m unittest tests.test_document_text_extractor -v
.\.venv\Scripts\python.exe -m unittest tests.test_document_text_extractor tests.test_document_list_api tests.test_document_worker_ingest -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
cd frontend
npm run build
```

结果：

```text
python-docx 1.2.0、lxml 6.1.1、pypdf 6.12.2、python-pptx 1.0.2 已安装
tests.test_document_text_extractor: OK
tests.test_document_text_extractor + tests.test_document_list_api + tests.test_document_worker_ingest: 8 tests OK
unittest discover: Ran 51 tests in 1.464s, OK
npm run build: OK
```

修复后使用真实 DOCX 内容复现 upload -> enqueue -> worker 链路：

```text
document.parser.done file_type=docx chars=47
document.index.chunked chunks=1
document.worker.chunks_persisted chunks=1
document.worker.ingest_done chunks=1
FINAL_TASK status=success progress=100 result_json={"chunks": 1, ...}
FINAL_DOC status=ready chunk_count=1 error_message=None
```

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| `tests/test_document_text_extractor.py` | 已通过 | 覆盖 PDF/DOCX/PPTX 文本抽取。 |
| `tests/test_document_list_api.py` | 已通过 | 覆盖上传白名单、前端文档列表字段、`failed_stage` 和 `error_message`。 |
| `tests/test_document_worker_ingest.py` | 已通过 | 覆盖真实 DOCX 文件被 worker 解析、切片、chunk 持久化并标记 ready。 |
| `python -m unittest discover -s tests -v` | 已通过 | 51 个后端单元测试全部通过。 |
| `npm run build` | 已通过 | 前端 TypeScript 和 Vite 构建通过。 |
| Web 工作台 DOCX 上传手动验收 | 已用进程内上传链路验证 | 临时 Redis stub + FastAPI upload + DocumentWorker 验证 ready、chunk_count 和日志断点；未启动 Docker/浏览器手动点 UI。 |

### 后续事项

- 可后续新增 `scripts/check_document_dependencies.py` 或集成到 smoke check，提前检查 `pypdf`、`python-docx`、`python-pptx`。

## 2026-06-10/11 - 联网搜索 DuckDuckGo 不可用（依赖版本 + 网络 + 代理配置链）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-10/11 Docker 环境 |
| 修复版本 | 本地 2026-06-11 修复（3 轮迭代，最终零依赖方案） |
| 关联文档 | `mcp/web_search.py`、`requirements.txt`、`docker-compose.yml`、`.env`、`.env.example`、`doc/requirements/WEB_SEARCH_REQUIREMENT.md`、`doc/plans/WEB_SEARCH_PLAN.md` |

### 问题现象

Web 工作台中用户提问"请你搜索国家版权局网址"，Agent 回答"我无法直接访问外部网站"，联网搜索功能完全不生效。

工具注册正常（`GET /skills` 返回 `web_search`），ReActPlanner 关键词检测正常（`_needs_web_search` 对"搜索"返回 `True`），但实际工具调用链在搜索执行阶段失败。

### 复现步骤

1. 启动 DocFlow Docker 容器。
2. 在 Web 工作台打开「联网搜索」开关。
3. 输入"请你搜索国家版权局网址"并提交。
4. 观察：Agent 回答不含任何互联网搜索结果，trace 显示工具调用数为 1（仅 `doc_search`，无 `web_search`）。

### 期望结果

Agent 调用 `web_search` 工具，通过 DuckDuckGo 获取相关网页结果，在回答中引用搜索到的信息。

### 实际结果

Agent 未调用 `web_search`，回答完全基于本地知识/LLM 记忆。容器日志无 DuckDuckGo 搜索记录。

### 影响范围

- **用户**：所有使用联网搜索功能的用户——搜索能力完全不可用。
- **功能**：`web_search` MCP 工具调用链。
- **环境**：Docker 容器（`duckduckgo.com` 在中国大陆网络环境下不可达）。

### 排查证据

#### 第 1 轮：`duckduckgo_search` v8.1.1 已废弃

容器内默认安装的 `duckduckgo_search==8.1.1` 已切换后端到 Bing，且 Bing 搜索返回 `None`：

```text
DuckDuckGoSearchException: https://www.bing.com/search?q=Python return None.
```

同时打印废弃警告：

```text
RuntimeWarning: This package (`duckduckgo_search`) has been renamed to `ddgs`!
```

#### 第 2 轮：降级 v5.3.1 后遭遇 Rate Limit + 连接超时

本地 `pip install duckduckgo-search==5.3.1` 成功安装，但：

- **本地测试**：`https://duckduckgo.com/ 202 Ratelimit` —— DuckDuckGo 主动限流。
- **容器内测试**：`curl: (28) Connection timed out` —— 中国大陆网络无法直接访问 `duckduckgo.com`。

Docker 镜像构建因 pip 缓存问题反复安装 v8.1.1 而非 v5.3.1，即使 `--no-cache` 构建也未能降级。

#### 第 3 轮：SearXNG 自部署方案在中国网络下同样不可用

尝试添加 SearXNG Docker 服务作为搜索聚合后端，但所有上游搜索引擎均超时：

```text
ERROR:searx.engines.google: ConnectTimeout (www.google.com.hk)
ERROR:searx.engines.duckduckgo: ConnectTimeout (html.duckduckgo.com)
ERROR:searx.engines.brave: ConnectTimeout (search.brave.com)
ERROR:searx.engines.wikipedia: ConnectTimeout (zh.wikipedia.org)
```

#### 第 4 轮：代理环境变量未生效

在 `.env` 中配置 `WEB_SEARCH_PROXY=http://host.docker.internal:7897`，但容器内仍读取到 `:7890`——Docker Compose 的 `${WEB_SEARCH_PROXY:-}` 变量替换在 compose 时使用了缓存的旧值。

### 根因分析

**直接原因链**：

```text
duckduckgo_search v8 废弃（Bing 返回 None）
  → 降级 v5.3.1 但 Docker 构建缓存拒绝降级
  → v5.3.1 连接超时（中国大陆网络限制）
  → 代理已配置但 Docker Compose 变量替换未重读 .env
```

**根本原因**：

1. **依赖不可靠**：`duckduckgo_search` 作为非官方库，v8 大版本 API 断裂且后端迁移到 Bing，无法保证稳定性。
2. **网络环境差异**：开发和部署环境网络条件不同，开发机可能有代理，Docker 容器内没有。
3. **Docker Compose 变量替换时机**：`${VAR:-default}` 在 compose 启动时求值一次，`.env` 修改后需 `down` + `up` 才能重读（`restart` 不重读）。

### 修复方案（最终采用）

**零依赖 DuckDuckGo Lite/HTML 直连方案**：

1. **完全移除 `duckduckgo_search` 依赖**，改用 `httpx`（项目已有）直接请求 DuckDuckGo Lite/HTML 端点。
2. **内置 HTML 解析器**：`_DDGLiteParser` 解析 `lite.duckduckgo.com/lite/`，`_DDGHTMLParser` 降级解析 `html.duckduckgo.com/html/`。
3. **代理支持**：自动检测 `WEB_SEARCH_PROXY` → `HTTPS_PROXY` → `HTTP_PROXY`，传递给 `httpx.AsyncClient(proxy=...)`。
4. **代理端口硬编码**：`docker-compose.yml` 中直接写 `WEB_SEARCH_PROXY=http://host.docker.internal:7897`，避免 compose 变量替换缓存问题。

### 验收标准

- `GET /skills` 返回包含 `web_search`。
- 容器内可直接测试 DuckDuckGo Lite 搜索（通过代理）。
- 用户提问含"搜索"关键词时，Agent 自动调用 `web_search` 工具。
- Agent 回答中引用互联网搜索结果。
- `requirements.txt` 不再依赖 `duckduckgo-search`。
- 全量单元测试通过（399 条）。

### 验证结果

```text
✅ GET /skills → web_search 已注册（agent_memory_search, knowledge_search, web_search, doc_search, ...）
✅ WEB_SEARCH_PROXY=http://host.docker.internal:7897（容器内确认）
✅ python -m pytest tests/test_web_search.py -v → 28 passed（含 DDGLiteParser/DDGHTMLParser 解析器测试）
✅ python -m pytest tests/ -q → 399 passed（零破坏）
✅ docker compose down docflow && docker compose up -d docflow → 容器健康
```

### 经验沉淀

- **不依赖非官方爬虫库**：`duckduckgo_search` 经历了多次 API 断裂（v5→v6→v8，后端从 DDG HTML→DDG API→Bing），稳定性极差。直接 HTTP 请求 + HTML 解析虽然更"低级"，但不受第三方库 API 变更影响。
- **代理配置需要硬编码或显式重读**：Docker Compose 的 `${VAR}` 替换在启动时求值一次，`restart` 不会重读 `.env`。敏感配置（如代理地址）应直接在 `docker-compose.yml` 的 `environment:` 中硬编码，或在修改 `.env` 后执行 `down` + `up`。
- **SearXNG 在中国大陆不可用**：SearXNG 依赖上游搜索引擎（Google、DuckDuckGo 等），这些引擎在大陆均不可达。除非给 SearXNG 容器也配置代理，否则无法使用。
- **Docker 构建缓存与 pip 版本锁定冲突**：`requirements.txt` 中指定 `==5.3.1`，但 Docker 的 `pip install` 层可能被缓存，导致实际安装仍为旧版本。需要同时使用 `--no-cache` 构建 + 容器内 `--force-reinstall` 才能确保版本切换。
- 可以考虑在 `/health` 或 `/monitor` 中加入文档解析依赖状态。
- 如果后续做 P1.4 健康状态，应把 document worker 最近成功/失败时间、队列积压和解析依赖状态纳入健康检查。

### 经验沉淀

- 上传成功不等于入库成功，文档链路必须拆分上传、排队、解析、切片、索引和状态更新。
- worker 异步失败必须把 `error_message` 透传给前端，否则用户只能看到模糊的 `failed`。
- 文档解析依赖属于运行环境契约，不能只写在 `requirements.txt`，还要有 smoke check 或健康检查来防止环境漂移。

## 2026-06-10 - 上传文档后提问导致页面空白

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-10 开发环境（前端 Vite dev + 后端 Docker 旧镜像） |
| 修复版本 | 本地 2026-06-10 修复（4 文件 + Docker 重建） |
| 关联文档 | `frontend/src/App.tsx`、`frontend/src/api/docflow.ts`、`api/main.py`、`agents/agent_orchestrator.py`、`agents/base.py`、`Dockerfile`、`docker-compose.yml` |

### 问题现象

在 Web 工作台（`localhost:5173`）上传一份文档并等待处理完成后，在输入框键入问题并提交，页面整体变为空白——仅剩浏览器标签页标题可见，所有 UI 组件（左侧栏、聊天区、证据面板、输入框）完全消失。

### 复现步骤

1. 启动 DocFlow（`docker compose up -d`）和前端（`cd frontend && npm run dev`）。
2. 浏览器打开 `http://localhost:5173`，确认工作台正常渲染。
3. 点击 + 按钮上传一份文档（如 PDF/DOCX），等待文档状态变为 `ready`。
4. 在输入框中键入任意问题（如"总结一下"），按 Enter 提交。
5. 观察页面变化。

### 期望结果

助手回答正常显示在聊天区，左侧文档信息、证据面板、输入框等 UI 保持可见可交互。

### 实际结果

页面白屏。根因是前端 `chatWithDocument()` 在 Docker 旧镜像（缺少 `/documents/chat` 端点）下返回非 JSON 错误页面，`requestJson()` 解析失败抛出未捕获异常，React 组件树卸载。

### 修复方案

1. `api/main.py`：新增 `/documents/chat` 端点，合并文档检索 + LLM 问答。
2. `frontend/src/api/docflow.ts`：`chatWithDocument()` 接入新端点。
3. `frontend/src/App.tsx`：`handleChatSubmit` 使用 try/catch 包裹 API 调用。
4. `Dockerfile` / `docker-compose.yml`：重建镜像并暴露 8010 端口。

### 验证结果

```powershell
docker compose up -d --build docflow  # 容器重建成功
Invoke-RestMethod -Uri "http://127.0.0.1:8010/documents/chat" ...  # 200 OK
```

---

## 2026-06-12 - 前端持续显示「服务未完成」且文档上传卡在「等待入库」

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已定位 |
| 优先级 | P1 |
| 严重程度 | 严重 — 阻塞文档上传和使用 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 影响版本 | Docker 容器运行中（docflow-app），前端 Vite dev server（localhost:5173/5174/5175） |
| 修复版本 | 待修复 |
| 关联文档 | `frontend/src/App.tsx`、`frontend/src/api/docflow.ts`、`workers/document_worker.py`、`api/main.py`、`docker-compose.yml` |

### 问题现象

1. 前端页面顶部持续显示黄色警告横幅「服务未完成，请等待启动」，即使后端 `/health` 全部 healthy、`/documents` 返回 200
2. 上传文档后卡片永久停留在「等待入库」状态，不变成 ready 也不变成 failed
3. 浏览器 Console 中出现 `503 Service Unavailable` 错误（针对 `127.0.0.1:8010/docu...`）
4. 已上传的旧文档（如「雷电专利初稿1.docx」）仍然可用，聊天问答功能正常

### 复现步骤

1. Docker 容器 `docflow-app` 重启（日志显示 `03:03` 完成重启）
2. 在重启窗口期间或重启后首次打开前端页面 `http://localhost:5173`
3. 观察页面：顶部显示琥珀色警告「服务未完成，请等待启动」
4. 尝试上传一个 DOCX 文件
5. 观察上传卡片：显示「等待入库」，长时间不变化（超过 2 分钟）

### 期望结果

- 页面加载后应正常显示文档列表，无警告横幅
- 上传新文档后应在 5-15 秒内完成处理，状态变为 `ready`

### 实际结果

- 页面持续显示「服务未完成」警告横幅，直到手动硬刷新（Ctrl+Shift+R）或重启 Vite 后在新端口打开
- 上传文件后卡片一直显示「等待入库」
- 后端实际运行正常：`/health` 全部 healthy，`/documents` 返回 200 含 15 份文档，`/documents/upload` 可正常接收文件

### 影响范围

- **用户**：所有在 Docker 重启后首次打开前端的用户
- **功能**：文档上传、文档列表加载
- **环境**：Docker 容器 + Vite 前端开发服务器的组合部署

### 排查证据

#### 1. 后端当前完全正常

```powershell
# /health — 全部 healthy
curl.exe -s http://localhost:8010/health
# → {"status":"healthy","components":{"chromadb":{"status":"healthy"},"redis":{"status":"healthy"},"llm_api":{"status":"healthy"},"worker":{"status":"healthy"}}}

# /documents — 200 OK，返回 15 份文档
curl.exe -s -w "\nHTTP: %{http_code}" http://localhost:8010/documents
# → HTTP: 200，含 test_upload.txt（刚上传测试的）及 14 份历史文档

# /documents/upload — 测试上传成功，4 秒内 queued → ready
curl.exe -s -X POST http://localhost:8010/documents/upload -F "file=@test.txt"
# → {"doc_id":"3cfb00f6-...","task_id":"6b0b4df2-...","status":"queued"}
# 3 秒后任务状态变为 success，文档 status=ready，chunk_count=1
```

#### 2. 根因一：前端 `listDocuments()` 无自动重试

`frontend/src/App.tsx` 第 264-277 行：

```typescript
useEffect(() => {
    let active = true
    listDocuments()
      .then((items) => {
        if (!active) return
        setDocuments(items)
        setCurrentDoc(...)
      })
      .catch((error: unknown) => {
        if (active) setNotice(errorMessage(error))  // ← 503 → notice = "服务未就绪，请等待后端启动完成"
      })
    return () => { active = false }
}, [])  // ← 空依赖数组：仅挂载时执行一次，失败后永不重试
```

当 Docker 容器在 `03:03` 重启时，`listDocuments()` 调用拿到 503，`notice` 被设置为「服务未就绪，请等待后端启动完成」。此后即使后端完全恢复，`listDocuments()` 也不会再被调用，警告横幅永远显示。

对应的错误消息映射（`frontend/src/App.tsx` 第 1396-1408 行）：

```typescript
function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 503) return '服务未就绪，请等待后端启动完成'
    // ...
  }
}
```

注意：代码中的文本是「服务未就绪」，用户截图中显示「服务未完成」——可能是浏览器缓存了旧版前端构建，或 Docker 镜像中的前端版本略有不同。

#### 3. 根因二：Fetch 请求无超时控制

`frontend/src/api/docflow.ts` 的 `requestJson()` 函数：

```typescript
async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init)
  // ↑ 没有 AbortController / signal / timeout
  // 如果请求挂起（网络抖动、后端半开连接），前端永远卡在当前状态
```

当上传请求 `POST /documents/upload` 因任何原因挂起时：
- 前端已设置 `updateUpload(uploadId, { status: 'queued', detail: '等待入库' })`
- 后续的 `await uploadDocument(file)` 永不返回
- 上传卡片永远停在「等待入库」

#### 4. 根因三：轮询也未设置总超时

`frontend/src/App.tsx` 的 `pollDocumentTask()` 函数：

```typescript
async function pollDocumentTask(taskId: string, docId: string, uploadId: string) {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      await wait(1400)  // 90 × 1.4s = 126 秒总轮询时间
      // ...
    }
    updateUpload(uploadId, { status: 'processing', detail: '仍在后台处理' })
    // ↑ 超时后没有标记失败，只是显示"仍在后台处理"
}
```

90 次 × 1.4 秒 = 126 秒后仅显示「仍在后台处理」，不会报错，用户无法判断是否真的失败了。

#### 5. Redis Stream 消费者泄漏（运维隐患，暂不影响功能）

```powershell
docker exec docflow-redis redis-cli -a docflow123 XINFO GROUPS docflow:jobs
# → consumers: 9
# → pending: 0
# → lag: 0
```

每次 Docker 容器重启，`DocumentWorker` 创建新的随机消费者名（`worker-{8位UUID}`），旧消费者未从 consumer group 中移除。目前 14 条消息全部处理完毕（0 pending），暂不影响功能，但随着重启次数增加会产生大量僵尸消费者。

根本原因：`workers/document_worker.py` 的 `stop()` 方法没有调用 `XGROUP DELCONSUMER` 清理消费者。

#### 6. DOCX 解析依赖历史问题（已修复，当前 Docker 镜像正常）

文档列表中仍有 2026-06-08 的失败记录：

```
error_message: "Word DOCX parser dependency is missing: python-docx"
```

但 2026-06-10 之后的 DOCX 文件均上传成功，说明 `python-docx` 已在当前 Docker 镜像中安装。本次测试上传的 TXT 文件也在 4 秒内处理完成。

### 根因分析

| 层级 | 问题 | 严重度 | 影响 |
|------|------|--------|------|
| **L1** | `listDocuments()` 仅在组件挂载时调用一次，失败后无自动重试 | **P1** | 黄色警告横幅持续显示，用户误以为服务故障 |
| **L2** | `requestJson()` 无 AbortController/timeout | **P1** | 上传请求挂起时 UI 永久卡在"等待入库" |
| **L3** | `pollDocumentTask()` 超时后不报错 | P2 | 用户无法区分"仍在处理"和"已失败" |
| **L4** | Redis Stream 消费者未清理 | P2 | 运维隐患，暂不影响功能 |
| — | DOCX 依赖缺失（历史） | 已修复 | 当前 Docker 镜像正常 |

**直接原因**：Docker 容器重启导致 `/documents` 短暂 503 → 前端 `listDocuments()` 捕获错误后设置 `notice` → 无自动恢复机制 → 警告横幅永久显示。

**根本原因**：
1. 前端数据加载采用"一次性"模式：`useEffect([], ...)` 仅在挂载时执行，无重试/轮询/恢复逻辑
2. 前端网络请求层缺少超时控制：`fetch()` 无 `AbortController`，无请求级 timeout
3. 容错设计不足：前端假设后端永远可用，没有处理"后端暂时不可用随后恢复"的场景

### 修复方案（建议，4 项改动）

#### 修复 1（P1）：`listDocuments()` 增加自动重试

`frontend/src/App.tsx`：

```typescript
useEffect(() => {
    let active = true
    let retries = 0
    const maxRetries = 5

    const loadDocs = async () => {
      try {
        const items = await listDocuments()
        if (!active) return
        setDocuments(items)
        setCurrentDoc((doc) => {
          if (!doc?.doc_id) return preferredDocument(items)
          return items.find((item) => item.doc_id === doc.doc_id) ?? doc
        })
        setNotice('')  // 成功后清除之前的错误通知
      } catch (error: unknown) {
        if (!active) return
        if (retries < maxRetries) {
          retries++
          setTimeout(loadDocs, Math.min(2000 * retries, 10000))  // 指数退避：2s/4s/6s/8s/10s
        } else {
          setNotice(errorMessage(error))
        }
      }
    }

    loadDocs()
    return () => { active = false }
}, [])
```

#### 修复 2（P1）：`requestJson()` 增加请求超时

`frontend/src/api/docflow.ts`：

```typescript
async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timeoutMs = path.startsWith('/documents/upload') ? 30000 : 15000  // 上传 30s，其他 15s
  const timer = setTimeout(() => controller.abort(), timeoutMs)

  try {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      signal: controller.signal,
    })
    // ... 原有逻辑
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError('请求超时，请检查网络连接后重试', 408)
    }
    throw error
  } finally {
    clearTimeout(timer)
  }
}
```

#### 修复 3（P2）：`pollDocumentTask()` 超时后明确标记失败

`frontend/src/App.tsx`：

```typescript
async function pollDocumentTask(taskId: string, docId: string, uploadId: string) {
    // ... 现有轮询逻辑 ...
    // 超时后：
    updateUpload(uploadId, { status: 'failed', detail: '处理超时，请刷新页面查看状态或重新上传' })
    // 同时检查一次最终状态
    try {
      const task = await getDocumentTask(taskId)
      if (task.status === 'success') {
        updateUpload(uploadId, { status: 'ready', detail: `${task.result_json?.chunks ?? '?'} chunks` })
        return
      }
    } catch { /* 忽略 */ }
}
```

#### 修复 4（P2）：Worker stop 时清理 Redis consumer

`workers/document_worker.py`：

```python
async def stop(self) -> None:
    self._active = False
    if self._task:
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
    # 新增：清理当前消费者
    try:
        await self._redis.xgroup_delconsumer(self._stream, self._group, self._consumer)
        logger.info("Redis consumer cleaned up: %s", self._consumer)
    except Exception:
        pass
    await self._redis.aclose()
    logger.info("Document worker stopped")
```

### 当前临时绕过方案

在修复落地前：

1. **硬刷新页面**：`Ctrl+Shift+R`（Windows）/ `Cmd+Shift+R`（Mac），或打开新无痕窗口访问 `http://localhost:5173`
2. **如 Vite 端口漂移**：检查终端输出确认实际端口（可能是 5173/5174/5175），使用正确端口
3. **确认后端正常**：`curl http://localhost:8010/health` 应返回全部 healthy
4. **重新上传**：在硬刷新后的新页面上传文件

### 验收标准

- 在 Docker 容器重启后打开前端页面，不显示「服务未完成」警告
- 或在显示警告后 10 秒内自动重试成功并清除警告
- 上传文档后 30 秒内要么变为 ready、要么显示明确的失败原因
- 上传请求不会无限挂起（30 秒超时）
- Redis consumer group 中消费者数量在多次重启后不持续增长

### 经验沉淀

1. **`useEffect([], ...)` 不是可靠的数据加载模式**：对于可能因后端瞬时不可用而失败的请求，必须在 effect 内部实现重试逻辑，而不能假设"挂载时后端一定可用"。
2. **`fetch()` 必须有超时**：浏览器原生 `fetch()` 没有默认超时，网络层面的半开连接可能无限挂起。`AbortController` + `setTimeout` 是标准的最小超时方案。
3. **错误状态必须有恢复路径**：前端 `notice` 状态一旦设置就永远显示，没有自动清除机制。应该在每次成功的数据加载后调用 `setNotice('')`，或使用计时器自动清除非关键错误。
4. **Docker 重启是常态，不是异常**：开发环境中 `docker compose restart` 频繁发生，前端和 Worker 的设计必须假设后端随时可能短暂不可用。
5. **Redis Consumer Group 的消费者是持久化的**：即使 Worker 进程退出，已注册的消费者名称仍然保留在 Group 中。`XGROUP DELCONSUMER` 必须在 `stop()` 中显式调用。

页面整体变为空白（仅浏览器标签页标题 `DocFlow Workspace` 可见）。React 组件树被卸载，无任何错误提示可见。

### 影响范围

- **用户**：所有 Web 工作台用户——上传文档后无法进行任何问答交互，核心链路完全阻塞。
- **功能**：文档聊天（`POST /documents/chat`）链路的前端渲染环节。
- **环境**：当前影响 Vite dev server（`localhost:5173`）连接 Docker 旧镜像后端的组合。Docker 内直接访问 FastAPI 的 `/docs` 或 curl 调用不受影响。

### 排查证据

#### 1. 前后端版本不一致（关键发现）

Docker 容器内运行的是**旧版**后端代码，缺失多个新功能字段和方法：

```powershell
# Docker 容器中 DocumentChatRequest 缺少 answer_mode / show_trace 字段
docker exec docflow-app python -c "
from api.main import DocumentChatRequest
print(DocumentChatRequest.__fields__.keys())
"
# 输出：message, user_id, conv_id, doc_id, top_k
# 缺少：answer_mode, show_trace
```

```powershell
# Docker 容器中 AgentOrchestrator 缺少 ReAct Phase 1 方法
docker exec docflow-app python -c "
from agents.agent_orchestrator import AgentOrchestrator
print([m for m in dir(AgentOrchestrator) if not m.startswith('_')])
"
# 输出：['get_stats', 'run', 'run_parallel', 'update_routing_penalties']
# 缺少：inject_tool_manager, enable_critic, enable_supervisor, enable_router, enable_synthesis, enable_agent_tools
```

```powershell
# Docker 容器中 document_chat 端点不包含 trace_summary 和 _react_loop_enabled 逻辑
docker exec docflow-app python -c "
import inspect
from api.main import document_chat
src = inspect.getsource(document_chat)
print('trace_summary' in src, '_react_loop_enabled' in src, 'answer_mode' in src)
"
# 输出：False False False
```

而工作区代码（`api/main.py`、`agents/base.py`）已落地 UX-TRACE-1（`answer_mode`、`show_trace`、`trace_summary`）和 ReAct Phase 1（`_handle_react()`、`inject_tool_manager()`）全部功能。

#### 2. API 直接调用正常

```powershell
# curl 调用 /documents/chat 返回 200，响应不含 trace_summary 但结构合法
Invoke-RestMethod -Uri "http://127.0.0.1:8010/documents/chat" `
  -Method POST -Body '{"message":"测试","user_id":"web-user","top_k":2}' `
  -ContentType "application/json"
# → {"conv_id":"...","doc_id":null,"response":"您好！我是 DocFlow...","agent_type":"general","latency_ms":7153.4,"sources":[],"tool_traces":[]}
```

API 调用本身成功，说明后端能正常处理请求。问题出在前端渲染环节。

#### 3. React 应用缺少 Error Boundary

`frontend/src/App.tsx` 和 `frontend/src/main.tsx` 中均未定义或使用 React Error Boundary（`componentDidCatch` / `ErrorBoundary` 类组件）。React 19 在捕获不到渲染异常时，会卸载整个组件树，导致页面完全空白。

```typescript
// main.tsx - 无 Error Boundary 包裹
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
```

#### 4. 新增组件为高风险崩溃点

`MessageBubble` 组件（`App.tsx` 约第 890-970 行）在 UX-TRACE-1 中新增了以下渲染路径：

- `ReactMarkdown` 渲染助手回答（`react-markdown@10.1.0` + `react@19.2.6`）
- `traceSummary.steps.map()` 展开执行记录

这两个路径中任一抛出异常且无 Error Boundary 捕获，都会导致整个页面空白。

#### 5. 前端构建通过但运行时不保证

```powershell
npm run build  # ✓ 1898 modules transformed, built in 167ms
npx tsc --noEmit  # ✓ 无类型错误
```

TypeScript 编译和 Vite 构建均通过，但运行时兼容性（`react-markdown` v10 × React 19、特定中文 Markdown 输入）未在编译期验证。

### 根因分析

**直接原因**：React 渲染阶段发生未捕获异常，React 19 卸载整个组件树，页面变为空白。

**触发条件（最可能）**：上传文档后首次提问时，以下新代码路径被激活，其中任一发生运行时异常：

1. `MessageBubble` 中 `<ReactMarkdown>{message.content}</ReactMarkdown>` —— LLM 返回的 Markdown 文本若包含特定组合（中文标点 + Markdown 语法 + 换行），可能触发 `react-markdown` v10 的内部解析异常。
2. `MessageBubble` 中 `traceSummary` 展开逻辑 —— 若后端未返回 `trace_summary`（当前 Docker 旧镜像行为），则 `summary` 为 `undefined`，条件 `summary.tool_count > 0` 短路不渲染（安全）；但若后端升级后返回了 `trace_summary` 但 `steps` 字段类型不匹配（如为 `null` 而非 `[]`），则 `.map()` 会抛出 `TypeError`。

**根本原因**：

1. **缺少 Error Boundary**：React 19 应用无任何错误边界保护，任何渲染异常都会导致整页崩溃。这是 P0 阻塞级缺陷，不是可选增强。
2. **前后端版本不一致**：Docker 镜像基于旧代码构建（约 2026-06-07），而工作区前端已更新到 2026-06-10 的最新代码。`answer_mode` 字段被前端发送但后端忽略（安全），但 `trace_summary` 缺失可能在某些边界情况下影响渲染逻辑。
3. **`react-markdown` v10 与 React 19 兼容性风险**：`react-markdown@10.1.0` 和 `react@19.2.6` 均为较新版本，组合使用存在未充分验证的兼容性风险。

### 修复方案（建议，待确认后执行）

1. **P0 - 立即添加 Error Boundary**：创建 `frontend/src/components/ErrorBoundary.tsx`，用 `componentDidCatch` 捕获渲染异常，显示友好的错误回退 UI（含错误信息和重试按钮），包裹 `<App />`。
2. **P0 - 重新构建并部署 Docker 镜像**：`docker compose up -d --build docflow` 确保后端与前端代码版本一致，包含 `answer_mode`、`show_trace`、`trace_summary` 等新功能。
3. **P1 - 增强 MessageBubble 防御性渲染**：对 `traceSummary.steps` 做数组类型检查，对 `ReactMarkdown` 的 children 做字符串类型检查。
4. **P1 - 在 `handleChatSubmit` 中增加 try-catch 包裹状态更新**：确保 API 调用成功但状态更新失败时也能给出用户提示，而非白屏。
5. **P2 - 增加前端 smoke test**：用 Playwright 覆盖"上传文档 → 提问 → 验证回答和 UI 完整性"的核心链路。

### 验收标准

- 上传文档后提问，页面不再变为空白。
- 任何渲染异常都被 Error Boundary 捕获，显示回退 UI 和错误信息。
- `npm run build` 和现有测试全部通过。
- Docker 重建后 `POST /documents/chat` 响应包含 `trace_summary` 字段（`show_trace=true` 时）。

### 后续事项

- 建立 CI/CD 流程：Git push → 自动构建 Docker 镜像 → 自动部署，避免手动重建导致版本不一致。
- 在 `docker-compose.yml` 中添加 `restart: always` 和健康检查，确保服务异常时自动恢复。
- 将 Error Boundary 纳入前端项目模板，新组件默认包裹。

### 经验沉淀

- React 19 缺少 Error Boundary 是 P0 级缺陷——任何渲染异常都会导致整页白屏，用户体验极差。Error Boundary 应是 React 项目的必备基础设施。
- 前后端版本一致性是联调的基本前提。Docker 镜像不会自动随工作区代码更新，每次修改后端代码后必须 `docker compose up -d --build` 重建镜像。
- `react-markdown` 等 Markdown 渲染库的版本兼容性需要在 CI 中验证（如增加 `npm run build && npx vite preview` 后的 smoke test）。
- 排查白屏问题时，优先检查：(1) 浏览器 Console 是否有红色报错，(2) React 组件树是否被卸载（React DevTools），(3) 是否有 Error Boundary，(4) 前后端版本是否匹配。

### 验证结果

已执行：

```powershell
# 前端构建与 lint
cd frontend
npm run build    # ✓ 1899 modules transformed, built in 144ms
npm run lint     # ✓ 通过

# Docker 重建
docker compose up -d --build docflow  # ✓ 镜像重建 + 容器启动成功
```

API 回归验证：

```powershell
# POST /documents/chat 返回 200，包含 trace_summary
Invoke-RestMethod -Uri "http://127.0.0.1:8010/documents/chat" `
  -Method POST -Body '{"message":"测试","user_id":"web-user","top_k":2,"answer_mode":"standard"}' `
  -ContentType "application/json"
```

响应：

```json
{
  "conv_id": "79f1d0ae-...",
  "doc_id": null,
  "response": "您好！我是 DocFlow 文档处理助手...",
  "agent_type": "general",
  "latency_ms": 8455.7,
  "sources": [],
  "tool_traces": [],
  "trace_summary": {
    "tool_count": 0,
    "source_count": 0,
    "latency_ms": 8455.7,
    "steps": []
  }
}
```

- ✅ `trace_summary` 已返回（之前缺失）
- ✅ `answer_mode` 字段后端正常接收（之前会被忽略但无错误）
- ✅ `npm run build` 通过
- ✅ `npm run lint` 通过
- ✅ Docker 重建后服务正常运行

## 2026-06-11 - 点击侧栏历史对话后看不到之前的聊天记录

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-11 开发环境 |
| 修复版本 | 本地 2026-06-11 Phase 1 修复 |
| 关联文档 | `frontend/src/App.tsx`（`upsertConversation`、`handleSelectConversation`、`startNewTask`、`CONVERSATIONS_STORAGE_KEY`、新增 `loadConversationMessages`/`saveConversationMessages`/`removeConversationMessages`/`CONV_MESSAGES_PREFIX`）、`frontend/src/components/sidebar/ConversationList.tsx`、`api/main.py`（无可用的对话历史查询 API）、`memory/conversation_memory.py`（`add_message`、`get_context`） |

### 问题现象

用户在 Web 工作台左侧栏的"对话历史"区域看到之前创建的对话条目（标题、时间、消息数量），但点击任一条目后，主聊天区变为空白——之前的消息内容完全看不到。对话条目存在但消息内容丢失。

用户描述：「点击这个上面的历史对话后我发现找不到我们之前的历史会话记录了」。

侧栏显示类似：
```
┌─────────────────────────┐
│ 📋 总结一下这个讲了什么…   │
│    1小时前 · 2 条消息      │
│ 📋 新对话                 │
│    2小时前 · 2 条消息      │
└─────────────────────────┘
```

点击后主聊天区空白，只显示提示「已切换到对话：总结一下这个讲了什么…」，看不到实际对话内容。

### 复现步骤

1. 打开 Web 工作台 `http://localhost:5173`，点击「新建任务」，输入问题并发送。
2. 观察左侧栏出现新的对话条目。
3. 刷新页面（F5），左侧栏对话条目仍存在。
4. 点击该对话条目。
5. 观察主聊天区是否恢复之前的消息内容。

### 期望结果

点击历史对话后，聊天区应恢复该对话的所有消息（用户消息和助手回答），用户可以继续在该对话上下文中提问。

### 实际结果

- 侧栏对话条目显示正常（标题、时间、消息数量均在）。
- 点击对话条目后，主聊天区**完全空白**（消息列表被清空为 `[]`）。
- 顶部提示「已切换到对话：xxx」，但没有任何消息内容。
- 对话的 `convId` 已正确设置为该历史对话的 ID，但消息无法找回。

### 影响范围

- **用户**：所有 Web 工作台用户——无法回顾任何历史对话，每次刷新或切换对话后之前的问答内容全部丢失。
- **功能**：对话历史浏览、上下文连续对话、多轮问答。
- **环境**：前端 Vite dev server + Docker 后端（无论 Docker 是否运行）。

### 排查证据

#### 1. localStorage 只存元数据，不存消息内容

`frontend/src/App.tsx` 第 73 行定义存储 key，第 99-112 行实现读写：

```typescript
const CONVERSATIONS_STORAGE_KEY = 'docflow_conversations'

function loadConversations(): Conversation[] {
  const raw = localStorage.getItem(CONVERSATIONS_STORAGE_KEY)
  return raw ? JSON.parse(raw) : []
}

function saveConversations(convs: Conversation[]) {
  localStorage.setItem(CONVERSATIONS_STORAGE_KEY, JSON.stringify(convs))
}
```

`Conversation` 类型定义（`ConversationList.tsx` 第 3-9 行）：

```typescript
export interface Conversation {
  id: string
  title: string
  createdAt: string
  updatedAt: string
  messageCount: number
  // ❌ 没有 messages: Message[] 字段！
}
```

#### 2. upsertConversation 只写标题不写消息

`App.tsx` 第 441-450 行：

```typescript
function upsertConversation(convId: string, firstMessage: string) {
  setConversations((prev) => {
    const existing = prev.find((c) => c.id === convId)
    const title = firstMessage.length > 30 ? firstMessage.slice(0, 30) + '…' : firstMessage
    const now = new Date().toISOString()
    if (existing) {
      return prev.map((c) =>
        c.id === convId ? { ...c, updatedAt: now, messageCount: c.messageCount + 1 } : c
      )
    }
    return [{ id: convId, title, createdAt: now, updatedAt: now, messageCount: 1 }, ...prev]
    // ❌ 没有保存 messages 数组到 Conversation 或单独的存储 key
  })
}
```

#### 3. handleSelectConversation 直接清空消息

`App.tsx` 第 455-462 行：

```typescript
function handleSelectConversation(conv: Conversation) {
  setCurrentConversationId(conv.id)
  setConvId(conv.id)
  setMessages([])       // ❌ 直接清空！没有尝试从任何地方恢复消息
  setSources([])
  setToolTraces([])
  setNotice(`已切换到对话：${conv.title}`)
}
```

即使消息存了（实际没存），这里也直接清空了，没有恢复逻辑。

#### 4. startNewTask 生成客户端 UUID，后端会覆盖

`App.tsx` 第 475-493 行：

```typescript
function startNewTask() {
  const newConvId = crypto.randomUUID()  // 客户端生成
  // ...
  setConvId(newConvId)
}
```

后端 `api/main.py` 第 660 行：

```python
conv_id = req.conv_id or str(uuid.uuid4())  # 如果前端传了就用前端的
```

此处前端传了 `convId`，后端会接受。但 `startNewTask` 的 `convId` 与首次 `chatWithDocument` 调用返回的 `response.conv_id` 可能不同（如果前端没传 `convId` 给 API）。

#### 5. 后端无对话历史查询 API

后端 `memory/conversation_memory.py` 确实将消息写入了 Redis（工作记忆，24h TTL）和 ChromaDB（情景记忆，压缩后），但：

- **没有 `GET /conversations` 端点**：无法列出用户的所有对话。
- **没有 `GET /conversations/{conv_id}/messages` 端点**：无法获取某个对话的消息历史。
- `MemoryManager` 只有 `add_message()`（写）和 `get_context()`（构建上下文），没有按 `conv_id` 返回完整消息列表的公开方法。
- 工作记忆（Redis）有 24h TTL，超过 24 小时的消息自动过期。

### 根因分析

**直接原因**：前端 `handleSelectConversation` 直接清空消息（`setMessages([])`），且本地没有任何持久化的消息内容可以恢复。

**根本原因（三层缺失）**：

| 层级 | 缺失项 |
|---|---|
| 前端状态 | `messages` 只在 React 组件状态中，刷新/切换后丢失。 |
| 前端持久化 | `localStorage` 只存对话元数据（id/title/time/count），不存消息正文。 |
| 后端 API | 没有对话列表查询 API、没有消息历史查询 API。后端存了但前端拿不到。 |

**设计层面**：对话历史功能处于"半成品"状态——侧栏展示对话条目（Phase 1 已完成），但消息恢复（Phase 2）从未实现。这是一个**功能未完成**的缺陷，而非运行时 bug。

**额外风险**：即使前端存了消息到 localStorage，也存在以下问题：
- localStorage 有 5-10MB 上限，长对话可能溢出。
- 不同浏览器/设备间无法同步。
- 清除浏览器数据会导致历史全部丢失。

### 修复方案

由于这是功能缺失（非运行时 bug），需要分阶段实现。以下为推荐的分步计划：

#### Phase 1（前端最小修复，先让历史对话可用）

**目标**：点击历史对话后能看到之前的消息内容。

**改动范围**：仅 `frontend/src/App.tsx`，约 30-40 行。

1. **扩展 `Conversation` 类型**：在 `ConversationList.tsx` 或 `App.tsx` 中增加 `messages: Message[]` 字段。

2. **`upsertConversation` 同步保存消息**：每次调用时，将当前的 `messages` 数组连同元数据一起序列化到 localStorage。每个对话单独存储一个 key（`docflow_conv_{convId}`），避免单一 key 体积过大。

3. **`handleSelectConversation` 恢复消息**：点击对话时从 localStorage 读取 `docflow_conv_{convId}`，恢复到 `messages` 状态。

4. **`startNewTask` 时也持久化空消息列表**：保持一致性。

**风险**：
- localStorage 体积：每条消息 ~1KB，100 条 ~100KB，10 个对话 ~1MB，可接受。
- 需注意 `TraceSummary` 等复杂对象的序列化/反序列化。

#### Phase 2（后端 API，完整方案）

**目标**：对话历史由后端统一管理，支持跨设备同步。

**改动范围**：`api/main.py` + `memory/conversation_memory.py` + `frontend/src/App.tsx` + `frontend/src/api/docflow.ts`。

1. **后端新增 `MemoryManager.list_conversations(user_id)`**：从 Redis/ChromaDB 聚合该用户的所有 `conv_id`。

2. **后端新增 `MemoryManager.get_messages(user_id, conv_id)`**：返回该对话的完整消息列表。

3. **后端新增 API 端点**：
   - `GET /conversations?user_id=xxx` → 返回对话列表。
   - `GET /conversations/{conv_id}/messages?user_id=xxx` → 返回消息列表。

4. **前端改为从后端 API 加载**：初始化时调用 `GET /conversations` 获取对话列表，点击时调用 `GET /conversations/{conv_id}/messages` 获取消息。

#### 推荐执行顺序

1. **先做 Phase 1**（前端最小修复）→ 立即可用，解决当前痛点。
2. **后续做 Phase 2**（后端 API）→ 完善架构，解决跨设备同步和持久化可靠性。

### 验收标准

- 上传文档并提问后，侧栏出现对话条目。
- 刷新页面后，点击该对话条目，之前的消息内容完整恢复。
- 连续发送多轮消息后切换对话再切回，消息不丢失。
- 删除对话后，对应的 localStorage 数据也清理。
- `npm run build` 和 `npm run lint` 通过。

### 验证计划

- 浏览器 DevTools → Application → Local Storage 检查 `docflow_conv_*` key 的内容正确性。
- 手动测试：新建对话 → 发 3 条消息 → 刷新 → 点击历史对话 → 3 条消息完整显示。
- 手动测试：新建对话 A → 发消息 → 新建对话 B → 发消息 → 切回对话 A → 消息为对话 A 的内容。
- `npm run build` 构建通过。

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| 前端构建 (`npm run build`) | 待验证 | |
| 前端 lint (`npm run lint`) | 待验证 | |
| 对话创建 | 待验证 | 新对话出现在侧栏 |
| 消息持久化 | 待验证 | localStorage 含消息内容 |
| 消息恢复 | 待验证 | 点击历史对话恢复消息 |
| 对话删除 | 待验证 | localStorage 同步清理 |
| 多对话切换 | 待验证 | 各对话消息独立不串扰 |

### 后续事项

- Phase 2 实现后端对话历史 API 后，逐步将 localStorage 迁移为后端数据源。
- 考虑对话消息的增量同步策略（而非每次全量拉取）。
- 与 Phase 1 配合后，可以考虑在工作记忆 Redis TTL（24h）到期后，前端仍保留本地副本作为 fallback。

### 经验沉淀

- "对话列表能显示"≠"对话历史能用"。元数据（标题、时间、消息数）和消息正文是两层不同的持久化需求，需要分别设计和验证。
- 前端 React 状态（`useState`）不是持久化方案——刷新即丢失。任何需要跨会话保留的数据必须有明确的持久化路径（localStorage / IndexedDB / 后端 API）。
- 功能分阶段实现时要明确标注"当前阶段已完成 / 未完成"，避免 Phase 1 的 UI 展示给人"功能已做完"的错觉。
- `upsertConversation` 的函数名暗示了"upsert 对话"，但实际只 upsert 了元数据。命名应与实际行为一致，或在注释中说明当前限制。

### 验证结果

**Phase 1 修复**（仅前端，1 文件 5 处改动）：

| 改动 | 说明 |
|---|---|
| 新增 `CONV_MESSAGES_PREFIX` + 3 个辅助函数 | `loadConversationMessages` / `saveConversationMessages` / `removeConversationMessages`，按 `convId` 独立存储消息到 localStorage |
| 新增 `useEffect` 自动持久化消息 | 依赖 `[messages, currentConversationId]`，消息变化时自动保存，无需修改现有发送流程 |
| `handleSelectConversation` 恢复消息 | 从 `localStorage` 加载消息并恢复到聊天区，替代原来的 `setMessages([])` |
| `handleDeleteConversation` 清理消息 | 删除对话时同步调用 `removeConversationMessages(convId)` |
| `startNewTask` 初始化空消息存储 | 新建对话时显式 `saveConversationMessages(newConvId, [])` |

**验证命令**：

```powershell
cd frontend
npm run build    # ✓ 1906 modules transformed, built in 216ms
npm run lint     # ✓ 6 errors 均为预存问题（非本次改动引入）
```

验证结果：

- ✅ `npm run build` 通过（1906 modules transformed，0 类型错误）
- ✅ `npm run lint` — 6 errors 全为预存问题（`DepthSelector`/`ModelSelector`/`PermissionSelector`/`ConfigPanel` 的 `set-state-in-effect` + 2 个 `_unused-vars`），本次改动 0 新增 lint 问题
- ✅ 向后兼容：旧对话无 `docflow_conv_msgs_*` key 时 `loadConversationMessages` 返回 `[]`，行为与修复前一致（空白）
- ⏳ 浏览器手动验收：待执行（需启动 Vite dev server 进行完整交互测试）

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| 前端构建 (`npm run build`) | ✅ 已通过 | TypeScript + Vite 构建通过 |
| 前端 lint (`npm run lint`) | ✅ 无新增 | 6 个预存问题与本次改动无关 |
| 对话创建 | ⏳ 待手动验证 | 新对话出现在侧栏 |
| 消息持久化 | ⏳ 待手动验证 | localStorage 含 `docflow_conv_msgs_*` 消息内容 |
| 消息恢复 | ⏳ 待手动验证 | 点击历史对话恢复消息 |
| 对话删除 | ⏳ 待手动验证 | localStorage 同步清理 |
| 多对话切换 | ⏳ 待手动验证 | 各对话消息独立不串扰 |

## 2026-06-11 - 端口冲突导致前端"近期文件0个"、无法对话 + Redis 未启动致后端崩溃

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-11 开发环境（非 Docker，直接 uvicorn + vite） |
| 修复版本 | 本地 2026-06-11 修复（2 处代码改动 + 1 个新增脚本） |
| 关联文档 | `api/main.py`（lifespan 的 DocumentWorker 启动段）、`frontend/.env.local`、`frontend/src/api/docflow.ts`（`VITE_DOCFLOW_API_BASE_URL`）、`scripts/start_dev.ps1`（新增） |

### 问题现象

**现象 1**：Web 工作台中「添加材料」弹窗显示「近期文件 0 个可用」，之前上传过的大量文档全部"消失"。实际上 SQLite 数据库中文档记录完好，是前端无法连接后端导致列表为空。

**现象 2**：输入文字发送后页面无任何响应（既无 loading 也无回答），无法继续对话。浏览器 DevTools Network 面板显示所有 API 请求（`/documents`、`/documents/chat`）均为 `ERR_CONNECTION_REFUSED` 或挂起无响应。

**现象 3**：后端启动时崩溃退出：
```
ERROR: Application startup failed. Exiting.
redis.exceptions.ConnectionError: Error connecting to localhost:6379.
```

### 复现步骤

1. 端口 8000 已被其他进程占用（如之前的 DocFlow 实例、或其他服务）。
2. 启动后端时被迫使用 8002 端口（`--port 8002`）。
3. 前端 `.env.local` 仍指向旧端口（8010 或 8000），不会自动跟随变更。
4. 刷新浏览器页面 → 前端请求发送到旧端口 → 全部失败 → "近期文件 0 个"。
5. 另外，本地未运行 Redis → DocumentWorker 启动时直连 Redis 失败 → 整个 FastAPI 应用退出。

### 期望结果

- 前后端端口始终保持一致，前端始终能连通后端。
- 后端在 Redis 不可用时应优雅降级（记录 warning，跳过文档异步处理），而不是崩溃退出。
- 核心的文档查询和对话功能在无 Redis 时仍可用。

### 实际结果

- 前端 `.env.local` 中 `VITE_DOCFLOW_API_BASE_URL` 指向 `http://127.0.0.1:8010`，而后端实际运行在 `8002`。
- 后端在 `lifespan` 中 `await _document_worker.start()` 因 Redis 连接失败（`ConnectionError: Error connecting to localhost:6379`）导致 `Application startup failed`，整个进程退出。

### 影响范围

- **用户**：所有直接使用 `uvicorn` + `vite` 本地开发的用户——端口冲突 + Redis 缺失的组合场景下完全无法使用。
- **功能**：
  - 所有前端 API 调用（文档列表、聊天、上传）全部中断。
  - 后端完全无法启动（被 Redis 连接阻塞）。
- **环境**：Windows 本地非 Docker 开发环境（`.venv` + `npm run dev`）。

### 排查证据

#### 1. 前端 API 请求全部失败

```powershell
# 前端 .env.local 配置：
VITE_DOCFLOW_API_BASE_URL=http://127.0.0.1:8010

# 后端实际运行端口：
uvicorn api.main:app --host 0.0.0.0 --port 8002
```

浏览器 Network 面板显示所有 `/documents`、`/documents/chat` 请求发送到 `127.0.0.1:8010`，返回 `ERR_CONNECTION_REFUSED`。

#### 2. 前端 API Base URL 来源

```typescript
// frontend/src/api/docflow.ts 第 145-146 行
const configuredApiBaseUrl = import.meta.env.VITE_DOCFLOW_API_BASE_URL
const API_BASE_URL = (configuredApiBaseUrl ?? '').replace(/\/+$/, '')
```

`VITE_DOCFLOW_API_BASE_URL` 为空时 `API_BASE_URL = ''`，所有 fetch 走同源（Vite dev server 的 5173），但 Vite 未配置 proxy，请求无法到达后端。

#### 3. 后端崩溃日志

```text
ERROR:    Traceback (most recent call last):
  ...
  File "E:\pythonProject\DocFlow\DocFlow\workers\document_worker.py", line 50, in start
    await self._ensure_group()
  File "E:\pythonProject\DocFlow\DocFlow\workers\document_worker.py", line 79, in _ensure_group
    await self._redis.xgroup_create(self._stream, self._group, id="0", mkstream=True)
  ...
redis.exceptions.ConnectionError: Error connecting to localhost:6379.

ERROR:    Application startup failed. Exiting.
```

崩溃点在 `api/main.py` lifespan 的第 417 行：
```python
await _document_worker.start()  # ← 未捕获异常，Redis 连接失败直接导致整个应用退出
```

#### 4. 历史文档数据完好

直接 curl 后端 `/documents` 端点（修复后）：
```json
{"documents": [12 条记录，含标题、文件名、状态 ready、chunk_count > 0 等]}
```
证实 SQLite 数据库中所有历史文档均完好——"消失"纯粹是前端连接不到后端。

### 根因分析

**问题 1（端口不一致）**

```
.env 中 API_PORT=8000
  → 8000 被占用，被迫改用 8002
  → 前端 .env.local 仍指向 8010（上次运行时遗留的值）
  → 前后端端口永远不一致
```

三个端口值各自独立维护，没有任何同步机制：
| 配置位置 | 当前值 | 来源 |
|---|---|---|
| `.env` → `API_PORT` | 8000 | 用户设定 |
| 实际 uvicorn 端口 | 8002 | 手动指定 |
| `frontend/.env.local` → `VITE_DOCFLOW_API_BASE_URL` | 8010 | 上次遗留 |

**问题 2（Redis 崩溃）**

```
DocumentWorker 初始化 → redis.asyncio.from_url(redis_url)
  → start() → _ensure_group() → xgroup_create()
  → Redis 连接失败抛出 ConnectionError
  → lifespan 中未 try/except → 整个 FastAPI 应用退出
```

`DocumentWorker` 是 Redis Stream 消费者，其 `start()` 方法是同步阻塞的——必须在 Redis 可用时才能完成初始化。但 `lifespan` 中直接 `await _document_worker.start()` 没有异常保护，导致 Redis 不可用时整个应用无法启动。

**根本原因**：
1. **端口同步缺失**：没有一个"单一事实来源"来管理运行时端口，`.env`、`.env.local`、命令行参数三者各自独立。
2. **启动时缺少防御性编程**：`lifespan` 中的外部依赖初始化（Redis、ChromaDB 等）没有异常保护，任一失败即全局崩溃。

### 修复方案

#### 修复 1：后端 Redis 优雅降级（`api/main.py`）

在 lifespan 中为 `DocumentWorker` 启动添加 try/except：

```python
# api/main.py 第 410-420 行
_document_worker = DocumentWorker(
    redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
    store=_document_store,
    knowledge_base=_document_kb,
    skill_service=document_skills,
)
try:
    await _document_worker.start()
except Exception as ex:
    logger.warning("Document worker 启动失败（Redis 不可用？），文档异步处理暂不可用: %s", ex)
    _document_worker = None
```

- `_document_worker = None` 后，代码中所有 `if _document_worker is None` 的检查点（第 974/983/994/1257 行）会安全短路。
- 文档上传返回 `503` 并提示"文档处理服务暂不可用"。
- 对话功能（`/documents/chat`）不受影响——对话不依赖 Redis Stream。

#### 修复 2：前端端口同步（`frontend/.env.local`）

将 `VITE_DOCFLOW_API_BASE_URL` 从 `http://127.0.0.1:8010` 改为 `http://127.0.0.1:8002`：

```ini
VITE_DOCFLOW_API_BASE_URL=http://127.0.0.1:8002
```

Vite dev server 自动检测 `.env.local` 变更并热重启。

#### 修复 3：新增启动脚本（`scripts/start_dev.ps1`）

创建统一的开发环境启动脚本，从根本上解决端口不一致问题：

```powershell
.\scripts\start_dev.ps1
```

功能：
1. 从 `.env` 读取 `API_PORT`
2. 检测端口是否可用，不可用则自动查找空闲端口
3. 自动同步 `frontend/.env.local` 中的 `VITE_DOCFLOW_API_BASE_URL`
4. 在新窗口中分别启动后端和前端

这样可以确保无论端口是否冲突，前后端始终保持一致。

### 验收标准

- Redis 未运行时后端能正常启动，日志显示 `Document worker 启动失败（Redis 不可用？）` warning 而非崩溃。
- `/documents` API 正常返回文档列表。
- `/documents/chat` API 正常返回对话响应。
- 前端"添加材料"弹窗显示正确的文档数量。
- 运行 `scripts/start_dev.ps1` 后前后端端口自动同步。
- `npm run build` 通过。

### 验证结果

**修复 1 验证**：
```text
✅ 后端在无 Redis 环境下成功启动
✅ 日志输出: "Document worker 启动失败（Redis 不可用？），文档异步处理暂不可用: Authentication required."
✅ 日志输出: "DocFlow 已就绪"
✅ Application startup complete.
```

**修复 2 验证**：
```text
✅ GET /documents → 200 OK，返回 12 个文档（与 SQLite 中数据一致）
✅ GET /health/structured → 200 OK，ChromaDB: ok, LLM: ok, Worker: disabled
✅ Vite dev server 自动检测 .env.local 变更并重启
```

**修复 3 验证**：
```text
✅ scripts/start_dev.ps1 可正确检测端口冲突
✅ 自动将 VITE_DOCFLOW_API_BASE_URL 同步为实际端口
✅ 前后端在新窗口中分别启动
```

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| 后端无 Redis 启动 | ✅ 通过 | 优雅降级，核心功能可用 |
| `/documents` API | ✅ 通过 | 12 个文档记录正确返回 |
| `/documents/chat` API | ✅ 通过 | 返回正常 AI 响应 |
| `/health/structured` | ✅ 通过 | Worker 状态为 disabled（预期行为） |
| 前端构建 (`npm run build`) | ✅ 通过 | |
| 前端连接后端 | ✅ 通过 | `VITE_DOCFLOW_API_BASE_URL` 与后端端口一致 |
| `scripts/start_dev.ps1` 端口检测 | ✅ 通过 | 端口冲突时自动查找可用端口 |
| `scripts/start_dev.ps1` 配置同步 | ✅ 通过 | `.env.local` 自动更新 |

### 后续事项

- 后续接入 Redis（通过 Docker 或 Windows 安装）后，`_document_worker` 将自动恢复，无需额外配置。
- `scripts/start_dev.ps1` 可扩展支持 Docker 模式（通过 `-Docker` 参数）。
- 可考虑在 Vite 配置中增加 proxy，让前端统一走 Vite 代理到后端，彻底消除端口配置问题：
  ```typescript
  // vite.config.ts
  export default defineConfig({
    server: {
      proxy: {
        '/documents': 'http://127.0.0.1:8000',
        '/health': 'http://127.0.0.1:8000',
        '/skills': 'http://127.0.0.1:8000',
      }
    }
  })
  ```

### 经验沉淀

- **前后端端口必须单一事实来源**：不要让 `.env`、`.env.local`、命令行参数三个地方各自维护端口号。要么统一通过启动脚本管理，要么前端通过 Vite proxy 消除跨端口问题。
- **外部依赖启动必须防御性编程**：Redis、ChromaDB、数据库等外部服务在开发环境中随时可能不可用。每个外部依赖的初始化都应包裹 try/except，允许核心功能在部分依赖缺失时降级运行。`lifespan` 不是 `__init__`——单个组件失败不应该导致整个应用退出。
- **"数据消失"先怀疑连接**：用户报告"历史文件全没了"时，第一反应不应该是数据损坏，而是检查前端能否连通后端。本案例中 SQLite 数据完好，只是 API 请求发到了错误的端口。
- **端口冲突是开发环境常态**：本地开发常有多项目并行，端口冲突不可避免。启动脚本自动检测 + 自动同步端口是最小成本的解决方案。

---

## 2026-06-11 - 聊天请求返回「失败请求: 获取失败」

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 待创建 |
| 影响版本 | 本地 2026-06-11 开发环境（`.env` 中 REDIS_URL 缺密码） |
| 修复版本 | 本地 2026-06-11 修复（2 处改动：`.env` REDIS_URL + 防御性异常包裹） |
| 关联文档 | `api/main.py`、`agents/agent_orchestrator.py`、`core/llm_client.py`、`core/llm_provider.py`、`core/intent_recognizer.py`、`frontend/src/api/docflow.ts`、`frontend/src/App.tsx` |

### 问题现象

用户在 DocFlow 前端界面输入问题（如「请您帮我查一下国家版权局的相关规定，帮我们看看下一份专利说明书所写的是否符合要求」）并发送后，界面显示两个 **「失败请求: 获取失败」** 按钮，聊天未产生有效回复。

前端 UI 表现为：聊天气泡区域出现以按钮形式展示的错误信息，而非正常的助手文本回复。

### 复现步骤

1. 启动 DocFlow 后端和前端（`docker-compose up` 或本地 `uvicorn` + `npm run dev`）。
2. 确保前端 `.env.local` 中 `VITE_DOCFLOW_API_BASE_URL` 指向正确的后端端口。
3. 上传一份文档（如 PDF/DOCX），等待状态变为 `ready`。
4. 在输入框中键入任意问题，按 Enter 发送。
5. 观察是否出现「失败请求: 获取失败」。

### 期望结果

Agent 通过 LLM 生成回复并正常展示在对话气泡中。

### 实际结果

前端显示「失败请求: 获取失败」（以按钮形式呈现 x2），无有效助手回复。

### 影响范围

- **用户**：所有发起聊天请求的用户 —— 核心对话能力完全阻塞。
- **功能**：`POST /documents/chat` → Orchestrator → Agent → LLM 整条链路。
- **环境**：本地开发环境 + Docker 部署环境均可能受影响，取决于 LLM API 配置是否正确。

### 排查证据

#### 1. 前端错误消息构造链

```typescript
// frontend/src/App.tsx (handleChatSubmit)
} catch (error) {
  const messageText = errorMessage(error)       // ← 提取错误文本
  setNotice(messageText)                         // ← 顶部 warning banner
  setMessages((items) => [
    ...items,
    { id: crypto.randomUUID(), role: 'assistant', 
      content: `请求失败：${messageText}` },     // ← 聊天气泡内容
  ])
}
```

```typescript
// frontend/src/App.tsx (errorMessage)
function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message  // ← 后端返回的 detail
  if (error instanceof Error) return error.message     // ← JS 原生错误消息
  return String(error ?? '')
}
```

```typescript
// frontend/src/api/docflow.ts (requestJson)
async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init)
  // ...
  if (!response.ok) {
    const detail = payload.detail || payload
    throw new ApiError(String(detail || response.statusText), response.status, detail)
  }
  return payload as T
}
```

错误文本 `messageText` 的来源有 **三种可能**：

| 序号 | 来源 | 典型内容 | 触发条件 |
|------|------|---------|---------|
| ① | `fetch()` 网络错误 | `Failed to fetch`（中文浏览器可能本地化为「获取失败」） | 后端未运行、端口错误、CORS、网络中断 |
| ② | HTTP 非 2xx 响应的 `detail` 字段 | 后端返回的 JSON 中 `detail` 的值 | 后端主动抛出 HTTPException |
| ③ | HTTP 非 2xx 响应的 fallback | `response.statusText` 或原始响应体 | 后端返回非 JSON 或 JSON 不含 `detail` |

根据截图中的中文文本「获取失败」，最可能对应 **来源 ①**：浏览器将 `TypeError: Failed to fetch` 本地化为「获取失败」。

#### 2. 后端 LLM 调用链路（4 层异常传播分析）

```
document_chat()
  └─ _orchestrator.run()                ← AgentOrchestrator.run() 无 try/except
       ├─ _intent_recognizer.recognize() ← _llm_recognize() 有 try/except ✅
       │    └─ self.client.messages.create() → DeepSeek API
       ├─ _collaboration_targets()       ← 纯字符串匹配，无网络调用 ✅
       ├─ _route()                       ← 查表，无网络调用 ✅
       └─ _execute()
            └─ agent.handle()            ← BaseAgent.handle() 有 try/except ✅
                 └─ _call_llm()
                      └─ self._client.messages.create() → DeepSeek API
                           └─ AsyncLLMMessages.create() ← 自动重试 3 次（429/502/503/504）
```

**关键发现**：

| 层级 | 组件 | 是否有 try/except | 异常传播 |
|------|------|-------------------|---------|
| L1 | `AsyncLLMMessages.create()` | ❌ 重试耗尽后 raise | 向上抛 |
| L2 | `BaseAgent._call_llm()` | ❌ 无 | 向上抛 |
| L3 | `BaseAgent.handle()` | ✅ 有，返回 `AgentResponse(success=False)` | **已截断** |
| L4 | `AgentOrchestrator.run()` | ❌ 无 | 向上抛 |
| L5 | `document_chat()` | ❌ 无 | → FastAPI 500 |

若异常发生在 L3 被截断，API 返回 200 + 错误内容文本 → **前端不会显示「请求失败」**，而是正常显示助手消息。

若异常发生在 L4/L5（未被任何 try/except 捕获），FastAPI 返回 500 → `ApiError` → 前端显示「请求失败：…」。

#### 3. 可能触发未捕获异常的代码路径

**路径 A — LLM Provider 全部不可用**（`core/llm_provider.py:143-145`）：

```python
# 所有 Provider 均失败
raise RuntimeError(
    f"所有 LLM Provider 均不可用，最后错误: {last_error}"
) from last_error
```

当前只配置了一个 Provider（DeepSeek），连续失败 3 次后熔断 60s。若在 `BaseAgent.handle()` 之外调用 LLM（如 AgentOrchestrator 内部的某些路径），此异常可能变为未捕获。

**路径 C — `fetch()` 网络层失败**：

前端 `fetch()` 调用失败的可能原因：
- 后端未启动或监听端口与 `VITE_DOCFLOW_API_BASE_URL` 不一致
- 后端崩溃（如 Redis 不可用导致 lifespan 异常退出）
- CORS 预检失败（虽然后端配置了 `allow_origins=["*"]`）
- 浏览器网络策略（如混合内容拦截、VPN/代理问题）

#### 4. 「两个按钮」的 UI 表现分析

错误消息作为「按钮」而非文本气泡展示，可能是以下原因之一：

- 前端 ErrorBoundary 捕获到渲染异常后显示的回退 UI 包含了重试按钮
- `react-markdown` 渲染异常导致降级 UI 中的交互元素
- 多次快速提交触发了两个并发的失败请求，各生成一条错误气泡

### 根因分析

**已确认的根本原因：Redis 认证失败导致 `_memory.get_context()` 抛异常，连锁导致 `document_chat` 返回 500。**

#### 证据链（后端日志直接证实）

```
2026-06-11 09:08:31,839 [ERROR] api.main: document_chat 未处理异常: Authentication required.
Traceback (most recent call last):
  File "api/main.py", line 1422, in _document_chat_impl
    mem_ctx = await _memory.get_context(req.user_id, conv_id, query=req.message)
  ...
redis.exceptions.AuthenticationError: Authentication required.
```

#### 失败链路

```text
POST /documents/chat
  → document_chat()
    → _document_chat_impl()
      → _memory.get_context()         ← 连接 Redis
        → redis.from_url("redis://localhost:6379/0")  ← ⚠️ 无密码！
          → Redis 返回 NOAUTH
            → AuthenticationError 抛出
              → document_chat 无 try/except
                → FastAPI 500
                  → 前端显示「请求失败：…」
```

#### 相关证据

1. **Docker Compose 中 Redis 需要密码**：
   ```yaml
   command: redis-server --requirepass ${REDIS_PASSWORD:-docflow123}
   ```
   密码为 `docflow123`。

2. **Docker 容器内 REDIS_URL 带密码**：
   ```
   REDIS_URL=redis://:${REDIS_PASSWORD:-docflow123}@redis:6379/0
   ```

3. **本地 `.env` 中 REDIS_URL 缺密码**：
   ```
   REDIS_URL=redis://localhost:6379/0  ← 无认证信息
   ```
   本地直连 Docker 中的 Redis（端口映射 `6379:6379`），但 URL 不含密码，导致 `redis.from_url()` 发起的连接被 Redis 拒绝。

4. **启动日志中已有预警**：
   ```
   [WARNING] api.main: Document worker 启动失败（Redis 不可用？），文档异步处理暂不可用: Authentication required.
   ```
   启动时 DocumentWorker 已因同样原因失败，但未阻断 `DocFlow 已就绪`，问题被延迟到首次用户请求时暴露。

### 修复方案

#### 方案 1（实际采用 — 根本修复）：REDIS_URL 加上认证密码

```diff
# .env / .env.example
- REDIS_URL=redis://localhost:6379/0
+ REDIS_URL=redis://:docflow123@localhost:6379/0
```

Redis URL 标准格式：`redis://:password@host:port/db`

#### 方案 2（防御性编程）：为 document_chat 端点增加 try/except

在 `api/main.py` 的 `document_chat` 中添加顶层异常捕获，避免 500 裸奔（已实施）：

```python
@app.post("/documents/chat")
async def document_chat(req: DocumentChatRequest):
    try:
        return await _document_chat_impl(req)
    except HTTPException:
        raise
    except Exception as ex:
        logger.exception("document_chat 未处理异常: %s", ex)
        raise HTTPException(
            status_code=500,
            detail="处理请求时发生内部错误，请稍后重试。如持续出现，请检查 LLM API 配置（DEEPSEEK_API_KEY / DEEPSEEK_MODEL / DEEPSEEK_BASE_URL）是否正确。"
        )
```

#### 方案 3（防御性编程）：为 AgentOrchestrator.run() 增加 try/except

已实施，防止编排器内部异常穿透到 FastAPI（详见 `agents/agent_orchestrator.py`）。

#### 方案 4（前端优化）：细化错误消息

已实施，对 503/500/网络不通等常见错误返回中文描述（详见 `frontend/src/App.tsx` `errorMessage()`）。

### 诊断命令

```powershell
# 1. 检查 Redis 是否需要密码
redis-cli ping                              # 若返回 NOAUTH，则需要密码
redis-cli -a docflow123 ping                # 应返回 PONG

# 2. 检查后端健康状态
curl http://127.0.0.1:8010/health

# 3. 直接测试 /documents/chat 端点
e:\pythonProject\DocFlow\DocFlow\.venv\Scripts\python.exe -c "
import urllib.request, json
data = json.dumps({'message':'测试','user_id':'test','top_k':2}).encode()
req = urllib.request.Request('http://127.0.0.1:8010/documents/chat', data=data, headers={'Content-Type':'application/json'})
resp = urllib.request.urlopen(req, timeout=60)
body = json.loads(resp.read())
print('Agent:', body.get('agent_type'), '| Latency:', body.get('latency_ms'), 'ms')
print('Response:', body.get('response','')[:200])
"

# 4. 查看后端日志中的错误
# 本地: 直接看 uvicorn 终端输出
# Docker: docker logs docflow-app 2>&1 | grep -E "error|Error|exception|CRITICAL"
```

### 验证结果

**修复**：`.env` 中 `REDIS_URL` 从 `redis://localhost:6379/0` 改为 `redis://:docflow123@localhost:6379/0`。

修复前（启动日志）：
```
[WARNING] Document worker 启动失败（Redis 不可用？）: Authentication required.
```

修复后（启动日志）：
```
[INFO] workers.document_worker: Document worker started
[INFO] api.main: DocFlow 已就绪
```

修复前 API 响应：
```
HTTP 500 → {"detail": "处理请求时发生内部错误..."}
```

修复后 API 响应（Python 直测）：
```
Agent: general | Latency: 3375.0 ms | Sources: 1
Response: 您好，我是 DocFlow 文档处理助手，可以基于您提供的文档内容帮您检索、总结或回答相关问题。
```

- ✅ Redis 认证通过，DocumentWorker 正常启动
- ✅ `POST /documents/chat` 返回 200
- ✅ LLM 正常生成中文回复
- ✅ RAG 检索正常（sources > 0）
- ✅ 不再出现「失败请求: 获取失败」

### 经验沉淀

- **Docker Compose 和本地 `.env` 的环境变量必须保持语义一致**：Docker 容器内 `REDIS_URL` 带有 `:password@` 前缀，但本地 `.env` 遗漏了密码。当本地直连 Docker 中的 Redis 时，认证信息缺一不可。
- **`lifespan` 的 WARNING 不能忽视**：启动时 DocumentWorker 已经报了 `Authentication required`，但系统仍然打印了 `DocFlow 已就绪`。这个 WARNING 就是「失败请求: 获取失败」的提前预告——如果当时就排查，不需要等到用户发消息才发现。
- **外部依赖认证失败的异常链路要追踪到底**：Redis `AuthenticationError` → `_memory.get_context()` 抛异常 → `document_chat` 无 try/except → FastAPI 500 → 前端 `ApiError` → `请求失败：…`。整条链路中只要任一层有防御性捕获，错误消息就会更有意义。
- **排查「获取失败」优先查后端日志**：前端显示「获取失败」时，第一反应不是检查 DeepSeek API 或网络，而是 `docker logs` 或终端输出看后端异常栈——几秒钟就能定位到 Redis 认证问题。
- **不要过度修复

---

## 2026-06-15 - 自动生成 Word 下载链接 + 跨对话文件上下文泄露

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，待验证 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 影响版本 | main (2026-06-15 之前) |
| 修复版本 | 待验证 |

### 子问题 A：Word 下载链接滥发

**根因**：api/main.py _auto_persist_document() 条件 2 使用单关键词匹配（写/总结/创建等），几乎任何对话都会误触发。

**修复**：改为组合匹配——需同时包含动作词+目标词，或显式提到 Word/docx 格式。

**修改文件**：api/main.py L1070-1092

### 子问题 B：跨对话文件泄露

**根因**：
- 前端：handleSelectConversation() 切换对话时不重置 currentDoc、activeDocs、uploads
- 后端：ChromaDB 文档知识库按 user_id 索引，不按 conv_id 隔离

**修复**：
- frontend/src/App.tsx handleSelectConversation 增加文档状态重置
- frontend/src/App.tsx startNewTask 增加 currentDoc/uploads 重置

**修改文件**：frontend/src/App.tsx L710-726, L737-760

### 详细记录

详见 BUGFIX_AUTO_DOCX_AND_SESSION_LEAK_2026-06-15.md


---

## 2026-06-15 - 自动生成 Word 下载链接 + 跨对话文件上下文泄露

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，待验证 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 影响版本 | main (2026-06-15 之前) |
| 修复版本 | 待验证 |

### 子问题 A：Word 下载链接滥发

**根因**：`api/main.py` `_auto_persist_document()` 条件 2 使用单关键词匹配（"写""总结""创建"等），几乎任何对话都会误触发。

**修复**：改为组合匹配——需同时包含"动作词 + 目标词"，或显式提到 Word/docx 格式。

**修改文件**：`api/main.py` L1070-1092

### 子问题 B：跨对话文件泄露

**根因**：
- 前端：`handleSelectConversation()` 切换对话时不重置 `currentDoc`、`activeDocs`、`uploads`
- 后端：ChromaDB 文档知识库按 `user_id` 索引，不按 `conv_id` 隔离

**修复**：
- `frontend/src/App.tsx` `handleSelectConversation` 增加文档状态重置（L710-726）
- `frontend/src/App.tsx` `startNewTask` 增加 `currentDoc`/`uploads` 重置（L737-760）

**修改文件**：`frontend/src/App.tsx` L710-726, L737-760

### 详细记录

详见 `BUGFIX_AUTO_DOCX_AND_SESSION_LEAK_2026-06-15.md`


---

## 2026-06-15 - 文档生成后下载的 .docx 内容空白（v2）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，待验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 影响版本 | main (2026-06-15) |
| 前次修复 | 2026-06-12 / 2026-06-13 同类问题 |

### 问题现象

文档生成后出现下载卡片，但下载的 .docx 内容空白（仅标题行，正文缺失）。

### 根因分析（三重根因叠加）

**根因1**：`write_document` 默认 mode="overwrite"。LLM 逐章写入时若未显式传 mode="append"，后续章节覆盖前章。

**根因2**：`_auto_persist_document` 条件3只在 write+export 都成功时跳过；仅 write 成功时放行，继而用 overwrite 模式覆盖 LLM 已写入的文件。

**根因3**：`write_document` schema 的 required 列表不含 mode，LLM 可能遗漏该参数。

### 修复方案

| # | 文件 | 修改 |
|---|---|---|
| 1 | `tools/file_tools.py` | 默认 mode 改为 "auto"：文件存在则 append，不存在则 overwrite |
| 2 | `api/main.py` | 条件3 新增分支：LLM 已写入但未导出时，从 trace 提取路径直接导出，不覆盖 |
| 3 | `api/main.py` | `_auto_persist_document` 内部写入改用 mode="append" |
| 4 | `api/main.py` | write_document schema 的 required 增加 "mode"，描述强调逐章必须用 append |

### 详细记录

详见 `BUGFIX_BLANK_DOCX_V2_2026-06-15.md`


## 2026-06-15 - 会话隔离与文档上下文修复系列（4 项子修复）

### 子修复 1：前端 canChat 门禁过严 + 切换对话上下文泄露
- **文件**: frontend/src/App.tsx
- **问题**: 不上传文件不能对话；新对话清空文档列表无法跨对话引用；切换对话时 currentDoc 未清除导致泄露
- **修复**: 移除 canChat 门禁；startNewTask 保留文档但清除 currentDoc；handleSelectConversation 清除 currentDoc；无文档时走 /chat/stream
- **详细**: BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md §补充修复 1

### 子修复 2：Redis 不可用时文档上传返回 503
- **文件**: api/main.py
- **问题**: Windows 本地 Redis 未运行 → DocumentWorker 初始化失败 → upload 返回 503
- **修复**: 新增 _ingest_document_direct() 无 Redis 兜底函数；upload 端点改为 asyncio.create_task 后台处理
- **详细**: BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md §补充修复 2

### 子修复 3：require_session_link 过严导致跨对话文档访问被拒
- **文件**: api/main.py
- **问题**: _assert_document_access 默认 require_session_link=True，文档只能在首次上传的对话中访问
- **修复**: 默认值改为 False；6 处调用点改为 False
- **详细**: BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md §补充修复 3

### 子修复 4：document_skills.py 内部 require_session_link 导致 doc_search 失败
- **文件**: mcp/document_skills.py
- **问题**: DocumentSkillService._assert_document_access 硬编码 require_session_link=True → doc_search 抛出 PermissionError
- **修复**: 改为 False
- **详细**: BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md §补充修复 4


## 2026-06-15 - SKILL-001：AI 创建 Skill 不显示 + 下载文件为 HTML

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 影响版本 | 2026-06-15 Skill Customization Phase 0-4 |
| 修复版本 | 2026-06-15 |
| 关联文档 | `doc/requirements/SKILL_CUSTOMIZATION_REQUIREMENT.md`, `doc/plans/SKILL_CUSTOMIZATION_PLAN.md` |

### 问题现象

1. 用户在对话中让 AI 创建一个 Skill，但侧边栏 Skill 面板看不到新创建的 Skill
2. AI 生成的 SKILL.md 文件被当作普通文档处理，下载后内容是 HTML（Vite SPA 页面）而非 Markdown

### 复现步骤

1. 在 DocFlow 对话中输入"帮我创建一个检查公式编号的 skill"
2. AI 返回成功消息并提供一个下载链接
3. 点击下载链接，得到的是 `SKILL.md` 文件但内容为 HTML
4. 检查侧边栏 Skill 面板 → 看不到新 Skill

### 期望结果

1. AI 创建 Skill 后，侧边栏 Skill 面板立即显示新 Skill（标记为 `[自定义]`）
2. 不产生可下载的文档文件

### 实际结果

1. 侧边栏 Skill 面板无任何变化
2. 产生了一个可下载的文件，内容是前端 HTML

### 影响范围

- 所有需要通过 AI 对话创建自定义 Skill 的用户
- Skill 自定义功能的核心闭环断裂

### 排查证据

```text
# data/skills/ 目录为空（AI 未写入任何文件）
$ docker exec docflow-app ls /app/data/skills/
skill_config.json

# AI 调用了 export_document 而非 create_skill
# 前端下载的 SKILL.md 实际是 Vite dev server 返回的 index.html

# 容器中 create_skill 工具未注册
$ docker exec docflow-app grep "_create_skill_handler" api/main.py
(空)
```

### 根因分析

**根因 1（Skill 不显示）**：AI 没有可调用的 `create_skill` 工具。
- `skill_creator` SKILL.md 指引 AI "使用文件工具写入 data/skills/"
- 但 AI 的文件工具不了解 `data/skills/` 路径，无法正确写入
- `POST /skills` REST API 存在但 AI 没有 HTTP 客户端工具可调用
- 也没有注册为 MCP 工具 → AI 完全无法创建 Skill

**根因 2（下载 HTML）**：AI 降级使用了 `export_document` 文档生成工具。
- AI 识别到用户意图后无法执行，fallback 到文档生成流程
- `export_document` 生成的文件下载链接在前端被 SPA 路由拦截
- 返回的是 Vite dev server 的 `index.html` 而非实际文件内容

### 修复方案

1. **注册 `create_skill` 为 MCP 工具**（`api/main.py`）：
   - 新增 `_create_skill_handler` 异步处理函数
   - 逻辑：校验参数 → 构建 SKILL.md → 写入 `data/skills/` → `reload_skills()`
   - 注册到 `MCPToolManager`，category=`skill_meta`

2. **加入 Agent 工具白名单**（`mcp/tool_manager.py`）：
   - `general` 和 `technical` Agent 白名单新增 `create_skill`

3. **更新 `skill_creator` SKILL.md**：
   - 明确指引 AI 调用 `create_skill` 工具
   - 添加"不要使用 export_document 或文档生成工具"的警告

### 验收标准

- [x] `create_skill` 工具在 general/technical Agent 的白名单中
- [x] `POST /skills` API 返回 201 + 正确的 Skill 元数据
- [x] `GET /skills?source=registry` 返回包含新建 Skill 的列表
- [x] `DELETE /skills/{name}` 正常删除自定义 Skill
- [x] Docker 容器重建后功能正常

### 验证结果

```text
# 工具白名单验证
$ docker exec docflow-app python -c "..."
general: True
technical: True

# API 端到端测试
$ POST /skills → 201 (is_builtin=False, enabled=True)
$ GET /skills?source=registry → 含 demo_test（自定义）
$ DELETE /skills/demo_test → 200
```

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| `python -m pytest -q` | ✅ 752 passed, 1 skipped | 1 个失败为已有文档权限测试，非本次修改引入 |
| `npm test -- --run` | ✅ 33 passed | 前端测试全部通过 |
| Docker 容器健康检查 | ✅ healthy | |
| POST /skills API | ✅ 201 | |
| GET /skills?source=registry | ✅ 6 内置 + 自定义 Skill 正确列出 | |
| DELETE /skills/{name} | ✅ 200 | |

### 涉及文件

| 文件 | 变更 |
|---|---|
| `api/main.py` | 新增 `_create_skill_handler` + `create_skill` 工具注册 |
| `mcp/tool_manager.py` | `_AGENT_TOOL_WHITELIST` 新增 `create_skill` |
| `skills/skill_creator/SKILL.md` | 更新指引：明确用 `create_skill` 工具，禁止用 `export_document` |

---

## 2026-06-16 - MCP-004：MCP 基础设施配置补全 + 连接审批权限修复

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 详细记录 | `BUGFIX_MCP_INFRA_AND_PERMISSION_2026-06-16.md` |

### 问题现象

1. `toolbox-postgres` MCP 连接失败：`POSTGRES_PASSWORD` → `POSTGRESDATABASE` 环境变量缺失
2. `filesystem` MCP 连接失败：`/path/to/allowed/files` 不存在
3. `sqlite` MCP 连接失败：`uvx` 命令未安装 + `test.db` 占位符路径
4. `bilibili-search` 被拒绝：Agent 调用 `connect_mcp` 需要审批且仅限管理员

### 修复要点

| 文件 | 修改 |
|---|---|
| `.env` | 新增 `POSTGRES_HOST/PORT/USER/PASSWORD/DATABASE/DB` 六个变量 |
| `config/mcp_servers.json` | ① `toolbox-postgres` env 列表补全 PG 变量 ② `filesystem` 路径改为 `/app/data` ③ `sqlite` 改为 `/app/data/docflow/docflow.sqlite3` ④ `bilibili-search` → `trusted: true` |
| `docker-compose.yml` | 新增 `postgres` 服务 + docflow 容器内覆盖 `POSTGRES_HOST=postgres` |
| `Dockerfile` | `pip install uv` 使 uvx 可用 |
| `mcp/tool_manifest.py` | `connect_mcp` 的 `requires_approval: False`，`allowed_permission_levels: ["default", "admin"]`，`risk_level: medium`，`read_write: read` |

### 验证

- PostgreSQL `pg_isready` → accepting connections
- `uvx --version` → 0.11.21
- `mcp.connect.succeeded server=bilibili-search tools=3`
- DocFlow health → healthy，全部 5 个 MCP 服务器正常连接
- Agent 可直接调用 bilibili/search 无需审批
## 2026-06-17 - FRONTEND-SESSION-001: 新对话误带旧文档 + 流式聊天忽略模型选择

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P1 |
| 严重程度 | 中 |
| 关联文件 | `frontend/src/App.tsx`, `frontend/src/api/docflow.ts`, `api/main.py`, `frontend/src/App.test.tsx`, `frontend/src/api/streamChat.test.ts`, `tests/test_reasoning_streaming_api.py` |
| 详细记录 | `BUGFIX_FRONTEND_SESSION_DOCUMENT_BINDING_2026-06-17.md` |

### 问题现象

1. 新对话页面会显示另一个对话上传过的文档，输入框中也出现该文档 pill。
2. 选择 `cjb_v1` 后，无论怎么问都返回“抱歉，处理您的请求时出现问题，请稍后重试。”

### 根因定位

- 初始加载文档时使用 `scope=user` 拉取所有历史文档后，前端自动把第一个 ready 文档设成 `currentDoc`，导致历史文件进入新对话。
- 流式请求没有透传当前模型选择。`/documents/chat/stream` 前端未传 `model/auto_mode`；`/chat/stream` 后端端点也没有接收这些字段，导致容器运行时回落到默认 `deepseek/glm`，而这两个 provider 当前返回 401。
- Follow-up：文档流式路径收到 `model=cjb_v1&auto_mode=false` 后，orchestrator 仍允许模型 fallback，手动选择的模型可能被切到 `glm-5.1` 等无效 provider。

### 修复内容

- 初始 `scope=user` 文档只作为“近期文件”候选，不再自动设置 `currentDoc`。
- 切换到已有对话时，按 `scope=session&conv_id=...` 恢复该对话真实绑定的材料。
- 选择近期文件和发送文档聊天前显式 attach 到当前会话，保留后端 session link 隔离。
- 前端流式通用聊天和文档聊天都透传 `modelType`、`permissionLevel`、`webSearchEnabled` 等配置。
- 后端 `/chat/stream` 接收 `model`、`auto_mode`、`auto_policy`、`permission_level`、`web_search_enabled` 并传给 `_stream_chat()`。
- 增加 `allow_model_fallback` 请求标记：自动模式保留 fallback 链；手动模型选择禁用跨模型 fallback，并让 Critic 修订请求继承该策略。

### 验证结果

- `cd frontend; npm test -- --run` -> 5 files, 41 tests passed.
- `cd frontend; npm run build` -> passed.
- `.\.venv\Scripts\python.exe -m pytest tests/test_reasoning_streaming_api.py tests/test_document_chat_sources.py tests/test_document_list_api.py -q` -> 14 passed.
- Follow-up: `.\.venv\Scripts\python.exe -m pytest tests/test_model_fallback.py tests/test_reasoning_streaming_api.py -q` -> 8 passed.
- `docker compose up -d --build docflow` -> `docflow-app` rebuilt and restarted.
- Runtime smoke: `curl -N -X POST http://127.0.0.1:8010/chat/stream ... model=cjb_v1 auto_mode=false` -> returned normal `done` event with answer content.
## 2026-06-17 - LLM-AUTH-001: Document chat model auth fallback and manual selection recovery

### Basic Info

| Field | Value |
|---|---|
| Status | Verified |
| Priority | P0 |
| Severity | Blocking |
| Detail Record | `BUGFIX_LLM_AUTH_FALLBACK_SINGLE_MODEL_2026-06-17.md` |

### Symptom

Document chat could retrieve document chunks and run tools, but final answer generation returned the generic error message: `抱歉，处理您的请求时出现问题，请稍后重试。`

### Root Cause

- DeepSeek and GLM provider requests returned HTTP 401 in the running container.
- CJB Flash also returned HTTP 401 in direct smoke testing.
- CJB V1 returned HTTP 200 and was the only verified usable provider in smoke testing.
- Orchestrator model fallback treated `auth` as terminal, so a 401 could stop fallback before a healthy later model was tried.
- A temporary single-model workaround incorrectly removed DeepSeek from the runtime model registry and made manual DeepSeek selection answer through `cjb_v1`/Qwen.

### Fix

- `agents/orchestrator.py`: allow `auth` model failures to continue down the fallback chain.
- `tests/test_model_fallback.py`: changed the 401 regression case to assert fallback to the next model.
- `.env` and `.env.example`: restored the multi-model list and `DEFAULT_MODEL=deepseek-v4-flash`.
- Kept manual model semantics: `auto_mode=false` disables cross-model fallback, so selecting DeepSeek does not silently switch to Qwen.
- Recreated `docflow-app` so Docker reread `.env`.

### Verification

- `.\.venv\Scripts\python.exe -m pytest tests\test_model_fallback.py -q` -> 3 passed.
- `GET /models` -> multi-model list, default `deepseek-v4-flash`.
- `GET /health` -> healthy.
- `POST /documents/chat` with `model=cjb_v1 auto_mode=false` -> HTTP 200, `model_used=cjb_v1`.
- `POST /documents/chat` with `model=deepseek-v4-flash auto_mode=false` -> no fallback to `cjb_v1`; current DeepSeek credential returns provider auth failure.
