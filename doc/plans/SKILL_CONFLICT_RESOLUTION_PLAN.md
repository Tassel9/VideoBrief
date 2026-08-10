# DocFlow Skill 冲突仲裁 — 实施方案

日期：2026-06-20

> 文档定位：把 `../requirements/SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md` 中 R-CR01~R-CR05 落到当前仓库的具体改动。
> 关键原则：本次为已有 Skill 匹配层的**增强**，不改架构（保持关键词 + LLM 两级），不改 API 契约，不新增持久化存储。
> 前置依赖：R-SH01（trigger_keywords）✅ 已完成、R-SH02（ActiveSkillContext）✅ 已完成、R-TR01（置信度分档）✅ 已完成。
> 关联文档：`SKILL_HARDENING_PLAN.md`（Phase 0~5 主计划）、`SKILL_TRIGGER_REFINEMENT_PLAN.md`（R-TR01~R-TR04）。

---

## 1. 实施总览

```text
Phase 1 (P1): 显式优先级 + 平局目录标记
  ├─ Step 1: SkillEntry 新增 priority + conflicts_with 字段定义（R-CR01, R-CR03 字段部分）
  ├─ Step 2: 排序链升级 —— hits → priority → 字母序（R-CR01）
  └─ Step 3: catalog 平局标记（R-CR04 P1 部分）

Phase 2 (P2): 语义仲裁 + 互斥落地 + 日志闭环
  ├─ Step 4: Category 语义匹配度 + 排序链再升级（R-CR02）
  ├─ Step 5: Skill 互斥声明落地 —— 对称校验 + catalog 互斥标记 + load_skill 互斥阻断（R-CR03, R-CR04 P2 部分）
  └─ Step 6: 仲裁日志闭环（R-CR05）
```

---

## 2. 文件改动清单

| 文件 | 改动 | Phase | R-编号 |
|---|---|---|---|
| `agents/skill_scanner.py` | `SkillEntry` 新增 `priority`、`conflicts_with`；排序链升级；新增 `_category_match_score()`；新增 `log_tie_break_decision()`；`list_skill_catalog()` 追加冲突标记 | 1+2 | CR01~CR05 |
| `agents/base.py` | `_build_system_prompt()` 中 Skill 选择规则追加平局提示（P1）+ 互斥提示（P2）；`load_skill` handler 追加互斥校验（P2） | 1+2 | CR03, CR04 |
| `skills/*/SKILL.md` | 各 Skill 的 YAML frontmatter 追加 `priority` 和 `conflicts_with`（按需渐进配置） | 1+2 | CR01, CR03 |
| `doc/requirements/SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md` | **新建** | — | — |
| `doc/plans/SKILL_CONFLICT_RESOLUTION_PLAN.md` | **新建（本文档）** | — | — |

---

## 3. Phase 1 (P1)：显式优先级 + 平局目录标记

### 3.1 Step 1：SkillEntry 新增 priority + conflicts_with 字段定义（R-CR01, R-CR03 字段部分）

**文件**：`agents/skill_scanner.py`

在 `SkillEntry` dataclass 中新增字段：

```python
@dataclass
class SkillEntry:
    # ... 现有字段 ...
    priority: int = 0              # R-CR01: 显式优先级，数值越大越优先，默认 0
    conflicts_with: list[str] = field(default_factory=list)  # R-CR03: 互斥 Skill 列表
```

在 `_KNOWN_FIELDS` 中追加：

```python
_KNOWN_FIELDS = {
    # ... 现有字段 ...
    "priority",
    "conflicts_with",
}
```

在 `_read_skill_file()` 中追加类型解析：`priority = int(data.get("priority", 0))`，`conflicts_with = _string_list(data.get("conflicts_with"))`。

### 3.2 Step 2：排序链升级（R-CR01）

**文件**：`agents/skill_scanner.py`

