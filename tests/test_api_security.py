from __future__ import annotations

import pytest
import httpx
from starlette.requests import Request
from types import SimpleNamespace

from api import main
from core.security import cors_origins_from_env


@pytest.fixture(autouse=True)
def _explicit_legacy_auth_for_legacy_contract_tests(monkeypatch):
    """Legacy token tests must opt in; production defaults to OIDC."""
    monkeypatch.setenv("DOCFLOW_AUTH_MODE", "legacy")


@pytest.mark.asyncio
async def test_production_sensitive_endpoint_requires_auth(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.delenv("DOCFLOW_API_TOKEN", raising=False)
    monkeypatch.delenv("DOCFLOW_ADMIN_API_TOKEN", raising=False)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/human-gates")

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_admin_endpoint_rejects_non_admin_token(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_API_TOKEN", "user-token")
    monkeypatch.delenv("DOCFLOW_ADMIN_API_TOKEN", raising=False)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/models/reload",
            headers={"Authorization": "Bearer user-token"},
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_token_passes_auth_before_service_readiness(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_ADMIN_API_TOKEN", "admin-token")

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/models/reload",
            headers={"Authorization": "Bearer admin-token"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "模型服务未初始化"


@pytest.mark.asyncio
async def test_request_body_size_limit_rejects_before_business_logic(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_MAX_REQUEST_BYTES", "16")

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post("/chat", json={"message": "x" * 128})

    assert response.status_code == 413


def test_production_cors_rejects_wildcard(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_CORS_ORIGINS", "*")

    with pytest.raises(RuntimeError, match="must not contain"):
        cors_origins_from_env()


@pytest.mark.asyncio
async def test_rate_limit_rejects_excess_requests(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_RATE_LIMIT_PER_MINUTE", "1")
    main._rate_limit_buckets.clear()

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        first = await client.get("/health")
        second = await client.get("/health")

    assert first.status_code in {200, 503}
    assert second.status_code == 429


@pytest.mark.asyncio
async def test_agent_memory_search_rejects_user_id_spoof(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-1")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "tenant-a")
    monkeypatch.setattr(main, "_tool_manager", object())

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/agent-memory/search",
            json={"query": "approval risk", "user_id": "user-2"},
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_agent_memory_search_binds_current_principal(monkeypatch):
    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-1")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "tenant-a")

    class FakeToolManager:
        def __init__(self):
            self.calls = []

        async def call(self, name, params, **kwargs):
            self.calls.append({"name": name, "params": params, **kwargs})
            return SimpleNamespace(success=True, data=[], error=None)

    fake = FakeToolManager()
    monkeypatch.setattr(main, "_tool_manager", fake)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/agent-memory/search",
            json={"query": "approval risk", "conv_id": "conv-1", "doc_id": "doc-1"},
        )

    assert response.status_code == 200
    assert fake.calls[0]["name"] == "agent_memory_search"
    assert fake.calls[0]["params"]["user_id"] == "user-1"
    assert fake.calls[0]["params"]["tenant_id"] == "tenant-a"
    assert fake.calls[0]["context"]["user_id"] == "user-1"
    assert fake.calls[0]["context"]["doc_id"] == "doc-1"


# ---------------------------------------------------------------------------
# Token map tests (Phase 1 — multi-tenant auth)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_token_map_resolves_different_tenants(monkeypatch):
    """Same endpoint, different tokens → different tenant/user/roles."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps(
            {
                "tok-a": {"tenant_id": "tenant-a", "user_id": "alice", "roles": ["user"]},
                "tok-b": {"tenant_id": "tenant-b", "user_id": "bob", "roles": ["admin", "user"]},
            }
        ),
    )

    p_a = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer tok-a",
    )
    assert p_a.tenant_id == "tenant-a"
    assert p_a.user_id == "alice"
    assert p_a.roles == ("user",)
    assert p_a.is_admin is False
    assert p_a.auth_source == "token_map"

    p_b = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer tok-b",
    )
    assert p_b.tenant_id == "tenant-b"
    assert p_b.user_id == "bob"
    assert p_b.roles == ("admin", "user")
    assert p_b.is_admin is True
    assert p_b.auth_source == "token_map"


@pytest.mark.asyncio
async def test_token_map_roles_from_comma_string(monkeypatch):
    """Roles in token map can be a comma-separated string."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps(
            {
                "tok": {
                    "tenant_id": "t1",
                    "user_id": "u1",
                    "roles": "admin, readonly",
                }
            }
        ),
    )

    p = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer tok",
    )
    assert p.roles == ("admin", "readonly")
    assert p.is_admin is True


@pytest.mark.asyncio
async def test_token_map_unknown_token_falls_through(monkeypatch):
    """Token not in map falls through to static tokens (legacy)."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_API_TOKEN", "legacy-token")
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps({"known-tok": {"tenant_id": "t1", "user_id": "u1"}}),
    )

    # Token NOT in map → should match legacy DOCFLOW_API_TOKEN
    p = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer legacy-token",
    )
    assert p.auth_source == "api_token"


@pytest.mark.asyncio
async def test_token_map_takes_precedence_over_static(monkeypatch):
    """Token in map should be used even if same value as a static token."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_API_TOKEN", "shared-token")  # static user token
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps(
            {"shared-token": {"tenant_id": "map-tenant", "user_id": "map-user", "roles": ["admin"]}}
        ),
    )

    p = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer shared-token",
    )
    # Should come from token map (admin), not static (user)
    assert p.auth_source == "token_map"
    assert p.tenant_id == "map-tenant"
    assert p.is_admin is True


@pytest.mark.asyncio
async def test_token_map_malformed_json_fail_closed_in_production(monkeypatch):
    """Malformed token map JSON in production → 500 (fail closed)."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_AUTH_TOKEN_MAP", "{not valid json")

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(
            "/human-gates",
            headers={"Authorization": "Bearer some-token"},
        )

    assert response.status_code == 500


@pytest.mark.asyncio
async def test_token_map_missing_tenant_id_rejected(monkeypatch):
    """Token map entry without tenant_id is rejected at load time."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps({"tok": {"user_id": "u1"}}),  # missing tenant_id
    )

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(
            "/human-gates",
            headers={"Authorization": "Bearer tok"},
        )

    assert response.status_code == 500


