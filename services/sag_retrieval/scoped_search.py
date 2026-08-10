"""Scope-first SAG retrieval.

All candidate identifiers are derived from the DocFlow scope table before an
Elasticsearch kNN request or a graph hop is executed.  This closes the gap in
zleap-sag 0.7.1, whose public engine only filters by source_config_id.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def authorized_id_filter(values: Iterable[str]) -> dict[str, Any]:
    """Build an exact ES document-id filter from server-authorized UUIDs."""
    return {"terms": {"_id": _unique(values)}}


@dataclass(frozen=True)
class AuthorizedChunk:
    sag_chunk_id: str
    source_chunk_id: str
    doc_id: str
    media_id: str
    tenant_id: str
    user_id: str
    title: str
    source_type: str

    def metadata(self, *, strategy: str) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "doc_id": self.doc_id,
            "media_id": self.media_id,
            "title": self.title,
            "source_type": self.source_type,
            "source_chunk_id": self.source_chunk_id,
            "sag_chunk_id": self.sag_chunk_id,
            "retrieval_provider": "sag",
            "retrieval_mode": f"sag_{strategy}",
        }


class ScopedSagSearcher:
    """Use SAG embeddings/events while keeping every search stage allowlisted."""

    def __init__(self, *, session_factory: Any, es_client: Any) -> None:
        self._session_factory = session_factory
        self._es_client = es_client

    async def _scope_chunks(self, scope: Any) -> list[AuthorizedChunk]:
        from sqlalchemy import bindparam, text

        predicates = ["tenant_id = :tenant_id"]
        params: dict[str, Any] = {"tenant_id": scope.tenant_id}
        expanding: list[str] = []
        if scope.allowed_doc_ids or scope.allowed_media_ids:
            allowed = []
            if scope.allowed_doc_ids:
                allowed.append("doc_id IN :doc_ids")
                params["doc_ids"] = list(scope.allowed_doc_ids)
                expanding.append("doc_ids")
            if scope.allowed_media_ids:
                allowed.append("media_id IN :media_ids")
                params["media_ids"] = list(scope.allowed_media_ids)
                expanding.append("media_ids")
            predicates.append("(" + " OR ".join(allowed) + ")")
        elif scope.conv_id:
            # A conversation with no server-derived links is intentionally empty.
            return []
        elif scope.user_id:
            predicates.append("user_id = :user_id")
            params["user_id"] = scope.user_id

        statement = text(
            "SELECT sag_chunk_id, source_chunk_id, doc_id, media_id, tenant_id, "
            "user_id, title, source_type FROM docflow_sag_chunk_scope WHERE "
            + " AND ".join(predicates)
        )
        for name in expanding:
            statement = statement.bindparams(bindparam(name, expanding=True))
        async with self._session_factory() as session:
            rows = (await session.execute(statement, params)).mappings().all()
        return [AuthorizedChunk(**dict(row)) for row in rows]

    async def search(
        self,
        *,
        query: str,
        scope: Any,
        top_k: int,
        strategy: str,
    ) -> list[dict[str, Any]]:
        chunks = await self._scope_chunks(scope)
        if not chunks:
            return []
        selected = strategy
        if selected == "auto":
            selected = "multi"
        if selected == "multi":
            results = await self._multi_search(query, chunks, top_k)
            if results:
                return results
            # Event extraction can be disabled or still pending.  Exact chunk
            # vector retrieval is the bounded fallback, not an unscoped query.
        return await self._vector_search(query, chunks, top_k, strategy="vector")

    async def _vector_search(
        self,
        query: str,
        chunks: list[AuthorizedChunk],
        top_k: int,
        *,
        strategy: str,
    ) -> list[dict[str, Any]]:
        from zleap.sag.modules.load.processor import DocumentProcessor

        processor = DocumentProcessor()
        vector = await processor.generate_embedding(query)
        chunk_map = {chunk.sag_chunk_id: chunk for chunk in chunks}
        source_config_id = self._single_source_config(chunks)
        hits = await self._es_client.vector_search(
            index="source_chunks",
            field="content_vector",
            vector=vector,
            size=min(max(top_k * 3, top_k), len(chunk_map)),
            filter_query=authorized_id_filter(chunk_map),
            routing=source_config_id,
        )
        results = []
        for hit in hits:
            sag_id = str(hit.get("chunk_id") or hit.get("_id") or "")
            chunk = chunk_map.get(sag_id)
            if chunk is None:
                continue
            results.append(
                {
                    "source_chunk_id": chunk.source_chunk_id,
                    "score": float(hit.get("_score") or 0.0),
                    # Evidence text is hydrated from DocFlow after this call.
                    "content": "",
                    "metadata": chunk.metadata(strategy=strategy),
                }
            )
            if len(results) >= top_k:
                break
        return results

    async def _authorized_graph(
        self, chunks: list[AuthorizedChunk]
    ) -> tuple[list[str], list[str]]:
        from sqlalchemy import bindparam, text

        chunk_ids = [chunk.sag_chunk_id for chunk in chunks]
        event_stmt = text(
            "SELECT id FROM source_event WHERE chunk_id IN :chunk_ids "
            "AND (status IS NULL OR status <> 'DELETED')"
        ).bindparams(bindparam("chunk_ids", expanding=True))
        async with self._session_factory() as session:
            event_ids = [row[0] for row in (await session.execute(event_stmt, {"chunk_ids": chunk_ids})).all()]
            if not event_ids:
                return [], []
            entity_stmt = text(
                "SELECT DISTINCT entity_id FROM event_entity WHERE event_id IN :event_ids"
            ).bindparams(bindparam("event_ids", expanding=True))
            entity_ids = [
                row[0]
                for row in (await session.execute(entity_stmt, {"event_ids": event_ids})).all()
            ]
        return _unique(event_ids), _unique(entity_ids)

    async def _entity_vector_candidates(
        self,
        query_entities: list[str],
        authorized_entity_ids: list[str],
        source_config_id: str,
    ) -> list[str]:
        if not query_entities or not authorized_entity_ids:
            return []
        from zleap.sag.modules.load.processor import DocumentProcessor

        processor = DocumentProcessor()
        selected: list[str] = []
        filter_query = authorized_id_filter(authorized_entity_ids)
        for name in query_entities:
            vector = await processor.generate_embedding(name)
            hits = await self._es_client.vector_search(
                index="entity_vectors",
                field="vector",
                vector=vector,
                size=min(20, len(authorized_entity_ids)),
                filter_query=filter_query,
                routing=source_config_id,
            )
            for hit in hits:
                if float(hit.get("_score") or 0.0) < 0.9:
                    continue
                entity_id = str(hit.get("entity_id") or "")
                if entity_id in authorized_entity_ids:
                    selected.append(entity_id)
        return _unique(selected)

    async def _events_for_entities(
        self, entity_ids: list[str], authorized_event_ids: list[str]
    ) -> list[str]:
        if not entity_ids or not authorized_event_ids:
            return []
        from sqlalchemy import bindparam, text

        statement = text(
            "SELECT DISTINCT event_id FROM event_entity "
            "WHERE entity_id IN :entity_ids AND event_id IN :event_ids"
        ).bindparams(
            bindparam("entity_ids", expanding=True),
            bindparam("event_ids", expanding=True),
        )
        async with self._session_factory() as session:
            rows = await session.execute(
                statement,
                {"entity_ids": entity_ids, "event_ids": authorized_event_ids},
            )
        return _unique(row[0] for row in rows.all())

    async def _expand_authorized_events(
        self, seeds: list[str], authorized_event_ids: list[str], *, hops: int = 1
    ) -> list[str]:
        """Graph expansion whose two SQL legs both include the event allowlist."""
        if not seeds:
            return []
        from sqlalchemy import bindparam, text

        seen = set(seeds)
        frontier = set(seeds)
        for _ in range(max(0, hops)):
            if not frontier:
                break
            entity_stmt = text(
                "SELECT DISTINCT entity_id FROM event_entity WHERE event_id IN :event_ids"
            ).bindparams(bindparam("event_ids", expanding=True))
            async with self._session_factory() as session:
                entities = [
                    row[0]
                    for row in (
                        await session.execute(entity_stmt, {"event_ids": list(frontier)})
                    ).all()
                ]
                if not entities:
                    break
                event_stmt = text(
                    "SELECT DISTINCT event_id FROM event_entity WHERE entity_id IN :entity_ids "
                    "AND event_id IN :authorized_event_ids"
                ).bindparams(
                    bindparam("entity_ids", expanding=True),
                    bindparam("authorized_event_ids", expanding=True),
                )
                expanded = {
                    row[0]
                    for row in (
                        await session.execute(
                            event_stmt,
                            {
                                "entity_ids": entities,
                                "authorized_event_ids": authorized_event_ids,
                            },
                        )
                    ).all()
                }
            frontier = expanded - seen
            seen.update(expanded)
        return list(seen)

    async def _multi_search(
        self, query: str, chunks: list[AuthorizedChunk], top_k: int
    ) -> list[dict[str, Any]]:
        from zleap.sag.modules.load.processor import DocumentProcessor
        from zleap.sag.modules.search.multi import MultiSearcher

        authorized_events, authorized_entities = await self._authorized_graph(chunks)
        if not authorized_events:
            return []
        source_config_id = self._single_source_config(chunks)
        helper = MultiSearcher()
        query_entities = await helper.step1_extract_entities(query)
        entity_candidates = await self._entity_vector_candidates(
            query_entities, authorized_entities, source_config_id
        )
        entity_event_ids = await self._events_for_entities(entity_candidates, authorized_events)

        processor = DocumentProcessor()
        query_vector = await processor.generate_embedding(query)
        vector_hits = await self._es_client.vector_search(
            index="event_vectors",
            field="title_vector",
            vector=query_vector,
            size=min(max(top_k * 4, top_k), len(authorized_events)),
            filter_query=authorized_id_filter(authorized_events),
            routing=source_config_id,
        )
        scores = {event_id: 0.0 for event_id in entity_event_ids}
        for hit in vector_hits:
            event_id = str(hit.get("event_id") or "")
            if event_id in authorized_events:
                scores[event_id] = max(scores.get(event_id, 0.0), float(hit.get("_score") or 0.0))
        seeds = list(scores)
        if not seeds:
            return []
        candidates = await self._expand_authorized_events(seeds, authorized_events, hops=1)
        ranked = await helper.step6_coarse_rank(
            query=query,
            event_ids=candidates,
            source_config_ids=[source_config_id],
            max_events=min(max(top_k * 8, top_k), 100),
        )
        details, _ = await helper.step4_fetch_event_details([item["event_id"] for item in ranked])
        rerank_input = helper._build_candidates(ranked, details)
        reranked = await helper.step7_llm_rerank(
            query=query,
            items=rerank_input,
            top_k=min(top_k, 20),
        )
        chosen = reranked or rerank_input[:top_k]
        chosen_ids = [item["event_id"] for item in chosen]
        chunk_details = await helper.step8_fetch_chunks(chosen_ids)
        chunk_map = {chunk.sag_chunk_id: chunk for chunk in chunks}
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in chosen:
            detail = chunk_details.get(item["event_id"], {})
            chunk = chunk_map.get(str(detail.get("chunk_id") or ""))
            if chunk is None or chunk.source_chunk_id in seen:
                continue
            seen.add(chunk.source_chunk_id)
            results.append(
                {
                    "source_chunk_id": chunk.source_chunk_id,
                    "score": float(item.get("score") or 0.0),
                    "content": "",
                    "metadata": chunk.metadata(strategy="multi"),
                }
            )
            if len(results) >= top_k:
                break
        return results

    @staticmethod
    def _single_source_config(chunks: list[AuthorizedChunk]) -> str:
        # Scope rows are tenant-bound; the deterministic tenant source id is
        # persisted in each SAG chunk and validated when candidates are loaded.
        from .scope import source_config_id_for_tenant

        return source_config_id_for_tenant(chunks[0].tenant_id)
