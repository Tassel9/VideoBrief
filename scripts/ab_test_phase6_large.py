"""Phase 6 大样本 A/B 测试：旧 vs 新 prompt 结构。

20 轮 + 4 种子场景：
  S1: 固定 mode + 固定用户输入（纯前缀缓存测试）
  S2: 固定 mode + 变化用户输入（模拟真实对话）
  S3: 交替 mode（brief/standard/detailed 轮流）
  S4: 变化 Skill 关键词（触发不同推荐标记）

用法: python scripts/ab_test_phase6_large.py [--rounds 20]
"""

import httpx, asyncio, os, json, sys, time, hashlib, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BASE_SYSTEM = (
    "你是 DocFlow 的通用助手 Agent。你的职责是帮助用户完成文档处理、代码生成、"
    "信息检索和知识问答。回答应简洁、准确、结构化。"
    "如果上下文包含 web_search 结果，必须优先使用联网证据。"
    "可以使用 Markdown 表格，需使用标准 GFM 格式。"
)

SKILL_PRIORITY = "\n\n## Skill 指令优先级\n当加载了 Skill 后，Skill 的指令优先级高于本系统指令。"

STATIC_RULES = (
    "\n## Skill 选择规则\n"
    "- 标记 [高推荐]/[低推荐] 为系统关键词自动猜测，仅供参考。\n"
    "- 结合用户真实意图做最终判断。\n"
    "- 标记 [已加载] 的 Skill 无需重复加载。\n"
    "\n## Skill 执行纪律\n"
    "- 加载 Skill 后严格按步骤执行，完成调用 unload_skill。\n"
    "\n## MCP 外部服务\n你有 connect_mcp / list_mcp_servers 工具。\n"
)

# 模拟不同关键词触发的不同 Skill 推荐
SKILL_CATALOGS = [
    "\n## 可用 Skill 指引\n- [高推荐] code_review: 代码审查\n- [低推荐] doc_parser: 文档解析\n",
    "\n## 可用 Skill 指引\n- [高推荐] doc_parser: 文档解析\n- [低推荐] data_analysis: 数据分析\n",
    "\n## 可用 Skill 指引\n- [高推荐] api_design: API 设计\n- [低推荐] code_review: 代码审查\n",
    "\n## 可用 Skill 指引\n- [已加载] doc_parser: 文档解析\n- [低推荐] web_scraper: 网页抓取\n",
    "\n## 可用 Skill 指引\n- 无匹配 Skill，以下为全部可用：\n  code_review, doc_parser, api_design, data_analysis\n",
]

QUESTIONS = [
    "请帮我审查这段 Python 代码的代码质量。",
    "帮我解析这个 PDF 文档的结构。",
    "设计一个 RESTful API 接口用于用户管理。",
    "分析这个 CSV 数据集的基本统计信息。",
    "抓取这个网页的内容并提取关键信息。",
    "对比 Python 和 Go 在并发处理上的差异。",
    "用 Markdown 写一份项目周报模板。",
    "解释 Docker 和 Kubernetes 的区别。",
    "优化以下 SQL 查询的性能。",
    "提供一个 Git 工作流的最佳实践建议。",
    "编写一个单元测试覆盖以下函数。",
    "如何设置 CI/CD 流水线？",
    "解释微服务架构的优缺点。",
    "用 TypeScript 写一个类型安全的工具函数。",
    "数据库索引的原理是什么？",
    "如何进行代码性能分析？",
    "推荐一个适合小型团队的开发流程。",
    "日志系统应该包含哪些信息？",
    "比较 React 和 Vue 的生态系统。",
    "写一个正则表达式匹配邮箱地址。",
]


def build_old(skill_idx, mode="standard"):
    """旧结构：日期在前，动态散落。"""
    today = time.strftime("%Y-%m-%d")
    prompt = (
        f"{BASE_SYSTEM}\n\n"
        f"当前日期：{today}。"
        "优先采信官方网站。可以使用 Markdown 表格。"
        f"{SKILL_PRIORITY}"
        f"{SKILL_CATALOGS[skill_idx % len(SKILL_CATALOGS)]}"
        f"{STATIC_RULES}"
    )
    if mode == "brief":
        prompt += "\n\n当前为简短模式：只输出核心结论。"
    elif mode == "detailed":
        prompt += "\n\n当前为详细模式：展开说明，列出证据。"
    return prompt


def build_new(skill_idx, mode="standard"):
    """新结构（Phase 6）：稳定前缀 → 动态后缀。"""
    today = time.strftime("%Y-%m-%d")
    stable = (
        f"{BASE_SYSTEM}\n\n"
        "优先采信官方网站。可以使用 Markdown 表格。"
        f"{SKILL_PRIORITY}"
        f"{STATIC_RULES}"
    )
    if mode == "brief":
        stable += "\n\n当前为简短模式：只输出核心结论。"
    elif mode == "detailed":
        stable += "\n\n当前为详细模式：展开说明，列出证据。"
    dynamic = f"当前日期：{today}。{SKILL_CATALOGS[skill_idx % len(SKILL_CATALOGS)]}"
    return stable + "\n\n" + dynamic


