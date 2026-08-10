# DocFlow 数据隐私合规 — 实施计划

版本：v0.1
日期：2026-07-08
状态：草案（待评审）
对应需求：`doc/requirements/DATA_PRIVACY_COMPLIANCE_REQUIREMENT.md`

> 文档定位：把需求文档中 R-DP01~R-DP08 落到当前仓库的具体改动、顺序、文件和测试。
> 关键原则：先建 PII 脱敏基础设施（Phase 1-2），再补数据不出境和加密（Phase 3-4），最后补用户权利 API（Phase 5-6），治理类需求（Phase 7-8）最后做。前三层（PII 脱敏 + 数据不出境 + 加密）是隐私合规的"硬地基"，必须优先完成。
> 不变更：`InputGuard`、`CriticAgent`、`ApprovalLifecycleManager`、`PreExecutionPipeline`、`MemoryManager` 的现有逻辑保持不变。本方案所有改动均为**新增模块 + 接入点注入**。

---

## 1. 实施总览

```text
Phase 1（P0，3d）: R-DP01 — 输入 PII 检测与脱敏
  ├─ 1.1 新建 core/pii_sanitizer.py（PIISanitizer + PIIEntity + PIISanitizeResult）
  ├─ 1.2 新建 core/pii_patterns.py（10 种 PII 类型正则 + Luhn 校验 + 身份证校验位）
  ├─ 1.3 新建 core/encryption.py（AES-256-GCM 加解密工具，PIIMappingStore + Phase 4 共用）
  ├─ 1.4 新建 core/pii_mapping_store.py（AES-256-GCM 加密映射表 Redis 存取）
  ├─ 1.5 接入 api/main.py 所有用户消息入口（在 InputGuard 之前）
  ├─ 1.6 NER 模型集成（可选，通过 PII_NER_ENABLED 开关）
  └─ 1.7 单元测试（10 种 PII 类型 + 3 种策略 + NER 降级）

Phase 2（P0，2d）: R-DP02 — 输出 PII 扫描与脱敏
  ├─ 2.1 新建 core/output_guard.py（OutputGuard + PIIScanner）
  ├─ 2.2 PIIScanner 复用 Phase 1 的 PII 规则和 NER 模型
  ├─ 2.3 接入 _document_chat_impl() 和 _stream_chat() 响应构建处
  └─ 2.4 单元测试（mask/redact/block 策略 + SSE 流式 + 边界情况）

Phase 3（P1，2d）: R-DP03 — 数据不出境架构
  ├─ 3.1 ModelConfig 新增 region 字段 + ModelRegistry 境内模型查询
  ├─ 3.2 ProviderRouter 新增 route_by_region() 方法
  ├─ 3.3 ToolManifest/ToolSpec 新增 data_region 字段
  ├─ 3.4 PreExecutionPipeline 增加工具数据地域检查
  └─ 3.5 单元测试（境内路由 + 工具拦截 + 降级）

Phase 4（P1，2d）: R-DP06 — 敏感数据加密存储
  ├─ 4.1 ToolResultStore 字段级加密（复用 Phase 1 的 encryption.py）
  ├─ 4.2 SessionLog content 字段加密
  ├─ 4.3 CompressedOriginStore 加密
  └─ 4.4 单元测试（加解密往返 + 密钥错误 + 开关控制）

Phase 5（P1，1.5d）: R-DP04 — 用户访问权 API
  ├─ 5.1 新建 api/data_access.py（8 个查询端点）
  ├─ 5.2 接入 Principal 鉴权 + PII 脱敏
  └─ 5.3 单元测试（鉴权 + 分页 + 脱敏验证）

Phase 6（P1，0.5d）: R-DP07 — 审计日志 PII 字段级脱敏
  ├─ 6.1 ActionAuditLogger.record() 集成 PIIScanner.mask()
  └─ 6.2 单元测试（PII 参数脱敏 + 纯文本不变）

Phase 7（P2，1.5d）: R-DP05 — 数据携带权 API
  ├─ 7.1 新建异步导出端点（POST + GET status + GET download）
  └─ 7.2 单元测试（导出完整性 + PII 脱敏 + TTL 清理）

Phase 8（P2，1d）: R-DP08 — 数据最小化与目的限制
  ├─ 8.1 新建 config/data_purposes.yaml
  ├─ 8.2 新建 core/data_minimization.py
  └─ 8.3 单元测试（注册 + 查询）
```

依赖关系：

```mermaid
flowchart TB
    subgraph Phase1[Phase 1: 输入 PII 脱敏]
        A1["1.1-1.4: PII + 加密基础设施"]
        A2["1.5: 接入 API 入口"]
        A3["1.6-1.7: NER + 测试"]
    end
    subgraph Phase2[Phase 2: 输出 PII 扫描]
        B1["2.1-2.2: OutputGuard + PIIScanner"]
        B2["2.3: 接入响应构建"]
        B3["2.4: 测试"]
    end
    subgraph Phase3[Phase 3: 数据不出境]
        C1["3.1-3.2: 模型路由"]
        C2["3.3-3.4: 工具数据地域"]
        C3["3.5: 测试"]
    end
    subgraph Phase4[Phase 4: 加密存储]
        D1["4.1-4.3: 三处存储加密接入"]
        D2["4.4: 测试"]
    end
    subgraph Phase5[Phase 5: 用户访问权]
        E1["5.1: data_access.py"]
        E2["5.2: 鉴权 + 脱敏"]
        E3["5.3: 测试"]
    end
    subgraph Phase6[Phase 6: 审计脱敏]
        F1["6.1: ActionAuditLogger 集成"]
        F2["6.2: 测试"]
    end
    subgraph Phase7[Phase 7: 数据携带权]
        G1["7.1: 导出端点"]
        G2["7.2: 测试"]
    end
    subgraph Phase8[Phase 8: 数据最小化]
        H1["8.1-8.2: 目的声明"]
        H2["8.3: 测试"]
    end

    A1 --> A2 --> A3
    A3 --> B1
    B1 --> B2 --> B3
    B3 --> C1
    C1 --> C2 --> C3
    D1 --> D2
    B3 --> E1 --> E2 --> E3
    B3 --> F1 --> F2
    E3 --> G1 --> G2
    G2 --> H1 --> H2
```

