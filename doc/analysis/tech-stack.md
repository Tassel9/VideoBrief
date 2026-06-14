# VideoNote 技术栈分析

> 日期：2026-06-15

---

## 一、技术选型总览

| 层级 | 技术 | 版本 | 对标黑马点评 | 选型理由 |
|---|---|---|---|---|
| 框架 | Spring Boot | 3.2.6 | ⬆ 升级 | 黑马教 2.7，3.x 是当前主流 |
| ORM | MyBatis-Plus | 3.5.5 | ✅ 同款 | Lambda 查询、自动填充、分页 |
| DB | MySQL | 8.0 | ✅ 同款 | Docker 部署 |
| 缓存 | Redis | 7.x | ✅ 同款 | 验证码、状态缓存、上传进度 |
| 分布式锁 | Redisson | 3.27.2 | ✅ 同款 | 短临界区锁 |
| 消息队列 | RabbitMQ | 3.12 | ✅ 同款 | 异步任务编排 |
| 对象存储 | MinIO | Latest | ➕ 延伸 | S3 兼容，替代阿里云 OSS |
| 视频处理 | FFmpeg | 6.x | ➕ 业务必需 | 音频提取 |
| 认证 | JWT + Spring Security | — | ✅ 同款 | 无状态认证 |
| 接口文档 | Knife4j | 4.3.0 | ✅ 同款 | Swagger 增强 |
| 工具库 | Hutool | 5.8.25 | — | 验证码生成、字符串处理 |
| 测试 | JUnit 5 + Mockito + H2 | — | — | 单元测试 |

---

## 二、选型取舍

### 为什么用 RabbitMQ 不用 RocketMQ？

- 黑马点评教 RabbitMQ，学习路径一致
- 不需要事务消息、顺序消息等高级特性
- Docker 部署轻量，管理面板直观
- 实习生面试被问 RabbitMQ 比 RocketMQ 更容易应对

### 为什么用 MinIO 不用阿里云 OSS？

- 开源免费，无需云账号
- S3 协议兼容，代码可无缝迁移到 OSS
- Docker 一键部署

### 为什么不引入 Elasticsearch / 向量数据库？

- 字幕内容检索用 MySQL LIKE 足够
- ES/向量检索容易被面试官深问 embedding、召回、排序
- 实习生项目不需要

### 为什么不用 Spring Cloud 微服务？

- 单体项目更可信
- API + Worker 两个进程即可满足需求
- 避免因"过度设计"被质疑

---

## 三、依赖关系

```
Spring Boot 3.2.6 (Parent)
├── spring-boot-starter-web          (API + Common)
├── spring-boot-starter-security     (API)
├── spring-boot-starter-data-redis   (Service)
├── spring-boot-starter-amqp         (Service)
├── mybatis-plus-spring-boot3-starter (Service)
├── redisson-spring-boot-starter     (Service)
├── knife4j-openapi3-jakarta         (API)
├── jjwt-api/impl/jackson 0.12.5     (Common)
├── hutool-all 5.8.25                (Service + API)
├── spring-security-crypto           (Service)
├── spring-boot-starter-validation   (Model)
├── lombok                           (All)
├── spring-boot-starter-test         (Test)
└── h2                               (Test)
```
