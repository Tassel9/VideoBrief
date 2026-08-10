from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from core.tool_result_store import format_tool_observation


@dataclass
class ToolTrace:
    id: str
    request_id: str
    user_id: str
    conv_id: str
    step_index: int
    tool_name: str
    decision_reason: str
    params: Dict[str, Any]
    success: bool
    observation: str
    result_data: Any = None
    doc_id: Optional[str] = None
    error: Optional[str] = None
    latency_ms: float = 0.0
    cached: bool = False
    reranked: bool = False
    thought: str = ""  # Phase 1: LLM 推理文本（ReAct Thought 步骤）
    reasoning_content: str = ""
    scratchpad_snapshot: Optional[Dict[str, Any]] = None  # scratchpad 快照
    recovery_action: Optional[str] = None  # R-TRE03: 自动恢复动作（"retry"|"switch_tool"）
    guardrail_results: List[Dict[str, Any]] = field(default_factory=list)  # R-AUD03: 护栏检查结果

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ReActExecutionResult:
    request_id: str
    traces: List[ToolTrace] = field(default_factory=list)
    CONTEXT_ITEM_LIMIT = 4
    CONTEXT_PREVIEW_CHARS = 260
    MEDIA_QUERY_KEYWORDS = (
        "媒体",
        "音频",
        "录音",
        "语音",
        "声音",
        "转写",
        "转录",
        "听到",
        "audio",
        "media",
        "voice",
        "speech",
        "transcript",
        "asr",
    )
    # MM-RAG04: 新增 MODALITY_QUERY_KEYWORDS（与 DocumentKnowledgeBase 对齐）
    MODALITY_QUERY_KEYWORDS = {
        "audio": ("音频", "录音", "语音", "声音", "听到", "audio", "voice", "speech", "asr"),
        "image": (
            "图片", "图像", "截图", "照片", "image", "picture", "photo", "ocr",
            "架构图", "流程图", "白板", "扫描件", "扫描件表格", "图片表格",
            "审批单", "图表", "示意图", "结构图", "架构", "拓扑图",
            "拍照", "相片", "样图", "示例图", "配图",
        ),
        "video": ("视频", "录像", "video", "movie"),
    }
    MEDIA_EVIDENCE_FIELDS = (
        "media_id",
        "extraction_id",
        "user_id",
        "modality",
        "pipeline",
        "provider",
        "model",
        "filename",
        "start_ms",
        "end_ms",
        "timecode",
        "context_layer",
        "segment_index",
    )

    @property
    def used_tools(self) -> List[str]:
        return [trace.tool_name for trace in self.traces]

    @property
    def successful_tools(self) -> List[str]:
        return [trace.tool_name for trace in self.traces if trace.success]

    def trace_ids(self) -> List[str]:
        return [trace.id for trace in self.traces]

    def evidence_items(self, limit: int = 6) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for trace in self.traces:
            if not trace.success:
                continue
            for item in self._items_from_result(trace.result_data):
                source_type = item.get("source_type") or "tool_result"
                evidence = {
                    "trace_id": trace.id,
                    "tool_name": trace.tool_name,
                    "source_type": source_type,
                    "doc_id": item.get("doc_id") or trace.doc_id or "",
                    "title": item.get("title", ""),
                    "chunk": item.get("chunk", ""),
                    "score": item.get("score", ""),
                    "content_preview": str(item.get("content", ""))[:500],
                }
                metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                locator = item.get("locator") if isinstance(item.get("locator"), dict) else {
                    "block_id": metadata.get("block_id"),
                    "block_type": metadata.get("block_type"),
                    "page_number": metadata.get("page_number"),
                    "paragraph_index": metadata.get("paragraph_index"),
                    "sheet_name": metadata.get("sheet_name"),
                    "cell_range": metadata.get("cell_range"),
                    "table_index": metadata.get("table_index"),
                    "row_index": metadata.get("row_index"),
                    "sheet_index": metadata.get("sheet_index"),
                    "document_scope_id": metadata.get("document_scope_id"),
                    "structure_scope_id": metadata.get("structure_scope_id"),
                    "bbox": metadata.get("bbox"),
                }
                evidence["locator"] = {
                    key: value for key, value in locator.items() if value not in (None, "")
                }
                if source_type == "media_extraction":
                    for field in self.MEDIA_EVIDENCE_FIELDS:
                        evidence[field] = item.get(field, "")
                items.append(evidence)
                if len(items) >= limit:
                    return items
        return items

    def format_context(self, limit: int = 5) -> str:
        traces = [trace for trace in self.traces if trace.success][:limit]
        if not traces:
            return ""
        parts = ["[ReAct tool observations]"]
        for trace in traces:
            observation = self._format_context_observation(trace)
            parts.append(
                f"{trace.step_index}. action={trace.tool_name} "
                f"reason={trace.decision_reason} latency_ms={round(trace.latency_ms, 1)}\n"
                f"   observation={observation}"
            )
        parts.append("Use tool observations as grounded context. Prefer document/tool evidence over model guesses.")
        return "\n".join(parts)

    @staticmethod
    def _items_from_result(data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            if data.get("persisted") is True:
                return []
            nested_data = data.get("data")
            if isinstance(nested_data, dict) and nested_data.get("persisted") is True:
                return []
            if isinstance(data.get("results"), list):
                return [item for item in data["results"] if isinstance(item, dict)]
            return [data]
        return []

    @classmethod
    def _format_context_observation(cls, trace: ToolTrace) -> str:
        items = cls._items_from_result(trace.result_data)
        if not items:
            return trace.observation[:900]

        query = str(trace.params.get("query") or "")
        ordered_items = cls._prioritize_context_items(query, items)
        snippets = []
        seen = set()
        for item in ordered_items:
            content = cls._compact_text(item.get("content") or item.get("content_preview") or "")
            if not content:
                continue
            dedupe_key = (
                item.get("source_type") or "tool_result",
                item.get("filename") or item.get("title") or "",
                content[:160],
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            snippets.append(f"{len(snippets) + 1}. {cls._context_label(item)} | {content}")
            if len(snippets) >= cls.CONTEXT_ITEM_LIMIT:
                break

        if snippets:
            return "\n   ".join(snippets)
        return trace.observation[:900]

    @classmethod
    def _prioritize_context_items(cls, query: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not cls._is_media_query(query):
            return items

        def priority(index_and_item: tuple[int, Dict[str, Any]]) -> tuple[int, int]:
            index, item = index_and_item
            source_type = item.get("source_type") or "tool_result"
            return (0 if source_type == "media_extraction" else 1, index)

        return [item for _, item in sorted(enumerate(items), key=priority)]

    @classmethod
    def _context_label(cls, item: Dict[str, Any]) -> str:
        source_type = item.get("source_type") or "tool_result"
        if source_type == "media_extraction":
            parts = [
                "media_extraction",
                str(item.get("modality") or item.get("file_type") or "").strip(),
                str(item.get("filename") or item.get("title") or "").strip(),
            ]
            return " ".join(part for part in parts if part)
        if source_type == "web_search":
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            parts = ["web", title, url]
            return " ".join(part for part in parts if part)

        title = str(item.get("title") or "").strip()
        chunk = item.get("chunk", "")
        label = "document"
        if title:
            label = f"{label} {title}"
        if chunk != "":
            label = f"{label} chunk={chunk}"
        return label

    @classmethod
    def _compact_text(cls, value: Any) -> str:
        text = " ".join(str(value or "").split())
        return text[: cls.CONTEXT_PREVIEW_CHARS]

    @classmethod
    def _is_media_query(cls, query: str) -> bool:
        """判断查询是否涉及媒体内容（MM-RAG04：命中通用媒体词 OR 任一 modality 关键词）。"""
        lower = (query or "").lower()
        if any(keyword.lower() in lower for keyword in cls.MEDIA_QUERY_KEYWORDS):
            return True
        modality_kw = getattr(cls, "MODALITY_QUERY_KEYWORDS", {})
        for modality_keywords in modality_kw.values():
            if any(keyword.lower() in lower for keyword in modality_keywords):
                return True
        return False


# ── 保留 ReActExecutionResult 作为纯数据类（_is_media_query 等类方法供测试和工具模块使用） ──
