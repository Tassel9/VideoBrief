"""Governed knowledge self-update loop for DocFlow.

The package is deliberately independent from FastAPI and model providers so
the extraction -> validation -> Wiki staging -> evaluation path can be replayed
offline and tested hermetically.
"""

from knowledge_evolution.checker import WikiChecker
from knowledge_evolution.evaluator import KnowledgeEvalCase, PairedKnowledgeEvaluator
from knowledge_evolution.extractor import GitDiffKnowledgeExtractor, OutcomeResolver
from knowledge_evolution.service import KnowledgeEvolutionService
from knowledge_evolution.store import KnowledgeEvolutionStore

__all__ = [
    "GitDiffKnowledgeExtractor",
    "KnowledgeEvalCase",
    "KnowledgeEvolutionService",
    "KnowledgeEvolutionStore",
    "OutcomeResolver",
    "PairedKnowledgeEvaluator",
    "WikiChecker",
]
