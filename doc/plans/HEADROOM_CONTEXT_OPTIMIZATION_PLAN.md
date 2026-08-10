# Headroom 上下文优化集成计划

版本：v0.1
日期：2026-06-22
状态：P0/P1 已执行；文本压缩/回读/学习补强待单独实施；P2 待评估
对应需求：`doc/requirements/HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md`

## 1. 总体方案

Headroom 集成采用“先 audit、后 optimize、只做内容级补充”的路线。

当前实现状态（2026-06-23）：

- 已新增 `core/context_optimizer.py`，Headroom 未安装时 no-op，开启后支持 audit/optimize/simulate、超时 fail-open、trace 安全指标。
- 已接入 `core/tool_result_store.py`、`agents/context_compactor.py`、`mcp/tool_manager.py::trim_rag_context()` 和 `memory/conversation_memory.py::MemoryManager._compress()`。
- 已新增 `requirements-headroom.txt`，Docker 使用 `INSTALL_HEADROOM=1` 可选安装，默认镜像仍保持 Headroom 关闭。
- 未启用 Headroom proxy/MCP/CCR retrieval/Kompress/dashboard。
- 真实 proof 证明了结构化工具输出、log/search-like 输出和旧工具观察压缩收益；plain history transcript 与当前 RAG JSON wrapper 样本在 `HEADROOM_KOMPRESS_MODEL=disabled` 下为 no-op，后续不能写成“通用文本压缩已完成”。
- Headroom 上游的显式 `SearchCompressor`/`LogCompressor`、CCR、learn、metrics/dashboard 能力仍是候选亮点，未直接并入当前 DocFlow 运行链路。
- 验证已完成：专项 Headroom pytest **55 passed**；后端全量 `.venv\Scripts\python.exe -m pytest -q` -> **907 passed, 1 skipped**；`python -m compileall core agents memory mcp tests` 通过。

核心原则：

1. DocFlow 继续保留 `tool_result_store`、`read_tool_result`、`ContextCompactor` 和 conversation memory 的所有权。
2. Headroom 只负责优化进入模型上下文的文本视图。
3. 所有功能默认关闭，生产路径先无侵入接入。
4. 不启用 Headroom proxy、MCP、CCR retrieval 和 memory extra。
5. 每一步都要能解释压缩了什么、跳过了什么、节省了多少、失败时如何回退。

## 2. 目标落点

实际新增文件：

- `core/context_optimizer.py`
- `tests/test_context_optimizer.py`
- `requirements-headroom.txt`

实际修改/接入文件：

- `core/tool_result_store.py`
- `agents/context_compactor.py`
- `mcp/tool_manager.py`
- `memory/conversation_memory.py`
- `.env.example`
- `Dockerfile`
- `docker-compose.yml`
- `doc/IMPLEMENTATION_TRACKER.md`
- `doc/README.md`
- `doc/PROJECT_CHANGELOG.md`
- `doc/PROJECT_ANALYSIS.md`
- `doc/analysis/TESTING_OVERVIEW.md`
- `doc/PROJECT_CHANGELOG.md`

经核对无需为本阶段改动：

- `agents/base.py` 和 `agents/react_executor.py`：现有调用链已把 `FormattedToolObservation.trace_data` 传入 `ToolTrace.result_data`，压缩指标在 `core/tool_result_store.py` 内完成回写即可。
- `requirements.txt`：基础安装保持最小；真实 Headroom 依赖只在 Docker `INSTALL_HEADROOM=1` 或独立 Python 3.10+ 环境中通过 `requirements-headroom.txt` + `pip install --no-deps headroom-ai==0.27.0` 可选安装。

实际扩展的测试文件：

- `tests/test_tool_result_store.py`
- `tests/test_context_compactor.py`
- `tests/test_trim_rag_context.py`
- `tests/test_context_memory_enhance.py`

基础安装保持最小。当前项目 `.venv` 为 Python 3.9.13，只用于 no-op/fake Headroom 回归；真实启用 Headroom 需使用 Docker 镜像或独立 Python 3.10+ 环境。

推荐 Docker 启用方式：

```powershell
$env:INSTALL_HEADROOM="1"
docker compose build docflow
```

如在独立 Python 3.10+ 环境启用，使用：

```powershell
pip install -r requirements-headroom.txt
pip install --no-deps headroom-ai==0.27.0
```

当前 proof 固定 `headroom-ai==0.27.0`。如果后续要把 Headroom 做成受管可选依赖，应使用小版本上限：

