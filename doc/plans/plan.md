# VideoBrief 智能视频笔记系统 · 执行计划

> 版本：v4.1 · M0 ✅ 已完成 (2026-06-15) · M1 进行中
> 日期：2026-06-14  
> 基线需求：`doc/requirements/requirements.md` (v4.1)

---

## 1. 总览

基于 **Spring Boot + RabbitMQ + Redis + Redisson + MinIO** 构建课程/会议视频智能笔记系统。核心链路：

> 上传视频 -> MinIO 存储 -> MySQL 创建文件对象/用户视频/解析任务 -> RabbitMQ 异步解析 -> FFmpeg 提取音频 -> ASR 转写字幕 -> 大模型分段摘要 -> 关键词检索定位视频片段。

```mermaid
flowchart LR
    A[用户上传视频] --> B[MinIO 存储]
    B --> C[短锁内查 MD5]
    C --> D[file_object + user_video]
    D --> E[video_analysis_task WAITING]
    E --> F[RabbitMQ 主队列]
    F --> G[Worker 手动 ACK 消费]
    G --> H[FFmpeg 提取音频]
    H --> I[ASR 语音转写]
    I --> J[字幕片段入库]
    J --> K[分段摘要 + 二级汇总]
    K --> L[摘要/关键词入库]
    L --> M[任务 SUCCESS]
    G --> N[TTL 重试队列 / DLQ]
```

---

## 2. 亮点落地映射

| 简历亮点 | 本项目落地方式 | 面试可讲重点 |
|---|---|---|
| 异步任务编排 | RabbitMQ 主队列 + Worker 后台解析 | 上传接口不等待 FFmpeg/ASR/LLM |
| 大文件可靠上传 | 分片上传 + Redis Set 记录分片 | 断点续传、重复分片幂等、临时文件清理 |
| 内容级去重 | `file_object` 按 MD5 去重，`user_video` 做用户关联 | 复用解析结果，减少重复 ASR/LLM 成本 |
| 并发幂等控制 | Redisson 短锁 + MySQL 唯一索引 + 任务状态机 | 不锁长任务，锁只保护创建临界区 |
| 第三方 API 稳定性 | TTL 延迟队列 30s/2min/10min + 手动重试 | 网络抖动、限流、失败落库 |
| 长文本摘要 | 10min 分段局部摘要 + 二级汇总 | 解决上下文超限 |
| 可演示闭环 | 最小 Vue 页面 + Knife4j | 上传、列表、详情、检索一条线演示 |

---

## 3. 环境准备

| 工具 | 版本 | 用途 |
|---|---|---|
| JDK | 17 | 运行环境 |
| Maven | 3.9+ | 构建 |
| MySQL | 8.0 | Docker 部署 |
| Redis | 7.x | Docker 部署 |
| RabbitMQ | 3.12+ | Docker 部署 |
| MinIO | Latest | Docker 部署 |
| FFmpeg | 6.x | 本地 / Worker 容器内置 |
| Docker Desktop | Latest | 容器化 |
| Node.js | 20+ | 可选，最小 Vue 演示页 |

```bash
docker-compose up -d  # MySQL + Redis + RabbitMQ + MinIO
```

---

## 4. 项目结构

```
VideoBrief/
├── video-brief-parent/       # 父 POM
├── video-brief-common/       # 公共：R、异常、JWT、Redis 工具
├── video-brief-model/        # 实体 + DTO + VO
├── video-brief-service/      # Service + Mapper
├── video-brief-api/          # Controller
├── video-brief-worker/       # MQ 消费者（FFmpeg + ASR + 摘要）
├── video-brief-web/          # 可选：最小 Vue 演示页
├── doc/requirements/ & plans/
├── docker-compose.yml
└── README.md
```

> 不再拆 asr/llm 子模块，Worker 内封装 ASR 和 LLM 调用。项目定位是实习求职展示，优先保证链路可跑通和设计能讲清楚。

---

## 5. 分阶段执行计划

