---
name: doc_proofread
display_name: 文档审校
description: 检查文档错别字、病句、表达不清和格式问题
when_to_use: 用户要求校对、纠错、润色、检查病句或审查表达质量时使用
allowed_tools: [doc_proofread]
allowed_agents: [review]
context: inline
paths: ["**/*.pdf", "**/*.docx", "**/*.md", "**/*.txt", "**/*.pptx"]
user_invocable: true
category: document
tags: [document, proofread]
trigger_keywords: [校对, 纠错, 润色, 审校, 错别字, 病句, 表达, 格式, 审查, proofread, review, correct, polish]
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

# 文档审校 Skill

用于 Review Agent 对文档进行文字层面的审校和表达建议。

使用方式：
1. 已上传文档传 `doc_id`。
2. 直接文本传 `content`。
3. 返回时保留 `issues`、`rewritten`、`suggestions`。

注意事项：
- 优先指出可定位、可修改的问题。
- 不要把审校改写成摘要或内容评价。
- 如果没有发现问题，明确说明未发现明显错别字、病句或格式问题。
