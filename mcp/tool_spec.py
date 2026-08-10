"""Lightweight declarative tool registration helpers."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from mcp.tool_manifest import ToolManifest
from mcp.tool_manager import Tool


@dataclass
class ToolSpec:
    """Declarative Tool definition. The dict key supplies the tool name."""

    description: str
    handler: Callable
    schema: Dict[str, Any]
    category: str = "general"
    tags: List[str] = field(default_factory=list)
    output_schema: Optional[Dict[str, Any]] = None
    cache_ttl: float = 0.0
    timeout_s: float = 30.0
    supports_rerank: bool = False
    fallback: Optional[Callable] = None
    manifest: Optional[ToolManifest] = None
    version: str = "0.0.0"  # R-PTS03
    deprecated: bool = False  # R-TIS04
    superseded_by: Optional[str] = None  # R-TIS04

    def to_tool(self, name: str) -> Tool:
        return Tool(
            name=name,
            description=self.description,
            handler=self.handler,
            schema=self.schema,
            output_schema=self.output_schema,
            category=self.category,
            tags=self.tags,
            cache_ttl=self.cache_ttl,
            timeout_s=self.timeout_s,
            supports_rerank=self.supports_rerank,
            fallback=self.fallback,
            manifest=self.manifest,
            version=self.version,
            deprecated=self.deprecated,
            superseded_by=self.superseded_by,
        )


def register_tools(tool_manager: Any, specs: Dict[str, ToolSpec]) -> None:
    for name, spec in specs.items():
        tool_manager.register(spec.to_tool(name))
