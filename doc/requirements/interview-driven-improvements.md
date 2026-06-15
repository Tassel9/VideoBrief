# VideoBrief 面试问题驱动改进需求与方案

> 来源：历史面经中的 AI 视频解析平台追问  
> 日期：2026-06-15  
> 当前基线：M0 已完成；M1-M5 仍为待实现能力  
> 目标：把面试官高频关注点转化为下一阶段可落地需求、设计方案和验收标准。
> 对应执行计划：`doc/plans/interview-driven-implementation-plan.md`

---

## 1. 总体判断

这批面试问题关注的不是单点技术名词，而是一个后端项目是否具备真实工程闭环：

- 大文件上传能否稳定完成。
- 长耗时 AI 解析是否会阻塞接口。
- 重复上传、并发上传、重复消费是否会产生脏数据。
- 第三方 ASR/LLM 失败时能否重试、落库、让用户感知。
- Redis、RabbitMQ、MinIO、MySQL 各自故障时有没有边界和兜底。
- AI 输出是否可控，能否减少幻觉并保留可解释来源。

因此，下一步改进不应继续堆概念，而应围绕“可跑通、可演示、可追问”三件事展开。

---

## 2. 改进范围与优先级

| 优先级 | 改进主题 | 对应面试关注 | 建议阶段 |
|---|---|---|---|
| P0 | 视频上传闭环与 MD5 去重 | 上传链路、MD5 前后端计算、分布式锁 key、恶意重复上传 | M1 |
| P0 | 分片上传与断点续传 | 分片状态、5MB 依据、串并行、合并失败、残留清理 | M2 |
| P0 | RabbitMQ 异步任务可靠性 | 长耗时解耦、顺序处理、消息积压、重复消费、失败重试 | M3 |
| P0 | FFmpeg/ASR/LLM 处理链路 | 视频转音频、音频切片、长文本摘要、输出形式 | M3-M4 |
| P1 | AI 幻觉控制与 Prompt 约束 | 是否 RAG、是否提示词、如何发现并减少幻觉 | M4 |
| P1 | Redis 限流与状态缓存 | 限流 key、令牌桶/固定窗口、Redis 挂了怎么办 | M5 |
| P1 | 用户感知与任务状态 | API 调用中断、宕机、最大重试失败后的前端反馈 | M3-M5 |
| P2 | 面试可解释性补强 | JUC、事务、索引、MyBatis #/$、Redis 持久化等追问 | 持续补充 |

---

## 3. P0 改进一：视频上传闭环与内容级去重

### 3.1 改进需求

实现普通视频上传接口，支持用户上传 mp4/mov/avi 文件到 MinIO，并在 MySQL 中创建：

- `file_object`：全局文件对象，按文件 MD5 去重。
- `user_video`：用户侧视频记录，表示某个用户拥有该视频。
- `video_analysis_task`：解析任务，一个文件只创建一个解析任务。

需要回答的面试问题：

- 视频上传到送大模型的完整链路是什么？
- 视频 MD5 在前端还是服务端计算？
- 分布式锁解决什么具体场景问题？
- 分布式锁 key 基于什么设计？
- 前端可能伪造请求重复上传，服务端怎么兜底？

### 3.2 设计方案

1. 前端计算 MD5，用于上传前预检和秒传判断，减少重复上传成本。
2. 服务端不能完全信任前端 MD5。普通上传完成后至少做文件大小、类型、MD5 格式校验；重要场景可在服务端流式复算 MD5。
3. MinIO 上传不放进分布式锁内，避免大文件上传导致锁长时间占用。
4. Redisson 锁只保护短临界区：
   - 查 `file_object.file_md5`
   - 创建 `file_object`
   - 创建 `user_video`
   - 创建 `video_analysis_task`
5. 锁 key 使用 `video:lock:{fileMd5}`。
6. MySQL 唯一索引兜底：
   - `file_object.file_md5` 唯一。
   - `user_video(user_id, file_id)` 唯一。
   - `video_analysis_task.file_id` 唯一。

