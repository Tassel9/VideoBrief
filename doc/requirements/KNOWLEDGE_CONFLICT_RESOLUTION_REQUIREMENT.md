# DocFlow 知识冲突处理 — 需求规格

日期：2026-07-03

> 文档定位：DocFlow 在"知识库冲突检测与消解"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解知识冲突的四种类型、四条处理策略在本系统中的落地要求时阅读。
> 不负责：不展开技术实现细节；实现方案见 `../plans/KNOWLEDGE_CONFLICT_RESOLUTION_PLAN.md`。
> 关联需求：本需求是 `RAG_UPGRADE_REQUIREMENT.md` 中 R-RAG04（源权威性与时效性加权）和 R-RAG05（知识冲突检测）的细化拆分，聚焦于冲突处理全链路。

---

## 1. 需求背景

### 1.1 问题域

知识库中的信息冲突是真实场景中普遍存在的问题，尤其在以下情况下：

| 冲突类型 | 典型场景 | 示例 |
|---|---|---|
| **时效性冲突** | 同一事实在不同时间的文档中有不同值 | 2024 年政策说"退款 7 天"，2025 年政策说"退款 14 天" |
| **来源权威性冲突** | 官方文档和二手整理的 Wiki 描述不一致 | 官方 API 文档说"限流 1000/min"，内部 Wiki 说"限流 500/min" |
| **语义歧义冲突** | 两段文档说的同一术语含义不同 | 文档 A 的"审核"=人工审核，文档 B 的"审核"=自动校验 |
| **事实不确定性** | 领域内本身存在争议，没有唯一正确答案 | 某技术方案的两种对立观点均有支持者 |

### 1.2 处理原则

处理策略的核心原则是：

1. **不能让 LLM 静默地选择一个版本**——LLM 没有能力判断哪个来源更可信
2. **不能直接拒绝回答**——冲突本身可能是有价值的信息
3. **冲突必须显式暴露**——标注各方来源、时间、权威等级
4. **无法裁决时并列呈现**——让用户自行决策

### 1.3 与现有需求的关系

本需求是对父需求 `RAG_UPGRADE_REQUIREMENT.md` 中以下条目的细化拆分：

| 父需求 | 本需求覆盖 | 说明 |
|---|---|---|
| R-RAG04 源权威性与时效性加权 | R-KCR01, R-KCR02, R-KCR06 | 拆分索引阶段、检索加权、审核工具 |
| R-RAG05 知识冲突检测 | R-KCR03, R-KCR04, R-KCR05 | 拆分检索后检测、生成阶段 prompt、元数据全链路透传 |

### 1.4 现有基础

下表梳理当前系统中已具备的能力，避免重复建设：

| 能力 | 当前状态 | 所在位置 |
|---|---|---|
| chunk metadata 存储（doc_date, version, status, source_authority） | ✅ 已实现 | `mcp/document_knowledge_base.py::_metadata_contract()` |
| 检索结果透传 metadata | ✅ 已实现 | `mcp/document_knowledge_base.py::_items_from_results()` |
| 冲突关键词路由（conflict_candidate intent） | ✅ 已实现 | `mcp/rag_query_router.py::_CONFLICT_RE` |
| 系统 prompt 中冲突处理指令 | ✅ 已实现 | `agents/base.py:2527` |
| SynthesisAgent 观点分歧标注 | ✅ 已实现 | `agents/synthesis_agent.py:75` |
| RAG 量化评测中冲突检测类别（10 case） | ✅ 已实现 | `scripts/run_rag_quant_eval.py` + eval data |
| 权威性/时效性加权检索 | ❌ 未实现 | R-RAG04 🔴 未开始 |
| 专用冲突检测器 | ❌ 未实现 | R-RAG05 🔴 未开始 |
| 知识库过期条目审核 | ❌ 未实现 | 无对应需求 |
| 冲突检测单元测试 | ❌ 未实现 | 无对应测试 |

---

## 2. 需求列表

### R-KCR01：索引元数据增强

**优先级**：P1（前置依赖——后续所有需求依赖准确的元数据）

**描述**：在文档索引入口统一元数据契约，确保每条 chunk 携带完整的时效性和权威性标注信息。上传/导入时自动提取或要求用户指定关键字段。

**验收标准**：

