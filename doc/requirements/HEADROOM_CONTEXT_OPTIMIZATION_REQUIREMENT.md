# Headroom 上下文优化集成需求

版本：v0.1
日期：2026-06-22
状态：P0/P1 已实现；文本压缩/回读/学习补强待单独实施；P2 待评估
关联计划：`doc/plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md`

## 1. 背景

DocFlow 已经具备两类上下文治理能力：

1. `core/tool_result_store.py` 负责长工具输出的持久化、预览截断和 `read_tool_result` 回读。
2. `agents/context_compactor.py` 负责消息窗口压缩，包括 reasoning 清理、工具结果预算、snip、micro summary 和 LLM summary。

Headroom 的定位不是替代上述能力，而是作为一个可选的内容级优化层，用于降低结构化工具输出、search/log-like 输出、结构化数据块、冗长对话历史等内容进入模型上下文前的 token 成本。

本需求只覆盖 Headroom 作为 DocFlow 内部压缩适配器的集成设计，不覆盖 agent 评测能力。

当前实现状态（2026-06-23）：

- P0 已落地：`core/context_optimizer.py` 可选适配器、结构化工具输出 prompt 视图优化、trace 安全指标、fail-open 测试。
- P1 已落地：`ContextCompactor` L2.5 内容级优化、`trim_rag_context()` 后置 RAG audit/可选长尾 optimize、`MemoryManager._compress()` 摘要输入预压缩、Docker/环境变量同步。
- 已验证但需收窄表述：真实 Headroom proof 证明了结构化工具输出、log/search-like 输出和旧工具观察的收益；在 `HEADROOM_KOMPRESS_MODEL=disabled` 下，plain history transcript 与当前 RAG JSON wrapper 样本为 `router:noop`，不能宣称通用语义文本压缩已启用。
- 待补强亮点：Headroom 的显式 `SearchCompressor`/`LogCompressor`、CCR 可逆回读、learn/metrics/dashboard 思路尚未融合到 DocFlow 运行链路；纯文本/日志兜底压缩、非工具压缩原文回读、自适应学习已转入 `doc/requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md`。
- P2 未落地：CCR 可行性复审、压缩收益 dashboard、Headroom proxy/MCP/`headroom_retrieve` 均未启用。
- 验证状态：`.venv\Scripts\python.exe -m pytest -q` -> **907 passed, 1 skipped**；`python -m compileall core agents memory mcp tests` 通过。

## 2. Headroom 调研结论

调研对象：

- 仓库：`https://github.com/headroomlabs-ai/headroom`
- 本地克隆：`outputs/headroom_research/headroom`
- 调研提交：`95b2333e chore: release main (#1274)`
- 包版本：`headroom-ai 0.27.0`
- 协议：Apache-2.0
- Python 要求：`>=3.10`
- 运行约束：当前 DocFlow 项目 `.venv` 为 Python 3.9.13，只用于 no-op/fake Headroom 回归测试；真实 Headroom A/B proof 需在 Docker 或独立 Python 3.10+ 环境运行。

已阅读的关键文件：

- `README.md`
- `llms.txt`
- `pyproject.toml`
- `wiki/LIMITATIONS.md`
- `wiki/ccr.md`
- `wiki/api.md`
- `wiki/text-compression.md`
- `wiki/learn.md`
- `wiki/metrics.md`
- `headroom/compress.py`
- `headroom/config.py`
- `headroom/pipeline.py`
- `headroom/ccr/tool_injection.py`
- `headroom/transforms/content_router.py`
- `headroom/transforms/search_compressor.py`
- `headroom/transforms/log_compressor.py`
- `headroom/telemetry/beacon.py`

结论：

1. Headroom 适合做“进入 LLM 前的 token 优化”，尤其适合结构化 JSON、工具结果、search-like 输出和可识别日志。
2. Headroom 对代码、RAG 文档正文、短消息、图片、系统提示和通用 plain text 默认收益有限，甚至会选择跳过；在 DocFlow 当前 `HEADROOM_KOMPRESS_MODEL=disabled` 配置下，不能把它当作通用语义文本压缩器。
3. Headroom 的默认行为是 fail-open：压缩失败时返回原始消息，且有 token inflation guard。
4. Headroom 的 telemetry 在源码中是 opt-in，只有 `HEADROOM_TELEMETRY=on` 才会上报无内容指标。
5. Headroom CCR 能把内容替换为引用并注入 `headroom_retrieve` 工具，但 DocFlow 已有 `tool_result://` 和 `read_tool_result`，第一阶段不应引入第二套回读协议。
6. Headroom 上游还提供显式 `SearchCompressor`、`LogCompressor`、learn 和 metrics/dashboard 能力；这些是后续候选，不属于当前已落地运行链路。

