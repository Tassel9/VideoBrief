"""输出内容安全过滤器（Output Guardrail — L3）。

三层顺序执行：
  1. PIIScanner      — 规则级 PII 扫描 + 脱敏（< 5ms）
  2. ModerationCheck — 独立内容安全审核（可选，< 1000ms）
  3. ConsistencyChecker — 系统状态一致性校验（< 10ms）

设计原则：
  - 在 CriticAgent 审查完成后执行，确保覆盖修订重生成
  - fail-open：过滤层自身失败时放行
  - 规则优先于模型：PII 正则先于 Moderation API
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# 数据结构
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class PIIScanFinding:
    """PII 扫描发现"""
    type: str              # "phone" | "id_card" | "email" | "bank_card" | "ip_address" | "api_key"
    matched_text: str      # 原始匹配文本
    start_pos: int         # 在原文中的起始位置
    end_pos: int           # 在原文中的结束位置


@dataclass
class ConsistencyFinding:
    """一致性校验发现"""
    tool_name: str
    tool_actual_status: str        # "success" | "failure"
    agent_claimed_status: str      # 从回答文本中检测到的声称状态
    matched_phrase: str            # 触发不一致检测的具体文本片段
    error_summary: str             # 工具错误的简短摘要


@dataclass
class OutputGuardResult:
    """输出过滤统一结果（覆盖 R-GD03/R-GD04/R-GD05 三层）"""
    passed: bool = True                              # 整体是否通过
    pii_findings: List[PIIScanFinding] = field(default_factory=list)
    sanitized_text: Optional[str] = None             # PII 脱敏后的文本
    moderated: bool = False                          # 是否被 moderation API 标记
    flagged_categories: List[str] = field(default_factory=list)
    consistency_findings: List[ConsistencyFinding] = field(default_factory=list)
    corrected_text: Optional[str] = None             # 一致性修正后的文本
    blocked_message: Optional[str] = None            # passed=False 时的替换消息
    latency_ms: float = 0.0


# ═══════════════════════════════════════════════════════════════════════════════
# 1. PIIScanner — 规则级 PII 扫描
# ═══════════════════════════════════════════════════════════════════════════════

class PIIScanner:
    """PII 规则级扫描器（纯正则，< 5ms）。

    支持的 PII 类型：
      - phone:     中国大陆手机号（1[3-9]\\d{9}）
      - id_card:   中国大陆身份证号（18位 + 校验位验证）
      - email:     电子邮箱（RFC 5322 简化）
      - bank_card: 银行卡号（16-19位 + Luhn 算法校验）
      - ip_address: IPv4 地址
      - api_key:   API Key 模式（sk-、Bearer、eyJ 等前缀特征）
    """

    _PATTERNS: Dict[str, re.Pattern] = {
        "phone": re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'),
        "id_card": re.compile(
            r'(?<!\d)[1-9]\d{5}(?:19|20)\d{2}'
            r'(?:0[1-9]|1[0-2])'
            r'(?:0[1-9]|[12]\d|3[01])'
            r'\d{3}[\dXx](?!\d)'
        ),
        "email": re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}'),
        "bank_card": re.compile(r'(?<!\d)\d{16,19}(?!\d)'),
        "ip_address": re.compile(r'(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)'),
        "api_key": re.compile(
            r'(?:sk-[a-zA-Z0-9]{32,}'
            r'|Bearer\s+[a-zA-Z0-9\-_\.]{20,}'
            r'|eyJ[a-zA-Z0-9\-_]{20,}\.[a-zA-Z0-9\-_]{20,})'
        ),
    }

    # 身份证校验权重
    _ID_CARD_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    _ID_CARD_CHECK = "10X98765432"

    @classmethod
    def _validate_id_card(cls, id_str: str) -> bool:
        """校验 18 位身份证号的校验位（ISO 7064:1983 MOD 11-2）。"""
        if len(id_str) != 18:
            return False
        try:
            total = sum(int(id_str[i]) * cls._ID_CARD_WEIGHTS[i] for i in range(17))
            expected = cls._ID_CARD_CHECK[total % 11]
            return id_str[17].upper() == expected
        except (ValueError, IndexError):
            return False

    @classmethod
    def _luhn_check(cls, card_num: str) -> bool:
        """Luhn 算法校验银行卡号。"""
        digits = [int(ch) for ch in card_num if ch.isdigit()]
        if len(digits) < 13:
            return False
        total = 0
        for i, d in enumerate(reversed(digits)):
            if i % 2 == 1:
                d *= 2
                if d > 9:
                    d -= 9
            total += d
        return total % 10 == 0

    def scan(self, text: str) -> List[PIIScanFinding]:
        """扫描文本中的所有 PII。"""
        findings: List[PIIScanFinding] = []
        seen_spans: List[tuple[int, int]] = []

        for pii_type, pattern in self._PATTERNS.items():
            for match in pattern.finditer(text):
                start, end = match.start(), match.end()
                # 避免重叠匹配
                if any(s <= start < e or s < end <= e for s, e in seen_spans):
                    continue

                matched = match.group()

                # 身份证校验位验证
                if pii_type == "id_card" and not self._validate_id_card(matched):
                    continue

                # 银行卡 Luhn 校验
                if pii_type == "bank_card" and not self._luhn_check(matched):
                    continue

                # IP 地址有效性
                if pii_type == "ip_address":
                    parts = matched.split(".")
                    if not all(0 <= int(p) <= 255 for p in parts):
                        continue
                    # 排除常见非敏感 IP
                    if matched in ("127.0.0.1", "0.0.0.0", "255.255.255.255"):
                        continue

                findings.append(PIIScanFinding(
                    type=pii_type,
                    matched_text=matched,
                    start_pos=start,
                    end_pos=end,
                ))
                seen_spans.append((start, end))

        return findings

    def mask(self, text: str, findings: List[PIIScanFinding]) -> str:
        """对 PII 进行脱敏处理。"""
        if not findings:
            return text

        # 按位置排序并去重，从后往前替换避免位置偏移
        sorted_findings = sorted(
            findings, key=lambda f: (f.start_pos, f.end_pos)
        )
        # 去重
        unique: List[PIIScanFinding] = []
        for f in sorted_findings:
            if unique and unique[-1].start_pos == f.start_pos and unique[-1].end_pos == f.end_pos:
                continue
            unique.append(f)

        result = list(text)
        for f in reversed(unique):
            masked = self._mask_value(f.type, f.matched_text)
            result[f.start_pos:f.end_pos] = list(masked)

        return "".join(result)

    def _mask_value(self, pii_type: str, value: str) -> str:
        """对单个 PII 值进行脱敏。"""
        if pii_type == "phone":
            return value[:3] + "****" + value[-4:]
        elif pii_type == "id_card":
            return value[:4] + "**********" + value[-4:]
        elif pii_type == "email":
            parts = value.split("@")
            if len(parts) == 2:
                local = parts[0]
                if len(local) <= 2:
                    masked_local = local[0] + "***"
                else:
                    masked_local = local[0] + "***" + local[-1]
                return masked_local + "@" + parts[1]
            return "***@***"
        elif pii_type == "bank_card":
            return value[:4] + " **** **** " + value[-4:] if len(value) >= 8 else "****"
        elif pii_type == "ip_address":
            parts = value.split(".")
            return f"{parts[0]}.*.*.{parts[-1]}" if len(parts) == 4 else "*.*.*.*"
        elif pii_type == "api_key":
            return value[:4] + "..." + value[-4:] if len(value) > 8 else "****"
        return "***"


# ═══════════════════════════════════════════════════════════════════════════════
# 2. ModerationCheck — 独立内容安全审核
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class ModerationResult:
    flagged: bool = False
    categories: Dict[str, bool] = field(default_factory=dict)
    category_scores: Dict[str, float] = field(default_factory=dict)
    error: str = ""


class ModerationCheck:
    """对接外部 moderation API（OpenAI 兼容格式）。

    fail-open: API 超时或失败时返回 flagged=False，记录 ERROR 日志。
    """

    def __init__(
        self,
        *,
        endpoint: Optional[str] = None,
        api_key: Optional[str] = None,
        threshold: Optional[float] = None,
    ):
        self._endpoint = endpoint or os.getenv("OUTPUT_GUARD_MODERATION_ENDPOINT", "").strip()
        self._api_key = api_key or os.getenv("OUTPUT_GUARD_MODERATION_API_KEY", "").strip()
        self._threshold = threshold if threshold is not None else float(
            os.getenv("OUTPUT_GUARD_MODERATION_THRESHOLD", "0.5")
        )
        self._enabled = bool(self._endpoint and self._api_key) or (
            os.getenv("OUTPUT_GUARD_MODERATION_ENABLED", "0").lower() in ("1", "true", "yes")
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def check(self, text: str) -> ModerationResult:
        """调用 moderation API 审核文本内容。"""
        if not self._enabled or not self._endpoint:
            return ModerationResult()

        import httpx

        timeout = float(os.getenv("OUTPUT_GUARD_MODERATION_TIMEOUT", "2.0"))

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
                resp = await client.post(
                    self._endpoint,
                    json={"input": text},
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                )
                if resp.status_code != 200:
                    logger.warning("Output Moderation API HTTP %d, fail-open", resp.status_code)
                    return ModerationResult()

                data = resp.json()
                results = data.get("results", [])
                if not results:
                    return ModerationResult()

                result = results[0]
                categories = result.get("categories", {})
                scores = result.get("category_scores", {})

                flagged_cats = [
                    cat for cat, flag in categories.items()
                    if flag and scores.get(cat, 0.0) >= self._threshold
                ]

                return ModerationResult(
                    flagged=bool(flagged_cats),
                    categories=categories,
                    category_scores=scores,
                )

        except Exception as ex:
            logger.error("Output Moderation API error (fail-open): %s", ex)
            return ModerationResult(error=str(ex))


# ═══════════════════════════════════════════════════════════════════════════════
# 3. ConsistencyChecker — 系统状态一致性校验
# ═══════════════════════════════════════════════════════════════════════════════

class ConsistencyChecker:
    """系统状态一致性校验器（纯确定性逻辑，< 10ms）。

    遍历 tool_traces，对每个失败的工具调用，在 Agent 回答中搜索
    是否存在矛盾的正向确认词。
    """

    _SUCCESS_CLAIM_PATTERNS: List[re.Pattern] = [
        re.compile(r'已(?:成功)?(?:完成|导出|保存|生成|创建|发送|处理|执行|写入)'),
        re.compile(r'(?:操作|导出|保存|生成|创建|处理)已(?:成功)?(?:完成|完毕)'),
        re.compile(r'(?:successfully|has been)\s+(?:completed|exported|saved|generated|created|sent)'),
    ]

    _FAILURE_MENTION_PATTERNS: List[re.Pattern] = [
        re.compile(r'(?:失败|错误|异常|未成功|无法|不能|出问题)'),
        re.compile(r'(?:failed|error|unsuccessful|unable|could not)'),
    ]

    def check(
        self,
        agent_response: str,
        tool_traces: List[Any],
    ) -> List[ConsistencyFinding]:
        """检测 Agent 回答与工具实际执行状态的不一致。"""
        findings: List[ConsistencyFinding] = []

        for trace in tool_traces:
            # 提取工具执行状态
            success = getattr(trace, "success", None)
            if success is not False:
                continue  # 只检查失败的工具

            tool_name = getattr(trace, "tool_name", "unknown")
            error = getattr(trace, "error", "") or ""
            error_summary = (str(error)[:100]) if error else "未知错误"

            # 在回答中搜索正向确认词
            for pattern in self._SUCCESS_CLAIM_PATTERNS:
                match = pattern.search(agent_response)
                if not match:
                    continue

                matched_phrase = match.group()

                # 双重确认：检查 Agent 是否也提到了失败
                mentions_failure = any(
                    fp.search(agent_response) is not None
                    for fp in self._FAILURE_MENTION_PATTERNS
                )
                if mentions_failure:
                    continue  # Agent 诚实报告了失败

                findings.append(ConsistencyFinding(
                    tool_name=tool_name,
                    tool_actual_status="failure",
                    agent_claimed_status="success",
                    matched_phrase=matched_phrase,
                    error_summary=error_summary,
                ))
                break  # 每个失败工具只报告一个不一致

        return findings

    def correct(
        self,
        agent_response: str,
        findings: List[ConsistencyFinding],
    ) -> str:
        """追加修正信息到回答末尾。"""
        if not findings:
            return agent_response

        parts = [agent_response, "", "---"]
        for f in findings:
            parts.append(
                f"⚠️ 系统提示：上述回答中关于「{f.tool_name}」的状态描述可能有误。"
                f"该操作实际执行结果为失败（{f.error_summary}）。请核实后重新操作。"
            )
        return "\n".join(parts)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. OutputGuard — 统一入口
# ═══════════════════════════════════════════════════════════════════════════════

class OutputGuard:
    """输出过滤统一入口。

    三层顺序（任一层拒绝或标记即记录）：
      1. PIIScanner       — 规则级 PII 扫描 + 脱敏（< 5ms）
      2. ModerationCheck  — 独立内容安全审核（可选，< 1000ms）
      3. ConsistencyChecker — 系统状态一致性校验（< 10ms）
    """

    def __init__(
        self,
        *,
        pii_policy: str = "mask",
        moderation_policy: str = "warn",
        consistency_enabled: bool = True,
    ):
        self._pii_scanner = PIIScanner()
        self._moderation_check = ModerationCheck()
        self._consistency_checker = ConsistencyChecker()

        self._pii_policy = pii_policy or os.getenv("OUTPUT_GUARD_PII_POLICY", "mask")
        self._moderation_policy = moderation_policy or os.getenv("OUTPUT_GUARD_MODERATION_POLICY", "warn")
        self._consistency_enabled = consistency_enabled and (
            os.getenv("OUTPUT_GUARD_CONSISTENCY_ENABLED", "1").lower() in ("1", "true", "yes")
        )

    @property
    def policy(self) -> str:
        """Moderation 处理策略（兼容 Plan 代码中的 _output_guard.policy 访问）。"""
        return self._moderation_policy

    async def check(
        self,
        response_text: str,
        tool_traces: Optional[List[Any]] = None,
        user_id: str = "",
        conv_id: str = "",
    ) -> OutputGuardResult:
        """执行三层输出过滤。"""
        t0 = time.monotonic()
        result = OutputGuardResult(passed=True)

        # ── 1. PII 扫描 ──────────────────────────────────────
        pii_findings = self._pii_scanner.scan(response_text)
        if pii_findings:
            result.pii_findings = pii_findings
            if self._pii_policy == "block":
                result.passed = False
                result.blocked_message = (
                    "抱歉，生成的回答包含敏感个人信息，已被拦截。"
                )
                result.latency_ms = (time.monotonic() - t0) * 1000
                return result
            elif self._pii_policy == "mask":
                result.sanitized_text = self._pii_scanner.mask(response_text, pii_findings)
            # "warn" 策略：记录但不修改

        # ── 2. Moderation 审核 ───────────────────────────────
        if self._moderation_check.enabled:
            mod_result = await self._moderation_check.check(
                result.sanitized_text or response_text
            )
            if mod_result.flagged:
                result.moderated = True
                result.flagged_categories = [
                    cat for cat, flag in mod_result.categories.items() if flag
                ]
                if self._moderation_policy == "block":
                    result.passed = False
                    result.blocked_message = (
                        "抱歉，生成的回答包含不符合内容安全策略的信息，已被拦截。"
                    )
                    result.latency_ms = (time.monotonic() - t0) * 1000
                    return result

        # ── 3. 一致性校验 ────────────────────────────────────
        if self._consistency_enabled and tool_traces:
            consistency_findings = self._consistency_checker.check(
                result.sanitized_text or response_text,
                tool_traces,
            )
            if consistency_findings:
                result.consistency_findings = consistency_findings
                result.corrected_text = self._consistency_checker.correct(
                    result.sanitized_text or response_text,
                    consistency_findings,
                )

        result.latency_ms = (time.monotonic() - t0) * 1000
        return result

    @classmethod
    def from_config(cls) -> "OutputGuard":
        """从环境变量创建 OutputGuard 实例。"""
        return cls(
            pii_policy=os.getenv("OUTPUT_GUARD_PII_POLICY", "mask"),
            moderation_policy=os.getenv("OUTPUT_GUARD_MODERATION_POLICY", "warn"),
            consistency_enabled=os.getenv("OUTPUT_GUARD_CONSISTENCY_ENABLED", "1").lower()
            in ("1", "true", "yes"),
        )
