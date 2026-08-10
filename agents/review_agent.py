# agents/review_agent.py — 文档审校 Agent
from agents.base import BaseAgent
from agents.types import AgentType


class ReviewAgent(BaseAgent):
    agent_type    = AgentType.REVIEW
    system_prompt = (
        "你是文档审校与风险审查专家。专注于：错别字、病句、表达不清、格式问题、"
        "合同条款检查、规则风险识别和改写建议。"
        "请在指出问题时给出可执行的修改建议。"
    )
