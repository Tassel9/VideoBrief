"""
Agent Context Package — 统一上下文装配模型

为所有 Agent 调用路径（普通并行、Supervisor DAG、Critic/Synthesis）提供
一致的结构化上下文授权包，替代各入口随意拼接 req.context / history / evidence_chunks。

设计原则：
- 每个 section 有明确的 source_type、scope、authorized_by
- trace metadata 不直接注入 prompt
- 长文本只注入摘要或 readback ref
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# ── 字段取值常量 ──────────────────────────────────────────────────────────────

class SourceType:
    """上下文 section 的原始来源类型。"""
    CONVERSATION_HISTORY = "conversation_history"
    DOCUMENT_EVIDENCE = "document_evidence"
    TOOL_RESULT = "tool_result"
    AGENT_MEMORY = "agent_memory"
    SYSTEM_PROMPT = "system_prompt"
    UPSTREAM_RESULT = "upstream_result"
    SCRATCHPAD_REF = "scratchpad_ref"


class Scope:
    """可见性边界 — 与 Memory scope policy 的 6 级定义一致。"""
    REQUEST = "request"
    CONVERSATION = "conversation"
    DOCUMENT = "document"
    USER = "user"
    TOOL_REF = "tool_ref"
    SYSTEM = "system"


class AuthorizedBy:
    """谁授权了这个 section 进入上下文。"""
    SESSION_LINK = "session_link"
    PRINCIPAL = "principal"
    MEMORY_POLICY = "memory_policy"
    TOOL_RESULT_REF = "tool_result_ref"
    DOC_LINK = "doc_link"
    MEDIA_LINK = "media_link"
    EXPLICIT_USER = "explicit_user"
    SYSTEM_DEFAULT = "system_default"


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class ContextSection:
    """上下文包中的一个授权 section。

    每个 section 记录内容来源、可见性边界、授权方式和字符上限。
    prompt 渲染只包含 content；trace 记录 metadata。
    """

    source_type: str  # SourceType 取值
    scope: str        # Scope 取值
    authorized_by: str  # AuthorizedBy 取值
    content: str = ""
    max_chars: int = 2048
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.content.strip()

    def to_trace_dict(self) -> Dict[str, Any]:
        """返回可写入 trace 的元数据（不含 content）。"""
        return {
            "source_type": self.source_type,
            "scope": self.scope,
            "authorized_by": self.authorized_by,
            "content_length": len(self.content),
            "max_chars": self.max_chars,
            "metadata": self.metadata,
        }

    def render(self) -> str:
        """渲染为 Agent prompt 可用的文本片段。"""
        if self.is_empty:
            return ""
        if len(self.content) > self.max_chars:
            return self.content[:self.max_chars] + "\n…(内容已截断，使用 readback ref 获取完整内容)"
        return self.content


@dataclass
class AgentContextPackage:
    """单个 Agent 调用前的完整上下文包。

    由 ContextBuilder 按 task、role、权限和会话边界生成。
    """

    task: str = ""                          # 当前任务描述
    role: str = ""                          # Agent 角色（general/technical/review）
    context_sections: List[ContextSection] = field(default_factory=list)
    evidence_refs: List[str] = field(default_factory=list)    # 证据引用（chunk id 或 readback ref）
    memory_refs: List[str] = field(default_factory=list)      # Agent Memory 命中引用
    allowed_doc_ids: List[str] = field(default_factory=list)
    allowed_media_ids: List[str] = field(default_factory=list)
    trace: Dict[str, Any] = field(default_factory=dict)

    # ── 便捷属性 ──────────────────────────────────────────────────────────

    @property
    def total_content_chars(self) -> int:
        return sum(len(s.content) for s in self.context_sections)

    @property
    def section_count(self) -> int:
        return len(self.context_sections)

    # ── 过滤与查询 ──────────────────────────────────────────────────────────

    def sections_by_source(self, source_type: str) -> List[ContextSection]:
        return [s for s in self.context_sections if s.source_type == source_type]

    def sections_by_scope(self, scope: str) -> List[ContextSection]:
        return [s for s in self.context_sections if s.scope == scope]

    def has_source_type(self, source_type: str) -> bool:
        return any(s.source_type == source_type for s in self.context_sections)

    # ── 渲染 ──────────────────────────────────────────────────────────────

    def render_prompt(self) -> str:
        """渲染为 Agent system prompt 可用的上下文片段。

        只注入内容，不暴露 trace metadata。
        """
        parts = []
        if self.task:
            parts.append(f"[当前任务]\n{self.task}")
        for section in self.context_sections:
            rendered = section.render()
            if rendered:
                parts.append(rendered)
        return "\n\n".join(parts)

    def render_trace(self) -> Dict[str, Any]:
        """返回可写入 route_trace 的完整元数据。"""
        return {
            "task": self.task,
            "role": self.role,
            "section_count": self.section_count,
            "total_chars": self.total_content_chars,
            "sections": [s.to_trace_dict() for s in self.context_sections],
            "evidence_refs": self.evidence_refs,
            "memory_refs": self.memory_refs,
            "allowed_doc_ids": self.allowed_doc_ids,
            "allowed_media_ids": self.allowed_media_ids,
            "trace": self.trace,
        }

    @classmethod
    def empty(cls, task: str = "", role: str = "") -> "AgentContextPackage":
        """创建一个空的上下文包（无授权 section）。"""
        return cls(task=task, role=role)


@dataclass
class ContextPackageTrace:
    """单个 Agent 调用的上下文包 trace（快照测试用）。"""

    agent_role: str
    task: str
    sections: List[Dict[str, Any]] = field(default_factory=list)
    total_chars: int = 0

    @classmethod
    def from_package(cls, pkg: AgentContextPackage) -> "ContextPackageTrace":
        return cls(
            agent_role=pkg.role,
            task=pkg.task,
            sections=[s.to_trace_dict() for s in pkg.context_sections],
            total_chars=pkg.total_content_chars,
        )


# ── Context Section 构建器 ────────────────────────────────────────────────────

class SectionBuilder:
    """流式构建 ContextSection 的辅助类。"""

    @staticmethod
    def conversation_history(
        content: str,
        *,
        max_chars: int = 2048,
        authorized_by: str = AuthorizedBy.SESSION_LINK,
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.CONVERSATION_HISTORY,
            scope=Scope.CONVERSATION,
            authorized_by=authorized_by,
            content=content,
            max_chars=max_chars,
        )

    @staticmethod
    def document_evidence(
        content: str,
        *,
        max_chars: int = 4096,
        authorized_by: str = AuthorizedBy.DOC_LINK,
        chunk_id: str = "",
        page: int = 0,
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.DOCUMENT_EVIDENCE,
            scope=Scope.DOCUMENT,
            authorized_by=authorized_by,
            content=content,
            max_chars=max_chars,
            metadata={"chunk_id": chunk_id, "page": page},
        )

    @staticmethod
    def tool_result(
        content: str,
        *,
        max_chars: int = 2048,
        tool_name: str = "",
        authorized_by: str = AuthorizedBy.TOOL_RESULT_REF,
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.TOOL_RESULT,
            scope=Scope.TOOL_REF,
            authorized_by=authorized_by,
            content=content,
            max_chars=max_chars,
            metadata={"tool_name": tool_name},
        )

    @staticmethod
    def agent_memory(
        content: str,
        *,
        max_chars: int = 2048,
        visibility_scope: str = "",
        source_conv_id: str = "",
        source_doc_id: str = "",
        inject_reason: str = "",
        rank_score: float = 0.0,
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.AGENT_MEMORY,
            scope=Scope.USER,
            authorized_by=AuthorizedBy.MEMORY_POLICY,
            content=content,
            max_chars=max_chars,
            metadata={
                "visibility_scope": visibility_scope,
                "source_conv_id": source_conv_id,
                "source_doc_id": source_doc_id,
                "inject_reason": inject_reason,
                "rank_score": rank_score,
            },
        )

    @staticmethod
    def upstream_result(
        content: str,
        *,
        max_chars: int = 2048,
        upstream_agent: str = "",
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.UPSTREAM_RESULT,
            scope=Scope.REQUEST,
            authorized_by=AuthorizedBy.SYSTEM_DEFAULT,
            content=content,
            max_chars=max_chars,
            metadata={"upstream_agent": upstream_agent},
        )

    @staticmethod
    def system_prompt(
        content: str,
        *,
        max_chars: int = 8192,
    ) -> ContextSection:
        return ContextSection(
            source_type=SourceType.SYSTEM_PROMPT,
            scope=Scope.SYSTEM,
            authorized_by=AuthorizedBy.SYSTEM_DEFAULT,
            content=content,
            max_chars=max_chars,
        )


# ── 角色 → 允许的 source_type 过滤表 ──────────────────────────────────────────

ROLE_SOURCE_TYPE_FILTER: Dict[str, frozenset] = {
    "technical": frozenset({
        SourceType.CONVERSATION_HISTORY, SourceType.DOCUMENT_EVIDENCE,
        SourceType.TOOL_RESULT, SourceType.SYSTEM_PROMPT, SourceType.SCRATCHPAD_REF,
    }),
    "review": frozenset({
        SourceType.DOCUMENT_EVIDENCE, SourceType.SYSTEM_PROMPT,
        SourceType.UPSTREAM_RESULT,
    }),
    "general": frozenset({
        SourceType.CONVERSATION_HISTORY, SourceType.DOCUMENT_EVIDENCE,
        SourceType.TOOL_RESULT, SourceType.AGENT_MEMORY,
        SourceType.SYSTEM_PROMPT, SourceType.UPSTREAM_RESULT,
        SourceType.SCRATCHPAD_REF,
    }),
}


# ── AgentContextPackage 扩展方法 ──────────────────────────────────────────────

def _patch_agent_context_package():
    """为 AgentContextPackage 添加 filter_by_role 方法（monkey-patch 风格，避免修改已有 dataclass 定义）。"""
    def filter_by_role(self: AgentContextPackage, role: str) -> "AgentContextPackage":
        allowed_types = ROLE_SOURCE_TYPE_FILTER.get(role, ROLE_SOURCE_TYPE_FILTER["general"])
        filtered_sections = [
            s for s in self.context_sections
            if s.source_type in allowed_types
        ]
        excluded = len(self.context_sections) - len(filtered_sections)
        if excluded > 0:
            self.trace.setdefault("filter_log", []).append(
                f"role={role}: excluded {excluded} sections (kept {len(filtered_sections)})"
            )
        new_pkg = AgentContextPackage(
            task=self.task,
            role=role,
            context_sections=filtered_sections,
            evidence_refs=self.evidence_refs,
            memory_refs=self.memory_refs,
            allowed_doc_ids=self.allowed_doc_ids,
            allowed_media_ids=self.allowed_media_ids,
            trace=self.trace,
        )
        return new_pkg

    AgentContextPackage.filter_by_role = filter_by_role


_patch_agent_context_package()


# ── 工厂函数：统一构建入口 ───────────────────────────────────────────────────

def build_context_package(
    *,
    task: str,
    role: str = "general",
    conversation_history: str = "",
    evidence_chunks: Optional[List[str]] = None,
    agent_memories: Optional[List[Dict[str, Any]]] = None,
    upstream_results: Optional[List[Dict[str, Any]]] = None,
    system_prompt_text: str = "",
    allowed_doc_ids: Optional[List[str]] = None,
    allowed_media_ids: Optional[List[str]] = None,
    scratchpad_refs: Optional[Dict[str, Any]] = None,
    feature_flags: Optional[Dict[str, bool]] = None,
) -> AgentContextPackage:
    """构建结构化的 AgentContextPackage（计划 Phase 1 统一入口）。

    按优先级从高到低添加 section，自动设置 trace metadata。
    """
    import time as _time
    import uuid as _uuid

    t0 = _time.monotonic()
    trace: Dict[str, Any] = {
        "package_id": f"ctxpkg_{_uuid.uuid4().hex[:12]}",
        "created_at": _time.time(),
        "evidence_source": "none",
        "filter_log": [],
        "warnings": [],
    }

    package = AgentContextPackage(
        task=task,
        role=role,
        allowed_doc_ids=allowed_doc_ids or [],
        allowed_media_ids=allowed_media_ids or [],
        trace=trace,
    )

    # 1. System prompt
    if system_prompt_text:
        package.context_sections.append(
            SectionBuilder.system_prompt(system_prompt_text, max_chars=3000)
        )

    # 2. 对话历史
    if conversation_history:
        package.context_sections.append(
            SectionBuilder.conversation_history(
                conversation_history[-3000:], max_chars=3000,
            )
        )

    # 3. 文档证据（仅当有授权 doc_id 时注入）
    if evidence_chunks and allowed_doc_ids:
        trace["evidence_source"] = "pre_search"
        evidence_text = "\n\n".join(
            f"[证据 {i+1}]\n{chunk}"
            for i, chunk in enumerate(evidence_chunks[:10])
        )
        package.context_sections.append(
            SectionBuilder.document_evidence(evidence_text, max_chars=4000)
        )
        package.evidence_refs = [f"chunk_{i}" for i in range(len(evidence_chunks[:10]))]
    elif evidence_chunks:
        trace.setdefault("warnings", []).append(
            f"evidence_chunks provided ({len(evidence_chunks)} chunks) but no allowed_doc_ids — not injected"
        )

    # 4. 上游结果
    if upstream_results:
        upstream_text = "\n\n".join(
            f"[上游 {r.get('agent_type', r.get('task_id', '?'))}]\n{r.get('content', '')[:1500]}"
            for r in upstream_results[:5]
        )
        package.context_sections.append(
            SectionBuilder.upstream_result(upstream_text, max_chars=3000)
        )

    # 5. Agent 记忆（辅助，低预算，明确标注）
    if agent_memories:
        if trace.get("evidence_source") == "none":
            trace["evidence_source"] = "agent_memory"
        mem_text = "\n".join(
            f"- [{m.get('memory_type', '?')}] {m.get('content', '')[:300]}"
            for m in agent_memories[:5]
        )
        first_mem = agent_memories[0] if agent_memories else {}
        package.context_sections.append(
            SectionBuilder.agent_memory(
                f"[辅助记忆 — 非事实证据，仅作参考]\n{mem_text}",
                max_chars=1000,
                visibility_scope=first_mem.get("visibility_scope", ""),
                source_conv_id=first_mem.get("source_conv_id", ""),
                source_doc_id=first_mem.get("source_doc_id", ""),
                inject_reason=first_mem.get("inject_reason", ""),
                rank_score=float(first_mem.get("rank_score", 0.0)),
            )
        )
        package.memory_refs = [
            f"mem:{m.get('id', '?')}" for m in agent_memories[:5]
        ]

    # 6. Scratchpad 引用
    if scratchpad_refs:
        ref_items = []
        for key in ["context_files", "tool_results", "read_cache"]:
            if key in scratchpad_refs:
                val = scratchpad_refs[key]
                ref_items.append(f"- {key}: {type(val).__name__} ({_safe_len(val)} items)")
        if ref_items:
            package.context_sections.append(
                SectionBuilder.tool_result(
                    "[工具结果引用]\n" + "\n".join(ref_items),
                    max_chars=500,
                )
            )

    # 填充 trace
    trace["build_duration_ms"] = (_time.monotonic() - t0) * 1000
    trace["section_count"] = len(package.context_sections)
    trace["total_chars"] = package.total_content_chars

    return package


def render_prompt(package: AgentContextPackage) -> str:
    """渲染为 Agent prompt 文本（不含 system_prompt）。"""
    return package.render_prompt()


def render_system_prompt(package: AgentContextPackage) -> str:
    """提取 system_prompt section 的内容。"""
    for s in package.context_sections:
        if s.source_type == SourceType.SYSTEM_PROMPT:
            return s.render()
    return ""


def _safe_len(obj: Any) -> int:
    try:
        return len(obj)
    except (TypeError, AttributeError):
        return 0
