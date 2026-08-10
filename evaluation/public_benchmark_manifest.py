from __future__ import annotations

import hashlib
import json
import random
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence


class DatasetLicenseError(PermissionError):
    pass


class DatasetIntegrityError(ValueError):
    pass


def load_public_manifest(path: str | Path) -> Dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") != "public-document-benchmarks-v1":
        raise DatasetIntegrityError("unsupported public benchmark manifest version")
    names = [item.get("name") for item in payload.get("datasets", [])]
    if len(names) != len(set(names)) or len(names) != 6:
        raise DatasetIntegrityError("manifest must contain six uniquely named public datasets")
    return payload


def require_license_acceptance(dataset: Dict[str, Any], accepted: bool) -> None:
    if bool(dataset.get("requires_acceptance")) and not accepted:
        raise DatasetLicenseError(
            f"{dataset.get('name')} requires explicit --accept-license for {dataset.get('license')}"
        )


def verify_sha256(path: str | Path, expected: str) -> str:
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if expected and digest.lower() != expected.lower():
        raise DatasetIntegrityError(f"checksum mismatch for {path}: expected {expected}, got {digest}")
    return digest


def deterministic_sample_ids(sample_ids: Iterable[str], size: int, seed: int) -> List[str]:
    unique = sorted(set(str(value) for value in sample_ids if str(value).strip()))
    rng = random.Random(seed)
    rng.shuffle(unique)
    return sorted(unique[: min(max(size, 0), len(unique))])


def assert_public_eval_only(records: Iterable[Dict[str, Any]]) -> None:
    for record in records:
        if record.get("split") == "experience_build":
            raise DatasetIntegrityError("public benchmark record cannot enter experience_build")
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        if metadata.get("allow_self_evolution"):
            raise DatasetIntegrityError("public benchmark record cannot be used by self-evolution")


def safe_extract_archive(archive: str | Path, destination: str | Path) -> List[Path]:
    source = Path(archive).resolve()
    target = Path(destination).resolve()
    target.mkdir(parents=True, exist_ok=True)
    names: Sequence[str]
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as bundle:
            members = bundle.infolist()
            names = [member.filename for member in members]
            _validate_archive_members(names, target)
            for member in members:
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise DatasetIntegrityError(f"archive links are not allowed: {member.filename}")
                output = (target / member.filename).resolve()
                if member.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source_handle, output.open("wb") as target_handle:
                    shutil.copyfileobj(source_handle, target_handle)
    elif tarfile.is_tarfile(source):
        with tarfile.open(source) as bundle:
            members = bundle.getmembers()
            names = [member.name for member in members]
            _validate_archive_members(names, target)
            for member in members:
                if member.issym() or member.islnk() or member.isdev():
                    raise DatasetIntegrityError(f"archive links/devices are not allowed: {member.name}")
                output = (target / member.name).resolve()
                if member.isdir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                source_handle = bundle.extractfile(member)
                if source_handle is None:
                    raise DatasetIntegrityError(f"cannot read archive member: {member.name}")
                with source_handle, output.open("wb") as target_handle:
                    shutil.copyfileobj(source_handle, target_handle)
    else:
        raise DatasetIntegrityError(f"unsupported archive format: {source.name}")
    return [target / name for name in names]


def _validate_archive_members(names: Iterable[str], destination: Path) -> None:
    for name in names:
        candidate = (destination / name).resolve()
        try:
            candidate.relative_to(destination)
        except ValueError as ex:
            raise DatasetIntegrityError(f"unsafe archive member: {name}") from ex
