# DocFlow Skill 自定义 — 需求规格

日期：2026-06-15

> 文档定位：定义 DocFlow 用户自定义 Skill 的目标、边界、优先级和验收标准。对标 OpenAI Codex CLI 的 Skill 系统设计哲学。
> 何时阅读：需要判断 Skill 自定义做到什么程度才算完成，或需要区分"内置 Skill"与"用户自定义 Skill"的边界时阅读。
> 不负责：不展开代码实现步骤；实施方案见 `../plans/SKILL_CUSTOMIZATION_PLAN.md`。
> 前置依赖：`SKILL_LOADING_REQUIREMENT.md`（已完成的两级加载、registry 扫描、`load_skill` 闭环）。

---

## 0. Codex 对标分析

### 0.1 Codex 的 Skill 自定义哲学

OpenAI Codex CLI 的 Skill 系统不提供 GUI 表单来创建/编辑 Skill 内容。它的核心设计是：

> **Skill = 文件系统上的 `SKILL.md`，由 AI Agent 自己创建和维护，用户通过自然语言驱动。**

| 操作 | Codex 方式 | 说明 |
|---|---|---|
| 新建 Skill | 用户说"创建一个 triage CI 的 skill" → Agent 调用内置 `skill-creator` → 运行 `init_skill.py` 生成模板 → Agent 填写内容 | Agent-driven |
| 编辑 Skill | 用户说"更新 XX skill 的步骤" → Agent 用文件工具直接编辑 `SKILL.md` | Agent-driven |
| 启用/禁用 | TUI toggle → 写入 `config.toml` 的 `[[skills.config]]` | GUI toggle + 文件持久化 |
| 删除 Skill | 用户说"删除 XX skill" → Agent 删除对应目录 | Agent-driven |
| 列出 Skill | `$` 或 `@` 快捷键呼出 Skill 列表 | TUI |
| 发现 Skill | 多根目录自动扫描：`~/.codex/skills/`、`.codex/skills/`、插件 skill、extra roots | 文件系统驱动 |

### 0.2 Codex Skill 目录结构

```
my-skill/
├── SKILL.md               ← 必需：YAML frontmatter（name + description）+ Markdown body
└── agents/
    └── openai.yaml        ← 可选：display_name、short_description、default_prompt、icon
```

### 0.3 DocFlow 当前差距

| 能力 | Codex | DocFlow 当前 | 差距 |
|---|---|---|---|
| 文件系统发现 Skill | ✅ 多根目录 | ✅ `skills/` 单目录 | 缺少 user/custom 根目录 |
| 启用/禁用持久化 | ✅ `config.toml` | ❌ 仅内存 `extra["enabled"]` | **重启丢失** |
| 内置 Skill | ✅ skill-creator 等 | ✅ 4 个 doc_* skill | — |
| 新建自定义 Skill | ✅ Agent + init_skill.py | ❌ | **完全缺失** |
| 编辑 Skill 内容 | ✅ Agent + 文件工具 | ❌ | **完全缺失** |
| 删除 Skill | ✅ Agent + 删除目录 | ❌ | **完全缺失** |
| 前端管理界面 | ✅ TUI toggle | ✅ ConfigPanel toggle | 缺新建/删除入口 |
| 项目级 Skill | ✅ `.codex/skills/` | ❌ | 远期 |
| 插件 Skill | ✅ marketplace | ❌ | 远期 |

---

## 1. 当前事实与设计边界

### 1.1 代码现状

| 维度 | 当前事实 | 状态 |
|---|---|---|
| Skill Registry | `agents/skill_scanner.py` 扫描 `skills/` 目录，加载到内存 `SKILL_REGISTRY` | 已完成 |
| SKILL.md 解析 | 支持 YAML frontmatter + Markdown body、字段别名、校验 | 已完成 |
| 启用/禁用 API | `PUT /skills/{name}` 只接受 `enabled`，写入 `skill.extra["enabled"]`（内存） | 已完成但**不持久** |
| L1 目录注入 | `BaseAgent._build_system_prompt()` 注入过滤后的 Skill 目录 | 已完成 |
| L2 加载 | `load_skill` Tool 按需加载完整 SKILL.md | 已完成 |
| 前端 Skill 面板 | `ConfigPanel.tsx` 显示 Skill 列表 + enable/disable checkbox | 已完成 |
| 条件激活 | `/skills` 支持 `source/agent_type/doc_id/file_type` 过滤 | 已完成 |
| MCP 动态服务 | `MCP_DYNAMIC_SERVER_REQUIREMENT.md` 已完成 | 已完成 |

### 1.2 必须遵守的边界

