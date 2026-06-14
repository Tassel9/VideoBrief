# VideoBrief 智能视频笔记系统 · 需求文档

> 版本：v4.1 · M0 已完成 (2026-06-15)
> 日期：2026-06-14  
> 定位：面向课程、会议、培训等长视频场景的智能笔记工具。不做"平台"，做"能跑通、能演示、能讲清楚"的后端项目。  
> 技术栈基线：Spring Boot 3.x + MyBatis-Plus + MySQL + Redis + Redisson + RabbitMQ + MinIO

---

## 1. 项目背景与场景

### 1.1 真实场景

- 学生在慕课网上看 2 小时的算法课，想快速定位"动态规划"出现在第几分钟
- 实习生回看 1 小时的入职培训录像，想要一份带时间戳的会议纪要
- 考研党听录播课，希望课后能按关键词搜索"泰勒展开"在哪一段

### 1.2 核心问题

| 问题 | 具体表现 |
|---|---|
| 视频太长，找内容难 | 2h 视频找某个知识点要反复拖进度条 |
| 看完就忘，没笔记 | 纯看视频不做笔记，回顾效率低 |
| 手动记笔记打断学习 | 边看边暂停记笔记，学习流被打断 |
| 大视频上传不稳定 | 弱网下大文件上传中断后从头重传 |
| 解析任务耗时长 | FFmpeg、ASR、AI 摘要都不适合阻塞 HTTP 请求 |
| 重复解析浪费成本 | 同一视频重复上传会重复消耗 ASR/LLM 调用额度 |

### 1.3 系统定位

> 用户上传视频 -> 后台异步解析 -> 生成带时间戳的字幕笔记 + AI 摘要 -> 用户可搜索关键词定位到视频具体位置。

项目目标不是堆"全链路智能解析平台"，而是做一个适合实习生求职展示的"视频笔记助手"：链路闭环、技术点清晰、每个设计都能解释业务价值。

### 1.4 求职展示亮点

| 亮点 | 解决的问题 | 落地方式 |
|---|---|---|
| RabbitMQ 异步解析 | 上传接口不被 FFmpeg/ASR/LLM 长任务阻塞 | 上传完成后只创建任务并投递 MQ，Worker 后台解析 |
| 分片上传 + 断点续传 | 弱网环境下大文件上传失败要重来 | Redis Set 记录已传分片，缺哪片补哪片 |
| Redisson 短锁 + MySQL 唯一索引 | 并发上传同一视频导致重复记录和重复任务 | 锁只保护"查 MD5 + 创建文件对象/任务"短临界区，唯一索引兜底 |
| MD5 内容级去重 | 重复视频反复调用 ASR/LLM 浪费成本 | `file_object` 按 MD5 去重，`user_video` 只做用户关联 |
| 延迟重试 + 手动重试 | 第三方 ASR/LLM 网络抖动导致任务失败 | RabbitMQ TTL 延迟队列分级重试，失败落库后可手动重试 |
| 长文本分段摘要 | 长视频字幕超过大模型上下文窗口 | 按时间段局部摘要，再做二级汇总 |
| 字幕关键词检索 | 用户需要定位知识点出现时间 | MySQL LIKE 查询字幕片段，返回时间点和上下文 |

---

## 2. 功能需求（四层拆解）

### 2.1 用户模块

| 编号 | 功能 | 描述 |
|---|---|---|
| REQ-USER-01 | 用户注册 | 手机号注册，Redis 存验证码 |
| REQ-USER-02 | 用户登录 | JWT 无状态登录 + Token 刷新 |
| REQ-USER-03 | 个人信息 | 查看/修改昵称、头像 |

### 2.2 第一层：视频上传（基础上传闭环）

