# DocFlow 多模态输入与 ReAct 工具规划计划

日期：2026-06-07

本文档单独记录“多模态文档处理输入”和“ReAct 风格 Agent 自主工具选择”的设计、边界和本轮实施状态。

> 文档定位：多模态输入、媒体证据入库和 ReAct 工具链专项设计。
> 何时阅读：修改音频/图片/视频抽取、媒体 RAG、ReAct planner/executor 或策略路由时阅读。
> 不负责：不跟踪普通文档解析和全局排期；全局状态以 `IMPLEMENTATION_TRACKER.md` 为准。

## 1. 需求背景

当前 DocFlow 的主链路已经支持：

- 文本对话：`/chat`
- 文本型文档上传：`txt / md / json / pdf / docx / pptx` 的基础文本抽取
- 文档 RAG：`doc_search`
- Agent memory RAG：`agent_memory_search`
- 意图识别：`IntentRecognizer`
- 工具注册、缓存、熔断和 fallback：`MCPToolManager`

当前仍未完整支持：

- 视频抽帧、视频音轨转写和完整视频理解。
- 图片 OCR/caption 的真实样例验收和图表理解质量评测。
- `ExecutionRouter` 形式的执行策略路由；当前已有 bounded 规则 planner + executor，不从零重做调度 Agent。

## 2. 第一版目标

重要口径：本轮完成的是 **P0 工程骨架**，不是完整多模态/ReAct 生产能力。完整需求只有在本文档后面的交付闭环全部完成后，才能标记为 Done。

本文初始 P0 先做可测试的工程骨架；当前已经接入 Qwen ASR/OCR/caption 适配器，并完成真实录音样例验证，但图片真实样例、视频 worker 和完整评测仍需继续推进：

```text
用户输入
  -> MultimodalInputNormalizer
  -> ContentBlock(text/audio/image/video)
  -> 标记是否 ready 或 needs_extraction
  -> 后续 ASR/OCR/caption/video pipeline 接入点
```

```text
用户问题
  -> ReActToolPlanner
  -> bounded tool decisions
  -> MCPToolManager 执行工具
  -> Agent 基于工具结果回答
```

第一版交付：

- 新增多模态输入归一化模块。
- 新增 ReAct 工具规划模块。
- `/chat` 与 `/documents/chat` 使用 planner 判断是否检索知识库或 Agent memory。
- 新增 `/react/plan` 调试接口。
- 新增 `/multimodal/normalize` 调试接口。
- 新增离线单元测试，不依赖真实 ASR/OCR/视频模型；当前另有真实录音样例验证，图片和视频仍需后续端到端验收。

## 2.1 完整交付闭环

这个需求按阶段交付，不能把 P0 骨架等同于最终完成。

| 阶段 | 状态 | 必须完成的能力 | 验收标准 |
|---|---|---|---|
| P0 工程骨架 | 已完成 | 多模态输入归一化、ReAct 工具规划、调试接口、离线单测 | 单元测试、编译检查、smoke 通过 |
| P1 真实抽取能力 | 进行中 | 音频 ASR、图片 OCR/caption、视频音轨转写和抽帧摘要 | 音频真实样例已验证；图片真实样例和视频 worker 仍待完成 |
| P2 媒体入库与 RAG | 已完成并复测 | 成功/跳过且文本非空的媒体抽取已写入 `documents` collection，并保留媒体审计 metadata | 音频内容可被带同一 `doc_id` 的 `/documents/chat` 检索引用，且 sources 保留媒体审计字段 |
| P3 ReAct 执行闭环 | 已完成 | planner 不只返回计划，还能按步骤执行 tool，记录 action/observation trace | 复杂请求可自动调用多个工具并返回 trace |
| P4 评测与监控 | 纳入 P1.0/P1.4 | 多模态样例评测、策略路由命中率、ReAct 工具成功率、健康心跳 | P1.0 固定 case 覆盖音频转写关键词、OCR 文字和复杂任务路由；P1.4 扩展现有 `/monitor` |

Definition of Done：

```text
用户可以上传文本、语音、图片、视频；
系统能完成必要的抽取和索引；
Agent 能基于 ReAct 决策自主调用知识库、文档工具、Agent memory；
回答能引用原文/抽取结果/工具结果；
关键链路有测试、监控、失败 fallback 和明确日志。
```

## 3. 多模态输入设计

新增模块：

