# VideoBrief 视频理解 Agent 平台需求

状态：代码实施与真实基础设施闭环完成；外部模型质量和 live Agent/前端人工闭环待部署环境验收  
依据：`2026-08-08` 用户提供的 VideoBrief 项目亮点说明  
界面约束：继续使用现有 VideoBrief 浅色工作台风格，不引入 DOVideo 黑色霓虹主题。

## 1. 目标

在现有 DocFlow/VideoBrief 文档 Agent 基础上补齐视频主链路，使“稳定接入、多模态解析、目标驱动分析、结果校验和结构化输出”成为可运行、可观测、可恢复、可评测的真实能力。

本需求不重建已经存在的 Agent Harness、Supervisor、Critic、HITL、Trace、Checkpoint、模型注册和文档 RAG；视频能力必须接入这些统一基础设施。

## 2. 实施前能力审计

| 项目亮点 | 当前证据 | 结论 |
|---|---|---|
| ASR 与关键帧 OCR 并行、统一时间轴 | 音频 ASR、图片 OCR/caption adapter 已存在；视频分支固定返回 `MM-3 worker` 未配置 | 缺失 |
| Planner-Executor-Critic-Replanner | AgentHarness、ExecutionRouter、Supervisor/DAG、Critic 修订闭环和 EvidenceBoard 已存在 | 基础完成，缺视频接线 |
| 长视频分层 Context | 有通用会话压缩、RAG 与 ContextPackage；没有 VideoContext 时间轴、摘要/最近片段/语义召回三层选择 | 缺失 |
| RabbitMQ + Redis 异步调度、去重和模型治理 | 文档任务使用 Redis Stream；视频无异步任务；RabbitMQ/对象存储未接入 | 部分完成 |
| 统一 Agent Harness、Trace + Checkpoint | canonical AgentHarness、结构化 trace、durable HITL checkpoint 已存在 | 基础完成，缺视频任务 checkpoint |
| Redis + 内容摘要去重、令牌桶、熔断和超时 | 媒体保存 SHA-256；模型超时/重试/熔断已有部分实现；租户限流是进程内滑窗且默认关闭，异常会被软降级放行 | 部分完成 |
| Trace + LLM-as-Judge 四维评测、定位与版本比较 | 已有四维 Judge、轨迹/路由评分与基线比较；没有视频时间轴证据评测集 | 基础完成，缺视频评测 |

## 3. 功能需求

### R-VB01 稳定视频接入

- 支持 `mp4/mov/mkv/avi/webm/m4v`。
- 上传后快速返回 `media_id/task_id/status`，解析不得阻塞 HTTP 请求。
- 支持可配置上传上限；代理层、前端和后端上限必须一致。
- 原始媒体写入对象存储；本地开发允许使用兼容的本地对象存储实现。
- 同租户同用户的相同内容必须复用已完成结果；处理中重复上传必须加入同一任务或返回现有任务。

### R-VB02 视频多模态时间轴

- FFmpeg 将音轨按固定窗口切片，ASR 结果保留 `start_ms/end_ms`。
- FFmpeg 按首帧、场景变化和最大间隔抽取关键帧。
- 关键帧执行 OCR 与 caption；近重复帧用感知哈希过滤。
- ASR 分支与关键帧分支并行；单分支失败时允许降级，双分支失败才使任务失败。
- 语音、OCR、caption 和证据帧按统一窗口合并为 `VideoContext.segments`。

### R-VB03 目标驱动 Agent 分析

- 用户可选择自动、通用、学习、审查、创作模式并输入目标。
- VideoContext 作为受作用域约束的 evidence package 进入 canonical AgentHarness。
- 复杂任务沿用 ExecutionRouter → Supervisor/EvidenceBoard；结果沿用 Critic 修订闭环。
- 输出至少包含核心结论、带时间戳证据和可执行建议；模式可扩展其他结构化 section。
- 每条关键证据必须能映射回真实 VideoSegment，不允许生成越界时间戳。

### R-VB04 长视频 Context

- 全局层：整段视频摘要和主题。
- 最近层：时间轴尾部最近片段，用于追问连续性。
- 召回层：按用户目标从分段 embedding/RAG 中召回相关片段。
- 三层必须去重并受 token/segment 预算约束，选取过程写入 trace。

### R-VB05 异步任务与恢复

- 视频任务使用 durable RabbitMQ 队列；Redis 保存幂等键、分布式锁、热状态和 SSE 进度。
- MySQL/关系存储保存媒体、任务、抽取、VideoContext、checkpoint 和最终结果，作为恢复真源。
- Consumer 使用显式 ack、有限重试和 dead-letter；进程重启后可从最后完成阶段恢复。
- 阶段至少包含：`queued/probing/asr/frames/merging/indexing/analyzing/evaluating/completed/failed`。

### R-VB06 调用治理

- ASR/OCR/caption/LLM 均有硬超时、有限重试和可观测错误分类。
- 模型调用采用可配置令牌桶/并发槽；开启严格模式后限流错误不得被静默放行。
- Provider/模型熔断状态参与路由，恢复后支持半开探测。
- trace 记录 provider、model、latency、retry、fallback、token/cost 和 failure class。

### R-VB07 评测与版本对比

- 在相关性、准确性、完整性、有用性之外，增加时间戳有效率、证据覆盖率和证据忠实度。
- 报告定位到 pipeline stage、segment、tool/provider 和 trace id。
- Control/Candidate 比较必须绑定代码、prompt、模型和 pipeline 版本，输出逐 case delta 与回归列表。
- Judge 失败不得伪装成中性通过；正式门禁要求 Answer 与 Judge 使用不同 provider/model。

### R-VB08 前端工作台

- 保持现有浅色、低饱和、文档工作台视觉语言。
- 显示视频卡片、处理阶段、进度、失败原因和可重试操作。
- 分析面板包含原片播放、目标/模式选择、流式结果、时间戳跳转、证据、Trace、模型与权限信息。
- 当前文档问答、模型选择、Skills、Human Gate、EvidenceBoard 和后台任务功能不得回退。

## 4. 非功能要求

- 所有媒体、任务、结果和播放接口执行 tenant/user/conversation 作用域校验。
- 临时音频/帧在成功、失败、取消和超时路径都必须清理。
- FFmpeg 使用参数数组调用，禁止拼接 shell 命令。
- 前端不得把模型 thought 暴露给用户；只展示公开 trace/阶段信息。
- 新增代码必须有单元测试；关键 API 有集成测试；最终执行前端 build/test 和后端相关回归。

## 5. 完成定义

以下证据全部具备后才能声明完成：

1. 一个真实视频通过上传、异步处理、时间轴合并、RAG 入库、Agent 分析和时间戳播放闭环。
2. ASR 或 OCR 单分支故障降级测试，以及双分支失败测试。
3. 重复上传/并发上传只执行一次昂贵解析的测试。
4. Worker 重启与 checkpoint 恢复测试。
5. 严格限流、超时、熔断和 fallback 测试。
6. 视频评测报告包含七项质量/证据指标和 Control/Candidate 对比。
7. 前端浅色工作台在桌面和窄屏完成上传、进度、分析、追问和证据跳转验收。
8. 全部新增测试、相关回归和前端构建通过。
