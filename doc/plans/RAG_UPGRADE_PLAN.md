# DocFlow RAG 检索增强生成升级 — 实施方案

日期：2026-06-11（2026-06-22 更新：新增 R-RAG12~R-RAG17 第二波 RAG 升级需求——Cross-Encoder 精排、HyDE、上下文增强检索、Small-to-Big、命题索引、Self-RAG；对应 Phase 6~11）

> 2026-07-28 继承说明：SAG sidecar 与 MySQL-only 迁移的已实施文件、模式和回滚见 `SAG_MYSQL_RAG_MIGRATION_PLAN.md`。本文保留此前 control/R-RAG 阶段记录；涉及 SQLite/PostgreSQL 的旧实施假设不再代表当前部署。

> 文档定位：DocFlow RAG 升级的详细实施方案，包含阶段划分、技术选型、文件级改动清单和测试策略。
> 何时阅读：开始实施 R-RAG01 ~ R-RAG17 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/RAG_UPGRADE_REQUIREMENT.md`。

---

## 1. 总体策略

### 1.1 实施原则

1. **渐进式演进，不推倒重来**：现有 ChromaDB + 查询改写 + 重排序链路保留并增强，新增能力作为可选层叠加。
2. **每步可独立上线**：每个 Phase 完成后可独立部署，不依赖后续 Phase。
3. **失败降级不中断**：任何新组件失败时，自动回退到已有路径。
4. **评测先行**：Phase 0 先建基线评测，后续每个 Phase 用同一套 case 验证提升。

### 1.2 阶段划分

```text
Phase 0   ✅ 已完成    RAG 量化评测 (R-RAG07)        ← 100 case + fact 级上下文/忠实度 + baseline/lexical/hybrid/after/cache 报告
Phase 0.5 ✅ 已完成    Chunk 策略统一 (R-RAG10)     ← core/chunk_utils.py + 索引入口默认 600/60 + 重建脚本
Phase 1   ✅ 已完成    快速止血 (R-RAG02)            ← min_score 过滤已生效
Phase 2   🟡 部分完成  中文 Embedding (R-RAG03)      ← embedding_factory.py + KB/doc_kb 接入 ✅；迁移/阈值标定脚本 ✅；生产 Server 验证待做
Phase 3   ✅ 已完成    混合检索 (R-RAG01)            ← knowledge_search + doc_search + worker/media BM25 刷新 + 量化验证
Phase 3.5 🟡 部分完成  Precision 优化 (R-RAG11)      ← category metrics + Hit@1/MRR@5 + 去重 + 动态路由 + metadata-aware rerank 已落地；Precision 目标未达成
Phase 4   🔴 未开始    Agentic RAG 增强 (R-RAG04/05/06) ← 源验证 + 冲突检测 + 缺口感知
Phase 5   🟡 部分完成  资源感知优化 (R-RAG08/09)     ← AutoRouter P0 ✅ / trim_rag_context ✅ / 预算与 eval 待做
                                                        §7.4 四层压缩 + §7.5 错误恢复 → 交叉引用，核心实现在 DG Plan
Phase 6   🟡 部分完成  Cross-Encoder 精排 (R-RAG12)  ← 共享 policy 接入 + GPU 量化验证完成；总 Precision 门禁待优化
Phase 7   🔴 未开始    HyDE + 查询增强 (R-RAG13)    ← core/query_enhancer.py + HyDE 生成 + 多跳拆解（2026-06-22 新增）
Phase 8   🔴 未开始    上下文增强检索 (R-RAG14)     ← core/contextual_chunker.py + Worker 可选步骤（2026-06-22 新增）
Phase 9   🔴 未开始    Small-to-Big 句子窗口 (R-RAG15) ← core/sentence_window_chunker.py + 双索引策略（2026-06-22 新增）
Phase 10  🔴 未开始    命题级索引 (R-RAG16)          ← core/proposition_extractor.py + documents_propositions collection（2026-06-22 新增）
Phase 11  🔴 未开始    Self-RAG (R-RAG17)            ← core/retrieval_critic.py + ReAct 循环增强（2026-06-22 新增）
```

> ⚠️ **Phase 0.5/2 重建合并**：Chunk 策略变动和 Embedding 模型切换都需要全量重建索引。实际执行时，Phase 0.5 和 Phase 2 的索引重建**合并为一次**，避免两次全量重建。
>
> ⚠️ **Phase 8/9/10 索引重建合并**：上下文增强（Phase 8）、Small-to-Big（Phase 9）和命题索引（Phase 10）都需要重建索引。建议 Phase 8 和 Phase 9 的索引重建合并，Phase 10（命题索引）使用独立 collection 可与现有索引共存，不强制重建。

> 2026-07-14 R-SE00 同步：新增 `mcp/rag_retrieval_policy.py`，`doc_search` 与 `scripts/run_rag_quant_eval.py --variant shared_policy --evaluation-path service` 共用 selected treatment；线上支持 `disabled/shadow/enforce`，默认 `disabled`。100 case、5 次重复的 service-path Top-K 稳定率为 1.0000，但 Precision@5 0.2420、Context Precision@5 0.2980 未达 0.35/0.40，因此只完成工程对齐，不开放生产 enforce。

> 2026-07-15 多格式 Release 同步：Paired Control/Candidate 各完成 600 case、5 次重复真实链路运行，Candidate 宏平均提升 `0.78pp`，配对 Bootstrap 95% CI 为 `[+0.34pp, +1.26pp]`，虽为稳定正收益但未达到 `+2pp` Promotion 门槛；OCB XLSX 语义答案准确率 `0.3148`。本轮不晋级 Candidate，继续围绕 chunk 精度、复杂表格解析和回答策略优化。

---

## 2. Phase 0：RAG 量化评测

**对应需求**：R-RAG07
**目标**：建立可重复运行的 RAG 量化基线，每个后续 Phase 用同一套 case 验证检索和生成质量变化。该 Phase 不只回答“检索有没有命中”，还必须回答“上下文是否找全、找准，最终答案是否忠实于上下文”，并输出可引用的优化前后数据。

**当前状态**：
- 已完成：`evaluation/retrieval_metrics.py`、`evaluation/rag_quant_metrics.py`、`scripts/generate_eval_data.py`、`scripts/run_retrieval_eval.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py`、`scripts/calibrate_min_score.py`、`evaluation/retrieval_eval_cases.json`。
- 已完成：100 条固定 case，`type` 分布为 exact_term / semantic / cross_doc，`tags` 覆盖明确规则、多条件组合、边界条件、拒答、冲突、过期规则、城市/门店/渠道隔离和模糊改写，并补齐 gold facts / answer checks。
- 已完成：输出 `reports/rag_quant_baseline.json`、`reports/rag_quant_lexical.json`、`reports/rag_quant_hybrid.json`、`reports/rag_quant_after.json`、`reports/rag_quant_cache.json`、`reports/rag_quant_comparison.md` 和 `reports/rag_min_score_calibration.json`。
- 当前结果：100 case 上 `vector_only` Recall@5 0.6683、Precision@5 0.1680、Context Recall@5 0.6717、Context Precision@5 0.2120；`lexical_only` Recall@5 0.9750、Context Precision@5 0.3168；`hybrid_rewrite_rerank` Recall@5 0.9950、Precision@5 0.2460、Context Recall@5 0.9617、Context Precision@5 0.3040、Faithfulness 1.0000、平均延迟 12.18ms；`hybrid_dynamic_router_dedup_metadata_rerank` Recall@5 0.9900、Precision@5 0.2420、Context Recall@5 0.9617、Context Precision@5 0.2980，R-RAG11 的 Recall 目标通过但 Precision 目标未通过；缓存变体命中率 0.5000、平均延迟 11.08ms。

### 2.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| 评测框架 | 自建 `scripts/run_retrieval_eval.py` | 与现有 `evaluation/` 目录风格一致 |
| 传统检索指标 | 手写指标函数 | 已落地，避免引入重量级依赖 |
| fact 级上下文指标 | 规则匹配优先 + 可选 LLM/RAGChecker 复核 | 本地可跑；高风险 case 可用模型判断语义蕴含 |
| 忠实度评测 | answer claim 抽取 + context entailment 判断 | 衡量生成是否只基于检索上下文 |
| 测试数据 | 预置 Markdown/JSON 文件 | 可版本控制，CI 可运行 |
| ChromaDB | 本地 PersistentClient | 评测环境不依赖 Docker 服务 |

### 2.2 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `evaluation/retrieval_metrics.py` | 已落地：指标计算（Recall@K, Precision@K, MRR, NDCG） |
| 新增 | `scripts/generate_eval_data.py` | 生成预置测试文档并索引到本地 ChromaDB（制度编号、字段名、自然语言描述等） |
| 新增 | `evaluation/retrieval_eval_cases.json` | 已落地：100 条固定评测 case |
| 新增 | `scripts/run_retrieval_eval.py` | 评测入口脚本（先调 generate_eval_data.py 初始化） |
| 新增 | `tests/test_retrieval_metrics.py` | 指标计算单元测试 |

Phase 0 量化专项已完成文件：

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `evaluation/rag_quant_metrics.py` | fact 级 `context_recall@K`、`context_precision@K`、`faithfulness` 计算 |
| 修改 | `evaluation/retrieval_eval_cases.json` | 为 100 条 case 补 `gold_facts`、`answer_must_include`、`answer_must_not_include` |
| 新增 | `scripts/run_rag_quant_eval.py` | 支持 `--variant vector_only|semantic_only|lexical_only|hybrid|hybrid_rewrite_rerank|hybrid_rewrite_rerank_cache` |
| 新增 | `scripts/compare_rag_quant_reports.py` | 输入 baseline/after JSON，输出 Markdown 对比表 |
| 新增 | `scripts/calibrate_min_score.py` | 根据评测报告推荐 `RAG_MIN_SIMILARITY_SCORE` |
| 新增 | `tests/test_rag_quant_metrics.py` | 覆盖上下文召回、上下文精确度、忠实度和空结果边界 |

### 2.3 评测 Case 设计

```json
{
  "cases": [
    {
      "id": "eval-001",
      "query": "ZD-2024-003 制度的适用范围",
      "type": "exact_term",
      "expected_doc_ids": ["eval_doc_system"],
      "expected_chunk_indices": [0, 1],
      "gold_chunk_ids": ["eval_doc_system:0", "eval_doc_system:1"],
      "gold_facts": [
        "ZD-2024-003 是文档处理规范",
        "制度适用于摘要、关键词抽取、风险扫描等场景"
      ],
      "answer_must_include": ["ZD-2024-003", "适用范围"],
      "answer_must_not_include": ["未在文档中出现的适用对象"],
      "min_recall_at_3": 0.8,
      "tags": ["制度编号", "精确匹配"]
    },
    {
      "id": "eval-002",
      "query": "项目风险有哪些",
      "type": "semantic",
      "expected_doc_ids": ["doc_yyy", "doc_zzz"],
      "min_recall_at_5": 0.7,
      "tags": ["自然语言", "语义查询"]
    }
  ]
}
```

Case 类型 / tags 覆盖：

| 维度 | 数量 | 示例 |
|---|---|---|
| `type=exact_term` | 30 | 制度编号、字段名、API 名称精确匹配 |
| `type=semantic` | 66 | 自然语言规则、边界条件、拒答、冲突、过期规则等 |
| `type=cross_doc` | 4 | 跨文档综合查询 |
| `tags=明确规则查询` | 20 | 规则条款、退款、押金、时段等明确规则 |
| `tags=多条件组合` | 15 | 城市、门店、渠道、券、时段等组合条件 |
| `tags=拒答 / 缺少上下文` | 12 / 9 | 检索上下文不足时的保守回答 |
| `tags=冲突检测 / 过期规则` | 10 / 7 | 为后续 R-RAG05 与时效性过滤提供评测样本 |

说明：当前 `evaluation/retrieval_eval_cases.json` 已有 100 条 case；第一阶段数量目标已达成。R-RAG11 已把这些 type/tags 转成 `reports/rag_quant_comparison.md` 中的 category breakdown，并补充 Hit@1、MRR@5、Top1 context、answer/citation/refusal accuracy；后续重点转为真实业务样本扩充、chunk 粒度治理和更强的拒答/冲突判定指标。

### 2.4 量化指标计算方式

#### 2.4.1 传统检索指标

沿用 `evaluation/retrieval_metrics.py`：

```text
Recall@K = Top-K 命中的 gold_doc_ids 数量 / gold_doc_ids 总数
Precision@K = Top-K 中相关 doc_id 数量 / K
MRR = 1 / 第一个相关结果排名
NDCG@K = 相关结果越靠前得分越高的归一化排序分
```

#### 2.4.2 上下文召回率

衡量“应该被检索到的关键信息，有多少真的出现在检索上下文中”。

```text
context_recall@K =
  Top-K retrieved context 支持的 gold_facts 数量 / gold_facts 总数
