# VideoBrief 视频理解 Agent 平台实施计划

对应需求：`doc/requirements/VIDEOBRIEF_VIDEO_AGENT_PLATFORM_REQUIREMENT.md`  
状态：代码实施与真实基础设施闭环完成；外部模型质量和 live Agent 闭环待部署环境验收

## 1. 实施原则

1. 保留现有 React/TypeScript 浅色工作台，不移植 DOVideo 黑色霓虹主题。
2. 复用 canonical AgentHarness、ExecutionRouter、Supervisor/DAG、Critic、HITL、Trace、Checkpoint、DocumentKnowledgeBase 和模型治理。
3. 视频是新的 evidence pipeline，不建立第二套 Agent 框架。
4. 关系数据库是真源；RabbitMQ 负责 durable delivery；Redis 负责锁、幂等、热状态和进度。
5. 机制先用 fake adapter/runner 做确定性测试，再用真实 FFmpeg/Redis/RabbitMQ/MinIO 做集成验收。

## 2. 分阶段计划

### Phase V0：能力审计与契约

状态：已完成

- 固化 VideoContext、VideoSegment、TranscriptSpan、FrameEvidence 数据契约。
- 固化 MediaTask 状态机、错误分类、任务事件和 API schema。
- 建立七项亮点逐项验收矩阵。

验收：需求文档、实施计划和核心契约测试通过。

### Phase V1：多模态时间轴核心

状态：已完成

- 新增 `core/video_context.py`。
- 新增 FFmpeg runner：探测时长、音轨分片、关键帧抽取、超时与清理。
- 新增 VideoContextProcessor：ASR/帧分支并行、OCR+caption、dHash 去重、部分失败降级、时间窗合并。
- MultimodalExtractionService 在显式开关下接入视频 processor，默认保持安全 unavailable。

验收：fake runner/adapters 覆盖成功、单分支降级、双分支失败、时间轴合并和临时目录清理。

### Phase V2：持久化、对象存储与异步 Worker

状态：已完成

- `media_tasks`、`video_contexts`、`video_segments` 和阶段 checkpoint schema。
- Local/MinIO ObjectStore 抽象；上传原片和证据帧。
- RabbitMQ durable queue、显式 ack、retry/dead-letter。
- Redis 内容摘要幂等键、分布式处理锁、热状态和事件发布。
- 上传接口对视频快速返回任务；补媒体列表、状态、事件、播放、删除和重试 API。

验收：重复上传合并、并发互斥、ack/retry/DLQ、Worker 重启恢复和权限隔离测试。

### Phase V3：检索、长视频 Context 与 Agent 接线

状态：已完成

- 每个 VideoSegment 独立写入 RAG，metadata 含 `start_ms/end_ms/frame_refs`。
- LongVideoContextSelector 组合全局摘要、最近片段和目标相关召回。
- 视频分析请求进入 canonical AgentHarness；复杂度路由沿用现有策略。
- 输出 schema 和 EvidenceVerifier 校验时间戳、来源类型与 claim 支撑。
- 计划/执行/Critic/Replan 结果写入同一 run trace/checkpoint。

验收：时间戳 sources 可追溯，越界/虚构 evidence 被拒绝或触发修订。

### Phase V4：治理与可观测性

状态：已完成

- 将当前软放行的租户限流改为可配置严格模式。
- Redis 令牌桶支持多实例；并发槽、RPM/TPM 与媒体 provider 配额统一。
- 补充 provider 半开熔断、错误分类和阶段指标。
- `/health`/`/monitor` 增加 video worker、RabbitMQ、MinIO、ASR、OCR/caption 状态。

验收：限流、超时、熔断、fallback、恢复探测和监控聚合测试。

### Phase V5：视频评测

状态：已完成

- 视频 case/fixture schema、golden timestamps 和 evidence labels。
- 复用四维 LLMJudge，新增 timestamp validity、evidence coverage、faithfulness。
- Control/Candidate 版本绑定和逐 case 差异报告。
- 输出阶段/segment/provider/trace 级问题定位。

验收：离线报告可复现且 Judge failure fail-closed。

### Phase V6：浅色前端工作台

状态：已完成

- 品牌展示统一为 VideoBrief，保留现有浅色设计 token。
- 上传菜单和附件条增加真实视频任务状态。
- 增加媒体/视频项目列表、重试、删除和播放入口。
- Agent 侧面板接入模式、目标、进度、结构化结果、证据跳转和追问。
- 复用模型、深度、权限、Human Gate、EvidenceBoard、TaskPanel 和对话历史组件。

验收：桌面/窄屏交互、键盘操作、错误态、断线恢复和流式消息测试通过。