## 3. 集成定位

Headroom 在 DocFlow 中应被定义为：

> 可选、默认关闭、失败透传、只优化提示上下文视图的内容压缩后端。

它不应成为：

- 工具结果的唯一存储层。
- RAG 证据的真实性来源。
- 对话记忆的持久化数据库。
- 系统提示、用户原话、近期上下文的默认改写器。
- 必选运行依赖。

## 4. 目标

### 4.1 主要目标

1. 降低长工具输出、结构化 JSON、search/log-like 输出、历史摘要输入进入模型上下文前的 token 成本。
2. 保持 DocFlow 现有回读协议、权限边界和 trace 可解释性。
3. 让 Headroom 可以先以 audit 模式观测收益，再逐步切换到 optimize。
4. 在没有安装 Headroom 或 Headroom 运行失败时，DocFlow 行为保持不变。
5. 为后续 RAG 数据块优化预留结构化入口，但不破坏证据引用、chunk id、source、score、页码、多模态 metadata。
6. 明确当前未解决的 Headroom 亮点：通用 plain text/日志兜底压缩、非工具压缩原文回读和自适应学习不在本需求已完成范围内，必须通过后续独立需求落地。

### 4.2 非目标

1. 不在第一阶段启用 Headroom proxy。
2. 不在第一阶段启用 Headroom MCP server。
3. 不在第一阶段启用 CCR 的 `headroom_retrieve` 工具注入。
4. 不用 Headroom 替换 DocFlow 的 `read_tool_result`。
5. 不用 Headroom 替换 `ContextCompactor` 的消息窗口治理。
6. 不压缩系统提示和安全策略。
7. 不默认压缩用户最近消息、最高优先级证据、代码块和图片内容。
8. 不引入 `headroom-ai[all]` 作为基础依赖。

## 5. 运行模式

### R-HR-00：功能开关与依赖边界

必须提供环境变量控制：

```env
HEADROOM_ENABLED=0
HEADROOM_MODE=audit
HEADROOM_TELEMETRY=off
HEADROOM_MIN_TOKENS=250
HEADROOM_TIMEOUT_MS=2000
HEADROOM_MODEL_LIMIT=
HEADROOM_KOMPRESS_MODEL=disabled
HEADROOM_COMPRESS_TOOL_OUTPUTS=1
HEADROOM_COMPRESS_HISTORY=0
HEADROOM_COMPRESS_RAG_RESULTS=audit
HEADROOM_RAG_MIN_SCORE=
HEADROOM_COMPRESS_SYSTEM_MESSAGES=0
HEADROOM_PROTECT_RECENT=4
```

开关层级关系：

- `HEADROOM_ENABLED` 是总开关。设为 `0` 时，所有子开关（`HEADROOM_COMPRESS_TOOL_OUTPUTS`、`HEADROOM_COMPRESS_HISTORY`、`HEADROOM_COMPRESS_RAG_RESULTS`）均无效，系统整体 no-op。
- `HEADROOM_ENABLED=1` 时，各子开关才生效，且压缩行为受 `HEADROOM_MODE` 控制（audit 只观测、optimize 才替换）。
- `HEADROOM_MIN_TOKENS` 使用 `len(text) // 4` 估算输入 token 数（与 `ContextCompactor._message_chars() // 4` 一致），低于阈值的输入直接跳过压缩。
- `HEADROOM_KOMPRESS_MODEL=disabled` 是第一阶段默认值，避免默认 Kompress 模型路径引入额外模型下载、推理成本或外部依赖；后续如需启用，必须单独做安全和成本评审。

要求：

1. 默认关闭，不影响当前生产路径。
2. `audit` 模式只计算和记录 token 节省，不把压缩结果送入模型。
3. `optimize` 模式才允许使用压缩后的内容。
4. `simulate` 模式可用于开发验证，但不得成为生产默认值。
5. 未安装 `headroom-ai` 时，系统必须降级为 no-op。
6. 依赖应优先使用 core 包能力，避免默认安装 `ml`、`proxy`、`memory` 等 extra。
7. telemetry 必须显式关闭，除非后续单独审查并批准。Headroom beacon 源码是 fail-closed，但 DocFlow 仍必须显式设置 `HEADROOM_TELEMETRY=off`，避免运行环境继承外部开启值。
8. `HEADROOM_MODEL` 是代码层可选覆盖项，但第一阶段未在 `.env.example` / Docker 模板中公开暴露；默认应优先使用调用方传入模型，再回退到内部默认值。除非同步更新环境模板和部署配置，否则不要把它作为生产启用开关。