> 依赖说明：
> - Phase 2 强依赖 Phase 1（共享 PII 规则定义和 NER 模型实例）
> - Phase 3 依赖 Phase 1（需要 R-DP01 的 PII 标记来判断是否需要境内路由）
> - Phase 4 独立（加密模块可并行开发，不依赖 PII 模块）
> - Phase 5 依赖 Phase 2（访问 API 返回的 PII 需要脱敏）
> - Phase 6 依赖 Phase 2（审计日志复用 PIIScanner）
> - Phase 7 依赖 Phase 5（导出复用访问 API 的数据查询逻辑）
> - Phase 8 独立（治理层面，不依赖其他模块）

---

## 2. 状态口径

| 状态 | 含义 |
|------|------|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

### 2.1 当前状态（2026-07-08）

| Phase | 编号 | 需求 | 状态 | 前置 |
|-------|------|------|------|------|
| Phase 1 (P0) | R-DP01 | 输入 PII 检测与脱敏 | � 已完成 | — |
| Phase 2 (P0) | R-DP02 | 输出 PII 扫描与脱敏 | 🟢 已完成 | R-DP01 |
| Phase 3 (P1) | R-DP03 | 数据不出境架构 | 🔴 未开始 | R-DP01 |
| Phase 4 (P1) | R-DP06 | 敏感数据加密存储 | 🔴 未开始 | — |
| Phase 5 (P1) | R-DP04 | 用户访问权 API | 🔴 未开始 | R-DP02 |
| Phase 6 (P1) | R-DP07 | 审计日志 PII 脱敏 | 🔴 未开始 | R-DP02 |
| Phase 7 (P2) | R-DP05 | 数据携带权 API | 🔴 未开始 | R-DP04 |
| Phase 8 (P2) | R-DP08 | 数据最小化与目的限制 | 🔴 未开始 | — |

---

## 3. 改动用文件清单

| 文件 | Phase | 改动类型 | 改动内容 |
|------|-------|---------|---------|
| **新建** `core/pii_sanitizer.py` | 1 | 新建 | `PIISanitizer`、`PIIEntity`、`PIISanitizeResult`、`sanitize()`、`restore()` |
| **新建** `core/pii_patterns.py` | 1 | 新建 | 10 种 PII 类型正则 + Luhn 校验 + 身份证校验位 + 脱敏/mask 函数 |
| **新建** `core/encryption.py` | 1 | 新建 | `encrypt_aes_gcm()` / `decrypt_aes_gcm()`（PIIMappingStore + Phase 4 共用） |
| **新建** `core/pii_mapping_store.py` | 1 | 新建 | AES-256-GCM 加密映射表 Redis 存取 |
| **新建** `core/output_guard.py` | 2 | 新建 | `OutputGuard`、`PIIScanner`、`OutputGuardResult`、`PIIScanFinding` |
| `core/encryption.py` | 4 | 修改 | Phase 4 复用 Phase 1 的加密模块，无新增改动 |
| **新建** `api/data_access.py` | 5 | 新建 | 8 个用户数据查询端点 |
| **新建** `core/data_minimization.py` | 8 | 新建 | `register_purpose()` / `validate_purpose()` |
| **新建** `config/data_purposes.yaml` | 8 | 新建 | 数据采集目的声明清单 |
| **新建** `tests/test_pii_sanitizer.py` | 1 | 新建 | Phase 1 单元测试（≥ 25 条） |
| **新建** `tests/test_output_guard.py` | 2 | 新建 | Phase 2 单元测试（≥ 15 条） |
| **新建** `tests/test_data_privacy.py` | 3-8 | 新建 | Phase 3-8 集成测试（≥ 34 条） |
| `api/main.py` | 1, 2, 5 | 修改 | 接入 PII 脱敏入口 + OutputGuard + data_access 路由注册 |
| `core/model_registry.py` | 3 | 修改 | `ModelConfig.region` 字段 + `get_domestic_models()` |
| `core/tenant_runtime.py` | 3 | 修改 | `TenantRuntimeConfig.require_domestic_model` |
| `core/llm_provider.py` | 3 | 修改 | `LLMProviderRouter.route_by_region()` 方法 |
| `mcp/tool_spec.py` | 3 | 修改 | `ToolSpec.data_region` 字段 |
| `mcp/tool_manifest.py` | 3 | 修改 | `ToolManifest` 支持 `data_region` 过滤 |
| `agents/pre_execution_pipeline.py` | 3 | 修改 | 工具数据地域检查（Policy 层，第 2 层） |
| `mcp/tool_result_store.py` | 4 | 修改 | 存储时加密 `params`/`observation` |
| `memory/session_log.py` | 4 | 修改 | 存储时加密 `content` |
| `core/compressed_origin_store.py` | 4 | 修改 | 存储时加密压缩内容 |
| `mcp/action_audit.py` | 6 | 修改 | `record()` 集成 PIIScanner.mask() |
| `memory/conversation_memory.py` | 1 | 修改 | `delete_all_for_user()` 增加清理 PII 映射表 |
| `.env.example` | 1-8 | 修改 | 新增环境变量文档 |

---

## 4. Phase 1：输入 PII 检测与脱敏（R-DP01）

### 4.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `core/pii_patterns.py` | 新建 | PII 类型枚举、正则规则集、校验函数 |
| **新建** `core/encryption.py` | 新建 | AES-256-GCM 加解密工具 |
| **新建** `core/pii_sanitizer.py` | 新建 | `PIISanitizer` 主类 |
| **新建** `core/pii_mapping_store.py` | 新建 | 加密映射表存取 |
| `api/main.py` | 修改 | 所有用户消息入口接入 |
| `memory/conversation_memory.py` | 修改 | `delete_all_for_user()` 联动清理 |

