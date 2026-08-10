# agents/pipeline.py — 顺序 Agent 流水线（R-MA03）
"""
AgentPipeline — 顺序 Agent 流水线。

每步输出自动成为下一步上下文。支持：
- 上下文压缩（full / summary / key_points），防止长输出超出模型窗口
- 可选的每步 Critic 审查
- 提前终止条件（early_exit_condition）
- mode="direct" 跳过 ReAct 工具循环
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from agents.base import Request, AgentResponse
    from agents.harness import AgentHarness

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class PipelineStep:
    """流水线中的单步配置。"""
    name: str                                    # 步骤名称
    agent_type: Any = "general"                  # AgentType 或 "general"/"technical"/"review"
    instruction: str = ""                        # 覆盖的指令
    mode: str = "react"                          # "react" | "direct"
    context_mode: str = "full"                   # "full" | "summary" | "key_points"
    max_context_tokens: int = 2048
    critic_review: bool = False
    evidence_chunks: Optional[List[str]] = None
    early_exit_condition: Optional[Callable] = None  # (AgentResponse) -> bool

    def __post_init__(self):
        valid_modes = ("react", "direct")
        valid_context_modes = ("full", "summary", "key_points")
        if self.mode not in valid_modes:
            raise ValueError(f"mode 必须是 {valid_modes} 之一，收到: {self.mode}")
        if self.context_mode not in valid_context_modes:
            raise ValueError(f"context_mode 必须是 {valid_context_modes} 之一，收到: {self.context_mode}")


@dataclass
class PipelineResult:
    """流水线执行结果。"""
    steps: Dict[str, "AgentResponse"] = field(default_factory=dict)
    early_exit: bool = False
    exit_step: str = ""
    success: bool = True


# ── AgentPipeline ─────────────────────────────────────────────────────────────

class AgentPipeline:
    """顺序 Agent 流水线执行器。"""

    def __init__(self, steps: List[PipelineStep]):
        self.steps = steps
        self._validate_no_duplicate_names()

    def _validate_no_duplicate_names(self):
        names = [s.name for s in self.steps]
        if len(names) != len(set(names)):
            duplicates = [n for n in names if names.count(n) > 1]
            raise ValueError(f"流水线步骤名称重复: {set(duplicates)}")

    async def run(
        self,
        req: "Request",
        orchestrator: "AgentHarness",
    ) -> PipelineResult:
        """执行流水线。

        Args:
            req: 原始请求
            orchestrator: AgentHarness 实例

        Returns:
            PipelineResult: 包含每步执行结果
        """
        result = PipelineResult()
        accumulated_context: Dict[str, str] = {}

        for step in self.steps:
            logger.info(f"Pipeline 步骤 [{step.name}]: agent={step.agent_type}, mode={step.mode}")

            # 构建当前步骤的上下文
            step_context = self._build_context(req, accumulated_context, step)

            # 创建步骤请求
            from agents.base import Request, AgentType
            from agents.types import AgentType as AT

            step_message = step.instruction or req.message
            step_req = Request(
                message=step_message,
                user_id=req.user_id,
                conv_id=req.conv_id,
                context=step_context,
                history=req.history,
                request_id=req.request_id,
                tenant_id=getattr(req, "tenant_id", "default"),
                run_id=getattr(req, "run_id", ""),
                parent_execution_id=getattr(req, "execution_id", None),
                run_owner=False,
            )

            # 解析 agent_type
            agent_type = self._resolve_agent_type(step.agent_type)

            # 执行步骤
            if step.mode == "direct":
                # 直接模式：只用 instruction 作为 prompt，不走 ReAct
                response = await orchestrator._execute(step_req, agent_type)
            else:
                # ReAct 模式（含可选 Critic 审查）
                if step.critic_review and orchestrator._critic_enabled:
                    response = await orchestrator._review_and_revise(
                        step_req, agent_type, step.evidence_chunks,
                    )
                else:
                    response = await orchestrator._execute(step_req, agent_type)

            # 记录结果
            result.steps[step.name] = response

            if response.success and response.content:
                accumulated_context[step.name] = response.content

            # 检查提前终止
            if step.early_exit_condition and step.early_exit_condition(response):
                result.early_exit = True
                result.exit_step = step.name
                logger.info(f"Pipeline 在步骤 [{step.name}] 提前终止")
                break

            if not response.success:
                result.success = False
                logger.warning(f"Pipeline 步骤 [{step.name}] 执行失败")

        return result

    def _build_context(
        self,
        req: "Request",
        accumulated: Dict[str, str],
        step: PipelineStep,
    ) -> str:
        """构建当前步骤的上下文。

        支持三种模式：
        - full: 传递所有前序步骤的完整输出
        - summary: 传递简要摘要（截断到 max_context_tokens）
        - key_points: 传递关键要点（截断到 max_context_tokens）
        """
        parts = []

        # 原始请求上下文
        if req.context:
            parts.append(f"[原始上下文]\n{req.context}")

        # 前序步骤输出
        if accumulated:
            for name, content in accumulated.items():
                truncated = self._truncate(content, step.max_context_tokens, step.context_mode)
                parts.append(f"[步骤 {name} 输出]\n{truncated}")

        return "\n\n".join(parts)

    @staticmethod
    def _truncate(text: str, max_tokens: int, mode: str) -> str:
        """按 token 估算截断文本。

        粗略估算：1 token ≈ 0.75 中文字符 ≈ 4 英文字符。
        """
        if max_tokens <= 0:
            return text

        # 粗略估算字符上限
        char_limit = max_tokens * 2  # 保守估算：平均 2 字符/token

        if mode == "key_points":
            char_limit = min(char_limit, 500)
        elif mode == "summary":
            char_limit = min(char_limit, 1500)

        if len(text) <= char_limit:
            return text

        return text[:char_limit] + "\n...(内容已截断)"

    @staticmethod
    def _resolve_agent_type(agent_type: Any) -> Any:
        """解析 agent_type 为 AgentType 枚举。"""
        from agents.types import AgentType

        if isinstance(agent_type, AgentType):
            return agent_type

        mapping = {
            "general": AgentType.GENERAL,
            "technical": AgentType.TECHNICAL,
            "review": AgentType.REVIEW,
        }
        if isinstance(agent_type, str):
            return mapping.get(agent_type.lower(), AgentType.GENERAL)

        return AgentType.GENERAL
