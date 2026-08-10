# DocFlow 时效性联网搜索 - 执行计划

日期：2026-06-11
状态：待实现

> 对照需求：`../requirements/FRESH_WEB_SEARCH_REQUIREMENT.md`。
> 本计划用于把基础 `web_search` 升级为“时效性感知搜索”，重点解决过时结果、非权威来源、缺少来源时间证据和回答格式失控问题。
> 前置条件：基础联网搜索工具、per-request web search 开关、Agent 工具 trace 已可用。

---

## 总览

```text
Phase 0  基线与防回归
  FWS0-0  冻结 schema、时间标准和 feature flag 语义
  FWS0-1  建立“旧结果陷阱”评测用例
  FWS0-2  固化强时效回答格式契约测试

Phase 1  时效意图识别与查询扩展
  FWS1-0  迁移现有 web_search query/rank/date/domain 逻辑
  FWS1-1  FreshnessIntent / freshness_mode 分类
  FWS1-2  多 query 扩展与官方来源路由
  FWS1-3  与 web_search 开关和 trace 集成

Phase 2  候选页抓取与时间元数据提取
  FWS2-0  PageFetcher SSRF 与重定向安全边界
  FWS2-1  受限 PageFetcher
  FWS2-2  published_at / updated_at / canonical_url 提取
  FWS2-3  抓取失败降级与安全限制

Phase 3  排序、缓存与来源质量评分
  FWS3-0  统一 WebSearchService 与 ToolManager 分层缓存
  FWS3-1  FreshnessScorer
  FWS3-2  source_authority 配置
  FWS3-3  freshness-aware cache policy

Phase 4  跨来源验证与冲突检测
  FWS4-1  版本号、日期、价格等关键字段归一化
  FWS4-2  来源一致性判断
  FWS4-3  conflicts 结构化输出

Phase 5  回答契约与前端 trace
  FWS5-0  FreshAnswerFormatter 确定性输出模板
  FWS5-1  API 响应新增 freshness_report
  FWS5-2  Agent prompt 约束强时效回答格式
  FWS5-3  前端来源面板展示时间和冲突

Phase 6  provider 抽象与增强后端预留
  FWS6-1  SearchProvider 接口
  FWS6-2  HTMLSearchProvider / NewsProvider / OfficialSourceProvider
  FWS6-3  环境变量和配置化启停
```

---

## 实施前置补丁点

这些点必须在正式编码前落到任务拆分里，否则很容易出现“功能能跑但仍不可靠”的情况：

| 补丁点 | 必须解决的问题 | 落地位置 |
|---|---|---|
| Feature flag 语义 | `FRESH_WEB_SEARCH_ENABLED=false` 可作为灰度默认值，但 P0 验收必须显式启用 | FWS0-0、FWS6-3 |
| 统一 schema | `freshness_report`、来源证据、冲突报告、时间字段必须一套结构贯穿 API/trace/frontend | FWS0-0、FWS5-1 |
| 现有逻辑迁移 | 当前 `web_search.py` 已有 `_query_variants`、`_rank_results`、`_date_score`、域名权重，不能和新 scorer 并存 | FWS1-0、FWS3-1 |
| 分层缓存 | `WebSearchService` 内部缓存和 ToolManager 工具级缓存都要遵守 freshness TTL | FWS3-0、FWS3-3 |
| PageFetcher 安全 | 抓取网页前后都要做 URL/IP/重定向/响应体校验 | FWS2-0、FWS2-1 |
| 回答格式 | 强时效回答不能只靠 prompt，需要确定性 formatter | FWS5-0、FWS5-2 |
| 时间标准 | 内部统一 ISO 8601 UTC；前端展示本地时间；测试使用 frozen clock | FWS0-0、测试策略 |

---

## Phase 0：基线与防回归

**对应需求**：R-FWS07、R-FWS09、R-FWS11

### FWS0-0 冻结 schema、时间标准和 feature flag 语义

**目标**：先固定跨模块数据契约，避免后续 API、Agent、前端和测试各自定义字段。

**建议新增或落地位置**：

- `mcp/freshness.py`：如果保持单文件实现，放置 dataclass 和 helper。
- `mcp/freshness_contracts.py`：如果希望拆分清晰，单独放置结构体和枚举。

**必须定义的结构**：