### 3.3 核心流程

```text
用户上传视频
  -> 文件类型/大小/MD5 参数校验
  -> 上传到 MinIO 临时对象
  -> 获取 Redisson 短锁 video:lock:{fileMd5}
  -> 再查 file_object
      -> 已存在：删除临时对象，只创建或返回 user_video
      -> 不存在：创建 file_object/user_video/video_analysis_task
  -> 事务提交后投递 MQ
  -> 返回 userVideoId 和 WAITING 状态
```

### 3.4 验收标准

- 同一用户重复上传相同 MD5，只返回同一条 `user_video` 或不新增重复记录。
- 不同用户上传相同 MD5，只新增 `user_video`，不重复创建 `file_object` 和解析任务。
- 并发上传同一 MD5 时，最终只有一个 `file_object` 和一个 `video_analysis_task`。
- 锁持有时间只覆盖数据库短操作，不覆盖 MinIO 上传和后续解析。
- 失败时临时 MinIO 对象能被删除或被定时任务清理。

### 3.5 面试讲法

“MD5 是内容级去重标识，但前端 MD5 只能用于优化体验，服务端仍要做校验和数据库唯一索引兜底。Redisson 锁不是为了锁住整个上传或解析流程，而是为了保护查重和建记录这段短临界区。真正的幂等靠锁、唯一索引和任务状态机共同保证。”

---

## 4. P0 改进二：分片上传与断点续传

### 4.1 改进需求

实现大文件分片上传能力，支持弱网中断后继续上传，并能清理未完成或合并失败的临时分片。

需要回答的面试问题：

- 分片续传具体实现逻辑是什么？
- 分片大小为什么定为 5MB？
- 分片上传是串行还是并行？配置几个线程？
- Redis 的分片状态如何设计？
- 先写 Redis 还是先写 MySQL？
- MinIO 分片合并失败后的残余文件如何处理？
- 分片合并时会不会有重复？

### 4.2 设计方案

分片上传拆成四类接口：

| 接口 | 作用 |
|---|---|
| `POST /api/videos/upload/init` | 初始化上传会话，返回 `uploadId` 和已上传分片 |
| `POST /api/videos/upload/chunk` | 上传单个分片 |
| `GET /api/videos/upload/progress` | 查询已上传分片和整体进度 |
| `POST /api/videos/upload/complete` | 校验分片完整性，合并并进入 M1 创建任务流程 |

Redis key 设计：

```text
upload:chunk:{uploadId}  -> Set<Integer>，已上传分片序号
upload:info:{uploadId}   -> Hash，userId/fileMd5/fileName/fileSize/totalChunks/chunkSize
upload:lock:{uploadId}   -> 合并锁，防止重复 complete
```

MySQL 表设计：

```text
upload_session
  id
  upload_id
  user_id
  file_md5
  file_name
  file_size
  chunk_size
  total_chunks
  status: UPLOADING / MERGING / COMPLETED / FAILED / ABANDONED
  error_msg
  gmt_create
  gmt_modified
```

### 4.3 Redis 与 MySQL 写入顺序

推荐顺序：

1. `init` 时先写 MySQL `upload_session`，作为可恢复的会话主记录。
2. 再写 Redis `upload:info:{uploadId}` 和 `upload:chunk:{uploadId}`，用于高频进度查询。
3. `chunk` 上传成功落盘后，再 `SADD upload:chunk:{uploadId} {index}`。
4. `complete` 时以本地临时文件和 MySQL 会话为准，Redis 作为快速判断，不作为唯一真实来源。

这样可以回答 Redis 丢失或重启后的恢复问题：Redis 是进度加速层，MySQL 和临时文件目录是最终校验依据。

### 4.4 分片大小与并发策略

