"""SQL safety guard — keyword and injection pattern validation.

Phase 2 security layer for database_query tool.
"""

from __future__ import annotations

import re
from typing import Tuple

# 危险 SQL 关键字（必须完全匹配单词，不能误杀合法列名/值）
_DANGEROUS_SQL_KEYWORDS = [
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "EXEC", "EXECUTE", "GRANT", "REVOKE", "MERGE",
]

# 注入模式检测（正则）
_INJECTION_PATTERNS = [
    re.compile(r"'\s*;\s*(DROP|DELETE|INSERT|UPDATE|ALTER)", re.IGNORECASE),
    re.compile(r"UNION\s+SELECT", re.IGNORECASE),
    re.compile(r"--.*$", re.MULTILINE),       # SQL 行注释（含注入载荷如 -- DROP）
    re.compile(r"/\*.*\*/", re.DOTALL),        # 块注释隐藏
    re.compile(r";\s*SELECT", re.IGNORECASE),  # 多语句
]


def validate_sql_safety(sql: str) -> Tuple[bool, str]:
    """校验 SQL 安全性。返回 (is_safe, reason)。

    规则：
    1. 必须是 SELECT 开头（只允许 SELECT/WITH/EXPLAIN）
    2. 不包含危险关键字
    3. 不匹配注入模式
    4. 长度不超过 4000 字符
    """
    clean = sql.strip()

    if len(clean) > 4000:
        return False, "SQL 语句超过 4000 字符限制"

    upper = clean.upper()

    allowed_prefixes = ("SELECT", "WITH", "EXPLAIN")
    if not any(upper.startswith(prefix) for prefix in allowed_prefixes):
        return False, f"只允许 {'/'.join(allowed_prefixes)} 开头的只读查询"

    for keyword in _DANGEROUS_SQL_KEYWORDS:
        if re.search(rf'\b{keyword}\b', upper):
            return False, f"SQL 包含禁止的关键字: {keyword}"

    for pattern in _INJECTION_PATTERNS:
        if pattern.search(clean):
            return False, f"SQL 匹配注入模式: {pattern.pattern}"

    return True, ""
