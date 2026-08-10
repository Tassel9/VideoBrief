"""环境 Profile 解析与配置路由。

R-PTS01: 通过 DOCFLOW_ENV 环境变量（dev / staging / production）一键切换整套工具集，
避免手动改 5+ 个环境变量和 JSON 配置文件。

设计原则：
- 模块级单例：环境 profile 在进程生命周期内不变
- 配置回退：profile 特定文件不存在时回退到默认文件
- 生产安全：production 环境强制关闭 MCP ad-hoc 命令
- 可测试性：提供 reset_for_testing() 和 override() 上下文管理器
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_VALID_ENVS = frozenset({"dev", "staging", "production"})
_DEFAULT_ENV = "production"

# ── 模块级单例 ────────────────────────────────────────────────────────────────

_env_profile_instance: Optional["EnvProfile"] = None


class EnvProfile:
    """环境 Profile：解析 DOCFLOW_ENV，提供默认值、配置路由和安全加固。"""

    PRODUCTION = "production"
    STAGING = "staging"
    DEV = "dev"

    def __init__(self, env: Optional[str] = None):
        raw = (env or os.getenv("DOCFLOW_ENV", "")).strip().lower()
        self.env = raw if raw in _VALID_ENVS else _DEFAULT_ENV
        if raw and raw not in _VALID_ENVS:
            logger.warning(
                "DOCFLOW_ENV=%r 不是有效值（有效值: %s），回退到 %s",
                raw,
                ", ".join(sorted(_VALID_ENVS)),
                _DEFAULT_ENV,
            )
        logger.info("EnvProfile 初始化: env=%s", self.env)

    # ── 环境判断 ──────────────────────────────────────────────────────────

    @property
    def is_production(self) -> bool:
        return self.env == self.PRODUCTION

    @property
    def is_staging(self) -> bool:
        return self.env == self.STAGING

    @property
    def is_dev(self) -> bool:
        return self.env == self.DEV

    # ── 工具系统默认值 ────────────────────────────────────────────────────

    @property
    def mcp_enabled(self) -> bool:
        """MCP 动态工具开关。dev/staging 默认开启，production 默认关闭。"""
        if self.is_dev or self.is_staging:
            default = "1"
        else:
            default = "0"
        return os.getenv("MCP_ENABLED", default).lower() in ("1", "true", "yes")

    @property
    def mcp_allow_adhoc(self) -> bool:
        """MCP ad-hoc 命令开关。production 强制关闭，不可被环境变量覆盖。"""
        if self.is_production:
            return False
        return os.getenv("MCP_ALLOW_ADHOC_COMMANDS", "1").lower() in ("1", "true", "yes")

    @property
    def skill_loading_enabled(self) -> bool:
        """Skill 加载开关。dev/staging 默认开启，production 默认开启（稳定 Skill 仍需）。"""
        default = "1"
        return os.getenv("SKILL_LOADING_ENABLED", default).lower() not in ("0", "false", "no")

    @property
    def skill_customization_enabled(self) -> bool:
        """自定义 Skill 开关。production 默认关闭（安全考虑）。"""
        if self.is_production:
            default = "0"
        else:
            default = "1"
        return os.getenv("SKILL_CUSTOMIZATION_ENABLED", default).lower() not in ("0", "false", "no")

    @property
    def router_enabled(self) -> bool:
        """执行路由开关。所有环境默认开启。"""
        return os.getenv("ROUTER_ENABLED", "1").lower() not in ("0", "false", "no")

    @property
    def critic_enabled(self) -> bool:
        """Critic 审查开关。production 默认关闭（减少延迟）。"""
        if self.is_production:
            default = "0"
        else:
            default = "0"
        return os.getenv("CRITIC_ENABLED", default).lower() in ("1", "true", "yes")

    # ── 配置文件路由 ──────────────────────────────────────────────────────

    def resolve_config_path(self, base_path: str) -> Path:
        """按 profile 路由配置文件路径。

        规则：
        - 先查找 {base}.{env}.{ext}（如 mcp_servers.dev.json）
        - 不存在则回退到 {base}.{ext}（如 mcp_servers.json）
        - 相对路径相对于项目根目录解析

        Args:
            base_path: 基础配置文件路径（相对或绝对）

        Returns:
            解析后的 Path 对象

        Example:
            >>> profile.resolve_config_path("config/mcp_servers.json")
            # DOCFLOW_ENV=dev 时返回 config/mcp_servers.dev.json（如存在）
            # 否则返回 config/mcp_servers.json
        """
        p = Path(base_path)
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[1] / p

        env_path = p.with_name(f"{p.stem}.{self.env}{p.suffix}")
        if env_path.exists():
            logger.debug("使用 profile 特定配置: %s", env_path)
            return env_path

        logger.debug("profile 特定配置不存在 %s，回退到 %s", env_path, p)
        return p

    # ── 摘要 ──────────────────────────────────────────────────────────────

    def summary(self) -> dict:
        """返回 profile 关键配置的摘要，供启动日志使用。"""
        return {
            "env": self.env,
            "is_production": self.is_production,
            "mcp_enabled": self.mcp_enabled,
            "mcp_allow_adhoc": self.mcp_allow_adhoc,
            "skill_loading_enabled": self.skill_loading_enabled,
            "skill_customization_enabled": self.skill_customization_enabled,
            "router_enabled": self.router_enabled,
            "critic_enabled": self.critic_enabled,
        }


# ── 模块级 API ────────────────────────────────────────────────────────────────


def get_env_profile() -> EnvProfile:
    """获取当前进程的 EnvProfile 实例（懒初始化）。"""
    global _env_profile_instance
    if _env_profile_instance is None:
        _env_profile_instance = EnvProfile()
    return _env_profile_instance


def reset_for_testing(env: Optional[str] = None) -> EnvProfile:
    """重置 EnvProfile 实例（仅用于测试）。"""
    global _env_profile_instance
    if env is not None:
        os.environ["DOCFLOW_ENV"] = env
    elif "DOCFLOW_ENV" in os.environ:
        del os.environ["DOCFLOW_ENV"]
    _env_profile_instance = None
    return get_env_profile()


@contextmanager
def override_env(env: str):
    """临时覆盖 DOCFLOW_ENV 的上下文管理器（仅用于测试）。

    Example:
        with override_env("dev"):
            profile = get_env_profile()
            assert profile.is_dev
    """
    old = os.environ.get("DOCFLOW_ENV")
    os.environ["DOCFLOW_ENV"] = env
    global _env_profile_instance
    _env_profile_instance = None
    try:
        yield get_env_profile()
    finally:
        if old is not None:
            os.environ["DOCFLOW_ENV"] = old
        else:
            os.environ.pop("DOCFLOW_ENV", None)
        _env_profile_instance = None
