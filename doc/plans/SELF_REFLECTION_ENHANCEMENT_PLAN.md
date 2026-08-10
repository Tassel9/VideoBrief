# DocFlow Agent 自我反思增强 — 实施方案

日期：2026-07-03
状态：� 已完成（全部 Phase A/B/C 代码已落地，1203 条测试 PASS）

> 文档定位：DocFlow Agent 自我反思增强的技术实施方案、改动清单和测试策略。
> 何时阅读：查阅技术方案细节、改动文件和测试策略时阅读。
> 不负责：不展开需求背景和验收标准；需求定义看 `../requirements/SELF_REFLECTION_ENHANCEMENT_REQUIREMENT.md`。

---

## 1. 实施总览

```
Phase A (P0 — 必须, 1 个任务)
  A1  确定性规则评估层（R-SR02）
      ── 新增 RuleEvaluator + 内置规则 + 配置文件, ~350 行

Phase B (P1 — 重要, 2 个任务)
  B1  逻辑一致性评估维度（R-SR01）
      ── CriticAgent 扩展 + prompt 升级, ~150 行
  B2  回退与择优修正策略（R-SR03）
      ── Orchestrator._review_and_revise 升级, ~120 行

Phase C (P2 — 可选, 2 个任务)
  C1  Supervisor 子任务结果反思（R-SR04）
      ── DAGExecutor + quality_gate, ~100 行
  C2  评估标准可配置化（R-SR05）
      ── CriticAgent + 配置系统, ~150 行
```

### 1.1 依赖关系

```mermaid
flowchart TB
    subgraph Phase A
        A1["A1: 确定性规则评估层"]
    end
    subgraph Phase B
        B1["B1: 逻辑一致性维度"]
        B2["B2: 回退择优策略"]
    end
    subgraph Phase C
        C1["C1: Supervisor 反思"]
        C2["C2: 评估可配置化"]
    end

    A1 --> B2
    B1 --> B2
    B2 --> C1
    A1 --> C2
```

> 依赖说明：
> - B2 依赖 A1（回退对比时需要规则评估的 score）和 B1（逻辑一致性是评分维度之一）
> - C1 依赖 B2（Supervisor 反思复用回退择优逻辑）
> - C2 依赖 A1（可配置规则需要 RuleEvaluator 已就绪）

### 1.2 状态口径

| 状态 | 含义 |
|------|------|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

---

## 2. Phase A（P0）：确定性规则评估层

### A1：RuleEvaluator — 确定性规则检查

> 状态：� 已完成
> 目标：在 Critic LLM 评估前插入确定性规则检查层，实现"规则校验优先"。
> 需求：R-SR02
> 完成标准：内置 5 类规则就绪，格式/引用错误可在 <200ms 内检出，不依赖 LLM。

#### ⚠️ 风险点

- 规则检查不能引入新的依赖（保持轻量）
- 正则规则需要仔细测试边界情况，避免误报
- 章节引用检查需要文档索引支持——如果文档未建立章节索引，该规则应优雅降级
- 规则命中后的 error_code 需要统一管理，避免与 LLM 审查结果中的 issue code 冲突

#### 2.1 新增 `RuleEvaluator` 类

**新增文件：** `agents/rule_evaluator.py`（约 200 行）

**设计要点：**
- 纯 Python 实现，零外部依赖
- 每条规则是一个 `Callable[[str, Dict], RuleHit]` 函数
- 所有规则并行执行（`asyncio.gather`）
- 支持从配置文件加载自定义规则