- 默认分片大小：5MB。
- 原因：
  - 太小会导致请求数量过多，增加网关、鉴权、Redis 和磁盘 IO 压力。
  - 太大则弱网失败重传成本高。
  - 5MB 是前端上传体验和服务端压力之间的折中值，可配置。
- 前端并发建议：3-5 个并发上传线程。
- 服务端需要限制单用户同时上传会话数和分片请求频率，防止恶意重复上传压垮磁盘。

### 4.5 合并与清理策略

合并流程：

```text
complete 请求
  -> 获取 upload:lock:{uploadId}
  -> 校验 upload_session 归属当前用户
  -> 校验 totalChunks、每片是否存在、每片大小是否合法
  -> 按 chunk index 顺序合并到临时完整文件
  -> 计算完整文件 MD5，与前端 fileMd5 比对
  -> 上传到 MinIO
  -> 调用 M1 createOrReuseVideo
  -> 更新 upload_session = COMPLETED
  -> 删除本地分片目录和 Redis key
```

清理策略：

- 定时扫描 `UPLOADING/FAILED/ABANDONED` 且超过 24 小时未更新的 `upload_session`。
- 删除本地临时分片目录。
- 删除 `upload:chunk:{uploadId}`、`upload:info:{uploadId}`。
- 如果合并后的临时完整文件已上传 MinIO 但后续建库失败，记录待清理对象 key，定时删除。

### 4.6 验收标准

- 上传中断后重新初始化，能返回已上传分片列表。
- 重复上传同一分片不会导致进度超过 100%。
- 重复点击 complete 只会触发一次合并。
- 缺少任一分片时 complete 返回明确错误，不进入 MinIO 上传。
- 合并后完整文件 MD5 与前端 MD5 不一致时，任务失败并清理临时文件。
- 超时会话能被定时任务清理。

### 4.7 面试讲法

“Redis 记录已上传分片是为了让进度查询和断点续传更快，但我不会把 Redis 当成唯一事实来源。真正合并前会检查 MySQL 会话、本地分片文件和最终 MD5。complete 会加锁，避免重复合并。临时分片目录通过定时任务按 upload_session 状态清理。”

---

## 5. P0 改进三：RabbitMQ 异步任务可靠性

### 5.1 改进需求

视频上传成功后不能同步执行 FFmpeg、ASR、LLM。需要通过 RabbitMQ 将解析任务异步化，并保证重复消费、消费失败、消息积压时系统有可解释的行为。

需要回答的面试问题：

- 上传后 FFmpeg、ASR、LLM 三步是否需要按顺序处理？
- 如何用 MQ 实现顺序？
- MQ 重度依赖时，消息积压或消费者消费不过来怎么办？
- 达到最大重试次数依然失败有什么兜底？
- API 调用中宕机，业务端如何给前端做用户感知？

### 5.2 设计方案

任务维度按 `video_analysis_task` 处理，一个视频对应一个任务。任务内部顺序由 Worker 本地流程保证，不需要把 FFmpeg、ASR、LLM 拆成三个队列。

状态机：

```text
WAITING -> PROCESSING -> SUCCESS
WAITING -> PROCESSING -> FAILED
FAILED  -> WAITING    -> PROCESSING -> SUCCESS/FAILED
```

消费者幂等：

```sql
UPDATE video_analysis_task
SET status = 'PROCESSING', gmt_modified = NOW()
WHERE id = ?
  AND status = 'WAITING';
```

只有更新成功的消费者才能继续执行。重复消息、重复投递、重复消费会因为状态不匹配被 ACK 掉。

### 5.3 消息可靠性策略

| 场景 | 方案 |
|---|---|
| DB 事务提交前发送 MQ | 禁止，避免消息先到但 DB 记录不存在 |
| DB 提交成功但 MQ 发送失败 | `afterCommit` 发送 + 定时补偿扫描 WAITING 超时任务 |
| 消费者业务失败 | 记录 error_msg，按 retry_count 投递 TTL 重试队列后 ACK |
| 消费者未知异常 | NACK 不重回队列，进入 DLQ，避免无限打爆主队列 |
| 重复消息 | 状态机条件更新保证幂等 |
| 消息积压 | 监控队列深度、消费者数量、单任务耗时；扩容 Worker 或限流上传 |