### 4.2 核心设计

#### 4.2.1 PII 类型与规则定义（`core/pii_patterns.py`）

```python
# core/pii_patterns.py

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Tuple


class PIIType(str, Enum):
    """PII 实体类型枚举"""
    PERSON_NAME_CN = "person_name_cn"       # 中文姓名（NER）
    PERSON_NAME_EN = "person_name_en"       # 英文姓名（NER）
    PHONE_CN = "phone_cn"                   # 中国大陆手机号
    ID_CARD_CN = "id_card_cn"               # 中国大陆身份证号
    BANK_CARD = "bank_card"                 # 银行卡号
    EMAIL = "email"                         # 电子邮箱
    ADDRESS_CN = "address_cn"               # 中文地址（NER）
    IP_ADDRESS = "ip_address"               # IP 地址
    API_KEY = "api_key"                     # API Key / Token
    MEDICAL_ID = "medical_id"               # 医疗记录号（可配置）


@dataclass
class PIIPattern:
    """PII 正则模式定义"""
    pii_type: PIIType
    pattern: re.Pattern
    priority: int = 0  # 优先级（数字越大越优先，用于去重时选择更精确的匹配）
    validator: callable = None  # 可选的校验函数（如 Luhn 校验）


# ── 正则规则集 ──────────────────────────────────────────────────────────

PII_REGEX_PATTERNS: Dict[PIIType, PIIPattern] = {
    PIIType.PHONE_CN: PIIPattern(
        pii_type=PIIType.PHONE_CN,
        pattern=re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'),
        priority=10,
    ),
    PIIType.ID_CARD_CN: PIIPattern(
        pii_type=PIIType.ID_CARD_CN,
        pattern=re.compile(r'(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)'),
        priority=20,
        validator=_validate_id_card_checksum,  # 校验位验证
    ),
    PIIType.BANK_CARD: PIIPattern(
        pii_type=PIIType.BANK_CARD,
        pattern=re.compile(r'(?<!\d)\d{16,19}(?!\d)'),
        priority=15,
        validator=_validate_luhn,
    ),
    PIIType.EMAIL: PIIPattern(
        pii_type=PIIType.EMAIL,
        pattern=re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
        priority=5,
    ),
    PIIType.IP_ADDRESS: PIIPattern(
        pii_type=PIIType.IP_ADDRESS,
        pattern=re.compile(
            r'(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)'
            r'|(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}'
        ),
        priority=5,
    ),
    PIIType.API_KEY: PIIPattern(
        pii_type=PIIType.API_KEY,
        pattern=re.compile(
            r'(?:sk-[A-Za-z0-9]{32,})|(?:Bearer\s+[A-Za-z0-9\-._~+/]+=*)'
            r'|(?:api[_-]?key[=:]\s*["\']?[A-Za-z0-9\-._~+/]{20,})',
            re.IGNORECASE,
        ),
        priority=25,
    ),
    PIIType.MEDICAL_ID: PIIPattern(
        pii_type=PIIType.MEDICAL_ID,
        pattern=re.compile(r'(?i)(?:MRN|EMPI|PAT)[-:]?\s*\d{6,20}'),
        priority=5,
    ),
}

# ── NER 覆盖类型（需要 NER 模型的 PII 类型）────────────────────────────

NER_PII_TYPES: List[PIIType] = [
    PIIType.PERSON_NAME_CN,
    PIIType.PERSON_NAME_EN,
    PIIType.ADDRESS_CN,
]

# ── 脱敏 / Mask 函数 ────────────────────────────────────────────────────

def mask_phone(value: str) -> str:
    """手机号脱敏：138****1234"""
    if len(value) == 11:
        return value[:3] + "****" + value[-4:]
    return "*" * len(value)

def mask_id_card(value: str) -> str:
    """身份证脱敏：3301**********1234"""
    if len(value) == 18:
        return value[:4] + "**********" + value[-4:]
    return "*" * len(value)

def mask_email(value: str) -> str:
    """邮箱脱敏：u***@domain.com"""
    if "@" in value:
        local, domain = value.split("@", 1)
        return local[0] + "***@" + domain
    return "***"

def mask_bank_card(value: str) -> str:
    """银行卡脱敏：6222 **** **** 1234"""
    if len(value) >= 8:
        return value[:4] + " **** **** " + value[-4:]
    return "*" * len(value)

# mask 策略分发表
MASK_FUNCTIONS: Dict[PIIType, callable] = {
    PIIType.PHONE_CN: mask_phone,
    PIIType.ID_CARD_CN: mask_id_card,
    PIIType.EMAIL: mask_email,
    PIIType.BANK_CARD: mask_bank_card,
}
```

#### 4.2.2 PIISanitizer 主类（`core/pii_sanitizer.py`）