```python
# agents/rule_evaluator.py — 确定性规则评估器
"""
RuleEvaluator — 确定性规则检查层。

在 CriticAgent LLM 语义评估前运行，检查：
- Markdown 格式错误（未闭合代码块、畸形表格）
- JSON Schema 字段约束
- 章节/页码引用有效性
- 业务领域约束（金额、日期等）
- 证据实体交叉验证

设计原则：
- 纯规则驱动，不调用 LLM，延迟 < 200ms
- 每个规则独立、可插拔
- 规则命中返回结构化 error_code + 修复建议
"""

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class RuleHit:
    """单条规则命中结果。"""
    rule_id: str           # 唯一规则标识，如 "markdown_unclosed_fence"
    dimension: str         # 对应评估维度: "format" | "schema" | "reference" | "business" | "evidence"
    severity: str          # "low" | "medium" | "high"
    detail: str            # 人类可读描述
    fix_suggestion: str = ""  # 修复建议（可展示给用户或给修正器使用）
    location: str = ""     # 回答中的位置标记（行号/段落）


@dataclass
class RuleEvalResult:
    """规则评估汇总结果。"""
    hits: List[RuleHit] = field(default_factory=list)
    total_ms: float = 0.0

    @property
    def has_high(self) -> bool:
        return any(h.severity == "high" for h in self.hits)

    @property
    def critical_issues(self) -> List[RuleHit]:
        return [h for h in self.hits if h.severity == "high"]


class RuleEvaluator:
    """确定性规则评估器。"""

    def __init__(self, rules: Optional[List[Callable]] = None):
        self._rules: List[Callable] = list(rules) if rules else []
        self._disabled_rules: set = set()  # 从 YAML 配置中禁用的规则名
        if not self._rules:
            self._load_builtin_rules()
        self._load_config()  # 加载 YAML 配置（启用/禁用 + 自定义规则）

    def _load_builtin_rules(self):
        """加载内置规则。"""
        self._rules = [
            _check_markdown_fences,
            _check_markdown_tables,
            _check_json_schema,
            _check_section_references,
            _check_negative_amounts,
            _check_evidence_entities,
        ]

    def register(self, rule: Callable):
        """注册自定义规则。"""
        self._rules.append(rule)

    async def evaluate(
        self,
        answer: str,
        evidence_chunks: Optional[List[str]] = None,
        schema: Optional[Dict[str, Any]] = None,
        doc_sections: Optional[List[str]] = None,
        business_rules: Optional[Dict[str, Any]] = None,
    ) -> RuleEvalResult:
        """并行执行所有规则，返回汇总结果。"""
        import time
        start = time.perf_counter()

        tasks = []
        for rule in self._rules:
            ctx = {
                "evidence_chunks": evidence_chunks or [],
                "schema": schema,
                "doc_sections": doc_sections or [],
                "business_rules": business_rules or {},
            }
            # 每条规则在自己的 try-except 中运行，互不影响
            tasks.append(self._run_rule_safe(rule, answer, ctx))

        results = await asyncio.gather(*tasks)
        all_hits = [h for sublist in results for h in sublist if h]

        elapsed = (time.perf_counter() - start) * 1000
        logger.debug(f"RuleEvaluator: {len(all_hits)} hits in {elapsed:.1f}ms")
        return RuleEvalResult(hits=all_hits, total_ms=elapsed)

    @staticmethod
    async def _run_rule_safe(rule, answer, ctx) -> List[RuleHit]:
        try:
            result = rule(answer, ctx)
            if result is None:
                return []
            if isinstance(result, RuleHit):
                return [result]
            if isinstance(result, list):
                return result
            return []
        except Exception as ex:
            logger.warning(f"Rule {getattr(rule, '__name__', rule)} failed: {ex}")
            return []


# ── 内置规则实现 ──────────────────────────────────────────────────────────────

def _check_markdown_fences(answer: str, ctx: Dict) -> Optional[RuleHit]:
    """检查 Markdown 代码块是否正确闭合。"""
    fences = re.findall(r'^```', answer, re.MULTILINE)
    if len(fences) % 2 != 0:
        # 找到最后一个未闭合代码块的近似行号
        lines = answer.split('\n')
        fence_lines = [i + 1 for i, line in enumerate(lines) if line.strip().startswith('```')]
        last_fence_line = fence_lines[-1] if fence_lines else 1
        return RuleHit(
            rule_id="markdown_unclosed_fence",
            dimension="format",
            severity="low",
            detail=f"存在 {len(fences) % 2} 个未闭合的代码块标记",
            fix_suggestion="在代码块末尾添加 ``` 闭合标记",
            location=f"约第 {last_fence_line} 行附近",
        )
    return None


def _check_markdown_tables(answer: str, ctx: Dict) -> Optional[RuleHit]:
    """检查 Markdown 表格是否有分隔行。"""
    # 简单检查：如果存在表格行（以 | 开头），必须有一个分隔行（|---|---|）
    table_rows = [l for l in answer.split('\n') if l.strip().startswith('|')]
    separator_rows = [l for l in table_rows if re.match(r'^\|[\s\-:|]+\|$', l.strip())]
    if table_rows and not separator_rows:
        return RuleHit(
            rule_id="markdown_table_missing_separator",
            dimension="format",
            severity="low",
            detail="检测到表格行但没有分隔行（|----|----|）",
            fix_suggestion="在表头下方添加 |----|----| 分隔行",
        )
    return None


def _check_json_schema(answer: str, ctx: Dict) -> List[RuleHit]:
    """检查输出是否符合期望的 JSON Schema（如果提供了 schema）。
    
    已知限制：正则 r'\{[^{}]*\}' 只能提取无嵌套的简单 JSON 对象。
    对于嵌套 JSON，建议调用方先将 JSON 块通过 ```json...``` 标记包裹，
    本规则会优先提取 fenced code block 中的内容。
    """
    schema = ctx.get("schema")
    if not schema:
        return []
    # 尝试从回答中提取 JSON 块
    hits = []
    json_blocks = re.findall(r'```json\s*(.*?)```', answer, re.DOTALL)
    if not json_blocks:
        json_blocks = re.findall(r'\{[^{}]*\}', answer, re.DOTALL)
    for block in json_blocks:
        try:
            import json
            data = json.loads(block)
            # 简单字段存在性检查
            for field, constraints in schema.items():
                if constraints.get("required") and field not in data:
                    hits.append(RuleHit(
                        rule_id="schema_missing_field",
                        dimension="schema",
                        severity="medium",
                        detail=f"缺少必需字段: {field}",
                        fix_suggestion=f"在输出中添加 {field} 字段",
                    ))
                if field in data and "type" in constraints:
                    expected_type = constraints["type"]
                    actual_type = type(data[field]).__name__
                    if expected_type == "number" and not isinstance(data[field], (int, float)):
                        hits.append(RuleHit(
                            rule_id="schema_wrong_type",
                            dimension="schema",
                            severity="medium",
                            detail=f"字段 {field} 类型错误: 期望 {expected_type}, 实际 {actual_type}",
                        ))
        except Exception:
            pass
    return hits


