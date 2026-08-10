# DocFlow RAG 检索增强生成升级 — 需求规格

日期：2026-06-10（2026-08-08 更新：R-RAG12 BGE Cross-Encoder 工程链路与 100-case GPU 量化验证完成，排序指标提升但 Precision/噪音总门禁仍未全部通过；此前更新记录保留）

> 2026-07-28 继承说明：本需求中的 control 检索和历史指标继续有效；SAG/MySQL 新边界由 `SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md` 负责。SAG 是默认 disabled 的派生候选层，ChromaDB source chunks 仍是最终引用权威，不能用 SAG 工程通过覆盖本需求未通过的质量门禁。

> 文档定位：DocFlow 在"RAG 检索增强生成"方面的完整升级需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前与第 14/16 章最佳实践的差距"和"做到什么程度算完成"时阅读；R-RAG12~R-RAG17 为 2026-06-22 新增的第二波升级需求。
> 不负责：不展开技术实现细节；实现方案看 `../plans/RAG_UPGRADE_PLAN.md`。
> 前置分析：`第 14 章知识检索 (RAG) 对照分析`（2026-06-10 对话中完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 对照分析结论

经与《Building Effective Agents》第 14 章（知识检索 / RAG）和第 16 章（资源感知优化）对照分析，DocFlow RAG 实现仍存在以下结构性差距。表中“DocFlow 现状”按当前代码状态记录，不把计划中尚未实现的能力写成已完成：

| 维度 | 第 14 章最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 混合检索 | BM25 关键词 + 向量语义融合 (RRF) | `knowledge_search` 与 `doc_search` 均已接入 BM25 + 向量 + RRF；文档 worker 和媒体/OCR/ASR 入库后刷新 documents BM25 | **低** |
| 向量距离阈值 | VECTOR_DISTANCE_THRESHOLD 过滤低相关 | `KnowledgeBase` / `DocumentKnowledgeBase` 已支持 `RAG_MIN_SIMILARITY_SCORE` 过滤；Embedding 切换后仍需重新标定 | **中** |
| 中文 Embedding | 中文优化模型 (bge-large-zh 等) | `core/embedding_factory.py` 已支持中文模型配置；默认仍回退 all-MiniLM，缺基准对比、全量迁移和阈值重标定 | **中** |
| 源验证 (Source Verification) | 分析元数据判断权威性/时效性 | 有 metadata 但检索未加权 | **高** |
| 知识冲突检测 | 识别矛盾来源，标注双方观点 | 无 | **中** |
| 知识缺口检测 | 检索不足时自动触发补充搜索/外部工具 | 无 | **中** |
| Graph RAG | 知识图谱 + 实体关系多跳推理 | 无 | **低** |
| 检索与生成质量度量 | Recall@K / Precision@K / MRR / NDCG + 上下文召回率、上下文精确度、忠实度 | 已有 100 条 case、fact 级量化脚本、baseline/lexical/hybrid/after/cache 报告和 Markdown 对比报告 | **低** |
| Precision / 噪音 chunk 治理 | 在高 Recall 前提下控制 Top-K 纯净度、同文档重复和融合噪音 | 动态路由、doc 级去重和 metadata/business rerank 已抽为线上/离线共享 `RagRetrievalPolicy`，service-path treatment 的 Recall@5 0.9900、Context Recall@5 0.9617，但 Precision@5 0.2420、Context Precision@5 0.2980 仍未达门禁；线上默认继续走 control | **中** |
| 动态模型切换 | 按复杂度/成本选模型 (Ch.16) | AutoRouter P0 已落地；预算接入、前端解释和 RAG eval case 待补 | **中** |
| 上下文修剪与摘要 | 控制 prompt token 计数 (Ch.16) | `safe_tool_result()` + `trim_rag_context()` 已落地；同文档合并和端到端量化待补 | **中** |
| 优雅降级与回退 | 主模型不可用时自动切换备用 (Ch.16) | 有 fallback handler 但无模型级回退 | **低** |

### 1.2 当前 RAG 架构现状

DocFlow 当前 RAG 链路（已具备能力）：

```text
用户消息
  ↓
ReActToolPlanner（关键词匹配工具选择） 或 LLM Function Calling（R-TP01）
  ↓
MCPToolManager.call()
  ├─ rewrite_query()      ← 查询改写（多角度子查询）
  ├─ 并行召回               ← 多个子查询并行检索
  ├─ 去重合并               ← 按内容哈希去重
  ├─ _rerank()            ← LLM 重排序
  └─ cache / fallback     ← 缓存 + 熔断 + 降级
  ↓
检索结果注入 LLM context → 生成回答
```

**已有亮点**（按当前代码状态）：
- ChromaDB 向量存储（`documents`、`knowledge_base`、`agent_memory` 三套 collection）
- `knowledge_search` 默认可启用 BM25 + 向量 + RRF 混合检索，失败时降级纯向量
- `core/embedding_factory.py` 支持通过 `EMBEDDING_MODEL` 选择中文 Embedding，并有默认/Hash 兜底
- `KnowledgeBase` 和 `DocumentKnowledgeBase` 已支持 `RAG_MIN_SIMILARITY_SCORE` 过滤
- 查询改写 + LLM 重排序（`search_with_rewrite()` 完整链路）
- 熔断器 + TTL 缓存 + 降级策略（`CircuitBreaker`、`_set_cache`、`fallback`）
- 工具结果溢出保护与 RAG 上下文修剪（`safe_tool_result()`、`trim_rag_context()`）
- 证据溯源（`evidence_items`、`source_type`、`trace_id`）
- ReAct 工具循环（`REACT_LOOP_ENABLED` 灰度开关）

**核心短板**（按影响面排序）：
1. **评测集规模仍偏小**——当前离线量化集为 100 case、11 篇测试文档、12 个 chunk，已适合第一阶段离线对比和简历口径，但仍不能代表生产大规模企业文档分布
2. **Precision / Context Precision 仍是下一阶段主要优化点**——共享策略和 service-path 已消除线上/离线实现分叉，但 100 case treatment 仍只有 Precision@5 0.2420、Context Precision@5 0.2980；`RAG_ONLINE_ALIGNMENT_MODE` 必须保持 `disabled` 或 review 后的 `shadow`，不得直接 `enforce`
3. **中文 Embedding 仍缺生产迁移闭环**——已有工厂、环境变量、dry-run 重建脚本和阈值标定脚本，但 Server/HttpClient 模式与生产全量重建仍需运维窗口验证
4. **忠实度仍是离线抽取式基线**——当前 `faithfulness` 为本地规则/抽取式评测，未接入 LLM/RAGChecker 语义蕴含复核
5. **无源权威性/时效性加权**——旧文档和新文档同等对待
6. **无知识缺口感知**——检索不到时不会主动补充搜索

---

## 2. 需求列表