修改 `match_by_keywords_scored()` 的排序逻辑，从单一的 `hits desc` 升级为多级排序。

> **Phase 设计说明**：Phase 1 排序链为 `hits desc → priority desc → name asc`。`_category_match_score()` 在 Phase 2 Step 4 中定义后，排序链再升级为 `hits desc → priority desc → category_match desc → name asc`。这样 Phase 1 可独立部署，Phase 2 无缝追加。

```python
def match_by_keywords_scored(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> list[tuple[str, int]]:
    # ... 现有命中统计逻辑不变 ...

    # R-CR01 (Phase 1): 多级排序 —— hits desc → priority desc → name asc
    # R-CR02 (Phase 2): 在 priority 和 name 之间插入 _category_match_score
    scored.sort(key=lambda x: (
        -x[1],                                          # hits 降序
        -_get_skill_priority(x[0]),                     # priority 降序
        # TODO Phase 2: -_category_match_score(user_input, x[0]),  # category 匹配度降序
        x[0],                                           # name 字母序（确定性兜底）
    ))
    return scored


def _get_skill_priority(name: str) -> int:
    """R-CR01: 获取 Skill 的显式优先级，未设置默认为 0。"""
    entry = SKILL_REGISTRY.get(name)
    return entry.priority if entry else 0
```

**关键设计决策**：排序链最后一级保留 `name` 字母序作为确定性兜底——确保同一输入每次结果一致，方便调试和测试。Phase 2 的 category 匹配度插入在 priority 和字母序之间，不破坏确定性兜底。

### 3.3 Step 3：catalog 平局标记（R-CR04 P1 部分）

**文件**：`agents/skill_scanner.py`

> **Phase 设计说明**：Phase 1 只做平局标记。互斥标记（依赖 R-CR03 `conflicts_with`）在 Phase 2 Step 5 中追加。

修改 `list_skill_catalog()`，对平局低推荐 Skill 追加提示：

```python
def list_skill_catalog(
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
    current_paths: Iterable[str] | None = None,
    matched_scores: dict[str, int] | None = None,
    loaded_skills: Iterable[str] | None = None,
) -> str:
    # ... 现有逻辑 ...

    scores = matched_scores or {}
    lines = []
    for entry in entries:
        line = f"- {entry.name}: {desc}"
        # ... 现有标记逻辑 ...

        # R-CR04 P1: 平局低推荐提示（Phase 1 生效）
        same_score_skills = [
            e.name for e in entries
            if e.name != entry.name
            and scores.get(e.name, 0) == scores.get(entry.name, 0)
            and 1 <= scores.get(entry.name, 0) < 3
        ]
        if same_score_skills:
            peers = "、".join(same_score_skills)
            line += f" [匹配度与 {peers} 相同，请根据用户意图选择其一]"

        # R-CR04 P2: 互斥标记（Phase 2 生效，依赖 R-CR03 conflicts_with）
        if entry.conflicts_with:
            conflicts_in_catalog = [
                c for c in entry.conflicts_with
                if any(e.name == c for e in entries)
            ]
            if conflicts_in_catalog:
                line += f" [冲突: 与 {', '.join(conflicts_in_catalog)} 互斥，请选择其一]"

        lines.append(line)
    return "\n".join(lines)
```

**文件**：`agents/base.py`

修改 `_build_system_prompt()` 中的 Skill 选择规则文本：

```text
# Phase 1 追加（本次 Step 3 生效）：
- 若多个 Skill 标记为 [匹配度相同]，请根据用户实际意图只加载最相关的那一个。
- 可以先加载最可能的 Skill 执行，若结果不符合预期再卸载并加载另一个。

# Phase 2 追加（Step 5 生效，依赖 conflicts_with 落地）：
- 若两个 Skill 标记为 [冲突: 互斥]，请勿同时加载，选择一个即可。
```

---

## 4. Phase 2 (P2)：语义仲裁 + 互斥声明 + 日志闭环

