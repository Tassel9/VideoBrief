"""
Web 搜索服务 — 为 DocFlow 提供联网搜索能力

后端: DuckDuckGo Lite (HTML 解析, 无需第三方搜索库)
      降级: DuckDuckGo HTML

设计原则:
  1. 零额外依赖 —— 仅用 httpx（已有）+ 标准库 HTMLParser
  2. 支持 HTTP/SOCKS5 代理
  3. 内置缓存 + 超时控制
  4. 不抛未捕获异常
"""
import asyncio
import hashlib
import html
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List
from urllib.parse import parse_qs, unquote, urlparse

import httpx

logger = logging.getLogger(__name__)


_OFFICIAL_DOMAIN_WEIGHTS = {
    "ys.mihoyo.com": 120,
    "genshin.hoyoverse.com": 120,
    "www.hoyoverse.com": 90,
    "hoyoverse.com": 90,
    "www.miyoushe.com": 80,
    "miyoushe.com": 80,
    "www.hoyolab.com": 70,
    "hoyolab.com": 70,
}

_LOW_AUTHORITY_DOMAIN_WEIGHTS = {
    "www.sohu.com": -35,
    "sohu.com": -35,
    "baijiahao.baidu.com": -35,
}


@dataclass
class WebSearchResult:
    """标准化搜索结果"""
    title: str
    url: str
    snippet: str
    source: str = "web"

    MAX_SNIPPET_LENGTH = 2000

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": _normalize_url(self.url),
            "snippet": self.snippet[:self.MAX_SNIPPET_LENGTH],
            "content": self.snippet[:self.MAX_SNIPPET_LENGTH],
            "source": self.source,
            "source_type": "web_search",
        }


class _DDGLiteParser(HTMLParser):
    """解析 DuckDuckGo Lite 搜索结果页面"""

    def __init__(self):
        super().__init__()
        self.results: List[Dict[str, str]] = []
        self._current: Dict[str, str] = {}
        self._in_link = False
        self._in_snippet = False
        self._pending_url = ""

    def handle_starttag(self, tag: str, attrs: List[tuple]):
        attrs_dict = dict(attrs)
        if tag == "a" and "result-link" in attrs_dict.get("class", ""):
            self._in_link = True
            self._current = {"title": "", "url": "", "snippet": ""}
            self._pending_url = attrs_dict.get("href", "")
        elif tag == "td" and "result-snippet" in attrs_dict.get("class", ""):
            self._in_snippet = True

    def handle_data(self, data: str):
        if self._in_link:
            self._current["title"] += data
        elif self._in_snippet:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str):
        if tag == "a" and self._in_link:
            self._in_link = False
            if self._pending_url:
                self._current["url"] = self._pending_url
                self._pending_url = ""
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            if self._current.get("title"):
                self.results.append(dict(self._current))
            self._current = {}


class _DDGHTMLParser(HTMLParser):
    """解析 DuckDuckGo HTML 搜索结果"""

    def __init__(self):
        super().__init__()
        self.results: List[Dict[str, str]] = []
        self._current: Dict[str, str] = {}
        self._in_link = False
        self._in_snippet = False
        self._snippet_tag = ""

    def handle_starttag(self, tag: str, attrs: List[tuple]):
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "")
        if tag == "a" and "result__a" in cls:
            self._append_current_if_ready()
            self._in_link = True
            self._current = {"title": "", "url": "", "snippet": ""}
            self._current["url"] = attrs_dict.get("href", "")
        elif "result__snippet" in cls:
            self._in_snippet = True
            self._snippet_tag = tag

    def handle_data(self, data: str):
        if self._in_link:
            self._current["title"] += data
        elif self._in_snippet:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str):
        if tag == "a" and self._in_link:
            self._in_link = False
        elif self._in_snippet and tag == self._snippet_tag:
            self._in_snippet = False
            self._snippet_tag = ""
            self._append_current_if_ready()

    def close(self):
        self._append_current_if_ready()
        super().close()

    def _append_current_if_ready(self) -> None:
        if self._current.get("title") and self._current.get("url"):
            self.results.append(dict(self._current))
        self._current = {}


