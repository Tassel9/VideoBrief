#!/usr/bin/env python3
"""Migrate legacy expected_tools YAML cases into Tool Calling Eval v1 JSONL."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml


SEARCH_TOOLS = {"doc_search", "knowledge_search", "agent_memory_search", "web_search"}
DOCUMENT_TOOLS = {"doc_search", "doc_summarize", "doc_keywords", "doc_proofread"}
DEPENDENCIES = {
    "eval_032_multi_agent": {"step_2": ["step_1"], "step_3": ["step_1"]},
    "eval_034_tool_chain": {"step_2": ["step_1"], "step_3": ["step_2"]},
    "eval_050_memory_cross_round": {"step_2": ["step_1"]},
}


def normalize_strategy(value: str) -> str:
    compact = "".join(char for char in str(value or "").lower() if char.isalnum())
    return {
        "direct": "direct",
        "directtool": "direct",
        "boundedreact": "bounded_react",
        "plansolve": "plan_and_solve",
        "planandsolve": "plan_and_solve",
    }.get(compact, compact)


def convert(source: Path, raw: dict[str, Any]) -> dict[str, Any] | None:
    tools = [str(item) for item in (raw.get("expected_tools") or ())]
    if not tools:
        return None
    case_id = str(raw["case_id"])
    context: dict[str, Any] = {}
    if any(tool in DOCUMENT_TOOLS for tool in tools):
        context["document_id"] = f"fixture:{case_id}"
    calls = []
    dependencies = DEPENDENCIES.get(case_id, {})
    for index, tool in enumerate(tools, 1):
        step_id = f"step_{index}"
        arguments: dict[str, Any] = {}
        if tool in SEARCH_TOOLS:
            arguments["query"] = {"match": "predicate", "value": "non_empty"}
        if tool in DOCUMENT_TOOLS:
            arguments["doc_id"] = {"match": "context_ref", "value": "document_id"}
        calls.append({
            "id": step_id,
            "tool": tool,
            "depends_on": dependencies.get(step_id, []),
            "arguments": arguments,
        })
    category = str(raw.get("category") or "legacy")
    categories = ["positive", "multi_tool" if len(calls) > 1 else "single_tool", category]
    if any(call["depends_on"] for call in calls):
        categories.append("dependency")
    categories.extend(str(tag) for tag in (raw.get("tags") or ()))
    return {
        "schema_version": "tool-calling-eval-v1",
        "id": case_id,
        "categories": list(dict.fromkeys(categories)),
        "question": str(raw.get("question") or ""),
        "context": context,
        "expected": {
            "should_call_tool": True,
            "calls": calls,
            "forbidden_tools": list(raw.get("forbidden_tools") or ()),
            "clarification": {"required": False},
            "max_tool_calls": len(calls),
            "strategy": normalize_strategy(str(raw.get("expected_strategy") or "")),
            "final_answer": {
                "required": True,
                "contains_all": list(raw.get("expected_answer_keywords") or ()),
            },
        },
        "metadata": {
            "legacy_source": source.as_posix(),
            "legacy_expected_strategy": str(raw.get("expected_strategy") or ""),
            "difficulty": str(raw.get("difficulty") or ""),
            "description": str(raw.get("description") or ""),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="doc/eval_cases")
    parser.add_argument(
        "--output",
        default="evaluation/tool_calling/datasets/tool_calling_v1.jsonl",
    )
    args = parser.parse_args()
    source_root = Path(args.source)
    rows = []
    for source in sorted(source_root.rglob("*.yaml")):
        raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        converted = convert(source, raw)
        if converted is not None:
            rows.append(converted)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = "\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows) + "\n"
    output.write_text(payload, encoding="utf-8")
    print(json.dumps({"cases": len(rows), "output": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
