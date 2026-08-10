# DocFlow Skill 触发机制精修 — 实施方案

日期：2026-06-19

> 文档定位：把 `../requirements/SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md` 中 R-TR01~R-TR04 落到当前仓库的具体改动。
> 关键原则：本次为已有 R-SH01/R-SH02 代码的**精修**，不改架构，不改 API 契约，不改数据库 schema。
> 前置依赖：R-SH01（trigger_keywords + match_by_keywords）✅ 已完成、R-SH02（ActiveSkillContext）✅ 已完成。详见 `SKILL_HARDENING_PLAN.md`。
> 关联文档：`../requirements/SKILL_HARDENING_REQUIREMENT.md`（R-SH01~R-SH10 主需求）、`SKILL_HARDENING_PLAN.md`（Phase 0~5 主计划）。

---

## 1. 实施总览

```text
Step 1: match_by_keywords 置信度分档（R-TR01）
  ├─ 1.1 新增 match_by_keywords_scored() → list[tuple[str, int]]
  ├─ 1.2 原 match_by_keywords() 内部委托到 scored 版
  ├─ 1.3 list_skill_catalog() 接受 matched_scores: dict[str, int]
  └─ 1.4 L1 目录渲染 [高推荐] / [低推荐] 替代 [推荐]

Step 2: Prompt 免责声明（R-TR02）
  ├─ 2.1 base.py 中 Skill 选择规则文本替换
  └─ 2.2 base.py 中调用 match_by_keywords_scored + matched_scores

Step 3: 语境感知过滤（R-TR03）
  └─ 3.1 确认已实现：[已加载] 标记 + 执行纪律（本次不做新增代码）

Step 4: 观测日志闭环（R-TR04）
  ├─ 4.1 新增 log_skill_selection_observation()
  └─ 4.2 load_skill_handler 中调用观测日志
```

---

## 2. 文件改动清单

| 文件 | 改动 | Step |
|---|---|---|
| `agents/skill_scanner.py` | 新增 `match_by_keywords_scored`、`log_skill_selection_observation`；修改 `list_skill_catalog` 接受 `matched_scores`、`active_skill_name`；修改 `load_skill_handler` 调用观测日志 | 1, 4 |
| `agents/base.py` | 修改 `_build_system_prompt` 中的 Skill 选择规则文本；修改调用 `match_by_keywords_scored` + 传入 `matched_scores` | 2 |
| `doc/requirements/SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md` | **新建** | — |
| `doc/plans/SKILL_TRIGGER_REFINEMENT_PLAN.md` | **新建（本文档）** | — |

---

## 3. Step 1：置信度分档（R-TR01）

### 3.1 新增 `match_by_keywords_scored()`

**文件**：`agents/skill_scanner.py`，在 `match_by_keywords` 函数后追加：

```python
def match_by_keywords_scored(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> list[tuple[str, int]]:
    """R-TR01: 返回 (name, hit_count) 列表，按命中数降序。

    置信度分档：
        hits >= 3  → 高推荐（强信号）
        hits 1-2   → 低推荐（弱信号，仅供参考）
        hits == 0  → 不标记
    """
    if not user_input:
        return []
    user_lower = user_input.lower()
    scored: list[tuple[str, int]] = []
    for entry in _filtered_entries(
        agent_type=agent_type, available_tools=available_tools, current_paths=None
    ):
        if not entry.trigger_keywords:
            continue
        hits = sum(1 for kw in entry.trigger_keywords if kw.lower() in user_lower)
        if hits > 0:
            scored.append((entry.name, hits))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored
```

### 3.2 原 `match_by_keywords` 委托

**文件**：`agents/skill_scanner.py`，修改现有函数：

```python
def match_by_keywords(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> list[str]:
    """向后兼容：返回匹配的 Skill name 列表。"""
    scored = match_by_keywords_scored(
        user_input, agent_type=agent_type, available_tools=available_tools
    )
    return [name for name, _ in scored]
```

### 3.3 `list_skill_catalog` 签名更新

**文件**：`agents/skill_scanner.py`

将 `matched_keywords: Iterable[str] | None = None` 改为 `matched_scores: dict[str, int] | None = None`。
新增 `active_skill_name: str | None = None` 参数。

渲染逻辑：

```python
# 置信度分档标记
hit_count = matched_scores.get(entry.name, 0) if matched_scores else 0
if hit_count >= 3:
    line += " [高推荐]"
elif hit_count >= 1:
    line += " [低推荐]"
if loaded_set and entry.name in loaded_set:
    line += " [已加载]"
```

---

## 4. Step 2：Prompt 免责声明（R-TR02）

### 4.1 替换规则文本

**文件**：`agents/base.py`，`_build_system_prompt()` 中

