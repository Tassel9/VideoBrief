## 2026-06-15 Hotfix — NameError 崩溃导致 network error

**根因**：V2 修复中 `_auto_persist_document` 条件3新分支调用了 `export_document()` 但未导入该函数，导致 `NameError` → 后端崩溃 → 前端显示 "network error"。

**修复**：`api/main.py` L1106 添加 `from tools.file_tools import export_document`。

**状态**：✅ 已修复，需重启服务生效。

---

## 2026-06-15 - 文档生成后下载的 .docx 内容空白（v2）

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已修复，待验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | — |
| 关联 PR | 待定 |
| 影响版本 | main (2026-06-15) |
| 修复版本 | main (2026-06-15) |
| 前次修复 | BUGFIX_LOG.md 2026-06-12 "文档生成后下载按钮不显示" 和 2026-06-13 "生成的 .docx 内容空白" |

---

### 问题现象

用户通过 Skill 触发文档生成后，前端出现下载卡片，但下载后打开 `.docx` 文件，内容空白（只有标题行，正文无内容）。

### 复现步骤

1. 打开 DocFlow 前端
2. 上传一个文档作为素材
3. 输入「根据这个文档生成一份课程报告」
4. 等待 LLM 完成后，点击下载卡片
5. 打开下载的 .docx：只有标题，正文空白

### 期望结果

下载的 .docx 包含完整文档内容。

### 实际结果

.docx 文件有 38KB 大小（非空文件），但内容仅含标题和极少量文本，LLM 逐章生成的大量内容丢失。

### 影响范围

- 所有通过文档生成 Skill 触发的文档导出
- 影响 `_auto_persist_document` 兜底逻辑和 `write_document` 工具行为

---

### 排查证据

**证据1：output 目录中文件大小异常**

```
生成的文档.docx  38319 bytes  ← 看起来有内容
生成的文档.md     2351 bytes  ← 源文件只有 2KB，远小于 docx（因为 docx 格式有大量 XML 开销）
```

实际上 `生成的文档.md` 的内容只是 LLM 的"规划大纲响应"，而非真正的文档正文。

**证据2：write_document 默认 mode="overwrite" 导致覆盖链**

```python
# 修复前 — tools/file_tools.py
async def write_document(path, content, *, mode="overwrite"):
    if mode == "append" and target.exists():
        existing = target.read_text(encoding="utf-8")
        content = existing + "\n\n" + content
    target.write_text(content, encoding="utf-8")
```

LLM 生成流程：
1. `write_document(path="报告.md", content="第一章...", mode="append")` → 写入第一章 ✅
2. `write_document(path="报告.md", content="第二章...")` → 未传 mode，默认 overwrite → **覆盖第一章** ❌
3. `write_document(path="报告.md", content="第三章...")` → 覆盖第二章 ❌
4. ...最后只剩最后一段或空白

**证据3：_auto_persist_document 覆盖 LLM 工具写入的内容**

```python
# 修复前 — 条件 3
if has_successful_write and has_successful_export:
    return None  # 只在写+导出都成功时才跳过
# 如果 LLM 写了但没导出 → 不跳过 → 继续执行覆盖！
```

LLM 通过 `write_document(mode="append")` 构建了完整文档，但 `export_document` 未被调用（或调用失败），此时 `_auto_persist_document`：
1. 条件 3 检查：has_write=True, has_export=False → 不满足 return None 条件
2. 继续执行，从 response_text 提取标题
3. 用 **默认 mode="overwrite"** 调用 `write_document` → **覆盖 LLM 的文档！**
4. response_text 是"好的，文档已生成"这类总结 → 导出的 docx 近乎空白

**证据4：write_document schema 中 mode 非 required**

```python
# 修复前
schema={"properties": {..., "mode": {...}}, "required": ["path", "content"]}
# mode 不在 required 中 → LLM 可能不传 → 默认 overwrite → 覆盖链
```

---

### 根因分析

三个叠加的根因导致文档空白：

| # | 根因 | 位置 | 影响 |
|---|------|------|------|
| 1 | `write_document` 默认 mode="overwrite"，LLM 逐章写入时若不显式传 mode="append" 则覆盖前章 | `tools/file_tools.py` L63 | 逐章覆盖，最终只剩最后一段 |
| 2 | `_auto_persist_document` 条件 3 只在 write+export 都成功时才跳过；仅 write 成功时不跳过，进而用默认 overwrite 覆盖 LLM 已写入的文件 | `api/main.py` L1092-1101 | 兜底逻辑反而破坏已完成的工作 |
| 3 | `write_document` schema 的 required 列表不含 mode，LLM 可能遗漏该参数 | `api/main.py` L873-879 | 降低 LLM 正确使用 append 的概率 |

**因果链**：
```
LLM 逐章 write_document(mode="append") 构建文档
→ 若某次未传 mode → overwrite 破坏前面内容
→ LLM 未调用 export_document（或调用但在 trace 中标记为失败）
→ _auto_persist_document 条件 3 放行
→ _auto_persist_document 用 overwrite 写入 response_text
→ 覆盖 LLM 剩余内容 → 导出空白
```

---

### 修复方案

| # | 文件 | 修改 | 效果 |
|---|------|------|------|
| 1 | `tools/file_tools.py` L59-85 | 默认 mode 从 "overwrite" 改为 "auto"：文件存在则自动 append，不存在则 overwrite | 智能防覆盖，逐章生成天然安全 |
| 2 | `api/main.py` L1092-1125 | 条件 3 新增分支：若 has_write=True 但 has_export=False，从 trace 提取 LLM 写入的文件路径直接导出，不覆盖内容。无法确定路径时 return None | 兜底逻辑不再破坏 LLM 已完成的工作 |
| 3 | `api/main.py` L1143 | `_auto_persist_document` 内部 write 调用改为 `mode="append"` | 即使兜底写入也不会覆盖已有文件 |
| 4 | `api/main.py` L873-879 | write_document schema 的 required 列表增加 "mode"，描述强调「逐章写入必须用 append」 | LLM 必须显式指定 mode，降低遗漏概率 |

---

### 修复记录

| 文件 | 修改内容 | 状态 |
|---|---|---|
| `tools/file_tools.py` L59-85 | write_document 默认 mode="auto"（智能防覆盖） | ✅ |
| `api/main.py` L1092-1125 | _auto_persist_document 条件 3 补充导出逻辑 | ✅ |
| `api/main.py` L1143 | _auto_persist_document 写入使用 mode="append" | ✅ |
| `api/main.py` L873-879 | write_document schema mode 设为 required | ✅ |
| `BUGFIX_LOG.md` | 追加本次修复记录 | 待更新 |