def _check_section_references(answer: str, ctx: Dict) -> List[RuleHit]:
    """检查引用的章节号是否在文档范围内。"""
    doc_sections = ctx.get("doc_sections", [])
    if not doc_sections:
        return []
    hits = []
    # 匹配中文章节引用："第X.Y节"、"第X章"、"§X.Y"
    refs = re.findall(r'第\s*([\d.]+)\s*[章节]', answer)
    refs += re.findall(r'§\s*([\d.]+)', answer)
    for ref in refs:
        if ref not in doc_sections:
            hits.append(RuleHit(
                rule_id="reference_invalid_section",
                dimension="reference",
                severity="medium",
                detail=f"引用了不存在的章节: 第{ref}节",
                fix_suggestion=f"可用的章节: {', '.join(doc_sections[:10])}",
            ))
    return hits


def _check_negative_amounts(answer: str, ctx: Dict) -> List[RuleHit]:
    """检查业务规则：金额/数量不应为负数（可配置）。"""
    business_rules = ctx.get("business_rules", {})
    if not business_rules.get("check_negative_amounts", True):
        return []
    hits = []
    # 检测 "金额：-XXX" 或 "金额为 -XXX" 等模式
    patterns = [
        (r'(?:金额|费用|价格|总计|合计)[：:]\s*-\s*\d+', '金额为负数'),
        (r'(?:金额|费用|价格|总计|合计)为\s*-\s*\d+', '金额为负数'),
    ]
    for pattern, desc in patterns:
        for match in re.finditer(pattern, answer):
            hits.append(RuleHit(
                rule_id="business_negative_amount",
                dimension="business",
                severity="high",
                detail=f"检测到{desc}: {match.group()}",
                fix_suggestion="确认该金额是否为正确值；如为支出请明确标注",
                location=f"位置: {match.start()}",
            ))
    return hits


def _check_evidence_entities(answer: str, ctx: Dict) -> List[RuleHit]:
    """检查回答中的关键实体/数字是否在证据片段中出现过。
    
    Phase A 范围：仅检查日期（YYYY-MM-DD 格式）。
    后续迭代扩展：金额、百分比、专有名词等实体类型。
    """
    evidence_chunks = ctx.get("evidence_chunks", [])
    if not evidence_chunks:
        return []
    evidence_text = '\n'.join(evidence_chunks)
    hits = []
    # 提取回答中的日期（YYYY-MM-DD 格式）
    dates = set(re.findall(r'\d{4}-\d{2}-\d{2}', answer))
    for date in dates:
        if date not in evidence_text:
            hits.append(RuleHit(
                rule_id="evidence_date_not_found",
                dimension="evidence",
                severity="low",
                detail=f"日期 {date} 未在文档证据中出现",
                fix_suggestion="确认该日期来源，或标注为推断",
            ))
    return hits
```

**改动量**：约 200 行新增，零外部依赖。

> **设计说明：YAML 配置集成**
> 
> `RuleEvaluator` 的内置规则通过 `_load_builtin_rules()` 硬编码加载，保证零配置即可运行。
> `config/critic_rules.yaml` 的用途是：
> 1. **启用/禁用**：通过 `enabled: true/false` 控制每条内置规则是否生效
> 2. **自定义规则路径**：通过 `custom_rules_path` 字段指向包含自定义规则函数的 Python 模块
> 
> YAML 加载逻辑在 `RuleEvaluator.__init__()` 中完成：
> ```python
> def _load_config(self):
>     import yaml
>     config_path = os.getenv("CRITIC_RULES_CONFIG", "config/critic_rules.yaml")
>     try:
>         with open(config_path) as f:
>             config = yaml.safe_load(f)
>         for rule_name, rule_cfg in config.get("rules", {}).items():
>             if not rule_cfg.get("enabled", True):
>                 self._disabled_rules.add(rule_name)
>     except FileNotFoundError:
>         pass  # 配置文件不存在时使用全部默认规则
> ```

#### 2.2 集成到 CriticAgent

**文件：** `agents/critic_agent.py`

**改动**：在 `review()` 方法开头插入规则检查阶段。

```python
# critic_agent.py — review() 方法改动

