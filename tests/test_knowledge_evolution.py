from __future__ import annotations

from dataclasses import replace

import pytest

from knowledge_evolution.evaluator import DocumentWikiRetriever, LexicalCorpusRetriever
from knowledge_evolution.models import (
    CandidateType,
    EvidenceRef,
    ExperienceEventInput,
    KnowledgeCandidateDraft,
    KnowledgeEvalCase,
    OutcomeStatus,
)
from knowledge_evolution.service import KnowledgeEvolutionService
from knowledge_evolution.store import KnowledgeEvolutionStore


@pytest.fixture(autouse=True)
def sqlite_backend(monkeypatch):
    monkeypatch.setenv("DOCFLOW_RELATIONAL_BACKEND", "sqlite")
    monkeypatch.setenv("DOCFLOW_REQUIRE_MYSQL", "0")


@pytest.fixture
def service(tmp_path) -> KnowledgeEvolutionService:
    return KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "knowledge.sqlite3")),
        mode="demo",
    )


def event(
    *,
    source_ref: str = "commit:abc123",
    outcome: OutcomeStatus = OutcomeStatus.SUCCESS,
    level: str = "deterministic_test",
) -> ExperienceEventInput:
    return ExperienceEventInput(
        tenant_id="tenant-a",
        user_id="user-a",
        event_type="git_diff_completed",
        source_type="git_diff",
        source_ref=source_ref,
        payload={"change": "knowledge loop"},
        evidence=(EvidenceRef(kind="test", ref="pytest:test_knowledge_evolution", verified_level=level),),
        trace_id="trace-1",
        run_id="run-1",
        task_id="task-1",
        reported_outcome=outcome,
    )


def diff(title: str = "知识自更新规则", content: str | None = None) -> str:
    body = content or (
        "DocFlow 的知识变更先进入 Candidate Store，并绑定原始 Git diff 证据。\n"
        "Wiki Checker 校验证据、作用域、冲突和时效，校验失败不得进入实验 Wiki。"
    )
    lines = "\n".join(f"+{line}" for line in body.splitlines())
    return (
        "diff --git a/doc/rule.md b/doc/rule.md\n"
        "--- a/doc/rule.md\n"
        "+++ b/doc/rule.md\n"
        f"+## {title}\n"
        f"{lines}\n"
    )


def first_candidate(processed: dict):
    assert len(processed["candidates"]) == 1
    return processed["candidates"][0]


def test_event_is_idempotent_and_evidence_resolves_outcome(service):
    first = service.process_git_diff(event(), diff_text=diff())
    second = service.process_git_diff(event(), diff_text=diff())

    assert first["event"]["event_id"] == second["event"]["event_id"]
    assert first["resolution"]["outcome"] == "success"
    assert first["resolution"]["outcome_confidence"] == 0.95
    assert first_candidate(first)["validation"]["status"] == "passed"
    assert first_candidate(first)["candidate"]["candidate_id"] == first_candidate(second)["candidate"]["candidate_id"]


def test_agent_self_report_does_not_create_candidate(service):
    processed = service.process_git_diff(
        event(level="agent_self_report"),
        diff_text=diff(),
    )

    assert processed["resolution"]["outcome"] == "unknown"
    assert processed["candidates"] == []


def test_valid_candidate_stages_and_searches_with_tenant_scope(service):
    processed = service.process_git_diff(event(), diff_text=diff())
    item = first_candidate(processed)
    candidate = item["candidate"]
    revision = service.stage_candidate(
        candidate["candidate_id"], candidate["revision"], tenant_id="tenant-a"
    )

    assert revision["release_status"] == "staged"
    assert revision["source_refs"][0]["type"] == "git_diff"
    results = service.search_wiki(
        "知识变更如何校验冲突",
        tenant_id="tenant-a",
        scope_type="project",
        scope_id="docflow",
    )
    assert results[0]["doc_id"] == f"wiki:{revision['page_id']}"
    assert results[0]["source_refs"]
    assert service.search_wiki("知识变更", tenant_id="tenant-b") == []


def test_secret_like_candidate_is_quarantined(service):
    processed = service.process_git_diff(
        event(source_ref="commit:secret"),
        diff_text=diff(
            content=(
                "部署流程需要记录测试配置和回滚方式。\n"
                "api_key = sk-this-is-a-secret-token-value"
            )
        ),
    )
    item = first_candidate(processed)

    assert item["validation"]["status"] == "failed"
    assert any(check["code"] == "SECRET_DETECTED" for check in item["validation"]["checks"])
    with pytest.raises(ValueError, match="passed validation"):
        service.stage_candidate(
            item["candidate"]["candidate_id"],
            item["candidate"]["revision"],
            tenant_id="tenant-a",
        )


