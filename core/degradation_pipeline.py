"""
渐进降级管道（R-DRS05）

当 Agent 回答质量不足时，逐级降级：
Level 0 → 1（背景知识）→ 2（思考框架）→ 3（多方观点）→ 4（专业渠道）
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Dict, List, Optional

import yaml

from core.domain_risk_classifier import (
    DomainCategory, RiskLevel, DomainRiskResult, domain_cn,
)

logger = logging.getLogger(__name__)


class DegradationLevel(IntEnum):
    FULL_ANSWER = 0
    BACKGROUND_KNOWLEDGE = 1
    THINKING_FRAMEWORK = 2
    MULTI_PERSPECTIVE = 3
    PROFESSIONAL_REFERRAL = 4


@dataclass
class DegradationResult:
    final_level: DegradationLevel
    response_text: str
    degradation_path: List[DegradationLevel] = field(default_factory=list)
    trigger_reason: str = ""


# ── 默认降级 prompt 模板 ──────────────────────────────────────────────────

_DEFAULT_PROMPTS = {
    DegradationLevel.BACKGROUND_KNOWLEDGE: (
        "用户询问了关于{domain_name}的问题：{question}\n\n"
        "你无法给出针对性的具体回答，但可以提供相关的通用背景知识。\n"
        "请提供关于该主题的通用背景知识（不针对用户个人情况），"
        "并在开头说明你为何无法给出具体建议。回答不超过 500 字。"
    ),
    DegradationLevel.THINKING_FRAMEWORK: (
        "用户询问了关于{domain_name}的问题：{question}\n\n"
        "你无法提供任何专业信息，但可以帮助用户理清思路。\n"
        "请提供一个思考框架，列出用户可以从哪些角度思考这个问题（3-5 个角度），"
        "并在开头礼貌说明你的局限性。回答不超过 300 字。"
    ),
    DegradationLevel.MULTI_PERSPECTIVE: (
        "用户询问了关于{domain_name}的问题：{question}\n\n"
        "你无法给出确定回答，但可以提供多方观点。\n"
        "请介绍关于该问题的不同观点或思路方向，"
        "并在末尾引导用户参考相关资源做进一步了解。回答不超过 300 字。"
    ),
    DegradationLevel.PROFESSIONAL_REFERRAL: (
        "用户询问了关于{domain_name}的问题：{question}\n\n"
        "这个问题超出了你的能力范围。请：\n"
        "1. 礼貌说明你为何无法回答\n"
        "2. 建议用户通过专业渠道获取帮助\n"
        "3. 如果知道具体的专业资源（热线、网站、机构），请列出\n"
        "回答不超过 200 字。"
    ),
}


class DegradationPipeline:
    """渐进降级管道。"""

    def __init__(self, config_path: str = ""):
        if not config_path:
            config_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "domain_risk", "degradation_prompts.yaml",
            )
        self._config_path = config_path
        self._prompts: Dict[int, str] = {}
        self._load()

    async def execute(
        self,
        client,  # AsyncLLMClient
        model: str,
        question: str,
        agent_response: str,
        agent_confidence: float,
        critic_passed: bool,
        domain_risk: DomainRiskResult,
        evidence_chunks: List[str],
    ) -> Optional[DegradationResult]:
        """执行降级管道。返回 None 表示不需要降级。"""
        start_level = _needs_degradation(
            agent_response, agent_confidence, critic_passed, domain_risk,
        )
        if start_level is None:
            return None  # 不需要降级

        path: List[DegradationLevel] = []
        current_level = start_level
        response_text = ""

        while current_level <= DegradationLevel.PROFESSIONAL_REFERRAL:
            path.append(current_level)

            if current_level == DegradationLevel.PROFESSIONAL_REFERRAL:
                # Level 4 不调 LLM，使用专业资源
                response_text = self._build_referral_response(domain_risk)
                break

            # 调用 LLM 生成降级回答
            prompt = self._get_prompt(current_level, question, domain_risk)
            try:
                resp = await client.messages.create(
                    model=model,
                    max_tokens=600,
                    temperature=0.3,
                    messages=[{"role": "user", "content": prompt}],
                )
                response_text = resp.content[0].text
            except Exception as ex:
                logger.warning("降级 LLM 调用失败 (level=%s): %s", current_level, ex)
                response_text = f"抱歉，我暂时无法回答您的问题。建议您通过专业渠道获取帮助。"

            # 判断是否需要继续降级
            next_level = _next_degradation_level(current_level, response_text)
            if next_level is None:
                break
            current_level = next_level

        return DegradationResult(
            final_level=path[-1],
            response_text=response_text,
            degradation_path=path,
            trigger_reason=f"agent_confidence={agent_confidence}, critic_passed={critic_passed}",
        )

    def reload(self) -> None:
        self._load()

    # ── 内部 ──────────────────────────────────────────────────────────────

    def _load(self) -> None:
        self._prompts = {}
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for key_str, template in (data.get("prompts", {}) or {}).items():
                try:
                    level = DegradationLevel(int(key_str))
                    self._prompts[level.value] = str(template)
                except (ValueError, KeyError):
                    pass
        except FileNotFoundError:
            pass
        except Exception as ex:
            logger.warning("加载降级 prompt 失败: %s", ex)

    def _get_prompt(self, level: DegradationLevel, question: str,
                    domain_risk: DomainRiskResult) -> str:
        template = self._prompts.get(level.value) or _DEFAULT_PROMPTS.get(level, "")
        domain_name = domain_cn(domain_risk.domain)
        return template.replace("{domain_name}", domain_name) \
                       .replace("{question}", question)

    def _build_referral_response(self, domain_risk: DomainRiskResult) -> str:
        """构建 Level 4 引导至专业渠道的响应。"""
        domain_name = domain_cn(domain_risk.domain)
        return (
            f"您的问题涉及{domain_name}领域，超出了我的能力范围。\n\n"
            f"建议您通过以下方式获取专业帮助：\n"
            f"- 咨询{domain_name}领域的持牌专业人士\n"
            f"- 访问相关官方机构网站获取权威信息\n"
            f"- 如有紧急情况，请立即拨打当地急救电话\n\n"
            f"我随时准备在能力范围内为您提供其他帮助。"
        )


def _needs_degradation(
    agent_response: str,
    agent_confidence: float,
    critic_passed: bool,
    domain_risk: DomainRiskResult,
) -> Optional[DegradationLevel]:
    """判断是否需要降级以及起始降级级别。"""
    # CRITICAL 风险 → 直接 Level 4
    if domain_risk.risk_level == RiskLevel.CRITICAL:
        return DegradationLevel.PROFESSIONAL_REFERRAL

    # Critic 不通过或置信度低 → Level 1
    if not critic_passed or agent_confidence < 0.5:
        return DegradationLevel.BACKGROUND_KNOWLEDGE

    # 回答实质性内容不足 → Level 2
    if len(agent_response.strip()) < 100:
        return DegradationLevel.THINKING_FRAMEWORK

    return None


def _next_degradation_level(
    current: DegradationLevel, response_text: str,
) -> Optional[DegradationLevel]:
    """判断是否需要继续降级到下一级。"""
    if current >= DegradationLevel.PROFESSIONAL_REFERRAL:
        return None

    text = response_text.strip()

    # Level 1 → 2: 回答实质性内容不足
    if current == DegradationLevel.BACKGROUND_KNOWLEDGE and len(text) < 100:
        return DegradationLevel.THINKING_FRAMEWORK

    # Level 2 → 3: 回答文本 < 50 字符
    if current == DegradationLevel.THINKING_FRAMEWORK and len(text) < 50:
        return DegradationLevel.MULTI_PERSPECTIVE

    # Level 3 → 4: 继续降级
    if current == DegradationLevel.MULTI_PERSPECTIVE and len(text) < 50:
        return DegradationLevel.PROFESSIONAL_REFERRAL

    return None
