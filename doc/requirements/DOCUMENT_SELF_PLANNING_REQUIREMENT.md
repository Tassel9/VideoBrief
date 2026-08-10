# DocFlow 文档生成 Skill — 需求规格

日期：2026-06-12

> 文档定位：R-DG07「文档生成自规划」以 **Skill** 形态落地的细化需求。复用 DocFlow 已有的 Skill 加载体系（`agents/skill_scanner.py`），不另起炉灶。
> 何时阅读：开始实现文档生成的完整链路时阅读。
> 背景：完整 DG 需求见 `DOCUMENT_GENERATION_REQUIREMENT.md`；Skill 系统设计见 `SKILL_LOADING_REQUIREMENT.md`。
> 不负责：不重复 DG-P0（文件工具/权限/Hook）、DG-P1 已完成项（压缩/恢复/子Agent）、ED 系列（导出下载）。

---

## 1. 需求定位

### 1.1 形态决策

```
❌ 方案 A（废弃）：独立 planning_tools.py + 自定义 YAML prompt +
                  api/main.py 手写注册 + PromptRegistry 集成
✅ 方案 B（采用）：新增 skills/document-generation/SKILL.md
                  + 一个 plan_document 工具（注册到 MCPToolManager）
                  → SkillScanner 自动扫描 → L1 inline 注入 Agent 上下文
```

### 1.2 Skill 加载流程（复用现有 L1/L2 机制）

```text
用户: "帮我生成一份项目周报，输出 PDF"
  │
  ▼
L1: SkillScanner 启动时扫描 skills/ → SKILL_REGISTRY
  │
  ▼
Agent system prompt 构建时 → 注入 Skill catalog
  │  └─ catalog 条目: "document_generation: 按用户需求... 触发: 用户要求生成文档..."
  │
LLM 读取 catalog → 判断用户请求匹配 when_to_use
  │
  ├─ 调用 load_skill("document_generation")  ← L2 加载完整指令
  │
  ▼
Agent 收到完整 Skill prompt 指令 →
  1. 识别用户指定了 PDF → fmt="pdf"
  2. 调用 plan_document 规划大纲
  3. 逐章 search → write（追加）
  4. export_document(fmt="pdf")
  5. 报告结果："已生成 周报.pdf"
```

### 1.3 与现有 SupervisorAgent 的关系

| | SupervisorAgent (R-MA02) | document-generation Skill |
|---|---|---|
| 定位 | **任务级**分解（"谁做什么"） | **内容级**规划（"写什么章节"） |
| 输出 | SubTask DAG（agent + instruction） | 文档大纲（sections + search_queries） |
| 触发 | Orchestrator 路由策略 | SkillScanner when_to_use 匹配 |
| 关系 | 互补 — plan_document 产出章节后可交给 Supervisor 派发 |

---

## 2. 需求定义

### R-DG07-S1：document-generation Skill 定义

**优先级**：P0

**描述**：新建 `skills/document-generation/SKILL.md`，含 YAML frontmatter + Markdown 正文。Skill 系统启动时自动扫描并注册到 `SKILL_REGISTRY`。

**验收标准**：

- [ ] **R-DG07-S1.1** 新建目录 `skills/document-generation/`，含 `SKILL.md`。
- [ ] **R-DG07-S1.2** YAML frontmatter 字段正确：
  ```yaml
  name: document_generation
  display_name: 文档生成
  description: 按用户需求自动规划大纲、逐章撰写、导出为文档
  when_to_use: 用户要求生成文档、写报告、创建文档、输出文档、
    导出为 docx/pdf/word 等格式时使用
  allowed_tools: [plan_document, write_document, read_document,
    export_document, doc_search, knowledge_search,
    doc_summarize, list_documents]
  allowed_agents: [general, technical]
  context: inline
  user_invocable: true
  category: document
  tags: [document, generation, export]
  ```
- [ ] **R-DG07-S1.3** Markdown 正文（Skill 注入上下文的内容）包含：
  1. **标准工作流**：plan_document → 逐章 write → export_document → 报告结果
  2. **格式默认规则**（核心）：用户未指定格式 → `docx`；用户指定 → 按用户要求
  3. Sequential / Parallel 两种模式说明
  4. 各 `doc_type` 的章节结构建议（report/guide/summary/proposal/spec/general）
- [ ] **R-DG07-S1.4** `when_to_use` 覆盖关键词：生成文档、写报告、创建文档、输出文档、导出一份、生成一份、写一份、docx、pdf、word、报告、周报、总结 等。
- [ ] **R-DG07-S1.5** Skill 通过 `skill_scanner.scan_skills()` 自动发现，**无需**在 `api/main.py` 中手写注册 prompt。

### R-DG07-S2：plan_document 工具

**优先级**：P0

**描述**：新增 `tools/planning_tools.py`，提供 `plan_document` 函数。该工具在 `api/main.py` lifespan 中注册到 `MCPToolManager`（与其他工具注册方式一致），被 Skill 的 `allowed_tools` 引用。

**验收标准**：

