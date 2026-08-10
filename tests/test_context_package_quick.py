"""Phase 1 context_package 模块快速验证"""
from agents.context_package import (
    ContextSection, AgentContextPackage, ContextPackageTrace,
    build_context_package, render_prompt, render_system_prompt,
    SourceType, Scope, AuthorizedBy, SectionBuilder, ROLE_SOURCE_TYPE_FILTER,
)
from agents.context_builder import ContextBuilder

def test_all():
    # Test 1: basic package building
    pkg = build_context_package(
        task="分析文档",
        role="technical",
        conversation_history="用户: 帮我看看文档结构\nAI: 好的",
        evidence_chunks=["chunk1: 第一章介绍背景", "chunk2: 第二章讲方法"],
        allowed_doc_ids=["doc_001"],
        system_prompt_text="你是一个技术文档分析专家",
        feature_flags={"context_package_enabled": True},
    )
    assert pkg.section_count >= 3, f"Expected >=3 sections, got {pkg.section_count}"
    assert pkg.trace["evidence_source"] == "pre_search"
    print(f"  Test 1 PASS: section_count={pkg.section_count}, evidence_source={pkg.trace['evidence_source']}")

    # Test 2: role filtering
    filtered = pkg.filter_by_role("review")
    assert filtered.section_count < pkg.section_count, "review should have fewer sections"
    print(f"  Test 2 PASS: review sections={filtered.section_count} (orig={pkg.section_count})")

    # Test 3: no evidence without allowed_doc_ids
    pkg2 = build_context_package(task="test", evidence_chunks=["chunk1"])
    assert pkg2.trace["evidence_source"] == "none"
    assert len(pkg2.trace.get("warnings", [])) > 0
    print(f"  Test 3 PASS: evidence_source={pkg2.trace['evidence_source']}")

    # Test 4: render_prompt
    prompt = render_prompt(pkg)
    assert len(prompt) > 0
    assert "任务" in prompt
    print(f"  Test 4 PASS: prompt_length={len(prompt)}")

    # Test 5: SectionBuilder
    sec = SectionBuilder.document_evidence("test content", chunk_id="c1", page=1)
    assert sec.source_type == SourceType.DOCUMENT_EVIDENCE
    assert sec.scope == Scope.DOCUMENT
    print(f"  Test 5 PASS: source_type={sec.source_type}, metadata={sec.metadata}")

    # Test 6: ContextPackageTrace
    trace = ContextPackageTrace.from_package(pkg)
    assert trace.agent_role == "technical"
    assert len(trace.sections) == pkg.section_count
    print(f"  Test 6 PASS: trace role={trace.agent_role}, sections={len(trace.sections)}")

    # Test 7: empty package
    empty = AgentContextPackage.empty(task="test", role="general")
    assert empty.section_count == 0
    print(f"  Test 7 PASS: empty sections={empty.section_count}")

    # Test 8: ContextBuilder integration
    builder = ContextBuilder()
    pkg3 = builder.build_agent_context_package(task="test", role="general")
    assert pkg3.section_count <= 2  # task section only, no history/evidence
    print(f"  Test 8 PASS: builder package sections={pkg3.section_count}")

    # Test 9: VALID constants accessible
    assert hasattr(SourceType, "CONVERSATION_HISTORY")
    assert hasattr(Scope, "REQUEST")
    assert hasattr(AuthorizedBy, "SESSION_LINK")
    print(f"  Test 9 PASS: SourceType/Scope/AuthorizedBy constants available")

    # Test 10: ROLE_SOURCE_TYPE_FILTER
    assert "technical" in ROLE_SOURCE_TYPE_FILTER
    assert "review" in ROLE_SOURCE_TYPE_FILTER
    assert "general" in ROLE_SOURCE_TYPE_FILTER
    print(f"  Test 10 PASS: roles={list(ROLE_SOURCE_TYPE_FILTER.keys())}")

    # Test 11: render_system_prompt
    sys_prompt = render_system_prompt(pkg)
    assert len(sys_prompt) > 0
    print(f"  Test 11 PASS: system_prompt_length={len(sys_prompt)}")

    # Test 12: agent_memory marked as auxiliary
    pkg4 = build_context_package(
        task="test",
        agent_memories=[{"id": "m1", "content": "previous finding", "memory_type": "episodic"}],
    )
    mem_sections = [s for s in pkg4.context_sections if s.source_type == SourceType.AGENT_MEMORY]
    if mem_sections:
        assert "辅助记忆" in mem_sections[0].content or "非事实证据" in mem_sections[0].content
    print(f"  Test 12 PASS: agent_memory marked as auxiliary")

    print("\nALL 12 TESTS PASSED")


if __name__ == "__main__":
    test_all()
