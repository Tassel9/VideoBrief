# DocFlow 多模态 RAG 基础加固 — 实施方案

日期：2026-06-22（2026-07-15 更新：扫描/拍照格式级评测已执行，媒体 ID 级 MM-RAG05 仍待完成）

> 2026-07-28 继承说明：当前媒体 Store 已迁移 MySQL，媒体 SAG index/delete lifecycle 已接入；SAG 不改变本计划的 ChromaDB 权威证据和 MM-RAG05 未完成边界。迁移细节见 `SAG_MYSQL_RAG_MIGRATION_PLAN.md`。

> 文档定位：多模态 RAG 第一批改动与 P2 评测扩展的详细实施方案，包含阶段划分、文件级改动清单和测试策略。
> 何时阅读：开始实施 MM-RAG01 ~ MM-RAG05 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/MULTIMODAL_RAG_FOUNDATION_REQUIREMENT.md`。

> 2026-07-15 状态说明：`DocFlow-Paired-Bench` 已通过真实链路覆盖扫描 PDF 与拍照图片，验证格式退化、回答、引用和作用域安全；但该 Schema 主要按文档 source/evidence 评分，尚未补齐 `expected_media_ids/gold_extraction_ids`，因此 MM-RAG05 仍为待实施，不能用本次格式评测替代媒体级检索验收。

---

## 1. 总体策略

### 1.1 实施原则

1. **修复优先于新增**：先修 MM-RAG02（字段透传）和 MM-RAG03（白名单 bug），这两项是已有链路的缺陷，不是新功能。
2. **确定性优先于智能**：上下文锚点用 metadata 拼接而非 LLM 生成，保证索引延迟稳定、结果可复现。
3. **不改索引结构**：不新建 ChromaDB collection、不换 embedding 模型、不改变分块策略。所有改动为增量逻辑，存量数据可继续使用；上下文锚点只对新入库或重建后的媒体 chunk 生效。
4. **每项独立可测**：每个 MM-RAG 改动完成后可单独测试验证，不依赖其他项。

### 1.2 阶段划分

```text
Phase 1 (1-2 天)   MM-RAG02 媒体字段透传          ← 修 bug，最小风险
                    MM-RAG03 文档范围媒体白名单过滤  ← 修 bug，安全层面
                    MM-RAG01 上下文锚点             ← 最高 ROI
                    MM-RAG04 关键词扩展             ← 可并行

Phase 1.5 (0.5 天)  测试验证                        ← 补覆盖
                    媒体检索 smoke test
                    doc_id / allowed_doc_ids 隔离测试
                    关键词命中测试

Phase 2 (可选)      MM-RAG05 媒体评测 case 支持       ← P0/P1 落地后补量化
```

---

## 2. Phase 1：第一批改动

### 2.1 MM-RAG02：媒体字段透传

**目标**：确保媒体审计字段在 hybrid 和 doc_id 路径下都能从检索结果顶层访问。

统一透传字段集：

```python
MEDIA_RESULT_FIELDS = (
    "media_id",
    "extraction_id",
    "source_type",
    "modality",
    "filename",
    "pipeline",
    "provider",
    "model",
    "user_id",
)
```

#### 2.1.1 HybridRetriever.rrf_fuse() 顶层字段保留

**文件**: `mcp/hybrid_retriever.py`，`rrf_fuse()` 函数

**改动点**：
- 融合结果 dict 中保留两路输入原有的 `MEDIA_RESULT_FIELDS`
- 字段来源优先级：已有顶层值 > 当前 item 顶层值 > 当前 item.metadata 值；不要假设词法路径一定更完整
- **注意**：BM25 路径的 item（来自 `_bm25_index.search()`）只有 `content` / `metadata` / `score` 三层，顶层无媒体字段。`_media_fields()` 通过 `meta.get(field)` 从 metadata 提取，覆盖此差异。但前提是 `BM25Index` 在 rebuild/refresh 时已将 `media_id`、`source_type` 等保留在 metadata 中（参见 §2.2.2 的 BM25 前提验证）

**具体改动**：

```python
# 在 rrf_fuse() 的融合 dict 构建阶段，两路合并时保留媒体字段
MEDIA_RESULT_FIELDS = (
    "media_id", "extraction_id", "source_type", "modality", "filename",
    "pipeline", "provider", "model", "user_id",
)