### R-RAG01：混合检索（BM25 + 向量）

**优先级**：P1（重要，对应路线图 P1.1）

**描述**：在现有纯向量检索基础上增加 BM25 关键词索引，两路结果通过 RRF (Reciprocal Rank Fusion) 融合。每条结果标注 `retrieval_mode`（`vector` / `lexical` / `hybrid`）。

**第 14 章依据**：
> "通常使用混合搜索方法，将 BM25 的关键字精度与语义搜索的上下文理解相结合。这种融合实现了更强大和准确的检索，能够捕获字面匹配和概念相关性。"

**当前痛点**：
- 用户搜"ZD-2024-003"（制度编号），向量检索返回语义相近但不相关的片段
- 用户搜"user_id 字段"，纯语义匹配无法精准定位 API 文档中的字段定义
- OCR/ASR 转写文本中的产品名、型号、编号等精确术语匹配失败

**用户故事**：
- 作为用户，当我用精确的制度编号或字段名搜索时，系统应返回精确匹配的结果，而非"语义相近"的无关片段。
- 作为用户，当我用自然语言描述需求时，系统仍能理解语义并返回概念相关的结果。

**验收标准**：
- [x] 新增 `mcp/hybrid_retriever.py`，封装 RRF 融合和混合检索逻辑（hybrid/lexical_only/semantic_only 三模式）
- [x] 新增 `mcp/bm25_index.py`（BM25Okapi + jieba 中文分词 + JSON 持久化）
- [x] 新增 `scripts/build_bm25_index.py`（CLI 全量构建脚本）
- [x] 文档正文、OCR、ASR、caption 抽取文本统一写入 BM25 索引（文档 worker 和媒体/OCR/ASR 入库后刷新 documents BM25）
- [x] 向量召回 + BM25 召回 → RRF 融合 → 返回结果（`knowledge_search` 与 `doc_search` 均已接入）
- [x] 每条结果标注 `retrieval_mode` 字段（`lexical` / `semantic` / `hybrid`）
- [x] RRF 融合权重可配置（默认 k=60）
- [ ] BM25 索引支持增量更新（当前为全量重建，增量接口待实现）
- [x] BM25 构建/检索失败时自动降级为纯向量检索（代码已处理 None 检查）
- [x] `knowledge_search` 与现有 ToolManager `_rerank()` 链路兼容（工具注册 `supports_rerank=True`）
- [x] 与 `search_with_rewrite()` 的多 variant 量化对比已通过 R-RAG07 脚本验证（`hybrid_rewrite_rerank` 报告已生成）
- [x] ReAct 循环中检索类工具支持分批并发执行
- [x] 并发执行中单路失败不影响其他路，全部失败时整体降级
- [x] 用 P1.0/R-RAG07 量化评测验证 Recall@K、上下文指标和忠实度，报告见 `reports/rag_quant_comparison.md`

---

### R-RAG02：向量距离阈值过滤

**优先级**：P0（必须，低投入高回报）

**描述**：在向量检索结果返回前，过滤掉相似度低于阈值的片段，避免噪音干扰 LLM 判断。

**第 14 章依据**：
```python
VECTOR_DISTANCE_THRESHOLD = 0.7  # Chapter 14 Vertex AI RAG 示例
```

**历史痛点与当前剩余问题**：
- 历史上 `knowledge_base.py` 和 `document_knowledge_base.py` 的 `search()` 方法不做相似度过滤，低相关度噪音会进入 LLM context。
- 当前代码已支持 `RAG_MIN_SIMILARITY_SCORE`，剩余问题是 Embedding 模型或距离函数改变后必须重新标定阈值，否则可能误杀有效结果或放入噪音。

**验收标准**：
- [x] `KnowledgeBase.search()` 增加 `min_score` 参数（默认 0.3，可配置）
- [x] `DocumentKnowledgeBase.search()` 增加 `min_score` 参数
- [x] 当所有结果 score 均低于阈值时，返回空列表并触发 fallback（而非强喂噪音）
- [x] 阈值通过环境变量 `RAG_MIN_SIMILARITY_SCORE` 配置
- [x] 日志记录过滤掉的片段数量（用于调优阈值）
- [ ] **⚠️ 注意**：Phase 2（Embedding 切换）后向量空间改变，必须用 Phase 0 的同一套 eval case 重新标定 `RAG_MIN_SIMILARITY_SCORE`，不可沿用旧阈值

---

### R-RAG03：中文 Embedding 模型优化

**优先级**：P1（重要）

**描述**：将 ChromaDB 默认的 `all-MiniLM-L6-v2`（英文优化，384 维）替换为中文优化的 Embedding 模型。

**当前痛点**：
- `all-MiniLM-L6-v2` 在中文 MTEB 榜单上表现一般
- 中文同义词、近义词的语义距离计算不够准确
- 直接影响检索召回质量

**候选方案**：

| 方案 | 模型 | 维度 | 优点 | 缺点 |
|---|---|---|---|---|
| A | `BAAI/bge-large-zh-v1.5` | 1024 | MTEB 中文榜首，开源 | 需下载 ~1.3GB 模型 |
| B | `shibing624/text2vec-large-chinese` | 1024 | 中文优化，社区活跃 | 比 bge 略低 |
| C | DeepSeek Embedding API | - | 与现有 LLM 同供应商，免本地模型 | 增加 API 调用成本 |

**验收标准**：
- [ ] 选定默认中文 Embedding 模型并完成基准对比（至少 10 条中文查询，对比新旧模型的 Recall@5）
- [ ] **ChromaDB Server 模式**（Docker Compose）：当前代码传入 `embedding_function`，但服务端是否实际使用仍需端到端验证；若被忽略，需改为客户端显式生成 embeddings 后写入/查询
- [x] **ChromaDB Local 模式**（开发/单机）：`KnowledgeBase` / `DocumentKnowledgeBase` 通过 `create_embedding_function()` 注入 Chroma embedding function
- [x] `create_embedding_function()` 可通过 `EMBEDDING_MODEL` 环境变量指定模型 key（例如 `bge-large-zh-v1.5`、`bge-base-zh-v1.5`、`text2vec-large-chinese`）
- [ ] 全量重建索引（`documents` + `knowledge_base` + `agent_memory` + `episodic` + `user_profile`）
- [ ] 重建期间服务不中断（通过蓝绿切换或临时双写实现）
- [ ] 编写 Embedding 迁移脚本（`scripts/migrate_embeddings.py`），兼容 Server/Local 两种模式
- [ ] 迁移完成后必须重新标定 `RAG_MIN_SIMILARITY_SCORE`（见 R-RAG02）

---

### R-RAG10：Chunk 策略统一（分块归一化 + overlap）

**优先级**：P1（重要，RAG 基础能力）

**描述**：统一当前两套 `_chunk_text` 实现（`knowledge_base.py` 500 字 / `document_knowledge_base.py` 700 字，不同切分策略），增加 `chunk_overlap` 参数防止 chunk 边界语义断裂。