| 编号 | 功能 | 描述 |
|---|---|---|
| REQ-UPLOAD-01 | 普通上传 | 前端 MultipartFile -> 后端存 MinIO，支持 mp4/mov/avi |
| REQ-UPLOAD-02 | 分片上传 | 前端 5MB 分片 -> 后端逐片接收存本地临时目录 -> 全部分片到齐后合并上传 MinIO |
| REQ-UPLOAD-03 | 断点续传 | Redis Set 记录已上传分片序号 `upload:chunk:{uploadId}`，前端查询后跳过已传分片 |
| REQ-UPLOAD-04 | MD5 去重与秒传 | 上传前计算文件 MD5，后端查 `file_object.file_md5`；命中则只创建 `user_video` 关联，不重复上传和解析 |
| REQ-UPLOAD-05 | 上传进度 | Redis 记录 `upload:chunk:{uploadId}` 和 `upload:info:{uploadId}`，根据已传分片数计算进度 |
| REQ-UPLOAD-06 | 我的视频列表 | 分页查询当前用户上传的所有视频及解析状态 |
| REQ-UPLOAD-07 | 上传安全校验 | 校验文件类型、文件大小、分片序号、分片数量和 MD5 格式 |

### 2.3 第二层：异步解析（解决长耗时阻塞）

| 编号 | 功能 | 描述 |
|---|---|---|
| REQ-ASYNC-01 | 任务创建 | 文件对象创建后在 `video_analysis_task` 表创建 WAITING 状态任务，事务提交后投递 MQ |
| REQ-ASYNC-02 | MQ 异步消费 | `@RabbitListener` 消费解析消息，后台依次执行：提取音频 -> 语音转写 -> AI 摘要 |
| REQ-ASYNC-03 | 任务状态机 | WAITING -> PROCESSING -> SUCCESS / FAILED。消费者通过状态判断保证幂等 |
| REQ-ASYNC-04 | 状态查询 | `GET /api/videos/{id}/status` 返回当前解析进度，`id` 为用户视频记录 ID |
| REQ-ASYNC-05 | 延迟重试 | 消费失败 -> retry_count+1 -> TTL 延迟队列 30s/2min/10min 三级重试，超过 3 次标 FAILED 并记录 error_msg |
| REQ-ASYNC-06 | 手动重试 | `POST /api/videos/{id}/retry` 将 FAILED 任务重置为 WAITING，重新投递 MQ |
| REQ-ASYNC-07 | 消息确认 | RabbitMQ 使用手动 ACK：成功、业务失败已落库、已安排重试后 ACK；未知系统异常进入 DLQ |
| REQ-ASYNC-08 | 任务补偿 | 定时扫描长时间 WAITING 且未被消费的任务，重新投递 MQ，弥补事务提交后发消息失败的轻量一致性缺口 |

### 2.4 第三层：解析结果（用户真正得到什么）

| 编号 | 功能 | 描述 |
|---|---|---|
| REQ-RESULT-01 | 字幕片段 | 语音转写结果按时间段分段存储（`transcript_segment`），每段含 start_time、end_time、content |
| REQ-RESULT-02 | 视频摘要 | AI 对整段视频生成 100-200 字整体摘要 |
| REQ-RESULT-03 | 章节总结 | 按时间区间（每 5-10 min 一段）生成章节标题和局部摘要 |
| REQ-RESULT-04 | 关键词提取 | 提取 5-10 个核心关键词/标签 |
| REQ-RESULT-05 | 内容检索 | `GET /api/videos/{id}/search?keyword=xxx` -> MySQL LIKE 查询字幕片段，返回匹配片段及对应时间点 |
| REQ-RESULT-06 | 结果查看 | 在线查看完整字幕、AI 摘要、关键词和章节 |
| REQ-RESULT-07 | 权限隔离 | 查询字幕、摘要、搜索结果时必须校验 `user_video.user_id`，禁止通过 file_id 越权访问 |

### 2.5 第四层：稳定性增强（黑马点评技术栈迁移）

