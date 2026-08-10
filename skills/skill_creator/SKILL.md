---
name: skill_creator
display_name: Skill 创建器
description: 当用户要求创建 Skill 时调用 create_skill 工具。创建前可读取文档、搜索知识库以理解用户需求，但最终必须用 create_skill 而非文档工具产出 Skill。
when_to_use: 用户明确要求创建 Skill、新建技能、添加自定义操作时触发。
allowed_tools: [create_skill, read_document, list_documents, doc_search, knowledge_search, doc_summarize]
allowed_agents: [general, technical]
context: inline
user_invocable: true
category: meta
tags: [skill, meta, creator]
cache_ttl: 0
timeout_s: 60
---

# Skill 创建器

**最终调用 `create_skill` 工具**——这是创建 Skill 的唯一入口。

以下工具用于**产出文档文件**，不能代替 `create_skill`：
- ❌ `write_document` —— 创建的是 .md/.docx 文档，不是 Skill
- ❌ `export_document` —— 导出的是文档，不是 Skill  
- ❌ `plan_document` —— 规划的是文档大纲，不是 Skill

以下工具**可以自由使用**来理解用户需求：
- ✅ `read_document` / `doc_search` —— 读取已上传文档
- ✅ `list_documents` —— 查看可用文档列表
- ✅ `knowledge_search` —— 搜索知识库
- ✅ `doc_summarize` —— 总结文档内容

Skill 不是文档！Skill 是 AI 的操作指引，存储在 `data/skills/` 目录下，由 `create_skill` 工具统一管理。

## 触发条件

用户说以下任何话时，立即调用 `create_skill`：
- "创建一个 XX 的 skill"
- "新建一个技能"
- "帮我写一个 skill"
- "添加自定义 skill"

## 创建流程

### 1. 收集需求

向用户确认：
- Skill 的用途（做什么）
- 触发条件（什么时候用）
- 适用场景（什么类型的文档/任务）

### 2. 确定 Skill Name

- 使用小写字母 + 下划线，如 `my_custom_skill`
- 与现有 Skill 不重名
- 简洁有意义

### 3. 生成 SKILL.md

**调用 `create_skill` 工具**创建 Skill。该工具会：
- 自动写入 `data/skills/{name}/SKILL.md`
- 自动刷新 registry（创建后立即可用，无需重启）
- 返回 Skill 元数据

调用示例参数：
- `name`: 下划线命名，如 `check_formula`
- `description`: 1-2 句话描述
- `when_to_use`: 触发条件
- `skill_body`: Markdown 格式的操作步骤（可选，不传则生成模板）
- `display_name`: 中文显示名（可选）
- `allowed_tools`: 限用的工具列表（可选）
- `allowed_agents`: 限用的 Agent 类型（可选，默认 general）

**不要使用 `export_document` 或文档生成工具**——那会创建可下载的文档而非 Skill。

SKILL.md 格式：
```markdown
---
name: skill_name
display_name: 显示名称
description: 简短描述
when_to_use: 触发条件描述
allowed_tools: [tool1, tool2]
allowed_agents: [general, technical]
category: custom
tags: [tag1, tag2]
user_invocable: true
---

# Skill 标题

## 使用方式

1. 步骤 1
2. 步骤 2

## 注意事项

- 注意点 1
- 注意点 2
```

### 4. 验证

创建后确认：
- Skill 出现在 `/skills?source=registry` 列表中
- Agent 下一轮对话能触发此 Skill
- enable/disable 状态正常

## SKILL.md 编写规范

### frontmatter 字段

| 字段 | 必需 | 说明 |
|---|---|---|
| name | ✅ | 唯一标识，下划线命名 |
| description | ✅ | 1-2 句话描述 Skill 做什么 |
| when_to_use | ✅ | 触发条件，用用户语言描述 |
| display_name | ❌ | 前端显示名称，默认取 name |
| allowed_tools | ❌ | 限定可使用的工具列表 |
| allowed_agents | ❌ | 限定可使用的 Agent 类型 |
| category | ❌ | 分类：document/custom/meta |
| tags | ❌ | 标签列表 |

### body 写作指南

- **聚焦操作**：写清楚步骤，不要写成长篇背景介绍
- **具体可执行**：每个步骤应该是 Agent 可以直接执行的动作
- **避免歧义**："检查文档" 不如 "调用 doc_proofread 检查文档"
- **好的 description 示例**："生成专利文档的公式编号和交叉引用"（而非"处理公式"）
- **好的 when_to_use 示例**："用户要求为专利文档添加公式编号、交叉引用或公式索引时使用"

## 更新已有 Skill

用户要求更新 Skill 时：
1. 先用 `load_skill` 读取当前 SKILL.md 内容
2. 确认用户要修改的部分
3. 对自定义 Skill：用 `PUT /skills/{name}` 更新对应字段
4. 对内置 Skill（`is_builtin=true`）：只能更新 `enabled` 状态，不能修改 skill 内容
