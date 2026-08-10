"""诊断 DuckDuckGo 解析 — 看实际 HTML 和解析结果"""
import asyncio, httpx
from html.parser import HTMLParser

PROXY = "http://127.0.0.1:7897"

async def main():
    async with httpx.AsyncClient(proxy=PROXY, timeout=15) as c:
        # Lite 版
        r1 = await c.get("https://lite.duckduckgo.com/lite/", params={"q": "Python FastAPI"}, headers={"User-Agent": "Mozilla/5.0"})
        print(f"=== Lite ({len(r1.text)} bytes) ===")
        # 打印前3000字符看结构
        print(r1.text[:3000])
        print("\n...\n")
        
        # HTML 版
        r2 = await c.get("https://html.duckduckgo.com/html/", params={"q": "Python FastAPI"}, headers={"User-Agent": "Mozilla/5.0"})
        print(f"=== HTML ({len(r2.text)} bytes) ===")
        print(r2.text[:3000])

asyncio.run(main())