**第 14 章依据**：
```python
# Chapter 14 LangChain 示例
text_splitter = CharacterTextSplitter(chunk_size=500, chunk_overlap=50)
```
> "文档分块的方式对于保持信息的上下文和含义至关重要。"

**当前痛点**：
- `knowledge_base.py`：chunk_size=500，替换 `\n` 为 `。` 后按句子切分——较好的语义保留但偏小
- `document_knowledge_base.py`：chunk_size=700，先按 `\n` 分段再硬切——可能在段落中间切断
- 两者都**没有 chunk_overlap**，chunk 边界处的完整概念被分裂到两个 chunk 中
- 不统一的 chunk 策略导致 BM25 索引（R-RAG01）的文档粒度不一致

**验收标准**：
- [x] 新增 `core/chunk_utils.py`，统一 `chunk_text()` 函数（替换两个模块的独立 `_chunk_text`）
- [x] `core/chunk_utils.chunk_text()` 默认参数为 `chunk_size=600`、`chunk_overlap=60`
- [x] 切分策略：按段落（`\n`）优先，段落超长时按句子（`。！？`）切分，句子仍超长按 chunk_size 硬切
- [x] `knowledge_base.py` 和 `document_knowledge_base.py` 均改为调用 `core/chunk_utils.py`
- [x] 索引入口默认参数已统一到 `chunk_size=600`、`chunk_overlap=60`
- [x] 已提供 `scripts/migrate_embeddings.py` dry-run/`--yes` 重建脚本；当前离线 eval 已重建验证，生产数据迁移仍需运维窗口执行
- [x] 索引重建通过 R-RAG07 评测验证 Recall@5 不下降

---

### R-RAG04：源权威性与时效性加权

**优先级**：P1（重要，Agentic RAG 核心能力）

**描述**：在检索结果排序中引入文档元数据加权——更新日期更近的文档排名提升，被标记为"正式版"的文档优先于"草稿"。

**第 14 章依据**（Agentic RAG 场景一）：
> "标准 RAG 可能会提取 2020 年的博客文章和官方的 2025 年政策文档。然而，智能体会分析文档的元数据，识别 2025 年政策为最新和最权威的来源，并在将正确的上下文发送到 LLM 之前丢弃过时的博客文章。"

**当前痛点**：
- `DocumentKnowledgeBase` 在 chunk metadata 中保存了 `created_at`
- 但 `search()` 只按相似度排序，不按时间/权威性加权
- 旧版本文档和新版本文档在检索结果中混杂

**验收标准**：
- [ ] 文档上传时自动提取并存储 `doc_date`、`version`、`status`（正式/草稿/废弃）到 metadata
- [ ] `search()` 支持 `prefer_recent` 参数（默认开启），对近期文档加权
- [ ] 支持文档状态过滤：`status=draft` 的文档默认降权或被排除
- [ ] 检索结果标注 `source_authority` 字段（`official` / `draft` / `archived` / `unknown`）
- [ ] 加权公式：`final_score = raw_similarity_score × recency_boost × authority_weight`（使用 `raw_similarity_score` 保持语义一致性）
- [ ] 与现有 `_rerank()` 兼容（重排序在加权之后执行）

---

### R-RAG05：知识冲突检测

**优先级**：P2（期望）

**描述**：当检索到的多个片段之间存在数字矛盾、结论相反或范围不一致时，系统能检测冲突并标注双方观点，不做自行裁决。

**第 14 章依据**（Agentic RAG 场景二）：
> "想象一位金融分析师问：'Alpha 项目的第一季度预算是多少？'系统检索到两个文档：一个初始提案说明预算为 50,000 欧元，一个最终的财务报告列出为 65,000 欧元。Agentic RAG 会识别这种矛盾。"

**验收标准**：
- [ ] 新增 `mcp/conflict_detector.py`，实现 LLM 驱动的冲突检测
- [ ] 检测类型至少覆盖：数字矛盾、结论冲突、范围不一致、术语定义冲突
- [ ] 检测到冲突时，不在内部自行裁决，而是标注"⚠️ 观点分歧"并列出双方来源
- [ ] 冲突检测仅在检索结果 ≥ 3 条时触发（避免单文档误报）
- [ ] 冲突检测有超时保护（默认 3s），超时则跳过，不阻塞主流程
- [ ] 冲突信息作为额外 context 注入 LLM prompt

---

### R-RAG06：知识缺口检测与补充检索

**优先级**：P2（期望）

**描述**：ReAct 循环中增加检索质量评估——当检索结果不充分时（score 过低、结果过少、全部来自单一来源），Agent 能感知缺口并主动触发补充检索或外部搜索。

**第 14 章依据**（Agentic RAG 场景四）：
> "智能体搜索每周更新的内部知识库，没有找到相关信息。识别到这个差距，它可以激活一个工具——例如实时网络搜索 API——来查找最近的新闻文章和社交媒体情绪。"

**验收标准**：
- [ ] 新增 `_assess_knowledge_gap()` 方法：评估检索结果充分性，返回缺口类型
- [ ] 缺口类型：`no_results` / `low_relevance` / `single_source` / `outdated_only` / `sufficient`
- [ ] 检测到缺口时，Agent 在 ReAct Thought 中说明情况，并决定是否补充检索
- [ ] 补充检索策略：(a) 用改写后的子查询再次检索，(b) 扩大 top_k，(c) 切换检索模式（hybrid）
- [ ] 两轮补充检索后仍不充分，Agent 明确告知用户"文档信息不足"，不做猜测
- [ ] 外部搜索工具（如 Web Search）作为可选扩展，不在本需求范围内实现

---

### R-RAG07：RAG 量化评测体系

**优先级**：P1（重要，对应路线图 P1.0）

**描述**：建立可重复运行的 RAG 量化评测基准，既评估检索模块是否把关键上下文找全、找准，也评估最终回答是否忠实于检索上下文。评测必须能输出优化前后对比数据，覆盖 Recall@K、Precision@K、MRR、NDCG、上下文召回率、上下文精确度、忠实度、延迟和缓存命中表现。

**当前状态**：
- 已有 `evaluation/retrieval_metrics.py`、`evaluation/rag_quant_metrics.py`、`scripts/run_retrieval_eval.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py` 和 `scripts/calibrate_min_score.py`。
- 现有 case 已扩充到 100 条，`type` 分布为 exact_term / semantic / cross_doc，`tags` 覆盖明确规则、多条件组合、边界条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写；所有 case 已补齐 `gold_facts`、`answer_must_include`、`answer_must_not_include`。
- 已输出 `reports/rag_quant_baseline.json`、`reports/rag_quant_lexical.json`、`reports/rag_quant_hybrid.json`、`reports/rag_quant_after.json`、`reports/rag_quant_cache.json`、`reports/rag_quant_comparison.md` 和 `reports/rag_min_score_calibration.json`。
- 当前忠实度采用离线抽取式规则评测，适合作为回归门禁；高风险生产 case 仍可叠加 LLM/RAGChecker 复核。

