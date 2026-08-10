from __future__ import annotations

import json
import logging
import os
import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import Depends, Header, HTTPException, Request, status

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    roles: tuple[str, ...]
    auth_source: str = ""

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    @property
    def permission_level(self) -> str:
        if self.is_admin:
            return "admin"
        if "readonly" in self.roles and "user" not in self.roles:
            return "readonly"
        return "default"


def is_production() -> bool:
    return os.getenv("DOCFLOW_ENV", os.getenv("ENV", "development")).lower() in {
        "prod",
        "production",
    }


def cors_origins_from_env() -> list[str]:
    raw = os.getenv("DOCFLOW_CORS_ORIGINS", "").strip()
    if raw:
        origins = [item.strip() for item in raw.split(",") if item.strip()]
    elif is_production():
        origins = []
    else:
        origins = ["*"]
    if is_production() and "*" in origins:
        raise RuntimeError("DOCFLOW_CORS_ORIGINS must not contain '*' in production")
    return origins


def docs_url_from_env(path: str = "/docs") -> Optional[str]:
    enabled = os.getenv("DOCFLOW_DOCS_ENABLED", "").lower()
    if enabled in {"1", "true", "yes"}:
        return path
    if enabled in {"0", "false", "no"}:
        return None
    return None if is_production() else path


def _split_roles(raw: str) -> tuple[str, ...]:
    roles = tuple(sorted({item.strip().lower() for item in raw.split(",") if item.strip()}))
    return roles or ("user",)


def _principal_from_env_roles(*, admin: bool, auth_source: str) -> Principal:
    if admin:
        roles = ("admin", "user")
        user_id = os.getenv("DOCFLOW_ADMIN_USER_ID", "admin")
    else:
        roles = _split_roles(os.getenv("DOCFLOW_DEFAULT_ROLES", "user"))
        user_id = os.getenv("DOCFLOW_DEFAULT_USER_ID", "api_user")
    return Principal(
        user_id=user_id,
        tenant_id=os.getenv("DOCFLOW_DEFAULT_TENANT_ID", "default"),
        roles=roles,
        auth_source=auth_source,
    )


def _valid_token(token: str, expected: Iterable[str]) -> bool:
    token = token.strip()
    return bool(token) and any(token == item.strip() for item in expected if item and item.strip())


_jwks_clients: dict[str, Any] = {}


def _auth_mode() -> str:
    configured = os.getenv("DOCFLOW_AUTH_MODE", "").strip().lower()
    if configured:
        if configured not in {"oidc", "legacy"}:
            raise ValueError("DOCFLOW_AUTH_MODE must be oidc or legacy")
        return configured
    return "oidc" if is_production() else "legacy"


def validate_auth_configuration() -> str:
    mode = _auth_mode()
    if is_production() and mode != "oidc":
        raise RuntimeError("production requires DOCFLOW_AUTH_MODE=oidc")
    if mode == "oidc":
        missing = [
            name for name in ("DOCFLOW_OIDC_ISSUER", "DOCFLOW_OIDC_AUDIENCE", "DOCFLOW_OIDC_JWKS_URL")
            if not os.getenv(name, "").strip()
        ]
        if missing:
            raise RuntimeError("OIDC authentication configuration is incomplete: " + ", ".join(missing))
    return mode


