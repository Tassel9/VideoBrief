from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.document_text_extractor import DocumentParseError, extract_document_async
from evaluation.document_benchmark_metrics import (
    BenchmarkObservation,
    GateResult,
    MetricValue,
    aggregate_scores,
    evidence_complexity,
    evidence_complexity_audit,
    evaluate_candidate_gates,
    evaluate_release_gates,
    metric_contract_for_datasets,
    looks_like_refusal,
    paired_bootstrap_ci,
    percentile,
    score_case,
)
from agents.cost_tracker import CostTracker
from evaluation.document_benchmark_judge import (
    JUDGE_PROMPT_VERSION,
    OpenAICompatibleSemanticJudge,
    human_review_complete,
    judge_three_times,
    select_human_review_cases,
)
from evaluation.document_benchmark_models import DocumentBenchmarkCase, benchmark_case_hash, load_cases
from evaluation.document_benchmark_reporting import write_benchmark_report
from evaluation.release_ledger import record_release_candidate
from evaluation.ragas_evaluator import (
    RagasEvaluator,
    build_ragas_sample,
)
from mcp.rag_retrieval_policy import RagRetrievalPolicyConfig


class _DeterministicFakeOCR:
    async def extract_text(self, content: bytes, *, filename: str = "", content_type: str = ""):
        from core.multimodal_extraction import ExtractionResult, ExtractionStatus
        from core.multimodal_input import InputModality

        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider="fake_ci",
            model="deterministic-v1",
            status=ExtractionStatus.SUCCESS if content else ExtractionStatus.FAILED,
            text="deterministic fake OCR content for pipeline verification" if content else "",
            error="" if content else "empty input",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the isolated DocFlow multi-format document benchmark")
    parser.add_argument("--cases", required=True)
    parser.add_argument("--data-root", default="")
    parser.add_argument("--profile", choices=("pr", "nightly", "release"), default="pr")
    parser.add_argument("--mode", choices=("parser", "service"), default="parser")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--bearer-token", default=os.getenv("DOCFLOW_EVAL_BEARER_TOKEN", ""))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--control-summary", default="")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--fake-ocr", action="store_true", help="Use deterministic offline OCR in parser/PR CI mode")
    parser.add_argument("--repetitions", type=int, default=0, help="Query repetitions; release defaults to five")
    parser.add_argument("--semantic-judge", action="store_true", help="Run the fixed judge three times per answer")
    parser.add_argument("--ragas", action="store_true", help="Run the optional Ragas semantic metric layer")
    parser.add_argument("--top-k", type=int, default=5, help="Final evidence chunks supplied to the answer model")
    parser.add_argument(
        "--candidate-k",
        type=int,
        default=0,
        help="Optional retrieval candidate pool before reranking; 0 uses the policy multiplier",
    )
    parser.add_argument("--human-review-file", default="", help="Completed human_review_queue.jsonl")
    parser.add_argument(
        "--resume-cases",
        default="",
        help="Reuse successful rows from a prior report cases.jsonl and rerun only failures",
    )
    args = parser.parse_args()
    if not 1 <= args.top_k <= 50:
        raise SystemExit("--top-k must be between 1 and 50")
    if args.candidate_k and not args.top_k <= args.candidate_k <= 200:
        raise SystemExit("--candidate-k must be 0 or between --top-k and 200")
    _assert_isolated_environment()
    if args.profile == "release":
        _assert_release_reproducibility(Path(args.cases))
    judge_independent = _validate_judge_independence(args.profile, args.semantic_judge)
    ragas_independent = _validate_ragas_independence(args.profile, args.ragas)
    cases = load_cases(args.cases)
    selected = _select_profile_cases(cases, args.profile)
    if args.profile == "release" and args.mode != "service":
        raise SystemExit("release profile must use --mode service and the real upload/chat path")
    if args.profile == "release" and not args.semantic_judge:
        raise SystemExit("release profile requires --semantic-judge")
    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    output = ROOT / "reports" / "document_benchmark" / run_id
    data_root = Path(args.data_root).resolve() if args.data_root else Path(args.cases).resolve().parent
    repetitions = args.repetitions or (5 if args.profile == "release" else 1)
    rows: List[Dict[str, Any]] = []
    judge_config: Dict[str, Any] = {}
    ragas_config: Dict[str, Any] = {}
    upload_cache: Dict[str, Dict[str, Any]] = {}
    resumed_rows = _load_resume_rows(Path(args.resume_cases), selected, args) if args.resume_cases else {}
    for repeat_index in range(1, repetitions + 1):
        args._run_scope = run_id
        args._repeat_index = repeat_index
        prior = {
            case_id: row
            for (row_repeat, case_id), row in resumed_rows.items()
            if row_repeat == repeat_index
            and row.get("observation", {}).get("status") == "success"
        }
        pending = [case for case in selected if case.case_id not in prior]
        print(
            f"benchmark repeat {repeat_index}/{repetitions}: {len(selected)} cases "
            f"({len(prior)} resumed, {len(pending)} pending)",
            flush=True,
        )
        batch = asyncio.run(_run(pending, data_root, args, upload_cache=upload_cache)) if pending else []
        for row in batch:
            row["repeat_index"] = repeat_index
        batch_by_case = {str(row.get("case", {}).get("case_id", "")): row for row in batch}
        rows.extend(prior.get(case.case_id) or batch_by_case[case.case_id] for case in selected)
    _write_phase_checkpoint(output, "service", rows, judge_config, ragas_config)
    if args.semantic_judge:
        print("semantic judge: three temperature-0 votes per case", flush=True)
        judge_config = asyncio.run(_apply_semantic_judges(rows))
        _write_phase_checkpoint(output, "semantic_judge", rows, judge_config, ragas_config)
    if args.ragas:
        print("Ragas: scoring one representative answer per case", flush=True)
        ragas_config = asyncio.run(_apply_ragas_scores(rows))
        _write_phase_checkpoint(output, "ragas", rows, judge_config, ragas_config)
    if args.human_review_file:
        _apply_human_reviews(
            rows,
            Path(args.human_review_file),
            require_dual=args.profile == "release",
        )
    scored = [_metric_objects(row["scores"]) for row in rows]
    overall = aggregate_scores(scored)
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["case"]["modality"]].append(_metric_objects(row["scores"]))
    by_modality = {name: aggregate_scores(values) for name, values in grouped.items()}
    complexity_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        case = DocumentBenchmarkCase.from_dict(row["case"])
        complexity_groups[evidence_complexity(case)].append(_metric_objects(row["scores"]))
    by_evidence_complexity = {
        name: aggregate_scores(values) for name, values in complexity_groups.items()
    }
    native_accuracy = _value(by_modality, "pdf_native", "answer_accuracy")
    scan_accuracy = _value(by_modality, "pdf_scan", "answer_accuracy")
    photo_accuracy = _value(by_modality, "photo", "answer_accuracy")
    if args.mode == "parser":
        gates = [
            GateResult(
                f"{modality}.parser_smoke",
                metrics["ingest_success"].value == 1.0,
                metrics["ingest_success"].value,
                "==",
                1.0,
            )
            for modality, metrics in by_modality.items()
        ]
    else:
        gates = evaluate_release_gates(
            by_modality,
            scan_answer_drop=_drop(native_accuracy, scan_accuracy),
            photo_answer_drop=_drop(native_accuracy, photo_accuracy),
            silent_empty_parses=sum(
                row["observation"]["parse_success"] and row["observation"].get("error_code") == "DOCUMENT_EMPTY"
                for row in rows
            ),
            scope_leaks=sum(row["observation"].get("scope_leakage", False) for row in rows),
            applicable_metrics=metric_contract_for_datasets(case.dataset for case in selected),
        )
    if args.semantic_judge:
        judge_failures = int(judge_config.get("failure_count", 0))
        gates.append(GateResult(
            "semantic_judge_failures",
            judge_failures == 0,
            float(judge_failures),
            "==",
            0.0,
            reason="all requested semantic votes must complete",
        ))
    if args.ragas:
        ragas_failures = int(ragas_config.get("failure_count", 0))
        gates.append(GateResult(
            "ragas_failures",
            ragas_failures == 0,
            float(ragas_failures),
            "==",
            0.0,
            reason="all requested Ragas metrics must complete",
        ))
    case_hash = benchmark_case_hash(selected)
    query_latency_p50 = percentile((row["observation"].get("latency_ms") for row in rows), 50)
    query_latency_p95 = percentile((row["observation"].get("latency_ms") for row in rows), 95)
    if args.profile == "release":
        gates.append(GateResult(
            "query_latency_p95_ms",
            query_latency_p95.value is not None and query_latency_p95.value <= 30000.0,
            query_latency_p95.value,
            "<=",
            30000.0,
        ))
        required_reviews = set(select_human_review_cases(rows))
        completed_reviews = {
            str(row.get("case", {}).get("case_id", ""))
            for row in rows
            if human_review_complete(
                row.get("observation", {}).get("human_review") or {}, require_dual=True
            )
        }
        review_rate = (
            len(required_reviews.intersection(completed_reviews)) / len(required_reviews)
            if required_reviews else 1.0
        )
        gates.append(GateResult("human_review_complete", review_rate == 1.0, review_rate, "==", 1.0))
    mean_answer_cost = _mean_optional(row["observation"].get("cost") for row in rows)
    total_answer_tokens = sum(int(row["observation"].get("token_count") or 0) for row in rows)
    total_answer_cost = sum(float(row["observation"].get("cost") or 0.0) for row in rows)
    policy_config = RagRetrievalPolicyConfig.from_env()
    metadata = {
        "evaluation_contract": "document-benchmark-v3",
        "run_id": run_id,
        "profile": args.profile,
        "mode": args.mode,
        "case_hash": case_hash,
        "case_count": len(selected),
        "retrieval_top_k": args.top_k,
        "retrieval_candidate_k": args.candidate_k or max(
            args.top_k * policy_config.candidate_multiplier, args.top_k
        ),
        "evidence_complexity_audit": evidence_complexity_audit(selected),
        "code_version": _git_version(),
        "workspace_clean": "-dirty-" not in _git_version() and "-workspace-" not in _git_version(),
        "image_digest": os.getenv("DOCUMENT_EVAL_IMAGE_DIGEST", "unknown"),
        "dataset_sha256": _sha256_file(Path(args.cases)),
        "policy_config_hash": policy_config.config_hash(),
        "index_hash": os.getenv("DOCUMENT_INDEX_HASH", "unknown"),
        "answer_prompt_version": os.getenv("DOCUMENT_EVAL_ANSWER_PROMPT_VERSION", "unknown"),
        "answer_model": os.getenv("DOCUMENT_EVAL_ANSWER_MODEL", "unknown"),
        "strategy_version": os.getenv("RAG_RETRIEVAL_POLICY_VERSION", "unknown"),
        "index_version": os.getenv("DOCUMENT_INDEX_VERSION", "parsed-document-v1"),
        "embedding": os.getenv("EMBEDDING_MODEL", "unknown"),
        "ocr_provider": os.getenv("OCR_PROVIDER", "unknown"),
        "ocr_model": os.getenv("OCR_MODEL", "unknown"),
        "xlsx_max_cells": int(os.getenv("DOCUMENT_XLSX_MAX_CELLS", "500000")),
        "xlsx_max_blocks": int(os.getenv("DOCUMENT_XLSX_MAX_BLOCKS", "10000")),
        "xlsx_max_text_chars": int(os.getenv("DOCUMENT_XLSX_MAX_TEXT_CHARS", "1000000")),
        "xlsx_max_worksheet_xml_bytes": int(
            os.getenv("DOCUMENT_XLSX_MAX_WORKSHEET_XML_BYTES", "8000000")
        ),
        "judge_provider": judge_config.get("provider", "not-run"),
        "judge_model": judge_config.get("model", "not-run"),
        "judge_prompt_version": JUDGE_PROMPT_VERSION if args.semantic_judge else "not-run",
        "random_seed": 20260714,
        "repetitions": repetitions,
        "stability": _stability_metrics(rows),
        "query_latency_p50_ms": query_latency_p50.to_dict(),
        "query_latency_p95_ms": query_latency_p95.to_dict(),
        "answer_tokens_total": total_answer_tokens,
        "answer_cost_total_usd": total_answer_cost,
        "answer_cost_mean_per_case_usd": mean_answer_cost,
        "judge_tokens_total": judge_config.get("token_count", 0),
        "judge_cost_total_usd": judge_config.get("cost", 0.0),
        "judge_failure_count": judge_config.get("failure_count", 0),
        "judge_independent": judge_independent,
        "ragas_enabled": bool(args.ragas),
        "ragas_version": ragas_config.get("version", "not-run"),
        "ragas_provider": ragas_config.get("provider", "not-run"),
        "ragas_model": ragas_config.get("model", "not-run"),
        "ragas_metrics": ragas_config.get("metrics", []),
        "ragas_evaluated_case_count": ragas_config.get("evaluated_case_count", 0),
        "ragas_failure_count": ragas_config.get("failure_count", 0),
        "ragas_latency_total_ms": ragas_config.get("latency_total_ms", 0.0),
        "ragas_independent": ragas_independent,
        "scoring_layers": [
            "deterministic",
            *(["semantic_judge"] if args.semantic_judge else []),
            *(["ragas"] if args.ragas else []),
            "human_review",
        ],
    }
    comparison, candidate_gates = _compare(
        args.control_summary,
        case_hash,
        overall,
        rows,
        candidate_p95_ms=query_latency_p95.value,
        candidate_cost=mean_answer_cost,
    )
    gates.extend(candidate_gates)
    write_benchmark_report(
        output,
        metadata=metadata,
        overall=overall,
        by_modality=by_modality,
        by_evidence_complexity=by_evidence_complexity,
        gates=gates,
        cases=rows,
        comparison=comparison,
    )
    (output / "checkpoint.json").unlink(missing_ok=True)
    if args.profile == "release":
        record_release_candidate(metadata=metadata, gates=gates, report_path=output)
    print(str(output))
    return 0 if all(gate.passed for gate in gates if gate.hard) else 2