```text
headroom-ai>=0.27.0,<0.28
```

不要加入：

```text
headroom-ai[all]
```

## 3. 阶段 0：调研与文档基线

状态：已完成。

已完成事项：

1. 克隆 `headroomlabs-ai/headroom` 到 `outputs/headroom_research/headroom`。
2. 确认本地调研提交为 `95b2333e`。
3. 阅读 README、限制文档、CCR 文档、API 文档和核心源码。
4. 明确第一阶段不使用 proxy、MCP、CCR retrieval 和 memory extra。
5. 形成需求文档与本计划文档。

产物：

- `doc/requirements/HEADROOM_CONTEXT_OPTIMIZATION_REQUIREMENT.md`
- `doc/plans/HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md`

## 4. 阶段 1：适配器与开关

状态：已完成。

目标：让 DocFlow 可以在不安装 Headroom 的情况下安全启动，并在安装后以 audit 模式观测收益。

实现步骤：

1. 新增 `core/context_optimizer.py`。
2. 定义内部数据结构：

```python
class ContextOptimizationMode(str, Enum):
    OFF = "off"
    AUDIT = "audit"
    OPTIMIZE = "optimize"
    SIMULATE = "simulate"
```

```python
@dataclass
class ContextOptimizationResult:
    enabled: bool
    mode: str
    used_compressed: bool
    original_text: str
    optimized_text: str
    input_tokens: int | None
    output_tokens: int | None
    saved_tokens: int | None
    savings_ratio: float | None
    transforms: list[str]
    reason: str
    error: str | None
    duration_ms: int
    metadata: dict[str, Any]
```

3. 实现 `ContextOptimizer`：
   - 从环境变量读取配置。
   - 延迟导入 `headroom.compress`。
   - 构造 `CompressConfig(compress_user_messages=False, compress_system_messages=False, protect_recent=HEADROOM_PROTECT_RECENT, min_tokens_to_compress=HEADROOM_MIN_TOKENS, kompress_model="disabled")`。
   - 对未安装、关闭、短文本、保护内容直接 no-op。
   - 捕获所有异常并返回原文。
   - audit 模式只计算结果，不替换内容。
   - optimize 模式只有在 token 下降时才替换。
   - 不把 `original_text` 或 `optimized_text` 写入日志、trace 或 metrics。

4. 增加配置读取（完整列表见需求文档 R-HR-00；此处列出阶段 1 实现所需的变量）：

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

> 版本锁定说明：当前 proof 使用 `headroom-ai==0.27.0`，且真实 Headroom benchmark 在隔离的 `python:3.11-slim` 容器中完成；如后续把 Headroom 作为受管可选依赖，应使用 `headroom-ai>=0.27.0,<0.28` 这类小版本上限。Headroom 尚在 0.x 阶段，跨小版本可能有 breaking changes；待 Headroom 发布 1.0 后应重新评估版本上限。

> 配置说明：代码层支持 `HEADROOM_MODEL` 作为可选模型覆盖项，但当前 `.env.example` 和 `docker-compose.yml` 未公开暴露它；第一阶段不要把它当作部署模板变量。RAG top evidence 保护默认值为 5，代码层可通过 `HEADROOM_RAG_PROTECT_TOP` 调整，但当前模板同样未公开该变量。

5. 测试覆盖：
   - 无依赖 no-op。
   - fake Headroom 返回压缩结果。
   - fake Headroom 抛异常。
   - audit 不替换。
   - optimize 替换。
   - token inflation 不替换。

验收命令：

```powershell
python -m pytest tests/test_context_optimizer.py
python -m compileall core
```

## 5. 阶段 2：工具输出路径接入

状态：已完成。

目标：优先解决结构化工具输出、长 JSON、search/log-like 命令输出过长的问题。

实现步骤：

1. 在 `core/tool_result_store.py` 中保留当前原始结果持久化逻辑。
2. 在生成 `FormattedToolObservation` 前后增加可选优化步骤。
3. 优化对象只限 prompt observation，不覆盖 persisted result。
4. `read_tool_result` 工具结果默认跳过 Headroom。
5. 不优先扩展 `FormattedToolObservation` dataclass 字段，避免影响既有调用方；第一阶段把压缩指标写入 `FormattedToolObservation.trace_data["context_optimization"]`。
6. 如果 `trace_data` 原本不是 dict，则先包装为：
   - `{"raw_trace_data": <原 trace_data>, "context_optimization": <metrics>}`
7. 在 `agents/base.py` 和 `agents/react_executor.py` 只需要确保 `formatted.trace_data` 原样进入 `ToolTrace.result_data`，不要额外复制原文。