```python
@dataclass
class FreshnessIntent:
    mode: Literal["none", "recent", "today", "latest_version", "price", "policy", "news"]
    window_seconds: int | None
    reason: str
    requires_official_source: bool = False

@dataclass
class SearchQueryVariant:
    query: str
    source_hint: Literal["general", "official", "news", "release", "price"]
    priority: int
    language: str | None = None

@dataclass
class FreshSourceEvidence:
    title: str
    url: str
    canonical_url: str | None
    source_domain: str
    snippet: str
    published_at: str | None
    updated_at: str | None
    retrieved_at: str
    metadata_confidence: Literal["high", "medium", "low", "none"]
    freshness_score: float
    authority_score: float
    relevance_score: float
    final_score: float

@dataclass
class FreshnessReport:
    searched_at: str
    freshness_mode: str
    freshness_window_seconds: int | None
    sources: list[FreshSourceEvidence]
    conflicts: list[dict]
    confidence: Literal["high", "medium", "low", "unknown"]
    warnings: list[str]
```

**时间标准**：

- 内部统一使用 ISO 8601 UTC，例如 `2026-06-11T08:30:00Z`。
- 未知时间用 `None/null`，不能用“未知”“无”等自然语言字符串。
- 前端可以转换成本地时区展示，但 trace 原始值保留 UTC。
- 测试用可注入 clock 或 frozen time。

**feature flag 语义**：

```env
# 生产灰度默认值可以为 false
FRESH_WEB_SEARCH_ENABLED=false

# P0 验收环境必须显式开启
WEB_SEARCH_ENABLED=true
FRESH_WEB_SEARCH_ENABLED=true
```

**验收点**：

- schema 在单元测试中可序列化为 dict/JSON。
- API、ToolTrace、前端 sources 面板和 Agent context 使用同一个 `FreshnessReport`。
- 关闭 `FRESH_WEB_SEARCH_ENABLED` 时走基础 `web_search`；开启后强时效问题进入 freshness pipeline。

### FWS0-1 建立“旧结果陷阱”评测用例

**目标**：先把本次暴露的问题固定成测试，避免后续只靠真实外网手工验证。

**建议测试文件**：

- `tests/test_fresh_web_search.py`

**核心用例**：

| 用例 | Mock 数据 | 预期 |
|---|---|---|
| 旧转载排在第一 | 搜索结果第 1 条是旧 Sohu 转载，第 2 条是官方新公告 | 官方新公告最终排序更高 |
| 无发布时间 | 来源只有 title/snippet，没有 `published_at/updated_at` | 不能作为“最新”强证据 |
| 多版本冲突 | 来源 A 说 v5.5，来源 B 说 v5.6 | 输出 conflicts，不强行单结论 |
| 热点新闻 | 旧新闻和 24 小时内新闻同时存在 | 新来源优先 |
| 关闭联网 | `web_search_enabled=false` | 不执行 freshness pipeline |

**验收命令**：

```powershell
python -m pytest tests/test_fresh_web_search.py -q
```

---

### FWS0-2 固化强时效回答格式契约

**目标**：避免模型输出残缺表格、过度分隔线和没有证据的“最新”断言。

**测试断言**：

- 强时效回答上下文必须包含 `searched_at`。
- 引用来源必须包含 URL 和来源时间字段；无法提取时标记 `time_unknown`。
- 没有时间证据时，回答中不得出现“已确认最新”“当前最新为”等确定性表述。
- 默认输出结构保持为“结论、依据、不确定性”，不强制长表格。
- 格式测试应覆盖 `FreshAnswerFormatter`，而不是只断言 prompt 内容。

---

## Phase 1：时效意图识别与查询扩展

**对应需求**：R-FWS01、R-FWS02、R-FWS12

### FWS1-0 迁移现有 web_search query/rank/date/domain 逻辑

**目标**：把当前 `mcp/web_search.py` 里的临时增强逻辑迁移到 freshness 模块，避免旧路径和新路径同时评分。

**当前需要迁移的逻辑**：

| 当前位置 | 迁移目标 |
|---|---|
| `_query_variants()` | `build_query_variants()`，输出 `SearchQueryVariant` |
| `_rank_results()` | `FreshnessScorer.score()` |
| `_date_score()` | `FreshnessScorer._score_recency()` |
| `_OFFICIAL_DOMAIN_WEIGHTS` | `SourceAuthorityConfig` |
| `_LOW_AUTHORITY_DOMAIN_WEIGHTS` | `SourceAuthorityConfig` |

**验收点**：