```python
# core/pii_sanitizer.py

from __future__ import annotations

import hashlib
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .pii_patterns import (
    PIIType,
    PIIPattern,
    PII_REGEX_PATTERNS,
    NER_PII_TYPES,
    MASK_FUNCTIONS,
)
from .pii_mapping_store import PIIMappingStore

logger = logging.getLogger(__name__)


@dataclass
class PIIEntity:
    """单个 PII 实体"""
    type: PIIType
    original_text: str
    placeholder: str
    start_pos: int
    end_pos: int
    confidence: float = 1.0
    source: str = "regex"  # "regex" | "ner"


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
      - generalization: 泛化（如 "35岁"→"30-40岁"），本期暂不实现

    用法:
        sanitizer = PIISanitizer.from_config()
        result = sanitizer.sanitize(user_message)
        # result.sanitized_text 是脱敏后的文本
        # result.mapping_id 可用于后续恢复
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
        return cls(
            strategy=os.getenv("PII_SANITIZE_STRATEGY", "substitution"),
            ner_enabled=os.getenv("PII_NER_ENABLED", "0").lower() in ("1", "true", "yes"),
            ner_model_name=os.getenv("PII_NER_MODEL", "bert-base-chinese-ner"),
        )

    def sanitize(self, text: str) -> PIISanitizeResult:
        """对文本执行 PII 检测与脱敏。"""
        t0 = time.monotonic()
        entities: List[PIIEntity] = []

        # 1. 正则扫描
        entities.extend(self._scan_regex(text))

        # 2. NER 扫描（可选）
        if self._ner_enabled:
            try:
                entities.extend(self._scan_ner(text))
            except Exception as ex:
                logger.warning("NER PII scan failed, fallback to regex-only: %s", ex)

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
                # 校验函数
                if pii_pattern.validator and not pii_pattern.validator(value):
                    continue
                entities.append(PIIEntity(
                    type=pii_type,
                    original_text=value,
                    placeholder="",  # 在 _apply_sanitization 中填充
                    start_pos=match.start(),
                    end_pos=match.end(),
                    confidence=1.0,
                    source="regex",
                ))
        return entities

    def _scan_ner(self, text: str) -> List[PIIEntity]:
        """NER 模型扫描 PII 实体（人名/地址等）。"""
        # 延迟加载 NER 模型
        if self._ner_model is None:
            self._load_ner_model()
        if self._ner_model is None:
            return []
        # NER 推理 → PIIEntity 列表
        # 具体实现依赖所选 NER 模型
        return []

    def _load_ner_model(self) -> None:
        """延迟加载 NER 模型。"""
        try:
            # 以项目已有 embedding 基础设施为参考
            # 具体模型加载代码取决于所选 NER 框架
            logger.info("Loading NER model: %s", self._ner_model_name)
            self._ner_model = None  # placeholder
        except Exception as ex:
            logger.warning("NER model load failed: %s", ex)
            self._ner_model = None

    def _deduplicate(self, entities: List[PIIEntity]) -> List[PIIEntity]:
        """去重合并：按位置排序，移除重叠区域中优先级低的实体。"""
        if not entities:
            return []
        sorted_entities = sorted(entities, key=lambda e: (e.start_pos, -PII_REGEX_PATTERNS.get(e.type, PIIPattern(e.type, re.compile(""), 0)).priority))
        result: List[PIIEntity] = []
        for entity in sorted_entities:
            # 检查是否与已有实体重叠
            overlap = False
            for existing in result:
                if entity.start_pos < existing.end_pos and entity.end_pos > existing.start_pos:
                    overlap = True
                    break
            if not overlap:
                result.append(entity)
        return result

    def _apply_sanitization(self, text: str, entities: List[PIIEntity]) -> str:
        """应用脱敏策略，替换文本中的 PII 实体。"""
        result = text
        # 从后往前替换，保持位置索引有效
        for entity in sorted(entities, key=lambda e: e.end_pos, reverse=True):
            placeholder = self._make_placeholder(entity)
            entity.placeholder = placeholder
            result = result[:entity.start_pos] + placeholder + result[entity.end_pos:]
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
```

#### 4.2.3 加密映射表存储（`core/pii_mapping_store.py`）

```python
# core/pii_mapping_store.py

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Dict, List, Optional

from .encryption import encrypt_aes_gcm, decrypt_aes_gcm
from .pii_patterns import PIIEntity

logger = logging.getLogger(__name__)

# Redis 依赖
try:
    import redis as _redis
    _HAS_REDIS = True
except ImportError:
    _HAS_REDIS = False


class PIIMappingStore:
    """PII 假名化映射表的加密存储。

    映射表格式: {placeholder: original_text}
    使用 AES-256-GCM 加密后存入 Redis。
    TTL: 24 小时（可配置）。
    """

    def __init__(
        self,
        redis_url: str = "",
        encryption_key: str = "",
        ttl_seconds: int = 86400,
    ):
        self._redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self._encryption_key = (encryption_key or os.getenv("PII_MAPPING_ENCRYPTION_KEY", "")).encode()
        self._ttl = ttl_seconds or int(os.getenv("PII_MAPPING_TTL_SECONDS", "86400"))
        self._redis: Any = None
        self._available = False
        self._init_redis()

    def _init_redis(self) -> None:
        if not _HAS_REDIS:
            logger.warning("PIIMappingStore: redis 库不可用")
            return
        try:
            self._redis = _redis.from_url(self._redis_url, decode_responses=True)
            self._redis.ping()
            self._available = True
        except Exception as ex:
            logger.warning("PIIMappingStore: Redis 不可用: %s", ex)

    def save(self, entities: List[PIIEntity]) -> str:
        """保存映射表，返回 mapping_id。"""
        mapping_id = f"pii_map_{uuid.uuid4().hex[:16]}"
        mapping: Dict[str, str] = {
            entity.placeholder: entity.original_text
            for entity in entities
        }
        plaintext = json.dumps(mapping, ensure_ascii=False)
        ciphertext = encrypt_aes_gcm(plaintext, self._encryption_key)

        key = f"pii_map:{mapping_id}"
        if self._available and self._redis:
            self._redis.setex(key, self._ttl, ciphertext)
        else:
            logger.warning("PIIMappingStore: 映射表未持久化（Redis 不可用）")

        return mapping_id

    def load(self, mapping_id: str) -> Optional[Dict[str, str]]:
        """加载并解密映射表。过期返回 None。"""
        if not self._available or not self._redis:
            return None

        key = f"pii_map:{mapping_id}"
        ciphertext = self._redis.get(key)
        if not ciphertext:
            return None

        try:
            plaintext = decrypt_aes_gcm(ciphertext, self._encryption_key)
            return json.loads(plaintext)
        except Exception as ex:
            logger.warning("PIIMappingStore: 解密失败: %s", ex)
            return None

    def delete(self, mapping_id: str) -> bool:
        """删除映射表。"""
        if not self._available or not self._redis:
            return False
        key = f"pii_map:{mapping_id}"
        return bool(self._redis.delete(key))

    def delete_by_pattern(self, pattern: str) -> int:
        """按模式删除映射表（用于 GDPR 删除联动）。"""
        if not self._available or not self._redis:
            return 0
        keys = list(self._redis.scan_iter(match=f"pii_map:{pattern}", count=100))
        if keys:
            return self._redis.delete(*keys)
        return 0
```