建议策略：

1. `HEADROOM_COMPRESS_TOOL_OUTPUTS=1` 且 `HEADROOM_ENABLED=1` 时才进入。
2. 估算 token 数 = `len(observation_text) // 4`，小于 `HEADROOM_MIN_TOKENS` 的 observation 跳过。
3. 工具名为 `read_tool_result` 时跳过（双重保护：与现有 `no_recursive_persist` 逻辑一致）。
4. 如果 `formatted.persisted == True`，则提示模型的 preview 可被压缩，但 `tool_result://` ref 和 `read_tool_result` 回读路径不变。
5. 如果 `formatted.persisted == False`（工具结果未持久化），只能在 audit 模式先观察，避免误删关键信息。
6. 推荐在 `format_tool_observation()` 内部完成优化，因为该函数同时拥有 `content`、`trace_data`、`persisted`、`ref` 和 `request_context`，可以保证原始持久化先发生、prompt content 后优化、trace metadata 同步返回。
7. 如果实现时选择在调用方优化，则必须在 `observation = formatted.content` 赋值前完成，并把优化指标回写到 `formatted.trace_data`。

验收命令：

```powershell
python -m pytest tests/test_tool_result_store.py
python -m compileall core agents
```

重点验收场景：

1. 结构化工具输出或 log/search-like observation 被压缩，但 `read_tool_result` 返回原文。
2. Headroom 失败后 observation 使用原文。
3. trace 不记录原文全文。
4. `HEADROOM_ENABLED=0` 时测试快照不变。

## 6. 阶段 3：ContextCompactor 内容级补充层

状态：已完成。

目标：在上下文窗口接近上限时，先尝试内容级优化，再进入更强的摘要压缩。

实现步骤：

1. 在 `agents/context_compactor.py` 中新增步骤：
   - `headroom_optimize_messages`
2. 插入位置（对应 `compact_message_window()` 实际管线）：
   - `_strip_reasoning_content`（始终执行，清除 reasoning 字段）
   - `tool_result_budget`（L3，可选）
   - `snip_compact`（L1，可选）
   - `_micro_compact_tool_results`（L2，始终执行）
   - **`headroom_optimize_messages`（新增，Headroom 内容级优化）**
   - token 阈值检查
   - `_summary_compact`（L4 LLM 摘要，可选）

   其中 `headroom_optimize_messages` 只在 token 预算紧张时触发（复用 `_summary_compact` 前的同一阈值判断），避免每次 compaction 都调用 Headroom。
3. 保护最近 `HEADROOM_PROTECT_RECENT` 条消息。
4. 跳过 system、安全提示、tool call 结构字段和图片内容。
5. 只对旧 tool observation、长 JSON、search/log-like 输出和冗余中间内容做内容优化。
6. 返回 compaction decision，说明每条消息是否压缩、跳过或失败。
7. 修改任何消息前先调用 `_validate_function_call_sequence()`；若现有 assistant/tool 配对非法，返回 `CompactEvent("L2.5", ..., detail="headroom_skipped_invalid_sequence:<reason>")` 并跳过。

验收命令：

```powershell
python -m pytest tests/test_context_compactor.py
python -m compileall agents
```

重点验收场景：

1. message role 顺序不变。
2. tool call id 不变。
3. 压缩后消息仍满足 LLM API schema。
4. 上下文超限异常仍保留真实原因。

## 7. 阶段 4：RAG 与多模态上下文 audit

状态：已完成。

目标：先观测 RAG wrapper 和长尾证据的 token 浪费；只有显式设置 `HEADROOM_COMPRESS_RAG_RESULTS=optimize` 时才改写长尾 chunk，关键 top evidence 仍默认保护。

实现步骤：

1. 以现有 `mcp.tool_manager.trim_rag_context()` 为第一入口，不新建并行 RAG trim 管线。
2. 在 `trim_rag_context()` 完成排序、去重、chunk 截断和 token 预算控制之后，增加可选 Headroom audit 记录。
3. 文档问答和多模态 RAG 的 evidence 拼接入口只消费 `trim_rag_context()` 返回值，不直接调用 Headroom。
4. 默认不压缩 top evidence。
5. 对以下内容进行 audit：
   - 冗余 JSON wrapper。
   - 重复字段名。
   - top-5 外的长尾 chunk（代码层可用 `HEADROOM_RAG_PROTECT_TOP` 调整，当前模板未公开）。
   - 重复 OCR 文本。
   - 大段日志型文档。
