"""Synchronous relational compatibility boundary for DocFlow stores.

Production is MySQL-only. The SQLite branch exists solely for hermetic unit
tests that pass an explicit temporary database path; Docker sets
``DOCFLOW_RELATIONAL_BACKEND=mysql`` and ``DOCFLOW_REQUIRE_MYSQL=1``.
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence


def relational_backend() -> str:
    backend = os.getenv("DOCFLOW_RELATIONAL_BACKEND", "mysql").strip().lower()
    if backend not in {"mysql", "sqlite"}:
        raise ValueError("DOCFLOW_RELATIONAL_BACKEND must be mysql or sqlite")
    if backend == "sqlite" and os.getenv("DOCFLOW_REQUIRE_MYSQL", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        raise RuntimeError("MySQL is required but DOCFLOW_RELATIONAL_BACKEND is not mysql")
    return backend


def is_mysql_backend() -> bool:
    return relational_backend() == "mysql"


def relational_hint_path(default: str = "./data/docflow/relational.db") -> str:
    """Return a path hint only for test compatibility; MySQL ignores it."""
    configured = os.getenv("DOCFLOW_RELATIONAL_HINT_PATH", "").strip()
    if configured:
        return configured
    if not is_mysql_backend():
        legacy = os.getenv("DOCFLOW_DB_PATH", "").strip()
        if legacy:
            return legacy
    return default


def connect(
    db_path: str | None = None,
    *,
    timeout: float = 30,
    isolation_level: str | None = None,
    uri: bool = False,
) -> Any:
    """Return a sqlite-compatible connection backed by MySQL in production."""
    if not is_mysql_backend():
        if db_path and not str(db_path).startswith("file:"):
            Path(str(db_path)).parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(
            db_path or ":memory:",
            timeout=timeout,
            isolation_level=isolation_level,
            uri=uri,
        )
    try:
        import pymysql
        from pymysql.constants import CLIENT
    except ImportError as exc:  # pragma: no cover - exercised by Docker smoke test
        raise RuntimeError("PyMySQL is required for DOCFLOW_RELATIONAL_BACKEND=mysql") from exc

    required = {
        "host": os.getenv("DOCFLOW_MYSQL_HOST", "").strip(),
        "user": os.getenv("DOCFLOW_MYSQL_USER", "").strip(),
        "password": os.getenv("DOCFLOW_MYSQL_PASSWORD", "").strip(),
        "database": os.getenv("DOCFLOW_MYSQL_DATABASE", "").strip(),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise RuntimeError("missing MySQL configuration: " + ", ".join(missing))
    raw = pymysql.connect(
        host=required["host"],
        port=int(os.getenv("DOCFLOW_MYSQL_PORT", "3306")),
        user=required["user"],
        password=required["password"],
        database=required["database"],
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=max(1, int(timeout)),
        read_timeout=max(1, int(timeout)),
        write_timeout=max(1, int(timeout)),
        client_flag=CLIENT.MULTI_STATEMENTS,
    )
    return MySQLCompatConnection(raw)


def _replace_qmark(sql: str) -> str:
    output: list[str] = []
    quote = ""
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            output.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    output.append(sql[index + 1])
                    index += 1
                else:
                    quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
            output.append(char)
        elif char == "?":
            output.append("%s")
        else:
            output.append(char)
        index += 1
    return "".join(output)


_SHORT_COLUMN_NAMES = {
    "id", "status", "type", "version", "component", "checksum", "consumer_group",
    "channel", "scope", "name", "sheet_name", "domain", "risk_level", "decision", "provider",
    "model", "modality", "pipeline", "file_type", "priority", "role", "action",
    "transport", "kind", "state", "method", "digest", "tier", "source",
}
_SHORT_SUFFIXES = (
    "_id", "_key", "_at", "_date", "_status", "_type", "_version", "_hash",
    "_scope", "_mode", "_state", "_action", "_domain", "_level", "_role",
    "_transport", "_ref", "_code",
)


def _is_short_text_column(name: str, *, key_columns: set[str] | None = None) -> bool:
    lower = name.lower()
    return (
        lower in _SHORT_COLUMN_NAMES
        or lower in (key_columns or set())
        or lower.endswith(_SHORT_SUFFIXES)
    )


def _translate_create_table(sql: str) -> str:
    key_columns: set[str] = set()
    for match in re.finditer(r"(?:PRIMARY KEY|UNIQUE)\s*\(([^)]+)\)", sql, re.IGNORECASE):
        key_columns.update(part.strip().strip("`") for part in match.group(1).split(","))

    def replace_text(match: re.Match[str]) -> str:
        indent, name = match.group(1), match.group(2)
        short = _is_short_text_column(name, key_columns=key_columns)
        # 128 utf8mb4 characters keep even five-column legacy composite keys
        # below InnoDB's 3072-byte index limit.
        return f"{indent}{name} {'VARCHAR(128)' if short else 'LONGTEXT'}"

    sql = re.sub(
        r"(?mi)(^\s*|[,(]\s*)([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\b",
        replace_text,
        sql,
    )
    # MySQL requires defaults for BLOB/TEXT families to be expressed as an
    # expression. Keep large JSON/output/error fields lossless instead of
    # shrinking them to VARCHAR solely because the SQLite DDL uses a default.
    sql = re.sub(
        r"(LONGTEXT\b[^,\n]*\bDEFAULT\s+)(['\"])(.*?)\2",
        lambda match: f"{match.group(1)}({match.group(2)}{match.group(3)}{match.group(2)})",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "BIGINT PRIMARY KEY AUTO_INCREMENT",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(r"\bAUTOINCREMENT\b", "AUTO_INCREMENT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bINTEGER\b", "BIGINT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bREAL\b", "DOUBLE", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bBOOLEAN\b", "TINYINT(1)", sql, flags=re.IGNORECASE)
    return sql


def translate_sql(sql: str) -> str:
    """Translate the limited SQLite dialect used by legacy DocFlow stores."""
    translated = str(sql).strip()
    if not translated:
        return translated
    # Several legacy schema scripts label a statement with a leading SQLite
    # line comment. Strip only those leading comments so CREATE detection and
    # type conversion still run; comments inside the statement are preserved.
    translated = re.sub(
        r"^(?:\s*--[^\r\n]*(?:\r?\n|$))+",
        "",
        translated,
    ).lstrip()
    translated = re.sub(r"^BEGIN\s+IMMEDIATE$", "START TRANSACTION", translated, flags=re.I)
    translated = re.sub(r"^BEGIN$", "START TRANSACTION", translated, flags=re.I)
    translated = re.sub(r"\bINSERT\s+OR\s+IGNORE\b", "INSERT IGNORE", translated, flags=re.I)
    translated = re.sub(r"\bINSERT\s+OR\s+REPLACE\b", "REPLACE", translated, flags=re.I)
    translated = re.sub(
        r"CAST\s*\(\s*strftime\s*\(\s*'%s'\s*,\s*([^)]+)\)\s+AS\s+(?:BIGINT|INTEGER)\s*\)",
        r"UNIX_TIMESTAMP(\1)",
        translated,
        flags=re.I,
    )
    conflict_update = re.search(
        r"\s+ON\s+CONFLICT\s*\([^)]+\)\s+DO\s+UPDATE\s+SET\s+(.+)$",
        translated,
        flags=re.I | re.S,
    )
    if conflict_update:
        assignments = re.sub(
            r"\bexcluded\.([A-Za-z_][A-Za-z0-9_]*)",
            r"VALUES(\1)",
            conflict_update.group(1).strip(),
            flags=re.I,
        )
        translated = translated[: conflict_update.start()] + " ON DUPLICATE KEY UPDATE " + assignments
    else:
        do_nothing = re.search(
            r"\s+ON\s+CONFLICT\s*\([^)]+\)\s+DO\s+NOTHING\s*$",
            translated,
            flags=re.I | re.S,
        )
        if do_nothing:
            translated = re.sub(r"^INSERT\b", "INSERT IGNORE", translated, count=1, flags=re.I)
            translated = translated[: do_nothing.start()]
    translated = re.sub(
        r"^CREATE\s+(UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+",
        lambda match: "CREATE " + (match.group(1) or "") + "INDEX ",
        translated,
        flags=re.I,
    )
    if re.match(r"^CREATE\s+TABLE\b", translated, flags=re.I):
        translated = _translate_create_table(translated)
    else:
        alter_text = re.match(
            r"^(ALTER\s+TABLE\s+[^\s]+\s+ADD\s+COLUMN\s+)([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\b(.*)$",
            translated,
            flags=re.I | re.S,
        )
        if alter_text:
            column_type = "VARCHAR(128)" if _is_short_text_column(alter_text.group(2)) else "LONGTEXT"
            translated = (
                f"{alter_text.group(1)}{alter_text.group(2)} {column_type}{alter_text.group(3)}"
            )
            translated = re.sub(
                r"(LONGTEXT\b[^,\n]*\bDEFAULT\s+)(['\"])(.*?)\2",
                lambda match: f"{match.group(1)}({match.group(2)}{match.group(3)}{match.group(2)})",
                translated,
                flags=re.IGNORECASE,
            )
    return _replace_qmark(translated)


def _split_script(script: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    quote = ""
    index = 0
    while index < len(script):
        char = script[index]
        if quote:
            current.append(char)
            if char == quote:
                if index + 1 < len(script) and script[index + 1] == quote:
                    current.append(script[index + 1])
                    index += 1
                else:
                    quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
            current.append(char)
        elif char == ";":
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
        else:
            current.append(char)
        index += 1
    statement = "".join(current).strip()
    if statement:
        statements.append(statement)
    return statements


class CompatRow(Mapping[str, Any]):
    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        self._columns = tuple(columns)
        self._values = tuple(values)
        self._mapping = dict(zip(self._columns, self._values))

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._columns)

    def __len__(self) -> int:
        return len(self._columns)

    def keys(self):
        return self._mapping.keys()


class _EmptyCursor:
    rowcount = 0
    lastrowid = None

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __iter__(self):
        return iter(())


class MySQLCompatCursor:
    def __init__(self, cursor: Any, *, pragma_table_info: bool = False) -> None:
        self._cursor = cursor
        self._pragma_table_info = pragma_table_info

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    @property
    def lastrowid(self) -> Any:
        return self._cursor.lastrowid

    def _row(self, raw: Sequence[Any] | None) -> CompatRow | None:
        if raw is None:
            return None
        columns = [item[0] for item in (self._cursor.description or [])]
        if self._pragma_table_info:
            mapping = dict(zip(columns, raw))
            values = (
                0,
                mapping.get("Field"),
                mapping.get("Type"),
                0 if mapping.get("Null") == "YES" else 1,
                mapping.get("Default"),
                1 if mapping.get("Key") == "PRI" else 0,
            )
            return CompatRow(("cid", "name", "type", "notnull", "dflt_value", "pk"), values)
        return CompatRow(columns, raw)

    def fetchone(self) -> CompatRow | None:
        return self._row(self._cursor.fetchone())

    def fetchall(self) -> list[CompatRow]:
        return [row for raw in self._cursor.fetchall() if (row := self._row(raw)) is not None]

    def __iter__(self):
        return iter(self.fetchall())


class MySQLCompatConnection:
    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.row_factory: Any = None

    def execute(self, sql: str, parameters: Sequence[Any] | Mapping[str, Any] = ()) -> Any:
        clean = str(sql).strip()
        pragma = re.match(r"^PRAGMA\s+table_info\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", clean, re.I)
        if pragma:
            cursor = self._raw.cursor()
            cursor.execute(f"SHOW COLUMNS FROM `{pragma.group(1)}`")
            return MySQLCompatCursor(cursor, pragma_table_info=True)
        if re.match(r"^PRAGMA\b", clean, re.I):
            return _EmptyCursor()
        cursor = self._raw.cursor()
        translated = translate_sql(clean)
        try:
            cursor.execute(translated, parameters)
        except Exception as exc:
            code = getattr(exc, "args", [None])[0]
            if code == 1061 and re.match(r"^CREATE\s+(UNIQUE\s+)?INDEX\b", translated, re.I):
                return _EmptyCursor()
            raise
        return MySQLCompatCursor(cursor)

    def executemany(self, sql: str, parameters: Iterable[Sequence[Any]]) -> MySQLCompatCursor:
        cursor = self._raw.cursor()
        cursor.executemany(translate_sql(sql), list(parameters))
        return MySQLCompatCursor(cursor)

    def executescript(self, script: str) -> None:
        for statement in _split_script(script):
            self.execute(statement)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> "MySQLCompatConnection":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        # Match sqlite3.Connection: the context manager owns the transaction,
        # not the connection lifetime. Callers using closing() will close it;
        # store-level context managers close explicitly in their finally block.
        return False


def integrity_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [sqlite3.IntegrityError]
    try:
        import pymysql

        errors.append(pymysql.err.IntegrityError)
    except ImportError:
        pass
    return tuple(errors)


def operational_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [sqlite3.OperationalError]
    try:
        import pymysql

        errors.append(pymysql.err.OperationalError)
    except ImportError:
        pass
    return tuple(errors)
