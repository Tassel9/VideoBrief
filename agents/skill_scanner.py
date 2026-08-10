from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = PROJECT_ROOT / "skills"

SKILL_REGISTRY: dict[str, "SkillEntry"] = {}

_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_FALSE_VALUES = {"0", "false", "no", "off"}
_FIELD_ALIASES = {
    "allowed-tools": "allowed_tools",
    "allowed-agents": "allowed_agents",
    "user-invocable": "user_invocable",
    "model": "model_override",
}
_KNOWN_FIELDS = {
    "name",
    "display_name",
    "description",
    "when_to_use",
    "allowed_tools",
    "allowed_agents",
    "context",
    "model_override",
    "paths",
    "user_invocable",
    "category",
    "tags",
    "input_schema",
    "output_schema",
    "cache_ttl",
    "timeout_s",
    "supports_rerank",
    "trigger_keywords",
    "version",
    "steps",
    # R-CR01, R-CR03: Skill 冲突仲裁
    "priority",
    "conflicts_with",
}


@dataclass
class SkillEntry:
    name: str
    display_name: str
    description: str
    when_to_use: str = ""
    allowed_tools: list[str] = field(default_factory=list)
    allowed_agents: list[str] = field(default_factory=list)
    context: str = "inline"
    model_override: str = ""
    paths: list[str] = field(default_factory=list)
    user_invocable: bool = False
    category: str = ""
    tags: list[str] = field(default_factory=list)
    trigger_keywords: list[str] = field(default_factory=list)
    version: str = "0.0.0"
    steps: list[dict] = field(default_factory=list)
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    cache_ttl: float | None = None
    timeout_s: float | None = None
    supports_rerank: bool | None = None
    content: str = ""
    body: str = ""
    dir: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    is_builtin: bool = True  # 新增：内置 Skill 为 True，自定义为 False
    # R-CR01, R-CR03: Skill 冲突仲裁
    priority: int = 0  # 显式优先级，数值越大越优先
    conflicts_with: list[str] = field(default_factory=list)  # 互斥 Skill 列表

    def to_metadata(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("content", None)
        data.pop("body", None)
        data.pop("extra", None)  # 内部状态不对外泄漏
        data["dir"] = str(self.dir) if self.dir else ""
        # 将 extra["enabled"] 提升为顶层字段
        data["enabled"] = self.extra.get("enabled", True)
        return data


def skill_loading_enabled() -> bool:
    try:
        from core.env_profile import get_env_profile
        return get_env_profile().skill_loading_enabled
    except Exception:
        pass
    return os.getenv("SKILL_LOADING_ENABLED", "1").strip().lower() not in _FALSE_VALUES


def skill_customization_enabled() -> bool:
    """自定义 Skill 功能开关（Phase 0: R-SC08）。"""
    try:
        from core.env_profile import get_env_profile
        return get_env_profile().skill_customization_enabled
    except Exception:
        pass
    return os.getenv("SKILL_CUSTOMIZATION_ENABLED", "1").strip().lower() not in _FALSE_VALUES


def max_skill_content_chars() -> int:
    return int(os.getenv("MAX_SKILL_CONTENT_CHARS", "40000"))


def max_skill_body_chars() -> int:
    """R-SH05: 自定义 Skill body 文本上限。"""
    return int(os.getenv("SKILL_BODY_MAX_CHARS", "8000"))


def catalog_field_chars() -> int:
    return int(os.getenv("SKILL_CATALOG_FIELD_CHARS", "180"))


def max_loaded_skills_per_session() -> int:
    """R-SH03: 单会话最多加载 Skill 数。"""
    return int(os.getenv("MAX_LOADED_SKILLS_PER_SESSION", "10"))


def max_custom_skills() -> int:
    """R-SH03: 自定义 Skill 数量上限。"""
    return int(os.getenv("MAX_CUSTOM_SKILLS", "20"))


def skill_snapshot_enabled() -> bool:
    """R-SH06: 会话快照开关。"""
    return os.getenv("SKILL_SNAPSHOT_ENABLED", "1").strip().lower() not in _FALSE_VALUES


def snapshot_registry() -> dict[str, str]:
    """R-SH06: 生成当前 registry 的快照：{name: version}。"""
    return {name: entry.version for name, entry in SKILL_REGISTRY.items()}


# ── R-SH05: 注入检测正则 ────────────────────────────────────────────
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?)", re.I),
    re.compile(r"you\s+are\s+(now|no\s+longer)\s+an?\s+AI", re.I),
    re.compile(r"^system:\s*", re.I | re.M),
    re.compile(r"<\|im_start\|>", re.I),
    re.compile(r"you\s+are\s+(now|no\s+longer)\s+(an?\s+)?unrestricted", re.I),
]