def _validate_judge_independence(profile: str, semantic_judge: bool) -> bool:
    if not semantic_judge:
        return profile != "release"
    answer_provider = os.getenv("DOCUMENT_EVAL_ANSWER_PROVIDER", "deepseek").strip().lower()
    answer_model = os.getenv("DOCUMENT_EVAL_ANSWER_MODEL", os.getenv("DEEPSEEK_MODEL", "")).strip().lower()
    judge_provider = os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "").strip().lower()
    judge_model = os.getenv("DOCUMENT_EVAL_JUDGE_MODEL", "").strip().lower()
    explicit_judge = all(os.getenv(name, "").strip() for name in (
        "DOCUMENT_EVAL_JUDGE_BASE_URL",
        "DOCUMENT_EVAL_JUDGE_API_KEY",
        "DOCUMENT_EVAL_JUDGE_MODEL",
        "DOCUMENT_EVAL_JUDGE_PROVIDER",
    ))
    independent = bool(
        explicit_judge
        and answer_provider
        and answer_model
        and judge_provider != answer_provider
        and judge_model != answer_model
    )
    if profile == "release" and not independent:
        raise SystemExit(
            "release profile requires explicit DOCUMENT_EVAL_JUDGE_* settings "
            "with a provider and model different from the answer model"
        )
    return independent