1. **内置 Skill 不可删除**。`skills/` 下的 doc_* 及 `skill_creator` 等系统内置 Skill 是只读的，删除操作只对自定义 Skill 生效。
2. **内置 Skill 内容不可通过 API 修改**。`PUT /skills/{name}` 对内置 Skill 只允许修改 `enabled` 状态，不允许修改 `body`/`description` 等源文件内容（这些文件属于源码，git pull 或重新部署会覆盖）。
3. **自定义 Skill 目录与内置分离**。自定义 Skill 放在 `data/skills/`（持久化数据目录），不污染 `skills/` 源码目录。
4. **Docker 持久化**。`data/skills/` 目录必须通过 Docker volume 挂载（`./data/skills:/app/data/skills`），确保容器重启不丢失自定义 Skill。
5. **Skill ID 命名规范不变**。继续使用下划线命名，如 `my_custom_skill`。目录名与 ID 一致。创建时校验不与内置 Skill 重名。
6. **Agent 身份 prompt 不迁移到 skills/**。此项已在 `SKILL_LOADING_REQUIREMENT.md` 中明确，继续遵守。
7. **两级加载机制不变**。自定义 Skill 同样走 L1 目录 → L2 `load_skill` 路径。
8. **不引入 GUI 表单编辑器**。对标 Codex，Skill 内容的创建和编辑由 Agent 通过文件工具完成，前端只提供 enable/disable/delete 管理操作。
9. **必须有 kill switch**。关闭自定义 Skill 加载时，系统只使用内置 Skill，不影响现有功能。

---

## 2. 需求列表

### R-SC01：多根目录 Skill 发现

**优先级**：P0

**描述**：扩展 `skill_scanner.py`，支持从多个根目录扫描 Skill：

- `skills/` — 内置 Skill（只读，doc_* 及 skill_creator 等系统内置）
- `data/skills/` — 用户自定义 Skill（可读写，持久化）

启动时合并两个来源的 Skill 到统一 registry。内置 Skill 标记 `is_builtin=true`。

**对标 Codex**：`~/.codex/skills/`（user）+ `skills/.system/`（bundled）双根目录。

**验收标准**：
- `data/skills/` 下的 `SKILL.md` 被自动发现并注册
- 内置和自定义 Skill 在 registry 中可区分（`is_builtin` 字段）
- 同名时内置优先，自定义被跳过并记录 warning
- 启动日志输出 `builtin=N custom=M total=T` 统计
- Docker 容器中 `data/skills/` 通过 volume 持久化

---

### R-SC02：Skill 启用/禁用持久化

**优先级**：P0

**描述**：将 Skill 的启用/禁用状态从内存 `extra["enabled"]` 迁移到 MySQL 或受版本控制的 JSON 配置，确保重启后状态不丢失；生产不得新增 SQLite 文件。

**对标 Codex**：`config.toml` 中 `[[skills.config]]` 条目持久化 enable/disable 状态。

**验收标准**：
- `PUT /skills/{name}` 的 `enabled` 状态写入持久化存储
- 服务重启后，之前禁用的 Skill 仍为禁用状态
- `GET /skills?source=registry` 返回的 metadata 中包含 `enabled` 字段（顶层，非 `extra` 嵌套），反映持久化状态
- 未显式设置过的 Skill 默认为 `enabled=true`
- `to_metadata()` 输出增加顶层 `enabled` 字段，同时从输出中移除 `extra` 字典避免泄漏内部状态

---

### R-SC03：Skill 创建 API（Agent 驱动）

**优先级**：P1

**描述**：新增 `POST /skills` API，允许 Agent（通过 `FILE_TOOLS_ENABLED` 写文件）或管理员创建自定义 Skill。

创建流程：
1. 校验 `name` 唯一且符合命名规范
2. 校验 `description` 和 `when_to_use` 非空
3. 生成 `SKILL.md`（含 frontmatter + body）
4. 写入 `data/skills/{name}/SKILL.md`
5. 触发 registry 增量刷新（或全量重扫）
6. 返回新建 Skill 的 metadata

**对标 Codex**：Agent 调用 `init_skill.py` 生成模板目录。

**验收标准**：
- `POST /skills` 接受 `name`、`display_name`、`description`、`when_to_use`、`skill_body`、可选 `allowed_tools`/`allowed_agents`/`category`/`tags`（注意：JSON 字段名为 `skill_body`，非 `body`，避免与 HTTP body 概念混淆）
- 写入 `data/skills/{name}/SKILL.md`，格式符合现有 frontmatter 规范
- 返回 201 + 新建 Skill metadata
- 重名（含与内置 Skill 重名）返回 409
- 缺少必填字段返回 422
- 非管理员返回 403
- 不传 `skill_body` 时生成带 TODO 占位符的模板（对标 `init_skill.py` 行为）

---

### R-SC04：Skill 删除 API

**优先级**：P1

**描述**：新增 `DELETE /skills/{name}` API，允许删除自定义 Skill。内置 Skill 不可删除。

**对标 Codex**：Agent 删除 `~/.codex/skills/{name}/` 目录。

**验收标准**：
- `DELETE /skills/{name}` 删除 `data/skills/{name}/` 目录及其内容
- 内置 Skill（`is_builtin=true`）返回 403 + "cannot delete builtin skill"
- 不存在的 Skill 返回 404
- 删除后 registry 刷新，Skill 不再出现在列表中
- 非管理员返回 403

---

### R-SC05：Skill 内容更新 API

**优先级**：P1

**描述**：扩展 `PUT /skills/{name}` API，支持更新 Skill 的 frontmatter 字段和 body 内容。当前只支持 `enabled` 字段。

**对标 Codex**：Agent 用文件工具直接编辑 `SKILL.md` 内容。

**验收标准**：
- `PUT /skills/{name}` 接受 `display_name`、`description`、`when_to_use`、`skill_body`、`allowed_tools`、`allowed_agents`、`category`、`tags`、`enabled` 等字段（注意：JSON 字段名为 `skill_body`）
- 对内置 Skill（`is_builtin=true`）：只允许更新 `enabled`，其他字段返回 403
- 对自定义 Skill：更新 `SKILL.md` 的 frontmatter 和 body
- 内置 Skill 的 `name` 字段不可修改
- 更新后 registry 刷新
- 部分更新（PATCH 语义）：只传需要修改的字段

---

### R-SC06：前端 Skill 管理增强

**优先级**：P2

**描述**：扩展 `ConfigPanel.tsx` 的 Skill 区域，对标 Prompt 模板的管理能力：

- 区分内置 Skill（灰色标签"内置"）和自定义 Skill
- 自定义 Skill 显示删除按钮（内置 Skill 不显示）
- enable/disable toggle 状态正确持久化
- **创建 Skill 由 Agent 在对话中驱动**（通过 FILE_TOOLS_ENABLED 写文件或 POST /skills API），前端不提供创建入口

**对标 Codex**：TUI 中 `/skills` 菜单 → Enable/Disable Skills 弹窗。

**验收标准**：
- 内置 Skill 显示 `[内置]` 标签，不可删除
- 自定义 Skill 显示删除按钮（带确认对话框）
- toggle 状态变更调用 `PUT /skills/{name}` 并持久化
- 删除操作后列表即时刷新

---

### R-SC07：内置 skill-creator Skill

**优先级**：P2

**描述**：新增一个内置 Skill `skill_creator`，指导 Agent 如何帮用户创建自定义 Skill。对标 Codex 的 `skill-creator` 内置 skill。

`skill_creator` 的 SKILL.md 应包含：
- 何时触发（用户说"创建 skill"、"新建技能"、"添加自定义 skill"等）
- 创建流程：收集用户需求 → 确定 name → 生成 SKILL.md 内容 → 调用 `POST /skills`（或写文件）
- SKILL.md 编写规范：frontmatter 字段说明、body 写作指南、好的 description/when_to_use 示例

**对标 Codex**：`codex-rs/skills/src/assets/samples/skill-creator/SKILL.md`。

**验收标准**：
- `skills/skill_creator/SKILL.md` 文件存在且格式正确
- 被 registry 正确扫描和注册
- Agent 在用户表达创建 Skill 意图时能触发此 Skill
- SKILL.md 内容包含完整的创建指导

---

### R-SC08：上线控制与回退

**优先级**：P0（贯穿所有 Phase）

**描述**：确保自定义 Skill 功能可以安全上线和回退。

**验收标准**：
- 环境变量 `SKILL_CUSTOMIZATION_ENABLED` 控制自定义 Skill 扫描和 API（默认 `1`）
- 关闭时：不扫描 `data/skills/`，`POST/PUT/DELETE /skills` 返回 503（但 `PUT /skills/{name}` 的 `enabled` 更新仍可用）
- 关闭时：内置 Skill 的两级加载和 `load_skill` 不受影响
- Docker 容器中 `data/skills/` 通过 volume 持久化（`./data/skills:/app/data/skills`）
- 启动日志输出 `skill_customization enabled=true/false custom_skills=N`
- 回退路径：设置 `SKILL_CUSTOMIZATION_ENABLED=0` 即可完全关闭

---

## 3. 需求优先级矩阵

| 需求 | 优先级 | 依赖 | 说明 |
|---|---|---|---|
| R-SC01 | P0 | SKILL_LOADING (已完成) | 多根目录发现是基础 |
| R-SC02 | P0 | R-SC01 | 持久化是自定义 Skill 的前提 |
| R-SC03 | P1 | R-SC01, R-SC02 | 创建 API |
| R-SC04 | P1 | R-SC01, R-SC02 | 删除 API |
| R-SC05 | P1 | R-SC01, R-SC02 | 更新 API |
| R-SC06 | P2 | R-SC02, R-SC03, R-SC04 | 前端需等 API 就绪 |
| R-SC07 | P2 | R-SC03 | skill-creator 依赖创建能力 |
| R-SC08 | P0 | 无 | 横切关注点 |

---

## 4. 非目标（明确不做）

1. **GUI 表单编辑 Skill 内容**。对标 Codex，Skill 内容由 Agent 创建和编辑，不做富文本/Markdown 编辑器。
2. **项目级 Skill（`.docflow/skills/`）**。对标 Codex 的 `.codex/skills/`，留到远期。
3. **Skill Marketplace / 插件系统**。对标 Codex 的 plugin skills，不在本轮范围。
4. **MCP 远程 Skill**。已在 `SKILL_LOADING_REQUIREMENT.md` R-SL05 中暂缓。
5. **Skill 版本管理**。不做 Skill 的版本历史、diff、回滚。
6. **Skill 导入/导出**。不做 Skill 的打包、分享、导入导出功能。