def _media_fields(item: dict) -> dict:
    meta = item.get("metadata") or {}
    return {
        field: item.get(field) or meta.get(field)
        for field in MEDIA_RESULT_FIELDS
        if item.get(field) or meta.get(field)
    }

for rank, item in enumerate(lexical_results):
    # ... 现有 RRF 分计算 ...
    if did not in fusion:
        fusion[did] = {
            # ... 现有字段 ...
            **_media_fields(item),
        }
    else:
        # 补充媒体字段（优先保留已有的）
        for field, value in _media_fields(item).items():
            fusion[did].setdefault(field, value)

for rank, item in enumerate(semantic_results):
    # 同理处理语义路径
```

#### 2.1.2 DocumentSkillService._format_search_item() 媒体字段透传

**文件**: `mcp/document_skills.py`，`_format_search_item()` 方法

**改动点**：
- 向量路径已有顶层提逻辑，保持不变
- hybrid 路径（经 `rrf_fuse()` 返回的 item）需：
  1. 若 `item["metadata"]` 中存在任一 `MEDIA_RESULT_FIELDS`，提到顶层
  2. 若 `item` 顶层已有媒体字段（来自 2.1.1 的改动），透传

```python
# 在 _format_search_item() 的 hybrid 路径分支中新增：
meta = item.get("metadata") or {}
for field in MEDIA_RESULT_FIELDS:
    value = item.get(field) or meta.get(field)
    if value not in (None, ""):
        formatted[field] = value
```

---

### 2.2 MM-RAG03：文档范围检索下的媒体白名单过滤

**目标**：`doc_id` 或 `allowed_doc_ids` 导致的文档范围召回中，`source_type=media_extraction` 的结果都必须受 `allowed_media_ids` 约束。

#### 2.2.1 DocumentKnowledgeBase.search() 白名单过滤

**文件**: `mcp/document_knowledge_base.py`，`search()` 方法

> 当前 `search_with_scores()` 已经接收 `allowed_media_ids` 并委托 `search()`，所以只要 `search()` 的过滤语义正确，hybrid vector 路径会继承该修复。实施时需要保留这个委托关系；如果后续把 `search_with_scores()` 改回独立 `_collection.query()`，必须同步调用同一过滤 helper。

**改动点**：
- 不直接改 Chroma 原始 `results`；当前 Chroma query 返回是二维结构（如 `results["metadatas"][0]`），已有 `_items_from_results()` 会先转成 item list
- 在 `_items_from_results()` 之后、`_prioritize_media_results()` 之前，对 item list 做过滤
- 过滤必须覆盖两个位置：
  - `doc_id` 直接查询后的 `items`
  - `not doc_id and allowed_doc_ids` 分支中，对每个 `allowed_doc_id` 查询得到的 `scoped_items`
- `allowed_media_ids=None` 表示未启用媒体会话约束；`allowed_media_ids=[]` 表示启用约束但当前会话没有可访问媒体，必须过滤掉所有媒体 item
- 只过滤 `source_type == "media_extraction"`；普通文档 chunk 保留
- 在 `search()` 入口处计算 `media_scope_enforced = allowed_media_ids is not None`；是否启用会话媒体作用域由调用方传 `None` 还是列表表达，不能再只看集合是否非空

```python
media_scope_enforced = allowed_media_ids is not None

