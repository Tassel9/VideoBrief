"""Schema-aware, tenant-bound checkpoint and Gate payload codec."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Mapping

from Crypto.Cipher import AES

from agents.hitl.types import canonical_hash, canonical_json

logger = logging.getLogger(__name__)


class CheckpointCodecError(RuntimeError):
    code = "CHECKPOINT_CODEC_ERROR"


class CheckpointTooLargeError(CheckpointCodecError):
    code = "CHECKPOINT_TOO_LARGE"


class CheckpointIntegrityError(CheckpointCodecError):
    code = "CHECKPOINT_INTEGRITY_ERROR"


class CheckpointVersionUnsupportedError(CheckpointCodecError):
    code = "CHECKPOINT_VERSION_UNSUPPORTED"


class CheckpointDefinitionIncompatibleError(CheckpointCodecError):
    code = "CHECKPOINT_DEFINITION_INCOMPATIBLE"


_SECRET_KEY = re.compile(
    r"(^|_)(authorization|cookie|api_?key|access_?token|refresh_?token|password|secret|credential|private_?key)($|_)",
    re.IGNORECASE,
)
_AUTH_VALUE = re.compile(r"^(bearer|basic)\s+\S+", re.IGNORECASE)
_UNSERIALIZABLE_TYPES = (bytes, bytearray, memoryview)


def _key_bytes(raw: str, *, strict_base64: bool) -> bytes:
    try:
        decoded = base64.b64decode(raw, validate=True)
        if len(decoded) == 32:
            return decoded
    except ValueError:
        pass
    if strict_base64:
        raise CheckpointCodecError("keyring values must be base64-encoded 32-byte keys")
    encoded = raw.encode("utf-8")
    if len(encoded) == 32:
        return encoded
    logger.warning("using legacy derived data-encryption key; migrate to a base64 keyring")
    return hashlib.sha256(encoded).digest()


def load_keyring() -> tuple[str, dict[str, bytes]]:
    active = os.getenv("DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID", "hitl-v1").strip()
    path = os.getenv("DOCFLOW_DATA_ENCRYPTION_KEYS_PATH", "").strip()
    data: Mapping[str, str]
    if path:
        loaded = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            raise CheckpointCodecError("encryption keyring must be a JSON object")
        data = loaded
        strict_base64 = True
    else:
        legacy = os.getenv("DOCFLOW_DATA_ENCRYPTION_KEY", "").strip()
        if not legacy:
            raise CheckpointCodecError("no data encryption key/keyring configured")
        data = {active: legacy}
        strict_base64 = False
    keys = {
        str(key_id): _key_bytes(str(value), strict_base64=strict_base64)
        for key_id, value in data.items()
        if value
    }
    if active not in keys:
        raise CheckpointCodecError("active encryption key id is absent from keyring")
    return active, keys


def scrub_secrets(value: Any, *, _path: str = "root") -> Any:
    """Return JSON-safe state while removing credentials and runtime handles."""
    if is_dataclass(value):
        value = asdict(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if _AUTH_VALUE.match(value.strip()):
            return "[REDACTED]"
        return value
    if isinstance(value, _UNSERIALIZABLE_TYPES):
        raise CheckpointCodecError(f"binary/runtime value is not checkpointable at {_path}")
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if _SECRET_KEY.search(key):
                clean[key] = "[REDACTED]"
                continue
            lowered = key.lower()
            if lowered in {"client", "callback", "open_file", "async_task", "reasoning_content", "chain_of_thought"}:
                continue
            clean[key] = scrub_secrets(item, _path=f"{_path}.{key}")
        return clean
    if isinstance(value, (list, tuple, set, frozenset)):
        return [scrub_secrets(item, _path=f"{_path}[]") for item in value]
    raise CheckpointCodecError(f"unsupported checkpoint value {type(value).__name__} at {_path}")


class CheckpointCodec:
    schema_version = 1

    def __init__(self, *, max_bytes: int | None = None, require_encryption: bool | None = None):
        self.max_bytes = max_bytes or int(os.getenv("HITL_CHECKPOINT_MAX_BYTES", "1048576"))
        self.require_encryption = (
            os.getenv("DOCFLOW_ENCRYPTION_ENABLED", "0").lower() in {"1", "true", "yes"}
            if require_encryption is None
            else require_encryption
        )

    @staticmethod
    def aad(
        *, tenant_id: str, run_id: str, object_type: str, object_id: str, schema_version: int, version: int
    ) -> bytes:
        return canonical_json(
            {
                "tenant_id": tenant_id,
                "run_id": run_id,
                "object_type": object_type,
                "object_id": object_id,
                "schema_version": schema_version,
                "version": version,
            }
        ).encode("utf-8")

    def encode(
        self,
        state: Any,
        *,
        tenant_id: str,
        run_id: str,
        object_type: str,
        object_id: str,
        version: int,
        sensitive: bool = False,
    ) -> tuple[str, str, str | None, int]:
        clean = scrub_secrets(state)
        payload = canonical_json({"schema_version": self.schema_version, "state": clean})
        raw = payload.encode("utf-8")
        if len(raw) > self.max_bytes:
            raise CheckpointTooLargeError(f"checkpoint is {len(raw)} bytes; limit is {self.max_bytes}")
        state_hash = hashlib.sha256(raw).hexdigest()
        should_encrypt = sensitive or self.require_encryption
        if should_encrypt:
            key_id, keys = load_keyring()
            nonce = os.urandom(12)
            aad = self.aad(
                tenant_id=tenant_id,
                run_id=run_id,
                object_type=object_type,
                object_id=object_id,
                schema_version=self.schema_version,
                version=version,
            )
            cipher = AES.new(keys[key_id], AES.MODE_GCM, nonce=nonce, mac_len=16)
            cipher.update(aad)
            ciphertext, tag = cipher.encrypt_and_digest(raw)
            envelope = canonical_json(
                {
                    "alg": "A256GCM",
                    "key_id": key_id,
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
                    "tag": base64.b64encode(tag).decode("ascii"),
                    "schema_version": self.schema_version,
                }
            )
            return envelope, state_hash, key_id, len(raw)
        envelope = canonical_json(
            {"alg": "none", "payload": json.loads(payload), "schema_version": self.schema_version}
        )
        return envelope, state_hash, None, len(raw)

    def decode(
        self,
        envelope_json: str,
        *,
        expected_hash: str,
        tenant_id: str,
        run_id: str,
        object_type: str,
        object_id: str,
        version: int,
        expected_definitions: Mapping[str, str] | None = None,
    ) -> Any:
        envelope = json.loads(envelope_json)
        schema_version = int(envelope.get("schema_version", 0))
        if schema_version != self.schema_version:
            raise CheckpointVersionUnsupportedError(f"unsupported schema version {schema_version}")
        if envelope.get("alg") == "A256GCM":
            _, keys = load_keyring()
            key_id = str(envelope.get("key_id", ""))
            if key_id not in keys:
                raise CheckpointCodecError(f"encryption key {key_id!r} is unavailable")
            aad = self.aad(
                tenant_id=tenant_id,
                run_id=run_id,
                object_type=object_type,
                object_id=object_id,
                schema_version=schema_version,
                version=version,
            )
            try:
                cipher = AES.new(
                    keys[key_id],
                    AES.MODE_GCM,
                    nonce=base64.b64decode(envelope["nonce"]),
                    mac_len=16,
                )
                cipher.update(aad)
                raw = cipher.decrypt_and_verify(
                    base64.b64decode(envelope["ciphertext"]),
                    base64.b64decode(envelope["tag"]),
                )
            except Exception as exc:
                raise CheckpointIntegrityError("checkpoint authentication failed") from exc
        elif envelope.get("alg") == "none":
            raw = canonical_json(envelope["payload"]).encode("utf-8")
        else:
            raise CheckpointCodecError("unsupported checkpoint encryption algorithm")
        if len(raw) > self.max_bytes:
            raise CheckpointTooLargeError("decoded checkpoint exceeds configured limit")
        if expected_hash and hashlib.sha256(raw).hexdigest() != expected_hash:
            raise CheckpointIntegrityError("checkpoint hash mismatch")
        decoded = json.loads(raw)
        state = decoded["state"]
        if expected_definitions:
            actual = state.get("definitions", {}) if isinstance(state, dict) else {}
            mismatches = {
                key: (expected, actual.get(key))
                for key, expected in expected_definitions.items()
                if actual.get(key) not in {None, expected}
            }
            if mismatches:
                raise CheckpointDefinitionIncompatibleError(str(mismatches))
        return state


def public_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Small allowlisted view safe for API/event consumers."""
    allowed = {
        "tool_name",
        "tool_call_id",
        "risk_level",
        "risk_reason",
        "resource_type",
        "resource_count",
        "target_environment",
        "summary",
        "resolution_codes",
    }
    clean = scrub_secrets(payload)
    return {key: clean[key] for key in allowed if key in clean}
