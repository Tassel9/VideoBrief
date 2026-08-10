"""Tests for CompactionLearner."""

import pytest

from core.compaction_learner import (
    CompactionLearner,
    CompactionSessionMetrics,
    get_compaction_learner,
    reset_compaction_learner,
)


@pytest.fixture(autouse=True)
def _reset_learner(monkeypatch):
    """Reset global learner state before each test."""
    monkeypatch.setenv("COMPACTION_LEARNER_ENABLED", "1")
    monkeypatch.setenv("COMPACTION_LEARNER_RESET", "1")
    reset_compaction_learner()
    yield
    reset_compaction_learner()


def _make_metrics(model="gpt-4o", reactive=0, summary=0, headroom=0, headroom_noop=0,
                   exceeded=False, sid="s1", **kwargs) -> CompactionSessionMetrics:
    return CompactionSessionMetrics(
        session_id=sid, model=model, reactive_count=reactive,
        summary_count=summary, headroom_count=headroom,
        headroom_noop_count=headroom_noop,
        context_length_exceeded=exceeded, **kwargs,
    )


# ── T-CL01: < 5 sessions → no adjustments ───────────────────────────────


def test_under_5_sessions_no_adjustment():
    learner = CompactionLearner(history_size=20)
    for i in range(3):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=5))
    assert learner.get_effective_threshold(50000) == 50000
    assert learner.get_effective_snip_max(50) == 50


# ── T-CL02: 5 sessions, avg_reactive=2 → token_threshold lowered ────────


def test_phase2_reactive_lowers_threshold():
    learner = CompactionLearner(history_size=5)
    for i in range(5):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=2))
    # Phase 2: avg_reactive=2 > 1 → token_threshold should be lowered
    result = learner.get_effective_threshold(50000)
    assert result < 50000, f"Expected {result} < 50000"
    assert result >= 5000  # hard minimum


# ── T-CL03: 25 sessions, context_length_exceeded → aggressive lowering ──


def test_phase3_exceeded_aggressive():
    learner = CompactionLearner(history_size=25)
    for i in range(25):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=2, exceeded=True))
    threshold = learner.get_effective_threshold(50000)
    snip = learner.get_effective_snip_max(50)
    assert threshold < 50000
    assert snip < 50
    assert threshold >= 5000  # hard minimum
    assert snip >= 6  # hard minimum


# ── T-CL04: persistence across instances ────────────────────────────────


def test_persistence(monkeypatch, tmp_path):
    state_file = tmp_path / "learner.json"
    monkeypatch.setenv("COMPACTION_LEARNER_RESET", "0")
    reset_compaction_learner()

    # First instance
    learner1 = CompactionLearner(history_size=10, state_path=state_file)
    for i in range(10):
        learner1.record_session(_make_metrics(sid=f"s{i}", reactive=1))
    t1 = learner1.get_effective_threshold(50000)

    # Second instance should reload state
    learner2 = CompactionLearner(history_size=10, state_path=state_file)
    t2 = learner2.get_effective_threshold(50000)
    assert t1 == t2, f"Expected {t1} == {t2} after reload"


# ── T-CL05: RESET clears state ──────────────────────────────────────────


def test_reset_clears_state():
    learner = CompactionLearner(history_size=10)
    for i in range(10):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=1))
    before = learner.get_effective_threshold(50000)
    learner.reset()
    after = learner.get_effective_threshold(50000)
    assert after == 50000, f"After reset, threshold should be back to base, got {after}"


# ── T-CL06: disabled returns base values ─────────────────────────────────


def test_disabled_returns_base(monkeypatch):
    monkeypatch.setenv("COMPACTION_LEARNER_ENABLED", "0")
    reset_compaction_learner()
    learner = get_compaction_learner()
    learner.record_session(_make_metrics(reactive=10))
    assert learner.get_effective_threshold(50000) == 50000
    assert learner.get_effective_snip_max(50) == 50


# ── T-CL07: hard minimums respected ─────────────────────────────────────


def test_hard_minimums():
    learner = CompactionLearner(history_size=25)
    for i in range(25):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=10, exceeded=True))
    # After many aggressive sessions, should not go below hard minimums
    assert learner.get_effective_threshold(50000) >= 5000
    assert learner.get_effective_snip_max(50) >= 6


# ── T-CL08: recovery when healthy ───────────────────────────────────────


def test_recovery_when_healthy():
    learner = CompactionLearner(history_size=20)
    # First make it aggressive
    for i in range(20):
        learner.record_session(_make_metrics(sid=f"s{i}", reactive=5, exceeded=True))
    after_stress = learner.get_effective_threshold(50000)

    # Then feed healthy sessions — enough to rotate out all stressed ones and recover
    for i in range(30):
        learner.record_session(_make_metrics(sid=f"h{i}", reactive=0, summary=0, exceeded=False))
    after_recovery = learner.get_effective_threshold(50000)

    assert after_recovery > after_stress, (
        f"Expected recovery {after_recovery} > stressed {after_stress}"
    )


# ── T-CL09: suggestions ──────────────────────────────────────────────────


def test_suggestions():
    learner = CompactionLearner(history_size=10)
    for i in range(10):
        learner.record_session(_make_metrics(
            sid=f"s{i}", reactive=3, headroom_noop=7,
            headroom=3, exceeded=True,
        ))
    suggestions = learner.get_suggestions()
    assert len(suggestions) >= 1
    assert any("HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED" in s for s in suggestions)


# ── T-CL10: per-model isolation ──────────────────────────────────────────


def test_per_model_isolation():
    learner = CompactionLearner(history_size=20)
    # Model A: lots of reactive
    for i in range(10):
        learner.record_session(_make_metrics(model="model-a", sid=f"a{i}", reactive=3))
    # Model B: very few reactive
    for i in range(10):
        learner.record_session(_make_metrics(model="model-b", sid=f"b{i}", reactive=0))

    # Model A should have lower threshold
    learner._current = CompactionSessionMetrics(session_id="test", model="model-a")
    ta = learner.get_effective_threshold(50000)
    learner._current = CompactionSessionMetrics(session_id="test", model="model-b")
    tb = learner.get_effective_threshold(50000)

    assert ta < tb, f"model-a threshold {ta} should be < model-b threshold {tb}"
