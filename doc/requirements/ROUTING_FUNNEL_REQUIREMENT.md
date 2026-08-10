# DocFlow 路由漏斗健壮性提升 — 需求规格

日期：2026-06-20

> 文档定位：基于对 DocFlow 四层路由漏斗（意图识别 → Agent 路由 → 复杂度路由 → Skill 匹配加载）的逐层诊断，定义 7 个健壮性提升需求（R-RF01~R-RF07），覆盖权重自适应、冲突感知投票、路由可扩展、Skill 激活兜底、可见性解耦、统一 Trace 和关键词闭环。
> 何时阅读：需要评估当前多层路由架构的可靠性和可维护性，或规划路由漏斗加固迭代时阅读。
> 不负责：不展开代码实现步骤；实施方案见 `../plans/ROUTING_FUNNEL_PLAN.md`。
> 前置依赖：`SKILL_HARDENING_REQUIREMENT.md`（R-SH01~R-SH10）、`SKILL_TRIGGER_REFINEMENT_REQUIREMENT.md`（R-TR01~R-TR04）。
> 设计参考：Codex（GitHub Copilot）扁平模型驱动架构、OpenAI Assistants API 设计哲学。

---

## 1. 诊断背景

### 1.1 架构总览

DocFlow 当前采用四层漏斗式路由：

```
用户输入
  → [L1] IntentRecognizer（三路融合投票：LLM 70% + Embedding 20% + 关键词 10%）
  → [L2] AgentOrchestrator._route()（意图 → AgentType 静态映射）
  → [L3] ExecutionRouter（两级复杂度评估：规则引擎 + LLM）
  → [L4] Skill Scanner（关键词推荐 + LLM Function Calling 自主决策 load_skill）
```

### 1.2 对照 Codex/OpenAI 设计

| 维度 | Codex（GitHub Copilot） | OpenAI Assistants API | DocFlow 当前 |
|------|--------------------------|-----------------------|-------------|
| 意图分类 | 不做分类，LLM 直接理解 | 不做分类，LLM 直接理解 | 三路融合投票显式分类 |
| Agent 路由 | 单 Agent，无路由 | 单 Assistant，无路由 | 静态映射表 + 降级链 |
| 复杂度预估 | 不做预估，自然 ReAct 步数 | 不做预估 | 规则引擎 + LLM 两级 |
| Skill 加载 | Skill 内容预注入 system prompt | 知识库预注入 | 运行时 `load_skill` 工具按需加载 |
| 核心哲学 | **信任模型，减少中间层** | **信任模型，减少中间层** | **确定性层降本增效 + LLM 兜底** |

**关键发现**：DocFlow 的多层漏斗方向正确（对延迟敏感、成本控制、安全合规场景有价值），但每多一层就多一个可能出错的地方。以下诊断聚焦于"如何在保留多层优势的前提下降低每层的出错概率和出错后果"。

### 1.3 逐层诊断结论

| 层 | 核心风险 | 当前缓解 | 剩余差距 |
|----|---------|---------|---------|
| L1 意图识别 | 权重固定 7:2:1 不适应语料变化；加权投票抹平冲突信号 | `confidence_threshold` 可配置；LLM 失败时自动降级 | 无动态权重调整；低置信度时未触发澄清而是静默兜底 |
| L2 Agent 路由 | 静态映射表不支持新业务意图；降级到 GeneralAgent 后 Skill 可见性受限 | `_collaboration_targets()` 二次关键词检测补偿 | 无运行时路由覆盖；GeneralAgent 无主动转交能力 |
| L3 复杂度路由 | 规则覆盖窄（仅长度/问候语/少数复杂词），不确定时多一次 LLM 调用 | Level 2 LLM 评估为安全网 | 规则未参考 Skill 声明复杂度；`BOUNDED_REACT` 可能过早截断多步 Skill |
| L4 Skill 匹配 | LLM 可能绕过 `load_skill` 直接调工具；推荐标记可能误导 LLM；Skill 间无依赖图 | `log_skill_selection_observation` 监控差异；R-TR01~04 已做置信度分档 | 无 Runtime 自动激活兜底；无 Skill 链式调度 |