```

实现策略：
- 先用规则匹配：标准化中文标点、大小写、空白、数字格式后做包含/近似匹配。
- 规则不确定时可选 LLM/RAGChecker 复核，输出 `judge_source=rule|llm|ragchecker`。
- 每条 case 输出 `covered_facts` 和 `missing_facts`，便于定位召回缺口。

#### 2.4.3 上下文精确度

衡量“检索回来的上下文有多少是真正有用的”，避免把噪音 chunk 喂给 LLM。

```text
context_precision@K =
  Top-K 中支持 query 或 gold_facts 的 chunk 数量 / Top-K chunk 数量
```

实现策略：
- chunk 命中 gold_chunk_ids 直接记为相关。
- chunk 覆盖任一 gold_fact 也记为相关。
- 其余 chunk 标记为 `noise`，在报告中列出 `noise_chunk_count`。

#### 2.4.4 忠实度

衡量“最终答案是否完全基于检索上下文，没有引入外部知识或幻觉”。

```text
faithfulness =
  answer 中可被 retrieved context 支持的事实陈述数量 / answer 中事实陈述总数
```

实现策略：
- 对短答案优先用 `answer_must_include` / `answer_must_not_include` 做确定性检查。
- 对长答案抽取 claim，再逐条判断 claim 是否被 Top-K context 支持。
- 输出 `unsupported_claim_count`、`unsupported_claims`，忠实度低于阈值时该 case 失败。

#### 2.4.5 缓存与延迟

问答缓存必须单独量化，不能混入检索质量指标：

```text
cache_hit_rate = cache_hit_count / repeated_query_count
cached_latency_improvement =
  (uncached_avg_latency_ms - cached_avg_latency_ms) / uncached_avg_latency_ms
```

重复 query 评测至少跑两轮：第一轮预热缓存，第二轮统计 `cache_hit_rate` 和 `cached_avg_latency_ms`。

### 2.5 对比实验矩阵

每次提交“RAG 优化后数据”前，至少跑以下 variant：

| variant | 目的 | 配置口径 |
|---|---|---|
| `vector_only` | 优化前基线 | 纯向量检索，不启用 BM25/RRF |
| `semantic_only` | 当前 embedding 的纯语义检索能力 | 不启用 BM25/RRF；Embedding 模型由当前环境配置决定 |
| `lexical_only` | BM25 精确词能力 | 只走 BM25 |
| `hybrid` | BM25 + 向量融合效果 | 向量召回 + BM25 + RRF |
| `hybrid_rewrite_rerank` | 完整线上策略 | hybrid + 查询改写 + LLM 重排序 |
| `hybrid_rewrite_rerank_cache` | 缓存收益 | 完整策略 + 重复 query 缓存 |

最小通过线：

| 指标 | 通过线 |
|---|---|
| exact_term `context_recall@5` | `hybrid` 不低于 `0.90` |
| semantic `context_recall@5` | 在 Embedding 切换实验中，新 embedding 的纯语义结果不低于切换前 `vector_only` |
| `context_precision@5` | `hybrid_rewrite_rerank` 不低于 `hybrid` |
| `faithfulness` | 平均值不低于 `0.85`，且单条低于 `0.70` 必须列入失败 case |
| `unsupported_claim_rate` | 平均值不高于 `0.05` |
| 缓存命中延迟 | 命中缓存的平均延迟必须低于未命中平均延迟 |

### 2.6 报告输出格式

运行后必须产出：

```text
reports/rag_quant_baseline.json
reports/rag_quant_lexical.json
reports/rag_quant_hybrid.json
reports/rag_quant_after.json
reports/rag_quant_cache.json
reports/rag_quant_comparison.md
```

`rag_quant_comparison.md` 必须包含主表，列顺序固定如下：

```text
variant | case_count | recall@5 | precision@5 | context_recall@5 | context_precision@5 | faithfulness | avg_latency_ms | cache_hit_rate
```

主表至少包含 `vector_only` 基线行和当前优化后策略行；每个单元格必须来自实际 JSON 报告的真实数值，不得保留 `...`、`TBD` 或示例占位行。

报告底部必须列出：
- 失败 case Top 5：按 `missing_facts` 数量排序。
- 噪音 chunk Top 5：按 `noise_chunk_count` 排序。
- 不忠实答案 Top 5：按 `unsupported_claim_count` 排序。
- 可用于简历/汇报的一句话数据摘要；若缺少真实 after 报告，则该摘要必须为空。

### 2.7 测试策略

```powershell
# 单元测试
python -m pytest tests/test_retrieval_metrics.py -v

# 评测运行
python scripts/run_retrieval_eval.py --cases evaluation/retrieval_eval_cases.json --output reports/retrieval_eval_phase0.json

# RAG 量化专项单元测试
python -m pytest tests/test_rag_quant_metrics.py -v

# RAG 量化对比
python scripts/run_rag_quant_eval.py --variant vector_only --output reports/rag_quant_baseline.json
python scripts/run_rag_quant_eval.py --variant lexical_only --output reports/rag_quant_lexical.json
python scripts/run_rag_quant_eval.py --variant hybrid --output reports/rag_quant_hybrid.json
python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank --output reports/rag_quant_after.json
python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank_cache --output reports/rag_quant_cache.json
python scripts/compare_rag_quant_reports.py `
  --baseline reports/rag_quant_baseline.json `
  --after reports/rag_quant_after.json `
  --extra reports/rag_quant_lexical.json reports/rag_quant_hybrid.json `
  --output reports/rag_quant_comparison.md
```

注意：文档、简历和汇报材料中的 RAG 指标必须来自 `reports/rag_quant_comparison.md` 或同批 JSON 报告；报告缺失时不得手写“Recall 提升 xx%”“匹配效果提升 xx%”等数字。

---

## 3. Phase 1：向量距离阈值过滤（快速止血）

**对应需求**：R-RAG02
**目标**：一行改动，立即过滤低相关度噪音。

> ⚠️ **重要**：此 Phase 设置的 `min_score` 阈值基于当前 `all-MiniLM-L6-v2` 向量空间。Phase 2 Embedding 切换后**必须**用 Phase 0 的同一套 eval case 重新标定该阈值，不可沿用。详见 Phase 2 §4.5。

### 3.1 改动范围

| 操作 | 文件 | 改动 |
|---|---|---|
| 修改 | `mcp/knowledge_base.py` | `search()` 增加 `min_score` 过滤 |
| 修改 | `mcp/document_knowledge_base.py` | `search()` 增加 `min_score` 过滤 |
| 新增 | `.env.example` | 增加 `RAG_MIN_SIMILARITY_SCORE` 配置项 |
| 修改 | `docker-compose.yml` | 增加环境变量 |

### 3.2 关键代码变更

```python
# mcp/knowledge_base.py — search() 方法
def search(self, query: str, top_k: int = 5, min_score: float = 0.3) -> List[Dict[str, Any]]:
    results = self._collection.query(query_texts=[query], n_results=top_k)
    items = []
    filtered_count = 0
    for doc, meta, dist in zip(...):
        score = round(1.0 - dist, 4)
        if score < min_score:
            filtered_count += 1
            continue
        items.append({...})
    if filtered_count:
        logger.info(f"检索过滤: {filtered_count} 条低于阈值 {min_score}")
    return items
```

### 3.3 配置

```bash
# .env
RAG_MIN_SIMILARITY_SCORE=0.3  # 默认值，可根据 Phase 0 基线调优
```

---

## 3.5. Phase 0.5：Chunk 策略统一（分块归一化 + overlap）

**对应需求**：R-RAG10
**目标**：统一两套 `_chunk_text` 实现，增加 chunk_overlap，为 BM25 索引提供一致的文档粒度。

**当前状态**：`core/chunk_utils.py` 和测试已落地，`knowledge_base.py` / `document_knowledge_base.py` 已委托到统一函数，索引入口默认参数已统一为 `chunk_size=600`、`chunk_overlap=60`。生产数据重建需按 `scripts/migrate_embeddings.py` 在运维窗口执行；离线 eval 已验证 Recall@5 不下降。

### 3.5.1 现状与问题

| | `knowledge_base.py` | `document_knowledge_base.py` |
|---|---|---|
| chunk_size | 500 | 700 |
| overlap | 0 | 0 |
| 切分策略 | 按句子（`。`） | 按段落（`\n`）后硬切 |
| 语义保留 | 好 | 差（段落中间切断） |

### 3.5.2 统一方案

```python
# core/chunk_utils.py（新增）
def chunk_text(
    text: str,
    chunk_size: int = 600,
    chunk_overlap: int = 60,
) -> List[str]:
    """
    统一文本分块策略：
    1. 按段落（\n）优先
    2. 段落超长时按句子（。！？）切分
    3. 句子仍超长按 chunk_size 硬切
    4. 相邻 chunk 之间保留 chunk_overlap 的重叠区
    """