| 编号 | 功能 | 描述 | 黑马点评对应 |
|---|---|---|---|
| REQ-STABLE-01 | Redis 缓存解析状态 | `video:status:{userVideoId}` 缓存视频状态，TTL 5min，查询先走 Redis | 缓存店铺信息 |
| REQ-STABLE-02 | Redisson 防并发创建 | 锁 key = `video:lock:{fileMd5}`，仅保护"查 MD5 + 创建 file_object/user_video/task"短临界区，不锁上传和解析过程 | 优惠券秒杀分布式锁 |
| REQ-STABLE-03 | MySQL 唯一索引防重复 | `file_object.file_md5` 唯一；`user_video(user_id,file_id)` 唯一；`video_analysis_task.file_id` 唯一 | 数据库兜底 |
| REQ-STABLE-04 | 上传限流 | Redis 固定窗口计数器：每用户每分钟最多 5 次上传请求 | 秒杀限流 |
| REQ-STABLE-05 | 解析并发控制 | 消费者线程池固定 4 线程 + 当前用户 PROCESSING 任务数 <= 2 | 资源隔离 |
| REQ-STABLE-06 | 重试幂等 | 重试前清理旧字幕/摘要，或通过唯一索引 + upsert 防止重复写入 | 消息幂等 |
| REQ-STABLE-07 | 接口文档 | Knife4j / Swagger 自动生成 API 文档 | 接口自测 |

---

## 3. 关键设计决策

### 3.1 文件对象和用户视频记录分离

```
file_object: 全局文件对象，按 file_md5 去重，保存 MinIO object_key
user_video : 用户侧视频记录，表示某个用户拥有/上传了这个文件

好处：
1. 同一用户重复上传同一视频时直接返回已有 user_video
2. 不同用户上传同一视频时只新增 user_video，不重复解析
3. 解析结果挂在 file_id 上，字幕和摘要可以复用
4. API 查询仍然以 user_video.id 为入口，先校验 user_id，避免越权
```

### 3.2 分布式锁只锁短临界区，不锁长任务

```
错误做法：Redisson 锁从上传一直持有到转码+转写+摘要结束（可能几十分钟）

正确做法：
1. 文件上传/分片合并在锁外完成
2. 锁仅保护"检查 MD5 -> 创建 file_object -> 创建 user_video -> 创建 task"（毫秒级）
3. 真正的处理幂等靠 MySQL 唯一索引 + 任务状态判断
```

### 3.3 MQ 一致性采用轻量方案，不上完整 outbox

```
实习生项目不引入完整 outbox 表，避免过度设计。

采用：
1. 数据库事务内写 file_object/user_video/video_analysis_task
2. TransactionSynchronization.afterCommit() 里发送 RabbitMQ 消息
3. 定时补偿任务扫描 WAITING 且超过 2min 未处理的任务，重新投递

这样能解释清楚"DB 写成功但 MQ 发送失败"的处理方式，同时实现成本可控。
```

### 3.4 延迟重试使用 TTL 队列，不依赖 x-delay 插件

```
主队列：video.analysis.queue
重试队列：video.analysis.retry.30s / retry.2m / retry.10m
死信队列：video.analysis.dlq

失败后根据 retry_count 投递到不同 TTL 重试队列；
TTL 到期后通过 DLX 回到主队列；
超过最大次数后标记 FAILED 并记录 error_msg。
```

### 3.5 长视频文本分段摘要（解决上下文超限）

```
完整字幕文本（1h 视频约 2-3 万字）
  -> 按时间段切分（每 10min 一段）
分段 1（00:00-10:00） -> 生成局部摘要 1
分段 2（10:00-20:00） -> 生成局部摘要 2
  ...
  -> 二级汇总
所有局部摘要拼接 -> 大模型生成全文摘要 + 关键词 + 章节标题
```

### 3.6 内容检索不做向量搜索

```
基础版（MVP）：MySQL LIKE 查询 transcript_segment.content
注意点：转义 %, _ 等通配符；按 user_video 校验权限；返回时间点和上下文
进阶版（V2）：大模型将自然语言问题改写为关键词，再走字幕检索
不做：向量数据库 / Embedding / Function Calling（第一版不需要，容易过度包装）
```

---

## 4. 数据模型

| 表 | 说明 | 核心字段 |
|---|---|---|
| `file_object` | 全局文件对象表 | file_md5(UNIQUE), file_name, file_size, duration, object_key |
| `user_video` | 用户视频关联表 | user_id, file_id, display_name, create_time |
| `video_analysis_task` | 解析任务表 | file_id(UNIQUE), submit_user_id, status, retry_count, error_msg |
| `transcript_segment` | 字幕片段表 | file_id, start_time, end_time, content, segment_index |
| `video_summary` | 摘要结果表 | file_id(UNIQUE), summary, keywords, chapters_json |
| `upload_session` | 上传会话表 | upload_id, user_id, file_md5, total_chunks, upload_status |

