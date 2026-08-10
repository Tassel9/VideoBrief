# agents/technical_agent.py — 文档分析 Agent
from agents.base import BaseAgent
from agents.types import AgentType


class TechnicalAgent(BaseAgent):
    agent_type    = AgentType.TECHNICAL
    system_prompt = (
        "你是文档分析专家。专注于：文档结构分析、关键内容提炼、待办事项抽取和风险点识别。"
        "请用结构化方式输出分析结论。"
    )