def _filter_media_items_by_whitelist(
    self,
    items: List[Dict[str, Any]],
    allowed_media_ids: Optional[List[str]],
    *,
    enforce_media_scope: bool,
) -> List[Dict[str, Any]]:
    """对 source_type=media_extraction 的 item 执行会话媒体白名单过滤。"""
    if not enforce_media_scope:
        return items

    allowed = {
        str(item).strip()
        for item in (allowed_media_ids or [])
        if str(item).strip()
    }
    filtered: List[Dict[str, Any]] = []
    for item in items:
        meta = item.get("metadata") or {}
        source_type = item.get("source_type") or meta.get("source_type")
        if source_type != "media_extraction":
            filtered.append(item)
            continue

        media_id = str(item.get("media_id") or meta.get("media_id") or "")
        if media_id in allowed:
            filtered.append(item)
    return filtered

# search() 的 doc_id 直接查询分支：
results = self._collection.query(**kwargs)
items = self._items_from_results(results, threshold=threshold)
items = self._filter_media_items_by_whitelist(
    items,
    allowed_media_ids,
    enforce_media_scope=media_scope_enforced,
)
ordered_items = self._prioritize_media_results(query, items)

# search() 的 allowed_doc_ids 分支：
for allowed_doc_id in sorted(allowed_doc_set):
    scoped_items.extend(self._filter_media_items_by_whitelist(
        self._query_items(
            query=query,
            n_results=per_scope_recall,
            where={"doc_id": allowed_doc_id},
            threshold=threshold,
        ),
        allowed_media_ids,
        enforce_media_scope=media_scope_enforced,
    ))
```

#### 2.2.2 DocumentSkillService 确保 allowed_media_ids 传入

**文件**: `mcp/document_skills.py`

**改动点**：
- `_hybrid_search.vector_search()` 当前有 `allowed_media_ids=None if doc_id else allowed_media_ids`，需要改为 doc_id 场景也传入 `allowed_media_ids`
- `_hybrid_search.bm25_search()` 当前在 `doc_id` 分支只按 `doc_id` 过滤；需要继续对 `source_type=media_extraction` 的 item 应用同一白名单语义
  - **前提验证**：`DocumentSkillService.refresh_hybrid_index()` 通过 `DocumentKnowledgeBase.get_all_documents()` 调用 `BM25Index.build()`；当前 `BM25Index.build()` 会原样保存 `metadata`，因此应能保留 `media_id`、`source_type` 等字段。实施时用测试固定这个前提，不要新增或引用当前不存在的 BM25 构建入口
  - 过滤 helper 可抽成模块级函数（如 `mcp/document_skills.py` 中的 `_filter_media_items_by_whitelist()`），供 `_hybrid_search` 和 KB 两处复用，避免 `DocumentSkillService` 直接依赖 KB 私有方法
- `_item_matches_scope()` 当前是 `doc_id OR media_id`；需改为：
  - `source_type == "media_extraction"` 且启用媒体作用域时，只允许 `media_id in allowed_media_ids`
  - 非媒体 item 才按 `doc_id in allowed_doc_ids` 放行
  - 这覆盖 `not doc_id` 的 BM25 会话范围搜索，避免媒体因文档 ID 命中而绕过白名单
- `search_handler` 中非 hybrid 的直接 `self._kb.search(...)` fallback 也要传入 `allowed_doc_ids` / `allowed_media_ids`，不能只在非 doc_id 场景生效
- 确保 `session_media_ids` → `allowed_media_ids` 的映射在 doc_id 场景下也生效；空列表必须原样传入，不能转成 `None`
- 增加 `media_scope_enforced` 布尔变量：需要在 `DocumentSkillService` 新增私有 helper `_context_value(context, key)`（返回 `context.get(key)` 原始值，不做 list 转换，与已有的 `_context_list` 区分）；`media_scope_enforced = bool(conv_id) or self._context_value(context, "session_media_ids") is not None`。传给 KB/hybrid 的值应为 `allowed_media_ids if media_scope_enforced else None`，这样才能区分 legacy direct 调用和会话内无媒体

```python
# handler 中先保留作用域语义：
media_scope_enforced = bool(conv_id) or self._context_value(context, "session_media_ids") is not None
scoped_allowed_media_ids = allowed_media_ids if media_scope_enforced else None

