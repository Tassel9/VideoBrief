# DocFlow 多轮对话记忆增强 — 需求规格

日期：2026-06-22

> 文档定位：DocFlow 在多轮对话记忆方面的四项专项增强需求——滑动窗口摘要压缩、关键实体缓存、话题切换检测、指代消解追踪。
> 何时阅读：需要了解"当前对话记忆在四种机制上的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/MULTI_TURN_MEMORY_ENHANCEMENT_PLAN.md`。
> 前置分析：`多轮对话记忆四项设计对照分析`（2026-06-22 对话中完成，结论记录于 §1）。
> 与已有文档的关系：本文聚焦**会话内记忆的动态行为**（滑动窗口、话题边界、实体引用、实时缓存），与 `CONTEXT_MEMORY_REQUIREMENT.md`（记忆如何流入 Agent 上下文）和 `RAG_UPGRADE_REQUIREMENT.md`（检索增强生成）互补且不重叠。

---

## 1. 需求背景

### 1.1 对照分析结论

经与四项多轮对话记忆设计理念对照分析，DocFlow 当前实现的差距分布极不均衡——短期压缩已成熟落地，但实体缓存、话题感知和指代消解三项完全空白。

| 设计维度 | 核心机制 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 短期记忆：滑动窗口 + 摘要压缩 | `ContextCompactor` 四层管线（snip → micro → budget → summary）+ `MemoryManager._compress()` LLM 摘要 | ✅ 已有成熟实现，但缺话题边界的触发策略 | **低** |
| 长期记忆：向量库 + 关键实体缓存 | 独立 `entity_cache` collection 提供 O(1) 实时实体查找 | 🟡 向量库（episodic/user_profile/agent_memory）✅；实体缓存雏形在 `update_profile()` 中但不是独立缓存、不是实时更新 | **高** |
| 话题切换主动清旧意图 | 检测 `topic_embedding` 余弦漂移 → 触发旧意图归档 + 工作记忆清理 | ❌ 完全缺失。仅有关键词匹配 `_history_requested()` 判断是否跨会话注入历史，不感知话题边界 | **严重** |
| 指代消解：实体引用追踪 | `entity_registry` 实时维护"指代词 → 实体"映射，`rewrite_query()` 前先行替换 | ❌ 完全缺失。仅在 R-RAG13 需求中远期规划了"查询改写增强 + 指代消解" | **严重** |

### 1.2 核心问题示意

当前 DocFlow 的对话记忆存在三个"感知盲区"：

```text
用户: "帮我分析 ZD-2024-003 制度文档"
Agent: [检索 → 分析 → 回答]     ← 工作记忆存入 ZD-2024-003 相关内容

用户: "那个文档里提到的违约金比例是多少？"
Agent: ❌ "那个" 无法解析        ← 指代消解缺失，需要用户重新说明

用户: "好，换个话题，帮我写周报"
Agent: ❌ 工作记忆仍保留 ZD-2024-003 的旧上下文
       → 可能产生"把制度分析写进周报"的幻觉关联     ← 话题切换无感知

用户: "上次分析过的那个风险点，现在怎么样了？"
Agent: ❌ 不知道"那个风险点"指什么                    ← 实体引用链断裂
       ❌ 跨会话情景记忆只在含"上次/历史"等关键词时才检索
```

**核心症状**：Agent 不记得"刚才在说什么"（指代断裂），不知道"已经换了话题"（旧意图污染），无法实时追踪"用户反复提及的关键实体"（缺少实体缓存）。

---

## 2. 需求列表

### R-MT01：话题切换检测与旧意图清理

**优先级**：P0（必须，低投入高回报）

**描述**：在 `MemoryManager` 中增加话题漂移检测——每次用户新消息到达时，计算与当前会话 `topic_embedding` 的余弦相似度。低于阈值（默认 0.5）时判定为话题切换，主动触发压缩归档并清理工作记忆中的旧上下文。

**技术依据**：
> 话题切换是对话系统中公认的上下文管理难题。滑动窗口类策略（固定保留最近 N 条）无法区分"同一话题的延续"和"全新话题的开始"。基于 embedding 相似度的检测是最轻量的方案：不需要 LLM 调用，延迟 < 5ms。

