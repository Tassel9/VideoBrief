"""Deterministic Git-change to Eval-plan mapping."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any, Dict, List

import yaml

from evaluation.harness.models import ChangeSet, EvalPlan, EvalSelection
from evaluation.harness.registry import EvalRegistry


class ImpactAnalyzer:
    def __init__(self, registry: EvalRegistry, rules: List[Dict[str, Any]]):
        self.registry = registry
        self.rules = rules

    @classmethod
    def load(cls, registry: EvalRegistry, path: Path) -> "ImpactAnalyzer":
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rules = payload.get("rules")
        if not isinstance(rules, list):
            raise ValueError("impact rules must contain a rules list")
        return cls(registry, rules)

    @staticmethod
    def _matches(path: str, pattern: str) -> bool:
        return fnmatch.fnmatch(path, pattern) or (
            pattern.endswith("/**") and path.startswith(pattern[:-3])
        )
    def analyze(self, changes: ChangeSet) -> EvalPlan:
        reasons: Dict[str, set[str]] = {}
        matched_files: set[str] = set()
        integrity_sensitive = False
        for rule in self.rules:
            patterns = [str(item) for item in rule.get("patterns", [])]
            matching = [
                path for path in changes.files
                if any(self._matches(path, pattern) for pattern in patterns)
            ]
            if not matching:
                continue
            matched_files.update(matching)
            reason = str(rule.get("reason") or rule.get("id") or "impact rule")
            for eval_id in rule.get("evals", []):
                self.registry.get(str(eval_id))
                reasons.setdefault(str(eval_id), set()).add(reason)
            integrity_sensitive = integrity_sensitive or bool(rule.get("integrity_sensitive", False))

        unknown_high_risk = tuple(
            sorted(
                path for path in changes.files
                if path not in matched_files
                and path.endswith((".py", ".sh", ".ps1", ".yml", ".yaml"))
            )
        )
        if unknown_high_risk:
            self.registry.get("security_fallback")
            reasons.setdefault("security_fallback", set()).add(
                "unknown executable or configuration change"
            )
        if integrity_sensitive:
            self.registry.get("eval_integrity")
            reasons.setdefault("eval_integrity", set()).add("evaluation integrity surface changed")
        selections = tuple(
            EvalSelection(
                eval_id=eval_id,
                required=self.registry.get(eval_id).required,
                reasons=tuple(sorted(values)),
            )
            for eval_id, values in sorted(reasons.items())
        )
        return EvalPlan(
            changes=changes,
            selections=selections,
            unknown_high_risk_files=unknown_high_risk,
            integrity_sensitive=integrity_sensitive,
        )
