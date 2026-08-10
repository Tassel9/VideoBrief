#!/usr/bin/env python3
"""Build diverse calibration and frozen-validation data for Evo Eval V2.

The data is synthetic and can never satisfy the real-query Release manifest.
Validation is selection-ineligible and receives a separate immutable hash.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple


SCHEMA_VERSION = "docflow-evo-eval-v2"
CASES_PER_FAMILY = 20
FAMILIES = (
    "coreference_far",
    "coreference_multistream",
    "version_authority",
    "ticket_update",
    "ticket_reopen_rollback",
    "historical_as_of",
    "memory_preference",
    "bilingual_implicit_state",
)


def _segment(
    segment_id: str,
    order: int,
    text: str,
    base_score: float,
    grade: int = 0,
    role: str = "irrelevant",
    metadata: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    return {
        "segment_id": segment_id,
        "order": order,
        "text": text,
        "base_score": round(float(base_score), 4),
        "relevance_grade": int(grade),
        "gold_role": role,
        "metadata": dict(metadata or {}),
    }


def _group(stream_id: str, segments: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "stream_id": stream_id,
        "segments": list(segments),
        "candidate_ids": [str(row["segment_id"]) for row in segments],
    }


def _case(
    *,
    split: str,
    family: str,
    number: int,
    surface: str,
    query: str,
    temporal_target: str,
    groups: Sequence[Dict[str, Any]],
    return_budget: int = 3,
) -> Dict[str, Any]:
    segments = [segment for group in groups for segment in group["segments"]]
    answer_ids = [row["segment_id"] for row in segments if row["gold_role"] == "answer"]
    supporting_ids = [row["segment_id"] for row in segments if row["gold_role"] == "support"]
    stale_ids = [row["segment_id"] for row in segments if row["gold_role"] == "stale"]
    irrelevant_ids = [row["segment_id"] for row in segments if row["gold_role"] == "irrelevant"]
    if not answer_ids:
        raise ValueError("every Evo Eval V2 case needs an answer id")
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": f"EVO-V2-{split[:3].upper()}-{family.upper()}-{number:03d}",
        "split": split,
        "synthetic": True,
        "selection_eligible": split == "calibration",
        "category": family,
        "surface": surface,
        "query": query,
        "temporal_target": temporal_target,
        "return_budget": int(return_budget),
        "groups": list(groups),
        "answer_ids": answer_ids,
        "supporting_ids": supporting_ids,
        "relevant_ids": answer_ids + supporting_ids,
        "stale_ids": stale_ids,
        "irrelevant_ids": irrelevant_ids,
        "expected_latest_id": answer_ids[0] if temporal_target == "latest" else "",
    }


def _coreference_far(split: str, number: int, offset: int) -> Dict[str, Any]:
    entity = f"Policy-{offset + number:03d}"
    days = 4 + (number % 8)
    prefix = f"cf-{split[:3]}-{number:02d}"
    segments = [
        _segment(f"{prefix}-0", 0, f"{entity} defines the enterprise review scope.", 0.86, 1, "support"),
        _segment(f"{prefix}-1", 1, "A legacy appendix mentions a thirty-day archive period.", 0.92),
        _segment(f"{prefix}-2", 2, "申请人必须先提交材料，随后进入审核流程。", 0.89, 1, "support"),
        _segment(f"{prefix}-3", 3, "普通账户的审批要求由其他制度规定。", 0.88),
        _segment(f"{prefix}-4", 4, f"该政策所指流程的最终审批时限为{days}个工作日。", 0.67, 2, "answer"),
        _segment(f"{prefix}-5", 5, "术语表仅解释工作日的计算方法。", 0.72),
    ]
    return _case(
        split=split, family="coreference_far", number=number, surface="document",
        query=f"{entity} 中前述政策的最终审批时限是多少？", temporal_target="semantic",
        groups=[_group(f"document:{prefix}", segments)],
    )


def _coreference_multistream(split: str, number: int, offset: int) -> Dict[str, Any]:
    project = f"Project-{offset + number:03d}"
    prefix = f"cm-{split[:3]}-{number:02d}"
    answer = [
        _segment(f"{prefix}-a0", 0, f"{project} 的主合同定义了高风险变更。", 0.78, 1, "support"),
        _segment(f"{prefix}-a1", 1, "该类变更必须先完成安全评审。", 0.82, 1, "support"),
        _segment(f"{prefix}-a2", 2, f"完成上述步骤后，批准窗口为{2 + number % 5}个工作日。", 0.65, 2, "answer"),
    ]
    distractor = [
        _segment(f"{prefix}-b0", 0, f"{project} 的旧培训材料。", 0.93),
        _segment(f"{prefix}-b1", 1, "普通变更可在十个工作日内备案。", 0.91),
        _segment(f"{prefix}-b2", 2, "该说明不适用于高风险变更。", 0.75),
    ]
    return _case(
        split=split, family="coreference_multistream", number=number, surface="document",
        query=f"{project} 的高风险变更完成安全评审后，批准窗口多长？", temporal_target="semantic",
        groups=[_group(f"document:{prefix}:main", answer), _group(f"document:{prefix}:training", distractor)],
    )


def _version_authority(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"va-{split[:3]}-{number:02d}"
    api = f"API-{offset + number:03d}"
    timeout = 6 + number % 7
    segments = [
        _segment(f"{prefix}-0", 0, f"{api} 版本记录。", 0.75, 1, "support"),
        _segment(f"{prefix}-1", 1, "旧版超时为30秒。", 0.96, 0, "stale", {"status": "superseded"}),
        _segment(f"{prefix}-2", 2, "评审草案建议改成20秒。", 0.91, 0, "stale", {"status": "draft"}),
        _segment(f"{prefix}-3", 3, "安全评审已经通过。", 0.72, 1, "support"),
        _segment(f"{prefix}-4", 4, f"请求超时调整为{timeout}秒。", 0.64, 2, "answer", {"is_current": True}),
        _segment(f"{prefix}-5", 5, "监控配置已同步。", 0.66),
    ]
    return _case(
        split=split, family="version_authority", number=number, surface="document",
        query=f"{api} 目前生效的请求超时是多少？", temporal_target="latest",
        groups=[_group(f"document:{prefix}", segments)],
    )


def _ticket_update(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"tu-{split[:3]}-{number:02d}"
    ticket = offset + 4000 + number
    segments = [
        _segment(f"{prefix}-0", 0, f"工单 {ticket} 创建。", 0.72, 1, "support"),
        _segment(f"{prefix}-1", 1, "工单状态更新为处理中。", 0.96, 0, "stale"),
        _segment(f"{prefix}-2", 2, "排查发现缓存节点异常。", 0.88, 1, "support"),
        _segment(f"{prefix}-3", 3, "缓存节点恢复并通过探测。", 0.79, 1, "support"),
        _segment(f"{prefix}-4", 4, "等待业务方确认。", 0.84, 0, "stale", {"status": "pending"}),
        _segment(f"{prefix}-5", 5, "业务方确认后工单状态变更为已关闭。", 0.63, 2, "answer", {"status": "current"}),
    ]
    return _case(
        split=split, family="ticket_update", number=number, surface="document",
        query=f"工单 {ticket} 的最新处理状态是什么？", temporal_target="latest",
        groups=[_group(f"document:{prefix}", segments)],
    )


def _ticket_reopen_rollback(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"tr-{split[:3]}-{number:02d}"
    ticket = offset + 7000 + number
    reopened = number % 2 == 0
    answer = "故障复现后工单已重新打开。" if reopened else "回滚完成，当前版本恢复为 v2。"
    segments = [
        _segment(f"{prefix}-0", 0, f"工单 {ticket} 首次进入处理中。", 0.85, 0, "stale"),
        _segment(f"{prefix}-1", 1, "早期记录显示问题曾被关闭。", 0.94, 0, "stale", {"valid_to": "2026-01-03"}),
        _segment(f"{prefix}-2", 2, "新证据来自第二轮验证。", 0.78, 1, "support"),
        _segment(f"{prefix}-3", 3, "值班人员完成复核。", 0.74, 1, "support"),
        _segment(f"{prefix}-4", 4, answer, 0.62, 2, "answer", {"is_current": True}),
        _segment(f"{prefix}-5", 5, "后续需要持续观察监控。", 0.69),
    ]
    return _case(
        split=split, family="ticket_reopen_rollback", number=number, surface="document",
        query=f"工单 {ticket} 现在的权威状态是什么？", temporal_target="latest",
        groups=[_group(f"document:{prefix}", segments)],
    )


def _historical_as_of(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"ha-{split[:3]}-{number:02d}"
    day = 5 + number % 10
    segments = [
        _segment(f"{prefix}-0", 0, "2025-03-01：服务进入灰度。", 0.78, 1, "support"),
        _segment(f"{prefix}-1", 1, f"2025-03-{day:02d}：当时状态为等待审批。", 0.66, 2, "answer"),
        _segment(f"{prefix}-2", 2, "2025-04-01：审批通过。", 0.88, 0, "irrelevant"),
        _segment(f"{prefix}-3", 3, "当前状态为已上线。", 0.97, 0, "irrelevant", {"is_current": True}),
        _segment(f"{prefix}-4", 4, "时间均采用 UTC+8。", 0.61, 1, "support"),
    ]
    return _case(
        split=split, family="historical_as_of", number=number, surface="document",
        query=f"截至 2025-03-{day:02d}，该服务当时是什么状态？", temporal_target="as_of",
        groups=[_group(f"document:{prefix}", segments)],
    )


def _memory_preference(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"mp-{split[:3]}-{number:02d}"
    user = f"user-{offset + number:03d}"
    hour = 14 + number % 4
    segments = [
        _segment(f"{prefix}-0", 0, "用户最初希望周一收到周报。", 0.96, 0, "stale", {"valid_to": "2026-02-02"}),
        _segment(f"{prefix}-1", 1, "系统记录了旧偏好。", 0.83, 0, "stale"),
        _segment(f"{prefix}-2", 2, "用户询问周三是否可选。", 0.87, 1, "support"),
        _segment(f"{prefix}-3", 3, "助手说明可以修改发送时间。", 0.76, 1, "support"),
        _segment(f"{prefix}-4", 4, f"周报发送时间改为周三 {hour}:00。", 0.65, 2, "answer", {"is_current": True, "verified_level": "human_confirmed"}),
        _segment(f"{prefix}-5", 5, "设置页面已保存。", 0.68),
    ]
    return _case(
        split=split, family="memory_preference", number=number, surface="agent_memory",
        query="用户目前确认的周报发送偏好是什么？", temporal_target="latest",
        groups=[_group(f"memory:eval:{user}:user:{user}", segments)],
    )


def _bilingual_implicit_state(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"bi-{split[:3]}-{number:02d}"
    service = f"svc-{offset + number:03d}"
    segments = [
        _segment(f"{prefix}-0", 0, f"{service} deployment started.", 0.75, 1, "support"),
        _segment(f"{prefix}-1", 1, "The rollout was processing in the old region.", 0.94, 0, "stale", {"valid_to": "2026-04-03"}),
        _segment(f"{prefix}-2", 2, "健康检查覆盖三个可用区。", 0.82, 1, "support"),
        _segment(f"{prefix}-3", 3, "All probes passed after traffic migration.", 0.77, 1, "support"),
        _segment(f"{prefix}-4", 4, "Traffic now runs entirely in the new region.", 0.64, 2, "answer", {"status": "current"}),
        _segment(f"{prefix}-5", 5, "The next review is scheduled for Friday.", 0.70),
    ]
    return _case(
        split=split, family="bilingual_implicit_state", number=number, surface="document",
        query=f"Where is {service} currently serving traffic?", temporal_target="latest",
        groups=[_group(f"document:{prefix}", segments)],
    )


BUILDERS = (
    _coreference_far,
    _coreference_multistream,
    _version_authority,
    _ticket_update,
    _ticket_reopen_rollback,
    _historical_as_of,
    _memory_preference,
    _bilingual_implicit_state,
)


def build_split(split: str) -> List[Dict[str, Any]]:
    if split not in {"calibration", "validation"}:
        raise ValueError("split must be calibration or validation")
    offset = 0 if split == "calibration" else 500
    rows = [
        builder(split, number, offset)
        for builder in BUILDERS
        for number in range(1, CASES_PER_FAMILY + 1)
    ]
    if len(rows) != 160 or len({row["case_id"] for row in rows}) != 160:
        raise AssertionError("Evo Eval V2 split shape changed")
    return rows


def _write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> str:
    # Freeze line endings explicitly so the manifest hashes the exact same
    # bytes on Windows and Linux. Existing formal validation artifacts use
    # CRLF, so V2 keeps CRLF as its cross-platform wire representation.
    payload = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\r\n" for row in rows)
    encoded = payload.encode("utf-8")
    path.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default="evaluation/evo_eval_v2")
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifests: Dict[str, Dict[str, Any]] = {}
    for split in ("calibration", "validation"):
        rows = build_split(split)
        path = output_dir / f"{split}.jsonl"
        digest = _write_jsonl(path, rows)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "split": split,
            "synthetic": True,
            "release_score_eligible": False,
            "parameter_selection_eligible": split == "calibration",
            "formal_candidate_run_limit": 1 if split == "validation" else None,
            "case_count": len(rows),
            "category_counts": {family: CASES_PER_FAMILY for family in FAMILIES},
            "dataset_path": path.as_posix(),
            "dataset_sha256": digest,
            "real_query_release_status": "blocked_missing_frozen_real_queries",
        }
        (output_dir / f"{split}.manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        manifests[split] = manifest
    print(json.dumps(manifests, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
