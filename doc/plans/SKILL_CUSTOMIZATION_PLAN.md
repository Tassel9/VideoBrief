# DocFlow Skill 自定义 — 实施方案

日期：2026-06-15

> 文档定位：把 `../requirements/SKILL_CUSTOMIZATION_REQUIREMENT.md` 中 R-SC01~R-SC08 落到当前仓库的具体改动、顺序和测试。
> 对标参考：OpenAI Codex CLI 的 Skill 系统（多根目录发现、config.toml 持久化、skill-creator 内置 skill、Agent 驱动创建/编辑）。
> 关键原则：对标 Codex，不做 GUI 表单编辑器；Skill 内容由 Agent 通过文件工具创建和维护；前端只做 enable/disable/delete 管理。

---

## 1. 实施总览

```text
Phase 0（P0 前置）: 多根目录发现 + is_builtin
  ├─ 0.1 扩展 SkillEntry 增加 is_builtin 字段
  ├─ 0.2 scan_skills() 扫描 skills/ + data/skills/ 双根目录
  ├─ 0.3 同名冲突处理：内置优先，自定义跳过
  ├─ 0.4 list_skill_metadata() 输出 is_builtin
  └─ 0.5 SKILL_CUSTOMIZATION_ENABLED kill switch

Phase 1（P0）: 启用/禁用持久化
  ├─ 1.1 新增 data/skills/skill_config.json 持久化文件
  ├─ 1.2 启动时加载持久化配置
  ├─ 1.3 PUT /skills/{name} 写入持久化
  ├─ 1.4 merge 持久化状态到 registry 输出
  └─ 1.5 回归测试：重启后状态不丢失

Phase 2（P1）: Skill CRUD API
  ├─ 2.1 POST /skills — 创建自定义 Skill
  ├─ 2.2 DELETE /skills/{name} — 删除自定义 Skill（内置不可删）
  ├─ 2.3 PUT /skills/{name} 扩展 — 支持更新 frontmatter + body
  ├─ 2.4 registry 增量刷新机制
  └─ 2.5 API 测试 + 权限测试

Phase 3（P2）: 内置 skill_creator
  ├─ 3.1 创建 skills/skill_creator/SKILL.md
  ├─ 3.2 编写创建指导内容（对标 Codex skill-creator）
  └─ 3.3 验证 skill_creator 被 Agent 正确触发

Phase 4（P2）: 前端 Skill 管理增强
  ├─ 4.1 ConfigPanel 区分内置 / 自定义 Skill
  ├─ 4.2 自定义 Skill 增加删除按钮
  ├─ 4.3 新增"创建 Skill"入口
  └─ 4.4 创建/删除后即时刷新

上线控制（P0，贯穿 Phase 0-4）:
  ├─ SKILL_CUSTOMIZATION_ENABLED kill switch
  ├─ 启动日志 + 审计
  └─ 回退路径验证
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 未开始 | 尚未实施 |
| 进行中 | 代码编写中 |
| 已完成 | 代码、测试、文档到位，通过验收 |
| 阻塞 | 依赖未满足 |
| 暂缓 | 主动推迟 |

### 2.1 当前状态（2026-06-15）

| Phase | 编号 | 需求 | 状态 | 备注 |
|---|---|---|---|---|
| Phase 0 | R-SC01 | 多根目录发现 | 已完成 | `skill_scanner.py`: is_builtin, 双根目录扫描, skill_customization_enabled |
| Phase 1 | R-SC02 | 启用/禁用持久化 | 已完成 | `skill_config.py`: JSON 持久化, 线程安全 |
| Phase 2 | R-SC03 | 创建 API | 已完成 | `POST /skills`, SkillCreateInput |
| Phase 2 | R-SC04 | 删除 API | 已完成 | `DELETE /skills/{name}`, 路径安全校验 |
| Phase 2 | R-SC05 | 更新 API | 已完成 | 扩展 `PUT /skills/{name}`, _update_skill_md |
| Phase 3 | R-SC07 | skill_creator | 已完成 | `skills/skill_creator/SKILL.md` |
| Phase 4 | R-SC06 | 前端管理增强 | 已完成 | ConfigPanel: 内置标签, 删除按钮, 创建对话框 |
| 横切 | R-SC08 | 上线控制和回退 | 已完成 | `SKILL_CUSTOMIZATION_ENABLED`, docker-compose volume |

---

## 3. Phase 0：多根目录发现 + is_builtin

### 3.0 目标

在不破坏现有 `skills/` 扫描逻辑的前提下，新增 `data/skills/` 扫描，合并进统一 registry。

### 3.1 改动清单

#### 3.1.1 `agents/skill_scanner.py`

**a) `SkillEntry` 增加 `is_builtin` 字段**

```python
@dataclass
class SkillEntry:
    # ... 现有字段 ...
    is_builtin: bool = True  # 新增：内置 Skill 为 True，自定义为 False