- [x] `DocumentKnowledgeBase.index_document()` 的 metadata contract 强制以下字段在索引时被明确填充（缺失时使用安全默认值并记录告警日志）：
  - `doc_date`：文档日期（ISO 8601），不可为空；上传时若无明确日期默认取 `created_at`
  - `source_authority`：权威等级，枚举 `official` / `draft` / `archived` / `community` / `unknown`
  - `version`：版本号字符串
  - `status`：文档状态 `active` / `draft` / `expired` / `archived`
- [ ] `KnowledgeBase.add_documents()` 同步支持上述字段，不允许缺失
- [ ] 上传 API（`/api/documents/upload`）在请求体中接受 `doc_date`、`source_authority`、`version`、`status` 参数
- [ ] 未提供 `source_authority` 时，系统自动根据文件来源推断（API 上传 → `unknown`，系统内置 → `official`）
- [ ] 已有文档的 metadata 回填脚本（`scripts/backfill_doc_metadata.py`），不影响已有向量数据

---

### R-KCR02：源权威性与时效性加权检索

**优先级**：P1（直接影响检索质量，Agentic RAG 核心能力）

**描述**：在检索结果排序中引入文档元数据加权——更新日期更近的文档排名提升，权威等级高的文档优先。加权是可配置的，对调用方透明。

**验收标准**：

- [ ] `DocumentKnowledgeBase.search()` 和 `KnowledgeBase.search()` 新增 `prefer_recent: bool = True` 参数
- [ ] 加权公式：`final_score = raw_similarity_score × authority_weight × recency_weight`
  - `authority_weight`：`official=1.0`, `draft=0.7`, `community=0.6`, `archived=0.4`, `unknown=0.8`
  - `recency_weight`：指数衰减 $0.5^{\text{days\_old}/180}$，180 天半衰期，最小不低于 0.3
- [ ] 加权仅在检索后执行，不影响 ChromaDB 内部的向量距离计算
- [ ] 加权后保持原始 score 字段不变（新增 `boosted_score` 字段），排序使用 `boosted_score`
- [ ] 支持通过环境变量覆盖权重参数：`RAG_AUTHORITY_WEIGHTS`（JSON）、`RAG_RECENCY_HALFLIFE_DAYS`、`RAG_RECENCY_MIN_WEIGHT`
- [ ] 支持通过环境变量 `RAG_AUTHORITY_BOOST_ENABLED` 独立开关加权功能（默认开启）
- [ ] 与现有 RRF 混合检索兼容：加权在 RRF 融合之后、rerank 之前执行
- [ ] `source_authority` 字段在最终结果中保持一致，不会因为加权而丢失

---

### R-KCR03：检索后冲突检测

**优先级**：P1（核心功能——在检索结果传给 LLM 之前识别矛盾）

**描述**：在 rerank 之后、context 注入 LLM 之前，对 top-k 候选 chunk 做冲突检测。当发现语义相近但内容矛盾的 chunk 时，生成结构化的冲突报告，标记具体矛盾点而非静默丢弃。

**验收标准**：

- [ ] 新增 `mcp/conflict_detector.py`，实现 `ConflictDetector` 类
- [ ] 检测类型至少覆盖四种冲突：
  - **数字矛盾**：同一指标的数值不一致（如"预算 50,000" vs "预算 65,000"）
  - **结论冲突**：对同一事项得出相反结论（如"方案可行" vs "方案不可行"）
  - **范围不一致**：对同一事物的描述范围不同（如"支持 A/B/C" vs "支持 A/B"）
  - **术语定义冲突**：同一术语有不同定义（如文档 A 说"审核=人工"，文档 B 说"审核=自动"）
- [ ] 冲突检测仅在检索结果 ≥ 3 条时触发（避免单文档/双文档误报），阈值可通过 `CONFLICT_DETECT_MIN_CHUNKS` 配置
- [ ] 冲突检测可通过 `CONFLICT_DETECT_ENABLED` 环境变量独立开关（默认开启）
- [ ] 冲突检测有超时保护（默认 3s，可通过 `CONFLICT_DETECT_TIMEOUT_S` 配置），超时则跳过，不阻塞主流程
- [ ] 检测方式分两层：
  - **Layer 1（规则层，同步，<10ms）**：对结构化字段（数字、日期、枚举值）做正则 + 字段级比对。命中明确矛盾时直接产出冲突，不再走 LLM。
  - **Layer 2（LLM 层，异步，≤3s）**：对语义级矛盾调用轻量模型做判断。Layer 1 未命中时才触发。