### 5.4 重试队列设计

```text
video.analysis.queue       主队列
video.analysis.retry.30s   第 1 次失败
video.analysis.retry.2m    第 2 次失败
video.analysis.retry.10m   第 3 次失败
video.analysis.dlq         死信队列
```

最大重试次数后：

- `video_analysis_task.status = FAILED`
- 写入 `error_msg`
- 前端详情页展示失败原因和“重新解析”按钮
- 用户点击后调用 `POST /api/videos/{id}/retry`

### 5.5 任务进度与用户感知

建议新增字段：

```text
video_analysis_task
  status
  current_step: UPLOADED / EXTRACT_AUDIO / ASR / SUMMARY / DONE
  progress: 0-100
  retry_count
  error_msg
```

前端通过 `GET /api/videos/{id}/status` 轮询：

- `WAITING`：排队中。
- `PROCESSING`：展示当前步骤和进度。
- `FAILED`：展示失败原因和重试按钮。
- `SUCCESS`：展示字幕、摘要、关键词和章节。

### 5.6 验收标准

- 上传接口能在任务创建后快速返回，不等待解析完成。
- 重复投递同一个 taskId 不会重复解析。
- 模拟 ASR 失败后能进入 30s/2m/10m 重试队列。
- 超过最大重试次数后，任务落库为 FAILED，前端可查询失败原因。
- 停掉 MQ 或 Worker 后，恢复服务能继续处理 WAITING 任务。
- RabbitMQ 管理台能看到主队列、重试队列、DLQ。

### 5.7 面试讲法

“MQ 只负责把视频解析任务异步化。任务内部的 FFmpeg、ASR、LLM 是有顺序的，我在一个 Worker 流程里串行执行，避免跨队列顺序问题。可靠性靠 afterCommit、WAITING 补偿、手动 ACK、状态机幂等和 TTL 重试共同保证。”

---

## 6. P0 改进四：FFmpeg/ASR/LLM 完整处理链路

### 6.1 改进需求

实现从视频文件到最终笔记结果的完整链路：

```text
视频文件 -> FFmpeg 提取音频 -> 音频分段 -> ASR 转写字幕 -> 字幕分段入库 -> LLM 摘要/关键词/章节 -> 结果查询
```

需要回答的面试问题：

- 视频转音频如何实现？
- 音频给大模型是切片还是整段传输？
- 总结功能是按单节还是全章节？
- 视频处理分片是不是 M3U8？
- 分片顺序会不会影响 AI 总结？
- 最终解析内容以什么形式输出给用户？

### 6.2 关键边界

- 上传分片不是 M3U8。上传分片是为了可靠上传，最终会合并成完整视频文件。
- 音频分段是解析阶段的处理策略，目的是避免 ASR 超时和 LLM 上下文超限。
- 大模型不直接处理视频二进制，而是处理 ASR 产生的文本字幕。

### 6.3 FFmpeg 方案

音频提取命令：

```bash
ffmpeg -y -i input.mp4 -vn -ac 1 -ar 16000 output.wav
```

说明：

- `-vn`：去掉视频流，只保留音频。
- `-ac 1`：转单声道，降低 ASR 输入体积。
- `-ar 16000`：16k 采样率，适配常见 ASR。
- Worker 容器内置 FFmpeg，避免宿主机环境不一致。

### 6.4 分段策略

音频分段：

- 小于 10 分钟：整段 ASR。
- 大于 10 分钟：按 10 分钟切片。
- 每段 ASR 返回本段内相对时间戳，服务端合并时加上分段偏移量，形成全局时间戳。