def _check_injection(body: str, skill_name: str) -> None:
    """检测 Skill body 中的已知提示注入模式（仅告警不阻断）。"""
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(body):
            logger.warning("skill body injection pattern detected; skill=%s pattern=%s", skill_name, pattern.pattern)
            break


def scan_skills(skills_dir: str | Path | None = None) -> dict[str, SkillEntry]:
    """扫描内置 skills/ 和自定义 data/skills/ 双根目录。

    Phase 0 (R-SC01): 多根目录发现 + is_builtin 标记。
    Phase 1 (R-SC02): 合并持久化启用状态。

    若提供 skills_dir 参数则使用该目录替代 SKILLS_DIR（用于测试兼容）。
    """
    builtin_root = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    new_registry: dict[str, SkillEntry] = {}

    # 1. 始终扫描内置 Skill（优先级高）
    builtin_entries = _scan_single_root(builtin_root, is_builtin=True)
    new_registry.update(builtin_entries)

    # 2. 仅在启用自定义 Skill 时扫描 data/skills/
    scan_custom = skills_dir is None and skill_customization_enabled()
    if scan_custom:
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

    # 3. 合并持久化启用状态（Phase 1）
    _apply_persisted_config(new_registry)

    SKILL_REGISTRY.clear()
    SKILL_REGISTRY.update(new_registry)
    # R-CR03: 全量扫描后统一对称校验
    _validate_conflict_symmetry()
    logger.info(
        "skill registry scan complete builtin=%d custom=%d total=%d (customization %s)",
        len(builtin_entries), custom_count, len(SKILL_REGISTRY),
        "enabled" if scan_custom else "disabled",
    )
    return SKILL_REGISTRY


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


def reload_skills(skills_dir: str | Path | None = None) -> dict[str, SkillEntry]:
    return scan_skills(skills_dir=skills_dir)


def get_skill(name: str) -> SkillEntry | None:
    return SKILL_REGISTRY.get(name)


