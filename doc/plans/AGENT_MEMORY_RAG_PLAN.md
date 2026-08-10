# DocFlow Agent Memory RAG 计划

日期：2026-06-07

> 2026-07-14 HITL 边界同步：人工 `modify/replan/reject` 已产生 immutable feedback event，并可安全 patch 当前 Run；这些反馈当前不会直接写入在线召回，也不会自动生成 Candidate/Active Knowledge。共享 Evolution Store、验证、晋升和回滚门禁未落地前，HITL feedback 只作审计/离线输入。

本文档单独记录“多 Agent 对话自动切片入 RAG，并供 Agent 间语义检索复用”的设计、执行计划和验证结果。

> 文档定位：Agent Memory RAG 专项设计、阶段交付和验收标准。
> 何时阅读：修改 `agent_memory`、记忆可信治理、记忆检索注入或相关评测时阅读。
> 不负责：不跟踪 DocFlow 全局进度；全局状态以 `IMPLEMENTATION_TRACKER.md` 为准。

## 1. 需求背景

DocFlow 现有上下文增强已经包含：

- Redis 工作记忆：保存当前会话最近消息。
- ChromaDB `episodic`：保存压缩后的历史对话摘要。
- ChromaDB `user_profile`：保存用户偏好和实体画像。
- ChromaDB `documents` / `knowledge_base`：保存文档片段和默认知识库内容。

但现有实现还没有把多 Agent 协作过程中的中间结论、风险判断、工具结果摘要和复核建议作为可检索上下文沉淀下来。并行 Agent 的输出目前只是合并为最终回复，后续 Agent 不能稳定复用这些过程性判断。

## 2. 目标

新增一层 Agent Memory RAG：

```text
Agent output / collaboration result
  -> structured memory card
  -> ChromaDB collection: agent_memory
  -> semantic retrieval before later Agent runs
  -> injected as auxiliary context
```

第一版目标：

- Agent 执行后自动生成结构化记忆卡片。
- 记忆写入独立 `agent_memory` collection，不混入文档库。
- 后续 `/chat` 和 `/documents/chat` 在执行 Agent 前检索相关 Agent 记忆。
- Agent 记忆只作为辅助上下文，不能替代原文文档片段和工具结果。
- 提供单元测试，不依赖 Redis、ChromaDB 服务或 LLM API。

重要口径：第一版完成的是 Agent memory 的基础写入、检索和注入，不代表协作记忆生产能力完整完成。完整闭环还需要去重、验证、过期、监控和评测。

## 2.1 完整交付闭环

| 阶段 | 状态 | 必须完成的能力 | 验收标准 |
|---|---|---|---|
| P0 基础记忆库 | 已完成 | Agent 输出写入 `agent_memory`，后续查询并注入上下文 | 单元测试、编译检查、smoke 通过 |
| P1 结构化记忆抽取 | 已完成 | 将长 Agent 输出压缩为 finding/risk/todo/decision 记忆卡片 | 同一轮 Agent 输出能生成稳定结构化字段 |
| P2 可信度和证据绑定 | 已完成基础治理 | memory 已绑定原文 chunk/tool result/source、tool trace ids、`verified_level`、`source_priority`、`visibility_scope` 和 source provenance | 高风险回答可看到绑定证据；低可信历史记忆在 prompt 中标注仅辅助 |
| P3 生命周期管理 | 部分完成 | canonical key 去重、TTL、importance、过期清理、source/scope 稳定性已落地；动态 importance 评分仍可后续增强 | 重复结论不会无限堆积，低价值记忆会被清理 |
| P4 监控评测 | 未完成 | 命中率、写入失败率、误导率、引用准确率 | `/monitor` 或评测报告能看见 Agent memory 指标 |

Definition of Done：

```text
Agent memory 不只是能存能查；
它必须能稳定抽取高价值结论，绑定证据来源，控制生命周期，
并且在回答中作为辅助上下文而不是事实来源被滥用。
```

## 3. 设计原则

### 3.1 不保存无边界的原始流水

不把每句模型输出和所有 prompt 原文都原样入库。第一版只保存 Agent 输出卡片，内容包含：

```json
{
  "trace_id": "request id",
  "user_id": "user id",
  "conv_id": "conversation id",
  "doc_id": "optional document id",
  "agent_type": "technical/general/review",
  "memory_type": "agent_output",
  "source_type": "agent_conclusion",
  "confidence": 1.0,
  "content": "question + agent answer"
}
```

### 3.2 独立 collection

使用新的 ChromaDB collection：

```text
agent_memory
```

职责边界：

| Collection | 职责 |
|---|---|
| `documents` | 用户上传文档片段和媒体抽取证据 |
| `knowledge_base` | 默认知识库和通用文档处理规范 |
| `episodic` | 历史会话摘要 |
| `user_profile` | 用户画像 |
| `agent_memory` | Agent 协作输出、结论和过程性判断 |

### 3.3 证据优先级

回答时证据优先级为：

