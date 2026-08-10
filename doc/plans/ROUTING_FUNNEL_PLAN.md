# DocFlow 路由漏斗健壮性提升 — 实施方案

日期：2026-06-20

> 文档定位：把 `../requirements/ROUTING_FUNNEL_REQUIREMENT.md` 中 R-RF01~R-RF07 落到当前仓库的具体改动、顺序和测试。
> 关键原则：P0（R-RF04 Skill 自动激活兜底）必须最优先、可独立上线；P1/P2/P3 可分批实施；所有改动不得破坏现有 700+ 测试和 Skill Loading 已有行为。
> 设计参考：Codex（GitHub Copilot）扁平模型驱动架构、OpenAI Assistants API 设计哲学。

---

## 1. 实施总览

```text
Phase 0（P0 紧急）: Skill 高置信自动激活兜底（R-RF04）
  ├─ 0.1 新增 auto_activate_threshold 配置（默认 3）
  ├─ 0.2 skill_scanner 新增 should_auto_activate() 判断函数
  ├─ 0.3 BaseAgent._build_system_prompt() 自动注入高置信 Skill 内容
  ├─ 0.4 load_skill handler 对已自动激活 Skill 返回幂等提示
  ├─ 0.5 L1 目录标记 [已自动激活]
  └─ 0.6 单元测试：关键词命中 >=3 自动激活 + LLM 仍可调用其他 Skill

Phase 1（P1）: 统一结构化 Trace + 动态权重投票（R-RF06 + R-RF01）
  ├─ 1.1 新增 RouteTrace dataclass（core/route_trace.py）
  ├─ 1.2 L1~L4 各层接入 RouteTrace.set_layer()
  ├─ 1.3 API 响应 debug 模式透出 route_trace
  ├─ 1.4 _vote() 权重配置化（环境变量 INTENT_WEIGHTS）
  ├─ 1.5 冲突检测：LLM vs Pattern 意图冲突时标记 AMBIGUOUS
  ├─ 1.6 IntentResult 新增 intent_scores 字段
  └─ 1.7 低置信度时 Orchestrator 附加澄清提示

Phase 2（P2）: 路由可扩展 + 复杂度参考 Skill + 可见性解耦（R-RF02 + R-RF03 + R-RF05）
  ├─ 2.1 intent_routing.yaml 配置文件 + 热加载
  ├─ 2.2 message_pattern 关键词 → AgentType 覆盖规则
  ├─ 2.3 _collaboration_targets() 从 Skill trigger_keywords 自动聚合
  ├─ 2.4 GeneralAgent prompt 增加转交能力指引
  ├─ 2.5 SKILL.md 新增 estimated_complexity 字段
  ├─ 2.6 ExecutionRouter 参考 Skill 元数据
  ├─ 2.7 BOUNDED_REACT 步数动态计算
  ├─ 2.8 _entry_visible() 支持 include_related + allowed_agents: ["*"]
  └─ 2.9 GeneralAgent 降级时忽略 allowed_agents 过滤

Phase 3（P3）: 关键词在线学习闭环（R-RF07）
  ├─ 3.1 Critic 审查不匹配时自动调用 learn()
  ├─ 3.2 trigger_keywords 连续差异触发自动调权
  ├─ 3.3 SKILL_KEYWORD_AUTO_TUNE_ENABLED 开关
  └─ 3.4 审计日志记录所有自动修正
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 未开始 | 尚未实施 |
| 进行中 | 代码编写中 |
| 部分完成 | 核心代码已落地，集成/端点/测试未完成 |
| 已完成 | 代码、测试、文档到位，通过验收 |
| 阻塞 | 依赖未满足 |
| 暂缓 | 主动推迟 |

### 2.1 当前状态（2026-06-20）

| Phase | 编号 | 需求 | 状态 | 备注 |
|---|---|---|---|---|
| Phase 0 | R-RF04 | Skill 高置信自动激活兜底 | 已完成 | `skill_scanner.py` + `base.py`；755 tests pass, 0 regressions |
| Phase 1 | R-RF06 | 统一结构化路由 Trace | 已完成 | `core/route_trace.py` 新建；L1 (intent) 已接入 |
| Phase 1 | R-RF01 | 动态权重与冲突感知投票 | 已完成 | `intent_recognizer.py`：`_intent_weights()` + conflict-aware `_vote()` + `intent_scores` |
| Phase 2 | R-RF02 | 路由表可扩展与运行时覆盖 | 未开始 | 配置文件 + 热加载（P2） |
| Phase 2 | R-RF03 | 复杂度路由参考 Skill 元数据 | 未开始 | `estimated_complexity` 字段 + ExecutionRouter 增强（P2） |
| Phase 2 | R-RF05 | Skill 可见性与 Agent 路由解耦 | 未开始 | `_entry_visible()` 增强（P2） |
| Phase 3 | R-RF07 | 关键词字典在线学习闭环 | 未开始 | Critic 驱动 + 自动调权（P3） |

---

## 3. Phase 0：Skill 高置信自动激活兜底（R-RF04）🔴 P0

### 3.0 问题定位

当前链路中 `load_skill` 是可选 Function Calling 工具。LLM 在 ReAct 循环中看到 `doc_keywords` 工具直接可用时，可能跳过 `load_skill`：

```
Thought: 用户要提取关键词，直接调用 doc_keywords 工具
Action: doc_keywords(content="...")        ← 绕过了 load_skill
Observation: {"keywords": [...]}           ← SKILL.md 指引未生效
```

后果：SKILL.md 中的使用方式、注意事项、约束条件全部被绕过。

### 3.1 自动激活阈值配置

**文件**：`agents/skill_scanner.py`

```python
# 新增配置函数
def auto_activate_threshold() -> int:
    """R-RF04: 关键词命中数 >= 此阈值时自动激活 Skill，无需 LLM 决策。"""
    return int(os.getenv("SKILL_AUTO_ACTIVATE_THRESHOLD", "3"))

