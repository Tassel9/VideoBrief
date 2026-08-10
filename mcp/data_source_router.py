"""Data source routing contracts for hybrid structured+unstructured retrieval.

Defines:
  - DataSourceRoute: routing decision (SQL / RAG / hybrid)
  - SQLResult: structured query result contract
  - HybridFusionContext: merged context for LLM prompt injection
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

DataSourceMode = Literal["structured_only", "unstructured_only", "hybrid", "unknown"]


@dataclass
class DataSourceRoute:
    """data_source 路由决策结果."""
    mode: DataSourceMode
    confidence: float           # 0.0 ~ 1.0
    rules_hit: List[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class SQLResult:
    """数据库查询结果的结构化契约."""
    columns: List[Dict[str, str]]    # [{"name": "product", "type": "TEXT"}, ...]
    rows: List[List[Any]]
    row_count: int
    truncated: bool = False
    sql: str = ""
    source: str = ""                 # 数据库标识，如 "sales_db (MySQL)"
    error: Optional[str] = None
    latency_ms: float = 0.0


@dataclass
class HybridFusionContext:
    """混合检索结果融合上下文，注入 Agent prompt."""
    sql_result: Optional[SQLResult] = None
    rag_chunks: List[Dict[str, Any]] = field(default_factory=list)
    sql_error: Optional[str] = None
    rag_error: Optional[str] = None

    def is_sql_available(self) -> bool:
        return self.sql_result is not None and self.sql_result.error is None

    def is_rag_available(self) -> bool:
        return len(self.rag_chunks) > 0 and self.rag_error is None

    def is_hybrid_available(self) -> bool:
        return self.is_sql_available() and self.is_rag_available()
