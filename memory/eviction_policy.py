"""Policy-owned soft eviction and delayed hard deletion."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Tuple

from memory.config import MemoryConfig
from memory.lifecycle import (
    is_active,
    is_protected,
    should_evict,
    soft_evict_metadata,
)

logger = logging.getLogger(__name__)


@dataclass
class EvictionConfig:
    ttl_hours: int = 72
    episodic_max_per_user: int = 100
    profile_max_per_user: int = 50
    importance_threshold: float = 0.8
    evicted_retention_days: int = 30

    @classmethod
    def from_memory_config(cls, config: MemoryConfig) -> "EvictionConfig":
        return cls(
            ttl_hours=config.agent_memory_ttl_hours,
            episodic_max_per_user=config.episodic_max_per_user,
            profile_max_per_user=config.profile_max_per_user,
            importance_threshold=config.importance_threshold,
            evicted_retention_days=config.evicted_retention_days,
        )


class EvictionPolicy:
    """The only component allowed to select long-term memories for deletion.

    TTL and LRU operations are soft transitions. Physical deletion is delayed
    until ``evicted_retention_days`` has elapsed and protection is rechecked.
    """

    def __init__(
        self,
        config: EvictionConfig,
        episodic_collection: Any,
        profile_collection: Any,
        agent_memory_store: Any = None,
    ):
        self._config = config
        self._episodic = episodic_collection
        self._profile = profile_collection
        self._agent_memory_store = agent_memory_store

    def is_protected(self, metadata: Mapping[str, Any]) -> bool:
        return is_protected(
            metadata,
            importance_threshold=self._config.importance_threshold,
        )

    def should_evict(self, metadata: Mapping[str, Any], *, now: Optional[str] = None) -> bool:
        return should_evict(
            metadata,
            now=now,
            importance_threshold=self._config.importance_threshold,
        )

    async def soft_evict(
        self,
        collection: Any,
        ids: List[str],
        *,
        reason: str,
        now: Optional[str] = None,
    ) -> int:
        if not ids:
            return 0
        metadata = soft_evict_metadata(reason=reason, now=now)
        collection.update(ids=ids, metadatas=[dict(metadata) for _ in ids])
        return len(ids)

    async def evict_by_ttl(self) -> Dict[str, int]:
        result: Dict[str, int] = {"agent_memory": 0, "episodic": 0, "profile": 0}
        now = datetime.now().isoformat()
        collections = self._collections()
        for name, collection in collections:
            try:
                ids = [
                    storage_id
                    for storage_id, metadata in self._rows(collection)
                    if self.should_evict(metadata, now=now)
                ]
                result[name] = await self.soft_evict(
                    collection, ids, reason="ttl_expired", now=now
                )
            except Exception as ex:
                logger.warning("%s TTL eviction failed: %s", name, ex)
        if sum(result.values()):
            logger.info(
                "eviction.ttl agent_memory=%d episodic=%d profile=%d",
                result["agent_memory"], result["episodic"], result["profile"],
            )
        return result

    async def evict_by_lru(
        self,
        user_id: str,
        *,
        tenant_id: str = "default",
    ) -> Dict[str, int]:
        result: Dict[str, int] = {"episodic": 0}
        try:
            now = datetime.now().isoformat()
            scoped: List[Tuple[str, Mapping[str, Any]]] = []
            for storage_id, metadata in self._rows(
                self._episodic, where={"user_id": str(user_id)}
            ):
                if str(metadata.get("user_id") or "") != str(user_id):
                    continue
                if str(metadata.get("tenant_id") or "default") != str(tenant_id or "default"):
                    continue
                if not is_active(
                    metadata,
                    now=now,
                    importance_threshold=self._config.importance_threshold,
                ):
                    continue
                scoped.append((storage_id, metadata))

            scoped.sort(key=lambda row: str(row[1].get("last_retrieved_at") or ""))
            excess = max(0, len(scoped) - self._config.episodic_max_per_user)
            to_evict: List[str] = []
            for storage_id, metadata in scoped:
                if len(to_evict) >= excess:
                    break
                if self.is_protected(metadata):
                    continue
                to_evict.append(storage_id)
            result["episodic"] = await self.soft_evict(
                self._episodic, to_evict, reason="lru", now=now
            )
            if to_evict:
                logger.info(
                    "eviction.lru tenant=%s user=%s episodic=%d kept=%d",
                    tenant_id, user_id, len(to_evict), len(scoped) - len(to_evict),
                )
        except Exception as ex:
            logger.warning(
                "episodic LRU eviction failed for tenant=%s user=%s: %s",
                tenant_id, user_id, ex,
            )
        return result

    async def cleanup_expired(self) -> int:
        """Physically delete policy-selected rows after their retention window."""
        cutoff = (
            datetime.now() - timedelta(days=self._config.evicted_retention_days)
        ).isoformat()
        total = 0
        for name, collection in self._collections():
            try:
                delete_ids: List[str] = []
                for storage_id, metadata in self._rows(collection):
                    evicted_at = str(metadata.get("evicted_at") or "")
                    if not evicted_at or evicted_at >= cutoff:
                        continue
                    if self.is_protected(metadata):
                        continue
                    delete_ids.append(storage_id)
                if delete_ids:
                    collection.delete(ids=delete_ids)
                    total += len(delete_ids)
                    logger.info("eviction.cleanup %s deleted=%d", name, len(delete_ids))
            except Exception as ex:
                logger.warning("%s cleanup failed: %s", name, ex)
        return total

    def _collections(self) -> List[Tuple[str, Any]]:
        collections: List[Tuple[str, Any]] = [
            ("episodic", self._episodic),
            ("profile", self._profile),
        ]
        if self._agent_memory_store is not None:
            collections.insert(0, ("agent_memory", self._agent_memory_store._collection))
        return collections

    @staticmethod
    def _rows(collection: Any, *, where: Optional[Dict[str, Any]] = None) -> List[Tuple[str, Dict[str, Any]]]:
        try:
            data = collection.get(where=where) if where else collection.get()
        except TypeError:
            data = collection.get()
        ids = list((data or {}).get("ids") or [])
        metadatas = list((data or {}).get("metadatas") or [])
        return [
            (
                str(storage_id),
                metadatas[index]
                if index < len(metadatas) and isinstance(metadatas[index], dict)
                else {},
            )
            for index, storage_id in enumerate(ids)
        ]