**核心指标定义**：

| 指标 | 衡量对象 | 计算口径 | 必须输出 |
|---|---|---|---|
| `Recall@K` | 检索完整性 | Top-K 结果命中的 gold doc/chunk 占全部期望 doc/chunk 的比例 | `recall_at_1/3/5/10` |
| `Precision@K` | 检索纯净度 | Top-K 结果中相关 doc/chunk 占比 | `precision_at_1/3/5/10` |
| `MRR` | 首个相关结果排名 | 第一个相关结果排名的倒数 | `mrr` |
| `NDCG@K` | 排序质量 | 相关结果越靠前分数越高 | `ndcg_at_5/10` |
| `context_recall@K` | 上下文召回率 | gold facts 中有多少能在 Top-K 检索上下文中找到支持 | `context_recall_at_5/10` |
| `context_precision@K` | 上下文精确度 | Top-K chunk 中有多少真正支持查询或 gold facts | `context_precision_at_5/10` |
| `faithfulness` | 生成忠实度 | 最终答案中的事实陈述有多少能被检索上下文支持 | `faithfulness`、`unsupported_claim_count` |
| `answer_cache_hit_rate` | 问答缓存效果 | 可缓存问答重复运行时的缓存命中比例 | `cache_hit_rate`、`cached_avg_latency_ms` |

**评测数据合同**：

每条 RAG 量化 case 至少包含 `id`、`query`、`type`、`expected_doc_ids`、`gold_facts`、`answer_must_include`、`answer_must_not_include`、`tags`，并提供 `min_recall_at_3` 或 `min_recall_at_5` 至少一个最低通过线。`gold_chunk_ids` / `expected_chunk_indices` 是可选字段，仅在 chunk 边界稳定且需要 chunk 级断言的 case 中使用。

```json
{
  "id": "rag-001",
  "query": "ZD-2024-003 制度的适用范围",
  "type": "exact_term",
  "expected_doc_ids": ["eval_doc_system"],
  "gold_chunk_ids": ["eval_doc_system:0", "eval_doc_system:1"],
  "gold_facts": [
    "ZD-2024-003 是文档处理规范",
    "制度适用于摘要、关键词抽取、风险扫描等场景"
  ],
  "answer_must_include": ["适用范围", "文档处理规范"],
  "answer_must_not_include": ["未在文档中出现的适用对象"],
  "min_recall_at_3": 0.8,
  "tags": ["制度编号", "精确匹配"]
}
```

**优化前后对比要求**：

每次 RAG 策略调整必须至少产出三份文件：

| 文件 | 内容 |
|---|---|
| `reports/rag_quant_baseline.json` | 优化前基线，默认 `vector_only` |
| `reports/rag_quant_after.json` | 优化后结果，默认 `hybrid + rewrite + rerank` |
| `reports/rag_quant_comparison.md` | 面向简历/汇报可引用的对比表，列出绝对值和提升幅度 |

对比报告必须包含以下表格列：

```text
variant | case_count | recall@5 | precision@5 | context_recall@5 | context_precision@5 | faithfulness | avg_latency_ms | cache_hit_rate
```

**验收标准**：
- [x] 新增 `evaluation/retrieval_metrics.py`，定义 `RetrievalMetrics` 数据模型
- [x] 新增 `scripts/generate_eval_data.py`：生成预置测试文档并索引到 ChromaDB
- [x] 固定评测 case 已扩充到 100 条，`type` 覆盖 exact_term、semantic、cross_doc，`tags` 覆盖明确规则、多条件组合、边界条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写
- [x] 每条 case 包含：query、期望 doc_id、type/tags、gold facts、answer checks，以及 `min_recall_at_3` 或 `min_recall_at_5` 至少一个最低通过线；早期 chunk 边界稳定的 case 额外保留 `gold_chunk_ids` / `expected_chunk_indices`
- [x] 评测入口：`python scripts/run_retrieval_eval.py`（可重复运行）
- [x] 评测 JSON 输出：`Recall@1/3/5/10`、`Precision@1/3/5/10`、`MRR`、`NDCG@5`、`retrieval_mode_dist`
- [x] 评测使用独立 ChromaDB PersistentClient，不污染生产数据
- [x] 扩展 case schema，补齐 `gold_facts`、`answer_must_include`、`answer_must_not_include`；`gold_chunk_ids` 仅要求在 chunk 边界稳定且需要 chunk 级断言的 case 中提供
- [x] 新增 fact 级上下文指标：`context_recall@K`、`context_precision@K`
- [x] 新增生成忠实度评测：`faithfulness`、`unsupported_claim_count`、`unsupported_claim_rate`
- [x] 支持 `vector_only`、`semantic_only`、`lexical_only`、`hybrid`、`hybrid_rewrite_rerank`、`hybrid_rewrite_rerank_cache` 多 variant 对比
- [x] 输出优化前后 JSON 与 Markdown 对比报告，报告中不得出现占位符数据
- [x] 简历、项目总结或对外汇报中使用的 RAG 提升数字，必须能追溯到 `reports/rag_quant_comparison.md`

---

### R-RAG11：Precision 优化、噪音 Chunk 治理与动态检索路由

**优先级**：P1（重要，对应路线图 P1.3）

**描述**：在 R-RAG07 量化基准和 R-RAG01 混合检索已落地的基础上，不继续追求 Recall@5 从 0.9950 到 1.0000 的边际提升，而是控制 Top-K 噪音 chunk、同文档重复和不合适的融合策略。目标是在保持高召回的前提下，提高 Precision@5、Context Precision@5、Top1 命中和引用准确性。本轮已完成离线评测框架和 ablation，但 Precision 目标未达成，不能把目标值写成成果。

**当前证据**：
- 100 case 报告中 `hybrid_rewrite_rerank`：Recall@5 `0.9950`、Context Recall@5 `0.9617`、Faithfulness `1.0000`，说明关键事实基本找全。
- 同一报告中 `hybrid_rewrite_rerank`：Precision@5 `0.2460`、Context Precision@5 `0.3040`，说明 Top-K 仍包含较多噪音 chunk。
- `lexical_only` 的 Context Precision@5 为 `0.3168`，高于 `hybrid_rewrite_rerank` 的 `0.3040`，说明部分精确规则查询被统一 hybrid 融合引入了额外噪音。
- 新 ablation 报告中 `hybrid_dynamic_router_dedup_metadata_rerank`：Recall@5 `0.9900`、Context Recall@5 `0.9617`、Hit@1 `0.8700`、MRR@5 `0.9178`、Precision@5 `0.2420`、Context Precision@5 `0.2980`；召回目标通过，但 Precision / Context Precision 目标失败。