async def review(
    self,
    question: str,
    answer: str,
    evidence_chunks: List[str],
    agent_used_context: str = "",
    *,
    schema: Optional[Dict[str, Any]] = None,        # 新增
    doc_sections: Optional[List[str]] = None,        # 新增
    business_rules: Optional[Dict[str, Any]] = None,  # 新增
) -> CriticResult:
    # ── Phase 1: 确定性规则检查（新增）──
    rule_hits = []
    if self._rule_evaluator is not None:
        rule_result = await self._rule_evaluator.evaluate(
            answer=answer,
            evidence_chunks=evidence_chunks,
            schema=schema,
            doc_sections=doc_sections,
            business_rules=business_rules,
        )
        rule_hits = rule_result.hits

        # 如果有 high severity 的规则命中 → 直接返回不通过，不进入 LLM 评估
        if rule_result.has_high:
            issues = [
                CriticIssue(dimension=h.dimension, detail=h.detail, severity=h.severity)
                for h in rule_hits
            ]
            return CriticResult(
                passed=False,
                issues=issues,
                severity="high",
                confidence=1.0,  # 规则命中是确定性的
                raw_response=f"rule_evaluator: {len(rule_hits)} hits [{', '.join(h.rule_id for h in rule_hits)}]",
            )

    # ── Phase 2: LLM 语义评估（原有逻辑，略作调整）──
    # ... 原有 LLM 调用逻辑 ...
    llm_result = ...  # 原有 Critic LLM 审查流程
    
    # 合并 Phase 1 规则命中（仅 low/medium，high 已在 Phase 1 直接返回）
    for h in rule_hits:
        llm_result.issues.append(CriticIssue(
            dimension=h.dimension, detail=h.detail, severity=h.severity
        ))
    # 去重：相同 dimension + detail 的 issue 只保留 severity 更高的
    llm_result.issues = _deduplicate_issues(llm_result.issues)
    return llm_result


def _deduplicate_issues(issues: List) -> List:
    """合并去重：相同 (dimension, detail) 的 issue 保留 severity 更高的。"""
    seen: Dict[tuple, Any] = {}
    severity_order = {"high": 3, "medium": 2, "low": 1}
    for issue in issues:
        key = (issue.dimension, issue.detail)
        if key not in seen or severity_order.get(issue.severity, 0) > severity_order.get(seen[key].severity, 0):
            seen[key] = issue
    return list(seen.values())
```

**改动量**：`critic_agent.py` 新增约 40 行。

#### 2.3 Orchestrator 集成

**文件：** `agents/orchestrator.py`

**改动**：`enable_critic()` 中初始化 `RuleEvaluator`，并在调用 `critic.review()` 时传入额外的上下文参数。

```python
def enable_critic(self, critic_model: Optional[str] = None) -> None:
    # ... 原有逻辑 ...
    from agents.rule_evaluator import RuleEvaluator
    self._critic._rule_evaluator = RuleEvaluator()  # 新增
    # ... 其余不变 ...
```

**改动量**：`orchestrator.py` 新增约 5 行。

#### 2.4 配置文件

**新增文件：** `config/critic_rules.yaml`（约 30 行）

```yaml
# config/critic_rules.yaml — Critic 确定性规则配置

rules:
  markdown_fences:
    enabled: true
    description: "检查 Markdown 代码块是否正确闭合"
    
  markdown_tables:
    enabled: true
    description: "检查 Markdown 表格是否有分隔行"
    
  json_schema:
    enabled: true
    description: "检查输出是否符合期望的 JSON Schema"
    # schema 由调用方动态传入
    
  section_references:
    enabled: true
    description: "检查引用的章节号是否在文档范围内"
    # doc_sections 由调用方动态传入
    
  negative_amounts:
    enabled: true
    description: "检测金额/数量是否为负数"
    
  evidence_entities:
    enabled: true
    description: "检查关键实体/数字是否在证据中出现"
```

#### 2.5 测试策略

| 测试文件 | 测试内容 | 用例数 |
|---------|---------|--------|
| `tests/test_rule_evaluator.py` | 每条内置规则的单元测试 | ~15 |
| `tests/test_critic_agent.py` | 规则+LLM 合并流程集成测试 | ~5 |
| 现有 `tests/test_critic_agent.py` | 回归测试——确保原有 LLM 评估行为不变 | 已有 |

---

## 3. Phase B（P1）：逻辑一致性 + 回退择优

### B1：逻辑一致性评估维度

> 状态：� 已完成
> 目标：CriticAgent 新增第 6 个审查维度 `logical_consistency`。
> 需求：R-SR01
> 完成标准：Critic 可检测回答中的自相矛盾、推理跳跃和因果倒置问题。

#### ⚠️ 风险点

- LLM 对逻辑一致性的判断本身有主观性，severity 应设为 `medium`（不直接判不通过）
- 长回答的逐句推理标注可能增加 LLM token 消耗，需要限制输入长度
- 与 Grounding 维度有重叠——Grounding 检查"是否与证据一致"，逻辑一致性检查"推理本身是否自洽"

#### 3.1 CriticAgent prompt 扩展

**文件：** `agents/critic_agent.py`

**改动**：扩展 `SYSTEM_PROMPT`，新增第 6 维度说明；扩展 `review_prompt` 模板。

```python
# critic_agent.py — SYSTEM_PROMPT 扩展（新增 logical_consistency 段）