### 4.1 Step 4：Category 语义匹配度 + 排序链再升级（R-CR02）

**文件**：`agents/skill_scanner.py`

新增模块级 category 动词映射表和评分函数。部署后需将 Step 2 中排序链的 `TODO` 行取消注释，将第三级从注释切换为 `-_category_match_score(user_input, x[0])`：

```python
# Step 2 中的排序链升级为（移除 TODO 注释）：
scored.sort(key=lambda x: (
    -x[1],
    -_get_skill_priority(x[0]),
    -_category_match_score(user_input, x[0]),  # ← 取消 TODO 注释
    x[0],
))
```

```python
# R-CR02: category → 特征动词映射（可通过环境变量覆盖）
_CATEGORY_VERB_MAP: dict[str, list[str]] = {
    "document":  ["生成", "创建", "写", "导出", "输出", "文档", "报告"],
    "review":    ["审校", "检查", "校对", "审核", "修订", "批改"],
    "search":    ["搜索", "查找", "检索", "找", "查询"],
    "summary":   ["总结", "摘要", "概括", "归纳", "概述"],
    "meta":      [],  # 元工具类 Skill，无特征动词
}

# 环境变量覆盖：SKILL_CATEGORY_VERB_MAP={"document":["生成","写"],"review":["审校"]}
def _load_category_verb_map() -> dict[str, list[str]]:
    env_val = os.getenv("SKILL_CATEGORY_VERB_MAP", "")
    if not env_val:
        return _CATEGORY_VERB_MAP
    try:
        custom = json.loads(env_val)
        return {k: v for k, v in custom.items() if isinstance(v, list)}
    except (json.JSONDecodeError, TypeError):
        logger.warning("failed to parse SKILL_CATEGORY_VERB_MAP, using defaults")
        return _CATEGORY_VERB_MAP


def _category_match_score(user_input: str, skill_name: str) -> int:
    """R-CR02: 返回用户输入与该 Skill category 的动词命中数。"""
    entry = SKILL_REGISTRY.get(skill_name)
    if not entry or not entry.category:
        return 0
    verb_map = _load_category_verb_map()
    verbs = verb_map.get(entry.category, [])
    if not verbs:
        return 0
    user_lower = user_input.lower()
    return sum(1 for v in verbs if v.lower() in user_lower)
```

**SKILL_CATEGORY_VERB_MAP 环境变量格式**（供热更新）：

```bash
SKILL_CATEGORY_VERB_MAP={"document":["生成","创建","写","导出"],"review":["审校","检查","校对"],"summary":["总结","摘要","概括"]}
```

### 4.2 Step 5：Skill 互斥声明落地（R-CR03 + R-CR04 P2 部分）

#### 5a. 对称校验（放在 `scan_skills()` 末尾，而非 `_read_skill_file()` 中）

**文件**：`agents/skill_scanner.py`

> **设计决策**：对称校验不在 `_read_skill_file()` 中逐文件执行——扫描 A 时 B 可能尚未注册，`SKILL_REGISTRY.get("B")` 返回 None 导致漏检。正确做法是在 `scan_skills()` 完成全量扫描后统一遍历校验。

```python
def scan_skills(skills_dir=None) -> dict[str, SkillEntry]:
    # ... 现有扫描逻辑（内置 + 自定义双根目录）...
    
    SKILL_REGISTRY.clear()
    SKILL_REGISTRY.update(new_registry)
    
    # R-CR03: 全量扫描后统一对称校验
    _validate_conflict_symmetry()
    
    logger.info(...)
    return SKILL_REGISTRY


def _validate_conflict_symmetry() -> None:
    """R-CR03: 校验 conflicts_with 双向对称性，不对称时日志告警。"""
    for name, entry in SKILL_REGISTRY.items():
        for other_name in entry.conflicts_with:
            other = SKILL_REGISTRY.get(other_name)
            if other is None:
                logger.warning(
                    "skill conflict target not found: %s -> %s", name, other_name
                )
            elif name not in other.conflicts_with:
                logger.warning(
                    "skill conflict asymmetry: %s declares conflict with %s but not vice versa",
                    name, other_name,
                )
```

