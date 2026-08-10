# DocFlow Small-to-Big 句子窗口检索 — 需求规格

日期：2026-06-27

> 文档定位：定义 DocFlow 在"小粒度建索引 + 命中后父块展开"方向上的完整需求、验收标准和与现有 RAG 链路的关系。
> 何时阅读：决定启动 Small-to-Big 改造前阅读，用于评估工作量、风险和优先级。
> 不负责：不展开实现细节；技术方案见 `../plans/SMALL_TO_BIG_RETRIEVAL_PLAN.md`。
> 关联文档：本需求是 `RAG_UPGRADE_REQUIREMENT.md` R-RAG15 的展开版本；R-RAG15 在此文档中作为需求入口保留，详细验收标准以本文档为准。

---

## 1. 问题陈述

### 1.1 核心矛盾

当前 DocFlow RAG 采用**扁平单层 chunk** 策略：

```
文档 → chunk_text(600字, overlap=60) → ChromaDB 向量索引
                                       → 检索命中 → 直接返回该 600 字 chunk 给 LLM
```

这带来一个不可调和的结构性矛盾：

| 方向 | 用小 chunk | 用大 chunk |
|------|-----------|-----------|
| **检索精度** | ✅ 焦点集中，语义向量更精准 | ❌ 噪音多，语义信号被稀释 |
| **生成质量** | ❌ 上下文残缺，LLM 看不到完整段落 | ✅ 上下文完整，生成有据可依 |

**语义检索天然更适合在短文本上做**——短文本的向量表征更聚焦于单一概念，检索时不易被无关信息干扰。但 **LLM 生成需要完整的上下文**——只给 LLM 一个孤立的句子，它无法判断这句话在文档中的角色、前后逻辑和章节归属。

### 1.2 当前痛点（实测证据）

| 痛点 | 具体表现 | 根因 |
|------|---------|------|
| **语义断裂** | 一个完整概念的论证被切到两个 600 字 chunk 中，检索命中时只返回半个 | 固定 chunk_size 不考虑语义边界 |
| **上下文丢失** | "参见上文 3.2 节"这种跨 chunk 引用变成死链接 | chunk 之间没有上下游信息 |
| **检索噪音** | 当前 Precision@5 仅 0.2420，Context Precision@5 仅 0.2980（100 case ablation 报告） | 600 字粗粒度 chunk 包含多种概念，向量表征不聚焦 |
| **overlap 不够** | 虽然有 60 字 overlap，但只能缓解边界断裂，无法解决"检索小、生成大"的根本矛盾 | overlap 是补丁，不是解药 |

### 1.3 Small-to-Big 的解

**Small-to-Big（小粒度建索引 + 父块展开）** 正是为解决这个矛盾而设计的：

```mermaid
flowchart LR
    DOC[文档原文] -->|按段落切分| PARENT[父块<br/>~500 字段落]
    PARENT -->|段落内按句子切分| SENT[子块<br/>~50-100 字句子]
    SENT -->|embed + 写入| CHROMA[("ChromaDB<br/>句子级向量索引")]
    
    QUERY[用户查询] -->|向量检索| CHROMA
    CHROMA -->|命中句子| MAP{查 parent_chunk_id}
    MAP -->|展开| PARENT
    PARENT -->|注入 context| LLM[🤖 LLM 生成]
```

- **建索引时**：句子级（~50-100 字）粒度写入 ChromaDB，每条句子在 metadata 中记录其所属父块的 `parent_chunk_id`
- **检索时**：在句子级 collection 中做向量检索 → 命中句子 → 通过 `parent_chunk_id` 回源取父块 → 将父块（含窗口上下文）作为检索结果返回给 LLM
- **结果**：检索精度受益于短文本的聚焦向量，生成质量受益于父块的完整上下文

---

## 2. 需求列表

### 2.1 需求关系图

```mermaid
graph TD
    R01[R-S2B01<br/>句子级切分器] --> R02[R-S2B02<br/>双粒度索引写入]
    R02 --> R03[R-S2B03<br/>检索时父块展开]
    R03 --> R04[R-S2B04<br/>窗口上下文扩展]
    R03 --> R07[R-S2B07<br/>Token 预算感知的上下文注入]
    R04 --> R07
    R01 --> R05[R-S2B05<br/>与现有策略共存/降级]
    R03 --> R06[R-S2B06<br/>量化评测验证]
    R07 --> R06
```

