# DocFlow Skill 按需加载 — 实施方案

日期：2026-06-12

> 文档定位：把 `../requirements/SKILL_LOADING_REQUIREMENT.md` 中 R-SL01~R-SL06 落到当前仓库的具体改动、顺序和测试。
> 关键原则：先做可读 Skill 指引和 `load_skill` 闭环；再逐步把现有文档工具注册改为 metadata-driven，期间不破坏下划线工具名、API、schema、cache/rerank/fallback 和权限治理。

---

## 1. 实施总览

```text
Phase 0（P0 前置）: 本地 Skill registry
  ├─ 0.1 新建 skills/doc_search 等目录和 SKILL.md
  ├─ 0.2 新建 agents/skill_scanner.py
  ├─ 0.3 解析/校验 frontmatter，构建 SKILL_REGISTRY
  └─ 0.4 单元测试

Phase 1（P0）: 两级加载闭环
  ├─ 1.1 BaseAgent system prompt 追加 L1 Skill 目录
  ├─ 1.2 注册 load_skill Tool，并加入白名单和 manifest
  ├─ 1.3 BaseAgent._format_tool_result() 支持 str 直出
  ├─ 1.4 ReAct 中将 load_skill 作为规划屏障特殊处理
  ├─ 1.5 扩展 AgentSkill / AgentCard 输出
  └─ 1.6 集成测试

Phase 2（P1）: 文档 Skill 注册 metadata-driven
  ├─ 2.1 register_document_skills() 读取 SKILL_REGISTRY 元数据
  ├─ 2.2 保留 DocumentSkillService 依赖注入和当前行为
  ├─ 2.3 可选 handler.py 工厂约定
  └─ 2.4 回归测试

Phase 3（P2）: 条件激活和前端联动
  ├─ 3.1 后端根据 doc_id/file_type 解析 current_paths
  ├─ 3.2 /skills 支持过滤参数
  ├─ 3.3 BaseAgent L1 目录按当前文档过滤
  └─ 3.4 前端 Skill 面板从后端加载并随文档刷新

Phase 4（P3）: MCP 远程 Skill
  └─ 依赖 MCP_DYNAMIC_SERVER_PLAN.md 完成后另起实现

上线控制（P0，贯穿 Phase 0/1）:
  ├─ SKILL_LOADING_ENABLED kill switch
  ├─ 扫描/加载日志与审计
  └─ 局部测试 + 启动 smoke test + 回退路径
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 未开始 | 尚未实施 |
| 进行中 | 代码编写中 |
| 已完成 | 代码、测试、文档到位，通过验收 |
| 阻塞 | 依赖未满足 |
| 暂缓 | 主动推迟 |

### 2.1 当前状态（2026-06-12）

| Phase | 编号 | 需求 | 状态 | 备注 |
|---|---|---|---|---|
| Phase 0 | R-SL01/R-SL02 | registry + SKILL.md | 已完成 | 新增 `agents/skill_scanner.py` 和四个本地 `skills/*/SKILL.md` |
| Phase 1 | R-SL01/R-SL02 | 两级加载闭环 | 已完成 | L1 目录注入、`load_skill` Tool、白名单/manifest、ReAct 规划屏障 |
| Phase 2 | R-SL03 | 文档 Skill 注册规范化 | 已完成 | `register_document_skills()` metadata-driven，保留 `DocumentSkillService` handler |
| Phase 3 | R-SL04 | 条件激活 | 已完成 | `/skills` 支持 `source/agent_type/doc_id/file_type`，前端 Skill 面板从 registry 加载 |
| Phase 4 | R-SL05 | MCP 远程 Skill | 暂缓 | 本轮不做远程 Skill source 和转发 |
| 横切 | R-SL06 | 上线控制和回退 | 已完成 | `SKILL_LOADING_ENABLED`、扫描大小限制、审计摘要和测试门禁 |

### 2.2 实施结果（2026-06-12）

本轮完成本地 Skill Loading 的上线闭环：

- 本地 registry 显式扫描 `skills/`，import 无副作用，支持 frontmatter alias、重复/非法/超限跳过、agent/tool/path 过滤。
- `load_skill` 作为只读低风险 Tool 注册，进入 general/technical/review 白名单，不走 TTL cache；同轮出现业务工具时作为 ReAct 规划屏障，仅先加载 Skill。
- `BaseAgent` 只在当前请求可见 `load_skill` 时注入 L1 目录，`load_skill` 返回完整 Markdown 字符串，不被通用 JSON 转义或 2000 字符截断。
- 文档工具注册读取 registry 元数据，同时保持原名称、schema、cache/rerank/fallback 和 service handler。
- `/skills` 默认兼容原工具统计，`source=registry/merged` 提供过滤后的 Skill metadata；前端侧边栏 Skill 面板从后端 registry 加载并按当前文档刷新。
- `ContextCompactor` 跳过 `load_skill` tool result 的微压缩，避免刚加载的 Skill 指引被提前替换。

验证结果：

```text
python -m compileall agents mcp api
python -m pytest tests/test_skill_scanner.py tests/test_skill_loading.py tests/test_function_calling.py tests/test_tool_concurrency.py tests/test_phase3_4.py tests/test_react_loop.py tests/test_document_list_api.py tests/test_tool_manager.py  # 85 passed
python -m pytest  # 640 passed
cd frontend; npm test -- --run  # 33 passed
```

---

## 3. Phase 0：本地 Skill Registry

### 3.1 目录结构

使用下划线目录名，目录名、frontmatter `name`、Tool name 三者保持一致。

```text
DocFlow/
├── skills/
│   ├── doc_search/
│   │   └── SKILL.md
│   ├── doc_summarize/
│   │   └── SKILL.md
│   ├── doc_keywords/
│   │   └── SKILL.md
│   └── doc_proofread/
│       └── SKILL.md
├── agents/
│   └── skill_scanner.py
└── mcp/
    └── document_skills.py
```

不创建 `doc-summarize` 这类短横线目录，避免动态导入、Function Calling 名称和现有测试出现双命名体系。

### 3.2 SKILL.md 示例

`skills/doc_summarize/SKILL.md`：

```markdown
---
name: doc_summarize
display_name: 文档摘要
description: 生成文档摘要、核心要点和待办事项
when_to_use: 用户要求总结文档、提取要点、理解文档讲了什么时使用
allowed_tools: [doc_summarize]
allowed_agents: [general, technical]
context: inline
paths: ["**/*.pdf", "**/*.docx", "**/*.md", "**/*.txt", "**/*.pptx"]
user_invocable: true
category: document
tags: [document, summary]
cache_ttl: 0
timeout_s: 45
supports_rerank: false
input_schema:
  type: object
  properties:
    doc_id:
      type: string
    content:
      type: string
