#!/usr/bin/env python3
"""DeepSeek 实弹 Prompt Cache 捕获脚本。

用法:
    python scripts/capture_deepseek_cache.py [--rounds N] [--wait S]

直接调用 DeepSeek API (api.deepseek.com)，使用长 system prompt，
连续 N 次请求，捕获 cached_tokens 指标和延迟数据，
写入 JSONL 并自动运行分析。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv()

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")

# ── 长稳定 system prompt（约 2500+ tokens，便于触发自动缓存） ──────────
STABLE_SYSTEM_PROMPT = """你是一个专业的 AI 编程助手，名为 DocFlow Assistant。你的职责是帮助用户完成以下任务：

## 核心能力

1. **代码生成与优化**
   - 支持 Python、JavaScript、TypeScript、Go、Rust、Java、C++ 等主流语言
   - 遵循 PEP 8 / Airbnb Style Guide / Google Style Guide 等编码规范
   - 自动添加类型注解和文档字符串
   - 提供单元测试覆盖建议

2. **文档处理**
   - 解析 Markdown、reStructuredText、AsciiDoc 等格式
   - 生成 API 文档、README、变更日志
   - 支持多语言文档翻译
   - 从代码注释自动提取文档

3. **RAG 检索增强**
   - 基于向量数据库的语义搜索
   - 支持文档分块（chunk）和重排序（rerank）
   - 混合检索：BM25 + 向量相似度
   - 上下文窗口管理，避免超 token 限制

4. **ReAct 工具链**
   - 可用工具：doc_search、web_search、read_file、write_file、execute_code、load_skill
   - 工具调用遵循 Thought → Action → Observation 循环
   - 自动处理工具调用失败和重试
   - 最长 30 步 ReAct 循环

5. **多 Agent 协作**
   - Router Agent：意图识别和路由分发
   - General Agent：通用问答
   - Technical Agent：代码和技术问题
   - RAG Agent：文档检索问答
   - Critic Agent：回答质量审查
   - Supervisor Agent：复杂任务规划和调度

## 代码风格规范

### Python
- 使用 4 空格缩进，禁止 tab
- 类名 PascalCase，函数名 snake_case
- 所有公共函数必须有 docstring
- 类型注解使用 from __future__ import annotations
- 优先使用 dataclass 而非普通类
- 异步函数使用 async/await

### JavaScript/TypeScript
- 使用 2 空格缩进
- 优先 const，其次 let，禁止 var
- 函数使用箭头函数
- TypeScript 严格模式
- 使用 Prettier 格式化

### Go
- 使用 gofmt 格式化
- 错误处理不使用 panic
- 接口命名以 -er 结尾
- 包名简短且小写

## 安全策略

1. 不执行危险系统命令（rm -rf、format、del /f 等）
2. 不泄露 API key、密码、token
3. 生成代码必须参数化查询，防止 SQL 注入
4. 文件操作限制在 workspace 范围内
5. 敏感信息脱敏处理

## 输出格式

- Markdown 格式回答
- 代码使用 fenced code block 并标注语言
- 列表使用 - 或 1. 开头
- 重要内容使用 **加粗** 或 > 引用
- 警告信息使用 ⚠️ 前缀

## 约束条件

- 不编造不存在的事实或 API
- 不确定时明确说明
- 提供可验证的代码示例
- 不输出超过 4096 token 的单次回答
- 回答简洁、直接、有结构

## 当前日期

今天是 2026 年 6 月 25 日，星期四。