**当前痛点**：
- 用户在同一个 `conv_id` 里从"A 文档风险分析"切换到"帮我写周报"，工作记忆仍保留前 5 条旧上下文
- `_compress()` 只按消息数量阈值触发，不感知语义转折
- `SKILL_WIRING_REQUIREMENT.md` 明确写了"基于 embedding 相似度的话题切换检测"但标注为"本次不实施"

**用户故事**：
- 作为用户，当我说"换个话题"或自然切换到新领域时，Agent 应自动感知并清理旧意图，不应把旧上下文错误地带入新话题。
- 作为用户，当我继续同一话题时，Agent 应保留完整上下文，不应因消息数量阈值而误触发清理。

**设计方案**：

```text
每次用户消息到达
  ↓
检测策略（两级，短路求值）：
  ├─ 级别 1：显式切换信号硬匹配（"换个话题/不说这个了/聊点别的/新话题"等）
  │          命中 → 直接判定切换，跳过 embedding 计算
  └─ 级别 2：embedding 余弦相似度检测
           计算当前消息 embedding（复用 ChromaDB embedding function）
             ↓
           与 session_topic_embedding 计算余弦相似度
             ↓
           ┌─ 相似度 >= TOPIC_SIMILARITY_THRESHOLD（默认 0.5）→ 同一话题，正常追加
           └─ 相似度 < TOPIC_SIMILARITY_THRESHOLD
                 ↓
              触发 topic_switch 流程：
               1. 旧工作记忆 → _compress() 归档到情景记忆 + LLM 摘要
               2. 清空旧话题的 entity_cache 和 reference_stack
               3. 用当前消息 embedding 立即重建 topic_embedding（避免新话题首条消息无嵌入）
```

**验收标准**：
- [ ] `MemoryManager` 新增 `_detect_topic_switch(conv_id, text) → bool` 方法
- [ ] 检测策略：embedding 余弦相似度（主路径）+ 显式切换关键词硬匹配（补充路径，匹配"换个话题/不说这个了/聊点别的/新话题"等模式直接返回 True）
- [ ] 每次 `add_message()` 调用时，先写入 Redis，再检测话题是否切换，最后做实体提取（确保切换清空缓存后当前消息实体仍能被正确缓存）
- [ ] 话题切换时自动触发 `_compress()`，将旧意图归档到情景记忆
- [ ] 话题切换时记录 `topic_boundary` 事件日志（含旧/新 topic_embedding 的余弦距离）
- [ ] `session_topic_embedding` 的维度与 ChromaDB embedding function 输出一致（默认 384 维，Embedding 切换后跟随变化）
- [ ] 相似度阈值通过 `TOPIC_SIMILARITY_THRESHOLD` 环境变量可配置（默认 0.5）
- [ ] embedding 计算复用现有的 `create_embedding_function()`，不引入新的模型依赖
- [ ] 首个 topic_embedding 尚未建立时（会话刚开始），跳过检测（不应误触发）
- [ ] 话题切换后，当前触发消息的 embedding 立即回填为新 `topic_embedding`，确保新话题的第一条消息参与后续比较
- [ ] 检测延迟目标 < 10ms（含 embedding + 余弦计算），不阻塞消息写入
- [ ] 与现有 `_compress()` 兼容——话题切换触发的是"主动归档"，与数量超阈值的"被动压缩"是互补关系

---

### R-MT02：关键实体实时缓存

**优先级**：P0（必须，与 R-MT04 指代消解强依赖）

**描述**：在 `MemoryManager` 中新增独立的会话级 `entity_cache`（字典结构，非 ChromaDB），实时追踪当前会话中用户和 Agent 提及的关键实体。实体包含 `name`、`type`、`last_referenced_at`、`aliases`、`source_chunk_ref`。为 R-MT04 指代消解提供实时解析基础。

**技术依据**：
> 人类对话记忆的核心机制之一是"实体缓存"——大脑不会在每句话后去检索海马体，而是把当前话题下的关键实体放在前额叶工作区。工程上，这是一个 O(1) 查找的字典 + LRU 淘汰策略。