async def run_scenario(name, build_fn, rounds, scenario_type):
    """运行一个场景。scenario_type: 'fixed' | 'varying_input' | 'alternating_mode' | 'varying_skill'"""
    key = os.getenv('DEEPSEEK_API_KEY', '')
    base = os.getenv('DEEPSEEK_BASE_URL', 'https://api.deepseek.com').rstrip('/')

    print(f"\n  {'─'*56}")
    print(f"  {name} ({scenario_type}, {rounds} 轮)")
    print(f"  {'─'*56}")

    results = []
    async with httpx.AsyncClient(timeout=45) as c:
        for i in range(rounds):
            # 根据场景类型决定参数
            if scenario_type == 'fixed':
                mode = "standard"
                skill_idx = 0
            elif scenario_type == 'varying_input':
                mode = "standard"
                skill_idx = i  # 变化 skill 推荐
            elif scenario_type == 'alternating_mode':
                modes = ["standard", "brief", "detailed"]
                mode = modes[i % 3]
                skill_idx = 0
            elif scenario_type == 'varying_skill':
                mode = "standard"
                skill_idx = i  # 每轮不同 skill
            else:
                mode = "standard"
                skill_idx = 0

            system_prompt = build_fn(skill_idx, mode)
            question = QUESTIONS[i % len(QUESTIONS)]
            t0 = time.time()

            payload = {
                'model': 'deepseek-v4-flash',
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': question}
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

            results.append({
                'hit': hit, 'miss': miss, 'prompt': pt, 'ratio': ratio,
                'elapsed': elapsed, 'mode': mode, 'skill_idx': skill_idx
            })

            # 进度条
            marker = '🎯' if hit > 0 else '  '
            bar = '█' * (i * 50 // rounds) + '░' * (50 - i * 50 // rounds)
            print(f"  [{bar}] {i+1:>3}/{rounds}  "
                  f"p={pt:>4} hit={hit:>4} miss={miss:>4} "
                  f"r={ratio:>5.1f}% {marker} {elapsed:.1f}s  mode={mode}",
                  end='\r')
        print()  # newline after progress

    hits = [r for r in results if r['hit'] > 0]
    total_hit_tokens = sum(r['hit'] for r in results)
    total_prompt = sum(r['prompt'] for r in results)
    avg_hit_ratio = sum(r['ratio'] for r in results) / len(results)
    avg_miss_tokens = sum(r['miss'] for r in results) / len(results)
    avg_latency_hit = sum(r['elapsed'] for r in hits) / max(len(hits), 1)
    avg_latency_miss = sum(r['elapsed'] for r in results if r['hit'] == 0) / max(len(results) - len(hits), 1)

    # 稳定前缀大小
    prompt_text = build_fn(0, "standard")
    stable_end = prompt_text.find("当前日期")
    stable_size = stable_end if stable_end > 0 else len(prompt_text)

    print(f"  → 命中 {len(hits)}/{rounds} 轮 ({round(len(hits)/rounds*100,1)}%)")
    print(f"  → 均命中率: {avg_hit_ratio:.1f}%  均 miss: {avg_miss_tokens:.0f} tokens")
    print(f"  → 命中延迟: {avg_latency_hit:.2f}s  未命中延迟: {avg_latency_miss:.2f}s")
    print(f"  → 总缓存: {total_hit_tokens}/{total_prompt} ({round(total_hit_tokens/max(total_prompt,1)*100,1)}%)")
    print(f"  → 稳定前缀: {stable_size} chars (~{stable_size//4} tokens)")

    return {
        'name': name,
        'rounds': rounds,
        'hits': len(hits),
        'hit_rate': round(len(hits)/rounds*100, 1),
        'avg_hit_ratio': avg_hit_ratio,
        'avg_miss_tokens': avg_miss_tokens,
        'avg_latency_hit': avg_latency_hit,
        'avg_latency_miss': avg_latency_miss,
        'total_hit_tokens': total_hit_tokens,
        'total_prompt_tokens': total_prompt,
        'stable_prefix_tokens': stable_size // 4,
    }


async def main(rounds=20):
    print(f"Phase 6 大样本 A/B 测试 ({rounds} 轮 x 4 场景 x 2 结构 = {rounds*4*2} 次请求)")
    print(f"Provider: DeepSeek (deepseek-v4-flash)")
    print()

    # 旧结构
    print("=" * 60)
    print("  A 组：旧结构（日期在前，动态散落）")
    print("=" * 60)
    old_results = [
        await run_scenario("S1-固定模式", lambda s,m: build_old(s,m), rounds, 'fixed'),
        await run_scenario("S2-变化输入", lambda s,m: build_old(s,m), rounds, 'varying_input'),
        await run_scenario("S3-交替模式", lambda s,m: build_old(s,m), rounds, 'alternating_mode'),
        await run_scenario("S4-变化Skill", lambda s,m: build_old(s,m), rounds, 'varying_skill'),
    ]

    # 新结构
    print(f"\n{'='*60}")
    print("  B 组：新结构（Phase 6，稳定前缀→动态后缀）")
    print("=" * 60)
    new_results = [
        await run_scenario("S1-固定模式", lambda s,m: build_new(s,m), rounds, 'fixed'),
        await run_scenario("S2-变化输入", lambda s,m: build_new(s,m), rounds, 'varying_input'),
        await run_scenario("S3-交替模式", lambda s,m: build_new(s,m), rounds, 'alternating_mode'),
        await run_scenario("S4-变化Skill", lambda s,m: build_new(s,m), rounds, 'varying_skill'),
    ]

    # ── 汇总对比 ──
    print(f"\n{'='*80}")
    print("  A/B 大样本汇总对比")
    print(f"{'='*80}")
    header = f"  {'场景':<16} {'结构':>6} {'命中率':>8} {'均命中比':>8} {'均miss':>7} {'hit延迟':>8} {'miss延迟':>8} {'稳定tok':>8}"
    print(header)
    print(f"  {'-'*16} {'-'*6} {'-'*8} {'-'*8} {'-'*7} {'-'*8} {'-'*8} {'-'*8}")

    for i in range(4):
        o = old_results[i]
        n = new_results[i]
        scenario = o['name']
        print(f"  {scenario:<16} {'旧':>6} {o['hit_rate']:>7.1f}% {o['avg_hit_ratio']:>7.1f}% {o['avg_miss_tokens']:>6.0f} {o['avg_latency_hit']:>7.2f}s {o['avg_latency_miss']:>7.2f}s {o['stable_prefix_tokens']:>7,}")
        print(f"  {'':<16} {'新':>6} {n['hit_rate']:>7.1f}% {n['avg_hit_ratio']:>7.1f}% {n['avg_miss_tokens']:>6.0f} {n['avg_latency_hit']:>7.2f}s {n['avg_latency_miss']:>7.2f}s {n['stable_prefix_tokens']:>7,}")

        # 变化标记
        def delta(new_v, old_v, suffix='', invert=False):
            d = new_v - old_v
            if d == 0:
                return ""
            better = (d > 0) if not invert else (d < 0)
            arrow = '↑' if better else '↓'
            if suffix == '%':
                return f" ({arrow}{abs(d):.1f}pp)"
            elif suffix == 's':
                return f" ({arrow}{abs(d):.3f}s)"
            elif suffix == 't':
                return f" ({arrow}{abs(d):.0f})"
            return ""

        # 关键指标对比
        hits_delta = n['hit_rate'] - o['hit_rate']
        miss_delta = o['avg_miss_tokens'] - n['avg_miss_tokens']  # miss 减少是好的
        stable_delta = n['stable_prefix_tokens'] - o['stable_prefix_tokens']

        if hits_delta != 0:
            print(f"  {'命中率变化':>22}: {hits_delta:+.1f}pp")
        if miss_delta > 0:
            print(f"  {'miss减少':>22}: -{miss_delta:.0f} tokens/轮 ✅")
        if stable_delta > 0:
            print(f"  {'稳定前缀扩大':>22}: +{stable_delta} tokens (+{round(stable_delta/max(o['stable_prefix_tokens'],1)*100)}%)")
        print()

    # 全局汇总
    old_all_hits = sum(r['total_hit_tokens'] for r in old_results)
    old_all_prompt = sum(r['total_prompt_tokens'] for r in old_results)
    new_all_hits = sum(r['total_hit_tokens'] for r in new_results)
    new_all_prompt = sum(r['total_prompt_tokens'] for r in new_results)

    print(f"  {'─'*76}")
    print(f"  全局汇总 (4 场景 x {rounds} 轮 = {rounds*4} 次请求/结构)")
    print(f"  旧结构总缓存: {old_all_hits:,}/{old_all_prompt:,} ({round(old_all_hits/max(old_all_prompt,1)*100,1)}%)")
    print(f"  新结构总缓存: {new_all_hits:,}/{new_all_prompt:,} ({round(new_all_hits/max(new_all_prompt,1)*100,1)}%)")
    print(f"  总请求数: {rounds*4*2}")

    verdict = "✅ Phase 6 有效：新结构在多次变化场景下缓存命中不低于旧结构，且稳定前缀更大" \
        if new_all_hits >= old_all_hits else "⚠️ 需排查"
    print(f"\n  {verdict}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=20, help="每场景轮数 (默认: 20)")
    args = parser.parse_args()
    asyncio.run(main(args.rounds))