### M0 — 工程骨架 + 用户模块（2 天）

| 任务 | 产出 |
|---|---|
| T0.1 创建 Maven 多模块工程 | 父 POM，Spring Boot 3.x + MyBatis-Plus 3.5.x |
| T0.2 `docker-compose.yml` | MySQL/Redis/RabbitMQ/MinIO 健康检查 |
| T0.3 `application.yml` | 数据源、Redis、RabbitMQ、MinIO 连接 |
| T0.4 统一响应体 + 全局异常 | `R<T>` + `GlobalExceptionHandler` |
| T0.5 `tb_user` DDL + MyBatis-Plus 生成 | Entity/Mapper/Service |
| T0.6 JWT + Security | `JwtUtils`、`JwtAuthFilter`、`SecurityConfig` |
| T0.7 注册 + 登录 + 个人信息 | `/api/user/register`、`/api/user/login`、`/api/user/me` |

**验证**：`mvn clean install` 通过；Postman 注册 -> 登录 -> 查个人信息全链路通过。

---

### M1 — 普通上传 + MinIO + 内容级去重 + MQ 投递（2 天）

| 任务 | 产出 |
|---|---|
| T1.1 核心 DDL | `file_object`、`user_video`、`video_analysis_task` |
| T1.2 MinIO Service | `uploadTempFile(MultipartFile)`、`removeObject(objectKey)` |
| T1.3 普通上传接口 | `POST /api/videos/upload`，接收 MultipartFile + fileMd5 |
| T1.4 内容级去重 | `file_object.file_md5` 全局唯一；`user_video(user_id,file_id)` 用户侧唯一 |
| T1.5 Redisson 短锁 | 锁住"查 MD5 + 创建 file_object/user_video/task"，不锁上传 |
| T1.6 事务提交后发 MQ | `TransactionSynchronization.afterCommit()` 发送任务消息 |
| T1.7 我的视频列表 | `GET /api/videos?page=1&size=10`，按 user_id 过滤 |

**关键设计：上传不放在锁内**

```java
public Long upload(Long userId, MultipartFile file, String fileMd5) {
    FileObject exist = fileObjectMapper.selectByMd5(fileMd5);
    if (exist != null) {
        return attachUserVideo(userId, exist.getId(), file.getOriginalFilename());
    }

    // 文件上传可能耗时，必须在锁外完成
    String objectKey = minioService.uploadTempFile(file);

    RLock lock = redisson.getLock("video:lock:" + fileMd5);
    boolean locked = lock.tryLock(5, 10, TimeUnit.SECONDS);
    if (!locked) {
        throw new BizException("视频创建繁忙，请稍后重试");
    }
    try {
        FileObject again = fileObjectMapper.selectByMd5(fileMd5);
        if (again != null) {
            minioService.removeObject(objectKey);
            return attachUserVideo(userId, again.getId(), file.getOriginalFilename());
        }

        return transactionTemplate.execute(status -> {
            Long fileId = fileObjectService.create(fileMd5, objectKey, file);
            Long userVideoId = userVideoService.create(userId, fileId, file.getOriginalFilename());
            Long taskId = analysisTaskService.createWaiting(fileId, userId);

            TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                @Override
                public void afterCommit() {
                    rabbitTemplate.convertAndSend("video.analysis.exchange", "video.analysis", taskId);
                }
            });
            return userVideoId;
        });
    } finally {
        if (lock.isHeldByCurrentThread()) {
            lock.unlock();
        }
    }
}
```

**验证**：
- 50MB mp4 上传成功，MinIO 有对象，MySQL 有 file_object/user_video/task
- 同一用户重复上传同一 MD5，返回已有 user_video
- 另一个用户上传相同 MD5，只新增 user_video，不新增解析任务
- 人为模拟 MQ 发送失败后，补偿任务能重新投递 WAITING 任务

---

### M2 — 分片上传 + 断点续传（2 天）

