"""Skill 启用/禁用状态的持久化配置管理。

Phase 1 (R-SC02): 对标 Codex config.toml 的 [[skills.config]] 持久化。
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Dict

logger = logging.getLogger(__name__)

SKILL_CONFIG_PATH = Path(__file__).resolve().parents[1] / "data" / "skills" / "skill_config.json"
_lock = threading.Lock()


def _resolve_skill_config_path() -> Path:
    """按 DOCFLOW_ENV profile 解析 Skill 配置路径。"""
    try:
        from core.env_profile import get_env_profile
        return get_env_profile().resolve_config_path(str(SKILL_CONFIG_PATH))
    except Exception:
        return SKILL_CONFIG_PATH


def load_skill_config() -> Dict[str, bool]:
    """加载持久化的 Skill 启用状态。返回 {skill_name: enabled}。"""
    config_path = _resolve_skill_config_path()
    if not config_path.exists():
        return {}
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            logger.warning("skill_config.json is not a dict, resetting")
            return {}
        return {k: bool(v) for k, v in data.items()}
    except (json.JSONDecodeError, OSError) as ex:
        logger.warning("failed to load skill_config.json: %s", ex)
        return {}


def save_skill_config(config: Dict[str, bool]) -> None:
    """保存 Skill 启用状态到持久化文件（原子写入）。"""
    config_path = _resolve_skill_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(config_path)  # 原子替换，不产生损坏文件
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