- `WebSearchService.search()` 不再直接持有实体特例、域名评分、日期评分。
- 旧的 `tests/test_web_search.py` 继续通过。
- 新增测试证明原神/版本号这类旧增强场景在迁移后仍能优先官方来源。
- 过渡期如需保留旧方法，必须标注 deprecated，并由 freshness pipeline 调用同一实现。

### FWS1-1 新增 FreshnessIntent

**建议新增文件**：

- `mcp/freshness.py`

**建议结构**：

```python
@dataclass
class FreshnessIntent:
    mode: Literal["none", "recent", "today", "latest_version", "price", "policy", "news"]
    window_seconds: int | None
    reason: str
    requires_official_source: bool = False
```

**实现要点**：

- 先用确定性规则识别中文/英文关键词。
- 不把所有“查询、介绍、解释”都识别为强时效。
- `latest_version`、`price`、`policy` 比普通 `recent` 更严格。
- 输出进入 ToolTrace 或等价 trace 字段。

---

### FWS1-2 查询扩展与官方来源路由

**建议新增结构**：

```python
@dataclass
class SearchQueryVariant:
    query: str
    source_hint: str
    priority: int
    language: str | None = None
```

**实现要点**：

- 对强时效问题加入当前年份和日期信息。
- 对版本类问题加入 `official`、`release`、`announcement`、`version` 等关键词。
- 对中文游戏、软件、模型、法规等实体预留官方域名映射。
- query 变体数量需要上限，避免一次对话触发过多搜索。

---

### FWS1-3 与基础 web_search 集成

**涉及文件**：

| 文件 | 改动 |
|---|---|
| `mcp/web_search.py` | 在搜索入口前调用 freshness classifier 和 query expander |
| `agents/react_planner.py` | 强时效 intent 命中时提高 `web_search` 优先级 |
| `agents/base.py` | 保证关闭联网时 freshness pipeline 不可绕过 |
| `api/main.py` | trace/context 中透传 `freshness_mode` |

**验收点**：

- `webSearchEnabled=false` 时不发起搜索。
- `webSearchEnabled=true` 且 query 强时效时，trace 能看到 freshness 识别结果和 query 变体。

---

## Phase 2：候选页抓取与时间元数据提取

**对应需求**：R-FWS03

### FWS2-0 PageFetcher SSRF 与重定向安全边界

**目标**：在引入页面抓取前先定义安全边界，避免因为抓取外部网页带来 SSRF 风险。

**必须实现的校验**：

| 校验点 | 要求 |
|---|---|
| URL scheme | 只允许 `http`、`https` |
| Host 校验 | 拒绝空 host、localhost、`.local`、明显内网主机 |
| DNS/IP 校验 | 解析后拒绝 private、loopback、link-local、multicast、reserved IP |
| 重定向校验 | 每次重定向后重新校验 URL 和解析 IP |
| 重定向次数 | 设置最大次数，例如 3 次 |
| Content-Type | 只接受 HTML/text/XML/JSON-LD 等可解析文本类型 |
| 响应大小 | 限制最大响应体，超过即中止 |
| 压缩响应 | 按解压后大小计入限制 |

**测试要求**：

- mock `http://127.0.0.1`、`http://localhost`、`http://10.0.0.1` 必须拒绝。
- mock 外网 URL 302 到内网地址必须拒绝。
- mock 超大响应体必须中止且不影响主回答。

---

### FWS2-1 受限 PageFetcher

**建议新增文件**：

- `mcp/page_fetcher.py`

**安全限制**：

- 单页面超时：5-8 秒。
- 最大响应体：1-2 MB。
- 只抓取 `http/https`。
- 拒绝内网地址、localhost、file URL。
- DNS 解析后和重定向后都必须重复执行安全校验。
- 最大重定向次数不超过 3 次。
- 只解析允许的文本类 Content-Type。
- 设置稳定 User-Agent。
- 失败返回结构化错误，不抛到 `/documents/chat`。

---

### FWS2-2 时间元数据提取

**提取顺序**：

1. JSON-LD：`datePublished`、`dateModified`。
2. OpenGraph / article meta：`article:published_time`、`article:modified_time`。
3. HTML：`<time datetime>`。
4. URL 日期：`/2026/06/11/`、`2026-06-11`。
5. 正文日期模式：仅作为弱证据。

**返回字段**：

```python
{
    "title": "...",
    "url": "...",
    "canonical_url": "...",
    "source_domain": "...",
    "published_at": "...",
    "updated_at": "...",
    "retrieved_at": "...",
    "metadata_confidence": "high|medium|low|none",
}
```

---

### FWS2-3 抓取降级策略

**要求**：

