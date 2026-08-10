# 文档处理链路

日期：2026-07-28

本文档详解 DocFlow 的文档处理全链路，从上传到索引、摘要、关键词抽取和 RAG 问答的全流程。

---

## 一、链路总览

```text
POST /documents/upload
  → 文件保存到 data/uploads/
  → MySQL 写入 document_tasks（状态=pending）
  → Redis Stream docflow:jobs 发布任务

DocumentWorker（Redis Stream 消费）
  → 结构化解析（PDF/DOCX/PPTX/XLSX/TXT/MD/JSON）
  → 按 ParsedBlock 切片并保留 page/sheet/cell/block locator
  → 向量化（ChromaDB embedding）
  → 写入 ChromaDB documents collection
  → SAG 开启时发布相同 source_chunk_id 的派生索引
  → BM25 索引刷新
  → 生成摘要（LLM）
  → 抽取关键词（LLM）
  → 更新 document_tasks（状态=completed）

POST /documents/chat
  → disabled: ChromaDB + BM25/RRF control
  → shadow/enforce: SAG scoped candidate → ChromaDB 权威回填
  → 可选 Reranker
  → LLM 生成回答（带 sources 证据）
```

---

## 二、上传与解析

### 2.1. 支持的文件格式

| 格式 | 解析器 | 说明 |
|---|---|---|
| `.txt` | 直接读取 | UTF-8 解码 |
| `.md` | 直接读取 | Markdown 文本 |
| `.json` | JSON 解析 | 结构化数据提取 |
| `.pdf` | pypdf | 文本层抽取 |
| `.docx` | python-docx | 段落级文本抽取 |
| `.pptx` | python-pptx | 幻灯片文本抽取 |

### 2.2. 异步任务流程

```python
# POST /documents/upload 流程
1. 验证文件类型和大小
2. 生成 doc_id（UUID）
3. 保存原始文件到 data/uploads/{doc_id}/{filename}
4. MySQL 写入 document_tasks（status=pending, doc_id, filename, ...）
5. Redis XADD docflow:jobs {doc_id, action=ingest}
6. 返回 {"doc_id": ..., "status": "pending"}
```

### 2.3. DocumentWorker 处理

```python
# workers/document_worker.py
async def process_ingest_task(task):
    doc_id = task["doc_id"]
    
    # 1. 更新状态 → processing
    update_task_status(doc_id, "processing")
    
    # 2. 解析文档文本
    text = parse_document(file_path, file_type)  # pdf/docx/pptx/txt/md/json
    
    # 3. 文本切片
    chunks = chunk_text(text, chunk_size=..., overlap=...)
    
    # 4. 向量索引
    for chunk in chunks:
        chroma_collection.add(
            ids=[chunk_id],
            documents=[chunk],
            metadatas=[{doc_id, chunk_index, ...}]
        )
    
    # 5. BM25 索引刷新
    refresh_bm25_index(doc_id)

    # 5.5 可选 SAG 派生索引（沿用上述 chunk，不重新解析/切片）
    publish_canonical_chunks_to_sag(doc_id)
    
    # 6. 生成摘要（LLM）
    summary = await llm_summarize(text)
    
    # 7. 抽取关键词（LLM）
    keywords = await llm_extract_keywords(text)
    
    # 8. 更新状态 → completed
    update_task_status(doc_id, "completed", summary=summary, keywords=keywords)
```

### 2.4. 任务状态机

```text
pending → processing → completed
                     → failed（含 error_message）
```

终态失败会清理已发布的 SAG 派生数据；删除文档时先删除 SAG，再删除 MySQL/ChromaDB 权威数据。`enforce` 或 `SAG_RAG_INDEX_REQUIRED=1` 下 SAG 清理失败会阻断删除，避免静默不一致。

---

## 三、文本切片策略

```python
# 切片参数（可配置）
CHUNK_SIZE = 1000       # 每块最大字符数
CHUNK_OVERLAP = 200     # 块间重叠字符数
CHUNK_SEPARATORS = ["\n\n", "\n", "。", ".", " "]  # 优先按段落/句子边界切
```

切片时保留元数据：`doc_id`、`chunk_index`、`start_char`、`end_char`、`page_number`（PDF）。