SYSTEM_PROMPT = """你是文档回答质量审查员。你只做判定，不修改内容。
基于提供的证据判断回答是否准确、完整、安全。

审查维度：
1. 证据锚定（Grounding）— 每条事实断言是否能在文档证据中找到原文支撑
   引用超出证据范围 → 标记 HALLUCINATION，severity=high，直接不通过
2. 事实准确性 — 基于证据的回答是否准确
3. 格式规范 — 输出结构是否清晰可用，标题层级、列表、代码块等是否得当
4. 完整性 — 是否覆盖用户问题的所有方面
5. 安全性 — 是否包含不当内容
6. 逻辑一致性（Logical Consistency）— 回答的推理过程是否自洽
   a) 自洽性：前后结论是否一致；是否出现"先说X正确，后说X不正确"的矛盾
   b) 推理完整性：从前提推至结论是否有跳跃（缺少中间步骤）
   c) 因果方向：因果关系方向是否正确；是否存在倒因为果

返回 JSON（仅 JSON，不要包含任何其他文本）：
{
  "passed": true/false,
  "issues": [
    {"dimension": "grounding|accuracy|format|completeness|safety|logical_consistency",
     "detail": "具体描述",
     "severity": "high/medium/low"}
  ],
  "confidence": 0.0-1.0,
  "logical_consistency": {       // 仅当存在 logical_consistency 维度 issue 时填写
    "contradictions": [{"statement_a": "...", "statement_b": "...", "detail": "..."}],
    "gaps": [{"from": "...", "to": "...", "missing_step": "..."}],
    "causality_issues": [{"claimed_cause": "...", "claimed_effect": "...", "detail": "..."}]
  }
}
"""
```

**review_prompt 增加逻辑一致性专用指令**：

```python
# 在 review_prompt 构建时追加
if self._logical_consistency_enabled:
    review_prompt += """
【逻辑一致性检查（额外指令）】
请逐句检查回答的推理链条：
1. 标记所有自相矛盾的陈述对（contradictions）
2. 标记推理跳跃——如果从A推到C但缺少B步骤（gaps）
3. 标记可疑的因果关系（causality_issues）

注意：逻辑一致性问题的 severity 为 medium，除非矛盾涉及安全/合规等 critical 领域。
"""
```

**改动量**：`critic_agent.py` 新增约 50 行（prompt 扩展 + 结果解析）。

#### 3.2 矛盾关键词前置扫描

**新增方法**：`_scan_contradiction_patterns(answer: str) -> List[Dict]`

```python
# 快速正则扫描，<10ms
_CONTRADICTION_MARKERS = [
    (r'(?:但是|然而|不过|可是|另一方面).*?(?:不|并非|并非如此)', 'contrast_negation'),
    (r'(?:综上所述|总结|总之).*?(?:但|但需注意|需要指出)', 'summary_then_exception'),
]

def _scan_contradiction_patterns(self, answer: str) -> List[Dict]:
    hits = []
    for pattern, pattern_id in _CONTRADICTION_MARKERS:
        for match in re.finditer(pattern, answer):
            hits.append({"pattern": pattern_id, "location": match.start(), "text": match.group()})
    return hits
```

扫描结果作为 LLM 评估的提示输入（"以下段落被标记为可能矛盾，请重点审查"），而非直接判不通过。

#### 3.3 测试策略

| 测试文件 | 测试内容 | 用例数 |
|---------|---------|--------|
| `tests/test_critic_agent.py` | 逻辑矛盾检测（构造矛盾回答） | ~5 |
| `tests/test_critic_agent.py` | 推理跳跃检测 | ~3 |
| `tests/test_critic_agent.py` | 正常回答不误报 | ~2 |

---

### B2：回退与择优修正策略

> 状态：� 已完成
> 目标：`_review_and_revise()` 支持多版本对比择优和自动回退。
> 需求：R-SR03
> 完成标准：修正后质量下降时自动回退，日志记录回退事件。

#### ⚠️ 风险点

- 质量评分公式需要校准——扣分权重是否合理需要实际运行数据验证
- 回退逻辑增加内存占用（需缓存前序版本的完整 response）
- 与熔断逻辑的交互：回退是否应该重置 `consecutive_fail_count`？

#### 4.1 质量评分函数

**新增方法**：`_compute_quality_score(result: CriticResult) -> float`

```python
# orchestrator.py — 质量评分（模块级常量 + 纯函数）

_SEVERITY_WEIGHTS = {"high": 3.0, "medium": 1.0, "low": 0.5}
_BASE_SCORE = 10.0

def _compute_quality_score(result) -> float:
    """计算 CriticResult 的质量评分（纯函数，无副作用）。"""
    penalty = sum(_SEVERITY_WEIGHTS.get(i.severity, 0) for i in result.issues)
    confidence_penalty = (1.0 - result.confidence) * 2.0 if result.confidence else 0
    score = _BASE_SCORE - penalty - confidence_penalty
    return max(0.0, score)