### 2.2 R-S2B01：句子级切分器（sentence_window_chunker）

**优先级**：P0（必须，所有后续需求的前置）

**描述**：新增 `core/sentence_window_chunker.py`，将文档按段落切分为父块，再在每个段落内按句子切分为子块。建立句子→父块的双向映射。

**输入**：
- `text: str` — 原始文档文本
- `parent_max_chars: int = 500` — 父块目标最大字符数。超长段落按句子边界**拆分为多个父块**，不做截断

**输出**：
- `sentences: List[str]` — 句子列表，每个 ~50-100 字，用于向量索引
- `parent_chunks: List[str]` — 父块列表，每个 ~500 字（完整段落窗口），用于 LLM 上下文
- `sentence_to_parent: Dict[str, str]` — `{sentence_hash: parent_chunk_hash}` 映射表

**验收标准**：
- [ ] 按段落（`\n`）优先切分，每个段落为一个父块候选
- [ ] 父块超过 `parent_max_chars` 时，按句子边界**拆分为多个父块**（不截断），保证每个父块 ≤ parent_max_chars
- [ ] 单段落超过 `parent_max_chars` 时，按句子边界拆分为多个父块，不在词中切断
- [ ] 每个父块内按句子分隔符切分为句子列表
- [ ] `sentence_to_parent` 映射使用内容 hash（`md5(sentence[:80])` → `md5(parent[:80])`）确保幂等
- [ ] 空文本返回三个空列表，不抛异常
- [ ] 纯英文文本也能正确切分（英文句号 `.` 需结合空格/大写判断避免误切缩写）
- [ ] 单元测试覆盖：空文本、单句、单段多句、多段、超长句硬切、纯英文、中英混合

### 2.3 R-S2B02：双粒度索引写入

**优先级**：P0（必须）

**描述**：修改 `DocumentKnowledgeBase.index_document()` 和 `DocumentWorker`，支持"句子写入向量索引、父块原文保留"的双粒度模式。

**设计方案**：

| 存储层 | 内容 | 用途 |
|--------|------|------|
| **ChromaDB** (`documents` collection) | 句子级文本 + `parent_chunk_id` metadata | 向量检索（精度优先） |
| **内存/Redis/ChromaDB metadata** | 父块原文（按 `parent_chunk_id` 索引） | 检索命中后展开（完整上下文） |

**父块存储方案选型**：

| 方案 | 优点 | 缺点 | 推荐 |
|------|------|------|------|
| A. ChromaDB metadata 存储父块原文 | 与现有架构一致，无需新组件 | metadata 有大小限制，父块 > 500 字可能超限 | ❌ |
| B. 独立 ChromaDB collection `document_parents` | 向量 DB 统一管理，支持语义检索父块 | 父块不需要被检索，额外维护成本 | 🟡 |
| C. **Redis Hash `doc:{doc_id}:parents`** | 读写快速、支持 TTL、与现有 Redis 基础设施复用 | 需确保 Redis 持久化 | ✅ 推荐 |
| D. MySQL 表 `document_parents` | 复用现有关系库，SQL 查询灵活 | 增加关系库写入与迁移成本 | 🟡 |

**验收标准**：
- [ ] `DocumentKnowledgeBase` 新增 `index_document_sentence_window()` 方法，作为 `index_document()` 的替代入口
- [ ] 句子写入 ChromaDB 时，metadata 包含 `parent_chunk_id`、`sentence_index`（在全文中的序号）、`total_sentences`（全文句子总数）
- [ ] 父块原文写入 Redis Hash：`HSET doc:{doc_id}:parents {parent_chunk_id} {parent_text}`
- [ ] 父块存储失败时，回退到直接写句子原文到 ChromaDB（降级不中断入库）
- [ ] `DocumentWorker` 支持通过环境变量 `SENTENCE_WINDOW_INDEXING_ENABLED` 选择索引模式
- [ ] 默认值 `SENTENCE_WINDOW_INDEXING_ENABLED=0`（灰度开关，不影响现有用户）
- [ ] 幂等：重复入库同一文档时，先清理旧的句子索引和父块缓存

### 2.4 R-S2B03：检索时父块展开

**优先级**：P0（必须，核心价值所在）

