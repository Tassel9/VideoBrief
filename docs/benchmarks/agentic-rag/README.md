# 长视频 Agentic RAG 与异步调度评测报告

2026-12-08，本机面向项目生产代码完成 5 模块端到端评测，覆盖 **C 端交互延迟（TTFT / P50 / P95 / P99）**、**空召回率与拒答准确率**、**查询意图规划与语义多路检索消融**、**向量库降级与 Checkpoint 5 断点异常续跑**，以及**离线异步队列吞吐（QPS）、积压时长、长尾超时率与 CAS 幂等防重算**。

对话推理调用真实 DeepSeek API（`https://api.deepseek.com/v1`，`deepseek-chat` 路由至 `deepseek-flash` / `DeepSeek-V4.1-Flash`），向量化使用本机离线 `BAAI/bge-base-zh-v1.5`（768 维）。评测数据集包含 3 部长视频多模态标注上下文（40 分钟 / 35 分钟 / 35 分钟，共 110 个 1 分钟 ASR+OCR 片段、22 个 5 分钟知识块）及 32 道标注题（22 道可答题 + 10 道不可答题）。

---

## 核心结论速览

| 评测维度 | 关键实测结果 | 暴露的真实工程边界 / 待优化项 |
|---|---|---|
| **C 端延迟 & TTFT** | `evidence-search` P95 **1,163 ms**（100% < 3s）；`rag/chat` 非流式 TTFT P95 **2,573 ms**，改用原生流式后 TTFT P95 降至 **739 ms（-71.3%）** | `follow-up` 同步阻塞执行完整 `AgentLoop`，TTFT P50 **15.4 s**、P95 **29.0 s**（0% < 3s），需解耦为流式轻问答 |
| **空召回 & 拒答** | `RagService` 不可答题拒答准确率 **100%（10/10）**、脑补率 **0%**；`Agentic RAG` 不可答题脑补率 **0%**、拒答 **80%（8/10）** | `RagService` 默认 `minScore=0.30` 过松（空召回率 0%）且缺 OCR 导致纯画面题 100% 误拒；`Agentic RAG` 缺相似度门控且强校验 `evidence` 非空，致 **20%（2/10）** 不可答题抛异常 |
| **意图规划 & 多路检索** | 完整三路融合相比纯向量单路将 **Segment MRR 从 0.5050 提至 0.8636（+71.0%）**，**纯 OCR 题 MRR 达 1.0000（6/6 首位命中）**；输入上下文压缩 **59.7% 估算 Token**；Critic 二次补证据将 `claimEvidenceSupportRate` 从 **77.08% 提至 82.64%** | 2 道 3 块跨时段综合题在 `maxOutputTokens=2048` 限制下因 JSON 截断触发执行失败（任务完成率 20/22 = 90.9%） |
| **向量库降级** | Qdrant 拒绝连接时自动切本地内存余弦，可用率 **100%**、**Top-3 重合度 1.0000（无损）**、P95 **40 ms**；Qdrant + Embedding 双故障退化纯词项仍保持 **100% 可用**、**Recall@3 = 95.45%** | Qdrant 网络黑洞/挂起场景无熔断冷却，每次检索吃满 `readTimeout=10s`（P95 **10,045 ms**） |
| **Checkpoint 续跑** | 40 分钟 8 块视频在 `after_chunks` / `after_executor` 中断续跑，总模型调用分别减少 **65.4% / 80.8%**，恢复耗时下降 **41.2% / 74.9%**；Redis 全宕机仅凭 MySQL 续跑成功率 **100%**，旧版本脏写拦截 **100%** | 续跑已有 Executor 草稿时仍会触发 1 次 `selectRelevant`（1 次意图规划 + 1 次 query 向量化） |
| **离线队列 & CAS** | 8 worker 突发 48 任务吞吐 **16.92 QPS（1,015 tasks/min，较 4 worker +116.4%）**，积压 P95 降 **45.5%**，长尾协作超时精准拦截 **4.17%**；Broker 失败补偿 + 5 倍重复投递风暴（120 投递 / 24 任务）实现 **100% 恢复、0 次重复算力消耗（节省 80.0%）** | 本次环境 Docker 守护进程未启动，离线状态机与队列在 H2 MySQL 模式与本地并发队列上验证，真实 Docker 集群压测需在容器环境复跑 |

