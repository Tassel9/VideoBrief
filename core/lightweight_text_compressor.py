from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import List

logger = logging.getLogger(__name__)


@dataclass
class LightweightCompressResult:
    text: str
    original_chars: int
    compressed_chars: int
    strategies_applied: List[str] = field(default_factory=list)
    detail: str = ""


_STACKTRACE_PATTERNS: List[re.Pattern] = [
    # Python: File "...", line N, in <name>
    re.compile(r'^\s*File\s+"[^"]+",\s+line\s+\d+,\s+in\s+\S+'),
    # Java/JS: at <class>.<method>(<file>:<line>)
    re.compile(r'^\s*at\s+\S+\([^)]+:\d+\)'),
    # Caused by:
    re.compile(r'^Caused\s+by:\s+'),
    # traceback frame marker
    re.compile(r'^\s*\^\^+\s*$'),
]


def _is_stacktrace_line(line: str) -> bool:
    stripped = line.rstrip()
    for pat in _STACKTRACE_PATTERNS:
        if pat.match(stripped):
            return True
    return False


class LightweightTextCompressor:
    """Pure-Python lightweight text compressor for plain text and log content.

    Operates as a fallback when Headroom's ContentRouter returns noop
    (i.e. SmartCrusher doesn't recognize the content as JSON and
    Kompress-base is disabled).  No ML models, no external dependencies.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        dedup_lines: bool = True,
        dedup_threshold: int = 3,
        trim_stacktrace: bool = True,
        stacktrace_head: int = 3,
        stacktrace_tail: int = 3,
        collapse_blank_lines: bool = True,
        max_blank_lines: int = 2,
        truncate_long_lines: bool = True,
        long_line_chars: int = 2000,
        long_line_head: int = 500,
        long_line_tail: int = 500,
        fold_repeated_blocks: bool = True,
        fold_min_repeats: int = 3,
    ):
        self._enabled = enabled
        self._dedup_lines = dedup_lines
        self._dedup_threshold = max(2, int(dedup_threshold))
        self._trim_stacktrace = trim_stacktrace
        self._stacktrace_head = max(1, int(stacktrace_head))
        self._stacktrace_tail = max(1, int(stacktrace_tail))
        self._collapse_blank_lines = collapse_blank_lines
        self._max_blank_lines = max(0, int(max_blank_lines))
        self._truncate_long_lines = truncate_long_lines
        self._long_line_chars = max(100, int(long_line_chars))
        self._long_line_head = max(50, int(long_line_head))
        self._long_line_tail = max(50, int(long_line_tail))
        self._fold_repeated_blocks = fold_repeated_blocks
        self._fold_min_repeats = max(2, int(fold_min_repeats))

    # ── public API ──────────────────────────────────────────────────────

    def compress(self, text: str) -> LightweightCompressResult:
        """Apply lightweight compression strategies to *text*.  Fail-open. """
        if not self._enabled or not text:
            return LightweightCompressResult(
                text=text,
                original_chars=len(text),
                compressed_chars=len(text),
            )

        try:
            return self._compress_impl(text)
        except Exception:
            logger.debug("lightweight_compress.failed", exc_info=True)
            return LightweightCompressResult(
                text=text,
                original_chars=len(text),
                compressed_chars=len(text),
            )

    # ── internal pipeline ───────────────────────────────────────────────

    def _compress_impl(self, text: str) -> LightweightCompressResult:
        original_chars = len(text)
        strategies: List[str] = []
        result = text

        result, s = self._apply_line_dedup(result)
        if s:
            strategies.append(s)

        result, s = self._apply_stacktrace_trim(result)
        if s:
            strategies.append(s)

        result, s = self._apply_blank_collapse(result)
        if s:
            strategies.append(s)

        result, s = self._apply_long_line_truncate(result)
        if s:
            strategies.append(s)

        result, s = self._apply_fold_repeated(result)
        if s:
            strategies.append(s)

        compressed_chars = len(result)
        if compressed_chars >= original_chars:
            # never inflate
            return LightweightCompressResult(
                text=text,
                original_chars=original_chars,
                compressed_chars=original_chars,
            )

        return LightweightCompressResult(
            text=result,
            original_chars=original_chars,
            compressed_chars=compressed_chars,
            strategies_applied=strategies,
            detail=f"saved={original_chars - compressed_chars}chars",
        )

    # ── strategy 1: line dedup ──────────────────────────────────────────

    def _apply_line_dedup(self, text: str) -> tuple[str, str]:
        if not self._dedup_lines:
            return text, ""
        lines = text.splitlines(keepends=True)
        if len(lines) < self._dedup_threshold:
            return text, ""

        result: List[str] = []
        i = 0
        changed = False
        while i < len(lines):
            current = lines[i]
            # Skip blank lines — they are handled by _apply_blank_collapse.
            if current.rstrip('\n\r') == "":
                result.append(current)
                i += 1
                continue
            # Count consecutive repeats of the same stripped content
            j = i + 1
            while j < len(lines) and lines[j].rstrip('\n\r') == current.rstrip('\n\r'):
                j += 1
            run = j - i
            if run >= self._dedup_threshold:
                result.append(current)
                result.append(f"[以上行重复 {run} 次]\n")
                changed = True
                i = j
            else:
                result.append(current)
                i += 1

        if changed:
            return "".join(result), "line_dedup"
        return text, ""

    # ── strategy 2: stacktrace trim ─────────────────────────────────────

    def _apply_stacktrace_trim(self, text: str) -> tuple[str, str]:
        if not self._trim_stacktrace:
            return text, ""
        lines = text.splitlines(keepends=True)
        # Detect contiguous stacktrace blocks
        stack_ranges: List[tuple[int, int]] = []
        i = 0
        while i < len(lines):
            if _is_stacktrace_line(lines[i]):
                start = i
                while i < len(lines) and _is_stacktrace_line(lines[i]):
                    i += 1
                end = i
                if end - start >= 5:  # meaningful stack block
                    stack_ranges.append((start, end))
            else:
                i += 1

        if not stack_ranges:
            return text, ""

        result: List[str] = []
        prev_end = 0
        for start, end in stack_ranges:
            result.extend(lines[prev_end:start])
            frames = lines[start:end]
            total = len(frames)
            head_n = min(self._stacktrace_head, total)
            tail_n = min(self._stacktrace_tail, total - head_n)
            if head_n + tail_n >= total:
                result.extend(frames)
            else:
                result.extend(frames[:head_n])
                omitted = total - head_n - tail_n
                # Keep the indentation consistent: use the leading whitespace of
                # the first omitted frame.
                indent = ""
                for ch in (frames[head_n] if head_n < len(frames) else ""):
                    if ch in (' ', '\t'):
                        indent += ch
                    else:
                        break
                result.append(f"{indent}[... {omitted} frames omitted]\n")
                result.extend(frames[-tail_n:])
            prev_end = end

        result.extend(lines[prev_end:])
        return "".join(result), "stacktrace_trim"

    # ── strategy 3: blank collapse ──────────────────────────────────────

    def _apply_blank_collapse(self, text: str) -> tuple[str, str]:
        if not self._collapse_blank_lines:
            return text, ""
        lines = text.splitlines(keepends=True)
        result: List[str] = []
        blank_run = 0
        changed = False
        max_allowed = self._max_blank_lines

        for line in lines:
            stripped = line.rstrip('\n\r')
            if stripped == "":
                blank_run += 1
                if blank_run <= max_allowed:
                    result.append(line)
                else:
                    changed = True
            else:
                blank_run = 0
                result.append(line)

        if changed:
            return "".join(result), "blank_collapse"
        return text, ""

    # ── strategy 4: long line truncation ────────────────────────────────

    def _apply_long_line_truncate(self, text: str) -> tuple[str, str]:
        if not self._truncate_long_lines:
            return text, ""
        lines = text.splitlines(keepends=True)
        changed = False
        result: List[str] = []

        for line in lines:
            content = line.rstrip('\n\r')
            ending = line[len(content):]
            if len(content) > self._long_line_chars:
                head = content[:self._long_line_head]
                tail = content[-self._long_line_tail:]
                omitted = len(content) - self._long_line_head - self._long_line_tail
                result.append(f"{head}…[截断 {omitted} 字符]…{tail}{ending}")
                changed = True
            else:
                result.append(line)

        if changed:
            return "".join(result), "long_line_truncate"
        return text, ""

    # ── strategy 5: repeated block folding ──────────────────────────────

    def _apply_fold_repeated(self, text: str) -> tuple[str, str]:
        if not self._fold_repeated_blocks:
            return text, ""

        # Try JSON array detection first
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return text, ""

        if isinstance(data, list) and len(data) >= self._fold_min_repeats:
            return self._fold_json_array(data)
        return text, ""

    def _fold_json_array(self, arr: list) -> tuple[str, str]:
        """Fold a JSON array whose elements share the same structure."""
        if len(arr) < self._fold_min_repeats:
            return json.dumps(arr, ensure_ascii=False), ""

        # Check if all elements are homogenous (same keys if dict, same type otherwise)
        if all(isinstance(item, dict) for item in arr):
            base_keys = set(arr[0].keys())
            if all(set(item.keys()) == base_keys for item in arr):
                keep = min(2, len(arr))
                kept = arr[:keep]
                omitted = len(arr) - keep
                result = json.dumps(kept, ensure_ascii=False)
                result = result.rstrip(']') + f', ...{omitted} more items...]'
                return result, "fold_repeated"

        elif all(type(item) is type(arr[0]) for item in arr) and not isinstance(arr[0], (dict, list)):
            # Homogenous primitive list
            keep = min(2, len(arr))
            kept = arr[:keep]
            omitted = len(arr) - keep
            result = json.dumps(kept, ensure_ascii=False)
            result = result.rstrip(']') + f', ...{omitted} more items...]'
            return result, "fold_repeated"

        return json.dumps(arr, ensure_ascii=False), ""


# ── module-level config helpers ─────────────────────────────────────────


def lightweight_compress_enabled() -> bool:
    return os.getenv("HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED", "0").lower() in ("1", "true", "yes")


def _env_bool(name: str, default: bool = True) -> bool:
    val = os.getenv(name, str(default)).lower()
    return val not in ("0", "false", "no", "off", "disable", "disabled")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def create_lightweight_compressor() -> LightweightTextCompressor:
    return LightweightTextCompressor(
        enabled=lightweight_compress_enabled(),
        dedup_lines=_env_bool("LW_DEDUP_LINES", True),
        dedup_threshold=_env_int("LW_DEDUP_THRESHOLD", 3),
        trim_stacktrace=_env_bool("LW_TRIM_STACKTRACE", True),
        stacktrace_head=_env_int("LW_STACKTRACE_HEAD", 3),
        stacktrace_tail=_env_int("LW_STACKTRACE_TAIL", 3),
        collapse_blank_lines=_env_bool("LW_COLLAPSE_BLANK_LINES", True),
        max_blank_lines=_env_int("LW_MAX_BLANK_LINES", 2),
        truncate_long_lines=_env_bool("LW_TRUNCATE_LONG_LINES", True),
        long_line_chars=_env_int("LW_LONG_LINE_CHARS", 2000),
        long_line_head=_env_int("LW_LONG_LINE_HEAD", 500),
        long_line_tail=_env_int("LW_LONG_LINE_TAIL", 500),
        fold_repeated_blocks=_env_bool("LW_FOLD_REPEATED", True),
        fold_min_repeats=_env_int("LW_FOLD_MIN_REPEATS", 3),
    )
