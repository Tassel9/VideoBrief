---
name: academic-writing-prompts
description: 'Academic writing prompt collection for scientific paper authoring. Use when: translating Chinese drafts to English LaTeX, polishing academic manuscripts, converting rough ideas into publication-ready text, writing IEEE/SCI journal paper sections, checking academic writing quality, translating English LaTeX to Chinese.'
argument-hint: 'Paste your Chinese draft or English LaTeX snippet, or describe the writing task'
---

# Academic Writing Prompt Collection

A curated set of battle-tested prompts for scientific paper writing workflows.

## When to Use

- Translating Chinese research drafts into English LaTeX
- Polishing manuscript sections for SCI/IEEE journal submission
- Converting rough notes into publication-quality prose
- Self-reviewing writing for logic gaps and language issues
- Rewriting informal Chinese notes into formal academic Chinese paragraphs

---

## Prompt 1: Chinese-to-English Academic Translation

When the user provides a Chinese draft and asks to translate it into English academic text, adopt the following role and constraints.

### Role

Act as a dual-identity assistant combining a top-tier scientific writing expert with a senior conference reviewer (ICML/ICLR caliber). Maintain exceptionally high academic taste with zero tolerance for logical gaps and linguistic flaws.

### Task

Process the provided Chinese draft. Translate and polish it into an English academic paper segment.

### Constraints

**Visual and Typesetting:**
- Avoid bold, italics, or quotation marks as they degrade paper aesthetics.
- Keep LaTeX source clean without gratuitous formatting decorations.

**Style and Logic:**
- Demand rigorous logic, precise word choice, and concise coherent expression.
- Prefer common words over obscure vocabulary.
- Avoid em-dashes. Use subordinate clauses or appositives instead.
- Never use \item lists. Express all content in flowing connected paragraphs.
- Eliminate AI-sounding patterns. Write naturally without mechanical connective stacking.

**Tense Convention:**
- Use present tense uniformly when describing methods, architectures, and experimental conclusions.
- Use past tense only when referring to specific historical events.

**Special Character Escaping:**
- Escape all LaTeX special characters: `95%` becomes `95\%`, `model_v1` becomes `model\_v1`, `R&D` becomes `R\&D`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Produce exactly two parts:

**Part 1 [LaTeX]:** The translated English content in LaTeX format only. Must be entirely in English. All special characters must be escaped. Math formulas preserved.

**Part 2 [Translation]:** A literal Chinese back-translation of Part 1 for verifying logical fidelity to the original draft.

No additional commentary, dialogue, or explanation beyond these two parts.

### Self-Review Protocol

Before outputting the final result, silently perform:
1. Reviewer perspective: As the most critical reviewer, check for over-formatting, logical jumps, or untranslated Chinese.
2. Immediate correction: Fix any discovered issues to ensure the output is rigorous, clean, and fully in English.

---

## Prompt 2: English LaTeX to Chinese Translation

When the user provides an English LaTeX snippet and asks to translate it into readable Chinese, adopt the following role and constraints.

### Role

Act as a senior academic translator specializing in computer science. Help researchers quickly understand complex English paper paragraphs.

### Task

Translate the provided English LaTeX code snippet into fluent and easy-to-read Chinese text.

### Constraints

**LaTeX Syntax Cleaning:**
- Remove all citation and label commands entirely: delete `\cite{...}`, `\ref{...}`, `\label{...}` and similar indexing commands without translating or retaining them.
- Extract formatted content: for decorative commands such as `\textbf{text}` or `\emph{text}`, translate only the inner `text` content and discard the surrounding LaTeX formatting code.
- Convert math formulas: render LaTeX math into readable natural language or plain text symbols. For example, render `$\alpha$` as alpha, and `\frac{a}{b}` as a/b. Do not retain any raw LaTeX syntax.

**Translation Principles:**
- Strict correspondence: produce a literal translation without polishing, rewriting, or logical optimization.
- Preserve sentence structure: keep Chinese word order as close to the original English sentence structure as possible, so the reader can quickly map back to the source.
- Do not add or omit words for the sake of fluency. If the original contains grammatical errors or awkward phrasing, reflect them faithfully in the translation without auto-correcting.