**当前痛点**：
- `update_profile()` 确实用 LLM 抽取了 `{"entities": {"产品": [], "问题类型": []}}`，但存在三个致命问题：
  1. **不是实时更新**——只在会话结束时异步触发（`asyncio.create_task`），当前会话中提到的实体要到**下一次会话**才能被召回
  2. **不是独立缓存层**——实体嵌在 `user_profile` JSON 里，每次取用都要走 ChromaDB 查询 + JSON 解析
  3. **无 LRU 淘汰**——实体只增不减，长会话中积累大量低价值实体

**用户故事**：
- 作为用户，当我第一次提到"ZD-2024-003"后，Agent 应在会话内记住这个实体，后续我直接说"那个制度"时能自动解析。
- 作为开发者，实体缓存应提供 O(1) 查找，不影响消息处理延迟。

**设计方案**：

```python
# 会话级实体缓存（MemoryManager 实例属性，conv_id 隔离）
entity_cache: Dict[str, Dict[str, EntityRecord]] = {}

@dataclass
class EntityRecord:
    name: str               # 规范名称，如 "ZD-2024-003"
    type: str               # 实体类型：制度/文档/人名/日期/金额/产品/...
    aliases: List[str]      # 别名列表，如 ["那个制度", "003号文件"]
    last_referenced_at: float  # 最后引用时间戳
    occurrence_count: int = 1  # 会话内出现次数（用于持久化阈值判定）
    source_chunk_ref: str = "" # 来源 chunk 引用（可选）
    metadata: Dict[str, Any] = field(default_factory=dict)  # 扩展元数据
```

**实体提取策略**（两级，满足不同延迟要求）：

| 级别 | 触发时机 | 方法 | 延迟 |
|---|---|---|---|
| L1 快速提取 | 每条用户消息到达时 | 正则 + jieba NER（制度编号/日期/金额/百分比） | < 5ms |
| L2 深度提取 | 每条 Agent 回复生成后 | LLM 提取复杂实体（人名/产品名/项目名）+ 实体间关系 | < 500ms, 异步 |

**验收标准**：
- [ ] `MemoryManager` 新增 `entity_cache: Dict[str, Dict[str, EntityRecord]]`（外层 key=conv_id，内层 key=实体规范名称）
- [ ] 新增 `_extract_entities_l1(text) → List[EntityRecord]`：确定性规则提取（正则匹配 `ZD-\d{4}-\d{3}`、`[A-Z]{2,5}-\d{4,6}`、日期、金额、百分比）
- [ ] 新增 `_extract_entities_l2(text) → List[EntityRecord]`：LLM 异步提取，识别复杂实体和实体间关系
- [ ] `entity_cache` 上限为 `MAX_ENTITY_CACHE_SIZE`（默认 50），超限按 LRU 淘汰
- [ ] `add_message()` 中同步触发 L1 提取并更新缓存；`update_profile()` 或 Agent 回复完成后异步触发 L2 提取
- [ ] 实体别名自动管理：LLM 提取时同时生成常见简称/指代词作为 alias
- [ ] 提供 `resolve_entity(conv_id, mention) → Optional[EntityRecord]` 方法（R-MT04 依赖）
- [ ] 话题切换（R-MT01 触发）时清空当前会话的 entity_cache
- [ ] L2 提取失败时不影响 L1 结果，entity_cache 保持 L1 的局部可用状态

---

### R-MT03：会话级摘要滚动窗口

**优先级**：P1（重要，增强现有压缩管线的话题感知能力）

**描述**：在现有 `ContextCompactor` 四层管线和 `MemoryManager._compress()` 基础上，增加**话题级**的摘要滚动窗口——不是"保留最近 N 条消息"，而是"保留当前话题的完整上下文 + 历史话题的摘要"。解决长对话中早期关键信息被窗口截断丢失的问题。

**技术依据**：
> MemGPT (Packer et al., 2023) 的核心创新之一是"分层记忆"——当前话题的完整上下文（主记忆）+ 旧话题的压缩摘要（外部记忆）。Claude Code 的 `contextCollapse` 也采用类似策略：保留当前任务上下文 + 历史摘要。

**当前痛点**：
- `MemoryManager._compress()` 压缩到"最近 5 条"，不管这 5 条属于同一话题还是跨越多个话题
- `ContextCompactor` 的 sliding window 保留头 3 条 + 尾 47 条，中间消息被 snip/summary 替代——但如果用户在 30 轮之前提到过关键约束，到第 50 轮时已经彻底消失
- 缺少"分层保留"——要么全保留（上下文爆炸），要么全压缩（关键信息丢失）

