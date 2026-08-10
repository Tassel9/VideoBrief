# DocFlow 记忆系统简化与三策略对齐 — 需求规格

日期：2026-06-26

> 2026-07-28 存储更新：权威短期记忆现为 MySQL 8.4，正文中的 SQLite 仅代表需求提出时的基线。

> 文档定位：以「更新策略 / 压缩策略 / 淘汰策略」三策略框架为基准，对 DocFlow 记忆系统进行全面诊断，明确当前实现与最佳实践的差距，给出可执行的简化与对齐需求。
> 何时阅读：需要理解当前记忆系统"乱在哪儿"、哪些模块可以合并/删除、三策略（更新/压缩/淘汰）的缺失项时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/MEMORY_SIMPLIFICATION_PLAN.md`。
> 与已有文档的关系：本文是 `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md`（术语与分层修正）、`MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md`（持久化与归档质量）、`MEMORY_SCOPE_POLICY_REQUIREMENT.md`（作用域策略）的**上层整合与简化**——在已有基础设施之上做减法（删除冗余模块、砍无效开关）和补缺（淘汰策略、语义去重、注入阈值、Reflection 升级）。

---

## 1. 需求背景

### 1.1 三策略理论框架

Agent 长期记忆管理应覆盖三个正交维度，每个维度解决不同问题：

| 策略 | 解决的问题 | 核心逻辑 |
|------|-----------|---------|
| **更新策略** | 信息冲突和过时 | 写入前检索相似记忆，相似度超阈值判断冲突/补充；冲突覆盖旧记忆（保留版本历史），补充性追加 |
| **压缩策略** | 记忆冗余和 context 膨胀 | 两个时机：① session 结束时 LLM 压缩为结构化摘要写入长期存储；② 定期对记忆库聚类，合并语义高度重叠的多条记忆 |
| **淘汰策略** | 存储膨胀和检索质量退化 | 按记忆类型分区处理：时效性强的设 TTL 自动过期；通用历史记忆 LRU（长期未检索优先淘汰）；核心偏好/重要事实打重要性评分，高分记忆不参与淘汰 |

三者组合使用，按记忆分区处理，比单一策略效果好。

### 1.2 当前 DocFlow 记忆模块全景

经完整审计，当前与记忆相关的模块共 8 个文件：

| 文件 | 类/职责 | 定位 | 问题 |
|------|---------|------|------|
| `memory/conversation_memory.py` | `MemoryManager` — 多级记忆读写、压缩、注入 | 运行时核心 | 1000+ 行，职责过重 |
| `memory/agent_memory.py` | `AgentMemoryStore` — Agent 协作记忆（ChromaDB） | 长期记忆存储 | 相对独立，但淘汰策略不完整 |
| `memory/declarative_memory.py` | `DeclarativeMemoryStore` — 陈述性 KV 记忆 | 长期记忆-陈述性 | ✅ 职责清晰 |
| `memory/scope_policy.py` | 作用域/可见性策略 | 检索权限控制 | 功能正确但增加复杂度 |
| `memory/session_log.py` | SQLite 消息权威存储 | 短期记忆持久化 | ✅ 职责清晰 |
| `agents/memory_manager.py` | **另一个** `MemoryManager` — 会话结束转换 | 半成品 | 🔴 同名不同责，未集成到主流 |
| `agents/context_builder.py` | `ContextBuilder` — 短期窗口压缩 | 上下文窗口管理 | 与 `_compress()` 职责重叠 |
| `core/compressed_origin_store.py` | 压缩原文存储 + LRU 淘汰 | 辅助存储 | 淘汰策略仅对此局部生效 |

### 1.3 核心诊断结论

```text
问题不在"功能不够"，而在"模块太多"。
当前 8 个文件、2 个同名 MemoryManager、3 个压缩入口、6 个功能开关，
导致新人理解链路的成本极高，文档追不上代码。
```

三策略对照当前实现的缺口：

| 策略 | 当前实现状态 | 缺口 |
|------|------------|------|
| 更新策略 | `AgentMemoryStore._make_canonical_key()` 做精确去重（content[:100] 哈希），`_merge_existing_metadata()` 合并 sources | ❌ 无语义相似度检索（两段表述不同但语义相同的内容不会被识别为冲突）；❌ 无 `is_deprecated` 标记过滤机制 |
| 压缩策略 | `_compress()`（被动，15 条触发）、`archive_session_to_agent_memory()`（主动，会话结束）、`ContextBuilder.compact_message_window()`（窗口级）三处各自做 LLM 摘要 | ❌ 三个压缩入口未统一；❌ 无定期聚类合并 |
| 淘汰策略 | `AgentMemoryStore.cleanup_expired()` 有 TTL（仅 agent_memory collection）；`compressed_origin_store._enforce_capacity()` 有 LRU（仅压缩原文存储） | ❌ ChromaDB episodic/profile 无淘汰；❌ `importance` 字段已定义但从未用于淘汰决策；❌ 无分区淘汰策略 |

---

## 2. 设计原则

### P1：一个 MemoryManager 管读写

消除 `agents/memory_manager.py` 与 `memory/conversation_memory.py` 的同名冲突。`memory/conversation_memory.py::MemoryManager` 是唯一的多轮记忆管理入口。`agents/memory_manager.py` 中的 `on_session_end` 逻辑合并到 `archive_session_to_agent_memory()`。

### P2：一个 CompactionPipeline 管压缩

`_compress()`、`archive_session_to_agent_memory()`、`ContextBuilder.compact_message_window()` 三个压缩入口统一为一个 `CompactionPipeline`，明确触发时机（被动/主动/窗口级）和输入输出。

### P3：一个 EvictionPolicy 管淘汰

淘汰逻辑从 `AgentMemoryStore.cleanup_expired()`（仅 TTL）和 `compressed_origin_store._enforce_capacity()`（仅 LRU）中抽取，统一为分区淘汰策略：TTL（时效性记忆）、LRU（通用历史）、重要性保护（高分不淘汰）。

### P4：语义去重替代精确去重

`AgentMemoryStore.add_record()` 写入前做 embedding 相似度检索，相似度 > 阈值时由 LLM 判断冲突/补充。冲突时覆盖并追加到 sources 版本历史。

### P5：注入加阈值，宁缺毋滥

`get_context()` 中 Agent Memory 注入增加相似度下限阈值（默认 0.75），低于阈值不注入。

### P6：砍掉无效开关

`MULTI_TURN_MEMORY_ENABLED`、`TOPIC_SWITCH_ENABLED`、`ENTITY_EXTRACT_L2_ENABLED` 三个嵌套开关砍掉，核心逻辑合并到主路径。

---

## 3. 需求列表

### R-S01：删除 agents/memory_manager.py

**优先级**：P0（阻塞后续所有简化）

**描述**：删除 `agents/memory_manager.py` 中的 `MemoryManager` 类，消除同名混淆。

**当前痛点**：
- `agents/memory_manager.py::MemoryManager` 和 `memory/conversation_memory.py::MemoryManager` 同名不同责
- 前者的 `self._store: List[MemoryEntry]` 是纯内存列表（注释写"生产环境应替换为 ChromaDB"），说明它从未真正用于生产
- 前者的 `on_session_end` → 摘要 + 结构化提取的职责已在 `memory/conversation_memory.py::archive_session_to_agent_memory()` 中实现

**迁移**：
- `on_session_end` 中缺失的 `user_profile` 结构化提取逻辑（`_extract_user_profile`）合并到 `MemoryManager.update_profile()`
- `store_fact` 方法合并到 `DeclarativeMemoryStore`

**影响范围**：`agents/memory_manager.py`（删除）。`memory/conversation_memory.py` 中已有等价或更优实现（`_compress()`、`archive_session_to_agent_memory()`、`update_profile()`、`DeclarativeMemoryStore`），无需额外修改。

---

### R-S02：统一压缩管线

**优先级**：P0

**描述**：将当前 3 个压缩入口合并为 1 个 `CompactionPipeline`。

**当前痛点**：
- `_compress()` — 被动触发（消息 ≥ 15 条），LLM 摘要 → ChromaDB episodic
- `archive_session_to_agent_memory()` — 会话结束时主动触发，LLM 提取结论 → AgentMemoryStore
- `ContextBuilder.compact_message_window()` — 窗口级压缩，滑动窗口 + LLM 摘要
- 三者可能对同一批消息各压一次，浪费 LLM 调用

**目标架构**：
```
add_message() → 超阈值 → CompactionPipeline.run()
                           ├── Level A: 消息窗口滑动（ContextBuilder 现有逻辑）
                           ├── Level B: LLM 摘要 → episodic（_compress 现有逻辑）
                           └── Level C: 会话结束 → AgentMemory（archive 现有逻辑）