output_schema:
  type: object
---

# 文档摘要 Skill

先判断用户是否真的需要摘要，而不是检索、审校或关键词抽取。

使用方式：
1. 如果用户指定了已上传文档，调用 `doc_summarize` 并传入 `doc_id`。
2. 如果用户直接提供文本，调用 `doc_summarize` 并传入 `content`。
3. 返回时保留 `summary`、`key_points`、`todos` 三类信息。

注意事项：
- 摘要聚焦核心论点和结论，不要扩写成新文章。
- `key_points` 控制在 3-6 条。
- 没有待办事项时 `todos` 返回空数组。
```

其他三个首批 Skill 的重点：

| Skill | allowed_tools | allowed_agents | 关键 schema/行为 |
|---|---|---|---|
| `doc_search` | `[doc_search]` | `[general, technical, review]` | `query` 必填，保留 `top_k/doc_id`；`cache_ttl=300`；`supports_rerank=true` |
| `doc_keywords` | `[doc_keywords]` | `[general, technical]` | `doc_id/content` 二选一；`timeout_s=45` |
| `doc_proofread` | `[doc_proofread]` | `[review]` | `doc_id/content` 二选一；只暴露给 review Agent |

### 3.3 新建 `agents/skill_scanner.py`

职责：

- 使用 `Path(__file__).resolve().parents[1] / "skills"` 定位项目根目录，避免依赖启动 cwd。
- 解析 YAML frontmatter，正文保持原始 Markdown。
- 将 hyphen 字段别名归一为 underscore，例如 `allowed-tools` -> `allowed_tools`。
- 将 `allowed-agents` 归一为 `allowed_agents`；缺省时可由 `allowed_tools` 与当前 Agent 可见工具交集推导是否展示。
- 校验 `name`：只允许 `[A-Za-z0-9_]+`，并拒绝 `.`、`/`、`\`、URL 等路径输入。
- 使用行级 frontmatter 解析：只接受文件开头的 `---` 独占行和下一个 `---` 独占行，避免误把正文中的分隔符当作 YAML 结束。
- 限制单个 SKILL.md 大小，默认 `MAX_SKILL_CONTENT_CHARS=40000`；超限跳过该 Skill 并记录 warning。
- L1 目录截断 `description` 和 `when_to_use`，默认每项最多 180 字符，避免 system prompt 被单个 Skill 撑大。
- 构建 `SKILL_REGISTRY: dict[str, SkillEntry]`。
- 提供 `scan_skills()`、`reload_skills()`、`list_skill_catalog(agent_type=None, available_tools=None, current_paths=None)`、`load_skill(name, agent_type=None, available_tools=None)`、`load_skill_handler(params, context)`。
- 模块 import 不得自动扫描 `skills/`；只有 `scan_skills()` / `reload_skills()` 显式调用时才更新 registry，确保 kill switch 关闭时无副作用。

建议数据结构：

```python
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