- 页面抓取失败时保留原始搜索结果，但标记 `fetch_status=failed`。
- 无时间元数据时，`metadata_confidence=none`。
- 不能因为单个站点抓取失败终止全部搜索。

---

## Phase 3：排序、缓存与来源质量评分

**对应需求**：R-FWS04、R-FWS06

### FWS3-0 统一 WebSearchService 与 ToolManager 分层缓存

**目标**：确保 freshness TTL 不被旧缓存层绕过。当前 `WebSearchService` 内部已有 `query:max_results` 缓存，ToolManager 也可能对工具调用做 TTL 缓存，两层必须统一策略。

**改造要求**：

- 缓存 key 至少包含：`freshness_mode`、query variant、语言、provider、top_k。
- `today/news/price` 类查询不得被 ToolManager 长 TTL 缓存。
- 空结果、抓取失败、fallback 降级结果不写入长期缓存。
- trace 中记录 `cache_layer`、`cache_hit`、`cache_ttl`、`cache_reason`。
- 如果 `FRESH_WEB_SEARCH_ENABLED=false`，沿用基础 `web_search` 缓存策略；开启后使用 freshness cache policy。

**验收测试**：

- 同一 query 在 `none` 和 `latest_version` 下生成不同 cache key。
- `today` 查询不命中 300 秒旧缓存。
- ToolManager 缓存和 `WebSearchService` 缓存不会产生互相矛盾的 TTL。

---

### FWS3-1 FreshnessScorer

**建议新增文件**：

- `mcp/fresh_search.py` 或继续放入 `mcp/freshness.py`

**评分维度**：

| 分数 | 说明 |
|---|---|
| `freshness_score` | 来源时间是否落入 freshness window |
| `authority_score` | 官方、权威新闻、普通媒体、论坛、聚合站 |
| `relevance_score` | 标题、摘要、正文与问题的匹配程度 |
| `exactness_score` | 是否包含版本号、日期、价格等关键字段 |
| `final_score` | 综合排序分 |

---

### FWS3-2 source_authority 配置

**配置建议**：

- 先用内置默认配置。
- 后续可迁移到 YAML 或环境变量。
- 官方域名配置必须可扩展，不应硬编码到 prompt。

**初始分类**：

| 类型 | 示例 | 权重 |
|---|---|---|
| official | 官网、官方公告、GitHub Releases、监管机构 | 高 |
| primary_news | 主流新闻源、行业媒体 | 中高 |
| community | 论坛、Wiki、社区整理 | 中 |
| aggregator | 聚合站、转载站、SEO 页面 | 低 |
| unknown | 未分类 | 默认低中 |

---

### FWS3-3 时效性感知缓存

**缓存策略建议**：

| `freshness_mode` | TTL 建议 |
|---|---|
| `today` | 0-60 秒 |
| `news` | 60-300 秒 |
| `price` | 0-60 秒 |
| `latest_version` | 300-900 秒 |
| `recent` | 300-1800 秒 |
| `none` | 沿用基础 web_search TTL |

**注意**：

- 空结果、异常结果、降级结果不做长期缓存。
- 缓存 key 包含 query 变体和 `freshness_mode`。
- ToolManager 工具级 `cache_ttl` 必须能按 freshness 动态调整或对强时效查询禁用。
- 旧的 `query:max_results` 缓存 key 需要迁移，不能继续作为强时效查询的唯一 key。

---

## Phase 4：跨来源验证与冲突检测

**对应需求**：R-FWS05

### FWS4-1 关键字段归一化

**首期字段**：

- 版本号：`v5.5`、`5.5`、`version 5.5`。
- 日期：发布日期、更新时间、维护时间、政策生效日。
- 价格/汇率：数值、币种、时间。
- 状态：已发布、预告、测试服、传闻、维护中。

---

### FWS4-2 来源一致性判断

**规则**：

- 官方来源一票权重高，但仍需保留检索时间和来源时间。
- 两个以上高质量来源一致时，提升置信。
- 只有转载或社区来源时，不输出高置信“最新”结论。

---

### FWS4-3 conflicts 输出

**建议结构**：

```python
{
    "field": "version",
    "values": [
        {"value": "5.5", "source": "example.com", "published_at": "..."},
        {"value": "5.6", "source": "official.example", "published_at": "..."}
    ],
    "resolution": "official_preferred|unresolved|newer_source_preferred"
}
```

---

## Phase 5：回答契约与前端 trace

**对应需求**：R-FWS07、R-FWS08