**设计要求**：
1. 评测报告必须按 case 类型 / tags 聚合，至少区分 exact_term、semantic、cross_doc、refusal、conflict、expired_rule、city_or_store、fuzzy_rewrite。
2. 指标必须补充 `hit_at_1`、`mrr_at_5`、`top1_context_accuracy`、`answer_correctness`、`citation_accuracy`、`refusal_accuracy`，其中本地确定性指标优先落地，LLM judge 只作为可选复核。
3. Top-K 合并阶段必须支持 doc 级去重或 parent-title 去重，同一 `doc_id` 默认最多保留 1-2 个 chunk，避免同一文档的相邻 chunk 挤占其他证据。
4. 查询路由必须根据查询特征选择检索策略：制度编号、API 字段、人名、日期、城市、门店、券 ID 等精确查询走 lexical-heavy；自然语言解释走 hybrid + rerank；拒答/缺上下文查询进入确定性拒答判定；冲突查询先打 `conflict_candidate` 标记，R-RAG05 未完成前不得声称已具备完整冲突检测链路。
5. 文档 metadata 需要支持并参与过滤或加权，字段至少包括 `doc_type`、`rule_type`、`city_code`、`merchant_id`、`voucher_id`、`effective_start`、`effective_end`、`status`、`channel`、`entity`。
6. 重排序必须加入业务权重：精确命中加分、doc_type/rule_type 匹配加分、实体匹配加分、生效中规则加分、过期规则降权、通用系统文档降权、重复 chunk 降权。

**验收标准**：
- [x] 报告输出 category breakdown，并能定位每类 case 的 Recall@5、Precision@5、Context Recall@5、Context Precision@5、Hit@1、MRR@5。
- [x] `scripts/run_rag_quant_eval.py` 或等价脚本支持 `hybrid_dynamic_router`、`hybrid_dynamic_router_dedup`、`hybrid_dynamic_router_dedup_metadata`、`hybrid_dynamic_router_dedup_metadata_rerank` 变体。
- [x] doc 级去重、动态路由和 metadata/business rerank 已由 `RagRetrievalPolicy` 接入 `doc_search` treatment 与 service-path；生产默认仍为旧 control，待门禁达标后再开启 enforce。
- [x] 查询分类器 / 路由器有确定性单元测试，覆盖精确规则、自然语言、多条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写。
- [x] 离线 metadata 软加权在字段缺失时可降级，不因老数据 metadata 不全导致检索失败；生产上传链路 metadata 抽取仍待 R-RAG04/05/06 接入。
- [ ] 100 case ablation 报告显示 `hybrid_dynamic_router_dedup_metadata_rerank` 在 Recall@5 `>= 0.97`、Context Recall@5 `>= 0.93` 前提下，将 Precision@5 提升到 `>= 0.35`，Context Precision@5 第一阶段提升到 `>= 0.40`，后续目标为 `>= 0.45`。当前结果为 Recall@5 `0.9900`、Context Recall@5 `0.9617`、Precision@5 `0.2420`、Context Precision@5 `0.2980`，仅召回目标通过。
- [x] 简历、项目总结或对外汇报中不得把 R-RAG11 的目标值写成已完成；当前只能写“建立 100 case 离线评测与 ablation，定位 Precision 瓶颈”，不能写“Precision 已优化到 0.35/0.40”。

---

### R-RAG08：动态模型路由（资源感知优化）

**优先级**：P2（期望，对应第 16 章）

**描述**：基于查询复杂度自动选择 LLM 模型——简单检索用轻量模型（降低成本），复杂推理用强模型（保证质量）。

**第 16 章依据**：
> "资源感知优化要求智能体在动作执行方面做出决策，以便在指定的资源预算内达成目标或优化效率。这涉及在更准确但昂贵的模型与更快速、成本更低的模型之间进行权衡。"

**当前 DocFlow 已有的基础**：
- `ExecutionRouter` 已实现两级复杂度评估（`simple` / `reasoning` / `internet_search` 分类）
- `CostTracker` 已实现 Token 统计和日预算告警
- `CircuitBreaker` 已实现工具级熔断和降级
- `core/auto_router.py` 已实现 P0 自动模型路由：确定性特征提取、能力过滤、策略打分、预算硬过滤、health 过滤和降级链

**当前差距**：模型选择 P0 已落地，但尚未接入每日/会话预算状态、前端可解释展示和独立 eval cases。

**验收标准**：
- [ ] `ExecutionRouter` 路由决策中增加 `model` 字段（`RouteDecision.model`）
- [ ] 简单查询（`complexity < 0.3`）使用轻量模型（如 `deepseek-chat` 或同供应商更低成本的模型）
- [ ] 复杂查询（`complexity >= 0.7`）使用强模型（当前 `deepseek-v4-flash` 或更强）
- [ ] 模型选择可通过环境变量配置映射表（`RAG_MODEL_ROUTING_MAP`）
- [ ] 模型降级链：主模型不可用 → 自动切换到备用模型（不中断服务）
- [ ] 每次请求的 `model_used` 记录在 trace 中，供成本分析

---

### R-RAG09：RAG 上下文修剪

**优先级**：P2（期望，对应第 16 章）

**描述**：对检索结果在注入 LLM prompt 之前进行智能压缩，避免无用片段占用 token 预算。

**第 16 章依据**：
> "上下文修剪和摘要在管理智能体处理的信息量方面发挥着至关重要的作用，通过智能摘要和选择性保留交互历史中最相关的信息，战略性地最小化提示词 token 计数。"

**验收标准**：
- [x] **Layer 1 — 工具结果溢出保护**：`MCPToolManager.call()` 返回时 `safe_tool_result()` 截断；超限落盘 scratchpad + 预览；环境变量 `MAX_TOOL_RESULT_CHARS`/`TOOL_RESULT_PREVIEW_CHARS` 可配置
- [x] **Layer 2 — 上下文修剪**：`trim_rag_context()` 按 `raw_similarity_score` 排序→去重→截断→token 预算控制（默认 2048）→最少保留 3 条；环境变量 `MAX_RAG_CONTEXT_TOKENS`/`MAX_CHUNK_CHARS` 可配置
- [x] 单条 chunk 超过 `MAX_CHUNK_CHARS`（默认 600）时自动截断并加 `…`
- [ ] 多条 chunk 来自同一文档时，标注"同文档"并合并展示，减少重复上下文
- [x] 最终注入的检索上下文总 token 数不超过 `MAX_RAG_CONTEXT_TOKENS`（默认 2048）
- [x] 超限时按 raw_similarity_score 加权排序截断

---

### R-RAG12：Cross-Encoder 精排重排序

**优先级**：P0（必须，低投入高回报，2026-06-22 新增）