---

## 一、C 端交互延迟（TTFT 与 P50 / P95 / P99）

在 2 次预热后，分别对视频内搜索（`evidence-search`，N=20）、单视频 RAG 非流式问答（`rag_chat_nonstream`，N=20）、同等上下文的 DeepSeek 原生流式对照（`rag_chat_stream_ref`，N=20）和 Agentic 追问（`agent_follow_up`，N=10）计时。当前生产代码 [DeepSeekUtils.java](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/main/java/com/example/server/utils/DeepSeekUtils.java#L97) 全局配置为 `.stream(false)`，因此非流式接口的 **TTFT 等于完整 E2E 延迟**。

| 接口 / 模式 | 流式 | 样本数 | TTFT 均值 | TTFT P50 | TTFT P95 | TTFT P99 | 首字 ≤ 3s 占比 | E2E P50 | E2E P95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /analysis/evidence-search` | 否 | 20 | 873.3 ms | 854.0 ms | **1,163.0 ms** | 1,259.0 ms | **100.0%** | 854.0 ms | 1,163.0 ms |
| `POST /rag/chat`（当前非流式） | 否 | 20 | 1,393.7 ms | 1,143.0 ms | **2,573.0 ms** | 2,733.0 ms | 100.0% | 1,143.0 ms | 2,573.0 ms |
| `POST /rag/chat`（原生流式对照） | **是** | 20 | 457.4 ms | 462.0 ms | **739.0 ms** | **825.0 ms** | **100.0%** | 1,126.0 ms | 1,547.0 ms |
| `POST /analysis/follow-up`（当前 AgentLoop） | 否 | 10 | 16,189.5 ms | **15,381.0 ms** | **29,045.0 ms** | 29,045.0 ms | **0.0%** | 15,381.0 ms | 29,045.0 ms |

- **阶段耗时拆解**：`evidence-search` 中 LLM 意图规划（`planRetrieval`）平均占 **839.9 ms（96.2%）**，本地 `bge-base-zh-v1.5` 向量化占 **29.6 ms**，Qdrant HTTP 检索仅占 **3.0 ms**。
- **优化指向**：模型原生流式 TTFT（含检索）P95 仅 **0.74 秒**，远低于 2～3 秒红线；瓶颈完全在于 `DeepSeekUtils` 关闭了流式输出，以及 `follow-up` 将 C 端追问直接路由到了 4～7 次串行阻塞调用的完整 `AgentLoop`。

---

## 二、空召回率（Empty Recall Rate）与拒答准确率

在全部 **32 道题**（22 道可答题 + 10 道不可答题：4 跨领域 B1、4 同领域未提及 B2、2 反向事实诱导 B3）上实测 `RagService`（生产默认 `minScore = 0.30`）与 `Agentic RAG` 现状，并逐条人工复核了全部不可答题和误拒题的原始文本。

| 链路 | 可答题误空召回 | 可答题总误拒率 | 纯语音题误拒率 (A1+A2) | 纯 OCR 题误拒率 (A3) | 不可答空召回率 | **不可答拒答准确率** | **异常崩溃率** | **幻觉脑补率** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `RagService` (`minScore=0.30`) | 0.0% (0/22) | 45.5% (10/22) | 9.1% (1/11) | **100.0% (6/6)** | 0.0% (0/10) | **100.0% (10/10)** | 0.0% | **0.0%** |
| `Agentic RAG`（当前生产代码） | — | — | — | — | 0.0% (0/10) | **80.0% (8/10)** | **20.0% (2/10)** | **0.0%** |

- **关键发现 1（单模态 RAG 缺 OCR 导致画面题全部误拒）**：`RagService` 仅索引 [VideoContext.transcriptText()](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/main/java/com/example/server/dto/VideoContext.java#L40-L45)（纯 ASR），因此 6 道纯画面配置/代码/表格题（A3）和 3 道依赖 OCR 的音画冲突/排期题（A4）在转写中确实无据可查，被 Prompt 准确拒答；在纯语音可答题（A1+A2）上误拒率仅 9.1%（1/11）。
- **关键发现 2（Agentic RAG 结构性缺拒答协议）**：10 道不可答题中模型均未发生常识脑补（0% 幻觉），但 [AgentLoopService.isResultValid()](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/main/java/com/example/server/service/AgentLoopService.java#L265-L270) 强制要求 `evidence` 非空，导致 **Q23、Q29 抛出 `IllegalStateException: Agent 执行失败`（20% 崩溃）**，其余 8 道拒答题也全部以 `criticPassed=false` 收尾。

### `RagService` 相似度阈值灵敏度扫描（`bge-base-zh-v1.5`）

| `minScore` 阈值 | 可答题误空召回率 (N=22) | 不可答空召回率 (N=10) | B1 跨领域空召回 (N=4) | B2 同领域未提及空召回 (N=4) | B3 反向诱导空召回 (N=2) |
|---:|---:|---:|---:|---:|---:|
| 0.25 | 0.0% (0) | 0.0% (0) | 0.0% | 0.0% | 0.0% |
| **0.30（当前默认）** | **0.0% (0)** | **0.0% (0)** | 0.0% | 0.0% | 0.0% |
| 0.35 | 0.0% (0) | 10.0% (1) | 25.0% | 0.0% | 0.0% |
| 0.40 | 0.0% (0) | 30.0% (3) | 75.0% | 0.0% | 0.0% |
| **0.45（零误杀上限）** | **0.0% (0)** | **30.0% (3)** | **75.0%** | 0.0% | 0.0% |
| **0.50（推荐平衡点）** | **9.1% (2)** | **60.0% (6)** | **100.0%** | 25.0% | 50.0% |
| 0.55 | 31.8% (7) | 80.0% (8) | 100.0% | 50.0% | 100.0% |
| 0.60 | 59.1% (13) | 100.0% (10) | 100.0% | 100.0% | 100.0% |

生产默认 `0.30` 在 `bge-base-zh-v1.5` 分布下过低（不可答题 Top-1 均值达 `0.4634`），未能触发零成本空召回短路；上调至 `0.45～0.50` 可在 0%～9.1% 误杀代价下拦截 75%～100% 跨领域无关查询，再配合 LLM 严格拒答守住近义陷阱（B2/B3）。

---

## 三、查询意图规划、语义多路检索消融与 Agentic 自纠

### 1. 四组配对检索消融（22 道可答题，35～40 分钟视频 / 7～8 块 → Top-3）

| 检索方案 | Chunk Recall@3 | 全块命中率 | **Segment MRR** | **纯 OCR 题 MRR (A3)** | A1 语义 MRR | A2 术语 MRR | A4 综合 MRR | 字符压缩率 | 估算 Token 压缩率 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `vector_only`（纯向量单路） | 95.45% | 90.91% | 0.5050 | 0.6180 | 0.4722 | 0.5333 | 0.3805 | 60.0% | 59.7% |
| `no_intent_plan`（关闭意图规划，正则分词） | 95.45% | 90.91% | 0.6263 (+24.0%) | 0.8056 | 0.4722 | 0.7667 | 0.4556 | 59.8% | 59.6% |
| `intent_no_ocr`（有意图规划，关 OCR 通道） | 95.45% | 90.91% | 0.7053 (+39.7%) | 0.7917 | 0.5278 | 0.8667 | 0.6533 | 59.8% | 59.6% |
| **`full_multipath`（完整意图规划 + 三路融合）** | **95.45%** | **90.91%** | **0.8636 (+71.0%)** | **1.0000** | **0.8056** | **0.8667** | **0.7667** | **59.9%** | **59.7%** |

在 7～8 块取 Top-3 的粒度下，四组方案粗排块召回率均达 95.45%，但精排排序质量差距显著：**查询意图规划 + 语义/ASR/OCR 三路融合将 Segment MRR 相对纯向量单路提升 71.0%**；尤其是关闭 OCR 视觉词项通道后纯 OCR 题 MRR 跌回 `0.7917`，完整方案达到 **1.0000（6/6 全部精确排第 1 位）**，保障高价值证据在 `24,000` 字符预算截断中永不丢失。

### 2. Agentic 闭环端到端质量与 Critic 自纠增益

| 模式 | 样本数 | 任务完成率 | 平均轮次 | 首轮通过率 | 最终通过率 | 首轮→终轮 `claimSupport` | `evidenceSupport` | 时间戳覆盖率 | 关键词覆盖率 | 上下文压缩率 | E2E P50 / P95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full_agentic`（按需加载 + 2 轮闭环）** | 22 | 90.9% (20/22) | 1.60 | 40.0% | **55.0%** | **77.1% → 82.6%** | **82.8%** | **100.0%** | **98.8%** | **55.2%** | 8.9 s / 20.2 s |
| `full_context_baseline`（全量直塞对照） | 6 | 83.3% (5/6) | 1.60 | — | 40.0% | — → 72.5% | 72.5% | — | 100.0% | 0.0% | 7.1 s / 17.6 s |

- **Critic 自纠**：首轮未通过的 12 题全部触发定向补证据（`criticEvidenceRefreshes = 12`）并触发 3 次计划修订（`planRevisions = 3`），其中 3 题在第 2 轮转正（转正率 25.0%），整体结论证据支持率提升 **+5.56 个百分点**，且高于无裁剪全量直塞对照（72.5%）。
- **失败样本归因**：`full_agentic` 的 Q21、Q22 与 `full_context_baseline` 的 Q22 均属跨越 3 个 5 分钟块的多点综合题，输出 JSON 触及 `ModelPriorityLimiter` 的 `maxOutputTokens = 2048` 上限被截断，导致结构化解析失败。

---

## 四、向量库降级与 Checkpoint 异常续跑

### 1. 向量库 HTTP 线级故障注入与两级降级

固定已规划意图以隔离基础设施变量，使用真实 `QdrantVectorStore` OkHttp 客户端对 4 种故障状态回放检索：

| 故障模式 | 样本数 | 主链路可用率 | Recall@3 | Segment MRR | **Top-3 Jaccard（vs 正常态）** | 检索 P50 / P95 | 遥测降级计数 |
|---|---:|---:|---:|---:|---:|---:|---|
| `normal`（正常 Qdrant） | 22 | 100.0% | 93.94% | 0.8712 | 1.0000 | 35.0 / 43.0 ms | vector=0, embed=0 |
| `qdrant_refused`（一级降级：拒绝连接） | 22 | **100.0%** | **93.94%** | **0.8712** | **1.0000（无损）** | **34.0 / 40.0 ms** | vector=22/22 |
| `qdrant_blackhole`（一级降级：网络黑洞） | 5 | **100.0%** | 86.67% | 0.9000 | **1.0000（无损）** | **10,039 / 10,045 ms** | vector=5/5 |
| `qdrant_and_embed_down`（二级降级：纯词项） | 22 | **100.0%** | **95.45%** | 0.8390 | 0.6318 | 1.0 / 15.0 ms | embed=22/22 |

- Qdrant 宕机（`connection refused`）时毫秒级回退至 MySQL 持久化的 `chunk.embedding()` 做本地内存余弦计算，**Top-3 排序 100% 无损**且遥测 100% 命中。
- 网络黑洞场景暴露出 [QdrantVectorStore.java](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/main/java/com/example/server/service/QdrantVectorStore.java#L35-L38) 缺少短暂熔断冷却窗口，单次检索耗时飙升至 **10.04 秒**（`readTimeout=10s`）。

### 2. Checkpoint 5 断点异常续跑与 Redis 宕机恢复

以 40 分钟 8 块视频（Video 101 Q03）运行真实 DeepSeek + 本地 BGE，通过 `recoverBeforeConsumerStarts()` 递增 `execution_version` 模拟进程重启续跑（旧版本尝试写入 Checkpoint 经 `TaskExecutionScope.guardWrite()` 验证 **100% 被拦截**）：

| 中断恢复场景 | 预处理执行 | LLM 调用 | Embed 调用 | 总模型调用 | **总调用节省率** | 恢复耗时 | **耗时降幅** | 结构合法 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `no_checkpoint_full_rerun`（无断点基线） | 1 | 16 | 10 | 26 | — | 32,142 ms | — | 是 |
| `after_context`（媒体上下文后中断） | **0** | 15 | 10 | 25 | 3.9% | 36,772 ms* | -14.4%* | 是 |
| `after_chunks`（5 分钟分块后中断） | **0** | 7 | 2 | **9** | **65.4%** | 18,905 ms | **-41.2%** | 是 |
| `after_plan`（Planner 后中断） | **0** | 6 | 2 | **8** | **69.2%** | 14,033 ms | **-56.3%** | 是 |
| **`after_executor`（Executor 草稿后中断）** | **0** | **4** | **1** | **5** | **80.8%** | **8,064 ms** | **-74.9%** | 是 |
| `after_critic_round1_retry`（首轮 Critic 后中断） | **0** | 5 | 2 | **7** | **73.1%** | 15,894 ms | **-50.6%** | 是 |
| **`redis_down_after_executor`（Redis 宕机纯 MySQL 续跑）** | **0** | **4** | **1** | **5** | **80.8%** | **8,542 ms** | **-73.4%** | 是 |

> *注：本次将视频解码预处理简化为 200 ms 占位以聚焦模型调用节省，因此 `after_context` 墙钟波动反映云端 LLM 响应抖动；结合 [video-preprocessing/README.md](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/docs/benchmarks/video-preprocessing/README.md) 实测，真实跳过预处理平均可额外节省 **7.64 s / 5 分钟**（40 分钟视频约 1 分钟级媒体解码与 OCR/ASR 算力）。另外 `after_executor` 仍产生 4 次 LLM（含 1 次 `selectRelevant` 的 `planRetrieval` + Critic + 第 2 轮补证据），如实反映当前 [AgentLoopService.java](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/main/java/com/example/server/service/AgentLoopService.java#L113) 续跑路径。

---

## 五、离线长视频解析：吞吐（QPS）、队列积压、长尾超时与 CAS 幂等

基于生产代码 `AnalysisDispatchService`、`AnalysisTaskService`、`AnalysisTaskRecoveryService`、`VideoAnalysisConsumer` 及 `AgentExecutionBudget` 执行突发压测（80% 常规任务 260 ms、15% 重任务 700 ms、约 4.2% 长尾任务 1,850 ms 触发 1,500 ms 协作超时预算）：

| 压测场景 | Worker | 批量 | 受理 P95 | **吞吐 (QPS)** | **吞吐 (tasks/min)** | 队列积压 P50 | **队列积压 P95** | 长尾超时率 | 重复算力 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 突发队列 | 4 | 24 | 140.3 ms | 6.10 | 366.1 | 1,167.4 ms | 2,364.5 ms | 4.17% (1/24) | **0** |
| 突发队列 | 4 | 48 | 38.5 ms | 7.82 | 469.0 | 2,178.4 ms | 4,578.3 ms | 4.17% (2/48) | **0** |
| 突发队列 | 8 | 24 | 13.3 ms | **13.11 (+114.9%)** | 786.8 | 321.6 ms | **962.5 ms (-59.3%)** | 4.17% (1/24) | **0** |
| 突发队列 | 8 | 48 | 26.1 ms | **16.92 (+116.4%)** | **1,015.1** | 1,182.8 ms | **2,494.1 ms (-45.5%)** | 4.17% (2/48) | **0** |

- **入口限流与防重**（`maxOutstanding = 48`）：48/48 受理，重复提交探针 **8/8 返回 `409 DUPLICATE`**，超容探针 **8/8 返回 `429 AT_CAPACITY`**。
- **Broker 故障补偿 + 5 倍重复投递 CAS 风暴**：24 条任务首次发送全部失败保留 `PENDING` → 补偿扫描 24/24 重投 → 8 消费线程并发投递 **120 条消息（5× 重复）** → **最终完成率 100.0%（24/24）**，**实际算力执行严格等于 24 次（重复算力 = 0 次，节省 80.0% 重复计算）**，单任务最大执行次数 `1`，拦截在途冲突 `17` 次。

---

## 六、评测环境、诚实边界与复跑方法

- **环境**：Windows 11，JDK 21.0.11，Python 3.13 + PyTorch 2.13.0 CPU，本地 `BAAI/bge-base-zh-v1.5`（768 维），云端 DeepSeek API（`deepseek-chat`）。
- **诚实边界**：
  1. 本次执行时宿主机 Docker 守护进程未启动（`com.docker.service` 处于停止状态），因此 Qdrant 协议层使用标准 Qdrant REST 契约服务 [qdrant_local.py](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/scripts/agentic-rag-benchmark/qdrant_local.py) 验证真实 OkHttp 超时与降级路径，关系型任务/Checkpoint 状态机运行在项目既有的 H2 MySQL 兼容模式，离线队列使用并发内存队列驱动生产消费者与 MyBatis SQL 状态机。如需验证真实 InnoDB 事务锁与 RocketMQ Broker 刷盘行为，启动 Docker 后传入 `-QdrantUrl` 或使用 [AnalysisReuseBrokerTest.java](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/test/java/com/example/server/service/AnalysisReuseBrokerTest.java) / [AnalysisBrokerSchedulingTest.java](file:///e:/JavaProject/DOVideo-AI-main/DOVideo-AI-main/server/src/test/java/com/example/server/service/AnalysisBrokerSchedulingTest.java) 复跑。
  2. 数据集为 3 部人工构造的 35～40 分钟技术课程/会议/排障标注文本（非真实视频解码音轨），用于精确量化长视频多块检索与拒答指标，不代表线上真实用户分布均值。
  3. 离线吞吐 QPS 数值依赖单任务模拟时长分布（260～700 ms），仅用于对比 4 vs 8 worker 的并发扩展比与积压降幅，不代表真实长视频端到端视频解码绝对 QPS。

### 复算与复跑

全部原始日志与汇总表均保存在当前目录（`latency.jsonl`、`refusal.jsonl`、`refusal_threshold_sweep.jsonl`、`retrieval_ablation.jsonl`、`agentic_e2e.jsonl`、`degradation.jsonl`、`checkpoint.jsonl`、`offline_queue.jsonl` 及对应 `.csv` 与 `summary.json`）。仅使用 Python 标准库即可独立复算全部指标：

```powershell
python scripts/agentic-rag-benchmark/summarize.py docs/benchmarks/agentic-rag server/target/agentic-rag-recount
```

设置环境变量后可一键完整复跑全部 5 个模块（API Key 仅在进程内存中传递，不落盘）：

```powershell
$env:BENCH_LLM_API_KEY = "<your-deepseek-api-key>"
powershell -File scripts/agentic-rag-benchmark/run.ps1
```
