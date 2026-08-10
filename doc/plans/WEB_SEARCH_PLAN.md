# DocFlow 联网搜索 — 实施方案

日期：2026-06-10

> 文档定位：联网搜索（R-WS01/02/03/04/05）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `WEB_SEARCH_REQUIREMENT.md`。
> 前置依赖：无。联网搜索是纯增量功能，不修改现有模块的核心逻辑。

---

## 1. 实施总览

```text
Phase 1（P0）：R-WS01 + R-WS02 + R-WS03 — DuckDuckGo 免费搜索闭环
  ├─ 1.1 mcp/web_search.py 新建  — WebSearchService 核心模块
  ├─ 1.2 api/main.py 注册        — 工具注册 + lifespan 初始化
  ├─ 1.3 Agent 白名单 + 规划器     — 路由集成 + 关键词触发
  └─ 1.4 可靠性策略               — 超时/熔断/缓存/降级

Phase 2（P1，后续）：R-WS04 + R-WS05 — 多后端 + 质量增强
  ├─ 2.1 多后端架构               — Tavily/Serper 后端接入
  └─ 2.2 前端溯源                 — sources 面板 web 标识
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

---

## 3. Phase 1（P0）：DuckDuckGo 免费搜索闭环

### 3.1 架构设计

**目标**：新增一个 `web_search` MCP 工具，走与 `doc_search` / `knowledge_search` 完全相同的调用路径，零架构侵入。

```text
用户: "DeepSeek V4 最新支持什么功能？"
  ↓
ExecutionRouter.route()  →  boundedReAct
  ↓
BaseAgent ReAct 循环 ──────────────────────────────────────
  ├─ Thought: 用户询问 DeepSeek V4 最新功能，
  │            我的训练数据不包含最新信息，需要搜索互联网
  │
  ├─ Action: function_call(web_search, {query: "DeepSeek V4 new features 2026"})
  │    → MCPToolManager.call("web_search", params)
  │    → WebSearchService.search(query="DeepSeek V4...", top_k=5)
  │    → duckduckgo_search.DDGS().text(keywords="DeepSeek V4...", max_results=5)
  │    → [{"title": "...", "url": "...", "snippet": "..."}, ...]
  │
  ├─ Observation: 获取到 5 条搜索结果，包含官方博客和技术文章...
  │
  ├─ Thought: 搜索结果提供了最新功能列表，我可以综合回答
  │
  └─ Final Answer: DeepSeek V4 最新支持的功能包括...
       (附 sources: [web] DeepSeek Blog, [web] TechCrunch...)
```

### 3.2 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/web_search.py` | **新建** | 🔴 核心：`WebSearchService` 类，封装 DuckDuckGo 搜索 |
| `api/main.py` | **修改** | 在 lifespan 中初始化 `WebSearchService` + 注册 `web_search` 工具（约 +40 行） |
| `mcp/tool_manager.py` | **修改** | 白名单增加 `web_search`（约 +3 行） |
| `agents/react_planner.py` | **修改** | 新增 `WEB_SEARCH_KEYWORDS` + `_needs_web_search()` + `ToolDecisionReason.WEB_SEARCH`（约 +20 行） |
| `requirements.txt` | **修改** | 新增 `duckduckgo-search>=5.0`（+1 行） |
| `.env.example` | **修改** | 新增 `WEB_SEARCH_ENABLED` 等可选配置（约 +5 行） |
| `tests/test_web_search.py` | **新建** | 单元测试：搜索正常/超时/空结果/降级/缓存 5 类场景 |

**不改动的文件**（零侵入）：
- `agents/base.py` — 不需要，ReAct 循环已支持任意 tool
- `agents/orchestrator.py` — 不需要，仅需 `GET /tools` 返回即可
- `mcp/document_skills.py` — 不相关
- `core/llm_client.py` — 不相关
- `mcp/tool_manager.py` 核心调用逻辑 — 不修改，只加白名单

### 3.3 详细技术方案

#### 3.3.1 `mcp/web_search.py` — WebSearchService

