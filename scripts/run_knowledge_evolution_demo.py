"""Run the internship-sized knowledge extraction/check/evaluation loop."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--diff-file",
        default="examples/knowledge_evolution/change.diff",
        help="Unified Git diff used for deterministic candidate extraction.",
    )
    parser.add_argument(
        "--eval-spec",
        default="examples/knowledge_evolution/eval.json",
        help="JSON containing baseline documents and held-out queries.",
    )
    parser.add_argument("--db", default="data/knowledge_evolution_demo.sqlite3")
    parser.add_argument("--output", default="reports/knowledge_evolution_demo.json")
    parser.add_argument("--tenant-id", default="demo-tenant")
    parser.add_argument("--user-id", default="demo-user")
    parser.add_argument("--scope-id", default="docflow")
    parser.add_argument(
        "--backend",
        choices=("sqlite", "configured"),
        default="sqlite",
        help="Use hermetic SQLite or the configured Docker/MySQL relational backend.",
    )
    return parser.parse_args()


def _resolve(path: str) -> Path:
    value = Path(path)
    return value if value.is_absolute() else PROJECT_ROOT / value


def _markdown(report: dict[str, Any]) -> str:
    baseline = report["evaluation"]["baseline"]
    candidate = report["evaluation"]["candidate"]
    delta = report["evaluation"]["delta"]
    return "\n".join(
        [
            "# Knowledge Evolution Demo Result",
            "",
            f"- Decision: `{report['evaluation']['decision']}`",
            f"- Extracted candidates: `{report['candidate_count']}`",
            f"- Staged Wiki revisions: `{len(report['staged_wiki'])}`",
            "",
            "| Arm | Recall@5 | Precision@5 | MRR | Citation accuracy | P95 ms |",
            "|---|---:|---:|---:|---:|---:|",
            f"| Document-only | {baseline['recall_at_k']:.4f} | {baseline['precision_at_k']:.4f} | {baseline['mrr']:.4f} | {baseline['citation_accuracy']:.4f} | {baseline['p95_latency_ms']:.3f} |",
            f"| Document+Wiki | {candidate['recall_at_k']:.4f} | {candidate['precision_at_k']:.4f} | {candidate['mrr']:.4f} | {candidate['citation_accuracy']:.4f} | {candidate['p95_latency_ms']:.3f} |",
            "",
            f"Recall delta: `{delta['recall_at_k']:+.4f}`; precision delta: `{delta['precision_at_k']:+.4f}`.",
            "",
            "This is an offline, candidate-only demonstration. It is not production Shadow or Canary evidence.",
            "",
        ]
    )


def main() -> int:
    args = parse_args()
    if args.backend == "sqlite":
        os.environ["DOCFLOW_RELATIONAL_BACKEND"] = "sqlite"
        os.environ["DOCFLOW_REQUIRE_MYSQL"] = "0"
    os.environ["AGENT_EVOLUTION_MODE"] = "demo"

    from knowledge_evolution.evaluator import DocumentWikiRetriever, LexicalCorpusRetriever
    from knowledge_evolution.models import EvidenceRef, ExperienceEventInput, KnowledgeEvalCase, OutcomeStatus
    from knowledge_evolution.service import KnowledgeEvolutionService
    from knowledge_evolution.store import KnowledgeEvolutionStore

    diff_path = _resolve(args.diff_file)
    eval_path = _resolve(args.eval_spec)
    output_path = _resolve(args.output)
    diff_text = diff_path.read_text(encoding="utf-8")
    spec = json.loads(eval_path.read_text(encoding="utf-8"))
    db_path = None if args.backend == "configured" else str(_resolve(args.db))
    service = KnowledgeEvolutionService(KnowledgeEvolutionStore(db_path), mode="demo")
    event = ExperienceEventInput(
        tenant_id=args.tenant_id,
        user_id=args.user_id,
        event_type="git_diff_completed",
        source_type="git_diff",
        source_ref=f"demo:{diff_path.name}",
        payload={"diff_file": str(diff_path.relative_to(PROJECT_ROOT))},
        evidence=(
            EvidenceRef(
                kind="deterministic_test",
                ref="pytest:knowledge-evolution-demo",
                verified_level="deterministic_test",
            ),
        ),
        trace_id="demo-trace",
        run_id="demo-run",
        task_id="demo-task",
        reported_outcome=OutcomeStatus.SUCCESS,
    )
    processed = service.process_git_diff(
        event,
        diff_text=diff_text,
        scope_type="project",
        scope_id=args.scope_id,
    )
    staged: list[dict[str, Any]] = []
    for item in processed["candidates"]:
        if item["validation"]["status"] != "passed":
            continue
        candidate = item["candidate"]
        staged.append(
            service.stage_candidate(
                str(candidate["candidate_id"]),
                int(candidate["revision"]),
                tenant_id=args.tenant_id,
            )
        )
    if not staged:
        raise RuntimeError("demo produced no validated Wiki candidate")

    pages = service.store.list_wiki_pages(
        tenant_id=args.tenant_id,
        scope_type="project",
        scope_id=args.scope_id,
    )
    page_by_title = {str(page["title"]): f"wiki:{page['page_id']}" for page in pages}
    cases: list[KnowledgeEvalCase] = []
    for raw in spec["cases"]:
        expected_ids = list(raw.get("expected_ids") or [])
        expected_ids.extend(page_by_title[title] for title in raw.get("expected_titles") or [])
        cases.append(
            KnowledgeEvalCase(
                id=str(raw["id"]),
                query=str(raw["query"]),
                expected_ids=tuple(expected_ids),
                tags=tuple(raw.get("tags") or []),
            )
        )
    # The CLI tenant is authoritative.  Demo fixtures must not retain a fixed
    # tenant when the runner is used for Docker/MySQL smoke verification.
    documents = [
        {**dict(document), "tenant_id": args.tenant_id}
        for document in (spec.get("documents") or [])
    ]
    baseline = LexicalCorpusRetriever(documents)
    treatment = DocumentWikiRetriever(
        baseline,
        service.store,
        tenant_id=args.tenant_id,
        scope_type="project",
        scope_id=args.scope_id,
    )
    first = processed["candidates"][0]["candidate"]
    evaluation = service.run_paired_eval(
        tenant_id=args.tenant_id,
        candidate_id=str(first["candidate_id"]),
        candidate_revision=int(first["revision"]),
        cases=cases,
        baseline_search=baseline.search,
        candidate_search=treatment.search,
    )
    report = {
        "schema_version": "knowledge-evolution-demo-v1",
        "mode": service.mode,
        "candidate_count": len(processed["candidates"]),
        "event_id": processed["event"]["event_id"],
        "candidates": processed["candidates"],
        "staged_wiki": staged,
        "evaluation": evaluation,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    output_path.with_suffix(".md").write_text(_markdown(report), encoding="utf-8")
    print(json.dumps({
        "report": str(output_path),
        "decision": evaluation["decision"],
        "candidate_count": len(processed["candidates"]),
        "staged_wiki": len(staged),
    }, ensure_ascii=False))
    return 0 if evaluation["decision"] == "keep_staged" else 2


if __name__ == "__main__":
    raise SystemExit(main())
