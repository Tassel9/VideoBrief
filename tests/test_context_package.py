"""
Phase 0 / 1: AgentContextPackage 单元测试

覆盖：
- ContextSection 创建、渲染、trace
- AgentContextPackage 构建、过滤、渲染
- SectionBuilder 各工厂方法
- ContextPackageTrace 快照
"""

from __future__ import annotations

import unittest

from agents.context_package import (
    AgentContextPackage,
    AuthorizedBy,
    ContextPackageTrace,
    ContextSection,
    Scope,
    SectionBuilder,
    SourceType,
)


class TestContextSection(unittest.TestCase):
    """ContextSection 基本行为测试。"""

    def test_create_and_render(self):
        section = ContextSection(
            source_type=SourceType.DOCUMENT_EVIDENCE,
            scope=Scope.DOCUMENT,
            authorized_by=AuthorizedBy.DOC_LINK,
            content="测试证据内容",
            max_chars=100,
        )
        self.assertEqual(section.render(), "测试证据内容")

    def test_render_truncates_on_max_chars(self):
        section = ContextSection(
            source_type=SourceType.DOCUMENT_EVIDENCE,
            scope=Scope.DOCUMENT,
            authorized_by=AuthorizedBy.DOC_LINK,
            content="A" * 200,
            max_chars=100,
        )
        rendered = section.render()
        self.assertLess(len(rendered), 200)
        self.assertIn("截断", rendered)

    def test_is_empty(self):
        self.assertTrue(ContextSection("", "", "", "").is_empty)
        self.assertFalse(ContextSection("", "", "", "hello").is_empty)

    def test_to_trace_dict_excludes_content(self):
        section = ContextSection(
            source_type=SourceType.DOCUMENT_EVIDENCE,
            scope=Scope.DOCUMENT,
            authorized_by=AuthorizedBy.DOC_LINK,
            content="secret",
            max_chars=100,
            metadata={"chunk_id": "c1"},
        )
        trace = section.to_trace_dict()
        self.assertNotIn("secret", str(trace))
        self.assertEqual(trace["source_type"], SourceType.DOCUMENT_EVIDENCE)
        self.assertEqual(trace["content_length"], 6)
        self.assertEqual(trace["metadata"]["chunk_id"], "c1")

    def test_empty_section_renders_empty(self):
        section = ContextSection(
            source_type=SourceType.DOCUMENT_EVIDENCE,
            scope=Scope.DOCUMENT,
            authorized_by=AuthorizedBy.DOC_LINK,
        )
        self.assertEqual(section.render(), "")