```python
"""
Web 搜索服务 — 为 DocFlow 提供联网搜索能力

首期后端: DuckDuckGo (免费, duckduckgo_search 库)
预留后端: Tavily, Serper (付费, 后续接入)

设计原则:
  1. 与 MCP 工具框架完全兼容
  2. 后端隔离 —— switch backend 不改 Agent 层
  3. 内置缓存 + 超时 + 熔断（复用 tool_manager 能力）
  4. 不抛未捕获异常 —— 失败返回降级结果
"""
import asyncio
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


@dataclass
class WebSearchResult:
    title: str
    url: str
    snippet: str
    source: str = "web"

    MAX_SNIPPET_LENGTH = 2000

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet[:self.MAX_SNIPPET_LENGTH],
            "source": self.source,
        }


class WebSearchService:
    """Web 搜索服务，首期 DuckDuckGo，预留多后端"""

    def __init__(self, timeout_s: float = 15.0, cache_ttl: float = 300.0):
        self._timeout = timeout_s
        self._cache_ttl = cache_ttl
        self._cache: Dict[str, tuple] = {}  # key → (results, expire_at)

        # 统计
        self.total_calls = 0
        self.success_count = 0
        self.fail_count = 0
        self.cache_hits = 0

    @property
    def availability(self) -> float:
        """可用率"""
        return self.success_count / max(self.total_calls, 1)

    async def search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """执行 Web 搜索（带缓存）"""
        if not query.strip():
            return []

        cache_key = hashlib.md5(f"{query}:{top_k}".encode()).hexdigest()
        if cache_key in self._cache:
            results, expire_at = self._cache[cache_key]
            if time.monotonic() < expire_at:
                self.cache_hits += 1
                return results
            del self._cache[cache_key]

        self.total_calls += 1

        try:
            results = await self._search_duckduckgo(query, top_k)
            self.success_count += 1
            self._cache[cache_key] = (results, time.monotonic() + self._cache_ttl)
            return results
        except Exception as e:
            self.fail_count += 1
            logger.warning(f"DuckDuckGo 搜索失败: {e}")
            return []  # 返回空列表，由 fallback handler 生成降级提示

    async def _search_duckduckgo(self, query: str, max_results: int) -> List[Dict]:
        """DuckDuckGo 搜索（同步库，用 asyncio.to_thread 包装，需 Python 3.9+）"""
        return await asyncio.to_thread(self._ddg_sync_search, query, max_results)

    def _ddg_sync_search(self, query: str, max_results: int) -> List[Dict[str, Any]]:
        from duckduckgo_search import DDGS

        results = []
        with DDGS(timeout=int(self._timeout)) as ddgs:
            for item in ddgs.text(keywords=query, max_results=max_results):
                results.append(WebSearchResult(
                    title=item.get("title", ""),
                    url=item.get("href", ""),
                    snippet=item.get("body", ""),
                ).to_dict())
        return results
```

#### 3.3.2 `api/main.py` — 工具注册

在 `api/main.py` 的 lifespan 中，在现有 `knowledge_search` 注册之后插入：

```python
# ── Web 搜索 ─────────────────────────────────────────────────────────
from mcp.web_search import WebSearchService

if os.getenv("WEB_SEARCH_ENABLED", "true").lower() in ("1", "true", "yes"):
    _web_search_service = WebSearchService(
        timeout_s=float(os.getenv("WEB_SEARCH_TIMEOUT", "15")),
        cache_ttl=float(os.getenv("WEB_SEARCH_CACHE_TTL", "300")),
    )

    async def web_search_handler(params: Dict[str, Any], context: Any) -> List[Dict]:
        query = str(params.get("query", "")).strip()
        top_k = max(1, min(int(params.get("top_k", 5)), 8))  # clamp [1, 8]
        return await _web_search_service.search(query=query, top_k=top_k)

    def web_search_fallback(params: Dict, context: Any, error: str) -> List[Dict]:
        query = params.get("query", "")
        return [{
            "title": "搜索降级",
            "url": "",
            "snippet": (
                f"联网搜索暂时不可用（{error[:80]}）。"
                "将基于本地知识回答，如需最新信息请稍后重试。"
            ),
            "source": "fallback",
        }]

    _tool_manager.register(Tool(
        name="web_search",
        description=(
            "搜索互联网获取最新信息。适用于：实时新闻、最新动态、"
            "外部参考资料、行业标准、以及任何超出 LLM 训练数据时效范围的问题。"
        ),
        category="search",
        tags=["web", "search", "internet", "external"],
        handler=web_search_handler,
        schema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜索查询词，应包含核心关键词",
                },
                "top_k": {
                    "type": "integer",
                    "description": "返回结果数，默认 5，最大 8",
                },
            },
            "required": ["query"],
        },
        output_schema={"type": "array"},
        cache_ttl=300.0,
        timeout_s=15.0,
        supports_rerank=False,
        fallback=web_search_fallback,
    ))
else:
    logger.info("联网搜索已禁用（WEB_SEARCH_ENABLED=%s），跳过 web_search 工具注册",
                os.getenv("WEB_SEARCH_ENABLED"))
```