```

### 3.5.3 改动范围

| 操作 | 文件 | 说明 | 状态 |
|---|---|---|---|
| 新增 | `core/chunk_utils.py` | 统一 `chunk_text()` 函数 | ✅ 已完成 |
| 修改 | `mcp/knowledge_base.py` | `_chunk_text` 保留兼容签名并委托 `core.chunk_utils.chunk_text` | ✅ 已完成 |
| 修改 | `mcp/document_knowledge_base.py` | `_chunk_text` 保留兼容签名并委托 `core.chunk_utils.chunk_text` | ✅ 已完成 |
| 新增 | `tests/test_chunk_utils.py` | chunk 策略单元测试（覆盖边界、overlap、中英文混合） | ✅ 已完成 |
| 修改 | 索引入口 | `KnowledgeBase.add_documents()` / `DocumentKnowledgeBase.index_document()` 默认使用 `chunk_size=600, chunk_overlap=60` | ✅ 已完成 |

### 3.5.4 重建策略

> ⚠️ **与 Phase 2（Embedding 切换）合并重建**：两者都需要全量重建索引，合并为一次操作以减半重建时间。详见 Phase 2 §4.5。

---

## 4. Phase 2：中文 Embedding 模型优化

**对应需求**：R-RAG03
**目标**：替换为中文优化的 Embedding 模型，提升中文语义检索质量。

### 4.1 关键约束：ChromaDB 双模式

DocFlow 的 ChromaDB 有**两种运行模式**，Embedding 策略不同：

| 模式 | 使用场景 | 谁管理 Embedding | embedding_function 参数 |
|---|---|---|---|
| **Server 模式** | Docker Compose（`chromadb/chroma:0.5.23`） | **服务端** | 客户端传入**会被忽略** |
| **Local 模式** | 开发机 / 单机（`PersistentClient`） | **客户端**（本地模型） | 客户端传入**生效** |

当前代码已经在 `KnowledgeBase` 和 `DocumentKnowledgeBase` 创建 collection 时传入 `create_embedding_function()` 返回的 `embedding_function`。Local/PersistentClient 模式下该参数会生效；Server/HttpClient 模式下仍需端到端验证服务端是否实际使用客户端传入的 embedding function，若被忽略，则需要改为客户端显式生成 embeddings 后写入/查询。

### 4.2 Embedding 切换策略

**当前已落地方案：统一创建 Chroma embedding function**

当前代码通过 `core.embedding_factory.create_embedding_function()` 统一创建 Chroma 兼容 embedding function，并传入 `get_or_create_collection(..., embedding_function=_ef)`。

注意：`EMBEDDING_MODEL` 读取的是本地模型 key，不是 Hugging Face 完整仓库名。有效 key 包括：`bge-large-zh-v1.5`、`bge-base-zh-v1.5`、`text2vec-large-chinese`、`all-MiniLM-L6-v2`。

```python
# core/embedding_factory.py（当前接口）
def create_embedding_function(model_key: Optional[str] = None, device: str = "cpu"):
    if model_key is None:
        model_key = os.getenv("EMBEDDING_MODEL", "")
    # default / unknown -> DefaultEmbeddingFunction 或 HashEmbeddingFunction 兜底
    # bge-large-zh-v1.5 等 -> SentenceTransformerEmbeddingFunction
    ...
```

### 4.3 Collection 创建与读写变更

```python
# mcp/knowledge_base.py — 关键变更
class KnowledgeBase:
    def __init__(self, ...):
        from core.embedding_factory import create_embedding_function
        _ef = create_embedding_function()
        self._collection = self._client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"description": "DocFlow RAG 知识库"},
            embedding_function=_ef,
        )

    def add_documents(self, documents: List[Dict[str, str]]) -> int:
        # 当前仍通过 Chroma collection 的 embedding_function 自动生成向量
        for chunk in chunks:
            ...
        self._collection.add(ids=ids, documents=docs, metadatas=metas)

    def search(self, query: str, top_k: int = 5, min_score: float = 0.3) -> List[Dict]:
        results = self._collection.query(
            query_texts=[query],
            n_results=top_k,
        )
        # ... 后续处理不变 ...
```

### 4.4 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 已完成 | `core/embedding_factory.py` | `create_embedding_function()` 支持中文模型 key、默认 ONNX 和 Hash 兜底 |
| 已完成 | `mcp/knowledge_base.py` | collection 创建时传入 `embedding_function=_ef` |
| 已完成 | `mcp/document_knowledge_base.py` | collection 创建时传入 `embedding_function=_ef` |
| 已完成 | `requirements.txt` | 增加 `sentence-transformers` |
| 已完成 | `.env.example` | 示例改为代码接受的 key：`bge-large-zh-v1.5` |
| 待补 | `memory/agent_memory.py`、`memory/conversation_memory.py` | agent_memory / episodic / user_profile collection 尚未统一接入 `create_embedding_function()` |
| 已完成 | `scripts/migrate_embeddings.py` | 全量重建 collection（合并 Phase 0.5 chunk 变更 + Phase 2 embedding 变更），默认 dry-run，`--yes` 才执行 |
| 已完成 | `scripts/calibrate_min_score.py` | Embedding 切换后重新标定 `RAG_MIN_SIMILARITY_SCORE` |
| 待验证 | `Dockerfile` | 预下载 Embedding 模型 + 预下载 jieba 词典是否与最终模型 key 一致 |

### 4.5 以旧换新迁移 + 阈值重新标定

```powershell
# 1. 停止服务
docker compose down docflow

# 2. 运行迁移脚本（一次性完成 chunk 策略 + embedding 模型两重索引重建）
python scripts/migrate_embeddings.py `
  --source-model all-MiniLM-L6-v2 `
  --target-model bge-large-zh-v1.5 `
  --chroma-path ./data/chroma `
  --chunk-size 600 --chunk-overlap 60 `
  --collections documents,knowledge_base,agent_memory,episodic,user_profile

# 3. 启动服务
docker compose up -d docflow

# 4. 运行 Phase 0 评测，对比迁移前后 Recall@K
python scripts/run_retrieval_eval.py --output reports/retrieval_eval_phase2.json

# 5. ⚠️ 根据新的 Recall@K 分数分布，重新标定 RAG_MIN_SIMILARITY_SCORE
# 方法：取 Phase 0 eval case 中有效结果 score 的下四分位数作为新阈值
python scripts/calibrate_min_score.py --eval-report reports/rag_quant_after.json --output reports/rag_min_score_calibration.json
```

---

## 5. Phase 3：混合检索（BM25 + 向量）

**对应需求**：R-RAG01
**目标**：核心升级，解决精确术语匹配盲区。

### 5.1 架构决策：BM25 索引一对多

DocFlow 有三个 ChromaDB collection 与 RAG 检索相关；当前 `knowledge_search` 与 `doc_search` 两条主路径均已支持混合检索：

| Collection | 内容 | 当前 BM25 / Hybrid 状态 |
|---|---|---|
| `documents` | 用户上传文档 + 媒体抽取 | ✅ `doc_search` 可走 documents BM25 + 向量 + RRF；文档 worker 和媒体入库后刷新 BM25 |
| `knowledge_base` | 默认知识库（6 篇规范） | ✅ `api/main.py` 启动时构建 BM25，并由 `knowledge_search` 走 `HybridRetriever` |
| `agent_memory` | Agent 协作记忆 | ❌ 仅向量检索（语义查询为主，无精确术语需求） |

`documents` 与 `knowledge_base` 使用独立 BM25 索引路径，避免默认知识库和用户上传文档互相污染。`agent_memory` 仍保持向量检索，后续只有在精确术语查询需求明确时再扩展。

### 5.2 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| BM25 实现 | `rank_bm25` (PyPI) | Python 原生，轻量，无需外部服务 |
| 融合算法 | RRF (Reciprocal Rank Fusion) | 业界标准，不依赖分数分布假设 |
| 索引存储 | JSON 文件 + 内存加载 | 与 ChromaDB 并存，避免引入新数据库 |
| 增量更新 | 追加写入 + 定期重建 | 文档量 < 10万时重建 < 2s |

### 5.3 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 已完成 | `mcp/hybrid_retriever.py` | 混合检索器（BM25 + 向量 + RRF 融合） |
| 已完成 | `mcp/bm25_index.py` | BM25 索引构建、更新、持久化 |
| 已完成 | `api/main.py` | 为 `knowledge_search` 初始化 `HybridRetriever`，失败时降级纯向量 |
| 已完成 | `scripts/build_bm25_index.py` | 全量构建 BM25 索引 |
| 已完成 | `agents/base.py` | `_handle_react()` 工具执行分批并发（§5.7） |
| 已完成 | `tests/test_hybrid_retriever.py` | 混合检索单元测试 |
| 已完成 | `tests/test_tool_concurrency.py` | 工具并发执行单元测试（§5.7） |
| 已完成 | `requirements.txt` | 增加 `rank-bm25`、`jieba` |
| 已完成 | `mcp/document_skills.py` / `DocumentSkillService.search_handler()` | `doc_search` 接入 documents BM25 + HybridRetriever，并支持 `retrieval_mode` 参数 |
| 已完成 | `workers/document_worker.py` | 文档上传、OCR、ASR、caption 入库后刷新 documents BM25 |
| 已完成 | `mcp/tool_manager.py::search_with_rewrite()` | 通过 RAG 量化脚本验证 rewrite + hybrid + rerank 链路 |

### 5.4 核心设计：RRF 融合保留原始相似度

**关键设计**：RRF 融合后的结果保留两个 score 字段，供下游使用：

```python
{
    "content": "...",
    "score": 0.042,               # RRF 融合分数（排序用）
    "raw_similarity_score": 0.78,  # 原始向量相似度（供 R-RAG04 加权、R-RAG06 缺口检测、R-RAG09 修剪）
    "retrieval_mode": "hybrid",
}
```

这样 Phase 4 的 `_apply_authority_boost()` 用 `raw_similarity_score` 做加权计算，Phase 5 的 `trim_rag_context()` 也基于原始相似度排序裁切——语义一致。

