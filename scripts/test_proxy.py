"""快速诊断：测试代理能否访问 DuckDuckGo"""
import asyncio
import httpx

PROXY = "http://127.0.0.1:7897"

async def test():
    urls = [
        ("DuckDuckGo Lite", "https://lite.duckduckgo.com/lite/?q=test"),
        ("DuckDuckGo HTML", "https://html.duckduckgo.com/html/?q=test"),
        ("Bing", "https://www.bing.com/search?q=test"),
    ]
    
    # 方式1：HTTP 代理
    for name, url in urls:
        try:
            async with httpx.AsyncClient(proxy=PROXY, timeout=15) as c:
                r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
            print(f"[HTTP代理] {name}: HTTP {r.status_code} ({len(r.text)} bytes)")
        except Exception as e:
            print(f"[HTTP代理] {name}: FAIL - {type(e).__name__}: {e}")

    # 方式2：直连测试（对比）
    for name, url in urls:
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
            print(f"[直连]    {name}: HTTP {r.status_code} ({len(r.text)} bytes)")
        except Exception as e:
            print(f"[直连]    {name}: FAIL - {type(e).__name__}: {e}")

    # 方式3：SOCKS5 代理
    try:
        import httpx_socks
        for name, url in urls:
            try:
                async with httpx.AsyncClient(proxy="socks5://127.0.0.1:7897", timeout=15) as c:
                    r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
                print(f"[SOCKS5]  {name}: HTTP {r.status_code} ({len(r.text)} bytes)")
            except Exception as e:
                print(f"[SOCKS5]  {name}: FAIL - {type(e).__name__}: {e}")
    except ImportError:
        print("[SOCKS5]  httpx-socks 未安装，跳过 SOCKS5 测试")

asyncio.run(test())
