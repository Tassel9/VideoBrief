# 文档上下文与会话隔离修复计划

## 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已完成，已验证 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 创建日期 | 2026-06-15 |
| 审查日期 | 2026-06-15 |
| 完成日期 | 2026-06-15 |
| 对应记录 | `bugfix_records/BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md` |

说明：本文件原为修复计划；截至 2026-06-15，计划中的 P0 修复项已落地并通过后端、前端和构建验证。

## 执行结果

| 阶段 | 状态 | 结果 |
|---|---|---|
| 阶段 1：流式文档聊天主链路 | 已完成 | `/documents/chat/stream` 使用结构化 doc context，`doc_id` 进入 `doc_search`、tool context、memory metadata 和 orchestrator request。 |
| 阶段 2：前端附件状态 | 已完成 | 当前材料收敛到 `activeDocs`；切换/删除对话和移除附件都会清空当前材料；近期文件必须手动 attach。 |
| 阶段 3：文档与媒体可见性校验 | 已完成 | `documents`、`media_assets` 本体保留 owner/tenant；当前会话材料通过 `document_session_links` / `media_session_links` 多对多 link 隔离。 |
| 阶段 4：记忆注入范围 | 已完成 | 默认按当前 conversation/document scope 注入；明确历史意图才查询历史记忆；无 `doc_id` 时不自动注入文档绑定记忆。 |
| 阶段 5：验证与文档回写 | 已完成 | 后端全量、前端 Vitest 和前端 build 均通过；bugfix 记录、变更日志、测试说明、架构分析和入口文档已同步。 |

### 已验证命令

```powershell
python -m pytest tests/test_document_list_api.py tests/test_document_chat_sources.py tests/test_document_knowledge_base.py tests/test_media_store.py tests/test_multimodal_api.py tests/test_reasoning_streaming_api.py tests/test_tool_manager.py -q
# 30 passed

.venv\Scripts\python.exe -m pytest -q
# 753 passed, 1 skipped

cd frontend
npm run build
# passed
```

## 目标

修复两类核心问题：

1. 当前对话上传或手动选择的文档必须稳定进入 agent 可见上下文，尤其是流式文档聊天。
2. 不同对话之间的上传材料、文档检索结果、媒体材料和历史记忆不得默认串话。

## 当前代码事实

| 问题面 | 当前事实 | 风险 |
|---|---|---|
| `/documents/chat/stream` | 端点只接收 `message/user_id/conv_id/doc_id`，把 `doc_id` 拼进文本后调用通用 `_stream_chat()` | agent 看到文档 ID，但不会走文档专用预检索链路 |
| 非流式文档聊天 | `_document_chat_impl()` 会在 `doc_id` 存在时预加载 `doc_search`，并构造 `OrcReq.doc_id` | 非流式和流式语义不一致 |
| 前端上传 | `uploadDocument(file)` 不发送 `user_id/tenant_id/conv_id`，`processDocumentFile()` 也不会先创建或绑定会话 | 后端无法知道文档属于哪个对话 |
| 前端附件状态 | `currentDoc`、`activeDocs`、`uploads` 并存；页面初始化会用 `preferredDocument(items)` 自动选中文档 | UI 展示和实际发送的 `doc_id` 可能不一致，新对话可能隐式带入旧文档 |
| 文档可见性 | `documents` 表缺少稳定 owner 字段，也没有当前会话可见文档的显式关系；`/documents` 返回全局列表 | 后端无法按用户、租户、会话隔离 |
| 文档检索 | `doc_search` 只按 `doc_id` 过滤 chunk；工具层缓存键主要来自 params | 如果 scope 校验只放在 handler 内，缓存命中可能绕过后续访问检查 |
| 媒体材料 | `media_assets` 有 `doc_id/user_id`，没有 `tenant_id/conv_id`；未绑定文档的媒体会作为全局材料上传 | 媒体抽取文本可能跨会话进入检索 |
| 记忆注入 | working memory 按 `user_id + conv_id`；episodic search 只按 `user_id`；agent memory 搜索支持 `conv_id/doc_id`，但归档链路不完整携带 doc scope | 历史摘要或文档结论可能进入无关对话 |

## 范围边界

- 本轮先保证单个当前文档的隔离和可见性；`DocumentChatRequest` 当前只有 `doc_id`，不扩展为多文档 `doc_ids`。
- `activeDocs` 在本轮作为 UI 当前材料集合使用，但发送给后端时必须收敛成一个明确的 primary `doc_id`；多文档 RAG 另开计划。
- “近期文件”只作为手动添加入口，不能自动进入当前对话上下文。
- 未绑定文档的媒体材料必须显式 link 到当前 `conv_id`；不得作为默认全局 RAG 材料进入其他对话。

## 阶段 1：修复流式文档聊天主链路

### 修改点

