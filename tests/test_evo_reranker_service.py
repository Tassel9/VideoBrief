from fastapi.testclient import TestClient

from services.evo_reranker.app import create_app
from services.evo_reranker.backend import DeterministicBackend


def _payload():
    return {
        "schema_version": "evo-rerank-v1",
        "request_id": "request-1",
        "surface": "document",
        "query": "latest policy",
        "groups": [{
            "stream_id": "document:d1",
            "segments": [
                {"segment_id": "d1:0", "order": 0, "text": "old policy"},
                {"segment_id": "d1:1", "order": 1, "text": "latest policy"},
            ],
            "candidate_ids": ["d1:0", "d1:1"],
        }],
    }


def test_service_requires_token_and_never_returns_bodies(monkeypatch):
    monkeypatch.setenv("EVO_SERVICE_TOKEN", "secret")
    app = create_app(DeterministicBackend())
    with TestClient(app) as client:
        assert client.post("/v1/rerank", json=_payload()).status_code == 401
        response = client.post(
            "/v1/rerank",
            headers={"Authorization": "Bearer secret"},
            json=_payload(),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["model_revision"] == "test-v1"
    assert {row["segment_id"] for row in body["results"]} == {"d1:0", "d1:1"}
    assert "latest policy" not in response.text


def test_service_rejects_duplicate_candidates_and_unordered_segments(monkeypatch):
    monkeypatch.setenv("EVO_SERVICE_TOKEN", "secret")
    payload = _payload()
    payload["groups"][0]["candidate_ids"] = ["d1:0", "d1:0"]
    app = create_app(DeterministicBackend())
    with TestClient(app) as client:
        duplicate = client.post(
            "/v1/rerank", headers={"Authorization": "Bearer secret"}, json=payload
        )
        payload = _payload()
        payload["groups"][0]["segments"][1]["order"] = 0
        unordered = client.post(
            "/v1/rerank", headers={"Authorization": "Bearer secret"}, json=payload
        )
    assert duplicate.status_code == 422
    assert unordered.status_code == 422


def test_health_reports_pinned_identity(monkeypatch):
    monkeypatch.setenv("EVO_SERVICE_TOKEN", "secret")
    with TestClient(create_app(DeterministicBackend())) as client:
        response = client.get("/healthz", headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    assert response.json()["upstream_revision"].startswith("a040ef1e")


def test_service_rejects_cross_group_duplicate_and_token_overflow(monkeypatch):
    monkeypatch.setenv("EVO_SERVICE_TOKEN", "secret")
    app = create_app(DeterministicBackend())
    duplicate = _payload()
    duplicate["groups"].append({
        "stream_id": "document:d2",
        "segments": [{"segment_id": "d1:0", "order": 0, "text": "duplicate"}],
        "candidate_ids": ["d1:0"],
    })
    overflow = _payload()
    overflow["query"] = "查" * 12000
    overflow["groups"][0]["segments"][0]["text"] = "中" * 6000
    with TestClient(app) as client:
        duplicate_response = client.post(
            "/v1/rerank", headers={"Authorization": "Bearer secret"}, json=duplicate
        )
        overflow_response = client.post(
            "/v1/rerank", headers={"Authorization": "Bearer secret"}, json=overflow
        )
    assert duplicate_response.status_code == 422
    assert overflow_response.status_code == 422
