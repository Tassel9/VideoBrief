# RAG 检索体系

日期：2026-07-28

本文档详解 DocFlow 的 RAG 检索体系，包括混合检索架构、BM25+RRF 融合、中文 Embedding、Agent Memory RAG 和量化评测。

---

## 一、检索架构

```text
用户 query
  → IntentRecognizer（意图识别）
  → ToolRouter（工具预过滤）
  → DocumentSkillService
       ├─ disabled/control: ChromaDB 向量 + BM25 + RRF
       ├─ shadow: control 与 SAG 双跑，仍返回 control
       └─ enforce: SAG scoped vector/multi 候选
            → source_chunk_id
            → ChromaDB hydrate 权威文本
  → 可选 Reranker（metadata 软重排）
  → LLM 生成（带 sources 证据）
```

---

## 二、混合检索

### 2.1. ChromaDB 向量检索

```python
# 语义检索路径
results = chroma_collection.query(
    query_embeddings=[embed(query)],
    n_results=top_k,
    where={
        "tenant_id": tenant_id,      # 租户过滤
        "doc_id": doc_id,            # 可选：文档限定
        "media_id": media_id,        # 可选：媒体限定
    }
)
```

默认 Embedding 模型：`bge-large-zh-v1.5`（通过 `core/embedding_factory.py` 加载）。也支持 `bge-m3`、`stella-base-zh-v3-1792d`、`gte-Qwen2-7B-instruct`。

### 2.2. BM25 关键词检索

```python
# keywords/BM25 精确术语检索
bm25_results = bm25_index.search(
    query,           # jieba 分词后
    top_k=top_k,
    doc_id=doc_id,   # 可选：文档限定
)
```

文档/媒体入库后自动刷新 BM25 索引。

### 2.3. RRF 融合

```python
# Reciprocal Rank Fusion
def reciprocal_rank_fusion(vector_results, bm25_results, k=60):
    scores = {}
    for rank, item in enumerate(vector_results):
        scores[item.id] = scores.get(item.id, 0) + 1 / (k + rank + 1)
    for rank, item in enumerate(bm25_results):
        scores[item.id] = scores.get(item.id, 0) + 1 / (k + rank + 1)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)
```

RRF 融合语义相似度和精确术语匹配，互补优势：BM25 擅长精确术语（如 "第 3.2 条"）、ChromaDB 擅长语义相近表述。

---

## 三、检索范围过滤

每次检索携带 metadata filter，支持多维度组合：

| 过滤维度 | 字段 | 说明 |
|---|---|---|
| 租户 | `tenant_id` | 强制过滤（多租户环境） |
| 用户 | `user_id` | 用户级数据隔离 |
| 会话 | `conv_id` | 会话级上下文限定 |
| 文档 | `doc_id` | 单文档问答限定 |
| 媒体 | `media_id` | 媒体证据限定 |
| 来源类型 | `source_type` | document_chunk / media_extraction |

SAG 路径使用双层防线：sidecar 先从 MySQL `docflow_sag_chunk_scope` 得到服务端授权 chunk UUID，以 Elasticsearch `_id` allowlist + tenant routing 执行各阶段检索；DocFlow 客户端再校验 tenant/user/doc/media。缺少 `source_chunk_id` 或任何越权结果都会整批 fail closed。

### 3.1 SAG 不是证据源

SAG 的 MySQL/Elasticsearch 数据是可重建派生层。SAG 返回的内容字段不能直接进入回答；`DocumentKnowledgeBase.hydrate_sag_results()` 必须按 `source_chunk_id` 回填 ChromaDB 中的 DocFlow 原始 chunk，之后再执行阈值、rerank、上下文预算、拒答和 citations。

---

## 四、中文 Embedding

`core/embedding_factory.py` 提供统一的 Embedding 模型加载：

| 模型 | 维度 | 适用场景 |
|---|---|---|
| `bge-large-zh-v1.5` | 1024 | 通用中文（默认） |
| `bge-m3` | 1024 | 多语言混合 |
| `stella-base-zh-v3-1792d` | 1792 | 高精度中文 |
| `gte-Qwen2-7B-instruct` | 3584 | 指令感知嵌入 |

切换方式：设置 `EMBEDDING_MODEL_NAME` 环境变量。

---

## 五、Agent Memory RAG

Agent 执行过程中的工具观察结果自动写入 `agent_memory` ChromaDB collection：

```text
工具执行 → observation → 满足条件 → ChromaDB agent_memory 写入
```

后续对话通过 `agent_memory_search` 工具检索：

```python
# 语义检索 Agent Memory
memories = agent_memory_collection.query(
    query_embeddings=[embed(query)],
    n_results=top_k,
    where={"tenant_id": tenant_id, "user_id": user_id}
)
```

检索结果注入 system prompt 或上下文，让 Agent 具备跨会话记忆。

Memory 详情见 [memory.md](memory.md)。

---

## 六、RAG 问答链路

### 6.1. 标准文档问答

```text
POST /documents/chat {query, doc_id}
  → doc_search(query, doc_id, top_k=5)
  → 构建 RAG 上下文（片段 + 元数据）
  → LLM 生成 answer
  → 返回 {answer, sources}
```

### 6.2. sources 结构