```text
core/multimodal_input.py
```

核心数据结构：

```text
ContentBlock
  modality: text / audio / image / video / unknown
  status: ready / needs_extraction / unsupported
  text
  filename
  content_type
  size_bytes
  digest
  metadata
```

当前处理规则：

| 输入类型 | 当前处理 | 后续接入 |
|---|---|---|
| 文本 | 直接解码为 `text`，状态 `ready` | 切片、RAG、摘要 |
| 音频 | 归一化时标记 `needs_extraction`，`/multimodal/extract` 默认通过 Qwen ASR adapter 转写，并写入 `media_assets` / `media_extractions`；成功/跳过且文本非空时同步写入 `documents` collection；音频类 query 会优先召回 `media_extraction/audio` | 继续补更系统的音频评测集 |
| 图片 | 归一化时标记 `needs_extraction`，`/multimodal/extract` 默认通过 Qwen OCR + Qwen-VL caption adapter 抽取文本证据，并写入一条合并后的 extraction；`metadata.children` 保留 OCR/caption 子结果；成功/跳过且文本非空时同步写入 `documents` collection | 真实图片样例待验收 |
| 视频 | 标记 `needs_extraction`，pipeline=`audio_asr_frame_caption`；第一版不启动视频 worker，返回并持久化稳定 `unavailable` | 音频转写、抽帧、关键画面 caption |
| 未知文件 | 标记 `unsupported` | 后续按白名单扩展 |

## 4. ReAct 工具规划设计

新增模块：

```text
agents/react_planner.py
```

第一版不是完整无限循环 ReAct，而是 bounded planner：

```text
message + available_tools + doc_id/user_id/conv_id
  -> ToolDecision[]
  -> max_steps 限制
```

工具选择规则：

| 场景 | 工具 |
|---|---|
| 文档问答但没有指定 doc_id | `knowledge_search` |
| 围绕指定 doc_id 问答 | `doc_search` |
| 摘要请求 | `doc_summarize` |
| 关键词/实体请求 | `doc_keywords` |
| 纠错/改写请求 | `doc_proofread` |
| 提到“刚才/之前/历史/上次” | `agent_memory_search` |

边界：

- `max_steps` 默认 3，避免无限工具循环。
- 只选择已注册工具。
- 当前 planner 是规则版，后续可增加 LLM planner。
- `IntentRecognizer` 仍保留，用于粗路由和兜底。

## 5. 本轮实施记录

