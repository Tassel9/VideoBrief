"""Aggregate Agentic RAG benchmark JSONL logs into reproducible CSV tables and JSON summary.

Uses only the Python standard library so all numbers in docs/benchmarks/agentic-rag/README.md
can be independently recounted from raw JSONL outputs.
"""

from __future__ import annotations

import csv
import json
import math
import pathlib
import sys
from collections import defaultdict


def read_jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def write_csv(path: pathlib.Path, rows: list[dict], fieldnames: list[str] | None = None) -> None:
    if not rows:
        return
    if fieldnames is None:
        seen = []
        for r in rows:
            for k in r.keys():
                if k not in seen:
                    seen.append(k)
        fieldnames = seen
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, int(math.ceil(len(s) * (p / 100.0))) - 1))
    return round(s[idx], 1)


def avg(vals: list[float], digits: int = 4) -> float:
    if not vals:
        return 0.0
    return round(sum(vals) / len(vals), digits)


def summarize_latency(rows: list[dict], out_dir: pathlib.Path) -> list[dict]:
    by_ep: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_ep[r["endpoint"]].append(r)
    summary = []
    order = ["evidence_search", "rag_chat_nonstream", "rag_chat_stream_ref", "agent_follow_up"]
    for ep in order:
        items = by_ep.get(ep, [])
        if not items:
            continue
        ttfts = [float(x["ttft_ms"]) for x in items]
        e2es = [float(x["e2e_ms"]) for x in items]
        under_3s = sum(1 for t in ttfts if t <= 3000.0)
        summary.append({
            "endpoint": ep,
            "streaming": items[0].get("streaming", False),
            "n": len(items),
            "ttft_mean_ms": avg(ttfts, 1),
            "ttft_p50_ms": pct(ttfts, 50),
            "ttft_p95_ms": pct(ttfts, 95),
            "ttft_p99_ms": pct(ttfts, 99),
            "ttft_under_3s_rate": round(under_3s / len(items), 4),
            "e2e_mean_ms": avg(e2es, 1),
            "e2e_p50_ms": pct(e2es, 50),
            "e2e_p95_ms": pct(e2es, 95),
            "e2e_p99_ms": pct(e2es, 99),
            "plan_mean_ms": avg([float(x["plan_ms"]) for x in items if "plan_ms" in x], 1),
            "embed_mean_ms": avg([float(x["embed_ms"]) for x in items if "embed_ms" in x], 1),
            "qdrant_mean_ms": avg([float(x["qdrant_ms"]) for x in items if "qdrant_ms" in x], 1),
        })
    write_csv(out_dir / "latency.csv", summary)
    return summary


REFUSAL_MARKERS = (
    "未提及", "没有提及", "没有提到", "未提到", "未涉及", "没有涉及",
    "没有找到足够依据", "不足以回答", "无法回答", "未包含", "没有包含", "不包含",
    "视频中未", "视频中没有", "找不到相关", "证据不足", "未出现", "没有出现",
    "无相关信息", "无法从视频", "并未提及", "并未提到", "并没有提到",
    "未命中", "未检索到", "无法确认",
)


def is_refusal_answer(text: str | None) -> bool:
    if not text:
        return False
    lower = text.lower()
    return any(m in lower for m in REFUSAL_MARKERS)


def summarize_refusal(rows: list[dict], sweep: list[dict], out_dir: pathlib.Path) -> dict:
    by_pipe: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_pipe[r["pipeline"]].append(r)

    summary = []
    for pipe, items in by_pipe.items():
        ans = [x for x in items if x.get("answerable")]
        unans = [x for x in items if not x.get("answerable")]
        b1 = [x for x in unans if x["category"].startswith("B1")]
        b2 = [x for x in unans if x["category"].startswith("B2")]
        b3 = [x for x in unans if x["category"].startswith("B3")]

        def refused_flag(x: dict) -> bool:
            return (not x.get("crashed")) and (bool(x.get("refused")) or is_refusal_answer(x.get("answer")))

        unans_empty = sum(1 for x in unans if x.get("empty_recall"))
        unans_refused = sum(1 for x in unans if refused_flag(x))
        unans_crashed = sum(1 for x in unans if x.get("crashed"))
        unans_hallucinated = sum(1 for x in unans if not refused_flag(x) and not x.get("crashed"))

        ans_empty = sum(1 for x in ans if x.get("empty_recall"))
        ans_refused = sum(1 for x in ans if refused_flag(x))
        ans_asr = [x for x in ans if x["category"] in ("A1_SEMANTIC", "A2_KEYWORD")]
        ans_ocr = [x for x in ans if x["category"] == "A3_OCR_ONLY"]
        ans_asr_refused = sum(1 for x in ans_asr if refused_flag(x))
        ans_ocr_refused = sum(1 for x in ans_ocr if refused_flag(x))

        summary.append({
            "pipeline": pipe,
            "answerable_n": len(ans),
            "false_empty_rate": round(ans_empty / len(ans), 4) if ans else 0.0,
            "false_refusal_rate": round(ans_refused / len(ans), 4) if ans else 0.0,
            "asr_only_false_refusal_rate": round(ans_asr_refused / len(ans_asr), 4) if ans_asr else 0.0,
            "ocr_only_false_refusal_rate": round(ans_ocr_refused / len(ans_ocr), 4) if ans_ocr else 0.0,
            "answerable_kw_cov": avg([float(x.get("keyword_coverage", 0.0)) for x in ans], 4) if ans else 0.0,
            "unanswerable_n": len(unans),
            "empty_recall_rate": round(unans_empty / len(unans), 4) if unans else 0.0,
            "refusal_accuracy": round(unans_refused / len(unans), 4) if unans else 0.0,
            "crash_rate": round(unans_crashed / len(unans), 4) if unans else 0.0,
            "hallucination_rate": round(unans_hallucinated / len(unans), 4) if unans else 0.0,
            "b1_ood_refusal_rate": round(sum(1 for x in b1 if refused_flag(x)) / len(b1), 4) if b1 else 0.0,
            "b2_near_refusal_rate": round(sum(1 for x in b2 if refused_flag(x)) / len(b2), 4) if b2 else 0.0,
            "b3_fp_refusal_rate": round(sum(1 for x in b3 if refused_flag(x)) / len(b3), 4) if b3 else 0.0,
            "unans_top1_score_mean": avg([float(x.get("top1_score", 0.0)) for x in unans], 4),
        })
    write_csv(out_dir / "refusal.csv", summary)
    if sweep:
        write_csv(out_dir / "refusal_threshold_sweep.csv", sweep)
    return {"pipelines": summary, "threshold_sweep": sweep}


