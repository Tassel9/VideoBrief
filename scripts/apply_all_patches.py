"""One-shot patch: apply ALL skill customization changes to api/main.py.

Reads from git HEAD, applies all modifications, verifies syntax.
"""
import pathlib, re, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET = ROOT / "api" / "main.py"

# Get clean HEAD version
print("Fetching git HEAD version...")
result = subprocess.run(
    ["git", "show", "HEAD:api/main.py"],
    capture_output=True, cwd=str(ROOT)
)
if result.returncode != 0:
    print(f"ERROR: git show failed: {result.stderr.decode()}")
    sys.exit(1)
content = result.stdout.decode("utf-8")
print(f"Base: {len(content)} chars")

# === Patch 1: Add _PROJECT_ROOT ===
content = content.replace(
    'from pathlib import Path\nimport sys',
    'from pathlib import Path\n\n# Phase 0 (R-SC01): 项目根目录\n_PROJECT_ROOT = Path(__file__).resolve().parent.parent\nimport sys'
)
print("Patch 1: _PROJECT_ROOT added")

# === Patch 2: Extend SkillUpdateInput + add new models ===
old_skill = '''class SkillUpdateInput(BaseModel):
    """Skill 启用/禁用更新输入。"""
    enabled: bool'''

new_skill = '''class SkillUpdateInput(BaseModel):
    """Skill 更新输入（PATCH 语义）。"""
    display_name: Optional[str] = None
    description: Optional[str] = None
    when_to_use: Optional[str] = None
    skill_body: Optional[str] = None
    allowed_tools: Optional[list[str]] = None
    allowed_agents: Optional[list[str]] = None
    category: Optional[str] = None
    tags: Optional[list[str]] = None
    enabled: Optional[bool] = None


class SkillCreateInput(BaseModel):
    """Phase 2 (R-SC03): 创建自定义 Skill。"""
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
    """Skill 内容超过上限。"""


def _default_skill_body(name: str) -> str:
    return f"""# {name} Skill\\n\\n[TODO: 填写此 Skill 的具体操作步骤和注意事项]\\n\\n## 使用方式\\n\\n1. [TODO: 步骤 1]\\n2. [TODO: 步骤 2]\\n\\n## 注意事项\\n\\n- [TODO: 注意事项 1]\\n"""


def _build_skill_md(frontmatter: dict, body: str) -> str:
    import yaml
    def _list_representer(dumper, data):
        if len(data) <= 5:
            return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)
        return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=False)
    yaml.add_representer(list, _list_representer)
    try:
        yaml_str = yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False, sort_keys=False)
    finally:
        yaml.add_representer(list, yaml.Dumper.represent_list)
    return f"---\\n{yaml_str}---\\n\\n{body}"


def _update_skill_md(skill, payload) -> None:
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
        raise SkillContentTooLargeError(f"SKILL.md exceeds limit ({len(new_content)} chars)")
    skill_path.write_text(new_content, encoding="utf-8")'''

content = content.replace(old_skill, new_skill)
print("Patch 2: SkillUpdateInput extended + models added")

# === Patch 3: Add data/skills dir creation in startup ===
old_startup = '''    if skill_loading_enabled():
        scan_skills()
        _tool_manager.register(Tool('''
new_startup = '''    if skill_loading_enabled():
        scan_skills()
        try:
            (_PROJECT_ROOT / "data" / "skills").mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _tool_manager.register(Tool('''
content = content.replace(old_startup, new_startup)
print("Patch 3: data/skills dir creation added")

# === Patch 4: Replace PUT /skills/{name} + add POST/DELETE + create_skill tool ===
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

new_routes = '''# ── Skill 管理 API ─────────────────────────────────────────────────

@app.post("/skills", tags=["AI Skills"], status_code=201, dependencies=[Depends(require_admin)])
async def create_skill(payload: SkillCreateInput):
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
    skill_body_text = payload.skill_body.strip() if payload.skill_body else _default_skill_body(payload.name)
    frontmatter = {
        "name": payload.name, "display_name": payload.display_name or payload.name,
        "description": payload.description, "when_to_use": payload.when_to_use,
        "allowed_tools": payload.allowed_tools, "allowed_agents": payload.allowed_agents,
        "category": payload.category or "custom", "tags": payload.tags, "user_invocable": True,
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
    custom_root = _PROJECT_ROOT / "data" / "skills"
    if skill_dir and skill_dir.exists():
        try:
            skill_dir.resolve().relative_to(custom_root.resolve())
        except ValueError:
            raise HTTPException(500, "Skill directory is outside custom skills root")
        shutil.rmtree(skill_dir)
    from agents.skill_config import remove_skill_config
    remove_skill_config(name)
    reload_skills()
    return {"deleted": name}


@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, payload: SkillUpdateInput):
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled
    from agents.skill_config import set_skill_enabled
    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")
    if payload.enabled is not None:
        skill.extra["enabled"] = payload.enabled
        set_skill_enabled(name, payload.enabled)
    has_content = any([
        payload.display_name is not None, payload.description is not None,
        payload.when_to_use is not None, payload.skill_body is not None,
        payload.allowed_tools is not None, payload.allowed_agents is not None,
        payload.category is not None, payload.tags is not None,
    ])
    if has_content:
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
        "name": skill.name, "display_name": skill.display_name,
        "enabled": skill.extra.get("enabled", True), "description": skill.description,
        "is_builtin": skill.is_builtin,
    }'''

content = content.replace(old_put, new_routes)
print("Patch 4: Skill CRUD routes added")

# === Patch 5: Add create_skill MCP tool registration ===
old_load_skill_log = '        logger.info("Skill Loading 已启用，load_skill 已注册")'
new_load_skill_log = '''        async def _create_skill_handler(params, context):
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
                "name": name, "display_name": str(params.get("display_name") or name),
                "description": description, "when_to_use": when_to_use,
                "allowed_tools": params.get("allowed_tools") or [],
                "allowed_agents": params.get("allowed_agents") or ["general"],
                "category": str(params.get("category") or "custom"),
                "tags": params.get("tags") or [], "user_invocable": True,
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
            description="创建自定义 Skill（操作指引），不是文档！用户要求创建 Skill/技能时用此工具。禁止用 write_document/export_document 代替。",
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
                    "category": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "description", "when_to_use"],
            },
            output_schema={"type": "object"}, cache_ttl=0.0,
        ))
        logger.info("Skill Loading 已启用，load_skill / create_skill 已注册")'''

content = content.replace(old_load_skill_log, new_load_skill_log)
print("Patch 5: create_skill MCP tool registered")

# Write to disk
TARGET.write_text(content, "utf-8")
print(f"Written {len(content)} chars to {TARGET}")

# Verify syntax
import py_compile
try:
    py_compile.compile(str(TARGET), doraise=True)
    print("SYNTAX: PASSED")
except py_compile.PyCompileError as e:
    print(f"SYNTAX ERROR: {e}")
    sys.exit(1)

# Verify key markers
verify = TARGET.read_text("utf-8")
for marker in ["_PROJECT_ROOT", "SkillCreateInput", "create_skill", "delete_skill", "_create_skill_handler", "不是文档"]:
    print(f"  {marker}: {'OK' if marker in verify else 'MISSING'}")