# VideoBrief 智能视频笔记系统

> 面向课程、会议、培训等长视频场景的智能笔记工具  
> 当前版本：M1-M5 已完成（完整视频上传→异步解析→结果查询闭环）

## 技术栈

Spring Boot 3.2.6 · MyBatis-Plus 3.5.5 · MySQL 8.0 · Redis 7 · Redisson 3.27.2 · RabbitMQ 3.12 · MinIO · FFmpeg · JWT · Knife4j

## 快速启动

### 1. 启动中间件
```bash
docker-compose up -d
```

这会启动 MySQL、Redis、RabbitMQ、MinIO 四个中间件服务。

### 2. 初始化数据库
```bash
# 连接 MySQL（默认 root/root）后执行：
CREATE DATABASE IF NOT EXISTS videobrief DEFAULT CHARSET utf8mb4;
USE videobrief;
SOURCE doc/sql/m1-schema.sql;
```

### 3. 启动后端 API
```bash
cd video-brief-api
mvn spring-boot:run
```

### 4. 启动 Worker（异步解析消费者）
```bash
cd video-brief-worker
mvn spring-boot:run
```

### 5. 访问接口文档
```
http://localhost:8080/doc.html
```

### 全栈 Docker 启动
```bash
# 先确保中间件已启动
docker-compose up -d mysql redis rabbitmq minio

# 构建并启动应用
docker-compose up -d --build api worker
```

## 项目结构
```
VideoBrief/
├── video-brief-common/       # 公共：R、异常、JWT
├── video-brief-model/        # 实体 + DTO + VO
├── video-brief-service/      # Service + Mapper + MinIO + 限流
├── video-brief-api/          # Controller (端口 8080) + Dockerfile
└── video-brief-worker/       # MQ 消费者 (端口 8081) + Dockerfile
```

## 已完成能力

### 用户模块（M0）
- 注册、登录、Token 刷新、个人信息接口
- JWT + Spring Security 无状态认证
- 验证码防刷（Redis 60s 间隔 + 1h 上限）
- 统一响应体、业务异常、全局异常处理
- 手机号脱敏（`138****8000`）

### 视频上传（M1 + M2）
- **普通上传**：`POST /api/videos/upload` — 上传 mp4/mov/avi 到 MinIO
- **MD5 内容去重**：相同文件只存一份，Redisson 短锁保护查重临界区
- **分片上传**：`POST /api/videos/upload/init` → `/chunk` → `/complete`
- **断点续传**：Redis 记录已上传分片，中断后可恢复
- **进度查询**：`GET /api/videos/upload/progress`
- **超时清理**：定时清理 24h 未完成的上传会话和临时文件
- **权限隔离**：所有接口校验视频归属

### 异步解析（M3）
- **RabbitMQ 解耦**：上传即返回，解析任务异步后台处理
- **完整链路**：FFmpeg 音频提取 → ASR 语音识别 → LLM 摘要生成（当前 mock）
- **状态机幂等**：`WAITING → PROCESSING → SUCCESS / FAILED`
- **TTL 分级重试**：30s → 2min → 10min → 最终失败
- **手动重试**：`POST /api/videos/{id}/retry`
- **进度查询**：`GET /api/videos/{id}/status`（当前步骤 + 百分比）

### 内容输出（M4）
- **字幕查询**：`GET /api/videos/{id}/transcript` — 按时序展示所有片段
- **摘要查询**：`GET /api/videos/{id}/summary` — 全文摘要 + 关键词 + 章节
- **关键词检索**：`GET /api/videos/{id}/search?keyword=xxx` — 定位字幕时间点
- **LIKE 转义**：`%`、`_`、`\` 安全转义
- **Prompt 版本追踪**：摘要附带 prompt 版本和模型名称

### 运维保障（M5）
- **Redis Lua 限流**：上传 init/chunk、搜索等高频接口受控
- **Redis 降级**：不可用时状态查询降级 MySQL，上传保守拒绝
- **Worker 线程池**：core=2 / max=4 / queue=50，拒绝策略 CallerRuns
- **Docker 全栈部署**：API + Worker Dockerfile，compose 一键启动
- **定时清理**：每日凌晨 3 点清理超时上传会话和 Redis key

## API 接口概览

| 方法 | 路径 | 认证 | 说明 |
|---|---|---|---|
| POST | `/api/user/send-code` | 否 | 发送验证码 |
| POST | `/api/user/register` | 否 | 用户注册 |
| POST | `/api/user/login` | 否 | 登录 |
| POST | `/api/user/refresh` | 否 | 刷新 Token |
| GET | `/api/user/me` | 是 | 个人信息 |
| PUT | `/api/user/me` | 是 | 更新个人信息 |
| POST | `/api/videos/upload` | 是 | 普通上传 |
| GET | `/api/videos` | 是 | 我的视频列表 |
| GET | `/api/videos/{id}` | 是 | 视频详情 |
| POST | `/api/videos/upload/init` | 是 | 初始化分片上传 |
| POST | `/api/videos/upload/chunk` | 是 | 上传分片 |
| GET | `/api/videos/upload/progress` | 是 | 上传进度 |
| POST | `/api/videos/upload/complete` | 是 | 完成合并 |
| GET | `/api/videos/{id}/status` | 是 | 解析状态 |
| POST | `/api/videos/{id}/retry` | 是 | 手动重试 |
| GET | `/api/videos/{id}/transcript` | 是 | 字幕查询 |
| GET | `/api/videos/{id}/summary` | 是 | 摘要查询 |
| GET | `/api/videos/{id}/search` | 是 | 关键词搜索 |

## 配置项

关键外置配置（`application.yml` + 环境变量）：

```yaml
videobrief:
  upload:
    chunk-size: 5MB
    max-file-size: 2GB
    cleanup-hours: 24
  jwt:
    secret: ${VIDEO_BRIEF_JWT_SECRET}
    access-expire: 2h
    refresh-expire: 7d
  worker:
    core-pool-size: 2
    max-pool-size: 4
    queue-capacity: 50
```

## V2 展望（本轮不实现）
- 向量数据库 + embedding 检索
- RAG 问答系统
- Function Calling 工具编排
- 真实 ASR/LLM 接入（当前 mock）
- Kubernetes 部署
- 多租户权限体系
