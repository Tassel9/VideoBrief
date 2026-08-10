## 2026-06-15 - 自动生成 Word 下载链接 + 跨对话文件上下文泄露

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，待验证 |
| 优先级 | P0 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联 Issue | — |
| 关联 PR | 待定 |
| 影响版本 | main (2026-06-15 之前) |
| 修复版本 | main (2026-06-15) |
| 关联文档 | BUGFIX_LOG.md |

---

### 子问题 A：无论问什么都会提供 Word 下载链接

#### 问题现象

用户问任何问题（如"帮我写一段 Python 代码"、"总结一下今天的内容"），只要 LLM 回复较长且包含 Markdown 标题，聊天回复下方就会自动出现一个绿色的 Word 文档下载卡片。

#### 复现步骤

1. 打开 DocFlow 前端
2. 上传任意文档
3. 输入「请帮我写一段 Python 排序代码」
4. 等待 LLM 完成回复
5. 观察：消息下方出现 Word 下载按钮（预期：不应出现）

#### 期望结果

只有当用户**明确要求**生成/导出 Word 文档时（如"生成一份 Word 报告"、"导出为 docx"），才出现下载卡片。

#### 实际结果

几乎所有较长的回复都会触发 Word 文档自动导出。

#### 影响范围

- 所有对话路径：`/chat`、`/documents/chat`、SSE 流式端点
- 用户体验严重受损：下载卡片泛滥，造成困惑

#### 排查证据

**证据1：触发条件过于宽泛**

```python
# api/main.py L1073-1077 — _auto_persist_document() 条件 2
doc_gen_keywords = (
    "生成", "写", "创建", "输出", "导出", "文档", "报告", "综述",
    "总结", "纪要", "规范", "方案", "计划", "指南", "手册",
    "generate", "create", "write", "document", "report", "summary",
)
```

| 用户消息示例 | 命中关键词 | 是否真的想要 Word？ |
|---|---|---|
| "帮我写一段 Python 代码" | "写" | ❌ |
| "总结一下今天的内容" | "总结" | ❌ |
| "创建数据库表" | "创建" | ❌ |
| "输出结果" | "输出" | ❌ |
| "文档打不开怎么办" | "文档" | ❌ |
| "生成一份项目报告" | "生成"+"报告" | ✅ |

**证据2：三个调用点全部受影响**

- `/chat` 端点 L1441：`or await _auto_persist_document(result.response, trace_list, req.message)`
- `/documents/chat` 端点 L2918：`or await _auto_persist_document(response_text, trace_list, req.message)`
- SSE 流式端点 L1665：`generated_file = await _auto_persist_document(result.response, trace_list, message)`

#### 根因分析

`_auto_persist_document()` 的条件 2 使用了**单关键词匹配**。触发条件是"用户消息包含任一关键词"+"回复 >500 字符"+"回复含 Markdown 标题"。这三个条件在正常使用中很容易同时满足，导致误触发率极高。

**根因**：关键词列表缺少语义区分 —— 无法区分"提到文档这个词"和"要求生成文档"。

#### 修复方案

1. 将关键词匹配改为**组合匹配**：要求用户消息同时包含「动作词 + 目标词」
2. 动作词：生成、写、创建、输出、导出、generate、create、write、export
3. 目标词：文档、报告、综述、Word、docx、document、report
4. 或者用户消息中包含显式的格式关键词：word、docx、.docx、Word 文档

---

### 子问题 B：跨对话文件上下文泄露

#### 问题现象

用户在对话 A 中上传了文件，切换到对话 B（未上传任何文件）后提问，系统仍然能读取对话 A 中上传的文件内容。

#### 复现步骤

1. 打开 DocFlow 前端
2. 新建对话 A，上传文件 `report.pdf`，等待处理完成
3. 点击「新对话」创建对话 B（不上传任何文件）
4. 在对话 B 中输入问题
5. 观察：LLM 回复引用了 `report.pdf` 的内容（预期：回复"请先上传文档"）

#### 期望结果

- 对话 B 不应能访问对话 A 中上传的文件
- 或者至少前端状态不残留上一个对话的 `currentDoc`

#### 实际结果

对话 B 仍然可以检索对话 A 上传的文档内容。

#### 影响范围

- 所有多对话使用场景
- 隐私/数据隔离问题：不同对话的文件上下文互相污染
- 前端状态管理：`uploads`、`currentDoc`、`activeDocs` 跨对话残留

#### 排查证据

**证据1：前端切换对话不重置文档状态**

```typescript
// frontend/src/App.tsx L710-720 — handleSelectConversation
function handleSelectConversation(conv: Conversation) {
    setCurrentConversationId(conv.id)
    setConvId(conv.id)
    const savedMessages = loadConversationMessages(conv.id)
    setMessages(savedMessages)      // ✅ 恢复了消息
    setSources([])
    setToolTraces([])
    // ❌ 未重置：currentDoc、activeDocs、uploads、documents
}
```

**证据2：`canChat` 判断只看全局文档状态**

```typescript
// frontend/src/App.tsx L241-242
const hasReadyDocument = activeDocs.some(d => d.status === 'ready')
    || Boolean(currentDoc?.doc_id && currentDoc.status === 'ready')
const canChat = hasReadyDocument || hasIndexedMedia
```

**证据3：后端文档知识库不按 conv_id 隔离**

```python
# api/main.py L3305 — _run_react_tools 中的 doc_search
# doc_id 来自前端传入的 currentDoc，而 currentDoc 是跨对话残留的
if doc_id and _tool_manager is not None:
    tool_result = await _tool_manager.call("doc_search", params, context={...})
```

**证据4：user_id 硬编码**

```typescript
// frontend/src/api/docflow.ts L420
user_id: args.userId ?? 'web-user',  // 所有对话共享同一用户
```

#### 根因分析

**前端层面**：
- `uploads`、`currentDoc`、`activeDocs`、`documents` 是 React 组件的全局状态变量
- `handleSelectConversation()` 切换对话时，只恢复 `messages`，不清除文档相关状态
- `startNewTask()` 虽然清除了 `activeDocs`，但未清除 `uploads` 和 `currentDoc`

**后端层面**：
- ChromaDB 文档知识库按 `user_id` 索引，不按 `conv_id` 隔离
- 所有对话的 `user_id` 都是 `'web-user'`，文档完全共享
- `_document_store` 没有 `conv_id` 字段，无法按对话过滤

#### 修复方案

**前端修复**（优先，影响最大）：
1. `handleSelectConversation`：切换对话时重置 `currentDoc`、`activeDocs`、`uploads`
2. `startNewTask`：显式重置 `uploads` 和 `currentDoc`

**后端修复**（长期）：
1. 为 `_document_store` 中的文档增加 `conv_id` 关联字段
2. 上传文档时记录 `conv_id`
3. `doc_search` 检索时按 `conv_id` 过滤（或至少按当前对话的文档范围过滤）

---

### 修复记录

| 文件 | 修改内容 | 状态 |
|---|---|---|
| `api/main.py` L1073-1077 | 收紧 `_auto_persist_document` 关键词匹配 | ✅ 已修复 |
| `frontend/src/App.tsx` L710-720 | `handleSelectConversation` 重置文档状态 | ✅ 已修复 |
| `frontend/src/App.tsx` L737-756 | `startNewTask` 重置 uploads/currentDoc | ✅ 已修复 |
| `BUGFIX_LOG.md` | 追加本次修复记录 | ✅ 已更新 |