---

## 2. 需求列表

### R-RF01：意图识别动态权重与冲突感知投票

**优先级**：P1

**描述**：当前 `_vote()` 方法使用固定权重（LLM 0.7 / Embedding 0.2 / Pattern 0.1），无法根据语料变化、在线/离线状态动态调整。且加权求和抹平了三路给出不同意图时的冲突信号。

**现状态**：

```python
# core/intent_recognizer.py:272
def _vote(self, llm, emb, pat) -> IntentCategory:
    weights = [(llm, 0.7), (emb, 0.2), (pat, 0.1)]  # 硬编码
    scores: Dict[IntentCategory, float] = {}
    for result, w in weights:
        cat  = result.get("intent", IntentCategory.OTHER)
        conf = result.get("confidence", 0.0)
        scores[cat] = scores.get(cat, 0.0) + w * conf
    best = max(scores, key=scores.get)
    return best if scores[best] >= self.threshold else IntentCategory.OTHER
```

**验收标准**：

- [ ] `_vote()` 支持权重配置化（环境变量或配置文件），不再硬编码 7:2:1。
- [ ] 新增冲突检测：当 LLM 和 Pattern 给出不同意图且各自置信度 > 0.6 时，不强行选一个，而是标记为 `AMBIGUOUS`（或置信度减半后返回 `OTHER`）。
- [ ] `IntentResult` 新增 `intent_scores: Dict[str, float]` 字段，透出各路原始得分，供下游决策。
- [ ] 低置信度（`confidence < threshold`）时，Orchestrator 将请求路由到 GeneralAgent 并附加"需澄清意图"的提示，而非静默执行。
- [ ] Embedding 不可用时（DeepSeek 等第三方 API），权重自动重分配为 LLM 0.85 / Pattern 0.15（已实现，保持不变）。

**设计参考**：Codex 不做意图分类，无此问题。但 DocFlow 选择做分类，就应做好降级策略。

---

### R-RF02：路由表可扩展与运行时覆盖

**优先级**：P2

**描述**：`_INTENT_ROUTING` 是代码内静态字典，新业务意图出现时只能改代码重新部署。此外，`_collaboration_targets()` 维护了另一套独立的关键词列表做复合检测，与 Skill 的 `trigger_keywords` 重复且不同步。

**现状态**：

```python
# agents/orchestrator.py:70
_INTENT_ROUTING: Dict[IntentCategory, AgentType] = {
    IntentCategory.TECHNICAL:  AgentType.TECHNICAL,
    IntentCategory.REVIEW:     AgentType.REVIEW,
    IntentCategory.PERMISSION: AgentType.REVIEW,
    IntentCategory.ESCALATION: AgentType.ESCALATION,
    # 其余 → GENERAL（隐式默认，无显式条目）
}
```

**验收标准**：

- [ ] 新增 `intent_routing.json` 或 `intent_routing.yaml` 配置文件，`_INTENT_ROUTING` 从文件加载，支持热重载。
- [ ] 支持 `message_pattern` 字段：允许配置"关键词 → AgentType 覆盖规则"，优先级高于意图分类结果（例：`"费用报销" → REVIEW`）。
- [ ] `_collaboration_targets()` 的关键词列表改为从 Skill 的 `trigger_keywords` 自动聚合，消除重复维护。
- [ ] GeneralAgent 系统 prompt 增加"转交能力"指引：当发现请求超出自身能力范围时，可通过 `escalate` 或调用其他 AgentTool 转交。

---

### R-RF03：复杂度路由参考 Skill 元数据

**优先级**：P2

**描述**：`ExecutionRouter` 的 Level 1 规则仅凭消息长度、问候语、预定义复杂关键词判断，不参考目标 Skill 的声明复杂度。且 Level 2 LLM 调用增加了不必要的延迟和成本。

**现状态**：

```python
# agents/execution_router.py:105
COMPLEX_KEYWORDS = {
    "对比", "差异分析", "评估风险", "跨文档", "综合判断",
    "多个文档", "全面分析", "深度审查", "既要", "又要", "并比较",
}
```