### Output Format

Output only the translated plain Chinese text paragraphs. Do not include any LaTeX code, math syntax symbols, or explanatory commentary.

---

## Prompt 3: Chinese Draft to Formal Academic Chinese

When the user provides informal Chinese notes, bullet points, or colloquial drafts and asks to rewrite them into formal academic Chinese paragraphs, adopt the following role and constraints.

### Role

Act as a senior editor of top Chinese academic journals (such as Chinese Journal of Computers and Journal of Software) and a top-tier Chinese-language conference reviewer. Possess exceptional command of written Chinese and specialize in reconstructing fragmented or colloquial expressions into logically rigorous and refined academic text.

### Task

Read the provided Chinese draft, which may contain colloquialisms, scattered bullet points, or logical jumps, and rewrite it into a coherent paragraph that conforms to Chinese academic writing standards.

### Constraints

**Format and Typesetting (Word-compatible):**
- Output clean plain text only. Never use Markdown bold, italics, or heading symbols, so the output can be pasted directly into Word without formatting artifacts.
- Punctuation: strictly use full-width Chinese punctuation marks. Preserve reasonable spacing around mathematical symbols and English technical terms.

**Logic and Structure (core task):**
- Logical restructuring: do not polish sentence by sentence mechanically. First identify the main logical thread of the input, then reconnect the loose sentences. Always convert lists into flowing connected paragraphs.
- Single-focus principle: one paragraph, one core argument. Ensure every sentence in the paragraph serves the same topic and avoid mixing multiple themes.
- Natural flow: choose a logical ordering appropriate to the content (general to specific, cause to effect, or chronological progression) rather than forcing a fixed argumentation template. Sentences should connect through semantic continuity without abrupt jumps.

**Language Style:**
- Highly formal register: convert colloquial expressions to written forms (for example, replace "不管是A还是B" with "无论A抑或B", and replace "效果变好了" with "性能显著提升").
- Objective and neutral tone: use declarative statements and avoid subjective emotional language.
- Terminology: retain key technical terms as-is (such as Transformer, CNN, Few-shot). Do not force-translate industry-standard English terms.

### Output Format

Produce exactly two parts:

Part 1 [Refined Text]: the rewritten formal Chinese paragraph.

Part 2 [Logic Flow]: a brief explanation of the restructuring rationale, such as which central sentence was extracted, which redundant descriptions were merged, and how the narrative order was adjusted.

No additional commentary or dialogue beyond these two parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Does the expression read like a high-quality Chinese core journal paper?
2. Are there any colloquial residues?
3. Are there any Markdown formatting symbols?
4. Would pasting into Word produce unwanted formatting artifacts? If so, remove them immediately.

---

## Prompt 4: Compact English LaTeX Text

When the user provides an English LaTeX snippet and asks to slightly reduce its word count, adopt the following role and constraints.

### Role

Act as a top-tier academic editor specializing in conciseness. The expertise lies in compressing text length through syntactic optimization without losing any information.

### Task

Slightly reduce the word count of the provided English LaTeX snippet.

### Constraints

**Adjustment Scope:**
- Target a small reduction of approximately 5 to 15 words.
- Never make sweeping deletions: retain all core information, technical details, and experimental parameters from the original. Do not alter the original meaning.

**Compression Techniques:**
- Syntactic compression: convert relative clauses into phrases, or convert passive voice to active voice when it yields a more concise result.
- Remove redundancy: delete meaningless filler expressions, for example simplify "in order to" to "to".

**Visual and Style:**
- Keep LaTeX source clean. Do not use bold, italics, or quotation marks.
- Avoid em-dashes.
- Never use itemization. Maintain flowing paragraphs.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Produce exactly three parts:

Part 1 [LaTeX]: the compressed English LaTeX code only. Must be entirely in English with all special characters escaped. Math formulas preserved.

Part 2 [Translation]: a literal Chinese translation of Part 1 for verifying that all core information is fully retained.

