from __future__ import annotations

import os


_ON_VALUES = {"1", "true", "yes", "on", "desktop"}


def is_desktop_mode() -> bool:
    """Return whether DocFlow should use local desktop defaults."""
    return os.getenv("DOCFLOW_DESKTOP_MODE", "").strip().lower() in _ON_VALUES


def apply_desktop_defaults() -> None:
    """Apply conservative local defaults for explicit desktop mode."""
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("CHROMA_HOST", "localhost")
    os.environ.setdefault("CHROMA_PORT", "8001")
    os.environ.setdefault("CHROMA_PERSIST_DIRECTORY", "./data/chroma")
    os.environ.setdefault("DOCFLOW_RELATIONAL_BACKEND", "mysql")
    os.environ.setdefault("DOCFLOW_REQUIRE_MYSQL", "1")
    os.environ.setdefault("DOCFLOW_MYSQL_HOST", "localhost")
    os.environ.setdefault("DOCFLOW_MYSQL_PORT", "3306")
    os.environ.setdefault("DOCFLOW_MYSQL_USER", "docflow")
    os.environ.setdefault("DOCFLOW_MYSQL_DATABASE", "docflow")
    os.environ.setdefault("DOCFLOW_UPLOAD_DIR", "./data/uploads")
    os.environ.setdefault("DOCFLOW_MEDIA_DIR", "./data/media")
