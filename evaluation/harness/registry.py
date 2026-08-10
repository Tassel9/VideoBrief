"""Versioned registry of executable DocFlow evaluations."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Iterable

import yaml

from evaluation.harness.models import EvalDescriptor


class EvalRegistryError(ValueError):
    pass


class EvalRegistry:
    def __init__(self, descriptors: Iterable[EvalDescriptor]):
        self._descriptors: Dict[str, EvalDescriptor] = {}
        for descriptor in descriptors:
            if descriptor.eval_id in self._descriptors:
                raise EvalRegistryError(f"duplicate eval_id: {descriptor.eval_id}")
            self._validate(descriptor)
            self._descriptors[descriptor.eval_id] = descriptor

    @staticmethod
    def _validate(descriptor: EvalDescriptor) -> None:
        if not descriptor.eval_id or not descriptor.version or not descriptor.owner:
            raise EvalRegistryError("eval_id, version and owner are required")
        if not descriptor.command:
            raise EvalRegistryError(f"{descriptor.eval_id}: command is required")
        if descriptor.timeout_seconds <= 0:
            raise EvalRegistryError(f"{descriptor.eval_id}: timeout_seconds must be positive")
        if not descriptor.dataset_hash.startswith("sha256:"):
            raise EvalRegistryError(f"{descriptor.eval_id}: dataset_hash must be sha256-bound")
        if not descriptor.scorer_version:
            raise EvalRegistryError(f"{descriptor.eval_id}: scorer_version is required")

    @classmethod
    def load(cls, path: Path) -> "EvalRegistry":
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rows = payload.get("evals")
        if not isinstance(rows, list):
            raise EvalRegistryError("registry root must contain an evals list")
        descriptors = []
        for row in rows:
            if not isinstance(row, dict):
                raise EvalRegistryError("each eval entry must be an object")
            descriptors.append(
                EvalDescriptor(
                    eval_id=str(row.get("id", "")),
                    version=str(row.get("version", "")),
                    owner=str(row.get("owner", "")),
                    capabilities=tuple(str(item) for item in row.get("capabilities", [])),
                    command=tuple(str(item) for item in row.get("command", [])),
                    timeout_seconds=int(row.get("timeout_seconds", 0)),
                    dataset_hash=str(row.get("dataset_hash", "")),
                    scorer_version=str(row.get("scorer_version", "")),
                    required=bool(row.get("required", True)),
                    gates=dict(row.get("gates") or {}),
                )
            )
        return cls(descriptors)

    def get(self, eval_id: str) -> EvalDescriptor:
        try:
            return self._descriptors[eval_id]
        except KeyError as exc:
            raise EvalRegistryError(f"unknown eval_id: {eval_id}") from exc

    def list_all(self) -> tuple[EvalDescriptor, ...]:
        return tuple(self._descriptors[key] for key in sorted(self._descriptors))
