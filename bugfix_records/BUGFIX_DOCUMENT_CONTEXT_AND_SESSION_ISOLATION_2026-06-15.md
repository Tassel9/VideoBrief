## 2026-06-15 - 文档流式问答看不到附件 + 跨对话材料上下文串话

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联 Issue | 待创建 |
| 关联 PR | 本地修复并同步远程 |
| 影响版本 | main (2026-06-15) |
| 修复版本 | main (2026-06-15 已验证) |
| 关联计划 | `doc/bugfix/DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md` |

---

### 问题现象

1. 前端输入框已经显示上传附件，例如 `雷电专利初稿1.docx`，并显示 `DOCX · 6 chunks`，但 agent 回复称“当前上下文未提供任何具体文档内容”或“文档 ID 未被解析为任何可见文本”。
2. 两个不同对话之间会出现材料串话：当前对话没有上传或没有选择某个文档时，agent 仍可能看到另一个对话里上传过的文档记录或历史材料。
3. 在与附件无关的问题中，agent 会提到当前文档信息，例如检索 B 站问题时输出“你的文档 ID: 8f02dad1”并说明该文档与问题无关。

### 本地排查证据

#### 证据 1：截图中的文档并非未解析

本地 SQLite `data/docflow/docflow.sqlite3` 中确认：

| 字段 | 值 |
|---|---|
| doc_id | `8f02dad1-6943-41ec-8bca-3d6dc17c5db8` |
| title | `雷电专利初稿1` |
| original_filename | `雷电专利初稿1.docx` |
| status | `ready` |
| chunk_count | `6` |

该文档在 `document_chunks` 中已有 6 条 chunk，chunk 0 开头为“背景技术 / 窄偶极性放电事件（NBE）...”。因此问题不是文档解析失败，而是当前请求链路没有稳定地把 chunk 正文交给 agent。

#### 证据 2：`/documents/chat/stream` 没有真正走文档问答实现

`api/main.py` 中 `documents_chat_stream()` 仅将 `doc_id` 拼进文本：

```python
doc_message = f"[文档 ID: {doc_id}]\n{message}"
return StreamingResponse(
    _stream_chat(doc_message, user_id, conv_id, use_router=False),
    ...
)
```

这条链路没有构造 `DocumentChatRequest`，也没有进入 `_document_chat_impl()`，因此不会触发 `_run_react_tools(..., doc_id=req.doc_id)` 的确定性 `doc_search` 预检索。

#### 证据 3：前端附件展示状态和实际发送状态不一致

`frontend/src/App.tsx` 中发送文档问答时只取 `currentDoc`：

```typescript
const targetDocId = currentDoc?.status === 'ready' ? currentDoc.doc_id : undefined
```

但输入框里展示的是 `activeDocs` 和 `uploads`。这会导致以下不一致：

- UI 上看到某个附件，并不保证实际发送的是该附件。
- `activeDocs` 支持多个文档，但 API 只传单个 `doc_id`。
- 从 `activeDocs` 移除文档时，`currentDoc` 可能仍保留旧值。

#### 证据 4：后端文档没有 owner 与会话可见性关系

`storage/document_store.py` 的 `documents` 表没有稳定的 `user_id`、`tenant_id` owner 字段，也没有“当前会话可见文档”的显式关系。上传文档时 `_document_store.create_document(...)` 也没有把文档加入当前对话的可见材料集合。

结果是：

- `/documents` 返回全局文档列表。
- 前端可以从全局 ready 文档中自动挑选或重新添加旧文档。
- 后端无法判断某个 `doc_id` 是否属于当前对话。

#### 证据 5：记忆检索存在跨会话注入风险

`memory/conversation_memory.py` 中 `get_context()` 会调用 `_search_episodic(user_id, query)`，而 `_search_episodic()` 只按 `user_id` 过滤，不按 `conv_id` 过滤。当前前端默认 `user_id` 基本固定为 `web-user`，因此跨会话历史可能被作为“相关历史”注入。