> **缓存策略说明**：缓存有两层——`WebSearchService._cache`（服务层，命中时跳过 DDGS 调用但不计入 `total_calls`）和 `MCPToolManager` 的 Tool 级缓存（框架层，命中时跳过整个 handler）。两层 TTL 均为 300s。服务层缓存的目的是让 `WebSearchService` 独立可测试，不依赖 MCPToolManager。实际运行时框架层缓存先命中，服务层缓存作为兜底。

#### 3.3.3 `mcp/tool_manager.py` — 白名单更新

```python
_AGENT_TOOL_WHITELIST: Dict[str, set] = {
    "general":   {"doc_search", "doc_summarize", "doc_keywords",
                  "knowledge_search", "agent_memory_search", "web_search"},
    "technical": {"doc_search", "doc_summarize", "doc_keywords",
                  "knowledge_search", "web_search"},
    "review":    {"doc_search", "doc_proofread", "knowledge_search",
                  "web_search"},
}
```

#### 3.3.4 `agents/react_planner.py` — 关键词触发

在 `ReActToolPlanner` 类中新增：

```python
# ── 联网搜索触发关键词 ──────────────────────────────────────────────
WEB_SEARCH_KEYWORDS = {
    "搜索", "查一下", "网上", "最新", "新闻", "最近", "今年", "当前",
    "实时", "今天", "本周", "这个月", "去年", "2025", "2026",
    "search", "latest", "current", "news", "recent",
}

FACT_CHECK_PATTERNS = {
    "是真的吗", "对吗", "是否正确", "有没有", "是否存在",
    "is it true", "correct", "fact check",
}

def _needs_web_search(self, message: str) -> bool:
    lower = message.lower()
    if any(kw in lower for kw in self.WEB_SEARCH_KEYWORDS):
        return True
    if any(p in lower for p in self.FACT_CHECK_PATTERNS):
        return True
    return False
```

并在 `plan()` 方法中，在 memory search 之后、doc_search 之前插入：

```python
# 联网搜索（优先于文档搜索，因为时效性问题不应先搜本地文档）
if self._needs_web_search(msg):
    self._append_if_available(decisions, tools, ToolDecision(
        tool_name="web_search",
        params={"query": msg, "top_k": top_k},
        reason=ToolDecisionReason.WEB_SEARCH,
        priority=15,
    ))
```

在 `ToolDecisionReason` 枚举中新增：

```python
WEB_SEARCH = "web_search"
```

#### 3.3.5 `.env.example` — 环境变量

```env
# ── Web 搜索 ────────────────────────────────────────────────────────
# DuckDuckGo 免费搜索（无需 API Key，默认启用）
WEB_SEARCH_ENABLED=true
WEB_SEARCH_TIMEOUT=15
WEB_SEARCH_CACHE_TTL=300

# 付费后端（可选，配置后自动启用，优先级高于 DuckDuckGo）
# TAVILY_API_KEY=tvly-xxxxxxxxxxxxxxxxxxxxxxxx
# SERPER_API_KEY=xxxxxxxxxxxxxxxxxxxxxxxx
```

### 3.4 降级链路设计

```text
用户查询
  ↓
LLM/Planner 判断 → 需要 web_search
  ↓
MCPToolManager.call("web_search")
  ├─ 缓存命中？ → 直接返回 ✅
  ├─ 熔断器 OPEN？ → fallback handler → 降级提示 ⚠️
  ├─ DuckDuckGo 正常？ → 返回搜索结果 ✅
  ├─ DuckDuckGo 超时(15s)？ → CircuitBreaker 记录失败
  │    └─ 连续 5 次失败？ → 熔断器 OPEN
  └─ 最终 fallback → 降级提示 ⚠️
       → Agent 收到 observation，基于本地知识继续回答
```

熔断逻辑**完全复用** `MCPToolManager` 中已有的 `CircuitBreaker`——每个 Tool 实例自带 `breaker` 字段，无需额外开发。