**描述**：在 RRF 粗排融合后增加 Cross-Encoder 精排环节。当前 RRF 融合直接返回 Top-K，但 BM25 和向量都只能做"粗排"，高分不代表真正相关。引入轻量 Cross-Encoder 模型对 Top-N（默认 N=20）候选逐对打分，返回精排后的 Top-K。

**技术依据**：
> BGE-Reranker-v2-m3（BAAI）支持中英多语言 Cross-Encoder，在 C-MTEB 中文 Reranking 榜单上 NDCG@10 显著优于双塔模型。业界数据：Recall 提升不明显，但 NDCG@5 通常提升 8-15 个百分点。

**当前痛点**：
- RRF k=60 融合后的 Top-5 中，Precision@5 仅 0.2420，Context Precision@5 仅 0.2980
- 大量 semantic-only 结果跟查询"看起来相关但实际无关"，缺乏精排过滤
- R-RAG11 已尝试 metadata 加权等多种策略但 Precision 仍未达标，精排是关键突破口

**候选方案**：

| 方案 | 模型 | 优点 | 缺点 |
|---|---|---|---|
| A（推荐） | `BAAI/bge-reranker-v2-m3` | 中英多语言，约 0.6B 参数 | 模型体积较大，建议 GPU 推理 |
| B | `BAAI/bge-reranker-v2-minicpm-layerwise` | 支持 layerwise 截断与长文本 | 约 3B 参数，并非轻量 CPU 方案 |
| C | LLM-as-Reranker（复用 DeepSeek） | 免本地模型，上下文理解更灵活 | 增加 API 延迟和成本 |

**验收标准**：
- [x] 新增 `mcp/reranker.py`，封装 Cross-Encoder 加载与 `rerank(query, passages) → scores` 接口
- [x] 共享生产检索策略 `RagRetrievalPolicy` 接入可配置 Reranker，覆盖文档检索主链路
- [x] 精排流程：RRF/规则粗排取 Top-20 → Cross-Encoder 逐对打分 → 按精排分降序 → 取 Top-K
- [x] 精排分数作为 `rerank_score` 存入结果，原 `raw_similarity_score` 保留用于后续加权
- [x] Reranker 加载失败或超时（3s）时自动降级为无精排模式，不中断检索
- [x] Reranker 模型路径通过 `RERANKER_MODEL` 环境变量可配置（默认 `BAAI/bge-reranker-v2-m3`）
- [x] 单次精排调用延迟目标 < 500ms（RTX 4060、20 passages，热态 P50 约 41.5ms）
- [ ] 通过 R-RAG07 同一套 100 case 验证三项全部提升（当前 NDCG@5 `+0.0248`、Precision@5 `+0.0060`，Context Precision@5 持平）
- [x] Reranker 效果在 `reports/rag_quant_comparison.md` 中有独立 variant 行

---

### R-RAG13：HyDE 假设文档嵌入 + 查询改写增强

**优先级**：P1（重要，2026-06-22 新增）

**描述**：在现有 `rewrite_query()`（多角度子查询）基础上增加 HyDE（Hypothetical Document Embedding）策略——让 LLM 先生成一份"假设性答案"，用这个答案的 embedding 做向量检索，大幅缩小 query-document 的语义鸿沟。同时增强查询改写，使其具备实体识别、时间归一化和多跳拆解能力。

**技术依据**：
> HyDE（Gao et al., 2022）："用 LLM 生成假设文档 → embed 假设文档 → 用假设文档的向量检索真实文档"，在多个 QA benchmark 上 Recall@K 提升 5-15 个百分点。

**当前痛点**：
- 当前 `rewrite_query()` 只做字面改写（换说法），不生成假设性内容
- 短查询（如"违约金怎么算"）直接 embed 的向量过于稀疏，检索效果差
- 口语化、省略式查询（如"上次那个"）缺乏指代消解

**验收标准**：
- [ ] 新增 `core/query_enhancer.py`，包装 `generate_hyde_document(query)` 和 `enhance_query(query)` 两个方法
- [ ] HyDE 策略：LLM 生成假设答案（100-200 字）→ embed 假设答案 → 用假设答案向量替代（或联合）原始查询向量检索
- [ ] HyDE 生成有超时保护（默认 3s），超时则回退到原始查询检索
- [ ] HyDE 可通过 `HYDE_ENABLED` 环境变量开关，默认开启
- [ ] 查询改写增强：实体识别（人名、日期、编号）+ 指代消解 + 时间归一化
- [ ] 多跳查询自动拆解：识别"先查 A 再查 B"模式，拆为子查询链
- [ ] 与现有 `search_with_rewrite()` 兼容（HyDE 作为 rewrite 策略之一）
- [ ] 通过 R-RAG07 量化验证 Recall@5、Context Precision@5 提升，单独输出 `hyde` variant

---

### R-RAG14：上下文增强检索（Contextual Retrieval）

**优先级**：P1（重要，Anthropic 2024 方案，2026-06-22 新增）

**描述**：在 embed 每个 chunk 之前，用 LLM 自动生成一段"该 chunk 在文档中的上下文描述"并拼接到 chunk 前面。使每个 chunk 不再是孤立的文本片段，而是带着"我是谁、我在哪、我属于哪个章节"的自描述信息。

**技术依据**：
> Anthropic (2024)：对每个 chunk 用 Claude 生成 50-100 词的上下文描述，拼接后 embed。在内部评测中，检索失败率下降 49%（67% → 35%），且不需要改动检索算法本身。

**当前痛点**：
- 当前每个 chunk 是 600 字的纯文本片段，丢失了章节位置、文档角色等上下文
- "参见上文 3.2 节"类引用在 chunk 中变成死链接
- 多文档场景下，无法区分来自"正式版文档"和"草稿"的相同内容

**验收标准**：
- [ ] 新增 `core/contextual_chunker.py`，提供 `enrich_chunk_with_context(chunk_text, doc_meta, chunk_position)` 方法
- [ ] 上下文描述生成策略：用 LLM 读取 chunk 所在章节标题、前后 chunk 摘要，生成 50-100 字的"本文档摘要 + 本片段定位"描述
- [ ] 上下文描述缓存在 chunk metadata 中，重建索引时复用（不重复调用 LLM）
- [ ] 上下文增强作为文档 Worker 的**可选**步骤，通过 `CONTEXTUAL_RETRIEVAL_ENABLED` 开关控制
- [ ] 上下文生成失败时，chunk 使用原始文本嵌入（不阻塞入库流程）
- [ ] 增强后的 chunk 同时写入 ChromaDB 和 BM25 索引（确保 BM25 也能受益于上下文关键词）
- [ ] 通过 R-RAG07 量化验证 Context Recall@5 和 Context Precision@5 提升

---

### R-RAG15：Small-to-Big 句子窗口检索

**优先级**：P2（期望，2026-06-22 新增）