### Phase V7：部署与端到端门禁

状态：代码、Compose 与真实媒体基础设施闭环已完成；外部模型质量和 live Agent 闭环待部署环境验收

- Docker 镜像安装 FFmpeg；Compose 增加 RabbitMQ、MinIO 和 Worker。
- 统一前端、FastAPI 和 Nginx 上传上限与流式超时。
- 增加前端生产构建、静态托管和 SPA fallback。
- 执行真实视频闭环、相关后端回归、前端 test/build 和安全检查。

验收：需求完成定义 1-8 全部有直接证据。

## 3. 预期代码落点

```text
core/video_context.py                 时间轴领域模型与长视频分层选择
core/video_processing.py              FFmpeg/ASR/OCR/caption pipeline
core/media_governance.py              去重、锁、令牌桶和调用治理
storage/object_store.py               Local/MinIO 对象存储
storage/media_store.py                任务、segment、context、checkpoint 真源
workers/video_worker.py               RabbitMQ consumer 与阶段恢复
api/main.py                            上传、列表、状态、事件、播放、分析 API
mcp/document_knowledge_base.py         segment 级媒体证据索引
evaluation/video_agent_evaluator.py    视频证据和版本对比评测
frontend/src/api/docflow.ts            视频任务 API client/types
frontend/src/components/video/*        浅色视频工作台组件
```

## 4. 实施顺序与依赖

```text
V0 → V1 → V2 → V3 → V5
           ├──→ V4
           └──→ V6
V4 + V5 + V6 → V7
```

V1 可完全使用 fake runner/adapters 开发；V2 起需要 RabbitMQ/MinIO/Redis 集成环境；真实视频 E2E 还要求 FFmpeg 与至少一组可用 ASR/OCR/caption provider 配置。

## 5. 实施结果（2026-08-08）

- 多模态：ASR 与关键帧 OCR/caption 并行，dHash 去重，降级合并为统一 `VideoContext` 时间轴。
- 异步链路：视频流式落盘/对象存储、MD5/SHA-256 幂等、RabbitMQ durable delivery、阶段进度、重试、DLQ 与 checkpoint 续跑。
- 长视频：全局摘要、最近片段、目标相关召回三层 Context；segment 级索引保留时间戳。
- Agent：视频证据进入现有 AgentHarness/Router/Critic/Replan/Trace/Checkpoint，不维护第二套编排框架。
- 治理：Redis 原子令牌桶、并发协调、超时/熔断沿用 provider 路由，严格模式下治理存储失败 fail-closed。
- 评测：相关性、依据性、完整性、可执行性四维 Judge，附时间戳有效性与版本回归对比。
- 前端：沿用原项目浅色视觉，新增媒体库、任务状态、失败重试、播放、统一时间轴和证据跳转。
- 部署：镜像包含 FFmpeg；Compose 增加 RabbitMQ、MinIO，生产配置强制使用 RabbitMQ 队列。

当前自动化门禁：视频/媒体/长上下文/治理相关后端测试 141 项通过；前端 45 项通过；前端生产构建、Python 编译检查与 Docker Compose 配置校验通过。全仓其余回归在排除受本机持久 Redis 测试数据影响的陈述性记忆测试文件后为 1920 项通过、2 项跳过。

## 6. 真实媒体基础设施闭环（2026-08-08）

可复现入口：`scripts/run_video_platform_e2e.py`；本地报告：`data/e2e/platform-report.json`。

- 验收样本：12 秒 H.264/AAC MP4，100547 bytes。
- 实际组件：FFmpeg 7.1.5、RabbitMQ 4.1、Redis 7.4、MinIO、ChromaDB 0.5.23。
- 最近成功运行：`run_id=d9af82ab95ec`，任务 `completed`，只执行 1 次 attempt；完成后重复 RabbitMQ 投递未再次解析。
- 产物：2 个统一时间轴 segment、3 条 Chroma 记录（摘要 + 2 个时间段）、3 张 MinIO 证据帧。
- 召回与证据：查询“预算审查”命中带时间范围的媒体 segment；`[00:04-00:06]` 引用通过边界校验；长上下文同时选择目标相关片段和最近片段。
- 存储与治理：MinIO 原片回读大小和 SHA-256 一致；Redis 热状态到达 `completed`；原子令牌桶在容量耗尽后拒绝后续请求。

本轮为可重复的工程链路门禁，ASR/OCR/caption 使用确定性适配器，因为当前部署环境没有相应外部 provider key。上线前仍需使用真实 provider 完成中文识别质量、异常降级、成本/时延基线及 live Agent 回答质量验收；因此尚不宣称需求“完成定义”第 1、6、7 项全部完成。
