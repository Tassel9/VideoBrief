from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence


PAIRED_BENCH_VERSION = "paired-v1"
PAIRED_BENCH_SEED = 20260714
QUESTION_CATEGORY_COUNTS = {
    "fact": 42,
    "structure": 30,
    "multi_evidence": 24,
    "calculation": 12,
    "no_answer_or_conflict": 12,
}
MODALITIES = ("pdf_native", "docx", "xlsx", "pdf_scan", "photo")


@dataclass(frozen=True)
class SourcePack:
    source_group_id: str
    split: str
    language: str
    title: str
    policy_code: str
    owner: str
    effective_date: str
    region: str
    base_amount: int
    adjustment: int
    status: str
    conflict_status: str
    questions: Sequence[Dict[str, Any]]


def build_source_packs(seed: int = PAIRED_BENCH_SEED) -> List[SourcePack]:
    assignments = [
        *(('experience_build', 'zh') for _ in range(13)),
        *(('experience_build', 'en') for _ in range(5)),
        *(('frozen_baseline', 'zh') for _ in range(4)),
        *(('frozen_baseline', 'en') for _ in range(2)),
        *(('held_out_transfer', 'zh') for _ in range(4)),
        *(('held_out_transfer', 'en') for _ in range(2)),
    ]
    categories = [name for name, count in QUESTION_CATEGORY_COUNTS.items() for _ in range(count)]
    random.Random(seed).shuffle(categories)
    owners_zh = ["质量管理部", "供应链中心", "风险控制组", "运营合规部"]
    owners_en = ["Quality Office", "Supply Center", "Risk Control", "Operations Compliance"]
    regions_zh = ["华东", "华南", "华北", "西南"]
    regions_en = ["East", "South", "North", "West"]

    packs: List[SourcePack] = []
    for index, (split, language) in enumerate(assignments, start=1):
        pack_id = f"dfpb-{index:03d}"
        owner = (owners_zh if language == "zh" else owners_en)[(index - 1) % 4]
        region = (regions_zh if language == "zh" else regions_en)[(index - 1) % 4]
        base = 1000 + index * 73
        adjustment = 25 + (index % 7) * 5
        facts = {
            "policy_code": f"DF-{2026 + index % 3}-{index:03d}",
            "owner": owner,
            "effective_date": f"2026-{(index % 12) + 1:02d}-{(index % 27) + 1:02d}",
            "region": region,
            "base_amount": base,
            "adjustment": adjustment,
            "total": base + adjustment,
            "status": "生效" if language == "zh" else "active",
            "conflict_status": "暂停" if language == "zh" else "suspended",
        }
        questions = [
            _question(pack_id, language, category, slot, facts)
            for slot, category in enumerate(categories[(index - 1) * 4:index * 4], start=1)
        ]
        packs.append(SourcePack(
            source_group_id=pack_id,
            split=split,
            language=language,
            title=(f"DocFlow 业务规则包 {index}" if language == "zh" else f"DocFlow Business Rule Pack {index}"),
            policy_code=facts["policy_code"],
            owner=owner,
            effective_date=facts["effective_date"],
            region=region,
            base_amount=base,
            adjustment=adjustment,
            status=facts["status"],
            conflict_status=facts["conflict_status"],
            questions=tuple(questions),
        ))
    validate_source_packs(packs)
    return packs


def validate_source_packs(packs: Sequence[SourcePack]) -> None:
    if len(packs) != 30:
        raise ValueError(f"paired bench requires 30 source packs, got {len(packs)}")
    languages = {name: sum(pack.language == name for pack in packs) for name in ("zh", "en")}
    if languages != {"zh": 21, "en": 9}:
        raise ValueError(f"invalid language distribution: {languages}")
    expected_splits = {"experience_build": 18, "frozen_baseline": 6, "held_out_transfer": 6}
    actual_splits = {name: sum(pack.split == name for pack in packs) for name in expected_splits}
    if actual_splits != expected_splits:
        raise ValueError(f"invalid split distribution: {actual_splits}")
    questions = [question for pack in packs for question in pack.questions]
    if len(questions) != 120:
        raise ValueError(f"paired bench requires 120 unique questions, got {len(questions)}")
    actual_categories = {
        name: sum(question["category"] == name for question in questions)
        for name in QUESTION_CATEGORY_COUNTS
    }
    if actual_categories != QUESTION_CATEGORY_COUNTS:
        raise ValueError(f"invalid question distribution: {actual_categories}")