**描述**：改变当前"固定 600 字 chunk → 固定 600 字检索"的粗放模式。用**句子级**（~50 tokens）粒度建向量索引提高检索精度，检索命中后展开到**段落级**（~500 tokens）父 chunk 作为返回上下文。

**技术依据**：
> LlamaIndex SentenceWindowNodeParser：句子级索引 + 窗口扩展是 RAG 经典优化，能在不牺牲检索精度的情况下提供完整上下文。

**当前痛点**：
- 当前 chunk_size=600，固定粒度要么检索不准（太大）、要么上下文不全（太小）
- 一个完整语义可能被切到两个 chunk 中，检索时只有半个

**验收标准**：
- [ ] 新增 `core/sentence_window_chunker.py`，实现句子级切分 + 父 chunk 映射
- [ ] 索引粒度：句子（按 `。！？；` 切分，单句约 50-100 字）
- [ ] 返回粒度：父 chunk（句子所在的完整段落窗口，约 500 字）
- [ ] ChromaDB metadata 中保存 `parent_chunk_id`，检索命中后自动回源取父 chunk
- [ ] 支持 `window_size` 可配置（默认前后各 2 句）
- [ ] 与现有 `chunk_size=600` 策略通过配置切换或共存，保留旧策略作为降级
- [ ] 通过 R-RAG07 量化验证 Context Recall@5 和 Context Precision@5 提升

---

### R-RAG16：命题级索引（Proposition Indexing）

**优先级**：P2（期望，杀手级差异化，2026-06-22 新增）

**描述**：颠覆传统"固定长度切 chunk"范式。用 LLM 将文档重写为**原子命题**（atomic propositions），每条命题是自包含、可独立检索的最小事实单元。索引命题而非原文片段，从根本上消除碎片化和语义断裂。

**技术依据**：
> Dense X Retrieval (Chen et al., 2024)："Proposition-based indexing extracts atomic, self-contained factual units from documents, improving retrieval precision by eliminating semantic fragmentation inherent in fixed-size chunking."

**示例**：
```text
原文: "甲方应于2024年6月30日前向乙方支付货款人民币50万元，
      逾期按日万分之五支付违约金。"

命题1: 甲方支付货款的截止日期是2024年6月30日。
命题2: 货款金额为人民币50万元。
命题3: 逾期违约金按日万分之五计算。
命题4: 违约金的支付方是甲方，接收方是乙方。
```

**当前痛点**：
- 固定长度切分把一个完整语义切成两半："甲方应于..."在一个 chunk，"...支付违约金"在另一个 chunk
- 检索"违约金比例"时，只有半个 chunk 命中
- 不适合需要精确定位"哪个条款说了什么"的企业文档场景

**验收标准**：
- [ ] 新增 `core/proposition_extractor.py`，用 LLM 将文档转为命题列表
- [ ] 每条命题自包含（不依赖上下文即可理解）、可独立检索
- [ ] 命题级索引保存在独立的 ChromaDB collection `documents_propositions`
- [ ] 命题与原文 chunk 保持 `source_chunk_id` 映射（返回给用户时仍展示原文）
- [ ] 命题提取作为文档 Worker 的可选处理模式（`PROPOSITION_INDEXING_ENABLED` 开关）
- [ ] 命题提取有成本控制：按文档长度阶梯定价，超长文档降级为普通 chunking
- [ ] 命题索引支持与现有 chunk 索引共存（双索引，按查询类型路由）
- [ ] 通过 R-RAG07 量化验证 Recall@5 不低于当前方案，Precision@5 有显著提升

---

### R-RAG17：Self-RAG / Agentic RAG（自省式检索）

**优先级**：P1（重要，与 DocFlow Agent 基因天然适配，2026-06-22 新增）

**描述**：让 DocFlow 的 ReAct Agent 自行判断**要不要检索、检索结果好不好、要不要再搜一次**。将检索从一个"无脑步骤"升级为 Agent 可自主决策的认知行为。

**技术依据**：
> Self-RAG (Asai et al., 2023)："LLM generates special reflection tokens to decide when to retrieve, critique retrieved passages, and decide when to stop." 在 6 个 QA 数据集上均优于标准 RAG。

**DocFlow 独有优势**：已有 ReAct Agent 循环 + `web_search` 工具 + 熔断降级基础设施 + R-RAG06 缺口检测。Self-RAG 不是"新加一个组件"，而是"给现有 Agent 的 Think 阶段注入检索质量评估能力"。

**当前痛点**：
- 检索是一个"无脑"步骤——无论查什么、查到什么，都扔给 LLM
- Agent 不会质疑检索结果的质量
- 检索不到时不会主动改写法重搜或切换策略

**验收标准**：
- [ ] 新增 `core/retrieval_critic.py`，实现检索质量自评（`assess_retrieval_quality()`）
- [ ] 自评维度：`relevant`（单个片段相关度）、`sufficient`（整体充分性）、`trustworthy`（来源可信度）
- [ ] Agent 在 ReAct 循环中可自主决定：(a) 检索还是不检索，(b) 接受/质疑/丢弃检索结果，(c) 改写查询重搜
- [ ] 检索结果全不相关时，自动触发：(1) 查询改写重搜 → (2) 切换检索模式（lexical/hybrid）→ (3) 回退联网搜索
- [ ] Self-RAG 行为通过 `SELF_RAG_ENABLED` 环境变量开关
- [ ] 自评有超时保护（默认 3s），超时则跳过自评（不阻塞主流程）
- [ ] 与现有 R-RAG06 `_assess_knowledge_gap()` 互补：缺口检测做静态判断，Self-RAG 做动态决策
- [ ] 通过 R-RAG07 的 Refusal Accuracy 和 Answer Correctness 指标验证

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 对应章节 | 对应路线图 | 工作量 | 状态 |
|---|---|---|---|---|---|---|
| R-RAG02 | 向量距离阈值过滤 | P0 | Ch.14 RAG 基础 | — | 0.5h | ✅ 已完成 |
| R-RAG10 | Chunk 策略统一 | P1 | Ch.14 分块 | — | 1d | ✅ 已完成；生产数据重建需按迁移脚本执行 |
| R-RAG07 | RAG 量化评测体系 | P1 | Ch.14 评测 | P1.0 | 1-2d | ✅ 已完成；报告见 `reports/rag_quant_comparison.md` |
| R-RAG03 | 中文 Embedding 优化 | P1 | Ch.14 Embeddings | — | 1-2d | 🟡 工厂和 KB 接入已完成；迁移脚本/阈值标定脚本已提供，生产 Server 模式端到端验证待实施 |
| R-RAG01 | 混合检索 BM25+向量 | P1 | Ch.14 Hybrid Search | P1.1 | 2-3d | ✅ 已完成；`knowledge_search`、`doc_search`、worker/media BM25 刷新和量化验证均已落地 |
| R-RAG11 | Precision 优化 / 噪音 chunk 治理 / 动态检索路由 | P1 | Ch.14 Hybrid Search + Evaluation | P1.3 | 2-3d | 🟡 工程链路完成、质量门禁未过；共享 policy、service-path、Shadow/rollback、trace 与缓存隔离已落地，Precision 目标未达成 |
| R-RAG04 | 源权威性/时效性加权 | P1 | Ch.14 Agentic RAG | P1.2 关联 | 0.5-1d | 🔴 未开始 |
| R-RAG05 | 知识冲突检测 | P2 | Ch.14 Agentic RAG | — | 1-2d | 🔴 未开始 |
| R-RAG06 | 知识缺口检测与补充检索 | P2 | Ch.14 Agentic RAG | — | 1d | 🔴 未开始 |
| R-RAG08 | 动态模型路由 | P2 | Ch.16 Resource-Aware | — | 1d | 🟡 P0 已完成 / 预算与 eval 待做 |
| R-RAG09 | RAG 上下文修剪 | P2 | Ch.16 Context Pruning | — | 0.5d | 🟡 Layer 1+2 代码完成 / 同文档合并待实施 |
| R-RAG12 | Cross-Encoder 精排重排序 | P0 | Ch.14 Reranking | P2.1 | 1-2d | 🟡 工程与量化验证完成；排序提升，Precision/噪音总门禁待继续优化 |
| R-RAG13 | HyDE + 查询改写增强 | P1 | Ch.14 Query Enhancement | P2.1 | 1-2d | 🔴 未开始（2026-06-22 新增） |
| R-RAG14 | 上下文增强检索 | P1 | Ch.14 Contextual Retrieval | P2.2 | 1-2d | 🔴 未开始（2026-06-22 新增） |
| R-RAG15 | Small-to-Big 句子窗口 | P2 | Ch.14 Chunking Strategy | P2.2 | 1d | 🔴 未开始（2026-06-22 新增） |
| R-RAG16 | 命题级索引 | P2 | Ch.14 Proposition Indexing | P2.3 | 2-3d | 🔴 未开始（2026-06-22 新增） |
| R-RAG17 | Self-RAG / Agentic RAG | P1 | Ch.14 Agentic RAG | P2.1 | 2-3d | 🔴 未开始（2026-06-22 新增） |