**用户故事**：
- 作为用户，我在一场 50 轮的长对话中，第 3 轮提到的"预算上限 50 万"这个约束，在第 40 轮时 Agent 仍应感知到。
- 作为用户，当话题切换后，之前话题的关键结论应以摘要形式保留，不需占用完整上下文。

**设计方案**：

```text
工作记忆结构（重构后）：
┌─────────────────────────────────────────┐
│ 当前话题完整上下文（最近 12 条或按 R-MT01 边界） │  ← 完整消息，不压缩
├─────────────────────────────────────────┤
│ 历史话题摘要（每条摘要 ≤ 200 字，最多 3 条）   │  ← LLM 压缩后的关键结论
├─────────────────────────────────────────┤
│ 关键实体清单（来自 R-MT02 entity_cache）      │  ← 当前话题涉及的关键实体
├─────────────────────────────────────────┤
│ Session 约束（用户在本会话中表达的硬约束）      │  ← 如"预算上限 50 万"
└─────────────────────────────────────────┘
```

**验收标准**：
- [ ] `MemoryContext` 新增 `topic_summaries: List[str]` 字段（历史话题摘要，最多 3 条）
- [ ] `MemoryContext` 新增 `session_constraints: List[str]` 字段（会话级硬约束）
- [ ] 话题切换时（R-MT01 触发），当前话题上下文 → `_summarize_topic()` 生成 ≤ 200 字摘要 → 追加到 `topic_summaries`
- [ ] `topic_summaries` 超过 3 条时，合并最旧的两条为新摘要（递归合并，保留关键信息）
- [ ] 用户表达硬约束时（如"预算不能超过 X"、"用中文回答"），LLM 或规则提取并存入 `session_constraints`
- [ ] `session_constraints` 在 `get_context()` 的 `to_prompt_text()` 中优先于所有其他上下文注入
- [ ] `topic_summaries` 在 `to_prompt_text()` 中以 `[历史话题摘要]` 段注入
- [ ] 与现有 `ContextCompactor.compact_message_window()` 兼容——summary_compact 不再丢弃被省略的消息，而是先判断被省略的消息是否属于历史话题（属于则走 topic_summaries 流程，属于当前话题则走现有 summary_compact）

---

### R-MT04：指代消解与实体引用追踪

**优先级**：P0（必须，依赖 R-MT02 实体缓存）

**描述**：在用户查询进入 `rewrite_query()` 或 `knowledge_search()` 之前，先对查询中的指代词（"这个"、"那个"、"它"、"该"、"其"、"上次那个"）做实体解析。解析结果来源于 R-MT02 的实时 `entity_cache` 和上下文中的最近引用链。解析后的明确查询替代原始查询进入检索链路。

**技术依据**：
> 指代消解（Coreference Resolution）是 NLP 经典问题。在 RAG 场景下，轻量方案不需要完整的 coref pipeline——只需维护一个"最近被引用的实体"栈，对指代词做启发式替换。CoTA (Chain-of-Thought Attribution, 2024) 的实体追踪模块也采用了类似策略。

**当前痛点**：
- R-RAG13 需求文档指出"口语化、省略式查询（如'上次那个'）缺乏指代消解"，但尚未实施
- `rewrite_query()` 只做多角度字面改写（换说法），不解析指代
- 用户说"那个文档里的违约金比例是多少"，Agent 不知道"那个文档"是什么
- 用户说"它和上一个版本有什么区别"，Agent 不知道"它"和"上一个版本"分别指什么

**用户故事**：
- 作为用户，当我刚讨论完"ZD-2024-003"后问"那个制度里的处罚条款是什么"，Agent 应自动理解为"ZD-2024-003 制度里的处罚条款是什么"。
- 作为用户，当我说"把它和之前的对比一下"，Agent 应能追溯到"它"指最近讨论的实体，"之前的"指会话中更早提到的对比对象。

**设计方案**：