```json
{
  "answer": "根据文档第3章...",
  "sources": [
    {
      "doc_id": "xxx",
      "chunk_index": 12,
      "text_preview": "...",
      "score": 0.89,
      "source_type": "document_chunk",
      "media_id": null
    },
    {
      "doc_id": "yyy",
      "chunk_index": 5,
      "text_preview": "...",
      "score": 0.76,
      "source_type": "media_extraction",
      "media_id": "m123",
      "modality": "audio"
    }
  ]
}
```

---

## 七、量化评测

### 7.1. 评测体系

100 条固定 RAG 量化 case，覆盖：

- 明确规则问题
- 多条件组合查询
- 边界条件
- 拒答测试
- 冲突规则
- 过期规则
- 城市/渠道隔离

### 7.2. 评测指标

| Arm | Recall@5 | Precision@5 | Context Recall@5 | Context Precision@5 | P95 ms |
|---|---:|---:|---:|---:|---:|
| current control | 0.9217 | 0.2260 | 0.8917 | 0.2780 | 73.40 |
| same-policy control | 0.9800 | 0.2360 | 0.9517 | 0.5158 | 41.07 |
| SAG vector | 0.9850 | 0.2400 | 0.9517 | 0.3607 | 247.92 |
| SAG multi | 0.9750 | 0.2340 | 0.9317 | 0.6035 | 6140.54 |

这是 2026-07-28 的 100 case 单次稳定性评测。SAG 自身收益必须相对 same-policy control 归因；当前没有候选通过质量、稳定性和延迟联合门禁。完整结果见 `reports/sag_rag_comparison.md`。

### 7.3. 运行评测

```bash
POST /eval/run
# 或
.venv\Scripts\python.exe evaluation/evaluator.py
```

---

## 八、查询路由（R-RAG11）

动态查询路由策略，根据 query 特征选择检索策略：

- 短 query + 关键词特征 → 偏重 BM25
- 长 query + 自然语言 → 偏重向量检索
- 元数据过滤优先 → metadata 软重排

注意：SAG 尚未形成相对 same-policy control 的可发布增益，生产检索链路继续默认使用现有 RRF 混合检索，`SAG_RAG_MODE` 保持 `disabled`。

---

## 九、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `EMBEDDING_MODEL_NAME` | bge-large-zh-v1.5 | Embedding 模型 |
| `CHROMA_HOST` | localhost | ChromaDB 地址 |
| `CHROMA_PORT` | 8000 | ChromaDB 端口 |
| `HYBRID_SEARCH_ENABLED` | 1 | 混合检索开关 |
| `RRF_K` | 60 | RRF 融合参数 |
| `SAG_RAG_MODE` | disabled | disabled/shadow/enforce |
| `SAG_RAG_STRATEGY` | multi | vector/multi/auto |
| `SAG_RAG_FALLBACK_TO_LEGACY` | 1 | 可回退故障返回 control；scope violation 不回退 |
| `SAG_RAG_INDEX_REQUIRED` | 0 | 索引/删除失败是否阻断权威操作 |

---

## 十、相关文档

| 文档 | 说明 |
|---|---|
| [RAG_UPGRADE_REQUIREMENT.md](../requirements/RAG_UPGRADE_REQUIREMENT.md) | RAG 升级需求 |
| [RAG_UPGRADE_PLAN.md](../plans/RAG_UPGRADE_PLAN.md) | RAG 升级方案 |
| [document-pipeline.md](document-pipeline.md) | 文档处理链路 |
| [memory.md](memory.md) | Memory 管理 |
| [SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md](../requirements/SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md) | SAG/MySQL 边界与验收 |
| [SAG_MYSQL_OPERATIONS_RUNBOOK.md](../SAG_MYSQL_OPERATIONS_RUNBOOK.md) | Shadow、健康、备份和回滚 |

---

## 十一、多格式评测与 R-SE00 隔离

多格式评测使用独立 `multidoc-eval-v1`，不复用路由/工具 `EvalCase`。`DocFlow-Paired-Bench` 固定为 30 个同源资料包、150 文件、120 个唯一问题和 600 条格式级记录，并按 `source_group_id` 做分区隔离。公开集仅作 smoke/release，禁止进入 Experience、自进化反馈或长期记忆。

Release Runner 走真实 upload/multimodal → Worker → index → `/documents/chat` → sources 链路，并要求 `DOCFLOW_RELATIONAL_BACKEND=mysql`、evaluation 专用 MySQL database、Chroma、BM25 和 Redis namespace。报告分别保存确定性评分、语义 Judge 和人工结果；case hash 不一致时拒绝 Control/Candidate 收益比较。

SAG 工程验证已经完成，但正式 Shadow/Canary 未执行。任何候选覆盖率只能描述 SAG 候选，不得直接写成最终检索、答案或生产收益。

现有 100 条 R-SE00 继续作为 `regression_forgetting`，其历史阈值与报告不因新 benchmark 改写。2026-07-15 已完成一轮真实多格式 Release 实跑，但 Precision、OCB 语义质量与人工签署门禁仍失败，因此 production 的 XLSX/扫描 PDF/RAG treatment flags 保持关闭；隔离开发栈启用 worksheet OCR、结构化 XLSX 查询和 RAG `enforce`，只用于整改与 paired Control/Treatment 评测。