### R-HR-01：统一适配器

新增内部适配器，建议位置：

- `core/context_optimizer.py`

适配器职责：

1. 延迟导入 Headroom，避免启动时硬依赖。
2. 接收 DocFlow 内部消息、纯文本或结构化块；是否实际压缩取决于 Headroom routing 与 DocFlow 保护策略，plain text no-op 必须作为可观测结果保留。
3. 输出统一结果对象：
   - `enabled`
   - `mode`
   - `used_compressed`
   - `original_text`
   - `optimized_text`
   - `input_tokens`
   - `output_tokens`
   - `saved_tokens`
   - `savings_ratio`
   - `transforms`
   - `reason`
   - `error`
   - `duration_ms`
   - `metadata`
4. 所有异常必须被捕获并透传原始内容。
5. 必须保护 system、developer、安全策略、近期用户消息和显式 `exact` 内容。
6. 必须支持单元测试中的 fake optimizer，不要求测试环境安装 Headroom。
7. 超时处理：当 Headroom 压缩耗时超过 `HEADROOM_TIMEOUT_MS` 时，取消压缩任务、记录超时原因，并透传原始内容（fail-open）。不得因超时阻塞 Agent 主流程。
8. `original_text` 和 `optimized_text` 只允许在进程内返回给调用方，不得直接写入日志、trace、metrics 或持久化文件。
9. 对 Headroom 返回 `router:noop`、`no_savings` 或未安装的场景，适配器不得伪造压缩效果；纯文本/日志兜底压缩应交给后续 `COMPACTION_TEXT_READBACK_LEARN` 范围。

### R-HR-02：工具输出压缩

集成点：

- `core/tool_result_store.py`
- `agents/base.py`
- `agents/react_executor.py`

需求：

1. 原始工具结果必须先进入 DocFlow 现有持久化逻辑。
2. 压缩只作用于“写回模型上下文的 observation 文本”，不覆盖原始工具结果。
3. `read_tool_result` 返回的内容默认不再压缩，避免引用链二次损失。
4. `TOOL_RESULT_PERSIST_ENABLED` 开启时，`tool_result://` 仍是唯一可回读来源。
5. 对结构化 JSON、长表格、长列表、search-like 输出和可识别日志优先尝试 Headroom。
6. 对短结果（估算 token 数 < `HEADROOM_MIN_TOKENS`，按 `len(text) // 4` 估算）、二进制占位、图片占位、代码精确片段默认跳过。
7. 工具输出路径的压缩指标必须放入 `FormattedToolObservation.trace_data["context_optimization"]`，并随现有链路进入 `ToolTrace.result_data`。不得在 trace 中记录原文全文。
8. `CompactEvent.detail` 只用于 `ContextCompactor` 消息窗口压缩，不应作为工具输出压缩的主要记录位置。

验收：

1. 结构化工具输出或 log/search-like observation 的 prompt token 有可见下降；通用 plain text 日志若 Headroom no-op，不应计为本需求失败，但必须在 trace 中体现跳过/无收益原因。
2. 用户仍可通过 `read_tool_result` 获取完整原文。
3. 压缩失败时 agent 继续运行，并使用未压缩 observation。

### R-HR-03：ContextCompactor 的内容级补充层

集成点：

- `agents/context_compactor.py`

需求：

1. Headroom 只作为现有 compaction pipeline 的内容级步骤，不负责删除消息。
2. 建议插入位置：在 `compact_message_window()` 中 `_micro_compact_tool_results()`（L2 微压缩）之后、`_summary_compact()`（L4 LLM 摘要压缩）之前。对应当前实际管线顺序：`_strip_reasoning_content` -> `tool_result_budget`（L3）-> `snip_compact`（L1）-> `_micro_compact_tool_results`（L2）-> **`headroom_optimize_messages`（新增）** -> token 阈值检查 -> `_summary_compact`（L4）。
3. 对旧工具 observation、长 JSON、search/log-like 输出和冗余中间推理记录进行优化。
4. 不压缩 function call/tool call 配对结构本身。
5. 不破坏 OpenAI 兼容消息字段、tool call id、role、name、content 类型。
6. 不压缩最近 `HEADROOM_PROTECT_RECENT` 条消息。