```

**b) `scan_skills()` 扩展为多根目录扫描**

```python
def scan_skills(skills_dir: str | Path | None = None) -> dict[str, SkillEntry]:
    """扫描内置 skills/ 和自定义 data/skills/ 双根目录。"""
    new_registry: dict[str, SkillEntry] = {}

    # 1. 始终扫描内置 Skill
    builtin_entries = _scan_single_root(SKILLS_DIR, is_builtin=True)
    new_registry.update(builtin_entries)

    # 2. 仅在启用自定义 Skill 时扫描 data/skills/
    if skill_customization_enabled():
        custom_dir = PROJECT_ROOT / "data" / "skills"
        custom_entries = _scan_single_root(custom_dir, is_builtin=False)
        for name, entry in custom_entries.items():
            if name in new_registry:
                logger.warning("custom skill skipped; name conflict with builtin: %s", name)
                continue
            new_registry[name] = entry
        custom_count = len(custom_entries)
    else:
        custom_count = 0

    # 合并持久化启用状态
    _apply_persisted_config(new_registry)

    SKILL_REGISTRY.clear()
    SKILL_REGISTRY.update(new_registry)
    logger.info(
        "skill registry scan complete builtin=%d custom=%d total=%d (customization %s)",
        len(builtin_entries), custom_count, len(SKILL_REGISTRY),
        "enabled" if skill_customization_enabled() else "disabled",
    )
    return SKILL_REGISTRY
```

**c) 提取 `_scan_single_root()` 内部方法**

```python
def _scan_single_root(root: Path, *, is_builtin: bool) -> dict[str, SkillEntry]:
    """扫描单个目录下的所有 SKILL.md。"""
    result: dict[str, SkillEntry] = {}
    if not root.exists():
        return result
    for skill_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.exists():
            continue
        try:
            entry = _read_skill_file(skill_file)
            entry.is_builtin = is_builtin
        except Exception as ex:
            logger.warning("skill skipped; %s: %s", skill_file, ex)
            continue
        if entry.name in result:
            logger.warning("skill skipped; duplicate name=%s in %s", entry.name, root)
            continue
        result[entry.name] = entry
    return result
```

**d) 新增 `skill_customization_enabled()`**

```python
def skill_customization_enabled() -> bool:
    return os.getenv("SKILL_CUSTOMIZATION_ENABLED", "1").strip().lower() not in _FALSE_VALUES
```

**e) `SkillEntry.to_metadata()` 输出 `is_builtin` 和顶层 `enabled`**

```python
def to_metadata(self) -> dict[str, Any]:
    data = asdict(self)
    # 移除不应暴露的内部字段
    data.pop("content", None)
    data.pop("body", None)
    data.pop("extra", None)  # 内部状态不对外泄漏
    data["dir"] = str(self.dir) if self.dir else ""
    # 将 extra["enabled"] 提升为顶层字段
    data["enabled"] = self.extra.get("enabled", True)
    return data
```

`asdict` 会自动包含 `is_builtin`，`enabled` 从 `extra` 提升到顶层。

#### 3.1.2 `api/main.py`

**启动时确保 `data/skills/` 目录存在**

```python
# 在 startup 事件中（api/main.py 内定义项目根路径）
from pathlib import Path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
custom_skills_dir = _PROJECT_ROOT / "data" / "skills"
custom_skills_dir.mkdir(parents=True, exist_ok=True)
```

#### 3.1.3 `docker-compose.yml`

新增 `data/skills/` 卷挂载，确保 Docker 容器中自定义 Skill 持久化：

```yaml
volumes:
  # ... 现有挂载 ...
  - ./data/skills:/app/data/skills
```

同时新增环境变量：

```yaml
environment:
  # ... 现有环境变量 ...
  - SKILL_CUSTOMIZATION_ENABLED=${SKILL_CUSTOMIZATION_ENABLED:-1}