| 文件 | 修改 |
|---|---|
| `api/main.py` | 将 `/documents/chat/stream` 改为文档专用流式实现 |
| `api/main.py` | 复用 `_document_chat_impl()` 的 doc_id 预检索逻辑，或新增 `_stream_document_chat()` 并传入完整 `DocumentChatRequest` 字段 |
| `api/main.py` | 流式路径必须构造 `OrcReq.doc_id`，不能只在用户文本中写 `[文档 ID: ...]` |
| `frontend/src/api/docflow.ts` | `streamChatWithDocument()` 补齐 `answer_mode`、`model`、`auto_mode`、`auto_policy`、`permission_level`、`web_search_enabled`、`top_k` |
| `frontend/src/App.tsx` | 流式与非流式发送使用同一份 primary doc 选择逻辑 |

### 关键要求

- `doc_id` 必须进入工具调用上下文和 `OrcReq.doc_id`。
- trace 中必须出现 `doc_search`，且 params 包含当前 `doc_id`。
- `/documents/chat` 和 `/documents/chat/stream` 对同一请求的 sources / trace_summary / memory 写入语义一致。
- 流式端点不能通过伪造文本前缀来替代结构化 doc context。

### 测试

- 新增或更新 `tests/test_reasoning_streaming_api.py`：验证文档流式端点会触发 `doc_search(doc_id=...)`。
- 新增回归：流式端点不能只在用户文本中出现 `[文档 ID: ...]`。
- 覆盖流式请求中的 `answer_mode/model/permission_level/web_search_enabled/top_k` 透传。

## 阶段 2：统一前端附件状态

### 修改点

| 文件 | 修改 |
|---|---|
| `frontend/src/App.tsx` | 将当前材料的单一事实来源收敛到 `activeDocs` |
| `frontend/src/App.tsx` | 发送前从 `activeDocs.filter(status === 'ready')` 得到候选，再选出一个明确 primary doc |
| `frontend/src/App.tsx` | 移除 active doc 时同步清理 `currentDoc` 或删除 `currentDoc` 状态 |
| `frontend/src/App.tsx` | 页面初始化不再自动 `preferredDocument(items)` 作为当前上下文 |
| `frontend/src/App.tsx` | 新对话、切换对话、删除对话时清空当前材料状态 |
| `frontend/src/App.tsx` | 文档 ingest 完成后同步更新 `activeDocs` 中的 status、chunk_count 和 title |

### 关键要求

- UI 显示哪些材料，后端就只能收到这些材料。
- 空对话没有材料时，不能因为全局文档列表存在 ready 文档而允许发送文档问答。
- “近期文件”只能手动添加到 `activeDocs` 后才进入当前上下文。
- 如果 UI 同时存在多个 ready 文档，本轮必须阻止发送或要求用户选择 primary doc，不能静默任选一篇。

### 测试

- 前端单测或 Playwright：切换对话后附件 pill 清空，发送按钮不可用。
- 移除附件后再次发送，请求体不包含被移除的 `doc_id`。
- 多个 ready 附件存在时，发送前必须有明确 primary doc。

## 阶段 3：增加后端文档与媒体可见性校验

### 修改点

| 文件 | 修改 |
|---|---|
| `storage/document_store.py` | `documents` 表增加 `user_id`、`tenant_id` owner 字段；旧 `conv_id` 列仅迁移兼容，不作为本体归属 |
| `storage/document_store.py` | 新增 `document_session_links`，`create_document()` 上传时自动写入当前会话 link，同一文档可 link 到多个会话 |
| `storage/document_store.py` | `get_document()`、`list_documents()`、`list_chunks()` 支持按 owner 与 session link 校验或过滤 |
| `storage/media_store.py` | `media_assets` 增加 `tenant_id` owner 字段，新增 `media_session_links` 保存媒体对会话的可见关系 |
| `api/main.py` | `/documents/upload` 接收并校验 `conv_id`，绑定 principal/tenant，并把文档 link 到当前 conversation |
| `api/main.py` | `/multimodal/extract` 接收并校验 `conv_id`；无 `doc_id` 时也必须通过 `media_session_links` 绑定当前会话 |
| `api/main.py` | `/documents` 默认只返回当前用户当前会话文档，历史文档只能显式 scope 查询并手动添加 |
| `api/main.py` | `/documents/{doc_id}`、`/documents/search`、`/documents/chat`、`/documents/chat/stream` 校验 doc 可访问 |
| `mcp/document_knowledge_base.py` | 文档 chunk 和媒体抽取 metadata 不再用 `conv_id` 表示唯一会话归属 |
| `mcp/document_skills.py` | `doc_search` 按 context 中的当前会话 `doc_id/media_id` link 集合过滤 |
| `mcp/tool_manager.py` | scoped document tool 在缓存读取前完成访问校验，或把 `user_id/tenant_id/conv_id/doc_id` 纳入缓存键 |
| `frontend/src/api/docflow.ts` | `uploadDocument()`、`uploadMedia()` 参数增加 `convId/userId/tenantId` |
| `frontend/src/App.tsx` | 上传文档或媒体前必须存在当前 `convId`；若没有则先创建本地会话 ID 再上传 |