```python
# 当前代码接口：mcp/hybrid_retriever.py
from mcp.hybrid_retriever import HybridRetriever
from mcp.bm25_index import BM25Index

bm25_index = BM25Index("./data/bm25/knowledge_base")
bm25_index.build(kb.get_all_documents())

async def vector_search(query: str, top_k: int):
    return await kb.search_with_scores(query, top_k=top_k)

def bm25_search(query: str, top_k: int):
    return bm25_index.search(query, top_k=top_k)

hybrid_retriever = HybridRetriever(
    vector_search=vector_search,
    bm25_search=bm25_search,
    mode="hybrid",  # hybrid | semantic_only | lexical_only
)

results = await hybrid_retriever.search("ZD-2024-003 的适用范围", top_k=5)
```

当前 `BM25Index.add_documents()` 会重建 BM25Okapi，并将文档持久化为 JSON；这属于“小规模可接受的伪增量”，不是严格意义上的倒排索引增量更新。文档 worker 接入时应明确这一点，避免把频繁上传场景写成真正增量索引。

### 5.5 与现有 MCP 工具链的集成

```python
# mcp/tool_manager.py — 当前 search_with_rewrite() 复用已注册工具
async def search_with_rewrite(
    self,
    tool_name: str,
    query: str,
    top_k: int = 5,
    context: Optional[Dict] = None,
) -> ToolResult:
    sub_queries = await self.rewrite_query(query, n=3)
    tasks = [
        self.call(tool_name, {"query": q, "top_k": recall_k}, context, use_cache=True)
        for q in sub_queries
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    # 合并去重后调用 _rerank()
```

说明：`knowledge_search` 通过 `api/main.py::knowledge_hybrid_handler()` 进入 hybrid 检索；`doc_search` 通过 `DocumentSkillService.search_handler()` 进入 documents hybrid 检索。`doc_search` 已支持 `retrieval_mode=hybrid|semantic_only|lexical_only|vector`，RAG 量化脚本也可独立对比 `semantic_only` / `lexical_only` / `hybrid` 等 variant。

### 5.6 测试策略

```python
# tests/test_hybrid_retriever.py
class TestHybridRetriever:
    def test_exact_term_recall(self):
        """精确术语 "ZD-2024-003" 应在混合检索中排名第一。"""
        ...

    def test_semantic_recall(self):
        """自然语言查询 "项目风险" 应返回语义相关结果。"""
        ...

    def test_rrf_fusion(self):
        """RRF 融合后结果应同时包含向量和词法的 top 结果。"""
        ...

    def test_fallback_to_vector(self):
        """BM25 不可用时自动降级为纯向量检索。"""
        ...

    def test_incremental_add(self):
        """增量添加文档后索引可检索到新文档。"""
        ...
```

### 5.7 检索工具并发执行（ReAct 循环优化）

**来源**：s02 Tool Use — CC 源码 `isConcurrencySafe()` + `partitionToolCalls()` 分批并发设计。

**当前问题**：`_handle_react()` 中 LLM 一次返回多个 `tool_calls` 时，DocFlow 按顺序逐个执行。但 RAG 检索类工具（`knowledge_search`、`doc_search`、`agent_memory_search`）之间没有数据依赖，串行执行浪费延迟。混合检索（R-RAG01）上线后，BM25 + 向量两路召回天然可并行。

**方案**：在 `_handle_react()` 中增加并发安全判断，将无依赖的工具调用并行执行。

```python
# agents/base.py — _handle_react() 中工具执行改为分批并发

# 工具并发安全声明（可按需扩展）
CONCURRENCY_SAFE_TOOLS = {
    "knowledge_search", "doc_search", "agent_memory_search",
    "doc_summarize", "doc_keywords",
}

def _partition_tool_calls(tool_calls: list) -> list[list]:
    """将工具调用按并发安全块分批。

    规则：连续的并发安全工具编入同一 batch，遇到非安全工具开新 batch。
    示例：
      [knowledge_search, doc_search, doc_proofread, knowledge_search]
      → batch1(并发): [knowledge_search, doc_search]
      → batch2(串行): [doc_proofread]          # 写操作不可并发
      → batch3(并发): [knowledge_search]
    """
    batches = []
    current_batch = []
    for tc in tool_calls:
        if tc["name"] in CONCURRENCY_SAFE_TOOLS:
            current_batch.append(tc)
        else:
            if current_batch:
                batches.append(current_batch)
                current_batch = []
            batches.append([tc])  # 非安全工具单独一个 batch
    if current_batch:
        batches.append(current_batch)
    return batches

# 在 _handle_react() 中替换原有的串行 for tc in response["tool_calls"]:
for batch in _partition_tool_calls(response["tool_calls"]):
    if len(batch) == 1 and batch[0]["name"] not in CONCURRENCY_SAFE_TOOLS:
        # 单工具且非并发安全 → 串行执行
        tc = batch[0]
        result = await self._tool_manager.call(tc["name"], tc["arguments"], ...)
        # ... 记录 trace, 追加 tool message ...
    else:
        # 多工具且全是并发安全 → 并行执行
        results = await asyncio.gather(*[
            self._tool_manager.call(tc["name"], tc["arguments"], ...)
            for tc in batch
        ])
        for tc, result in zip(batch, results):
            # ... 记录 trace, 追加 tool message ...
```

**收益**：
- 混合检索两路召回（向量 + BM25）延迟从 T1+T2 降为 max(T1,T2)
- R-RAG06 缺口补充检索可与原始检索并发执行
- 与现有 `rewrite_query()` 内部并行召回互补（外层 ReAct 并行 + 内层子查询并行）

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 修改 | `agents/base.py` | `_handle_react()` 工具执行改为分批并发 |
| 新增 | `tests/test_tool_concurrency.py` | 并发执行单元测试（验证分批逻辑 + 降级串行） |

### 5.8 Phase 3.5：Precision 优化、结果去重与动态检索路由

**对应需求**：R-RAG11
**目标**：当前 100 case 上最佳链路已达到 Recall@5 `0.9950`、Context Recall@5 `0.9617`，下一阶段重点不再是追求 Recall 的小数点提升，而是在不牺牲召回的前提下提升 Top-K 纯净度、Top1 命中、引用准确性和拒答准确性。

**当前证据**：

| variant | Recall@5 | Precision@5 | Hit@1 | MRR@5 | Context Recall@5 | Context Precision@5 | 结论 |
|---|---:|---:|---:|---:|---:|---:|---|
| `vector_only` | 0.6683 | 0.1680 | 0.4000 | 0.5010 | 0.6717 | 0.2120 | 纯向量基线明显不足 |
| `lexical_only` | 0.9750 | 0.2360 | 0.8700 | 0.9117 | 0.9467 | 0.3168 | 精确规则查询噪音更少 |
| `hybrid_rewrite_rerank` | 0.9950 | 0.2460 | 0.8700 | 0.9225 | 0.9617 | 0.3040 | 召回最好，但融合后 Top-K 仍有噪音 |
| `hybrid_dynamic_router_dedup_metadata_rerank` | 0.9900 | 0.2420 | 0.8700 | 0.9178 | 0.9617 | 0.2980 | Recall 目标通过，Precision 目标未通过 |

**执行结果**：

1. ✅ `scripts/run_rag_quant_eval.py` / `evaluation/rag_quant_metrics.py` 已增加按 `type` / `tags` 的 category breakdown。
2. ✅ 已补充 `hit_at_1`、`mrr_at_5`、`top1_context_accuracy`、`answer_correctness`、`citation_accuracy`、`refusal_accuracy`，当前均为本地确定性判断。
3. ✅ 离线评测 Top-K merge 已支持 doc 级软去重，同一 `doc_id` 默认最多保留 1-2 个 chunk，并在 top_k 不足时回填。
4. ✅ 新增轻量查询路由器 `mcp/rag_query_router.py`：精确字段/规则/日期/城市/门店/券查询走 lexical-heavy，自然语言走 hybrid + rerank；拒答 query 标记为 `refusal_candidate`；冲突 query 只打 `conflict_candidate` 标记，完整冲突检测仍归 R-RAG05。
5. 🟡 离线 eval 数据已抽取 `doc_type`、`rule_type`、`city_code`、`merchant_id`、`voucher_id`、`effective_start`、`effective_end`、`status`、`channel`、`entity` 等 metadata，并参与软加权；生产上传链路的结构化 metadata 抽取仍待 R-RAG04/05/06 接入。
6. 🟡 业务重排已采用保守权重，避免明显牺牲 Recall；本轮结果显示它未能提升 Precision，说明当前噪音主要来自 chunk 粒度和合成数据 metadata 分辨率，而不是简单权重不足。
7. ✅ 100 case ablation 已生成到 `reports/rag_quant_comparison.md`，目标检查显示 Recall@5 / Context Recall@5 通过，Precision@5 / Context Precision@5 未通过。

**文件级改动计划**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 修改 | `evaluation/rag_quant_metrics.py` / `evaluation/retrieval_metrics.py` | 增加 Hit@1、MRR@5、Top1 context、answer/citation/refusal accuracy 和 category 聚合 |
| 修改 | `scripts/run_rag_quant_eval.py` | 增加 dynamic router、dedup、metadata、business rerank 变体 |
| 新增 | `mcp/rag_query_router.py` | 确定性查询分类与 retrieval_mode 决策 |
| 暂未修改 | `mcp/hybrid_retriever.py` | 本轮先在离线评测脚本中验证 Top-K doc 级去重与业务重排，生产检索链路待 Precision 策略有效后再接入 |
| 暂未修改 | `mcp/document_skills.py` / `api/main.py` | 本轮未把 router / metadata filter 接入生产 `doc_search` / `knowledge_search`，避免把未达标策略上线 |
| 部分修改 | `scripts/generate_eval_data.py` | 离线 eval 数据持久化 rule/status/channel/effective/entity 等 metadata；生产 KB metadata 写入入口待后续接入 |
| 新增 | `tests/test_rag_precision_router.py` | 覆盖查询路由、去重、metadata 缺失降级和业务重排 |

**Ablation 变体**：

| variant | 目的 |
|---|---|
| `hybrid_dynamic_router` | 验证 query router 是否降低精确查询噪音 |
| `hybrid_dynamic_router_dedup` | 验证 doc 级去重对 Context Precision 的影响 |
| `hybrid_dynamic_router_dedup_metadata` | 验证 metadata filter 对城市/门店/渠道/时效 case 的影响 |
| `hybrid_dynamic_router_dedup_metadata_rerank` | 验证业务权重 rerank 的最终效果 |

