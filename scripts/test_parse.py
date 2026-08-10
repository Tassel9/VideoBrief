"""测试 WebSearchService 实际解析结果"""
import asyncio, sys
sys.path.insert(0, ".")
from mcp.web_search import WebSearchService

async def main():
    s = WebSearchService(timeout_s=30, cache_ttl=60)
    s._proxy = "http://127.0.0.1:7897"
    r = await s._do_search("Python FastAPI", 3)
    print(f"Result count: {len(r)}")
    for item in r:
        print(f"  [{item.get('source','?')}] {item.get('title','')[:60]}")
        print(f"       URL: {item.get('url','')[:80]}")

asyncio.run(main())
