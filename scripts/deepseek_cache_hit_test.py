"""DeepSeek 连续 5 轮缓存命中测试 — 用相同 system prompt 看 cache hit."""
import httpx, asyncio, os, json, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACE_FILE = os.path.join(ROOT, "output", "prompt_cache_deepseek", "deepseek_trace_v2.jsonl")

async def main():
    key = os.getenv('DEEPSEEK_API_KEY','')
    base = os.getenv('DEEPSEEK_BASE_URL','https://api.deepseek.com').rstrip('/')
    
    # 长稳定 system prompt（~2400 chars）
    system_text = (
        "You are DocFlow, a professional AI document processing and programming assistant. "
        "You specialize in code generation, document parsing, RAG retrieval, and multi-agent orchestration. "
        "Always follow best practices, add type annotations, write docstrings, and provide testable code. "
        "You support Python, JavaScript, TypeScript, Go, Rust, and Java. "
        "Your responses should be concise, well-structured, and accurate. "
        "Do not fabricate facts or APIs. When uncertain, state your uncertainty clearly. "
    ) * 30
    
    print("=" * 64)
    print("DeepSeek Cache Hit 连续测试 (相同 system prompt)")
    print(f"System prompt: {len(system_text)} chars (~{len(system_text)//4} tokens)")
    print("=" * 64)
    print()
    
    os.makedirs(os.path.dirname(TRACE_FILE), exist_ok=True)
    # clear old
    with open(TRACE_FILE, 'w', encoding='utf-8') as f:
        f.write('')
    
    async with httpx.AsyncClient(timeout=45) as c:
        for i in range(5):
            t0 = time.time()
            payload = {
                'model': 'deepseek-v4-flash',
                'messages': [
                    {'role': 'system', 'content': system_text},
                    {'role': 'user', 'content': f'Question {i+1}: What is {i+1}+{i+1}? Answer in one sentence.'}
                ],
                'stream': False,
                'max_tokens': 100,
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
            cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0)
            
            marker = '🎯 HIT!' if hit > 0 else '   miss'
            print(f"[{i+1}] prompt={pt:>5} completion={ct:>3} "
                  f"cache_hit={hit:>5} cache_miss={miss:>5} "
                  f"cached_tokens={cached:>5} {marker} "
                  f"({elapsed:.1f}s)")
            
            # 写入 JSONL
            entry = {
                'ts': time.time(),
                'ts_iso': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime()),
                'request_id': f'ds-v2-r{i:03d}',
                'provider': 'deepseek',
                'model': 'deepseek-v4-flash',
                'agent_type': 'cache_test',
                'round': i,
                'input_tokens': pt,
                'output_tokens': ct,
                'prompt_tokens': pt,
                'completion_tokens': ct,
                'cached_input_tokens': hit,  # DeepSeek: prompt_cache_hit_tokens
                'cache_miss_tokens': miss,
                'cache_hit_ratio': round(hit / max(pt, 1), 6),
                'ttft': round(elapsed, 3),
                'total_time': round(elapsed, 3),
                'finish_reason': 'stop',
            }
            with open(TRACE_FILE, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n')
            
            if i < 4:
                await asyncio.sleep(2)
    
    print()
    print(f"[OK] Trace: {TRACE_FILE}")
    
    # 汇总
    hits = sum(1 for _ in range(5))  # placeholder, recalc below
    entries = []
    with open(TRACE_FILE, encoding='utf-8') as f:
        for line in f:
            if line.strip():
                entries.append(json.loads(line))
    
    total_hits = sum(e.get('cached_input_tokens', 0) for e in entries)
    total_prompt = sum(e.get('prompt_tokens', 0) for e in entries)
    hit_count = sum(1 for e in entries if e.get('cached_input_tokens', 0) > 0)
    
    print(f"缓存命中次数: {hit_count}/{len(entries)}")
    print(f"总缓存 token: {total_hits:,} / {total_prompt:,} ({round(total_hits/max(total_prompt,1)*100,1)}%)")

asyncio.run(main())