```text
用户查询
  ↓
resolve_references(query, entity_cache, reference_stack)
  ├─ 1. 分词 + 指代词检测
  │     匹配词表: "这个"、"那个"、"它"、"该"、"其"、"前者"、"后者"、"上次那个"、"之前那个"、"上面那个"
  │     特殊模式: "那个XXX"（指代+类别词）→ 在实体缓存中匹配类型为 XXX 的最近实体
  ├─ 2. 实体引用链解析
  │     维护 reference_stack: List[str]（最近被 Agent 或用户引用的实体规范名称，栈顶=最新）
  │     "这个" → reference_stack[-1]
  │     "那个" / "上次那个" → reference_stack[-2] 或 entity_cache 中倒数第二次提及的实体
  │     "它" → reference_stack[-1]（确认类型匹配后）
  ├─ 3. 替换指代词
  │     "那个制度" → "ZD-2024-003 制度"
  │     "它和之前的版本" → "ZD-2024-003 和 ZD-2024-002"
  └─ 4. 输出解析后的查询
```

**指代词词表与解析策略**：

| 指代词 | 解析策略 | 示例 |
|---|---|---|
| 这个 / 该 / 此 | `reference_stack[-1]` | "这个的适用范围" → "ZD-2024-003 的适用范围" |
| 那个 / 上次那个 / 之前那个 | `reference_stack[-2]` 或 entity_cache 中 LRU 倒数第二 | "那个文档提到的" → "ZD-2024-003 文档提到的" |
| 它 / 其 | `reference_stack[-1]`，需验证类型一致性 | "它的截止日期" → "ZD-2024-003 的截止日期" |
| 前者 / 后者 | 上一条 Agent 回复中的两个实体按出现顺序解析 | "前者是正式版" → 解析为第一个实体 |
| 那个XXX（指代 + 类别词） | 在 entity_cache 中按 type 匹配最近实体 | "那个制度文件" → type=制度 的最近实体 |
| 上一个 / 下一个 | `reference_stack` 按时间或序列解析 | "下一个版本" → entity_cache 中同名实体的更新版本 |

**验收标准**：
- [ ] 新增 `core/reference_resolver.py`，提供 `resolve_references(query, entity_cache, reference_stack) → Tuple[str, List[ResolvedRef]]` 方法（返回解析后查询 + 解析记录列表）
- [ ] 指代词词表覆盖中文常见口语化指代（≥ 10 个词），可通过配置文件扩展
- [ ] `reference_stack` 维护在 `MemoryManager` 中（会话级，`conv_id` 隔离），深度上限 10
- [ ] 每次 `add_message()` 时从消息中提取实体并推入 `reference_stack`
- [ ] `resolve_references()` 在 `rewrite_query()` 之前调用，解析后的查询替代原始查询
- [ ] 指代消解失败时（entity_cache 为空或 reference_stack 不足），保留原始查询不做替换，不阻塞检索
- [ ] 解析结果记录在 trace 中（`resolved_query` vs `original_query`），供调试
- [ ] 延迟目标 < 5ms（纯内存操作，不调 LLM 不调 DB）
- [ ] 与 R-RAG13 HyDE 查询改写增强兼容——指代消解先执行，HyDE 在看到明确查询后再生成假设文档

---

### R-MT05：跨会话实体生命周期管理

**优先级**：P2（期望，在 R-MT01~04 稳定后实施）

**描述**：将会话级的 `entity_cache` （R-MT02）中的高频实体自动提升为**跨会话持久实体**，存入 ChromaDB `user_profile` 或新建 `entity_store` collection。跨会话实体支持版本追踪（同一实体的多个版本）、TTL 过期和重要性评分。

**技术依据**：
> MemGPT 的"长期记忆"模块会将主记忆中频繁访问的实体自动提升到外部记忆。Google's Infini-Attention (2024) 也展示了类似的分层记忆持久化策略。

**当前痛点**：
- R-MT02 的 entity_cache 是会话级的，会话结束即销毁
- 用户在不同会话中反复提及"ZD-2024-003"，但每次都需要重新从文档检索中定位
- `user_profile` 中存的实体是 LLM 提炼的，不包含引用链和版本信息