**已执行 / 应复跑的测试命令**：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_rag_quant_metrics.py tests/test_rag_precision_router.py -q
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant vector_only --output reports/rag_quant_baseline.json
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant lexical_only --output reports/rag_quant_lexical.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid --output reports/rag_quant_hybrid.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank --output reports/rag_quant_after.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank_cache --output reports/rag_quant_cache.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_dynamic_router --output reports/rag_quant_dynamic_router.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_dynamic_router_dedup --output reports/rag_quant_dynamic_router_dedup.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_dynamic_router_dedup_metadata --output reports/rag_quant_dynamic_router_dedup_metadata.json --skip-generate
.venv\Scripts\python.exe scripts/run_rag_quant_eval.py --variant hybrid_dynamic_router_dedup_metadata_rerank --output reports/rag_quant_precision_after.json --skip-generate
.venv\Scripts\python.exe scripts/compare_rag_quant_reports.py --baseline reports/rag_quant_baseline.json --after reports/rag_quant_precision_after.json --extra reports/rag_quant_lexical.json reports/rag_quant_hybrid.json --output reports/rag_quant_comparison.md
.venv\Scripts\python.exe -m pytest -q
docker compose config --quiet
```

注意：多个评测 variant 默认共享 `./data/chroma_eval`，不要并行运行；如需并行，必须为每个进程指定不同 `--chroma-path`。

**验收目标与当前结果**：

| 指标 | 当前值 | 第一阶段目标 | 状态 |
|---|---:|---:|---|
| Recall@5 | 0.9900 | `>= 0.97` | ✅ 通过 |
| Context Recall@5 | 0.9617 | `>= 0.93` | ✅ 通过 |
| Precision@5 | 0.2420 | `>= 0.35` | ❌ 未通过 |
| Context Precision@5 | 0.2980 | `>= 0.40`，后续冲 `0.45` | ❌ 未通过 |

结论：R-RAG11 的评测、ablation、查询路由、离线去重和 metadata-aware rerank 框架已经落地，但不能宣称 Precision 优化达标。下一轮应优先处理 chunk 粒度、真实业务 metadata 入库和 rerank 目标函数，而不是继续调高保守权重。

---

## 6. Phase 4：Agentic RAG 增强

**对应需求**：R-RAG04、R-RAG05、R-RAG06
**目标**：源验证 + 冲突检测 + 缺口感知，形成完整的 Agentic RAG 闭环。

### 6.1 R-RAG04 源权威性与时效性加权

**改动范围**：`mcp/document_knowledge_base.py`、`mcp/knowledge_base.py`

```python
# 在 search() 后处理中增加加权
# 注意：使用 raw_similarity_score（原始向量相似度）而非 RRF 融合分数
def _apply_authority_boost(self, items: List[Dict], prefer_recent: bool = True) -> List[Dict]:
    for item in items:
        meta = item.get("metadata", {})
        authority_weight = 1.0
        # 状态加权
        status = meta.get("status", "unknown")
        if status == "official":
            authority_weight = 1.0
        elif status == "draft":
            authority_weight = 0.7
        elif status == "archived":
            authority_weight = 0.4
        
        # 时效性加权（指数衰减，半衰期 180 天）
        if prefer_recent and meta.get("doc_date"):
            try:
                from datetime import datetime
                doc_date = datetime.fromisoformat(meta["doc_date"])
                days_old = (datetime.now() - doc_date).days
                recency_weight = 0.5 ** (days_old / 180)
            except Exception:
                recency_weight = 1.0
        else:
            recency_weight = 1.0
        
        # 使用 raw_similarity_score 做加权（语义一致），回退到 score
        base_score = item.get("raw_similarity_score", item.get("score", 0))
        item["score"] = base_score * authority_weight * recency_weight
        item["source_authority"] = status
    return sorted(items, key=lambda x: x["score"], reverse=True)
```

### 6.2 R-RAG05 知识冲突检测

**新增文件**：`mcp/conflict_detector.py`

```python
class ConflictDetector:
    """LLM 驱动的知识冲突检测器。"""
    
    async def detect(self, chunks: List[Dict[str, Any]], query: str) -> List[Dict]:
        """检测检索片段间的矛盾，返回冲突列表。"""
        if len(chunks) < 3:
            return []  # 少于 3 条不触发检测
        
        prompt = f"""对比以下文档片段，识别其中存在的矛盾或冲突。

用户问题：{query}

文档片段：
{self._format_chunks(chunks)}

请识别以下类型的冲突：
- 数字矛盾（同一指标的数值不一致）
- 结论冲突（对同一事项得出相反结论）
- 范围不一致（对同一事物的描述范围不同）
- 术语定义冲突（同一术语有不同定义）

返回 JSON 数组（无冲突返回空数组）：
[{{"type": "数字矛盾|结论冲突|范围不一致|术语定义冲突",
   "chunk_a_title": "...", "chunk_b_title": "...",
   "description": "具体矛盾描述"}}]"""
        # LLM 调用，超时 3s
        ...
```

### 6.3 R-RAG06 知识缺口检测

**修改文件**：`agents/react_executor.py`

```python
GAP_NO_RESULTS = "no_results"
GAP_LOW_RELEVANCE = "low_relevance"
GAP_SINGLE_SOURCE = "single_source"
GAP_OUTDATED_ONLY = "outdated_only"
GAP_SUFFICIENT = "sufficient"

def _assess_knowledge_gap(self, search_results: List[Dict], query: str) -> str:
    """评估检索充分性。"""
    if not search_results:
        return GAP_NO_RESULTS
    
    max_score = max(r.get("score", 0) for r in search_results)
    if max_score < 0.3:
        return GAP_LOW_RELEVANCE
    
    unique_sources = set(
        r.get("metadata", {}).get("doc_id", "") for r in search_results
    )
    if len(unique_sources) == 1 and len(search_results) < 4:
        return GAP_SINGLE_SOURCE
    
    # 检查是否所有结果都来自过期文档（> 365 天）
    # ...
    
    return GAP_SUFFICIENT
```

在 ReAct 循环中集成：

```python
# Observation 阶段
gap = self._assess_knowledge_gap(tool_results, current_query)
if gap != GAP_SUFFICIENT and self._retry_count < 2:
    self._retry_count += 1
    thought = f"检索结果{gap}，尝试补充检索..."
    # 调整查询策略重新检索
```

---

## 7. Phase 5：资源感知优化

**对应需求**：R-RAG08、R-RAG09
**目标**：动态模型路由 + 上下文修剪，降低成本。

### 7.1 R-RAG08 动态模型路由

> 2026-06-11 更新：动态模型路由 P0 已通过独立 AutoRouter 方案落地，详见 `AUTO_MODEL_ROUTING_PLAN.md`。当前已完成确定性模型选择、`auto_policy`、route trace、模型降级链和 health snapshot；本节保留为 RAG 资源感知优化的历史设计入口。后续 RAG 侧仍需补每日/会话预算接入、route eval cases 和前端可解释展示。

**修改文件**：`agents/execution_router.py`、`agents/orchestrator.py`

```python
# 模型路由映射（可通过环境变量覆盖）
MODEL_ROUTING_MAP = {
    "simple": "deepseek-chat",           # 轻量模型
    "reasoning": "deepseek-v4-flash",    # 当前主模型
    "complex": "deepseek-v4-flash",      # 未来可升级更强模型
}

@dataclass
class RouteDecision:
    strategy: Strategy
    source: str
    complexity_score: float = 0.0
    reason: str = ""
    model: str = "deepseek-v4-flash"  # 新增：推荐模型

    def __post_init__(self):
        if not self.model:
            if self.complexity_score < 0.3:
                self.model = MODEL_ROUTING_MAP["simple"]
            elif self.complexity_score < 0.7:
                self.model = MODEL_ROUTING_MAP["reasoning"]
            else:
                self.model = MODEL_ROUTING_MAP["complex"]
```

### 7.2 R-RAG09 上下文修剪

**修改文件**：`mcp/tool_manager.py`、`core/llm_client.py`

```python
# 常量定义
MAX_RAG_CONTEXT_TOKENS = int(os.getenv("MAX_RAG_CONTEXT_TOKENS", "2048"))
MAX_CHUNK_CHARS = int(os.getenv("MAX_CHUNK_CHARS", "600"))

