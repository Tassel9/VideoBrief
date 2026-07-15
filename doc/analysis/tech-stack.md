# VideoBrief V2 技术栈

最后更新：2026-07-15

| 层级 | 技术 | 版本/用途 |
|---|---|---|
| 语言 | Java | 17 |
| 后端 | Spring Boot | 3.5.16 |
| AI 抽象 | Spring AI | 1.1.8 BOM；三类 OpenAI-compatible 配置 |
| ORM | MyBatis-Plus | 3.5.5；显式 Mapper SQL 承担状态 CAS |
| 数据库 | MySQL | 8.0；任务、上下文、Checkpoint、产物与审计 |
| 缓存/限流 | Redis | 7；上传状态、令牌桶和幂等辅助 |
| 分布式锁 | Redisson | 3.52；上传去重与合并短临界区 |
| 消息 | RabbitMQ | 3.12；解析/Agent、TTL 重试、DLQ、手动 ACK |
| 对象存储 | MinIO | S3-compatible 视频对象存储 |
| 媒体 | FFprobe / FFmpeg | 探测、16 kHz 音频、切片与关键帧 |
| API 安全 | Spring Security + JWT | 无状态认证和用户视频归属校验 |
| Web | Vue 3 + TypeScript + Vite | Pinia、Vue Router、Axios、spark-md5 |
| Web 网关 | Nginx | 静态资源和 `/api` 反向代理 |
| 测试 | JUnit 5、Mockito、Testcontainers、Vitest | 单元、基础设施与前端回归 |

## 选型边界

- API 与 Worker 是两个部署进程，代码保持 Maven 模块化；本轮不拆微服务治理体系。
- RabbitMQ 用于长任务解耦和恢复，不依赖分布式事务；数据库唯一约束、状态 CAS 与幂等键是最终兜底。
- MinIO 只承担对象存储，业务元数据与阶段状态全部保存在 MySQL。
- Redis 不作为任务事实源；AI 令牌桶在 Redis 不可用时 fail-closed。
- Spring AI/适配器负责模型协议与结构化输入输出，Agent 状态机、校验、租约和恢复由 Java 代码控制。
- 不引入 Elasticsearch、向量数据库、RAG、Kubernetes 或开放式工具 Agent。
