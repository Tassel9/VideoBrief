from dataclasses import dataclass

from agents.hitl.risk_engine import RiskEngine
from agents.hitl.types import RiskAction


@dataclass
class Manifest:
    read_write: str = "write"
    reversibility: str = "irreversible"
    data_classification: str = "public"
    default_resource_tier: str = "dev"
    affected_resource_count_param: str = "count"
    requires_approval: bool = False


def test_shadow_is_deterministic_and_does_not_interrupt():
    engine = RiskEngine(mode="shadow")
    first = engine.evaluate(
        Manifest(),
        {"count": 50, "environment": "dev"},
        {"trusted_risk_context": {"environment": "production", "data_classification": "restricted"}},
    )
    second = engine.evaluate(
        Manifest(),
        {"environment": "dev", "count": 50},
        {"trusted_risk_context": {"data_classification": "restricted", "environment": "production"}},
    )
    assert first.snapshot == second.snapshot
    assert first.snapshot.action in {RiskAction.REQUIRE_APPROVAL, RiskAction.DENY}
    assert first.should_interrupt is False


def test_client_environment_cannot_lower_trusted_risk():
    engine = RiskEngine(mode="enforce")
    high = engine.evaluate(
        Manifest(),
        {"environment": "dev", "count": 1},
        {"trusted_risk_context": {"environment": "production", "data_classification": "restricted"}},
    )
    assert high.snapshot.breakdown["scope"] >= 0.85
    assert high.snapshot.breakdown["data"] == 1.0


def test_bad_reload_retains_last_known_good(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text(
        "version: '1'\nweights: {operation: 1, data: 1, scope: 1, uncertainty: 1}\n"
        "thresholds: {approval: 0.5, deny: 0.9}\nunknown_signal: 0.7\n",
        encoding="utf-8",
    )
    engine = RiskEngine(str(path), mode="shadow")
    old_hash = engine.policy_hash
    path.write_text("weights: invalid", encoding="utf-8")
    assert engine.reload() is False
    assert engine.policy_hash == old_hash
