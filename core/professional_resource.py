"""
专业资源库（R-DRS06）

维护经过审核的专业资源：官方机构、协会、热线等。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

import yaml

from core.domain_risk_classifier import DomainCategory

logger = logging.getLogger(__name__)


@dataclass
class Resource:
    name: str
    contact: str = ""
    url: str = ""
    description: str = ""
    availability: str = ""
    last_verified: str = ""
    category: str = ""


class ProfessionalResourceLibrary:
    """专业资源库。"""

    def __init__(self, config_path: str = ""):
        if not config_path:
            config_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "domain_risk", "professional_resources.yaml",
            )
        self._config_path = config_path
        self._resources: Dict[str, Dict[str, List[Resource]]] = {}
        self._load()

    def get_resources(self, domain: DomainCategory,
                      category: Optional[str] = None) -> List[Resource]:
        """查询资源。category: emergency / consultation / official"""
        domain_resources = self._resources.get(domain.value, {})
        if category:
            return list(domain_resources.get(category, []))
        all_resources: List[Resource] = []
        for cat_resources in domain_resources.values():
            all_resources.extend(cat_resources)
        return all_resources

    def format_for_response(self, resources: List[Resource],
                            format: str = "markdown") -> str:
        """格式化为可嵌入回答的文本。"""
        if not resources:
            return ""
        lines = ["**专业资源参考：**", ""]
        for r in resources:
            if r.contact:
                lines.append(f"- 📞 {r.name}：{r.contact} — {r.description}")
            elif r.url:
                lines.append(f"- 🔗 [{r.name}]({r.url}) — {r.description}")
            else:
                lines.append(f"- {r.name} — {r.description}")
            if r.availability:
                lines[-1] += f"（{r.availability}）"
        return "\n".join(lines)

    def reload(self) -> None:
        self._load()
        total = sum(
            len(r) for domain_data in self._resources.values()
            for r in domain_data.values()
        )
        logger.info("专业资源库已热加载（共 %d 条）", total)

    def _load(self) -> None:
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            logger.info("专业资源库配置文件不存在: %s", self._config_path)
            self._resources = {}
            return
        except Exception as ex:
            logger.warning("加载专业资源库失败: %s", ex)
            self._resources = {}
            return

        self._resources = {}
        raw_resources = data.get("resources", {})
        for domain_key, categories in raw_resources.items():
            domain_data: Dict[str, List[Resource]] = {}
            for cat_key, items in (categories or {}).items():
                resource_list: List[Resource] = []
                for item in (items or []):
                    if isinstance(item, dict):
                        resource_list.append(Resource(
                            name=str(item.get("name", "")),
                            contact=str(item.get("contact", "")),
                            url=str(item.get("url", "")),
                            description=str(item.get("description", "")),
                            availability=str(item.get("availability", "")),
                            last_verified=str(item.get("last_verified", "")),
                            category=cat_key,
                        ))
                domain_data[cat_key] = resource_list
            self._resources[domain_key] = domain_data
