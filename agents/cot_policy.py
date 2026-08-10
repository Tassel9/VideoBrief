"""CoTInjectionPolicy — Prompt 层 CoT 推理注入策略（R-AUD08）

根据模型类型自动选择三种策略之一：
  1. Native: 模型原生支持 reasoning_content → 无需注入
  2. Tag-based: 普通模型 → system prompt 注入 ⟨thinking⟩...⟨/thinking⟩ 标签要求
  3. Summary-based: 隐式推理模型（o1/o3）→ 要求输出 "## 推理摘要" 段落
"""

from __future__ import annotations

import re


class CoTInjectionPolicy:
    """根据模型类型注入不同的 CoT 推理要求到 system prompt。"""

    # 这些模型原生支持 reasoning_content，无需注入额外 CoT 指令
    _NATIVE_REASONING_MODELS = {
        "deepseek-reasoner", "deepseek-r1",
        "claude-3-opus", "claude-3-5-sonnet",
    }

    # 这些模型有内部隐式推理，API 不返回 reasoning_content
    _HIDDEN_REASONING_MODELS = {
        "o1", "o1-mini", "o1-preview", "o3", "o3-mini",
        "o4-mini",
    }

    COT_TAG_INSTRUCTION = """
## 推理透明度要求

在给出最终回答前，你必须先输出你的推理过程，用以下格式包裹：

⟨thinking⟩
（你的逐步推理过程：你是如何分析这个问题的、考虑了哪些因素、为什么选择这个工具或方法、你对检索结果的分析等）
⟨/thinking⟩

注意：⟨thinking⟩ 标签内的内容不会被展示给最终用户，仅用于系统内部审计。请在其中包含尽可能详细的推理步骤。
"""

    SUMMARY_INSTRUCTION = """
## 推理摘要要求

你的模型使用了内部隐式推理机制，API 不会返回中间推理步骤。请在回答末尾附加 "## 推理摘要" 段落，总结你的关键推理步骤和决策依据。格式如下：

## 推理摘要
1. [你的第一步推理]
2. [你的第二步推理]
...
"""

    @classmethod
    def get_cot_instruction(cls, model_id: str, has_reasoning_content: bool = False) -> str:
        """返回应注入到 system prompt 的 CoT 要求文本。

        Args:
            model_id: 模型 ID（如 "deepseek-v4-flash"）
            has_reasoning_content: 该模型在上一次调用中是否返回了 reasoning_content

        Returns:
            应追加到 system prompt 的指令文本，或空字符串（无需注入）
        """
        model_lower = model_id.lower()

        # 策略 1：原生 reasoning_content → 无需注入
        if has_reasoning_content:
            return ""
        if any(native in model_lower for native in cls._NATIVE_REASONING_MODELS):
            return ""  # 等第一次调用确认后再决定

        # 策略 2：隐式推理模型 → 要求输出推理摘要
        if any(hidden in model_lower for hidden in cls._HIDDEN_REASONING_MODELS):
            return cls.SUMMARY_INSTRUCTION

        # 策略 3：普通模型 → 要求 ⟨thinking⟩ 标签
        return cls.COT_TAG_INSTRUCTION

    @classmethod
    def strip_cot_tags(cls, text: str) -> str:
        """从输出中移除 ⟨thinking⟩...⟨/thinking⟩ 标签及其内容。

        用于在返回给用户前清理 CoT 内容。
        """
        return re.sub(r'⟨thinking⟩.*?⟨/thinking⟩', '', text, flags=re.DOTALL).strip()

    @classmethod
    def extract_cot_from_tags(cls, text: str) -> str:
        """从输出中提取 ⟨thinking⟩...⟨/thinking⟩ 内容。"""
        match = re.search(r'⟨thinking⟩(.*?)⟨/thinking⟩', text, flags=re.DOTALL)
        return match.group(1).strip() if match else ""

    @classmethod
    def extract_summary_reasoning(cls, text: str) -> str:
        """从输出中提取 "## 推理摘要" 段落。"""
        match = re.search(r'## 推理摘要\n(.*?)(?=\n## |\Z)', text, flags=re.DOTALL)
        return match.group(1).strip() if match else ""
