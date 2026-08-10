"""Apply skill customization changes to api/main.py directly on disk."""
import pathlib
import re

path = pathlib.Path(__file__).resolve().parent.parent / "api" / "main.py"
content = path.read_text("utf-8")

# === 1. Add _PROJECT_ROOT after "from pathlib import Path" ===
content = content.replace(
    'from pathlib import Path\nimport sys',
    'from pathlib import Path\n\n# Phase 0 (R-SC01): 项目根目录（api/main.py 位于 api/ 子目录下）\n_PROJECT_ROOT = Path(__file__).resolve().parent.parent\nimport sys'
)
print("Step 1: _PROJECT_ROOT added")

# === 2. Replace SkillUpdateInput with extended version + new models ===
old = 'class SkillUpdateInput(BaseModel):\n    """Skill 启用/禁用更新输入。"""\n    enabled: bool'
new = '''class SkillUpdateInput(BaseModel):
    """Skill 更新输入（PATCH 语义）。

    Phase 1 (R-SC02): enabled 字段持久化到 skill_config.json。
    Phase 2 (R-SC05): 扩展支持更新 frontmatter + body 内容。
    """
    display_name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    skill_body: str | None = None
    allowed_tools: list[str] | None = None
    allowed_agents: list[str] | None = None
    category: str | None = None
    tags: list[str] | None = None
    enabled: bool | None = None


class SkillCreateInput(BaseModel):
    """Phase 2 (R-SC03): 创建自定义 Skill 的输入。"""
    name: str = Field(..., pattern=r"^[A-Za-z0-9_]+$")
    display_name: str = ""
    description: str = Field(..., min_length=1)
    when_to_use: str = Field(..., min_length=1)
    skill_body: str = ""
    allowed_tools: list[str] = []
    allowed_agents: list[str] = []
    category: str = ""
    tags: list[str] = []


class SkillContentTooLargeError(ValueError):
    """Skill 内容超过 MAX_SKILL_CONTENT_CHARS 上限。"""


def _default_skill_body(name: str) -> str:
    """生成 SKILL.md body 模板（对标 Codex init_skill.py）。"""
    return f"""# {name} Skill

[TODO: 填写此 Skill 的具体操作步骤和注意事项]

## 使用方式

1. [TODO: 步骤 1]
2. [TODO: 步骤 2]

## 注意事项

- [TODO: 注意事项 1]
"""


def _build_skill_md(frontmatter: dict, body: str) -> str:
    """构建完整的 SKILL.md 内容，使用 flow-style 列表格式。"""
    import yaml

    def _list_representer(dumper, data):
        if len(data) <= 5:
            return dumper.represent_sequence(
                "tag:yaml.org,2002:seq", data, flow_style=True
            )
        return dumper.represent_sequence(
            "tag:yaml.org,2002:seq", data, flow_style=False
        )

    yaml.add_representer(list, _list_representer)
    try:
        yaml_str = yaml.dump(
            frontmatter,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        )
    finally:
        yaml.add_representer(list, yaml.Dumper.represent_list)

    return f"---\n{yaml_str}---\n\n{body}"


def _update_skill_md(skill, payload) -> None:
    """更新 SKILL.md 文件的 frontmatter 和 body。"""
    from agents.skill_scanner import _parse_frontmatter, max_skill_content_chars

    skill_path = skill.dir / "SKILL.md"
    raw = skill_path.read_text(encoding="utf-8")
    frontmatter, _existing_body = _parse_frontmatter(raw)

    if payload.display_name is not None:
        frontmatter["display_name"] = payload.display_name
    if payload.description is not None:
        frontmatter["description"] = payload.description
    if payload.when_to_use is not None:
        frontmatter["when_to_use"] = payload.when_to_use
    if payload.allowed_tools is not None:
        frontmatter["allowed_tools"] = payload.allowed_tools
    if payload.allowed_agents is not None:
        frontmatter["allowed_agents"] = payload.allowed_agents
    if payload.category is not None:
        frontmatter["category"] = payload.category
    if payload.tags is not None:
        frontmatter["tags"] = payload.tags

    new_body = payload.skill_body if payload.skill_body is not None else _existing_body
    new_content = _build_skill_md(frontmatter, new_body)

    if len(new_content) > max_skill_content_chars():
        raise SkillContentTooLargeError(
            f"SKILL.md exceeds MAX_SKILL_CONTENT_CHARS ({len(new_content)} chars)"
        )
    skill_path.write_text(new_content, encoding="utf-8")'''

content = content.replace(old, new)
print("Step 2: SkillUpdateInput extended + new models added")

# === 3. Add data/skills/ dir creation in startup ===
old_startup = '''    if skill_loading_enabled():
        scan_skills()
        _tool_manager.register(Tool('''
new_startup = '''    if skill_loading_enabled():
        scan_skills()
        # Phase 0 (R-SC01): 确保自定义 Skill 目录存在
        try:
            _custom_skills_dir = _PROJECT_ROOT / "data" / "skills"
            _custom_skills_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _tool_manager.register(Tool('''