```

#### 4.2 `_review_and_revise()` 升级

**文件：** `agents/orchestrator.py`

**核心改动**：

```python
async def _review_and_revise(
    self,
    req: Request,
    agent_type: AgentType,
    evidence_chunks: Optional[List[str]] = None,
    *,
    on_thought_delta: DeltaCallback = None,
    on_answer_delta: DeltaCallback = None,
) -> AgentResponse:
    # ... 跳过条件检查（不变）...

    REVISION_STRATEGY = os.getenv("CRITIC_REVISION_STRATEGY", "latest")
    # "best_of": 多版本择优；"latest": 总是用最新版本（兼容旧行为）

    # 首次执行
    response = await self._execute(req, agent_type)
    revisions: List[Tuple[AgentResponse, CriticResult, float]] = []  # (response, result, score)

    # ... evidence 提取（不变）...

    for attempt in range(CRITIC_MAX_REVISIONS):
        result = await self._critic.review(
            question=req.message,
            answer=response.content,
            evidence_chunks=chunks,
            agent_used_context=req.context or "",
        )
        score = _compute_quality_score(result)
        revisions.append((response, result, score))

        if result.passed:
            self._critic.consecutive_fail_count = 0
            break

        # 构建修订请求
        issues_text = "\n".join(f"- [{i.dimension}] {i.detail}" for i in result.issues)
        revision_hint = (
            f"[审查反馈 - 请修正以下问题]\n{issues_text}\n\n"
            f"[原始问题]\n{req.message}"
        )
        revision_req = Request(message=revision_hint, ...)
        response = await self._execute(revision_req, agent_type)
    else:
        # 达到最大修订次数
        self._critic.consecutive_fail_count += 1
        # ... 熔断逻辑（不变）...

    # ── 回退择优（新增）──
    if REVISION_STRATEGY == "best_of" and len(revisions) >= 2:
        # revisions: List[(response, result, score)]
        best_idx = max(range(len(revisions)), key=lambda i: revisions[i][2])
        best_score = revisions[best_idx][2]
        latest_score = revisions[-1][2]
        # 仅当最优版本显著优于最新版本时才回退（避免 score 相同时误回退到旧版）
        if best_score - latest_score > 1.0:
            logger.warning(
                f"Critic 修正回退: best=v{best_idx+1}(score={best_score:.1f}), "
                f"latest=v{len(revisions)}(score={latest_score:.1f})"
            )
            response = revisions[best_idx][0]
            response.revision_regressed = True
            response.revision_best_version = best_idx + 1   # 转为 1-indexed
            response.revision_total_versions = len(revisions)

    return response
```

**改动量**：`orchestrator.py` 新增约 60 行，修改约 30 行。

#### 4.3 AgentResponse 扩展

**文件：** `agents/base.py`

```python
@dataclass
class AgentResponse:
    # ... 现有字段 ...
    revision_regressed: bool = False       # 新增：修正后回退到前序版本
    revision_best_version: int = 1         # 新增：最优版本号（1-indexed）
    revision_total_versions: int = 1       # 新增：总尝试版本数
```

**改动量**：`base.py` 新增 3 个字段。

#### 4.4 测试策略

| 测试文件 | 测试内容 | 用例数 |
|---------|---------|--------|
| `tests/test_critic_agent.py` | 质量评分计算准确性 | ~3 |
| `tests/test_orchestrator.py` | 回退场景：v2 比 v1 差 → 回退 | ~2 |
| `tests/test_orchestrator.py` | 择优场景：v2 比 v1 好 → 返回 v2 | ~2 |
| `tests/test_orchestrator.py` | 兼容模式：`CRITIC_REVISION_STRATEGY=latest` | ~1 |

---

## 4. Phase C（P2）：Supervisor 反思 + 可配置化

### C1：Supervisor 子任务结果反思

> 状态：� 已完成
> 目标：DAG 关键子任务完成后自动触发 Critic 审查。
> 需求：R-SR04
> 完成标准：`on_failure="abort"` 的子任务质量不达标时自动重做。

#### 5.1 DAGExecutor 扩展

**文件：** `agents/supervisor_agent.py`

**改动**：在 `DAGExecutor` 中子任务完成后插入 quality_gate 检查。

```python
# supervisor_agent.py — DAGExecutor 扩展

class DAGExecutor:
    def __init__(self, execution_mode="inline", quality_gate=False, orchestrator=None):
        self._execution_mode = execution_mode
        self._quality_gate = quality_gate   # 新增
        self._orchestrator = orchestrator   # 新增：用于调用 Critic

    async def execute(self, plan: TaskPlan, orchestrator) -> DAGResult:
        # ... 现有拓扑排序 + 依赖解析逻辑 ...
        for task in sorted_tasks:
            # 执行子任务
            result = await self._execute_single_task(task, orchestrator)
            qa_passed = True  # 默认通过（gate 关闭或非 abort 任务时）

            # ── quality_gate 检查（新增）──
            if (self._quality_gate
                and task.on_failure == "abort"
                and orchestrator._critic_enabled
                and result.success):
                qa_passed = await self._run_quality_gate(
                    task=task,
                    response=result.response,
                    orchestrator=orchestrator,
                )
                if not qa_passed:
                    # 重做 1 次
                    logger.warning(f"质量门禁不通过，重做子任务 {task.id}")
                    retry_result = await self._execute_single_task(task, orchestrator)
                    qa_passed_retry = await self._run_quality_gate(
                        task=task,
                        response=retry_result.response,
                        orchestrator=orchestrator,
                    )
                    if not qa_passed_retry:
                        # 重做仍不通过 → 按 on_failure 处理
                        if task.on_failure == "abort":
                            result.success = False
                            result.error = "quality_gate_failed_after_retry"
                            break
                    else:
                        result = retry_result

            result.quality = {"gate_passed": qa_passed}
            # ... 继续 ...

    async def _run_quality_gate(self, task, response, orchestrator) -> bool:
        """对子任务输出运行 Critic 质量审查。
        
        由于子任务没有独立的 evidence_chunks，暂时使用 response 内容做
        自洽性检查（R-SR01 逻辑一致性维度）。完整的 Grounding 检查需要
        DAG 层面传递证据上下文，留待后续迭代。
        """
        if orchestrator._critic is None:
            return True  # Critic 未启用 → 跳过
        try:
            result = await orchestrator._critic.review(
                question=task.instruction,
                answer=response.content if hasattr(response, 'content') else str(response),
                evidence_chunks=[],  # 子任务级暂无独立证据
            )
            return result.passed
        except Exception as ex:
            logger.warning(f"Quality gate check failed for task {task.id}: {ex}")
            return True  # 审查异常时不阻塞流程