### 根因分析

这是四个问题叠加：

1. **流式文档聊天绕过文档问答主链路**：`/documents/chat/stream` 调用通用 `_stream_chat()`，没有把 `doc_id` 作为结构化字段传入 agent 请求。
2. **前端文档状态存在双事实来源**：`currentDoc`、`activeDocs`、`uploads` 各自维护，展示和发送没有统一。
3. **后端文档缺少 owner 与 session link**：文档本体、检索入口和缓存没有稳定 owner 与“当前会话已显式加入哪些材料”的关系，无法在服务端兜底隔离。
4. **记忆注入范围过宽**：跨会话语义记忆默认按用户注入，可能把另一个对话的材料名称或结论带入当前对话。

### 影响范围

- 文档问答准确性：agent 可能看不到当前附件正文。
- 数据隔离：不同对话之间可能互相暴露上传记录或历史分析结论。
- 用户信任：UI 显示的附件和后端实际处理对象不一致。
- 后续扩展：多文档问答和多用户部署会被当前全局文档库设计阻塞。

### 修复方向摘要

完整执行计划见 `doc/bugfix/DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md`。

高优先级修复：

1. `/documents/chat/stream` 改为走文档问答主链路，确保 `doc_id` 进入 `Request.doc_id` 并执行 `doc_search(doc_id=...)`。
2. 前端以 `activeDocs` 作为附件单一事实来源，发送前校验当前选中文档。
3. 禁止新对话或页面初始化时隐式选择全局 ready 文档。
4. 文档上传、列表、检索和详情接口增加 `user_id` / `tenant_id` owner 校验，并通过显式 session link 判断当前会话可见材料。
5. 默认不注入跨会话文档相关记忆，除非用户明确询问历史。

### 修复结果

1. `/documents/chat/stream` 已改为结构化文档上下文链路：`doc_id`、`conv_id`、`tenant_id`、`top_k`、`answer_mode`、`model`、`permission_level` 和 `web_search_enabled` 均进入后端请求上下文，不再依赖 `[文档 ID: ...]` 文本前缀。
2. `documents` 与 `media_assets` 本体只保存 owner/tenant；`conv_id` 旧列仅做迁移兼容，新上传不再写入单一会话归属。当前会话材料通过 `document_session_links` 和 `media_session_links` 建立多对多可见关系，同一文档可手动加入多个会话。
3. 文档 chunk 与媒体抽取索引不再依赖 `conv_id` 作为本体归属；`doc_search` 从当前请求的 session link 集合获得允许检索的 `doc_id/media_id`，再按集合过滤。
4. `/documents/upload`、`/documents`、`/documents/{doc_id}`、`/documents/search`、`/documents/chat`、`/documents/chat/stream`、`/multimodal/extract` 和媒体详情接口已按 principal、tenant、session link scope 做访问校验。
5. `doc_search` 读取缓存前后都带入 scope，上下文隔离字段进入缓存键，attach 新文档后会清理 `doc_search` 缓存，避免跨用户或跨对话命中同名查询结果。
6. 前端当前材料以 `activeDocs` 为准，新对话、切换对话、删除对话和移除附件都会清空当前材料；近期文件只能手动 attach 后进入当前对话。
7. 记忆注入默认收敛到当前 `conv_id` / `doc_id`，只有明确历史意图时才检索历史摘要，且无 `doc_id` 的普通对话不会自动注入文档绑定记忆。

### 验证结果

```powershell
python -m pytest tests/test_document_list_api.py tests/test_document_chat_sources.py tests/test_document_knowledge_base.py tests/test_media_store.py tests/test_multimodal_api.py tests/test_reasoning_streaming_api.py tests/test_tool_manager.py -q
# 30 passed

.venv\Scripts\python.exe -m pytest -q
# 753 passed, 1 skipped

cd frontend
npm run build
# passed
```

### 验收标准