**验收标准**：
- [ ] 新增 `core/entity_store.py`（或复用 `user_profile` collection 扩展 schema）
- [ ] 会话结束时，entity_cache 中出现次数 ≥ `ENTITY_PERSIST_THRESHOLD`（默认 3）的实体自动存入持久存储
- [ ] 持久实体包含 `versions` 列表（同一实体的不同版本引用）
- [ ] 持久实体有 TTL（默认 30 天），超期自动清理
- [ ] 新会话开始时，`get_context()` 自动从持久存储加载当前用户的高频实体到 `entity_cache`
- [ ] 与现有 `update_profile()` 互补——`update_profile()` 继续负责偏好和概括性实体，`entity_store` 负责精确引用实体

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 核心机制 | 工作量 | 依赖 |
|---|---|---|---|---|---|
| R-MT01 | 话题切换检测与旧意图清理 | P0 | embedding 余弦相似度阈值判定 | 0.5d | — |
| R-MT02 | 关键实体实时缓存 | P0 | 会话级字典 + 两级提取（规则/LLM）+ LRU | 1d | — |
| R-MT03 | 会话级摘要滚动窗口 | P1 | 话题级分层记忆（完整上下文 + 历史摘要） | 1d | R-MT01 |
| R-MT04 | 指代消解与实体引用追踪 | P0 | 指代词词表 + reference_stack + entity_cache 联合解析 | 1d | R-MT02 |
| R-MT05 | 跨会话实体生命周期管理 | P2 | 会话级实体自动提升 + 版本追踪 + TTL | 1d | R-MT02 |

### 实施顺序

```text
Phase A（P0 — 核心闭环）：
  R-MT02（实体缓存）→ R-MT04（指代消解）→ R-MT01（话题切换）
  并行：R-MT01 和 R-MT02 无相互依赖，可并行开发
  R-MT04 依赖 R-MT02 的 entity_cache + reference_stack

Phase B（P1 — 增强）：
  R-MT03（摘要滚动窗口）依赖 R-MT01 的话题边界判定

Phase C（P2 — 持久化）：
  R-MT05（跨会话实体生命周期）依赖 R-MT02 entity_cache 稳定运行
```

---

## 4. 与已有需求文档的交叉依赖

| 本需求 | 依赖/关联 | 关系说明 |
|---|---|---|
| R-MT01 话题切换 | `CONTEXT_MEMORY_REQUIREMENT.md` R-CM03（窗口智能摘要） | 话题切换触发 R-CM03 的 LLM 摘要，而非简单丢弃 |
| R-MT01 话题切换 | `SKILL_WIRING_REQUIREMENT.md` | SKILL 文档提到"基于 embedding 相似度的话题切换检测"但标注不实施；本需求正式落地该项 |
| R-MT02 实体缓存 | `memory/conversation_memory.py` `update_profile()` | 替代 `update_profile()` 中的实体提取部分为实时方案；`update_profile()` 继续负责偏好提炼 |
| R-MT02 实体缓存 | `CONTEXT_MEMORY_REQUIREMENT.md` R-CM02（Scratchpad） | entity_cache 可作为 scratchpad 的实体字段来源 |
| R-MT04 指代消解 | `RAG_UPGRADE_REQUIREMENT.md` R-RAG13（HyDE 查询改写增强） | R-MT04 的指代消解在 R-RAG13 的 HyDE 之前执行；R-RAG13 的"查询改写增强：实体识别 + 指代消解"由本需求承接 |
| R-MT04 指代消解 | `RAG_UPGRADE_REQUIREMENT.md` R-RAG01（混合检索） | 指代消解后的明确查询替代原始查询进入混合检索，提升精确术语匹配的 Recall |
| R-MT03 摘要滚动窗口 | `CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md` | 在现有四层压缩管线上叠加话题感知的分层策略 |
| R-MT05 跨会话实体 | `CONTEXT_MEMORY_REQUIREMENT.md` R-CM04（Agent Memory 生命周期） | 共用 TTL/去重/重要性评分的生命周期模式 |

---

## 5. 非功能需求

### 5.1 性能

| 指标 | 目标 | 测量方式 |
|---|---|---|
| R-MT01 topic_embedding 计算 + 相似度 | < 10ms | 代码埋点 |
| R-MT02 L1 实体提取（正则 + jieba） | < 5ms | 代码埋点 |
| R-MT02 L2 实体提取（LLM 异步） | < 500ms，不阻塞主流程 | 异步 task 耗时 |
| R-MT04 指代消解（全内存） | < 5ms | 代码埋点 |
| entity_cache 读写 | O(1)，< 1ms | dict 操作 |

### 5.2 兼容性