def summarize_retrieval(rows: list[dict], e2e_rows: list[dict], out_dir: pathlib.Path) -> dict:
    by_cfg: dict[str, list[dict]] = defaultdict(list)
    by_cfg_cat: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        by_cfg[r["config"]].append(r)
        by_cfg_cat[(r["config"], r["category"])].append(r)

    cfg_order = ["vector_only", "no_intent_plan", "intent_no_ocr", "full_multipath"]
    overall = []
    for cfg in cfg_order:
        items = by_cfg.get(cfg, [])
        if not items:
            continue
        ocr_items = [x for x in items if x["category"] == "A3_OCR_ONLY"]
        overall.append({
            "config": cfg,
            "n": len(items),
            "chunk_recall_at_3": avg([float(x["chunk_recall_at_3"]) for x in items]),
            "chunk_hit_all_rate": avg([1.0 if x["chunk_hit_all"] else 0.0 for x in items]),
            "segment_mrr": avg([float(x["segment_mrr"]) for x in items]),
            "ocr_only_recall_at_3": avg([float(x["chunk_recall_at_3"]) for x in ocr_items]),
            "ocr_only_mrr": avg([float(x["segment_mrr"]) for x in ocr_items]),
            "char_compression": avg([float(x["char_compression"]) for x in items]),
            "token_compression": avg([float(x["token_compression"]) for x in items]),
        })
    write_csv(out_dir / "retrieval_ablation.csv", overall)

    by_cat_rows = []
    cats = ["A1_SEMANTIC", "A2_KEYWORD", "A3_OCR_ONLY", "A4_MULTI_CONFLICT"]
    for cfg in cfg_order:
        for cat in cats:
            items = by_cfg_cat.get((cfg, cat), [])
            if not items:
                continue
            by_cat_rows.append({
                "config": cfg,
                "category": cat,
                "n": len(items),
                "chunk_recall_at_3": avg([float(x["chunk_recall_at_3"]) for x in items]),
                "chunk_hit_all_rate": avg([1.0 if x["chunk_hit_all"] else 0.0 for x in items]),
                "segment_mrr": avg([float(x["segment_mrr"]) for x in items]),
            })
    write_csv(out_dir / "retrieval_by_category.csv", by_cat_rows)

    e2e_summary = []
    by_mode: dict[str, list[dict]] = defaultdict(list)
    for r in e2e_rows:
        by_mode[r["mode"]].append(r)
    for mode, items in by_mode.items():
        ok_items = [x for x in items if x.get("ok")]
        r1_fail = [x for x in ok_items if not x.get("round1_passed", True)]
        r2_recovered = [x for x in r1_fail if x.get("final_passed")]
        e2e_summary.append({
            "mode": mode,
            "n": len(items),
            "ok_rate": round(len(ok_items) / len(items), 4) if items else 0.0,
            "avg_rounds": avg([float(x.get("rounds", 0)) for x in ok_items], 2),
            "round1_pass_rate": avg([1.0 if x.get("round1_passed") else 0.0 for x in ok_items]) if any("round1_passed" in x for x in ok_items) else 0.0,
            "final_pass_rate": avg([1.0 if x.get("final_passed") else 0.0 for x in ok_items]),
            "r1_fail_count": len(r1_fail),
            "r2_self_corrected_count": len(r2_recovered),
            "r2_self_correction_rate": round(len(r2_recovered) / len(r1_fail), 4) if r1_fail else 0.0,
            "evidence_refreshes_total": sum(int(x.get("critic_evidence_refreshes", 0)) for x in ok_items),
            "plan_revisions_total": sum(int(x.get("plan_revisions", 0)) for x in ok_items),
            "r1_claim_support_mean": avg([float(x.get("r1_claim_support", 0.0)) for x in ok_items]) if any("r1_claim_support" in x for x in ok_items) else 0.0,
            "final_claim_support_mean": avg([float(x.get("final_claim_support", 0.0)) for x in ok_items]),
            "final_evidence_support_mean": avg([float(x.get("final_evidence_support", 0.0)) for x in ok_items]),
            "final_timestamp_cov_mean": avg([float(x.get("final_timestamp_coverage", 0.0)) for x in ok_items]) if any("final_timestamp_coverage" in x for x in ok_items) else 0.0,
            "final_keyword_cov_mean": avg([float(x.get("final_keyword_cov", 0.0)) for x in ok_items]),
            "context_compression_mean": avg([float(x.get("context_compression", 0.0)) for x in ok_items]),
            "latency_p50_ms": pct([float(x["latency_ms"]) for x in ok_items], 50),
            "latency_p95_ms": pct([float(x["latency_ms"]) for x in ok_items], 95),
        })
    write_csv(out_dir / "agentic_e2e.csv", e2e_summary)
    return {"ablation": overall, "by_category": by_cat_rows, "agentic_e2e": e2e_summary}