content = content.replace(old_startup, new_startup)
print("Step 3: data/skills/ dir creation added")

# === 4. Replace PUT /skills/{name} and add POST/DELETE ===
old_put = '''@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, body: SkillUpdateInput):
    """启用或禁用某个 Skill（需要管理员权限）。
    
    当前实现：通过环境变量或配置文件控制 Skill 的启用状态。
    返回更新后的 Skill 元数据。
    """
    from agents.skill_scanner import SKILL_REGISTRY, get_skill
    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")
    # 将启用状态存储到 Skill 的 extra 字段中
    skill.extra["enabled"] = body.enabled
    return {
        "name": skill.name,
        "display_name": skill.display_name,
        "enabled": body.enabled,
        "description": skill.description,
    }'''

new_routes = '''# ── Skill 管理 API ─────────────────────────────────────────────────────────

@app.post("/skills", tags=["AI Skills"], status_code=201, dependencies=[Depends(require_admin)])
async def create_skill(payload: SkillCreateInput):
    """Phase 2 (R-SC03): 创建自定义 Skill。"""
    from agents.skill_scanner import SKILL_REGISTRY, reload_skills, skill_customization_enabled, _NAME_RE

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    if not _NAME_RE.fullmatch(payload.name):
        raise HTTPException(422, f"Invalid skill name: {payload.name}")

    if payload.name in SKILL_REGISTRY:
        existing = SKILL_REGISTRY[payload.name]
        if existing.is_builtin:
            raise HTTPException(409, f"Name conflicts with builtin skill: {payload.name}")
        raise HTTPException(409, f"Skill already exists: {payload.name}")

    import yaml
    skill_body_text = payload.skill_body.strip() if payload.skill_body else _default_skill_body(payload.name)
    frontmatter = {
        "name": payload.name,
        "display_name": payload.display_name or payload.name,
        "description": payload.description,
        "when_to_use": payload.when_to_use,
        "allowed_tools": payload.allowed_tools,
        "allowed_agents": payload.allowed_agents,
        "category": payload.category or "custom",
        "tags": payload.tags,
        "user_invocable": True,
    }
    skill_md = _build_skill_md(frontmatter, skill_body_text)

    skill_dir = _PROJECT_ROOT / "data" / "skills" / payload.name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

    reload_skills()

    entry = SKILL_REGISTRY.get(payload.name)
    if entry is None:
        raise HTTPException(500, "Skill created but failed to reload registry")

    return entry.to_metadata()


@app.delete("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def delete_skill(name: str):
    """Phase 2 (R-SC04): 删除自定义 Skill（内置 Skill 不可删）。"""
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")
    if skill.is_builtin:
        raise HTTPException(403, "Cannot delete builtin skill")

    import shutil
    skill_dir = skill.dir
    custom_skills_root = _PROJECT_ROOT / "data" / "skills"
    if skill_dir and skill_dir.exists():
        try:
            skill_dir.resolve().relative_to(custom_skills_root.resolve())
        except ValueError:
            raise HTTPException(500, "Skill directory is outside custom skills root")
        shutil.rmtree(skill_dir)

    from agents.skill_config import remove_skill_config
    remove_skill_config(name)

    reload_skills()

    return {"deleted": name}


@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, payload: SkillUpdateInput):
    """Phase 1/2: 启用/禁用或更新 Skill 内容。

    对内置 Skill 只允许更新 enabled 状态。
    对自定义 Skill 允许更新 frontmatter + body 内容。
    """
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled
    from agents.skill_config import set_skill_enabled

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")

    if payload.enabled is not None:
        skill.extra["enabled"] = payload.enabled
        set_skill_enabled(name, payload.enabled)

    has_content_update = any([
        payload.display_name is not None,
        payload.description is not None,
        payload.when_to_use is not None,
        payload.skill_body is not None,
        payload.allowed_tools is not None,
        payload.allowed_agents is not None,
        payload.category is not None,
        payload.tags is not None,
    ])

    if has_content_update:
        if skill.is_builtin:
            raise HTTPException(403, "Cannot modify content of builtin skill")
        if not skill_customization_enabled():
            raise HTTPException(503, "Skill customization is disabled")
        try:
            _update_skill_md(skill, payload)
        except SkillContentTooLargeError as ex:
            raise HTTPException(422, str(ex))
        reload_skills()
        skill = get_skill(name)

    return {
        "name": skill.name,
        "display_name": skill.display_name,
        "enabled": skill.extra.get("enabled", True),
        "description": skill.description,
        "is_builtin": skill.is_builtin,
    }'''

content = content.replace(old_put, new_routes)
print("Step 4: Skill CRUD routes added")

# === Save ===
path.write_text(content, "utf-8")
print(f"Done! Written {len(content)} bytes to {path}")

# Verify
verify = path.read_text("utf-8")
for c in ['_PROJECT_ROOT', 'SkillCreateInput', 'create_skill', 'delete_skill', 'SkillContentTooLargeError']:
    print(f"  Verify {c}: {'OK' if c in verify else 'MISSING'}")