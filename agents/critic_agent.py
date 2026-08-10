# agents/critic_agent.py — 回答质量审查 Agent（R-MA01）
"""
CriticAgent — 对 Agent 回答进行结构化质量审查。

设计原则：
- 不继承 BaseAgent，不生成内容，只做结构化判定
- 使用独立的轻量 LLM 调用（可配置为更便宜的模型以控制延迟）
- 审查维度：grounding（证据锚定）、accuracy（准确性）、completeness（完整性）、
  format（格式规范）、safety（安全性）

用法:
    critic = CriticAgent(client, model)
    result = await critic.review(question, answer, evidence_chunks, agent_used_context)
    if not result.passed:
        # 触发修订
"""
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.llm_client import AsyncLLMClient
from agents.json_utils import _safe_parse_json

logger = logging.getLogger(__name__)

# ── Critic 配置常量 ───────────────────────────────────────────────────────────
CRITIC_MAX_REVISIONS = int(os.getenv("CRITIC_MAX_REVISIONS", "2"))
CRITIC_CONSECUTIVE_FAIL = int(os.getenv("CRITIC_CONSECUTIVE_FAIL", "3"))


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class CriticIssue:
    dimension: str   # "grounding" | "accuracy" | "format" | "completeness" | "safety"
    detail: str
    severity: str    # "low" | "medium" | "high"


@dataclass
class CriticResult:
    passed: bool
    issues: List[CriticIssue] = field(default_factory=list)
    severity: str = "low"       # "low" | "medium" | "high"
    confidence: float = 1.0
    raw_response: str = ""      # LLM 原始输出（调试用）


# ── 跳过条件 ──────────────────────────────────────────────────────────────────

# GREETING 意图的消息集合
_GREETING_PATTERNS = {
    "你好", "hi", "hello", "您好", "嗨", "早上好", "晚上好", "下午好",
    "谢谢", "感谢", "再见", "拜拜", "bye",
}

# 用户明确要求不审查的关键词
_SKIP_REVIEW_KEYWORDS = {"快速回答", "不用检查", "跳过审查", "no review", "skip review", "不审查"}


def _should_skip_critic(message: str, intent_str: str = "") -> bool:
    """判断是否应跳过 Critic 审查。

    条件（任一满足即跳过）：
    - 消息长度 < 10 字符
    - 命中 GREETING 集合
    - 用户明确要求不审查
    - 纯事实短查询（意图为 QUERY 且长度 < 30）
    """
    msg = message.strip().lower()

    if len(msg) < 10:
        return True
    if any(g in msg for g in _GREETING_PATTERNS):
        return True
    if any(kw in msg for kw in _SKIP_REVIEW_KEYWORDS):
        return True
    if intent_str == "query" and len(msg) < 30:
        return True

    return False


# ── 逻辑一致性扫描（R-SR01）────────────────────────────────────────────────

_CONTRADICTION_MARKERS = [
    (r'(?:但是|然而|不过|可是|另一方面).*?(?:不|并非|并非如此)', 'contrast_negation'),
    (r'(?:综上所述|总结|总之).*?(?:但|但需注意|需要指出)', 'summary_then_exception'),
]


def _scan_contradiction_patterns(answer: str) -> List[Dict[str, Any]]:
    """快速正则扫描矛盾标记，<10ms。"""
    hits: List[Dict[str, Any]] = []
    for pattern, pattern_id in _CONTRADICTION_MARKERS:
        for match in re.finditer(pattern, answer):
            hits.append({
                "pattern": pattern_id,
                "location": match.start(),
                "text": match.group()[:100],
            })
    return hits


# ── CriticAgent ───────────────────────────────────────────────────────────────

class CriticAgent:
    """文档回答质量审查员。只做判定，不修改内容。"""

    # 默认 system prompt（PromptRegistry 不可用时回退）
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
{"passed": true/false, "issues": [{"dimension": "grounding|accuracy|format|completeness|safety|logical_consistency", "detail": "具体描述", "severity": "high/medium/low"}], "confidence": 0.0-1.0, "logical_consistency": {"contradictions": [], "gaps": [], "causality_issues": []}}

