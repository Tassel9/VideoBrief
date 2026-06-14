# VideoBrief 智能视频笔记系统

> 面向课程、会议、培训等长视频场景的智能笔记工具

## 技术栈

Spring Boot 3.x · MyBatis-Plus · MySQL · Redis · Redisson · RabbitMQ · MinIO · FFmpeg · JWT

## 快速启动

### 1. 启动中间件
```bash
docker-compose up -d
```

### 2. 初始化数据库
```sql
CREATE DATABASE IF NOT EXISTS videobrief DEFAULT CHARSET utf8mb4;
```

### 3. 启动后端
```bash
cd video-brief-api
mvn spring-boot:run
```

### 4. 访问接口文档
```
http://localhost:8080/doc.html
```

## 项目结构
```
VideoBrief/
├── video-brief-parent/       # 父 POM
├── video-brief-common/       # 公共：R、异常、JWT
├── video-brief-model/        # 实体 + DTO
├── video-brief-service/      # Service + Mapper
├── video-brief-api/          # Controller (端口 8080)
└── video-brief-worker/       # MQ 消费者 (端口 8081)
```

## 核心亮点
- RabbitMQ 异步解析：上传即返回，FFmpeg/ASR/LLM 后台处理
- 分片上传 + Redis 断点续传
- MD5 内容级去重 + Redisson 短锁并发控制
- TTL 延迟队列分级重试
- 长文本分段摘要 + 二级汇总
- 字幕关键词检索定位视频时间点
