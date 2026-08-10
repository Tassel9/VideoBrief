from __future__ import annotations

from pathlib import Path

import pytest

from agents import skill_scanner


def _write_skill(root: Path, name: str, body: str | None = None, **frontmatter) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "name": name,
        "display_name": name,
        "description": f"{name} description",
        "when_to_use": f"use {name}",
        **frontmatter,
    }
    yaml_lines = ["---"]
    for key, value in data.items():
        if isinstance(value, list):
            items = ", ".join(f'"{item}"' for item in value)
            yaml_lines.append(f"{key}: [{items}]")
        elif isinstance(value, bool):
            yaml_lines.append(f"{key}: {'true' if value else 'false'}")
        else:
            yaml_lines.append(f"{key}: {value}")
    yaml_lines.append("---")
    yaml_lines.append(body or f"# {name}\n\nUse this skill.")
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(yaml_lines), encoding="utf-8")
    return path


def teardown_function():
    skill_scanner.SKILL_REGISTRY.clear()


def test_scan_skills_parses_frontmatter_and_aliases(tmp_path):
    _write_skill(
        tmp_path,
        "doc_summarize",
        **{
            "allowed-tools": ["doc_summarize"],
            "allowed-agents": ["general", "technical"],
            "user-invocable": True,
            "paths": ["**/*.pdf"],
        },
    )

    registry = skill_scanner.scan_skills(tmp_path)

    entry = registry["doc_summarize"]
    assert entry.name == "doc_summarize"
    assert entry.allowed_tools == ["doc_summarize"]
    assert entry.allowed_agents == ["general", "technical"]
    assert entry.user_invocable is True
    assert entry.paths == ["**/*.pdf"]


def test_scan_skips_invalid_and_duplicate_names(tmp_path):
    _write_skill(tmp_path, "doc_search")
    invalid = tmp_path / "bad-name"
    invalid.mkdir()
    invalid.joinpath("SKILL.md").write_text(
        "---\nname: bad-name\ndescription: invalid\nwhen_to_use: invalid\n---\n# invalid",
        encoding="utf-8",
    )
    duplicate = tmp_path / "duplicate"
    duplicate.mkdir()
    duplicate.joinpath("SKILL.md").write_text(
        "---\nname: doc_search\ndescription: duplicate\nwhen_to_use: duplicate\n---\n# duplicate",
        encoding="utf-8",
    )

    registry = skill_scanner.scan_skills(tmp_path)

    assert set(registry) == {"doc_search"}
    assert registry["doc_search"].dir == tmp_path / "doc_search"


def test_rescan_replaces_old_registry(tmp_path):
    _write_skill(tmp_path, "doc_search")
    skill_scanner.scan_skills(tmp_path)
    assert "doc_search" in skill_scanner.SKILL_REGISTRY

    for child in tmp_path.iterdir():
        for item in child.iterdir():
            item.unlink()
        child.rmdir()
    _write_skill(tmp_path, "doc_keywords")
    skill_scanner.scan_skills(tmp_path)

    assert set(skill_scanner.SKILL_REGISTRY) == {"doc_keywords"}


def test_catalog_filters_by_agent_tools_and_paths(tmp_path):
    _write_skill(
        tmp_path,
        "doc_summarize",
        allowed_tools=["doc_summarize"],
        allowed_agents=["general", "technical"],
        paths=["**/*.pdf"],
    )
    _write_skill(
        tmp_path,
        "doc_proofread",
        allowed_tools=["doc_proofread"],
        allowed_agents=["review"],
        paths=["**/*.docx"],
    )
    skill_scanner.scan_skills(tmp_path)

    general_catalog = skill_scanner.list_skill_catalog(
        agent_type="general",
        available_tools=["load_skill", "doc_summarize"],
        current_paths=["brief.pdf"],
    )
    assert "doc_summarize" in general_catalog
    assert "doc_proofread" not in general_catalog

    review_catalog = skill_scanner.list_skill_catalog(
        agent_type="review",
        available_tools=["load_skill", "doc_proofread"],
        current_paths=["brief.docx"],
    )
    assert "doc_proofread" in review_catalog
    assert "doc_summarize" not in review_catalog


def test_load_skill_rejects_paths_and_unavailable_skill(tmp_path):
    _write_skill(
        tmp_path,
        "doc_proofread",
        allowed_tools=["doc_proofread"],
        allowed_agents=["review"],
    )
    skill_scanner.scan_skills(tmp_path)

    with pytest.raises(ValueError):
        skill_scanner.load_skill("../doc_proofread")
    with pytest.raises(ValueError):
        skill_scanner.load_skill(
            "doc_proofread",
            agent_type="general",
            available_tools=["load_skill", "doc_summarize"],
        )
    assert "# doc_proofread" in skill_scanner.load_skill(
        "doc_proofread",
        agent_type="review",
        available_tools=["load_skill", "doc_proofread"],
    )


def test_oversized_skill_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_SKILL_CONTENT_CHARS", "120")
    _write_skill(tmp_path, "doc_search", body="# doc_search\n" + "x" * 200)

    registry = skill_scanner.scan_skills(tmp_path)

    assert registry == {}
