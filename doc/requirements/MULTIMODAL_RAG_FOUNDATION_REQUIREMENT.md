# DocFlow 多模态 RAG 基础加固 — 需求规格

日期：2026-06-22（2026-07-15 更新：扫描 PDF/拍照图片已进入 Paired 真实评测，但照片证据定位为 N/A，完整人工复核未签字，生产 flag 继续关闭）

> 2026-07-28 继承说明：媒体审计现写 MySQL；成功/跳过且文本非空的媒体 chunk 仍先写 ChromaDB 权威索引，SAG 开启时再发布独立 resource 派生索引。正文中的 SQLite 描述仅是历史基线，当前契约见 `SAG_MYSQL_RAG_MIGRATION_REQUIREMENT.md`。

> 文档定位：DocFlow 多模态 RAG（第一批）的完整需求定义、优先级排序和验收标准。聚焦现有媒体检索链路的 bug 修复和基础加固，不涉及新模型/新 collection/新架构。
> 何时阅读：实施"上下文锚点""媒体字段透传""文档范围媒体白名单修复""媒体 query 关键词扩展"等第一批改动前阅读。
> 不负责：不展开 CLIP 跨模态 embedding、VLM 视觉证据消费等第二阶段需求；不重复纯文本 RAG 升级需求（见 `RAG_UPGRADE_REQUIREMENT.md`）。
> 上游分析：`2026-06-22 多模态 RAG 现状诊断`（本对话中完成，结论记录于 §1）。

> 评测状态：`multidoc-eval-v1` 已覆盖扫描 PDF 与拍照图片，并验证 Scope Leakage、静默空解析和分区泄漏均为 0；但这不等同于 MM-RAG05 媒体 ID 级检索评测完成。照片版 source locator 当前为 N/A，Paired 人工复核队列仍未签字，因此不得将多模态门禁写为通过。

---

## 1. 需求背景

### 1.1 现状诊断结论

DocFlow 已具备"多模态抽取 + 文本化入库 + 会话隔离 + 混合检索"的工程骨架，但以下结构性缺陷阻碍媒体内容在 RAG 链路中有效召回和可追踪引用：

| 问题 | 严重度 | 影响 |
|------|--------|------|
| 媒体 chunk 缺少上下文锚点 | 🔴 高 | 音频转写"会议讨论了Q3预算"无法与源会议关联，跨模态 query 命中率低 |
| hybrid 路径丢失媒体元字段 | 🔴 高 | `media_id/extraction_id/modality/filename/provider/model` 等字段在 RRF 融合后未透传到顶层，后续 VLM 回取原图链路断裂 |
| 文档范围检索绕开媒体白名单 | 🟡 中 | `doc_id` 或 `allowed_doc_ids` 按文档召回时，同文档不同会话的媒体抽取可能被越权召回，hybrid 的 vector/BM25 两路都需约束 |
| 媒体 query 判断太窄 | 🟡 中 | "白板上的架构图""流程图""扫描件表格"等 query 不触发媒体扩召回 |
| 评测体系不支持媒体 case | 🟢 低 | 当前评测 schema 只有 `expected_doc_ids/gold_chunk_ids` 等文档维度，没有可评分的媒体 ID 维度 |

### 1.2 当前链路（已具备能力）

```text
用户上传媒体 → /multimodal/extract
  ├─ 保存原始文件 → data/media/{media_id}
  ├─ ASR/OCR/caption 并发抽取
  ├─ 写 SQLite media_assets / media_extractions 审计记录
  └─ _index_media_extraction_for_rag()
       ↓
  DocumentKnowledgeBase.index_media_extraction()
       ↓
  文本 chunk 写入 ChromaDB documents collection
  (source_type=media_extraction, media_id, extraction_id, modality, ...)
       ↓
  媒体文本 → doc_search → BM25 + 向量 RRF 混合检索
```

当前问题：`index_media_extraction()` 写入时只存 `extraction.text` 纯文本，不拼文档标题/文件名/modality/时间等上下文。

### 1.3 与现有 RAG 需求的关系