# fallback vector search：无论是否有 doc_id，都传递白名单语义
search_kwargs.update({
    "allowed_doc_ids": allowed_doc_ids,
    "allowed_media_ids": scoped_allowed_media_ids,
})

# vector path：去掉 doc_id 下清空白名单的逻辑
allowed_media_ids=scoped_allowed_media_ids,

# BM25 doc_id path：doc_id 过滤后继续执行媒体白名单过滤
if doc_id:
    items = [
        item for item in items
        if str((item.get("metadata") or {}).get("doc_id") or "") == str(doc_id)
    ]
    items = _filter_media_items_by_whitelist(
        items,
        scoped_allowed_media_ids,
        enforce_media_scope=media_scope_enforced,
    )
```

`_item_matches_scope()` 的核心判断（以下保留原 `user_id / tenant_id / conv_id` 回退检查不变，仅修改 `allowed_doc_set or allowed_media_set` 分支）：

```python
source_type = meta.get("source_type") or item.get("source_type")
media_id = str(meta.get("media_id") or item.get("media_id") or "")
doc_id = str(meta.get("doc_id") or item.get("doc_id") or "")
media_scope_enforced = allowed_media_ids is not None

if source_type == "media_extraction" and media_scope_enforced:
    return bool(media_id and media_id in allowed_media_set)
if allowed_doc_set or allowed_media_set:
    return bool(
        (doc_id and doc_id in allowed_doc_set)
        or (media_id and media_id in allowed_media_set)
    )
# 以下保留原 user_id / tenant_id / conv_id 回退检查（不变）
if user_id and str(meta.get("user_id") or "") != str(user_id):
    return False
if tenant_id and str(meta.get("tenant_id") or "default") != str(tenant_id):
    return False
return True
```

---

### 2.3 MM-RAG01：媒体 chunk 上下文锚点

**目标**：在 `index_media_extraction()` 写入时给每个 chunk 拼接确定性上下文前缀。

#### 2.3.1 前缀生成函数

**文件**: `mcp/document_knowledge_base.py`，新增私有方法

**改动点**：

```python
def _build_media_chunk_prefix(
    self,
    metadata: dict,
    chunk_index: int,
    total_chunks: int,
) -> str:
    """为媒体 chunk 构建确定性上下文前缀。
    
    规则：纯 metadata 拼接，不调用 LLM。最终前缀 ≤300 字符。
    """
    def field(name: str, default: str = "unknown", limit: int = 80) -> str:
        value = " ".join(str(metadata.get(name) or default).split())
        return value[:limit]

    doc_title = field("document_title", metadata.get("title") or metadata.get("filename") or "未知文档", 100)
    modality = field("modality", "unknown", 30)
    pipeline = field("pipeline", "unknown", 40)
    provider = field("provider", "unknown", 40)
    filename = field("filename", "unknown", 100)
    created_at = field("created_at", "", 40)
    
    prefix = (
        f"[文档: {doc_title}]\n"
        f"[来源: media_extraction, 模态: {modality}, 引擎: {pipeline}/{provider}]\n"
        f"[原始文件: {filename}"
    )
    if created_at:
        prefix += f", 时间: {created_at}"
    prefix += f"]\n[chunk {chunk_index}/{total_chunks}]\n\n"
    
    # 最终截断保护，避免长文件名或异常 metadata 撑爆前缀。
    if len(prefix) > 300:
        prefix = (
            f"[文档: {doc_title[:80]}]\n"
            f"[模态: {modality}, {pipeline}]\n"
            f"[{filename[:80]}][{chunk_index}/{total_chunks}]\n\n"
        )
    if len(prefix) > 300:
        prefix = prefix[:298] + "\n\n"
    return prefix
