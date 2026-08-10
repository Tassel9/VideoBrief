#!/usr/bin/env python3
"""分析 prompt_cache_trace.jsonl 产出缓存命中率报告。

用法:
    python scripts/analyze_prompt_cache.py [--input PATH] [--output PATH] [--min-ratio 0.0]

默认读取 logs/prompt_cache_trace.jsonl，输出 Markdown 报告到 stdout。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def load_traces(file_path: str) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    path = Path(file_path)
    if not path.exists():
        print(f"[WARN] 文件不存在: {file_path}", file=sys.stderr)
        return traces
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                traces.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return traces


def _safe_int(d: dict, key: str) -> int | None:
    v = d.get(key)
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _key(entry: dict) -> tuple[str, str, str]:
    return (
        str(entry.get("provider", "") or "unknown"),
        str(entry.get("model", "") or "unknown"),
        str(entry.get("agent_type", "") or "unknown"),
    )


def analyze(traces: list[dict[str, Any]]) -> dict[str, Any]:
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for t in traces:
        by_key[_key(t)].append(t)

    groups = []
    total_calls = 0
    total_hits = 0
    total_cached_tokens = 0
    total_input_tokens = 0

    for (provider, model, agent_type), entries in sorted(by_key.items()):
        calls = len(entries)
        # OpenAI 口径: cached_input_tokens > 0 视为命中
        # Anthropic 口径: cache_read_input_tokens > 0 视为命中
        hits = sum(
            1 for e in entries
            if (_safe_int(e, "cached_input_tokens") or 0) > 0
            or (_safe_int(e, "cache_read_input_tokens") or 0) > 0
        )
        hit_ratio = round(hits / calls, 4) if calls else 0.0

        avg_cached = 0
        avg_input = 0
        cached_entries = [e for e in entries
                         if (_safe_int(e, "cached_input_tokens") or 0) > 0
                         or (_safe_int(e, "cache_read_input_tokens") or 0) > 0]
        if cached_entries:
            avg_cached = round(
                sum(
                    (_safe_int(e, "cached_input_tokens") or 0)
                    + (_safe_int(e, "cache_read_input_tokens") or 0)
                    for e in cached_entries
                ) / len(cached_entries)
            )
        if entries:
            avg_input = round(
                sum(_safe_int(e, "prompt_tokens") or _safe_int(e, "input_tokens") or 0 for e in entries)
                / len(entries)
            )

        groups.append({
            "provider": provider,
            "model": model,
            "agent_type": agent_type,
            "calls": calls,
            "hits": hits,
            "hit_ratio": hit_ratio,
            "avg_cached_tokens": avg_cached,
            "avg_input_tokens": avg_input,
            "cache_read_total": sum(_safe_int(e, "cache_read_input_tokens") or 0 for e in entries),
            "cache_create_total": sum(_safe_int(e, "cache_creation_input_tokens") or 0 for e in entries),
        })

        total_calls += calls
        total_hits += hits
        total_cached_tokens += sum(
            (_safe_int(e, "cached_input_tokens") or 0)
            + (_safe_int(e, "cache_read_input_tokens") or 0)
            for e in entries
        )
        total_input_tokens += sum(
            _safe_int(e, "prompt_tokens") or _safe_int(e, "input_tokens") or 0
            for e in entries
        )

    return {
        "groups": groups,
        "summary": {
            "total_calls": total_calls,
            "total_hits": total_hits,
            "overall_hit_ratio": round(total_hits / total_calls, 4) if total_calls else 0.0,
            "total_cached_tokens": total_cached_tokens,
            "total_input_tokens": total_input_tokens,
            "cached_token_pct": round(total_cached_tokens / total_input_tokens * 100, 2) if total_input_tokens else 0.0,
        },
    }


def render_markdown(result: dict) -> str:
    lines = []
    lines.append("# Prompt Cache 命中率分析报告")
    lines.append("")
    s = result["summary"]
    lines.append("## 总览")
    lines.append("")
    lines.append(f"| 指标 | 值 |")
    lines.append(f"|------|-----|")
    lines.append(f"| 总调用次数 | {s['total_calls']} |")
    lines.append(f"| 命中次数 | {s['total_hits']} |")
    lines.append(f"| 整体命中率 | {s['overall_hit_ratio']:.2%} |")
    lines.append(f"| 总缓存 token | {s['total_cached_tokens']:,} |")
    lines.append(f"| 总输入 token | {s['total_input_tokens']:,} |")
    lines.append(f"| 缓存 token 占比 | {s['cached_token_pct']}% |")

    if s["cached_token_pct"] < 10:
        lines.append("")
        lines.append("> ⚠️ 缓存 token 占比低于 10%，建议只保留指标观测，暂不做 prompt 结构重构。")

    lines.append("")
    lines.append("## 按 Provider / Model / Agent 分组")
    lines.append("")
    lines.append("| Provider | Model | Agent | 调用 | 命中 | 命中率 | 均缓存 token | 均输入 token | cache_read | cache_create |")
    lines.append("|----------|-------|-------|------|------|--------|-------------|-------------|------------|--------------|")

    for g in result["groups"]:
        lines.append(
            f"| {g['provider']} | {g['model']} | {g['agent_type']} | "
            f"{g['calls']} | {g['hits']} | {g['hit_ratio']:.2%} | "
            f"{g['avg_cached_tokens']:,} | {g['avg_input_tokens']:,} | "
            f"{g['cache_read_total']:,} | {g['cache_create_total']:,} |"
        )

    # Phase 7 场景判断
    lines.append("")
    lines.append("## Phase 7 验收门槛评估")
    lines.append("")
    high_freq_groups = [g for g in result["groups"] if g["calls"] >= 5]
    stable_cache_groups = [g for g in high_freq_groups if g["hit_ratio"] > 0]
    if len(stable_cache_groups) >= 2:
        lines.append(f"✅ 有 {len(stable_cache_groups)} 个高频分组出现稳定缓存命中（P2 达标）。")
    elif len(stable_cache_groups) == 1:
        lines.append(f"🟡 仅 {len(stable_cache_groups)} 个高频分组有缓存命中（P2 未达标，需 ≥2）。")
    else:
        lines.append("🔴 无高频分组出现缓存命中（P2 未达标）。")

    if s["cached_token_pct"] < 10:
        lines.append("🔴 缓存 token 占比 < 10%，建议继续只观测，不做 prompt 重构。")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="分析 Prompt Cache trace 数据")
    parser.add_argument("--input", default="logs/prompt_cache_trace.jsonl",
                        help="JSONL trace 文件路径 (默认: logs/prompt_cache_trace.jsonl)")
    parser.add_argument("--output", default=None,
                        help="输出 Markdown 文件路径 (默认: stdout)")
    parser.add_argument("--min-ratio", type=float, default=0.0,
                        help="仅展示命中率 >= 此值的分组")
    args = parser.parse_args()

    traces = load_traces(args.input)
    if not traces:
        print("[INFO] 无 trace 数据可供分析。", file=sys.stderr)
        print("请确保 DocFlow 已运行并设置 PROMPT_CACHE_TRACE_ENABLED=1", file=sys.stderr)
        sys.exit(0)

    result = analyze(traces)
    if args.min_ratio > 0:
        result["groups"] = [g for g in result["groups"] if g["hit_ratio"] >= args.min_ratio]

    md = render_markdown(result)

    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
        print(f"[OK] 报告已写入: {args.output}")
    else:
        print(md)


if __name__ == "__main__":
    main()