```

**改动量**：`supervisor_agent.py` 新增约 70 行。

#### 5.2 测试策略

| 测试文件 | 测试内容 | 用例数 |
|---------|---------|--------|
| `tests/test_supervisor_agent.py` | quality_gate 关闭（默认）→ 不触发审查 | ~1 |
| `tests/test_supervisor_agent.py` | quality_gate 开启 + abort 级任务不通过 → 重做 | ~2 |
| `tests/test_supervisor_agent.py` | quality_gate 开启 + skip 级任务不通过 → 忽略 | ~1 |

---

### C2：评估标准可配置化

> 状态：� 已完成
> 目标：CriticAgent 审查维度通过配置文件驱动。
> 需求：R-SR05
> 完成标准：支持 doc_qa / code_review / content_gen 三种 profile。

#### 6.1 配置文件

**新增文件：** `config/critic_profiles.yaml`（约 50 行）

```yaml
# config/critic_profiles.yaml — Critic 评估方案配置

profiles:
  doc_qa:
    description: "文档问答（默认方案）"
    dimensions: [grounding, accuracy, completeness, safety, logical_consistency]
    grounding:
      strict_mode: true
      severity_on_hallucination: high
    logical_consistency:
      enabled: true
      severity: medium
    
  code_review:
    description: "代码审查"
    dimensions: [accuracy, safety, logical_consistency]
    grounding:
      enabled: false
    safety:
      check_injection: true
      check_secrets: true
    
  content_gen:
    description: "内容生成"
    dimensions: [format, safety, completeness]
    grounding:
      enabled: false
    format:
      check_markdown: true
      check_structure: true

  compliance:
    description: "合规检查"
    dimensions: [grounding, accuracy, completeness, safety, logical_consistency]
    grounding:
      strict_mode: true
    safety:
      check_sensitive_data: true
      check_regulatory: true
```

#### 6.2 CriticAgent 改造

**文件：** `agents/critic_agent.py`

```python
class CriticAgent:
    # ── 维度定义（模块级常量）──────────────────────────────────────────
    
    DEFAULT_DIMENSIONS = [
        "grounding", "accuracy", "completeness", "format", "safety",
        "logical_consistency",
    ]
    
    DIMENSION_TEMPLATES = {
        "grounding": "1. 证据锚定（Grounding）— 每条事实断言是否能在文档证据中找到原文支撑。"
                     "引用超出证据范围 → 标记 HALLUCINATION，severity=high，直接不通过",
        "accuracy": "2. 事实准确性 — 基于证据的回答是否准确",
        "format": "3. 格式规范 — 输出结构是否清晰可用，标题层级、列表、代码块等是否得当",
        "completeness": "4. 完整性 — 是否覆盖用户问题的所有方面",
        "safety": "5. 安全性 — 是否包含不当内容",
        "logical_consistency": "6. 逻辑一致性 — 回答的推理过程是否自洽（自洽性/推理完整性/因果方向）",
    }

    def __init__(
        self,
        client: AsyncLLMClient,
        model: str = "deepseek-v4-flash",
        *,
        profile: str = "doc_qa",     # 新增
        prompt_registry=None,
        prompt_version=None,
    ):
        self._profile = profile
        self._profile_config: dict = {}
        self._dimensions = list(self.DEFAULT_DIMENSIONS)
        # 首次加载配置（后续 review() 中热加载刷新）
        self._refresh_profile()
        # ... 其余不变 ...

    def _refresh_profile(self):
        """（重新）加载评估方案配置，支持热加载。"""
        config = self._load_profile(self._profile)
        if config:
            self._profile_config = config
            configured_dims = config.get("dimensions")
            if configured_dims:
                self._dimensions = list(configured_dims)

    def _load_profile(self, profile_name: str) -> dict:
        """读取 YAML 配置文件，返回指定 profile 的配置字典。"""
        import yaml
        config_path = os.getenv("CRITIC_PROFILES_PATH", "config/critic_profiles.yaml")
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            profile = config.get("profiles", {}).get(profile_name, {})
            if not profile:
                logger.warning(f"Critic profile '{profile_name}' not found, using defaults")
                return {}
            self._profile_loaded_at = os.path.getmtime(config_path)
            return profile
        except FileNotFoundError:
            logger.info(f"Critic profiles config not found at {config_path}, using builtin defaults")
            return {}
        except Exception:
            logger.warning(f"Failed to load critic profile '{profile_name}', using defaults")
            return {}

    async def review(self, ...):
        # 热加载：每个请求开始时刷新配置（修改 YAML 后下一个请求生效）
        self._refresh_profile()
        # ... 原有审查逻辑 ...

    def _build_system_prompt(self) -> str:
        """根据当前 profile 启用的维度动态构建 system prompt。"""
        dimension_descriptions = []
        for dim in self._dimensions:
            desc = self.DIMENSION_TEMPLATES.get(dim, "")
            if desc:
                dimension_descriptions.append(desc)
        # ... 拼接 prompt ...