@pytest.mark.asyncio
async def test_request_body_identity_spoof_rejected_with_token_map(monkeypatch):
    """Request body tenant_id/user_id is overwritten by token map principal."""
    import json

    from core import security

    security._token_map_loaded = False
    security._token_map_cache = None
    security._token_map_error = None

    monkeypatch.setenv("DOCFLOW_ENV", "development")
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "dev_user")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "dev_tenant")
    monkeypatch.setenv(
        "DOCFLOW_AUTH_TOKEN_MAP",
        json.dumps({"tok": {"tenant_id": "real-tenant", "user_id": "real-user"}}),
    )

    # Simulate bind_principal_user_and_permission
    class FakeRequest:
        user_id = "spoofed-user"
        tenant_id = "spoofed-tenant"
        permission_level = "admin"

    p = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer tok",
    )

    target = FakeRequest()
    security.bind_principal_user_and_permission(target, p)
    assert target.user_id == "real-user"
    assert target.tenant_id == "real-tenant"
    assert target.permission_level == "default"  # not admin because "real-user" has default role


@pytest.mark.asyncio
async def test_oidc_mode_derives_tenant_user_and_roles_from_verified_claims(monkeypatch):
    from core import security

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_AUTH_MODE", "oidc")
    monkeypatch.setattr(
        security,
        "_decode_oidc_token",
        lambda token: {
            "sub": "oidc-user",
            "tenant_id": "tenant-oidc",
            "roles": ["user", "auditor"],
        },
    )

    principal = await security.get_current_principal(
        Request(scope={"type": "http"}),
        authorization="Bearer signed.jwt.token",
    )

    assert principal.auth_source == "oidc"
    assert principal.user_id == "oidc-user"
    assert principal.tenant_id == "tenant-oidc"
    assert principal.roles == ("auditor", "user")


def test_oidc_request_scope_hint_must_match_verified_principal(monkeypatch):
    from core import security

    monkeypatch.setenv("DOCFLOW_AUTH_MODE", "oidc")

    class FakeRequest:
        user_id = "oidc-user"
        tenant_id = "spoofed-tenant"
        permission_level = "default"
        model_fields_set = {"user_id", "tenant_id"}

    principal = security.Principal(
        user_id="oidc-user",
        tenant_id="tenant-oidc",
        roles=("user",),
        auth_source="oidc",
    )
    with pytest.raises(Exception) as caught:
        security.bind_principal_user_and_permission(FakeRequest(), principal)
    assert getattr(caught.value, "status_code", None) == 403


@pytest.mark.asyncio
async def test_oidc_mode_rejects_api_key_and_static_token_fallback(monkeypatch):
    from core import security

    monkeypatch.setenv("DOCFLOW_ENV", "production")
    monkeypatch.setenv("DOCFLOW_AUTH_MODE", "oidc")
    monkeypatch.setenv("DOCFLOW_API_TOKEN", "legacy-token")

    with pytest.raises(Exception) as caught:
        await security.get_current_principal(
            Request(scope={"type": "http"}),
            authorization=None,
            x_api_key="legacy-token",
        )
    assert getattr(caught.value, "status_code", None) == 401
