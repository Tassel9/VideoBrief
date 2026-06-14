# VideoBrief 智能视频笔记系统

> 面向课程、会议、培训等长视频场景的智能笔记工具

## 技术栈

Spring Boot 3.x · MyBatis-Plus · MySQL · Redis · Redisson · RabbitMQ · MinIO · FFmpeg · JWT

## 快速启动

### 1. 启动中间件
```bash
docker-compose up -d
```

可按 `.env.example` 创建本地 `.env` 覆盖默认口令和连接配置。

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
├── video-brief-model/        # 实体 + DTO + VO
├── video-brief-service/      # Service + Mapper
├── video-brief-api/          # Controller (端口 8080)
└── video-brief-worker/       # MQ 消费者 (端口 8081)
```

## 当前已完成
- Maven 多模块工程骨架
- Docker Compose 中间件：MySQL、Redis、RabbitMQ、MinIO
- 用户注册、登录、Token 刷新、个人信息接口
- JWT + Spring Security 无状态认证
- 统一响应体、业务异常、全局异常处理
- 用户返回对象脱敏，配置支持环境变量覆盖
- 代码风格基线：UTF-8、LF、4 空格缩进

## 规划亮点
- RabbitMQ 异步解析：上传即返回，FFmpeg/ASR/LLM 后台处理
- 分片上传 + Redis 断点续传
- MD5 内容级去重 + Redisson 短锁并发控制
- TTL 延迟队列分级重试
- 长文本分段摘要 + 二级汇总
- 字幕关键词检索定位视频时间点