```text
原始文档片段 / 媒体抽取证据
  > 工具结果
  > human_verified memory
  > tool_verified memory
  > evidence_bound memory
  > unverified_model_output memory
  > 模型常识
```

Agent memory 可能来自模型推断，因此只能作为辅助上下文。

P1.2 起不再把 `verified=true/false` 作为唯一可信标志。兼容旧数据时可以读取旧 `verified`，但新写入和排序必须使用：

```text
verified_level:
  unverified_model_output  模型输出，未绑定可验证证据
  evidence_bound           已绑定 document/media/tool evidence，但未经过工具规则确认
  tool_verified            已由工具结果或规则校验确认
  human_verified           已由用户或人工复核确认
```

P1.2 还需要补充以下 metadata：

```text
content_hash
canonical_key
importance
expires_at
source_priority
```

这些字段用于去重、覆盖、过期清理和证据优先级排序，不能只停留在文档说明。

## 4. 实施计划

| 步骤 | 状态 | 内容 |
|---|---|---|
| 1 | 已完成 | 新增 `memory/agent_memory.py`，封装 `AgentMemoryStore`。 |
| 2 | 已完成 | 新增 ChromaDB `agent_memory` collection。 |
| 3 | 已完成 | `AgentOrchestrator` 返回每个 Agent 的独立输出。 |
| 4 | 已完成 | `/chat` 执行前检索 Agent memory，执行后写入 Agent 输出。 |
| 5 | 已完成 | `/documents/chat` 按 `doc_id` 检索/写入 Agent memory。 |
| 6 | 已完成 | 注册 `agent_memory_search` Skill。 |
| 7 | 已完成 | 新增 `/agent-memory/search` 调试接口。 |
| 8 | 已完成 | 新增 `tests/test_agent_memory.py` 离线单元测试。 |

## 5. 当前实现

新增模块：

```text
memory/agent_memory.py
```

核心能力：

- `add_agent_output(...)`：将 Agent 输出转换为可检索记忆卡片。
- `add_record(...)`：写入自定义记忆记录。
- `search(...)`：按 query + metadata filter 做语义检索。
- `search_handler(...)`：作为 Tool/Skill handler。
- `format_context(...)`：格式化为 Agent 可读上下文。

API 入口：

```text
POST /agent-memory/search
```

注册 Skill：

```text
agent_memory_search
```

上下文注入位置：

```text
/chat
  Redis conversation memory
  + Agent memory RAG
  + knowledge_base RAG

/documents/chat
  Redis conversation memory
  + Agent memory RAG
  + document chunks / media_extraction RAG
```

## 6. 后续增强

第一版为了可控，暂时不做这些；这些不是可选遗忘项，而是后续完成完整需求必须继续推进的工作：

| 编号 | 状态 | 工作项 | 说明 |
|---|---|---|---|
| AM-1 | 已完成 | 本地记忆摘要器 | 将 Agent 长输出压缩为 finding/risk/todo/decision，而不是直接存整段回答；LLM 增强版仍可后续替换。 |
| AM-2 | 已完成基础绑定 | 证据绑定 | memory metadata 增加 tool trace ids、tool result evidence、doc_id、`tenant_id`、`source_conv_id`、`source_doc_id`、`visibility_scope` 和 `verified_level`。 |
| AM-3 | 已完成基础治理 | `verified_level` 分级治理 | 已拆成 `unverified_model_output`、`evidence_bound`、`tool_verified`、`human_verified`，并进入策略排序；旧 `verified` 字段继续兼容。 |
| AM-4 | 已完成基础治理 | 去重和覆盖 | canonical key 已纳入 `visibility_scope` 和 `memory_type`；重复写入追加 `sources_json`，不覆盖原始 source/scope。 |
| AM-5 | 部分完成 | TTL 和 importance | 已增加 `importance`、`expires_at`、`source_priority` 和过期清理；动态 importance 评分仍是后续增强。 |
| AM-6 | 未开始 | 工具结果写入 | 将关键 `doc_search`、`doc_summarize` 等工具结果摘要写入 `agent_memory`。 |
| AM-7 | 未开始 | 监控指标 | 增加命中率、写入失败率、平均检索耗时、引用误导率。 |
| AM-8 | 未开始 | 评测用例 | 验证 Agent memory 是否提升多轮一致性，同时不引入错误事实。 |

## 7. 验证计划

已新增单元测试：

```text
python -m unittest tests.test_agent_memory
```

P1.2 新增验收必须覆盖：

```text
去重：相同 canonical_key/content_hash 不重复堆积
过期：expires_at 过期 memory 默认不参与检索上下文
importance：同可信等级下高 importance 优先
verified_level：tool_verified/human_verified 优先于 evidence_bound 和 unverified_model_output
```

建议联动验证：

```text
python scripts/docflow_smoke.py
python -m unittest tests.test_agent_memory
python -m compileall api agents core mcp memory evaluation storage workers scripts
```

本次已执行并通过：

```text
python -m unittest tests.test_react_executor tests.test_agent_memory tests.test_react_planner tests.test_multimodal_input
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
python scripts/docflow_smoke.py
```