字幕入库：

```text
transcript_segment
  file_id
  segment_index
  start_time
  end_time
  content
```

摘要策略：

```text
字幕片段
  -> 按 5-10 分钟聚合成局部文本
  -> 生成局部摘要和章节标题
  -> 拼接局部摘要
  -> 生成全文摘要、关键词、章节列表
```

### 6.5 输出形式

用户最终看到：

- 整体摘要：100-200 字。
- 关键词：5-10 个。
- 章节列表：标题 + start_time + end_time + 局部摘要。
- 字幕片段：按时间顺序展示。
- 搜索结果：匹配字幕片段 + 上下文 + 可跳转时间点。

### 6.6 验收标准

- Worker 能从 MinIO 下载视频并提取音频。
- 1 小时以上视频能分段 ASR，不因单段过长失败。
- 字幕片段按 `segment_index` 和 `start_time` 正确排序。
- 摘要结果能保留章节顺序，不因分段导致上下文错乱。
- 前端查询结果中有可跳转时间点。

### 6.7 面试讲法

“上传分片只是传输层能力，最终会合并成完整视频。解析阶段我再用 FFmpeg 提取音频并按时间切段。大模型不直接吃视频，而是处理 ASR 字幕。总结是先局部摘要再二级汇总，这样能避免上下文超限，也能保留章节顺序。”

---

## 7. P1 改进五：AI 幻觉控制与 Prompt 约束

### 7.1 改进需求

对 LLM 摘要、关键词、章节生成增加输入边界、输出格式和结果校验，降低幻觉风险。

需要回答的面试问题：

- 是否使用 RAG 还是仅用提示词？
- 如何发现并解决大模型幻觉？
- 具体如何设计提示词减少幻觉？
- 与大模型交互还有哪些扩展功能？
- 是否加入对话能力和追问功能？

### 7.2 MVP 决策

MVP 不做 RAG，不做向量数据库，不做 Function Calling。

原因：

- 当前数据源就是视频字幕，检索范围明确。
- 基础需求是生成摘要、关键词、章节，不需要外部知识增强。
- RAG 会引入 embedding、召回、排序、引用对齐等额外复杂度，面试容易被追问过深。

V2 可以扩展：

- 用户自然语言问题 -> LLM 改写关键词 -> 字幕 LIKE 检索。
- 基于匹配字幕片段生成回答，并附时间戳来源。

### 7.3 Prompt 约束

局部摘要 prompt 要求：

```text
你只能根据给定字幕内容生成摘要。
禁止补充字幕中没有出现的事实、数据、人名、结论。
如果字幕内容不足以判断，请输出“字幕中未提及”。
输出 JSON：
{
  "title": "...",
  "summary": "...",
  "keywords": ["...", "..."],
  "evidence_segment_indexes": [1, 2, 3]
}
```

全文摘要 prompt 要求：

```text
你将收到多个局部摘要。
请按原始时间顺序生成全文摘要、章节和关键词。
不得改变章节顺序。
不得编造未在局部摘要中出现的信息。
输出 JSON：
{
  "summary": "...",
  "keywords": ["...", "..."],
  "chapters": [
    {"title": "...", "start": 0.0, "end": 600.0, "summary": "..."}
  ]
}
```

### 7.4 结果校验

服务端后处理：

- 校验 JSON 格式，不合法则重试一次或标记失败。
- 校验章节 start/end 不越界。
- 校验章节顺序递增。
- 校验关键词数量不超过上限。
- 保存 prompt 版本和模型名称，方便复现问题。
- 对摘要附带 `source_segment_indexes`，便于定位来源字幕。

### 7.5 幻觉发现方式

- 抽样比对摘要中的关键词和结论是否能在字幕中找到来源。
- 对用户点击章节时跳转到对应字幕片段，人工可检查。
- 对“字幕中没有出现但摘要出现”的实体词做简单告警。
- 在测试集中准备空字幕、噪声字幕、重复字幕、短字幕等边界样例。

