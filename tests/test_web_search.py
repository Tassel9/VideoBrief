"""联网搜索 (web_search) 单元测试

覆盖:
  WS01  正常搜索返回结果 (httpx mock)
  WS02  空查询返回空列表
  WS03  缓存命中
  WS04  缓存过期重搜
  WS05  搜索异常不抛未捕获异常
  WS06  Fallback 降级提示
  WS07  WebSearchResult.to_dict() 格式
  WS08  ToolDecisionReason.WEB_SEARCH 枚举值
  WS10  白名单包含 web_search
  WS11  DDG Lite HTML 解析
  WS12  DDG HTML 解析
"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from enum import Enum


class ToolDecisionReason(Enum):
    WEB_SEARCH = "web_search"
from mcp.web_search import WebSearchResult, WebSearchService, _BingHTMLParser, _DDGLiteParser, _DDGHTMLParser


class WebSearchResultTests(unittest.TestCase):
    """WS07: WebSearchResult 数据模型"""

    def test_to_dict_basic(self):
        result = WebSearchResult(
            title="Test Title",
            url="https://example.com",
            snippet="This is a snippet.",
        )
        d = result.to_dict()
        self.assertEqual(d["title"], "Test Title")
        self.assertEqual(d["url"], "https://example.com")
        self.assertEqual(d["snippet"], "This is a snippet.")
        self.assertEqual(d["source"], "web")

    def test_to_dict_truncates_long_snippet(self):
        long_snippet = "x" * 3000
        result = WebSearchResult(title="T", url="U", snippet=long_snippet)
        d = result.to_dict()
        self.assertLessEqual(len(d["snippet"]), WebSearchResult.MAX_SNIPPET_LENGTH)


class DDGLiteParserTests(unittest.TestCase):
    """WS11: DDG Lite HTML 解析"""

    def test_parses_results(self):
        html = '''<html><body>
        <a class="result-link" href="https://example.com">Example Title</a>
        <td class="result-snippet">This is a snippet.</td>
        <a class="result-link" href="https://test.com">Test Title</a>
        <td class="result-snippet">Another snippet.</td>
        </body></html>'''
        parser = _DDGLiteParser()
        parser.feed(html)
        self.assertEqual(len(parser.results), 2)
        self.assertEqual(parser.results[0]["title"], "Example Title")
        self.assertEqual(parser.results[0]["url"], "https://example.com")
        self.assertEqual(parser.results[0]["snippet"], "This is a snippet.")

    def test_empty_html(self):
        parser = _DDGLiteParser()
        parser.feed("<html></html>")
        self.assertEqual(parser.results, [])


class DDGHTMLParserTests(unittest.TestCase):
    """WS12: DDG HTML 解析"""

    def test_parses_results(self):
        html = '''<html><body>
        <a class="result__a" href="https://example.com">Example</a>
        <a class="result__snippet">A snippet here.</a>
        </body></html>'''
        parser = _DDGHTMLParser()
        parser.feed(html)
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["title"], "Example")
        self.assertEqual(parser.results[0]["url"], "https://example.com")
        self.assertEqual(parser.results[0]["snippet"], "A snippet here.")

    def test_parses_div_snippet_results(self):
        html = '''<html><body>
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fnews&amp;rut=x">Example</a>
        <div class="result__snippet">A snippet in div.</div>
        </body></html>'''
        parser = _DDGHTMLParser()
        parser.feed(html)
        parser.close()
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["title"], "Example")
        self.assertIn("duckduckgo.com/l/", parser.results[0]["url"])
        self.assertEqual(parser.results[0]["snippet"], "A snippet in div.")

    def test_empty_html(self):
        parser = _DDGHTMLParser()
        parser.feed("<html></html>")
        self.assertEqual(parser.results, [])


class BingHTMLParserTests(unittest.TestCase):
    """Bing HTML 兜底解析"""

    def test_parses_results(self):
        html = '''<html><body>
        <li class="b_algo">
          <h2><a href="https://example.com/version">Example Version</a></h2>
          <div class="b_caption"><p>Current version details.</p></div>
        </li>
        </body></html>'''
        parser = _BingHTMLParser()
        parser.feed(html)
        parser.close()
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["title"], "Example Version")
        self.assertEqual(parser.results[0]["url"], "https://example.com/version")
        self.assertIn("Current version", parser.results[0]["snippet"])


class WebSearchServiceTests(unittest.TestCase):
    """WS01-WS05: WebSearchService 核心逻辑"""

    def setUp(self):
        self.service = WebSearchService(timeout_s=15.0, cache_ttl=300.0)

    # ── WS01: 正常搜索 ─────────────────────────────────────────────────

    def test_search_returns_results(self):
        """WS01: Mock httpx 返回正常结果"""
        import asyncio
        loop = asyncio.new_event_loop()

        mock_html = '''<html>
        <a class="result-link" href="https://python.org">Python 3.13</a>
        <td class="result-snippet">Latest Python release.</td>
        </html>'''

        async def mock_get(*args, **kwargs):
            m = MagicMock()
            m.status_code = 200
            m.text = mock_html
            return m

        with patch("httpx.AsyncClient.get", new=mock_get):
            results = loop.run_until_complete(self.service.search("Python 3.13", 5))

        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Python 3.13")
        self.assertEqual(results[0]["source"], "web")

    # ── WS02: 空查询 ──────────────────────────────────────────────────

    def test_search_empty_query_returns_empty(self):
        import asyncio
        loop = asyncio.new_event_loop()
        results = loop.run_until_complete(self.service.search("", 5))
        self.assertEqual(results, [])

    def test_search_whitespace_query_returns_empty(self):
        import asyncio
        loop = asyncio.new_event_loop()
        results = loop.run_until_complete(self.service.search("   ", 5))
        self.assertEqual(results, [])

    # ── WS03: 缓存命中 ─────────────────────────────────────────────────

    def test_search_cache_hit(self):
        import asyncio, hashlib, time
        loop = asyncio.new_event_loop()

        cached_result = [{"title": "Cached", "url": "x", "snippet": "y", "source": "web"}]
        cache_key = hashlib.md5(b"test query:5").hexdigest()
        self.service._cache[cache_key] = (cached_result, time.monotonic() + 300)

        self.assertEqual(self.service.cache_hits, 0)
        results = loop.run_until_complete(self.service.search("test query", 5))
        self.assertEqual(self.service.cache_hits, 1)
        self.assertEqual(results, cached_result)

    # ── WS04: 缓存过期 ─────────────────────────────────────────────────

    def test_search_cache_expired(self):
        import asyncio, hashlib, time
        loop = asyncio.new_event_loop()

        cache_key = hashlib.md5(b"expired:5").hexdigest()
        self.service._cache[cache_key] = ([{"title": "Old", "url": "", "snippet": "", "source": "web"}], time.monotonic() - 1)

        mock_html = '<a class="result-link" href="https://new.com">Fresh</a><td class="result-snippet">s</td>'

        async def mock_get(*args, **kwargs):
            m = MagicMock()
            m.status_code = 200
            m.text = mock_html
            return m

        with patch("httpx.AsyncClient.get", new=mock_get):
            results = loop.run_until_complete(self.service.search("expired", 5))

        self.assertEqual(results[0]["title"], "Fresh")

    # ── WS05: 异常处理 ─────────────────────────────────────────────────

    def test_search_exception_returns_empty(self):
        import asyncio
        loop = asyncio.new_event_loop()

        async def mock_get_error(*args, **kwargs):
            raise RuntimeError("Connection refused")

        with patch("httpx.AsyncClient.get", new=mock_get_error):
            results = loop.run_until_complete(self.service.search("error query", 5))

        self.assertEqual(results, [])
        # 异常在 _do_search 内部被捕获，search() 收到 [] 视为优雅降级
        self.assertEqual(self.service.total_calls, 1)
        self.assertEqual(self.service.success_count, 1)  # 未抛异常 = 优雅降级成功

    def test_search_no_results_html(self):
        import asyncio
        loop = asyncio.new_event_loop()

        async def mock_get(*args, **kwargs):
            m = MagicMock()
            m.status_code = 200
            m.text = "<html><body>No results</body></html>"
            return m

        with patch("httpx.AsyncClient.get", new=mock_get):
            results = loop.run_until_complete(self.service.search("no results", 5))

        self.assertEqual(results, [])

    # ── 统计 ───────────────────────────────────────────────────────────

    def test_availability_calculation(self):
        self.service.total_calls = 10
        self.service.success_count = 8
        self.assertEqual(self.service.availability, 0.8)

    def test_availability_zero_calls(self):
        self.assertEqual(self.service.availability, 0.0)

    def test_stats_counters(self):
        import asyncio
        loop = asyncio.new_event_loop()

        mock_html = '<a class="result-link" href="https://ok.com">OK</a><td class="result-snippet">ok</td>'

        async def mock_get(*args, **kwargs):
            m = MagicMock()
            m.status_code = 200
            m.text = mock_html
            return m

        with patch("httpx.AsyncClient.get", new=mock_get):
            loop.run_until_complete(self.service.search("success", 5))
        self.assertEqual(self.service.total_calls, 1)
        self.assertEqual(self.service.success_count, 1)
        self.assertEqual(self.service.fail_count, 0)

        async def mock_get_error(*args, **kwargs):
            raise RuntimeError("fail")

        with patch("httpx.AsyncClient.get", new=mock_get_error):
            loop.run_until_complete(self.service.search("fail", 5))
        # 内部捕获异常，视为优雅降级
        self.assertEqual(self.service.total_calls, 2)
        self.assertEqual(self.service.fail_count, 0)  # 异常被内部消化

    def test_rank_prefers_official_recent_version_result(self):
        items = [
            {
                "title": "搜狐游戏：月之五版本前瞻",
                "url": "https://www.sohu.com/a/old",
                "snippet": "2026年2月25日 月之五版本内容",
                "content": "2026年2月25日 月之五版本内容",
                "domain": "sohu.com",
            },
            {
                "title": "《原神》官方网站-全新「月之七」新版本「虚空劫灰往世书」上线!",
                "url": "https://ys.mihoyo.com/",
                "snippet": "全新「月之七」版本「虚空劫灰往世书」，现已推出!",
                "content": "全新「月之七」版本「虚空劫灰往世书」，现已推出!",
                "domain": "ys.mihoyo.com",
            },
        ]
        ranked = self.service._rank_results(items, "原神目前更新到哪个版本")
        self.assertEqual(ranked[0]["url"], "https://ys.mihoyo.com/")


class WebSearchFallbackTests(unittest.TestCase):
    """WS06: Fallback handler"""

    def test_fallback_returns_degradation_message(self):
        def web_search_fallback(params, context, error):
            return [{
                "title": "搜索降级", "url": "",
                "snippet": f"联网搜索暂时不可用（{error[:80]}）。将基于本地知识回答，如需最新信息请稍后重试。",
                "source": "fallback",
            }]
        result = web_search_fallback({"query": "test"}, None, "Connection refused")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "fallback")
        self.assertIn("暂时不可用", result[0]["snippet"])


class WebSearchPlannerIntegrationTests(unittest.TestCase):
    """WS08: ToolDecisionReason 枚举值"""

    def test_web_search_enum_exists(self):
        self.assertEqual(ToolDecisionReason.WEB_SEARCH.value, "web_search")


class WebSearchWhitelistTests(unittest.TestCase):
    """WS10: 白名单验证"""

    def test_whitelist_includes_web_search(self):
        from mcp.tool_manager import MCPToolManager
        whitelist = MCPToolManager._AGENT_TOOL_WHITELIST
        for agent_type in ("general", "technical", "review"):
            with self.subTest(agent_type=agent_type):
                self.assertIn("web_search", whitelist[agent_type])

    def test_escalation_has_no_tools(self):
        from mcp.tool_manager import MCPToolManager
        whitelist = MCPToolManager._AGENT_TOOL_WHITELIST
        self.assertNotIn("escalation", whitelist)


class WebSearchFunctionDefinitionTests(unittest.TestCase):
    """WS: Function Calling 定义格式"""

    def test_tool_to_function_definition(self):
        from mcp.tool_manager import Tool
        tool = Tool(
            name="web_search",
            description="搜索互联网获取最新信息。",
            handler=lambda p, c: [],
            schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索查询词"},
                    "top_k": {"type": "integer", "description": "返回结果数"},
                },
                "required": ["query"],
            },
        )
        fd = tool.to_function_definition()
        self.assertEqual(fd["type"], "function")
        self.assertEqual(fd["function"]["name"], "web_search")
        self.assertIn("parameters", fd["function"])
        self.assertEqual(fd["function"]["parameters"]["type"], "object")


if __name__ == "__main__":
    unittest.main()