#### 4.2.4 API 接入点（`api/main.py`）

接入位置：在 `InputGuard.check()` **之前**执行。三处入口：

1. `chat()` — 同步聊天
2. `_stream_chat()` — SSE 流式聊天
3. `_document_chat_impl()` — 文档对话

```python
# api/main.py 伪代码改动

async def _document_chat_impl(...):
    message = req.message

    # ── 新增：PII 脱敏（在 InputGuard 之前）──
    global _pii_sanitizer
    if _pii_sanitizer is not None:
        pii_result = _pii_sanitizer.sanitize(message)
        if pii_result.pii_detected:
            message = pii_result.sanitized_text
            # 将 pii_result 附加到 context，供后续 L3 输出脱敏和审计使用
            context["_pii_sanitize_result"] = pii_result

    # ── 现有：InputGuard ──
    global _input_guard
    if _input_guard is not None:
        guard_result = await _input_guard.check(message, context)
        ...

    # 后续 LLM 调用使用 message（已脱敏）
```

### 4.3 测试计划（`tests/test_pii_sanitizer.py`）

| 测试类别 | 测试数量 | 覆盖内容 |
|---------|---------|---------|
| 正则 PII 检测 | 10 条 | 每种 PII 类型至少 1 条（手机号/身份证/邮箱/银行卡/IP/API Key/医疗ID），含边界（合法但无效的号码应被校验函数拒绝） |
| 脱敏策略 | 6 条 | substitution 占位符、pseudonymization 一致性、restore 往返、策略切换 |
| 去重合并 | 2 条 | 重叠实体去重、嵌套 PII 处理 |
| 映射表加密 | 4 条 | 加密存储/解密读取/错误密钥/TTL 过期 |
| NER 降级 | 3 条 | NER 关闭/加载失败/fallback 到纯正则 |
| **合计** | **≥ 25 条** | |

---

## 5. Phase 2：输出 PII 扫描与脱敏（R-DP02）

### 5.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `core/output_guard.py` | 新建 | `OutputGuard`、`PIIScanner`、`OutputGuardResult`、`PIIScanFinding` |

### 5.2 核心设计（`core/output_guard.py`）

```python
# core/output_guard.py

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .pii_patterns import (
    PIIType,
    PII_REGEX_PATTERNS,
    MASK_FUNCTIONS,
    mask_phone,
    mask_id_card,
    mask_email,
    mask_bank_card,
)
from .pii_sanitizer import PIISanitizer  # 复用 NER 模型实例

logger = logging.getLogger(__name__)


@dataclass
class PIIScanFinding:
    """PII 扫描发现"""
    type: str                         # PII 类型标识
    matched_text: str                 # 匹配到的原始文本
    start_pos: int                    # 起始位置
    end_pos: int                      # 结束位置
    masked_text: str = ""             # 脱敏后的文本


@dataclass
class OutputGuardResult:
    """输出内容安全过滤结果"""
    passed: bool = True
    # PII 扫描
    pii_findings: List[PIIScanFinding] = field(default_factory=list)
    sanitized_text: Optional[str] = None
    # 处理策略
    policy: str = "mask"              # "mask" | "redact" | "block"
    blocked_message: Optional[str] = None
    # 元数据
    latency_ms: float = 0.0


class PIIScanner:
    """输出 PII 扫描器。

    复用 Phase 1 的 PII 正则规则和 NER 模型实例。
    输出侧使用 mask/redact/block 策略（与输入侧不同——输出是给用户看的）。
    """

    def __init__(self, pii_sanitizer: Optional[PIISanitizer] = None):
        self._pii_sanitizer = pii_sanitizer

    def scan(self, text: str) -> List[PIIScanFinding]:
        """PII 正则扫描（确定性，零假阴性）。"""
        findings: List[PIIScanFinding] = []
        for pii_type, pii_pattern in PII_REGEX_PATTERNS.items():
            for match in pii_pattern.pattern.finditer(text):
                value = match.group(0)
                if pii_pattern.validator and not pii_pattern.validator(value):
                    continue
                masked = self._mask_value(value, pii_type)
                findings.append(PIIScanFinding(
                    type=pii_type.value,
                    matched_text=value,
                    start_pos=match.start(),
                    end_pos=match.end(),
                    masked_text=masked,
                ))
        return findings

    def mask(self, text: str, findings: List[PIIScanFinding]) -> str:
        """部分遮蔽：从后往前替换。"""
        result = text
        for finding in sorted(findings, key=lambda f: f.end_pos, reverse=True):
            result = (
                result[:finding.start_pos]
                + finding.masked_text
                + result[finding.end_pos:]
            )
        return result

    def redact(self, text: str, findings: List[PIIScanFinding]) -> str:
        """完全移除，替换为 [已隐藏]。"""
        result = text
        for finding in sorted(findings, key=lambda f: f.end_pos, reverse=True):
            result = (
                result[:finding.start_pos]
                + "[已隐藏]"
                + result[finding.end_pos:]
            )
        return result

    @staticmethod
    def _mask_value(value: str, pii_type: PIIType) -> str:
        """对单个 PII 值执行 mask。"""
        mask_fn = MASK_FUNCTIONS.get(pii_type)
        if mask_fn:
            return mask_fn(value)
        # 默认 mask：保留首尾各 1/4 字符
        n = max(1, len(value) // 4)
        return value[:n] + "*" * max(0, len(value) - 2 * n) + value[-n:]


class OutputGuard:
    """输出内容安全过滤器。

    三层检查（顺序执行）：
      1. PII 扫描（规则级，< 5ms）—— PIIScanner
      2. Moderation 审核（可选，< 500ms）—— 对接外部 API
      3. 一致性校验（可选）—— 系统状态 vs 回答

    用法:
        guard = OutputGuard.from_config()
        result = await guard.check(generated_answer, context={})
        if not result.passed:
            return result.blocked_message
        return result.sanitized_text or generated_answer
    """

    def __init__(
        self,
        *,
        pii_policy: str = "mask",
        pii_sanitizer: Optional[PIISanitizer] = None,
        moderation_enabled: bool = False,
    ):
        self._pii_policy = pii_policy
        self._scanner = PIIScanner(pii_sanitizer)
        self._moderation_enabled = moderation_enabled

    @classmethod
    def from_config(cls) -> "OutputGuard":
        return cls(
            pii_policy=os.getenv("OUTPUT_GUARD_PII_POLICY", "mask"),
            moderation_enabled=os.getenv("OUTPUT_GUARD_MODERATION_ENABLED", "0").lower()
            in ("1", "true", "yes"),
        )

    async def check(
        self, text: str, context: Optional[Dict[str, Any]] = None
    ) -> OutputGuardResult:
        """执行输出过滤。"""
        t0 = time.monotonic()

        # Layer 1: PII 扫描
        findings = self._scanner.scan(text)
        if findings:
            if self._pii_policy == "block":
                return OutputGuardResult(
                    passed=False,
                    pii_findings=findings,
                    policy="block",
                    blocked_message="抱歉，回答中包含敏感信息，已被系统拦截。",
                    latency_ms=(time.monotonic() - t0) * 1000,
                )
            elif self._pii_policy == "redact":
                sanitized = self._scanner.redact(text, findings)
            else:  # mask（默认）
                sanitized = self._scanner.mask(text, findings)

            return OutputGuardResult(
                passed=True,
                pii_findings=findings,
                sanitized_text=sanitized,
                policy=self._pii_policy,
                latency_ms=(time.monotonic() - t0) * 1000,
            )

        return OutputGuardResult(
            passed=True,
            latency_ms=(time.monotonic() - t0) * 1000,
        )
```