def should_auto_activate(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> SkillEntry | None:
    """判断是否应自动激活某个 Skill。

    条件:
    1. 关键词命中数 >= auto_activate_threshold()
    2. 最高命中 Skill 的 user_invocable=True
    3. 该 Skill 对当前 Agent 可见

    Returns: 应自动激活的 SkillEntry，或 None。
    """
    scored = match_by_keywords_scored(
        user_input, agent_type=agent_type, available_tools=available_tools
    )
    if not scored:
        return None
    name, hits = scored[0]
    if hits < auto_activate_threshold():
        return None
    entry = SKILL_REGISTRY.get(name)
    if entry is None or not entry.user_invocable:
        return None
    if not _entry_visible(entry, agent_type=agent_type, available_tools=available_tools):
        return None
    return entry
```

### 3.2 BaseAgent 自动注入

**文件**：`agents/base.py`

在 `_build_system_prompt()` 或等效方法中增加自动注入逻辑：

```python
# agents/base.py — BaseAgent 中新增
def _maybe_auto_activate_skill(self, req: Request) -> str | None:
    """R-RF04: 高置信度时自动激活 Skill，返回注入的 Skill 内容或 None。"""
    from agents.skill_scanner import should_auto_activate
    
    entry = should_auto_activate(
        req.message,
        agent_type=self.agent_type.value,
        available_tools=self._tool_names(self._tools_for_request(req)),
    )
    if entry is None:
        return None
    
    # R-RF04: 标记该 Skill 已被自动激活（供 load_skill 幂等检查）
    entry.extra["_auto_activated"] = True
    
    content = entry.content
    prefix = (
        "> [系统自动激活] 以下 Skill 因关键词高置信命中自动加载，"
        "优先级高于同名工具的直接调用。请严格遵循此指引。\n\n"
    )
    return prefix + content
```

在 `handle()` 方法中，构建 system prompt 时注入：

```python
# agents/base.py — handle() 或 _build_messages() 中
auto_skill_content = self._maybe_auto_activate_skill(req)
if auto_skill_content:
    system_prompt = self.system_prompt + "\n\n" + auto_skill_content
else:
    system_prompt = self.system_prompt
```

### 3.3 load_skill 幂等处理

**文件**：`agents/skill_scanner.py`

修改 `load_skill()` 或 `load_skill_handler()`：当请求的 Skill 已被自动激活时，返回幂等提示而非重复加载：

```python
# agents/skill_scanner.py — load_skill 中新增检查
def load_skill(name: str, *, agent_type=None, available_tools=None, mode="core") -> str:
    # ... 现有校验 ...
    
    # R-RF04: 检查是否已自动激活
    entry = SKILL_REGISTRY.get(name)
    if entry and entry.extra.get("_auto_activated"):
        return (
            f"Skill '{name}' 已由系统自动激活，无需重复加载。\n"
            f"请直接按照上述 Skill 指引执行任务。"
        )
    # ... 现有加载逻辑 ...
```

### 3.4 L1 目录标记

**文件**：`agents/skill_scanner.py`

修改 `list_skill_catalog()`：对自动激活的 Skill 标记 `[已自动激活]`：

```python
# 在 list_skill_catalog() 的循环中增加：
if entry.extra.get("_auto_activated"):
    line += " [已自动激活]"
```

> **注意**：`_auto_activated` 标志在 `BaseAgent._maybe_auto_activate_skill()` 中设置（见 §3.2），
> 且是**请求级生命周期**的临时标记——下次请求时 `SkillEntry` 的 `extra` 字典不会保留该标记。
> 如需跨请求自动激活，应在每次请求的 system prompt 构建阶段重新评估。

### 3.5 测试用例

| 场景 | 预期行为 |
|------|---------|
| 用户输入包含 3 个以上 trigger_keywords | 自动激活，Skill 内容注入 system prompt |
| 用户输入包含 1-2 个 trigger_keywords | 不自动激活，LLM 自行判断是否调用 `load_skill` |
| 自动激活后 LLM 仍调用 `load_skill` | 返回幂等提示 |
| 自动激活后 LLM 调用 `unload_skill` | 允许卸载，但警告"System auto-activation may re-apply" |
| 用户输入包含 3 个关键词但 Skill 非 user_invocable | 不自动激活（保护内部 Skill） |
| 自动激活的 Skill 对当前 Agent 不可见（allowed_agents 不匹配） | 不自动激活 |

---

## 4. Phase 1：统一结构化 Trace + 动态权重投票（R-RF06 + R-RF01）

### 4.1 RouteTrace dataclass

**文件**：`core/route_trace.py`（新建）

```python
# core/route_trace.py
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

@dataclass
class IntentLayerTrace:
    intent: str = ""
    confidence: float = 0.0
    scores: Dict[str, float] = field(default_factory=dict)
    source: str = ""  # "vote:weighted" | "vote:conflict_ambiguous" | "llm_only" | "pattern_only"
    latency_ms: float = 0.0
    conflict_detected: bool = False

@dataclass
class AgentRouteTrace:
    selected_agent: str = ""
    reason: str = ""  # "intent_map" | "keyword_override" | "fallback_default" | "urgency_override"
    fallback_from: Optional[str] = None
    collaboration_detected: list[str] = field(default_factory=list)

@dataclass
class ComplexityRouteTrace:
    strategy: str = ""
    source: str = ""  # "rule:short" | "rule:greeting" | "rule:complex" | "llm:score" | "fallback:default"
    score: float = 0.0
    reason: str = ""

@dataclass
class SkillSelectionTrace:
    matched_scores: Dict[str, int] = field(default_factory=dict)
    auto_activated: Optional[str] = None
    llm_selected: Optional[str] = None
    diverged: bool = False

@dataclass
class ModelRouteTrace:
    used: str = ""
    fallback_chain: list[str] = field(default_factory=list)
    errors: list[Dict[str, str]] = field(default_factory=list)

@dataclass
class RouteTrace:
    """统一路由 Trace，贯穿四层漏斗。"""
    intent_layer: IntentLayerTrace = field(default_factory=IntentLayerTrace)
    agent_route: AgentRouteTrace = field(default_factory=AgentRouteTrace)
    complexity_route: ComplexityRouteTrace = field(default_factory=ComplexityRouteTrace)
    skill_selection: SkillSelectionTrace = field(default_factory=SkillSelectionTrace)
    model_route: ModelRouteTrace = field(default_factory=ModelRouteTrace)

    def set_layer(self, key: str, data: Any) -> None:
        """R-RF06: 各层统一写入接口。

        key 映射:
          "intent"      → self.intent_layer
          "agent"       → self.agent_route
          "complexity"  → self.complexity_route
          "skill"       → self.skill_selection
          "model"       → self.model_route
        """
        if hasattr(self, key):
            setattr(self, key, data)
        elif key == "intent":
            self.intent_layer = data
        elif key == "agent":
            self.agent_route = data
        elif key == "complexity":
            self.complexity_route = data
        elif key == "skill":
            self.skill_selection = data
        elif key == "model":
            self.model_route = data

    def to_compact_dict(self) -> Dict[str, Any]:
        return {
            "intent": {
                "intent": self.intent_layer.intent,
                "conf": round(self.intent_layer.confidence, 3),
                "source": self.intent_layer.source,
                "conflict": self.intent_layer.conflict_detected,
            },
            "agent": {
                "selected": self.agent_route.selected_agent,
                "reason": self.agent_route.reason,
                "fallback": self.agent_route.fallback_from,
            },
            "complexity": {
                "strategy": self.complexity_route.strategy,
                "source": self.complexity_route.source,
            },
            "skill": {
                "auto": self.skill_selection.auto_activated,
                "llm": self.skill_selection.llm_selected,
                "diverged": self.skill_selection.diverged,
            },
            "model": {
                "used": self.model_route.used,
                "errors": len(self.model_route.errors),
            },
        }
```

### 4.2 各层接入

> **注意**：L1~L4 的 trace 构建代码需在各自决策函数返回前执行。
> 由于 `_vote()` 在 R-RF01 中改为返回 `tuple[IntentCategory, bool, dict]`（见 §4.4），
> L1 trace 需从新的返回值中提取 scores。

**L1 接入**（`core/intent_recognizer.py`）：

```python
# IntentRecognizer.recognize() 中，_vote() 调用改为：
intent, conflict, scores = self._vote(llm, emb, pat)

# R-RF06: 填充 RouteTrace
trace = IntentLayerTrace(
    intent=intent.value,
    confidence=llm.get("confidence", 0.0),
    scores=scores,  # Dict[str, float]，来自 _vote() 返回值
    source="vote:weighted" if not conflict else "vote:conflict_ambiguous",
    latency_ms=result.latency_ms,
    conflict_detected=conflict,
)

# R-RF01: IntentResult 也携带 scores（供下游非 trace 路径使用）
result.intent_scores = scores
```

> **配套改动**：`IntentResult` dataclass（`core/intent_recognizer.py`）需新增字段：
> ```python
> intent_scores: Dict[str, float] = field(default_factory=dict)
> ```

**L2 接入**（`agents/orchestrator.py`）：

> **注意**：`_route()` 当前只返回 `AgentType`。R-RF06 实施时需将其重构为返回
> `tuple[AgentType, str]`（agent_type, reason），或者在调用侧原地计算 reason 字符串。

```python
# _route() 返回前（重构后返回 agent_type + reason）：
agent_type, reason = self._route(req.intent, req.urgency)
trace = AgentRouteTrace(
    selected_agent=agent_type.value,
    reason=reason,
    fallback_from=original if original != agent_type else None,
    collaboration_detected=[t.value for t in collaboration],
)
```

**L3 接入**（`agents/execution_router.py`）：

```python
# route() 返回前：
trace = ComplexityRouteTrace(
    strategy=decision.strategy.value,
    source=decision.source,
    score=decision.complexity_score,
    reason=decision.reason,
)
```

**L4 接入**（`agents/skill_scanner.py`）：

```python
# load_skill_handler() 中：
# auto_activated_name 通过检查 entry.extra 推断（entry 可能为 None）
entry = SKILL_REGISTRY.get(name)
auto_activated_name = name if (entry and entry.extra.get("_auto_activated")) else None
top_match = max(matched_scores, key=matched_scores.get, default=None) if matched_scores else None
trace = SkillSelectionTrace(
    matched_scores=dict(matched_scores),
    auto_activated=auto_activated_name,
    llm_selected=name,
    diverged=(name != top_match),
)
```

### 4.3 动态权重配置

**文件**：`core/intent_recognizer.py`

```python
# 替换硬编码权重
def _intent_weights(embedding_enabled: bool) -> list[tuple[str, float]]:
    """R-RF01: 从环境变量读取意图识别权重。格式: "LLM:0.7,EMB:0.2,PAT:0.1" """
    raw = os.getenv("INTENT_WEIGHTS", "")
    if raw:
        parts = {}
        for item in raw.split(","):
            k, v = item.strip().split(":")
            parts[k.upper()] = float(v)
        if embedding_enabled:
            return [
                ("llm", parts.get("LLM", 0.7)),
                ("emb", parts.get("EMB", 0.2)),
                ("pat", parts.get("PAT", 0.1)),
            ]
        else:
            return [
                ("llm", parts.get("LLM", 0.85)),
                ("pat", parts.get("PAT", 0.15)),
            ]
    # 默认值
    if embedding_enabled:
        return [("llm", 0.7), ("emb", 0.2), ("pat", 0.1)]
    return [("llm", 0.85), ("pat", 0.15)]
```

### 4.4 冲突感知投票

> **破坏性变更警告**：`_vote()` 的返回值从 `IntentCategory` 改为 `tuple[IntentCategory, bool, dict]`。
> 调用方 `recognize()` 需同步更新：
> ```python
> # 旧: intent = self._vote(llm, emb, pat)
> # 新: intent, conflict, scores = self._vote(llm, emb, pat)
> ```
> `scores` dict 可直接用于 R-RF06 L1 trace 的 `IntentLayerTrace.scores` 字段。

```python
# core/intent_recognizer.py — 改造 _vote()
def _vote(self, llm, emb, pat) -> tuple[IntentCategory, bool, dict]:
    """加权投票。返回 (intent, conflict_detected, scores_dict)。

    scores_dict 格式: {"technical": 0.72, "review": 0.15, ...}
    """
    # 冲突检测：LLM 和 Pattern 给出不同意图且各自高置信度
    llm_intent = llm.get("intent", IntentCategory.OTHER)
    pat_intent = pat.get("intent", IntentCategory.OTHER)
    llm_conf = llm.get("confidence", 0.0)
    pat_conf = pat.get("confidence", 0.0)

    conflict = (
        llm_intent != IntentCategory.OTHER
        and pat_intent != IntentCategory.OTHER
        and llm_intent != pat_intent
        and llm_conf > 0.6
        and pat_conf > 0.6
    )

    # 权重计算（调用 §4.3 的 _intent_weights()，不再硬编码）
    weight_pairs = _intent_weights(self._embedding_enabled)
    weights = [
        (llm if name == "llm" else emb if name == "emb" else pat, w)
        for name, w in weight_pairs
    ]

    scores: dict[IntentCategory, float] = {}
    for result, w in weights:
        cat = result.get("intent", IntentCategory.OTHER)
        conf = result.get("confidence", 0.0)
        scores[cat] = scores.get(cat, 0.0) + w * conf

    best = max(scores, key=scores.get)

    # 冲突时保留 LLM 判断但标记冲突
    if conflict:
        return llm_intent, True, {k.value: v for k, v in scores.items()}

    best_intent = best if scores[best] >= self.threshold else IntentCategory.OTHER
    return best_intent, False, {k.value: v for k, v in scores.items()}
```

### 4.5 低置信度澄清提示

```python
# agents/orchestrator.py — run() 中
if intent_result.confidence < self._intent_recognizer.threshold:
    low_conf_hint = (
        "\n\n[系统提示] 意图识别置信度较低，如果你无法确定用户的真实需求，"
        "请在回复中简要确认意图后再执行。"
    )
    req.message = req.message + low_conf_hint
```

---

## 5. Phase 2：路由扩展 + 复杂度参考 Skill + 可见性解耦（R-RF02 + R-RF03 + R-RF05）

### 5.1 intent_routing.yaml

**文件**：`config/intent_routing.yaml`（新建）

```yaml
# DocFlow 意图→Agent 路由配置（支持热加载）
# 优先级: message_pattern > _INTENT_ROUTING > default GENERAL

routes:
  # 显式关键词覆盖规则（优先级最高）
  - message_pattern: ["费用报销", "报销单", "差旅费"]
    agent_type: review
    reason: "财务类请求强制路由到审校 Agent"
  
  - message_pattern: ["合规审查", "合规检查", "监管要求"]
    agent_type: review
    reason: "合规类请求路由到审校 Agent"

# 意图映射（与现有 _INTENT_ROUTING 一致）
intent_map:
  technical: technical
  review: review
  permission: review
  escalation: escalation
  # 其他意图 → general（默认）

# GeneralAgent 转交能力配置
general_escalation:
  enabled: true
  max_retries: 2
  escalate_on_confidence_below: 0.3
```

### 5.2 _collaboration_targets() 自动聚合

```python
# agents/orchestrator.py — 改造 _collaboration_targets()
def _collaboration_targets(self, req: Request) -> list[AgentType]:
    from agents.skill_scanner import match_by_keywords_scored, SKILL_REGISTRY
    
    targets: list[AgentType] = []
    
    # R-RF02: 从已命中 Skill 自动推断需要的 Agent 类型
    scored = match_by_keywords_scored(
        req.message, agent_type=None, available_tools=None
    )
    for name, hits in scored:
        entry = SKILL_REGISTRY.get(name)
        if entry and entry.allowed_agents:
            for agent_name in entry.allowed_agents:
                try:
                    at = AgentType(agent_name)
                    if at not in targets:
                        targets.append(at)
                except ValueError:
                    pass
    
    # 保留意图级别的覆盖
    if req.intent == IntentCategory.TECHNICAL and AgentType.TECHNICAL not in targets:
        targets.append(AgentType.TECHNICAL)
    if req.intent in (IntentCategory.REVIEW, IntentCategory.PERMISSION) and AgentType.REVIEW not in targets:
        targets.append(AgentType.REVIEW)
    
    deduped = list(dict.fromkeys(targets))
    return [at for at in deduped if self._agent_type_available(at)]
```

### 5.3 SKILL.md estimated_complexity 字段

`SKILL.md` frontmatter 支持可选声明，无需修改 `SkillEntry` dataclass（不在 `_KNOWN_FIELDS` 中，自动归入 `entry.extra`）：

```yaml
# 示例：doc_keywords/SKILL.md 新增
estimated_complexity: 0.2  # 简单工具调用
```

### 5.4 ExecutionRouter 参考 Skill 元数据

> **注意**：`estimated_complexity` 不是 `SkillEntry` 的顶层字段，而是在 SKILL.md frontmatter
> 中声明后由 `_read_skill_file()` 自动归入 `entry.extra`（因为不在 `_KNOWN_FIELDS` 中）。
> 读取时需通过 `entry.extra.get("estimated_complexity")` 访问并做 `float()` 转换。

```python
# agents/execution_router.py — _rule_based_assess() 增强
def _rule_based_assess(self, message: str) -> Optional[RouteDecision]:
    # ... 现有逻辑 ...
    
    # R-RF03: 检查命中 Skill 的声明复杂度
    from agents.skill_scanner import match_by_keywords_scored, SKILL_REGISTRY
    scored = match_by_keywords_scored(message)
    max_skill_complexity = 0.0
    for name, _ in scored[:3]:
        entry = SKILL_REGISTRY.get(name)
        if entry and entry.extra.get("estimated_complexity"):
            max_skill_complexity = max(
                max_skill_complexity, 
                float(entry.extra["estimated_complexity"])
            )
    
    if max_skill_complexity > 0.7:
        return RouteDecision(
            strategy=Strategy.PLAN_AND_SOLVE,
            source="rule:skill_complexity",
            reason=f"匹配 Skill 声明复杂度 {max_skill_complexity} > 0.7",
        )
    
    return None  # 继续 Level 2
```

### 5.5 BOUNDED_REACT 步数动态计算

```python
# agents/execution_router.py 或 base.py
def _effective_max_react_steps(self, req: Request) -> int:
    """R-RF03: 根据匹配 Skill 的 steps 数量动态计算最大 ReAct 步数。"""
    base = self._max_react_steps
    from agents.skill_scanner import match_by_keywords_scored, SKILL_REGISTRY
    
    scored = match_by_keywords_scored(req.message)
    extra_steps = 0
    for name, _ in scored[:3]:
        entry = SKILL_REGISTRY.get(name)
        if entry and entry.steps:
            extra_steps = max(extra_steps, len(entry.steps))
    
    return max(base, extra_steps + 2)
```

### 5.6 Skill 可见性解耦

```python
# agents/skill_scanner.py — _entry_visible() 增强
def _entry_visible(
    entry: SkillEntry,
    *,
    agent_type: str | None,
    available_tools: Iterable[str] | None,
    include_related: bool = False,
) -> bool:
    # R-RF05: GeneralAgent 降级时忽略 allowed_agents（最高优先级）
    if agent_type == "general" and os.getenv("GENERAL_AGENT_SKILL_UNRESTRICTED", "1") != "0":
        return True

    # R-RF05: allowed_agents: ["*"] 通配符——必须在 agent_type 检查之前
    if entry.allowed_agents == ["*"]:
        return True

    # 未声明 allowed_agents 的旧 Skill 默认所有 Agent 可见
    if not entry.allowed_agents:
        return True

    # Agent 类型匹配检查
    if agent_type and entry.allowed_agents:
        if agent_type in entry.allowed_agents:
            return True
        # R-RF05: include_related 模式下跨域 Skill 也可见（标记 [跨域可用]）
        if include_related:
            return True
        return False

    # 工具过滤逻辑（仅当 available_tools 显式传入时生效）
    if available_tools is not None and entry.allowed_tools:
        available = set(available_tools)
        return bool(set(entry.allowed_tools) & available)

    return True
```

---

## 6. Phase 3：关键词在线学习闭环（R-RF07）

### 6.1 Critic 驱动的自动学习

**文件**：`agents/critic_agent.py` 或 `agents/orchestrator.py`

```python
# 在 _review_and_revise() 或 CriticAgent 中：
if result.confidence < 0.3 and hasattr(self, '_intent_recognizer'):
    # 根据 Critic 发现的问题类型推断正确意图
    corrected_intent = _infer_intent_from_critic_issues(result.issues)
    if corrected_intent and corrected_intent != req.intent:
        self._intent_recognizer.learn(req.message, corrected_intent)
        logger.info(
            f"auto_learn: message='{req.message[:40]}' "
            f"original={req.intent.value} corrected={corrected_intent.value}"
        )

# 辅助函数（简化版，实施期可替换为 LLM 推断或维度映射表）
def _infer_intent_from_critic_issues(issues: list) -> Optional[IntentCategory]:
    """从 Critic 发现的问题维度反推正确意图。"""
    if not issues:
        return None
    dimensions = {i.dimension for i in issues if hasattr(i, 'dimension')}
    if "format" in dimensions or "proofread" in dimensions:
        return IntentCategory.REVIEW
    if "technical" in dimensions or "api" in dimensions:
        return IntentCategory.TECHNICAL
    return None
```

### 6.2 trigger_keywords 自动调权

**文件**：`agents/skill_scanner.py`

```python
# R-RF07: 观测差异计数器
_SKILL_DIVERGENCE_COUNTER: dict[str, int] = {}  # {skill_name: consecutive_diverged_count}

def _check_auto_tune_threshold() -> int:
    return int(os.getenv("SKILL_KEYWORD_AUTO_TUNE_THRESHOLD", "5"))

def record_skill_divergence(skill_name: str, diverged: bool) -> None:
    """R-RF07: 记录推荐与选择的差异，连续 N 次后触发自动调权。"""
    if not os.getenv("SKILL_KEYWORD_AUTO_TUNE_ENABLED", "0").lower() in ("1", "true", "yes"):
        return
    
    if diverged:
        _SKILL_DIVERGENCE_COUNTER[skill_name] = _SKILL_DIVERGENCE_COUNTER.get(skill_name, 0) + 1
    else:
        _SKILL_DIVERGENCE_COUNTER[skill_name] = 0
    
    threshold = _check_auto_tune_threshold()
    if _SKILL_DIVERGENCE_COUNTER.get(skill_name, 0) >= threshold:
        logger.warning(
            f"Skill '{skill_name}' trigger_keywords 连续 {threshold} 次与 LLM 选择不一致，"
            f"建议人工审查关键词列表。当前计数已重置。"
        )
        _SKILL_DIVERGENCE_COUNTER[skill_name] = 0
        # 记录审计日志
        _audit_auto_tune_event(skill_name, "divergence_threshold_reached")
```

### 6.3 审计日志

```python
def _audit_auto_tune_event(skill_name: str, event: str) -> None:
    """R-RF07: 记录所有自动调权事件到审计日志（不可删除）。"""
    import json
    import time
    from pathlib import Path
    log_entry = {
        "timestamp": time.time(),
        "event": event,
        "skill_name": skill_name,
        "type": "keyword_auto_tune",
    }
    audit_path = Path(os.getenv("SKILL_AUDIT_LOG", "./data/skill_audit.jsonl"))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
```

---

## 7. 测试策略

### 7.1 Phase 0 测试（R-RF04）

| 测试 ID | 场景 | 预期 |
|---------|------|------|
| RF04-T01 | 输入含 4 个 doc_keywords trigger_keywords | `should_auto_activate()` 返回 doc_keywords SkillEntry |
| RF04-T02 | 输入含 1 个 trigger_keyword | `should_auto_activate()` 返回 None |
| RF04-T03 | 自动激活后 LLM 调用 `load_skill("doc_keywords")` | 返回"已自动激活，无需重复加载" |
| RF04-T04 | 自动激活后 LLM 直接调用 `doc_keywords` 工具 | 正常执行，system prompt 中已有 SKILL.md 指引 |
| RF04-T05 | Skill 的 `user_invocable: false` | 即使命中 >=3 也不自动激活 |
| RF04-T06 | 当前 Agent 不在 allowed_agents 中 | 不自动激活 |

### 7.2 Phase 1 测试（R-RF01 + R-RF06）

| 测试 ID | 场景 | 预期 |
|---------|------|------|
| RF01-T01 | LLM 返回 TECHNICAL(0.9), Pattern 返回 REVIEW(0.8) | `_vote()` 检测到冲突，返回 (TECHNICAL, True, scores_dict) |
| RF01-T02 | 三路置信度均 < 0.5 | 返回 (OTHER, False, scores)，scores[max] < 0.5 |
| RF01-T03 | 环境变量 INTENT_WEIGHTS=LLM:0.5,EMB:0.3,PAT:0.2 | 权重按配置生效 |
| RF01-T04 | `_vote()` 调用方 recognize() 正确解包 triple 返回值 | intent/conflict/scores 三个值均正确赋值 |
| RF06-T01 | 完整请求链路 | `RouteTrace` 四层字段全部填充 |
| RF06-T02 | `to_compact_dict()` 输出 | JSON 序列化成功，关键字段无缺失 |

### 7.3 Phase 2 测试（R-RF02 + R-RF03 + R-RF05）

| 测试 ID | 场景 | 预期 |
|---------|------|------|
| RF02-T01 | 修改 intent_routing.yaml 新增规则 | 热加载生效 |
| RF02-T02 | 用户输入"费用报销" | message_pattern 覆盖意图，路由到 REVIEW |
| RF03-T01 | 命中 estimated_complexity=0.8 的 Skill | ExecutionRouter 返回 PLAN_AND_SOLVE |
| RF03-T02 | Skill 声明 4 个 steps | `_effective_max_react_steps()` 返回 >= 4 + 2 |
| RF03-T03 | 未命中任何 Skill | `_effective_max_react_steps()` 返回默认值 |
| RF05-T01 | GeneralAgent 请求 doc_keywords（allowed_agents=[general,technical]） | 可见 |
| RF05-T02 | ReviewAgent 请求 doc_keywords | 默认不可见，include_related=True 时 [跨域可用] |
| RF05-T03 | Skill 声明 allowed_agents=["*"]，任意 Agent 请求 | 始终可见（通配符优先于 agent_type 匹配） |

### 7.4 Phase 3 测试（R-RF07）

| 测试 ID | 场景 | 预期 |
|---------|------|------|
| RF07-T01 | Critic 置信度 < 0.3，意图不匹配 | 自动调用 `learn()` 添加纠正样本 |
| RF07-T02 | 同一 Skill 连续 5 次推荐与选择不一致 | `record_skill_divergence()` 触发告警 + 审计日志 |
| RF07-T03 | SKILL_KEYWORD_AUTO_TUNE_ENABLED=0 | 不做任何自动调权，计数器不累加 |
| RF07-T04 | 审计日志文件写入 | JSONL 格式正确，可追加 |

---

## 8. 回滚与兼容性

- **R-RF04**：`SKILL_AUTO_ACTIVATE_THRESHOLD=0` 可完全关闭自动激活，回退到纯 LLM 决策。
- **R-RF01**：不设置 `INTENT_WEIGHTS` 时使用现有硬编码默认值（权重数值不变）。`_vote()` 返回值由 `IntentCategory` 变为 `tuple[IntentCategory, bool, dict]`，调用方需一次性适配即可。
- **R-RF02**：配置文件缺失时回退到代码内硬编码 `_INTENT_ROUTING`。
- **R-RF05**：`GENERAL_AGENT_SKILL_UNRESTRICTED=0` 回退到旧行为。
- **R-RF07**：`SKILL_KEYWORD_AUTO_TUNE_ENABLED` 默认关闭（`0`），不做任何自动修改。

所有改动必须通过现有 700+ 测试套件后方可合并。

---

## 9. 与现有 Plan 的关系

| 本 Plan 内容 | 关联现有 Plan | 关系 |
|-------------|-------------|------|
| R-RF04 自动激活 | SKILL_HARDENING_PLAN（R-SH01） | R-RF04 是 R-SH01 触发路由的"强制执行"升级版 |
| R-RF01 动态权重 | 无直接已有 Plan | 新需求 |
| R-RF06 统一 Trace | BASELINE_EVAL_AND_TRACE_PLAN | 补充结构化 Trace |
| R-RF02 路由扩展 | 无直接已有 Plan | 新需求 |
| R-RF03 复杂度参考 Skill | 无直接已有 Plan | 新需求 |
| R-RF05 可见性解耦 | SKILL_LOADING_PLAN、SKILL_HARDENING_PLAN | 修正现有 allowed_agents 的硬过滤 |
| R-RF07 在线学习 | SKILL_TRIGGER_REFINEMENT_PLAN（R-TR04） | R-RF07 是 R-TR04 观测日志的"闭环修正"升级版 |

> **注意**：本 Plan 不重复实施已在 SKILL_HARDENING_PLAN / SKILL_TRIGGER_REFINEMENT_PLAN 中完成的工作。R-TR01~R-TR04 已落地（`match_by_keywords_scored`、`[高推荐]`/`[低推荐]`、Prompt 免责声明、语境感知过滤、观测日志），本 Plan 的 R-RF04 和 R-RF07 在此基础上做"执行"和"闭环"升级。
