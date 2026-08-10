## 2026-06-15 - 近期文档刷新丢失 + skill_creator 工具限制过严

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，已部署验证 |
| 优先级 | P1 |
| 严重程度 | 严重 |
| 负责人 | 本地开发 |
| 关联 Issue | — |
| 关联 PR | — |
| 影响版本 | main (2026-06-15 之前) |
| 修复版本 | main (2026-06-15) |
| 关联文档 | — |

---

### 子问题 A：刷新后「近期文件」列表为空

#### 问题现象

用户上传文档后，输入框上方的文档 pill 和「近期文件」子面板正常显示。但刷新页面后，近期文件列表显示"0 个可用"，之前上传的文档全部消失。

#### 复现步骤

1. 打开 DocFlow 前端
2. 上传一个 PDF/Word 文档，等待处理完成
3. 点击 + 号 → 鼠标悬停「近期文件」，确认显示"1 个可用"
4. 刷新页面（F5）
5. 再次点击 + 号 → 鼠标悬停「近期文件」
6. 观察：显示"0 个可用"（预期：仍显示已上传的文档）

#### 根因分析

**前端** `frontend/src/App.tsx` L274 — 初始化加载文档列表时未传参数：
```typescript
const items = await listDocuments()  // ❌ 无 scope / convId
```

**前端 API** `frontend/src/api/docflow.ts` — `listDocuments()` 不传 scope 则后端默认 `scope=session`：
```typescript
export async function listDocuments(args = {}): Promise<Document[]> {
  if (args.scope) params.set('scope', args.scope)  // 未设置 → 空
  if (args.convId) params.set('conv_id', args.convId)  // 未设置 → 空
}
```

**后端** `storage/document_store.py` L305-310 — session scope 无 conv_id 时直接返回空：
```python
if clean_scope == "session":
    if clean_conv_id:
        joins = "INNER JOIN ..."  # 按会话关联
    else:
        where.append("1 = 0")  # ❌ 永远返回空
```

**调用链**：刷新 → `listDocuments()` 无参 → 后端 `scope=session` 无 `conv_id` → `WHERE 1=0` → 空数组 → 近期文件 = 0。

#### 修复方案

**前端** — 初始化时使用 `scope: 'user'`，按用户维度展示所有文档：
```typescript
// App.tsx L274
- const items = await listDocuments()
+ const items = await listDocuments({ scope: 'user' })
```

**后端** — session scope 无 conv_id 时回退到 user scope，作为兜底：
```python
# storage/document_store.py L305-310
  if clean_scope == "session":
      if clean_conv_id:
          joins = "INNER JOIN ..."
      else:
-         where.append("1 = 0")
+         # 无 conv_id 时回退到 user scope，避免刷新后文档列表为空
+         clean_scope = "user"
+         if clean_user_id:
+             owner_clause = "(d.user_id = ? AND d.tenant_id = ?)"
+             ...
```

---

### 子问题 B：skill_creator 工具白名单过严，Agent 无法读取已上传文档

#### 问题现象

用户上传文档后，对 AI 说"基于这个文档创建一个 Skill"，Agent 触发 `skill_creator` 后被限制只能调用 `create_skill` 工具，无法读取文档内容，导致创建的 Skill 与文档无关。

#### 复现步骤

1. 上传一个文档
2. 输入"基于我刚上传的文档，创建一个用于总结的 Skill"
3. Agent 回复中无法引用文档内容
4. 创建的 Skill 与文档脱节

#### 根因分析

`skills/skill_creator/SKILL.md` 的 `allowed_tools` 只有 `[create_skill]`：
```yaml
allowed_tools: [create_skill]
```

`allowed_tools` 是 **AI prompt 层面的软约束**（Python 代码中无任何引用），AI 读到后自我设限，拒绝调用 `read_document`、`doc_search` 等文档工具。

同时 description 中措辞过严：`"禁止使用 write_document/export_document 等文档工具"`，AI 将其理解为"禁止所有文档工具"。

#### 修复方案

`allowed_tools` 扩展为完整的文档工具链，区分"读文档（✅）"和"产出文档文件代替 Skill（❌）"：

```yaml
# 修复前
description: 禁止使用 write_document/export_document 等文档工具。
allowed_tools: [create_skill]

# 修复后
description: 创建前可读取文档、搜索知识库以理解用户需求，但最终必须用 create_skill 而非文档工具产出 Skill。
allowed_tools: [create_skill, read_document, list_documents, doc_search, knowledge_search, doc_summarize]
```

同时更新 body 文本，明确区分：
- ✅ `read_document`, `doc_search`, `list_documents`, `knowledge_search`, `doc_summarize` — 自由使用
- ❌ `write_document`, `export_document`, `plan_document` — 这些产出的是文档文件，不是 Skill

---

### 修复记录

| 文件 | 修改内容 | 状态 |
|---|---|---|
| `frontend/src/App.tsx` L274 | `listDocuments()` → `listDocuments({ scope: 'user' })` | ✅ |
| `storage/document_store.py` L305-320 | session scope 无 conv_id 时回退到 user scope | ✅ |
| `skills/skill_creator/SKILL.md` frontmatter | `allowed_tools` 扩展为 6 个工具 | ✅ |
| `skills/skill_creator/SKILL.md` body | 措辞从"禁止"改为"区分" | ✅ |

### 验证结果

| 测试项 | 结果 |
|---|---|
| `scope=user` 列出文档 | ✅ 返回 5 个文档 |
| `scope=session` 无 conv_id（修复后） | ✅ 回退返回 5 个（修复前返回 0） |
| `scope=session` 有 conv_id | ✅ 正确按会话过滤 |
| skill_creator registry allowed_tools | ✅ 6 个工具 |
| skill_creator SKILL.md 部署到容器 | ✅ |