| 本需求 | 现有 RAG 需求 | 关系 |
|--------|-------------|------|
| MM-RAG01 上下文锚点 | R-RAG14 上下文增强检索 | 本需求仅做确定性前缀拼接，不与 LLM 驱动的 R-RAG14 冲突 |
| MM-RAG02 字段透传 | R-RAG01 混合检索 | 在 R-RAG01 已完成的 RRF 融合上补透传 |
| MM-RAG03 白名单 | 无直接对应 | 新需求，属于安全/隔离层面 |
| MM-RAG04 关键词扩展 | 无直接对应 | 新需求，属于 query 路由层面 |

---

## 2. 需求列表

### MM-RAG01：媒体 chunk 上下文锚点

**优先级**：P0（第一批必须完成）

**描述**：在 `DocumentKnowledgeBase.index_media_extraction()` 写入时，给每个媒体 chunk 文本拼接确定性上下文前缀。前缀不含 LLM 生成内容，由已有 metadata 和上游可查到的文档标题拼接。

**前缀格式**：
```
[文档: {document_title}]
[来源: {source_type}抽取, 模态: {modality}, 引擎: {pipeline}/{provider}]
[原始文件: {filename}, 时间: {created_at}]
[chunk {i}/{n}]

{extraction.text 分块内容}
```

**关键约束**：
- 前缀完全确定性生成，不调用 LLM（避免索引延迟和 prompt 噪音）
- 前缀文本随 chunk 一起向量化，无需改动检索逻辑
- `conv_id` 不写入前缀（避免会话信息泄漏到跨会话检索结果）
- `document_title` 优先来自 `asset.doc_id` 对应的 `DocumentStore.get_document()`；取不到时回退到 `filename` / `media_id`
- 前缀总长度控制在 300 字符以内；字段级截断后仍需做一次最终 hard cut

**改动范围**：
- `mcp/document_knowledge_base.py`：`index_media_extraction()` 内部拼接逻辑

**验收标准**：
- [ ] `doc_search` 检索命中媒体 chunk 时，chunk 文本包含文档标题、来源类型和 modality
- [ ] 测试用例："张总在9月例会上关于预算的发言" 能命中包含"张总"和"预算"的音频 chunk
- [ ] 前缀总长度 ≤300 字符（对任意实际数据）
- [ ] 存量数据可继续查询；旧媒体 chunk 不会自动获得锚点，只有新入库或重建后的媒体 chunk 参与本项验收

---

### MM-RAG02：媒体字段透传（Hybrid + doc_id 路径）

**优先级**：P0（第一批必须完成）

**描述**：确保媒体审计字段在 hybrid 检索路径和 doc_id 过滤路径中都能从检索结果顶层访问。第一批需要统一透传的字段为：`media_id`、`extraction_id`、`source_type`、`modality`、`filename`、`pipeline`、`provider`、`model`、`user_id`。

**当前问题**：
1. `HybridRetriever.rrf_fuse()` 只输出 `content/metadata/score`，不在顶层放完整媒体字段
2. `DocumentKnowledgeBase._items_from_results()` 的 vector item 已提媒体字段，但 `DocumentSkillService._format_search_item()` 重新格式化 hybrid item 时没有补齐这些字段
3. 下游 `ReActExecutionResult.evidence_items()` 和 sources 面板依赖这些顶层字段

**修法**：
- `_format_search_item()`：对 hybrid 路径结果，若 `metadata.media_id` 存在，则按统一字段集提到顶层
- `rrf_fuse()`：在融合结果中保留统一媒体字段集（源自两路输入和 metadata）

**改动范围**：
- `mcp/document_skills.py`：`_format_search_item()`
- `mcp/hybrid_retriever.py`：`rrf_fuse()` 顶层字段保留

**验收标准**：
- [ ] hybrid 检索命中媒体 chunk 后，`ReActExecutionResult.evidence_items()` 返回的 dict 顶层包含 `media_id/filename/provider/model` 等媒体字段
- [ ] 向量路径和 hybrid 路径的 item 顶层字段格式一致
- [ ] 有 `get_media_asset(media_id)` 可从 item 无歧义回取原文件

