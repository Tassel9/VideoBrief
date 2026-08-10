# DocFlow 联网搜索 — 需求规格

日期：2026-06-10

> 文档定位：DocFlow 联网搜索能力的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"做到什么程度算完成"和"每个需求的验收条件"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/WEB_SEARCH_PLAN.md`。
> 设计约束：首期使用免费后端（DuckDuckGo），架构预留多后端切换能力。

---

## 1. 需求背景

### 1.1 为什么需要联网搜索

DocFlow 当前的核心能力围绕**本地文档**展开：文档上传 → 解析 → 向量索引 → RAG 问答。这个闭环对"文档内知识"覆盖良好，但存在明显的边界：

| 场景 | 当前行为 | 期望行为 |
|---|---|---|
| "DeepSeek V4 最新支持什么功能？" | 无法回答（知识截止于训练数据） | 搜索互联网，返回最新信息 |
| "这个制度引用的国标 GB/T 11457-2024 内容是什么？" | 只能靠 LLM 记忆（可能过时/幻觉） | 搜索标准原文，引用真实内容 |
| "对比一下 DocFlow 和 LangChain 的文档处理方式" | 只基于 DocFlow 自身文档 | 搜索外部信息进行客观对比 |
| "帮我查一下今天 AI 领域的重大新闻" | 无法回答 | 搜索最新新闻，综合回答 |

核心差距：**LLM 知识有截止日期，且无法获取训练数据之外的真实世界信息。** 联网搜索填补了这个空白。

### 1.2 设计原则

1. **免费优先**：首期使用 DuckDuckGo（免费），不引入付费 API 依赖
2. **后端可换**：架构隔离搜索后端，未来可无缝切换到 Tavily/Serper 等付费服务
3. **工具化集成**：遵循现有 MCP Tool 注册模式，不改动架构
4. **缓存友好**：相同查询在 TTL 内直接返回缓存，减少外部调用
5. **安全降级**：搜索不可用时不影响文档核心功能，返回明确降级提示

### 1.3 与现有能力的互补关系

```text
┌─────────────────────────────────────────────────────┐
│                    DocFlow 知识源                      │
├─────────────────┬─────────────────┬─────────────────┤
│   文档知识        │   协作记忆        │   互联网知识      │
│ (doc_search)    │ (agent_memory)  │ (web_search) ← 新增 │
│                 │                 │                  │
│ ChromaDB        │ ChromaDB        │ DuckDuckGo       │
│ documents       │ agent_memory    │ (免费, 可替换)    │
│ collection      │ collection      │                  │
│                 │                 │                  │
│ 制度/合同/纪要    │ 跨轮上下文       │ 最新新闻/事实核查  │
│ 项目方案/API文档  │ 已确认结论       │ 外部标准/参考资料  │
└─────────────────┴─────────────────┴─────────────────┘
```

---

## 2. 需求列表

### R-WS01：DuckDuckGo 联网搜索工具

**优先级**：P0（必须，首期唯一需求）

**描述**：新增 `web_search` MCP 工具，使用 DuckDuckGo 作为免费搜索后端。工具接收用户查询，返回格式化的搜索结果（标题、URL、摘要），供 LLM 在生成回答时参考。

**用户故事**：
- 作为用户，当我问"最近有什么 AI 新闻"时，DocFlow 能主动搜索互联网，而不是回答"我的知识截止于训练数据"。
- 作为用户，当我在文档问答中引用外部标准（如国标、ISO），DocFlow 能搜索并引用真实内容，而不是凭空编造。
- 作为开发者，新增一个搜索后端只需实现接口，无需改动 Agent/Planner/Router 代码。

**当前痛点**：
- 用户问时效性问题（"今天""最近""2026年"），LLM 只能基于训练数据推断，产生幻觉
- 文档引用的外部标准/法规，LLM 可能编造内容
- 对比类问题缺少客观外部信息源

**验收标准**：
- [x] 在 `mcp/web_search.py` 中创建 `WebSearchService`，封装 DuckDuckGo 搜索逻辑
- [x] 使用 `duckduckgo_search` Python 库（`pip install duckduckgo-search>=5.0`），调用 `DDGS().text()` 方法进行文本搜索
- [x] 每次搜索返回 top_k 条结果（默认 5，可配置），每条含 `title` / `url` / `snippet` / `source`
- [x] 在 `api/main.py` lifespan 中初始化和注册 `web_search` 工具
- [x] `web_search` 工具遵循现有 `Tool` 注册模式：name / description / schema / handler / fallback / cache_ttl
- [x] DuckDuckGo 不可用或超时时，fallback 返回明确降级提示（不带幻觉）
- [x] 相同 query + top_k 在 300 秒内走缓存，不重复调用外部服务
- [x] 工具超时时间 15 秒，超时后返回降级结果
- [x] 新增 `requirements.txt` 依赖 `duckduckgo-search>=5.0`
- [x] `GET /tools` 返回列表中包含 `web_search` 工具定义

---

### R-WS02：Agent 工具白名单与路由集成

**优先级**：P0（必须）

**描述**：将 `web_search` 加入现有 Agent 工具白名单和 ReAct 规划器，使 LLM 能在 function calling 路径中自主决定调用搜索。

**用户故事**：
- 作为用户，我不需要手动选择"搜索互联网"，Agent 应能根据问题性质自动判断。
- 作为开发者，`web_search` 的注册和行为与 `doc_search` / `knowledge_search` 等现有工具完全一致。

**验收标准**：
- [x] `MCPToolManager._AGENT_TOOL_WHITELIST` 中，`general` / `technical` / `review` 三种 Agent 均可调用 `web_search`
- [x] `ReActToolPlanner` 增加 `WEB_SEARCH_KEYWORDS` 关键词集合，含"搜索""最新""今年""新闻""查一下""网上"等
- [x] `ToolDecisionReason` 枚举新增 `WEB_SEARCH` 值
- [x] LLM Function Calling 路径下，`web_search` 的 function definition 已注入 Agent 的 system prompt
- [x] `web_search` 的工具调用出现在 `ToolTrace` 和前端证据面板中

---

### R-WS03：免费后端可靠性策略（DuckDuckGo 专项）

**优先级**：P0（必须）

**描述**：DuckDuckGo 是非官方 API，存在限流和不稳定风险。需要设计合理的可靠性策略，确保搜索不可用时不影响核心文档功能。

**验收标准**：
- [x] 搜索超时（15 秒）后不阻塞回答生成，返回降级结果
- [x] 连续失败 5 次后熔断器打开，60 秒内不再尝试（复用 `CircuitBreaker`）
- [x] 熔断期间，Agent 收到"搜索暂不可用"的 observation，继续基于本地知识回答
- [x] DuckDuckGo 返回空结果（如查询无意义）时，不触发熔断
- [x] `WebSearchService` 统计字段 `total_calls` / `success_count` / `fail_count` / `cache_hits` 可被 monitor 读取
- [x] 搜索错误不抛出未捕获异常，不导致 `/chat` 请求 500

---

### R-WS04：多后端架构预留（可选，P1）

**优先级**：P1（重要，非首期）

**描述**：虽然首期只用 DuckDuckGo，但架构设计上预留多后端切换能力。抽象 `WebSearchBackend` 接口，DuckDuckGo 为其中一个实现。后续可无痛接入 Tavily API / Serper API 等付费服务。

**验收标准**：
- [ ] `WebSearchService` 内部按 `backends` 优先级列表依次尝试
- [ ] 每个后端封装为独立方法（`_search_duckduckgo()` / `_search_tavily()` / `_search_serper()` 等），接口签名统一
- [ ] 后端切换通过环境变量 `WEB_SEARCH_BACKENDS` 控制（逗号分隔优先级列表）
- [ ] 首个后端成功返回后不再尝试后续后端
- [ ] 所有后端失败时才返回 fallback 降级结果
- [ ] Tavily / Serper API Key 配置后自动启用对应后端（通过环境变量检测）

---

### R-WS05：搜索质量与安全（可选，P1）

**优先级**：P1（重要，非首期）

**描述**：确保搜索结果不被滥用，LLM 能区分"互联网信息"和"本地文档事实"，避免两个来源混淆。

**验收标准**：
- [ ] 搜索结果在 LLM context 中标记 `source_type=web`，与 `source_type=document_chunk` 和 `source_type=media_extraction` 区分
- [ ] 前端 sources 面板中对 web 来源显示 🌐 图标和 URL，区别于 📄 文档 chunk 和 🎵 媒体抽取
- [ ] Agent 在涉及事实性结论时，优先引用本地文档（`source_type=document_chunk`），其次引用互联网
- [ ] 搜索结果 URL 不被直接拼接为 Markdown 链接注入（防止 prompt injection）
- [ ] 单次搜索返回的 snippet 总长度限制 4000 字符（避免 token 爆炸）

---

## 3. 非需求（明确不做）

| 事项 | 理由 |
|---|---|
| 网页全文抓取和清洗 | DuckDuckGo 免费方案无法可靠获取全文；留到 Tavily advanced 模式再支持 |
| 搜索结果入 ChromaDB 做长期索引 | 互联网内容时效性强，长期缓存意义有限；且 ChromaDB 容量需控制 |
| 图片/视频搜索 | DuckDuckGo 也支持但非首期需求；后续可扩展 `web_image_search` / `web_video_search` |
| 搜索历史 / 个性化搜索 | 超出首期 MVP 范围 |
| 自动定期抓取（RSS/订阅） | 不属于"联网搜索"需求，属于资讯监控需求 |

---

## 4. 需求优先级排序

```text
Phase 1（P0，首期）：
  R-WS01  DuckDuckGo 联网搜索工具
  R-WS02  Agent 工具白名单与路由集成
  R-WS03  免费后端可靠性策略
  ─────────────────────────────
  完成标准：用户问"最近有什么AI新闻"，Agent 自动调用 web_search 并基于搜索结果回答

Phase 2（P1，增强）：
  R-WS04  多后端架构预留
  R-WS05  搜索质量与安全
  ─────────────────────────────
  完成标准：Tavily 付费后可无缝切换，搜索结果在前端清晰溯源
```