def trim_rag_context(self, items: List[Dict], max_tokens: int = MAX_RAG_CONTEXT_TOKENS) -> List[Dict]:
    """按原始相似度截断检索上下文，确保不超过 token 预算。"""
    # 按 raw_similarity_score 排序（回退到 score），保持语义一致性
    sorted_items = sorted(
        items,
        key=lambda x: x.get("raw_similarity_score", x.get("score", 0)),
        reverse=True,
    )
    
    total_chars = 0
    trimmed = []
    for item in sorted_items:
        content = item.get("content", "")
        # 单条截断
        if len(content) > MAX_CHUNK_CHARS:
            content = content[:MAX_CHUNK_CHARS//2] + " ... " + content[-MAX_CHUNK_CHARS//2:]
            item["content"] = content
            item["truncated"] = True
        
        # 估算 token（中文 ~1.5 char/token，英文 ~4 char/token）
        estimated_tokens = len(content) // 2
        if total_chars + estimated_tokens > max_tokens:
            break
        total_chars += estimated_tokens
        trimmed.append(item)
    
    return trimmed
```

### 7.3 工具结果溢出保护（双层上下文防护）

**来源**：s02 Tool Use — CC 源码 `maxResultSizeChars` 结果持久化机制。

**当前问题**：R-RAG09 的 `trim_rag_context()` 解决的是**注入 LLM prompt 前**的最终压缩。但中间环节缺乏保护——一次检索返回大量文档可能在中途就把 ReAct 循环的 message window 撑爆，导致后续步骤无法继续。

**方案**：在 `MCPToolManager.call()` 返回结果时增加截断保护，超限结果落盘到 scratchpad，模型只看到预览。与 R-RAG09 的 prompt 级压缩形成双层防护：

```text
工具执行 → [Layer 1: maxResultSizeChars 截断] → 写入 scratchpad
         → ReAct 循环继续（消息体积可控）
         → [Layer 2: trim_rag_context()] → 注入 LLM prompt
```

```python
# mcp/tool_manager.py — ToolResult 增加截断保护

MAX_TOOL_RESULT_CHARS = int(os.getenv("MAX_TOOL_RESULT_CHARS", "8000"))
TOOL_RESULT_PREVIEW_CHARS = int(os.getenv("TOOL_RESULT_PREVIEW_CHARS", "2000"))

def _safe_tool_result(raw_data: Any, tool_name: str, context: dict) -> str:
    """将工具结果转为安全字符串，超限时落盘并返回预览。

    双层防护：
      - ≤ MAX_TOOL_RESULT_CHARS → 完整返回
      - > MAX_TOOL_RESULT_CHARS → 尝试落盘 scratchpad，返回预览
      - scratchpad 不可用 → 仅保留预览 + 日志 warning
    """
    result_str = json.dumps(raw_data, ensure_ascii=False, default=str)
    if len(result_str) <= MAX_TOOL_RESULT_CHARS:
        return result_str

    # 尝试落盘
    saved = False
    key = None
    try:
        tc = context.get("_tool_context") if context else None
        if tc and hasattr(tc, 'request') and tc.request:
            key = f"tool_result_overflow_{tool_name}_{len(result_str)}"
            tc.request.scratchpad[key] = result_str
            saved = True
    except Exception:
        pass  # 落盘失败不阻塞

    # JSON 安全截断
    preview = _safe_json_truncate(result_str, TOOL_RESULT_PREVIEW_CHARS)

    if saved:
        return (
            f"[工具结果完整保存（key={key}），以下为前 {TOOL_RESULT_PREVIEW_CHARS} 字符预览]\n{preview}..."
        )
    else:
        logger.warning(
            f"工具结果超限但 scratchpad 不可用，仅保留预览: "
            f"{tool_name} ({len(result_str)} chars)"
        )
        return (
            f"[工具结果超出限制（{len(result_str)}/{MAX_TOOL_RESULT_CHARS} 字符），"
            f"以下为前 {TOOL_RESULT_PREVIEW_CHARS} 字符预览]\n{preview}..."
        )


def _safe_json_truncate(text: str, max_chars: int) -> str:
    """安全截断：如果是 JSON 数组，保留前 N 个元素后截断；否则字符截断。"""
    if max_chars >= len(text):
        return text
    try:
        data = json.loads(text)
        if isinstance(data, list):
            result = []
            for item in data:
                candidate = json.dumps(result + [item], ensure_ascii=False)
                if len(candidate) > max_chars:
                    break
                result.append(item)
            return json.dumps(result, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        pass
    return text[:max_chars]
```

**与 R-RAG09 的分工**：

| 防护层 | 位置 | 触发时机 | 策略 |
|---|---|---|---|
| Layer 1: 结果溢出保护 | `MCPToolManager.call()` 返回时 | 单次工具结果 > 8000 字符 | 落盘 + 预览 |
| Layer 2: 上下文修剪 | `trim_rag_context()` 注入 prompt 前 | 累计检索上下文 > 2048 token | 按 score 排序截断 |

**特殊处理**：检索类工具（`knowledge_search`、`doc_search`）的截断阈值可单独调高（`RAG_TOOL_MAX_RESULT_CHARS`），因为它们是 LLM 回答的主要依据，而 `agent_memory_search` 等辅助工具可用默认阈值。

**文件变更**：

| 操作 | 文件 | 说明 |
|---|---|---|
| 修改 | `mcp/tool_manager.py` | `call()` 返回时增加 `_safe_tool_result()` 截断 |
| 修改 | `.env.example` | 增加 `MAX_TOOL_RESULT_CHARS`、`TOOL_RESULT_PREVIEW_CHARS` |

### 7.4 上下文压缩升级（四层管线）

**来源**：s08 Context Compact — 便宜的先跑，贵的后跑。

> ⚠️ 本需求的完整实现在 `DOCUMENT_GENERATION_PLAN.md` Phase 1（R-DG04）。此处记录与 RAG 方案的交叉点。

**与 R-RAG09 的关系**：R-RAG09 的 `trim_rag_context()` 解决的是**注入 LLM prompt 前**的最终截断（Layer 2）。s08 的四层压缩管线在此基础上向前扩展三层：

| 层 | 策略 | API 调用 | DocFlow 当前状态 |
|---|---|---|---|
| L1 snip_compact | 消息数 > 50 → 裁中间旧对话 | 0 | ❌ 仅简单裁剪 |
| L2 micro_compact | 旧工具结果替换为占位符 | 0 | ❌ |
| L3 summary_compact | LLM 摘要替换早期对话 | 1 | ❌ |
| L4 reactive_compact | prompt_too_long 应急裁剪 | 0 | ❌ |

**RAG 方案的直接受益**：混合检索（Phase 3）上线后，ReAct 循环中的 tool_result 数量会翻倍（向量 + BM25 两路结果）。L1+L2 零成本压缩可防止 message window 在 3 轮检索后溢出。

**交叉引用**：完整设计见 `DOCUMENT_GENERATION_PLAN.md` §3.1，新增 `agents/context_compactor.py`。

### 7.5 API 调用层错误恢复（max_tokens 升级 + 模型降级）

**来源**：s11 Error Recovery — 错误不是终点，是重试的起点。

> ⚠️ 本需求在 `EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md` R-EH01/R-EH02 基础上补充 Agent 循环内的恢复策略。完整实现见 `DOCUMENT_GENERATION_PLAN.md` Phase 1（R-DG05）。

**与现有 R-EH01/R-EH02 的分工**：

| 层面 | 负责需求 | 位置 |
|---|---|---|
| HTTP 调用层重试 + Provider 切换 | R-EH01, R-EH02 | `core/llm_client.py` |
| Agent 循环内 max_tokens 升级 + 续写 + prompt_too_long 恢复 | **R-DG05（本条目）** | `agents/base.py:_call_llm_with_tools()` |

**RAG 方案直接受益**：当前 `_handle_react()` 固定 `max_tokens=1024`。复杂 RAG 回答（多文档对比 + 冲突分析）常被截断。s11 的"第一次截断升级 8K→64K 重试，不追加截断输出"策略零成本解决问题。

**三条恢复路径**：

| 触发条件 | 恢复动作 | 重试次数 |
|---|---|---|
| `finish_reason == "length"` | 升级 max_tokens 8K→64K 重试（不追加截断输出） | 升级 1 次 |
| 升级后仍截断 | 注入续写提示"Continue directly — no recap" | 最多 3 次 |
| HTTP 429/529 | 指数退避 1s→2s→4s + 抖动；连续 5 次 529 切换备用模型 | 最多 3 次 |

> ⚠️ **实施前验证**：升级上限依赖模型实际支持的最大输出 token 数。实施时需从模型元数据或 API 响应中获取实际上限，取 `min(8192, model_max_output)` 而非硬编码。DeepSeek v4 flash 默认 max_tokens=8192；若未来切换到支持更大上限的模型，代码按 `model_max_output` 自适应。

---

## 8. Phase 6：Cross-Encoder 精排重排序

**对应需求**：R-RAG12
**目标**：在 RRF 粗排融合后增加 Cross-Encoder 精排环节。当前混合检索 + 查询改写 + LLM 重排序链路已打通，但 Top-K 噪音仍是最大瓶颈（Precision@5 仅 0.2420）。精排是解决 Precision 问题的关键突破口。

### 8.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| Cross-Encoder 模型 | `BAAI/bge-reranker-v2-m3`（推荐） | 中英多语言，约 0.6B 参数 |
| 推理后端 | Hugging Face Transformers + PyTorch | 原生 sequence-classification 接口，支持 CPU/GPU 与 FP16 |
| 精排策略 | 粗排 Top-20 → Cross-Encoder 逐对打分 → 按精排分降序 → Top-K | 业界标准流程 |
| 降级策略 | Reranker 不可用时跳过精排，返回 RRF 结果 | 不中断检索 |

### 8.2 架构设计

```text
用户查询
  ↓
rewrite_query() → HyDE (Phase 7) → 多路召回
  ↓
RRF 粗排融合 (Top-20)
  ↓
Query overlap / metadata / business 规则粗排
  ↓
Cross-Encoder 精排 (query × 每个 passage)
  ↓  精排分 + raw_similarity_score 保留
Top-K 结果 → trim_rag_context() → LLM
```

**关键设计**：精排分数存入 `rerank_score` 字段，原 `raw_similarity_score` 保留不动，确保下游的 `trim_rag_context()` 和 metadata 加权仍可用原始语义分数。

### 8.3 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `mcp/reranker.py` | `CrossEncoderReranker` 类：模型加载、`rerank(query, passages) → List[float]`、超时降级 |
| 修改 | `mcp/rag_retrieval_policy.py` | 共享生产检索主链路接入 BGE 最终语义精排与 trace |
| 修改 | `api/main.py` / `mcp/document_skills.py` | 启动时预热模型，避免首请求冷加载降级 |
| 修改 | `.env.example` / Compose | 增加 rollout、模型、设备、超时和预热配置项 |
| 新增 | `docker-compose.reranker-gpu.yml` | RTX/CUDA 显式启用覆盖，持久化 Hugging Face 模型缓存 |
| 修改 | `requirements.txt` | 显式声明 Transformers 与 PyTorch 推理依赖 |
| 新增 | `tests/test_reranker.py` | 精排单元测试（覆盖正常、超时、模型缺失降级） |

### 8.4 关键代码接口

```python
# mcp/reranker.py
class CrossEncoderReranker:
    def __init__(self, model_key: str = "bge-reranker-v2-m3", device: str = "cpu"):
        ...

    def rerank(self, query: str, passages: List[str]) -> List[float]:
        """返回每个 passage 的精排分数（0-1 之间）。"""
        ...

    async def rerank_async(self, query: str, items: List[Dict], timeout: float = 3.0) -> List[Dict]:
        """异步精排，超时返回原结果。"""
        ...

# mcp/hybrid_retriever.py — 集成
class HybridRetriever:
    def __init__(self, ..., reranker: Optional[CrossEncoderReranker] = None):
        ...

    async def search(self, query, top_k=10, use_reranker=True, ...):
        fused = rrf_fuse(lexical_results, semantic_results, top_k=top_k * 2)  # 取 Top-20
        if use_reranker and self._reranker:
            fused = await self._reranker.rerank_async(query, fused)
        return fused[:top_k]
```

### 8.5 评测验证

```powershell
# 新增 variant
python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank_cross_encoder --output reports/rag_quant_cross_encoder.json --skip-generate
python scripts/compare_rag_quant_reports.py --baseline reports/rag_quant_after.json --after reports/rag_quant_cross_encoder.json --output reports/rag_quant_comparison.md
```

**通过线**：
- NDCG@5 不低于当前 `hybrid_rewrite_rerank` variant
- Context Precision@5 有显著提升（目标 ≥ 0.35）
- 精排延迟 < 500ms（20 passages）
- 降级模式不影响检索可用性

---

## 9. Phase 7：HyDE + 查询改写增强

**对应需求**：R-RAG13
**目标**：在现有 `rewrite_query()` 基础上增加 HyDE 假设文档生成和查询增强（实体识别、指代消解、多跳拆解），解决短查询和口语化查询的检索效果差的问题。

### 9.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| HyDE 生成器 | 复用 DeepSeek LLM（轻量模型即可） | 在现有 LLM 链路中增加一步，无需新模型 |
| 查询增强 | LLM prompt 驱动 | 实体识别、指代消解、时间归一化通过结构化 prompt 引导 |
| 多跳拆解 | LLM 拆解 + 链式检索 | 识别"先查 A 再查 B"模式 |

### 9.2 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `core/query_enhancer.py` | `QueryEnhancer` 类：HyDE 生成、实体识别、指代消解、多跳拆解 |
| 修改 | `mcp/tool_manager.py` | `search_with_rewrite()` 中编排 HyDE + 查询增强步骤 |
| 修改 | `.env.example` | 增加 `HYDE_ENABLED` 配置项 |
| 新增 | `tests/test_query_enhancer.py` | HyDE 生成/超时降级/多跳拆解测试 |

### 9.3 关键代码接口

```python
# core/query_enhancer.py
class QueryEnhancer:
    async def generate_hyde(self, query: str, timeout: float = 3.0) -> Optional[str]:
        """生成 100-200 字假设答案，超时返回 None。"""
        ...

    async def enhance_query(self, query: str, conversation_context: str = "") -> Dict:
        """查询增强：实体识别 + 指代消解 + 时间归一化 + 多跳拆解。"""
        ...

    async def decompose_multihop(self, query: str) -> List[str]:
        """多跳查询拆解为子查询链。"""
        ...
```

### 9.4 评测验证

```powershell
python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_hyde_rerank --output reports/rag_quant_hyde.json --skip-generate
```

**通过线**：
- 短查询（< 15 字）的 Recall@5 不低于长查询
- HyDE 超时降级不中断检索

---

## 10. Phase 8：上下文增强检索

**对应需求**：R-RAG14
**目标**：在 embed 前给每个 chunk 拼接 AI 生成的上下文描述，使每个 chunk 不再是孤立的文本片段。

### 10.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| 上下文生成 | LLM（复用 DeepSeek） | 每个 chunk 生成 50-100 字上下文描述 |
| 缓存策略 | chunk metadata 持久化 | 上下文描述保存在 SQLite，重建索引时复用 |
| 影响范围 | 文档入库流程（Worker） | 可选步骤，通过环境变量开关 |

### 10.2 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `core/contextual_chunker.py` | `enrich_chunk_with_context()` 方法 |
| 修改 | `workers/document_worker.py` | 入库流程中增加上下文增强步骤（可选） |
| 修改 | `mcp/document_knowledge_base.py` | embed 时拼接上下文前缀 |
| 修改 | `.env.example` | 增加 `CONTEXTUAL_RETRIEVAL_ENABLED` |

### 10.3 关键设计

```python
# core/contextual_chunker.py
async def enrich_chunk_with_context(
    chunk_text: str,
    doc_title: str,
    section_title: str,
    chunk_index: int,
    total_chunks: int,
    prev_chunk_summary: str = "",
    next_chunk_summary: str = "",
) -> str:
    prompt = f"""为以下文档片段生成简洁的上下文描述（50-100字），说明：
1. 该片段所属文档的名称和类型
2. 该片段在文档中的位置（章节）
3. 该片段的主要内容和作用

文档标题：{doc_title}
章节标题：{section_title or '无'}
片段位置：第 {chunk_index+1}/{total_chunks} 段

片段内容：
{chunk_text}
"""
    context_desc = await llm_call(prompt)
    return f"[上下文：{context_desc}] {chunk_text}"
```

---

## 11. Phase 9：Small-to-Big 句子窗口检索

**对应需求**：R-RAG15
**目标**：用句子级粒度建索引（检索更精准），检索命中后展开到段落级父 chunk 返回（上下文更完整）。

### 11.1 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `core/sentence_window_chunker.py` | 句子级切分 + 父 chunk 映射 + `window_size` 可配置 |
| 修改 | `mcp/document_knowledge_base.py` | 支持句子级索引 + `parent_chunk_id` 回源 |
| 修改 | `workers/document_worker.py` | 入库流程支持双模式（chunk/sentence_window） |
| 新增 | `tests/test_sentence_window_chunker.py` | 切分粒度、窗口扩展、边界条件测试 |

### 11.2 关键设计

```python
# core/sentence_window_chunker.py
def chunk_to_sentence_windows(
    text: str,
    window_size: int = 2,
) -> Tuple[List[str], List[str], Dict[str, str]]:
    """
    Returns:
        sentences: 句子级索引文本列表
        parent_chunks: 段落级父 chunk 列表
        sentence_to_parent: {sentence_hash: parent_chunk_hash} 映射
    """
    # 1. 按段落切分 → 段落作为 parent chunk
    # 2. 每个段落内按句子切分 → 句子作为索引单元
    # 3. 建立 sentence → parent 映射
    ...

# 检索时：
# 1. 在 sentences collection 中做向量检索
# 2. 命中 sentence → 查 sentence_to_parent 映射
# 3. 返回 parent_chunk（含窗口上下文）而非原始句子
```

---

## 12. Phase 10：命题级索引

**对应需求**：R-RAG16
**目标**：颠覆固定长度 chunking，将文档转换为原子命题后索引。这是 DocFlow 的"杀手级差异化"能力。

### 12.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| 命题提取 | LLM（DeepSeek） | 需要理解语义，规则引擎无法完成 |
| 索引存储 | 独立 ChromaDB collection `documents_propositions` | 与 chunk 索引共存，按查询类型路由 |
| 成本控制 | 文档长度阶梯定价 | 短文档全量提取，长文档降级普通 chunking |

### 12.2 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `core/proposition_extractor.py` | `extract_propositions(text) → List[Proposition]` |
| 新增 | `mcp/proposition_index.py` | 命题级 ChromaDB collection 管理 |
| 修改 | `workers/document_worker.py` | 入库流程支持命题索引模式 |
| 修改 | `.env.example` | 增加 `PROPOSITION_INDEXING_ENABLED`、`PROPOSITION_MAX_DOC_CHARS` |
| 新增 | `tests/test_proposition_extractor.py` | 命题提取质量、成本控制、降级策略测试 |

### 12.3 关键设计

```python
@dataclass
class Proposition:
    id: str                    # 命题唯一 ID
    text: str                  # 自包含的原子命题
    source_chunk_id: str       # 原文 chunk 引用
    doc_id: str
    entities: List[str]        # 涉及的实体
    fact_type: str             # date | amount | rule | definition | ...
    confidence: float          # LLM 提取置信度

async def extract_propositions(
    chunks: List[Dict],
    max_chars: int = 50000,
) -> List[Proposition]:
    """从文档 chunks 中提取原子命题。
    
    成本控制：文档超过 max_chars 时仅对前 N 个 chunks 做命题提取，
    剩余部分使用普通 chunking。
    """
```

### 12.4 双索引路由策略

```text
用户查询 → Query Router
  ├─ 精确事实查询（"违约金比例是多少"） → 命题索引（documents_propositions）
  ├─ 概括性查询（"这个文档讲了什么"）  → 普通 chunk 索引（documents）
  └─ 混合查询                            → 双索引并行 → 合并去重
```

---

## 13. Phase 11：Self-RAG / Agentic RAG

**对应需求**：R-RAG17
**目标**：让 DocFlow 的 ReAct Agent 获得检索质量自评能力，自主决定检索策略。这是 DocFlow "Agent 基因"的自然延伸。

### 13.1 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| 检索质量评估 | ReAct Agent Think 阶段内嵌 | 不需要额外模型，复用 Agent 的推理能力 |
| 决策框架 | Reflection Token 模式（简化版） | Agent 在 Thought 中输出结构化评估 |
| 检索策略切换 | Agent Tool Calling | 利用现有 ReAct 循环的 tool use 能力 |

### 13.2 文件变更清单

| 操作 | 文件 | 说明 |
|---|---|---|
| 新增 | `core/retrieval_critic.py` | `RetrievalCritic`：检索质量自评 + 策略推荐 |
| 修改 | `agents/base.py` | ReAct 循环中注入 Critic 评估步骤 |
| 修改 | `agents/orchestrator.py` | System prompt 中增加 Self-RAG 行为指令 |
| 修改 | `.env.example` | 增加 `SELF_RAG_ENABLED` |

### 13.3 关键设计

```python
# core/retrieval_critic.py
class RetrievalCritic:
    async def assess(self, query: str, results: List[Dict], context: Dict) -> CriticResult:
        """评估检索质量并推荐下一步动作。
        
        Returns:
            CriticResult(
                verdict: "accept" | "retry_rewrite" | "switch_mode" | "web_search" | "insufficient",
                relevant_count: int,
                confidence: float,
                reasoning: str,
                suggested_action: str,
            )
        """
        ...

# ReAct 循环集成（agents/base.py）
# Thought 阶段增加检索质量评估：
#
# 检索完成后：
#   Critic.assess(query, search_results) → verdict
#   if verdict == "accept":     → 生成答案
#   elif verdict == "retry":    → 改写查询重搜（最多 2 次）
#   elif verdict == "web_search": → 调用 web_search 工具
#   elif verdict == "insufficient": → 告知用户"文档信息不足"
```

### 13.4 Self-RAG 与现有 R-RAG06 的分工

| 能力 | R-RAG06 缺口检测 | R-RAG17 Self-RAG |
|---|---|---|
| 评估维度 | 静态：分数阈值、来源数 | 动态：LLM 语义判断相关性 |
| 触发时机 | 检索后自动触发 | Agent 自主决定何时触发 |
| 决策方式 | 规则匹配 | LLM 推理 |
| 策略切换 | 预定义策略（改 top_k、改模式） | Agent 自主选择工具和策略 |
| 关系 | 基础层 | 增强层（依赖 R-RAG06 但不替代） |

---

## 14. 第二波升级（Phase 6-11）实施优先级

按照"影响力 × 实现成本"排序：

| 优先级 | Phase | 需求 | 理由 |
|---|---|---|---|
| **P0 第一波** | Phase 6 | Cross-Encoder 精排 | 低投入（1-2d），直接解决当前最大瓶颈（Precision） |
| **P0 第一波** | Phase 7 | HyDE + 查询增强 | 低投入（1-2d），解决短查询/口语化查询效果差 |
| **P1 第二波** | Phase 11 | Self-RAG | Agent 基因适配，提升整体智能感（2-3d） |
| **P1 第二波** | Phase 8 | 上下文增强检索 | Anthropic 验证方案，国内稀缺（1-2d） |
| **P2 第三波** | Phase 9 | Small-to-Big | 中等投入，需重建索引（1d） |
| **P2 第三波** | Phase 10 | 命题级索引 | 高投入（2-3d），杀手级差异化但需成本控制 |

> ⚠️ **Phase 6 和 Phase 7 建议作为同一批次上线**：精排解决 Precision 问题，HyDE 解决 Recall 问题，二者互补且互不冲突。

---

## 15. 文件变更总览（更新）

| Phase | 新增文件 | 修改文件 | 测试文件 |
|---|---|---|---|
| Phase 0 | 已落地：`evaluation/retrieval_metrics.py`、`evaluation/rag_quant_metrics.py`、`evaluation/retrieval_eval_cases.json`、`scripts/run_retrieval_eval.py`、`scripts/generate_eval_data.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py`、`scripts/calibrate_min_score.py`；R-SE00 增加 service-path、provenance、stability 和 case Diff | 已落地：`evaluation/retrieval_eval_cases.json` 扩展 gold facts / answer checks | 已落地：`tests/test_retrieval_metrics.py`、`tests/test_rag_quant_metrics.py`、`tests/test_rag_online_alignment.py`、`tests/test_rag_retrieval_policy.py` |
| Phase 0.5 | 已落地：`core/chunk_utils.py`、`scripts/migrate_embeddings.py` | 已落地：`mcp/knowledge_base.py`、`mcp/document_knowledge_base.py` 统一委托并将索引入口默认统一到 `chunk_size=600` / `chunk_overlap=60` | 已落地：`tests/test_chunk_utils.py` |
| Phase 1 | — | `mcp/knowledge_base.py`、`mcp/document_knowledge_base.py`、`.env.example`、`docker-compose.yml` | — |
| Phase 2 | 已落地：`core/embedding_factory.py`、`scripts/migrate_embeddings.py`、`scripts/calibrate_min_score.py` | 已落地：`mcp/knowledge_base.py`、`mcp/document_knowledge_base.py`、`requirements.txt`、`.env.example`；待补：`memory/agent_memory.py`、`memory/conversation_memory.py`、`Dockerfile` 校验 | `tests/test_embedding_fix.py` |
| Phase 3 | 已落地：`mcp/hybrid_retriever.py`、`mcp/bm25_index.py`、`scripts/build_bm25_index.py` | 已落地：`api/main.py` 的 `knowledge_search` 混合检索、`mcp/document_skills.py` 的 `doc_search` 混合检索、`workers/document_worker.py` BM25 刷新、`agents/base.py` 并发、`requirements.txt` | 已落地：`tests/test_hybrid_retriever.py`、`tests/test_tool_concurrency.py`、`tests/test_document_knowledge_base.py`、`tests/test_document_worker_ingest.py` |
| Phase 3.5 | 已落地：`mcp/rag_query_router.py`、`tests/test_rag_precision_router.py` | 已落地：`evaluation/rag_quant_metrics.py`、`evaluation/retrieval_metrics.py`、`scripts/generate_eval_data.py`、`scripts/run_rag_quant_eval.py`、`scripts/compare_rag_quant_reports.py`；暂未接入生产 `mcp/hybrid_retriever.py`、`mcp/document_skills.py`、`api/main.py` | `tests/test_rag_quant_metrics.py`、`tests/test_rag_precision_router.py` |
| Phase 4 | `mcp/conflict_detector.py` | `mcp/document_knowledge_base.py`、`mcp/knowledge_base.py`、`agents/react_executor.py` | `tests/test_conflict_detector.py` |
| Phase 5 | `agents/context_compactor.py`（详见 DG Plan §3.1） | `agents/execution_router.py`、`agents/orchestrator.py`、`mcp/tool_manager.py`、`core/llm_client.py`、`agents/base.py`、`.env.example` | `tests/test_resource_aware_routing.py` |
| Phase 6 | `mcp/reranker.py` | `mcp/hybrid_retriever.py`、`mcp/tool_manager.py`、`.env.example` | `tests/test_reranker.py` |
| Phase 7 | `core/query_enhancer.py` | `mcp/tool_manager.py`、`.env.example` | `tests/test_query_enhancer.py` |
| Phase 8 | `core/contextual_chunker.py` | `workers/document_worker.py`、`mcp/document_knowledge_base.py`、`.env.example` | `tests/test_contextual_chunker.py` |
| Phase 9 | `core/sentence_window_chunker.py` | `mcp/document_knowledge_base.py`、`workers/document_worker.py` | `tests/test_sentence_window_chunker.py` |
| Phase 10 | `core/proposition_extractor.py`、`mcp/proposition_index.py` | `workers/document_worker.py`、`.env.example` | `tests/test_proposition_extractor.py` |
| Phase 11 | `core/retrieval_critic.py` | `agents/base.py`、`agents/orchestrator.py`、`.env.example` | `tests/test_retrieval_critic.py` |

> ⚠️ **跨 Plan 共享文件说明**：
> - `agents/context_compactor.py` 和 `agents/base.py:_call_llm_with_tools()` 修改的主实现在 DG Plan Phase 1——RAG 方案不重复实现，直接消费 DG Plan 产物。
> - `core/llm_client.py`（trim_rag_context 常量）与 DG Plan §3.2（max_tokens_escalation）修改同一文件的不同区域，互不冲突，可独立实施。
>
> 共享文件的合并顺序（已落地基线 → 未来实施）：
> ```
> ✅ 已落地: RAG §5.7 并发执行（partition_tool_calls 已就绪于 agents/base.py:_handle_react()）
> 🔴 待实施: DG Phase 0（Hook 集成，基于并发结构插入 PreToolUse/PostToolUse 触发点）
> 🔴 待实施: DG Phase 1（Compactor + 恢复，替换 _manage_message_window 和 _call_llm_with_tools）
> 🟡 部分完成: RAG Phase 5 §7.1/7.2（AutoRouter P0 + trim_rag_context 已落地；预算接入、前端展示和 eval 待做）
> ```
> 实施任何一步前必须确认上一步已合并到当前分支，严禁跳过步骤直接覆盖。

---

## 16. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| ChromaDB Server 模式 Embedding 不生效 | 高 | 改用客户端显式传 `embeddings` 参数，绕过服务端默认模型（见 Phase 2 §4.1-4.2） |
| Phase 1 阈值在 Phase 2 后偏移 | 高 | Phase 2 后必须运行 `calibrate_min_score.py` 重新标定（见 Phase 2 §4.5） |
| Chunk 策略变动 + Embedding 切换双重重建耗时 | 中 | 合并为一次重建（Phase 0.5 + Phase 2 统一迁移脚本） |
| Embedding 切换导致召回下降 | 高 | Phase 0 基线先行，切换后立即对比；保留旧模型作为降级 |
| RAG 优化数据不可追溯 | 高 | 所有对外数字必须来自 `reports/rag_quant_comparison.md`；报告缺失时只允许写“已建立量化评测链路”，不得写提升百分比 |
| 忠实度评测被 LLM judge 波动影响 | 中 | 规则匹配优先；LLM/RAGChecker 只做不确定 case 复核，并记录 `judge_source` 与原始判断证据 |
| BM25 索引内存占用大（> 1GB） | 中 | 限制单 chunk 长度（≤ 1000 字）；文档量 > 50 万时考虑 Elasticsearch 替代 |
| jieba 分词对混合中英文文档分不准 | 中 | 保留原始空格分词作为补充；可配置分词策略 |
| RRF 融合分数与下游加权不兼容 | 中 | 每条结果保留 `raw_similarity_score` 字段，下游加权/修剪统一取该字段（见 Phase 3 §5.4） |
| Precision 优化过拟合 100 case | 高 | 必须输出 category breakdown；真实业务样本补充前只把目标写成阶段性离线目标，不写成生产泛化结论 |
| Metadata 稀疏导致过滤误伤 | 高 | filter 只在字段可信且 query 明确时启用；字段缺失必须降级到原检索结果，并在 trace 中标记 |
| 过度 lexical-heavy 导致语义查询召回下降 | 高 | query router 必须有 exact / semantic / fuzzy / conflict / refusal 分类测试；100 case 上 Recall@5 保持 `>= 0.97` |
| 冲突检测增加延迟（LLM 调用） | 低 | 设置 3s 超时；< 3 条结果不触发；Phase 4 默认关闭 |
| 模型路由导致简单查询质量下降 | 中 | 轻量模型仅在 `complexity < 0.3` 且规则引擎判定时启用；可环境变量关闭 |
| 两个 _chunk_text 实现不一致导致 BM25 索引歧义 | 高 | Phase 0.5 统一为 `core/chunk_utils.py`，Phase 3 之前必须完成 |
| 并发检索中单路失败导致整体失败 | 中 | `asyncio.gather(return_exceptions=True)`，单路失败不影响其他路；全部失败时降级串行 |
| 工具结果落盘 scratchpad 无限增长 | 低 | scratchpad 按 request 生命周期清理；单 key 最大 50KB；定期清理过期 key |
| 与 DG Plan 共享文件合并冲突 | 高 | `agents/base.py:_handle_react()` 和 `core/llm_client.py` 被两个 Plan 同时修改。合并顺序：RAG §5.7（并发执行）→ DG Phase 0（Hook 集成）→ DG Phase 1（Compactor + 恢复）。实施 DG 时必须基于 RAG §5.7 已落地的代码基线，不可覆盖后重新实现。详见 DG Plan §7。 |
| Reranker 模型本地化部署延迟/资源不足 | 中 | 默认使用 CPU 推理；GPU 不可用时自动降级为无精排模式；提供 LLM-as-Reranker 备选方案（Phase 6） |
| HyDE 生成超时阻塞检索 | 中 | 设置 3s 超时；超时回退原始查询；不影响检索可用性（Phase 7） |
| 上下文增强 + Small-to-Big + 命题索引三重索引重建耗时 | 中 | Phase 8/9 索引重建合并；Phase 10 使用独立 collection 可并行；提供 dry-run 模式预估耗时 |
| 命题提取 LLM 成本过高 | 高 | 按文档长度阶梯定价（短文档全量，长文档降级）；提供 `PROPOSITION_MAX_DOC_CHARS` 上限；优先对高频查询文档做命题提取（Phase 10） |
| Self-RAG Critic 判断不准确导致检索退化 | 中 | Critic 独立于生成 Agent，可单独调优 prompt；提供 `SELF_RAG_ENABLED` 开关快速回退（Phase 11） |
