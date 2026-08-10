"""
来源标注与时效性服务（R-DRS04）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional


class SourceType(str, Enum):
    OFFICIAL_REGULATION = "official_regulation"
    MEDICAL_GUIDELINE = "medical_guideline"
    AUTHORITATIVE_ORG = "authoritative_org"
    ACADEMIC_RESEARCH = "academic_research"
    WEB_CRAWL = "web_crawl"
    LLM_KNOWLEDGE = "llm_knowledge"


class FreshnessStatus(str, Enum):
    CURRENT = "current"
    NEEDS_VERIFICATION = "needs_verification"
    POSSIBLY_OUTDATED = "possibly_outdated"
    UNKNOWN = "unknown"


@dataclass
class SourceAnnotation:
    source_type: SourceType = SourceType.LLM_KNOWLEDGE
    source_name: str = ""
    publisher: str = ""
    publish_date: Optional[datetime] = None
    retrieval_date: Optional[datetime] = None
    freshness_status: FreshnessStatus = FreshnessStatus.UNKNOWN


class SourceAttributionService:
    """来源标注服务。"""

    def annotate_knowledge_items(self, items: List[Dict]) -> List[SourceAnnotation]:
        """为知识库检索结果自动生成来源标注。"""
        annotations: List[SourceAnnotation] = []
        for item in items:
            doc_name = str(item.get("doc_name") or item.get("title") or item.get("filename") or "")
            source_type = self._infer_source_type(item)
            annotation = SourceAnnotation(
                source_type=source_type,
                source_name=doc_name,
                publisher=str(item.get("publisher") or item.get("author") or ""),
                publish_date=self._parse_date(item.get("publish_date") or item.get("date")),
                retrieval_date=datetime.now(timezone.utc),
                freshness_status=FreshnessStatus.UNKNOWN,
            )
            annotation.freshness_status = self.compute_freshness(annotation.publish_date)
            annotations.append(annotation)
        return annotations

    def annotate_web_results(self, results: List[Dict]) -> List[SourceAnnotation]:
        """为 Web 搜索结果自动生成来源标注。"""
        annotations: List[SourceAnnotation] = []
        for item in results:
            annotation = SourceAnnotation(
                source_type=SourceType.WEB_CRAWL,
                source_name=str(item.get("title") or item.get("url") or ""),
                publisher=str(item.get("source") or ""),
                retrieval_date=datetime.now(timezone.utc),
                freshness_status=FreshnessStatus.UNKNOWN,
            )
            annotations.append(annotation)
        return annotations

    def format_annotation(self, annotation: SourceAnnotation) -> str:
        """格式化为可嵌入回答的 Markdown 文本。"""
        icons = {
            SourceType.OFFICIAL_REGULATION: "📜",
            SourceType.MEDICAL_GUIDELINE: "🏥",
            SourceType.AUTHORITATIVE_ORG: "🏛️",
            SourceType.ACADEMIC_RESEARCH: "📄",
            SourceType.WEB_CRAWL: "🌐",
            SourceType.LLM_KNOWLEDGE: "💡",
        }
        icon = icons.get(annotation.source_type, "📎")
        freshness_mark = {
            FreshnessStatus.CURRENT: "✅",
            FreshnessStatus.NEEDS_VERIFICATION: "⚠️",
            FreshnessStatus.POSSIBLY_OUTDATED: "❗",
            FreshnessStatus.UNKNOWN: "📅",
        }.get(annotation.freshness_status, "")

        parts = [f"{icon} 来源：{annotation.source_name}"]
        if annotation.publisher:
            parts[0] += f"（{annotation.publisher}"
            if annotation.publish_date:
                parts[0] += f"，{annotation.publish_date.strftime('%Y-%m-%d')}"
            parts[0] += "）"
        if annotation.retrieval_date and annotation.source_type == SourceType.WEB_CRAWL:
            parts.append(f"检索日期：{annotation.retrieval_date.strftime('%Y-%m-%d')}")
        parts.append(f"{freshness_mark} {annotation.freshness_status.value}")
        return " ".join(parts)

    @staticmethod
    def compute_freshness(publish_date: Optional[datetime]) -> FreshnessStatus:
        if publish_date is None:
            return FreshnessStatus.UNKNOWN
        now = datetime.now(timezone.utc)
        age_days = (now - publish_date).days
        if age_days <= 365:
            return FreshnessStatus.CURRENT
        if age_days <= 1095:
            return FreshnessStatus.NEEDS_VERIFICATION
        return FreshnessStatus.POSSIBLY_OUTDATED

    @staticmethod
    def _infer_source_type(item: Dict) -> SourceType:
        item_type = str(item.get("source_type") or item.get("type") or "").lower()
        if "regulation" in item_type or "law" in item_type:
            return SourceType.OFFICIAL_REGULATION
        if "guideline" in item_type or "guide" in item_type:
            return SourceType.MEDICAL_GUIDELINE
        if "org" in item_type or "official" in item_type:
            return SourceType.AUTHORITATIVE_ORG
        if "paper" in item_type or "research" in item_type:
            return SourceType.ACADEMIC_RESEARCH
        return SourceType.LLM_KNOWLEDGE

    @staticmethod
    def _parse_date(value) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        for fmt in ["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d", "%Y%m%d"]:
            try:
                return datetime.strptime(str(value)[:19], fmt)
            except (ValueError, IndexError):
                continue
        return None