---

## 5. 技术栈

| 层级 | 技术 | 说明 |
|---|---|---|
| 后端框架 | Spring Boot 3.x | 主应用框架 |
| ORM | MyBatis-Plus | CRUD、分页、条件构造 |
| DB | MySQL 8.0 | 用户、文件、任务、字幕、摘要持久化 |
| 缓存 | Redis 7.x | 验证码、上传进度、状态缓存、限流 |
| 分布式锁 | Redisson | MD5 去重短临界区锁 |
| 消息队列 | RabbitMQ | 异步解析、延迟重试、死信队列 |
| 对象存储 | MinIO | 视频文件、临时合并文件存储 |
| 视频处理 | FFmpeg | 音频提取、长音频分段 |
| AI 转写 | 第三方 ASR API | 语音转字幕，返回时间戳 |
| AI 摘要 | 大模型 API | 分段摘要、关键词、章节标题 |
| 接口文档 | Knife4j / Swagger | API 调试和展示 |
| 容器 | Docker Compose | 本地一键启动中间件和服务 |
| 认证 | JWT + Spring Security | 登录态和接口鉴权 |
| 前端演示 | Vue 3（可选但推荐） | 上传、列表、详情、字幕检索演示页 |

---

## 6. API 接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/user/register` | 用户注册 |
| POST | `/api/user/login` | 用户登录 |
| GET | `/api/user/me` | 当前用户信息 |
| POST | `/api/videos/upload` | 普通上传 |
| POST | `/api/videos/upload/init` | 初始化分片上传 |
| POST | `/api/videos/upload/chunk` | 上传分片 |
| GET | `/api/videos/upload/progress` | 查询上传进度 |
| POST | `/api/videos/upload/complete` | 合并分片 + 创建任务 |
| GET | `/api/videos` | 我的视频列表（分页） |
| GET | `/api/videos/{id}` | 视频详情 + 解析状态 |
| GET | `/api/videos/{id}/status` | 单独查询解析状态 |
| GET | `/api/videos/{id}/transcript` | 字幕片段列表 |
| GET | `/api/videos/{id}/summary` | AI 摘要 + 关键词 + 章节 |
| GET | `/api/videos/{id}/search?keyword=xxx` | 字幕内容检索 |
| POST | `/api/videos/{id}/retry` | 手动重试失败任务 |

---

## 7. MVP 里程碑

| 阶段 | 内容 | 天数 | 累计 |
|---|---|---|---|
| M0 | 工程骨架 + docker-compose + 用户模块 | 2 天 | 2 |
| M1 | 普通上传 + MinIO + 文件对象/用户视频拆分 + MQ 投递 | 2 天 | 4 |
| M2 | 分片上传 + 断点续传 + Redis 进度追踪 | 2 天 | 6 |
| M3 | RabbitMQ 异步消费 + FFmpeg + ASR + 任务状态机 + 延迟重试 | 3 天 | 9 |
| M4 | 分段字幕存储 + 长文本分段摘要 + 关键词提取 + 字幕检索 | 2 天 | 11 |
| M5 | 限流 + 补偿任务 + 部署 + README + 最小演示页 | 2 天 | 13 |

### 7.1 保底 MVP

- 用户登录
- 普通视频上传到 MinIO
- 创建解析任务并通过 RabbitMQ 异步消费
- FFmpeg 提取音频
- ASR/LLM 可先接 mock，再替换真实 API
- 字幕片段、摘要、关键词入库
- 字幕关键词检索

### 7.2 加分项

- 分片上传与断点续传
- MD5 内容级去重和解析结果复用
- RabbitMQ TTL 延迟重试 + DLQ
- Redisson 短锁 + MySQL 唯一索引幂等
- 最小 Vue 演示页
- Docker Compose 全栈启动

---

> v4.1 核心变更：吸收 DoVideoAI 的亮点表达，但不照搬技术堆叠。保留 RabbitMQ 而不是切 RocketMQ；保留短锁幂等而不是 WatchDog 长锁；用 TTL 延迟队列而不是 x-delay 插件；Function Calling 和向量检索只作为 V2 扩展。当前版本重点保证实习生能独立实现、演示和解释。