- [x] 上传 `雷电专利初稿1.docx` 后，流式问答必须能检索到该文档 chunk，而不是只看到文档 ID 字符串。
- [x] 新建空对话且未选择材料时，发送按钮不可用或后端明确要求上传/选择材料。
- [x] 对话 A 上传的文档不会自动出现在对话 B 的上下文中。
- [x] 从 UI 移除附件后，后续请求不得继续携带被移除的 `doc_id`。
- [x] `/documents/chat` 与 `/documents/chat/stream` 在同一 `doc_id` 下返回一致的 sources / trace_summary。
- [x] 直接伪造其他对话的 `doc_id` 调用文档聊天接口时，后端拒绝或返回不可访问。

### 后续事项

- 旧数据兼容迁移会把历史 `conv_id` 回填为 session link；之后 `documents.conv_id` / `media_assets.conv_id` 旧列不再作为本体归属依据。
- 需要决定是否保留“近期文件”能力；若保留，必须区分“当前对话材料”和“可手动添加的历史文件”。
- 多文档问答需要单独设计 `doc_ids` 数组和检索合并策略，不能只靠当前的单 `doc_id` 字段隐式扩展。
---

## 2026-06-15 补充修复 —— 前端 canChat 门禁过严 & 切换对话上下文泄露

### 问题现象（用户反馈）

1. **不上传文件就不允许对话**：新建对话后直接输入问题，发送按钮灰色不可用，提示"请先在输入框里上传一个文档、图片、音频或视频"。
2. **不同对话无法共享文件**：在对话 A 上传了文档，切换到对话 B 后文档列表被清空，无法在对话 B 中引用同一份材料。
3. **新对话意外泄露旧文档信息**：在对话 A 中上传了文档，切换到对话 B 后没有询问该文档，AI 却直接说出了该文档的内容。

### 根因

三个问题都在 `frontend/src/App.tsx`：

| 问题 | 根因 | 代码位置 |
|------|------|----------|
| 不上传文件就不能对话 | `canChat = hasReadyDocument \|\| hasIndexedMedia` 门禁阻止无文档发送 | `handleChatSubmit` L518-521 |
| 不同对话不能共享文件 | `startNewTask()` 执行 `setActiveDocs([])` 清空文档列表 | `startNewTask` L755 |
| 新对话泄露旧文档信息 | `handleSelectConversation` 未清除 `currentDoc`，前端仍把旧文档 ID 传给后端 | `handleSelectConversation` L717-726 |

### 修复内容

#### 1. `handleChatSubmit` — 移除 canChat 门禁 + 无文档时用通用流式聊天

```typescript
// 之前：有 canChat 门禁
if (!canChat) {
  setNotice('请先在输入框里上传一个文档、图片、音频或视频。')
  return
}
// 流式仅对"有 docId"启用，无文档时走非流式 chatWithDocument

// 之后：无门禁，无文档时走 /chat/stream（不注入任何文档上下文）
if (targetDocId) {
  await streamChatWithDocument({ ... })  // 文档对话 → RAG 限定该文档
} else {
  await streamChat({ ... })              // 通用对话 → 无文档上下文
}
```

#### 2. `startNewTask` — 保留文档列表但清除当前文档绑定

```typescript
// 之前：清空所有文档状态
setActiveDocs([])

// 之后：仅清除当前文档绑定，保留已上传文档供后续选择
setCurrentDoc(null)
```

#### 3. `handleSelectConversation` — 切换对话时清除文档绑定

```typescript
// 新增一行
setCurrentDoc(null)  // 防止跨对话意外引用其他会话的文档
```

#### 4. 附加修复

- 发送按钮 `disabled` 移除 `!canChat` 条件
- `EmptyWorkspace` 移除 `canChat` prop，状态文案改为"直接输入问题即可开始对话，也可上传材料后提问"
- `uploadDocument(file)` → `uploadDocument(file, { convId })` 补传 convId
- `uploadMedia(file, boundDocId)` → `uploadMedia(file, { docId, convId })` 适配新版 API
- 导入 `streamChat` 和 `ChatStreamEvent` 类型