**描述**：修改 `DocumentKnowledgeBase.search()`，在向量检索命中句子后，自动通过 `parent_chunk_id` 查找父块原文，用父块替换句子作为返回结果。

**检索流程**：

```text
1. query → embed → ChromaDB.query(n_results=recall_k)
2. 命中句子列表，每个句子带 parent_chunk_id
3. 按 parent_chunk_id 去重（同一父块的多个句子命中 → 只保留最高分的那个）
4. 批量查 Redis：HMGET doc:{doc_id}:parents {parent_chunk_ids...}
5. 用父块原文替换句子原文 → 返回父块列表
6. 若 Redis 查不到父块（降级/老数据），回退返回原始句子
```

**验收标准**：
- [ ] `search()` 新增 `expand_to_parent: bool = True` 参数
- [ ] 命中句子后自动查 Redis 取父块原文
- [ ] 同一父块多个句子命中时，保留最高分的句子，去重其他，避免 LLM 收到重复上下文
- [ ] 父块展开后保留原始 metadata（doc_id、chunk_index 等），追加 `expanded_from_sentence: true` 标记
- [ ] Redis 查询失败时静默降级，返回原始句子（不中断检索）
- [ ] 老数据（chromadb 中无 `parent_chunk_id` 的 chunk）直接返回原 chunk，不做展开
- [ ] 返回结果的 `score` 字段使用命中最高的句子相似度，而非父块相似度

### 2.5 R-S2B04：窗口上下文扩展

**优先级**：P1（重要，进一步提升生成质量）

**描述**：在父块展开的基础上，支持返回"父块 + 前后相邻父块"的窗口上下文，使 LLM 看到的不仅是一个段落，而是包含前后文的完整片段。

**示例**：
```text
文档结构:
  父块0: "第一章 概述\nDocFlow 是一个..."
  父块1: "1.1 系统架构\nDocFlow 采用分层架构，接入层..."  ← 命中
  父块2: "1.2 核心组件\n在接入层之下是编排层..."

window_size=1 时返回:
  [父块1] + 前置窗口[父块0] + 后置窗口[父块2]
  → LLM 看到的是完整的 §1.1 章节上下文
```

**验收标准**：
- [ ] `search()` 新增 `window_size: int = 1` 参数（默认前后各 1 个父块）
- [ ] 窗口扩展通过 Redis 中父块的序号（`parent_index`）计算相邻父块
- [ ] 窗口超出文档范围时（首/尾父块），只返回有效范围内的父块
- [ ] 窗口父块全量保留，不做截断（token 预算控制由 R-S2B07 统一负责）
- [ ] `window_size=0` 时仅返回命中父块，不做窗口扩展

### 2.6 R-S2B07：Token 预算感知的上下文注入

**优先级**：P0（必须，Small-to-Big 不爆上下文的前提）

**描述**：父块展开 + 窗口扩展后，单条检索结果的上下文长度从原来的 ≤600 字暴涨到可能 1500-3000 字。必须确保展开后的上下文**总量不超 LLM 上下文窗口**。

**核心原则——检索时绝不截断父块**：

> 父块是 LLM 理解的**最小完整单元**。截断父块等于告诉 LLM "这段话的后半部分你不用看了"——但检索命中的关键信息可能正好在后半部分。入库时的 `parent_max_chars=500` 通过**拆分段落**（而非截断）来控制父块大小；检索时对已入库的父块**不做任何截断**。预算不够 → 整条丢弃低分命中，不砍残高分命中。

**问题量化**：

```text
当前模式（chunk_size=600）:
  单条 chunk ≤ 600 字 ≈ 300 tokens
  top_k=5 全部命中 → 5 × 300 = 1500 tokens ✅ 远低于 MAX_RAG_CONTEXT_TOKENS=2048

Small-to-Big 模式（父块在入库时已控制在 ≤500 字）:
  单条父块 ≈ 250-500 tokens（取决于实际段落长度）
  window_size=1 → 最高 3 父块 ≈ 1500 tokens / hit
  top_k=5 全部命中 → 5 × 1500 = 7500 tokens ❌ 远超预算
```

**三层预算策略（全量保留 → 整条丢弃）**：