**旧文本**：
```text
## Skill 选择规则
- 标记 [推荐] 的 Skill 已通过关键词匹配，应优先考虑。
- 若多个 Skill 同时命中，选择关键词匹配数最多的。
- 若匹配数相同或无法确定，在回复中简要向用户确认意图后再加载。
- 标记 [已加载] 的 Skill 已在上下文中，无需重复加载。
```

**新文本**：
```text
## Skill 选择规则
- 标记 [高推荐]/[低推荐] 为系统基于关键词的自动猜测，**仅供参考**。
- 请结合用户真实意图做最终判断——若推荐不匹配，无视推荐标记即可。
- [高推荐] 表示多个关键词命中，置信度较高；[低推荐] 表示个别关键词命中，置信度较低。
- 若多个 Skill 同时被推荐且无法确定，在回复中简要向用户确认意图后再加载。
- 标记 [已加载] 的 Skill 已在上下文中，无需重复加载。
```

### 4.2 调用端更新

**文件**：`agents/base.py`，`_build_system_prompt()` 中调用 `match_by_keywords` 的部分

**旧代码**：
```python
from agents.skill_scanner import match_by_keywords

matched = match_by_keywords(
    user_input,
    agent_type=self.agent_type.value,
    available_tools=tool_names,
)

catalog = list_skill_catalog(
    agent_type=self.agent_type.value,
    available_tools=tool_names,
    current_paths=skill_paths,
    matched_keywords=matched,
    loaded_skills=loaded,
)
```

**新代码**：
```python
from agents.skill_scanner import match_by_keywords_scored

scored = match_by_keywords_scored(
    user_input,
    agent_type=self.agent_type.value,
    available_tools=tool_names,
)
matched_scores = {name: count for name, count in scored}

catalog = list_skill_catalog(
    agent_type=self.agent_type.value,
    available_tools=tool_names,
    current_paths=skill_paths,
    matched_scores=matched_scores,
    loaded_skills=loaded,
)
```

---

## 5. Step 3：语境感知过滤（R-TR03）

本 Step **不新增代码**。确认 Phase 1/2 已实现的功能正确运转：

| 功能 | 实现文件 | 状态 |
|---|---|---|
| `[已加载]` 标记 | `skill_scanner.py:list_skill_catalog()` | ✅ Phase 1 已实现 |
| `loaded_skills` 传入 | `base.py:_build_system_prompt()` | ✅ Phase 1 已实现 |
| "无需重复加载"提示 | `base.py` Skill 选择规则 | ✅ Phase 2 已实现 |

远期方向（本次不实施）：`conflicts_with` 字段用于互斥 Skill 过滤。

---

## 6. Step 4：观测日志闭环（R-TR04）

### 6.1 新增观测函数

**文件**：`agents/skill_scanner.py`，在模块末尾追加：

```python
def log_skill_selection_observation(
    user_input: str,
    matched_scores: dict[str, int],
    selected_skill: str | None,
) -> None:
    """R-TR04 观测点: 记录推荐命中与实际选择的差异。

    调用时机：load_skill_handler 中，LLM 决定加载哪个 Skill 之后。
    """
    if not selected_skill:
        return
    top_match = max(matched_scores, key=matched_scores.get, default=None) if matched_scores else None
    top_score = matched_scores.get(top_match, 0) if top_match else 0
    if selected_skill != top_match and top_match is not None:
        logger.info(
            "skill_selection_divergence input='%s' top_match=%s(%d) selected=%s",
            user_input[:120], top_match, top_score, selected_skill,
        )
    elif selected_skill and top_match is None:
        logger.info(
            "skill_selection_no_keyword_match input='%s' selected=%s",
            user_input[:120], selected_skill,
        )
```

### 6.2 在 `load_skill_handler` 中调用

**文件**：`agents/skill_scanner.py`，修改 `load_skill_handler`：

```python
async def load_skill_handler(params: dict[str, Any], context: Any) -> str:
    context = context or {}
    name = str(params.get("name") or "")
    user_input = str((context or {}).get("user_input") or "")
    matched_scores = (context or {}).get("_matched_scores") or {}

    # R-TR04: 观测日志
    log_skill_selection_observation(user_input, matched_scores, name)

    return load_skill(
        name,
        agent_type=str(context.get("agent_type") or "") or None,
        available_tools=context.get("available_tools"),
        mode=str(params.get("mode") or "core"),
    )
```

---

## 7. 上线控制

### 7.1 回退路径

所有改动均为已有函数签名的小幅扩展 + prompt 文本替换。回退方式：
- `git revert` 单次 commit 即可
- 不涉及环境变量变更
- 不涉及数据库 schema

### 7.2 测试门禁

```text
python -m compileall agents
python -m pytest tests/test_skill_loading.py tests/test_function_calling.py tests/test_tool_concurrency.py tests/test_react_loop.py -q
```

新增测试（可选，非阻塞）：
- `test_match_by_keywords_scored_returns_scores`
- `test_match_by_keywords_scored_tiers`
- `test_list_skill_catalog_renders_confidence_tiers`
