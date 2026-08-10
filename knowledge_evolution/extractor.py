"""Outcome resolution and deterministic Git-diff knowledge extraction."""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

from knowledge_evolution.models import (
    CandidateType,
    KnowledgeCandidateDraft,
    OutcomeStatus,
    normalize_text,
)


class OutcomeResolver:
    """Resolve task outcome without trusting an Agent self-report as proof."""

    EVIDENCE_WEIGHT = {
        "human_verified": 1.0,
        "deterministic_test": 0.95,
        "tool_verified": 0.85,
        "evidence_bound": 0.70,
        "critic_judgement": 0.45,
        "agent_self_report": 0.20,
    }

    def resolve(self, event: Mapping[str, Any]) -> dict[str, Any]:
        reported = OutcomeStatus(str(event.get("outcome") or OutcomeStatus.UNKNOWN.value))
        evidence: Sequence[Mapping[str, Any]] = event.get("evidence", []) or []
        levels = [str(item.get("verified_level") or "agent_self_report") for item in evidence]
        strongest = max((self.EVIDENCE_WEIGHT.get(level, 0.0) for level in levels), default=0.0)

        if reported in {OutcomeStatus.SUCCESS, OutcomeStatus.PARTIAL, OutcomeStatus.FAILURE} and strongest >= 0.70:
            outcome = reported
        else:
            outcome = OutcomeStatus.UNKNOWN

        # Outcome confidence describes whether the task result is known.  The
        # lower knowledge confidence prevents a successful task from proving
        # every generalized statement extracted from its trace.
        knowledge_confidence = min(strongest, 0.80) if outcome is not OutcomeStatus.UNKNOWN else 0.0
        return {
            "outcome": outcome.value,
            "outcome_confidence": round(strongest if outcome is not OutcomeStatus.UNKNOWN else 0.0, 4),
            "knowledge_confidence": round(knowledge_confidence, 4),
            "strongest_evidence_level": (
                max(levels, key=lambda level: self.EVIDENCE_WEIGHT.get(level, 0.0)) if levels else ""
            ),
        }