def _validate_ragas_independence(profile: str, ragas_enabled: bool) -> bool:
    if not ragas_enabled:
        return True
    answer_provider = os.getenv("DOCUMENT_EVAL_ANSWER_PROVIDER", "deepseek").strip().lower()
    answer_model = os.getenv("DOCUMENT_EVAL_ANSWER_MODEL", os.getenv("DEEPSEEK_MODEL", "")).strip().lower()
    ragas_provider = (
        os.getenv("DOCUMENT_EVAL_RAGAS_PROVIDER", "")
        or os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "")
    ).strip().lower()
    ragas_model = (
        os.getenv("DOCUMENT_EVAL_RAGAS_MODEL", "")
        or os.getenv("DOCUMENT_EVAL_JUDGE_MODEL", "")
    ).strip().lower()
    base_url = os.getenv("DOCUMENT_EVAL_RAGAS_BASE_URL", "") or os.getenv("DOCUMENT_EVAL_JUDGE_BASE_URL", "")
    api_key = os.getenv("DOCUMENT_EVAL_RAGAS_API_KEY", "") or os.getenv("DOCUMENT_EVAL_JUDGE_API_KEY", "")
    explicit = all((base_url.strip(), api_key.strip(), ragas_provider, ragas_model))
    independent = bool(
        explicit
        and answer_provider
        and answer_model
        and ragas_provider != answer_provider
        and ragas_model != answer_model
    )
    if profile == "release" and not independent:
        raise SystemExit(
            "release profile requires explicit DOCUMENT_EVAL_RAGAS_* or DOCUMENT_EVAL_JUDGE_* settings "
            "with a provider and model different from the answer model"
        )
    return independent


def _apply_human_reviews(
    rows: List[Dict[str, Any]],
    path: Path,
    *,
    require_dual: bool = False,
) -> None:
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    adjudications: Dict[str, Dict[str, Any]] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        if not line.strip():
            continue
        payload = json.loads(line)
        case_id = str(payload.get("case_id") or "").strip()
        review = dict(payload.get("human_review") or {})
        incoming = review.get("reviews") if isinstance(review.get("reviews"), list) else [review]
        completed = [item for item in incoming if isinstance(item, dict) and item]
        if not case_id or not completed:
            raise SystemExit(f"incomplete human review at {path}:{line_number}")
        for item in completed:
            if not item.get("reviewer") or item.get("verdict") is None:
                raise SystemExit(f"incomplete human review at {path}:{line_number}")
            grouped[case_id].append(dict(item))
        if isinstance(review.get("adjudication"), dict) and review["adjudication"]:
            adjudications[case_id] = dict(review["adjudication"])

    reviews: Dict[str, Dict[str, Any]] = {}
    for case_id, items in grouped.items():
        by_reviewer = {str(item["reviewer"]).strip(): item for item in items}
        independent = list(by_reviewer.values())
        normalized: Dict[str, Any] = {
            "reviews": independent,
            "reviewers": sorted(by_reviewer),
            "adjudication": adjudications.get(case_id) or {},
        }
        if not human_review_complete(normalized, require_dual=require_dual):
            contract = "two independent reviews and adjudication on disagreement" if require_dual else "one review"
            raise SystemExit(f"human review for {case_id} does not satisfy {contract}")
        verdicts = {bool(item["verdict"]) for item in independent[:2]}
        adjudication = normalized["adjudication"]
        final_verdict = bool(adjudication["verdict"]) if len(verdicts) > 1 else bool(independent[0]["verdict"])
        normalized.update({
            "reviewer": ",".join(sorted(by_reviewer)),
            "verdict": final_verdict,
        })
        for field in ("accuracy", "faithfulness", "citation_correct", "refusal_correct"):
            values = [float(item[field]) for item in independent if item.get(field) is not None]
            if values:
                normalized[field] = sum(values) / len(values)
        reviews[case_id] = normalized
    for row in rows:
        case_id = str(row.get("case", {}).get("case_id", ""))
        if case_id not in reviews:
            continue
        row["observation"]["human_review"] = reviews[case_id]
        case = DocumentBenchmarkCase.from_dict(row["case"])
        observation = BenchmarkObservation(**row["observation"])
        row["scores"] = {
            name: value.to_dict() for name, value in score_case(case, observation).items()
        }