| 任务 | 产出 |
|---|---|
| T2.1 `upload_session` 表 | upload_id, user_id, file_md5, total_chunks, status |
| T2.2 初始化 `POST /api/videos/upload/init` | 入参 {fileMd5, fileName, totalChunks, fileSize} -> 返回 {uploadId, uploadedChunks[]} |
| T2.3 上传分片 `POST /api/videos/upload/chunk` | 接收 MultipartFile 分片 -> 存本地临时目录 `{uploadId}/chunk_{index}` |
| T2.4 Redis 分片记录 | `SADD upload:chunk:{uploadId} {index}`，重复分片直接覆盖或跳过 |
| T2.5 进度查询 `GET /api/videos/upload/progress` | `SMEMBERS upload:chunk:{uploadId}` -> 返回已上传分片序号列表 |
| T2.6 合并 `POST /api/videos/upload/complete` | 校验 chunk 齐全 -> 按序合并 -> 上传 MinIO -> 复用 M1 创建逻辑 -> 清理临时文件 + Redis |

**Redis Key 设计**

```
upload:chunk:{uploadId}       -> Set<Integer>  已上传分片序号
upload:info:{uploadId}        -> Hash           userId, fileMd5, fileName, totalChunks, fileSize
upload:expire:{uploadId}      -> String         过期标记，TTL 24h
```

**分片完成后的复用流程**

```
合并本地临时文件
  -> 上传 MinIO 临时对象
  -> 调用 createOrReuseVideo(userId, fileMd5, objectKey)
  -> 短锁内查 file_object
  -> 已存在：删除临时对象，只新增 user_video
  -> 不存在：创建 file_object/user_video/task，afterCommit 发 MQ
```

**验证**：
- 100MB 视频分 20 片上传 -> 合并 -> MinIO 完整文件可播放
- 上传中途关页面 -> 重开 -> progress 返回已传分片 -> 只补缺失分片
- 重复上传同一分片不会导致进度异常
- 合并后临时目录和 Redis key 被清理

---

### M3 — RabbitMQ 异步消费 + FFmpeg + ASR + 重试（3 天）

| 任务 | 产出 |
|---|---|
| T3.1 RabbitMQ 配置 | 主队列、3 个 TTL 重试队列、DLQ、持久化消息 |
| T3.2 消费者骨架 | 手动 ACK，按 taskId 查询任务，状态机幂等 |
| T3.3 原子状态流转 | `UPDATE ... WHERE status='WAITING'`，成功才处理 |
| T3.4 FFmpeg 音频提取 | `ffmpeg -y -i input.mp4 -vn -ac 1 -ar 16000 output.wav` |
| T3.5 长音频分段 | >10min 音频按时间切片，逐段 ASR 后拼接时间戳 |
| T3.6 ASR 转写 | 调第三方 ASR API，返回带时间戳文本，写 `transcript_segment` |
| T3.7 分段摘要 | 每 10min 字幕生成局部摘要，再做全文摘要 + 关键词 + 章节 |
| T3.8 结果幂等 | 重试前清理旧结果，或用唯一索引 + upsert 防止重复写入 |
| T3.9 失败重试 | retry_count < 3 投递 TTL 重试队列；>=3 标 FAILED |
| T3.10 手动重试 | `POST /api/videos/{id}/retry` 重置任务并投递 MQ |

**RabbitMQ 队列设计**

| 队列 | 作用 |
|---|---|
| `video.analysis.queue` | 主消费队列 |
| `video.analysis.retry.30s` | 第 1 次失败延迟 30s |
| `video.analysis.retry.2m` | 第 2 次失败延迟 2min |
| `video.analysis.retry.10m` | 第 3 次失败延迟 10min |
| `video.analysis.dlq` | 消息格式错误、未知异常等死信 |

TTL 重试队列到期后通过 DLX 回到 `video.analysis.queue`，不依赖 RabbitMQ `x-delay` 插件。

**消费者核心逻辑**

