from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.knowledge_evolution_routes import _service, router
from core.security import Principal, require_user
from knowledge_evolution.service import KnowledgeEvolutionService
from knowledge_evolution.store import KnowledgeEvolutionStore


def test_knowledge_evolution_api_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_RELATIONAL_BACKEND", "sqlite")
    monkeypatch.setenv("DOCFLOW_REQUIRE_MYSQL", "0")
    service = KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "api.sqlite3")),
        mode="demo",
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_service] = lambda: service
    app.dependency_overrides[require_user] = lambda: Principal(
        user_id="api-user",
        tenant_id="api-tenant",
        roles=("user",),
        auth_source="test",
    )
    client = TestClient(app)
    diff_text = (
        "diff --git a/doc/api.md b/doc/api.md\n"
        "--- a/doc/api.md\n"
        "+++ b/doc/api.md\n"
        "+## API knowledge loop\n"
        "+The API records a candidate with evidence before a staged Wiki revision is created.\n"
    )
    response = client.post(
        "/knowledge-evolution/git-diff",
        json={
            "diff_text": diff_text,
            "source_ref": "commit:api-test",
            "evidence": [
                {
                    "kind": "deterministic_test",
                    "ref": "pytest:api-round-trip",
                    "verified_level": "deterministic_test",
                }
            ],
            "reported_outcome": "success",
            "scope_id": "docflow",
        },
    )
    assert response.status_code == 200
    candidate = response.json()["candidates"][0]["candidate"]

    listed = client.get("/knowledge-evolution/candidates")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["candidate_id"] == candidate["candidate_id"]

    staged = client.post(
        f"/knowledge-evolution/candidates/{candidate['candidate_id']}/stage",
        json={"revision": candidate["revision"]},
    )
    assert staged.status_code == 200
    searched = client.get(
        "/knowledge-evolution/wiki/search",
        params={"query": "candidate evidence staged Wiki", "scope_type": "project", "scope_id": "docflow"},
    )
    assert searched.status_code == 200
    assert searched.json()["items"][0]["page_id"] == staged.json()["page_id"]


def test_api_rejects_self_report_without_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_RELATIONAL_BACKEND", "sqlite")
    monkeypatch.setenv("DOCFLOW_REQUIRE_MYSQL", "0")
    service = KnowledgeEvolutionService(
        KnowledgeEvolutionStore(str(tmp_path / "api-self.sqlite3")),
        mode="demo",
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_service] = lambda: service
    app.dependency_overrides[require_user] = lambda: Principal(
        user_id="api-user", tenant_id="api-tenant", roles=("user",), auth_source="test"
    )
    client = TestClient(app)
    response = client.post(
        "/knowledge-evolution/git-diff",
        json={
            "diff_text": "diff --git a/a.md b/a.md\n+++ b/a.md\n+# Rule\n+This is a reusable project rule with enough content for extraction.\n",
            "source_ref": "agent:self-report",
            "evidence": [
                {
                    "kind": "agent",
                    "ref": "agent:answer",
                    "verified_level": "agent_self_report",
                }
            ],
            "reported_outcome": "success",
        },
    )
    assert response.status_code == 200
    assert response.json()["resolution"]["outcome"] == "unknown"
    assert response.json()["candidates"] == []