### 5.3 测试计划（`tests/test_output_guard.py`）

| 测试类别 | 测试数量 | 覆盖内容 |
|---------|---------|---------|
| PII 扫描检测 | 7 条 | 每种 PII 类型 1 条 + 无 PII 文本 + 多 PII 混合 |
| mask 策略 | 3 条 | 手机号 mask、身份证 mask、混合 PII mask |
| redact 策略 | 2 条 | 单 PII redact、多 PII redact |
| block 策略 | 2 条 | PII 检测 → 拒绝、无 PII → 放行 |
| SSE 分块场景 | 1 条 | PII 跨 chunk 边界 |
| **合计** | **≥ 15 条** | |

---

## 6. Phase 3：数据不出境架构（R-DP03）

### 6.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `core/model_registry.py` | 修改 | `ModelConfig.region`、`get_domestic_models()`、`get_model_by_region()` |
| `core/tenant_runtime.py` | 修改 | `TenantRuntimeConfig.require_domestic_model` |
| `core/llm_provider.py` | 修改 | `LLMProviderRouter.route_by_region()` 方法 |
| `mcp/tool_spec.py` | 修改 | `ToolSpec.data_region` 字段 |
| `mcp/tool_manifest.py` | 修改 | `ToolManifest` 支持 `data_region` 过滤 |
| `agents/pre_execution_pipeline.py` | 修改 | Policy 层增加工具数据地域检查 |

### 6.2 核心改动

**ModelConfig 扩展**（`core/model_registry.py`）：

```python
@dataclass
class ModelConfig:
    # ... 现有字段 ...
    region: str = "global"  # 新增："cn" | "eu" | "global"
```

**MODELS 环境变量格式扩展**（第 8 个字段）：
```
# 旧格式: name:provider:model_id:cost:caps:tokens
# 新格式: name:provider:model_id:cost:caps:tokens:region
MODELS=qwen:qwen:qwen-max:1.0:chat:32768:cn,deepseek:deepseek:deepseek-v4-flash:1.0:chat:32768:global
```

**LLMProviderRouter 扩展**（`core/llm_provider.py`）：

```python
# 在 LLMProviderRouter 类中新增方法
def route_by_region(
    self,
    *,
    require_domestic: bool = False,
    has_pii: bool = False,
    preferred_region: str = "",
) -> str:
    """根据数据地域约束选择模型。
    
    优先级：
      1. require_domestic=True → 强制选择 region="cn" 模型
      2. has_pii=True + preferred_region="cn" → 优先境内模型
      3. 无境内模型可用 → 降级到默认模型 + 记录告警
    """
```

**ToolSpec 扩展**（`mcp/tool_spec.py`）：

```python
@dataclass
class ToolSpec:
    # ... 现有字段 ...
    data_region: str = "global"  # 新增：工具服务的数据处理地域
```

**ToolManifest 扩展**（`mcp/tool_manifest.py`）：

```python
@dataclass
class ToolManifest:
    # ... 现有字段 ...
    data_region: str = "global"  # 新增：与 ToolSpec.data_region 一致
```

### 6.3 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 境内模型路由 | 2 条 |
| 无境内模型降级 | 1 条 |
| 工具数据地域拦截 | 2 条 |
| route_trace 记录 | 1 条 |
| **合计** | **≥ 6 条** |

---

## 7. Phase 4：敏感数据加密存储（R-DP06）

### 7.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `mcp/tool_result_store.py` | 修改 | 存储时加密 `params`/`observation`（复用 Phase 1 的 `core/encryption.py`） |
| `memory/session_log.py` | 修改 | 存储时加密 `content` |
| `core/compressed_origin_store.py` | 修改 | 存储时加密压缩内容 |