```java
@RabbitListener(queues = "video.analysis.queue", ackMode = "MANUAL")
public void handleAnalysis(Message message, Channel channel) throws IOException {
    long tag = message.getMessageProperties().getDeliveryTag();
    Long taskId = Long.valueOf(new String(message.getBody(), StandardCharsets.UTF_8));

    try {
        int updated = taskMapper.markProcessingIfWaiting(taskId);
        if (updated == 0) {
            channel.basicAck(tag, false);
            return;
        }

        AnalysisTask task = taskMapper.selectById(taskId);
        try {
            resultService.clearOldResult(task.getFileId());

            String audioPath = ffmpegService.extractAudio(task.getFileId());
            List<TranscriptSegment> segments = asrService.transcribe(audioPath);
            transcriptMapper.batchUpsert(task.getFileId(), segments);

            SummaryResult result = llmService.segmentedSummarize(segments);
            summaryMapper.upsert(task.getFileId(), result);

            taskMapper.markSuccess(taskId);
            channel.basicAck(tag, false);
        } catch (Exception businessEx) {
            retryService.scheduleRetryOrFail(taskId, businessEx);
            channel.basicAck(tag, false);
        }
    } catch (Exception unknownEx) {
        channel.basicNack(tag, false, false); // 进入 DLQ
    }
}
```

**补偿任务**

```sql
SELECT id
FROM video_analysis_task
WHERE status = 'WAITING'
  AND gmt_modified < DATE_SUB(NOW(), INTERVAL 2 MINUTE);
```

扫描到后重新投递 `video.analysis.queue`。这用于补偿事务提交成功但 MQ 消息发送失败的场景。

**验证**：
- 上传后 RabbitMQ 面板可见消息流转
- Worker 消费后 `transcript_segment` 和 `video_summary` 有数据
- 模拟 ASR 失败，retry_count 递增并进入不同 TTL 重试队列
- 超过 3 次失败后任务标记 FAILED，error_msg 可查
- 手动 retry 后重新消费成功

---

### M4 — 字幕内容检索 + 结果查看（2 天）

| 任务 | 产出 |
|---|---|
| T4.1 视频详情+状态 | `GET /api/videos/{id}` -> user_video + file_object + task 状态 |
| T4.2 字幕查询 | `GET /api/videos/{id}/transcript` -> 按 segment_index 排序返回 |
| T4.3 摘要查询 | `GET /api/videos/{id}/summary` -> 返回 summary + keywords + chapters |
| T4.4 关键词检索 | `GET /api/videos/{id}/search?keyword=Redis` -> 返回匹配片段 + 时间点 |
| T4.5 权限校验 | 所有 `{id}` 先查 `user_video.user_id == currentUserId` |
| T4.6 LIKE 转义 | 搜索词中的 `%`、`_`、`\` 需要转义，避免误匹配 |

**检索 SQL**

```sql
SELECT segment_index, start_time, end_time, content
FROM transcript_segment
WHERE file_id = ?
  AND content LIKE CONCAT('%', ?, '%') ESCAPE '\\'