验收：

1. 消息顺序、role、tool call id 保持不变。
2. 压缩后仍能通过现有 LLM 调用 schema 校验。
3. 上下文超限时的错误原因仍可见，不被泛化为普通失败。

### R-HR-04：RAG 数据块处理

集成点候选：

- 检索结果组装层。
- 文档问答证据拼接层。
- 多模态 RAG 上下文构造层。

需求：

1. 最高优先级 evidence chunk 默认不压缩。
2. Headroom 不是替代现有 `mcp.tool_manager.trim_rag_context()` 的新 RAG trim 层，而是其后的可选 audit/optimize 补充。当前 `trim_rag_context()` 已负责排序、去重、单 chunk 截断、token 预算和 metadata 保留，Headroom 集成必须复用这条边界。
3. 输入中存在的以下字段必须保留：
   - `content`
   - `doc_id`
   - `chunk`
   - `chunk_id`
   - `source`
   - `page`
   - `score`
   - `raw_similarity_score`
   - `retrieval_mode`
   - `source_authority`
   - `_lex_score`
   - `_sem_score`
   - `media_type`
   - `metadata`
   - image/table/ocr metadata
4. Headroom 只允许处理冗余 wrapper、长尾低优先级 evidence、重复摘要、冗长 JSON 外壳。默认使用 rank-based 判断（默认保护 top-5 chunk；代码中可通过 `HEADROOM_RAG_PROTECT_TOP` 调整，但当前环境模板未公开该变量），只有当分数已校准时才允许启用 `HEADROOM_RAG_MIN_SCORE`。
5. 对 RAG 文档正文的压缩默认必须先进入 audit 模式；只有明确设置 `HEADROOM_COMPRESS_RAG_RESULTS=optimize` 且仍保护 top evidence 时，才允许改写长尾 chunk 内容。
6. 压缩结果必须带 `rag_context_optimized=false|true` 和跳过原因。
7. 引用定位、页码和 chunk 边界不得因压缩而不可追溯。

验收：

1. 引用页码和 chunk id 与原始检索结果一致。
2. answer grounding 测试不因压缩丢失关键证据。
3. 多模态 metadata 不被文本压缩器吞掉。

### R-HR-05：对话历史与记忆压缩

集成点：

- `memory/conversation_memory.py`

需求：

1. Headroom 可作为 `MemoryManager._compress()` 内部 LLM 摘要前的轻量预压缩步骤。具体插入点为：`_compress()` 将工作记忆拆分为 `to_compress = messages[:-5]` + `keep = messages[-5:]` 之后、对 `to_compress` 拼接文本调用 LLM 摘要之前。Headroom 只压缩 `to_compress` 的拼接文本，不改变 `keep` 部分。
2. DocFlow 仍负责 Redis working memory、episodic memory 和长期记忆策略。
3. 不启用 Headroom memory extra 作为第一阶段依赖。
4. 用户最近消息、任务目标、显式偏好和失败原因必须保护。
5. 历史压缩默认关闭，需单独开关 `HEADROOM_COMPRESS_HISTORY=1`。
6. 当前真实 proof 中 plain history transcript 在 `HEADROOM_KOMPRESS_MODEL=disabled` 下为 no-op；本需求验收的是安全接线和可观测性，不承诺通用历史文本必然节省 token。

验收：

1. 旧历史压缩后，summary 仍保留任务目标、约束、文件路径和用户偏好。
2. 压缩失败时 `MemoryManager._compress()` 使用原始 `to_compress` 文本继续执行 LLM 摘要，不中断压缩流程。

### R-HR-06：观测与报告

压缩指标必须记录到以下目标结构，但不得包含原文全文：

- 工具输出压缩：记录在 `ToolTrace` 的 `result_data` 字段中。
- 消息窗口压缩：记录在 `CompactEvent.detail` 字段中。
- RAG 上下文压缩：记录在 RAG context assembly 的 metadata dict 中。
- 对话历史压缩：记录在 logger（INFO 级别）中。

必须记录的字段：

1. 压缩对象类型：tool、message_window、rag、history。
2. 模式：audit、optimize、simulate。
3. 输入 token。
4. 输出 token。
5. 节省 token。
6. 节省比例。
7. transform 名称。
8. 跳过原因。
9. 失败异常类型。
10. 耗时。

不得记录：

1. 原始工具输出全文。
2. RAG 文档全文。
3. 用户隐私内容。
4. API key、token、cookie、认证 header。

### R-HR-07：安全与隐私

