from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Optional, Protocol


class ObjectStoreError(RuntimeError):
    pass


class ObjectStore(Protocol):
    async def health_check(self) -> dict:
        ...

    async def put_bytes(self, key: str, content: bytes, *, content_type: str = "") -> str:
        ...

    async def put_file(self, key: str, path: Path, *, content_type: str = "") -> str:
        ...

    async def delete(self, uri: str) -> None:
        ...

    async def get_bytes(self, uri: str) -> bytes:
        ...

    async def presigned_get(self, uri: str, *, expires_seconds: int = 3600) -> str:
        ...


def _safe_key(value: str) -> str:
    raw = str(value or "").replace("\\", "/").strip("/")
    parts = []
    for part in PurePosixPath(raw).parts:
        clean = re.sub(r"[^A-Za-z0-9._-]", "_", part).strip(".")
        if not clean or clean in {".", ".."}:
            raise ValueError("object key contains an unsafe path segment")
        parts.append(clean[:180])
    if not parts:
        raise ValueError("object key is required")
    return "/".join(parts)


@dataclass
class LocalObjectStore:
    root: Path

    def __post_init__(self) -> None:
        self.root = self.root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    async def put_bytes(self, key: str, content: bytes, *, content_type: str = "") -> str:
        target = self._target(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, content)
        return f"local://{_safe_key(key)}"

    async def health_check(self) -> dict:
        return {
            "available": self.root.is_dir() and os.access(self.root, os.R_OK | os.W_OK),
            "backend": "local",
            "root": str(self.root),
        }

    async def put_file(self, key: str, path: Path, *, content_type: str = "") -> str:
        target = self._target(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.copyfile, path, target)
        return f"local://{_safe_key(key)}"

    async def delete(self, uri: str) -> None:
        target = self._target(self._key_from_uri(uri))
        await asyncio.to_thread(target.unlink, missing_ok=True)
        parent = target.parent
        while parent != self.root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    async def get_bytes(self, uri: str) -> bytes:
        target = self._target(self._key_from_uri(uri))
        if not target.is_file():
            raise ObjectStoreError("local object does not exist")
        return await asyncio.to_thread(target.read_bytes)

    async def presigned_get(self, uri: str, *, expires_seconds: int = 3600) -> str:
        return str(self._target(self._key_from_uri(uri)))

    async def publish_frame(self, media_id: str, path: Path, timestamp_ms: int) -> str:
        suffix = path.suffix.lower() if re.fullmatch(r"\.[a-z0-9]{1,8}", path.suffix.lower()) else ".jpg"
        key = f"media/{media_id}/frames/{max(int(timestamp_ms), 0):012d}{suffix}"
        return await self.put_file(key, path, content_type=mimetypes.guess_type(path.name)[0] or "image/jpeg")

    def _target(self, key: str) -> Path:
        target = (self.root / Path(*_safe_key(key).split("/"))).resolve()
        if target == self.root or self.root not in target.parents:
            raise ValueError("object key escapes local object root")
        return target

    @staticmethod
    def _key_from_uri(uri: str) -> str:
        if not str(uri).startswith("local://"):
            raise ValueError("unsupported local object URI")
        return str(uri)[len("local://") :]


class MinioObjectStore:
    def __init__(
        self,
        *,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        secure: bool = False,
        region: Optional[str] = None,
        client: Optional[object] = None,
    ) -> None:
        if client is None:
            try:
                from minio import Minio
            except ImportError as ex:  # pragma: no cover - optional runtime dependency.
                raise ObjectStoreError("minio package is not installed") from ex
            client = Minio(
                endpoint.replace("http://", "").replace("https://", "").rstrip("/"),
                access_key=access_key,
                secret_key=secret_key,
                secure=secure,
                region=region,
            )
        self.client = client
        self.bucket = _safe_key(bucket)

    async def ensure_bucket(self) -> None:
        exists = await asyncio.to_thread(self.client.bucket_exists, self.bucket)
        if not exists:
            await asyncio.to_thread(self.client.make_bucket, self.bucket)

    async def health_check(self) -> dict:
        available = await asyncio.to_thread(self.client.bucket_exists, self.bucket)
        return {"available": bool(available), "backend": "minio", "bucket": self.bucket}

    async def put_bytes(self, key: str, content: bytes, *, content_type: str = "") -> str:
        import io

        clean_key = _safe_key(key)
        await self.ensure_bucket()
        stream = io.BytesIO(content)
        await asyncio.to_thread(
            self.client.put_object,
            self.bucket,
            clean_key,
            stream,
            len(content),
            content_type=content_type or "application/octet-stream",
        )
        return f"minio://{self.bucket}/{clean_key}"

    async def put_file(self, key: str, path: Path, *, content_type: str = "") -> str:
        clean_key = _safe_key(key)
        await self.ensure_bucket()
        await asyncio.to_thread(
            self.client.fput_object,
            self.bucket,
            clean_key,
            str(path),
            content_type=content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        )
        return f"minio://{self.bucket}/{clean_key}"

    async def delete(self, uri: str) -> None:
        bucket, key = self._parse_uri(uri)
        await asyncio.to_thread(self.client.remove_object, bucket, key)

    async def get_bytes(self, uri: str) -> bytes:
        bucket, key = self._parse_uri(uri)

        def download() -> bytes:
            response = self.client.get_object(bucket, key)
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()

        return await asyncio.to_thread(download)

    async def presigned_get(self, uri: str, *, expires_seconds: int = 3600) -> str:
        bucket, key = self._parse_uri(uri)
        return await asyncio.to_thread(
            self.client.presigned_get_object,
            bucket,
            key,
            expires=timedelta(seconds=max(int(expires_seconds), 1)),
        )

    async def publish_frame(self, media_id: str, path: Path, timestamp_ms: int) -> str:
        suffix = path.suffix.lower() if re.fullmatch(r"\.[a-z0-9]{1,8}", path.suffix.lower()) else ".jpg"
        return await self.put_file(
            f"media/{media_id}/frames/{max(int(timestamp_ms), 0):012d}{suffix}",
            path,
            content_type=mimetypes.guess_type(path.name)[0] or "image/jpeg",
        )

    @staticmethod
    def _parse_uri(uri: str) -> tuple[str, str]:
        if not str(uri).startswith("minio://"):
            raise ValueError("unsupported MinIO object URI")
        value = str(uri)[len("minio://") :]
        bucket, separator, key = value.partition("/")
        if not separator or not bucket or not key:
            raise ValueError("invalid MinIO object URI")
        return bucket, _safe_key(key)


def object_store_from_env() -> ObjectStore:
    backend = os.getenv("DOCFLOW_OBJECT_STORE", "local").strip().lower()
    if backend == "minio":
        endpoint = os.getenv("MINIO_ENDPOINT", "minio:9000")
        secure = endpoint.startswith("https://") or os.getenv("MINIO_SECURE", "0").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return MinioObjectStore(
            endpoint=endpoint,
            access_key=os.getenv("MINIO_ACCESS_KEY", ""),
            secret_key=os.getenv("MINIO_SECRET_KEY", ""),
            bucket=os.getenv("MINIO_BUCKET", "videobrief-media"),
            secure=secure,
            region=os.getenv("MINIO_REGION") or None,
        )
    if backend != "local":
        raise ValueError("DOCFLOW_OBJECT_STORE must be local or minio")
    return LocalObjectStore(Path(os.getenv("DOCFLOW_OBJECT_DIR", "./data/objects")))