### FWS5-0 FreshAnswerFormatter 确定性输出模板

**目标**：解决“格式看着很奇怪”的问题。强时效回答必须先由后端构造稳定上下文和推荐模板，再让模型生成自然语言；对低置信、冲突、无时间证据场景必须有确定性降级文案。

**建议新增位置**：

- `agents/fresh_answer_formatter.py`，或放入现有 answer formatting 模块。

**默认模板**：

```text
结论：...

依据：
- 来源 1：标题，来源域名，发布时间/更新时间，URL
- 来源 2：...

不确定性：
- 无法确认最新 / 来源冲突 / 时间证据缺失 / 仅有单一非官方来源
```

**规则**：

- formatter 接收 `FreshnessReport`，不直接重新解析网页。
- 有 `conflicts` 时必须输出冲突段。
- `metadata_confidence=none` 时不得输出“已确认最新”。
- 默认不用 Markdown 表格，除非用户明确要求。

---

### FWS5-1 API 响应新增 freshness_report

**涉及文件**：

| 文件 | 改动 |
|---|---|
| `api/main.py` | 在 chat 响应或 trace 中透传 freshness report |
| `agents/base.py` | 将 freshness report 注入模型上下文 |
| `mcp/web_search.py` | 返回结构化 freshness report |

**建议字段**：

```python
{
    "searched_at": "...",
    "freshness_mode": "latest_version",
    "freshness_window_seconds": 7776000,
    "sources": [...],
    "conflicts": [...],
    "confidence": "high|medium|low|unknown",
    "warnings": [...]
}
```

---

### FWS5-2 Agent prompt 约束

**规则**：

- 对强时效问题，先给简短结论。
- 必须说明来源时间和检索时间。
- 缺时间证据时，必须说“无法确认是否为最新”。
- 有冲突时，必须列出冲突，不得强行合并。
- 禁止生成破损 Markdown 表格；除非用户明确要求表格。
- prompt 只约束语气和引用方式；结构化降级、冲突展示和默认布局由 `FreshAnswerFormatter` 保障。

---

### FWS5-3 前端 trace 展示

**涉及文件**：

| 文件 | 改动 |
|---|---|
| `frontend/src/App.tsx` | 来源面板显示 freshness 信息 |
| `frontend/src/index.css` | 为来源时间、冲突提示和置信状态增加样式 |

**展示字段**：

- `searched_at`
- `source_domain`
- `published_at`
- `updated_at`
- `authority_score`
- `freshness_score`
- `conflicts`

---

## Phase 6：provider 抽象与增强后端预留

**对应需求**：R-FWS10

### FWS6-1 SearchProvider 接口

**建议结构**：

```python
class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, *, top_k: int, freshness: FreshnessIntent) -> list[SearchCandidate]:
        ...
```

---

### FWS6-2 Provider 实现顺序

| Provider | 说明 | 优先级 |
|---|---|---|
| `HTMLSearchProvider` | 当前免费搜索能力 | P0 |
| `OfficialSourceProvider` | 配置化官方域名定向搜索 | P1 |
| `NewsProvider` | 新闻/热点源，后续可接 Bing News/Tavily/Serper | P2 |
| `RSSProvider` | 官方 RSS、Release feed | P2 |

---

### FWS6-3 配置化启停

**建议环境变量**：

```env
# 灰度默认：未完成验收前保持关闭
FRESH_WEB_SEARCH_ENABLED=false
FRESH_WEB_SEARCH_FETCH_PAGES=true
FRESH_WEB_SEARCH_MAX_FETCH=5
FRESH_WEB_SEARCH_TIMEOUT=8
FRESH_WEB_SEARCH_PROVIDERS=html,official
```

**上线建议**：

- 第一阶段用 feature flag 关闭默认启用，先跑测试和本地手工验证。
- P0 验收环境必须显式设置 `WEB_SEARCH_ENABLED=true`、`FRESH_WEB_SEARCH_ENABLED=true`。
- 验证通过后对 `latest_version/news/today` 类问题默认开启。
- 再逐步接入 provider 抽象和外部服务。

---