#### 5b. Catalog 互斥标记 + system prompt 互斥提示（R-CR04 P2 部分）

Step 3 中已在 `list_skill_catalog()` 预留了 `# R-CR04 P2: 互斥标记` 代码块（Phase 1 部署时因为 `conflicts_with` 为空列表不触发逻辑），Phase 2 中为 Skill 配置了 `conflicts_with` 后自动生效，无需额外改动。

Step 3 仅部署了 Phase 1 的 prompt 文本。Phase 2 本步骤需在 `_build_system_prompt()` 的 Skill 选择规则中**追加**一行：`"- 若两个 Skill 标记为 [冲突: 互斥]，请勿同时加载，选择一个即可。"`（不是取消注释，是新增字符串拼接）。

**文件**：`agents/base.py`

在 `load_skill` 工具 handler 中追加互斥校验（第 1163 行附近，现有 `active.is_active` 检查之后）：

```python
# 现有：检查是否已有活跃 Skill
if active and active.is_active:
    if active.skill_name == skill_name:
        # 重复加载，拒绝
        ...
    else:
        # R-CR03: 检查互斥关系
        current_entry = get_skill(active.skill_name)
        new_entry = get_skill(skill_name)
        if current_entry and new_entry:
            if (skill_name in current_entry.conflicts_with or
                active.skill_name in new_entry.conflicts_with):
                observation = (
                    f"Skill '{skill_name}' 与当前活跃 Skill '{active.skill_name}' 互斥。"
                    f"请先调用 unload_skill 卸载当前 Skill。"
                )
                # 返回 block observation
                ...
                continue
        
        # 现有：非互斥的一般覆盖保护
        observation = (
            f"当前已有活跃 Skill '{active.skill_name}'。"
            f"请先调用 unload_skill 卸载它，再加载新 Skill '{skill_name}'。"
        )
```

**各 SKILL.md 配置示例**（渐进式按需追加）：

```yaml
# skills/doc_proofread/SKILL.md
---
name: doc_proofread
priority: 10
conflicts_with: [doc_summarize, document_generation]
# ... 其他不变 ...
---

# skills/doc_summarize/SKILL.md
---
name: doc_summarize
priority: 10
conflicts_with: [doc_proofread, document_generation]
# ... 其他不变 ...
---

# skills/document_generation/SKILL.md
---
name: document_generation
priority: 20
conflicts_with: [doc_proofread, doc_summarize]
# ... 其他不变 ...
---
```

`document_generation` 的 priority=20 高于其他两个的 priority=10——当三个 Skill 同时命中平局时，生成优先于审校和总结。

### 4.3 Step 6：仲裁日志闭环（R-CR05）

**文件**：`agents/skill_scanner.py`

在 `should_auto_activate()` 被调用时记录平局场景（`match_by_keywords_scored` 保持纯函数，不在此处加日志）：

```python
def log_tie_break_decision(
    user_input: str,
    candidates: list[tuple[str, int]],  # [(name, hits), ...]
    winner: str | None,
    dimensions: dict[str, Any],
) -> None:
    """R-CR05: 记录平局仲裁的决策路径。

    仅当日志级别为 INFO 且 candidates 中存在平局时写入。
    """
    if len(candidates) < 2:
        return
    top_hits = candidates[0][1]
    tied = [name for name, hits in candidates if hits == top_hits]
    if len(tied) < 2:
        return
    logger.info(
        "skill_tie_break user_input='%s' tied_skills=%s tie_break=%s winner=%s",
        user_input[:200],
        tied,
        json.dumps(dimensions, ensure_ascii=False),
        winner,
    )
```

在 `should_auto_activate()` 中集成：

