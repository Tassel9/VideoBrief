"""Pinned zleap-sag 0.7.1 runtime with DocFlow-owned chunk boundaries."""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from .config import SagServiceSettings
from .schemas import IndexRequest, SearchRequest
from .scope import article_id_for_document, sag_chunk_id, source_config_id_for_tenant

logger = logging.getLogger(__name__)


class SagRuntime:
    """One process-global SAG resource container, serialized at lifecycle edges."""

    def __init__(self, settings: SagServiceSettings) -> None:
        self.settings = settings
        self._engine: Any = None
        self._session_factory: Any = None
        self._es_client: Any = None
        self._searcher: Any = None
        self._lock = asyncio.Lock()

    def _engine_config(self) -> Any:
        from zleap.sag import EngineConfig
        from zleap.sag.config import EmbeddingConfig, ESConfig, LLMConfig, RelationalConfig

        return EngineConfig(
            relational=RelationalConfig(
                provider="mysql",
                host=self.settings.mysql_host,
                port=self.settings.mysql_port,
                user=self.settings.mysql_user,
                password=self.settings.mysql_password,
                database=self.settings.mysql_database,
            ),
            vector_provider="es",
            es=ESConfig(hosts=[self.settings.es_url]),
            llm=LLMConfig(
                api_key=self.settings.llm_api_key,
                model=self.settings.llm_model,
                base_url=self.settings.llm_base_url or None,
                max_tokens=self.settings.llm_max_tokens,
            ),
            embedding=EmbeddingConfig(
                model=self.settings.embedding_model,
                api_key=self.settings.embedding_api_key,
                base_url=self.settings.embedding_base_url or None,
            ),
            language="zh",
        )

    async def start(self) -> None:
        if self._engine is not None:
            return
        from zleap.sag import DataEngine
        from zleap.sag.core.storage.client import get_es_client

        async with self._lock:
            if self._engine is not None:
                return
            engine = DataEngine(self._engine_config())
            await engine.start()
            if self.settings.schema_auto_create:
                await engine.init_schema()
                await self._create_scope_table(engine.resources.relational.session_factory())
            self._session_factory = engine.resources.relational.session_factory()
            self._es_client = get_es_client()
            await self._assert_scope_table()
            from .scoped_search import ScopedSagSearcher

            self._searcher = ScopedSagSearcher(
                session_factory=self._session_factory,
                es_client=self._es_client,
            )
            self._engine = engine

    async def close(self) -> None:
        async with self._lock:
            if self._engine is not None:
                await self._engine.aclose()
            self._engine = self._session_factory = self._es_client = self._searcher = None

    async def ready(self) -> bool:
        if self._engine is None or self._session_factory is None:
            return False
        from sqlalchemy import text

        try:
            async with self._session_factory() as session:
                await session.execute(text("SELECT 1"))
            await self._engine.resources.vector.ping()
            return True
        except Exception:
            return False

    async def search(self, request: SearchRequest) -> list[dict[str, Any]]:
        if self._searcher is None:
            raise RuntimeError("SAG runtime is not started")
        strategy = request.strategy
        if strategy == "auto":
            strategy = self.settings.default_strategy
        return await self._searcher.search(
            query=request.query,
            scope=request.scope,
            top_k=request.top_k,
            strategy=strategy,
        )

    async def index_document(self, request: IndexRequest) -> dict[str, Any]:
        if self._engine is None or self._session_factory is None:
            raise RuntimeError("SAG runtime is not started")
        source_config_id = source_config_id_for_tenant(request.tenant_id)
        article_id = article_id_for_document(request.tenant_id, request.doc_id)
        async with self._lock:
            await self.delete_document(request.tenant_id, request.doc_id, _locked=True)
            rows = await self._persist_chunks(request, source_config_id, article_id)
            await self._index_vectors(rows, source_config_id)
            event_count = await self._extract(rows, source_config_id, article_id)
        return {
            "tenant_id": request.tenant_id,
            "doc_id": request.doc_id,
            "source_config_id": source_config_id,
            "article_id": article_id,
            "chunk_count": len(rows),
            "event_count": event_count,
        }

    async def _persist_chunks(
        self, request: IndexRequest, source_config_id: str, article_id: str
    ) -> list[dict[str, Any]]:
        from sqlalchemy import text
        from zleap.sag.db import Article, ArticleSection, SourceChunk, SourceConfig

        rows: list[dict[str, Any]] = []
        async with self._session_factory() as session:
            source = await session.get(SourceConfig, source_config_id)
            if source is None:
                session.add(
                    SourceConfig(
                        id=source_config_id,
                        name=f"docflow-tenant-{request.tenant_id[:48]}",
                        description="DocFlow tenant knowledge base",
                        target_config={"tenant_id": request.tenant_id},
                    )
                )
            session.add(
                Article(
                    id=article_id,
                    source_config_id=source_config_id,
                    source_id=request.doc_id,
                    title=request.title,
                    content="\n\n".join(chunk.content for chunk in request.chunks),
                    status="PENDING",
                    parse_status="PARSED",
                    extra_data={
                        "tenant_id": request.tenant_id,
                        "user_id": request.user_id,
                        "file_type": request.file_type,
                    },
                )
            )
            for index, chunk in enumerate(request.chunks):
                stored_chunk_id = sag_chunk_id(chunk.source_chunk_id)
                section_id = str(uuid.uuid5(uuid.UUID(article_id), f"section:{stored_chunk_id}"))
                metadata = dict(chunk.metadata)
                scope_doc_id = str(metadata.get("doc_id") or request.doc_id)
                metadata.update(
                    {
                        "source_chunk_id": chunk.source_chunk_id,
                        "tenant_id": request.tenant_id,
                        "user_id": request.user_id,
                        "doc_id": scope_doc_id,
                        "sag_resource_id": request.doc_id,
                    }
                )
                session.add(
                    ArticleSection(
                        id=section_id,
                        article_id=article_id,
                        order_index=index,
                        render_group_index=index,
                        type=str(metadata.get("block_type") or "TEXT").upper(),
                        rank=chunk.rank,
                        heading=chunk.heading or request.title,
                        content=chunk.content,
                        raw_content=chunk.content,
                        length=len(chunk.content),
                        extra_data=metadata,
                    )
                )
                session.add(
                    SourceChunk(
                        id=stored_chunk_id,
                        source_config_id=source_config_id,
                        source_type="ARTICLE",
                        source_id=article_id,
                        article_id=article_id,
                        content=chunk.content,
                        raw_content=chunk.content,
                        extra_data=metadata,
                        references=[section_id],
                        heading=chunk.heading or request.title,
                        rank=chunk.rank,
                        chunk_length=len(chunk.content),
                    )
                )
                row = {
                    "sag_chunk_id": stored_chunk_id,
                    "source_chunk_id": chunk.source_chunk_id,
                    "resource_id": request.doc_id,
                    "doc_id": scope_doc_id,
                    "media_id": str(metadata.get("media_id") or ""),
                    "tenant_id": request.tenant_id,
                    "user_id": request.user_id,
                    "title": request.title,
                    "source_type": str(metadata.get("source_type") or "document_chunk"),
                    "heading": chunk.heading or request.title,
                    "content": chunk.content,
                    "rank": chunk.rank,
                    "references": [section_id],
                }
                rows.append(row)
                await session.execute(
                    text(
                        "INSERT INTO docflow_sag_chunk_scope "
                        "(sag_chunk_id, source_chunk_id, source_config_id, article_id, resource_id, tenant_id, "
                        "user_id, doc_id, media_id, title, source_type, metadata_json) "
                        "VALUES (:sag_chunk_id, :source_chunk_id, :source_config_id, :article_id, "
                        ":resource_id, :tenant_id, :user_id, :doc_id, :media_id, :title, :source_type, :metadata_json)"
                    ),
                    {
                        **{key: row[key] for key in (
                            "sag_chunk_id", "source_chunk_id", "tenant_id", "user_id",
                            "resource_id", "doc_id", "media_id", "title", "source_type",
                        )},
                        "source_config_id": source_config_id,
                        "article_id": article_id,
                        "metadata_json": json.dumps(metadata, ensure_ascii=False),
                    },
                )
            await session.commit()
        return rows

    async def _index_vectors(self, rows: list[dict[str, Any]], source_config_id: str) -> None:
        from zleap.sag.core.storage.repositories.source_chunk_repository import SourceChunkRepository
        from zleap.sag.modules.load.processor import DocumentProcessor

        processor = DocumentProcessor()
        repository = SourceChunkRepository(self._es_client)
        for row in rows:
            content_vector = await processor.generate_embedding(row["content"])
            heading_vector = await processor.generate_embedding(row["heading"])
            await repository.index_chunk(
                chunk_id=row["sag_chunk_id"],
                source_id=article_id_for_document(row["tenant_id"], row["resource_id"]),
                source_config_id=source_config_id,
                rank=row["rank"],
                heading=row["heading"],
                content=row["content"],
                heading_vector=heading_vector,
                content_vector=content_vector,
                references=row["references"],
                source_chunk_id=row["source_chunk_id"],
                doc_id=row["doc_id"],
                tenant_id=row["tenant_id"],
                user_id=row["user_id"],
                media_id=row["media_id"],
            )

    async def _extract(
        self, rows: list[dict[str, Any]], source_config_id: str, article_id: str
    ) -> int:
        if not self.settings.extraction_enabled:
            return 0
        from zleap.sag.modules.extract.config import ExtractConfig

        events = await self._engine._extractor.extract(
            ExtractConfig(
                source_config_id=source_config_id,
                article_id=article_id,
                chunk_ids=[row["sag_chunk_id"] for row in rows],
                max_concurrency=self.settings.extraction_concurrency,
                enable_entity_vector_sync=True,
                enable_event_vector_sync=True,
            )
        )
        return len(events)

    async def delete_document(
        self, tenant_id: str, doc_id: str, *, _locked: bool = False
    ) -> bool:
        if self._session_factory is None:
            raise RuntimeError("SAG runtime is not started")
        if not _locked:
            async with self._lock:
                return await self.delete_document(tenant_id, doc_id, _locked=True)
        from sqlalchemy import bindparam, delete, select, text
        from zleap.sag.db import Article, ArticleSection, EventEntity, SourceChunk, SourceEvent

        source_config_id = source_config_id_for_tenant(tenant_id)
        article_id = article_id_for_document(tenant_id, doc_id)
        async with self._session_factory() as session:
            chunk_ids = [
                row[0]
                for row in (
                    await session.execute(
                        text(
                            "SELECT sag_chunk_id FROM docflow_sag_chunk_scope "
                            "WHERE tenant_id=:tenant_id AND resource_id=:doc_id"
                        ),
                        {"tenant_id": tenant_id, "doc_id": doc_id},
                    )
                ).all()
            ]
            event_ids = [
                row[0]
                for row in (
                    await session.execute(select(SourceEvent.id).where(SourceEvent.article_id == article_id))
                ).all()
            ]
            entity_ids: list[str] = []
            if event_ids:
                entity_ids = [
                    row[0]
                    for row in (
                        await session.execute(
                            select(EventEntity.entity_id).where(EventEntity.event_id.in_(event_ids))
                        )
                    ).all()
                ]
                await session.execute(delete(EventEntity).where(EventEntity.event_id.in_(event_ids)))
                await session.execute(delete(SourceEvent).where(SourceEvent.id.in_(event_ids)))
            if chunk_ids:
                await session.execute(delete(SourceChunk).where(SourceChunk.id.in_(chunk_ids)))
            await session.execute(delete(ArticleSection).where(ArticleSection.article_id == article_id))
            article_result = await session.execute(delete(Article).where(Article.id == article_id))
            await session.execute(
                text(
                    "DELETE FROM docflow_sag_chunk_scope "
                    "WHERE tenant_id=:tenant_id AND resource_id=:doc_id"
                ),
                {"tenant_id": tenant_id, "doc_id": doc_id},
            )
            await session.commit()

        await self._delete_vectors("source_chunks", chunk_ids, source_config_id)
        await self._delete_vectors("event_vectors", event_ids, source_config_id)
        # Entity rows/vectors are tenant-shared.  Orphan cleanup is deliberately
        # deferred to the maintenance job so a document deletion cannot remove
        # an entity still referenced by another authorized document.
        return bool(chunk_ids or event_ids or getattr(article_result, "rowcount", 0))

    async def _delete_vectors(self, index: str, ids: list[str], routing: str) -> None:
        client = getattr(self._es_client, "client", None)
        for item_id in ids:
            try:
                if client is not None:
                    await client.delete(index=index, id=item_id, routing=routing)
                else:
                    await self._es_client.delete(index=index, id=item_id, routing=routing)
            except Exception as exc:
                if type(exc).__name__ not in {"NotFoundError", "NotFoundException"}:
                    logger.warning("SAG vector delete failed index=%s id=%s: %s", index, item_id, type(exc).__name__)

    async def _create_scope_table(self, session_factory: Any) -> None:
        from sqlalchemy import text

        ddl = """
        CREATE TABLE IF NOT EXISTS docflow_sag_chunk_scope (
            sag_chunk_id CHAR(36) PRIMARY KEY,
            source_chunk_id VARCHAR(191) NOT NULL,
            source_config_id CHAR(36) NOT NULL,
            article_id CHAR(36) NOT NULL,
            resource_id VARCHAR(191) NOT NULL,
            tenant_id VARCHAR(191) NOT NULL,
            user_id VARCHAR(191) NOT NULL,
            doc_id VARCHAR(191) NOT NULL,
            media_id VARCHAR(191) NOT NULL DEFAULT '',
            title VARCHAR(500) NOT NULL DEFAULT '',
            source_type VARCHAR(50) NOT NULL DEFAULT 'document_chunk',
            metadata_json JSON NULL,
            created_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_sag_scope_tenant_user (tenant_id, user_id),
            INDEX idx_sag_scope_tenant_resource (tenant_id, resource_id),
            INDEX idx_sag_scope_tenant_doc (tenant_id, doc_id),
            INDEX idx_sag_scope_tenant_media (tenant_id, media_id),
            UNIQUE KEY uq_sag_scope_source_chunk (tenant_id, source_chunk_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
        async with session_factory() as session:
            await session.execute(text(ddl))
            resource_column = (
                await session.execute(text("SHOW COLUMNS FROM docflow_sag_chunk_scope LIKE 'resource_id'"))
            ).first()
            if resource_column is None:
                await session.execute(
                    text(
                        "ALTER TABLE docflow_sag_chunk_scope "
                        "ADD COLUMN resource_id VARCHAR(191) NOT NULL DEFAULT '' AFTER article_id"
                    )
                )
                await session.execute(
                    text("UPDATE docflow_sag_chunk_scope SET resource_id=doc_id WHERE resource_id=''" )
                )
                await session.execute(
                    text(
                        "CREATE INDEX idx_sag_scope_tenant_resource "
                        "ON docflow_sag_chunk_scope(tenant_id, resource_id)"
                    )
                )
            await session.commit()

    async def _assert_scope_table(self) -> None:
        from sqlalchemy import text

        async with self._session_factory() as session:
            await session.execute(
                text("SELECT sag_chunk_id, resource_id FROM docflow_sag_chunk_scope LIMIT 1")
            )
