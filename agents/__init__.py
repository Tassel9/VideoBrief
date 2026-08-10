# agents/__init__.py — canonical agent exports
#
# 新模块结构:
#   agents/types.py            → AgentType, Strategy
#   agents/base.py             → BaseAgent, AgentResponse, AgentStats, Request, OrchestratorResult
#   agents/general_agent.py    → GeneralAgent
#   agents/technical_agent.py  → TechnicalAgent
#   agents/review_agent.py     → ReviewAgent
#   agents/harness/            → AgentHarness
#   agents/critic_agent.py     → CriticAgent, CriticResult, CriticIssue   (Phase 1)
#   agents/supervisor_agent.py → SupervisorAgent, TaskPlan, DAGExecutor    (Phase 1)
#   agents/json_utils.py       → _safe_parse_json()                       (Phase 1)
#   agents/execution_router.py → ExecutionRouter, RouteDecision            (Phase 2)
#   agents/pipeline.py         → AgentPipeline, PipelineStep, PipelineResult (Phase 2)
#   agents/cost_tracker.py     → CostTracker, LLMCallRecord, RequestCost  (Phase 2)
#   agents/prompt_registry.py  → PromptRegistry                           (Phase 2)
#   agents/agent_tool.py       → AgentTool, AgentToolResult               (Phase 3)
#   agents/agent_card.py       → AgentCard, AgentSkill, DEFAULT_CARDS     (Phase 4)
#   agents/synthesis_agent.py  → SynthesisAgent, SynthesisInput, ...     (R-SYN)
#
from agents.types import AgentType, Strategy
from agents.base import BaseAgent, AgentResponse, AgentStats, Request, OrchestratorResult
from agents.general_agent import GeneralAgent
from agents.technical_agent import TechnicalAgent
from agents.review_agent import ReviewAgent
from agents.harness import AgentHarness

# Phase 1 新增
try:
    from agents.critic_agent import CriticAgent, CriticResult, CriticIssue
except ImportError:
    CriticAgent = None  # type: ignore
    CriticResult = None  # type: ignore
    CriticIssue = None  # type: ignore

try:
    from agents.supervisor_agent import SupervisorAgent, TaskPlan, SubTask, DAGExecutor
except ImportError:
    SupervisorAgent = None  # type: ignore
    TaskPlan = None  # type: ignore
    SubTask = None  # type: ignore
    DAGExecutor = None  # type: ignore

# Phase 2 新增
try:
    from agents.execution_router import ExecutionRouter, RouteDecision
except ImportError:
    ExecutionRouter = None  # type: ignore
    RouteDecision = None  # type: ignore

try:
    from agents.pipeline import AgentPipeline, PipelineStep, PipelineResult
except ImportError:
    AgentPipeline = None  # type: ignore
    PipelineStep = None  # type: ignore
    PipelineResult = None  # type: ignore

try:
    from agents.cost_tracker import CostTracker, LLMCallRecord, RequestCost, TokenLimitExceededError
except ImportError:
    CostTracker = None  # type: ignore
    LLMCallRecord = None  # type: ignore
    RequestCost = None  # type: ignore
    TokenLimitExceededError = None  # type: ignore

try:
    from agents.prompt_registry import PromptRegistry
except ImportError:
    PromptRegistry = None  # type: ignore

# Phase 3 新增
try:
    from agents.agent_tool import AgentTool, AgentToolResult
except ImportError:
    AgentTool = None  # type: ignore
    AgentToolResult = None  # type: ignore

try:
    from agents.subagent import SubagentResult, SubagentToolTrace, spawn_subagent, spawn_subagents_parallel
except ImportError:
    SubagentResult = None  # type: ignore
    SubagentToolTrace = None  # type: ignore
    spawn_subagent = None  # type: ignore
    spawn_subagents_parallel = None  # type: ignore

# Phase 4 新增
try:
    from agents.agent_card import AgentCard, AgentSkill, DEFAULT_CARDS
except ImportError:
    AgentCard = None  # type: ignore
    AgentSkill = None  # type: ignore
    DEFAULT_CARDS = None  # type: ignore

# R-SYN 新增
try:
    from agents.synthesis_agent import (
        SynthesisAgent, SynthesisInput, SynthesisResult, AgentOutput,
    )
except ImportError:
    SynthesisAgent = None  # type: ignore
    SynthesisInput = None  # type: ignore
    SynthesisResult = None  # type: ignore
    AgentOutput = None  # type: ignore

# R-TCO01/02: 工具调用排序与调度（Phase 1）
try:
    from agents.tool_dependency import ToolDependencyGraph, DependencyGraph, ToolCallNode
except ImportError:
    ToolDependencyGraph = None  # type: ignore
    DependencyGraph = None  # type: ignore
    ToolCallNode = None  # type: ignore

try:
    from agents.tool_scheduler import (
        ToolCallScheduler, ExecutionPlan, ExecutionLayer,
        LayerType, SchedulingContext, SchedulingMetadata,
        RiskOrderingStrategy, CostOrderingStrategy, WriteAfterReadStrategy,
    )
except ImportError:
    ToolCallScheduler = None  # type: ignore
    ExecutionPlan = None  # type: ignore
    ExecutionLayer = None  # type: ignore
    LayerType = None  # type: ignore
    SchedulingContext = None  # type: ignore
    SchedulingMetadata = None  # type: ignore
    RiskOrderingStrategy = None  # type: ignore
    CostOrderingStrategy = None  # type: ignore
    WriteAfterReadStrategy = None  # type: ignore

__all__ = [
    "AgentType",
    "Strategy",
    "BaseAgent",
    "AgentResponse",
    "AgentStats",
    "Request",
    "OrchestratorResult",
    "GeneralAgent",
    "TechnicalAgent",
    "ReviewAgent",
    "AgentHarness",
    # Phase 1
    "CriticAgent",
    "CriticResult",
    "CriticIssue",
    "SupervisorAgent",
    "TaskPlan",
    "SubTask",
    "DAGExecutor",
    # Phase 2
    "ExecutionRouter",
    "RouteDecision",
    "AgentPipeline",
    "PipelineStep",
    "PipelineResult",
    "CostTracker",
    "LLMCallRecord",
    "RequestCost",
    "TokenLimitExceededError",
    "PromptRegistry",
    # Phase 3
    "AgentTool",
    "AgentToolResult",
    "SubagentResult",
    "SubagentToolTrace",
    "spawn_subagent",
    "spawn_subagents_parallel",
    # Phase 4
    "AgentCard",
    "AgentSkill",
    "DEFAULT_CARDS",
    # R-SYN
    "SynthesisAgent",
    "SynthesisInput",
    "SynthesisResult",
    "AgentOutput",
    # R-TCO01/02: 工具调用排序与调度
    "ToolDependencyGraph",
    "DependencyGraph",
    "ToolCallNode",
    "ToolCallScheduler",
    "ExecutionPlan",
    "ExecutionLayer",
    "LayerType",
    "SchedulingContext",
    "SchedulingMetadata",
    "RiskOrderingStrategy",
    "CostOrderingStrategy",
    "WriteAfterReadStrategy",
]
