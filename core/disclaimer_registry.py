"""
定制化免责声明注册表（R-DRS03）

从 YAML 加载模板，支持热更新、变量替换、Fallback 链：
  1. 精确匹配：{domain}_{risk_level}
  2. 同领域通用：{domain}_default
  3. 全局通用：general_default
"""

from __future__ import annotations

import logging
import os
from datetime import date
from typing import Dict

import yaml

from core.domain_risk_classifier import (
    DomainCategory, RiskLevel, domain_cn, risk_level_cn,
)

logger = logging.getLogger(__name__)


class DisclaimerRegistry:
    """定制化免责声明注册表。"""

    def __init__(self, config_path: str = ""):
        if not config_path:
            config_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "domain_risk", "disclaimers.yaml",
            )
        self._config_path = config_path
        self._templates: Dict[str, str] = {}
        self._load()

    def get(self, domain: DomainCategory, risk_level: RiskLevel) -> str:
        """获取免责声明。Fallback 链: 精确 → 同领域通用 → 全局通用。"""
        # 1. 精确匹配
        key = f"{domain.value}_{risk_level.value}"
        template = self._templates.get(key)
        if template:
            return self._resolve_variables(template, domain, risk_level)

        # 2. 同领域通用
        domain_key = f"{domain.value}_default"
        template = self._templates.get(domain_key)
        if template:
            return self._resolve_variables(template, domain, risk_level)

        # 3. 全局通用
        template = self._templates.get("general_default")
        if template:
            return self._resolve_variables(template, domain, risk_level)

        # 4. 硬编码 fallback
        return (
            f"【{domain_cn(domain)}信息说明】\n"
            f"以上内容基于通用知识，不构成专业建议。\n"
            f"如有具体问题，建议咨询相关专业人士。"
        )

    def reload(self) -> None:
        """热加载 YAML 配置。"""
        self._load()
        logger.info("免责声明模板已热加载（共 %d 个）", len(self._templates))

    # ── 内部 ──────────────────────────────────────────────────────────────

    def _load(self) -> None:
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            self._templates = {}
            for key, entry in (data.get("disclaimers", {}) or {}).items():
                if isinstance(entry, dict):
                    self._templates[key] = entry.get("template", "")
                elif isinstance(entry, str):
                    self._templates[key] = entry
        except FileNotFoundError:
            logger.info("免责声明配置文件不存在 %s，使用内置 fallback", self._config_path)
            self._templates = {}
        except Exception as ex:
            logger.warning("加载免责声明模板失败 %s: %s", self._config_path, ex)
            self._templates = {}

    @staticmethod
    def _resolve_variables(template: str, domain: DomainCategory,
                           risk_level: RiskLevel) -> str:
        return template.replace("{domain_name}", domain_cn(domain)) \
                       .replace("{risk_level_name}", risk_level_cn(risk_level)) \
                       .replace("{current_date}", date.today().isoformat())
