"""Finalization strategies that consume only accepted immutable revisions."""

from __future__ import annotations

from typing import Any, Protocol

from agents.coordination.artifacts import ArtifactPublisher
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import ArtifactInput, PrincipalScope


class FinalizationStrategy(Protocol):
    async def build(self, artifacts: list[tuple[dict[str, Any], Any]]) -> Any: ...


class DeterministicFinalizer:
    async def build(self, artifacts: list[tuple[dict[str, Any], Any]]) -> dict[str, Any]:
        ordered = sorted(artifacts, key=lambda value: (value[0]["artifact_type"], value[0]["artifact_id"]))
        contents = [content for _, content in ordered]
        text = "\n\n---\n\n".join(
            value if isinstance(value, str) else str(value) for value in contents
        )
        return {
            "content": text,
            "artifacts": [
                {
                    "artifact_id": row["artifact_id"],
                    "artifact_version": row["artifact_version"],
                    "content_hash": row["content_hash"],
                    "evidence_refs": row.get("evidence_refs", []),
                }
                for row, _ in ordered
            ],
            "finalizer": "deterministic-v1",
        }


class CoordinationFinalizer:
    def __init__(
        self,
        store: CoordinationStore,
        artifacts: ArtifactPublisher,
        strategy: FinalizationStrategy | None = None,
    ):
        self.store = store
        self.artifacts = artifacts
        self.strategy = strategy or DeterministicFinalizer()

    async def finalize(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        expected_run_version: int,
        lease_epoch: int,
        coordinator_id: str,
        selected: tuple[ArtifactInput, ...],
    ) -> dict[str, Any]:
        loaded: list[tuple[dict[str, Any], Any]] = []
        for item in selected:
            row = self.store.get_artifact_revision(item.artifact_id, scope=scope)
            if int(row["artifact_version"]) != item.artifact_version:
                raise ValueError("final artifact version binding changed")
            if row["review_state"] != "accepted":
                raise ValueError("finalizer may only read accepted artifacts")
            loaded.append((row, self.artifacts.read(row["content_ref"], scope=scope)))
        result = await self.strategy.build(loaded)
        return self.store.finalize_run(
            run_id,
            scope=scope,
            expected_run_version=expected_run_version,
            lease_epoch=lease_epoch,
            coordinator_id=coordinator_id,
            final_artifact_ids=[value.artifact_id for value in selected],
            result=result,
        )