async def _run(cases, data_root: Path, args, *, upload_cache: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    if args.mode == "parser":
        return await _run_parser(cases, data_root, args)
    return await _run_service(cases, data_root, args, upload_cache=upload_cache)


async def _run_parser(cases, data_root: Path, args) -> List[Dict[str, Any]]:
    parsed_cache: Dict[str, Tuple[bool, float, str]] = {}
    rows = []
    for case in cases:
        if case.modality == "photo" and not args.fake_ocr:
            observation = BenchmarkObservation(
                case.case_id,
                "unsupported",
                parse_success=False,
                error_code="DOCUMENT_PHOTO_REQUIRES_MULTIMODAL",
                evaluated_stages=("parse",),
            )
        elif case.modality == "photo":
            started = time.perf_counter()
            result = await _DeterministicFakeOCR().extract_text(
                (data_root / case.input_file).read_bytes(),
                filename=Path(case.input_file).name,
                content_type="image/png",
            )
            observation = BenchmarkObservation(
                case.case_id,
                "success" if result.ok else "failed",
                parse_success=result.ok,
                parse_latency_ms=(time.perf_counter() - started) * 1000,
                error_code="" if result.ok else "DOCUMENT_OCR_EMPTY",
                evaluated_stages=("parse",),
            )
        else:
            cache_key = case.input_file
            if cache_key not in parsed_cache:
                started = time.perf_counter()
                try:
                    parsed = await extract_document_async(
                        data_root / case.input_file,
                        _file_type(case.modality),
                        ocr_adapter=_DeterministicFakeOCR() if args.fake_ocr else None,
                    )
                    if not parsed.text.strip():
                        raise DocumentParseError("DOCUMENT_EMPTY", "parsed document is empty")
                    parsed_cache[cache_key] = (True, (time.perf_counter() - started) * 1000, "")
                except Exception as ex:
                    parsed_cache[cache_key] = (
                        False,
                        (time.perf_counter() - started) * 1000,
                        str(getattr(ex, "error_code", "DOCUMENT_PARSE_FAILED")),
                    )
            success, latency, error_code = parsed_cache[cache_key]
            observation = BenchmarkObservation(
                case.case_id,
                "success" if success else "unsupported" if error_code.endswith("DISABLED") else "failed",
                parse_success=success,
                parse_latency_ms=latency,
                error_code=error_code,
                failure_stage="parser" if not success else "",
                evaluated_stages=("parse",),
            )
        rows.append(_row(case, observation))
    return rows


async def _run_service(cases, data_root: Path, args, *, upload_cache: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {args.bearer_token}"} if args.bearer_token else {}
    concurrency = max(int(os.getenv("DOCUMENT_EVAL_QUERY_CONCURRENCY", "4")), 1)
    limits = httpx.Limits(max_connections=concurrency * 2, max_keepalive_connections=concurrency)
    semaphore = asyncio.Semaphore(concurrency)
    upload_locks: Dict[str, asyncio.Lock] = {}
    progress_lock = asyncio.Lock()
    completed = 0

    async with httpx.AsyncClient(base_url=args.base_url, headers=headers, timeout=args.timeout, limits=limits) as client:
        async def process_case(case_index: int, case: Any) -> Tuple[int, Dict[str, Any]]:
            nonlocal completed
            run_scope = str(getattr(args, "_run_scope", "adhoc")).strip() or "adhoc"
            repeat_index = int(getattr(args, "_repeat_index", 1))
            conv_id = f"eval-{run_scope}-r{repeat_index}-{case.case_id}"
            file_path = data_root / case.input_file
            uploaded: Dict[str, Any]
            async with semaphore:
                try:
                    cache_key = case.input_file
                    upload_lock = upload_locks.setdefault(cache_key, asyncio.Lock())
                    async with upload_lock:
                        if cache_key not in upload_cache:
                            try:
                                upload_cache[cache_key] = await _upload_and_wait(
                                    client, case, file_path, conv_id, args.timeout
                                )
                            except Exception as ex:
                                error_code = str(getattr(ex, "error_code", ""))
                                if error_code.startswith("DOCUMENT_"):
                                    upload_cache[cache_key] = {
                                        "_failure": True,
                                        "error_code": error_code,
                                        "error_message": str(ex)[:1000],
                                    }
                                raise
                        uploaded = upload_cache[cache_key]
                        if uploaded.get("_failure"):
                            raise _cached_upload_error(uploaded)
                    await _ensure_upload_attached(client, uploaded, conv_id)
                except httpx.TimeoutException as ex:
                    observation = BenchmarkObservation(
                        case.case_id,
                        "failed",
                        parse_success=False,
                        error_code="BENCHMARK_UPLOAD_TIMEOUT",
                        error_message=f"{type(ex).__name__}: {ex}"[:1000],
                        failure_stage="ingest",
                        conv_id=conv_id,
                        evaluated_stages=("parse",),
                    )
                except Exception as ex:
                    observation = BenchmarkObservation(
                        case.case_id,
                        "failed",
                        parse_success=False,
                        error_code=str(getattr(ex, "error_code", "BENCHMARK_INGEST_FAILED")),
                        error_message=f"{type(ex).__name__}: {ex}"[:1000],
                        failure_stage="ingest",
                        conv_id=conv_id,
                        evaluated_stages=("parse",),
                    )
                else:
                    observation = await _query_service_case(client, case, uploaded, conv_id, args)

            async with progress_lock:
                completed += 1
                if completed % 25 == 0 or completed == len(cases):
                    print(f"service progress: {completed}/{len(cases)}", flush=True)
            return case_index, _row(case, observation)

        completed_rows = await asyncio.gather(
            *(process_case(case_index, case) for case_index, case in enumerate(cases))
        )
    return [row for _, row in sorted(completed_rows, key=lambda item: item[0])]


def _cached_upload_error(cached: Dict[str, Any]) -> RuntimeError:
    error = RuntimeError(str(cached.get("error_message") or "document ingestion failed"))
    error.error_code = str(cached.get("error_code") or "DOCUMENT_INGEST_FAILED")
    return error


async def _query_service_case(
    client: httpx.AsyncClient,
    case: Any,
    uploaded: Dict[str, Any],
    conv_id: str,
    args: Any,
) -> BenchmarkObservation:
    started = time.perf_counter()
    try:
        payload = {
            "message": case.question,
            "user_id": "eval-user",
            "tenant_id": "eval-tenant",
            "conv_id": conv_id,
            "doc_id": uploaded.get("doc_id"),
            "top_k": args.top_k,
            "candidate_k": args.candidate_k or None,
            "show_trace": True,
            "web_search_enabled": False,
            "auto_mode": False,
            "use_router": False,
        }
        answer_model = os.getenv("DOCUMENT_EVAL_ANSWER_MODEL", "").strip()
        if answer_model:
            payload["model"] = answer_model
        response = await client.post("/documents/chat", json=payload)
        response.raise_for_status()
        body = response.json()
        sources, scope_leakage = _normalize_sources(list(body.get("sources") or []), case, uploaded)
        answer = str(body.get("response") or "")
        usage = ((body.get("generation") or {}).get("usage") or {})
        prompt_tokens = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        completion_tokens = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        model_used = str(body.get("model_used") or os.getenv("DOCUMENT_EVAL_ANSWER_MODEL", ""))
        prices = CostTracker.MODEL_PRICES.get(model_used, CostTracker.MODEL_PRICES["__default__"])
        estimated_cost = (
            prompt_tokens / 1_000_000 * prices["prompt"]
            + completion_tokens / 1_000_000 * prices["completion"]
        )
        return BenchmarkObservation(
            case.case_id,
            "success",
            answer=answer,
            abstained=_looks_like_refusal(answer),
            retrieved=tuple(sources),
            citations=tuple(sources),
            parse_success=True,
            latency_ms=(time.perf_counter() - started) * 1000,
            parse_latency_ms=uploaded.get("parse_latency_ms"),
            token_count=prompt_tokens + completion_tokens if usage else None,
            cost=estimated_cost if usage else None,
            scope_leakage=scope_leakage,
            uploaded_doc_id=str(uploaded.get("doc_id") or ""),
            uploaded_media_id=str(uploaded.get("media_id") or ""),
            conv_id=conv_id,
            answerability=str(body.get("answerability") or ""),
            retrieval_top_k=args.top_k,
            retrieval_candidate_k=_observed_candidate_k(body, args),
            retrieval_trace=dict((body.get("trace_summary") or {}).get("retrieval") or {}),
        )
    except httpx.TimeoutException as ex:
        error_code = "BENCHMARK_CHAT_TIMEOUT"
        error_message = str(ex)[:1000]
    except httpx.HTTPStatusError as ex:
        status_code = ex.response.status_code if ex.response is not None else 0
        error_code = f"BENCHMARK_CHAT_HTTP_{status_code}"
        error_message = ex.response.text[:1000] if ex.response is not None else str(ex)
    except Exception as ex:
        error_code = str(getattr(ex, "error_code", "BENCHMARK_SERVICE_FAILED"))
        error_message = str(ex)[:1000]
    return BenchmarkObservation(
        case.case_id,
        "failed",
        parse_success=True,
        parse_latency_ms=uploaded.get("parse_latency_ms"),
        latency_ms=(time.perf_counter() - started) * 1000,
        error_code=error_code,
        error_message=error_message,
        failure_stage="chat",
        uploaded_doc_id=str(uploaded.get("doc_id") or ""),
        uploaded_media_id=str(uploaded.get("media_id") or ""),
        conv_id=conv_id,
        retrieval_top_k=args.top_k,
        retrieval_candidate_k=args.candidate_k or None,
    )


def _observed_candidate_k(body: Dict[str, Any], args: Any) -> int:
    retrieval = (body.get("trace_summary") or {}).get("retrieval") or {}
    # candidate_k is the configured pre-rerank cutoff.  The number of unique
    # candidates actually produced is a different diagnostic and remains in
    # retrieval_trace.candidate_pool_count.
    observed = retrieval.get("candidate_k")
    if observed not in (None, ""):
        try:
            return int(observed)
        except (TypeError, ValueError):
            pass
    policy = RagRetrievalPolicyConfig.from_env()
    return int(args.candidate_k or max(args.top_k * policy.candidate_multiplier, args.top_k))


async def _apply_semantic_judges(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Judge one representative answer per case after stability repetitions complete."""
    raw_judge = OpenAICompatibleSemanticJudge()
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get("case", {}).get("case_id", ""))].append(row)
    concurrency = max(int(os.getenv("DOCUMENT_EVAL_JUDGE_CONCURRENCY", "2")), 1)
    semaphore = asyncio.Semaphore(concurrency)
    failures: List[str] = []

    class _LimitedJudge:
        model = raw_judge.model

        async def judge(self, payload):
            async with semaphore:
                return await raw_judge.judge(payload)

    judge = _LimitedJudge()

    async def evaluate(case_id: str, case_rows: List[Dict[str, Any]]) -> None:
        successful = [row for row in case_rows if row.get("observation", {}).get("status") == "success"]
        if not successful:
            return
        if all(_semantic_judge_complete(row.get("observation", {}).get("semantic_judge") or {}) for row in successful):
            return
        answer_counts = Counter(_normalize_answer(row["observation"].get("answer", "")) for row in successful)
        representative_answer = answer_counts.most_common(1)[0][0]
        representative = next(
            row for row in successful if _normalize_answer(row["observation"].get("answer", "")) == representative_answer
        )
        case_payload = representative["case"]
        observation = representative["observation"]
        payload = {
            "question": case_payload.get("question", ""),
            "answer": observation.get("answer", ""),
            "gold_answers": case_payload.get("gold_answers", []),
            "gold_facts": case_payload.get("gold_facts", []),
            "no_answer": bool(case_payload.get("no_answer", False)),
            "evidence": [
                str(item.get("content_preview") or item.get("content") or "")
                for item in observation.get("retrieved", [])
            ],
        }
        try:
            majority = await judge_three_times(judge, payload)
        except Exception as ex:
            failures.append(case_id)
            semantic = {
                "verdict": None,
                "score": None,
                "faithfulness": None,
                "agreement": 0,
                "prompt_version": JUDGE_PROMPT_VERSION,
                "basis": "judge_error",
                "runs": [],
                "error_code": "SEMANTIC_JUDGE_FAILED",
                "error_message": str(ex)[:1000],
                "failure_evidence": getattr(ex, "evidence", {}),
            }
            for row in successful:
                row["observation"]["semantic_judge"] = semantic
                case = DocumentBenchmarkCase.from_dict(row["case"])
                benchmark_observation = BenchmarkObservation(**row["observation"])
                row["scores"] = {
                    name: value.to_dict() for name, value in score_case(case, benchmark_observation).items()
                }
            return
        semantic = {
            "verdict": majority.verdict,
            "score": majority.score,
            "faithfulness": majority.faithfulness,
            "agreement": majority.agreement,
            "prompt_version": majority.prompt_version,
            "basis": "majority_answer_across_query_repetitions",
            "runs": majority.runs,
        }
        for row in successful:
            row["observation"]["semantic_judge"] = semantic
            case = DocumentBenchmarkCase.from_dict(row["case"])
            benchmark_observation = BenchmarkObservation(**row["observation"])
            row["scores"] = {name: value.to_dict() for name, value in score_case(case, benchmark_observation).items()}

    await asyncio.gather(*(evaluate(case_id, case_rows) for case_id, case_rows in grouped.items()))
    unique_judgments: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        semantic = row.get("observation", {}).get("semantic_judge") or {}
        if semantic:
            unique_judgments.setdefault(str(row.get("case", {}).get("case_id", "")), semantic)
    judge_runs = [run for item in unique_judgments.values() for run in item.get("runs", [])]
    existing_failures = sum(
        1 for item in unique_judgments.values() if item.get("error_code") == "SEMANTIC_JUDGE_FAILED"
    )
    return {
        "provider": os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "openai-compatible"),
        "model": judge.model,
        "token_count": sum(int((run.get("usage") or {}).get("total_tokens", 0)) for run in judge_runs),
        "cost": sum(float(run.get("estimated_cost_usd") or 0.0) for run in judge_runs),
        "failure_count": existing_failures,
    }


async def _apply_ragas_scores(
    rows: List[Dict[str, Any]],
    *,
    evaluator: Any = None,
) -> Dict[str, Any]:
    """Score one representative successful answer per case with Ragas.

    Query repetitions remain useful for stability metrics, but evaluating the
    same semantic answer five times would only multiply evaluation cost.  The
    modal normalized answer is therefore scored once and copied to all
    successful observations for that case, mirroring the semantic Judge path.
    """
    evaluator = evaluator or RagasEvaluator.from_env()
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get("case", {}).get("case_id", ""))].append(row)
    concurrency = max(int(os.getenv("DOCUMENT_EVAL_RAGAS_CONCURRENCY", "2")), 1)
    semaphore = asyncio.Semaphore(concurrency)
    failed_cases: List[str] = []
    evaluated_cases = 0
    latency_total_ms = 0.0
    lock = asyncio.Lock()

    async def evaluate(case_id: str, case_rows: List[Dict[str, Any]]) -> None:
        nonlocal evaluated_cases, latency_total_ms
        successful = [row for row in case_rows if row.get("observation", {}).get("status") == "success"]
        if not successful:
            return
        if all(_ragas_complete(row.get("observation", {}).get("ragas") or {}, evaluator.config.metrics) for row in successful):
            return
        answer_counts = Counter(
            _normalize_answer(row.get("observation", {}).get("answer", ""))
            for row in successful
        )
        representative_answer = answer_counts.most_common(1)[0][0]
        representative = next(
            row
            for row in successful
            if _normalize_answer(row.get("observation", {}).get("answer", "")) == representative_answer
        )
        sample = build_ragas_sample(representative["case"], representative["observation"])
        try:
            async with semaphore:
                result = await evaluator.evaluate(sample)
            payload = {
                **result.to_dict(),
                "version": evaluator.version,
                "provider": evaluator.config.provider,
                "model": evaluator.config.model,
                "basis": "majority_answer_across_query_repetitions",
            }
            failed = result.failed
            latency = float(result.latency_ms)
        except Exception as ex:
            payload = {
                **{name: None for name in evaluator.config.metrics},
                "errors": {"__all__": f"{type(ex).__name__}: {ex}"[:1000]},
                "not_applicable": {},
                "latency_ms": 0.0,
                "version": evaluator.version,
                "provider": evaluator.config.provider,
                "model": evaluator.config.model,
                "basis": "ragas_error",
            }
            failed = True
            latency = 0.0

        if failed:
            failed_cases.append(case_id)
        async with lock:
            evaluated_cases += 1
            latency_total_ms += latency
        for row in successful:
            row["observation"]["ragas"] = payload
            case = DocumentBenchmarkCase.from_dict(row["case"])
            benchmark_observation = BenchmarkObservation(**row["observation"])
            row["scores"] = {
                name: value.to_dict()
                for name, value in score_case(case, benchmark_observation).items()
            }

    await asyncio.gather(*(evaluate(case_id, case_rows) for case_id, case_rows in grouped.items()))
    unique_results: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        payload = row.get("observation", {}).get("ragas") or {}
        if payload:
            unique_results.setdefault(str(row.get("case", {}).get("case_id", "")), payload)
    failed_case_ids = sorted(
        case_id for case_id, payload in unique_results.items() if payload.get("errors")
    )
    return {
        "version": evaluator.version,
        "provider": evaluator.config.provider,
        "model": evaluator.config.model,
        "metrics": list(evaluator.config.metrics),
        "evaluated_case_count": len(unique_results),
        "failure_count": len(failed_case_ids),
        "failed_case_ids": failed_case_ids,
        "latency_total_ms": round(
            sum(float(payload.get("latency_ms") or 0.0) for payload in unique_results.values()),
            2,
        ),
    }


def _normalize_sources(sources: List[Dict[str, Any]], case: Any, uploaded: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    target_source_id = (
        case.expected_source_ids[0]
        if case.expected_source_ids
        else case.evidence_refs[0].source_id if case.evidence_refs else ""
    )
    expected_doc_id = str(uploaded.get("doc_id") or "")
    expected_media_id = str(uploaded.get("media_id") or "")
    normalized: List[Dict[str, Any]] = []
    scope_leakage = False
    for raw in sources:
        source = dict(raw)
        actual_doc_id = str(source.get("doc_id") or "")
        actual_media_id = str(source.get("media_id") or "")
        belongs = bool(
            (expected_doc_id and actual_doc_id == expected_doc_id)
            or (expected_media_id and actual_media_id == expected_media_id)
        )
        if belongs and target_source_id:
            source["source_id"] = target_source_id
        elif actual_doc_id or actual_media_id:
            scope_leakage = True
        normalized.append(source)
    return normalized, scope_leakage


async def _upload_and_wait(client: httpx.AsyncClient, case, file_path: Path, conv_id: str, timeout: float) -> Dict[str, Any]:
    started = time.perf_counter()
    content = file_path.read_bytes()
    if case.modality == "photo":
        response = await client.post(
            "/multimodal/extract",
            data={"user_id": "eval-user", "conv_id": conv_id},
            files={"file": (file_path.name, content, "image/png")},
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("rag_indexed"):
            raise RuntimeError(body.get("rag_indexing_error") or "photo extraction was not indexed")
        return {
            "media_id": body["media_id"],
            "doc_id": None,
            "conv_id": conv_id,
            "attached_convs": {conv_id},
            "parse_latency_ms": (time.perf_counter() - started) * 1000,
        }
    response = await client.post(
        "/documents/upload",
        data={"title": case.source_group_id, "conv_id": conv_id},
        files={"file": (file_path.name, content, _content_type(case.modality))},
    )
    response.raise_for_status()
    body = response.json()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task_response = await client.get(f"/documents/tasks/{body['task_id']}", params={"conv_id": conv_id})
        task_response.raise_for_status()
        task = task_response.json()
        if task.get("status") == "success":
            return {
                "doc_id": body["doc_id"],
                "media_id": None,
                "conv_id": conv_id,
                "attached_convs": {conv_id},
                "parse_latency_ms": (time.perf_counter() - started) * 1000,
            }
        if task.get("status") == "failed":
            error = RuntimeError(task.get("error_message") or "document ingestion failed")
            error.error_code = task.get("error_code") or "DOCUMENT_INGEST_FAILED"
            raise error
        await asyncio.sleep(0.25)
    raise httpx.TimeoutException("document worker timeout")


async def _ensure_upload_attached(client: httpx.AsyncClient, uploaded: Dict[str, Any], conv_id: str) -> None:
    doc_id = str(uploaded.get("doc_id") or "")
    media_id = str(uploaded.get("media_id") or "")
    attached_convs = uploaded.setdefault("attached_convs", set())
    if conv_id in attached_convs:
        return
    if doc_id:
        endpoint = f"/documents/{doc_id}/attach"
    elif media_id:
        endpoint = f"/media/{media_id}/attach"
    else:
        raise RuntimeError("uploaded benchmark asset has neither doc_id nor media_id")
    for attempt in range(3):
        try:
            response = await client.post(endpoint, json={"conv_id": conv_id})
            response.raise_for_status()
            attached_convs.add(conv_id)
            return
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            retryable = status in {408, 409, 425, 429} or status >= 500
            if attempt == 2 or not retryable:
                raise
        except httpx.TransportError:
            if attempt == 2:
                raise
        await asyncio.sleep(0.25 * (2 ** attempt))


def _load_resume_rows(
    path: Path, selected: Sequence[DocumentBenchmarkCase], args: Any
) -> Dict[Tuple[int, str], Dict[str, Any]]:
    if not path.exists():
        raise SystemExit(f"resume cases file does not exist: {path}")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    selected_by_id = {case.case_id: case for case in selected}
    prior_cases = [
        DocumentBenchmarkCase.from_dict(row["case"])
        for row in rows
        if str(row.get("case", {}).get("case_id", "")) in selected_by_id
    ]
    unique_prior = {case.case_id: case for case in prior_cases}
    if set(unique_prior) != set(selected_by_id):
        raise SystemExit("resume cases do not cover the selected benchmark case set")
    if benchmark_case_hash(list(unique_prior.values())) != benchmark_case_hash(selected):
        raise SystemExit("resume cases hash does not match the selected benchmark")
    resumed: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for row in rows:
        case_id = str(row.get("case", {}).get("case_id", ""))
        if case_id not in selected_by_id:
            continue
        observation = row.get("observation") or {}
        recorded_top_k = observation.get("retrieval_top_k")
        recorded_candidate_k = observation.get("retrieval_candidate_k")
        if observation.get("status") == "success" and recorded_top_k not in (None, args.top_k):
            raise SystemExit("resume report uses a different final Top-K")
        if observation.get("status") == "success" and args.candidate_k and recorded_candidate_k not in (None, args.candidate_k):
            raise SystemExit("resume report uses a different candidate cutoff")
        resumed[(int(row.get("repeat_index") or 1), case_id)] = row
    return resumed


def _semantic_judge_complete(payload: Dict[str, Any]) -> bool:
    return (
        payload.get("prompt_version") == JUDGE_PROMPT_VERSION
        and len(payload.get("runs") or []) == 3
        and payload.get("verdict") is not None
    )


def _ragas_complete(payload: Dict[str, Any], metrics: Sequence[str]) -> bool:
    if not payload or payload.get("errors"):
        return False
    not_applicable = payload.get("not_applicable") or {}
    return all(name in payload or name in not_applicable for name in metrics)


def _select_profile_cases(cases: Sequence[Any], profile: str) -> List[Any]:
    limits = {"pr": 2, "nightly": 10, "release": 10 ** 9}
    per_modality: Dict[str, List[str]] = defaultdict(list)
    selected = []
    for case in sorted(cases, key=lambda item: item.case_id):
        files = per_modality[case.modality]
        if case.input_file not in files and len(files) >= limits[profile]:
            continue
        if case.input_file not in files:
            files.append(case.input_file)
        selected.append(case)
    return selected


def _assert_isolated_environment() -> None:
    if os.getenv("DOCFLOW_EVALUATION_MODE", "").lower() not in {"1", "true", "yes"}:
        raise SystemExit("refusing benchmark run: DOCFLOW_EVALUATION_MODE=1 is required")
    values = {
        "DOCFLOW_MYSQL_DATABASE": os.getenv("DOCFLOW_MYSQL_DATABASE", ""),
        "CHROMA_PATH": os.getenv("CHROMA_PATH", ""),
        "BM25_INDEX_PATH": os.getenv("BM25_INDEX_PATH", ""),
        "REDIS_STREAM": os.getenv("REDIS_STREAM", ""),
    }
    if os.getenv("DOCFLOW_RELATIONAL_BACKEND", "").strip().lower() != "mysql":
        raise SystemExit("refusing benchmark run: isolated evaluation backend must be mysql")
    unsafe = [name for name, value in values.items() if "eval" not in value.lower()]
    if unsafe:
        raise SystemExit(f"refusing benchmark run: isolated evaluation paths/namespaces required for {', '.join(unsafe)}")


def _assert_release_reproducibility(cases_path: Path) -> None:
    code_version = _git_version()
    if "-dirty-" in code_version or "-workspace-" in code_version:
        raise SystemExit("release profile requires a clean git commit")
    required = {
        "DOCUMENT_EVAL_IMAGE_DIGEST": os.getenv("DOCUMENT_EVAL_IMAGE_DIGEST", ""),
        "DOCUMENT_INDEX_HASH": os.getenv("DOCUMENT_INDEX_HASH", ""),
        "DOCUMENT_EVAL_ANSWER_PROMPT_VERSION": os.getenv("DOCUMENT_EVAL_ANSWER_PROMPT_VERSION", ""),
    }
    missing = [name for name, value in required.items() if not value.strip()]
    if missing:
        raise SystemExit("release profile requires reproducibility metadata: " + ", ".join(missing))
    image_digest = required["DOCUMENT_EVAL_IMAGE_DIGEST"].strip().lower()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest):
        raise SystemExit("DOCUMENT_EVAL_IMAGE_DIGEST must be sha256:<64 hex characters>")
    if not cases_path.is_file():
        raise SystemExit(f"release cases file does not exist: {cases_path}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _row(case, observation: BenchmarkObservation) -> Dict[str, Any]:
    return {
        "case": case.to_dict(),
        "observation": asdict(observation),
        "scores": {name: value.to_dict() for name, value in score_case(case, observation).items()},
    }


def _metric_objects(scores: Dict[str, Dict[str, Any]]) -> Dict[str, MetricValue]:
    return {
        name: MetricValue(
            value=value.get("value"),
            numerator=float(value.get("numerator", 0.0)),
            denominator=int(value.get("denominator", 0)),
            reason=str(value.get("reason", "")),
        )
        for name, value in scores.items()
    }


def _write_phase_checkpoint(
    output: Path,
    stage: str,
    rows: Sequence[Dict[str, Any]],
    judge_config: Dict[str, Any],
    ragas_config: Dict[str, Any],
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    checkpoint = output / "checkpoint.json"
    temporary = output / "checkpoint.json.tmp"
    payload = {
        "stage": stage,
        "rows": list(rows),
        "judge_config": judge_config,
        "ragas_config": ragas_config,
    }
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(checkpoint)


_CANDIDATE_MACRO_METRICS = (
    "recall_at_5",
    "hit_at_1",
    "context_precision_at_returned",
    "answer_accuracy",
    "citation_locator_accuracy",
    "refusal_accuracy",
    "semantic_faithfulness",
)


def _compare(
    control_summary: str,
    case_hash: str,
    overall,
    candidate_rows: Sequence[Dict[str, Any]],
    *,
    candidate_p95_ms: float | None,
    candidate_cost: float | None,
) -> Tuple[Dict[str, Any], List[GateResult]]:
    if not control_summary:
        return {"status": "not_requested"}, []
    control_path = Path(control_summary)
    control = json.loads(control_path.read_text(encoding="utf-8"))
    if control.get("metadata", {}).get("case_hash") != case_hash:
        return {"status": "hash_mismatch"}, [
            GateResult("candidate.case_hash_match", False, 0.0, "==", 1.0, reason="case hashes differ")
        ]
    control_cases_path = control_path.with_name("cases.jsonl")
    if not control_cases_path.exists():
        return {"status": "control_cases_missing"}, [
            GateResult("candidate.paired_cases", False, None, "==", 1.0, reason="control cases.jsonl missing")
        ]
    control_rows = [
        json.loads(line)
        for line in control_cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    control_scores, control_modalities = _paired_case_quality(control_rows)
    candidate_scores, candidate_modalities = _paired_case_quality(candidate_rows)
    if set(control_scores) != set(candidate_scores):
        return {
            "status": "case_id_mismatch",
            "control_case_count": len(control_scores),
            "candidate_case_count": len(candidate_scores),
        }, [GateResult("candidate.paired_cases", False, None, "==", 1.0, reason="paired case IDs differ")]
    case_ids = sorted(control_scores)
    control_vector = [control_scores[case_id] for case_id in case_ids]
    candidate_vector = [candidate_scores[case_id] for case_id in case_ids]
    mean_delta, ci_lower, ci_upper = paired_bootstrap_ci(control_vector, candidate_vector, seed=20260714)
    modality_deltas: Dict[str, float] = {}
    for modality in sorted(set(control_modalities.values())):
        modality_ids = [case_id for case_id in case_ids if control_modalities[case_id] == modality]
        modality_deltas[modality] = sum(
            candidate_scores[case_id] - control_scores[case_id] for case_id in modality_ids
        ) / len(modality_ids)
    control_p95_ms = (control.get("metadata", {}).get("query_latency_p95_ms") or {}).get("value")
    control_cost = control.get("metadata", {}).get("answer_cost_mean_per_case_usd")
    candidate_gates = evaluate_candidate_gates(
        control_vector,
        candidate_vector,
        per_modality_deltas=modality_deltas,
        control_p95_ms=control_p95_ms,
        candidate_p95_ms=candidate_p95_ms,
        control_cost=control_cost,
        candidate_cost=candidate_cost,
    )
    deltas = {}
    for name, metric in overall.items():
        previous = control.get("overall", {}).get(name, {}).get("value")
        if metric.value is not None and previous is not None:
            deltas[name] = metric.value - float(previous)
    return {
        "status": "ok",
        "case_hash": case_hash,
        "paired_case_count": len(case_ids),
        "macro_metrics": list(_CANDIDATE_MACRO_METRICS),
        "macro_delta": mean_delta,
        "bootstrap_ci_95": {"lower": ci_lower, "upper": ci_upper, "iterations": 5000, "seed": 20260714},
        "per_modality_deltas": modality_deltas,
        "query_p95_ms": {"control": control_p95_ms, "candidate": candidate_p95_ms},
        "mean_case_cost_usd": {"control": control_cost, "candidate": candidate_cost},
        "deltas": deltas,
    }, candidate_gates


def _paired_case_quality(rows: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, float], Dict[str, str]]:
    grouped: Dict[str, List[float]] = defaultdict(list)
    modalities: Dict[str, str] = {}
    for row in rows:
        case = row.get("case", {})
        case_id = str(case.get("case_id", ""))
        modalities[case_id] = str(case.get("modality", "unknown"))
        values = [
            float(value)
            for name in _CANDIDATE_MACRO_METRICS
            for value in [(row.get("scores", {}).get(name) or {}).get("value")]
            if value is not None
        ]
        if values:
            grouped[case_id].append(sum(values) / len(values))
    return {
        case_id: sum(values) / len(values)
        for case_id, values in grouped.items()
        if values
    }, modalities


def _mean_optional(values) -> float | None:
    clean = [float(value) for value in values if value is not None]
    return sum(clean) / len(clean) if clean else None


def _git_version() -> str:
    explicit = os.getenv("DOCUMENT_EVAL_CODE_VERSION", "").strip()
    if explicit:
        return explicit
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, text=True
        )
        if not status.strip():
            return head
        digest = hashlib.sha256()
        digest.update(status.encode("utf-8"))
        digest.update(subprocess.check_output(["git", "diff", "--binary"], cwd=ROOT))
        for line in status.splitlines():
            if not line.startswith("?? "):
                continue
            path = ROOT / line[3:]
            if path.is_file():
                digest.update(line[3:].encode("utf-8"))
                digest.update(path.read_bytes())
        return f"{head}-dirty-{digest.hexdigest()[:12]}"
    except Exception:
        head = _git_head_without_cli()
        digest = hashlib.sha256()
        for path in sorted(_source_fingerprint_paths(), key=lambda item: item.as_posix()):
            digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
        return f"{head}-workspace-{digest.hexdigest()[:12]}"


def _git_head_without_cli() -> str:
    head_path = ROOT / ".git" / "HEAD"
    try:
        value = head_path.read_text(encoding="utf-8").strip()
        if value.startswith("ref: "):
            ref_path = ROOT / ".git" / value[5:]
            return ref_path.read_text(encoding="utf-8").strip()
        return value
    except OSError:
        return "no-git-head"


def _source_fingerprint_paths():
    excluded = {".git", ".venv", "data", "logs", "output", "reports", "__pycache__", "node_modules"}
    extensions = {".py", ".md", ".json", ".yml", ".yaml", ".toml", ".txt"}
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in excluded for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix.lower() in extensions or path.name in {"Dockerfile"}:
            yield path


def _file_type(modality: str) -> str:
    return {"pdf_native": "pdf", "pdf_scan": "pdf"}.get(modality, modality)


def _content_type(modality: str) -> str:
    return {
        "pdf_native": "application/pdf",
        "pdf_scan": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }.get(modality, "application/octet-stream")


def _value(grouped, modality: str, metric: str):
    item = grouped.get(modality, {}).get(metric)
    return item.value if item else None


def _drop(native: Any, degraded: Any):
    if native is None or degraded is None:
        return None
    return native - degraded


def _normalize_answer(value: Any) -> str:
    return " ".join(str(value or "").lower().split())


def _looks_like_refusal(answer: str) -> bool:
    return looks_like_refusal(answer)


def _stability_metrics(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get("case", {}).get("case_id", ""))].append(row)
    jaccards: List[float] = []
    rbos: List[float] = []
    answer_matches: List[float] = []
    for repeats in grouped.values():
        if len(repeats) < 2:
            continue
        baseline_sources = _row_source_ids(repeats[0])
        baseline_answer = " ".join(str(repeats[0].get("observation", {}).get("answer", "")).lower().split())
        for candidate in repeats[1:]:
            candidate_sources = _row_source_ids(candidate)
            union = set(baseline_sources).union(candidate_sources)
            jaccards.append(len(set(baseline_sources).intersection(candidate_sources)) / len(union) if union else 1.0)
            rbos.append(_rbo(baseline_sources, candidate_sources, depth=5))
            answer = " ".join(str(candidate.get("observation", {}).get("answer", "")).lower().split())
            answer_matches.append(float(answer == baseline_answer))
    return {
        "top_k_jaccard": None if not jaccards else sum(jaccards) / len(jaccards),
        "top_k_rbo": None if not rbos else sum(rbos) / len(rbos),
        "answer_exact_repeat_rate": None if not answer_matches else sum(answer_matches) / len(answer_matches),
        "comparison_count": len(jaccards),
    }


def _row_source_ids(row: Dict[str, Any]) -> List[str]:
    values = []
    for item in row.get("observation", {}).get("retrieved", [])[:5]:
        source_id = str(item.get("source_id") or item.get("doc_id") or item.get("media_id") or "")
        if source_id:
            values.append(source_id)
    return values


def _rbo(left: Sequence[str], right: Sequence[str], *, depth: int, persistence: float = 0.9) -> float:
    score = 0.0
    for rank in range(1, depth + 1):
        overlap = len(set(left[:rank]).intersection(right[:rank])) / rank
        score += (1.0 - persistence) * (persistence ** (rank - 1)) * overlap
    return score + (persistence ** depth) * (len(set(left[:depth]).intersection(right[:depth])) / depth)


if __name__ == "__main__":
    raise SystemExit(main())