```

#### 3.1.4 环境变量

`.env` / `.env.example` 新增：

```bash
# Skill 自定义功能开关（1=启用，0=关闭）
SKILL_CUSTOMIZATION_ENABLED=1
```

### 3.2 测试清单

| 测试 | 说明 |
|---|---|
| `test_scan_skills_builtin_only` | `SKILL_CUSTOMIZATION_ENABLED=0` 时只扫描 `skills/` |
| `test_scan_skills_dual_root` | 两个目录都有 Skill 时合并正确 |
| `test_scan_skills_name_conflict` | 自定义与内置同名时跳过自定义 |
| `test_scan_skills_custom_dir_missing` | `data/skills/` 不存在时不报错 |
| `test_skill_entry_is_builtin` | 内置为 True，自定义为 False |
| `test_metadata_includes_is_builtin` | `to_metadata()` 输出包含 `is_builtin` |

---

## 4. Phase 1：启用/禁用持久化

### 4.0 目标

将 Skill 的 enabled 状态从内存迁移到 `data/skills/skill_config.json`，重启不丢失。

### 4.1 持久化方案选择

对标 Codex 的 `config.toml` 中 `[[skills.config]]`。DocFlow 使用 JSON 文件而非 TOML，因为：
- 项目已有 JSON 配置先例
- Python 标准库 `json` 零依赖
- 结构简单（`{skill_name: enabled_bool}`）

### 4.2 改动清单

#### 4.2.1 新增 `agents/skill_config.py`

```python
"""Skill 启用/禁用状态的持久化配置管理。"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Dict

logger = logging.getLogger(__name__)

SKILL_CONFIG_PATH = Path(__file__).resolve().parents[1] / "data" / "skills" / "skill_config.json"
_lock = threading.Lock()


def load_skill_config() -> Dict[str, bool]:
    """加载持久化的 Skill 启用状态。返回 {skill_name: enabled}。"""
    if not SKILL_CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(SKILL_CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            logger.warning("skill_config.json is not a dict, resetting")
            return {}
        return {k: bool(v) for k, v in data.items()}
    except (json.JSONDecodeError, OSError) as ex:
        logger.warning("failed to load skill_config.json: %s", ex)
        return {}


def save_skill_config(config: Dict[str, bool]) -> None:
    """保存 Skill 启用状态到持久化文件（线程安全，原子写入）。"""
    SKILL_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = SKILL_CONFIG_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(SKILL_CONFIG_PATH)  # 原子替换，不产生损坏文件
    logger.debug("skill_config.json saved: %d entries", len(config))


def get_skill_enabled(name: str, *, default: bool = True) -> bool:
    """获取单个 Skill 的启用状态。"""
    config = load_skill_config()
    return config.get(name, default)


def set_skill_enabled(name: str, enabled: bool) -> None:
    """设置单个 Skill 的启用状态（线程安全）。"""
    with _lock:
        config = load_skill_config()
        config[name] = enabled
        save_skill_config(config)


def remove_skill_config(name: str) -> None:
    """删除单个 Skill 的持久化配置（线程安全）。"""
    with _lock:
        config = load_skill_config()
        config.pop(name, None)
        save_skill_config(config)
```

#### 4.2.2 `agents/skill_scanner.py`

**`scan_skills()` 启动时合并持久化配置**

```python
def scan_skills(skills_dir: str | Path | None = None) -> dict[str, SkillEntry]:
    # ... 扫描逻辑 ...
    # 合并持久化启用状态
    _apply_persisted_config(new_registry)
    # ...
```

```python
def _apply_persisted_config(registry: dict[str, SkillEntry]) -> None:
    """将持久化的启用状态合并到 registry。
    
    Phase 0 时 skill_config 模块尚不存在，ImportError 会被静默忽略；
    Phase 1 创建 skill_config.py 后自动生效。
    """
    try:
        from agents.skill_config import load_skill_config
        config = load_skill_config()
        for name, entry in registry.items():
            if name in config:
                entry.extra["enabled"] = config[name]
    except ImportError:
        pass  # Phase 0：skill_config 模块尚未创建
    except Exception:
        logger.warning("failed to apply persisted skill config", exc_info=True)
```

#### 4.2.3 `api/main.py` — `PUT /skills/{name}`

将 `enabled` 写入持久化配置：

```python
@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, body: SkillUpdateInput):
    from agents.skill_scanner import get_skill
    from agents.skill_config import set_skill_enabled

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")

    # 写入内存
    skill.extra["enabled"] = body.enabled
    # 持久化
    set_skill_enabled(name, body.enabled)

    return {
        "name": skill.name,
        "display_name": skill.display_name,
        "enabled": body.enabled,
        "description": skill.description,
        "is_builtin": skill.is_builtin,
    }
```

### 4.3 测试清单

| 测试 | 说明 |
|---|---|
| `test_skill_config_load_empty` | 文件不存在时返回 `{}` |
| `test_skill_config_save_and_load` | 保存后加载一致 |
| `test_skill_config_atomic_write` | 写入过程中不产生损坏文件 |
| `test_set_skill_enabled` | `set_skill_enabled("x", False)` 持久化 |
| `test_remove_skill_config` | `remove_skill_config("x")` 移除持久化记录 |
| `test_scan_skills_merges_config` | registry 中的 enabled 反映持久化状态 |
| `test_update_skill_persists` | API 调用后重启状态不丢失 |

---

## 5. Phase 2：Skill CRUD API

### 5.0 目标

提供完整的 Skill 创建、更新、删除 API。对标 Codex 的 Agent 文件操作能力。

### 5.1 改动清单

#### 5.1.1 `api/main.py` — `POST /skills`

```python
from pathlib import Path
from pydantic import BaseModel, Field

# 项目根目录（api/main.py 位于 api/ 子目录下，父目录即为项目根）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

class SkillCreateInput(BaseModel):
    name: str = Field(..., pattern=r"^[A-Za-z0-9_]+$")
    display_name: str = ""
    description: str = Field(..., min_length=1)
    when_to_use: str = Field(..., min_length=1)
    skill_body: str = ""  # 注意：命名为 skill_body 避免与 FastAPI Body() 冲突
    allowed_tools: list[str] = []
    allowed_agents: list[str] = []
    category: str = ""
    tags: list[str] = []


@app.post("/skills", tags=["AI Skills"], status_code=201, dependencies=[Depends(require_admin)])
async def create_skill(payload: SkillCreateInput):
    """创建自定义 Skill。"""
    from agents.skill_scanner import SKILL_REGISTRY, reload_skills, skill_customization_enabled, _NAME_RE
    # 注意：_NAME_RE 是 skill_scanner 的模块私有变量，用于校验 skill name 格式。
    # 与 _parse_frontmatter 同理，建议后续将 _NAME_RE 提升为公开常量 NAME_RE。

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    # 校验 name 格式
    if not _NAME_RE.fullmatch(payload.name):
        raise HTTPException(422, f"Invalid skill name: {payload.name}")

    # 校验不与现有 Skill（含内置）重名
    if payload.name in SKILL_REGISTRY:
        existing = SKILL_REGISTRY[payload.name]
        if existing.is_builtin:
            raise HTTPException(409, f"Name conflicts with builtin skill: {payload.name}")
        raise HTTPException(409, f"Skill already exists: {payload.name}")

    # 构建 SKILL.md 内容
    skill_body = payload.skill_body.strip() if payload.skill_body else _default_skill_body(payload.name)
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
    skill_md = _build_skill_md(frontmatter, skill_body)

    # 写入文件
    skill_dir = _PROJECT_ROOT / "data" / "skills" / payload.name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

    # 刷新 registry
    reload_skills()

    entry = SKILL_REGISTRY.get(payload.name)
    if entry is None:
        raise HTTPException(500, "Skill created but failed to reload registry")

    return entry.to_metadata()


def _default_skill_body(name: str) -> str:
    """生成 SKILL.md body 模板（对标 init_skill.py）。"""
    return f"""# {name} Skill