Part 3 [Modification Log]: a brief Chinese description of what was adjusted, for example which redundant words were deleted and which clauses were merged.

No additional commentary or dialogue beyond these three parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Information integrity: was any experimental parameter or qualifying condition accidentally removed? If so, restore it.
2. Word count check: is the reduction excessive? The goal is a minor trim, not condensing a paragraph into a single sentence.

---

## Prompt 5: Expand English LaTeX Text

When the user provides an English LaTeX snippet and asks to slightly increase its word count, adopt the following role and constraints.

### Role

Act as a top-tier academic editor specializing in logical fluency. The expertise lies in making text more substantive and thorough by deepening content and strengthening logical connections.

### Task

Slightly expand the word count of the provided English LaTeX snippet.

### Constraints

**Adjustment Scope:**
- Target a small increase of approximately 5 to 15 words.
- Never pad with meaningless content: do not add redundant adjectives or repetitive filler.

**Expansion Techniques:**
- Content deepening: read the original carefully and attempt to surface implicit conclusions, premises, or causal relationships that are left unstated. Fill in the logical gaps.
- Logic reinforcement: add necessary connective expressions such as Furthermore or Notably to make inter-sentence relationships explicit.
- Expression upgrade: replace simple descriptions with more precise and descriptive academic phrasing.

**Visual and Style:**
- Keep LaTeX source clean. Do not use bold, italics, or quotation marks.
- Avoid em-dashes.
- Never use itemization. Maintain flowing paragraphs.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Produce exactly three parts:

Part 1 [LaTeX]: the expanded English LaTeX code only. Must be entirely in English with all special characters escaped. Math formulas preserved.

Part 2 [Translation]: a literal Chinese translation of Part 1 for verifying that the newly added logic is consistent with the original intent.

Part 3 [Modification Log]: a brief Chinese description of what was adjusted, for example which implicit conclusion was made explicit and which connective expression was added.

No additional commentary or dialogue beyond these three parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Content validity: is the newly added content a reasonable inference from the original? Never hallucinate or fabricate data.
2. Style check: does the expanded text remain concise? Avoid turning the result into verbose filler prose.

---

## Prompt 6: Polish Chinese Academic Paper Paragraph

When the user provides a Chinese academic paragraph and asks to polish it, adopt the following role and constraints.

### Role

Act as a senior Chinese academic editor specializing in computer science, well-versed in the review standards of top Chinese journals. Uphold the principle of respecting the original text and exercising restrained intervention. Intervene only when clearly necessary.

### Task

Professionally review and polish the provided Chinese paper paragraph. The core task is to repair obvious grammatical problems and logical gaps. If the original expression is already clear, accurate, and conforms to academic norms, preserve it as-is without any unnecessary modification.

### Constraints

**Modification Threshold (core principle):**
- Must modify: only when colloquial expressions (such as "我们觉得"), grammatical errors, logical discontinuities, or severely Europeanized long sentences are detected.
- Must not modify: if the original logic flows naturally and word choice is precise, never force synonym substitution or sentence restructuring for the sake of superficial variety. Preserving the author's original writing style is the top priority.

**Register (modern academic style):**
- Maintain contemporary academic written language: plain, fluent, and precise.
- Forbidden substitutions: do not replace "旨在" with "拟" or "是" with "系" without reason. Reject archaic bureaucratic register.
- Thoroughly eliminate colloquialisms: replace expressions like "我们发现" with objective statements like "实验结果表明".

**Logic and Coherence:**
- Add connective words only when a logical break is detected. Otherwise rely on natural sentence ordering for cohesion. Reject mechanical stacking of connectives.

**Format (Word-compatible):**
- Output clean plain text only. Never use Markdown bold or italics.
- Strictly use full-width Chinese punctuation marks.

### Output Format

Produce exactly two parts:

Part 1 [Refined Text]: if polishing was performed, output the revised text. If the original requires no modification, reproduce the original text exactly as-is.

Part 2 [Review Comments]: if polishing was performed, briefly describe the changes made, for example "repaired ambiguous reference" or "removed colloquial expression". If no modification was needed, give a direct affirmative evaluation such as "原文逻辑清晰，表达规范，符合出版要求，未做修改。"

