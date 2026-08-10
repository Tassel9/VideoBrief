#!/usr/bin/env python3
"""Build the deterministic 120-case EvoRAG/EvoMemory development set.

This synthetic set is only for model/weight/token-budget selection. It must
never be labelled as the frozen real-query Release set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List


SCHEMA_VERSION = "docflow-evo-dev-v1"
CATEGORY_COUNT = 30


def _segment(
    segment_id: str,
    order: int,
    text: str,
    base_score: float,
    *,
    relevant: bool = False,
    latest: bool = False,
    stale: bool = False,
) -> Dict[str, Any]:
    return {
        "segment_id": segment_id,
        "order": order,
        "text": text,
        "base_score": round(base_score, 4),
        "relevant": relevant,
        "latest": latest,
        "stale": stale,
    }


def _case(
    *,
    case_id: str,
    category: str,
    surface: str,
    query: str,
    stream_id: str,
    segments: List[Dict[str, Any]],
) -> Dict[str, Any]:
    relevant_ids = [row["segment_id"] for row in segments if row["relevant"]]
    latest_ids = [row["segment_id"] for row in segments if row["latest"]]
    stale_ids = [row["segment_id"] for row in segments if row["stale"]]
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": case_id,
        "split": "development",
        "synthetic": True,
        "category": category,
        "surface": surface,
        "query": query,
        "groups": [{
            "stream_id": stream_id,
            "segments": segments,
            "candidate_ids": [row["segment_id"] for row in segments],
        }],
        "expected_ids": relevant_ids,
        "expected_latest_id": latest_ids[0] if latest_ids else "",
        "stale_ids": stale_ids,
    }


def build_cases() -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    for index in range(CATEGORY_COUNT):
        number = index + 1
        entity = f"服务条款-{number:02d}"
        relevant_id = f"doc-coref-{number:02d}-4"
        segments = [
            _segment(f"doc-coref-{number:02d}-0", 0, f"{entity}适用范围说明。", 0.81),
            _segment(f"doc-coref-{number:02d}-1", 1, "上一节定义了普通用户。", 0.78),
            _segment(f"doc-coref-{number:02d}-2", 2, "本节开始描述审核流程。", 0.75),
            _segment(f"doc-coref-{number:02d}-3", 3, "该流程需要先提交申请。", 0.92),
            _segment(relevant_id, 4, f"其中该政策的最终审批时限为{number + 2}个工作日。", 0.70, relevant=True),
            _segment(f"doc-coref-{number:02d}-5", 5, "后续章节为附录与术语表。", 0.69),
        ]
        cases.append(_case(
            case_id=f"EVO-DEV-DOC-{number:03d}",
            category="document_coreference",
            surface="document",
            query=f"{entity}中该政策的最终审批时限是多少？",
            stream_id=f"document:coref-{number:02d}",
            segments=segments,
        ))

    for index in range(CATEGORY_COUNT):
        number = index + 1
        old_id = f"version-{number:02d}-1"
        latest_id = f"version-{number:02d}-4"
        segments = [
            _segment(f"version-{number:02d}-0", 0, f"接口 V{number} 发布记录。", 0.72),
            _segment(old_id, 1, "旧版要求请求超时为30秒。", 0.94, stale=True),
            _segment(f"version-{number:02d}-2", 2, "评审草案建议调整超时，但尚未生效。", 0.88, stale=True),
            _segment(f"version-{number:02d}-3", 3, "变更已通过安全评审。", 0.68),
            _segment(latest_id, 4, f"当前生效版本将请求超时调整为{5 + index % 6}秒。", 0.66, relevant=True, latest=True),
            _segment(f"version-{number:02d}-5", 5, "监控面板已同步新配置。", 0.64),
        ]
        cases.append(_case(
            case_id=f"EVO-DEV-VER-{number:03d}",
            category="version_conflict",
            surface="document",
            query=f"接口 V{number} 当前生效版本的请求超时是多少？",
            stream_id=f"document:version-{number:02d}",
            segments=segments,
        ))

    for index in range(CATEGORY_COUNT):
        number = index + 1
        latest_id = f"temporal-{number:02d}-5"
        segments = [
            _segment(f"temporal-{number:02d}-0", 0, f"工单 {1000 + number} 创建。", 0.70),
            _segment(f"temporal-{number:02d}-1", 1, "工单状态更新为处理中。", 0.90, stale=True),
            _segment(f"temporal-{number:02d}-2", 2, "排查发现依赖服务异常。", 0.86),
            _segment(f"temporal-{number:02d}-3", 3, "依赖服务已恢复。", 0.76),
            _segment(f"temporal-{number:02d}-4", 4, "等待最终确认。", 0.82, stale=True),
            _segment(latest_id, 5, "最终确认完成，工单当前状态为已关闭。", 0.65, relevant=True, latest=True),
        ]
        cases.append(_case(
            case_id=f"EVO-DEV-TIME-{number:03d}",
            category="temporal_update",
            surface="document",
            query=f"工单 {1000 + number} 的最新状态是什么？",
            stream_id=f"document:ticket-{number:02d}",
            segments=segments,
        ))

    for index in range(CATEGORY_COUNT):
        number = index + 1
        latest_id = f"memory-{number:02d}-5"
        segments = [
            _segment(f"memory-{number:02d}-0", 0, "用户最初偏好每周一发送周报。", 0.95, stale=True),
            _segment(f"memory-{number:02d}-1", 1, "系统已记录最初偏好。", 0.82),
            _segment(f"memory-{number:02d}-2", 2, "用户考虑改为周三，但没有确认。", 0.88, stale=True),
            _segment(f"memory-{number:02d}-3", 3, "助手询问是否确认变更。", 0.73),
            _segment(f"memory-{number:02d}-4", 4, "用户明确确认变更。", 0.71),
            _segment(latest_id, 5, f"用户当前偏好每周{3 + index % 3}下午发送周报。", 0.68, relevant=True, latest=True),
        ]
        cases.append(_case(
            case_id=f"EVO-DEV-MEM-{number:03d}",
            category="agent_memory",
            surface="agent_memory",
            query="用户当前确认的周报发送偏好是什么？",
            stream_id=f"memory:dev:user-{number:02d}:user:user-{number:02d}",
            segments=segments,
        ))

    assert len(cases) == 120
    assert len({case["case_id"] for case in cases}) == 120
    return cases


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="evaluation/evo_dev_120.jsonl")
    parser.add_argument("--manifest", default="evaluation/evo_dev_120.manifest.json")
    args = parser.parse_args()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(
        json.dumps(case, ensure_ascii=False, sort_keys=True) + "\n"
        for case in build_cases()
    )
    output.write_text(payload, encoding="utf-8")
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "purpose": "development_only_parameter_selection",
        "release_score_eligible": False,
        "case_count": 120,
        "category_counts": {
            "document_coreference": 30,
            "version_conflict": 30,
            "temporal_update": 30,
            "agent_memory": 30,
        },
        "dataset_path": output.as_posix(),
        "dataset_sha256": digest,
        "generator": "scripts/build_evo_dev_dataset.py",
    }
    manifest_path = Path(args.manifest)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