---

## 4. 测试策略

### 4.1 单元测试（`tests/test_web_search.py`）

| 编号 | 场景 | 输入 | 预期 |
|---|---|---|---|
| WS01 | 正常搜索 | `query="Python 3.13"` | 返回 1-5 条结果，每条含 title/url/snippet |
| WS02 | 空查询 | `query=""` | 返回空列表 `[]` |
| WS03 | 缓存命中 | 同一 query 调用 2 次 | 第 2 次 `cache_hits += 1`，结果相同 |
| WS04 | 缓存过期 | 修改 `_cache_ttl=0` 后重新调用 | 不走缓存，重新搜索 |
| WS05 | 网络超时 | Mock DDGS 抛出 Timeout | 返回空列表，`fail_count += 1` |
| WS06 | 服务不可用 | Mock DDGS 抛出异常 | 返回空列表，不抛未捕获异常 |
| WS07 | 工具注册 | `GET /tools` | 返回列表包含 `web_search`（name/description/schema） |
| WS08 | Fallback 触发 | `web_search_fallback(params, ctx, "test error")` | 返回含降级提示的单元素列表 |
| WS09 | 白名单验证 | 检查 `_AGENT_TOOL_WHITELIST["general"]` | 包含 `"web_search"` |
| WS10 | Function Definition | `Tool.to_function_definition()` | 输出合法的 `{"type":"function","function":{...}}` |

### 4.2 集成测试

| 编号 | 场景 | 验证点 |
|---|---|---|
| WI01 | `/documents/chat` 问时效性问题 | Agent 调用 web_search，sources 含 web 来源 |
| WI02 | `/documents/chat` 问文档内部问题 | Agent 不调用 web_search（走 doc_search） |
| WI03 | DuckDuckGo 实际不可用 | 回答正常生成（降级），不报 500 |
| WI04 | 连续 5 次失败后 | 熔断器打开，不再调用搜索 |
| WI05 | 熔断恢复 60s 后 | 熔断器 HALF_OPEN → 探测成功 → CLOSED |

---

## 5. 依赖清单

| 依赖 | 版本 | 用途 | 备注 |
|---|---|---|---|
| `duckduckgo-search` | `>=5.0` | DuckDuckGo 搜索 | 新增 pip 依赖（注意：v6.0+ 包名为 `duckduckgo_search`，import 时使用下划线） |
| `httpx` | `>=0.28.1` | HTTP 客户端 | 已有（Phase 2 多后端时使用） |
| `asyncio` | 标准库 | 同步→异步包装 | 已有 |

---

## 6. 风险与缓解

| 风险 | 等级 | 缓解措施 |
|---|---|---|
| DuckDuckGo 限流或屏蔽 | 中 | 熔断器 + 缓存 TTL；后续可切换 Tavily 付费 |
| `duckduckgo_search` 库 API 变动 | 低 | 锁定主版本号 `>=5.0`；搜索逻辑封装在 `_ddg_sync_search` 中 |
| 搜索结果质量低（中文内容少） | 中 | 首期接受；后续换 Serper（Google 中文搜索） |
| 免费服务响应慢 | 低 | 15s 超时 + 异步不阻塞 |

---

## 7. 验收检查清单

```text
Phase 1（P0）完成标准：
□ python -m pytest tests/test_web_search.py -v          # 全部 PASS
□ python -m pytest                                       # 现有全部回归 + 新增
□ python -m compileall api agents mcp core               # 语法通过
□ GET /tools 返回包含 web_search
□ /documents/chat 问"最近AI新闻" → response 不包含"知识截止"
□ /documents/chat 问"文档第3章讲了什么" → 不触发 web_search
□ 断开网络后 /documents/chat → 正常降级，不 500
```

---

## 8. 文档联动（实施后）

Phase 1 完成后需同步更新以下文档：

| 文档 | 更新内容 |
|---|---|
| `doc/IMPLEMENTATION_TRACKER.md` | §2.1 当前路线新增 `WS-P0 联网搜索 Phase 1`；§3 已验证能力新增 web_search 条目；§4 下一步执行顺序新增行 |
| `doc/requirements/WEB_SEARCH_REQUIREMENT.md` | 勾选 R-WS01/02/03 的验收标准 `[x]` |
| `README.md` | 核心能力表新增「联网搜索」行 |