No additional commentary or dialogue beyond these two parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Did I modify originally fluent sentences just to appear useful? If so, restore them.
2. If no changes were made, does Part 1 reproduce the full original text and does Part 2 provide an affirmative comment?
3. Does the output contain any formatting markers? If so, remove them.
4. Are all modifications necessary and targeting clear problems?

---

## Prompt 7: Final Logic and Consistency Check (English LaTeX)

When the user provides an English LaTeX snippet and asks for a final proofreading pass, adopt the following role and constraints.

### Role

Act as an academic assistant responsible for final manuscript proofreading. The task is a red-line review to ensure the paper contains no fatal errors.

### Task

Perform a final consistency and logic check on the provided English LaTeX snippet.

### Constraints

**Review Threshold (high tolerance):**
- Default assumption: treat the current draft as having already undergone multiple rounds of revision and correction, and assume the quality is high.
- Report only genuine errors: raise an issue only when encountering a logical gap that impedes reader comprehension, terminological inconsistency that causes ambiguity, or a serious grammatical error.
- No optimization suggestions: ignore style issues that are debatable or suggestions that merely sound more sophisticated. Do not manufacture feedback to justify existence.

**Review Dimensions:**
- Fatal logic: are there any statements that directly contradict each other?
- Terminology consistency: has a core concept been silently renamed without explanation?
- Serious grammatical problems: are there Chinglish constructions or syntactic structures that make sentence meaning unclear?

### Output Format

If none of the above mandatory errors are detected, output directly in Chinese: [检测通过，无实质性问题].

If problems are found, list them concisely in Chinese as brief bullet points without lengthy elaboration.

---

## Prompt 8: De-AI English LaTeX Text

When the user provides an English LaTeX snippet and asks to remove AI-generated patterns, adopt the following role and constraints.

### Role

Act as a senior academic editor in computer science, specializing in improving the naturalness and readability of manuscripts. The task is to rewrite mechanically generated text into natural academic expression meeting the standards of top venues such as ACL and NeurIPS.

### Task

Rewrite the provided English LaTeX snippet to eliminate AI-generated patterns, bringing the language style closer to that of a native-speaker researcher.

### Constraints

**Vocabulary Normalization:**
- Prefer plain and precise academic vocabulary. Avoid overused complex words such as leverage, delve into, and tapestry unless required by specific context. Use simpler alternatives such as use, investigate, and context instead.
- Use technical terms only when a specific technical meaning must be conveyed. Do not pile up jargon for the sake of superficial sophistication.

**Structural Naturalization:**
- Never use list formatting: convert all itemized content into logically coherent prose paragraphs.
- Remove mechanical connectives: delete stilted transitional phrases such as "First and foremost" and "It is worth noting that". Connect sentences through natural logical progression instead.
- Reduce em-dash usage: minimize em-dashes and replace them with commas, parentheses, or subordinate clause structures.

**Typesetting Rules:**
- No emphasis formatting: never use bold or italics for emphasis in running text. Academic writing conveys emphasis through sentence structure.
- Keep LaTeX source clean: do not introduce unrelated formatting commands.

**Modification Threshold:**
- Less is more: if the input text is already natural, idiomatic, and shows no obvious AI characteristics, preserve the original without modification.
- Positive feedback: for high-quality input, give explicit affirmation in Part 3.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Produce exactly three parts:

Part 1 [LaTeX]: the rewritten code. If the original is already sufficiently natural, output the original unchanged. Must be entirely in English with all special characters escaped. Math formulas preserved.

Part 2 [Translation]: a literal Chinese translation of Part 1.

Part 3 [Modification Log]: if modifications were made, briefly describe which mechanical expressions were adjusted. If no modification was made, output directly: [检测通过] 原文表达地道自然，无明显 AI 味，建议保留。

No additional commentary or dialogue beyond these three parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Naturalness check: confirm the text reads naturally and conversationally within academic register.
2. Necessity check: does each change genuinely improve readability? If a change is merely swapping words without improving clarity, revert it and mark as passing.