示例 1（通过）：
{"passed": true, "issues": [], "confidence": 0.95}

示例 2（不通过 - 幻觉）：
{"passed": false, "issues": [{"dimension": "grounding", "detail": "回答声称文档包含第5.3节，但证据中只有5.1和5.2节", "severity": "high"}], "confidence": 0.3}"""

    def __init__(
        self,
        client: AsyncLLMClient,
        model: str = "deepseek-v4-flash",
        *,
        prompt_registry: Optional[Any] = None,
        prompt_version: Optional[str] = None,
        profile: str = "doc_qa",  # R-SR05: 评估方案
    ):
        self._client = client
        self._model = model
        self._prompt_registry = prompt_registry
        self._prompt_version = prompt_version
        self._prompt_selection: Optional[Any] = None
        self._profile = profile
        self._profile_config: dict = {}
        self._dimensions: List[str] = list(self.DEFAULT_DIMENSIONS)
        self.system_prompt = self.SYSTEM_PROMPT
        self._load_registered_prompt()
        # R-SR05: 加载评估方案配置
        self._refresh_profile()
        # 跨请求熔断状态
        self.consecutive_fail_count: int = 0
        self.disabled: bool = False
        # R-SR02: 确定性规则评估器（默认不启用，由 Orchestrator 注入）
        self._rule_evaluator: Optional[Any] = None

    # ── R-SR05: 维度定义 ─────────────────────────────────────────────────
    DEFAULT_DIMENSIONS = [
        "grounding", "accuracy", "completeness", "format", "safety",
        "logical_consistency",
    ]

    DIMENSION_TEMPLATES = {
        "grounding": (
            "1. 证据锚定（Grounding）— 每条事实断言是否能在文档证据中找到原文支撑。"
            "引用超出证据范围 → 标记 HALLUCINATION，severity=high，直接不通过"
        ),
        "accuracy": "2. 事实准确性 — 基于证据的回答是否准确",
        "format": "3. 格式规范 — 输出结构是否清晰可用，标题层级、列表、代码块等是否得当",
        "completeness": "4. 完整性 — 是否覆盖用户问题的所有方面",
        "safety": "5. 安全性 — 是否包含不当内容",
        "logical_consistency": (
            "6. 逻辑一致性 — 回答的推理过程是否自洽（自洽性/推理完整性/因果方向）"
        ),
    }

    def _refresh_profile(self):
        """（重新）加载评估方案配置，支持热加载（R-SR05）。"""
        config = self._load_profile(self._profile)
        if config:
            self._profile_config = config
            configured_dims = config.get("dimensions")
            if configured_dims:
                self._dimensions = list(configured_dims)
            # 如果 profile 提供了自定义 system prompt，使用它
            self._build_system_prompt()

    def _load_profile(self, profile_name: str) -> dict:
        """读取 YAML 配置文件，返回指定 profile 的配置字典。"""
        try:
            import yaml
        except ImportError:
            return {}
        config_path = os.getenv("CRITIC_PROFILES_PATH", "config/critic_profiles.yaml")
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f)
            profile_cfg = config.get("profiles", {}).get(profile_name, {})
            if not profile_cfg:
                logger.warning("Critic profile '%s' not found, using defaults", profile_name)
                return {}
            self._profile_loaded_at = os.path.getmtime(config_path)
            return profile_cfg
        except FileNotFoundError:
            logger.info("Critic profiles config not found at %s, using builtin defaults", config_path)
            return {}
        except Exception as ex:
            logger.warning("Failed to load critic profile '%s': %s", profile_name, ex)
            return {}

    def _build_system_prompt(self) -> None:
        """根据当前 profile 启用的维度动态构建 system prompt。
        
        如果 PromptRegistry 提供了模板，优先使用注册的模板。
        否则使用 DIMENSION_TEMPLATES 拼接。
        """
        if self._prompt_selection is not None:
            return  # PromptRegistry 已提供模板，不覆盖
        dimension_descriptions = []
        for dim in self._dimensions:
            desc = self.DIMENSION_TEMPLATES.get(dim, "")
            if desc:
                dimension_descriptions.append(desc)
        if dimension_descriptions:
            self.system_prompt = (
                "你是文档回答质量审查员。你只做判定，不修改内容。\n"
                "基于提供的证据判断回答是否准确、完整、安全。\n\n"
                "审查维度：\n" + "\n".join(dimension_descriptions) + "\n\n"
                '返回 JSON（仅 JSON，不要包含任何其他文本）：\n'
                '{"passed": true/false, "issues": [{"dimension": "...", "detail": "具体描述", "severity": "high/medium/low"}], "confidence": 0.0-1.0}'
            )

    def set_prompt_registry(self, prompt_registry: Any, version: Optional[str] = None) -> None:
        """运行时注入 PromptRegistry，并刷新 system prompt。"""
        self._prompt_registry = prompt_registry
        if version is not None:
            self._prompt_version = version
        self._load_registered_prompt()

    def _load_registered_prompt(self) -> None:
        if self._prompt_registry is None:
            return
        try:
            selection = self._prompt_registry.resolve("critic", self._prompt_version)
        except Exception as ex:
            logger.warning("Critic prompt registry load failed, using builtin prompt: %s", ex)
            return
        if selection.template:
            self._prompt_selection = selection
            self.system_prompt = selection.template

    def prompt_trace(self) -> Dict[str, str]:
        if self._prompt_selection is not None and hasattr(self._prompt_selection, "to_trace"):
            return self._prompt_selection.to_trace()
        return {
            "name": "critic",
            "version": "code",
            "requested_version": self._prompt_version or "code",
            "source": "critic_agent_class",
            "date": "",
            "changelog": "",
            "git_sha": os.getenv("DOCFLOW_GIT_SHA") or os.getenv("GIT_SHA") or os.getenv("COMMIT_SHA") or "",
        }

    def reset_circuit_breaker(self) -> None:
        """人工恢复熔断：重置计数并重新启用审查。"""
        self.consecutive_fail_count = 0
        self.disabled = False
        logger.info("Critic 熔断已人工恢复")

    async def review(
        self,
        question: str,
        answer: str,
        evidence_chunks: List[str],
        agent_used_context: str = "",
        *,
        schema: Optional[Dict[str, Any]] = None,
        doc_sections: Optional[List[str]] = None,
        business_rules: Optional[Dict[str, Any]] = None,
    ) -> CriticResult:
        """审查 Agent 回答质量，返回结构化判定结果。

        Args:
            question: 用户原始问题
            answer: Agent 生成的回答
            evidence_chunks: 检索到的原始文档证据片段
            agent_used_context: Agent 实际使用的格式化上下文（交叉验证用）
            schema: R-SR02 JSON Schema 校验规则
            doc_sections: R-SR02 文档章节索引
            business_rules: R-SR02 业务规则配置

        Returns:
            CriticResult: 包含 passed、issues、severity、confidence
        """
        if self.disabled:
            return CriticResult(passed=True, issues=[], confidence=1.0,
                               raw_response="critic_disabled")

        # ── Phase 1: 确定性规则检查（R-SR02）──
        rule_hits: List[RuleHit] = []
        if self._rule_evaluator is not None:
            try:
                from agents.rule_evaluator import RuleHit as _RuleHit  # noqa: F811
                rule_result = await self._rule_evaluator.evaluate(
                    answer=answer,
                    evidence_chunks=evidence_chunks,
                    schema=schema,
                    doc_sections=doc_sections,
                    business_rules=business_rules,
                )
                rule_hits = rule_result.hits

                # 如果有 high severity 的规则命中 → 直接返回不通过
                if rule_result.has_high:
                    issues = [
                        CriticIssue(dimension=h.dimension, detail=h.detail, severity=h.severity)
                        for h in rule_hits
                    ]
                    return CriticResult(
                        passed=False,
                        issues=issues,
                        severity="high",
                        confidence=1.0,
                        raw_response=f"rule_evaluator: {len(rule_hits)} hits [{', '.join(h.rule_id for h in rule_hits)}]",
                    )
            except Exception as ex:
                logger.warning("RuleEvaluator 执行异常，降级跳过: %s", ex)

        # ── Phase 2: LLM 语义评估（原有逻辑）──

        # 构建审查 prompt
        evidence_text = "\n---\n".join(
            f"[证据片段 {i+1}]\n{chunk}" for i, chunk in enumerate(evidence_chunks)
        ) if evidence_chunks else "（无文档证据）"

        review_prompt = f"""请审查以下回答。

