from __future__ import annotations

import base64

import pytest

from agents.hitl.runtime import validate_hitl_configuration


@pytest.fixture(autouse=True)
def clean_hitl_env(monkeypatch, tmp_path):
    for name in (
        "HITL_RISK_MODE",
        "HITL_CHECKPOINT_ENABLED",
        "HITL_UNIFIED_API_ENABLED",
        "HITL_RUN_LEASE_SECONDS",
        "HITL_RUN_HEARTBEAT_SECONDS",
        "HITL_ARTIFACT_DIR",
        "HITL_DATA_VOLUME_ROOT",
        "DOCFLOW_DATA_ENCRYPTION_KEY",
        "HITL_CURSOR_SIGNING_KEY",
        "HITL_FEEDBACK_LEARNING_ENABLED",
        "HITL_KNOWLEDGE_PROMOTION_ENABLED",
        "AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED",
        "AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED",
        "AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED",
        "AGENT_EVOLUTION_MODE",
        "AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    data = tmp_path / "data"
    monkeypatch.setenv("HITL_DATA_VOLUME_ROOT", str(data))
    monkeypatch.setenv("HITL_ARTIFACT_DIR", str(data / "artifacts"))


def test_safe_disabled_configuration_is_valid():
    config = validate_hitl_configuration()
    assert config["risk_mode"] == "disabled"
    assert config["checkpoint_enabled"] is False


def test_enforce_requires_checkpoint_and_api(monkeypatch):
    monkeypatch.setenv("HITL_RISK_MODE", "enforce")
    with pytest.raises(RuntimeError, match="requires checkpoint"):
        validate_hitl_configuration()


def test_checkpoint_requires_a_real_key_and_valid_heartbeat(monkeypatch):
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "1")
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "1")
    monkeypatch.setenv("HITL_RISK_MODE", "enforce")
    monkeypatch.setenv("HITL_CURSOR_SIGNING_KEY", "test-signing-key")
    monkeypatch.setenv("HITL_RUN_LEASE_SECONDS", "60")
    monkeypatch.setenv("HITL_RUN_HEARTBEAT_SECONDS", "30")
    with pytest.raises(RuntimeError, match="less than half"):
        validate_hitl_configuration()
    monkeypatch.setenv("HITL_RUN_HEARTBEAT_SECONDS", "20")
    with pytest.raises(Exception, match="no data encryption key"):
        validate_hitl_configuration()
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", base64.b64encode(b"x" * 32).decode())
    assert validate_hitl_configuration()["risk_mode"] == "enforce"


def test_enforced_unified_api_requires_cursor_signing_key(monkeypatch):
    monkeypatch.setenv("HITL_RISK_MODE", "enforce")
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "1")
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "1")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", base64.b64encode(b"x" * 32).decode())
    with pytest.raises(RuntimeError, match="HITL_CURSOR_SIGNING_KEY"):
        validate_hitl_configuration()


def test_feedback_and_promotion_fail_closed_without_shared_evolution(monkeypatch):
    monkeypatch.setenv("HITL_FEEDBACK_LEARNING_ENABLED", "1")
    with pytest.raises(RuntimeError, match="shared evolution"):
        validate_hitl_configuration()
    monkeypatch.setenv("AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED", "1")
    monkeypatch.setenv("AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED", "1")
    monkeypatch.setenv("HITL_KNOWLEDGE_PROMOTION_ENABLED", "1")
    with pytest.raises(RuntimeError, match="governed shared evolution"):
        validate_hitl_configuration()
