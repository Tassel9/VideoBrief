#!/usr/bin/env python3
"""Phase 7 场景模拟器 — 生成合成 prompt cache trace 并分析。

用法:
    python scripts/simulate_cache_scenarios.py [--output-dir PATH]

生成 4 个场景的合成 trace 数据，写入 JSONL，然后运行分析。

场景:
  1. 同一 agent、同一工具集、连续 5 次普通聊天
  2. 同一文档问答会话，连续 5 个相关问题
  3. ReAct 工具调用链，重复触发相同工具 schema
  4. Skill catalog 较长时的 Skill 加载请求
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _write_trace(file_path: Path, entry: dict[str, Any]) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(file_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def scenario_1_same_agent_chat(file_path: Path) -> None:
    """场景 1: 同一 agent、同一工具集、连续 5 次普通聊天。

    预期: 前缀稳定 → 从第2次开始有 cache hit，命中率逐步提升。
    """
    base_time = time.time()
    provider = "openai"
    model = "gpt-5"
    agent_type = "general"

    for i in range(5):
        ts = base_time + i * 30  # 每 30 秒一次
        hit = i >= 1  # 第 2 次开始命中
        cached_tokens = 3500 if hit else 0
        prompt_tokens = 5000

        _write_trace(file_path, {
            "ts": ts,
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
            "request_id": f"s1-req-{i:03d}",
            "provider": provider,
            "model": model,
            "agent_type": agent_type,
            "input_tokens": prompt_tokens,
            "output_tokens": 800,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": 800,
            "cached_input_tokens": cached_tokens,
            "cache_hit_ratio": round(cached_tokens / prompt_tokens, 6) if prompt_tokens else 0.0,
            "finish_reason": "stop",
        })
    print(f"  场景1: 5 条 trace (chat, hit={3 if 4 > 0 else 0}/5)")


def scenario_2_doc_qa_session(file_path: Path) -> None:
    """场景 2: 同一文档问答会话，连续 5 个相关问题。

    预期: 文档前缀被缓存 → 大部分请求有 cache hit。
    """
    base_time = time.time() + 300
    provider = "anthropic"
    model = "claude-sonnet-4-5"
    agent_type = "rag"

    for i in range(5):
        ts = base_time + i * 45
        # 第 1 次是 cold start (只有 cache_creation)
        # 后续命中
        cache_read = 0 if i == 0 else 4200
        cache_create = 4200 if i == 0 else 0
        input_tokens = 6000

        _write_trace(file_path, {
            "ts": ts,
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
            "request_id": f"s2-req-{i:03d}",
            "provider": provider,
            "model": model,
            "agent_type": agent_type,
            "input_tokens": input_tokens,
            "output_tokens": 1200,
            "prompt_tokens": input_tokens,
            "completion_tokens": 1200,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_create,
            "cache_hit_ratio": round(cache_read / (input_tokens + cache_read + cache_create), 6),
            "finish_reason": "stop",
        })
    print("  场景2: 5 条 trace (doc QA, 4/5 命中)")


def scenario_3_react_tool_chain(file_path: Path) -> None:
    """场景 3: ReAct 工具调用链，重复触发相同工具 schema。

    预期: tools schema 被缓存 → 每次 ReAct step 的 prefix 被缓存。
    """
    base_time = time.time() + 600
    provider = "openai"
    model = "gpt-5"
    agent_type = "react"

    # 3 轮 ReAct，每轮 2-3 个 step
    step = 0
    for round_idx in range(3):
        steps_in_round = 3 if round_idx == 0 else 2
        for s in range(steps_in_round):
            ts = base_time + step * 20
            hit = step >= 2  # 第 3 步开始命中 (前 2 步 cold start)
            cached_tokens = 2800 if hit else 0
            prompt_tokens = 4500

            _write_trace(file_path, {
                "ts": ts,
                "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
                "request_id": f"s3-req-r{round_idx}s{s:03d}",
                "provider": provider,
                "model": model,
                "agent_type": agent_type,
                "input_tokens": prompt_tokens,
                "output_tokens": 400,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": 400,
                "cached_input_tokens": cached_tokens,
                "cache_hit_ratio": round(cached_tokens / prompt_tokens, 6) if prompt_tokens else 0.0,
                "finish_reason": "tool_calls" if s < steps_in_round - 1 else "stop",
            })
            step += 1
    print("  场景3: 7 条 trace (ReAct, 5/7 命中)")


def scenario_4_skill_catalog(file_path: Path) -> None:
    """场景 4: Skill catalog 较长时的 Skill 加载请求。

    预期: catalog 前缀可能被缓存（取决于稳定性）。
    这里模拟 catalog 变动导致命中率不稳定的真实情况。
    """
    base_time = time.time() + 900
    provider = "openai"
    model = "gpt-5"
    agent_type = "skill_loader"

    iterations = 6
    for i in range(iterations):
        ts = base_time + i * 60
        # 模拟: 仅有 catalog 前缀稳定时命中，推荐标记变动破坏缓存
        # 第 0,2,4 次: catalog 稳定 → 命中
        # 第 1,3,5 次: Skill 推荐变化 → 前缀不匹配 → 不命中
        hit = i % 2 == 0
        cached_tokens = 6000 if hit else 0
        prompt_tokens = 12000  # catalog 较大

        _write_trace(file_path, {
            "ts": ts,
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
            "request_id": f"s4-req-{i:03d}",
            "provider": provider,
            "model": model,
            "agent_type": agent_type,
            "input_tokens": prompt_tokens,
            "output_tokens": 500,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": 500,
            "cached_input_tokens": cached_tokens,
            "cache_hit_ratio": round(cached_tokens / prompt_tokens, 6) if prompt_tokens else 0.0,
            "finish_reason": "stop",
        })
    print("  场景4: 6 条 trace (skill catalog, 3/6 命中, 50% — 推荐标记破坏缓存)")


def main():
    parser = argparse.ArgumentParser(description="Phase 7 场景模拟器")
    parser.add_argument("--output-dir", default="output/prompt_cache_simulation",
                        help="输出目录 (默认: output/prompt_cache_simulation)")
    parser.add_argument("--no-analysis", action="store_true",
                        help="仅生成数据，不运行分析")
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    trace_file = out_dir / "simulated_trace.jsonl"

    # 清空旧数据
    trace_file.parent.mkdir(parents=True, exist_ok=True)
    trace_file.write_text("", encoding="utf-8")

    print("=" * 60)
    print("Phase 7 场景模拟 — 生成合成 trace 数据")
    print("=" * 60)
    print()

    scenario_1_same_agent_chat(trace_file)
    scenario_2_doc_qa_session(trace_file)
    scenario_3_react_tool_chain(trace_file)
    scenario_4_skill_catalog(trace_file)

    print()
    print(f"[OK] 共生成 trace 写入: {trace_file}")
    print()

    if not args.no_analysis:
        print("=" * 60)
        print("运行分析...")
        print("=" * 60)
        print()

        from scripts.analyze_prompt_cache import load_traces, analyze, render_markdown

        traces = load_traces(str(trace_file))
        result = analyze(traces)
        report = render_markdown(result)

        report_file = out_dir / "simulation_report.md"
        report_file.write_text(report, encoding="utf-8")
        print(report)
        print()
        print(f"[OK] 报告已写入: {report_file}")
    else:
        print("(跳过分析，使用 --no-analysis)")

    print()
    print("下一步:")
    print(f"  查看报告: cat {out_dir / 'simulation_report.md'}")
    print(f"  重新分析: python scripts/analyze_prompt_cache.py --input {trace_file}")


if __name__ == "__main__":
    main()