@dataclass
class SkillEntry:
    name: str
    display_name: str
    description: str
    when_to_use: str = ""
    allowed_tools: list[str] = field(default_factory=list)
    allowed_agents: list[str] = field(default_factory=list)
    context: str = "inline"
    model_override: str = ""
    paths: list[str] = field(default_factory=list)
    user_invocable: bool = False
    category: str = ""
    tags: list[str] = field(default_factory=list)
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    cache_ttl: float | None = None
    timeout_s: float | None = None
    supports_rerank: bool | None = None
    content: str = ""
    body: str = ""
    dir: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)
```

实现要点：

- `scan_skills()` 每次先构建局部 dict，全部扫描完成后再替换全局 registry，避免半更新状态。
- YAML 解析失败、缺必填字段、非法 name 时跳过单个 Skill 并记录 warning。
- 重复 `name` 时第一份有效 Skill 保留，后续重复项跳过并记录 warning。
- `list_skill_catalog()` 先按 `agent_type/available_tools` 过滤，再按 `current_paths` 过滤，输出紧凑文本：`- doc_summarize: 生成文档摘要... 触发: ...`。
- `load_skill(name)` 必须只查 `SKILL_REGISTRY[name]`，不得拼路径读取；还必须校验当前 `agent_type/available_tools` 是否允许加载该 Skill。
- `load_skill_handler()` 返回纯字符串，内容可包含完整 frontmatter + body。
- `load_skill_handler()` 不读取磁盘文件；热重载只通过 `reload_skills()` 更新内存 registry。

### 3.4 Phase 0 测试

新增 `tests/test_skill_scanner.py`，仓库当前测试是 flat `tests/` 结构，不新建 `tests/unit/`。

覆盖：

- 正常 frontmatter、无 frontmatter、无效 YAML。
- hyphen/underscore 字段别名归一。
- 空目录、缺少 SKILL.md、非法 name、重复 name。
- `scan_skills()` 重扫不会保留旧条目。
- `list_skill_catalog()` 无过滤、按 `agent_type/available_tools` 过滤、按 paths 过滤。
- `load_skill()` 存在、不存在、路径遍历输入。
- `load_skill()` 对当前 Agent 不可见的 Skill 返回明确不可用错误。

---

## 4. Phase 1：两级加载闭环

### 4.1 Kill Switch 与注册顺序

新增环境变量：

```text
SKILL_LOADING_ENABLED=1
MAX_SKILL_CONTENT_CHARS=40000
SKILL_CATALOG_FIELD_CHARS=180
```

关闭 `SKILL_LOADING_ENABLED` 时：

- 不扫描 `skills/`。
- 不注册 `load_skill`。
- `BaseAgent._build_system_prompt()` 不追加 L1 目录。
- 现有文档工具、`/documents/*` API 和 `/tools` 行为保持不变。

修改 `api/main.py` 的 lifespan：

1. 创建 `_tool_manager`。
2. 如果 `SKILL_LOADING_ENABLED` 为真，执行 `scan_skills()`。
3. 如果 registry 启用，注册 `load_skill`。
4. 注册现有 document/search/file 等工具。
5. 最后调用 `_orchestrator.inject_tool_manager(_tool_manager)`。

这样 `BaseAgent.inject_tool_manager()` 首次缓存 `_available_tools` 时已经包含 `load_skill`。

### 4.2 注册 `load_skill`

改动文件：

- `api/main.py`
- `mcp/tool_manager.py`
- `mcp/tool_manifest.py`
- `agents/base.py`

`api/main.py`：

```python
from agents.skill_scanner import load_skill_handler, scan_skills, skill_loading_enabled

if skill_loading_enabled():
    scan_skills()
    _tool_manager.register(Tool(
        name="load_skill",
        description="按名称加载本地 Skill 的完整 SKILL.md 指引。先从 system prompt 的可用技能目录中选择 name。",
        category="skill_meta",
        tags=["skill", "meta", "read"],
        handler=load_skill_handler,
        schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill 名称，例如 doc_summarize"}
            },
            "required": ["name"],
        },
        output_schema={"type": "string"},
        # 本地内存 registry 已经足够快；不要走 ToolManager TTL cache，避免热重载后返回旧内容。
        cache_ttl=0.0,
    ))
```

`mcp/tool_manager.py`：

- `_AGENT_TOOL_WHITELIST["general"]` 增加 `load_skill`。
- `_AGENT_TOOL_WHITELIST["technical"]` 增加 `load_skill`。
- `_AGENT_TOOL_WHITELIST["review"]` 增加 `load_skill`。

`mcp/tool_manifest.py`：

```python
"load_skill": ToolManifest(
    tool_name="load_skill",
    category="skill_meta",
    risk_level="low",
    requires_approval=False,
    # 只读但作为规划屏障处理，避免和业务工具同批执行。
    concurrency_safe=False,
    allowed_agents=["general", "technical", "review"],
    allowed_channels=["webchat"],
)
```

`agents/base.py`：

- 不把 `load_skill` 加入 `CONCURRENCY_SAFE_TOOLS`。它是只读工具，但语义上应作为规划屏障：模型先加载指引，下一轮再根据指引调用业务工具。
- `_format_tool_result()` 对 `data` 为 `str` 的成功结果直接返回，避免 JSON 转义 SKILL.md。
- `load_skill` 的字符串 observation 不走现有通用 2000 字符截断；内容大小由 `MAX_SKILL_CONTENT_CHARS` 在 registry 扫描阶段控制。
- 若 `safe_tool_result()` / `MAX_TOOL_RESULT_CHARS` 后续接入 ReAct observation 链路，必须对 `tool.name == "load_skill"` 或 `category == "skill_meta"` 豁免 preview/落盘替换，避免模型只拿到 persisted-output 引用。默认方案采用豁免；若不豁免，则必须把 `MAX_SKILL_CONTENT_CHARS` clamp 到 `MAX_TOOL_RESULT_CHARS` 以下。
- 调用 `MCPToolManager.call()` 时在 context 中增加当前请求 `available_tools` 名称列表，供 `load_skill_handler()` 校验 Skill 是否对当前 Agent 可加载。

审计日志：

- `MCPToolManager._record_action_audit()` 需要对 `tool.name == "load_skill"` 或 `category == "skill_meta"` 做特殊摘要。
- `result_summary` 只写 `skill=<name>, chars=<n>` 或等价元数据，不写 SKILL.md 正文预览。
- ReAct `ToolTrace.observation` 可以包含 SKILL.md，因为这是返回给当前用户/模型的工作上下文；结构化服务日志和审计日志不得保存正文。

### 4.3 ReAct 规划屏障

仅把 `load_skill` 从并发安全集合里移除还不够，因为当前 `_handle_react()` 会按 batch 顺序在同一轮继续执行后续业务工具。必须增加特殊控制流：

1. 解析 LLM 返回的 `tool_calls` 后，如果其中包含 `load_skill`：
   - 只保留并执行本轮所有 `load_skill` 调用。
   - 丢弃或延迟同轮其他业务工具调用，不调用 `MCPToolManager.call()`。
   - 追加到 `messages` 的 assistant `tool_calls` 只包含实际执行的 `load_skill` 调用，保证后续 `role="tool"` 结果一一对应。
   - 记录 trace，例如 `decision_reason="skill_loading_barrier"`，并在 trace 中列出被延迟的工具名。
   - `continue` 进入下一轮 LLM 调用，让模型基于 SKILL.md 指引重新规划。
2. 若本轮只有业务工具，没有 `load_skill`，继续使用现有 `partition_tool_calls()` 逻辑。
3. 若 `load_skill` 名称不存在或加载失败，也只返回该失败 observation，然后下一轮重新规划。

新增测试：

- 同轮返回 `[load_skill, doc_summarize]` 时，只调用 `load_skill`，不调用 `doc_summarize`。
- 追加到 messages 的 assistant/tool 序列合法，无缺失 tool result。
- 下一轮 LLM 能看到 SKILL.md observation。

### 4.4 System Prompt L1 目录

修改 `BaseAgent._build_system_prompt()`，并在 `_handle_react()` 中把当前请求可见工具名传入：

```python
from agents.skill_scanner import list_skill_catalog, skill_loading_enabled

if skill_loading_enabled() and "load_skill" in (available_tools or []):
    catalog = list_skill_catalog(
        agent_type=self.agent_type.value,
        available_tools=available_tools,
    )
    if catalog:
        base += (
            "\n\n## 可用 Skill 指引\n"
            f"{catalog}\n\n"
            "当需要某个 Skill 的完整流程、约束或示例时，先调用 `load_skill`。"
        )
```

约束：

- 不修改各 Agent 的 `system_prompt` / `SYSTEM_PROMPT` 类属性。
- 不在 L1 注入完整 SKILL.md。
- 当前请求没有 `load_skill` 工具定义时不追加 L1，避免 direct/no-tools 路径提示不可调用工具。
- registry 为空时不追加 Skill 段落，避免提示不可用工具。
- L1 目录不得列出当前 Agent 无权调用其 `allowed_tools` 的 Skill；例如 `general` 不显示 `doc_proofread`。
- Phase 3 再把 `current_paths` 传入 `list_skill_catalog()` 做过滤。

### 4.5 AgentSkill / AgentCard 扩展

修改 `agents/agent_card.py`：

- `AgentSkill` 增加 R-SL02 字段，包含 `allowed_agents`。
- 新增 `AgentSkill.from_skill_entry(entry)` 或 `from_skill_registry(skill_data)`。
- `AgentCard.to_dict()` 输出新增字段，但保留旧字段。

需要更新现有测试 `tests/test_phase3_4.py` 中 AgentSkill 的兼容断言，确保旧构造方式仍可用。

### 4.6 Phase 1 测试

新增/修改：

- `tests/test_skill_loading.py`
- `tests/test_function_calling.py`
- `tests/test_tool_concurrency.py`
- `tests/test_ux_trace_1.py`
- `tests/test_phase3_4.py`

覆盖：

- `load_skill` 在 general/technical/review 可见，在 escalation 不可见。
- `load_skill` 受 manifest 允许，低风险、只读、无需审批。
- `BaseAgent._build_system_prompt()` registry 为空时不追加，registry 有内容时追加 L1 目录。
- `BaseAgent._build_system_prompt()` 在 direct/no-tools 或当前请求没有 `load_skill` 时不追加 L1 目录。
- `BaseAgent._build_system_prompt()` 按当前 Agent 可见工具过滤 L1；`general/technical` 不显示 `doc_proofread`，`review` 不显示 `doc_summarize/doc_keywords`。
- `load_skill("doc_summarize")` 的 tool observation 是可读 Markdown，不是 JSON 转义字符串。
- `load_skill` 返回超过 2000 字符但未超过 `MAX_SKILL_CONTENT_CHARS` 的 SKILL.md 时，messages 中的 observation 不被通用工具结果截断。
- 当 `MAX_TOOL_RESULT_CHARS` 大结果保护启用时，`load_skill` 不返回 persisted-output/preview 标记，除非 SKILL.md 已在扫描阶段因超限被拒绝。
- `load_skill` 不与业务工具并发批处理。
- `SKILL_LOADING_ENABLED=0` 时没有 L1 目录、没有 `load_skill` 工具，现有工具仍可见。
- `load_skill` 不进入 ToolManager TTL cache，`reload_skills()` 后读取到新内容。

---

## 5. Phase 2：文档 Skill 注册 Metadata-Driven

### 5.1 保留当前业务入口

`DocumentSkillService` 继续保留：

- `search_handler`
- `summarize_handler`
- `keywords_handler`
- `proofread_handler`
- `_content_from_params`
- `_call_llm`
- `_json_or_fallback`

原因：这些 handler 依赖 `DocumentStore`、`DocumentKnowledgeBase`、`AsyncLLMClient`、model 配置和 fallback 行为，不能无损搬成普通无参模块函数。

### 5.2 改造 `register_document_skills()`

目标：注册仍发生在 `mcp/document_skills.py`，但描述、schema、category、tags、timeout、cache、rerank 优先来自 `SKILL_REGISTRY`，缺失时回退到当前硬编码值。

建议结构：

```python
LEGACY_DOCUMENT_SKILLS = {
    "doc_search": {
        "handler_attr": "search_handler",
        "description": "检索文档知识库片段",
        "schema": {...},
        "output_schema": {"type": "array"},
        "cache_ttl": 300.0,
        "supports_rerank": True,
        "fallback": search_fallback,
    },
    ...
}

def register_document_skills(tool_manager, service):
    from agents.skill_scanner import SKILL_REGISTRY

    def merged(entry, attr, fallback):
        if entry is None:
            return fallback
        value = getattr(entry, attr, None)
        if value is None or value == "" or value == []:
            return fallback
        return value

    for name, legacy in LEGACY_DOCUMENT_SKILLS.items():
        entry = SKILL_REGISTRY.get(name)
        tool_manager.register(Tool(
            name=name,
            description=merged(entry, "description", legacy["description"]),
            category=merged(entry, "category", "document"),
            tags=merged(entry, "tags", legacy["tags"]),
            handler=getattr(service, legacy["handler_attr"]),
            schema=merged(entry, "input_schema", legacy["schema"]),
            output_schema=merged(entry, "output_schema", legacy["output_schema"]),
            cache_ttl=merged(entry, "cache_ttl", legacy["cache_ttl"]),
            timeout_s=merged(entry, "timeout_s", legacy["timeout_s"]),
            supports_rerank=merged(entry, "supports_rerank", legacy["supports_rerank"]),
            fallback=legacy["fallback"],
        ))
```

必须保持：

- `doc_search` 的 `query` 必填、`top_k/doc_id` 可选。
- `doc_search` 的 `cache_ttl=300` 和 `supports_rerank=True`。
- `doc_summarize/doc_keywords/doc_proofread` 的 `doc_id/content` 输入语义。
- 现有 `/documents/*` API 不改。
- `mcp/tool_manifest.py` 里四个文档工具默认 manifest 不改。

### 5.3 可选 handler.py 工厂

如果后续真的要把 handler 迁到 `skills/{name}/handler.py`，统一约定为工厂，不使用无上下文裸函数：

```python
def get_handler(service: DocumentSkillService):
    return service.summarize_handler
```

或：

```python
def register(tool_manager, service, skill_data):
    tool_manager.register(...)
```

这样 handler 才能拿到 store/kb/client/model 等依赖。

### 5.4 Phase 2 测试

覆盖：

- registry 缺失时，四个文档工具按旧逻辑注册。
- registry 存在时，description/schema/tags 等从 SKILL.md 生效。
- `doc_search` schema、cache、rerank 行为没有回归。
- `doc_proofread` 仍只对 review Agent 可见。
- `/documents/search`、`/documents/summarize`、`/documents/keywords`、`/documents/proofread` 响应语义不变。

---

## 6. Phase 3：条件激活

### 6.1 后端 current_paths 来源

新增辅助函数，例如 `api/main.py`：

```python
def _skill_paths_for_doc(doc_id: str | None, file_type: str | None = None) -> list[str]:
    paths = []
    if doc_id and _document_store is not None:
        doc = _document_store.get_document(doc_id)
        if doc:
            paths.append(str(doc.get("file_path") or ""))
            paths.append(f"*.{doc.get('file_type')}")
    if file_type:
        paths.append(f"*.{file_type.lstrip('.')}")
    return [p for p in paths if p]
```

也可以把解析后的 `skill_paths` 放进 `Request.route_trace` 或新增 `Request.skill_paths` 字段。实现时选择一种，保持调用点清晰。

### 6.2 `/skills` 过滤

扩展现有接口时保持默认兼容。当前 `/skills` 已返回 ToolManager 运行统计，不能直接替换为 registry-only 响应。

```python
@app.get("/skills")
async def list_skills(
    agent_type: str | None = None,
    doc_id: str | None = None,
    file_type: str | None = None,
    source: str = "tools",  # tools | registry | merged
):
    if source == "tools":
        return {"skills": _tool_manager.list_skills()}
    current_paths = _skill_paths_for_doc(doc_id, file_type)
    return {"skills": list_skill_metadata(agent_type=agent_type, current_paths=current_paths)}
```

注意：

- `source` 默认值必须保持现有 `/skills` 语义。
- 前端 Skill 面板使用 `/skills?source=registry&agent_type=...&doc_id=...` 或等价入口。
- 当前 `/tools` 继续返回 `MCPToolManager.list_skills()` 运行统计。
- `source=merged` 可选：把 ToolManager 运行统计和 registry metadata 按 `name` 合并。

### 6.3 System Prompt 过滤

Phase 3 时把 `_build_system_prompt(mode)` 扩展为：

```python
def _build_system_prompt(
    self,
    mode: str,
    available_tools: list[str] | None = None,
    skill_paths: list[str] | None = None,
) -> str:
    if skill_loading_enabled() and "load_skill" in (available_tools or []):
        catalog = list_skill_catalog(
            agent_type=self.agent_type.value,
            available_tools=available_tools,
            current_paths=skill_paths,
        )
```

并更新调用点：

- `_handle_react()` 从 `Request` 取当前文档路径。
- `_call_llm()` / direct 路径保持兼容；没有 `load_skill` 工具定义时不注入 L1，未传 `skill_paths` 时显示当前 Agent 可见 Skill。

### 6.4 前端联动

修改：

- `frontend/src/api/docflow.ts` 增加 `listSkills({ agent_type, doc_id, file_type })`。
- `frontend/src/components/sidebar/ConfigPanel.tsx` 不再只用 `builtinTemplates/localStorage` 生成 Skill 列表；选中文档变化时请求后端。
- 保留本地启用/禁用状态，但以 Skill `name` 为 key 合并后端列表。

### 6.5 Phase 3 测试

覆盖：

- `paths` 匹配完整路径、文件名、扩展名。
- `agent_type` 过滤生效，review-only Skill 不返回给 general/technical。
- 未指定 `agent_type` 且无文档时返回全部 Skill；指定 `agent_type` 时返回该 Agent 可见 Skill。
- `doc_id` 存在时按真实 `file_type/file_path` 过滤。
- `/skills?source=registry&agent_type=review&doc_id=...` 返回过滤列表。
- 前端 API 函数和状态合并逻辑通过 Vitest。

---

## 7. Phase 4：MCP 远程 Skill

暂缓实施。只有在 `MCP_DYNAMIC_SERVER_PLAN.md` 的动态 MCP client、命名空间隔离和 per-step tool refresh 完成后，再做：

- 远程 Skill registry source。
- `mcp__{server}__{skill}` 命名空间。
- 远程 `load_skill` 转发。
- 权限、审批、审计复用 MCP 外部工具治理。

本计划不把 R-SL05 混入 P0/P1，避免本地 Skill 改造被动态 MCP 复杂度拖住。

---

## 8. 文件改动清单

| 文件 | 改动 | Phase |
|---|---|---|
| `skills/doc_search/SKILL.md` | 新增 | 0 |
| `skills/doc_summarize/SKILL.md` | 新增 | 0 |
| `skills/doc_keywords/SKILL.md` | 新增 | 0 |
| `skills/doc_proofread/SKILL.md` | 新增 | 0 |
| `agents/skill_scanner.py` | 新增 registry、catalog、load handler | 0/1 |
| `agents/base.py` | L1 目录注入、str tool result、`load_skill` 规划屏障、kill switch | 1/3 |
| `agents/agent_card.py` | `AgentSkill` 字段和 `to_dict()` 扩展 | 1 |
| `mcp/tool_manager.py` | `load_skill` 白名单、skill_meta 审计摘要、工具结果溢出豁免 | 1 |
| `mcp/tool_manifest.py` | `load_skill` 默认 manifest | 1 |
| `mcp/document_skills.py` | metadata-driven 注册，保留 service handler | 2 |
| `api/main.py` | scan/register 顺序、`/skills` 过滤 | 1/3 |
| `frontend/src/api/docflow.ts` | `listSkills` API | 3 |
| `frontend/src/components/sidebar/ConfigPanel.tsx` | 后端 Skill 列表和文档过滤 | 3 |
| `tests/test_skill_scanner.py` | 新增 | 0 |
| `tests/test_skill_loading.py` | 新增 | 1 |
| `tests/test_function_calling.py` | 更新白名单/manifest 断言 | 1 |
| `tests/test_tool_concurrency.py` | 更新 `load_skill` 规划屏障/批处理断言 | 1 |
| `tests/test_phase3_4.py` | 更新 AgentSkill 兼容断言 | 1 |
| `tests/test_document_list_api.py` 或新增 API 测试 | `/skills` 过滤 | 3 |
| `.env.example` | 增加 Skill Loading 开关和大小限制说明 | 1 |

---

## 9. 风险与处理

| 风险 | 影响 | 处理 |
|---|---|---|
| 工具名从下划线误改为短横线 | API、测试、白名单和 FC 调用回归 | Skill `name` 和目录统一使用现有下划线 |
| `load_skill` 注册但 Agent 看不到 | 两级加载失效 | 同步改白名单、manifest、注入顺序 |
| SKILL.md 被 JSON 转义 | 模型难以读取完整指引 | `_format_tool_result()` 对 str 直出 |
| SKILL.md 被通用 observation 截断 | 模型只看到部分指引 | `load_skill` 字符串结果不走 2000 字符截断，改由 registry 大小上限控制 |
| SKILL.md 被大结果溢出保护替换成 preview/ref | 模型拿不到完整操作指引 | `load_skill/skill_meta` 豁免 `safe_tool_result`，超限在扫描阶段拒绝 |
| 动态 handler 拆分丢失 service 依赖 | 文档工具无法访问 store/kb/LLM | Phase 2 保留 `DocumentSkillService`，handler.py 只用工厂 |
| schema/cache/rerank 在自动注册时丢失 | `/documents/*` 和检索质量回归 | registry 缺省回退 legacy 定义，并测试关键字段 |
| registry 扫描依赖 cwd | Docker/pytest/uvicorn 启动路径不一致 | 用 `agents/skill_scanner.py` 所在路径解析项目根 |
| registry 内容热更新后 ToolManager cache 仍返回旧 SKILL.md | 模型看到 stale 指引 | `load_skill.cache_ttl=0`，只缓存于内存 registry |
| 同轮加载 Skill 后继续执行旧业务工具规划 | 工具调用未按新指引执行 | `load_skill` 作为 ReAct 特殊规划屏障 |
| SKILL.md 过大 | L2 observation 撑爆上下文 | `MAX_SKILL_CONTENT_CHARS` 超限跳过注册 |
| 条件激活拿不到文件类型 | Skill 过滤不准 | Phase 3 明确从 `DocumentStore` 解析 `doc_id` |
| 远程 MCP Skill 提前混入 | P0 范围失控 | R-SL05 暂缓到动态 MCP 完成后 |

---

## 10. 验证命令

实施完成后先跑局部测试：

```powershell
python -m pytest tests/test_skill_scanner.py tests/test_skill_loading.py tests/test_function_calling.py tests/test_tool_concurrency.py tests/test_phase3_4.py tests/test_react_loop.py
```

启动 smoke test：

```powershell
python -m compileall agents mcp api
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

手工/脚本检查：

- `GET /skills` 默认仍返回现有工具统计结构。
- `GET /skills?source=registry` 返回本地 Skill registry。
- `SKILL_LOADING_ENABLED=0` 重启后 system prompt 无 L1 目录，Agent 工具列表无 `load_skill`。
- `SKILL_LOADING_ENABLED=1` 重启后 `general/technical/review` 可见 `load_skill`。

Phase 3 前端改造后再跑：

```powershell
cd frontend
npm test -- --run
```

最终合并前跑全量：

```powershell
python -m pytest
```

上线回退：

```powershell
$env:SKILL_LOADING_ENABLED='0'
# 重启服务
```

不需要数据库迁移、删除 `skills/` 目录或回滚文档工具注册。