ORDER BY segment_index;
```

**验证**：
- 搜索"分布式锁" -> 返回 03:12-04:20 对应片段
- 搜不存在的词 -> 返回空列表
- 用户 A 不能通过用户 B 的 user_video.id 查询字幕和摘要

---

### M5 — 限流 + 部署 + README + 最小演示页（2 天）

| 任务 | 产出 |
|---|---|
| T5.1 上传限流 | Redis 固定窗口：`limit:upload:{userId}:{minute}` INCR + EXPIRE 60，阈值=5 |
| T5.2 解析并发控制 | 消费者线程池最大 4；当前用户 PROCESSING 文件数 <= 2 |
| T5.3 定时清理 | `@Scheduled` 清理 >24h 的分片临时文件 + 废弃 upload_session |
| T5.4 Dockerfile | API 镜像 + Worker 镜像（Worker 内置 FFmpeg） |
| T5.5 Docker Compose 全栈 | API + Worker + Nginx + MySQL + Redis + RabbitMQ + MinIO |
| T5.6 README | 项目介绍 + 亮点说明 + 启动步骤 + API 文档链接 + 演示截图 |
| T5.7 最小 Vue 演示页 | 登录、上传、视频列表、详情页、字幕搜索 |
| T5.8 冒烟自测 | 50MB/200MB 视频全链路通过；500MB 分片上传通过 |

**验证**：
- `docker-compose up -d` 全部 healthy
- 注册 -> 上传 -> 等待解析 -> 查看字幕/摘要 -> 搜索关键词，全程无报错
- README 可以按步骤从零启动项目
- 演示页能完成核心闭环

---

## 6. 数据库 DDL

```sql
-- 用户表
CREATE TABLE tb_user (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    phone VARCHAR(20) UNIQUE,
    password VARCHAR(255) NOT NULL,
    nickname VARCHAR(50),
    avatar_url VARCHAR(500),
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 全局文件对象表：按 MD5 内容级去重，不直接代表某个用户的视频
CREATE TABLE file_object (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_md5 VARCHAR(64) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_size BIGINT COMMENT '字节',
    duration INT COMMENT '时长(秒)',
    object_key VARCHAR(500) NOT NULL COMMENT 'MinIO 对象 key',
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_md5 (file_md5)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 用户视频表：用户侧可见记录，API 的 /api/videos/{id} 中 id 指这个表
CREATE TABLE user_video (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    file_id BIGINT NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_file (user_id, file_id),
    INDEX idx_user_id (user_id),
    INDEX idx_file_id (file_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 解析任务表：一个 file_object 对应一个解析任务，结果可被多个 user_video 复用
CREATE TABLE video_analysis_task (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    submit_user_id BIGINT NOT NULL,
    status ENUM('WAITING','PROCESSING','SUCCESS','FAILED') DEFAULT 'WAITING',
    retry_count INT DEFAULT 0,
    error_msg TEXT,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_id (file_id),
    INDEX idx_submit_user_status (submit_user_id, status),
    INDEX idx_status_gmt_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 字幕片段表
CREATE TABLE transcript_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    segment_index INT NOT NULL COMMENT '片段序号',
    start_time DECIMAL(10,3) COMMENT '开始时间(秒)',
    end_time DECIMAL(10,3) COMMENT '结束时间(秒)',
    content TEXT COMMENT '转写文本',
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_segment (file_id, segment_index),
    INDEX idx_file_id (file_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 摘要结果表
CREATE TABLE video_summary (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    summary TEXT COMMENT '全文摘要',
    keywords VARCHAR(500) COMMENT '关键词，逗号分隔',
    chapters_json TEXT COMMENT '章节JSON [{title,start,end}]',
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_id (file_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 上传会话表
CREATE TABLE upload_session (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    upload_id VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    file_md5 VARCHAR(64) NOT NULL,
    file_name VARCHAR(255),
    total_chunks INT NOT NULL,
    uploaded_chunks JSON COMMENT '已上传分片序号数组，可由 Redis Set 同步',
    file_size BIGINT,
    status ENUM('UPLOADING','COMPLETED','ABANDONED') DEFAULT 'UPLOADING',
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_upload_id (upload_id),
    INDEX idx_user_md5 (user_id, file_md5),
    INDEX idx_status_gmt_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

---

## 7. API 接口清单

| 方法 | 路径 | 说明 | 阶段 |
|---|---|---|---|
| POST | `/api/user/register` | 用户注册 | M0 |
| POST | `/api/user/login` | 用户登录 | M0 |
| GET | `/api/user/me` | 当前用户信息 | M0 |
| POST | `/api/videos/upload` | 普通上传 | M1 |
| POST | `/api/videos/upload/init` | 初始化分片上传 | M2 |
| POST | `/api/videos/upload/chunk` | 上传分片 | M2 |
| GET | `/api/videos/upload/progress` | 查询上传进度 | M2 |
| POST | `/api/videos/upload/complete` | 合并分片 + 创建任务 | M2 |
| GET | `/api/videos` | 我的视频列表（分页） | M1 |
| GET | `/api/videos/{id}` | 视频详情 + 解析状态 | M4 |
| GET | `/api/videos/{id}/status` | 单独查询解析状态 | M3 |
| GET | `/api/videos/{id}/transcript` | 字幕片段 | M4 |
| GET | `/api/videos/{id}/summary` | AI 摘要 + 关键词 + 章节 | M4 |
| GET | `/api/videos/{id}/search?keyword=xxx` | 字幕内容检索 | M4 |
| POST | `/api/videos/{id}/retry` | 手动重试失败任务 | M3 |

---

## 8. 风险与应对

| 风险 | 应对 |
|---|---|
| 文件上传放进 Redisson 锁导致锁持有过久 | 上传和合并都在锁外；锁只保护 MD5 查重和记录创建 |
| DB 写成功但 MQ 发送失败 | afterCommit 发送 MQ；定时扫描 WAITING 超时任务补偿投递 |
| RabbitMQ 延迟重试依赖插件 | 使用 TTL 队列 + DLX，不使用 x-delay 插件 |
| 大文件分片临时目录撑爆磁盘 | M5 定时 Job 清理 >24h 的分片目录和 upload_session |
| 不同用户复用同一文件导致越权 | API 只接受 user_video.id；所有查询先校验 user_video.user_id |
| FFmpeg 处理大视频 OOM | 使用文件流处理；>2GB 视频拒绝；Worker 容器限制资源 |
| ASR API 长音频超时 | >10min 音频先 FFmpeg 分段，逐段转写再合并时间戳 |
| 大模型上下文超限 | 分段摘要 + 二级汇总，不一次丢全文 |
| 重试导致字幕重复写入 | `UNIQUE(file_id, segment_index)` + 重试前清理或 upsert |
| LIKE 检索误匹配或通配符注入 | 搜索词转义 `%`、`_`、`\`，并限制最大长度 |

---

## 9. 13 天节奏

```
Day 1-2 : M0 工程骨架 + 用户模块
Day 3-4 : M1 普通上传 + MinIO + file_object/user_video + MQ 投递
Day 5-6 : M2 分片上传 + 断点续传 + Redis 进度追踪
Day 7-9 : M3 RabbitMQ 异步 + FFmpeg + ASR + 分段摘要 + TTL 重试
Day 10-11: M4 字幕查询 + 摘要查看 + 关键词检索 + 权限校验
Day 12-13: M5 限流 + 补偿任务 + Docker 部署 + README + 最小演示页
```

---

## 10. 简历表达草稿

后续真实完成并压测后，可以从以下表达中挑选，不提前写未验证数字：

- 基于 RabbitMQ 将视频解析链路异步化，上传完成后创建解析任务并快速返回，避免 FFmpeg、ASR 和大模型调用阻塞接口。
- 设计分片上传与断点续传机制，通过 Redis Set 记录已上传分片，支持大文件在弱网中断后继续上传。
- 使用 Redisson 短锁结合 MySQL 唯一索引实现 MD5 内容级去重，避免并发上传生成重复任务，并复用已有解析结果降低 AI 调用成本。
- 针对第三方 ASR/LLM 调用失败，设计 TTL 延迟队列分级重试、失败落库和手动重试机制，提高异步任务成功率。
- 对长视频字幕进行分段摘要和二级汇总，解决大模型上下文超限，并提供字幕关键词检索定位视频时间点。

---

> v4.1 核心变更：吸收 DoVideoAI 的业务表达和技术亮点，但按实习项目可落地边界重写。保留 RabbitMQ，不切 RocketMQ；保留短锁幂等，不做 WatchDog 长锁；用 TTL 队列做延迟重试，不依赖 x-delay 插件；引入 `file_object + user_video` 拆分，解决 MD5 复用和用户归属问题。