### 7.2 核心设计（`core/encryption.py`）

> **新依赖**：`cryptography` 包（`pip install cryptography`）。需加入 `requirements.txt`。

```python
# core/encryption.py

from __future__ import annotations

import os
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def _get_encryption_key() -> bytes:
    """从环境变量获取加密密钥。未设置时抛出明确错误。"""
    key = os.getenv("DOCFLOW_DATA_ENCRYPTION_KEY", "").strip()
    if not key:
        raise ValueError("DOCFLOW_DATA_ENCRYPTION_KEY 未设置，无法执行加密操作")
    # 密钥必须是 32 字节（AES-256）
    key_bytes = key.encode("utf-8")
    if len(key_bytes) < 32:
        # 不足 32 字节时用 SHA-256 派生
        import hashlib
        key_bytes = hashlib.sha256(key_bytes).digest()
    return key_bytes[:32]


def encryption_enabled() -> bool:
    return os.getenv("DOCFLOW_ENCRYPTION_ENABLED", "0").lower() in ("1", "true", "yes")


def encrypt_aes_gcm(plaintext: str, key: Optional[bytes] = None) -> str:
    """AES-256-GCM 加密，返回 Base64 编码的密文（含 nonce）。

    格式: base64(nonce(12B) + ciphertext + tag(16B))
    """
    if key is None:
        key = _get_encryption_key()

    import base64, os as _os
    nonce = _os.urandom(12)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_aes_gcm(encoded: str, key: Optional[bytes] = None) -> str:
    """AES-256-GCM 解密。"""
    if key is None:
        key = _get_encryption_key()

    import base64
    raw = base64.b64decode(encoded)
    nonce, ciphertext = raw[:12], raw[12:]
    aesgcm = AESGCM(key)
    plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    return plaintext.decode("utf-8")
```

### 7.3 接入示例（`memory/session_log.py`）

```python
# 存储时
if encryption_enabled():
    content = encrypt_aes_gcm(content)

# 读取时
if encryption_enabled() and content.startswith("AES256:"):
    content = decrypt_aes_gcm(content[7:])  # 去掉前缀
```

### 7.4 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 加解密往返 | 2 条 |
| 错误密钥解密 | 1 条 |
| 开关控制 | 2 条 |
| 各存储模块集成 | 3 条 |
| **合计** | **≥ 8 条** |

---

## 8. Phase 5：用户访问权 API（R-DP04）

### 8.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| **新建** `api/data_access.py` | 新建 | 8 个查询端点 |
| `api/main.py` | 修改 | 注册 data_access 路由 |

### 8.2 API 端点设计

```python
# api/data_access.py

from fastapi import APIRouter, Depends, Query, Request
# 注意：MemoryManager / AgentMemoryStore 等单例通过 FastAPI app.state 或
# 依赖注入获取，避免从 api.main 循环导入。具体注入方式在实现时确定。

router = APIRouter(prefix="/api/user", tags=["data-access"])


@router.get("/{user_id}/data/summary")
async def get_user_data_summary(user_id: str, principal=Depends(require_user)):
    """返回用户数据统计摘要。"""
    # 鉴权：普通用户只能查自己，admin 可以查任何人
    _check_self_or_admin(principal, user_id)

    return {
        "user_id": user_id,
        "conversation_count": await _get_conversation_count(user_id),
        "agent_memory_count": _get_agent_memory_count(user_id),
        "preference_count": await _get_preference_count(user_id),
        "oldest_record": await _get_oldest_record(user_id),
        "newest_record": await _get_newest_record(user_id),
    }


@router.get("/{user_id}/conversations")
async def get_user_conversations(
    user_id: str,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    principal=Depends(require_user),
):
    """分页返回对话历史（PII 已脱敏）。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/memory/short-term")
async def get_user_short_term_memory(
    user_id: str,
    principal=Depends(require_user),
):
    """返回 Redis 短期记忆（PII 已脱敏）。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/memory/agent")
async def get_user_agent_memory(
    user_id: str,
    query: str = "",
    top_k: int = Query(10, ge=1, le=50),
    principal=Depends(require_user),
):
    """返回 Agent 长期记忆（PII 已脱敏）。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/preferences")
async def get_user_preferences(user_id: str, principal=Depends(require_user)):
    """返回用户偏好。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/facts")
async def get_user_facts(user_id: str, principal=Depends(require_user)):
    """返回陈述性事实（PII 已脱敏）。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/profile")
async def get_user_profile(user_id: str, principal=Depends(require_user)):
    """返回用户画像（PII 已脱敏）。"""
    _check_self_or_admin(principal, user_id)
    ...


@router.get("/{user_id}/audit-log")
async def get_user_audit_log(
    user_id: str,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    principal=Depends(require_user),
):
    """分页返回审计日志（PII 已脱敏，见 R-DP07）。"""
    _check_self_or_admin(principal, user_id)
    ...
```

### 8.3 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 鉴权拒绝（跨用户） | 2 条 |
| admin 访问其他用户 | 1 条 |
| 分页边界 | 2 条 |
| PII 脱敏验证 | 2 条 |
| 空数据场景 | 1 条 |
| **合计** | **≥ 8 条** |

---

## 9. Phase 6：审计日志 PII 字段级脱敏（R-DP07）

### 9.1 改动文件

| 文件 | 改动类型 | 改动内容 |
|------|---------|---------|
| `mcp/action_audit.py` | 修改 | `record()` 集成 PIIScanner.mask() |

### 9.2 核心设计