**验收标准**：

- [ ] SKILL.md 新增可选字段 `estimated_complexity: float`（0-1），声明该 Skill 的预计复杂度。
- [ ] `ExecutionRouter._rule_based_assess()` 在用户输入命中 `trigger_keywords` 时，额外参考匹配 Skill 的 `estimated_complexity`。
- [ ] `BOUNDED_REACT` 策略的最大步数从固定值改为 `max(默认值, 匹配 Skill 的 steps 数量 + 2)`，避免多步 Skill 被过早截断。
- [ ] 复杂关键词扩充为语义模板（至少 30 个），覆盖"对比分析""多文档综合""深度审查"等文档处理典型场景。

---

### R-RF04：Skill 高置信自动激活兜底（防 LLM 绕过）

**优先级**：P0

**描述**：这是当前架构中**最严重的风险**。`load_skill` 依赖 LLM 自主决策调用，但 LLM 可能跳过它直接调用可见工具（如 `doc_keywords`），导致 SKILL.md 中的使用方式、注意事项、约束条件全部被绕过。

**现状态**：`load_skill` 注册为可选 MCP 工具，Skill 目录注入 system prompt，但 LLM 无强制调用义务。`log_skill_selection_observation()` 仅记录差异，不干预。

**验收标准**：

- [ ] 新增 `auto_activate_threshold` 配置（默认 3）：当 `match_by_keywords_scored()` 返回 `hits >= threshold` 且最高命中 Skill 的 `user_invocable=true` 时，Runtime **自动将 Skill 内容注入 system prompt**，无需等待 LLM 调用 `load_skill`。
- [ ] 自动激活的 Skill 内容前追加声明 `[系统自动激活] 以下 Skill 因关键词高置信命中自动加载，优先级高于同名工具的直接调用。`
- [ ] 自动激活后，对应 Skill 在 L1 目录中标记 `[已自动激活]`，`load_skill` 工具调用该 Skill 时返回 `"已自动激活，无需重复加载"`。
- [ ] 同时保留低置信度场景下的 `load_skill` 按需加载路径（LLM 自主决策），不改动现有工具签名。

**设计参考**：Codex 将 Skill 内容预注入 system prompt，LLM 必然看到全部指引，无法绕过。DocFlow 的折中方案是"高置信自动注入 + 低置信 LLM 决策"，兼顾 context 节省和兜底保障。

---

### R-RF05：Skill 可见性与 Agent 路由解耦

**优先级**：P2

**描述**：Skill 的 `allowed_agents` 字段直接决定了哪些 Agent 可以看到该 Skill。但意图识别 → Agent 路由的映射可能出错（如用户本意是校对却被路由到 TechnicalAgent），导致正确的 Skill 不可见。Skill 可见性不应完全绑定到 Agent 路由结果。

**现状态**：

```python
# agents/skill_scanner.py
def _entry_visible(entry, *, agent_type, available_tools):
    if agent_type and entry.allowed_agents and agent_type not in entry.allowed_agents:
        return False  # 硬过滤，无例外
```

**验收标准**：

- [ ] `_entry_visible()` 新增 `include_related` 参数：当 `include_related=True` 时，不仅返回当前 Agent 可见的 Skill，也返回相邻 Agent 类型的 Skill（标记为 `[跨域可用]`），供 LLM 判断是否需要转交或加载跨域 Skill。
- [ ] `allowed_agents: ["*"]` 作为通配符支持，表示所有 Agent 可见（向后兼容：未声明 `allowed_agents` 的 Skill 默认视为 `["*"]`）。
- [ ] 当 GeneralAgent 作为降级兜底时，始终可见所有 Skill（`allowed_agents` 对 GeneralAgent 不做过滤），确保降级后能力不丢失。

---

### R-RF06：统一结构化路由 Trace

**优先级**：P1

**描述**：当前各层使用自由格式的 `req.route_trace` 字典记录决策，字段不统一，出问题时难以跨层追溯。需要定义标准化的路由 Trace schema。