```python
def should_auto_activate(...) -> SkillEntry | None:
    scored = match_by_keywords_scored(...)
    if not scored:
        return None
    
    # R-CR05: 平局日志
    log_tie_break_decision(
        user_input,
        scored,
        winner=scored[0][0],
        dimensions={
            "top_hits": scored[0][1],
            "tied_count": sum(1 for _, h in scored if h == scored[0][1]),
            "tie_break_method": "priority_then_category_then_alphabetical",
        },
    )
    
    # ... 现有逻辑不变 ...
```

---

## 5. 测试要点

| 场景 | 预期行为 | Phase | R-编号 |
|---|---|---|---|
| 两个 Skill 同分、同 priority | 字母序兜底，结果确定且可复现 | P1 | CR01 |
| `doc_generation`(priority=20) 和 `doc_proofread`(priority=10) 平局 | `doc_generation` 优先 | P1 | CR01 |
| 平局低推荐 Skill（2 分）→ catalog 标记 | 两者均标 `[匹配度与 XX 相同，请根据用户意图选择其一]` | P1 | CR04 |
| 用户说"生成"→ `doc_generation` 加 1 分 category match | `doc_generation` 在平局时通过 category 胜出 | P2 | CR02 |
| `doc_proofread` 声明 conflicts_with `doc_summarize` → catalog 标记 | 两者均标 `[冲突: 与 XX 互斥，请选择其一]` | P2 | CR03, CR04 |
| LLM 试图加载与当前活跃 Skill 互斥的 Skill | 拒绝加载，返回互斥原因 | P2 | CR03 |
| 平局低推荐 + catalog 含平局标记 | LLM 只加载一个 Skill | P1 | CR04 |
| 3 个 Skill 平局 → 日志记录 | 日志记录 tied_skills 和 tie_break 维度 | P2 | CR05 |
| `conflicts_with` 声明不对称（A→B 但 B↛A） | `scan_skills()` 末尾告警，不阻断 | P2 | CR03 |

---

## 6. 向后兼容性

- **未配置 priority 的 Skill**：默认 `priority=0`，排序行为与当前一致（字母序兜底）。
- **未配置 conflicts_with 的 Skill**：默认为空列表，无互斥标记和校验，行为不变。
- **未设置 SKILL_CATEGORY_VERB_MAP**：Phase 1 不使用 category 匹配，Phase 2 使用内置默认映射表。
- **排序链最后一级保留字母序**：任何平局都有确定性结果，方便回归测试。
- **Phase 1 和 Phase 2 可独立部署**：Phase 1 排序链中 `_category_match_score` 以 TODO 注释预留，Phase 2 取消注释即可激活，无需回滚 Phase 1。

---

## 7. 实施顺序建议

1. **Step 1**（字段定义，~1h）：`SkillEntry` 新增 `priority` + `conflicts_with`，`_KNOWN_FIELDS` 追加，`_read_skill_file()` 中追加类型解析。
2. **Step 2**（排序链升级，~1h）：`match_by_keywords_scored` 从 `hits` 升级为 `hits → priority → 字母序`，category 以 TODO 预留。
3. **Step 3**（平局标记，~1h）：`list_skill_catalog()` 追加平局提示，`_build_system_prompt()` 追加平局选择规则。
4. **——以上 Phase 1 完成，可独立部署——**
5. **Step 4**（category 匹配度，~1h）：新增 `_category_match_score()` + `_CATEGORY_VERB_MAP`，取消 Step 2 排序链中的 TODO 注释。
6. **Step 5**（互斥落地，~1.5h）：`scan_skills()` 末尾追加 `_validate_conflict_symmetry()`；`load_skill` handler 追加互斥阻断；激活 catalog 互斥标记和 prompt 互斥提示。
7. **Step 6**（日志闭环，~0.5h）：新增 `log_tie_break_decision()`，集成到 `should_auto_activate()`。
