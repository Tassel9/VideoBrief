"""Fail-fast configuration for the isolated SAG service.

The service deliberately accepts only MySQL plus Elasticsearch.  Local
SQLite/LanceDB defaults from zleap-sag are never allowed in DocFlow.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class SagServiceSettings:
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str
    es_url: str
    llm_api_key: str
    llm_model: str
    llm_base_url: str
    embedding_model: str
    embedding_api_key: str
    embedding_base_url: str
    service_token: str
    llm_max_tokens: int = 8192
    extraction_enabled: bool = True
    extraction_concurrency: int = 3
    default_strategy: str = "multi"
    schema_auto_create: bool = False

    @classmethod
    def from_env(cls) -> "SagServiceSettings":
        strategy = os.getenv("SAG_SERVICE_DEFAULT_STRATEGY", "multi").strip().lower()
        if strategy not in {"vector", "multi"}:
            raise ValueError("SAG_SERVICE_DEFAULT_STRATEGY must be vector or multi")
        mysql_host = _required("DOCFLOW_MYSQL_HOST")
        mysql_user = _required("DOCFLOW_MYSQL_USER")
        mysql_password = _required("DOCFLOW_MYSQL_PASSWORD")
        mysql_database = _required("DOCFLOW_MYSQL_DATABASE")
        es_url = _required("SAG_ES_URL").rstrip("/")
        if not es_url.startswith(("http://", "https://")):
            raise ValueError("SAG_ES_URL must be an HTTP(S) URL")
        return cls(
            mysql_host=mysql_host,
            mysql_port=_positive_int("DOCFLOW_MYSQL_PORT", 3306),
            mysql_user=mysql_user,
            mysql_password=mysql_password,
            mysql_database=mysql_database,
            es_url=es_url,
            llm_api_key=_required("SAG_LLM_API_KEY"),
            llm_model=_required("SAG_LLM_MODEL"),
            llm_base_url=os.getenv("SAG_LLM_BASE_URL", "").strip(),
            embedding_model=_required("SAG_EMBEDDING_MODEL"),
            embedding_api_key=os.getenv("SAG_EMBEDDING_API_KEY", "").strip()
            or _required("SAG_LLM_API_KEY"),
            embedding_base_url=os.getenv("SAG_EMBEDDING_BASE_URL", "").strip()
            or os.getenv("SAG_LLM_BASE_URL", "").strip(),
            service_token=_required("SAG_RAG_SERVICE_TOKEN"),
            llm_max_tokens=_positive_int("SAG_LLM_MAX_TOKENS", 8192),
            extraction_enabled=os.getenv("SAG_EXTRACTION_ENABLED", "1").strip().lower()
            not in {"0", "false", "no", "off"},
            extraction_concurrency=_positive_int("SAG_EXTRACTION_CONCURRENCY", 3),
            default_strategy=strategy,
            schema_auto_create=os.getenv("SAG_SCHEMA_AUTO_CREATE", "0").strip().lower()
            in {"1", "true", "yes", "on"},
        )

    def public_dict(self) -> dict[str, object]:
        return {
            "relational_provider": "mysql",
            "vector_provider": "es",
            "mysql_host": self.mysql_host,
            "mysql_port": self.mysql_port,
            "mysql_database": self.mysql_database,
            "es_url": self.es_url,
            "llm_model": self.llm_model,
            "llm_max_tokens": self.llm_max_tokens,
            "embedding_model": self.embedding_model,
            "extraction_enabled": self.extraction_enabled,
            "default_strategy": self.default_strategy,
            "schema_auto_create": self.schema_auto_create,
        }
