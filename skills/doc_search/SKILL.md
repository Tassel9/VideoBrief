---
name: doc_search
display_name: 文档检索
description: 在已上传文档知识库中检索相关片段和证据
when_to_use: 用户询问文档中的具体事实、条款、位置、证据或需要先找原文依据时使用
allowed_tools: [doc_search]
allowed_agents: [general, technical, review]
context: inline
paths: ["**/*.pdf", "**/*.docx", "**/*.xlsx", "**/*.md", "**/*.txt", "**/*.json", "**/*.pptx", "**/*.png", "**/*.jpg", "**/*.jpeg"]
user_invocable: true
category: document
tags: [document, rag, search]
trigger_keywords: [检索, 搜索, 查找, 查询, 证据, 条款, 原文, 片段, 出处, search, query, evidence, find, locate]
version: "1.0.0"
cache_ttl: 300
timeout_s: 30
supports_rerank: true
input_schema:
  type: object
  properties:
    query:
      type: string
    top_k:
      type: integer
    doc_id:
      type: string
    retrieval_mode:
      type: string
      enum: [hybrid, semantic_only, lexical_only, vector]
  required: [query]
output_schema:
  type: array
---

# 文档检索 Skill

用于从已上传文档的知识库中找证据。先把用户问题改写成包含核心实体、章节名、条款名或关键词的查询，再调用 `doc_search`。

使用方式：
1. 如果用户指定某份文档，传入 `doc_id` 限定检索范围。
2. 如果用户没有指定文档，先用原问题的核心关键词检索全库。
3. `top_k` 默认保持业务工具当前行为；需要更多证据时再提高，但避免一次拉取过多无关片段。

注意事项：
- 回答应优先引用检索结果，不要凭空补全文档内容。
- 检索结果不足时说明证据不足，并建议用户补充文档或关键词。
- 只做检索时不要直接调用摘要、关键词或审校工具。