---

## 4. 与其他需求的交叉依赖

| 本需求 | 依赖 | 关系说明 |
|---|---|---|
| R-RAG10 Chunk 统一 | R-RAG01 混合检索 | 统一的 chunk 策略是 BM25 索引的前置条件；BM25 建索引前必须先归一化 chunk 策略 |
| R-RAG10 Chunk 统一 | R-RAG03 Embedding 优化 | 新 chunk 策略需要全量重建索引，与 Embedding 迁移一并进行以减半重建次数 |
| R-RAG01 混合检索 | R-TP01 Function Calling | 混合检索作为新的 tool handler 注册到 MCPToolManager |
| R-RAG01 混合检索 | R-RAG03 Embedding 优化 | 先做 Embedding 切换再建 BM25 索引，避免重复重建 |
| R-RAG02 阈值 | R-RAG03 Embedding 优化 | Embedding 切换后必须重新标定阈值 |
| R-RAG04 源验证 | P1.2 Memory 可信治理 | 共用 `verified_level`、`source_priority` 等 metadata 字段 |
| R-RAG06 缺口检测 | R-TP02 ReAct 闭环 | 在 ReAct 循环的 Observation 阶段触发缺口评估 |
| R-RAG08 模型路由 | AutoRouter / ExecutionRouter | P0 已通过 `core/auto_router.py` 落地；后续可复用 ExecutionRouter 的复杂度信号做更细策略 |
| R-RAG07 评测 | P1.0 基线评测 | 检索评测是 P1.0 的子集，共用评测框架 |
| R-RAG07 评测 | R-RAG01/R-RAG03/R-RAG09 | 混合检索、Embedding 切换和上下文修剪都必须输出同一套量化指标，不能只用主观示例说明效果 |
| R-RAG09 上下文修剪 | R-RAG01 混合检索 | 修剪基于 score 排序；混合检索后 RRF 分数需保留 `raw_similarity_score` 供修剪使用 |
| R-RAG11 Precision 优化 | R-RAG07/R-RAG01/R-RAG09 | 必须基于 100 case 量化报告、混合检索输出和上下文修剪结果定位噪音 chunk，不能只改融合权重 |
| R-RAG11 Precision 优化 | R-RAG04/R-RAG05/R-RAG06 | Metadata-aware rerank、冲突检测和拒答判定共享 `status`、`effective_*`、`entity`、`rule_type` 等字段 |
| R-RAG12 Cross-Encoder 精排 | R-RAG01 混合检索 | 精排在 RRF 融合后执行，依赖 raw_similarity_score 字段 |
| R-RAG13 HyDE 查询增强 | R-RAG07/R-RAG01 | HyDE 检索效果必须通过同一套 100 case 量化验证 |
| R-RAG14 上下文增强检索 | R-RAG03 Embedding / R-RAG10 Chunk | 上下文增强后需重建索引，与 Embedding/Chunk 迁移合并 |
| R-RAG15 Small-to-Big | R-RAG10 Chunk 统一 | 替换（或共存于）现有 chunk 策略，需重新建索引 |
| R-RAG16 命题索引 | R-RAG14 上下文增强 | 命题提取比上下文增强更激进，需要独立的 LLM 预处理链路 |
| R-RAG17 Self-RAG | R-RAG06 缺口检测 / R-RAG05 冲突检测 | 在缺口检测和冲突检测基础上叠加 Agent 自主决策 |

---

## 5. 不允许遗漏的验收线

```text
1. 混合检索上线后，精确术语（制度编号、字段名）的 Recall@3 ≥ 0.9。
2. 中文 Embedding 切换后，中文自然语言查询的 Recall@5 不低于切换前。
3. 检索结果中 score < 阈值的噪音片段不再进入 LLM context。
4. 所有变更不破坏现有 `/documents/chat`、`/chat`、`/react/execute` 接口。
5. 混合检索失败时自动降级为纯向量检索，不影响服务可用性。
6. 有可重复运行的评测脚本验证检索质量和生成忠实度。
7. 任何“召回提升、匹配提升、延迟下降、缓存加速”的数字，必须来自 `reports/rag_quant_comparison.md`，不能手写估计值。
8. 文档不能把"向量阈值过滤"描述成"混合检索已完成"。
9. Precision 优化不得以明显牺牲 Recall 换取；100 case 上 Recall@5 必须保持 `>= 0.97`，Context Recall@5 必须保持 `>= 0.93`。
10. R-RAG11 ablation 报告已经生成，但 Precision@5 / Context Precision@5 未达目标；对外只能引用真实结果和“定位 Precision 瓶颈”，不能写成“已完成 Precision 优化”。
```