```

#### 2.3.2 index_media_extraction() 接入

**文件**: `mcp/document_knowledge_base.py`，`index_media_extraction()` 方法

**改动点**：
- 在 `index_media_extraction()` 签名中新增可选 `document_title: str = ""`，用于写入 metadata，不影响现有调用方
- 仍按当前逻辑先对 `text` 参数分块；不要引入不存在的 `_extraction_text`
- 分块循环中，在 `docs.append(...)` 前对每个 chunk 文本拼上前缀：
  ```python
  metadata["document_title"] = document_title or filename or media_id
  prefix = self._build_media_chunk_prefix(metadata, i + 1, total)
  chunk_text = prefix + chunk
  docs.append(chunk_text)
  ```
- chunk text 带前缀一起送入 ChromaDB（embedding 自动覆盖前缀文本）
- `records[].text_preview` 应使用拼接后的 `chunk_text[:240]`，便于审计锚点是否生效

#### 2.3.3 上游调用方适配

**文件**: `api/main.py`，`_index_media_extraction_for_rag()` 函数（约 L4635）

**改动点**：
- 确保传入 `DocumentKnowledgeBase.index_media_extraction()` 的 metadata 包含：
  - `document_title`：通过 `asset["doc_id"]` 调用 `_document_store.get_document(doc_id)` 获取文档标题；取不到时回退到 `asset["filename"]` / `media_id`
  - `filename`：原始文件名
  - `created_at`：由 `index_media_extraction()` 内当前时间生成即可；如后续要用抽取表时间，可再新增显式参数
  - `modality` / `pipeline` / `provider`：已有，检查是否完整

```python
doc_title = ""
doc_id = str(asset.get("doc_id") or "")
if doc_id and _document_store is not None:
    doc = _document_store.get_document(doc_id)
    if doc:
        doc_title = str(doc.get("title") or doc.get("filename") or "")

records = _document_kb.index_media_extraction(
    # ... existing args ...
    document_title=doc_title,
)
```

---

### 2.4 MM-RAG04：媒体 query 关键词扩展

**目标**：`_is_media_query()` 覆盖更广的图片/文档视觉类 query。

#### 2.4.1 关键词常量扩展

**文件**: `mcp/document_knowledge_base.py`

**改动点**：
- `MODALITY_QUERY_KEYWORDS["image"]` 新增：
  ```python
  "image": (
      "图片", "图像", "截图", "照片", "image", "picture", "photo", "ocr",
      # 新增
      "架构图", "流程图", "白板", "扫描件", "扫描件表格", "图片表格",
      "审批单", "图表", "示意图", "结构图", "架构", "拓扑图",
      "拍照", "相片", "样图", "示例图", "配图",
  ),
  ```
- **关于"表格"**：不单独加"表格"（纯文本文档中普遍存在 Markdown/HTML 表格，会大量误触发媒体优先排序）。改用复合形式 `"扫描件表格"` / `"图片表格"`，命中这些短语才触发媒体优先
- **关于"截图"**：原关键词列表已有，新增列表中不再重复；最终合并去重

#### 2.4.2 _is_media_query() 逻辑修改

**文件**: `mcp/document_knowledge_base.py`

**改动点**：
```python
@classmethod
def _is_media_query(cls, query: str) -> bool:
    """判断查询是否涉及媒体内容。
    
    修改后：命中通用媒体词 OR 命中任一 modality 关键词。
    """
    query_lower = (query or "").lower()
    # 通用媒体关键词
    if any(kw.lower() in query_lower for kw in cls.MEDIA_QUERY_KEYWORDS):
        return True
    # 任一 modality 关键词
    for modality_keywords in cls.MODALITY_QUERY_KEYWORDS.values():
        if any(kw.lower() in query_lower for kw in modality_keywords):
            return True
    return False