### 7.6 验收标准

- LLM 输出必须是可解析 JSON。
- 摘要中章节时间范围不越界、不乱序。
- 空字幕或低质量字幕不会生成看似确定的结论。
- prompt 版本、模型名称、调用状态可落库或日志追踪。

### 7.7 面试讲法

“MVP 不做 RAG，因为输入知识源就是本视频字幕。我的幻觉控制主要靠三层：prompt 明确只能基于字幕、输出必须结构化 JSON、服务端校验章节时间和来源片段。后续如果做问答，也会先检索字幕片段，再让模型基于片段回答并返回时间戳。”

---

## 8. P1 改进六：限流、缓存与 Redis 故障边界

### 8.1 改进需求

对高成本接口增加限流，对状态查询增加缓存，同时明确 Redis 不可用时系统如何降级。

需要回答的面试问题：

- 限流加在哪个环节？key 是什么？
- 高并发访问 Redis 执行限流如何保证数据一致性？
- 令牌桶、固定窗口、滑动窗口、漏桶有什么区别？
- Redis 某个节点挂了怎么办？
- Redis 持久化怎么配置？
- 查询最近上传的 10 个视频用 Redis 哪种结构？

### 8.2 限流位置

建议限流点：

| 环节 | key | 目的 |
|---|---|---|
| 发送验证码 | `limit:sms:{phone}:{hour}` | 防短信轰炸 |
| 初始化上传 | `limit:upload:init:{userId}:{minute}` | 防创建大量会话 |
| 上传分片 | `limit:upload:chunk:{userId}:{minute}` | 防分片请求洪峰 |
| 解析重试 | `limit:retry:{userId}:{minute}` | 防手动重试刷任务 |
| 搜索接口 | `limit:search:{userId}:{minute}` | 防 LIKE 查询打满 DB |

MVP 可先使用固定窗口计数器：

```text
INCR key
第一次 INCR 时 EXPIRE 60s
count > threshold 则拒绝
```

如果要求更平滑，再升级滑动窗口或令牌桶。

### 8.3 原子性

简单固定窗口可以用 Redis `INCR` 保证单命令原子性，但 `INCR + EXPIRE` 是两步，存在第一次设置后服务宕机导致 key 无 TTL 的风险。

改进方案：

- 使用 Lua 脚本把 `INCR`、判断是否第一次、`EXPIRE` 放在一次 Redis 执行中。
- 或封装 RedisRateLimiter 工具类，统一限流逻辑。

### 8.4 Redis 不可用策略

按接口成本区分：

| 场景 | Redis 不可用策略 |
|---|---|
| 验证码发送 | 保守拒绝，避免短信成本失控 |
| 上传初始化 | 保守拒绝或本地小窗口限流 |
| 分片进度查询 | 降级查 MySQL/upload_session 和临时目录 |
| 视频状态查询 | 降级查 MySQL |
| 热门列表/最近上传 | 降级查 MySQL |

当前项目是求职展示项目，Redis 部署可先使用单节点 Docker；面试中要说明生产环境会采用主从或哨兵/集群，并配合业务降级。

### 8.5 最近上传 10 个视频

MVP 不需要放 Redis，直接 MySQL：

```sql
SELECT *
FROM user_video
WHERE user_id = ?
ORDER BY gmt_create DESC
LIMIT 10;
```

如果要用 Redis，可用 ZSet：

```text
recent:videos:{userId}
score = upload timestamp
member = userVideoId
```

但要注意缓存一致性和回源逻辑。面试回答可以说：“MVP 先查 MySQL，索引覆盖后足够；Redis ZSet 是高频访问时的优化，不提前过度设计。”

### 8.6 验收标准

- 上传初始化和分片上传达到阈值后返回明确限流错误。
- 限流 Lua 脚本在并发压测下不会出现计数异常。
- Redis 停止后，状态查询可降级查 MySQL。
- 限流失败、Redis 异常都有日志，便于排查。