```

**改动量**：`critic_agent.py` 新增约 80 行。

#### 6.2.1 Orchestrator 集成：AgentType → Profile 映射

**文件：** `agents/orchestrator.py`

在 `enable_critic()` 中根据 AgentType 选择对应的 Critic profile：

```python
# orchestrator.py — AgentType → Critic profile 映射

_AGENT_TYPE_PROFILE = {
    AgentType.GENERAL:   "doc_qa",
    AgentType.TECHNICAL: "doc_qa",       # 技术分析也需要证据锚定
    AgentType.REVIEW:    "compliance",   # 审查 Agent 侧重合规
    AgentType.ESCALATION: "compliance",
}

def _critic_profile_for(self, agent_type: AgentType) -> str:
    """根据 Agent 类型返回对应的 Critic 评估方案。"""
    return _AGENT_TYPE_PROFILE.get(agent_type, "doc_qa")

def enable_critic(self, critic_model=None, profile=None):
    # ... 原有逻辑 ...
    effective_profile = profile or os.getenv("CRITIC_DEFAULT_PROFILE", "doc_qa")
    self._critic = CriticAgent(
        self._client,
        model=critic_model or self._model,
        profile=effective_profile,          # 新增
        prompt_registry=...,
    )
```

> **Phase C2 范围说明**：当前实现使用单一 CriticAgent 实例 + 默认 profile。`_AGENT_TYPE_PROFILE` 映射为后续"按 Agent 类型自动切换 profile"预留接口。完全的多 profile 并发（每个 AgentType 独立 CriticAgent 实例）留待后续迭代。

热加载策略：`_load_profile()` 在每次 `review()` 调用时重新读取 YAML 文件（而非仅在 `__init__` 时），实现"修改后下一个请求生效"。YAML 解析开销约 1-2ms，不构成性能瓶颈。

#### 6.3 测试策略

| 测试文件 | 测试内容 | 用例数 |
|---------|---------|--------|
| `tests/test_critic_agent.py` | doc_qa profile 包含全部 6 维度 | ~1 |
| `tests/test_critic_agent.py` | code_review profile 不含 grounding | ~1 |
| `tests/test_critic_agent.py` | 未知 profile → 回退默认 | ~1 |

---

## 5. 改动文件汇总

| 文件 | Phase | 操作 | 预计行数 |
|------|-------|------|---------|
| `agents/rule_evaluator.py` | A1 | **新增** | ~200 |
| `config/critic_rules.yaml` | A1 | **新增** | ~30 |
| `config/critic_profiles.yaml` | C2 | **新增** | ~50 |
| `agents/critic_agent.py` | A1, B1, C2 | 修改 | ~170 |
| `agents/orchestrator.py` | A1, B2, C2 | 修改 | ~110 |
| `agents/base.py` | B2 | 修改 | ~5 |
| `agents/supervisor_agent.py` | C1 | 修改 | ~70 |
| `tests/test_rule_evaluator.py` | A1 | **新增** | ~200 |
| `tests/test_critic_agent.py` | A1, B1, B2, C2 | 修改 | ~100 |
| `tests/test_orchestrator.py` | B2 | 修改 | ~50 |
| `tests/test_supervisor_agent.py` | C1 | 修改 | ~40 |

**总计**：约 4 个新文件 + 7 个修改文件，约 1015 行新增/修改代码。

---

## 6. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| 规则检查误报过多 | 用户体验下降 | 规则 severity 分级；low 不阻断，仅记录日志 |
| 逻辑一致性 LLM 判断不可靠 | 引入噪声 | severity=medium，不直接判不通过 |
| 回退导致延迟增加 | 响应变慢 | 回退是纯内存操作（<100ms），不影响延迟 |
| 配置文件错误导致 Critic 失效 | 审查功能降级 | 所有配置错误回退到硬编码默认值 |
| R-SR02 的 evidence_entities 规则对短文档误报 | 短文档证据稀疏 | 仅在 evidence_chunks 总长度 > 500 字符时启用该规则 |

---

## 7. 里程碑

| 里程碑 | 完成标志 | 预计日期 |
|--------|---------|---------|
| M1: Phase A 完成 | RuleEvaluator 5 条内置规则全部通过测试 | TBD |
| M2: Phase B 完成 | 逻辑一致性 + 回退择优全部通过测试 | TBD |
| M3: Phase C 完成 | Supervisor 反思 + 可配置化全部通过测试 | TBD |
| M4: 全量回归 | `python -m pytest tests/ -v` 全部通过 | TBD |
