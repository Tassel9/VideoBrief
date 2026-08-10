"""Internal wire contracts for scoped SAG indexing and retrieval."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class SearchScope(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=191)
    user_id: str = Field(default="", max_length=191)
    conv_id: str = Field(default="", max_length=191)
    explicit_doc_id: str = Field(default="", max_length=191)
    allowed_doc_ids: list[str] = Field(default_factory=list, max_length=1000)
    allowed_media_ids: list[str] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def normalize(self) -> "SearchScope":
        self.tenant_id = self.tenant_id.strip()
        self.user_id = self.user_id.strip()
        self.conv_id = self.conv_id.strip()
        self.explicit_doc_id = self.explicit_doc_id.strip()
        self.allowed_doc_ids = list(dict.fromkeys(x.strip() for x in self.allowed_doc_ids if x.strip()))
        self.allowed_media_ids = list(
            dict.fromkeys(x.strip() for x in self.allowed_media_ids if x.strip())
        )
        if self.explicit_doc_id:
            self.allowed_doc_ids = [self.explicit_doc_id]
        return self


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=8000)
    top_k: int = Field(default=10, ge=1, le=50)
    strategy: Literal["auto", "vector", "multi"] = "auto"
    scope: SearchScope


class SearchHit(BaseModel):
    source_chunk_id: str
    score: float = 0.0
    content: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    results: list[SearchHit]
    strategy: str
    scope_fingerprint: str


class ChunkInput(BaseModel):
    source_chunk_id: str = Field(min_length=1, max_length=191)
    content: str = Field(min_length=1)
    heading: str = Field(default="", max_length=500)
    rank: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class IndexRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=191)
    user_id: str = Field(min_length=1, max_length=191)
    doc_id: str = Field(min_length=1, max_length=191)
    title: str = Field(min_length=1, max_length=500)
    file_type: str = Field(default="", max_length=50)
    chunks: list[ChunkInput] = Field(min_length=1, max_length=10000)


class IndexResponse(BaseModel):
    tenant_id: str
    doc_id: str
    source_config_id: str
    article_id: str
    chunk_count: int
    event_count: int


class DeleteResponse(BaseModel):
    tenant_id: str
    doc_id: str
    deleted: bool