class _BingHTMLParser(HTMLParser):
    """解析 Bing HTML 搜索结果，作为 DuckDuckGo 不稳定时的兜底。"""

    def __init__(self):
        super().__init__()
        self.results: List[Dict[str, str]] = []
        self._current: Dict[str, str] = {}
        self._in_result = False
        self._in_link = False
        self._in_snippet = False
        self._snippet_tag = ""

    def handle_starttag(self, tag: str, attrs: List[tuple]):
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "")
        if tag == "li" and "b_algo" in cls:
            self._append_current_if_ready()
            self._in_result = True
            self._current = {"title": "", "url": "", "snippet": ""}
            return

        if not self._in_result:
            return

        if tag == "a" and not self._current.get("url") and attrs_dict.get("href"):
            self._in_link = True
            self._current["url"] = attrs_dict.get("href", "")
        elif "b_caption" in cls or (tag == "p" and self._current.get("title")):
            self._in_snippet = True
            self._snippet_tag = tag

    def handle_data(self, data: str):
        if not self._in_result:
            return
        if self._in_link:
            self._current["title"] += data
        elif self._in_snippet:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str):
        if not self._in_result:
            return

        if tag == "a" and self._in_link:
            self._in_link = False

        if self._in_snippet and tag == self._snippet_tag:
            self._in_snippet = False
            self._snippet_tag = ""

        if tag == "li":
            self._append_current_if_ready()
            self._in_result = False

    def close(self):
        self._append_current_if_ready()
        super().close()

    def _append_current_if_ready(self) -> None:
        if self._current.get("title") and self._current.get("url"):
            self.results.append(dict(self._current))
        self._current = {}


