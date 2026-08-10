"""Namespace helpers that prevent the Harness runtime reading retired state."""

from __future__ import annotations

import os
import re


DEFAULT_MEMORY_NAMESPACE = "harness-v1"
_VALID_NAMESPACE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,62}$")


def memory_namespace() -> str:
    value = os.getenv("DOCFLOW_MEMORY_NAMESPACE", DEFAULT_MEMORY_NAMESPACE).strip()
    if not _VALID_NAMESPACE.fullmatch(value):
        raise ValueError(
            "DOCFLOW_MEMORY_NAMESPACE must be 2-63 characters containing only letters, "
            "digits, dot, underscore or hyphen"
        )
    return value


def redis_key(key: str) -> str:
    return f"{memory_namespace()}:{key}"


def redis_pattern(pattern: str) -> str:
    return redis_key(pattern)


def collection_name(name: str) -> str:
    """Return a Chroma-compatible collection name isolated by runtime version."""
    return f"{memory_namespace()}__{name}"