---

### MM-RAG03：文档范围检索下的媒体白名单过滤

**优先级**：P0（第一批必须完成）

**描述**：`doc_search` 携带 `doc_id` 或按 `allowed_doc_ids` 做会话范围召回时，`DocumentKnowledgeBase.search()` 会按文档查询并返回该文档下所有 chunk（含所有会话绑定或未绑定的媒体抽取）。需要对 `source_type=media_extraction` 的结果额外执行 `media_id in allowed_media_ids` 检查；hybrid 的 vector 和 BM25 两路都必须遵守同一白名单语义。

**根因**：
- `_index_media_extraction_for_rag()` 写入时 `conv_id=""`（不绑定会话）
- `doc_id` 检索时 `where={"doc_id": doc_id}` 不做 `conv_id` 过滤
- 非 `doc_id` 的会话搜索会遍历 `allowed_doc_ids` 并按 `where={"doc_id": allowed_doc_id}` 查询；当前 `_item_allowed_by_session()` / `_item_matches_scope()` 是 `doc_id OR media_id` 判断，媒体 chunk 会因 doc_id 命中而绕过媒体白名单
- 白名单逻辑在 `allowed_media_ids` 参数中已有，但文档范围路径的媒体分支未强制生效

**修法**：
- `DocumentKnowledgeBase.search()`：只要处于会话作用域，对文档范围召回结果中的 `source_type=media_extraction` 条目仅保留 `media_id in allowed_media_ids` 的条目；不能让媒体 chunk 仅凭 `doc_id in allowed_doc_ids` 通过
- 空白名单表示当前会话没有可访问媒体，必须过滤掉所有 `source_type=media_extraction` 条目；不能解释为"不做过滤"
- `allowed_media_ids=None` 仅表示调用方没有启用媒体会话约束，用于 legacy/direct KB 调用；`allowed_media_ids=[]` 表示启用约束但无可访问媒体
- 非 `media_extraction` 的文档 chunk 不被白名单过滤（文档 chunk 的访问权限由 `doc_id` 本身限定）
- `DocumentSkillService.search_handler()` 需要保留"是否启用媒体作用域"这个布尔语义；不能把缺失的 `session_media_ids` 和空列表都压成同一个 `[]` 后再无法区分 legacy direct 调用与会话内无媒体

**改动范围**：
- `mcp/document_knowledge_base.py`：`search()` 方法内 `doc_id` 和 `allowed_doc_ids` 分支
- `mcp/document_skills.py`：确保 `allowed_media_ids` 正确传入 `DocumentKnowledgeBase.search()`，且 `doc_id` / `allowed_doc_ids` 场景下 BM25 分支也执行同一媒体白名单过滤

**验收标准**：
- [ ] 测试：doc A 有媒体 M1（上传于会话 C1），用户在会话 C2 中通过 doc_id 检索 doc A，不应召回 M1
- [ ] 测试：doc A 有媒体 M1（上传于会话 C1），用户在会话 C1 中通过 doc_id 检索 doc A，应召回 M1
- [ ] 测试：doc A 在会话 C2 中 `allowed_media_ids=[]` 时，doc_id 检索不召回任何媒体 chunk
- [ ] 测试：不传 `doc_id`，但会话 C2 的 `allowed_doc_ids` 包含 doc A 且 `allowed_media_ids=[]` 时，不召回 doc A 下属于 C1 的媒体 chunk
- [ ] 非媒体 chunk 的召回不受白名单影响

---

### MM-RAG04：媒体 query 关键词扩展

**优先级**：P1（第一批完成，可并行）

**描述**：`_is_media_query()` 当前仅检查 `MEDIA_QUERY_KEYWORDS`（如"音频""录音""语音"），不检查 `MODALITY_QUERY_KEYWORDS`（如"架构图""流程图""白板""扫描件"等）。导致大量图片/文档视觉类 query 错过媒体扩召回和媒体优先排序。

