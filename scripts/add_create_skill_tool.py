"""Add create_skill MCP tool handler to api/main.py (direct disk write)."""
import pathlib, re

p = pathlib.Path(__file__).resolve().parent.parent / "api" / "main.py"
c = p.read_text("utf-8")

# Target: insert create_skill tool registration after load_skill registration
target = '''        logger.info("Skill Loading 已启用，load_skill 已注册")'''

replacement = '''        # Phase 2: 注册 create_skill 工具，让 AI 能直接创建自定义 Skill
        async def _create_skill_handler(params, context):
            from agents.skill_scanner import SKILL_REGISTRY, reload_skills, _NAME_RE
            name = str(params.get("name") or "").strip()
            description = str(params.get("description") or "").strip()
            when_to_use = str(params.get("when_to_use") or "").strip()
            if not name or not _NAME_RE.fullmatch(name):
                raise ValueError(f"Invalid skill name: {name}")
            if not description or not when_to_use:
                raise ValueError("description and when_to_use are required")
            if name in SKILL_REGISTRY:
                raise ValueError(f"Skill already exists: {name}")
            skill_body = str(params.get("skill_body") or "").strip()
            if not skill_body:
                skill_body = _default_skill_body(name)
            frontmatter = {
                "name": name,
                "display_name": str(params.get("display_name") or name),
                "description": description,
                "when_to_use": when_to_use,
                "allowed_tools": params.get("allowed_tools") or [],
                "allowed_agents": params.get("allowed_agents") or ["general"],
                "category": str(params.get("category") or "custom"),
                "tags": params.get("tags") or [],
                "user_invocable": True,
            }
            skill_md = _build_skill_md(frontmatter, skill_body)
            skill_dir = _PROJECT_ROOT / "data" / "skills" / name
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")
            reload_skills()
            entry = SKILL_REGISTRY.get(name)
            if entry is None:
                raise RuntimeError("Skill created but failed to reload registry")
            return entry.to_metadata()

        _tool_manager.register(Tool(
            name="create_skill",
            description="创建自定义 Skill。写入 data/skills/{name}/SKILL.md 并刷新 registry。",
            category="skill_meta",
            tags=["skill", "meta", "write"],
            handler=_create_skill_handler,
            schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill 名称"},
                    "description": {"type": "string", "description": "描述"},
                    "when_to_use": {"type": "string", "description": "触发条件"},
                    "display_name": {"type": "string", "description": "显示名称"},
                    "skill_body": {"type": "string", "description": "SKILL.md body"},
                    "allowed_tools": {"type": "array", "items": {"type": "string"}},
                    "allowed_agents": {"type": "array", "items": {"type": "string"}},
                    "category": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "description", "when_to_use"],
            },
            output_schema={"type": "object"},
            cache_ttl=0.0,
        ))
        logger.info("Skill Loading 已启用，load_skill / create_skill 已注册")'''

if target in c:
    c = c.replace(target, replacement)
    p.write_text(c, "utf-8")
    print("OK: create_skill handler added")
    # Verify on disk
    c2 = p.read_text("utf-8")
    if "_create_skill_handler" in c2:
        print("VERIFY: handler exists on disk")
    else:
        print("ERROR: handler not on disk!")
else:
    print("ERROR: target string not found")
    # Try alternate target
    if 'load_skill 已注册' in c:
        print("Found 'load_skill 已注册' - trying alternate")
        c = c.replace('load_skill 已注册', 'load_skill / create_skill 已注册')
        p.write_text(c, "utf-8")