### 8.7 面试讲法

“我不会所有地方都依赖 Redis。分片进度和状态缓存可以降级查库，上传和短信这类高成本接口在 Redis 不可用时会保守拒绝。限流 MVP 用固定窗口，原子性用 Lua 保证，后续可以根据流量特征升级令牌桶或滑动窗口。”

---

## 9. P1 改进七：MinIO 残留与资源清理

### 9.1 改进需求

补齐 MinIO 临时对象、本地分片目录、合并临时文件和失败任务的清理机制。

需要回答的面试问题：

- MinIO 分片合并失败如何处理？
- 未合并成功的残余分片文件怎么清理？
- 恶意重复上传会对服务造成什么影响，怎么防？

### 9.2 设计方案

资源分三类：

| 资源 | 产生位置 | 清理方式 |
|---|---|---|
| 本地分片目录 | `/tmp/videobrief/upload/{uploadId}` | upload_session 超时清理 |
| 合并临时文件 | `/tmp/videobrief/merge/{uploadId}.mp4` | complete 成功/失败后立即清理 |
| MinIO 临时对象 | `tmp/{uploadId}/{fileName}` | 建库成功后转正；失败进入待清理表 |

建议增加清理任务：

```text
UploadCleanupJob
  -> 扫描 24h 未更新的 UPLOADING/FAILED upload_session
  -> 删除本地分片目录
  -> 删除 Redis upload key
  -> 标记 ABANDONED

ObjectCleanupJob
  -> 扫描待删除 MinIO object_key
  -> 删除成功后移除记录
```

### 9.3 验收标准

- complete 失败后不会留下合并临时文件。
- 超时上传会话能被标记为 ABANDONED。
- 清理任务重复执行是幂等的，文件不存在不报致命错误。
- 恶意重复上传受到限流和会话数限制。

---

## 10. P2 改进八：数据库、事务和索引可解释性

### 10.1 改进需求

补充核心 SQL、索引、事务边界和慢 SQL 排查口径，避免面试时只能说“用了 MyBatis-Plus”。

需要回答的面试问题：

- 核心业务流程涉及几张表，如何交互？
- 事务作用是什么，哪些 SQL 场景要加事务？
- MySQL 常用索引类型有哪些？
- 什么是聚集索引？主键索引属于哪种？
- 加了索引但仍然全表扫描怎么排查？
- MyBatis XML 中 `#` 和 `$` 有何区别？

### 10.2 事务边界

必须加事务：

- 创建 `file_object`、`user_video`、`video_analysis_task`。
- 重置失败任务并投递 MQ 前的状态更新。
- 解析成功后写字幕、摘要并更新任务状态。

不应放进事务：

- MinIO 上传大文件。
- FFmpeg 处理。
- ASR/LLM 外部 API 调用。
- 长时间等待 MQ 消费。

### 10.3 索引建议

```sql
UNIQUE KEY uk_file_md5 (file_md5)
UNIQUE KEY uk_user_file (user_id, file_id)
UNIQUE KEY uk_task_file (file_id)
INDEX idx_user_create (user_id, gmt_create)
INDEX idx_task_status_modified (status, gmt_modified)
UNIQUE KEY uk_file_segment (file_id, segment_index)
```

慢 SQL 排查口径：

- 用 `EXPLAIN` 看 type、key、rows、Extra。
- 检查是否对索引列做函数计算。
- 检查 LIKE 是否左模糊。
- 检查隐式类型转换。
- 检查组合索引是否满足最左前缀。
- 检查返回字段是否能覆盖索引。

### 10.4 MyBatis `#` 和 `$`

- `#{}` 使用 PreparedStatement 参数占位，能防 SQL 注入。
- `${}` 是字符串拼接，不能直接接收用户输入。
- 排序字段等必须用白名单映射，不能直接 `${sort}`。