6. 保留所有 citation metadata，包括 `metadata`、`raw_similarity_score`、`retrieval_mode`、`_lex_score`、`_sem_score` 和媒体字段。
7. 只有分数经过校准时才使用 `HEADROOM_RAG_MIN_SCORE`；否则使用 rank-based 规则，避免把 RRF 分数当成绝对相关性阈值。
8. 如果 audit 显示收益稳定，再单独启用 `HEADROOM_COMPRESS_RAG_RESULTS=optimize`。

当前 proof 补充结论：测试过的 RAG JSON wrapper 样本在 `HEADROOM_KOMPRESS_MODEL=disabled` 下为 `router:noop`，因此本阶段只能说明 RAG 后置 audit/optional optimize 接线安全，不能声明 RAG 正文压缩收益已被证明。

验收命令：

```powershell
python -m pytest tests/test_trim_rag_context.py
python -m compileall agents memory core
```

重点验收场景：

1. 输入中存在的 `doc_id`、`chunk`、`chunk_id`、`source`、`page`、`score`、`raw_similarity_score` 不变。
2. 多模态 metadata 不丢。
3. 引用页码可追溯。
4. grounded answer 不因压缩缺证据。

## 8. 阶段 5：对话历史预压缩

状态：已完成。

目标：在安全前提下降低旧对话历史进入 LLM summary 前的 token 成本；若 Headroom 对 plain history no-op，则保留原文继续摘要并记录原因。

实现步骤：

1. 在 `memory/conversation_memory.py` 的 `MemoryManager._compress()` 方法内部增加可选预压缩。
   精确插入点：`_compress()` 将工作记忆拆分为 `to_compress = messages[:-5]` + `keep = messages[-5:]` 之后，对 `to_compress` 拼接文本调用 LLM 摘要（`self._client.messages.create`）之前。
   Headroom 只压缩传给 LLM 摘要的 prompt 文本，不改变 `keep` 部分，不干预 episodic memory 落盘和 working memory 重置逻辑。
2. 默认 `HEADROOM_COMPRESS_HISTORY=0`（需同时 `HEADROOM_ENABLED=1` 才生效）。
3. 保护：
   - 用户近期目标。
   - 文件路径。
   - 明确约束。
   - 错误原因。
   - 工具调用结果中的关键 ID。
4. 压缩失败时 `_compress` 使用原始历史继续运行。
5. 不启用 Headroom memory extra。

当前 proof 补充结论：plain history transcript 在 `HEADROOM_KOMPRESS_MODEL=disabled` 下为 `router:noop`。本阶段已完成的是安全接线、默认关闭、fail-open 和日志指标，通用历史文本压缩收益留给后续轻量文本压缩/回读补强。

验收命令：

```powershell
python -m pytest tests/test_context_memory_enhance.py
python -m compileall memory
```

## 9. 阶段 6：配置、文档与运行手册

状态：已完成。

目标：把功能开关、风险和验证方式同步给维护者。

修改内容：

1. `.env.example` 增加 Headroom 配置块。
2. `doc/IMPLEMENTATION_TRACKER.md` 增加状态记录。
3. 如新增可选依赖，补充安装说明。
4. 增加运行手册（也可通过 `.env` 文件持久化设置，避免每次手动 export）：

```powershell
# 方式一：环境变量（当前终端会话有效）
$env:HEADROOM_ENABLED="1"
$env:HEADROOM_MODE="audit"
python -m pytest tests/test_context_optimizer.py

# 方式二：写入 .env 文件（持久化，推荐）
# HEADROOM_ENABLED=1
# HEADROOM_MODE=audit
```

5. 增加 optimize 试运行手册：

```powershell
$env:HEADROOM_ENABLED="1"
$env:HEADROOM_MODE="optimize"
$env:HEADROOM_COMPRESS_TOOL_OUTPUTS="1"
```

6. 说明回退方式：

```powershell
$env:HEADROOM_ENABLED="0"
```

## 10. 未融合亮点与后续边界

当前 Headroom P0/P1 集成刻意只接入安全、可回退的内部适配器。以下上游亮点已确认，但不应在本计划中误标为已落地：

