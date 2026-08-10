"""Deterministic tool pre-filter for ReAct function-calling paths.

Narrows 15+ tools to 3-5 candidates before handing them to the LLM
for final function-calling selection (R-TRS01).

Also provides data_source routing for hybrid structured+unstructured
retrieval (R-HSR01): SQL / RAG / hybrid classification.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class ToolFilterResult:
    candidates: List[Dict[str, Any]]
    total_before: int
    total_after: int
    rules_hit: List[str] = field(default_factory=list)
    reason: str = ""


class ToolRouter:
    """Deterministic tool pre-filter for ReAct function-calling paths."""

    # ── keyword → English intent tag ──────────────────────────────────────
    _KW_MAP: Dict[str, str] = {
        "搜索": "search", "查询": "search", "找": "search", "搜": "search",
        "摘要": "summarize", "总结": "summarize", "概括": "summarize",
        "关键词": "keywords", "实体": "entity",
        "纠错": "proofread", "错别字": "proofread", "润色": "proofread",
        "文档": "document", "制度": "policy", "合同": "contract",
        "接口": "api", "字段": "field",
        "之前": "memory", "刚才": "memory", "上次": "memory", "历史": "memory",
        "代码": "code", "运行": "run", "文件": "file",
        "联网": "web", "最新": "web", "生成": "generate",
    }

    # ── entity regex (shared with R-RAG11 rag_query_router) ───────────────
    _ENTITY_RE = re.compile(
        r"\b(?:[A-Z]{1,12}(?:-[A-Z]{0,8})?-\d{3,4}(?:-\d{3})?|"
        r"[A-Z]{2,}\d+(?:-\d+)?|"
        r"[A-Z_]{4,})"
    )

    # ── quick-intent → favoured tool names ─────────────────────────────────
    _INTENT_TOOLS: Dict[str, List[str]] = {
        "search":   ["knowledge_search", "doc_search", "web_search", "agent_memory_search"],
        "generate": ["doc_summarize", "doc_keywords", "doc_proofread", "doc_outline"],
        "manage":   ["connect_mcp", "disconnect_mcp", "list_mcp_tools"],
        "code":     ["read_file", "write_file", "run_command", "search_text"],
    }

    def __init__(self, threshold: int = 3, max_candidates: int = 5):
        self.threshold = threshold
        self.max_candidates = max_candidates
        self._load_data_source_rules()

    # ── public API ─────────────────────────────────────────────────────────

    def filter_candidates(
        self,
        message: str,
        tools: List[Dict[str, Any]],
        *,
        agent_type: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> ToolFilterResult:
        """Pre-filter tools before LLM function calling.

        Only activates when ``len(tools) > self.threshold``.
        Returns all tools unchanged if filtering produces empty candidates.
        """
        if len(tools) <= self.threshold:
            return ToolFilterResult(
                candidates=tools,
                total_before=len(tools),
                total_after=len(tools),
                reason="below_threshold",
            )

        rules_hit: List[str] = []
        scored: List[tuple[Dict[str, Any], int]] = []

        for tool_def in tools:
            func = tool_def.get("function", {})
            name = func.get("name", "")
            desc = (func.get("description", "") or "").lower()
            tags = func.get("tags", []) or []

            score = 0

            # Rule 1 — keyword
            keywords = self._extract_keywords(message)
            for kw in keywords:
                if kw.lower() in desc or kw.lower() in name or kw.lower() in " ".join(tags).lower():
                    score += 2
                    rules_hit.append(f"keyword:{kw}")

            # Rule 2 — entity
            entities = self._extract_entities(message)
            for ent in entities:
                if ent.lower() in desc or ent.lower() in name:
                    score += 3
                    rules_hit.append(f"entity:{ent}")

            # Rule 3 — intent boost
            intent = self._quick_intent(message)
            if name in self._INTENT_TOOLS.get(intent, []):
                score += 2
                rules_hit.append(f"intent:{intent}")

            # Rule 4 — context exclusion
            if context:
                if name == "web_search" and not context.get("web_search_enabled"):
                    score -= 100
                    rules_hit.append("context:web_search_disabled")

            scored.append((tool_def, score))

        # Sort by score desc, take top N
        scored.sort(key=lambda x: x[1], reverse=True)
        candidates = [t for t, s in scored[:self.max_candidates] if s >= 0]

        # Fallback — all filtered out
        if not candidates:
            return ToolFilterResult(
                candidates=tools,
                total_before=len(tools),
                total_after=len(tools),
                rules_hit=rules_hit,
                reason="all_filtered_out",
            )

        return ToolFilterResult(
            candidates=candidates,
            total_before=len(tools),
            total_after=len(candidates),
            rules_hit=rules_hit,
            reason="filtered",
        )

    # ── helpers ────────────────────────────────────────────────────────────

    @classmethod
    def _extract_keywords(cls, message: str) -> List[str]:
        keywords: List[str] = []
        msg = message.lower()
        for cn, en in cls._KW_MAP.items():
            if cn.lower() in msg or en.lower() in msg:
                keywords.append(en)
        return list(dict.fromkeys(keywords))

    @classmethod
    def _extract_entities(cls, message: str) -> List[str]:
        return cls._ENTITY_RE.findall(message or "")

    @staticmethod
    def _quick_intent(message: str) -> str:
        msg = (message or "").lower()
        if any(w in msg for w in ("搜索", "搜", "查", "找", "query", "search", "检索")):
            return "search"
        if any(w in msg for w in ("生成", "创建", "写", "摘要", "总结", "generate", "create")):
            return "generate"
        if any(w in msg for w in ("运行", "执行", "代码", "run", "code", "test")):
            return "code"
        if any(w in msg for w in ("连接", "断开", "mcp", "connect")):
            return "manage"
        return "search"

    # ── data_source 路由（R-HSR01）───────────────────────────────────────────

    def _load_data_source_rules(self) -> None:
        """从 config/query_routing.yaml 加载 data_source 路由规则。"""
        import yaml
        _default_aggregation = [
            "最多", "最少", "最高", "最低", "平均", "总和", "合计", "排名", "排序",
            r"\btop\s*\d*\b", r"\bhow many\b", r"\b(count|sum|average|mean|highest|lowest|max(?:imum)?|min(?:imum)?)\b",
            r"\b(correlation|trend|sheet|hidden|named range|filter(?:ed)?|protected|chart|image|formula)\b",
        ]
        _default_comparison = ["同比", "环比", "对比", "增长", "下降", "变化", r"\b(compare|comparison|difference|change|growth|decline)\b"]
        _default_data_kw = [
            "销售额", "收入", "利润", "订单", "库存", "用户数", "数量", "金额", "价格", "指标", "数字", "数据",
            r"\b(sales|revenue|profit|orders?|inventory|users?|count|amount|price|metric|data|rows?|cells?)\b",
        ]
        _default_analysis_kw = ["原因", "为什么", "分析", "因素", "导致", "解读", "影响", "复盘", r"\b(why|reason|analy[sz]e|factor|cause|impact|explain)\b"]

        try:
            config_path = Path(__file__).resolve().parent.parent / "config" / "query_routing.yaml"
            if config_path.exists():
                with open(config_path, "r", encoding="utf-8") as f:
                    rules = yaml.safe_load(f) or {}
                ds = rules.get("data_source_routing", {})
                so = ds.get("structured_only", {}).get("keywords", {})
                hb = ds.get("hybrid", {}).get("require_both", {})
                self._structured_kw_aggregation = so.get("aggregation", _default_aggregation)
                self._structured_kw_comparison = so.get("comparison", _default_comparison)
                self._hybrid_data_kw = hb.get("data_keywords", _default_data_kw)
                self._hybrid_analysis_kw = hb.get("analysis_keywords", _default_analysis_kw)
                self._compile_data_source_patterns()
                return
        except Exception:
            pass
        self._structured_kw_aggregation = _default_aggregation
        self._structured_kw_comparison = _default_comparison
        self._hybrid_data_kw = _default_data_kw
        self._hybrid_analysis_kw = _default_analysis_kw
        self._compile_data_source_patterns()

    @staticmethod
    def _compile_patterns(values: List[str]) -> List[re.Pattern[str]]:
        compiled: List[re.Pattern[str]] = []
        for value in values:
            try:
                compiled.append(re.compile(str(value), re.IGNORECASE))
            except re.error:
                compiled.append(re.compile(re.escape(str(value)), re.IGNORECASE))
        return compiled

    def _compile_data_source_patterns(self) -> None:
        self._structured_aggregation_patterns = self._compile_patterns(self._structured_kw_aggregation)
        self._structured_comparison_patterns = self._compile_patterns(self._structured_kw_comparison)
        self._hybrid_data_patterns = self._compile_patterns(self._hybrid_data_kw)
        self._hybrid_analysis_patterns = self._compile_patterns(self._hybrid_analysis_kw)

    def route_data_source(self, message: str) -> "DataSourceRoute":
        """判断查询应走 SQL / RAG / 混合。

        优先使用 YAML 配置文件（config/query_routing.yaml），
        配置缺失时使用内置规则兜底。
        """
        from mcp.data_source_router import DataSourceRoute

        rules_hit: List[str] = []
        text = (message or "").lower()

        has_aggregation = any(pattern.search(text) for pattern in self._structured_aggregation_patterns)
        has_comparison = any(pattern.search(text) for pattern in self._structured_comparison_patterns)
        has_analysis = any(pattern.search(text) for pattern in self._hybrid_analysis_patterns)
        has_data = any(pattern.search(text) for pattern in self._hybrid_data_patterns)
        has_workbook_operation = bool(re.search(
            r"公式|工作表|隐藏|命名区域|筛选|保护|条件格式|图表|图片|formula|sheet|hidden|named range|filter|protected|chart|image",
            text,
            re.IGNORECASE,
        ))

        if (has_aggregation or has_comparison) and (not has_analysis or has_workbook_operation):
            rules_hit.append("data_source:structured_only")
            return DataSourceRoute(
                mode="structured_only",
                confidence=0.85,
                rules_hit=rules_hit,
                reason="aggregation/comparison keywords without analysis intent",
            )

        if has_data and has_analysis:
            rules_hit.append("data_source:hybrid")
            return DataSourceRoute(
                mode="hybrid",
                confidence=0.80,
                rules_hit=rules_hit,
                reason="both data and analysis keywords detected",
            )

        rules_hit.append("data_source:unstructured_only")
        return DataSourceRoute(
            mode="unstructured_only",
            confidence=0.90,
            rules_hit=rules_hit,
            reason="default to document/knowledge retrieval",
        )


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _flag_enabled(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes", "on")


def tool_prefilter_enabled() -> bool:
    return _flag_enabled("TOOL_PREFILTER_ENABLED", "1")


def tool_prefilter_threshold() -> int:
    return _env_int("TOOL_PREFILTER_THRESHOLD", 3)


def tool_prefilter_max_candidates() -> int:
    return _env_int("TOOL_PREFILTER_MAX_CANDIDATES", 5)
