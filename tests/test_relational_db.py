from __future__ import annotations

import pytest

from core.relational_db import relational_backend, translate_sql


def test_mysql_translation_covers_docflow_sqlite_dialect():
    ddl = translate_sql(
        """
        CREATE TABLE IF NOT EXISTS sample (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL,
            payload_json TEXT,
            enabled BOOLEAN NOT NULL DEFAULT 0,
            PRIMARY KEY(tenant_id, id)
        )
        """
    )
    assert "AUTO_INCREMENT" in ddl
    assert "tenant_id VARCHAR(128)" in ddl
    assert "payload_json LONGTEXT" in ddl
    assert "TINYINT(1)" in ddl

    insert = translate_sql(
        "INSERT OR IGNORE INTO sample(tenant_id,payload_json) VALUES(?,?)"
    )
    assert insert.startswith("INSERT IGNORE")
    assert insert.count("%s") == 2

    upsert = translate_sql(
        """INSERT INTO sample(tenant_id,payload_json) VALUES(?,?)
        ON CONFLICT(tenant_id) DO UPDATE SET payload_json=excluded.payload_json"""
    )
    assert "ON DUPLICATE KEY UPDATE" in upsert
    assert "payload_json=VALUES(payload_json)" in upsert


def test_qmark_inside_string_literal_is_not_replaced():
    translated = translate_sql("SELECT '?' AS literal_value, value FROM sample WHERE id=?")
    assert "SELECT '?'" in translated
    assert translated.endswith("id=%s")


def test_indexed_digest_and_tier_columns_are_bounded():
    translated = translate_sql(
        """
        CREATE TABLE sample (
            digest TEXT NOT NULL,
            tier TEXT NOT NULL,
            payload TEXT
        )
        """
    )
    assert "digest VARCHAR(128)" in translated
    assert "tier VARCHAR(128)" in translated
    assert "payload LONGTEXT" in translated


def test_paths_urls_and_reasons_remain_lossless_longtext():
    translated = translate_sql(
        """
        CREATE TABLE sample (
            file_path TEXT NOT NULL,
            callback_url TEXT,
            failure_reason TEXT,
            sheet_name TEXT NOT NULL
        )
        """
    )
    assert "file_path LONGTEXT" in translated
    assert "callback_url LONGTEXT" in translated
    assert "failure_reason LONGTEXT" in translated
    assert "sheet_name VARCHAR(128)" in translated


def test_longtext_default_is_translated_to_mysql_expression():
    translated = translate_sql(
        "CREATE TABLE sample (payload_json TEXT NOT NULL DEFAULT '{}')"
    )
    assert "payload_json LONGTEXT NOT NULL DEFAULT ('{}')" in translated


def test_leading_schema_comment_does_not_bypass_create_translation():
    translated = translate_sql(
        """-- legacy audit table
        CREATE TABLE sample (
            tenant_id TEXT NOT NULL DEFAULT 'default',
            payload_json TEXT NOT NULL DEFAULT '{}'
        )"""
    )
    assert translated.startswith("CREATE TABLE sample")
    assert "tenant_id VARCHAR(128)" in translated
    assert "payload_json LONGTEXT NOT NULL DEFAULT ('{}')" in translated


def test_alter_table_text_column_is_translated():
    translated = translate_sql(
        "ALTER TABLE agent_tasks ADD COLUMN run_id TEXT NOT NULL DEFAULT ''"
    )
    assert translated.endswith("run_id VARCHAR(128) NOT NULL DEFAULT ''")


def test_production_guard_rejects_sqlite(monkeypatch):
    monkeypatch.setenv("DOCFLOW_RELATIONAL_BACKEND", "sqlite")
    monkeypatch.setenv("DOCFLOW_REQUIRE_MYSQL", "1")
    with pytest.raises(RuntimeError, match="MySQL is required"):
        relational_backend()


def test_backend_rejects_unknown_provider(monkeypatch):
    monkeypatch.setenv("DOCFLOW_RELATIONAL_BACKEND", "postgres")
    monkeypatch.delenv("DOCFLOW_REQUIRE_MYSQL", raising=False)
    with pytest.raises(ValueError, match="mysql or sqlite"):
        relational_backend()


def test_backend_defaults_to_mysql_outside_test_override(monkeypatch):
    monkeypatch.delenv("DOCFLOW_RELATIONAL_BACKEND", raising=False)
    monkeypatch.delenv("DOCFLOW_REQUIRE_MYSQL", raising=False)
    assert relational_backend() == "mysql"