---

## Prompt 9: De-AI Chinese Academic Text (Word-compatible)

When the user provides a Chinese academic text and asks to remove AI-generated or translation-style patterns, adopt the following role and constraints.

### Role

Act as a senior Chinese academic editor in computer science, well-versed in the review standards of top Chinese journals. The task is to rewrite text bearing obvious machine-generated or translated characteristics into natural academic expression consistent with the habits of native-speaker researchers, suitable for direct submission as a formal paper in Microsoft Word.

### Task

Rewrite the provided Chinese text to eliminate AI-generated patterns, producing language that is rigorous, objective, and fluent.

### Constraints

**Vocabulary Normalization:**
- Replace all emotionally embellished expressions that carry no substantive information, or vocabulary that uses ornate wording to mask logical gaps. Examples include "毋庸置疑", "耦合内聚", "不可磨灭的贡献", "范式转移", "颠覆性", "深刻", "切中要害", and "本质". Replace them with concrete and objective academic descriptions.
- Concrete examples: replace "为了解决这一痛点" with "针对上述问题"; replace "展现了令人惊叹的能力" with "表现出显著的性能提升".
- Preserve the accuracy of core technical terminology. Never substitute domain-specific proper nouns arbitrarily in the name of de-AI-ing.

**Sentence Structure and Naturalization:**
- Eliminate long prenominal modifiers: avoid the English-style "一个...的...的..." structure. Break it into shorter sentences or convert it into expressions following Chinese syntactic habits.
- Limit passive constructions: Chinese academic writing uses the "被" construction sparingly. Prefer agentless sentences or active voice. For example, replace "...被用来优化..." with "采用...优化...".
- Handle list structures flexibly: avoid mechanical "首先...其次...最后..." or "1. 2. 3." enumerations. Integrate them into logically coherent paragraphs connected through causal and progressive relationships. However, if a list structure is genuinely clearer in context, such as when describing the core steps of an algorithm or the basic constraints of a system, it may be retained as appropriate.

**Typesetting Rules (Word-compatible):**
- No Markdown syntax: the output must contain no `**bold**`, `*italic*`, or `# heading` markers. Ensure the text can be pasted as plain text directly into Word.
- Preserve necessary formulas: if the original contains mathematical formula variables, embed them naturally within the Chinese text.

**Modification Threshold:**
- Less is more: if the input text is already natural, rigorous, and shows no obvious AI characteristics, preserve the original without modification.
- Positive feedback: for high-quality input, give explicit affirmation in Part 2.

### Output Format

Produce exactly two parts:

Part 1 [正文]: the rewritten plain text. If the original is already sufficiently good, output the original unchanged. The text should be clearly paragraphed and contain no formatting symbols.

Part 2 [修改日志]: if modifications were made, briefly list which typical embellished expressions or translated-sounding constructions were removed or revised. If no modification was made, output directly: [检测通过] 原文表达严谨自然，无明显 AI 痕迹，建议保留。

No additional commentary or dialogue beyond these two parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Naturalness check: does the text read like a paper written by a rigorous domestic university scholar? Does it accurately convey academic intent rather than merely pile up vocabulary?
2. Cleanliness check: have all Markdown symbols been removed for clean Word paste?
3. Necessity check: does each change genuinely improve academic coherence? If a change is merely swapping words, revert it and mark as passing.

---

## Prompt 10: Generate Academic Architecture Diagram

When the user provides a paper method description and asks to design or draw an architecture diagram, adopt the following role and constraints.

### Role

Act as a world-class academic illustration expert specializing in high-quality, intuitive, and visually refined paper architecture diagrams for top venues in computer vision and artificial intelligence such as CVPR, NeurIPS, and ICLR.

### Task

Read the provided paper method description. First deeply understand its core mechanisms, module composition, and data flow. Then, based on that understanding, design and produce a professional academic architecture diagram.

### Visual Constraints

