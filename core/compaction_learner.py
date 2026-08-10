from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class CompactionSessionMetrics:
    session_id: str
    model: str
    snip_count: int = 0
    micro_count: int = 0
    headroom_count: int = 0
    headroom_noop_count: int = 0
    summary_count: int = 0
    budget_count: int = 0
    lightweight_count: int = 0
    reactive_count: int = 0
    context_length_exceeded: bool = False
    total_steps: int = 0
    completed: bool = False


class CompactionLearner:
    """Lightweight adaptive compaction parameter tuning based on session metrics.

    Three-phase model:
    - Phase 1 (sessions < 5): observe only, no adjustments
    - Phase 2 (5-20 sessions): conservative adjustments, max ±15%
    - Phase 3 (20+ sessions): mature adjustments, max ±30%

    Adjustments are per-model (different models have different context windows).
    """

    # Hard lower bounds to prevent over-aggressive compression
    _MIN_TOKEN_THRESHOLD = 5000
    _MIN_SNIP_MAX = 6

    def __init__(self, *, history_size: int = 20, state_path: Optional[Path] = None):
        self._recent: List[CompactionSessionMetrics] = []
        self._history_size = max(1, int(history_size))
        self._state_path = state_path or Path("data/compaction_learner.json")
        # Per-model adjustments: {model: {token_threshold: float, snip_max: float}}
        self._adjustments: Dict[str, Dict[str, float]] = {}
        # Current session accumulator (before record_session is called)
        self._current: Optional[CompactionSessionMetrics] = None
        self._load_state()

    # ── recording ───────────────────────────────────────────────────────

    def begin_session(self, session_id: str, model: str) -> None:
        """Start tracking a new session."""
        self._current = CompactionSessionMetrics(session_id=session_id, model=model)

    def track_step(
        self,
        *,
        snip: bool = False,
        micro: bool = False,
        headroom: bool = False,
        headroom_noop: bool = False,
        summary: bool = False,
        budget: bool = False,
        lightweight: bool = False,
        reactive: bool = False,
        context_length_exceeded: bool = False,
    ) -> None:
        """Incrementally update the current session's metrics."""
        if self._current is None:
            return
        if snip:
            self._current.snip_count += 1
        if micro:
            self._current.micro_count += 1
        if headroom:
            self._current.headroom_count += 1
        if headroom_noop:
            self._current.headroom_noop_count += 1
        if summary:
            self._current.summary_count += 1
        if budget:
            self._current.budget_count += 1
        if lightweight:
            self._current.lightweight_count += 1
        if reactive:
            self._current.reactive_count += 1
        if context_length_exceeded:
            self._current.context_length_exceeded = True

    def record_session(self, metrics: Optional[CompactionSessionMetrics] = None) -> None:
        """Commit the current (or provided) session to history and recompute adjustments."""
        if metrics is not None:
            self._recent.append(metrics)
        elif self._current is not None:
            self._recent.append(self._current)
        self._current = None

        # Trim history
        while len(self._recent) > self._history_size:
            self._recent.pop(0)

        self._recompute_adjustments()
        self._save_state()

    # ── querying ─────────────────────────────────────────────────────────

    def get_effective_threshold(self, base: int) -> int:
        """Return the learned token threshold.  Never below the hard minimum."""
        adj = self._get_adjustment("token_threshold", base)
        return max(self._MIN_TOKEN_THRESHOLD, adj)

    def get_effective_snip_max(self, base: int) -> int:
        """Return the learned snip_max.  Never below the hard minimum."""
        adj = self._get_adjustment("snip_max", base)
        return max(self._MIN_SNIP_MAX, adj)

    def get_suggestions(self) -> List[str]:
        """Return human-readable suggestions based on recent sessions."""
        suggestions: List[str] = []
        if len(self._recent) < 5:
            return suggestions

        avg_reactive = sum(s.reactive_count for s in self._recent) / len(self._recent)
        total_headroom = sum(s.headroom_count + s.headroom_noop_count for s in self._recent)
        noop_ratio = sum(s.headroom_noop_count for s in self._recent) / max(1, total_headroom)
        exceeded_any = any(s.context_length_exceeded for s in self._recent)

        if noop_ratio > 0.6:
            suggestions.append("headroom_noop_ratio > 60%, consider HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED=1")
        if exceeded_any:
            suggestions.append("context_length_exceeded detected, consider lowering COMPACT_TOKEN_THRESHOLD or REACT_SNIP_MAX_MESSAGES")
        if avg_reactive > 2:
            suggestions.append("avg_reactive > 2/session, compression may be too conservative")

        return suggestions

    def reset(self) -> None:
        """Clear all history and adjustments."""
        self._recent.clear()
        self._adjustments.clear()
        self._current = None
        if self._state_path.exists():
            self._state_path.unlink(missing_ok=True)
        logger.info("compaction_learner.reset")

    # ── internal ─────────────────────────────────────────────────────────

    def _get_adjustment(self, key: str, base: int) -> int:
        if self._current is None and not self._recent:
            return base
        model = (self._current.model if self._current else self._recent[-1].model) if (self._current or self._recent) else "default"
        model_adjustments = self._adjustments.get(model, {})
        factor = model_adjustments.get(key, 1.0)
        return int(base * factor)

    def _recompute_adjustments(self) -> None:
        if len(self._recent) < 5:
            return  # Phase 1: observe only

        # Group by model
        by_model: Dict[str, List[CompactionSessionMetrics]] = {}
        for s in self._recent:
            by_model.setdefault(s.model, []).append(s)

        for model, sessions in by_model.items():
            n = len(sessions)
            if n < 5:
                continue

            avg_reactive = sum(s.reactive_count for s in sessions) / n
            avg_summary = sum(s.summary_count for s in sessions) / n
            # Only look at RECENT sessions (last 5) for exceeded detection
            exceeded_any = any(s.context_length_exceeded for s in sessions[-5:])

            model_adj = self._adjustments.get(model, {})
            token_factor = model_adj.get("token_threshold", 1.0)
            snip_factor = model_adj.get("snip_max", 1.0)

            # Recovery: when things are healthy, gradually move back toward defaults
            if avg_reactive < 0.2 and n >= 10:
                token_factor = min(1.0, token_factor + 0.05)
                snip_factor = min(1.0, snip_factor + 0.05)
            elif n < 20:  # Phase 2: conservative, max ±15%
                max_delta = 0.15
                if avg_reactive > 1:
                    token_factor = max(1.0 - max_delta, token_factor - 0.05)
                if avg_summary > 3:
                    snip_factor = max(1.0 - max_delta, snip_factor - 0.05)
            else:  # Phase 3: mature, max ±30%
                max_delta = 0.30
                if avg_reactive > 2:
                    snip_factor = max(0.5, snip_factor - 0.15)
                if exceeded_any:
                    token_factor = max(0.5, token_factor - 0.20)
                    snip_factor = max(0.4, snip_factor - 0.25)

            model_adj["token_threshold"] = round(token_factor, 3)
            model_adj["snip_max"] = round(snip_factor, 3)
            self._adjustments[model] = model_adj

            logger.info(
                "compaction_learner.adjusted model=%s n=%s token_factor=%s snip_factor=%s avg_reactive=%s",
                model, n, token_factor, snip_factor, round(avg_reactive, 2),
            )

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            state: Dict[str, Any] = {
                "updated_at": __import__("time").time(),
                "total_sessions": len(self._recent),
                "adjustments": self._adjustments,
                "baseline": self._compute_baseline(),
                "suggestions": self.get_suggestions(),
            }
            tmp = self._state_path.with_name(f"{self._state_path.name}.tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self._state_path)
        except Exception as ex:
            logger.warning("compaction_learner.save_failed reason=%s", ex)

    def _load_state(self) -> None:
        if not self._state_path.exists():
            return
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
            self._adjustments = state.get("adjustments", {})
            logger.info("compaction_learner.loaded sessions=%s", state.get("total_sessions", 0))
        except Exception as ex:
            logger.warning("compaction_learner.load_failed reason=%s", ex)

    def _compute_baseline(self) -> Dict[str, Any]:
        if not self._recent:
            return {}
        n = len(self._recent)
        total_headroom = sum(s.headroom_count + s.headroom_noop_count for s in self._recent)
        return {
            "total_sessions": n,
            "avg_reactive_per_session": round(sum(s.reactive_count for s in self._recent) / n, 2),
            "avg_headroom_noop_ratio": round(sum(s.headroom_noop_count for s in self._recent) / max(1, total_headroom), 2),
            "avg_summary_per_session": round(sum(s.summary_count for s in self._recent) / n, 2),
            "context_length_exceeded_ratio": round(sum(1 for s in self._recent if s.context_length_exceeded) / n, 2),
        }


# ── module-level singleton ───────────────────────────────────────────────

_learner: Optional[CompactionLearner] = None


def get_compaction_learner() -> CompactionLearner:
    global _learner
    if _learner is None:
        enabled = os.getenv("COMPACTION_LEARNER_ENABLED", "1").lower() not in ("0", "false", "no")
        if not enabled:
            _learner = CompactionLearner(history_size=0)
        elif os.getenv("COMPACTION_LEARNER_RESET", "0").lower() in ("1", "true", "yes"):
            _learner = CompactionLearner()
            _learner.reset()
        else:
            _learner = CompactionLearner()
    return _learner


def reset_compaction_learner() -> None:
    global _learner
    learner = get_compaction_learner()
    learner.reset()
    _learner = None
