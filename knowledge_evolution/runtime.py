"""Lazy runtime construction for the FastAPI adapter."""

from __future__ import annotations

from functools import lru_cache

from knowledge_evolution.service import KnowledgeEvolutionService


@lru_cache(maxsize=1)
def get_knowledge_evolution_service() -> KnowledgeEvolutionService:
    return KnowledgeEvolutionService()


def reset_knowledge_evolution_service() -> None:
    get_knowledge_evolution_service.cache_clear()