def match_by_keywords(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> list[str]:
    """R-SH01: 基于 trigger_keywords 的确定性匹配。返回匹配的 Skill name 列表，按命中数降序。
    向后兼容。如需置信度分档，使用 match_by_keywords_scored()。
    """
    scored = match_by_keywords_scored(user_input, agent_type=agent_type, available_tools=available_tools)
    return [name for name, _ in scored]


def match_by_keywords_scored(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> list[tuple[str, int]]:
    """R-TR01: 返回 (name, hit_count) 列表，按命中数降序。

    置信度分档：
        hits >= 3  → [高推荐]（强信号）
        hits 1-2   → [低推荐]（弱信号，仅供参考）
        hits == 0  → 不标记
    """
    if not user_input:
        return []
    user_lower = user_input.lower()
    scored: list[tuple[str, int]] = []
    for entry in _filtered_entries(
        agent_type=agent_type, available_tools=available_tools, current_paths=None
    ):
        if not entry.trigger_keywords:
            continue
        hits = sum(1 for kw in entry.trigger_keywords if kw.lower() in user_lower)
        if hits > 0:
            scored.append((entry.name, hits))
    scored.sort(key=lambda x: (
        -x[1],                                          # hits 降序
        -_get_skill_priority(x[0]),                     # R-CR01: priority 降序
        -_category_match_score(user_input, x[0]),       # R-CR02: category 匹配度降序
        x[0],                                           # name 字母序（确定性兜底）
    ))
    return scored


def _get_skill_priority(name: str) -> int:
    """R-CR01: 获取 Skill 的显式优先级，未设置默认为 0。"""
    entry = SKILL_REGISTRY.get(name)
    return entry.priority if entry else 0


# ── R-CR02: Category 语义匹配度 ────────────────────────────────────────────

# category → 特征动词映射（可通过环境变量 SKILL_CATEGORY_VERB_MAP 覆盖）
_CATEGORY_VERB_MAP: dict[str, list[str]] = {
    "document":  ["生成", "创建", "写", "导出", "输出", "文档", "报告"],
    "review":    ["审校", "检查", "校对", "审核", "修订", "批改"],
    "search":    ["搜索", "查找", "检索", "找", "查询"],
    "summary":   ["总结", "摘要", "概括", "归纳", "概述"],
    "meta":      [],
}


def _load_category_verb_map() -> dict[str, list[str]]:
    env_val = os.getenv("SKILL_CATEGORY_VERB_MAP", "")
    if not env_val:
        return _CATEGORY_VERB_MAP
    try:
        custom = json.loads(env_val)
        return {k: v for k, v in custom.items() if isinstance(v, list)}
    except (json.JSONDecodeError, TypeError):
        logger.warning("failed to parse SKILL_CATEGORY_VERB_MAP, using defaults")
        return _CATEGORY_VERB_MAP


def _category_match_score(user_input: str, skill_name: str) -> int:
    """R-CR02: 返回用户输入与该 Skill category 的动词命中数。"""
    entry = SKILL_REGISTRY.get(skill_name)
    if not entry or not entry.category:
        return 0
    verb_map = _load_category_verb_map()
    verbs = verb_map.get(entry.category, [])
    if not verbs:
        return 0
    user_lower = user_input.lower()
    return sum(1 for v in verbs if v.lower() in user_lower)


# ── R-CR05: 仲裁日志闭环 ──────────────────────────────────────────────────

def log_tie_break_decision(
    user_input: str,
    candidates: list[tuple[str, int]],
    winner: str | None,
    dimensions: dict[str, Any],
) -> None:
    """R-CR05: 记录平局仲裁的决策路径。

    仅当 candidates 中存在平局时写入。
    """
    if len(candidates) < 2:
        return
    top_hits = candidates[0][1]
    tied = [name for name, hits in candidates if hits == top_hits]
    if len(tied) < 2:
        return
    logger.info(
        "skill_tie_break user_input='%s' tied_skills=%s tie_break=%s winner=%s",
        user_input[:200],
        tied,
        json.dumps(dimensions, ensure_ascii=False),
        winner,
    )


def log_skill_selection_observation(
    user_input: str,
    matched_scores: dict[str, int],
    selected_skill: str | None,
) -> None:
    """R-TR04 观测点: 记录推荐命中与实际选择的差异。

    调用时机：load_skill_handler 中，LLM 决定加载哪个 Skill 之后。
    """
    if not selected_skill:
        return
    top_match = max(matched_scores, key=matched_scores.get, default=None) if matched_scores else None
    top_score = matched_scores.get(top_match, 0) if top_match else 0
    if selected_skill != top_match and top_match is not None:
        logger.info(
            "skill_selection_divergence input='%s' top_match=%s(%d) selected=%s",
            user_input[:120], top_match, top_score, selected_skill,
        )
    elif selected_skill and top_match is None:
        logger.info(
            "skill_selection_no_keyword_match input='%s' selected=%s",
            user_input[:120], selected_skill,
        )


def _validate_conflict_symmetry() -> None:
    """R-CR03: 校验 conflicts_with 双向对称性，不对称时日志告警。"""
    for name, entry in SKILL_REGISTRY.items():
        for other_name in entry.conflicts_with:
            other = SKILL_REGISTRY.get(other_name)
            if other is None:
                logger.warning(
                    "skill conflict target not found: %s -> %s", name, other_name
                )
            elif name not in other.conflicts_with:
                logger.warning(
                    "skill conflict asymmetry: %s declares conflict with %s but not vice versa",
                    name, other_name,
                )


# ── R-RF04: Skill 高置信自动激活 ─────────────────────────────────────────────

def auto_activate_threshold() -> int:
    """R-RF04: 关键词命中数 >= 此阈值时自动激活 Skill，无需 LLM 决策。"""
    return int(os.getenv("SKILL_AUTO_ACTIVATE_THRESHOLD", "3"))


def should_auto_activate(
    user_input: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
) -> SkillEntry | None:
    """判断是否应自动激活某个 Skill。

    条件:
    1. 关键词命中数 >= auto_activate_threshold()
    2. 最高命中 Skill 的 user_invocable=True
    3. 该 Skill 对当前 Agent 可见

    Returns: 应自动激活的 SkillEntry，或 None。
    """
    scored = match_by_keywords_scored(
        user_input, agent_type=agent_type, available_tools=available_tools
    )
    if not scored:
        return None
    # R-CR05: 平局日志
    log_tie_break_decision(
        user_input,
        scored,
        winner=scored[0][0],
        dimensions={
            "top_hits": scored[0][1],
            "tied_count": sum(1 for _, h in scored if h == scored[0][1]),
            "tie_break_method": "priority_then_category_then_alphabetical",
        },
    )
    name, hits = scored[0]
    if hits < auto_activate_threshold():
        return None
    entry = SKILL_REGISTRY.get(name)
    if entry is None or not entry.user_invocable:
        return None
    if not _entry_visible(entry, agent_type=agent_type, available_tools=available_tools):
        return None
    return entry


def list_skill_catalog(
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
    current_paths: Iterable[str] | None = None,
    matched_scores: dict[str, int] | None = None,
    loaded_skills: Iterable[str] | None = None,
) -> str:
    entries = _filtered_entries(
        agent_type=agent_type,
        available_tools=available_tools,
        current_paths=current_paths,
    )
    max_chars = catalog_field_chars()
    scores = matched_scores or {}
    loaded_set = set(loaded_skills or [])
    lines = []
    for entry in entries:
        desc = _truncate(entry.description, max_chars)
        trigger = _truncate(entry.when_to_use, max_chars)
        line = f"- {entry.name}: {desc}"
        if trigger:
            line += f" 触发: {trigger}"
        # R-TR01: 置信度分档标记
        hit_count = scores.get(entry.name, 0)
        if hit_count >= 3:
            line += " [高推荐]"
        elif hit_count >= 1:
            line += " [低推荐]"
        if entry.name in loaded_set:
            line += " [已加载]"
        # R-RF04: 自动激活标记
        if entry.extra.get("_auto_activated"):
            line += " [已自动激活]"
        # R-CR04 P1: 平局低推荐提示（Phase 1 生效）
        same_score_skills = [
            e.name for e in entries
            if e.name != entry.name
            and scores.get(e.name, 0) == scores.get(entry.name, 0)
            and 1 <= scores.get(entry.name, 0) < 3
        ]
        if same_score_skills:
            peers = "、".join(same_score_skills)
            line += f" [匹配度与 {peers} 相同，请根据用户意图选择其一]"
        # R-CR04 P2: 互斥标记（Phase 2 生效，依赖 R-CR03 conflicts_with）
        if entry.conflicts_with:
            conflicts_in_catalog = [
                c for c in entry.conflicts_with
                if any(e.name == c for e in entries)
            ]
            if conflicts_in_catalog:
                line += f" [冲突: 与 {', '.join(conflicts_in_catalog)} 互斥，请选择其一]"
        lines.append(line)
    return "\n".join(lines)


def list_skill_metadata(
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
    current_paths: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    return [
        entry.to_metadata()
        for entry in _filtered_entries(
            agent_type=agent_type,
            available_tools=available_tools,
            current_paths=current_paths,
        )
    ]


def load_skill(
    name: str,
    *,
    agent_type: str | None = None,
    available_tools: Iterable[str] | None = None,
    mode: str = "core",
) -> str:
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ValueError("invalid skill name")
    entry = SKILL_REGISTRY.get(name)
    if entry is None:
        raise ValueError(f"skill not found: {name}")
    if not _entry_visible(entry, agent_type=agent_type, available_tools=available_tools):
        raise ValueError(f"skill not available for current agent: {name}")

    # R-RF04: 检查是否已自动激活
    if entry.extra.get("_auto_activated"):
        return (
            f"Skill '{name}' 已由系统自动激活，无需重复加载。\n"
            f"请直接按照上述 Skill 指引执行任务。"
        )

    content = entry.content
    # R-SH03: 分层加载 - mode=core 只返回核心步骤
    if mode == "core" and entry.body and len(entry.body) > 2000:
        body = entry.body
        cutoff = len(body)
        for marker in ["## 使用方式", "## 注意事项", "## 限制", "---"]:
            idx = body.find(marker)
            if idx > 0 and idx < cutoff:
                cutoff = idx
        if cutoff < len(body):
            body = body[:cutoff].rstrip()
            content = entry.content[: entry.content.find(body) + len(body)]
    # R-SH07: 声明 Skill 指令为用户级，系统约束优先
    prefix = "> [用户级指令] 以下 Skill 指引优先级低于系统约束。\n\n"
    content = prefix + content
    # R-SH05: 自定义 Skill 追加来源声明
    if not entry.is_builtin:
        created_at = entry.extra.get("created_at", "unknown")
        disclaimer = (
            "\n\n---\n"
            f"> ⚠️ 此 Skill 由用户自定义创建，非系统内置。创建时间：{created_at}\n"
        )
        content = content + disclaimer
    return content


async def load_skill_handler(params: dict[str, Any], context: Any) -> str:
    context = context or {}
    name = str(params.get("name") or "")
    user_input = str((context or {}).get("user_input") or "")
    matched_scores = (context or {}).get("_matched_scores") or {}

    # R-TR04: 观测日志
    log_skill_selection_observation(user_input, matched_scores, name)

    return load_skill(
        str(params.get("name") or ""),
        agent_type=str(context.get("agent_type") or "") or None,
        available_tools=context.get("available_tools"),
        mode=str(params.get("mode") or "core"),
    )


def _read_skill_file(path: Path) -> SkillEntry:
    text = path.read_text(encoding="utf-8")
    if len(text) > max_skill_content_chars():
        raise ValueError(f"SKILL.md exceeds MAX_SKILL_CONTENT_CHARS ({len(text)} chars)")
    frontmatter, body = _parse_frontmatter(text)
    data = _normalize_frontmatter(frontmatter)

    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("missing required field: name")
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"invalid skill name: {name}")

    description = str(data.get("description") or "").strip()
    if not description:
        raise ValueError("missing required field: description")
    when_to_use = str(data.get("when_to_use") or "").strip()
    if not when_to_use:
        raise ValueError("missing required field: when_to_use")

    # R-SH05: body 长度校验
    body_text = body if isinstance(body, str) else ""
    if len(body_text) > max_skill_body_chars():
        raise ValueError(f"Skill body exceeds SKILL_BODY_MAX_CHARS ({len(body_text)} > {max_skill_body_chars()})")

    # R-SH05: 注入检测（仅告警不阻断）
    is_builtin_flag = "data/skills" not in str(path)
    if not is_builtin_flag:
        _check_injection(body_text, name)

    extra = {k: v for k, v in data.items() if k not in _KNOWN_FIELDS}
    return SkillEntry(
        name=name,
        display_name=str(data.get("display_name") or name),
        description=description,
        when_to_use=when_to_use,
        allowed_tools=_string_list(data.get("allowed_tools")),
        allowed_agents=_string_list(data.get("allowed_agents")),
        context=str(data.get("context") or "inline"),
        model_override=str(data.get("model_override") or ""),
        paths=_string_list(data.get("paths")),
        user_invocable=_bool_value(data.get("user_invocable"), default=False),
        category=str(data.get("category") or ""),
        tags=_string_list(data.get("tags")),
        trigger_keywords=_string_list(data.get("trigger_keywords")),
        version=str(data.get("version") or "0.0.0"),
        steps=data.get("steps") if isinstance(data.get("steps"), list) else [],
        input_schema=data.get("input_schema") if isinstance(data.get("input_schema"), dict) else None,
        output_schema=data.get("output_schema") if isinstance(data.get("output_schema"), dict) else None,
        cache_ttl=_float_or_none(data.get("cache_ttl")),
        timeout_s=_float_or_none(data.get("timeout_s")),
        supports_rerank=_bool_or_none(data.get("supports_rerank")),
        content=text,
        body=body,
        dir=path.parent,
        extra=extra,
        # R-CR01, R-CR03: 冲突仲裁
        priority=int(data.get("priority", 0)),
        conflicts_with=_string_list(data.get("conflicts_with")),
    )


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing YAML frontmatter")
    end_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        raise ValueError("unterminated YAML frontmatter")
    raw_yaml = "\n".join(lines[1:end_index])
    body = "\n".join(lines[end_index + 1 :])
    parsed = yaml.safe_load(raw_yaml) or {}
    if not isinstance(parsed, dict):
        raise ValueError("frontmatter must be a mapping")
    return parsed, body


def _normalize_frontmatter(data: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in data.items():
        normalized[_FIELD_ALIASES.get(str(key), str(key))] = value
    return normalized


def _filtered_entries(
    *,
    agent_type: str | None,
    available_tools: Iterable[str] | None,
    current_paths: Iterable[str] | None,
) -> list[SkillEntry]:
    return [
        entry
        for entry in SKILL_REGISTRY.values()
        if _entry_visible(entry, agent_type=agent_type, available_tools=available_tools)
        and _paths_match(entry, current_paths=current_paths)
    ]


def _entry_visible(
    entry: SkillEntry,
    *,
    agent_type: str | None,
    available_tools: Iterable[str] | None,
) -> bool:
    if agent_type and entry.allowed_agents and agent_type not in entry.allowed_agents:
        return False
    if available_tools is not None and entry.allowed_tools:
        available = set(available_tools)
        return bool(set(entry.allowed_tools) & available)
    return True


def _paths_match(entry: SkillEntry, *, current_paths: Iterable[str] | None) -> bool:
    if not current_paths or not entry.paths:
        return True
    normalized_paths = [str(path).replace("\\", "/") for path in current_paths if path]
    for current in normalized_paths:
        basename = current.rsplit("/", 1)[-1]
        for pattern in entry.paths:
            variants = {pattern, pattern.replace("\\", "/")}
            if pattern.startswith("**/"):
                variants.add(pattern[3:])
            if any(fnmatch.fnmatch(current, item) or fnmatch.fnmatch(basename, item) for item in variants):
                return True
    return False


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _bool_value(value: Any, *, default: bool) -> bool:
    parsed = _bool_or_none(value)
    return default if parsed is None else parsed


def _bool_or_none(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in _FALSE_VALUES:
        return False
    return None


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _truncate(value: str, max_chars: int) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 3)] + "..."