class WebSearchService:
    """Web 搜索服务，DuckDuckGo Lite/HTML 零依赖方案"""

    def __init__(self, timeout_s: float = 15.0, cache_ttl: float = 300.0):
        self._timeout = timeout_s
        self._cache_ttl = cache_ttl
        self._proxy = os.getenv("WEB_SEARCH_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY") or None
        self._cache: Dict[str, tuple] = {}  # key → (results, expire_at)

        self.total_calls = 0
        self.success_count = 0
        self.fail_count = 0
        self.cache_hits = 0

        if self._proxy:
            logger.info("Web 搜索代理已配置: %s", self._proxy)

    @property
    def availability(self) -> float:
        return self.success_count / max(self.total_calls, 1)

    async def search(self, query: str, max_results: int = 5) -> List[Dict[str, Any]]:
        if not query.strip():
            return []

        cache_key = hashlib.md5(f"{query}:{max_results}".encode()).hexdigest()
        if cache_key in self._cache:
            results, expire_at = self._cache[cache_key]
            if time.monotonic() < expire_at:
                self.cache_hits += 1
                return results
            del self._cache[cache_key]

        self.total_calls += 1

        try:
            results = await self._do_search(query, max_results)
            self.success_count += 1
            if results:
                self._cache[cache_key] = (results, time.monotonic() + self._cache_ttl)
            return results
        except Exception as e:
            self.fail_count += 1
            logger.warning(f"Web 搜索失败: {e}")
            return []

    async def _do_search(self, query: str, max_results: int) -> List[Dict[str, Any]]:
        """先试 DuckDuckGo Lite，再降级到 DuckDuckGo HTML 和 Bing。"""
        client_kwargs: Dict[str, Any] = {"timeout": self._timeout}
        if self._proxy:
            client_kwargs["proxy"] = self._proxy

        results = await self._search_variants(client_kwargs, query, max_results)
        if results:
            return results

        if self._proxy and os.getenv("WEB_SEARCH_DIRECT_FALLBACK", "true").lower() in ("1", "true", "yes"):
            direct_timeout = min(self._timeout, float(os.getenv("WEB_SEARCH_DIRECT_FALLBACK_TIMEOUT", "12")))
            logger.info("Web 搜索代理无结果，尝试直连降级")
            results = await self._search_variants({"timeout": direct_timeout}, query, max_results)
            if results:
                return results

        return []

    async def _search_variants(
        self,
        client_kwargs: Dict[str, Any],
        query: str,
        max_results: int,
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        seen_urls = set()
        variants = self._query_variants(query)
        per_variant_limit = max(max_results, 4)

        for variant in variants:
            results = await self._search_with_client(client_kwargs, variant, per_variant_limit)
            for item in results:
                url = str(item.get("url") or "")
                key = url or f"{item.get('title')}::{item.get('snippet')}"
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                item["query_variant"] = variant
                collected.append(item)

            if len(collected) >= max_results * 3 and self._has_high_authority_result(collected):
                break

        return self._rank_results(collected, query)[:max_results]

    async def _search_with_client(
        self,
        client_kwargs: Dict[str, Any],
        query: str,
        max_results: int,
    ) -> List[Dict[str, Any]]:
        client_kwargs = {**client_kwargs, "follow_redirects": True}

        # 方式 1: DuckDuckGo Lite（轻量，低限流）
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(
                    "https://lite.duckduckgo.com/lite/",
                    params={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; DocFlow/2.1)"},
                )
                if resp.status_code == 200:
                    parser = _DDGLiteParser()
                    parser.feed(resp.text)
                    parser.close()
                    if parser.results:
                        return self._format_results(parser.results, max_results)
        except Exception as e:
            logger.debug(f"DDG Lite 搜索失败: {e}")

        # 方式 2: DuckDuckGo HTML（降级）
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(
                    "https://html.duckduckgo.com/html/",
                    params={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; DocFlow/2.1)"},
                )
                if resp.status_code == 200:
                    parser = _DDGHTMLParser()
                    parser.feed(resp.text)
                    parser.close()
                    if parser.results:
                        return self._format_results(parser.results, max_results)
        except Exception as e:
            logger.debug(f"DDG HTML 搜索失败: {e}")

        # 方式 3: Bing HTML（Docker/代理环境下 DuckDuckGo 偶发失败时兜底）
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(
                    "https://www.bing.com/search",
                    params={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; DocFlow/2.1)"},
                )
                if resp.status_code == 200:
                    parser = _BingHTMLParser()
                    parser.feed(resp.text)
                    parser.close()
                    if parser.results:
                        return self._format_results(parser.results, max_results)
        except Exception as e:
            logger.debug(f"Bing 搜索失败: {e}")

        return []

    def _format_results(self, raw: List[Dict[str, str]], max_results: int) -> List[Dict[str, Any]]:
        results = []
        for item in raw[:max_results]:
            snippet = re.sub(r"\s+", " ", (item.get("snippet") or "").strip())
            result = WebSearchResult(
                title=(item.get("title") or "").strip(),
                url=item.get("url", ""),
                snippet=snippet,
            ).to_dict()
            domain = _domain(result.get("url", ""))
            result["domain"] = domain
            result["source_authority"] = "official" if _domain_weight(domain) >= 80 else "web"
            results.append(result)
        return results

    @staticmethod
    def _query_variants(query: str) -> List[str]:
        clean = " ".join(str(query or "").split())
        current_year = datetime.now(timezone.utc).year
        variants = [clean]
        lower = clean.lower()
        recency_query = any(
            token in lower
            for token in ("最新", "当前", "目前", "版本", "更新到", "current", "latest", "version", str(current_year))
        )

        if recency_query and str(current_year) not in clean:
            variants.append(f"{clean} {current_year}")

        if "原神" in clean or "genshin" in lower:
            variants.extend([
                f"原神 官方 最新版本 更新说明 {current_year}",
                f"site:ys.mihoyo.com 原神 新版本 现已推出 {current_year}",
                f"site:genshin.hoyoverse.com Genshin Impact latest version update details {current_year}",
            ])

        result = []
        seen = set()
        for variant in variants:
            if variant and variant not in seen:
                seen.add(variant)
                result.append(variant)
        return result[:4]

    @staticmethod
    def _has_high_authority_result(items: List[Dict[str, Any]]) -> bool:
        return any(_domain_weight(str(item.get("domain") or _domain(str(item.get("url") or "")))) >= 80 for item in items)

    @classmethod
    def _rank_results(cls, items: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        def score(item: Dict[str, Any]) -> float:
            title = str(item.get("title") or "")
            snippet = str(item.get("snippet") or item.get("content") or "")
            url = str(item.get("url") or "")
            domain = str(item.get("domain") or _domain(url))
            haystack = f"{title} {snippet} {url}".lower()
            value = float(_domain_weight(domain))

            for token in _query_terms(query):
                if token and token.lower() in haystack:
                    value += 4

            if any(token in haystack for token in ("最新", "当前", "目前", "latest", "current", "现已推出", "update details")):
                value += 18
            if any(token in haystack for token in ("版本", "version", "更新说明", "update", "月之")):
                value += 18
            if any(token in haystack for token in ("活动汇总", "版本更新说明", "update details")):
                value += 10

            value += cls._date_score(f"{title} {snippet}")
            return value

        ranked = sorted(items, key=score, reverse=True)
        for item in ranked:
            item["rank_score"] = round(score(item), 2)
        return ranked

    @staticmethod
    def _date_score(text: str) -> float:
        now = datetime.now(timezone.utc).date()
        candidates = []
        patterns = (
            r"(20\d{2})[年/-](\d{1,2})[月/-](\d{1,2})",
            r"(20\d{2})\.(\d{1,2})\.(\d{1,2})",
        )
        for pattern in patterns:
            for year, month, day in re.findall(pattern, text):
                try:
                    candidates.append(datetime(int(year), int(month), int(day), tzinfo=timezone.utc).date())
                except ValueError:
                    continue
        if not candidates:
            if "last week" in text.lower() or "3 weeks ago" in text.lower() or "last month" in text.lower():
                return 24
            return 0

        best = 0.0
        for date_value in candidates:
            delta = (now - date_value).days
            if delta < -45:
                continue
            if delta < 0:
                best = max(best, 24)
            elif delta <= 30:
                best = max(best, 34)
            elif delta <= 90:
                best = max(best, 22)
            elif delta <= 180:
                best = max(best, 8)
            else:
                best = max(best, -8)
        return best


def _normalize_url(url: str) -> str:
    clean = html.unescape(str(url or "").strip())
    if clean.startswith("//"):
        clean = f"https:{clean}"
    parsed = urlparse(clean)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg", [""])[0]
        if uddg:
            return unquote(uddg)
    return clean


def _domain(url: str) -> str:
    parsed = urlparse(str(url or ""))
    return parsed.netloc.lower().removeprefix("www.")


def _domain_weight(domain: str) -> int:
    clean = str(domain or "").lower().removeprefix("www.")
    if clean in _OFFICIAL_DOMAIN_WEIGHTS:
        return _OFFICIAL_DOMAIN_WEIGHTS[clean]
    for suffix, weight in _OFFICIAL_DOMAIN_WEIGHTS.items():
        if clean.endswith(f".{suffix}") or clean == suffix:
            return weight
    if clean in _LOW_AUTHORITY_DOMAIN_WEIGHTS:
        return _LOW_AUTHORITY_DOMAIN_WEIGHTS[clean]
    for suffix, weight in _LOW_AUTHORITY_DOMAIN_WEIGHTS.items():
        if clean.endswith(f".{suffix}") or clean == suffix:
            return weight
    return 0


def _query_terms(query: str) -> List[str]:
    terms = re.findall(r"[\w\u4e00-\u9fff]{2,}", str(query or "").lower())
    stop = {"上网", "搜下", "搜一下", "帮我", "目前", "当前", "哪个", "版本", "写个", "文档", "说明", "latest", "current", "version"}
    return [term for term in terms if term not in stop][:8]