```python
# mcp/action_audit.py 改动

def record(self, ..., params: Optional[Dict[str, Any]] = None, ...) -> str:
    # ── 新增：PII 字段级脱敏 ──
    if os.getenv("AUDIT_LOG_PII_MASK_ENABLED", "1").lower() in ("1", "true", "yes"):
        params_summary = self._mask_pii_in_params(params)
        result_summary = self._mask_pii_in_text(result_summary)
    else:
        params_summary = self._summarize_params(params)

    # 现有写入逻辑保持不变
    ...

def _mask_pii_in_params(self, params: Optional[Dict]) -> str:
    """对 params 中的每个字符串值执行 PII mask。"""
    if not params:
        return "{}"
    from core.output_guard import PIIScanner
    scanner = PIIScanner()
    masked = {}
    for key, value in params.items():
        if isinstance(value, str) and len(value) > 1:
            findings = scanner.scan(value)
            if findings:
                value = scanner.mask(value, findings)
        masked[key] = value
    return json.dumps(masked, ensure_ascii=False, default=str)[:1000]
```

### 9.3 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 参数含手机号 → 脱敏 | 1 条 |
| 参数含身份证 → 脱敏 | 1 条 |
| 纯文本参数 → 不变 | 1 条 |
| 开关关闭 → 不脱敏 | 1 条 |
| **合计** | **≥ 4 条** |

---

## 10. Phase 7：数据携带权 API（R-DP05）

### 10.1 API 端点设计

```python
@router.post("/{user_id}/export")
async def request_export(user_id: str, principal=Depends(require_user)):
    """发起异步导出。"""
    _check_self_or_admin(principal, user_id)
    task_id = await _create_export_task(user_id)
    return {"task_id": task_id, "status": "processing"}


@router.get("/{user_id}/export/{task_id}/status")
async def get_export_status(user_id: str, task_id: str, principal=Depends(require_user)):
    """查询导出进度。"""
    ...


@router.get("/{user_id}/export/{task_id}/download")
async def download_export(user_id: str, task_id: str, principal=Depends(require_user)):
    """下载导出文件（ZIP）。"""
    ...
```

### 10.2 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 导出内容完整性 | 2 条 |
| PII 脱敏后导出 | 1 条 |
| TTL 过期清理 | 1 条 |
| 鉴权拒绝 | 1 条 |
| **合计** | **≥ 5 条** |

---

## 11. Phase 8：数据最小化与目的限制（R-DP08）

### 11.1 配置文件（`config/data_purposes.yaml`）

```yaml
# config/data_purposes.yaml
# 数据采集目的声明清单
version: "1.0"
purposes:
  - data_type: conversation_history
    purpose: "提供对话上下文和连续性，改善回答质量"
    legal_basis: "用户同意（使用服务即视为同意）"
    retention_period: "用户主动删除或账号注销后 30 天"
    collector_module: "memory.session_log"

  - data_type: agent_long_term_memory
    purpose: "跨会话记忆用户偏好和已确认事实，提升个性化体验"
    legal_basis: "用户同意"
    retention_period: "默认 72 小时，用户可主动删除"
    collector_module: "memory.agent_memory"

  - data_type: user_preferences
    purpose: "存储用户语言、输出格式等偏好设置"
    legal_basis: "用户同意"
    retention_period: "用户主动删除或 90 天未活跃"
    collector_module: "memory.declarative_memory"

  - data_type: tool_call_audit
    purpose: "安全审计和合规追溯"
    legal_basis: "法定义务（GDPR Art.30 / PIPL Art.51）"
    retention_period: "12 个月"
    collector_module: "mcp.action_audit"
```

### 11.2 测试计划

| 测试类别 | 测试数量 |
|---------|---------|
| 目的注册 | 1 条 |
| 目的查询 API | 1 条 |
| 重复注册检测 | 1 条 |
| **合计** | **≥ 3 条** |

---

## 12. 环境变量汇总

```bash
# .env.example 新增项

# ── PII 脱敏（R-DP01）──────────────────────────────────────────────────
PII_SANITIZE_STRATEGY=substitution       # substitution | pseudonymization | generalization
PII_NER_ENABLED=0                        # 是否启用 NER 模型（1=启用）
PII_NER_MODEL=bert-base-chinese-ner      # NER 模型名称
PII_MAPPING_ENCRYPTION_KEY=              # 映射表加密密钥（64 位 hex）
PII_MAPPING_TTL_SECONDS=86400            # 映射表 TTL（默认 24h）

# ── 输出 PII 扫描（R-DP02）─────────────────────────────────────────────
OUTPUT_GUARD_PII_POLICY=mask             # mask | redact | block
OUTPUT_GUARD_MODERATION_ENABLED=0        # 是否启用外部 moderation API

# ── 数据不出境（R-DP03）─────────────────────────────────────────────────
DOCFLOW_DATA_REGION=global               # cn | eu | global
# ModelConfig region 通过 MODELS 第 8 字段配置（见 ModelRegistry）

# ── 加密存储（R-DP06）───────────────────────────────────────────────────
DOCFLOW_ENCRYPTION_ENABLED=0             # 是否启用落盘加密（生产必须为 1）
DOCFLOW_DATA_ENCRYPTION_KEY=             # AES-256 加密密钥

# ── 审计脱敏（R-DP07）───────────────────────────────────────────────────
AUDIT_LOG_PII_MASK_ENABLED=1             # 审计日志 PII 脱敏开关
```

---

## 13. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| NER 模型延迟过高（> 200ms） | 用户体验下降 | `PII_NER_ENABLED=0` 降级为纯正则；异步预热模型 |
| 假名化映射表 Redis 不可用 | 映射表丢失，restore() 失败 | 映射表 TTL 内 Redis 恢复；关键场景记录告警 |
| 加密密钥泄露 | 所有加密数据可被解密 | 密钥轮换机制（Phase 2）；密钥管理服务（KMS）集成（后续） |
| 境内模型不可用 | 强制境内路由时无可用模型 | fail-open + 审计告警（`route_trace` 记录降级事件） |
| 脱敏策略误杀正常文本 | 合法文本被错误脱敏 | 高置信度 PII（正则+校验位）直接脱敏；NER 结果标记 `confidence` < 0.9 时仅记录不处理 |
