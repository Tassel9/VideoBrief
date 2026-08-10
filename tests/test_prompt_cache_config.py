import pytest

from core.prompt_cache import apply_openai_prompt_cache_params, anthropic_cache_control_from_env


CACHE_ENVS = (
    "PROMPT_CACHE_ENABLED",
    "OPENAI_PROMPT_CACHE_PROVIDER",
    "OPENAI_PROMPT_CACHE_SUPPORTED",
    "OPENAI_PROMPT_CACHE_ALLOW_COMPATIBLE",
    "OPENAI_PROMPT_CACHE_RETENTION",
    "OPENAI_PROMPT_CACHE_KEY_MODE",
    "ANTHROPIC_PROMPT_CACHE_ENABLED",
    "ANTHROPIC_PROMPT_CACHE_MODE",
    "ANTHROPIC_PROMPT_CACHE_TTL",
)


@pytest.fixture(autouse=True)
def clear_prompt_cache_env(monkeypatch):
    for name in CACHE_ENVS:
        monkeypatch.delenv(name, raising=False)


def test_openai_prompt_cache_params_default_to_no_injection():
    payload = {}

    apply_openai_prompt_cache_params(
        payload,
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        extra={},
        default_params={},
    )

    assert payload == {}


def test_openai_prompt_cache_params_inject_only_for_official_provider(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "1")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_RETENTION", "in_memory")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_KEY_MODE", "tenant_agent")
    payload = {}

    apply_openai_prompt_cache_params(
        payload,
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        extra={
            "prompt_cache_agent_type": "general",
            "prompt_cache_tenant_id": "tenant-secret-123",
            "prompt_cache_user_id": "user-secret-456",
            "prompt_cache_conv_id": "conv-secret-789",
        },
        default_params={},
    )

    assert payload["prompt_cache_retention"] == "in_memory"
    assert payload["prompt_cache_key"].startswith("pc:")
    assert "tenant-secret-123" not in payload["prompt_cache_key"]
    assert "user-secret-456" not in payload["prompt_cache_key"]


def test_openai_compatible_provider_is_not_injected_by_default(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "1")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_RETENTION", "in_memory")
    payload = {}

    apply_openai_prompt_cache_params(
        payload,
        model="deepseek-chat",
        base_url="https://api.deepseek.com/v1",
        extra={"prompt_cache_agent_type": "general"},
        default_params={},
    )

    assert payload == {}


def test_openai_compatible_provider_can_be_explicitly_enabled(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "1")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_ALLOW_COMPATIBLE", "true")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_RETENTION", "24h")
    payload = {}

    apply_openai_prompt_cache_params(
        payload,
        model="gpt-compatible",
        base_url="https://gateway.example.test/v1",
        extra={},
        default_params={},
    )

    assert payload["prompt_cache_retention"] == "24h"


def test_invalid_openai_retention_raises(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "1")
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_RETENTION", "forever")

    with pytest.raises(ValueError):
        apply_openai_prompt_cache_params(
            {},
            model="gpt-4o",
            base_url="https://api.openai.com/v1",
            extra={},
            default_params={},
        )


def test_anthropic_cache_control_defaults_disabled():
    assert anthropic_cache_control_from_env() is None


def test_anthropic_cache_control_auto_modes(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_PROMPT_CACHE_ENABLED", "1")

    assert anthropic_cache_control_from_env() == {"type": "ephemeral"}

    monkeypatch.setenv("ANTHROPIC_PROMPT_CACHE_TTL", "1h")
    assert anthropic_cache_control_from_env() == {"type": "ephemeral", "ttl": "1h"}


def test_anthropic_system_explicit_mode_fails_closed(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_PROMPT_CACHE_ENABLED", "1")
    monkeypatch.setenv("ANTHROPIC_PROMPT_CACHE_MODE", "system_explicit")

    with pytest.raises(ValueError):
        anthropic_cache_control_from_env()