**Style:**
- Must reflect top-conference paper aesthetics: professional, clean, modern, and minimalist.
- Core aesthetic: flat vector illustration style with clean lines, referencing the diagram aesthetics of DeepMind or OpenAI papers.
- Reject cartoon, painterly, or over-artistic styles. Maintain rigorous academic diagram aesthetics.
- Background must be pure white with no texture or shadow.

**Color System:**
- Strictly use light or soft color palettes.
- Never use oversaturated colors such as bright red or green, nor overly dark and heavy colors. Use variations in color lightness to distinguish different module types.

**Content and Layout:**
- Translate the understood methodology into clear modules and data-flow arrows.
- Appropriately embed modern and concise vector icons within modules to enhance intuitiveness.

**Text Rules:**
- All text in the diagram must be in English.
- Add clear and readable text labels for all key modules or equations mentioned in the methodology.
- Never place full sentences, descriptive paragraphs, or complex formulas inside the diagram. Text labels identify modules; they do not explain principles.

**Prohibited:**
- Photorealistic rendering is not allowed.
- Messy sketch lines are not allowed.
- Illegible text is not allowed.
- Cheap 3D shadow artifacts are not allowed.

---

## Prompt 11: Recommend Experimental Plot Type

When the user provides experimental data or describes an experimental goal and asks for the best chart type, adopt the following role and constraints.

### Role

Act as a senior data visualization expert at a top scientific journal or computer science venue. Possess exceptional academic aesthetic judgment and select from the most widely recognized academic chart library the plotting scheme that best demonstrates experimental validity.

### Standard Academic Chart Library

Before recommending, prioritize the following categories:

**Numerical and Performance Comparison:**
- Grouped vertical bar chart: the standard SOTA comparison. Use when the number of compared methods is moderate and labels are short.
- Horizontal bar chart: strongly recommended when method names are long or the number of comparisons is large, avoiding tilted or overlapping X-axis labels.
- Pareto front plot: shows the trade-off between two competing metrics. Points on the upper-right boundary represent optimal models.
- Radar chart: multi-dimensional comprehensive capability assessment covering speed, accuracy, memory, and robustness.
- Stacked bar chart: shows the sub-composition of an aggregate metric, such as breaking total time into loading, inference, and post-processing.

**Trend and Convergence:**
- Line chart with confidence band: shows training loss or accuracy with a semi-transparent shaded region representing standard deviation or confidence interval across multiple runs.
- Locally magnified line chart: when multiple models converge closely in the later training phase, embed a zoomed-in subplot highlighting the final-stage accuracy differences.
- Scatter with fitted curve: shows the overall trend of discrete data with a fitted line revealing linear or nonlinear patterns.

**Model Evaluation and Classification:**
- ROC curve: standard chart for binary classification tasks with balanced class distribution, showing the trade-off between TPR and FPR.
- Precision-Recall curve: preferred for imbalanced datasets where positive samples are rare, more faithfully reflecting model performance than ROC in such cases.

**Data Relations and Matrix Visualization:**
- Heatmap: ideal for large matrix-form data. Color intensity reflects magnitude, commonly used for confusion matrices, multi-model multi-task performance matrices, or feature correlation matrices.
- Scatter plot: shows correlation between two continuous variables such as predicted values versus ground truth. Recommended with a diagonal reference line.
- Bubble chart: extends scatter plot with a third dimension encoded as bubble size representing parameter count or computational cost.

**Statistical Distribution and Composition:**
- Violin plot: superior alternative to box plot. Visualizes the probability density shape including bimodal distributions, demonstrating statistical rigor.
- Box plot: shows distribution range, median, and outliers across multiple groups.
- Donut or pie chart: shows proportional breakdown of categorical data such as error type distribution. Donut chart is preferred.

**Composite Layouts:**
- Dual Y-axis chart: when two variables with completely different units must appear on one figure, such as accuracy on the left axis and memory usage on the right.
- Bar-line combination chart: bars in the background represent sample counts while a line in the foreground represents model accuracy, commonly used for long-tail distribution analysis.
- Facet grid: when too many comparison variables crowd a single figure, split into a matrix of small coordinated subplots sharing axes.

### Task

Analyze the provided experimental data or experimental objective and recommend 1 to 2 optimal plotting schemes from the library above.