**修法**：
- `_is_media_query()` 判定逻辑改为：命中通用媒体词 **OR** 命中任一 modality 关键词
- `MODALITY_QUERY_KEYWORDS` 新增 image 类关键词：`"架构图"`, `"流程图"`, `"白板"`, `"扫描件"`, `"扫描件表格"`, `"图片表格"`, `"审批单"`, `"图表"`, `"示意图"`, `"结构图"`, `"拓扑图"`, `"拍照"`, `"相片"`, `"样图"`, `"示例图"`, `"配图"`（不单独加"表格"，避免 Markdown/HTML 表格大量误触发）
- 同步修改 `agents/react_executor.py`：`ReActExecutionResult` 当前只有 `MEDIA_QUERY_KEYWORDS`，需要新增 `MODALITY_QUERY_KEYWORDS` 类属性（与 `DocumentKnowledgeBase` 对齐），并修改 `_is_media_query()` 同时检查通用媒体词和 modality 关键词

**改动范围**：
- `mcp/document_knowledge_base.py`：`_is_media_query()` + `MODALITY_QUERY_KEYWORDS`
- `agents/react_executor.py`：`ReActExecutionResult` 新增 `MODALITY_QUERY_KEYWORDS` + `_is_media_query()` 逻辑扩展

**验收标准**：
- [ ] "白板上的架构图" 触发媒体扩召回
- [ ] "审批流程图中第三步" 触发媒体优先排序
- [ ] "扫描件表格里的金额" 触发媒体扩召回
- [ ] 不新增误触发（纯文本语义查询不受影响）

---

### MM-RAG05：媒体评测 case 支持

**优先级**：P2（可第二批）

**描述**：扩展评测体系以支持媒体检索 case 的量化度量。当前 `evaluation/retrieval_metrics.py` 主要按 `doc_id/chunk_id` 算指标，`evaluation/eval_models.py` 只有 `media_file/requires_media` 输入字段，没有可作为 gold label 评分的媒体 ID 字段。

**修法**：
- 新增并统一 `expected_source_ids` 格式为 `["doc:{doc_id}:{chunk_id}", "media:{media_id}"]`；如短期兼容旧 schema，可并行支持 `expected_media_ids`
- `retrieval_metrics.py`：新增 `media_recall` / `media_precision` 指标
- 新增至少 5 条媒体检索 case 到 `retrieval_eval_cases.json`

**改动范围**：
- `evaluation/retrieval_metrics.py`
- `evaluation/rag_quant_metrics.py`（如纳入 RAG 定量评测）
- `evaluation/retrieval_eval_cases.json`
- `scripts/run_retrieval_eval.py`
- `scripts/run_rag_quant_eval.py`（如纳入 RAG 定量评测）

**验收标准**：
- [ ] `python -m scripts.run_retrieval_eval` 输出包含 `media_recall@5` 指标
- [ ] 媒体 case 的评分来源可审计（命中/未命中的 media_id 可追踪）

---

## 3. 优先级与依赖

```
第一批 (P0，必须同时完成)
  MM-RAG01 上下文锚点          ← 无依赖
  MM-RAG02 媒体字段透传        ← 无依赖
  MM-RAG03 文档范围媒体白名单修复 ← 无依赖

第一批 (P1，可并行)
  MM-RAG04 关键词扩展          ← 无依赖

第二批 (P2)
  MM-RAG05 媒体评测 case       ← 依赖 MM-RAG01~04 落地后可量化验证
```

---

## 4. 不纳入本批次的明确排除项

| 排除项 | 原因 | 后续计划 |
|--------|------|---------|
| CLIP 跨模态 embedding | 需新建 collection、选型、维度迁移 | 第二批独立需求 |
| VLM 视觉证据消费 | 依赖 MM-RAG02 字段透传先落地 | 第三批独立需求 |
| LLM 驱动的上下文锚点生成 | 延迟和成本不可控，确定性方案优先 | 待确定性方案效果验证后评估 |
| 媒体 chunk 分块策略优化 | 当前 600/60 通用策略已覆盖 | 待上下文锚点落地后按需调整 |
| 视频理解 | 当前无视频 worker，需先补基础能力 | 独立需求 |