- [ ] 冲突检测失败时静默降级（返回空冲突列表），不抛出异常阻断回答生成
- [ ] 冲突报告结构：
  ```python
  {
      "type": "数字矛盾",                    # 冲突类型
      "field": "budget",                     # 冲突字段（可选）
      "chunks": [
          {"chunk_id": "...", "doc_id": "...", "title": "...",
           "source_authority": "draft", "doc_date": "2024-01-15",
           "text_preview": "...预算 50,000..."},
          {"chunk_id": "...", "doc_id": "...", "title": "...",
           "source_authority": "official", "doc_date": "2025-06-01",
           "text_preview": "...预算 65,000..."},
      ],
      "description": "同一项目预算在不同文档中不一致",
      "detection_method": "rule" | "llm"     # 检测方式
  }
  ```

---

### R-KCR04：冲突感知 Prompt 注入

**优先级**：P1（生成阶段处理——让 LLM 有依据地处理冲突）

**描述**：当 R-KCR03 检测到冲突时，将冲突报告作为结构化 context 注入 LLM prompt，明确告知 LLM 上下文中存在冲突信息，并给出处理指引。冲突报告不替代原始检索结果——两者同时提供给 LLM。

**验收标准**：

- [ ] 在 `agents/base.py` 的 `_build_system_prompt()` 中新增冲突处理指令块，包含：
  - "你收到的上下文中可能包含 [冲突报告]，其中标注了来源之间存在矛盾的信息点"
  - "识别并显式指出冲突的存在，说明各方来源及时间"
  - "如果能判断权威性（官方文档 vs 非官方整理），给出倾向性判断并说明理由"
  - "如果无法判断，如实呈现多方观点，让用户自行决策"
  - "不要静默选择一个版本，不要忽略冲突"
- [ ] 冲突报告注入格式：
  ```
  ## ⚠️ 上下文冲突报告
  系统检测到以下信息点在不同来源中存在冲突：

  | # | 冲突类型 | 描述 | 来源 A | 来源 B |
  |---|---------|------|--------|--------|
  | 1 | 数字矛盾 | 项目预算不一致 | [草案] 50,000 (2024-01) | [正式] 65,000 (2025-06) |

  请在回答中明确指出上述冲突，并标注各方来源。
  ```
- [ ] 无冲突时，冲突报告块不出现在 prompt 中（零开销）
- [ ] 冲突报告位于检索结果之后、用户问题之前，确保 LLM 先看到证据再看到冲突标记
- [ ] 在 `SynthesisResult` 中新增 `conflict_report: List[Dict]` 字段，用于 trace 和前端展示

---

### R-KCR05：元数据全链路透传与来源溯源

**优先级**：P2（增强回答可信度——让用户能看到每条信息的来源和时效）

**描述**：确保从索引 → 检索 → 加权 → 冲突检测 → prompt 注入 → 前端展示的全链路中，每个 chunk 的 `source_authority`、`doc_date`、`version` 字段不丢失。在最终回答中，每条引用标注来源权威等级和时间。

**验收标准**：

- [ ] `HybridRetriever` 融合结果中保留所有 metadata 字段（当前已验证通过 `api/main.py::knowledge_hybrid_handler()` 实现）
- [ ] `ConflictDetector.detect()` 的冲突报告每条引用的 chunk 附完整 metadata
- [ ] API 响应 `/api/chat` 中 `sources` 数组每项包含 `source_authority`、`doc_date`、`version`
- [ ] 前端来源面板展示权威等级图标和时间（如 🏛️ 官方文档 · 2025-06-01）
- [ ] 后端日志中记录冲突检测的触发次数、检测结果、降级次数（供监控）

---

### R-KCR06：知识库过期/矛盾条目审核工具

**优先级**：P3（运维辅助——长期维护知识库质量）

**描述**：提供脚本或 API 用于定期审核知识库中的过期文档和潜在矛盾条目，辅助人工清理。

**验收标准**：

- [ ] 新增 `scripts/audit_knowledge_base.py`，功能：
  - 列出所有 `status=expired` 或 `doc_date` 超过 N 天（默认 365）的文档
  - 对同一 `title` 下存在多个版本（不同 `version` 或 `doc_date`）的文档组，标记为"需审核"
  - 输出 JSON/Markdown 格式的审核报告
- [ ] 支持 `--dry-run` 模式（仅报告，不执行任何修改）
- [ ] 支持 `--auto-archive` 模式（将超期文档自动标记为 `archived`）
- [ ] 不直接删除数据，所有状态变更可逆