### 设计原则

- **文档全局可引用**：已上传文档保留在 `activeDocs` / `uploads` 列表中，任意对话均可手动选择引用
- **对话默认无文档绑定**：新建/切换对话时清除 `currentDoc`，确保不会意外携带其他对话的文档上下文
- **无文档允许对话**：用户可以自由进行通用对话（走 `/chat/stream`），上传文档后自动切换为文档对话（走 `/documents/chat/stream`）

### 涉及文件

| 文件 | 改动 |
|------|------|
| `frontend/src/App.tsx` | 导入 `streamChat`/`ChatStreamEvent`、重构 `handleChatSubmit` 流式路径、修复 `startNewTask`/`handleSelectConversation`/发送按钮/`EmptyWorkspace`/`uploadDocument`/`uploadMedia` |

### 验证

```powershell
cd frontend
npx tsc --noEmit
# 无错误输出（编译通过）
```
---

## 2026-06-15 补充修复 2 - Redis 不可用时文档上传返回 503

### 问题现象
文件上传时前端显示'服务未就绪，请等待后端启动完成'。健康检查显示 Redis 和 worker 均 unhealthy。

根因：Windows 本地开发环境未运行 Redis，DocumentWorker.start() 连接失败，导致 _document_worker = None，上传端点直接返回 503。

### 修复内容
在 api/main.py 中新增无 Redis 兜底方案：
1. 新增 _ingest_document_direct(doc_id, task_id) 函数：直接调用 extract_document_text -> _document_kb.index_document -> _document_store.add_chunks，绕开 Redis Stream
2. 修改 /documents/upload 端点：Redis 不可用时用 asyncio.create_task(_ingest_document_direct(...)) 后台处理

### 涉及文件
- api/main.py：新增 _ingest_document_direct() 函数；修改上传端点逻辑

---

## 2026-06-15 补充修复 3 - require_session_link 过严导致跨对话文档访问被拒

### 问题现象
在不同对话中上传的文档无法跨对话访问。错误：'文档不属于当前会话或无权访问'。

用户期望：同一用户可以跨对话引用已上传的文档。

### 根因
_assert_document_access 函数的 require_session_link 参数默认值为 True，
要求文档必须通过 document_session_links 表与当前 conv_id 显式关联。
文档只在首次上传时关联到当时对话，切换到其他对话后访问被拒绝。

### 修复内容
api/main.py：
1. _assert_document_access 默认值 require_session_link: bool = True -> False
2. 4 处显式 require_session_link=True 调用改为 False
3. 2 处 require_session_link=bool(conv_id)（文档访问相关）改为 False
4. _assert_media_access 中的 bool(conv_id) 保持不变（媒体访问逻辑独立）

修复后：同一 user_id + tenant_id 的文档可跨任意对话访问；
require_session_link 仅保留为可选参数，用于需要严格会话隔离的场景。

### 涉及文件
- api/main.py：_assert_document_access 默认值 + 6 处调用点

---

## 2026-06-15 补充修复 4 - document_skills.py 内部 require_session_link 导致 doc_search 检索失败

### 问题现象
上传文档后 agent 回复称未检索到文档内容（返回 fallback 消息'未能完成文档检索'）。

Docker 日志显示：工具异常: doc_search — document is not accessible in this session

### 根因
document_skills.py 的 DocumentSkillService._assert_document_access 方法内部硬编码
require_session_link=True，且该值不受 main.py 修改影响。
doc_search 通过 _tool_manager.call() 内部调用 search_handler → _assert_document_access，
其中 require_session_link=True 导致文档因未在 document_session_links 中关联当前 conv_id 而被拒绝。

### 修复内容
mcp/document_skills.py L345：require_session_link=True -> False

### 涉及文件
- mcp/document_skills.py：_assert_document_access 方法中的 require_session_link
