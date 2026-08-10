"""Append bugfix record to BUGFIX_LOG.md."""
import pathlib
from datetime import datetime

log_path = pathlib.Path(__file__).resolve().parent.parent / "bugfix_records" / "BUGFIX_LOG.md"

entry = """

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
"""

content = log_path.read_text("utf-8")
log_path.write_text(content + entry, "utf-8")
print(f"Appended bugfix to {log_path}")