```

**具体要求**：
1. 新增 `memory/compaction_pipeline.py`，包含 `CompactionPipeline` 类
2. 三个 Level 有明确的触发条件，互不重叠
3. Level A 和 Level B 在 `add_message()` 中触发，Level C 在会话结束时触发
4. `agents/context_builder.py` 的压缩逻辑移入 pipeline，`ContextBuilder` 退化为纯数据结构/工具类

---

### R-S03：补全淘汰策略（分区淘汰）

**优先级**：P1

**描述**：实现按记忆类型分区的三种淘汰策略组合。

**具体要求**：

| 策略 | 适用记忆类型 | 实现 |
|------|------------|------|
| TTL 过期 | Agent Memory（临时结论、请求产物） | 已有 `cleanup_expired()`，扩展覆盖 episodic 和 profile |
| LRU 淘汰 | 通用历史记忆（episodic 摘要） | 新增 `_evict_lru_episodic(max_per_user=100)`，按 `last_retrieved_at` 淘汰 |
| 重要性保护 | 用户偏好（profile）、关键事实（declarative） | 写入时 `importance` 字段（0-1），淘汰时 `importance >= 0.8` 跳过 |

**关键约束**：
- `importance` 字段已在 `MemoryEntry` 和 `AgentMemoryStore.add_record()` 中定义，但从未用于淘汰决策 → 本次补齐
- 淘汰不物理删除，改为标记 `evicted_at` 时间戳，`cleanup_expired()` 定期清理超过 30 天的已淘汰记录
- 淘汰操作在后台定时任务中执行（不阻塞请求路径）

---

### R-S04：语义去重替代精确去重

**优先级**：P1

**描述**：`AgentMemoryStore.add_record()` 写入前做语义相似度检索，替代当前的精确字符串去重。

**当前行为**：
- `_make_canonical_key()` 对 `user_id + scope + doc_id + agent_type + content[:100]` 做 MD5
- 相同 canonical_key → `_merge_existing_metadata()` 更新 metadata（合并 sources），覆盖 content
- 问题：两段表述不同但语义相同的内容（如"我喜欢简洁" vs "我讨厌啰嗦"）不会被识别为冲突

**目标行为**：
1. 写入前用 `content` 做 embedding 查询 `agent_memory` collection，取 top-3
2. 对相似度 > 0.85 的结果，用 LLM 判断是"冲突"（同一事实的新版本）还是"补充"（同一主题的新信息）
3. 冲突：更新 content，追加当前 content 到 `sources` 版本历史（已有 `_merge_sources()` 保留最近 10 条）
4. 补充：生成新的 memory_id 新增记录
5. 低于阈值：正常新增

**新增字段**：
- `is_deprecated: bool = False` — 标记错误信息，检索时过滤
- `deprecated_reason: str = ""` — 标记原因

---

### R-S05：注入相似度下限阈值

**优先级**：P1

**描述**：`get_context()` 中 Agent Memory 注入增加相似度下限阈值。

**当前行为**：
- `AGENT_MEMORY_INJECT_TOP_K`（默认 3）条结果全部注入，不管相似度多低

**目标行为**：
- 新增 `AGENT_MEMORY_INJECT_MIN_SCORE` 环境变量（默认 0.75）
- 注入前过滤 `score < MIN_SCORE` 的结果
- 如果过滤后无结果，不注入（宁缺毋滥）

**同时精简**：当前 Agent Memory 注入标签过长（包含 scope、source_conv、source_doc、verified、reason、agent_type 等 6+ 个字段），改为更紧凑的格式：

```
[记忆 type=user_preference] 内容摘要（仅辅助，以当前文档证据为准）
```

---

### R-S06：砍掉无效功能开关

**优先级**：P2

**描述**：移除 3 个从未独立验证效果且造成代码路径组合爆炸的环境变量开关。

| 开关 | 理由 |
|------|------|
| `MULTI_TURN_MEMORY_ENABLED` | 多轮记忆增强是核心功能，不应有总开关。移除开关，逻辑合并到主路径 |
| `TOPIC_SWITCH_ENABLED` | 话题切换检测是 `MULTI_TURN_MEMORY_ENABLED` 的子功能。移除独立开关 |
| `ENTITY_EXTRACT_L2_ENABLED` | L2 LLM 实体提取从未验证效果，且 L1 规则提取已覆盖基础需求。移除 L2 逻辑 |

**保留的开关**（有明确灰度需求）：
- `MEMORY_SCOPE_POLICY_ENABLED` — 跨会话策略检索需要灰度
- `AGENT_MEMORY_AUTO_INJECT` — Agent Memory 自动注入的 emergency kill switch
- `AGENT_MEMORY_INJECT_TOP_K` / `AGENT_MEMORY_INJECT_MIN_SCORE` — 调参需要

---

### R-S07：Reflection 机制升级（规则 → LLM）

**优先级**：P2

**描述**：将 `AgentMemorySummarizer` 从纯规则（关键词匹配）升级为 LLM 驱动的反思提取。

**当前行为**：
```python
RISK_KEYWORDS = ("风险", "不清", "缺少", ...)
TODO_KEYWORDS = ("建议", "需要", "应当", ...)
```
纯关键词匹配，不涉及语义理解。

**目标行为**：
- 会话结束时，将完整的 Agent 输出传给 LLM，prompt 要求提取：
  - `insight`：通用洞察（如"该用户偏好简洁要点"）
  - `mistake`：本次犯的错误及教训
  - `pattern`：可复用的行为模式
- 反思结果作为 `memory_type="reflection"` 写入 AgentMemoryStore，`importance=0.9`

**触发时机**：会话结束归档时，作为 `archive_session_to_agent_memory()` 的附加步骤。

---

## 4. 影响范围汇总

| 需求 | 新增文件 | 修改文件 | 删除文件 |
|------|---------|---------|---------|
| R-S01 | — | — | `agents/memory_manager.py` |
| R-S02 | `memory/compaction_pipeline.py` | `memory/conversation_memory.py`, `agents/context_builder.py` | — |
| R-S03 | `memory/eviction_policy.py` | `memory/conversation_memory.py`, `memory/agent_memory.py` | — |
| R-S04 | — | `memory/agent_memory.py` | — |
| R-S05 | — | `memory/conversation_memory.py` | — |
| R-S06 | — | `memory/conversation_memory.py`, `core/entity_extractor.py` | — |
| R-S07 | — | `memory/agent_memory.py` | — |

---

## 5. 与已有文档的关系

```
MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md    ← 术语修正（已完成）
MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md      ← 持久化兜底（已完成）
MEMORY_SCOPE_POLICY_REQUIREMENT.md                ← 作用域策略（已完成）
    ↓
MEMORY_SIMPLIFICATION_REQUIREMENT.md (本文)       ← 上层整合与简化
    ├── R-S01~S02: 做减法（删冗余模块、统一压缩）
    ├── R-S03~S05: 补三策略缺口（淘汰、语义去重、注入阈值）
    └── R-S06~S07: 清理与升级（砍开关、Reflection）
```

本文假设前三份需求文档的基础设施已落地。本文不重复定义已有的术语、存储后端和 API 契约，只做整合、删减和补缺。