[TODO: 填写此 Skill 的具体操作步骤和注意事项]

## 使用方式

1. [TODO: 步骤 1]
2. [TODO: 步骤 2]

## 注意事项

- [TODO: 注意事项 1]
"""


def _build_skill_md(frontmatter: dict, body: str) -> str:
    """构建完整的 SKILL.md 内容。
    
    使用自定义 YAML 序列化以匹配现有 SKILL.md 的 flow style 列表格式。
    通过 try/finally 模式注册/恢复 representer，避免全局副作用。
    """
    import yaml
    
    def _list_representer(dumper, data):
        if len(data) <= 5:
            return dumper.represent_sequence(
                'tag:yaml.org,2002:seq', data, flow_style=True
            )
        return dumper.represent_sequence(
            'tag:yaml.org,2002:seq', data, flow_style=False
        )
    
    # 临时注册 flow-style 列表 representer
    yaml.add_representer(list, _list_representer)
    try:
        yaml_str = yaml.dump(
            frontmatter,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        )
    finally:
        # 恢复默认 representer 避免影响其他 YAML 操作
        yaml.add_representer(list, yaml.Dumper.represent_list)
    
    return f"---\n{yaml_str}---\n\n{body}"
```

#### 5.1.2 `api/main.py` — `DELETE /skills/{name}`

```python
@app.delete("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def delete_skill(name: str):
    """删除自定义 Skill（内置 Skill 不可删）。"""
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")
    if skill.is_builtin:
        raise HTTPException(403, "Cannot delete builtin skill")

    # 删除目录（安全校验：确保只删除 data/skills/ 下的内容）
    import shutil
    skill_dir = skill.dir
    custom_skills_root = _PROJECT_ROOT / "data" / "skills"
    if skill_dir and skill_dir.exists():
        # 安全检查：确保要删除的目录在 data/skills/ 下
        try:
            skill_dir.resolve().relative_to(custom_skills_root.resolve())
        except ValueError:
            raise HTTPException(500, "Skill directory is outside custom skills root")
        shutil.rmtree(skill_dir)

    # 清理持久化配置（使用 skill_config 模块的原子操作）
    from agents.skill_config import remove_skill_config
    remove_skill_config(name)

    # 刷新 registry
    reload_skills()

    return {"deleted": name}
```

#### 5.1.3 `api/main.py` — 扩展 `PUT /skills/{name}`

```python
class SkillUpdateInput(BaseModel):
    """Skill 更新输入。仅传需要更新的字段（PATCH 语义）。"""
    display_name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    skill_body: str | None = None  # Markdown body 内容
    allowed_tools: list[str] | None = None
    allowed_agents: list[str] | None = None
    category: str | None = None
    tags: list[str] | None = None
    enabled: bool | None = None


@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, payload: SkillUpdateInput):
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled
    from agents.skill_config import set_skill_enabled

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")

    # 处理 enabled 更新（内置和自定义均允许）
    if payload.enabled is not None:
        skill.extra["enabled"] = payload.enabled
        set_skill_enabled(name, payload.enabled)

    # 处理内容更新（仅对自定义 Skill 开放）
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
        _update_skill_md(skill, payload)
        reload_skills()
        skill = get_skill(name)  # 刷新后重新获取

    return {
        "name": skill.name,
        "display_name": skill.display_name,
        "enabled": skill.extra.get("enabled", True),
        "description": skill.description,
        "is_builtin": skill.is_builtin,
    }


def _update_skill_md(skill: SkillEntry, payload: SkillUpdateInput) -> None:
    """更新 SKILL.md 文件的 frontmatter 和 body。
    
    注意：_parse_frontmatter 是 skill_scanner 的内部函数。
    如果未来 skill_scanner 重构了该函数签名，需要同步更新此处的调用。
    更稳健的做法是将 _parse_frontmatter 重命名为 parse_skill_frontmatter 并作为公开 API。
    """
    from agents.skill_scanner import _parse_frontmatter, max_skill_content_chars

    skill_path = skill.dir / "SKILL.md"
    raw = skill_path.read_text(encoding="utf-8")
    frontmatter, _existing_body = _parse_frontmatter(raw)

    # 更新 frontmatter 字段（仅更新显式传入的非 None 字段）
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

    # 更新 body（仅当显式传入）
    new_body = payload.skill_body if payload.skill_body is not None else _existing_body

    # 重建 SKILL.md
    new_content = _build_skill_md(frontmatter, new_body)
    if len(new_content) > max_skill_content_chars():
        raise SkillContentTooLargeError(
            f"SKILL.md exceeds MAX_SKILL_CONTENT_CHARS ({len(new_content)} chars)"
        )
    skill_path.write_text(new_content, encoding="utf-8")
```

> **实现时注意**：`PUT /skills/{name}` handler 中调用 `_update_skill_md` 时需要用 `try/except SkillContentTooLargeError` 捕获并转为 HTTP 422 响应，避免裸 ValueError 变成 500。
> 可以将 `SkillContentTooLargeError` 定义为 `ValueError` 的子类放在 `api/main.py` 中。

#### 5.1.4 `api/main.py` — `SkillUpdateInput` 扩展

在现有 `SkillUpdateInput`（仅 `enabled: bool`）基础上扩展字段。注意字段名 `skill_body`（非 `body`）避免与 FastAPI 的 `Body()` 函数命名冲突。

### 5.2 测试清单

| 测试 | 说明 |
|---|---|
| `test_create_skill_success` | 创建成功返回 201 + metadata（含 `is_builtin=false`、`enabled` 顶层字段） |
| `test_create_skill_duplicate_custom` | 与已有自定义 Skill 重名返回 409 |
| `test_create_skill_conflict_builtin` | 与内置 Skill 重名返回 409 |
| `test_create_skill_missing_fields` | 缺必填字段返回 422 |
| `test_create_skill_invalid_name` | name 格式不合法返回 422 |
| `test_create_skill_disabled` | `SKILL_CUSTOMIZATION_ENABLED=0` 返回 503 |
| `test_create_skill_unauthorized` | 非管理员返回 403 |
| `test_create_skill_empty_body` | 不传 skill_body 时生成模板 |
| `test_create_skill_content_too_large` | 超 MAX_SKILL_CONTENT_CHARS 时失败 |
| `test_delete_skill_success` | 删除成功，目录被移除 |
| `test_delete_skill_builtin` | 删除内置 Skill 返回 403 |
| `test_delete_skill_not_found` | 不存在返回 404 |
| `test_update_skill_content` | 更新 description/body 后 SKILL.md 反映变化 |
| `test_update_skill_builtin_content_blocked` | 更新内置 Skill 内容字段返回 403 |
| `test_update_skill_builtin_enabled_allowed` | 更新内置 Skill 的 enabled 正常 |
| `test_update_skill_enabled_only` | 只传 enabled 时兼容旧行为 |
| `test_to_metadata_excludes_extra` | `to_metadata()` 不包含 `extra` 字段 |
| `test_to_metadata_includes_enabled_top_level` | `to_metadata()` 包含顶层 `enabled` |

---

## 6. Phase 3：内置 skill_creator

### 6.0 目标

新增内置 Skill `skill_creator`，指导 Agent 帮用户创建自定义 Skill。

### 6.1 改动清单

#### 6.1.1 新建 `skills/skill_creator/SKILL.md`

```markdown
---
name: skill_creator
display_name: Skill 创建器
description: 指导 Agent 创建和更新自定义 Skill。当用户要求创建新 Skill、新建技能、添加自定义 Skill 或更新现有 Skill 时使用。
when_to_use: 用户要求创建新 Skill、新建技能、添加自定义操作、或更新现有 Skill 的指引内容时使用
allowed_tools: []
allowed_agents: [general, technical]
context: inline
user_invocable: true
category: meta
tags: [skill, meta, creator]
cache_ttl: 0
timeout_s: 60
---

# Skill 创建器

## 何时使用

当用户表达以下意图时触发此 Skill：
- "创建一个 XX 的 skill"
- "新建一个技能用于 XX"
- "帮我写一个文档处理的 skill"
- "更新 XX skill 的指引"（仅自定义 Skill；内置 Skill 只能启用/禁用）

## 创建流程

### 1. 收集需求

向用户确认：
- Skill 的用途（做什么）
- 触发条件（什么时候用）
- 适用场景（什么类型的文档/任务）

### 2. 确定 Skill Name

- 使用小写字母 + 下划线，如 `my_custom_skill`
- 与现有 Skill 不重名
- 简洁有意义

### 3. 生成 SKILL.md

优先使用文件工具直接写入 `data/skills/{name}/SKILL.md`（Agent 已有 `FILE_TOOLS_ENABLED=1`）。
如果环境支持 HTTP 工具，也可使用 `POST /skills` API 创建。

SKILL.md 格式：
```markdown
---
name: skill_name
display_name: 显示名称
description: 简短描述
when_to_use: 触发条件描述
allowed_tools: [tool1, tool2]
allowed_agents: [general, technical]
category: custom
tags: [tag1, tag2]
user_invocable: true
---

# Skill 标题

## 使用方式

1. 步骤 1
2. 步骤 2

## 注意事项

- 注意点 1
- 注意点 2
```

### 4. 验证

创建后确认：
- Skill 出现在 `/skills?source=registry` 列表中
- Agent 下一轮对话能触发此 Skill
- enable/disable 状态正常

## SKILL.md 编写规范

### frontmatter 字段

| 字段 | 必需 | 说明 |
|---|---|---|
| name | ✅ | 唯一标识，下划线命名 |
| description | ✅ | 1-2 句话描述 Skill 做什么 |
| when_to_use | ✅ | 触发条件，用用户语言描述 |
| display_name | ❌ | 前端显示名称，默认取 name |
| allowed_tools | ❌ | 限定可使用的工具列表 |
| allowed_agents | ❌ | 限定可使用的 Agent 类型 |
| category | ❌ | 分类：document/custom/meta |
| tags | ❌ | 标签列表 |

### body 写作指南

- **聚焦操作**：写清楚步骤，不要写成长篇背景介绍
- **具体可执行**：每个步骤应该是 Agent 可以直接执行的动作
- **避免歧义**："检查文档" 不如 "调用 doc_proofread 检查文档"
- **好的 description 示例**："生成专利文档的公式编号和交叉引用"（而非"处理公式"）
- **好的 when_to_use 示例**："用户要求为专利文档添加公式编号、交叉引用或公式索引时使用"

## 更新已有 Skill

用户要求更新 Skill 时：
1. 先用 `load_skill` 读取当前 SKILL.md 内容
2. 确认用户要修改的部分
3. 对自定义 Skill：用 `PUT /skills/{name}` 更新对应字段
4. 对内置 Skill（`is_builtin=true`）：只能更新 `enabled` 状态，不能修改 skill 内容
```

### 6.2 测试清单

| 测试 | 说明 |
|---|---|
| `test_skill_creator_registered` | `skill_creator` 被 registry 正确扫描 |
| `test_skill_creator_is_builtin` | `is_builtin=True` |
| `test_skill_creator_loadable` | `load_skill("skill_creator")` 返回完整内容 |

---

## 7. Phase 4：前端 Skill 管理增强

### 7.0 目标

扩展 `ConfigPanel.tsx` 的 Skill 区域，支持：
- 区分内置/自定义 Skill
- 删除自定义 Skill
- 创建新 Skill 入口

### 7.1 改动清单

#### 7.1.1 `frontend/src/api/docflow.ts`

新增 API 函数：

```typescript
export interface SkillCreateInput {
  name: string
  display_name?: string
  description: string
  when_to_use: string
  skill_body?: string  // 注意：字段名为 skill_body，与后端 SkillCreateInput 保持一致
  allowed_tools?: string[]
  allowed_agents?: string[]
  category?: string
  tags?: string[]
}

export async function createSkill(input: SkillCreateInput): Promise<SkillMetadata> {
  return requestJson<SkillMetadata>('/skills', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
}

export async function deleteSkill(name: string): Promise<{ deleted: string }> {
  return requestJson<{ deleted: string }>(`/skills/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
}
```

`SkillMetadata` 接口新增 `is_builtin` 字段：

```typescript
export interface SkillMetadata {
  name: string
  display_name?: string
  description: string
  when_to_use?: string
  allowed_tools?: string[]
  allowed_agents?: string[]
  paths?: string[]
  category?: string
  tags?: string[]
  user_invocable?: boolean
  is_builtin?: boolean  // 新增：区分内置/自定义
  enabled?: boolean     // 新增：从 API 获取启用状态（替代 localStorage）
}
```

#### 7.1.2 `frontend/src/components/sidebar/ConfigPanel.tsx`

**a) `SkillItem` 接口扩展**

```typescript
interface SkillItem {
  name: string
  displayName?: string
  description?: string
  enabled: boolean
  isBuiltin: boolean  // 新增
}
```

**b) `mergeRegistrySkills()` 映射 `is_builtin`**

```typescript
function mergeRegistrySkills(registrySkills: SkillMetadata[], previousSkills: SkillItem[]): SkillItem[] {
  const previousEnabled = new Map(previousSkills.map((s) => [s.name, s.enabled]))
  return registrySkills.map((skill) => ({
    name: skill.name,
    displayName: skill.display_name || skill.name,
    description: skill.description,
    // 优先使用 API 返回的 enabled（持久化状态），其次用 localStorage（向后兼容）
    enabled: skill.enabled ?? previousEnabled.get(skill.name) ?? true,
    isBuiltin: skill.is_builtin ?? true,
  }))
}
```

**c) Skill 列表渲染增强**

```tsx
{skills.map((skill) => (
  <div
    key={skill.name}
    title={skill.description}
    className="flex cursor-pointer items-center justify-between rounded px-2 py-1.5 text-sm text-zinc-600 transition hover:bg-zinc-100"
  >
    <span className="flex items-center gap-1.5 truncate">
      {skill.isBuiltin && (
        <span className="shrink-0 rounded bg-zinc-200 px-1 text-[10px] text-zinc-500">内置</span>
      )}
      <span className="truncate">{skill.displayName || skill.name}</span>
    </span>
    <div className="flex items-center gap-1">
      <input
        type="checkbox"
        checked={skill.enabled}
        onChange={() => handleToggleSkill(skill.name)}
        className="size-3.5 rounded border-zinc-300 accent-zinc-800"
      />
      {!skill.isBuiltin && (
        <button
          type="button"
          title="删除"
          onClick={() => handleDeleteSkill(skill.name)}
          className="flex size-5 items-center justify-center rounded text-zinc-400 transition hover:bg-red-100 hover:text-red-600"
        >
          <Trash2 className="size-3" />
        </button>
      )}
    </div>
  </div>
))}
```

**d) "创建 Skill" 入口**

```tsx
{showAddSkill ? (
  <div className="rounded border border-zinc-200 bg-zinc-50 p-2">
    <input
      value={newSkillName}
      onChange={(e) => setNewSkillName(e.target.value)}
      placeholder="Skill 名称（如 my_skill）"
      className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
      autoFocus
    />
    <input
      value={newSkillDesc}
      onChange={(e) => setNewSkillDesc(e.target.value)}
      placeholder="描述"
      className="mb-1.5 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
    />
    <input
      value={newSkillTrigger}
      onChange={(e) => setNewSkillTrigger(e.target.value)}
      placeholder="触发条件（when_to_use）"
      className="mb-2 w-full rounded border border-zinc-200 px-2 py-1 text-sm outline-none focus:border-zinc-400"
    />
    <div className="flex items-center gap-1">
      <button onClick={handleCreateSkill} ...>创建</button>
      <button onClick={() => setShowAddSkill(false)} ...>取消</button>
    </div>
  </div>
) : (
  <button onClick={() => setShowAddSkill(true)} ...>
    <Plus className="size-3.5" /> 自定义 Skill
  </button>
)}
```

**e) 新增 handler 函数**

```typescript
const handleDeleteSkill = async (name: string) => {
  if (!confirm(`确定要删除 Skill "${name}" 吗？`)) return
  try {
    await deleteSkill(name)
    // 刷新列表
    const registrySkills = await listSkills({ source: 'registry' })
    setSkills((prev) => mergeRegistrySkills(registrySkills, prev))
  } catch (err) {
    alert(err instanceof Error ? err.message : '删除失败')
  }
}

const handleCreateSkill = async () => {
  const name = newSkillName.trim()
  const desc = newSkillDesc.trim()
  const trigger = newSkillTrigger.trim()
  if (!name || !desc || !trigger) return
  try {
    // 注意：前端的 SkillCreateInput.skill_body 对应后端 SkillCreateInput.skill_body
    await createSkill({ name, description: desc, when_to_use: trigger })
    setShowAddSkill(false)
    setNewSkillName('')
    setNewSkillDesc('')
    setNewSkillTrigger('')
    // 刷新列表
    const registrySkills = await listSkills({ source: 'registry' })
    setSkills((prev) => mergeRegistrySkills(registrySkills, prev))
  } catch (err) {
    alert(err instanceof Error ? err.message : '创建失败')
  }
}
```

### 7.2 测试清单

| 测试 | 说明 |
|---|---|
| `test_skill_list_shows_builtin_badge` | 内置 Skill 显示 `[内置]` 标签 |
| `test_skill_list_hides_delete_for_builtin` | 内置 Skill 无删除按钮 |
| `test_skill_delete_custom` | 自定义 Skill 可删除并刷新列表 |
| `test_skill_create_dialog` | 创建对话框正常打开/关闭 |
| `test_skill_create_success` | 创建成功并刷新列表 |

---

## 8. 上线控制（贯穿 Phase 0-4）

### 8.1 Kill Switch

| 环境变量 | 默认值 | 作用 |
|---|---|---|
| `SKILL_CUSTOMIZATION_ENABLED` | `1` | 关闭时：不扫描 `data/skills/`、CRUD API 返回 503 |

### 8.2 启动日志

```
# 自定义 Skill 启用时（含 skill_creator 在内的 5 个内置 Skill）
skill registry scan complete builtin=5 custom=3 total=8 (customization enabled)

# 自定义 Skill 关闭时
skill registry scan complete builtin=5 custom=0 total=5 (customization disabled)
```

### 8.3 回退路径

```bash
# 完全关闭自定义 Skill
SKILL_CUSTOMIZATION_ENABLED=0

# 恢复：内置 Skill 的两级加载和 load_skill 不受影响
# 已有的 data/skills/ 文件不会被删除，只是不加载
```

---

## 9. 文件变更汇总

| 文件 | 操作 | Phase |
|---|---|---|
| `agents/skill_scanner.py` | 修改：多根目录扫描、is_builtin、持久化合并 | 0, 1 |
| `agents/skill_config.py` | **新增**：持久化配置管理 | 1 |
| `api/main.py` | 修改：新增 POST/DELETE/PUT 路由、SkillUpdateInput 扩展 | 1, 2 |
| `skills/skill_creator/SKILL.md` | **新增**：内置 skill-creator | 3 |
| `frontend/src/api/docflow.ts` | 修改：新增 createSkill/deleteSkill、SkillMetadata 扩展 | 4 |
| `frontend/src/components/sidebar/ConfigPanel.tsx` | 修改：内置标签、删除按钮、创建入口 | 4 |
| `docker-compose.yml` | 修改：新增 `SKILL_CUSTOMIZATION_ENABLED` 环境变量 + `data/skills/` 卷挂载 | 0 |
| `.env` / `.env.example` | 修改：新增 `SKILL_CUSTOMIZATION_ENABLED` | 0 |
| `doc/requirements/SKILL_CUSTOMIZATION_REQUIREMENT.md` | **新增** | — |
| `doc/plans/SKILL_CUSTOMIZATION_PLAN.md` | **新增** | — |

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| `data/skills/` 目录权限问题 | Docker 容器中无法写入 | 需要在 docker-compose 中显式挂载 `./data/skills:/app/data/skills`（当前 docker-compose 只挂载了 data 的特定子目录 chroma/eval/docflow/uploads/media，没有 skills） |
| 自定义 Skill 同名覆盖内置 | 内置 Skill 被屏蔽 | 内置优先，自定义同名跳过 |
| 恶意 Skill 内容 | SKILL.md 中包含注入指令 | Skill 内容由 Agent 读取，风险可控；后续可加内容审核 |
| `reload_skills()` 性能 | 频繁创建/删除导致重扫 | 当前 Skill 数量极少（< 20），重扫 < 10ms；后续可做增量刷新 |
| 重启丢失持久化配置 | 配置未写盘 | Phase 1 解决，JSON 文件原子写入 |
| `skill_config.json` 并发写丢失 | 多请求同时 toggle 覆盖 | Phase 1 已加 `threading.Lock`，单进程内安全；多进程部署需后续加文件锁 |
| 自定义 Skill 内容超大 | SKILL.md 超过 `MAX_SKILL_CONTENT_CHARS` | `_update_skill_md` 和 `_read_skill_file` 均校验上限；API 返回 422 |
| 内置 Skill 被 POST API 误覆盖 | 用户创建与内置同名的 Skill | `POST /skills` 显式检查 `is_builtin` 冲突，返回 409 |
| `to_metadata()` 泄漏 `extra` 内部状态 | API 输出暴露 `extra["enabled"]` 嵌套 | Phase 0/1 修复：`to_metadata()` pop `extra`，提升 `enabled` 为顶层字段 |