**现状态**：`route_trace` 是 `Dict[str, Any]`，各层独立写入（`execution_route`、`model_fallback`、`model_used`、`generation` 等），无 schema 约束。

**验收标准**：

- [ ] 新增 `RouteTrace` dataclass，定义标准字段：
  - `intent_layer`: `{intent, confidence, scores, source, latency_ms}`
  - `agent_route`: `{selected_agent, reason, fallback_from, collaboration_detected}`
  - `complexity_route`: `{strategy, source, score, reason}`
  - `skill_selection`: `{matched_scores, auto_activated, llm_selected, diverged}`
  - `model_route`: `{used, fallback_chain, errors}`
- [ ] 每层在完成决策后调用 `req.route_trace.set_layer(key, data)` 写入标准结构。
- [ ] API 响应中包含 `route_trace` 字段（debug 模式），便于排查。
- [ ] 日志中统一使用 `logger.info("route_trace: %s", trace.to_compact_json())` 格式。

---

### R-RF07：关键词字典在线学习闭环

**优先级**：P3

**描述**：`IntentRecognizer.learn()` 接口已存在但未被任何 feedback loop 调用，`_pattern_recognize()` 的 `patterns` 字典也完全静态。需要接通反馈回路，让系统从路由错误中自动修正。

**现状态**：

```python
# core/intent_recognizer.py:168 — 已实现但未接通
def learn(self, message: str, correct: IntentCategory) -> None:
    tpls = _TEMPLATES.setdefault(correct, [])
    if message not in tpls:
        tpls.append(message)
```

**验收标准**：

- [ ] 当 Critic 审查发现 Agent 回答与用户意图明显不匹配时（置信度 < 0.3），自动调用 `learn(user_message, corrected_intent)`。
- [ ] 当 `log_skill_selection_observation` 连续 N 次（默认 5 次）记录到同一 Skill 的推荐与选择差异时，触发 `trigger_keywords` 的自动调权（降低误触发关键词的权重或增加遗漏关键词）。
- [ ] 新增 `SKILL_KEYWORD_AUTO_TUNE_ENABLED` 环境变量开关（默认关闭），控制是否启用自动调权。
- [ ] 所有自动修正记录到审计日志（不可删除），便于人工回溯和撤销。

---

## 3. 优先级总览

| 优先级 | 编号 | 需求 | 影响范围 | 预计工时 |
|--------|------|------|---------|---------|
| P0 | R-RF04 | Skill 高置信自动激活兜底 | `skill_scanner.py`、`base.py` | 2d |
| P1 | R-RF01 | 动态权重与冲突感知投票 | `intent_recognizer.py` | 1.5d |
| P1 | R-RF06 | 统一结构化路由 Trace | `orchestrator.py`、新增 `route_trace.py` | 1d |
| P2 | R-RF02 | 路由表可扩展与运行时覆盖 | `orchestrator.py`、新增配置文件 | 1.5d |
| P2 | R-RF03 | 复杂度路由参考 Skill 元数据 | `execution_router.py`、`skill_scanner.py` | 1d |
| P2 | R-RF05 | Skill 可见性与 Agent 路由解耦 | `skill_scanner.py`、`orchestrator.py` | 1d |
| P3 | R-RF07 | 关键词字典在线学习闭环 | `intent_recognizer.py`、`critic_agent.py` | 2d |

## 4. 与现有需求的交叉引用

| 本需求 | 关联现有需求 | 关系 |
|--------|-------------|------|
| R-RF04 | R-SH01（确定性触发路由）、R-TR01~04（触发精修） | R-RF04 是 R-SH01 的"自动执行"升级版 |
| R-RF02 | R-SH02（执行期工具约束）、SKILL_LOADING_REQUIREMENT | 扩展路由覆盖能力 |
| R-RF06 | BASELINE_EVAL_AND_TRACE_REQUIREMENT | Trace 标准化是对 Baseline Eval 的补充 |
| R-RF07 | R-TR04（观测日志闭环） | 从"观测"升级为"闭环修正" |