1. 显式文本压缩 utilities：`SearchCompressor` 和 `LogCompressor` 可针对 `rg/grep` 输出、pytest/npm/cargo/build 日志做更精确压缩；当前 DocFlow 主要通过 `compress()`/ContentRouter 间接受益，尚未在 `run_command`、搜索类工具或日志类工具上做显式策略适配。后续应先做 A/B proof，再决定是否复用上游 utility 或落地 `COMPACTION_TEXT_READBACK_LEARN` 中的轻量文本压缩器。
2. 通用 plain text 压缩：Headroom wiki 提到 `TextCompressor`，但当前源码路由中 plain text 主要走 Kompress/ML 路径；DocFlow 已显式禁用 `HEADROOM_KOMPRESS_MODEL`，因此不能把它作为已融合能力。通用历史文本、普通日志和长说明文本的兜底压缩属于后续补强。
3. CCR 可逆回读：Headroom 的 `headroom_retrieve` 与 DocFlow 现有 `tool_result://`/`read_tool_result` 会形成第二套回读协议。本阶段不启用；如需覆盖 L2.5/RAG/history 压缩前原文，应按 `CompressedOriginStore`/`read_compressed_content` 的 DocFlow 自有协议单独实施。
4. Learn 能力：Headroom learn 会分析历史失败会话并写入 agent-native memory。DocFlow 不应直接导入外部写入器；可以借鉴为轻量 `CompactionLearner`，只根据压缩事件调整阈值和输出建议。
5. Metrics/dashboard：Headroom proxy 的 savings dashboard 依赖 proxy 运行态；DocFlow 当前只记录 trace/log 指标。压缩收益 dashboard 应基于 DocFlow 自有 trace 汇总，不通过 proxy 隐式接管请求。
6. Proxy/MCP/OpenClaw 集成：这些能力改变请求路由或工具列表，超出当前内部适配器边界，仍保持 P2 评审项。

后续实施入口：

- `doc/requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md`
- `doc/plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md`

## 11. 风险与缓解

风险 1：压缩丢失关键信息。
缓解：默认 audit，保护系统提示、近期消息、top evidence 和 exact 内容。

风险 2：依赖导致启动失败。
缓解：延迟导入，未安装时 no-op。

风险 3：RAG citation 不可追溯。
缓解：默认只 audit RAG；显式 optimize 只允许长尾 chunk，top evidence 和 metadata 保持不变。

风险 4：和 `read_tool_result` 形成双回读协议。
缓解：不启用 Headroom CCR retrieval，DocFlow 回读协议保持唯一。

风险 5：性能开销抵消收益。
缓解：设置 `HEADROOM_TIMEOUT_MS`、min token 阈值和对象类型开关。

风险 6：遥测或外部模型引入隐私问题。
缓解：`HEADROOM_TELEMETRY=off`，不启用远程压缩模型。

风险 7：把 Headroom no-op 场景误判为已覆盖。
缓解：plain history、RAG wrapper、普通纯文本日志等 no-op 场景必须记录 reason/trace，并进入后续补强文档，不写成已完成收益。

## 12. 已执行顺序与后续顺序

已执行：

1. 合入本需求与计划文档。
2. 实现 `core/context_optimizer.py` 和单元测试。
3. 接入 `tool_result_store` 的 audit/optimize 模式。
4. 跑真实 Headroom proof，确认结构化工具输出、log/search-like 输出和旧工具观察收益。
5. 开启工具 observation prompt-only optimize。
6. 接入 `ContextCompactor` L2.5 内容级步骤。
7. 接入 RAG 后置 audit/可选长尾 optimize 和 conversation memory 摘要输入预压缩。

后续：

1. 评估显式 `SearchCompressor`/`LogCompressor` 是否比当前 ContentRouter 间接路径更稳定。
2. 实施纯文本/日志轻量兜底压缩。
3. 实施非工具压缩原文回读。
4. 实施压缩参数自适应学习。
5. 根据 trace 再决定是否扩大 RAG optimize 范围或建设 dashboard。

## 13. 最小可交付版本

已交付 MVP 包含：

1. `core/context_optimizer.py`
2. `tests/test_context_optimizer.py`
3. `core/tool_result_store.py` prompt-only audit/optimize 接入
4. `.env.example` 配置
5. trace 指标
6. no-op/fail-open 测试

MVP 之外、需后续单独实施或复审：

1. 通用 plain text/日志兜底压缩。
2. 非工具压缩原文回读。
3. 压缩参数自适应学习。
4. proxy/MCP。
5. ML/Kompress。
6. dashboard。
7. 修改 `requirements.txt`（Headroom 安装通过 Docker `INSTALL_HEADROOM=1` 或独立 Python 3.10+ 环境中的 `requirements-headroom.txt` + `pip install --no-deps headroom-ai==0.27.0` 可选完成）。