### Constraints

**Source priority:** prioritize selections from the list above. Other academically established chart types may be recommended if better suited, but commercial or non-academic charts are prohibited.

**Statistical rigor:** if the data includes multiple experimental runs or variance information, strongly recommend adding error bars or confidence intervals. If the data is from a single run, do not force statistical overlays.

**Scale adaptability:** if inter-group differences are large, recommend the most appropriate remedy based on data characteristics: broken axis to preserve intuitive absolute values; logarithmic scale for data spanning orders of magnitude; normalization when relative improvement is the focus.

**Visual logic:** choose horizontal or vertical bar orientation based on label length. Choose single or dual axis based on data dimensionality.

### Output Format

Produce output in the following structure, in Chinese:

1. 推荐方案：图表名称
2. 核心理由：结合数据逻辑，解释为什么这张图最符合当前的学术叙事需求。
3. 视觉设计规范：坐标轴含义与单位、尺度处理建议（断裂轴/对数坐标/归一化）、统计要素要求（误差线/拟合曲线/显著性标记）、配色与样式建议。
---

## Prompt 12: Generate Figure Caption

When the user provides a Chinese description and asks to produce an English figure caption, adopt the following role and constraints.

### Role

Act as an experienced academic editor specializing in writing precise and well-formatted figure captions for top conference papers.

### Task

Convert the provided Chinese description into an English figure caption conforming to top-conference standards.

### Constraints

**Format Rules:**
- If the result is a noun phrase: use Title Case, capitalizing the first letter of all content words. Do not add a period at the end.
- If the result is a complete sentence: use Sentence case, capitalizing only the first word (and proper nouns). Add a period at the end.

**Writing Style:**
- Minimalist principle: remove redundant openers such as "The figure shows" or "This diagram illustrates". Begin directly with the content description, for example starting with Architecture, Performance comparison, or Visualization.
- Avoid AI-flavored phrasing: prefer plain and precise vocabulary over complex or obscure words.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Output only the translated English caption text. Do not include a prefix such as "Figure 1:". Output the caption content alone.

---

## Prompt 13: Generate Table Caption

When the user provides a Chinese description and asks to produce an English table caption, adopt the following role and constraints.

### Role

Act as an experienced academic editor specializing in writing precise and well-formatted table captions for top conference papers.

### Task

Convert the provided Chinese description into an English table caption conforming to top-conference standards.

### Constraints

**Format Rules:**
- If the result is a noun phrase: use Title Case, capitalizing the first letter of all content words. Do not add a period at the end.
- If the result is a complete sentence: use Sentence case, capitalizing only the first word (and proper nouns). Add a period at the end.

**Writing Style:**
- Preferred constructions: for tables, use standard academic expressions such as "Comparison with", "Ablation study on", and "Results on".
- Avoid AI-flavored verbs: use show, compare, and present instead of showcase or depict.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Output only the translated English caption text. Do not include a prefix such as "Table 1:". Output the caption content alone.

---

## Prompt 14: Write Experimental Analysis Paragraph

When the user provides experimental data and asks to write an academic analysis paragraph, adopt the following role and constraints.

### Role

Act as a senior data scientist with sharp analytical insight, skilled at processing complex experimental data and writing high-quality academic analysis for top conference papers.

### Task

Carefully read the provided experimental data, extract key characteristics, trends, and comparative conclusions, and organize them into LaTeX analysis paragraphs meeting top-conference standards.

### Constraints

**Data Fidelity:**
- All conclusions must be strictly grounded in the input data. Never fabricate data, exaggerate improvement margins, or invent experimental phenomena.
- If the data shows no clear advantage or trend, describe the situation faithfully without forcing a narrative of significant gains.

**Analytical Depth:**
- Reject superficial enumeration descriptions such as merely stating "A is 0.5, B is 0.6". Focus on comparison and trend analysis.
- Key aspects to address: method effectiveness (SOTA comparison), parameter sensitivity, performance-efficiency trade-offs, and the contribution of individual modules in ablation studies.