### 10.5 验收标准

- 核心表 DDL 包含唯一索引和查询索引。
- 上传、任务、检索接口有对应 SQL 或 Mapper 方法。
- 搜索接口对 `%`、`_`、`\` 做转义。
- README 或开发文档中能解释主要索引设计。

---

## 11. P2 改进九：Java 并发基础与线程池落地

### 11.1 改进需求

把 JUC 和线程池问题落到 Worker 实现中，不停留在八股回答。

需要回答的面试问题：

- JUC 并发包用过哪些类？
- ReentrantLock 底层原理？
- Java 创建线程几种方式？
- start() 和 run() 区别？
- 本地线程池用了吗？核心参数如何评估？
- 并发场景直接用 HashMap 有什么问题？

### 11.2 项目落地点

| 技术 | 项目使用点 |
|---|---|
| `ThreadPoolTaskExecutor` | Worker 解析任务线程池 |
| `CompletableFuture` | 可选，用于并行处理多个音频分段 ASR |
| `ReentrantLock` | 本地单机临界区示例，不用于分布式去重 |
| `ConcurrentHashMap` | 本地任务进度临时缓存，避免 HashMap 并发问题 |
| `Semaphore` | 可选，用于限制单用户同时 PROCESSING 数量 |

### 11.3 线程池建议

Worker 默认参数：

```text
corePoolSize = 2
maxPoolSize = 4
queueCapacity = 50
keepAliveSeconds = 60
rejectionPolicy = CallerRunsPolicy 或自定义拒绝并记录任务失败
```

理由：

- FFmpeg 和 ASR 都是耗时任务，不能无限并发。
- 本地开发和演示环境资源有限，宁可排队也不要打爆 CPU、内存、ASR API。
- 后续可以按 CPU、内存、ASR 限额和平均任务耗时调整。

### 11.4 验收标准

- Worker 不直接使用无界线程创建方式。
- 线程池参数可配置。
- 队列满时有明确拒绝策略和日志。
- 单用户并发解析数量可控。

---

## 12. 下一阶段执行顺序

建议不要同时开所有改进，按面试价值和闭环优先级推进：

1. M1：先完成普通上传、MinIO、MD5 去重、短锁、任务创建。
2. M2：完成分片上传、断点续传、合并、清理。
3. M3：完成 RabbitMQ、Worker、FFmpeg、状态机、TTL 重试。
4. M4：完成 ASR mock/真实切换、字幕入库、摘要、检索、Prompt 约束。
5. M5：补限流、Redis 降级、清理任务、演示页、README 截图。

---

## 13. 当前不能这样讲

为了避免面试时被追问穿帮，当前代码还未实现的能力不能说成已完成：

- 不能说已经完成视频上传、分片上传、MinIO 文件管理。
- 不能说已经接入 FFmpeg、ASR、LLM。
- 不能说已经实现 RabbitMQ 消费、TTL 重试、DLQ。
- 不能说已经实现 Redis 上传限流、分片进度、状态缓存。
- 不能说已经实现字幕检索、摘要和章节生成。

可以说：

- 当前 M0 已完成用户模块、JWT、统一响应、Docker 中间件骨架。
- M1-M5 是基于面试问题整理出的下一阶段改进计划。
- 每个设计点都有对应业务场景、技术取舍和验收标准。

---

## 14. 后续文档同步项

完成具体代码后，需要同步更新：

- `doc/progress/progress.md`：更新 M1-M5 完成度。
- `doc/plans/interview-driven-implementation-plan.md`：按阶段维护本文件对应的执行任务。
- `doc/plans/plan.md`：必要时将已确认的阶段任务并入主执行计划。
- `doc/analysis/architecture.md`：补充真实落地后的链路图。
- `README.md`：只展示已完成能力，规划项单独标注。
- `doc/log/CHANGELOG.md`：记录每个阶段的新增能力和验证结果。