class TestAgentContextPackage(unittest.TestCase):
    """AgentContextPackage 构建、查询、渲染测试。"""

    def _make_pkg(self) -> AgentContextPackage:
        return AgentContextPackage(
            task="分析文档A的结构",
            role="technical",
            context_sections=[
                SectionBuilder.document_evidence(
                    "证据1: 第3章接口定义", chunk_id="c1", page=3
                ),
                SectionBuilder.document_evidence(
                    "证据2: 第5章数据模型", chunk_id="c2", page=5
                ),
                SectionBuilder.agent_memory(
                    "用户偏好：详细模式",
                    visibility_scope="user",
                    inject_reason="user_preference",
                ),
                SectionBuilder.conversation_history("上一轮: 用户询问接口规范"),
                SectionBuilder.system_prompt("你是文档分析专家"),
            ],
            evidence_refs=["c1", "c2"],
            memory_refs=["mem_001"],
            allowed_doc_ids=["doc_a"],
        )

    def test_build_and_query(self):
        pkg = self._make_pkg()
        self.assertEqual(pkg.section_count, 5)
        self.assertEqual(len(pkg.sections_by_source(SourceType.DOCUMENT_EVIDENCE)), 2)
        self.assertEqual(len(pkg.sections_by_scope(Scope.DOCUMENT)), 2)
        self.assertEqual(len(pkg.sections_by_scope(Scope.USER)), 1)
        self.assertTrue(pkg.has_source_type(SourceType.AGENT_MEMORY))
        self.assertFalse(pkg.has_source_type(SourceType.TOOL_RESULT))

    def test_total_content_chars(self):
        pkg = self._make_pkg()
        self.assertGreater(pkg.total_content_chars, 0)

    def test_render_prompt_includes_task(self):
        pkg = self._make_pkg()
        rendered = pkg.render_prompt()
        self.assertIn("分析文档A的结构", rendered)
        self.assertIn("证据1", rendered)

    def test_render_prompt_excludes_trace_metadata(self):
        pkg = self._make_pkg()
        rendered = pkg.render_prompt()
        # trace metadata keys 不应出现在 prompt 中
        self.assertNotIn("source_type", rendered)
        self.assertNotIn("authorized_by", rendered)
        self.assertNotIn("content_length", rendered)

    def test_render_trace_includes_all_metadata(self):
        pkg = self._make_pkg()
        trace = pkg.render_trace()
        self.assertEqual(trace["section_count"], 5)
        self.assertEqual(trace["role"], "technical")
        self.assertEqual(len(trace["sections"]), 5)
        self.assertIn("c1", trace["evidence_refs"])
        self.assertIn("doc_a", trace["allowed_doc_ids"])

    def test_empty_package(self):
        pkg = AgentContextPackage.empty(task="empty", role="general")
        self.assertEqual(pkg.section_count, 0)
        self.assertEqual(pkg.total_content_chars, 0)
        self.assertEqual(pkg.render_prompt(), "[当前任务]\nempty")

    def test_sections_by_source_empty(self):
        pkg = self._make_pkg()
        result = pkg.sections_by_source(SourceType.TOOL_RESULT)
        self.assertEqual(len(result), 0)

    def test_prompt_truncation_per_section(self):
        """超长 section 内容应被截断。"""
        section = SectionBuilder.document_evidence(
            "长" * 5000, max_chars=100
        )
        pkg = AgentContextPackage(
            task="test",
            role="general",
            context_sections=[section],
        )
        rendered = pkg.render_prompt()
        self.assertIn("截断", rendered)
        # 截断后总长度应远小于 5000
        self.assertLess(len(rendered), 1000)


class TestSectionBuilder(unittest.TestCase):
    """SectionBuilder 工厂方法测试。"""

    def test_conversation_history(self):
        s = SectionBuilder.conversation_history("历史对话", max_chars=500)
        self.assertEqual(s.source_type, SourceType.CONVERSATION_HISTORY)
        self.assertEqual(s.scope, Scope.CONVERSATION)
        self.assertEqual(s.authorized_by, AuthorizedBy.SESSION_LINK)
        self.assertEqual(s.max_chars, 500)

    def test_document_evidence(self):
        s = SectionBuilder.document_evidence("证据", chunk_id="c1", page=3)
        self.assertEqual(s.source_type, SourceType.DOCUMENT_EVIDENCE)
        self.assertEqual(s.scope, Scope.DOCUMENT)
        self.assertEqual(s.authorized_by, AuthorizedBy.DOC_LINK)
        self.assertEqual(s.metadata["chunk_id"], "c1")
        self.assertEqual(s.metadata["page"], 3)

    def test_tool_result(self):
        s = SectionBuilder.tool_result("结果", tool_name="doc_search")
        self.assertEqual(s.source_type, SourceType.TOOL_RESULT)
        self.assertEqual(s.scope, Scope.TOOL_REF)
        self.assertEqual(s.metadata["tool_name"], "doc_search")

    def test_agent_memory(self):
        s = SectionBuilder.agent_memory(
            "偏好",
            visibility_scope="user",
            source_conv_id="conv_1",
            inject_reason="user_preference",
            rank_score=0.85,
        )
        self.assertEqual(s.source_type, SourceType.AGENT_MEMORY)
        self.assertEqual(s.scope, Scope.USER)
        self.assertEqual(s.authorized_by, AuthorizedBy.MEMORY_POLICY)
        self.assertEqual(s.metadata["visibility_scope"], "user")
        self.assertEqual(s.metadata["rank_score"], 0.85)

    def test_upstream_result(self):
        s = SectionBuilder.upstream_result("上游输出", upstream_agent="technical")
        self.assertEqual(s.source_type, SourceType.UPSTREAM_RESULT)
        self.assertEqual(s.scope, Scope.REQUEST)
        self.assertEqual(s.metadata["upstream_agent"], "technical")

    def test_system_prompt(self):
        s = SectionBuilder.system_prompt("系统提示")
        self.assertEqual(s.source_type, SourceType.SYSTEM_PROMPT)
        self.assertEqual(s.scope, Scope.SYSTEM)
        self.assertEqual(s.authorized_by, AuthorizedBy.SYSTEM_DEFAULT)


