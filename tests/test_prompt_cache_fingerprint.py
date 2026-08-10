import hashlib
import json

from core.prompt_cache import prompt_fingerprint


def test_prompt_fingerprint_hashes_prompt_without_raw_text():
    stable_prefix = "system prompt with private implementation detail"
    rendered_prompt = stable_prefix + "\n\ncurrent user request"

    fingerprint = prompt_fingerprint(
        provider="openai",
        model="gpt-4o",
        agent_type="general",
        stable_prefix=stable_prefix,
        rendered_prompt=rendered_prompt,
        tools=[{"name": "doc_search", "description": "search docs"}],
        dynamic_flags={"scratchpad": False},
    )

    serialized = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True)
    assert fingerprint["stable_prefix_sha256"] == hashlib.sha256(stable_prefix.encode("utf-8")).hexdigest()
    assert fingerprint["rendered_prompt_sha256"] == hashlib.sha256(rendered_prompt.encode("utf-8")).hexdigest()
    assert stable_prefix not in serialized
    assert rendered_prompt not in serialized
    assert "current user request" not in serialized


def test_prompt_fingerprint_changes_when_stable_prefix_changes():
    base = prompt_fingerprint(
        provider="openai",
        model="gpt-4o",
        agent_type="general",
        stable_prefix="base",
        rendered_prompt="base\nquestion",
    )
    changed = prompt_fingerprint(
        provider="openai",
        model="gpt-4o",
        agent_type="general",
        stable_prefix="base plus tool schema",
        rendered_prompt="base plus tool schema\nquestion",
    )

    assert base["stable_prefix_sha256"] != changed["stable_prefix_sha256"]
    assert base["rendered_prompt_sha256"] != changed["rendered_prompt_sha256"]