class GitDiffKnowledgeExtractor:
    """Extract small, reviewable candidates from a unified Git diff.

    Markdown/text changes are grouped by heading.  Python and configuration
    changes only emit declarations/config keys, never a raw code dump.  This
    keeps the deterministic fallback useful while leaving richer LLM-backed
    extraction as a replaceable future strategy.
    """

    VERSION = "git-diff-rules-v1"
    MARKUP_SUFFIXES = {".md", ".rst", ".txt"}
    CODE_SUFFIXES = {".py"}
    CONFIG_SUFFIXES = {".yaml", ".yml", ".toml"}
    IGNORED_NAMES = {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
    }
    DECISION_WORDS = ("决定", "采用", "结论", "选择", "保持", "禁止", "decision", "adopt")
    PROCEDURE_WORDS = ("步骤", "流程", "运行", "执行", "先", "然后", "必须", "procedure", "run ")

    def extract(
        self,
        *,
        diff_text: str,
        event: Mapping[str, Any],
        scope_type: str = "project",
        scope_id: str = "docflow",
        max_candidates: int = 12,
    ) -> list[KnowledgeCandidateDraft]:
        if str(event.get("outcome")) == OutcomeStatus.UNKNOWN.value:
            return []
        sections = self._added_lines_by_path(diff_text)
        digest = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
        source_ref = str(event.get("source_ref") or f"git-diff:{digest}")
        evidence = list(event.get("evidence") or [])
        candidates: list[KnowledgeCandidateDraft] = []

        for path, added_lines in sections.items():
            if len(candidates) >= max_candidates:
                break
            pure_path = PurePosixPath(path)
            if pure_path.name.lower() in self.IGNORED_NAMES:
                continue
            suffix = pure_path.suffix.lower()
            if suffix in self.MARKUP_SUFFIXES:
                blocks = self._markup_blocks(added_lines, fallback_title=pure_path.stem)
            elif suffix in self.CODE_SUFFIXES:
                blocks = self._code_blocks(added_lines, path=path)
            elif suffix in self.CONFIG_SUFFIXES:
                blocks = self._config_blocks(added_lines, path=path)
            else:
                continue

            for title, content in blocks:
                if len(candidates) >= max_candidates:
                    break
                content = self._clean_content(content)
                if len(normalize_text(content)) < 20:
                    continue
                candidate_type = self._classify(
                    title=title,
                    content=content,
                    path=path,
                    failed=str(event.get("outcome")) == OutcomeStatus.FAILURE.value,
                )
                candidates.append(
                    KnowledgeCandidateDraft(
                        scope_type=scope_type,
                        scope_id=scope_id,
                        candidate_type=candidate_type,
                        title=title[:160],
                        content=content[:8000],
                        source_refs=(
                            {"type": "git_diff", "ref": source_ref, "path": path, "sha256": digest},
                        ),
                        evidence=tuple(evidence),
                        extraction_version=self.VERSION,
                        metadata={"path": path, "diff_sha256": digest},
                    )
                )
        return candidates

    @staticmethod
    def _added_lines_by_path(diff_text: str) -> dict[str, list[str]]:
        files: dict[str, list[str]] = {}
        current = ""
        for raw in str(diff_text or "").splitlines():
            if raw.startswith("+++ "):
                target = raw[4:].strip()
                if target == "/dev/null":
                    current = ""
                    continue
                current = target[2:] if target.startswith("b/") else target
                files.setdefault(current, [])
                continue
            if current and raw.startswith("+") and not raw.startswith("+++"):
                files[current].append(raw[1:])
        return files

    @staticmethod
    def _markup_blocks(lines: Sequence[str], *, fallback_title: str) -> list[tuple[str, str]]:
        blocks: list[tuple[str, str]] = []
        title = fallback_title.replace("_", " ").replace("-", " ").strip() or "Knowledge update"
        content: list[str] = []

        def flush() -> None:
            nonlocal content
            joined = "\n".join(item for item in content if item.strip()).strip()
            if joined:
                blocks.append((title, joined))
            content = []

        for line in lines:
            heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*$", line)
            if heading:
                flush()
                title = heading.group(1).strip().strip("#")
                continue
            stripped = line.strip()
            if not stripped or re.fullmatch(r"[|:\-\s]+", stripped):
                continue
            content.append(stripped)
        flush()
        return blocks

    @staticmethod
    def _code_blocks(lines: Sequence[str], *, path: str) -> list[tuple[str, str]]:
        declarations: list[str] = []
        comments: list[str] = []
        for line in lines:
            stripped = line.strip()
            match = re.match(r"(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
            if match:
                declarations.append(stripped.rstrip(":")[:240])
            elif stripped.startswith("#") and len(stripped.lstrip("# ")) >= 12:
                comments.append(stripped.lstrip("# ")[:300])
            for env_name in re.findall(r"(?:getenv|environ\.get)\(\s*['\"]([A-Z][A-Z0-9_]+)", stripped):
                declarations.append(f"environment configuration: {env_name}")
        facts = list(dict.fromkeys(declarations + comments))[:16]
        if not facts:
            return []
        title = f"{PurePosixPath(path).name} interface update"
        content = f"文件 {path} 新增或调整以下可复用接口/约束：\n" + "\n".join(f"- {item}" for item in facts)
        return [(title, content)]

    @staticmethod
    def _config_blocks(lines: Sequence[str], *, path: str) -> list[tuple[str, str]]:
        entries: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            match = re.match(r"([A-Za-z_][A-Za-z0-9_.-]{1,80})\s*[:=]", stripped)
            if match:
                entries.append(match.group(1))
        entries = list(dict.fromkeys(entries))[:20]
        if not entries:
            return []
        title = f"{PurePosixPath(path).name} configuration update"
        content = f"配置文件 {path} 新增或调整以下配置项：\n" + "\n".join(f"- {item}" for item in entries)
        return [(title, content)]

    def _classify(self, *, title: str, content: str, path: str, failed: bool) -> CandidateType:
        if failed:
            return CandidateType.FAILURE_LESSON
        combined = f"{title}\n{content}".lower()
        if any(word in combined for word in self.DECISION_WORDS):
            return CandidateType.DECISION
        if path.startswith("scripts/") or any(word in combined for word in self.PROCEDURE_WORDS):
            return CandidateType.PROCEDURE
        return CandidateType.PROJECT_FACT

    @staticmethod
    def _clean_content(content: str) -> str:
        clean = str(content or "").replace("\x00", "")
        return re.sub(r"\n{3,}", "\n\n", clean).strip()