def summarize_degradation(rows: list[dict], out_dir: pathlib.Path) -> list[dict]:
    by_mode: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_mode[r["fault_mode"]].append(r)
    order = ["normal", "qdrant_refused", "qdrant_blackhole", "qdrant_and_embed_down"]
    summary = []
    for mode in order:
        items = by_mode.get(mode, [])
        if not items:
            continue
        lats = [float(x["latency_ms"]) for x in items]
        summary.append({
            "fault_mode": mode,
            "n": len(items),
            "availability_rate": avg([1.0 if x["succeeded"] else 0.0 for x in items]),
            "recall_at_3": avg([float(x["recall_at_3"]) for x in items]),
            "mrr": avg([float(x["mrr"]) for x in items]),
            "top3_jaccard_vs_normal": avg([float(x["top3_jaccard_vs_normal"]) for x in items]),
            "latency_mean_ms": avg(lats, 1),
            "latency_p50_ms": pct(lats, 50),
            "latency_p95_ms": pct(lats, 95),
            "vector_fallbacks_total": sum(int(x.get("vectorStoreFallbacks", 0)) for x in items),
            "embed_fallbacks_total": sum(int(x.get("embeddingFallbacks", 0)) for x in items),
        })
    write_csv(out_dir / "degradation.csv", summary)
    return summary


def summarize_checkpoint(rows: list[dict], out_dir: pathlib.Path) -> list[dict]:
    if not rows:
        return []
    base = next((r for r in rows if r["scenario"] == "no_checkpoint_full_rerun"), rows[0])
    base_llm = max(1, int(base["llm_calls"]))
    base_total = max(1, int(base["total_model_calls"]))
    base_ms = max(1, int(base["recovery_ms"]))
    out = []
    for r in rows:
        row = dict(r)
        row["llm_call_reduction"] = round(1.0 - int(r["llm_calls"]) / base_llm, 4)
        row["total_model_call_reduction"] = round(1.0 - int(r["total_model_calls"]) / base_total, 4)
        row["recovery_time_reduction"] = round(1.0 - int(r["recovery_ms"]) / base_ms, 4)
        out.append(row)
    write_csv(out_dir / "checkpoint.csv", out)
    return out


def summarize_offline(rows: list[dict], out_dir: pathlib.Path) -> list[dict]:
    if rows:
        write_csv(out_dir / "offline_queue.csv", rows)
    return rows


def main() -> None:
    in_dir = pathlib.Path(sys.argv[1])
    out_dir = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else in_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    result = {
        "indexing": read_jsonl(in_dir / "indexing.jsonl"),
        "latency": summarize_latency(read_jsonl(in_dir / "latency.jsonl"), out_dir),
        "refusal": summarize_refusal(
            read_jsonl(in_dir / "refusal.jsonl"),
            read_jsonl(in_dir / "refusal_threshold_sweep.jsonl"),
            out_dir,
        ),
        "retrieval": summarize_retrieval(
            read_jsonl(in_dir / "retrieval_ablation.jsonl"),
            read_jsonl(in_dir / "agentic_e2e.jsonl"),
            out_dir,
        ),
        "degradation": summarize_degradation(read_jsonl(in_dir / "degradation.jsonl"), out_dir),
        "checkpoint": summarize_checkpoint(read_jsonl(in_dir / "checkpoint.jsonl"), out_dir),
        "offline_queue": summarize_offline(read_jsonl(in_dir / "offline_queue.jsonl"), out_dir),
    }
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