def test_same_title_conflict_requires_explicit_revision_target(service):
    first = first_candidate(service.process_git_diff(event(), diff_text=diff()))["candidate"]
    staged = service.stage_candidate(first["candidate_id"], first["revision"], tenant_id="tenant-a")
    second = first_candidate(
        service.process_git_diff(
            event(source_ref="commit:def456"),
            diff_text=diff(content="同名规则改成未经校验就直接进入 Wiki，这与当前页面冲突。"),
        )
    )

    assert second["validation"]["status"] == "quarantined"
    assert any(check["code"] == "CONFLICT" for check in second["validation"]["checks"])

    current = second["candidate"]
    revised = service.store.revise_candidate(
        current["candidate_id"],
        expected_revision=current["revision"],
        draft=KnowledgeCandidateDraft(
            scope_type=current["scope_type"],
            scope_id=current["scope_id"],
            candidate_type=CandidateType(current["candidate_type"]),
            title=current["title"],
            content="同名规则作为明确的新版本，仍然要求先校验再进入 Wiki。",
            source_refs=current["source_refs"],
            evidence=current["evidence"],
            extraction_version="manual-review-v1",
            target_page_id=staged["page_id"],
        ),
    )
    with pytest.raises(ValueError, match="passed validation"):
        service.store.stage_candidate(revised["candidate_id"], revised["revision"])
    report = service.checker.validate(revised["candidate_id"], revised["revision"])
    assert report.passed
    next_wiki = service.store.stage_candidate(revised["candidate_id"], revised["revision"])
    assert next_wiki["revision"] == 2
    with pytest.raises(ValueError, match="revision changed"):
        service.rollback_page(
            next_wiki["page_id"],
            reason="stale-eval",
            expected_revision=1,
        )
    restored = service.rollback_page(
        next_wiki["page_id"],
        reason="new-revision-regression",
        expected_revision=2,
    )
    assert restored["revision"] == 1
    assert restored["release_status"] == "staged"
    assert service.store.get_wiki_revision(next_wiki["page_id"], 2)["release_status"] == "deprecated"


def test_paired_eval_keeps_improving_wiki_and_rolls_back_regression(service):
    item = first_candidate(service.process_git_diff(event(), diff_text=diff()))
    candidate = item["candidate"]
    wiki = service.stage_candidate(candidate["candidate_id"], candidate["revision"], tenant_id="tenant-a")
    wiki_id = f"wiki:{wiki['page_id']}"
    baseline = LexicalCorpusRetriever(
        [
            {
                "doc_id": "doc:legacy",
                "title": "旧架构",
                "text": "DocFlow 支持文档解析。",
                "tenant_id": "tenant-a",
                "source_refs": [{"type": "document", "ref": "legacy"}],
            }
        ]
    )
    treatment = DocumentWikiRetriever(
        baseline,
        service.store,
        tenant_id="tenant-a",
        scope_type="project",
        scope_id="docflow",
    )
    cases = (
        KnowledgeEvalCase(
            id="case-1",
            query="Candidate Store 知识变更怎样校验",
            expected_ids=(wiki_id,),
        ),
    )
    passed = service.run_paired_eval(
        tenant_id="tenant-a",
        candidate_id=candidate["candidate_id"],
        candidate_revision=candidate["revision"],
        cases=cases,
        baseline_search=baseline.search,
        candidate_search=treatment.search,
    )
    assert passed["decision"] == "keep_staged"
    assert passed["delta"]["recall_at_k"] == 1.0
    assert passed["candidate"]["citation_accuracy"] == 1.0

    failed = service.run_paired_eval(
        tenant_id="tenant-a",
        candidate_id=candidate["candidate_id"],
        candidate_revision=candidate["revision"],
        cases=cases,
        baseline_search=treatment.search,
        candidate_search=lambda _query, _top_k: [],
    )
    assert failed["decision"] == "rollback"
    assert failed["applied_action"] == "rollback"
    assert failed["affected_page_ids"] == [wiki["page_id"]]
    assert "recall_regression" in failed["reason_codes"]
    assert service.search_wiki("Candidate Store", tenant_id="tenant-a") == []


def test_candidate_only_mode_allows_explicit_staging_but_no_automatic_promotion(tmp_path):
    service = KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "candidate-only.sqlite3")),
        mode="candidate_only",
    )
    processed = service.process_git_diff(event(), diff_text=diff())
    candidate = first_candidate(processed)["candidate"]

    assert candidate["status"] == "validated"
    assert service.store.list_wiki_pages(tenant_id="tenant-a") == []
    staged = service.stage_candidate(candidate["candidate_id"], candidate["revision"], tenant_id="tenant-a")
    assert staged["release_status"] == "staged"


def test_default_mode_is_disabled_and_dependency_flags_fail_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_EVOLUTION_MODE", raising=False)
    monkeypatch.delenv("KNOWLEDGE_EVOLUTION_MODE", raising=False)
    disabled = KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "disabled.sqlite3"))
    )
    assert disabled.mode == "disabled"
    assert not disabled.ready
    with pytest.raises(RuntimeError, match="disabled"):
        disabled.process_git_diff(event(), diff_text=diff())

    monkeypatch.setenv("AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED", "0")
    degraded = KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "degraded.sqlite3")),
        mode="candidate_only",
    )
    assert not degraded.ready
    with pytest.raises(RuntimeError, match="candidate_store"):
        degraded.process_git_diff(event(), diff_text=diff())


def test_scope_leakage_forces_service_level_rollback(service):
    item = first_candidate(service.process_git_diff(event(), diff_text=diff()))
    candidate = item["candidate"]
    wiki = service.stage_candidate(
        candidate["candidate_id"], candidate["revision"], tenant_id="tenant-a"
    )
    case = KnowledgeEvalCase(
        id="scope-leak",
        query="Candidate Store 知识变更怎样校验",
        expected_ids=(f"wiki:{wiki['page_id']}",),
    )
    report = service.run_paired_eval(
        tenant_id="tenant-a",
        candidate_id=candidate["candidate_id"],
        candidate_revision=candidate["revision"],
        cases=(case,),
        baseline_search=lambda _query, _top_k: [],
        candidate_search=lambda _query, _top_k: [
            {
                "doc_id": f"wiki:{wiki['page_id']}",
                "tenant_id": "tenant-b",
                "source_refs": [{"type": "git_diff", "ref": "commit:abc123"}],
            }
        ],
    )

    assert report["decision"] == "rollback"
    assert report["reason_codes"] == ["scope_leakage"]
    assert report["affected_page_ids"] == [wiki["page_id"]]
    assert service.search_wiki("Candidate Store", tenant_id="tenant-a") == []
