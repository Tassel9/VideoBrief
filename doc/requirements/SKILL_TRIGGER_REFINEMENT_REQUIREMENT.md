# DocFlow Skill 触发机制精修 — 需求规格

日期：2026-06-19

> 文档定位：基于 Skill 触发机制的外部评审反馈（5 维度诊断），定义置信度分档、Prompt 免责声明、语境过滤和观测日志 4 个方向的精修需求。
> 何时阅读：R-SH01~R-SH10 落地后，需要对触发匹配层做精细化调优时阅读。
> 不负责：不展开代码实现步骤；实施方案见 `../plans/SKILL_TRIGGER_REFINEMENT_PLAN.md`。
> 前置依赖：`SKILL_HARDENING_REQUIREMENT.md`（R-SH01~R-SH10）中的 R-SH01（trigger_keywords）和 R-SH02（ActiveSkillContext）已落地。

---

## 1. 评审背景

2026-06-19 对当前 Skill 触发机制的外部评审指出 5 个潜在风险：

| 风险 | 描述 | 当前状态 |
|---|---|---|
| trigger_keywords 漏判/误判 | 纯子串匹配，无语义理解，容易漏掉同义词、误匹配否定语义 | 原始 `match_by_keywords()` 返回二元结果 |
| 推荐标记扭曲 LLM 判断 | system prompt 中"应优先考虑""选择匹配数最多的"鼓励盲目信任推荐 | prompt 未声明推荐仅为系统猜测 |
| 硬过滤条件不完备 | 缺少上下文状态过滤、Skill 间互斥/依赖、用户权限隔离 | 仅有 agent_type + tools + paths |
| 冷启动与维护成本 | keywords 纯手工维护，无反馈闭环，无自动扩充 | 无观测机制 |
| load_skill 多余往返 | 高置信度场景下仍需 LLM 判断，浪费一轮调用 | 已有一个单向 ReAct 规划屏障 |

### 1.1 对照 Codex/OpenAI 设计

Codex 的 Skills 机制无 keyword matching 层——模型仅看 `name + description`，由开发者显式指示"使用 X 技能"或模型自主判断。Design philosophy：把"该不该用"交给开发者/模型，而非框架猜测。

DocFlow 的触发机制在 Codex 之上增加了一个"推荐层"。评审的核心发现是：**推荐层在低置信度时不加区分地打上标记，反而可能误导 LLM**。

### 1.2 本次精修范围

本需求规格**只聚焦触发匹配层的 4 项精修**——不涉及版本管理、审批护栏等已有 R-SH 需求的改动：

| 编号 | 改进 | 目标 |
|---|---|---|
| R-TR01 | 置信度分档 | 将推荐标记从二元升级为高/低两档 |
| R-TR02 | Prompt 免责声明 | 降低推荐信号的"权威感"，让 LLM 保持独立判断 |
| R-TR03 | 语境感知过滤 | ActiveSkillContext 影响 L1 目录展示 |
| R-TR04 | 观测日志闭环 | 记录推荐命中 vs 实际选择的差异 |

---

## 2. 需求列表

### R-TR01：置信度分档匹配

**优先级**：P1

**描述**：`match_by_keywords` 当前返回二元结果（命中/未命中）。升级为三元分档：≥3 个关键词命中 → `[高推荐]`，1-2 个命中 → `[低推荐]`，0 个命中 → 不标记。

**现状态**：`match_by_keywords()` 返回 `list[str]`，所有命中 Skill 在 L1 目录标注 `[推荐]`，不区分置信度。

**验收标准**：

- [ ] 新增 `match_by_keywords_scored(user_input) -> list[tuple[str, int]]`，返回 (name, hit_count)。
- [ ] `list_skill_catalog()` 接受 `matched_scores: dict[str, int]` 替代 `matched_keywords: Iterable[str]`。
- [ ] L1 目录标记规则：`hits >= 3` → `[高推荐]`，`1 <= hits < 3` → `[低推荐]`。
- [ ] 原有 `match_by_keywords()` 保持向后兼容，内部委托到 `match_by_keywords_scored`。

