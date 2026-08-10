# DocFlow Skill 冲突仲裁 — 需求规格

日期：2026-06-20

> 文档定位：定义多 Skill 命中冲突场景下的仲裁需求，覆盖平局 tie-breaking、互斥声明、语义二次仲裁和目录冲突标记。
> 何时阅读：Skill 匹配层（R-SH01/R-TR01）落地后，需要对多 Skill 同时命中的冲突处理做精细化增强时阅读。
> 不负责：不展开代码实现步骤；实施方案见 `../plans/SKILL_CONFLICT_RESOLUTION_PLAN.md`。
> 前置依赖：`SKILL_HARDENING_REQUIREMENT.md`（R-SH01 trigger_keywords、R-SH02 ActiveSkillContext）、`SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md`（R-TR01 置信度分档）已落地。

---

## 1. 问题背景

### 1.1 场景复现

用户输入模糊时，系统可能同时命中多个 Skill：

> "帮我看看这份合同"

| Skill | 命中关键词 | 命中数 |
|---|---|---|
| `doc_proofread` | 看看、合同 | 2 |
| `doc_summarize` | 看看、合同 | 2 |
| `document_generation` | 合同 | 1 |

`doc_proofread` 和 `doc_summarize` 平局 2 分。用户真实意图可能是审校，也可能是总结，但系统无法区分。

### 1.2 当前状态

| 机制 | 现状 | 不足 |
|---|---|---|
| 自动激活 `should_auto_activate()` | 取 `scored[0]`，平局时依赖 Python 稳定排序 → 隐式依赖文件系统字母序 | 无显式 tie-breaking 规则，优先级不可控不可解释 |
| 运行时 `ActiveSkillContext` | 单例互斥锁，第二个 `load_skill` 被 block 并返回明确错误 | ✅ 防止同时激活，但 LLM 调用被浪费一轮 |
| 加载上限 `MAX_LOADED_SKILLS_PER_SESSION` | 累计 10 次锁死 | ✅ 防死循环 |
| catalog 展示 | 平局 Skill 均标注 `[低推荐]`，无冲突标记 | LLM 不知道两个 Skill 互斥，可能同时调两个 `load_skill` |
| Skill 间关系声明 | 无 | 无法声明"我与 X 互斥"或"我优先级高于 Y" |

### 1.3 核心问题

不是"会不会两个 Skill 同时生效"——现有互斥锁已经确保不会。真正的问题是：

1. **平局时无显式优先级**：依赖文件系统字母序，不可控不可解释，且与用户语义无关。
2. **LLM 可能浪费调用**：低命中平局时 LLM 收到两个 `[低推荐]`，可能同时调两个 `load_skill`，第二个必然被 block，白白消耗一轮 ReAct。
3. **无互斥声明**：两个互斥 Skill 的定义里没有任何互相感知的机制，冲突全靠运行时 block，而非匹配层预防。

---

## 2. 需求列表

### R-CR01：显式 Tie-Breaking 优先级

**优先级**：P1

**描述**：当多个 Skill 关键词命中数相同时，引入可配置的 tie-breaking 规则，替代当前隐式的文件系统字母序。

**验收标准**：

- [ ] `SkillEntry` 新增 `priority: int = 0` 字段，数值越大优先级越高，平局时按 priority 降序排列。
- [ ] 若 priority 也平局，回退到字母序（Phase 1）。Phase 2 升级后在 priority 和字母序之间插入 category 匹配度仲裁（见 R-CR02）。
- [ ] `should_auto_activate()` 和 `match_by_keywords_scored()` 的排序逻辑统一使用新规则。
- [ ] 向后兼容：未设置 priority 的 Skill 默认为 0，行为不变。

### R-CR02：Category 语义匹配度仲裁

**优先级**：P2

**描述**：当 priority tie-breaking 仍平局时，引入 category 与用户输入的语义匹配度作为二次仲裁。例如用户消息中含"生成/创建/写"→ 优先 `category=document`；含"审校/检查/校对"→ 优先 `category=review`。

**验收标准**：

- [ ] `SkillEntry` 的 `category` 字段定义 category 与特征动词的映射表（可配置）。
- [ ] 新增 `_category_match_score(user_input, skill_name) -> int`，内部根据 skill_name 查 `SkillEntry.category` 后计算 category 动词命中数。
- [ ] tie-breaking 排序链：`hits desc → priority desc → category_match_score desc → 字母序`。
- [ ] category 映射表通过环境变量或配置文件可热更新，无需改代码。