```mermaid
flowchart TD
    HIT["检索命中 N 个句子<br/>→ 去重得到 M 个父块"] --> EXPAND["父块展开：从 Redis 取父块原文<br/>父块不做任何截断，全量保留"]
    EXPAND -->|"window_size > 0"| WINDOW["窗口扩展：拼接前后邻居父块<br/>邻居父块也全量保留，不截断"]
    EXPAND -->|"window_size = 0"| BUDGET
    WINDOW --> BUDGET{"全局 token 预算<br/>MAX_RAG_CONTEXT_TOKENS=2048"}
    BUDGET -->|"所有展开后结果估算 token<br/>expanded parent 不受 MAX_CHUNK_CHARS 约束"| CHECK{"总量 ≤ 预算 ?"}
    CHECK -->|"✅ 是"| DONE["→ 全部注入 LLM context"]
    CHECK -->|"❌ 否"| DROP["按 score 从低到高<br/>整条丢弃低分命中<br/>最少保留 3 条"]
    DROP -->|"仍超预算"| DROP_WINDOW["逐条降 window_size 为 0<br/>（去窗口，保留父块完整）"]
    DROP_WINDOW -->|"仍超预算"| DROP_MORE["继续丢弃低分命中<br/>最少保留 1 条"]
    DROP_MORE --> DONE2["→ 注入 LLM context<br/>附带截断说明"]
```

**验收标准**：
- [ ] 检索时**不对任何父块做截断**。父块原文从 Redis 取出后全量保留，无论其长度
- [ ] 父块展开后的结果**不受** `MAX_CHUNK_CHARS=600` 约束（该常量仅用于老 chunk 模式）
- [ ] 窗口扩展后的邻居父块也全量保留，不做截断
- [ ] 全局预算：展开后的所有结果经过 `trim_rag_context()` 或其等价逻辑，总 token 估算不超过 `MAX_RAG_CONTEXT_TOKENS`（默认 2048）
- [ ] expanded parent 的 token 估算使用 `len(content) // 2`（中文约 2 字符/token），不设单条硬上限
- [ ] 超预算时策略优先级：(1) 整条丢弃最低分命中 → (2) 逐条降 window_size→0 → (3) 继续丢弃直到只剩 1 条
- [ ] 极端情况（单条父块 > 整个预算）极少发生（因为入库时 parent_max_chars=500 ≈ 250 tokens），若发生则 `trim_rag_context()` 仅保留该条，并在其 content 末尾追加 `[…为控制上下文长度，已省略其他相关片段…]` 标记（实现方式：在 `trim_rag_context()` 中检测仅剩 1 条且仍超预算时，对该条的 content 末尾拼接提示文本）
- [ ] 降级事件记录到日志（`hit_dropped_due_to_budget` / `window_reduced_due_to_budget`），包含被丢弃命中的 doc_id 和 score
- [ ] 环境变量 `MAX_RAG_CONTEXT_TOKENS`（复用现有）控制全局预算
- [ ] 单元测试覆盖：所有父块总和在预算内全保留、超预算丢弃最低分、单条父块极端长度场景

### 2.7 R-S2B05：与现有策略共存与降级

**优先级**：P1（重要，保证生产安全）

**描述**：Small-to-Big 作为新的索引/检索模式，必须与现有 `chunk_size=600` 策略平滑共存。允许按文档粒度选择模式，也允许全局开关一键回退。

**验收标准**：
- [ ] 环境变量 `SENTENCE_WINDOW_INDEXING_ENABLED=0` 时，所有入库/检索行为与当前完全一致
- [ ] 两个模式可共存：同一个 ChromaDB collection 中可同时存在句子索引和老 chunk 索引（通过 metadata `indexing_mode` 字段区分）
- [ ] `search()` 自动检测结果中的 `indexing_mode`，仅对 `sentence_window` 模式的结果做父块展开
- [ ] 全局降级开关 `SENTENCE_WINDOW_SEARCH_ENABLED=0` 时，`search()` 跳过父块展开，行为等价于旧模式
- [ ] 提供 CLI 脚本 `scripts/migrate_to_sentence_window.py`：对存量文档做 `--dry-run` 预览重建范围，`--yes` 执行重建
- [ ] 重建脚本支持 `--doc-id` 单文档重建和 `--all` 全量重建

### 2.8 R-S2B06：量化评测验证

**优先级**：P1（重要，数据驱动决策）

**描述**：用现有 100 case RAG 评测套件（R-RAG07）验证 Small-to-Big 模式对检索精度和生成质量的影响。必须输出对比报告。

