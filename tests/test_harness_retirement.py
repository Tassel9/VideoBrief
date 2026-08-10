from __future__ import annotations

from pathlib import Path

import pytest

from agents.harness.retirement import reject_retired_config, verify_retirement


def test_retirement_verifier_detects_old_path_and_symbol(tmp_path: Path):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents/orchestrator.py").write_text("class AgentOrchestrator: pass\n", encoding="utf-8")
    violations = verify_retirement(tmp_path)
    assert {item.kind for item in violations} == {"path", "token"}


def test_retirement_verifier_accepts_clean_candidate(tmp_path: Path):
    (tmp_path / "agents/harness").mkdir(parents=True)
    (tmp_path / "agents/harness/runtime.py").write_text("class AgentHarness: pass\n", encoding="utf-8")
    assert verify_retirement(tmp_path) == []


def test_retired_configuration_fails_closed(monkeypatch):
    retired_name = "SUPERVISOR" + "_ENABLED"
    monkeypatch.setenv(retired_name, "1")
    with pytest.raises(RuntimeError, match="retired Agent runtime configuration"):
        reject_retired_config()
