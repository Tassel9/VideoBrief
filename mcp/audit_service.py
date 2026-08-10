"""AuditService — 统一审计服务（R-AUD01 + R-AUD05）

负责 DecisionRecord 的最终化（哈希链 + 持久化）。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Any

from agents.decision_record import DecisionRecord

logger = logging.getLogger(__name__)


class AuditService:
    """统一审计服务：DecisionRecord 持久化 + 哈希链管理。"""

    def __init__(self, document_store: Any):
        self._store = document_store
        self._hmac_secret = os.getenv("AUDIT_HMAC_SECRET", "").encode("utf-8")

    def finalize_record(self, record: DecisionRecord) -> None:
        """最终化一条决策记录：计算哈希、设置链式引用、持久化。

        不阻塞调用方 —— 异常被捕获并记录告警，不影响 Agent 正常响应。
        """
        try:
            # 1. 获取上一条记录的哈希
            prev_hash = ""
            if hasattr(self._store, "get_prev_record_hash"):
                prev_hash = self._store.get_prev_record_hash(record.trace_id)
            record.prev_record_hash = prev_hash

            # 2. 计算本记录哈希
            record.content_hash = record.compute_hash()

            # 3. 可选 HMAC 签名
            if self._hmac_secret:
                record.signature = hmac.new(
                    self._hmac_secret,
                    record.content_hash.encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()

            # 4. 持久化
            if hasattr(self._store, "insert_decision_record"):
                self._store.insert_decision_record(record)
        except Exception:
            logger.warning("DecisionRecord 持久化失败（非致命）", exc_info=True)