**预期效果（基于业界数据）**：

| 指标 | 当前 (hybrid_rewrite_rerank) | 目标 (small_to_big) | 业界参考 |
|------|------|------|------|
| Context Precision@5 | 0.2980 | ≥ 0.45 | LlamaIndex SentenceWindow 通常提升 10-20pp |
| Precision@5 | 0.2420 | ≥ 0.35 | 句子级索引显著减少不相关 chunk |
| Context Recall@5 | 0.9617 | ≥ 0.95（不退化） | 父块展开保证不丢上下文 |
| Faithfulness | 1.0000 | ≥ 0.98（不退化） | 更完整的上下文不应引入幻觉 |

**验收标准**：
- [ ] 在 `reports/rag_quant_comparison.md` 中新增 `small_to_big` variant 行
- [ ] 按 case 类型（exact_term / semantic / cross_doc / refusal / conflict / expired_rule）分别输出提升幅度
- [ ] 若 Context Precision@5 提升 < 5pp，需分析原因并记录到报告中
- [ ] 若 Context Recall@5 下降 > 2pp，自动阻塞上线（需人工 Review）

---

## 3. 非目标（Out of Scope）

以下能力**不在本需求范围内**，由其他需求覆盖：

| 能力 | 归属需求 | 说明 |
|------|---------|------|
| Cross-Encoder 精排重排序 | R-RAG12 | Small-to-Big 解决粒度问题，精排解决排序质量问题，两者正交 |
| HyDE 假设文档嵌入 | R-RAG13 | 查询增强策略，与索引粒度无关 |
| 上下文增强检索（Contextual Retrieval） | R-RAG14 | Anthropic 方案——为每个 chunk 生成上下文描述并拼接 embed |
| 命题级索引（Proposition Indexing） | R-RAG16 | 比句子更激进的原子命题切分，是 Small-to-Big 的下一步演进 |
| Self-RAG / CRAG 反思检索 | R-RAG17 | 检索后的自反思/纠错闭环 |
| Graph RAG 知识图谱检索 | 未规划 | 多跳推理、实体关系遍历 |

---

## 4. 风险与缓解

| 风险 | 概率 | 影响 | 缓解措施 |
|------|------|------|------|
| **句子级索引量暴增**：600 字 chunk 变 50-100 字句子，ChromaDB 条目数增加 6-12 倍 | 高 | 中 | 评估 ChromaDB 在当前数据规模下的写入/查询性能；必要时对超大文档降级回 chunk 模式 |
| **Redis 父块存储内存压力**：长文档的父块原文全部缓存到 Redis | 中 | 中 | 设置 `MAX_PARENT_CACHE_PER_DOC` 上限；Redis 配置 maxmemory + LRU 淘汰 |
| **英文句号误切**：英文缩写（e.g. "Dr."）被误识别为句子边界 | 中 | 低 | 用简单启发式（如缩写列表 + 后跟小写字母判断）处理；不追求完美的 NLP 句法分析 |
| **检索延迟增加**：多了 Redis HMGET 往返 | 低 | 低 | Redis 通常 < 1ms；批量 HMGET 一次查询所有父块；降级时无额外延迟 |
| **展开后上下文超 token 预算**：父块 + 窗口展开后 top_k=5 总计可达 7500 tokens，超过 LLM 上下文窗口 | 高 | 高 | 三层预算策略（R-S2B07）：全量保留父块 → 全局 token 预算 → 整条丢弃低分命中（不截断父块）。极端情况自动降 window_size → 继续丢弃 → 最小保留 1 条 |
| **与现有 RAG 升级 Phase 冲突**：Cross-Encoder、HyDE 等同期改动可能与 Small-to-Big 产生交互 bug | 中 | 中 | 所有改动通过同一套 100 case eval 验证；Small-to-Big 作为独立 variant 可单独开关 |

---

## 5. 与现有 RAG 升级路线的关系

```
RAG_UPGRADE_REQUIREMENT.md 中的 R-RAG15 是本需求的总入口。
本文档是 R-RAG15 的详细展开版，验收标准以本文档为准。

已在 RAG_UPGRADE_PLAN.md Phase 9 中预留了文件变更清单和关键设计（§11.1/§11.2）。
本文档的需求被规划在 Phase 9 中执行，当前状态：🔴 未开始。
```
