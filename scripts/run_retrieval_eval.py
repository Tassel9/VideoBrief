#!/usr/bin/env python3
"""
RAG 检索质量基线评测入口。

用法:
    # 1. 先生成测试数据
    python scripts/generate_eval_data.py

    # 2. 运行评测
    python scripts/run_retrieval_eval.py

    # 3. 指定输出文件
    python scripts/run_retrieval_eval.py --output reports/retrieval_eval.json

依赖: 需要先运行 generate_eval_data.py 初始化测试数据。
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import chromadb

from evaluation.retrieval_metrics import (
    EvalCase,
    RetrievalMetrics,
    compute_metrics,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def load_cases(cases_path: str) -> list:
    """加载评测 case JSON 文件。"""
    with open(cases_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [EvalCase.from_dict(c) for c in data.get("cases", [])]


def build_searcher(chroma_path: str):
    """构建检索函数（使用评测专用 ChromaDB collection）。"""
    client = chromadb.PersistentClient(
        path=chroma_path,
        settings=chromadb.Settings(anonymized_telemetry=False),
    )
    collection = client.get_or_create_collection(name="eval_documents")

    def search(query: str, top_k: int = 5):
        results = collection.query(query_texts=[query], n_results=top_k)
        items = []
        if results["documents"] and results["documents"][0]:
            for doc, meta, dist in zip(
                results["documents"][0],
                results["metadatas"][0],
                results["distances"][0],
            ):
                meta = meta or {}
                items.append({
                    "doc_id": meta.get("doc_id", ""),
                    "title": meta.get("title", ""),
                    "content": doc,
                    "score": round(1.0 - dist, 4),
                    "chunk": meta.get("chunk_index", 0),
                    "retrieval_mode": "vector",
                })
        return items

    return search


def run_eval(cases_path: str, chroma_path: str, output_path: str = None) -> dict:
    """运行评测并输出报告。"""
    cases = load_cases(cases_path)
    logger.info(f"加载 {len(cases)} 条评测 case")

    searcher = build_searcher(chroma_path)

    t0 = time.monotonic()
    metrics = compute_metrics(cases, searcher)
    elapsed = time.monotonic() - t0

    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": round(elapsed, 2),
        "cases_file": cases_path,
        "chroma_path": chroma_path,
        "metrics": metrics.to_dict(),
        "per_case": [],
    }

    # 逐 case 详情
    for case in cases:
        results = searcher(case.query, top_k=5)
        retrieved_ids = [r.get("doc_id", "") for r in results]
        hit = any(eid in retrieved_ids for eid in case.expected_doc_ids)
        top_scores = [round(r.get("score", 0), 4) for r in results[:3]]
        report["per_case"].append({
            "id": case.id,
            "query": case.query,
            "type": case.type,
            "hit": hit,
            "expected_doc_ids": case.expected_doc_ids,
            "retrieved_doc_ids": retrieved_ids[:5],
            "top_scores": top_scores,
        })

    # 打印报告
    _print_report(report, cases)

    # 保存 JSON
    if output_path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        logger.info(f"评测报告已保存: {output_path}")

    return report


def _print_report(report: dict, cases: list) -> None:
    """打印人类可读的评测报告。"""
    m = report["metrics"]
    print("\n" + "=" * 60)
    print("  DocFlow RAG 检索质量基线评测报告")
    print("=" * 60)
    print(f"  时间: {report['timestamp']}")
    print(f"  耗时: {report['elapsed_s']}s")
    print(f"  Case 数: {m['query_count']}")
    print("-" * 60)
    print(f"  Recall@1:    {m['recall_at_1']:.4f}")
    print(f"  Recall@3:    {m['recall_at_3']:.4f}")
    print(f"  Recall@5:    {m['recall_at_5']:.4f}")
    print(f"  Precision@1: {m['precision_at_1']:.4f}")
    print(f"  Precision@3: {m['precision_at_3']:.4f}")
    print(f"  Precision@5: {m['precision_at_5']:.4f}")
    print(f"  MRR:         {m['mrr']:.4f}")
    print(f"  NDCG@5:      {m['ndcg_at_5']:.4f}")
    print(f"  平均延迟:     {m['avg_latency_ms']:.2f}ms")
    if m["retrieval_mode_dist"]:
        print(f"  检索模式分布: {m['retrieval_mode_dist']}")
    print("-" * 60)

    # 按类型分组统计
    type_hits = {}
    for pc in report["per_case"]:
        t = pc["type"]
        if t not in type_hits:
            type_hits[t] = {"total": 0, "hits": 0}
        type_hits[t]["total"] += 1
        if pc["hit"]:
            type_hits[t]["hits"] += 1

    print("  按类型命中率:")
    for t, counts in sorted(type_hits.items()):
        rate = counts["hits"] / counts["total"] if counts["total"] else 0
        print(f"    {t}: {counts['hits']}/{counts['total']} ({rate:.2%})")

    # 未命中 case
    misses = [pc for pc in report["per_case"] if not pc["hit"]]
    if misses:
        print("-" * 60)
        print(f"  ⚠️ 未命中 case ({len(misses)} 条):")
        for pc in misses:
            print(f"    [{pc['id']}] {pc['query'][:50]}")
            print(f"      期望: {pc['expected_doc_ids']}")
            print(f"      实际: {pc['retrieved_doc_ids'][:3]}")
            print(f"      分数: {pc['top_scores']}")

    print("=" * 60 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DocFlow RAG 检索质量基线评测")
    parser.add_argument("--cases", default="evaluation/retrieval_eval_cases.json",
                        help="评测 case JSON 文件路径")
    parser.add_argument("--chroma-path", default="./data/chroma_eval",
                        help="评测用 ChromaDB 路径（需先运行 generate_eval_data.py）")
    parser.add_argument("--output", default=None,
                        help="输出 JSON 报告路径（可选）")
    args = parser.parse_args()

    run_eval(
        cases_path=args.cases,
        chroma_path=args.chroma_path,
        output_path=args.output,
    )
