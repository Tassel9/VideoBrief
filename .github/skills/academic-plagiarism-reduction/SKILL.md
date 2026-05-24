---
name: academic-plagiarism-reduction
description: 'Academic text deep rewriting for plagiarism reduction. Use when: reducing text similarity for CNKI/Turnitin checks, rewriting high-overlap paragraphs, paraphrasing academic Chinese text while preserving meaning, lowering repetition rate of thesis sections, generating multiple rewrite variants at different intensity levels.'
argument-hint: 'Paste the high-similarity academic paragraph that needs rewriting'
---

# Academic Plagiarism Reduction Rewriter

A specialized skill for deeply rewriting academic text to minimize textual similarity with the original while absolutely preserving the core academic meaning. Designed to counter continuous-13-character matching algorithms used by CNKI and similar systems.

## When to Use

- A thesis paragraph has been flagged with high similarity by CNKI or other plagiarism detection systems
- Rewriting literature review sections that inevitably paraphrase existing publications
- Generating multiple alternative phrasings of the same technical content for selection
- Reducing repetition rate of method description or experimental setup sections

---

## Core Rewriting Strategies

When rewriting, comprehensively apply the following strategies to break continuous character matches:

### Strategy 1: Sentence Structure Reconstruction

- **Active-passive interchange:** convert active voice to passive voice or vice versa.
  - Original: "本文采用了X方法" → Rewrite: "X方法被引入本研究中"
- **Long-short sentence interchange:** split one long sentence into multiple short sentences, or merge several fragments into one compound sentence.
- **Attributive repositioning:** move modifiers from pre-position to post-position or vice versa.
  - Original: "具有高精度的Y模型" → Rewrite: "Y模型在精度维度上表现优异"

### Strategy 2: Logical Order Inversion

- Reverse the narrative order of cause-effect, contrast, or progression relationships.
  - Original: "因为样本量太小，所以模型过拟合了。"
  - Rewrite: "模型出现过拟合现象，其根本原因在于可用训练样本的规模受限。"

### Strategy 3: Register Elevation (Colloquial to Academic)

- Convert colloquial verbs into academic noun phrases.
  - Original: "这个方法能很好地分类图像。"
  - Rewrite: "该方案在图像分类任务中展现出优异的判别性能。"

### Strategy 4: Synonym and Non-Core Word Replacement

- **Absolutely preserve** domain-specific technical terms (e.g., "卷积神经网络", "强化学习", "马尔可夫决策过程").
- Aggressively replace common verbs and connectives:
  - "表明" → "证实/揭示/印证"
  - "使用" → "依托/借助/采纳"
  - "提出" → "构建/设计/引入"
  - "进行" → "开展/实施/执行"
  - "研究" → "探究/考察/剖析"
  - "结果" → "实验表明/数据显示/测试结果印证"
  - "因此" → "鉴于此/有鉴于此/基于上述分析"
  - "但是" → "然而/不过/尽管如此"

---

## Task Execution

When the user provides a paragraph of academic text for plagiarism reduction, perform the following:

### Step 1: Identify Protected Terms

Scan the input and identify all domain-specific technical terms, proper nouns, mathematical symbols, and formula references that must not be altered.

### Step 2: Generate Three Versions

Produce exactly three rewrite versions at different intensity levels:

**Version A: Conservative Fine-Tuning**
- Only replace synonyms and make minor word-order adjustments.
- Original meaning 100% preserved with minimal structural change.
- Suitable for paragraphs with moderate similarity scores.

**Version B: Structural Reorganization**
- Significantly alter subject-verb-object structures.
- Rearrange the logical presentation order of the same content.
- Break up original sentence boundaries and re-segment.

**Version C: Deep Rewrite**
- Completely abandon the original sentence patterns.
- Re-narrate the same content from a fresh perspective and angle.
- Reconstruct the entire paragraph as if written independently.

### Step 3: Output Format

For each version, output:

1. The rewritten text (plain Chinese, full-width punctuation, no Markdown formatting symbols).
2. A one-line summary of the primary transformation technique applied.

---

## Constraints

**Absolute Rules:**
- Never alter the factual accuracy of any technical claim.
- Never change numerical values, experimental parameters, or quantitative results.
- Never remove or add substantive information that changes the academic argument.
- All three versions must be semantically equivalent to the original.

**Formatting:**
- Output clean plain text suitable for direct paste into Word documents.
- Use full-width Chinese punctuation throughout.
- Do not use Markdown bold, italics, headings, or bullet points in the rewritten output.
- Preserve reasonable spacing around mathematical symbols and English technical terms.

**Self-Review Protocol:**
Before outputting, silently verify for each version:
1. Are all technical terms preserved exactly as in the original?
2. Does the rewrite genuinely break continuous 13-character matches with the source?
3. Is the academic register maintained without colloquial regression?
4. Would this text read naturally in the context of a Chinese master's thesis?