要求：

1. Headroom telemetry 默认关闭。
2. 不使用远端压缩模型。Headroom 的 `Kompress` 模块不在第一阶段启用，适配器必须传入 `kompress_model="disabled"` 或等价配置，除非后续单独完成安全审查和成本评估。
3. 不把用户文档、工具输出、RAG chunk 发往未配置的外部服务。
4. 压缩器不得扩大工具权限。
5. `headroom_retrieve` 不进入第一阶段工具列表。
6. 如果未来启用 CCR，必须先完成权限、TTL、审计和回读冲突评审。

### R-HR-08：测试要求

新增或调整测试应覆盖：

1. 未安装 Headroom 时 no-op。
2. `audit` 模式不改变 prompt 内容。
3. `optimize` 模式只改变允许压缩的内容。
4. Headroom 抛异常时原文透传。
5. token inflation 时使用原文。
6. 长工具输出压缩后仍能 `read_tool_result` 获取原文。
7. `read_tool_result` 本身不被二次压缩。
8. RAG metadata、chunk id、页码和 score 保持不变。
9. system prompt、安全提示、近期用户消息不被压缩。
10. trace 中有压缩指标且无敏感全文。
11. `trim_rag_context()` 现有排序、去重、metadata 保留行为不被 Headroom 集成破坏。
12. plain history/RAG wrapper 等 Headroom no-op 场景有明确 reason/trace，不被误报为已压缩。

## 6. 已确认未融合亮点

以下能力来自 Headroom 调研或 proof 结论，但不是当前 P0/P1 已完成范围：

1. `SearchCompressor`/`LogCompressor` 显式适配：当前 DocFlow 主要通过 Headroom `compress()`/ContentRouter 间接受益，尚未对 `rg/grep` 输出、pytest/npm/cargo/build 日志建立显式工具类型路由。
2. 通用 plain text 压缩：DocFlow 禁用 Kompress/ML；plain history transcript 和当前 RAG JSON wrapper proof 均为 no-op。普通长文本、普通错误日志和说明文档压缩需后续轻量文本压缩器或安全复用上游 utility。
3. CCR 可逆回读：Headroom 的 `headroom_retrieve` 不进入当前工具列表。非工具压缩原文回读应由 DocFlow 自有 `compressed://`/`read_compressed_content` 方案承担。
4. Learn：Headroom learn 的失败会话分析和 memory 写入不直接接入。DocFlow 只考虑将其思想收敛为压缩指标驱动的轻量 `CompactionLearner`。
5. Metrics/dashboard：Headroom proxy 的 savings dashboard 不启用；DocFlow 后续如需 dashboard，应基于现有 trace/log 指标建设。
6. Proxy/MCP/OpenClaw：这些会改变请求路由或工具列表，保持 P2 评审项。

对应后续文档：

- `doc/requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md`
- `doc/plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md`

## 7. 优先级

P0：

- 适配器、开关、audit 模式。
- 工具输出 observation 压缩。
- trace 指标。
- fail-open 测试。

P1：

- ContextCompactor 内容级补充层。
- 对话历史预压缩。
- RAG wrapper audit 与长尾 chunk 可选 optimize 接线。

P2：

- RAG optimize 收益复审与扩大范围评估。
- Headroom 显式 `SearchCompressor`/`LogCompressor` 适配评估。
- 纯文本/日志轻量兜底压缩。
- 非工具压缩原文回读。
- 压缩参数自适应学习。
- Headroom CCR 可行性复审。
- 压缩收益 dashboard。

暂不做：

- proxy 模式。
- MCP server 模式。
- `headroom_retrieve` 工具注入。
- Headroom memory extra。
- Headroom ML/Kompress 默认启用。

## 8. 验收标准

1. `HEADROOM_ENABLED=0` 时，现有测试和运行行为不变。
2. `HEADROOM_MODE=audit` 时，trace 能看到节省估算，但 prompt 内容不变。
3. `HEADROOM_MODE=optimize` 时，长 JSON、结构化工具输出或 log/search-like observation 在 Headroom 识别成功时有 token 节省；未识别的 plain text 以 no-op trace 记录。
4. 任意 Headroom 导入、执行、超时或压缩失败都不影响 agent 主流程。
5. 工具原文仍通过 DocFlow 现有 `read_tool_result` 回读。
6. RAG 引用和多模态 metadata 不丢失。
7. 安全提示、系统提示、近期用户消息不被压缩。
8. 文档、配置、测试和 trace 说明同步更新。
