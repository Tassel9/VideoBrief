"""Quick DeepSeek raw response inspector."""
import httpx, asyncio, os, json, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

async def main():
    key = os.getenv('DEEPSEEK_API_KEY','')
    # 使用较长的 system prompt 触发可能的缓存
    system_text = ("You are DocFlow, a professional AI document processing assistant. "
                   "You help users with code generation, document parsing, RAG retrieval, "
                   "and multi-agent collaboration. ") * 30  # 约 1000+ chars
    payload = {
        'model': 'deepseek-v4-flash',
        'messages': [
            {'role': 'system', 'content': system_text},
            {'role': 'user', 'content': 'Say hello in one sentence.'}
        ],
        'stream': False,
        'max_tokens': 100,
    }
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post('https://api.deepseek.com/v1/chat/completions',
            headers={'Authorization': 'Bearer '+key, 'Content-Type': 'application/json'},
            json=payload)
        data = r.json()
        print("=== STATUS:", r.status_code)
        print("=== MODEL:", data.get('model'))
        print("=== RESPONSE KEYS:", list(data.keys()))
        print()
        usage = data.get('usage', {})
        print("=== USAGE KEYS:", list(usage.keys()))
        print("=== FULL USAGE ===")
        print(json.dumps(usage, indent=2, ensure_ascii=False))
        print()
        ptd = usage.get('prompt_tokens_details')
        print("=== prompt_tokens_details:", json.dumps(ptd, indent=2) if ptd else "NOT PRESENT")
        ctd = usage.get('completion_tokens_details')
        print("=== completion_tokens_details:", json.dumps(ctd, indent=2) if ctd else "NOT PRESENT")
        
        # 看看有没有其他非标准字段
        extra_keys = set(usage.keys()) - {'prompt_tokens','completion_tokens','total_tokens',
                                           'prompt_tokens_details','completion_tokens_details',
                                           'input_tokens','output_tokens'}
        if extra_keys:
            print("=== EXTRA USAGE KEYS:", extra_keys)
            for k in extra_keys:
                print(f"  {k}: {usage[k]}")

asyncio.run(main())