## 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `mcp/freshness.py` | 新增 | freshness intent、query expansion、scoring 基础结构 |
| `mcp/freshness_contracts.py` | 可选新增 | 如果不放在 `mcp/freshness.py`，用于统一 schema、枚举和时间 helper |
| `mcp/page_fetcher.py` | 新增 | 受限网页抓取与时间元数据提取 |
| `mcp/web_search.py` | 修改 | 接入 freshness pipeline、返回 freshness report |
| `agents/fresh_answer_formatter.py` | 新增 | 强时效回答确定性模板和降级格式 |
| `agents/react_planner.py` | 修改 | 强时效 query 提高 web_search 规划优先级 |
| `agents/base.py` | 修改 | 注入 freshness report，约束强时效回答 |
| `api/main.py` | 修改 | chat 响应和 trace 透传 freshness 字段 |
| `frontend/src/App.tsx` | 修改 | 来源面板展示来源时间、置信和冲突 |
| `frontend/src/index.css` | 修改 | freshness trace 样式 |
| `tests/test_fresh_web_search.py` | 新增 | 旧结果陷阱、时间证据、缓存、冲突测试 |
| `.env.example` | 修改 | 新增 freshness 相关开关 |

---

## 测试策略

### 单元测试

```powershell
python -m pytest tests/test_fresh_web_search.py tests/test_web_search.py -q
```

覆盖：

- freshness intent 分类。
- query expansion。
- metadata extraction。
- scorer 排序。
- cache TTL 策略。
- conflicts 生成。
- feature flag 开启/关闭语义。
- UTC 时间格式和 frozen clock。
- PageFetcher SSRF、重定向和超大响应防护。
- FreshAnswerFormatter 输出格式。
- 现有 `web_search.py` query/rank/date/domain 逻辑迁移后的行为保持。

### 后端回归

```powershell
python -m pytest tests -q
```

### 前端验证

```powershell
cd frontend
npm test -- --run
npm run build
```

### 手工验收问题

```text
1. 原神当前更新到哪个版本了？
2. 今天 AI 领域有什么重要新闻？
3. Python 当前最新稳定版是多少？
4. 某政策目前是否已经生效？
5. 当前美元兑人民币汇率是多少？
```

验收关注点：

- 是否调用 web_search。
- 是否显示 `freshness_mode`。
- 是否优先官方或高权威来源。
- 是否给出来源发布时间/更新时间。
- 是否避免无证据的“最新”断言。
- 是否避免破损 Markdown 表格。

---

## 风险与缓解

| 风险 | 等级 | 缓解 |
|---|---|---|
| 搜索引擎返回旧结果 | 高 | 查询扩展、页面时间提取、旧结果降权 |
| 页面无发布时间 | 高 | 标记弱证据，不允许作为“最新”强证据 |
| 抓取变慢 | 中 | 限制 top-N、超时、并发上限、短缓存 |
| PageFetcher SSRF | 高 | URL scheme、DNS/IP、重定向、Content-Type、响应体大小全链路校验 |
| 双层缓存绕过 freshness TTL | 高 | 统一 `WebSearchService` 和 ToolManager 缓存 key/TTL 策略 |
| 新旧排序逻辑并存 | 高 | 先迁移 `_query_variants`、`_rank_results`、`_date_score` 到 canonical freshness path |
| HTML 结构变化 | 中 | 多种时间提取策略，失败降级 |
| LLM 仍过度确定 | 高 | FreshAnswerFormatter + prompt 约束 + 格式契约测试 |
| provider 不稳定 | 中 | provider fallback 和 circuit breaker |

---

## Definition of Done

```text
[ ] tests/test_fresh_web_search.py 全部通过
[ ] P0 验收环境显式启用 WEB_SEARCH_ENABLED=true 与 FRESH_WEB_SEARCH_ENABLED=true
[ ] FreshnessReport/schema/time format 已统一，时间字段使用 ISO 8601 UTC
[ ] 当前 web_search 的 query/rank/date/domain 逻辑已迁移到单一 freshness path
[ ] WebSearchService 内部缓存和 ToolManager 工具级缓存遵守同一 freshness TTL 策略
[ ] PageFetcher 拒绝内网、localhost、重定向到内网、超大响应和非文本 Content-Type
[ ] 旧转载/旧新闻排在搜索结果前面时，最终仍优先新官方来源
[ ] 无来源时间证据时，最终回答明确“无法确认最新”
[ ] 强时效回答包含 searched_at、source_domain、published_at/updated_at/retrieved_at
[ ] 存在来源冲突时，输出 conflicts，不强行单结论
[ ] 热点/今日/价格类查询不会使用长 TTL 或长期缓存空结果
[ ] 强时效回答通过 FreshAnswerFormatter 或等价确定性模板输出
[ ] 前端 trace 能看到 freshness 信息
[ ] 关闭联网开关时 freshness pipeline 不会执行
```