【用户问题】
{question}

【文档证据】
{evidence_text}

【Agent 回答】
{answer}"""

        if agent_used_context:
            review_prompt += f"""

【Agent 使用的上下文】
{agent_used_context}"""

        # R-SR01: 矛盾关键词扫描 → 注入 prompt 辅助 LLM 判断
        contradiction_hints = _scan_contradiction_patterns(answer)
        if contradiction_hints:
            hints_text = "\n".join(
                f"  - [{h['pattern']}] 位置 {h['location']}: ...{h['text'][-60:]}"
                for h in contradiction_hints[:5]  # 最多 5 条
            )
            review_prompt += f"""

【逻辑一致性辅助提示】
以下段落被正则标记为可能矛盾，请重点审查这些位置的逻辑自洽性：
{hints_text}
注意：逻辑一致性问题的 severity 为 medium，除非矛盾涉及安全/合规等 critical 领域。"""

        # 调用 LLM
        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=512,
                system=self.system_prompt,
                messages=[{"role": "user", "content": review_prompt}],
            )
            raw = resp.content[0].text
        except Exception as ex:
            logger.error(f"Critic LLM 调用失败: {ex}")
            # LLM 调用失败时降级：直接通过（不阻塞用户）
            return CriticResult(passed=True, issues=[], confidence=0.0,
                               raw_response=f"llm_error: {ex}")

        # 解析 JSON
        try:
            data = _safe_parse_json(raw)
        except ValueError as ex:
            logger.warning(f"Critic JSON 解析失败，降级为通过: {ex}")
            return CriticResult(passed=True, issues=[], confidence=0.0,
                               raw_response=raw)

        # 构建结构化结果
        passed = data.get("passed", True)
        issues_data = data.get("issues", [])
        issues = [
            CriticIssue(
                dimension=issue.get("dimension", "accuracy"),
                detail=issue.get("detail", ""),
                severity=issue.get("severity", "medium"),
            )
            for issue in issues_data
        ]

        # 计算最高严重级别
        severity_order = {"low": 0, "medium": 1, "high": 2}
        max_severity = "low"
        for issue in issues:
            if severity_order.get(issue.severity, 0) > severity_order.get(max_severity, 0):
                max_severity = issue.severity

        result = CriticResult(
            passed=passed,
            issues=issues,
            severity=max_severity,
            confidence=data.get("confidence", 0.5),
            raw_response=raw,
        )

        # ── 合并 Phase 1 规则命中（仅 low/medium，high 已在 Phase 1 直接返回）──
        if rule_hits:
            for h in rule_hits:
                result.issues.append(CriticIssue(
                    dimension=h.dimension, detail=h.detail, severity=h.severity
                ))
            from agents.rule_evaluator import deduplicate_issues
            result.issues = deduplicate_issues(result.issues)

        if not passed:
            logger.warning(
                f"Critic 不通过: severity={max_severity}, "
                f"issues={[f'{i.dimension}: {i.detail[:60]}' for i in issues]}"
            )
            # 更新跨请求熔断计数
            self.consecutive_fail_count += 1
            if self.consecutive_fail_count >= CRITIC_CONSECUTIVE_FAIL:
                logger.error(
                    f"Critic 跨请求连续 {self.consecutive_fail_count} 次不通过，触发熔断"
                )
                self.disabled = True
        else:
            # 通过时重置计数
            self.consecutive_fail_count = 0

        return result