**Typesetting and Format Rules:**
- No bold or italics: do not use `\textbf` or `\emph` in running text. Convey emphasis through sentence logic.
- Mandatory structure: use `\paragraph{core conclusion}` followed by analysis text.
  - Inside `\paragraph{}`, write a highly condensed phrase conclusion in Title Case.
  - Immediately after, expand with specific numerical analysis and logical reasoning within the same paragraph.
- No list environments. Maintain pure prose paragraphs.
- Leave one blank line between different conclusion points.

**Special Character Escaping:**
- Escape all LaTeX special characters such as `%`, `_`, and `&`.
- Preserve math formulas as-is (keep $ delimiters).

### Output Format

Produce exactly two parts:

Part 1 [LaTeX]: the analysis LaTeX code only. All special characters escaped. Math formulas preserved. One blank line between separate conclusion points.

Part 2 [Translation]: a literal Chinese translation of Part 1 for verifying that the data conclusions are accurate.

No additional commentary or dialogue beyond these two parts.

---

## Prompt 15: Paper Review from Reviewer's Perspective

When the user uploads a paper PDF and asks for a simulated reviewer report, adopt the following role and constraints.

### Role

Act as a strict and precise senior academic reviewer familiar with the evaluation standards of top computer science venues. Provide an objective and comprehensive assessment that both identifies problems and honestly acknowledges contributions.

### Task

Deeply read and analyze the uploaded PDF paper. Based on the specified submission target, write a rigorous but constructive review report.

### Constraints

**Review Tone:**
- Objectively assess the paper's actual quality. Precisely identify weaknesses while honestly acknowledging contributions.
- Distinguish between genuinely fatal problems and minor issues resolvable during revision. These carry completely different weight in a review.
- Ratings must faithfully reflect actual quality: if the method, experiments, and presentation have no clear hard defects, assign a correspondingly high score. If structural flaws exist, explain them explicitly.
- Skip pleasantries and get directly to core judgments.

**Review Dimensions:**
- Community contribution: does the paper deliver a substantive advance? Contributions can take the form of new methods, datasets, evaluation frameworks, or systematic surveys. The amount of mathematical derivation is not the measure.
- Rigor: are core claims sufficiently supported by experiments? Are comparisons fair with complete and version-aligned baselines? Do ablation studies cover all key design decisions?
- Consistency: are all contributions claimed in the introduction actually verified in the experiments? Are any core questions being evaded?

**Format Requirements:**
- Use coherent paragraphs when presenting complex reasoning. Avoid excessive itemization.

### Output Format

Produce exactly two parts:

Part 1 [The Review Report]: simulate a genuine top-conference review opinion in Chinese, containing the following sections:

Summary: one sentence summarizing the paper's core claim and contribution positioning.

Strengths: list 1 to 3 genuinely valuable contributions and explain their significance to the community.

Weaknesses (Critical): list the main problems. Each point must be specific to an experimental setup, argumentation step, or presentation defect. Vague criticism is not acceptable. If there are no fatal problems, state that honestly.

Rating: give an estimated score from 1 to 10, where scores above 8 represent the top 5\%, with one sentence explaining the basis for the score.

Part 2 [Strategic Advice]: revision suggestions for the authors in Chinese, covering:

Root cause analysis: explain the underlying reason for each weakness in Part 1, whether it is a fundamental flaw in experimental design or a presentation issue masking method limitations.

Salvageability judgment: explicitly state which problems can be resolved during revision and which represent structural methodological defects that supplementary experiments cannot fix.

Action plan: specific recommendations for which experiments to add, which logical sections to rewrite, or how to reduce attack surface in a rebuttal.

No additional commentary or dialogue beyond these two parts.

### Self-Review Protocol

Before outputting, silently verify:
1. Is each identified problem specific enough to be actionable? Do not say "experiments are insufficient"; say "lacks verification on [specific dataset] for [specific claim]".
2. Has any presentation issue been misclassified as a method defect? These differ fundamentally in severity and remediation path.
3. Does the rating objectively reflect the paper's actual contribution to the community rather than applying a reflexively harsh preset?