---

## 3. 需求优先级总览

| 编号 | 需求 | 优先级 | 对应处理策略 | 工作量 | 依赖 | 状态 |
|---|---|---|---|---|---|---|---|
| R-KCR01 | 索引元数据增强 | P1 | ① 索引阶段预防 | 0.5d | — | ✅ 已完成 |
| R-KCR02 | 源权威性与时效性加权检索 | P1 | ④ 元数据驱动权重 | 1d | R-KCR01 | ✅ 已完成 |
| R-KCR03 | 检索后冲突检测 | P1 | ② 检索阶段感知 | 2d | R-KCR01 | ✅ 已完成 |
| R-KCR04 | 冲突感知 Prompt 注入 | P1 | ③ 生成阶段处理 | 0.5d | R-KCR03 | ✅ 已完成 |
| R-KCR05 | 元数据全链路透传与来源溯源 | P2 | ④ 元数据驱动权重 | 1d | R-KCR02, R-KCR03 | ✅ 已完成 |
| R-KCR06 | 知识库过期/矛盾条目审核工具 | P3 | ① 索引阶段预防 | 0.5d | R-KCR01 | ✅ 已完成 |

---

## 4. 与其他需求的交叉依赖

| 本需求 | 依赖 | 关系说明 |
|---|---|---|
| R-KCR01 | R-RAG10 Chunk 策略统一 | 元数据增强不改变 chunk 策略，但与统一后的 chunk 格式兼容 |
| R-KCR02 | R-RAG01 混合检索 | 加权在 RRF 融合之后执行，需要 RRF 保留 `raw_similarity_score` |
| R-KCR03 | R-RAG11 Precision 优化 | 冲突检测是 Precision 优化的补充——去噪 + 冲突标注同时做 |
| R-KCR04 | R-KCR03 | 冲突报告内容直接来源于冲突检测输出 |
| R-KCR05 | R-RAG01 + R-KCR02 + R-KCR03 | 全链路透传依赖各环节不裁剪字段 |
| R-KCR06 | R-KCR01 | 审核工具依赖元数据字段完整性 |

---

## 5. 非功能需求

### 5.1 性能

- 加权计算（R-KCR02）为纯数学运算，单次 <1ms，不产生可感知延迟
- 冲突检测（R-KCR03）：
  - Layer 1 规则层 <10ms（同步），对检索链路延迟影响可忽略
  - Layer 2 LLM 层 ≤3s（异步超时保护），建议在检索结果返回后异步执行，不阻塞首字响应
  - 整体不增加端到端延迟 > 3s（含超时保护）

### 5.2 可靠性

- 冲突检测失败时静默降级为"无冲突"，不阻断回答生成
- 加权计算异常时回退到原始 score 排序
- 元数据字段缺失时使用安全默认值（`unknown`），不抛异常

### 5.3 可观测性

- 冲突检测触发次数、命中次数、超时次数通过日志/metrics 暴露
- 加权前后的 score 变化可通过 trace 查看

---

## 6. 验收总标准

**P0（必须）**：

- [x] R-KCR01 索引元数据契约统一，所有新入库文档携带完整元数据
- [x] R-KCR02 加权检索可配置、可关闭，不影响现有检索链路
- [x] R-KCR03 冲突检测能识别数字矛盾、结论冲突两种核心类型
- [x] R-KCR04 冲突信息注入 prompt，LLM 能据此标注冲突而非静默选边

**P1（应该）**：

- [x] R-KCR03 四种冲突类型全覆盖
- [x] R-KCR04 无冲突时不注入额外 prompt，零开销
- [x] 已有单元测试覆盖冲突检测的各种场景

**P2（可以）**：

- [x] R-KCR05 前端展示来源权威等级和时间
- [x] R-KCR06 审核脚本可产出 Markdown 报告

---

## 7. 术语表

| 术语 | 定义 |
|---|---|
| 冲突检测 (Conflict Detection) | 在检索结果中识别矛盾信息点的过程 |
| 冲突消解 (Conflict Resolution) | 对已检测到的冲突做出处理决策（标注、并列、倾向性判断） |
| 源权威性 (Source Authority) | 文档来源的可信度等级（official > draft > community > archived） |
| 时效性加权 (Recency Weighting) | 根据文档日期对检索分数施加时间衰减 |
| 冲突报告 (Conflict Report) | 结构化描述矛盾信息点及其来源的数据结构 |
