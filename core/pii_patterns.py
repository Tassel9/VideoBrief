"""PII 类型定义、正则规则集、校验函数与脱敏 mask 函数。

供 PIISanitizer（输入侧）和 PIIScanner（输出侧）共用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional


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
class PIIEntity:
    """单个 PII 实体（供 PIISanitizer 和 PIIMappingStore 共用）"""
    type: PIIType
    original_text: str
    placeholder: str = ""
    start_pos: int = 0
    end_pos: int = 0
    confidence: float = 1.0
    source: str = "regex"  # "regex" | "ner"


# ── 校验函数 ──────────────────────────────────────────────────────────────

def _validate_id_card_checksum(value: str) -> bool:
    """中国大陆 18 位身份证号校验位验证。"""
    if len(value) != 18:
        return False
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check_chars = "10X98765432"
    try:
        digits = [int(c) for c in value[:17]]
    except ValueError:
        return False
    total = sum(w * d for w, d in zip(weights, digits))
    expected = check_chars[total % 11]
    return value[17].upper() == expected


def _validate_luhn(value: str) -> bool:
    """Luhn 算法校验（银行卡号）。"""
    if not value.isdigit():
        return False
    digits = [int(c) for c in value]
    checksum = 0
    parity = len(digits) % 2
    for i, d in enumerate(digits):
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


# ── PII 正则模式定义 ──────────────────────────────────────────────────────

@dataclass
class PIIPattern:
    """PII 正则模式定义"""
    pii_type: PIIType
    pattern: re.Pattern
    priority: int = 0  # 优先级（数字越大越优先，用于去重时选择更精确的匹配）
    validator: Optional[Callable[[str], bool]] = None  # 可选的校验函数


PII_REGEX_PATTERNS: Dict[PIIType, PIIPattern] = {
    PIIType.PHONE_CN: PIIPattern(
        pii_type=PIIType.PHONE_CN,
        pattern=re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'),
        priority=10,
    ),
    PIIType.ID_CARD_CN: PIIPattern(
        pii_type=PIIType.ID_CARD_CN,
        pattern=re.compile(
            r'(?<!\d)[1-9]\d{5}'
            r'(?:19|20)\d{2}'
            r'(?:0[1-9]|1[0-2])'
            r'(?:0[1-9]|[12]\d|3[01])'
            r'\d{3}[\dXx](?!\d)'
        ),
        priority=20,
        validator=_validate_id_card_checksum,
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
            r'(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}'
            r'(?:25[0-5]|2[0-4]\d|[01]?\d\d?)'
            r'|(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}'
        ),
        priority=5,
    ),
    PIIType.API_KEY: PIIPattern(
        pii_type=PIIType.API_KEY,
        pattern=re.compile(
            r'(?:sk-[A-Za-z0-9]{32,})'
            r'|(?:Bearer\s+[A-Za-z0-9\-._~+/]+=*)'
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


# ── NER 覆盖类型 ──────────────────────────────────────────────────────────

NER_PII_TYPES: List[PIIType] = [
    PIIType.PERSON_NAME_CN,
    PIIType.PERSON_NAME_EN,
    PIIType.ADDRESS_CN,
]


# ── 脱敏 / Mask 函数（输出侧用）───────────────────────────────────────────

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
        return (local[0] if local else "*") + "***@" + domain
    return "***"


def mask_bank_card(value: str) -> str:
    """银行卡脱敏：6222 **** **** 1234"""
    if len(value) >= 8:
        return value[:4] + " **** **** " + value[-4:]
    return "*" * len(value)


MASK_FUNCTIONS: Dict[PIIType, Callable[[str], str]] = {
    PIIType.PHONE_CN: mask_phone,
    PIIType.ID_CARD_CN: mask_id_card,
    PIIType.EMAIL: mask_email,
    PIIType.BANK_CARD: mask_bank_card,
}