### R-CR03：Skill 互斥声明

**优先级**：P2

**描述**：Skill 定义中支持 `conflicts_with` 字段，显式声明与其他 Skill 的互斥关系。匹配层在构建 catalog 时标记互斥关系，LLM 决策时可见冲突信息。

**验收标准**：

- [ ] `SkillEntry` 新增 `conflicts_with: list[str]` 字段（Phase 1 定义字段结构，Phase 2 落地校验和 catalog 标记），声明与该 Skill 互斥的其他 Skill 名称。
- [ ] `list_skill_catalog()` 在互斥 Skill 条目后追加 `[冲突: 与 XX 互斥，请选择其一]` 标记（Phase 2 生效）。
- [ ] `load_skill` 工具执行前校验：若当前活跃 Skill 与新 Skill 互斥，拒绝加载并返回冲突原因（校验逻辑放在 `base.py` 的 ReAct 循环中，而非 `load_skill_handler` 内，因为需要访问 `self._active_skill_ctx`）。
- [ ] 互斥关系对称校验：`scan_skills()` 完成全量扫描后统一校验——A 声明与 B 互斥但 B 未声明与 A 互斥时日志告警。**注意：不在 `_read_skill_file()` 中逐文件校验，因为扫描 A 时 B 可能尚未注册，会误报警。**

### R-CR04：目录冲突标记

**优先级**：P1（平局标记）/ P2（互斥标记）

**描述**：在注入 system prompt 的 Skill catalog 中，对高竞争关系（P1：平局低推荐）和互斥关系（P2：conflicts_with）的 Skill 进行视觉标记，降低 LLM 同时选择两个冲突 Skill 的概率。P1 只处理平局标记，互斥标记得等 P2 的 conflicts_with 字段落地后追加。

**验收标准**：

- [ ] P1：平局低推荐 Skill 之间追加提示："匹配度与 {skill_list} 相同，请根据用户意图选择其中一个"。
- [ ] P2：catalog 中互斥 Skill 条目追加 `[冲突: 与 XX 互斥，请选择其一]` 标记（依赖 R-CR03 conflicts_with 字段落地）。
- [ ] P2：system prompt 的 Skill 选择规则文本中新增"若两个 Skill 标记为互斥，请勿同时加载"。

### R-CR05：仲裁日志闭环

**优先级**：P2

**描述**：记录平局仲裁的决策路径，用于后续优化 tie-breaking 规则和 category 映射表。

**验收标准**：

- [ ] 新增 `log_tie_break_decision()`，记录平局 Skill 列表、各维度得分、最终选择和选择原因。
- [ ] 日志包含 `user_input`、`tied_skills`、`tie_break_dimensions`（hits/priority/category）、`winner`。
- [ ] 与现有 `log_skill_selection_observation()` 整合，不引入新的日志格式。

---

## 3. 非目标（明确排除）

- **不引入新的持久化存储**：priority、conflicts_with 均通过 SKILL.md frontmatter 配置，不新增数据库表。
- **不引入 embedding 相似度匹配**：保持当前关键词 + LLM 语义的两级架构，不增加向量检索路径。
- **不改变单 Skill 激活锁的互斥语义**：`ActiveSkillContext` 的单例设计保持不变，仅增强匹配层的冲突预防。
- **不引入自动 Skill 编排/编排**：不自动决定 Skill A 执行完后自动激活 Skill B，串行编排仍由 LLM 或用户显式触发。

---

## 4. 依赖关系

```
SKILL_HARDENING_REQUIREMENT.md (R-SH01, R-SH02)
  └─ SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md (R-TR01~R-TR04)
       └─ SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md (R-CR01~R-CR05)  ← 本文档
```

---

## 5. 风险与权衡

| 风险 | 缓解 |
|---|---|
| priority 字段引入后需人工维护，冷启动成本高 | 默认值 0 保证向后兼容，逐步为高频 Skill 配置 |
| category 映射表可能随业务增长而臃肿 | 限制映射表大小（≤20 条），超限时 category 仲裁自动跳过 |
| 互斥声明不对称导致运行时行为不一致 | R-CR03 要求对称校验 + 日志告警 |
