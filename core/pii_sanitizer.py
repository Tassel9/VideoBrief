"""输入侧 PII 检测与脱敏器（Input PII Sanitizer — R-DP01）。

在用户输入进入 LLM / 工具调用之前，用正则 + 可选 NER 模型识别并脱敏 PII 实体。
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .pii_patterns import (
    PIIType,
    PIIEntity,
    PIIPattern,
    PII_REGEX_PATTERNS,
    NER_PII_TYPES,
)
from .pii_mapping_store import PIIMappingStore

logger = logging.getLogger(__name__)


@dataclass
class PIISanitizeResult:
    """PII 脱敏结果"""
    sanitized_text: str
    entities: List[PIIEntity] = field(default_factory=list)
    mapping_id: str = ""
    pii_detected: bool = False
    latency_ms: float = 0.0


class PIISanitizer:
    """PII 检测与脱敏器。

    策略（通过 PII_SANITIZE_STRATEGY 配置）：
      - substitution: 占位符替换（不可逆），如 [PHONE_abc123]
      - pseudonymization: 假名化（可逆），同一实体始终同一假名，映射表加密存储
      - generalization: 泛化，本期暂不实现

    用法::

        sanitizer = PIISanitizer.from_config()
        result = sanitizer.sanitize(user_message)
        # result.sanitized_text 是脱敏后的文本
    """

    def __init__(
        self,
        *,
        strategy: str = "substitution",
        ner_enabled: bool = False,
        ner_model_name: str = "",
        mapping_store: Optional[PIIMappingStore] = None,
    ):
        self._strategy = strategy
        self._ner_enabled = ner_enabled
        self._ner_model_name = ner_model_name
        self._mapping_store = mapping_store or PIIMappingStore()
        self._ner_model: Any = None  # 延迟加载

    @classmethod
    def from_config(cls) -> "PIISanitizer":
        """从环境变量创建 PIISanitizer 实例。"""
        return cls(
            strategy=os.getenv("PII_SANITIZE_STRATEGY", "substitution"),
            ner_enabled=os.getenv("PII_NER_ENABLED", "0").lower()
            in ("1", "true", "yes"),
            ner_model_name=os.getenv("PII_NER_MODEL", "bert-base-chinese-ner"),
        )

    # ── 公开 API ──────────────────────────────────────────────────────────

    def sanitize(self, text: str) -> PIISanitizeResult:
        """对文本执行 PII 检测与脱敏。

        流程：正则扫描 → NER 扫描（可选）→ 去重合并 → 替换 → 存储映射表
        """
        t0 = time.monotonic()
        entities: List[PIIEntity] = []

        # 1. 正则扫描
        entities.extend(self._scan_regex(text))

        # 2. NER 扫描（可选）
        if self._ner_enabled:
            try:
                entities.extend(self._scan_ner(text))
            except Exception as ex:
                logger.warning(
                    "NER PII scan failed, fallback to regex-only: %s", ex
                )

        if not entities:
            return PIISanitizeResult(
                sanitized_text=text,
                pii_detected=False,
                latency_ms=(time.monotonic() - t0) * 1000,
            )

        # 3. 去重合并（按位置排序，移除重叠）
        entities = self._deduplicate(entities)

        # 4. 替换
        sanitized = self._apply_sanitization(text, entities)

        # 5. 存储映射表（pseudonymization 模式）
        mapping_id = ""
        if self._strategy == "pseudonymization":
            mapping_id = self._mapping_store.save(entities)

        return PIISanitizeResult(
            sanitized_text=sanitized,
            entities=entities,
            mapping_id=mapping_id,
            pii_detected=True,
            latency_ms=(time.monotonic() - t0) * 1000,
        )

    def restore(self, sanitized_text: str, mapping_id: str) -> str:
        """从加密映射表恢复原始文本（仅 pseudonymization 模式）。"""
        if self._strategy != "pseudonymization":
            raise ValueError("restore 仅在 pseudonymization 策略下可用")
        mapping = self._mapping_store.load(mapping_id)
        if not mapping:
            raise ValueError(f"映射表不存在或已过期: {mapping_id}")
        result = sanitized_text
        for placeholder, original in mapping.items():
            result = result.replace(placeholder, original)
        return result

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _scan_regex(self, text: str) -> List[PIIEntity]:
        """正则扫描 PII 实体。"""
        entities: List[PIIEntity] = []
        for pii_type, pii_pattern in PII_REGEX_PATTERNS.items():
            for match in pii_pattern.pattern.finditer(text):
                value = match.group(0)
                # 可选的校验函数
                if pii_pattern.validator and not pii_pattern.validator(value):
                    continue
                entities.append(PIIEntity(
                    type=pii_type,
                    original_text=value,
                    start_pos=match.start(),
                    end_pos=match.end(),
                    confidence=1.0,
                    source="regex",
                ))
        return entities

    def _scan_ner(self, text: str) -> List[PIIEntity]:
        """NER 模型扫描 PII 实体（人名/地址等）。"""
        if self._ner_model is None:
            self._load_ner_model()
        if self._ner_model is None:
            return []
        # NER 推理 → PIIEntity 列表（具体实现依赖所选 NER 框架）
        return []

    def _load_ner_model(self) -> None:
        """延迟加载 NER 模型。"""
        try:
            logger.info("Loading NER model: %s", self._ner_model_name)
            # 具体模型加载代码取决于所选 NER 框架
            # 预留：self._ner_model = load_ner_pipeline(self._ner_model_name)
            self._ner_model = None
        except Exception as ex:
            logger.warning("NER model load failed: %s", ex)
            self._ner_model = None

    def _deduplicate(self, entities: List[PIIEntity]) -> List[PIIEntity]:
        """去重合并：按位置排序，移除重叠区域中优先级低的实体。"""
        if not entities:
            return []

        import re as _re

        def _priority(e: PIIEntity) -> int:
            pattern = PII_REGEX_PATTERNS.get(e.type)
            return pattern.priority if pattern else 0

        sorted_entities = sorted(
            entities, key=lambda e: (e.start_pos, -_priority(e))
        )
        result: List[PIIEntity] = []
        for entity in sorted_entities:
            overlap = False
            for existing in result:
                if (
                    entity.start_pos < existing.end_pos
                    and entity.end_pos > existing.start_pos
                ):
                    overlap = True
                    break
            if not overlap:
                result.append(entity)
        return result

    def _apply_sanitization(
        self, text: str, entities: List[PIIEntity]
    ) -> str:
        """应用脱敏策略，替换文本中的 PII 实体（从后往前替换）。"""
        result = text
        for entity in sorted(entities, key=lambda e: e.end_pos, reverse=True):
            placeholder = self._make_placeholder(entity)
            entity.placeholder = placeholder
            result = (
                result[:entity.start_pos]
                + placeholder
                + result[entity.end_pos:]
            )
        return result

    def _make_placeholder(self, entity: PIIEntity) -> str:
        """生成占位符。"""
        if self._strategy == "pseudonymization":
            # 假名化：同一原始值 → 同一假名
            stable_hash = hashlib.sha256(
                f"{entity.type.value}:{entity.original_text}".encode()
            ).hexdigest()[:12]
            return f"[{entity.type.value.upper()}_{stable_hash}]"
        else:
            # substitution：简单占位符
            short_hash = hashlib.md5(
                f"{entity.type.value}:{entity.original_text}:{entity.start_pos}".encode()
            ).hexdigest()[:8]
            return f"[{entity.type.value.upper()}_{short_hash}]"
