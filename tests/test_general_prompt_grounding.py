from pathlib import Path

from agents.general_agent import GeneralAgent
from agents.prompt_registry import PromptRegistry


def test_general_prompt_latest_is_grounded_v1_1_1(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PROMPT_VERSION", "latest")
    registry = PromptRegistry(prompts_dir="config/prompts", strict=False)

    selection = registry.resolve("general")

    assert selection.version == "1.1.1"
    assert "只回答用户要求的字段" in selection.template
    assert "不能要求两个字段位于同一行" in selection.template
    assert "不同 structure_scope 也不能成为拒答理由" in selection.template
    assert "关系两端的具体值" in selection.template
    assert "无法确定唯一状态" in selection.template


def test_builtin_general_prompt_has_same_grounding_contract(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PROMPT_VERSION", "latest")
    registry = PromptRegistry(prompts_dir=str(tmp_path / "missing"), strict=False)

    selection = registry.resolve("general")

    assert selection.version == "1.1.1"
    assert "chunk/block/paragraph/row 只是存储边界" in selection.template
    assert "未询问的状态" in GeneralAgent.system_prompt
    assert "不要讨论 chunk、block、行号、scope" in GeneralAgent.system_prompt
