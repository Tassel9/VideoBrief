"""Encrypted, tenant-bound durable artifacts referenced by opaque IDs."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agents.hitl.checkpoint_codec import CheckpointCodec, CheckpointIntegrityError
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import new_id


class HITLArtifactStore:
    def __init__(self, store: HITLStore, root: str | None = None):
        self.store = store
        self.root = Path(root or os.getenv("HITL_ARTIFACT_DIR", "./data/hitl_artifacts")).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.codec = CheckpointCodec(
            max_bytes=int(os.getenv("HITL_ARTIFACT_MAX_BYTES", "10485760")),
            require_encryption=True,
        )

    def put_json(
        self,
        value: Any,
        *,
        tenant_id: str,
        user_id: str,
        run_id: str,
        artifact_type: str,
        ttl_days: int | None = None,
    ) -> str:
        artifact_id = new_id("artifact")
        envelope, digest, key_id, size = self.codec.encode(
            value,
            tenant_id=tenant_id,
            run_id=run_id,
            object_type="run_artifact",
            object_id=artifact_id,
            version=1,
            sensitive=True,
        )
        storage_key = f"{artifact_id}.json.enc"
        target = (self.root / storage_key).resolve()
        target.relative_to(self.root)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(envelope, encoding="utf-8")
        temporary.replace(target)
        days = ttl_days if ttl_days is not None else int(os.getenv("HITL_EVENT_RETENTION_DAYS", "30"))
        expires = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
        try:
            self.store.create_artifact(
                artifact_id=artifact_id,
                tenant_id=tenant_id,
                user_id=user_id,
                run_id=run_id,
                artifact_type=artifact_type,
                storage_key=storage_key,
                content_hash=digest,
                size_bytes=size,
                encryption_key_id=key_id,
                expires_at=expires,
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return f"artifact:{artifact_id}"

    def get_json(self, reference: str, *, tenant_id: str, user_id: str, is_admin: bool = False) -> Any:
        artifact_id = reference.removeprefix("artifact:")
        artifact = self.store.get_artifact(artifact_id, tenant_id=tenant_id)
        if artifact["user_id"] != user_id and not is_admin:
            from agents.hitl.types import AuthorizationError

            raise AuthorizationError("artifact is not visible to this principal")
        if artifact["status"] != "active":
            raise CheckpointIntegrityError("artifact is not active")
        if artifact.get("expires_at") and artifact["expires_at"] <= datetime.now(timezone.utc).isoformat():
            raise CheckpointIntegrityError("artifact has expired")
        target = (self.root / artifact["storage_key"]).resolve()
        target.relative_to(self.root)
        envelope = target.read_text(encoding="utf-8")
        value = self.codec.decode(
            envelope,
            expected_hash=artifact["content_hash"],
            tenant_id=tenant_id,
            run_id=artifact["run_id"],
            object_type="run_artifact",
            object_id=artifact_id,
            version=1,
        )
        return value
