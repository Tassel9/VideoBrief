---
name: doc_keywords
display_name: 文档关键词
description: 抽取文档关键词、实体和主题
when_to_use: 用户要求提取关键词、主题、实体、标签或为文档建立索引时使用
allowed_tools: [doc_keywords]
allowed_agents: [general, technical]
context: inline
paths: ["**/*.pdf", "**/*.docx", "**/*.md", "**/*.txt", "**/*.json", "**/*.pptx"]
user_invocable: true
category: document
tags: [document, keywords, entity]
trigger_keywords: [关键词, 实体, 主题, 标签, 索引, 提取, 命名实体, keyword, entity, topic, tag, index]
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

# 文档关键词 Skill

用于从文档或用户提供的文本中抽取结构化关键词、实体和主题。

使用方式：
1. 已上传文档传 `doc_id`。
2. 直接文本传 `content`。
3. 返回时保留 `keywords`、`entities`、`topics`。

注意事项：
- 关键词应短而稳定，避免把整句当作关键词。
- 实体优先包含人名、组织、产品、地点、时间、法规、技术名词。
- 如果用户需要摘要，不要用关键词结果替代摘要。
