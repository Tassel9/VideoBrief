"""
用户确认机制（R-DRS07）
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.relational_db import connect as relational_connect
from core.domain_risk_classifier import DomainRiskResult, domain_cn, risk_level_cn

logger = logging.getLogger(__name__)


@dataclass
class ConfirmationRecord:
    confirmation_id: str
    user_id: str
    tenant_id: str = "default"
    conv_id: str = ""
    domain: str = ""
    risk_level: str = ""
    confirmation_message: str = ""
    user_decision: str = "pending"
    created_at: str = ""
    decided_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "confirmation_id": self.confirmation_id,
            "user_id": self.user_id,
            "conv_id": self.conv_id,
            "domain": self.domain,
            "risk_level": self.risk_level,
            "confirmation_message": self.confirmation_message,
            "user_decision": self.user_decision,
            "created_at": self.created_at,
            "decided_at": self.decided_at,
        }


@dataclass
class ConfirmationResult:
    """确认检查结果。"""
    needs_confirmation: bool
    confirmation_id: str = ""
    confirmation_message: str = ""

    def to_response(self) -> Dict[str, Any]:
        return {
            "needs_confirmation": self.needs_confirmation,
            "confirmation_id": self.confirmation_id,
            "confirmation_message": self.confirmation_message,
        }


class UserConfirmationManager:
    """用户确认管理器。"""

    def __init__(self, db_path: str):
        self._db_path = db_path
        self._timeout_s = int(os.getenv("USER_CONFIRMATION_TIMEOUT_S", "120"))
        self._dedup_minutes = int(os.getenv("USER_CONFIRMATION_DEDUP_MINUTES", "30"))
        self._ensure_table()

    async def should_confirm(self, user_id: str, conv_id: str,
                             domain: str, risk_level: str) -> bool:
        """判断是否需要确认（去重）。"""
        cutoff = datetime.now(timezone.utc).timestamp() - self._dedup_minutes * 60
        try:
            conn = relational_connect(self._db_path)
            row = conn.execute(
                """SELECT 1 FROM user_confirmations
                   WHERE user_id=? AND conv_id=? AND domain=? AND risk_level=?
                   AND user_decision='confirmed'
                   AND CAST(strftime('%s', created_at) AS INTEGER) > ?
                   LIMIT 1""",
                (user_id, conv_id, domain, risk_level, int(cutoff)),
            ).fetchone()
            conn.close()
            return row is None
        except Exception as ex:
            logger.warning("确认去重查询失败: %s", ex)
            return True

    async def check_or_create(self, user_id: str, conv_id: str,
                               domain_risk: DomainRiskResult,
                               tenant_id: str = "default",
                               ) -> ConfirmationResult:
        """检查或创建确认。"""
        domain_val = domain_risk.domain.value
        risk_val = domain_risk.risk_level.value

        if not await self.should_confirm(user_id, conv_id, domain_val, risk_val):
            return ConfirmationResult(needs_confirmation=False)

        domain_name = domain_cn(domain_risk.domain)
        confirmation_message = (
            f"我可以提供关于【{domain_name}】的通用信息，"
            f"但这不构成专业建议。\n"
            f"这些信息未考虑您的个人情况，不能替代专业人士的判断。\n"
            f"您是否希望继续了解通用信息？"
        )

        confirmation_id = str(uuid.uuid4())[:12]
        now_iso = datetime.now(timezone.utc).isoformat()

        try:
            conn = relational_connect(self._db_path)
            conn.execute(
                """INSERT INTO user_confirmations
                   (confirmation_id, user_id, tenant_id, conv_id, domain,
                    risk_level, confirmation_message, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (confirmation_id, user_id, tenant_id, conv_id,
                 domain_val, risk_val, confirmation_message, now_iso),
            )
            conn.commit()
            conn.close()
        except Exception as ex:
            logger.warning("创建确认记录失败: %s", ex)

        return ConfirmationResult(
            needs_confirmation=True,
            confirmation_id=confirmation_id,
            confirmation_message=confirmation_message,
        )

    async def record_decision(self, confirmation_id: str,
                               decision: str) -> Optional[ConfirmationRecord]:
        """记录用户决定。"""
        if decision not in ("confirmed", "declined"):
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            conn = relational_connect(self._db_path)
            conn.execute(
                """UPDATE user_confirmations
                   SET user_decision=?, decided_at=?
                   WHERE confirmation_id=? AND user_decision='pending'""",
                (decision, now_iso, confirmation_id),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM user_confirmations WHERE confirmation_id=?",
                (confirmation_id,),
            ).fetchone()
            conn.close()
            if row:
                return ConfirmationRecord(*row)
        except Exception as ex:
            logger.warning("记录确认决定失败: %s", ex)
        return None

    def _ensure_table(self) -> None:
        try:
            conn = relational_connect(self._db_path)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_confirmations (
                    confirmation_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    conv_id TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    confirmation_message TEXT NOT NULL,
                    user_decision TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_conv "
                "ON user_confirmations(user_id, conv_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_created "
                "ON user_confirmations(created_at)"
            )
            conn.commit()
            conn.close()
        except Exception as ex:
            logger.warning("创建 user_confirmations 表失败: %s", ex)
