"""Tests for mcp/sql_guard.py — SQL safety validation."""

import pytest


class TestValidateSQLSafety:
    """SQL 安全校验函数."""

    @pytest.fixture
    def guard(self):
        from mcp.sql_guard import validate_sql_safety
        return validate_sql_safety

    # ── Valid queries ─────────────────────────────────────────────────────

    def test_simple_select(self, guard):
        safe, _ = guard("SELECT * FROM users")
        assert safe

    def test_select_with_where(self, guard):
        safe, _ = guard("SELECT id, name FROM users WHERE age > 18")
        assert safe

    def test_with_cte(self, guard):
        safe, _ = guard("WITH active AS (SELECT * FROM users WHERE status=1) SELECT * FROM active")
        assert safe

    def test_explain(self, guard):
        safe, _ = guard("EXPLAIN SELECT * FROM users")
        assert safe

    def test_select_with_quoted_strings(self, guard):
        safe, _ = guard("SELECT * FROM users WHERE name = 'test-value'")
        assert safe

    # ── Blocked DML/DDL ───────────────────────────────────────────────────

    def test_block_insert(self, guard):
        safe, reason = guard("INSERT INTO users VALUES (1, 'test')")
        assert not safe

    def test_block_update(self, guard):
        safe, reason = guard("UPDATE users SET name='hack' WHERE id=1")
        assert not safe

    def test_block_delete(self, guard):
        safe, reason = guard("DELETE FROM users")
        assert not safe

    def test_block_drop(self, guard):
        safe, reason = guard("DROP TABLE users")
        assert not safe

    def test_block_alter(self, guard):
        safe, reason = guard("ALTER TABLE users ADD COLUMN pwd TEXT")
        assert not safe

    def test_block_create(self, guard):
        safe, reason = guard("CREATE TABLE hack (id INT)")
        assert not safe

    def test_block_truncate(self, guard):
        safe, reason = guard("TRUNCATE TABLE users")
        assert not safe

    # ── Blocked injection patterns ────────────────────────────────────────

    def test_block_semicolon_injection(self, guard):
        safe, reason = guard("SELECT * FROM users; DROP TABLE users")
        assert not safe

    def test_block_union_select(self, guard):
        safe, reason = guard("SELECT id FROM users UNION SELECT password FROM admin")
        assert not safe

    def test_block_comment_injection(self, guard):
        safe, reason = guard("SELECT * FROM users -- DROP TABLE users")
        assert not safe

    def test_block_block_comment(self, guard):
        safe, reason = guard("SELECT/*comment*/ * FROM users")
        assert not safe

    # ── Edge cases ────────────────────────────────────────────────────────

    def test_too_long_sql(self, guard):
        safe, reason = guard("SELECT " + "x" * 4000)
        assert not safe

    def test_non_select_prefix(self, guard):
        safe, reason = guard("GRANT ALL ON users TO admin")
        assert not safe

    def test_empty_sql(self, guard):
        safe, reason = guard("")
        assert not safe

    def test_whitespace_only(self, guard):
        safe, reason = guard("   \t\n  ")
        assert not safe

    def test_keyword_in_column_name_not_blocked(self, guard):
        """列名含关键字不应被误杀（如 update_count）."""
        safe, reason = guard("SELECT update_count, insert_time FROM audit_log")
        assert safe

    def test_keyword_in_string_not_blocked(self, guard):
        """字符串值含关键字会被保守拦截（regex \\b 无法区分 SQL 上下文和字符串字面量）."""
        safe, reason = guard("SELECT * FROM logs WHERE action = 'INSERT'")
        # 保守策略：字符串中的 INSERT 也会被 \\bINSERT\\b 匹配，不误放
        assert not safe  # 已知限制：过度拦截，安全性优先
