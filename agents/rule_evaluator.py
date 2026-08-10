# agents/rule_evaluator.py — 确定性规则评估器（R-SR02）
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
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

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


# ── RuleEvaluator ─────────────────────────────────────────────────────────────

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

    def _load_config(self):
        """从 YAML 配置文件加载启用/禁用设置。"""
        try:
            import yaml
        except ImportError:
            return
        config_path = os.getenv("CRITIC_RULES_CONFIG", "config/critic_rules.yaml")
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f)
            for rule_name, rule_cfg in config.get("rules", {}).items():
                if not rule_cfg.get("enabled", True):
                    self._disabled_rules.add(rule_name)
        except FileNotFoundError:
            pass  # 配置文件不存在时使用全部默认规则
        except Exception as ex:
            logger.debug("Failed to load critic rules config: %s", ex)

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
            rule_name = getattr(rule, '__name__', str(rule))
            if rule_name in self._disabled_rules:
                continue
            ctx = {
                "evidence_chunks": evidence_chunks or [],
                "schema": schema,
                "doc_sections": doc_sections or [],
                "business_rules": business_rules or {},
            }
            tasks.append(self._run_rule_safe(rule, answer, ctx))

        results = await asyncio.gather(*tasks)
        all_hits = [h for sublist in results for h in sublist if h]

        elapsed = (time.perf_counter() - start) * 1000
        logger.debug("RuleEvaluator: %d hits in %.1fms", len(all_hits), elapsed)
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
                return [r for r in result if isinstance(r, RuleHit)]
            return []
        except Exception as ex:
            logger.warning("Rule %s failed: %s", getattr(rule, '__name__', rule), ex)
            return []


# ── 去重工具 ──────────────────────────────────────────────────────────────────

def deduplicate_issues(issues: List) -> List:
    """合并去重：相同 (dimension, detail) 的 issue 保留 severity 更高的。"""
    seen: Dict[tuple, Any] = {}
    severity_order = {"high": 3, "medium": 2, "low": 1}
    for issue in issues:
        key = (issue.dimension, issue.detail)
        if key not in seen or severity_order.get(issue.severity, 0) > severity_order.get(seen[key].severity, 0):
            seen[key] = issue
    return list(seen.values())


# ── 内置规则实现 ──────────────────────────────────────────────────────────────

def _check_markdown_fences(answer: str, ctx: Dict) -> Optional[RuleHit]:
    """检查 Markdown 代码块是否正确闭合。"""
    fences = re.findall(r'^```', answer, re.MULTILINE)
    if len(fences) % 2 != 0:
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

    已知限制：正则 r'\\{[^{}]*\\}' 只能提取无嵌套的简单 JSON 对象。
    对于嵌套 JSON，优先提取 fenced code block 中的内容。
    """
    schema = ctx.get("schema")
    if not schema:
        return []
    hits = []
    json_blocks: List[str] = re.findall(r'```json\s*(.*?)```', answer, re.DOTALL)
    if not json_blocks:
        json_blocks = re.findall(r'\{[^{}]*\}', answer, re.DOTALL)
    for block in json_blocks:
        try:
            import json as _json
            data = _json.loads(block)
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
    refs: List[str] = re.findall(r'第\s*([\d.]+)\s*[章节]', answer)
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
    # 短文档保护：总长度 < 500 字符时跳过（避免稀疏证据误报）
    evidence_text = '\n'.join(evidence_chunks)
    if len(evidence_text) < 500:
        return []
    hits = []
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
