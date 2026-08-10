---
name: doc_summarize
display_name: 文档摘要
description: 生成文档摘要、核心要点和待办事项
when_to_use: 用户要求总结文档、提取要点、理解文档讲了什么或整理待办事项时使用
allowed_tools: [doc_summarize]
allowed_agents: [general, technical]
context: inline
paths: ["**/*.pdf", "**/*.docx", "**/*.md", "**/*.txt", "**/*.json", "**/*.pptx"]
user_invocable: true
category: document
tags: [document, summary]
trigger_keywords: [摘要, 总结, 要点, 概括, 归纳, 概述, 待办, 核心内容, summary, summarize, key points, todo]
version: "1.0.0"
cache_ttl: 0
timeout_s: 45
supports_rerank: false
input_schema:
  type: object
  properties:
    doc_id:
      type: string
    content:
      type: string
output_schema:
  type: object
---

# 文档摘要 Skill

先判断用户是否真的需要摘要，而不是检索、审校或关键词抽取。

使用方式：
1. 如果用户指定了已上传文档，调用 `doc_summarize` 并传入 `doc_id`。
2. 如果用户直接提供文本，调用 `doc_summarize` 并传入 `content`。
3. 返回时保留 `summary`、`key_points`、`todos` 三类信息。

注意事项：
- 摘要聚焦核心论点和结论，不要扩写成新文章。
- `key_points` 控制在 3-6 条。
- 没有待办事项时 `todos` 返回空数组。