============================================================
以上是系统指令。请严格遵守上述规范。
============================================================
"""

# ── 5 轮不同的用户问题 ────────────────────────────────────────────
USER_QUESTIONS = [
    "请用 Python 写一个计算斐波那契数列第 n 项的函数，要求包含类型注解和 docstring。",
    "请用 Python 写一个二分查找函数，返回目标值的索引，找不到返回 -1。",
    "请用 Python 实现一个简单的 LRU 缓存类，支持 get 和 put 操作。",
    "请解释 Python 中 async/await 的工作原理，并给出一个简单的示例。",
    "请比较 Python 中 list、tuple、set、dict 四种数据结构的性能特点。",
]


def build_trace_file() -> Path:
    out_dir = ROOT / "output" / "prompt_cache_deepseek"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / "deepseek_trace.jsonl"


def write_trace(file_path: Path, entry: dict) -> None:
    with open(file_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


async def call_deepseek(
    client: httpx.AsyncClient,
    system_prompt: str,
    user_message: str,
    round_idx: int,
) -> dict:
    """单次 DeepSeek API 调用，返回原始响应 JSON 和计时信息。"""

    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "stream": False,
        "max_tokens": 1024,
        "temperature": 0.7,
    }

    url = f"{DEEPSEEK_BASE_URL.rstrip('/')}/v1/chat/completions"

    print(f"  [{round_idx + 1}] 发送请求...  ", end="", flush=True)
    t_start = time.time()

    try:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=60.0,
        )

        ttft = time.time() - t_start

        if response.is_error:
            body = response.text[:500]
            print(f"HTTP {response.status_code} ❌ ({ttft:.1f}s)")
            return {
                "status": "error",
                "http_status": response.status_code,
                "error_body": body,
                "ttft": round(ttft, 3),
            }

        data = response.json()
        total_time = time.time() - t_start

        usage = data.get("usage", {})
        prompt_details = usage.get("prompt_tokens_details", {})

        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)
        cached_tokens = prompt_details.get("cached_tokens", 0)

        content_preview = ""
        choices = data.get("choices", [])
        if choices:
            msg = choices[0].get("message", {})
            content_preview = str(msg.get("content", ""))[:80]

        has_cache = cached_tokens > 0
        marker = "🎯 HIT" if has_cache else "   MISS"

        print(
            f"HTTP {response.status_code} ✅ "
            f"prompt={prompt_tokens} completion={completion_tokens} "
            f"cached={cached_tokens} {marker} "
            f"({total_time:.1f}s)"
        )

        return {
            "status": "ok",
            "http_status": response.status_code,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_tokens": cached_tokens,
            "ttft": round(ttft, 3),
            "total_time": round(total_time, 3),
            "content_preview": content_preview,
            "model": data.get("model", DEEPSEEK_MODEL),
            "finish_reason": choices[0].get("finish_reason", "") if choices else "",
        }

    except httpx.TimeoutException:
        total_time = time.time() - t_start
        print(f"TIMEOUT ❌ ({total_time:.1f}s)")
        return {"status": "timeout", "total_time": round(total_time, 3)}
    except Exception as e:
        total_time = time.time() - t_start
        print(f"ERROR: {e} ❌ ({total_time:.1f}s)")
        return {"status": "error", "error_message": str(e), "total_time": round(total_time, 3)}


async def main_async(args: argparse.Namespace) -> None:
    trace_file = build_trace_file()
    # 清空旧数据
    trace_file.write_text("", encoding="utf-8")

    print("=" * 64)
    print("DeepSeek Prompt Cache 实弹捕获")
    print("=" * 64)
    print(f"  Model:     {DEEPSEEK_MODEL}")
    print(f"  Endpoint:  {DEEPSEEK_BASE_URL}")
    print(f"  Rounds:    {args.rounds}  (间隔 {args.wait}s)")
    print(f"  System prompt 长度: {len(STABLE_SYSTEM_PROMPT)} chars (~{len(STABLE_SYSTEM_PROMPT)//4} tokens)")
    print(f"  Trace 文件: {trace_file}")
    print()

    provider = "deepseek"
    model = DEEPSEEK_MODEL
    agent_type = "capture_script"

    all_results = []

    async with httpx.AsyncClient() as client:
        for i in range(args.rounds):
            # 循环使用 5 个不同问题
            question = USER_QUESTIONS[i % len(USER_QUESTIONS)]

            result = await call_deepseek(
                client=client,
                system_prompt=STABLE_SYSTEM_PROMPT,
                user_message=question,
                round_idx=i,
            )
            all_results.append(result)

            # ── 写入 JSONL trace ──
            if result.get("status") == "ok":
                write_trace(trace_file, {
                    "ts": time.time(),
                    "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
                    "request_id": f"deepseek-r{i:03d}",
                    "provider": provider,
                    "model": model,
                    "agent_type": agent_type,
                    "round": i,
                    "question": question,
                    "input_tokens": result.get("prompt_tokens", 0),
                    "output_tokens": result.get("completion_tokens", 0),
                    "prompt_tokens": result.get("prompt_tokens", 0),
                    "completion_tokens": result.get("completion_tokens", 0),
                    "cached_input_tokens": result.get("cached_tokens", 0),
                    "cache_hit_ratio": round(
                        result.get("cached_tokens", 0) / max(result.get("prompt_tokens", 1), 1), 6
                    ),
                    "ttft": result.get("ttft", 0),
                    "total_time": result.get("total_time", 0),
                    "finish_reason": result.get("finish_reason", ""),
                })

            # 间隔等待
            if i < args.rounds - 1:
                print(f"  等待 {args.wait}s...")
                await asyncio.sleep(args.wait)

    # ── 汇总 ──
    print()
    print("=" * 64)
    print("汇总")
    print("=" * 64)

    ok_results = [r for r in all_results if r.get("status") == "ok"]
    error_results = [r for r in all_results if r.get("status") != "ok"]

    print(f"  成功: {len(ok_results)} / {len(all_results)}")
    print(f"  失败: {len(error_results)} / {len(all_results)}")

    if ok_results:
        cache_hits = sum(1 for r in ok_results if r.get("cached_tokens", 0) > 0)
        total_cached = sum(r.get("cached_tokens", 0) for r in ok_results)
        total_prompt = sum(r.get("prompt_tokens", 0) for r in ok_results)
        avg_ttft = sum(r.get("ttft", 0) for r in ok_results) / len(ok_results)
        avg_total = sum(r.get("total_time", 0) for r in ok_results) / len(ok_results)

        print(f"  缓存命中: {cache_hits} / {len(ok_results)}")
        print(f"  总缓存 token: {total_cached:,}")
        print(f"  总 prompt token: {total_prompt:,}")
        print(f"  缓存占比: {round(total_cached / max(total_prompt, 1) * 100, 2)}%")
        print(f"  平均 TTFT: {avg_ttft:.2f}s")
        print(f"  平均总耗时: {avg_total:.2f}s")

        print()
        print("  逐轮明细:")
        print(f"  {'轮':>3} {'prompt':>8} {'completion':>10} {'cached':>8} {'hit':>5} {'TTFT':>7} {'total':>7}")
        print(f"  {'---':>3} {'------':>8} {'----------':>10} {'------':>8} {'---':>5} {'----':>7} {'-----':>7}")
        for r in ok_results:
            hit_marker = "HIT" if r.get("cached_tokens", 0) > 0 else "miss"
            print(
                f"  {ok_results.index(r)+1:3d} "
                f"{r.get('prompt_tokens', 0):>8,} "
                f"{r.get('completion_tokens', 0):>10,} "
                f"{r.get('cached_tokens', 0):>8,} "
                f"{hit_marker:>5} "
                f"{r.get('ttft', 0):>6.1f}s "
                f"{r.get('total_time', 0):>6.1f}s"
            )

    if error_results:
        print()
        print("  失败明细:")
        for r in error_results:
            print(f"    - {r.get('status')}: {r.get('error_message', r.get('error_body', 'unknown'))[:120]}")

    print()
    print(f"[OK] Trace 已写入: {trace_file}")

    # ── 自动运行分析 ──
    if ok_results and not args.no_analysis:
        print()
        print("=" * 64)
        print("运行分析...")
        print("=" * 64)
        print()

        from scripts.analyze_prompt_cache import load_traces, analyze, render_markdown

        traces = load_traces(str(trace_file))
        result = analyze(traces)
        report = render_markdown(result)

        report_file = trace_file.parent / "deepseek_report.md"
        report_file.write_text(report, encoding="utf-8")
        print(report)
        print(f"[OK] 报告已写入: {report_file}")


def main():
    parser = argparse.ArgumentParser(description="DeepSeek Prompt Cache 实弹捕获")
    parser.add_argument("--rounds", type=int, default=5, help="请求轮数 (默认: 5)")
    parser.add_argument("--wait", type=float, default=3.0, help="轮间等待秒数 (默认: 3)")
    parser.add_argument("--no-analysis", action="store_true", help="跳过自动分析")
    args = parser.parse_args()

    if not DEEPSEEK_API_KEY:
        print("[ERROR] DEEPSEEK_API_KEY 未设置，请在 .env 中配置。")
        sys.exit(1)

    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
