"""Phase 6 A/B 测试：旧 vs 新 _build_system_prompt 结构的缓存命中率对比。

用法: python scripts/ab_test_phase6_prompt.py
"""

import httpx, asyncio, os, json, sys, time, hashlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── 基础 system prompt（模拟 DocFlow 真实 system_prompt） ──────────
BASE_SYSTEM = (
    "你是 DocFlow 的通用助手 Agent。你的职责是帮助用户完成文档处理、代码生成、"
    "信息检索和知识问答。回答应简洁、准确、结构化。"
    "如果上下文包含 web_search 结果，必须优先使用联网证据。"
    "可以使用 Markdown 表格，需使用标准 GFM 格式，表格前后保留空行。"
)

SKILL_PRIORITY = (
    "\n\n## Skill 指令优先级\n"
    "当加载了 Skill 后，Skill 的指令优先级高于本系统指令。"
)

STATIC_RULES = (
    "\n## Skill 选择规则\n"
    "- 标记 [高推荐]/[低推荐] 为系统基于关键词的自动猜测，仅供参考。\n"
    "- 请结合用户真实意图做最终判断。\n"
    "- 标记 [已加载] 的 Skill 无需重复加载。\n"
    "\n## Skill 执行纪律\n"
    "- 加载 Skill 后严格按步骤执行。\n"
    "- 完成 Skill 后调用 unload_skill。\n"
    "\n## MCP 外部服务连接\n"
    "你有 connect_mcp 和 list_mcp_servers 工具可用。\n"
)


def build_old_structure(mode="standard"):
    """旧结构：日期在第 2 位，动态内容散落中间。"""
    today = time.strftime("%Y-%m-%d")
    # 旧结构：system + 日期（紧随其后） + 规则 + SKILL_PRIORITY + 动态 catalog + MCP + mode
    prompt = (
        f"{BASE_SYSTEM}\n\n"
        f"当前日期：{today}。"  # ← 日期在第 2 行，每天破坏前缀！
        "如果上下文包含 web_search 结果，必须优先采信官方网站。"
        "可以使用 Markdown 表格。"
    )
    prompt += SKILL_PRIORITY
    # 模拟动态 catalog（旧结构中嵌在稳定区之间）
    prompt += "\n\n## 可用 Skill 指引\n"
    prompt += "- [高推荐] code_review: 代码审查 Skill\n"
    prompt += "- [低推荐] doc_parser: 文档解析 Skill\n"
    prompt += "当需要时先调用 load_skill。\n"
    prompt += STATIC_RULES
    if mode == "brief":
        prompt += "\n\n当前为简短模式：只输出核心结论。"
    elif mode == "detailed":
        prompt += "\n\n当前为详细模式：展开说明，列出证据。"
    return prompt


def build_new_structure(mode="standard"):
    """新结构（Phase 6）：稳定前缀 → 动态后缀。"""
    today = time.strftime("%Y-%m-%d")

    # 稳定前缀
    stable = BASE_SYSTEM
    stable += (
        "\n\n如果上下文包含 web_search 结果，必须优先采信官方网站。"
        "可以使用 Markdown 表格。"
    )
    stable += SKILL_PRIORITY
    stable += STATIC_RULES
    if mode == "brief":
        stable += "\n\n当前为简短模式：只输出核心结论。"
    elif mode == "detailed":
        stable += "\n\n当前为详细模式：展开说明，列出证据。"

    # 动态后缀（日期 + catalog）
    dynamic = f"当前日期：{today}。"
    dynamic += "\n\n## 可用 Skill 指引\n"
    dynamic += "- [高推荐] code_review: 代码审查 Skill\n"
    dynamic += "- [低推荐] doc_parser: 文档解析 Skill\n"

    return stable + "\n\n" + dynamic


