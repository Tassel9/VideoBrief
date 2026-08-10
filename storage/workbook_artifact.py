"""Tenant-partitioned MySQL workbook rows for deterministic XLSX queries."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

from core.relational_db import CompatRow, connect as relational_connect, relational_hint_path


ARTIFACT_SCHEMA_VERSION = "workbook-mysql-v1"


def workbook_artifact_key(*, tenant_id: str, doc_id: str) -> str:
    material = f"{tenant_id or 'default'}\x1f{doc_id}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _database_path() -> str:
    return os.getenv("DOCFLOW_WORKBOOK_DB_PATH", "").strip() or relational_hint_path()


def _ensure_schema(connection: Any) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS workbook_artifact_info (
            artifact_key TEXT NOT NULL,
            info_key TEXT NOT NULL,
            value_json TEXT NOT NULL,
            PRIMARY KEY(artifact_key, info_key)
        );
        CREATE TABLE IF NOT EXISTS workbook_artifact_rows (
            row_id INTEGER PRIMARY KEY AUTOINCREMENT,
            artifact_key TEXT NOT NULL,
            sheet_name TEXT NOT NULL,
            row_index INTEGER NOT NULL,
            cell_range TEXT NOT NULL,
            visible INTEGER NOT NULL,
            content TEXT NOT NULL,
            metadata_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_workbook_artifact_rows
            ON workbook_artifact_rows(artifact_key, sheet_name, row_index);
        """
    )


def build_workbook_artifact(
    *,
    parsed_document: Any,
    source_path: str | Path,
    doc_id: str,
    tenant_id: str,
    user_id: str,
) -> Dict[str, Any]:
    source = Path(source_path)
    source_checksum = _sha256_file(source)
    manifest = dict(getattr(parsed_document, "metadata", {}).get("workbook_manifest") or {})
    artifact_key = workbook_artifact_key(tenant_id=tenant_id, doc_id=doc_id)
    rows = []
    for block in getattr(parsed_document, "blocks", ()):
        if str(getattr(block, "block_type", "")) != "sheet_row":
            continue
        metadata = dict(getattr(block, "metadata", {}) or {})
        rows.append((
            artifact_key,
            str(getattr(block, "sheet_name", "") or ""),
            int(metadata.get("row_index") or 0),
            str(getattr(block, "cell_range", "") or ""),
            int(bool(getattr(block, "visible", True))),
            str(getattr(block, "text", "") or ""),
            json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str),
        ))
    info = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "parser_version": str(getattr(parsed_document, "parser_version", "unknown")),
        "doc_id": doc_id,
        "tenant_id": tenant_id,
        "created_by": user_id,
        "source_checksum": source_checksum,
        "manifest": manifest,
    }
    connection = relational_connect(_database_path(), timeout=30)
    try:
        _ensure_schema(connection)
        connection.execute(
            "DELETE FROM workbook_artifact_rows WHERE artifact_key=?", (artifact_key,)
        )
        connection.execute(
            "DELETE FROM workbook_artifact_info WHERE artifact_key=?", (artifact_key,)
        )
        connection.executemany(
            "INSERT INTO workbook_artifact_info(artifact_key,info_key,value_json) VALUES(?,?,?)",
            [
                (artifact_key, key, json.dumps(value, ensure_ascii=False, sort_keys=True))
                for key, value in info.items()
            ],
        )
        connection.executemany(
            """INSERT INTO workbook_artifact_rows(
                artifact_key,sheet_name,row_index,cell_range,visible,content,metadata_json
            ) VALUES(?,?,?,?,?,?,?)""",
            rows,
        )
        connection.commit()
    finally:
        connection.close()
    checksum_payload = json.dumps(
        {"info": info, "rows": rows}, ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")
    return {
        "artifact_type": "workbook_mysql",
        "path": artifact_key,
        "checksum": hashlib.sha256(checksum_payload).hexdigest(),
        "source_checksum": source_checksum,
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "parser_version": info["parser_version"],
        "row_count": len(rows),
        "manifest": manifest,
    }


def load_workbook_chunks(
    artifact_key: str, *, max_rows: int | None = None
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    clean_key = str(artifact_key or "").strip()
    if not clean_key:
        return [], {"truncated": False, "reason_code": "workbook_artifact_missing"}
    limit = max_rows or max(int(os.getenv("WORKBOOK_QUERY_MAX_ROWS", "200000")), 1)
    connection = relational_connect(_database_path(), timeout=5)
    connection.row_factory = lambda cursor, row: CompatRow(
        [column[0] for column in cursor.description], row
    )
    try:
        _ensure_schema(connection)
        info = {
            row["info_key"]: json.loads(row["value_json"])
            for row in connection.execute(
                "SELECT info_key,value_json FROM workbook_artifact_info WHERE artifact_key=?",
                (clean_key,),
            )
        }
        if not info:
            return [], {"truncated": False, "reason_code": "workbook_artifact_missing"}
        records = connection.execute(
            """SELECT sheet_name,row_index,cell_range,visible,content,metadata_json
               FROM workbook_artifact_rows WHERE artifact_key=?
               ORDER BY sheet_name,row_index LIMIT ?""",
            (clean_key, limit + 1),
        ).fetchall()
    finally:
        connection.close()
    truncated = len(records) > limit
    chunks = []
    for record in records[:limit]:
        metadata = json.loads(record["metadata_json"])
        metadata.update({
            "file_type": "xlsx",
            "sheet_name": record["sheet_name"],
            "cell_range": record["cell_range"],
            "row_index": record["row_index"],
        })
        chunks.append({"content": record["content"], "metadata": metadata})
    return chunks, {
        "truncated": truncated,
        "row_count": len(records) if not truncated else limit,
        "manifest": info.get("manifest") or {},
        "schema_version": info.get("schema_version", "unknown"),
        "source_checksum": info.get("source_checksum", ""),
    }


def delete_workbook_artifact(artifact_key: str) -> bool:
    clean_key = str(artifact_key or "").strip()
    if not clean_key:
        return False
    connection = relational_connect(_database_path(), timeout=30)
    try:
        _ensure_schema(connection)
        rows = connection.execute(
            "DELETE FROM workbook_artifact_rows WHERE artifact_key=?", (clean_key,)
        ).rowcount
        info = connection.execute(
            "DELETE FROM workbook_artifact_info WHERE artifact_key=?", (clean_key,)
        ).rowcount
        connection.commit()
        return bool(rows or info)
    finally:
        connection.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
