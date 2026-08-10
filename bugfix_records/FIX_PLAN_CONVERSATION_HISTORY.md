# 对话历史恢复 — 修复计划

> 关联 Bug 记录：`BUGFIX_LOG.md` § 2026-06-11 - 点击侧栏历史对话后看不到之前的聊天记录

## 问题摘要

侧栏"对话历史"能列出标题/时间/消息数，但点击后聊天区空白——因为**消息内容从未持久化**。前端 `localStorage` 只存元数据（id/title/time/count），`handleSelectConversation` 直接清空 `messages` 且没有恢复逻辑。

## 修复策略：分两阶段

| 阶段 | 目标 | 范围 | 工作量 |
|---|---|---|---|
| **Phase 1** | 前端最小修复，让历史对话立即可用 | 仅 `App.tsx` | ~30-40 行 |
| **Phase 2** | 后端 API，跨设备同步 + 持久化保障 | `api/main.py` + `memory/conversation_memory.py` + `frontend/` | ~150 行 |

---

## Phase 1：前端最小修复（立即可做）

### 改动文件

`frontend/src/App.tsx`

### 改动点

#### 1. 新增按对话 ID 存储/加载消息的辅助函数

```typescript
const CONV_MESSAGES_PREFIX = 'docflow_conv_msgs_'

function loadConversationMessages(convId: string): Message[] {
  try {
    const raw = localStorage.getItem(CONV_MESSAGES_PREFIX + convId)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

function saveConversationMessages(convId: string, messages: Message[]) {
  try {
    localStorage.setItem(CONV_MESSAGES_PREFIX + convId, JSON.stringify(messages))
  } catch {
    // 静默忽略存储失败（如超出配额）
  }
}

function removeConversationMessages(convId: string) {
  try {
    localStorage.removeItem(CONV_MESSAGES_PREFIX + convId)
  } catch {
    // 静默忽略
  }
}
```

#### 2. 修改 `upsertConversation` — 同步保存消息

在 `upsertConversation` 末尾增加调用 `saveConversationMessages(convId, currentMessages)`。

注意：需要在调用 `upsertConversation` 的地方（`handleChatSubmit` 约第 398 行）保证 `messages` 状态已更新，或改为接收 `messages` 参数。

#### 3. 修改 `handleSelectConversation` — 恢复消息

```typescript
function handleSelectConversation(conv: Conversation) {
  setCurrentConversationId(conv.id)
  setConvId(conv.id)
  const savedMessages = loadConversationMessages(conv.id)
  setMessages(savedMessages)     // ✅ 恢复消息
  setSources([])
  setToolTraces([])
  setNotice(savedMessages.length > 0
    ? `已切换到对话：${conv.title}`
    : `已切换到对话：${conv.title}（无历史消息）`)
}
```

#### 4. 修改 `handleDeleteConversation` — 同步清理

在 `setConversations` 过滤的同时调用 `removeConversationMessages(convId)`。

#### 5. 修改 `handleChatSubmit` — 更新消息时同步持久化

在 `setMessages` 更新后（新增助手消息），调用 `saveConversationMessages(newConvId, updatedMessages)`。

### 风险控制

- **localStorage 配额**：每个对话独立 key（`docflow_conv_msgs_{uuid}`），单条消息 ~500B-2KB，100 条 ~50-200KB，安全。
- **旧数据兼容**：`loadConversationMessages` 返回 `[]` 时，行为与当前一致（空白），不会崩溃。
- **序列化安全**：`Message.traceSummary` 可能含 undefined 字段，JSON.stringify 会自动丢弃，反序列化后需做防御性检查。

### 验收

- [ ] 新建对话 → 发 3 条消息 → 刷新 → 点击对话 → 3 条消息完整恢复
- [ ] 对话 A 发消息 → 对话 B 发消息 → 切回 A → 消息不串扰
- [ ] 删除对话 → localStorage 中对应 key 被清理
- [ ] `npm run build` 通过
- [ ] `npm run lint` 通过

---

## Phase 2：后端对话历史 API（后续执行）

### 新增后端 API

| 端点 | 方法 | 说明 |
|---|---|---|
| `/conversations` | GET | 列出用户的所有对话（从 Redis/ChromaDB 聚合） |
| `/conversations/{conv_id}/messages` | GET | 返回指定对话的完整消息列表 |

### 新增 MemoryManager 方法

| 方法 | 说明 |
|---|---|
| `list_conversations(user_id)` | 聚合该用户所有 conv_id（从 Redis keys 扫描 + ChromaDB 查询） |
| `get_messages(user_id, conv_id)` | 返回完整消息列表（优先 Redis 工作记忆 → fallback ChromaDB 情景记忆） |

### 前端改造

- 初始化时从 `GET /conversations` 加载对话列表（替代纯 localStorage）
- 点击对话时从 `GET /conversations/{conv_id}/messages` 加载消息（替代 localStorage）
- localStorage 保留为离线 fallback 缓存

### 注意事项

- Redis 工作记忆 TTL 为 24h，超时后需从 ChromaDB 情景记忆（压缩后摘要）恢复——完整消息可能丢失。
- 如需完整消息永久保留，需新增持久化存储（如 SQLite `messages` 表）。