---

## 四、文档检索

### 4.1. doc_search Skill

```python
# mcp/document_skills.py
async def doc_search(query, doc_id=None, top_k=5):
    # 1. ChromaDB 向量检索
    vector_results = chroma_collection.query(
        query_embeddings=[embed(query)],
        n_results=top_k,
        where={doc_id_filter}  # 可选
    )
    
    # 2. BM25 关键词检索
    bm25_results = bm25_index.search(query, top_k)
    
    # 3. RRF 融合
    merged = reciprocal_rank_fusion(vector_results, bm25_results)
    
    # 4. 返回 Top-K
    return merged[:top_k]
```

### 4.2. 文档问答

`POST /documents/chat` 结合文档检索 + RAG 生成：

```text
用户 query + doc_id
  → doc_search(query, doc_id)
  → 构建 RAG 上下文（Top-K 片段 + 元数据）
  → LLM 生成回答
  → 返回 answer + sources
```

sources 包含：`doc_id`、`chunk_index`、`text_preview`、`media_id`（媒体抽取）、`modality`（音频/图片/文本）。

---

## 五、文档 Skills

| Skill | 功能 | LLM 调用 |
|---|---|---|
| `doc_search` | 检索文档片段 | 否（仅检索） |
| `doc_summarize` | 生成文档摘要 | 是 |
| `doc_keywords` | 抽取关键词 | 是 |
| `doc_proofread` | 文档纠错 | 是 |

---

## 六、状态查询

```python
# GET /documents/{doc_id}
{
    "doc_id": "...",
    "filename": "report.pdf",
    "status": "completed",  # pending | processing | completed | failed
    "file_type": "pdf",
    "file_size": 1024000,
    "chunk_count": 45,
    "summary": "这是一份关于...",
    "keywords": ["关键词1", "关键词2"],
    "created_at": "2026-06-25T10:00:00Z",
    "updated_at": "2026-06-25T10:05:00Z"
}
```

---

## 七、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CHUNK_SIZE` | 1000 | 文本切片大小 |
| `CHUNK_OVERLAP` | 200 | 切片重叠大小 |
| `MAX_FILE_SIZE_MB` | 50 | 上传文件大小上限 |
| `DOCUMENT_WORKER_CONCURRENCY` | 3 | Worker 并发数 |
| `XLSX_INGEST_ENABLED` | 0 | XLSX 入库开关；门禁通过前保持关闭 |
| `PDF_OCR_INGEST_ENABLED` | 0 | 扫描/混合 PDF 逐页 OCR 开关 |
| `PDF_OCR_MIN_TEXT_CHARS_PER_PAGE` | 40 | 低文本页判定阈值 |
| `PDF_OCR_DPI` | 200 | PDF OCR 渲染 DPI |
| `DOCUMENT_MAX_PAGES` | 500 | 单文档页数预算 |

### 7.1 结构化解析和失败合同

`core/document_text_extractor.py` 返回 `ParsedDocument` 和 `ParsedBlock`。XLSX 记录公式、显示值、合并单元格与隐藏状态；PDF 按页抽取，开启 OCR 后只渲染低文本页。Worker 禁止把空文本当作成功，并将 `DOCUMENT_XLSX_DISABLED`、`DOCUMENT_OCR_PROVIDER_UNAVAILABLE`、`DOCUMENT_PDF_ENCRYPTED`、`DOCUMENT_PAGE_LIMIT_EXCEEDED` 等稳定错误码写入 document/task。

`DocumentKnowledgeBase.index_parsed_document()` 逐结构块切分，不再从扁平文本反推定位；检索证据可透传 `block_id`、页码、段落索引、Sheet、单元格范围和 BBox。

---

## 八、相关文档

| 文档 | 说明 |
|---|---|
| [rag-retrieval.md](rag-retrieval.md) | RAG 检索体系详解 |
| [multimodal.md](multimodal.md) | 多模态处理 |
| [tool-framework.md](tool-framework.md) | 工具框架（Skills 注册） |
| [RAG_UPGRADE_PLAN.md](../plans/RAG_UPGRADE_PLAN.md) | RAG 升级方案 |
| [DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md](../requirements/DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md) | 多格式解析与评测合同 |