```

#### 2.4.3 ReactExecutor 同步

**文件**: `agents/react_executor.py`

**改动点**：
- `ReActExecutionResult` 当前有独立的 `MEDIA_QUERY_KEYWORDS`（`@classmethod`），但**没有 `MODALITY_QUERY_KEYWORDS`** 类属性，`_is_media_query()` 也只检查 `MEDIA_QUERY_KEYWORDS`
- **新增** `MODALITY_QUERY_KEYWORDS` 类属性（与 `DocumentKnowledgeBase` 扩展后的版本保持一致）
- 修改 `_is_media_query()` 逻辑：命中 `MEDIA_QUERY_KEYWORDS` **OR** 命中任一 `MODALITY_QUERY_KEYWORDS`
- 同步后的 `ReActExecutionResult._prioritize_context_items()` 自动对扩展关键词生效（该方法已按 `source_type == "media_extraction"` 排序，只需 `_is_media_query` 正确返回 True）
- 第一批优先做局部同步（复制常量 + 改方法），避免引入循环依赖；后续可考虑抽出共享 helper

---

### 2.5 MM-RAG05：媒体评测 case 支持（P2）

**目标**：让媒体检索可以被量化评测，但不阻塞 P0/P1 第一批上线。

#### 2.5.1 评测 schema 扩展

**文件**: `evaluation/retrieval_metrics.py`，`evaluation/eval_models.py`

**改动点**：
- 当前 `EvalCase` 没有 `relevant_media_ids`；不要按已有字段实现
- 新增统一 gold label 字段 `expected_source_ids`，格式为：
  ```json
  ["doc:{doc_id}:{chunk_id}", "media:{media_id}"]
  ```
- 为兼容旧 case，保留 `expected_doc_ids/gold_doc_ids/gold_chunk_ids`，并在加载时归一化到 source id
- 如果短期不想改所有指标，可先新增 `expected_media_ids`，但最终仍建议统一到 `expected_source_ids`

#### 2.5.2 评测脚本适配

**文件**: `scripts/run_retrieval_eval.py`，`scripts/run_rag_quant_eval.py`

**改动点**：
- `run_retrieval_eval.py` 当前只取 `doc_id` 判断命中，需要同时提取 `media_id`
- `run_rag_quant_eval.py` 的 `_normalize_result_item()` 当前只规范化 `doc_id/chunk_id`，需要补 `media_id/source_type`
- 输出报告新增 `media_recall@5`，并在失败 case 中打印期望/实际 `media_id`

---

## 3. Phase 1.5：测试验证

### 3.1 新增测试用例

| 测试文件 | 测试场景 | 覆盖需求 |
|---------|---------|---------|
| `tests/test_multimodal_rag_foundation.py`（新增） | doc_id + 会话 C2 空媒体白名单不召回 C1 媒体 | MM-RAG03 |
| `tests/test_multimodal_rag_foundation.py` | doc_id + 会话 C1 白名单包含 M1 时可召回 M1 | MM-RAG03 |
| `tests/test_multimodal_rag_foundation.py` | 不传 doc_id，`allowed_doc_ids` 包含 doc A 但 `allowed_media_ids=[]` 时不召回 doc A 下的非白名单媒体 | MM-RAG03 |
| `tests/test_multimodal_rag_foundation.py` | hybrid 的 vector 和 BM25 路径都不泄露非白名单媒体 | MM-RAG03 |
| `tests/test_multimodal_rag_foundation.py` | hybrid 返回结果顶层含 `MEDIA_RESULT_FIELDS` | MM-RAG02 |
| `tests/test_multimodal_rag_foundation.py` | 上下文锚点拼接格式正确，且最终前缀 ≤300 字符 | MM-RAG01 |
| `tests/test_multimodal_rag_foundation.py` | "架构图""流程图""白板" 同时触发 `DocumentKnowledgeBase._is_media_query` 和 `ReActExecutionResult._is_media_query` | MM-RAG04 |
| `tests/test_multimodal_rag_foundation.py` | "表格/图表" 等模糊词在纯文本 query 下不造成媒体证据错误置顶 | MM-RAG04 |

### 3.2 手动 smoke 验证

```bash
# 1. 上传一个含图片的文档
# 2. 在会话中做 doc_search
# 3. 确认 hybrid 路径返回的 sources 中包含 media_id/filename/provider/model
# 4. 切换到另一个会话，对同一 doc_id 做检索
# 5. 确认不会召回上一个会话上传的媒体
# 6. 不传 doc_id，仅依赖会话 allowed_doc_ids 检索，确认仍不会召回非白名单媒体
# 7. 在无媒体白名单的会话中确认文档检索仍能召回普通文档 chunk，但不召回媒体 chunk
# 8. 搜索"白板上的架构图"，确认触发了媒体优先排序
```

---

## 4. 文件变更清单总览

| 操作 | 文件 | 需求 |
|------|------|------|
| 修改 | `mcp/hybrid_retriever.py` — `rrf_fuse()` 媒体字段保留 | MM-RAG02 |
| 修改 | `mcp/document_skills.py` — `_format_search_item()` hybrid 路径透传 | MM-RAG02 |
| 修改 | `mcp/document_skills.py` — `allowed_media_ids` 确保传入 search()，BM25 文档范围分支同步过滤 | MM-RAG03 |
| 修改 | `mcp/document_skills.py` — `_item_matches_scope()` 媒体 item 不再靠 doc_id 放行 | MM-RAG03 |
| 修改 | `mcp/document_knowledge_base.py` — `search()` 文档范围媒体白名单过滤 | MM-RAG03 |
| 检查 | `mcp/document_knowledge_base.py` — `search_with_scores()` 保持委托 `search()` 并透传 `allowed_media_ids` | MM-RAG03 |
| 修改 | `mcp/document_knowledge_base.py` — `index_media_extraction()` 锚点拼接 | MM-RAG01 |
| 修改 | `mcp/document_knowledge_base.py` — `_build_media_chunk_prefix()` 新增 | MM-RAG01 |
| 修改 | `mcp/document_knowledge_base.py` — `MODALITY_QUERY_KEYWORDS` 扩展 | MM-RAG04 |
| 修改 | `mcp/document_knowledge_base.py` — `_is_media_query()` 逻辑修改 | MM-RAG04 |
| 修改 | `agents/react_executor.py` — 新增 `MODALITY_QUERY_KEYWORDS` + `_is_media_query()` 逻辑扩展 | MM-RAG04 |
| 修改 | `api/main.py` — `_index_media_extraction_for_rag()` metadata 补全 | MM-RAG01 |
| 修改 | `evaluation/retrieval_metrics.py` — 媒体 gold label 和指标扩展 | MM-RAG05 |
| 修改 | `evaluation/eval_models.py` — 媒体/source 级评测字段扩展 | MM-RAG05 |
| 修改 | `evaluation/rag_quant_metrics.py` — source/media 级指标适配（如纳入） | MM-RAG05 |
| 修改 | `scripts/run_retrieval_eval.py` — 输出 media_recall@5 | MM-RAG05 |
| 修改 | `scripts/run_rag_quant_eval.py` — normalize `media_id/source_type`（如纳入） | MM-RAG05 |
| 新增 | `tests/test_multimodal_rag_foundation.py` | MM-RAG01~04 |
| 新增 | `doc/requirements/MULTIMODAL_RAG_FOUNDATION_REQUIREMENT.md` | — |
| 新增 | `doc/plans/MULTIMODAL_RAG_FOUNDATION_PLAN.md` | — |

---

## 5. 风险与回滚

| 风险 | 概率 | 影响 | 缓解 |
|------|------|------|------|
| 上下文锚点增加 chunk 长度，影响检索精度 | 低 | 中 | 前缀 ≤300 字符，相对 chunk 600 字符比例可控；用评测集对比开关前后 Recall |
| hybrid 字段透传引入 None 值 | 低 | 低 | 所有 `.get()` 带默认值，不影响非媒体 chunk |
| 文档范围媒体白名单过滤遗漏边界条件 | 中 | 中 | 补充测试覆盖：无白名单、空白名单、单媒体、多媒体、跨会话、`allowed_doc_ids` 无 `doc_id` 搜索 |
| 关键词扩展误触发 | 中 | 低 | 不单独加"表格"，改用"扫描件表格"/"图片表格"复合形式；补模糊词负例测试，确保纯文本 query 不被误判为媒体 query |

### 回滚策略

所有改动为增量逻辑，不涉及数据库 schema 变更或索引重建。回滚方式：`git revert` 对应 commit，重启服务。