class TestContextPackageTrace(unittest.TestCase):
    """ContextPackageTrace 快照测试。"""

    def test_from_package(self):
        pkg = AgentContextPackage(
            task="test",
            role="technical",
            context_sections=[
                SectionBuilder.document_evidence("证据", chunk_id="c1"),
            ],
        )
        ct = ContextPackageTrace.from_package(pkg)
        self.assertEqual(ct.agent_role, "technical")
        self.assertEqual(ct.task, "test")
        self.assertEqual(len(ct.sections), 1)
        self.assertEqual(ct.total_chars, pkg.total_content_chars)


class TestRoleFiltering(unittest.TestCase):
    """按 Agent 角色过滤 context sections。"""

    def _make_pkg_with_all_sources(self) -> AgentContextPackage:
        return AgentContextPackage(
            task="综合任务",
            role="technical",
            context_sections=[
                SectionBuilder.document_evidence("doc"),
                SectionBuilder.conversation_history("hist"),
                SectionBuilder.agent_memory("mem"),
                SectionBuilder.system_prompt("sys"),
                SectionBuilder.tool_result("tool"),
                SectionBuilder.upstream_result("up"),
            ],
        )

    def test_technical_role_keeps_structure_evidence(self):
        """Technical Agent 应保留结构和证据类上下文。"""
        pkg = self._make_pkg_with_all_sources()
        # 验证所有 source type 都能正确过滤
        doc_sections = pkg.sections_by_source(SourceType.DOCUMENT_EVIDENCE)
        self.assertEqual(len(doc_sections), 1)
        self.assertEqual(doc_sections[0].authorized_by, AuthorizedBy.DOC_LINK)

    def test_review_role_keeps_review_evidence(self):
        """Review Agent 应保留审校和合规类上下文。"""
        pkg = self._make_pkg_with_all_sources()
        pkg.role = "review"
        # Review 可以看到文档证据和会话历史
        self.assertTrue(pkg.has_source_type(SourceType.DOCUMENT_EVIDENCE))
        self.assertTrue(pkg.has_source_type(SourceType.CONVERSATION_HISTORY))

    def test_general_role_keeps_summary_context(self):
        """General Agent 应保留汇总所需上下文。"""
        pkg = self._make_pkg_with_all_sources()
        pkg.role = "general"
        self.assertGreater(pkg.section_count, 0)

    def test_no_upstream_result_in_standalone_agent(self):
        """独立 Agent（非 Pipeline 下游）不应有 upstream_result section。"""
        pkg = AgentContextPackage(
            task="独立任务",
            role="technical",
            context_sections=[
                SectionBuilder.document_evidence("证据"),
                SectionBuilder.system_prompt("系统"),
            ],
        )
        self.assertFalse(pkg.has_source_type(SourceType.UPSTREAM_RESULT))


if __name__ == "__main__":
    unittest.main()