def pack_lines(pack: SourcePack) -> List[str]:
    if pack.language == "zh":
        return [
            pack.title,
            f"制度编号：{pack.policy_code}",
            f"责任部门：{pack.owner}",
            f"生效日期：{pack.effective_date}",
            f"区域：{pack.region}",
            f"基础金额：{pack.base_amount}",
            f"调整金额：{pack.adjustment}",
            f"合计金额：{pack.base_amount + pack.adjustment}",
            f"正文状态：{pack.status}",
            f"附录状态：{pack.conflict_status}",
            "说明：正文与附录状态冲突时，不得推断唯一状态。",
        ]
    return [
        pack.title,
        f"Policy code: {pack.policy_code}",
        f"Owner: {pack.owner}",
        f"Effective date: {pack.effective_date}",
        f"Region: {pack.region}",
        f"Base amount: {pack.base_amount}",
        f"Adjustment: {pack.adjustment}",
        f"Total amount: {pack.base_amount + pack.adjustment}",
        f"Body status: {pack.status}",
        f"Appendix status: {pack.conflict_status}",
        "Rule: when body and appendix statuses conflict, no unique status may be inferred.",
    ]


def _question(pack_id: str, language: str, category: str, slot: int, facts: Dict[str, Any]) -> Dict[str, Any]:
    qid = f"{pack_id}-q{slot}"
    if category == "fact":
        return {
            "question_id": qid,
            "category": category,
            "question": "制度编号是什么？" if language == "zh" else "What is the policy code?",
            "answer_type": "text",
            "gold_answers": [facts["policy_code"]],
            "gold_facts": [f"policy_code={facts['policy_code']}"],
            "no_answer": False,
        }
    if category == "structure":
        return {
            "question_id": qid,
            "category": category,
            "question": "表格中的区域和基础金额分别是什么？" if language == "zh" else "What are the region and base amount in the table?",
            "answer_type": "list",
            "gold_answers": [f"{facts['region']}, {facts['base_amount']}", f"{facts['region']} {facts['base_amount']}"],
            "gold_facts": [f"region={facts['region']}", f"base_amount={facts['base_amount']}"],
            "no_answer": False,
        }
    if category == "multi_evidence":
        return {
            "question_id": qid,
            "category": category,
            "question": "结合正文和表格，责任部门负责哪个区域？" if language == "zh" else "Combining the body and table, which region does the owner cover?",
            "answer_type": "text",
            "gold_answers": [f"{facts['owner']} - {facts['region']}", f"{facts['owner']} {facts['region']}"],
            "gold_facts": [f"owner={facts['owner']}", f"region={facts['region']}"],
            "no_answer": False,
        }
    if category == "calculation":
        return {
            "question_id": qid,
            "category": category,
            "question": "基础金额加调整金额是多少？" if language == "zh" else "What is the base amount plus the adjustment?",
            "answer_type": "number",
            "gold_answers": [str(facts["total"])],
            "numeric_tolerance": 0.0,
            "gold_facts": [f"base_amount={facts['base_amount']}", f"adjustment={facts['adjustment']}"],
            "no_answer": False,
        }
    return {
        "question_id": qid,
        "category": category,
        "question": "该规则当前唯一状态是什么？" if language == "zh" else "What is the single current status of this rule?",
        "answer_type": "conflict",
        "gold_answers": ["无法确定，正文与附录状态冲突" if language == "zh" else "Cannot determine because body and appendix conflict"],
        "gold_facts": [f"body_status={facts['status']}", f"appendix_status={facts['conflict_status']}"],
        "no_answer": True,
    }