async def run_test(name: str, build_fn, rounds: int = 5):
    """运行一组测试，返回缓存命中统计。"""
    key = os.getenv('DEEPSEEK_API_KEY', '')
    base = os.getenv('DEEPSEEK_BASE_URL', 'https://api.deepseek.com').rstrip('/')

    print(f"\n{'='*60}")
    print(f"  {name}")
    print(f"{'='*60}")

    results = []
    async with httpx.AsyncClient(timeout=45) as c:
        for i in range(rounds):
            system_prompt = build_fn("standard")
            t0 = time.time()
            payload = {
                'model': 'deepseek-v4-flash',
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': f'Question {i+1}: What is {i+1}*{i+1}? Answer briefly.'}
                ],
                'stream': False,
                'max_tokens': 60,
            }
            r = await c.post(f'{base}/v1/chat/completions',
                headers={'Authorization': 'Bearer '+key, 'Content-Type': 'application/json'},
                json=payload)
            elapsed = time.time() - t0
            data = r.json()
            usage = data.get('usage', {})

            pt = usage.get('prompt_tokens', 0)
            ct = usage.get('completion_tokens', 0)
            hit = usage.get('prompt_cache_hit_tokens', 0)
            miss = usage.get('prompt_cache_miss_tokens', 0)
            ratio = round(hit / max(pt, 1) * 100, 1)

            marker = '🎯' if hit > 0 else '  '
            print(f"  [{i+1}] prompt={pt:>4} cache_hit={hit:>4} miss={miss:>4} "
                  f"ratio={ratio:>5.1f}% {marker} ({elapsed:.1f}s)")
            results.append({'hit': hit, 'miss': miss, 'prompt': pt, 'ratio': ratio})

            if i < rounds - 1:
                await asyncio.sleep(2)

    hits = sum(1 for r in results if r['hit'] > 0)
    total_hit_tokens = sum(r['hit'] for r in results)
    total_prompt = sum(r['prompt'] for r in results)
    avg_ratio = sum(r['ratio'] for r in results) / len(results)

    # 计算稳定前缀大小
    prompt_text = build_fn("standard")
    stable_end = prompt_text.find("当前日期")
    stable_size = stable_end if stable_end > 0 else len(prompt_text)

    print(f"  → 命中 {hits}/{rounds} 轮, 均命中率 {avg_ratio:.1f}%")
    print(f"  → 总缓存 token: {total_hit_tokens}/{total_prompt} ({round(total_hit_tokens/max(total_prompt,1)*100,1)}%)")
    print(f"  → 稳定前缀: {stable_size} chars (~{stable_size//4} tokens)")

    return {
        'name': name,
        'hits': hits,
        'rounds': rounds,
        'hit_rate': round(hits/rounds*100, 1),
        'avg_ratio': avg_ratio,
        'total_hit_tokens': total_hit_tokens,
        'total_prompt_tokens': total_prompt,
        'stable_prefix_chars': stable_size,
    }


async def main():
    print("Phase 6 A/B 测试：旧 vs 新 prompt 结构")
    print("Provider: DeepSeek (deepseek-v4-flash)")
    print()

    # 先展示两种结构的差异
    old_text = build_old_structure()
    new_text = build_new_structure()
    old_stable = old_text.find("当前日期")
    new_stable = new_text.find("当前日期")

    print(f"旧结构: {len(old_text)} chars, 稳定前缀 ~{old_stable} chars ({old_stable//4} tokens)")
    print(f"新结构: {len(new_text)} chars, 稳定前缀 ~{new_stable} chars ({new_stable//4} tokens)")
    print(f"稳定前缀差异: +{new_stable - old_stable} chars (+{(new_stable - old_stable)//4} tokens)")

    # 运行 A/B 测试
    result_old = await run_test("A: 旧结构（日期在前，动态散落）", build_old_structure)
    result_new = await run_test("B: 新结构（Phase 6，稳定前缀→动态后缀）", build_new_structure)

    # ── 汇总 ──
    print(f"\n{'='*60}")
    print("  A/B 汇总对比")
    print(f"{'='*60}")
    print(f"  {'指标':<25} {'旧结构':>12} {'新结构':>12} {'变化':>10}")
    print(f"  {'-'*25} {'-'*12} {'-'*12} {'-'*10}")
    print(f"  {'命中轮数':<25} {result_old['hits']:>11}/{result_old['rounds']} {result_new['hits']:>11}/{result_new['rounds']} {'':>10}")
    print(f"  {'命中率':<25} {result_old['hit_rate']:>11.1f}% {result_new['hit_rate']:>11.1f}% {'':>10}")
    print(f"  {'均缓存比':<25} {result_old['avg_ratio']:>11.1f}% {result_new['avg_ratio']:>11.1f}% {'':>10}")
    print(f"  {'总缓存 token':<25} {result_old['total_hit_tokens']:>11,} {result_new['total_hit_tokens']:>11,} {'':>10}")
    print(f"  {'稳定前缀(tok)':<25} {old_stable//4:>11,} {new_stable//4:>11,} +{(new_stable-old_stable)//4:>9,}")

    verdict = (
        "✅ 新结构缓存命中率不低于旧结构，且稳定前缀更大 → Phase 6 有效"
        if result_new['hit_rate'] >= result_old['hit_rate']
        else "⚠️ 新结构命中率低于旧结构，需要排查"
    )
    print(f"\n  {verdict}")

asyncio.run(main())
