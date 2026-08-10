"""Constant-time bearer authentication for the private service boundary."""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, status


def require_service_token(expected: str, authorization: str | None) -> None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid service credential",
            headers={"WWW-Authenticate": "Bearer"},
        )


def authorization_header(authorization: str | None = Header(default=None)) -> str | None:
    return authorization
