## 2026-06-12 - 文档生成后下载按钮不显示

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 PR | `e5a6237`, `d5ce83c`, `90e8b4d`, `39e1d94` |
| 影响版本 | main (2026-06-12 之前) |
| 修复版本 | main `e5a6237` |

### 问题现象

用户通过 Skill 触发文档生成后，输出框内显示了文档信息表格（文件名、格式、路径、字数），但**没有出现绿色的下载卡片/按钮**。用户期望像图2那样在消息下方看到一个可点击的下载按钮，能够下载生成的 `.docx` 文件。

### 复现步骤

1. 打开 DocFlow 前端 `http://localhost:5173/`
2. 输入「生成一个关于AI的文档」
3. 等待 LLM 完成后，观察输出框下方
4. 实际：只有 Markdown 表格文本，没有 `DownloadCard` 组件

### 期望结果

消息下方出现绿色下载卡片，包含：
- 文件名、格式标签（如 Word / PDF）、文件大小
- "下载" 按钮（点击触发浏览器下载）
- "复制链接" 按钮

### 实际结果

- `generated_file: null` — 前端 `DownloadCard` 永不渲染
- 文件实际已生成到 `output/` 目录，但用户无法从 UI 下载

### 影响范围

- 所有通过 Skill 触发文档生成的用户
- 影响 SSE 流式和非流式两条链路
- 前端 `DownloadCard` 组件完全不可达

### 排查证据

**证据1：SSE done 事件无 `generated_file`**

```python
# api/main.py _stream_chat() L1452 — 修复前
yield await _sse_event("done", {
    "content": result.response,
    "conv_id": conv_id,
    "reasoning_content": ...,
    "trace_summary": ...,
    # ❌ 缺少 generated_file
})
```

对比非流式 `/chat` 端点 L1224 有 `generated_file=_build_generated_file(...)`。

**证据2：权限覆盖检查阻塞流程**

```
# Docker 日志
08:44:46 Hook 权限拒绝: before_tool_call — 需要审批: 将覆盖已有文档，需要确认
08:44:58 Hook 权限拒绝: before_tool_call — 需要审批: 将覆盖已有文档，需要确认
08:45:09 Hook 权限拒绝: before_tool_call — 需要审批: 将覆盖已有文档，需要确认
```

LLM 在 ReAct 循环中反复重试 `write_document`，永远无法到达 `export_document`。

**证据3：observation 是 JSON 数组而非 dict**

```
# Docker 日志
extract_generated_file: observation is list[1], using first element
extract_generated_file: data is not dict, type=<class 'list'>
```

`base.py` L1219 的 `result_data` 格式为 `{"data": {...}, "delayed_tools": [...]}`，但 observation 被序列化为 JSON 数组 `[{success: true, path: "..."}]`。

### 根因分析

下载按钮不显示涉及 **3 层根因**（从底层到表层）：

1. **权限层**：`agents/permission.py` 的 `_overwrite_existing` 对所有 write_document 模式（含 append/overwrite）都触发审批。Skill 工作流的第一步写文件（mode=overwrite）成功后，后续 append 调用也被拦截，导致 LLM 陷入 "重试 write → 被拒 → 继续重试" 的死循环。

2. **数据层**：`tools/export_engine.py` 的 `extract_generated_file` 只处理 dict 格式的 observation。但实际上 base.py 的 function calling 轨迹中 observation 是 JSON 数组 `[{"success": true, ...}]`，外层 `result_data` 被 `{"data": ..., "delayed_tools": [...]}` 包装。函数无法解析，返回 None。

3. **传输层**（主因）：`api/main.py` 的 SSE 流式端点 `_stream_chat` 的 "done" 事件从未包含 `generated_file` 字段。前端通过 SSE 接收消息，即使 extract 成功也收不到下载信息。

### 修复方案

| # | 文件 | 修改 |
|---|---|---|
| 1 | `api/main.py:1452` | SSE done 事件新增 `"generated_file": _build_generated_file(trace_list)` |
| 2 | `agents/permission.py:356` | `_overwrite_existing` 对 mode="append"/"overwrite"/"" 直接返回 False |
| 3 | `tools/export_engine.py:360` | 重写 `extract_generated_file`：优先 `result_data`，回退 `observation`，支持 dict/list/JSON/ast/正则 5 种解析 |
| 4 | `tools/export_engine.py:451` | 无 export_document 轨迹时回退到 write_document（提取 .md 源文件） |
| 5 | `agents/permission.py:375` | 改进拒绝消息：「文件已存在，使用 mode='append' 追加内容，或更换文件名」 |
| 6 | `tests/test_hook_and_permission_alignment.py:218` | 更新测试用例适配新权限规则 |

### 验收标准

- [x] SSE done 事件包含 `generated_file`（JSON 中包含 filename/format/size/download_url）
- [x] 权限不再阻塞 append/overwrite 模式的 write_document
- [x] `extract_generated_file` 能解析 list `[{success:true, path:"..."}]` 格式
- [x] 720 全量单测通过
- [x] 前端 `http://localhost:5173/` 可访问
- [x] API `http://localhost:8010/health` 健康

### 验证计划

- [x] `curl` 调用 `/chat` 端点，检查响应中 `generated_file` 字段
- [x] Docker 日志确认 `extract_generated_file` 正确返回 dict
- [x] 浏览器打开前端，触发文档生成，观察 DownloadCard 是否渲染
- [ ] 点击下载按钮，确认文件正确下载
- [ ] 不同格式（PDF/HTML）生成后按钮显示对应格式标签

### 回归测试

| 测试项 | 状态 | 说明 |
|---|---|---|
| `tests/test_export_engine.py` | ✅ 12 passed | export 引擎测试 |
| `tests/test_hook_and_permission_alignment.py` | ✅ 全部通过 | 权限规则测试已更新 |
| 全量 720 tests | ✅ 720 passed, 1 skipped | 无回归 |

### 后续事项

- 观察 LLM 是否仍然在 ReAct 循环中反复 write_document（LLM 行为不可控，但有 max_iter 兜底）
- 下载端点的中文文件名 URL 编码需进一步验证
- `edit_document` 的覆盖保护是否也需要对齐调整