def _decode_oidc_token(token: str) -> dict[str, Any]:
    try:
        import jwt
    except ImportError as ex:  # pragma: no cover - dependency is part of production image
        raise RuntimeError("PyJWT is required for OIDC authentication") from ex

    issuer = os.getenv("DOCFLOW_OIDC_ISSUER", "").strip().rstrip("/")
    audience = os.getenv("DOCFLOW_OIDC_AUDIENCE", "").strip()
    jwks_url = os.getenv("DOCFLOW_OIDC_JWKS_URL", "").strip()
    if not issuer or not audience or not jwks_url:
        raise RuntimeError("DOCFLOW_OIDC_ISSUER/AUDIENCE/JWKS_URL are required")
    algorithms = [
        value.strip() for value in os.getenv("DOCFLOW_OIDC_ALGORITHMS", "RS256").split(",")
        if value.strip()
    ]
    allowed = {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512"}
    if not algorithms or not set(algorithms).issubset(allowed):
        raise RuntimeError("DOCFLOW_OIDC_ALGORITHMS must contain only asymmetric signing algorithms")
    client = _jwks_clients.get(jwks_url)
    if client is None:
        client = jwt.PyJWKClient(jwks_url, cache_keys=True)
        _jwks_clients[jwks_url] = client
    signing_key = client.get_signing_key_from_jwt(token).key
    return jwt.decode(
        token,
        signing_key,
        algorithms=algorithms,
        issuer=issuer,
        audience=audience,
        options={"require": ["exp", "iat", "sub"]},
        leeway=max(int(os.getenv("DOCFLOW_OIDC_LEEWAY_SECONDS", "30")), 0),
    )


def _principal_from_oidc_claims(claims: dict[str, Any]) -> Principal:
    tenant_claim = os.getenv("DOCFLOW_OIDC_TENANT_CLAIM", "tenant_id")
    roles_claim = os.getenv("DOCFLOW_OIDC_ROLES_CLAIM", "roles")
    user_claim = os.getenv("DOCFLOW_OIDC_USER_CLAIM", "sub")
    tenant_id = str(claims.get(tenant_claim) or "").strip()
    user_id = str(claims.get(user_claim) or "").strip()
    if not tenant_id or not user_id:
        raise ValueError("OIDC token is missing tenant or user claim")
    raw_roles = claims.get(roles_claim, ["user"])
    if isinstance(raw_roles, str):
        roles = _split_roles(raw_roles.replace(" ", ","))
    elif isinstance(raw_roles, (list, tuple, set)):
        roles = tuple(sorted({str(role).strip().lower() for role in raw_roles if str(role).strip()})) or ("user",)
    else:
        roles = ("user",)
    return Principal(user_id=user_id, tenant_id=tenant_id, roles=roles, auth_source="oidc")


# ---------------------------------------------------------------------------
# Multi-tenant token map (DOCFLOW_AUTH_TOKEN_MAP / DOCFLOW_AUTH_TOKEN_MAP_PATH)
# ---------------------------------------------------------------------------

_token_map_cache: Optional[dict[str, dict]] = None
_token_map_loaded: bool = False
_token_map_error: Optional[str] = None


def _load_token_map() -> Optional[dict[str, dict]]:
    """Parse the token→(tenant, user, roles) map from env or file.

    Returns None when no token map source is configured.
    Raises ValueError on malformed JSON so callers can fail closed.
    """
    global _token_map_cache, _token_map_loaded, _token_map_error

    if _token_map_loaded:
        if _token_map_error:
            raise ValueError(_token_map_error)
        return _token_map_cache

    _token_map_loaded = True

    raw = os.getenv("DOCFLOW_AUTH_TOKEN_MAP", "").strip()
    path = os.getenv("DOCFLOW_AUTH_TOKEN_MAP_PATH", "").strip()

    if not raw and not path:
        return None

    try:
        if raw:
            data = json.loads(raw)
        else:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        _token_map_error = f"Auth token map parse error: {exc}"
        logger.error(_token_map_error)
        raise ValueError(_token_map_error) from exc

    if not isinstance(data, dict):
        _token_map_error = "Auth token map must be a JSON object"
        logger.error(_token_map_error)
        raise ValueError(_token_map_error)

    # Validate entries: each must have tenant_id and user_id
    for tok, entry in data.items():
        if not isinstance(entry, dict):
            _token_map_error = f"Auth token map entry for '{tok}' must be an object"
            logger.error(_token_map_error)
            raise ValueError(_token_map_error)
        if "tenant_id" not in entry or "user_id" not in entry:
            _token_map_error = (
                f"Auth token map entry for '{tok}' must contain 'tenant_id' and 'user_id'"
            )
            logger.error(_token_map_error)
            raise ValueError(_token_map_error)

    _token_map_cache = data
    logger.info("Auth token map loaded with %d entries", len(data))
    return data


def _resolve_token_from_map(raw_token: str) -> Optional[Principal]:
    """Look up *raw_token* in the multi-tenant token map.

    Returns a Principal on match, or None if the token is not in the map.
    """
    token_map = _load_token_map()
    if not token_map:
        return None

    entry = token_map.get(raw_token.strip())
    if entry is None:
        return None

    roles_raw = entry.get("roles", ["user"])
    if isinstance(roles_raw, str):
        roles = _split_roles(roles_raw)
    elif isinstance(roles_raw, (list, tuple)):
        roles = tuple(sorted(set(str(r).strip().lower() for r in roles_raw if r)))
        roles = roles or ("user",)
    else:
        roles = ("user",)

    return Principal(
        user_id=str(entry["user_id"]),
        tenant_id=str(entry["tenant_id"]),
        roles=roles,
        auth_source="token_map",
    )


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------


async def get_current_principal(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
) -> Principal:
    """Return authenticated principal.

    Production requires a configured Bearer token or API key. Non-production
    keeps a dev principal fallback so existing local tests and manual runs do
    not fail before a real auth provider is wired in.
    """
    raw_token = ""
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            raw_token = token.strip()
    if not raw_token and x_api_key:
        raw_token = x_api_key.strip()

    try:
        auth_mode = _auth_mode()
    except ValueError as ex:
        raise HTTPException(status_code=500, detail="authentication configuration error") from ex
    if auth_mode == "oidc":
        if not raw_token or not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Bearer token required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            claims = await asyncio.to_thread(_decode_oidc_token, raw_token)
            return _principal_from_oidc_claims(claims)
        except RuntimeError as ex:
            logger.error("OIDC configuration error: %s", ex)
            raise HTTPException(status_code=500, detail="authentication configuration error") from ex
        except Exception as ex:
            logger.warning("OIDC token rejected: %s", type(ex).__name__)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            ) from ex

    # 1. Check multi-tenant token map (new — takes precedence)
    if raw_token:
        try:
            principal = _resolve_token_from_map(raw_token)
            if principal is not None:
                return principal
        except ValueError:
            # Token map parse error → fail closed in production
            if is_production():
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="authentication configuration error",
                )
            # In dev, fall through to static tokens / dev bypass

    # 2. Check static admin / user tokens (legacy)
    admin_tokens = [
        os.getenv("DOCFLOW_ADMIN_API_TOKEN", ""),
        os.getenv("DOCFLOW_ADMIN_API_KEY", ""),
    ]
    user_tokens = [
        os.getenv("DOCFLOW_API_TOKEN", ""),
        os.getenv("DOCFLOW_API_KEY", ""),
    ]

    if _valid_token(raw_token, admin_tokens):
        return _principal_from_env_roles(admin=True, auth_source="admin_token")
    if _valid_token(raw_token, user_tokens):
        return _principal_from_env_roles(admin=False, auth_source="api_token")

    if not is_production():
        roles = _split_roles(os.getenv("DOCFLOW_DEV_AUTH_ROLES", "admin,user"))
        return Principal(
            user_id=os.getenv("DOCFLOW_DEV_USER_ID", "dev_user"),
            tenant_id=os.getenv("DOCFLOW_DEV_TENANT_ID", "default"),
            roles=roles,
            auth_source="dev_bypass",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_user(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    return principal


async def require_admin(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin role required")
    return principal


def bind_principal_user_and_permission(target: object, principal: Principal) -> None:
    """Validate explicit OIDC scope hints, then bind server-derived identity."""
    fields_set = set(getattr(target, "model_fields_set", set()) or set())
    enforce_consistency = _auth_mode() == "oidc"
    expected = {
        "user_id": principal.user_id,
        "tenant_id": principal.tenant_id,
        "permission_level": principal.permission_level,
    }
    for field_name, principal_value in expected.items():
        if not hasattr(target, field_name):
            continue
        supplied = getattr(target, field_name)
        if (
            enforce_consistency
            and field_name in fields_set
            and str(supplied or "")
            and str(supplied) != str(principal_value)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"request {field_name} does not match authenticated principal",
            )
        setattr(target, field_name, principal_value)


# ── Phase 4 (R-MI05): 统一请求上下文 ─────────────────────────────────────

@dataclass(frozen=True)
class RequestContext:
    """跨层传递的请求上下文，统一承载身份和权限信息。

    替代散落在各层的独立 user_id / tenant_id / conv_id / doc_id 参数。
    """
    user_id: str
    tenant_id: str = "default"
    conv_id: str = ""
    doc_id: Optional[str] = None
    allowed_doc_ids: Optional[list[str]] = None
    permission_level: str = "default"

    @classmethod
    def from_principal(cls, principal: Principal, *,
                       conv_id: str = "",
                       doc_id: Optional[str] = None,
                       allowed_doc_ids: Optional[list[str]] = None) -> "RequestContext":
        return cls(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            conv_id=conv_id,
            doc_id=doc_id,
            allowed_doc_ids=allowed_doc_ids,
            permission_level=principal.permission_level,
        )