| 需求点 | 状态 | 说明 |
|---|---|---|
| 多模态归一化模块 | P0 已完成 | 新增 `core/multimodal_input.py`。 |
| 多模态调试接口 | P0 已完成 | 新增 `/multimodal/normalize`。 |
| 多模态抽取服务 | 适配器已完成 | 新增 `core/multimodal_extraction.py`，统一 ASR/OCR/caption 结果对象和 fallback 状态。 |
| 音频 ASR 适配器 | 适配器已完成，运行配置已切回 Qwen | 当前 `.env` 使用阿里云百炼 `qwen3-asr-flash`，可选 OpenAI ASR 或本地 `faster-whisper` fallback。单测覆盖 Qwen `input_audio` payload、OpenAI multipart payload、缺 key 和 fallback；真实调用依赖 `DASHSCOPE_API_KEY`。 |
| 图片 OCR/caption 适配器 | 适配器已完成，运行配置已切回 Qwen | 当前 `.env` 使用 `QwenOCRAdapter` 和 `QwenVisionCaptionAdapter`；PaddleOCR 和 OpenAI Vision 保留为可选路径。单测覆盖 Qwen `image_url` payload、OpenAI Responses payload 和 PaddleOCR 结果解析。 |
| 多模态抽取接口 | 已完成媒体持久化 | `/multimodal/extract` 支持单文件上传，新增可选 Form 参数 `user_id` 和 `doc_id`，返回 `media_id`、`extraction_id`、`block`、`extraction` 和 prompt context。 |
| 媒体文件持久化 | 已完成 | 新增 `storage/media_store.py`，原始媒体保存到 `data/media/{media_id}/original{suffix}`，磁盘路径不直接使用上传文件名。 |
| 媒体元数据表 | 已完成 | MySQL `media_assets` 和 `media_extractions` 记录 provider/model/status/text/error/metadata；`success`、`failed`、`unavailable`、`skipped` 均会落库。 |
| 媒体 RAG 入库 | 已完成并复测 | 新增 `DocumentKnowledgeBase.index_media_extraction()`，只按 `extraction_id` 替换媒体 chunk，不复用会按 `doc_id` 删除旧索引的 `index_document()`；metadata 保留 `source_type=media_extraction`、`media_id`、`extraction_id`、`doc_id`、`user_id`、`modality`、`pipeline`、`provider`、`model`、`filename`。 |
| 媒体证据优先召回 | 已完成并验证 | `DocumentKnowledgeBase.search()` 对音频/媒体类 query 扩大召回窗口，并把匹配模态的 `media_extraction` 证据排在文档片段前；重复上传的相同媒体转写会去重。 |
| 媒体调试查询接口 | 已完成 | 新增 `GET /media/{media_id}` 和 `GET /media/{media_id}/extractions`。 |
| 媒体大小限制 | 已完成 | 新增 `DOCFLOW_MEDIA_MAX_BYTES`，默认 `25MB`；超限返回 413，保存前拦截。 |
| ReAct 工具规划模块 | P0 已完成 | 新增 `agents/react_planner.py`。 |
| ReAct 调试接口 | P0 已完成 | 新增 `/react/plan`。 |
| ReAct 执行器 | 已完成 | 新增 `agents/react_executor.py`，可执行 planner 输出的工具决策。 |
| ReAct trace 持久化 | 已完成 | 新增 `react_tool_traces` 表和 `/react/traces` 查询接口。 |
| Chat 链路接入 | 已完成 | `/chat` 使用 planner + executor 执行 `knowledge_search` / `agent_memory_search` 并注入 observations。 |
| Document chat 链路接入 | 已完成 | `/documents/chat` 使用 planner + executor 执行 `doc_search`、Agent memory 和文档工具。 |
| Document chat 媒体证据透传 | 已完成 | `doc_search` 返回媒体结果时保留媒体 metadata，`ReactExecutionResult.evidence_items()` 不再把媒体证据固定改成 `source_type=tool_result`，`/documents/chat` sources 可返回 `source_type=media_extraction`。 |
| ReAct 媒体上下文注入 | 已完成并验证 | `ReActExecutionResult.format_context()` 使用短证据列表替代长 JSON observation；音频/媒体类问题会优先把 `media_extraction audio` 注入 agent 上下文，避免长文档片段截断音频转写。 |
| Web 工作台 MVP | P0 已完成 | 新增 `frontend/` React/Vite/Tailwind 单文档工作台；前端只展示工具调用、参数摘要、状态、observation 和 sources，不展示模型 thought。 |
| 单元测试 | P0 已完成 | 新增并更新 `tests/test_multimodal_input.py`、`tests/test_multimodal_extraction.py`、`tests/test_react_planner.py`、`tests/test_document_knowledge_base.py`、`tests/test_document_chat_sources.py`、`tests/test_multimodal_api.py`、`tests/test_react_executor.py` 和 `tests/test_tool_manager.py`；覆盖媒体入库、doc_id 检索召回、失败/不可用不入库、sources metadata 透传、音频证据优先上下文和缓存命中 rerank。 |

## 5.1 未完成项跟踪

这些事项必须后续继续做，不能在项目说明或简历中表述为已经完整落地。