### 兼容迁移

历史数据迁移按以下策略处理：

- `user_id = "legacy"` 或当前本地默认用户；
- `tenant_id = "default"`；
- 旧 `conv_id` 若存在，回填为 `document_session_links` / `media_session_links`；
- 新写入的 `documents.conv_id` / `media_assets.conv_id` 保持为空，仅保留旧库兼容；
- UI 中作为“历史文件”展示，必须手动添加后才进入当前对话；
- 历史文件手动添加到当前对话时，写入显式 session link，不能直接放开全局读取。

### 测试

- `DocumentStore` 和 `MediaStore` schema migration 测试。
- `/documents` 只能返回当前 scope 文档。
- 伪造其他对话 `doc_id` 调用 `/documents/chat` 和 `/documents/chat/stream` 返回 403 或明确不可访问。
- `doc_search` 即使被模型直接调用，也不能越过 scope 过滤。
- `doc_search` 缓存不能让用户 B 命中用户 A 的同名或同 doc_id 查询结果。
- 未绑定文档的媒体抽取文本只在 link 过它的 `conv_id` 可检索。

## 阶段 4：收紧记忆注入范围

### 修改点

| 文件 | 修改 |
|---|---|
| `memory/conversation_memory.py` | 默认 `get_context()` 只注入当前 conv 工作记忆和当前 conv 摘要 |
| `memory/conversation_memory.py` | episodic history 检索增加 `conv_id/doc_id` 过滤参数；仅在明确历史意图时放宽 |
| `memory/conversation_memory.py` | `_store_episodic()` metadata 保留来源 conv，并尽可能保留相关 `doc_id` |
| `memory/agent_memory.py` | 自动注入时优先按 `user_id + conv_id + doc_id` 过滤；无 `doc_id` 时不得返回文档绑定记忆 |
| `api/main.py` | 调用 `get_context()` 和 `_record_agent_memories()` 时传递当前 doc scope |
| `agents/react_planner.py` | memory 类工具只在明确历史意图或当前请求需要时计划 |

### 测试

- 对话 A 提到文档 X，对话 B 问无关问题，不注入文档 X。
- 用户在对话 B 明确问“上次那个文档”，才允许受控检索历史。
- 无 `doc_id` 的普通聊天不能自动注入带 `doc_id` 的 agent memory。
- 有 `doc_id` 的文档聊天只能注入同一 `doc_id` 或当前 conv 的非文档记忆。

## 阶段 5：验证与回写记录

### 必跑测试

```powershell
python -m pytest tests/test_document_chat_sources.py tests/test_reasoning_streaming_api.py tests/test_document_list_api.py tests/test_document_knowledge_base.py tests/test_media_store.py tests/test_multimodal_api.py -q
python -m pytest tests/test_agent_memory.py tests/test_react_planner.py tests/test_tool_manager.py -q
python -m pytest -q
cd frontend
npm test -- --run
npm run build
```

### 手动验收

1. 新建对话 A，上传 `雷电专利初稿1.docx`，等待 ready。
2. 在对话 A 用流式模式询问“请总结当前材料”，trace 必须显示 `doc_search` 命中该 doc_id。
3. 新建对话 B，不上传材料，输入同样问题，系统不得引用对话 A 文档。
4. 在对话 B 从“近期文件”手动添加该文档后，再次询问，系统才可读取该文档。
5. 移除附件后再次询问，系统不得继续携带旧 doc_id。
6. 在对话 A 上传一个未绑定文档的媒体文件，对话 B 不得检索到该媒体抽取文本。
7. 用用户 B 或另一个 conv 伪造对话 A 的 `doc_id` 直接请求 API，必须失败。
8. 先让对话 A 命中一次 `doc_search` 缓存，再让对话 B 用相同 query/doc_id 伪造调用，仍必须失败。

### 文档回写

修复完成后已更新：

- [x] `bugfix_records/BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md`
- [x] `bugfix_records/BUGFIX_LOG.md`
- [x] `doc/bugfix/DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md`
- [x] `doc/bugfix/README.md`
- [x] `doc/PROJECT_CHANGELOG.md`
- [x] `doc/trackers/PROJECT_CHANGELOG.md`
- [x] `doc/analysis/PROJECT_ANALYSIS.md`
- [x] `doc/analysis/TESTING_OVERVIEW.md`
- [x] `doc/IMPLEMENTATION_TRACKER.md`
- [x] `doc/README.md`