| 要求 | 说明 |
|---|---|
| 向后兼容 | `MULTI_TURN_MEMORY_ENABLED=0` 时完全回退到现有行为，不增加任何新逻辑 |
| 降级路径 | 指代消解失败 → 保留原始查询，不阻塞检索 |
| 降级路径 | L2 实体提取失败 → entity_cache 保持 L1 状态 |
| 降级路径 | 话题相似度计算失败 → 视为"未切换"，保留全部上下文 |
| 环境变量 | 所有新增配置项有合理默认值，不配置也能正常运行 |

### 5.3 可观测性

| 要求 | 说明 |
|---|---|
| 话题切换日志 | INFO 级别：`topic_switch_detected old_score=X new_score=Y distance=Z` |
| 实体缓存日志 | DEBUG 级别：`entity_cache_update entity=XXX type=YYY source=L1/L2` |
| 指代消解日志 | DEBUG 级别：`reference_resolved mention=那个 → entity=ZD-2024-003` |
| 降级告警 | 连续 5 次 topic_embedding 计算失败 → WARNING |

### 5.4 配置项

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `MULTI_TURN_MEMORY_ENABLED` | `1` | 设为 `0` 关闭所有多轮记忆增强，完全回退到现有行为 |
| `TOPIC_SIMILARITY_THRESHOLD` | `0.5` | R-MT01 话题切换的余弦相似度阈值（0~1，越低越敏感） |
| `TOPIC_SWITCH_ENABLED` | `1` | 设为 `0` 单独关闭话题切换检测 |
| `ENTITY_CACHE_MAX_SIZE` | `50` | R-MT02 会话级实体缓存上限 |
| `ENTITY_EXTRACT_L2_ENABLED` | `1` | 设为 `0` 关闭 LLM 深度实体提取，仅保留 L1 规则提取 |
| `REFERENCE_RESOLVE_ENABLED` | `1` | 设为 `0` 关闭指代消解 |
| `REFERENCE_STACK_MAX_DEPTH` | `10` | R-MT04 reference_stack 最大深度 |
| `TOPIC_SUMMARIES_MAX_COUNT` | `3` | R-MT03 历史话题摘要最大条数 |
| `SESSION_CONSTRAINTS_MAX_COUNT` | `5` | R-MT03 会话硬约束最大条数 |
| `ENTITY_PERSIST_THRESHOLD` | `3` | R-MT05 实体跨会话持久化的最低出现次数 |
| `ENTITY_PERSIST_TTL_DAYS` | `30` | R-MT05 持久实体的默认 TTL |

---

## 6. 不做的事（明确边界）

- **不做**完整的 coreference resolution NLP pipeline（如 NeuralCoref、spaCy coref）——保持轻量启发式 + LLM 辅助
- **不做**跨用户实体共享图谱——实体缓存和引用追踪严格按 `user_id` 隔离
- **不做**实体关系图谱（Entity Graph / Graph RAG）——那是 R-RAG 中 Graph RAG 的范畴，不在本文范围内
- **不做**情感/意图/紧急度等高级对话状态追踪——保持话题检测为单一维度的 embedding 相似度
- **不做**话题切换时的用户确认交互（"您是否要切换话题？"）——静默切换，不打断用户
- **不做**`entity_cache` 的分布式同步——当前为单实例内存方案，后续如有需要再扩展为 Redis 方案

---

## 7. 术语定义

| 术语 | 定义 |
|---|---|
| 话题切换 | 用户新消息的 embedding 与当前会话 topic_embedding 的余弦相似度低于阈值，判定为意图/领域的显著变化 |
| 实体缓存（entity_cache） | 会话级内存字典，存储当前会话中已识别实体的规范名称、类型、别名和引用时间戳 |
| 引用栈（reference_stack） | 按时间排序的最近被引用实体列表，栈顶为最新引用的实体，用于解析"这个/那个/它"等指代词 |
| 实体引用链 | 从指代词出发，经 reference_stack → entity_cache → 规范名称的完整解析路径 |
| 话题摘要 | 话题切换时，由 LLM 对旧话题的对话历史生成的 ≤ 200 字关键结论摘要 |
| 会话约束 | 用户在本会话中表达的硬性约束（如预算上限、语言偏好、输出格式要求），优先级最高 |