| 编号 | 状态 | 工作项 | 说明 |
|---|---|---|---|
| MM-1 | 音频样例已验证 | 真实 ASR 适配器 | `QwenASRAdapter`、`OpenAITranscribeAdapter` 与 `FasterWhisperAdapter` 已落地；默认 Qwen 云端路径，离线测试已覆盖 payload、缺 key 和 fallback；真实录音已验证 ASR success、文本入库和 `/documents/chat` sources 追溯。 |
| MM-2 | 适配器已完成 | 图片 OCR/caption 适配器 | `QwenOCRAdapter`、`QwenVisionCaptionAdapter`、`PaddleOCRAdapter` 与 `OpenAIVisionCaptionAdapter` 已落地；默认 Qwen 云端路径，离线测试已覆盖 Qwen/OpenAI payload 与 OCR 解析，真实服务联调需要配置 `DASHSCOPE_API_KEY`。 |
| MM-3 | 未开始 | 视频处理 worker | 支持音轨转写、关键帧抽取、帧 caption、片段摘要。 |
| MM-4 | 已完成 | 媒体文件持久化 | 使用 `data/media/{media_id}/original{suffix}` 保存原始媒体，数据库保留原始 `filename`。 |
| MM-5 | 已完成 | 媒体元数据表 | MySQL 包含 `media_assets` / `media_extractions`、外键和索引，查询接口已接入。 |
| MM-6 | 已完成并复测 | 媒体 RAG 入库 | 已将抽取文本写入现有 `documents` collection；媒体 chunk 使用 `source_type=media_extraction` 和 `extraction_id` 做稳定替换，`doc_search` 300 秒缓存会在媒体入库后清理，避免同 query/doc_id 命中过期空结果；音频/媒体类 query 会优先把 `media_extraction/audio` 放入检索结果和 ReAct 上下文。 |
| RA-1 | 已完成 | ReAct 执行器 | 新增 `agents/react_executor.py`，`ToolDecision[]` 已可执行为 trace 并注入回答上下文。 |
| RA-2 | 已完成 | Tool trace 持久化 | MySQL `react_tool_traces` 记录 action/observation、耗时、错误、缓存和重排状态。 |
| RA-3 | P1.3 未开始 | ExecutionRouter | 在保留 `IntentRecognizer`、`AgentOrchestrator` 和 `ReActToolPlanner` 的前提下，新增 direct tool / bounded ReAct / Plan-and-Solve 策略路由和 strategy trace。 |
| RA-4 | 未开始 | 安全边界 | 工具白名单、最大步数、最大成本、高风险任务强制引用原始证据。 |
| EV-1 | P1.0 未开始 | 多模态/ReAct 评测 | 增加音频 ASR 关键词、图片 OCR/caption 文字、文档正文、多工具调用和复杂任务路由的固定 case。 |

## 6. 后续增强

后续可以继续推进：

- 扩充 ASR/OCR/caption 的真实环境联调和样例验收；当前已验证真实录音 ASR 和音频问答闭环，图片 OCR/caption 仍待真实样例验收。
- 接入媒体 RAG 演示流时必须走真实上传、抽取、索引、检索链路，不能硬编码假 sources；音频路径已跑通，图片和视频仍需补齐。
- 持续完善媒体 chunk 策略、重建任务和管理端可观测性。
- 接入视频抽帧和音轨转写。
- 增加 `ExecutionRouter`，输出 direct tool / bounded ReAct / Plan-and-Solve 的 strategy trace。
- 工具执行 Trace 面向前端只展示 tool、params 摘要、status、observation 和 sources；不展示模型 thought。
- 对高风险工具调用增加审计和最大调用成本限制。

## 7. 验证计划

本轮验证命令：

```text
python -m unittest tests.test_multimodal_input tests.test_multimodal_extraction tests.test_react_planner
python -m unittest tests.test_media_store tests.test_multimodal_api
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
python scripts/docflow_smoke.py
```

本次已执行并通过：

```text
python -m unittest tests.test_react_executor tests.test_agent_memory tests.test_react_planner tests.test_multimodal_input tests.test_multimodal_extraction
python -m unittest tests.test_media_store tests.test_multimodal_api
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
python scripts/docflow_smoke.py
```

2026-06-07 Qwen 多模态适配器复测已执行并通过：

```text
python -m unittest tests.test_multimodal_extraction
python -m unittest discover -s tests
```

2026-06-07 MM-4/MM-5 媒体持久化复测已执行并通过：

```text
python -m unittest tests.test_media_store tests.test_multimodal_api
python -m unittest discover -s tests
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
git diff --check
```

2026-06-07 MM-6 媒体 RAG 入库新增验证：

```text
python -m unittest tests.test_document_knowledge_base tests.test_multimodal_api tests.test_react_executor tests.test_document_chat_sources
python -m unittest discover -s tests
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
git diff --check
```

2026-06-07 MM-6 收口与 Web MVP 验证：

```text
python -m unittest discover -s tests
python -m compileall api agents core mcp memory evaluation storage workers scripts tests
python -m unittest tests.test_document_list_api
npm run build
Playwright: open http://127.0.0.1:5173, snapshot, desktop/mobile screenshots, console error check
```

2026-06-07 音频证据问答闭环验证：

```text
python -m pytest
npm run build
docker compose up -d --build docflow
/documents/search: source_type=media_extraction, modality=audio 排在首位
/react/execute: context 首条 observation 为 media_extraction audio
/documents/chat: sources[0].source_type=media_extraction, sources[0].modality=audio
```