- [ ] **R-DG07-S2.1** 新建 `tools/planning_tools.py`，实现 `plan_document(requirements, doc_type, context)`。
- [ ] **R-DG07-S2.2** 工具在 `api/main.py` lifespan 中注册（与 `export_document` 等工具注册方式一致）。
- [ ] **R-DG07-S2.3** 输入：`requirements`(必需)、`doc_type`(默认 `"report"`)、`context`(可选)。
- [ ] **R-DG07-S2.4** 输出：结构化 JSON 大纲 + Markdown 清单文本。
- [ ] **R-DG07-S2.5** `strategy` 取值 `"sequential"` / `"parallel"`，`depends_on` 声明章节依赖。
- [ ] **R-DG07-S2.6** LLM 调用失败 / JSON 解析失败 → 降级最小大纲，不阻塞。

### R-DG07-S3：格式默认与协商

**优先级**：P0

**描述**：生成文档时，若用户未指定格式，**默认 DOCX**；若用户指定，按用户要求。由 Skill prompt 驱动，LLM 从对话中提取格式意图。

**验收标准**：

- [ ] **R-DG07-S3.1** Skill prompt 正文中明确包含格式规则表：
  ```markdown
  ## 输出格式规则（重要）

  | 用户说法 | fmt 参数 | 最终文件 |
  |---|---|---|
  | （未指定格式） | `"docx"` | `xxx.docx` |
  | "输出 PDF" / "导出为 PDF" | `"pdf"` | `xxx.pdf` |
  | "生成 HTML" / "导出网页" | `"html"` | `xxx.html` |
  | "输出 Markdown" / "md 格式" | `"md"` | `xxx.md` |
  | "纯文本" / "txt" | `"txt"` | `xxx.txt` |

  支持的格式：docx（默认）、pdf、html、md、txt。
  ```
- [ ] **R-DG07-S3.2** Agent 调用 `export_document(path, fmt=...)` 时从用户消息中提取格式意图。
- [ ] **R-DG07-S3.3** 用户请求不支持的格式 → 友好提示 + 降级 docx。
- [ ] **R-DG07-S3.4** 最终回复中明确告知格式。示例：
  > "已生成 `AI编程最佳实践.docx`（Word 格式），共 4 章约 3000 字。"

### R-DG07-S4：大纲驱动章节生成

**优先级**：P0

**描述**：Agent 拿到大纲后按 `strategy` 推进。

**验收标准**：

- [ ] **R-DG07-S4.1** sequential：Agent 在 ReAct 循环中逐章 search → write(追加) → 下一章。
- [ ] **R-DG07-S4.2** parallel：主 Agent 调用 `spawn_subagents_parallel`，子 Agent 返回文本后主 Agent 组装写入。
- [ ] **R-DG07-S4.3** 每章追加到同一 `.md` 文件（`write_document` 追加模式，见 R-DG07-S5）。
- [ ] **R-DG07-S4.4** 全部章节完成后调用 `export_document`。
- [ ] **R-DG07-S4.5** 章节失败标记 `⚠️` 占位，不阻塞后续。

### R-DG07-S5：write_document 追加模式

**优先级**：P0

**描述**：`write_document` 当前只支持覆写。逐章生成需要追加模式。

**验收标准**：

- [ ] `write_document(path, content, output_dir=None, *, mode="overwrite")` 新增 keyword-only 参数 `mode`。
- [ ] `mode="append"` 时：文件存在 → 读取拼接再写入；不存在 → 新建。
- [ ] 默认 `mode="overwrite"` 保持原有行为，向后兼容。

---

## 3. 优先级总览

| 编号 | 需求 | 优先级 | 说明 |
|---|---|---|---|
| R-DG07-S1 | document-generation Skill | P0 | 核心：Skill 定义 + prompt |
| R-DG07-S2 | plan_document 工具 | P0 | 核心：大纲生成 |
| R-DG07-S3 | 格式默认与协商 | P0 | **默认 docx，用户可覆盖** |
| R-DG07-S4 | 大纲驱动章节生成 | P0 | sequential / parallel |
| R-DG07-S5 | write_document 追加模式 | P0 | 小改动，逐章不丢失 |

---

## 4. 交叉依赖

| 本需求 | 依赖 | 关系 |
|---|---|---|
| R-DG07-S1 Skill 注册 | Skill 系统 R-SL01/02 | `scan_skills()` 自动扫描 |
| R-DG07-S2 plan_document | R-DG01 write_document | 规划后的写操作 |
| R-DG07-S2 plan_document | R-TP01 Function Calling | LLM 通过 FC 调用 |
| R-DG07-S4 parallel | R-DG06 spawn_subagent | 并行章节派发 |
| R-DG07-S4 sequential | R-DG04 ContextCompactor | 多轮不爆窗口 |
| R-DG07-S5 write_document | R-DG01 file_tools | 修改现有函数 |

---

## 5. 验收底线

```text
1. Skill 由 SkillScanner 自动扫描，无需在 api/main.py 手写注册 prompt。
2. 用户不指定格式 → 默认 docx，不询问、不报错、不犹豫。
3. 用户指定格式 → 按指定格式导出，最终回复中明确告知。
4. 不支持的格式 → 友好提示 + 自动降级 docx。
5. plan_document 失败 → 降级大纲，不阻塞生成流程。
6. 子 Agent 并行写时文件不互相覆盖 → 子 Agent 只回传文本，主 Agent 组装。
7. write_document 追加模式默认向后兼容。
8. 不破坏现有 /documents/chat 和 /chat 接口。
```
