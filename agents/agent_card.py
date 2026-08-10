# agents/agent_card.py — Agent 能力卡片标准化（R-MA06）
"""
AgentCard — Agent 的标准化能力描述卡片。

通过 Agent Card 实现 Agent 的可发现性、自描述性和互操作性。
与 A2A（Agent-to-Agent）协议对齐，支持通过 API 查询 Agent 能力。

用法:
    card = AgentCard(
        name="DocFlow 文档审校 Agent",
        description="专注于错别字、病句、格式问题和改写建议",
        version="2.2.0",
        skills=[
            AgentSkill(id="proofread", name="文档校对", description="检查错别字和语法错误"),
            AgentSkill(id="format_check", name="格式检查", description="检查文档格式规范"),
        ],
        input_modes=["text"],
        output_modes=["text"],
    )
    agent.card = card  # 绑定到 Agent 实例
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.version import DOCFLOW_VERSION


@dataclass
class AgentSkill:
    """Agent 的单个技能描述。"""
    id: str
    name: str
    description: str
    examples: List[str] = field(default_factory=list)
    when_to_use: str = ""
    allowed_tools: List[str] = field(default_factory=list)
    allowed_agents: List[str] = field(default_factory=list)
    context: str = "inline"
    model_override: str = ""
    paths: List[str] = field(default_factory=list)
    user_invocable: bool = False
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None

    @classmethod
    def from_skill_entry(cls, entry: Any) -> "AgentSkill":
        return cls(
            id=getattr(entry, "name", ""),
            name=getattr(entry, "display_name", "") or getattr(entry, "name", ""),
            description=getattr(entry, "description", ""),
            when_to_use=getattr(entry, "when_to_use", ""),
            allowed_tools=list(getattr(entry, "allowed_tools", []) or []),
            allowed_agents=list(getattr(entry, "allowed_agents", []) or []),
            context=getattr(entry, "context", "inline") or "inline",
            model_override=getattr(entry, "model_override", "") or "",
            paths=list(getattr(entry, "paths", []) or []),
            user_invocable=bool(getattr(entry, "user_invocable", False)),
            input_schema=getattr(entry, "input_schema", None),
            output_schema=getattr(entry, "output_schema", None),
        )


@dataclass
class AgentCard:
    """Agent 标准化能力卡片。

    Attributes:
        name: Agent 名称
        description: Agent 功能描述
        version: 版本号
        skills: 技能列表
        input_modes: 支持的输入模式（如 ["text", "image", "audio"]）
        output_modes: 支持的输出模式（如 ["text", "json"]）
        agent_type: Agent 类型标识（如 "review", "technical", "general"）
        model: 使用的 LLM 模型
        metadata: 扩展元数据
    """
    name: str
    description: str
    version: str = DOCFLOW_VERSION
    skills: List[AgentSkill] = field(default_factory=list)
    input_modes: List[str] = field(default_factory=lambda: ["text"])
    output_modes: List[str] = field(default_factory=lambda: ["text"])
    agent_type: str = "general"
    model: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典（供 API 返回）。"""
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "agent_type": self.agent_type,
            "model": self.model,
            "input_modes": self.input_modes,
            "output_modes": self.output_modes,
            "skills": [
                {
                    "id": s.id,
                    "name": s.name,
                    "description": s.description,
                    "examples": s.examples,
                    "when_to_use": s.when_to_use,
                    "allowed_tools": s.allowed_tools,
                    "allowed_agents": s.allowed_agents,
                    "context": s.context,
                    "model_override": s.model_override,
                    "paths": s.paths,
                    "user_invocable": s.user_invocable,
                    "input_schema": s.input_schema,
                    "output_schema": s.output_schema,
                }
                for s in self.skills
            ],
            "tools": self.metadata.get("tools", []),
            "mcp_servers": self.metadata.get("mcp_servers", []),
            "stats": self.metadata.get("stats", {}),
        }

    def add_skill(self, skill: AgentSkill) -> None:
        """添加技能。"""
        # 去重：同 id 覆盖
        existing = [s for s in self.skills if s.id == skill.id]
        if existing:
            self.skills.remove(existing[0])
        self.skills.append(skill)

    def remove_skill(self, skill_id: str) -> None:
        """移除技能。"""
        self.skills = [s for s in self.skills if s.id != skill_id]

    @classmethod
    def from_agent(cls, agent: Any, version: str = DOCFLOW_VERSION) -> "AgentCard":
        """从 Agent 实例创建默认卡片。"""
        agent_type = getattr(agent, 'agent_type', None)
        type_value = agent_type.value if hasattr(agent_type, 'value') else str(agent_type)
        return cls(
            name=f"DocFlow {type_value.capitalize()} Agent",
            description=getattr(agent, 'system_prompt', '')[:100] + "...",
            version=version,
            agent_type=type_value,
        )


# ── 预置卡片 ──────────────────────────────────────────────────────────────────

GENERAL_AGENT_CARD = AgentCard(
    name="DocFlow 通用文档助手",
    description="通用文档问答、总结和格式化处理。基于用户问题和文档上下文清晰准确地回答。",
    version=DOCFLOW_VERSION,
    agent_type="general",
    skills=[
        AgentSkill(id="qa", name="文档问答", description="基于文档内容回答用户问题",
                   examples=["这份文档讲了什么？", "第三章的主要内容是什么？"]),
        AgentSkill(id="summarize", name="文档总结", description="对文档内容进行概括总结",
                   examples=["帮我总结一下这份合同"]),
        AgentSkill(id="format", name="格式化输出", description="将内容格式化为结构化输出",
                   examples=["把这段内容整理成表格"]),
    ],
)

TECHNICAL_AGENT_CARD = AgentCard(
    name="DocFlow 文档分析专家",
    description="文档结构分析、关键内容提炼、待办事项抽取和风险点识别。输出结构化分析结论。",
    version=DOCFLOW_VERSION,
    agent_type="technical",
    skills=[
        AgentSkill(id="structure_analysis", name="结构分析", description="分析文档章节结构和层级关系",
                   examples=["分析这份技术文档的章节结构"]),
        AgentSkill(id="key_points", name="关键提炼", description="提取文档中的关键技术要点",
                   examples=["提取接口文档中的所有 API 端点"]),
        AgentSkill(id="risk_identification", name="风险识别", description="识别文档中的潜在风险点",
                   examples=["检查合同中的风险条款"]),
    ],
)

REVIEW_AGENT_CARD = AgentCard(
    name="DocFlow 文档审校专家",
    description="错别字纠错、病句诊断、格式检查和改写建议。在指出问题时给出可执行的修改建议。",
    version=DOCFLOW_VERSION,
    agent_type="review",
    skills=[
        AgentSkill(id="proofread", name="错别字纠错", description="检查文档中的错别字和语法错误",
                   examples=["检查这段文字有没有错别字"]),
        AgentSkill(id="expression", name="表达优化", description="诊断病句和表达不清，给出改写建议",
                   examples=["这段描述表达不清楚，帮我改写"]),
        AgentSkill(id="format_check", name="格式检查", description="检查文档格式规范和一致性",
                   examples=["检查这份文档的标题层级是否规范"]),
    ],
)

# Agent 类型 → 默认卡片的映射
DEFAULT_CARDS: Dict[str, AgentCard] = {
    "general": GENERAL_AGENT_CARD,
    "technical": TECHNICAL_AGENT_CARD,
    "review": REVIEW_AGENT_CARD,
}
