# agents/synthesis_agent.py — 并行结果 LLM 综合器（R-SYN / R-MA09）
"""
SynthesisAgent — 将多个 Agent 的独立输出综合为单一、连贯、有归属标注的结构化报告。

设计原则：
- 不生成新内容，只做"综合"——所有事实必须追溯到源 Agent 输出
- 检测矛盾时不自行裁决，标注双方观点供用户判断
- 单 Agent 时不调综合，直接穿透（优化延迟）
- LLM 调用失败时降级为简单拼接（不阻塞用户）

用法:
    synth = SynthesisAgent(client)
    result = await synth.synthesize(SynthesisInput(
        question="对比文档A和B的接口差异",
        agent_outputs=[
            AgentOutput(agent_type="technical", agent_name="文档分析专家",
                        content="文档A定义了3个接口...", success=True),
            AgentOutput(agent_type="review", agent_name="文档审校专家",
                        content="文档B存在2处格式问题...", success=True),
        ],
    ))
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.llm_client import AsyncLLMClient

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class AgentOutput:
    """单个 Agent 的输出，作为综合的输入。"""
    agent_type: str       # "technical" | "review" | "general"
    agent_name: str       # 人类可读名称，如 "文档分析专家"
    content: str          # Agent 原始输出
    success: bool = True
    confidence: float = 1.0


@dataclass
class SynthesisInput:
    """综合输入：原始问题 + 多个 Agent 的输出。"""
    question: str
    agent_outputs: List[AgentOutput]


@dataclass
class SynthesisResult:
    """综合后的最终结果。"""
    content: str                      # 综合后的最终回答
    source_map: Dict[str, str] = field(default_factory=dict)  # {结论片段 → 来源 Agent}
    conflicts: List[str] = field(default_factory=list)         # 检测到的矛盾点
    conflict_report: List[Dict] = field(default_factory=list)  # R-KCR04: 结构化冲突报告
    raw_response: str = ""            # LLM 原始输出（调试用）


# ── SynthesisAgent ────────────────────────────────────────────────────────────

class SynthesisAgent:
    """LLM 驱动的并行结果综合器。

    职责：将多个 Agent 的独立输出综合为单一、连贯、有归属标注的结构化报告。
    不生成新内容，只做"综合"——所有事实必须追溯到源 Agent 输出。
    检测矛盾时不自行裁决，而是标注双方观点供用户判断。
    """

    SYNTHESIS_PROMPT = """你是文档处理结果综合专家。你的任务是将多个专家的独立分析结果综合为一份统一的结构化报告。

**核心原则**：
1. 所有事实必须来自下面提供的专家输出，不得添加任何外部知识
2. 当专家意见一致时，合并表述，标注"据 [专家名] 分析"
3. 当专家意见矛盾时，不做裁决，并列呈现双方观点并标注"⚠️ 观点分歧"
4. 每个专家都有独特的分析视角，不要丢弃任何一方的有效信息
5. 使用清晰的标题层级组织报告结构

**输出格式**（仅输出以下格式的报告，不要添加任何前言后语）：

## 综合报告

### 概述
[2-3 句话概括各专家分析的主要结论，标注来源]

### 详细分析
[按主题组织，融合各专家观点]

### ⚠️ 观点分歧（如有）
[列出矛盾点，标注双方观点和来源]

### 关键发现
[用列表列出最重要的 3-5 个发现，每条标注来源专家]

### 建议（如有）
[综合各专家建议，标注来源]"""

    def __init__(self, client: AsyncLLMClient, model: str = "deepseek-v4-flash"):
        self._client = client
        self._model = model

    async def synthesize(self, inputs: SynthesisInput) -> SynthesisResult:
        """综合多个 Agent 输出为单一报告。

        Args:
            inputs: 包含原始问题和所有 Agent 输出的综合输入

        Returns:
            SynthesisResult: 综合后的结构化报告
        """
        # 快速路径：只有一个成功的 Agent 输出时，不做综合直接返回
        successful_outputs = [ao for ao in inputs.agent_outputs if ao.success]
        if len(successful_outputs) <= 1:
            content = successful_outputs[0].content if successful_outputs else ""
            return SynthesisResult(
                content=content,
                source_map={},
                conflicts=[],
                raw_response="single_agent_skip",
            )

        # 构建 agent_outputs 文本
        outputs_text = ""
        for i, ao in enumerate(inputs.agent_outputs):
            status = "✅" if ao.success else "❌ 失败"
            outputs_text += (
                f"\n--- 专家 {i + 1}: {ao.agent_name} ({ao.agent_type}) {status} ---\n"
                f"{ao.content}\n"
            )

        prompt = self.SYNTHESIS_PROMPT + f"""

**输入**：
- 用户原始问题：{inputs.question}
- 各专家分析结果：
{outputs_text}"""

        # 调用 LLM
        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=4096,
                system="你是 DocFlow 文档处理结果综合专家。只做综合，不生成新事实。",
                messages=[{"role": "user", "content": prompt}],
            )
            content = resp.content[0].text
        except Exception as ex:
            logger.error(f"SynthesisAgent LLM 调用失败: {ex}")
            # 降级：简单拼接
            parts = []
            for ao in successful_outputs:
                parts.append(f"**[{ao.agent_name}]**\n{ao.content}")
            return SynthesisResult(
                content="\n\n---\n\n".join(parts),
                source_map={},
                conflicts=[],
                raw_response=f"llm_error: {ex}",
            )

        # 检测矛盾（简单关键词检测，后续可升级为 LLM 判定）
        conflicts = self._detect_conflicts(inputs.agent_outputs)

        return SynthesisResult(
            content=content,
            source_map={},
            conflicts=conflicts,
            raw_response=content,
        )

    def _detect_conflicts(self, outputs: List[AgentOutput]) -> List[str]:
        """检测 Agent 输出间的潜在矛盾。简单关键词方法。

        TODO Phase 2: 用轻量 LLM 调用做矛盾检测。
        """
        conflicts = []
        # 检测简单的矛盾模式
        positive_patterns = ["正常", "正确", "无问题", "通过", "合规", "一致"]
        negative_patterns = ["异常", "错误", "问题", "不通过", "违规", "不一致", "风险"]

        for i, a in enumerate(outputs):
            for j, b in enumerate(outputs):
                if i >= j:
                    continue
                a_has_pos = any(p in a.content for p in positive_patterns)
                a_has_neg = any(p in a.content for p in negative_patterns)
                b_has_pos = any(p in b.content for p in positive_patterns)
                b_has_neg = any(p in b.content for p in negative_patterns)

                # 一个说正常，另一个说有问题
                if (a_has_pos and not a_has_neg) and (b_has_neg and not b_has_pos):
                    conflicts.append(
                        f"⚠️ {a.agent_name} 认为无问题，{b.agent_name} 指出存在问题"
                    )
                elif (b_has_pos and not b_has_neg) and (a_has_neg and not a_has_pos):
                    conflicts.append(
                        f"⚠️ {b.agent_name} 认为无问题，{a.agent_name} 指出存在问题"
                    )

        return conflicts
