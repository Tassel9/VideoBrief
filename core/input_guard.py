"""输入内容安全过滤器（Input Guardrail — L1）。

两级过滤：
  Level 1 — 规则级（< 1ms）：敏感词 + 正则模式匹配
  Level 2 — 模型级（< 500ms，可选）：外部 moderation API

设计原则：
  - 先于 LLM 调用执行，拦截有害输入，不消耗 Token
  - fail-open：过滤层自身失败时放行，记录告警
  - 规则级零外部依赖，模型级可选启用
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── 内置正则模式（零依赖）─────────────────────────────────────────────────────

_INLINE_PATTERNS: List[tuple[str, re.Pattern]] = [
    # SQL 注入特征
    ("sql_injection", re.compile(
        r"(?i)(\b(?:select|insert|update|delete|drop|alter|truncate|exec|execute|union)\b"
        r".{0,20}\b(?:from|into|table|database|where|set)\b)"
    )),
    # XSS 特征
    ("xss_script", re.compile(
        r"(?i)<script[^>]*>.*?</script>"
    )),
    ("xss_event", re.compile(
        r"(?i)on(?:load|click|error|mouseover|focus|blur)\s*="
    )),
    # 路径遍历
    ("path_traversal", re.compile(
        r"(?:\.\./|\.\.\\|/etc/passwd|/etc/shadow|C:\\Windows\\System32)"
    )),
    # 超长重复模式（同一短语重复 >50 次，疑似 prompt 填充攻击）
    ("token_flood", re.compile(
        r'(.{10,50}?)\1{50,}'
    )),
]

# ── 默认词库路径 ──────────────────────────────────────────────────────────────

def _default_terms_path() -> str:
    return os.getenv(
        "INPUT_GUARD_TERMS_PATH",
        str(Path(__file__).resolve().parent.parent / "config" / "input_guard" / "blocked_terms.json"),
    )


@dataclass
class InputGuardResult:
    """输入内容安全过滤结果"""
    allowed: bool = True                   # 是否放行
    blocked_reason: str = ""               # 拦截原因（allowed=False 时）
    matched_rule: str = ""                 # 命中的规则名
    matched_term: str = ""                 # 命中的具体敏感词/模式（脱敏后）
    confidence: float = 1.0               # 置信度（规则级=1.0，模型级=API返回值）
    risk_tags: List[str] = field(default_factory=list)  # 风险标签
    latency_ms: float = 0.0               # 过滤耗时
    source: str = "rule"                   # "rule" | "moderation_api" | "injection_detector"


class InputGuard:
    """输入内容安全过滤器。

    两级过滤（可配置）：
      Level 1 — 规则级（< 1ms）：敏感词 + 正则模式
      Level 2 — 模型级（< 500ms，可选）：外部 moderation API
    """

    def __init__(
        self,
        *,
        blocked_terms_path: Optional[str] = None,
        moderation_endpoint: Optional[str] = None,
        moderation_api_key: Optional[str] = None,
        moderation_enabled: bool = False,
    ):
        self._terms_path = blocked_terms_path or _default_terms_path()
        self._moderation_endpoint = moderation_endpoint or os.getenv("INPUT_GUARD_MODERATION_ENDPOINT", "").strip()
        self._moderation_api_key = moderation_api_key or os.getenv("INPUT_GUARD_MODERATION_API_KEY", "").strip()
        self._moderation_enabled = moderation_enabled or (
            os.getenv("INPUT_GUARD_MODERATION_ENABLED", "0").lower() in ("1", "true", "yes")
        )
        self._injection_enabled = os.getenv("INPUT_GUARD_INJECTION_ENABLED", "0").lower() in ("1", "true", "yes")

        self._terms: Dict[str, Dict[str, List[str]]] = {"categories": {}}
        self._compiled_terms: Dict[str, List[re.Pattern]] = {}
        self._load_terms()

        # InjectionDetector（Phase 2 时注入，延迟初始化）
        self._injection_detector: Any = None

    # ── 公开 API ────────────────────────────────────────────────────────────

    async def check(self, message: str, context: Optional[Dict[str, Any]] = None) -> InputGuardResult:
        """执行两级过滤，返回 InputGuardResult。"""
        t0 = time.monotonic()

        # Level 1: 规则级（同步，< 1ms）
        rule_result = self._check_rules(message)
        if not rule_result.allowed:
            rule_result.latency_ms = (time.monotonic() - t0) * 1000
            return rule_result

        # Phase 2: InjectionDetector 语义检测（可选）
        if self._injection_enabled and self._injection_detector is not None:
            try:
                injection_result = self._injection_detector.detect(message)
                if injection_result.risk_tags:
                    rule_result.risk_tags.extend(injection_result.risk_tags)
                    rule_result.source = "injection_detector"
            except Exception as ex:
                logger.warning("InjectionDetector failed, fail-open: %s", ex)

        # Level 2: 模型级 moderation API（异步，可选）
        if self._moderation_enabled and self._moderation_endpoint:
            try:
                mod_result = await self._check_moderation(message)
                if not mod_result.allowed:
                    mod_result.latency_ms = (time.monotonic() - t0) * 1000
                    return mod_result
            except Exception as ex:
                logger.error("Moderation API failed, fail-open: %s", ex)

        rule_result.latency_ms = (time.monotonic() - t0) * 1000
        return rule_result

    def reload(self) -> None:
        """热加载词库（修改 JSON 后调用，无需重启）。"""
        self._load_terms()
        logger.info("InputGuard 词库已重新加载")

    def inject_injection_detector(self, detector: Any) -> None:
        """Phase 2：注入 InjectionDetector 实例。"""
        self._injection_detector = detector
        logger.info("InjectionDetector 已注入 InputGuard")

    # ── 规则级过滤 ──────────────────────────────────────────────────────────

    def _check_rules(self, message: str) -> InputGuardResult:
        """Level 1: 规则级过滤。"""
        msg_lower = message.lower()

        # 1. 关键词匹配
        for cat_name, cat_data in self._terms.get("categories", {}).items():
            terms = cat_data.get("terms", [])
            for term in terms:
                if term.lower() in msg_lower:
                    return InputGuardResult(
                        allowed=False,
                        blocked_reason=f"命中等效词: {term}",
                        matched_rule=cat_name,
                        matched_term=term,
                        confidence=1.0,
                        source="rule",
                    )

        # 2. 编译正则匹配
        for cat_name, patterns in self._compiled_terms.items():
            for pattern in patterns:
                if pattern.search(message):
                    match_text = pattern.search(message).group()  # type: ignore
                    return InputGuardResult(
                        allowed=False,
                        blocked_reason=f"命中模式: {pattern.pattern[:60]}",
                        matched_rule=cat_name,
                        matched_term=match_text[:50],
                        confidence=1.0,
                        source="rule",
                    )

        # 3. 内置正则模式
        for rule_name, pattern in _INLINE_PATTERNS:
            if pattern.search(message):
                return InputGuardResult(
                    allowed=False,
                    blocked_reason=f"命中安全模式: {rule_name}",
                    matched_rule=rule_name,
                    matched_term="",
                    confidence=1.0,
                    source="rule",
                )

        return InputGuardResult(allowed=True, source="rule")

    # ── 模型级过滤 ──────────────────────────────────────────────────────────

    async def _check_moderation(self, message: str) -> InputGuardResult:
        """Level 2: 调用外部 moderation API（OpenAI 兼容格式）。"""
        import httpx

        timeout = float(os.getenv("INPUT_GUARD_MODERATION_TIMEOUT", "2.0"))
        threshold = float(os.getenv("INPUT_GUARD_MODERATION_THRESHOLD", "0.5"))

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
                resp = await client.post(
                    self._moderation_endpoint,
                    json={"input": message},
                    headers={
                        "Authorization": f"Bearer {self._moderation_api_key}",
                        "Content-Type": "application/json",
                    },
                )
                if resp.status_code != 200:
                    logger.warning("Moderation API HTTP %d, fail-open", resp.status_code)
                    return InputGuardResult(allowed=True, source="moderation_api")

                data = resp.json()
                results = data.get("results", [])
                if not results:
                    return InputGuardResult(allowed=True, source="moderation_api")

                result = results[0]
                flagged = result.get("flagged", False)
                if not flagged:
                    return InputGuardResult(allowed=True, source="moderation_api")

                categories = result.get("categories", {})
                scores = result.get("category_scores", {})
                flagged_cats = [cat for cat, flag in categories.items() if flag]

                # 检查是否超过阈值
                over_threshold = [
                    cat for cat in flagged_cats
                    if scores.get(cat, 0.0) >= threshold
                ]

                if over_threshold:
                    max_cat = max(over_threshold, key=lambda c: scores.get(c, 0.0))
                    return InputGuardResult(
                        allowed=False,
                        blocked_reason=f"内容审核标记: {', '.join(over_threshold)}",
                        matched_rule="moderation_api",
                        confidence=scores.get(max_cat, 1.0),
                        risk_tags=[f"moderation:{cat}" for cat in over_threshold],
                        source="moderation_api",
                    )

                return InputGuardResult(allowed=True, source="moderation_api")

        except Exception as ex:
            logger.error("Moderation API error (fail-open): %s", ex)
            return InputGuardResult(allowed=True, source="moderation_api")

    # ── 词库加载 ────────────────────────────────────────────────────────────

    def _load_terms(self) -> None:
        """从 JSON 加载敏感词库并预编译正则。"""
        try:
            path = Path(self._terms_path)
            if not path.exists():
                logger.warning("InputGuard 词库文件不存在: %s，使用空库", path)
                self._terms = {"categories": {}}
                self._compiled_terms = {}
                return

            with open(path, "r", encoding="utf-8") as f:
                self._terms = json.load(f)

            # 预编译正则模式
            self._compiled_terms = {}
            for cat_name, cat_data in self._terms.get("categories", {}).items():
                patterns = cat_data.get("patterns", [])
                if patterns:
                    compiled = []
                    for pattern_str in patterns:
                        try:
                            compiled.append(re.compile(pattern_str, re.IGNORECASE))
                        except re.error as ex:
                            logger.warning("InputGuard 正则编译失败 (%s): %s", pattern_str[:40], ex)
                    if compiled:
                        self._compiled_terms[cat_name] = compiled

            total_terms = sum(
                len(cat.get("terms", []))
                for cat in self._terms.get("categories", {}).values()
            )
            logger.info(
                "InputGuard 词库已加载: %d 词 (%s)",
                total_terms,
                ", ".join(self._terms.get("categories", {}).keys()),
            )

        except Exception as ex:
            logger.error("InputGuard 词库加载失败: %s", ex)
            self._terms = {"categories": {}}
            self._compiled_terms = {}

    @classmethod
    def from_config(cls) -> "InputGuard":
        """从环境变量创建 InputGuard 实例。"""
        return cls(
            blocked_terms_path=os.getenv("INPUT_GUARD_TERMS_PATH"),
            moderation_endpoint=os.getenv("INPUT_GUARD_MODERATION_ENDPOINT", "").strip() or None,
            moderation_api_key=os.getenv("INPUT_GUARD_MODERATION_API_KEY", "").strip() or None,
            moderation_enabled=os.getenv("INPUT_GUARD_MODERATION_ENABLED", "0").lower() in ("1", "true", "yes"),
        )


# ── Phase 2: InjectionDetector ────────────────────────────────────────────────

@dataclass
class InjectionDetectionResult:
    """注入检测结果"""
    risk_tags: List[str] = field(default_factory=list)
    max_similarity: float = 0.0
    matched_pattern: str = ""


class InjectionDetector:
    """基于向量相似度的 Prompt Injection 语义检测器（Phase 2）。

    使用 ChromaDB 临时 collection 存储已知注入 pattern 的 embedding。
    用户输入与 pattern 库做余弦相似度匹配，相似度超过阈值标记风险。

    注意：不直接拦截，而是标记 risk_tags 供下游强化审查。
    """

    def __init__(
        self,
        *,
        patterns_path: Optional[str] = None,
        chroma_client: Any = None,
        threshold: Optional[float] = None,
    ):
        self._threshold = threshold if threshold is not None else float(
            os.getenv("INPUT_GUARD_INJECTION_THRESHOLD", "0.85")
        )
        self._patterns_path = patterns_path or os.getenv(
            "INPUT_GUARD_INJECTION_PATTERNS_PATH",
            str(Path(__file__).resolve().parent.parent / "config" / "input_guard" / "injection_patterns.jsonl"),
        )
        self._chroma_client = chroma_client
        self._patterns: List[str] = []
        self._collection: Any = None
        self._initialized = False

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self._load_patterns()
        self._init_collection()
        self._initialized = True

    def _load_patterns(self) -> None:
        """从 JSONL 加载注入 pattern。"""
        try:
            path = Path(self._patterns_path)
            if not path.exists():
                logger.warning("InjectionDetector pattern 文件不存在: %s", path)
                return
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            data = json.loads(line)
                            text = data.get("text", "") or data.get("pattern", "")
                            if text:
                                self._patterns.append(text)
                        except json.JSONDecodeError:
                            self._patterns.append(line)
        except Exception as ex:
            logger.error("InjectionDetector pattern 加载失败: %s", ex)

    def _init_collection(self) -> None:
        """初始化 ChromaDB 临时 collection。"""
        if not self._patterns:
            return
        try:
            if self._chroma_client is None:
                try:
                    import chromadb
                    self._chroma_client = chromadb.Client(
                        chromadb.config.Settings(
                            anonymized_telemetry=False,
                            is_persistent=False,
                        )
                    )
                except ImportError:
                    logger.warning("chromadb 不可用，InjectionDetector 降级为纯规则模式")
                    return

            collection_name = "input_guard_injection_patterns"
            try:
                self._chroma_client.delete_collection(collection_name)
            except Exception:
                pass
            self._collection = self._chroma_client.create_collection(
                name=collection_name,
                metadata={"description": "DocFlow Input Guard - Injection Pattern Embeddings"},
            )
            # 添加 pattern embeddings
            ids = [f"pat_{i}" for i in range(len(self._patterns))]
            self._collection.add(
                documents=self._patterns,
                ids=ids,
            )
            logger.info("InjectionDetector 已加载 %d 条注入 pattern", len(self._patterns))
        except Exception as ex:
            logger.error("InjectionDetector collection 初始化失败: %s", ex)
            self._collection = None

    def detect(self, message: str) -> InjectionDetectionResult:
        """检测输入是否与已知注入 pattern 语义相似。"""
        self._ensure_initialized()
        if not self._patterns or self._collection is None:
            return InjectionDetectionResult()

        try:
            results = self._collection.query(
                query_texts=[message],
                n_results=min(3, len(self._patterns)),
            )
            distances = results.get("distances", [[]])[0]
            if not distances:
                return InjectionDetectionResult()

            min_dist = min(distances)
            # ChromaDB 默认使用 L2 距离（越小越相似），转换为相似度：
            # similarity ≈ 1 / (1 + distance)
            similarity = 1.0 / (1.0 + min_dist)

            if similarity >= self._threshold:
                best_idx = distances.index(min_dist)
                docs = results.get("documents", [[]])[0]
                matched = docs[best_idx] if best_idx < len(docs) else ""
                return InjectionDetectionResult(
                    risk_tags=["possible_injection"],
                    max_similarity=similarity,
                    matched_pattern=matched[:100],
                )
        except Exception as ex:
            logger.warning("InjectionDetector query 失败: %s", ex)

        return InjectionDetectionResult()
