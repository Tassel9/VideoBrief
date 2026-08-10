# DocFlow 项目复盘示例

## 项目背景

DocFlow 是一个面向企业内部文档处理的 AI 助手，主要处理项目复盘、会议纪要、制度说明和接口文档。系统需要支持文档上传、异步解析、摘要生成、关键词抽取、文档纠错和基于文档片段的问答。

## 本期目标

1. 建立文档元信息持久化能力，记录文档标题、类型、上传路径、处理状态和错误信息。
2. 使用 Redis Stream 解耦文档上传和文档处理任务，避免上传接口长时间阻塞。
3. 使用 ChromaDB 建立文档片段向量索引，支持按 doc_id 限定检索。
4. 封装 doc_search、doc_summarize、doc_keywords、doc_proofread 四个 AI Skill。
5. 在 Swagger 中提供完整的文档上传、状态查询、检索、摘要、关键词、纠错和问答接口。

## 当前进展

文档上传接口已经可以保存原始文件，并创建异步处理任务。Worker 从 Redis Stream 消费任务后，会读取原始文件、切片、写入 ChromaDB，并尝试生成摘要和关键词。文档元信息、任务状态和 chunk 映射保存在 SQLite 中。

## 风险点

1. 当前只支持 txt、md、json，尚未支持 PDF、DOCX 和 XLSX。
2. Redis 不应作为长期状态存储，任务状态必须以 SQLite 或 MySQL 为准。
3. ChromaDB 只适合保存向量索引，不适合作为业务主库。
4. 如果 LLM API 失败，摘要和关键词任务可能失败，但文档索引应尽量保留。
5. 目前没有权限控制，管理类接口不适合直接暴露到公网。

## 后续待办

1. 增加文档处理评测用例，验证摘要、关键词和问答质量。
2. 增加 PDF 和 DOCX 解析能力。
3. 为 Skill 调用补充调用记录和错误分析。
4. 重写 README，补充完整 API 示例。
5. 在 Docker Compose 中持久化 data/docflow 和 data/uploads。