### R-TR02：Prompt 免责声明

**优先级**：P1

**描述**：修改 system prompt 中的 Skill 选择规则，降低推荐标记的权威感，让 LLM 保持独立判断能力。

**现状态**：
```
- 标记 [推荐] 的 Skill 已通过关键词匹配，应优先考虑。
- 若多个 Skill 同时命中，选择关键词匹配数最多的。
```

**验收标准**：

- [ ] 将"应优先考虑"改为"为系统基于关键词的自动猜测，**仅供参考**"。
- [ ] 新增"请结合用户真实意图做最终判断——若推荐不匹配，无视推荐标记即可"。
- [ ] 将"选择匹配数最多的"改为"若多个 Skill 同时被推荐且无法确定，在回复中简要向用户确认意图后再加载"。
- [ ] 新增高/低推荐的含义说明。

### R-TR03：语境感知过滤

**优先级**：P2

**描述**：当已有一个 Skill 通过 `load_skill` 加载后，L1 目录应标注其 `[已加载]` 状态，避免 LLM 重复加载。更复杂的互斥 Skill 过滤留待后续。

**现状态**：`[已加载]` 标记已在 Phase 1 实现，但未完全利用——只做标记，不做过滤。

**验收标准**：

- [x] `list_skill_catalog()` 已接受 `loaded_skills` 参数（Phase 1 实现），本次不做新增。
- [x] `_build_system_prompt()` 已传递 `loaded_skills`（Phase 1 实现），本次不做新增。
- [x] system prompt 中已包含"标记 [已加载] 的 Skill 已在上下文中，无需重复加载"（Phase 2 实现），本次不做新增。
- [ ] 可选增强：当 `active_skill_name` 传入时，将互斥 Skill 从 L1 目录**隐藏**而非标记——此条依赖 Skill 元数据新增 `conflicts_with` 字段，**本次不实施**，仅记录为远期方向。

### R-TR04：观测日志闭环

**优先级**：P2

**描述**：当 LLM 最终加载的 Skill 与推荐结果不一致时，记录日志用于后续优化 trigger_keywords。

**现状态**：无任何观测机制，无法判断推荐质量。

**验收标准**：

- [ ] 新增 `log_skill_selection_observation(user_input, matched_scores, selected_skill)` 函数。
- [ ] 在 `load_skill_handler` 中调用，记录推荐命中与实际选择的差异。
- [ ] 日志分级：推荐未命中但 LLM 选了 → `info`；推荐命中了但 LLM 选了别的 → `info`。
- [ ] 日志不记录完整 user_input（截断至 120 字符），不记录 Skill body 内容。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 核心收益 |
|---|---|---|---|
| R-TR01 | 置信度分档 | P1 | 降低低置信度推荐的误导风险 |
| R-TR02 | Prompt 免责声明 | P1 | LLM 保持独立判断，不盲从推荐 |
| R-TR03 | 语境感知过滤 | P2 | 已加载 Skill 明确标注，减少重复加载 |
| R-TR04 | 观测日志闭环 | P2 | 为后续 keywords 优化提供数据支撑 |

---

## 4. 与其他需求的关系

| 关联需求 | 关系 |
|---|---|
| R-SH01 确定性触发路由 | R-TR01 为 R-SH01 的 `match_by_keywords` 增强版 |
| R-SH02 执行期工具约束 | R-TR03 复用 R-SH02 的 `ActiveSkillContext` |
| R-SH04 执行步骤结构化 | R-TR02 的 prompt 精修与 R-SH04 的执行纪律并列 |

---

## 5. 非目标

- 不引入语义向量匹配（embedding）替代子串匹配——这是下一轮升级，不在本次范围内。
- 不实现 Skill 间互斥/依赖的 `conflicts_with` 字段——留待远期。
- 不实现高置信度自动激活（跳过 LLM 决策）——涉及 ReAct 循环改造，需单独设计。
- 不改变现有 `trigger_keywords` 的字段格式和存储方式。
