"""Durable relational store for experience, candidates, Wiki and eval reports."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from core.relational_db import (
    connect as relational_connect,
    integrity_errors,
    relational_hint_path,
)
from knowledge_evolution.models import (
    CandidateStatus,
    ExperienceEventInput,
    KnowledgeCandidateDraft,
    ValidationReport,
    WikiReleaseStatus,
    canonical_hash,
    canonical_json,
    new_id,
    normalize_text,
    slugify,
    utc_now,
)


class KnowledgeEvolutionStore:
    """Short-transaction store shared by SQLite tests and Docker MySQL."""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or relational_hint_path()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate()

    def _connect(self) -> Any:
        conn = relational_connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _migrate(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS knowledge_experience_events (
            event_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            trace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            outcome TEXT NOT NULL,
            outcome_confidence REAL NOT NULL,
            knowledge_confidence REAL NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            schema_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_events_scope
            ON knowledge_experience_events(tenant_id, user_id, created_at);
        CREATE INDEX IF NOT EXISTS ix_knowledge_events_trace
            ON knowledge_experience_events(trace_id, run_id, task_id);

        CREATE TABLE IF NOT EXISTS knowledge_candidates (
            candidate_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            candidate_type TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            canonical_key TEXT NOT NULL UNIQUE,
            content_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            source_refs_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            extraction_version TEXT NOT NULL,
            target_page_id TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            schema_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(candidate_id, revision)
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_candidates_scope
            ON knowledge_candidates(tenant_id, scope_type, scope_id, status, updated_at);
        CREATE INDEX IF NOT EXISTS ix_knowledge_candidates_event
            ON knowledge_candidates(source_event_id, revision);

        CREATE TABLE IF NOT EXISTS knowledge_validation_reports (
            validation_id TEXT PRIMARY KEY,
            candidate_id TEXT NOT NULL,
            candidate_revision INTEGER NOT NULL,
            candidate_hash TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            status TEXT NOT NULL,
            score REAL NOT NULL,
            checks_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_validation_candidate
            ON knowledge_validation_reports(candidate_id, candidate_revision, created_at);

        CREATE TABLE IF NOT EXISTS knowledge_wiki_pages (
            page_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            title TEXT NOT NULL,
            slug TEXT NOT NULL,
            current_revision INTEGER NOT NULL,
            editorial_status TEXT NOT NULL,
            release_status TEXT NOT NULL,
            owner_user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(tenant_id, scope_type, scope_id, slug)
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_wiki_scope
            ON knowledge_wiki_pages(tenant_id, scope_type, scope_id, release_status, updated_at);

        CREATE TABLE IF NOT EXISTS knowledge_wiki_revisions (
            revision_id TEXT PRIMARY KEY,
            page_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            candidate_id TEXT NOT NULL,
            candidate_revision INTEGER NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            content TEXT NOT NULL,
            claims_json TEXT NOT NULL,
            source_refs_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            release_status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(page_id, revision)
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_wiki_revision_candidate
            ON knowledge_wiki_revisions(candidate_id, candidate_revision);

        CREATE TABLE IF NOT EXISTS knowledge_eval_runs (
            evaluation_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            candidate_id TEXT NOT NULL,
            candidate_revision INTEGER NOT NULL,
            evaluation_contract TEXT NOT NULL,
            dataset_hash TEXT NOT NULL,
            baseline_json TEXT NOT NULL,
            candidate_json TEXT NOT NULL,
            delta_json TEXT NOT NULL,
            case_results_json TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason_codes_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_knowledge_eval_candidate
            ON knowledge_eval_runs(candidate_id, candidate_revision, created_at);
        """
        conn = self._connect()
        try:
            conn.executescript(schema)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _row(row: Any | None, *, json_fields: Sequence[str] = ()) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        for field in json_fields:
            raw = value.get(field)
            if isinstance(raw, str):
                value[field.removesuffix("_json")] = json.loads(raw)
        return value

    @staticmethod
    def _candidate_key(
        *,
        tenant_id: str,
        user_id: str,
        draft: KnowledgeCandidateDraft,
    ) -> str:
        return canonical_hash(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "scope_type": draft.scope_type,
                "scope_id": draft.scope_id,
                "candidate_type": draft.candidate_type.value,
                "title": normalize_text(draft.title),
                "content": normalize_text(draft.content),
                "schema_version": "knowledge-evolution-v1",
            }
        )

    def append_event(self, value: ExperienceEventInput) -> dict[str, Any]:
        evidence = [item.to_dict() for item in value.evidence]
        idempotency_key = value.idempotency_key or canonical_hash(
            {
                "tenant_id": value.tenant_id,
                "user_id": value.user_id,
                "event_type": value.event_type,
                "source_type": value.source_type,
                "source_ref": value.source_ref,
                "payload": value.payload,
            }
        )
        now = utc_now()
        event_id = new_id("experience_event")
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM knowledge_experience_events WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return self._row(existing, json_fields=("payload_json", "evidence_json")) or {}
            try:
                conn.execute(
                    """
                    INSERT INTO knowledge_experience_events(
                        event_id,tenant_id,user_id,trace_id,run_id,task_id,event_type,
                        source_type,source_ref,payload_json,evidence_json,outcome,
                        outcome_confidence,knowledge_confidence,idempotency_key,
                        schema_version,created_at,resolved_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        event_id,
                        value.tenant_id,
                        value.user_id,
                        value.trace_id,
                        value.run_id,
                        value.task_id,
                        value.event_type,
                        value.source_type,
                        value.source_ref,
                        canonical_json(value.payload),
                        canonical_json(evidence),
                        value.reported_outcome.value,
                        0.0,
                        0.0,
                        idempotency_key,
                        "knowledge-evolution-v1",
                        now,
                        None,
                    ),
                )
            except integrity_errors():
                existing = conn.execute(
                    "SELECT * FROM knowledge_experience_events WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
                if existing is None:
                    raise
                return self._row(existing, json_fields=("payload_json", "evidence_json")) or {}
        return self.get_event(event_id)

    def get_event(self, event_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM knowledge_experience_events WHERE event_id=?", (event_id,)
            ).fetchone()
        finally:
            conn.close()
        value = self._row(row, json_fields=("payload_json", "evidence_json"))
        if value is None:
            raise KeyError(f"experience event not found: {event_id}")
        return value

    def resolve_event(
        self,
        event_id: str,
        *,
        outcome: str,
        outcome_confidence: float,
        knowledge_confidence: float,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE knowledge_experience_events
                SET outcome=?,outcome_confidence=?,knowledge_confidence=?,resolved_at=?
                WHERE event_id=?
                """,
                (outcome, outcome_confidence, knowledge_confidence, now, event_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"experience event not found: {event_id}")
        return self.get_event(event_id)

    def create_candidate(
        self,
        *,
        tenant_id: str,
        user_id: str,
        source_event_id: str,
        draft: KnowledgeCandidateDraft,
    ) -> dict[str, Any]:
        canonical_key = self._candidate_key(tenant_id=tenant_id, user_id=user_id, draft=draft)
        content_hash = canonical_hash({"title": draft.title, "content": draft.content})
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM knowledge_candidates WHERE canonical_key=?", (canonical_key,)
            ).fetchone()
            if existing is not None:
                return self._row(
                    existing,
                    json_fields=("source_refs_json", "evidence_json", "metadata_json"),
                ) or {}
            candidate_id = new_id("candidate")
            conn.execute(
                """
                INSERT INTO knowledge_candidates(
                    candidate_id,revision,tenant_id,user_id,scope_type,scope_id,
                    candidate_type,title,content,canonical_key,content_hash,status,
                    source_event_id,source_refs_json,evidence_json,extraction_version,
                    target_page_id,metadata_json,schema_version,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    candidate_id,
                    1,
                    tenant_id,
                    user_id,
                    draft.scope_type,
                    draft.scope_id,
                    draft.candidate_type.value,
                    draft.title,
                    draft.content,
                    canonical_key,
                    content_hash,
                    CandidateStatus.CANDIDATE.value,
                    source_event_id,
                    canonical_json(list(draft.source_refs)),
                    canonical_json(list(draft.evidence)),
                    draft.extraction_version,
                    draft.target_page_id,
                    canonical_json(draft.metadata),
                    "knowledge-evolution-v1",
                    now,
                    now,
                ),
            )
        return self.get_candidate(candidate_id, revision=1)

    def revise_candidate(
        self,
        candidate_id: str,
        *,
        draft: KnowledgeCandidateDraft,
        expected_revision: int,
    ) -> dict[str, Any]:
        current = self.get_candidate(candidate_id)
        if int(current["revision"]) != int(expected_revision):
            raise ValueError("candidate revision conflict")
        canonical_key = self._candidate_key(
            tenant_id=str(current["tenant_id"]),
            user_id=str(current["user_id"]),
            draft=draft,
        )
        content_hash = canonical_hash({"title": draft.title, "content": draft.content})
        revision = expected_revision + 1
        now = utc_now()
        with self.transaction() as conn:
            duplicate = conn.execute(
                "SELECT * FROM knowledge_candidates WHERE canonical_key=?", (canonical_key,)
            ).fetchone()
            if duplicate is not None:
                return self._row(
                    duplicate,
                    json_fields=("source_refs_json", "evidence_json", "metadata_json"),
                ) or {}
            conn.execute(
                """
                INSERT INTO knowledge_candidates(
                    candidate_id,revision,tenant_id,user_id,scope_type,scope_id,
                    candidate_type,title,content,canonical_key,content_hash,status,
                    source_event_id,source_refs_json,evidence_json,extraction_version,
                    target_page_id,metadata_json,schema_version,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    candidate_id,
                    revision,
                    current["tenant_id"],
                    current["user_id"],
                    draft.scope_type,
                    draft.scope_id,
                    draft.candidate_type.value,
                    draft.title,
                    draft.content,
                    canonical_key,
                    content_hash,
                    CandidateStatus.CANDIDATE.value,
                    current["source_event_id"],
                    canonical_json(list(draft.source_refs)),
                    canonical_json(list(draft.evidence)),
                    draft.extraction_version,
                    draft.target_page_id,
                    canonical_json(draft.metadata),
                    "knowledge-evolution-v1",
                    now,
                    now,
                ),
            )
        return self.get_candidate(candidate_id, revision=revision)

    def get_candidate(
        self,
        candidate_id: str,
        *,
        revision: int | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        sql = "SELECT * FROM knowledge_candidates WHERE candidate_id=?"
        params: list[Any] = [candidate_id]
        if revision is not None:
            sql += " AND revision=?"
            params.append(int(revision))
        if tenant_id is not None:
            sql += " AND tenant_id=?"
            params.append(tenant_id)
        sql += " ORDER BY revision DESC LIMIT 1"
        conn = self._connect()
        try:
            row = conn.execute(sql, tuple(params)).fetchone()
        finally:
            conn.close()
        value = self._row(
            row,
            json_fields=("source_refs_json", "evidence_json", "metadata_json"),
        )
        if value is None:
            raise KeyError(f"knowledge candidate not found: {candidate_id}")
        return value

    def list_candidates(
        self,
        *,
        tenant_id: str,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        sql = """
        SELECT c.* FROM knowledge_candidates c
        JOIN (
            SELECT candidate_id, MAX(revision) AS max_revision
            FROM knowledge_candidates WHERE tenant_id=? GROUP BY candidate_id
        ) latest ON latest.candidate_id=c.candidate_id AND latest.max_revision=c.revision
        WHERE c.tenant_id=?
        """
        params: list[Any] = [tenant_id, tenant_id]
        if status:
            sql += " AND c.status=?"
            params.append(status)
        sql += " ORDER BY c.updated_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()
        return [
            self._row(row, json_fields=("source_refs_json", "evidence_json", "metadata_json")) or {}
            for row in rows
        ]

    def set_candidate_status(
        self,
        candidate_id: str,
        revision: int,
        status: CandidateStatus | str,
    ) -> dict[str, Any]:
        normalized = CandidateStatus(status).value
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE knowledge_candidates SET status=?,updated_at=?
                WHERE candidate_id=? AND revision=?
                """,
                (normalized, utc_now(), candidate_id, int(revision)),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"knowledge candidate not found: {candidate_id}@{revision}")
        return self.get_candidate(candidate_id, revision=revision)

    def add_validation_report(self, report: ValidationReport) -> dict[str, Any]:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_validation_reports(
                    validation_id,candidate_id,candidate_revision,candidate_hash,
                    policy_version,status,score,checks_json,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    report.validation_id,
                    report.candidate_id,
                    report.candidate_revision,
                    report.candidate_hash,
                    report.policy_version,
                    report.status.value,
                    report.score,
                    canonical_json([check.to_dict() for check in report.checks]),
                    report.created_at,
                ),
            )
        return self.get_validation_report(report.validation_id)

    def get_validation_report(self, validation_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM knowledge_validation_reports WHERE validation_id=?",
                (validation_id,),
            ).fetchone()
        finally:
            conn.close()
        value = self._row(row, json_fields=("checks_json",))
        if value is None:
            raise KeyError(f"validation report not found: {validation_id}")
        return value

    def latest_validation(self, candidate_id: str, revision: int) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM knowledge_validation_reports
                WHERE candidate_id=? AND candidate_revision=?
                ORDER BY created_at DESC LIMIT 1
                """,
                (candidate_id, int(revision)),
            ).fetchone()
        finally:
            conn.close()
        return self._row(row, json_fields=("checks_json",))

    def find_wiki_page(
        self,
        *,
        tenant_id: str,
        scope_type: str,
        scope_id: str,
        title: str,
    ) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM knowledge_wiki_pages
                WHERE tenant_id=? AND scope_type=? AND scope_id=? AND slug=?
                """,
                (tenant_id, scope_type, scope_id, slugify(title)),
            ).fetchone()
        finally:
            conn.close()
        return self._row(row)

    def get_wiki_revision(self, page_id: str, revision: int | None = None) -> dict[str, Any]:
        sql = "SELECT * FROM knowledge_wiki_revisions WHERE page_id=?"
        params: list[Any] = [page_id]
        if revision is not None:
            sql += " AND revision=?"
            params.append(int(revision))
        sql += " ORDER BY revision DESC LIMIT 1"
        conn = self._connect()
        try:
            row = conn.execute(sql, tuple(params)).fetchone()
        finally:
            conn.close()
        value = self._row(row, json_fields=("claims_json", "source_refs_json"))
        if value is None:
            raise KeyError(f"wiki revision not found: {page_id}")
        return value

    def stage_candidate(self, candidate_id: str, revision: int) -> dict[str, Any]:
        candidate = self.get_candidate(candidate_id, revision=revision)
        conn = self._connect()
        try:
            already_staged = conn.execute(
                """
                SELECT * FROM knowledge_wiki_revisions
                WHERE candidate_id=? AND candidate_revision=? AND release_status=?
                ORDER BY revision DESC LIMIT 1
                """,
                (candidate_id, int(revision), WikiReleaseStatus.STAGED.value),
            ).fetchone()
        finally:
            conn.close()
        if already_staged is not None:
            return self._row(
                already_staged, json_fields=("claims_json", "source_refs_json")
            ) or {}
        validation = self.latest_validation(candidate_id, revision)
        if validation is None or validation["status"] != "passed":
            raise ValueError("candidate requires a passed validation report before staging")
        if validation["candidate_hash"] != candidate["content_hash"]:
            raise ValueError("validation report does not match candidate revision hash")
        if candidate["status"] not in {
            CandidateStatus.VALIDATED.value,
            CandidateStatus.STAGED.value,
        }:
            raise ValueError("candidate status does not permit staging")

        slug = slugify(str(candidate["title"]))
        page = self.find_wiki_page(
            tenant_id=str(candidate["tenant_id"]),
            scope_type=str(candidate["scope_type"]),
            scope_id=str(candidate["scope_id"]),
            title=str(candidate["title"]),
        )
        now = utc_now()
        page_id = (
            str(page["page_id"])
            if page is not None
            else "wiki_" + canonical_hash(
                {
                    "tenant_id": candidate["tenant_id"],
                    "scope_type": candidate["scope_type"],
                    "scope_id": candidate["scope_id"],
                    "slug": slug,
                }
            )[:24]
        )
        wiki_revision = int(page["current_revision"]) + 1 if page is not None else 1
        claim_id = "claim_" + canonical_hash(
            {"candidate_id": candidate_id, "revision": revision, "content": candidate["content"]}
        )[:24]
        claims = [
            {
                "claim_id": claim_id,
                "text": candidate["content"],
                "candidate_id": candidate_id,
                "candidate_revision": revision,
                "evidence": candidate["evidence"],
            }
        ]
        summary = str(candidate["content"]).strip().splitlines()[0][:300]
        with self.transaction() as conn:
            if page is None:
                conn.execute(
                    """
                    INSERT INTO knowledge_wiki_pages(
                        page_id,tenant_id,scope_type,scope_id,title,slug,current_revision,
                        editorial_status,release_status,owner_user_id,created_at,updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        page_id,
                        candidate["tenant_id"],
                        candidate["scope_type"],
                        candidate["scope_id"],
                        candidate["title"],
                        slug,
                        wiki_revision,
                        "reviewed",
                        WikiReleaseStatus.STAGED.value,
                        candidate["user_id"],
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE knowledge_wiki_revisions SET release_status=?
                    WHERE page_id=? AND revision=?
                    """,
                    (
                        WikiReleaseStatus.DEPRECATED.value,
                        page_id,
                        int(page["current_revision"]),
                    ),
                )
                conn.execute(
                    """
                    UPDATE knowledge_wiki_pages
                    SET title=?,current_revision=?,editorial_status=?,release_status=?,updated_at=?
                    WHERE page_id=?
                    """,
                    (
                        candidate["title"],
                        wiki_revision,
                        "reviewed",
                        WikiReleaseStatus.STAGED.value,
                        now,
                        page_id,
                    ),
                )
            conn.execute(
                """
                INSERT INTO knowledge_wiki_revisions(
                    revision_id,page_id,revision,candidate_id,candidate_revision,title,
                    summary,content,claims_json,source_refs_json,content_hash,
                    release_status,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    new_id("wiki_revision"),
                    page_id,
                    wiki_revision,
                    candidate_id,
                    revision,
                    candidate["title"],
                    summary,
                    candidate["content"],
                    canonical_json(claims),
                    canonical_json(candidate["source_refs"]),
                    candidate["content_hash"],
                    WikiReleaseStatus.STAGED.value,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE knowledge_candidates SET status=?,updated_at=?
                WHERE candidate_id=? AND revision=?
                """,
                (CandidateStatus.STAGED.value, now, candidate_id, revision),
            )
        return self.get_wiki_revision(page_id, wiki_revision)

    def list_wiki_pages(
        self,
        *,
        tenant_id: str,
        scope_type: str | None = None,
        scope_id: str | None = None,
        release_statuses: Sequence[str] = ("staged", "active"),
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in release_statuses)
        sql = f"SELECT * FROM knowledge_wiki_pages WHERE tenant_id=? AND release_status IN ({placeholders})"
        params: list[Any] = [tenant_id, *release_statuses]
        if scope_type is not None:
            sql += " AND scope_type=?"
            params.append(scope_type)
        if scope_id is not None:
            sql += " AND scope_id=?"
            params.append(scope_id)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()
        return [self._row(row) or {} for row in rows]

    @staticmethod
    def _search_terms(text: str) -> set[str]:
        lowered = normalize_text(text)
        terms = set(re.findall(r"[a-z0-9_\-]{2,}|[\u4e00-\u9fff]", lowered))
        chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
        terms.update(chinese[index : index + 2] for index in range(max(0, len(chinese) - 1)))
        return {term for term in terms if term}

    def search_wiki(
        self,
        query: str,
        *,
        tenant_id: str,
        scope_type: str | None = None,
        scope_id: str | None = None,
        top_k: int = 5,
        release_statuses: Sequence[str] = ("staged", "active"),
    ) -> list[dict[str, Any]]:
        query_terms = self._search_terms(query)
        if not query_terms:
            return []
        pages = self.list_wiki_pages(
            tenant_id=tenant_id,
            scope_type=scope_type,
            scope_id=scope_id,
            release_statuses=release_statuses,
        )
        scored: list[dict[str, Any]] = []
        for page in pages:
            revision = self.get_wiki_revision(str(page["page_id"]), int(page["current_revision"]))
            title_terms = self._search_terms(str(page["title"]))
            content_terms = self._search_terms(str(revision["content"]))
            overlap = len(query_terms & content_terms) / max(1, len(query_terms))
            title_overlap = len(query_terms & title_terms) / max(1, len(query_terms))
            score = round(0.7 * overlap + 0.3 * title_overlap, 6)
            if score <= 0:
                continue
            scored.append(
                {
                    "doc_id": f"wiki:{page['page_id']}",
                    "chunk_id": f"wiki:{page['page_id']}:r{revision['revision']}",
                    "page_id": page["page_id"],
                    "title": page["title"],
                    "content": revision["content"],
                    "score": score,
                    "retrieval_mode": "wiki_lexical",
                    "release_status": page["release_status"],
                    "source_refs": revision["source_refs"],
                    "claims": revision["claims"],
                }
            )
        scored.sort(key=lambda item: (-float(item["score"]), str(item["doc_id"])))
        return scored[: max(1, int(top_k))]

    def list_wiki_revisions_for_candidate(
        self,
        candidate_id: str,
        candidate_revision: int,
        *,
        release_status: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
        SELECT r.* FROM knowledge_wiki_revisions r
        JOIN knowledge_wiki_pages p
          ON p.page_id=r.page_id AND p.current_revision=r.revision
        WHERE r.candidate_id=? AND r.candidate_revision=?
        """
        params: list[Any] = [candidate_id, int(candidate_revision)]
        if release_status is not None:
            sql += " AND r.release_status=?"
            params.append(WikiReleaseStatus(release_status).value)
        sql += " ORDER BY r.revision DESC"
        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()
        return [
            self._row(row, json_fields=("claims_json", "source_refs_json")) or {}
            for row in rows
        ]

    def rollback_wiki_page(
        self,
        page_id: str,
        *,
        reason: str,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        conn = self._connect()
        try:
            page_row = conn.execute(
                "SELECT * FROM knowledge_wiki_pages WHERE page_id=?", (page_id,)
            ).fetchone()
        finally:
            conn.close()
        page = self._row(page_row)
        if page is None:
            raise KeyError(f"wiki page not found: {page_id}")
        current_revision = int(page["current_revision"])
        if expected_revision is not None and current_revision != int(expected_revision):
            raise ValueError("wiki revision changed before rollback")
        current = self.get_wiki_revision(page_id, current_revision)
        candidate = self.get_candidate(
            str(current["candidate_id"]), revision=int(current["candidate_revision"])
        )
        metadata = dict(candidate.get("metadata") or {})
        metadata["rollback_reason"] = reason
        metadata["rolled_back_at"] = utc_now()
        now = utc_now()
        previous_revision = int(current["revision"]) - 1
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE knowledge_wiki_revisions SET release_status=?
                WHERE page_id=? AND revision=?
                """,
                (WikiReleaseStatus.DEPRECATED.value, page_id, int(current["revision"])),
            )
            if previous_revision > 0:
                conn.execute(
                    """
                    UPDATE knowledge_wiki_revisions SET release_status=?
                    WHERE page_id=? AND revision=?
                    """,
                    (WikiReleaseStatus.STAGED.value, page_id, previous_revision),
                )
                conn.execute(
                    """
                    UPDATE knowledge_wiki_pages
                    SET current_revision=?,release_status=?,editorial_status=?,updated_at=?
                    WHERE page_id=?
                    """,
                    (previous_revision, WikiReleaseStatus.STAGED.value, "reviewed", now, page_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE knowledge_wiki_pages
                    SET release_status=?,editorial_status=?,updated_at=? WHERE page_id=?
                    """,
                    (WikiReleaseStatus.DEPRECATED.value, "rolled_back", now, page_id),
                )
            conn.execute(
                """
                UPDATE knowledge_candidates SET status=?,updated_at=?,metadata_json=?
                WHERE candidate_id=? AND revision=?
                """,
                (
                    CandidateStatus.DEPRECATED.value,
                    now,
                    canonical_json(metadata),
                    current["candidate_id"],
                    int(current["candidate_revision"]),
                ),
            )
        return self.get_wiki_revision(page_id, previous_revision if previous_revision > 0 else None)

    def record_evaluation(self, report: Mapping[str, Any]) -> dict[str, Any]:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_eval_runs(
                    evaluation_id,tenant_id,candidate_id,candidate_revision,
                    evaluation_contract,dataset_hash,baseline_json,candidate_json,
                    delta_json,case_results_json,decision,reason_codes_json,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    report["evaluation_id"],
                    report["tenant_id"],
                    report["candidate_id"],
                    int(report["candidate_revision"]),
                    report["evaluation_contract"],
                    report["dataset_hash"],
                    canonical_json(report["baseline"]),
                    canonical_json(report["candidate"]),
                    canonical_json(report["delta"]),
                    canonical_json(report["case_results"]),
                    report["decision"],
                    canonical_json(report["reason_codes"]),
                    report["created_at"],
                ),
            )
        return dict(report)
