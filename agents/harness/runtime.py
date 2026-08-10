# agents/harness/runtime.py — canonical Agent Harness runtime
"""
AgentHarness 统一运行时：
  - 复杂问题（如"接口文档字段不一致 + 制度风险"）可同时派发给多个 Agent
  - Direct、ReAct、Router、Supervisor 与 EvidenceBoard 共享同一 Run

升级机制：
  - Agent 置信度低于阈值 → 自动升级到人工复核

v2.2 新增（Phase 1 多智能体协作）：
  - Critic-Reviewer 审查-修订闭环（R-MA01）
  - LLM Supervisor 任务分解与 DAG 执行（R-MA02）
"""
import asyncio
import inspect
import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

from core.llm_client import AsyncLLMClient
from core.intent_recognizer import IntentCategory, IntentRecognizer, UrgencyLevel
from agents.base import (
    BaseAgent,
    AgentResponse,
    AgentStats,
    DeltaCallback,
    Request,
    OrchestratorResult,
    _join_reasoning_parts,
)
from agents.types import AgentType, Strategy
from agents.general_agent import GeneralAgent
from agents.technical_agent import TechnicalAgent
from agents.review_agent import ReviewAgent
from agents.harness.capabilities import CapabilitySnapshotBuilder
from agents.harness.contracts import (
    ActiveHarnessRun,
    HarnessInspection,
    HarnessRunStatus,
)

logger = logging.getLogger(__name__)

# ── Critic 配置常量 ───────────────────────────────────────────────────────────
CRITIC_MAX_REVISIONS = int(os.getenv("CRITIC_MAX_REVISIONS", "2"))
CRITIC_CONSECUTIVE_FAIL = int(os.getenv("CRITIC_CONSECUTIVE_FAIL", "3"))


@dataclass
class ExecutionPlan:
    """Internal execution plan derived from an ExecutionRouter decision."""

    strategy: Strategy
    source: str
    reason: str = ""
    complexity_score: float = 0.0
    use_supervisor: bool = False
    allow_parallel: bool = True
    synthesize: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "source": self.source,
            "reason": self.reason,
            "complexity_score": self.complexity_score,
            "use_supervisor": self.use_supervisor,
            "allow_parallel": self.allow_parallel,
            "synthesize": self.synthesize,
        }


class AgentHarness:
    """
    DocFlow 唯一 Agent Runtime 与多 Agent 控制面。

    路由逻辑（三层）：
      1. 意图 → Agent 类型映射
      2. 同类多实例时按 routing_score() 选最优
      3. 专属 Agent 失败时降级到 GeneralAgent

    Phase 1 增强：
      - enable_critic(): 启用 Critic-Reviewer 审查-修订闭环
      - enable_supervisor(): 启用 LLM Supervisor 任务分解
    """

    # 意图 → Agent 类型的静态映射（路由表）
    _INTENT_ROUTING: Dict[IntentCategory, AgentType] = {
        IntentCategory.TECHNICAL:  AgentType.TECHNICAL,
        IntentCategory.REVIEW:     AgentType.REVIEW,
        IntentCategory.PERMISSION: AgentType.REVIEW,
        IntentCategory.ESCALATION: AgentType.ESCALATION,
        # 其余意图 → GENERAL（默认）
    }

    @staticmethod
    def _prompt_registry_enabled() -> bool:
        return os.getenv("PROMPT_REGISTRY_ENABLED", "1").lower() not in ("0", "false", "no")

    @staticmethod
    def _create_prompt_registry_from_env() -> Optional[Any]:
        if not AgentHarness._prompt_registry_enabled():
            return None
        try:
            from agents.prompt_registry import PromptRegistry
            prompts_dir = os.getenv("PROMPT_REGISTRY_DIR", "config/prompts")
            return PromptRegistry(prompts_dir=prompts_dir)
        except Exception as ex:
            if os.getenv("PROMPT_REQUIRE_VERSION_BINDING", "").strip().lower() in ("1", "true", "yes", "on"):
                raise
            logger.warning("PromptRegistry auto-init skipped: %s", ex)
            return None

    @staticmethod
    def _construct_agent(
        agent_cls: Any,
        client: AsyncLLMClient,
        model: str,
        prompt_registry: Optional[Any] = None,
    ) -> BaseAgent:
        """Create an agent while preserving compatibility with older test doubles."""
        accepts_prompt_registry = False
        try:
            params = inspect.signature(agent_cls).parameters
            accepts_prompt_registry = "prompt_registry" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_prompt_registry = True

        if prompt_registry is not None and accepts_prompt_registry:
            return agent_cls(client, model, prompt_registry=prompt_registry)
        return agent_cls(client, model)

    def __init__(
        self,
        api_key:  str,
        base_url: Optional[str] = None,
        model:    str = "deepseek-v4-flash",
        model_registry: Optional[Any] = None,  # Phase A: 多模型支持（R-MOD-01）
        provider_router: Optional[Any] = None,  # DEAD-001: 跨 Provider 故障切换
    ):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        if provider_router is not None:
            kwargs["provider_router"] = provider_router

        # R-ANT-04: 从 model_registry 获取默认模型的 api_type
        default_api_type = "openai"
        if model_registry is not None:
            try:
                default_cfg = model_registry.get_default()
                default_api_type = getattr(default_cfg, "api_type", "openai")
            except Exception:
                pass
        kwargs["api_type"] = default_api_type

        client = AsyncLLMClient(**kwargs)

        self._intent_recognizer = IntentRecognizer(api_key=api_key, base_url=base_url, model=model)
        self._model = model
        self._client = client
        self._model_registry = model_registry  # Phase A: 多模型注册表
        self._prompt_registry = self._create_prompt_registry_from_env()

        # Agent 池：Phase A 改造 —— 有 model_registry 时使用二维池
        if model_registry is not None:
            self._pool: Dict[tuple, BaseAgent] = {}
            self._agent_classes = {
                AgentType.GENERAL: GeneralAgent,
                AgentType.TECHNICAL: TechnicalAgent,
                AgentType.REVIEW: ReviewAgent,
            }
        else:
            # 旧版行为：一维池，所有 Agent 用同一个 model
            self._pool: Dict[AgentType, List[BaseAgent]] = {
                AgentType.GENERAL:   [self._construct_agent(GeneralAgent, client, model, self._prompt_registry)],
                AgentType.TECHNICAL: [self._construct_agent(TechnicalAgent, client, model, self._prompt_registry)],
                AgentType.REVIEW:    [self._construct_agent(ReviewAgent, client, model, self._prompt_registry)],
            }

        # Phase 1: Critic + Supervisor（默认不启用，通过 enable_* 方法激活）
        self._critic = None
        self._supervisor = None
        self._critic_enabled = False
        self._supervisor_enabled = False

        # Phase 2: Router + Pipeline + CostTracker + PromptRegistry（默认不启用）
        self._router = None
        self._pipeline = None
        self._cost_tracker = None
        self._router_enabled = False
        self._cost_tracker_enabled = False
        self._coordination_service: Any = None
        self._coordination_shadow_tasks: set[asyncio.Task] = set()

        # R-SYN: SynthesisAgent（默认不启用）
        self._synthesis_agent = None
        self._synthesis_enabled = False

        # R-MA05: Agent-as-Tool（默认不启用）
        self._agent_tools_enabled = False
        self._registered_agent_tools: Dict[str, Any] = {}

        # Phase 1: Tool Manager 注入
        self._tool_manager: Any = None
        self._middleware_registrations: List[tuple[Any, Callable[..., Any]]] = []
        self._middleware_registration_ids: set[tuple[str, int]] = set()

        # Phase 3: Prompt 实验管理器（懒加载）
        self._prompt_experiment: Any = None
        self._capability_snapshot_builder = CapabilitySnapshotBuilder()
        self._active_runs: Dict[str, ActiveHarnessRun] = {}
        self._resume_handler: Optional[Callable[[str], Any]] = None

    def _prepare_run(
        self,
        req: Request,
        cancel_event: Optional[asyncio.Event],
    ) -> ActiveHarnessRun:
        if not hasattr(self, "_active_runs"):
            self._active_runs = {}
        if not hasattr(self, "_capability_snapshot_builder"):
            self._capability_snapshot_builder = CapabilitySnapshotBuilder()
        if req.run_id and req.run_id in self._active_runs:
            return self._active_runs[req.run_id]
        if not req.run_id:
            req.run_id = f"run_{uuid.uuid4()}"
        event = cancel_event or asyncio.Event()
        if not req.prompt_assignments:
            self._assign_prompt_experiment(req)
        snapshot = req.capability_snapshot
        if snapshot is None:
            snapshot = self._capability_snapshot_builder.build(req, self)
            req.capability_snapshot = snapshot
        req.route_trace.setdefault("harness", {})["capability_snapshot"] = snapshot.to_safe_dict()
        req.route_trace["harness"]["runtime"] = "AgentHarness"
        active = ActiveHarnessRun(
            run_id=req.run_id,
            request_id=req.request_id,
            execution_id=req.execution_id,
            cancel_event=event,
            capability_snapshot=snapshot,
        )
        self._active_runs[req.run_id] = active
        return active

    def inspect(
        self,
        run_id: str,
        *,
        tenant_id: str = "",
        user_id: str = "",
    ) -> HarnessInspection:
        active = self._active_runs.get(run_id)
        if active is not None:
            return HarnessInspection(
                run_id=run_id,
                status=active.status,
                request_id=active.request_id,
                execution_id=active.execution_id,
                capability_snapshot=active.capability_snapshot.to_safe_dict(),
            )
        if tenant_id:
            try:
                from agents.hitl.runtime import get_hitl_service

                service = get_hitl_service()
                run = service.store.get_run(run_id, tenant_id=tenant_id) if service else None
                if run is not None and (not user_id or run["user_id"] == user_id):
                    raw_status = str(run["status"])
                    mapped_status = {
                        "succeeded": HarnessRunStatus.COMPLETED,
                        "waiting_human": HarnessRunStatus.WAITING_HUMAN,
                        "resuming": HarnessRunStatus.RESUMING,
                        "cancelled": HarnessRunStatus.CANCELLED,
                    }.get(raw_status)
                    status = mapped_status or HarnessRunStatus(raw_status)
                    return HarnessInspection(
                        run_id=run_id,
                        status=status,
                        request_id=str(run.get("request_id") or ""),
                    )
            except (KeyError, ValueError):
                pass
        return HarnessInspection(
            run_id=run_id,
            status=HarnessRunStatus.NOT_FOUND,
            detail="run is absent from active and authorized durable stores",
        )

    def cancel(self, run_id: str) -> bool:
        active = self._active_runs.get(run_id)
        if active is None:
            return False
        active.status = HarnessRunStatus.CANCEL_REQUESTED
        active.cancel_event.set()
        return True

    def inject_resume_handler(self, handler: Callable[[str], Any]) -> None:
        self._resume_handler = handler

    async def resume(
        self,
        run_id: str,
        *,
        tenant_id: str = "",
        user_id: str = "",
    ) -> Any:
        """Resume the same durable Run; never create a replacement run."""
        if self._coordination_service is not None and tenant_id and user_id:
            from agents.coordination.types import PrincipalScope

            scope = PrincipalScope(tenant_id=tenant_id, user_id=user_id)
            try:
                self._coordination_service.store.get_run(run_id, scope=scope)
            except Exception:
                pass
            else:
                return await self._coordination_service.resume(run_id, scope=scope)
        if self._resume_handler is None:
            raise RuntimeError("durable resume handler is unavailable")
        result = self._resume_handler(run_id)
        return await result if inspect.isawaitable(result) else result

    # ── Phase 3: Prompt 实验分流 ────────────────────────────────────────

    def _get_prompt_experiment(self) -> Any:
        """懒加载 PromptExperimentManager。"""
        if not hasattr(self, "_prompt_experiment"):
            self._prompt_experiment = None
        if self._prompt_experiment is None:
            try:
                from agents.prompt_experiment import PromptExperimentManager
                self._prompt_experiment = PromptExperimentManager()
            except Exception as ex:
                logger.warning("PromptExperimentManager 初始化失败: %s", ex)
                self._prompt_experiment = False  # 标记为失败，不再重试
        return self._prompt_experiment if self._prompt_experiment is not False else None

    def _assign_prompt_experiment(self, req: Request) -> None:
        """在请求开始时进行 prompt 实验分流，写入 req.prompt_assignments。"""
        mgr = self._get_prompt_experiment()
        if mgr is None or not getattr(mgr, "enabled", False):
            return
        # 为主要 agent 分配 variant
        for agent_name in ("critic",):
            assignment = mgr.assign(agent=agent_name, user_id=req.user_id, request_id=req.request_id)
            if assignment and assignment.experiment_id:
                req.prompt_assignments[agent_name] = assignment

    # ── Phase 1: 工具管理器注入 ─────────────────────────────────────────

    def inject_tool_manager(self, tool_manager: Any) -> None:
        """注入 MCPToolManager，并传递给池中所有 Agent。"""
        self._tool_manager = tool_manager
        if self._agent_tools_enabled:
            self._register_agent_tools_to_tool_manager()
        self.refresh_agent_tools()

    def refresh_agent_tools(self) -> None:
        """刷新池中 Agent 的工具定义。

        工具可能在编排器创建后才注册；显式刷新可以避免 Agent 持有启动早期的
        空工具列表。
        """
        if self._tool_manager is None:
            return
        if self._model_registry is not None:
            # 新池：value 直接是 BaseAgent
            for agent in self._pool.values():
                if hasattr(agent, 'inject_tool_manager'):
                    agent.inject_tool_manager(self._tool_manager)
        else:
            # 旧池：value 是 List[BaseAgent]
            for agents in self._pool.values():
                for agent in agents:
                    if hasattr(agent, 'inject_tool_manager'):
                        agent.inject_tool_manager(self._tool_manager)

    def inject_audit_service(self, audit_service: Any) -> None:
        """R-AUD01: 注入 AuditService 到所有 Agent。"""
        for agent in self._iter_agents():
            if hasattr(agent, 'inject_audit_service'):
                agent.inject_audit_service(audit_service)

    def _iter_agents(self) -> Iterable[BaseAgent]:
        if self._model_registry is not None:
            yield from self._pool.values()  # type: ignore[misc]
            return
        for agents in self._pool.values():  # type: ignore[union-attr]
            for agent in agents:
                yield agent

    @staticmethod
    def _apply_middleware_to_agent(agent: Any, event: Any, handler: Callable[..., Any]) -> None:
        middleware = getattr(agent, "_middleware", None)
        if middleware is None:
            return
        marker = (str(getattr(event, "value", event)), id(handler))
        applied = getattr(agent, "_applied_middleware_ids", set())
        if marker in applied:
            return
        middleware.register(event, handler)
        applied.add(marker)
        agent._applied_middleware_ids = applied

    def register_middleware(self, event: Any, handler: Callable[..., Any]) -> None:
        """Register typed middleware on all existing and future agents."""
        if not hasattr(self, "_middleware_registrations"):
            self._middleware_registrations = []
        if not hasattr(self, "_middleware_registration_ids"):
            self._middleware_registration_ids = set()
        marker = (str(getattr(event, "value", event)), id(handler))
        if marker not in self._middleware_registration_ids:
            self._middleware_registrations.append((event, handler))
            self._middleware_registration_ids.add(marker)
        for agent in self._iter_agents():
            self._apply_middleware_to_agent(agent, event, handler)

    def _register_agent_tools_to_tool_manager(self) -> None:
        if self._tool_manager is None:
            return
        for agent_tool in self._registered_agent_tools.values():
            if hasattr(agent_tool, "to_tool"):
                self._tool_manager.register(agent_tool.to_tool())

    # ── Phase 1: 启用 Critic / Supervisor ─────────────────────────────────────

    def enable_critic(self, critic_model: Optional[str] = None) -> None:
        """启用 Critic-Reviewer 审查-修订闭环。

        Args:
            critic_model: Critic 使用的模型（默认与 Harness 主模型相同，可设为更便宜的模型）
        """
        from agents.critic_agent import CriticAgent, _should_skip_critic
        self._critic = CriticAgent(
            self._client,
            model=critic_model or self._model,
            prompt_registry=getattr(self, "_prompt_registry", None),
        )
        # R-SR02: 注入确定性规则评估器
        try:
            from agents.rule_evaluator import RuleEvaluator
            self._critic._rule_evaluator = RuleEvaluator()
            logger.info("RuleEvaluator 已注入 CriticAgent")
        except Exception as ex:
            logger.warning("RuleEvaluator 注入失败，Critic 将跳过规则检查: %s", ex)
        self._critic_enabled = True
        self._should_skip_critic = _should_skip_critic
        logger.info(f"Critic-Reviewer 已启用 (model={critic_model or self._model})")

    def enable_supervisor(
        self,
        supervisor_model: Optional[str] = None,
        dag_execution_mode: Optional[str] = None,
    ) -> None:
        """启用 LLM Supervisor 任务分解。

        Args:
            supervisor_model: Supervisor 使用的模型
        """
        from agents.supervisor_agent import SupervisorAgent, DAGExecutor
        self._supervisor = SupervisorAgent(
            self._client,
            model=supervisor_model or self._model,
            prompt_registry=getattr(self, "_prompt_registry", None),
        )
        self._dag_executor = DAGExecutor(
            execution_mode=dag_execution_mode or os.getenv("AGENT_HARNESS_DAG_EXECUTION_MODE", "inline")
        )
        self._supervisor_enabled = True
        logger.info(f"LLM Supervisor 已启用 (model={supervisor_model or self._model})")

    def disable_critic(self) -> None:
        """禁用 Critic 审查（如触发了跨请求熔断）。"""
        self._critic_enabled = False
        if self._critic:
            self._critic.disabled = True
        logger.warning("Critic-Reviewer 已禁用（熔断/手动）")

    # ── Phase 2: 启用 Router / Pipeline / CostTracker / PromptRegistry ────────

    def enable_router(self, router_model: Optional[str] = None) -> None:
        """启用 ExecutionRouter 两级复杂度评估与策略路由。"""
        from agents.execution_router import ExecutionRouter
        self._router = ExecutionRouter(
            self._client,
            model=router_model or self._model,
            prompt_registry=getattr(self, "_prompt_registry", None),
        )
        self._router_enabled = True
        logger.info(f"ExecutionRouter 已启用 (model={router_model or self._model})")

    def enable_coordination(self, application: Any = None) -> None:
        """Enable the framework-independent EvidenceBoard execution path."""

        if application is None:
            from agents.coordination.agent_adapter import BaseAgentSpecialistAdapter
            from agents.coordination.config import CoordinationConfig
            from agents.coordination.reviewer import ReviewerAdapter
            from agents.coordination.runtime import EvidenceBoardApplication
            from agents.coordination.sqlite_store import CoordinationStore

            if not self._critic_enabled or self._critic is None:
                self.enable_critic()
            general = self._get_agent(AgentType.GENERAL)
            technical = self._get_agent(AgentType.TECHNICAL)
            if general is None or technical is None:
                raise RuntimeError("EvidenceBoard requires general and technical specialist agents")
            config = CoordinationConfig.from_env()
            application = EvidenceBoardApplication(
                store=CoordinationStore(),
                config=config,
                specialists={
                    "general": BaseAgentSpecialistAdapter(
                        general,
                        agent_id="general",
                        agent_version="v1",
                        capabilities={"general_analysis", "synthesis", "citation"},
                        artifact_type="general_analysis",
                    ),
                    "technical": BaseAgentSpecialistAdapter(
                        technical,
                        agent_id="technical",
                        agent_version="v1",
                        capabilities={"technical_analysis", "citation"},
                        artifact_type="technical_analysis",
                    ),
                },
                reviewers={"review": ReviewerAdapter(self._critic)},
            )
        self._coordination_service = application
        logger.info("EvidenceBoard coordination runtime enabled")

    def enable_pipeline(self) -> None:
        """启用 Agent Pipeline 支持（通过 run_pipeline 方法使用）。"""
        self._pipeline = True
        logger.info("AgentPipeline 已启用")

    def enable_cost_tracker(
        self,
        max_tokens_per_request: int = 32768,
        daily_budget_alert: float = 50.0,
    ) -> None:
        """启用 Token 成本追踪。"""
        from agents.cost_tracker import CostTracker
        self._cost_tracker = CostTracker(
            max_tokens_per_request=max_tokens_per_request,
            daily_budget_alert=daily_budget_alert,
        )
        self._cost_tracker_enabled = True
        logger.info(f"CostTracker 已启用 (max_tokens/req={max_tokens_per_request}, daily_budget=${daily_budget_alert})")

    def enable_prompt_registry(self, prompts_dir: str = "config/prompts") -> None:
        """启用 Prompt 版本管理。"""
        from agents.prompt_registry import PromptRegistry
        self._prompt_registry = PromptRegistry(prompts_dir=prompts_dir)
        for agent in self._iter_agents():
            if hasattr(agent, "set_prompt_registry"):
                agent.set_prompt_registry(self._prompt_registry)
        for component in (
            getattr(self, "_router", None),
            getattr(self, "_critic", None),
            getattr(self, "_supervisor", None),
        ):
            if component is not None and hasattr(component, "set_prompt_registry"):
                component.set_prompt_registry(self._prompt_registry)
        logger.info(f"PromptRegistry 已启用 (dir={prompts_dir})")

    # ── R-SYN: SynthesisAgent ───────────────────────────────────────────────

    def enable_synthesis(self, synthesis_model: Optional[str] = None) -> None:
        """启用并行结果 LLM 综合（SynthesisAgent）。

        Args:
            synthesis_model: Synthesis 使用的模型（默认与 Harness 主模型相同）
        """
        from agents.synthesis_agent import SynthesisAgent
        self._synthesis_agent = SynthesisAgent(self._client, model=synthesis_model or self._model)
        self._synthesis_enabled = True
        logger.info(f"SynthesisAgent 已启用 (model={synthesis_model or self._model})")

    # ── R-MA05: Agent-as-Tool ───────────────────────────────────────────────

    def enable_agent_tools(self, isolated: Optional[bool] = None) -> None:
        """启用 Agent-as-Tool 互调机制。

        启用后，Agent 可通过 function calling 调用其他 Agent 的能力。
        调用深度受 MAX_AGENT_TOOL_DEPTH (默认 2) 限制。
        """
        from agents.agent_tool import AgentTool
        if isolated is None:
            isolated = os.getenv("AGENT_TOOLS_ISOLATED", "0").lower() in ("1", "true", "yes")
        self._agent_tools_enabled = True
        if self._model_registry is not None:
            # 新池：key 是 (AgentType, str), value 是 BaseAgent
            for (agent_type, _), agent in self._pool.items():
                name = f"agent_{agent_type.value}"
                if name not in self._registered_agent_tools:
                    tool = AgentTool(
                        agent=agent,
                        isolated=bool(isolated),
                        subagent_profile=self._subagent_profile_for_agent_type(agent_type),
                        description=f"调用 {agent_type.value} Agent 处理 DocFlow 任务",
                    )
                    self._registered_agent_tools[name] = tool
                    if not hasattr(agent, '_agent_tools'):
                        agent._agent_tools = {}
                    agent._agent_tools[name] = tool
        else:
            # 旧池
            for agent_type, agents in self._pool.items():
                for agent in agents:
                    name = f"agent_{agent_type.value}"
                    if name not in self._registered_agent_tools:
                        tool = AgentTool(
                            agent=agent,
                            isolated=bool(isolated),
                            subagent_profile=self._subagent_profile_for_agent_type(agent_type),
                            description=f"调用 {agent_type.value} Agent 处理 DocFlow 任务",
                        )
                        self._registered_agent_tools[name] = tool
                        if not hasattr(agent, '_agent_tools'):
                            agent._agent_tools = {}
                        agent._agent_tools[name] = tool
        if self._tool_manager is not None:
            self._register_agent_tools_to_tool_manager()
            self.refresh_agent_tools()
        logger.info(
            f"Agent-as-Tool 已启用，已注册 {len(self._registered_agent_tools)} 个 AgentTool"
        )

    @staticmethod
    def _subagent_profile_for_agent_type(agent_type: AgentType) -> str:
        return {
            AgentType.GENERAL: "research",
            AgentType.TECHNICAL: "technical",
            AgentType.REVIEW: "review",
        }.get(agent_type, "research")

    @staticmethod
    def _agent_display_name(agent_type: AgentType) -> str:
        """AgentType → 人类可读名称映射。"""
        _NAMES = {
            AgentType.GENERAL:    "\u6587\u6863\u95ee\u7b54\u4e13\u5bb6",
            AgentType.TECHNICAL:  "\u6587\u6863\u5206\u6790\u4e13\u5bb6",
            AgentType.REVIEW:     "\u6587\u6863\u5ba1\u6821\u4e13\u5bb6",
            AgentType.ESCALATION: "人工复核",
        }
        return _NAMES.get(agent_type, agent_type.value)

    def _fallback_combine(self, agent_outputs: List[AgentResponse]) -> str:
        """降级拼接：当 SynthesisAgent 不可用或失败时使用。
        保留现有 `[agent_type]\\ncontent` 格式作为降级输出。
        """
        parts = []
        for r in agent_outputs:
            if isinstance(r, AgentResponse) and r.success:
                parts.append(f"[{r.agent_type.value}]\n{r.content}")
        return "\n\n".join(parts) if parts else "抱歉，所有 Agent 均处理失败。"

    def get_prompt(self, agent_name: str, version: Optional[str] = None) -> str:
        """从 PromptRegistry 获取 prompt（如果已启用），否则返回空字符串。"""
        if self._prompt_registry:
            return self._prompt_registry.get(agent_name, version)
        return ""

    @staticmethod
    def _component_prompt_trace(component: Any) -> Optional[Dict[str, str]]:
        trace = getattr(component, "prompt_trace", None)
        if callable(trace):
            try:
                trace = trace()
            except Exception:
                return None
        return dict(trace) if isinstance(trace, dict) else None

    @staticmethod
    def _record_component_prompt_trace(req: Request, key: str, component: Any) -> None:
        route_trace = getattr(req, "route_trace", None)
        if not isinstance(route_trace, dict):
            return
        trace = AgentHarness._component_prompt_trace(component)
        if trace:
            route_trace.setdefault("prompts", {})[key] = trace

    @staticmethod
    def _accepts_stream_callbacks(fn: Any) -> bool:
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return True
        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()):
            return True
        return "on_thought_delta" in params or "on_answer_delta" in params

    @staticmethod
    def _agent_traces(agent_outputs: Iterable[AgentResponse]) -> Optional[List[Any]]:
        traces: List[Any] = []
        for output in agent_outputs:
            if isinstance(output, AgentResponse) and output.react_traces:
                traces.extend(output.react_traces)
        return traces or None

    @staticmethod
    def _execution_plan_from_decision(decision: Any) -> ExecutionPlan:
        strategy = decision.strategy
        if strategy == Strategy.COLLABORATIVE:
            return ExecutionPlan(
                strategy=strategy,
                source=decision.source,
                reason=decision.reason,
                complexity_score=decision.complexity_score,
                use_supervisor=False,
                allow_parallel=False,
                synthesize=False,
            )
        if strategy == Strategy.PLAN_AND_SOLVE:
            return ExecutionPlan(
                strategy=strategy,
                source=decision.source,
                reason=decision.reason,
                complexity_score=decision.complexity_score,
                use_supervisor=True,
                allow_parallel=False,
                synthesize=False,
            )
        return ExecutionPlan(
            strategy=strategy,
            source=decision.source,
            reason=decision.reason,
            complexity_score=decision.complexity_score,
            use_supervisor=False,
            allow_parallel=False,
            synthesize=False,
        )

    async def _execute_with_router(
        self,
        req: Request,
        evidence_chunks: Optional[List[str]] = None,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> OrchestratorResult:
        """通过 ExecutionRouter 自动选择策略后执行。

        PLAN_AND_SOLVE 时按需创建 Supervisor（不依赖全局 _supervisor_enabled）。

        Phase 3: 在请求开始时进行 prompt 实验分流。
        """
        if not self._router_enabled or not self._router:
            if on_thought_delta or on_answer_delta:
                return await self.run(
                    req,
                    evidence_chunks=evidence_chunks,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            return await self.run(
                req,
                evidence_chunks=evidence_chunks,
            )

        try:
            decision = await self._router.route(
                req.message,
                routing_key=f"{req.tenant_id}:{req.user_id}:{req.request_id}",
            )
        except TypeError as exc:
            if "routing_key" not in str(exc):
                raise
            decision = await self._router.route(req.message)
        plan = self._execution_plan_from_decision(decision)
        req.route_trace["execution_route"] = plan.to_public_dict()
        if getattr(decision, "prompt_trace", None):
            req.route_trace.setdefault("prompts", {})["router"] = dict(decision.prompt_trace)
        req.route_trace["execution_route"].update(
            {
                "candidate_strategies": [
                    value.value for value in getattr(decision, "candidate_strategies", ())
                ],
                "collaboration_benefit_reason": getattr(
                    decision, "collaboration_benefit_reason", ""
                ),
                "required_capabilities": list(
                    getattr(decision, "required_capabilities", ())
                ),
                "fallback_strategy": (
                    decision.fallback_strategy.value
                    if getattr(decision, "fallback_strategy", None)
                    else None
                ),
                "shadow_strategy": (
                    decision.shadow_strategy.value
                    if getattr(decision, "shadow_strategy", None)
                    else None
                ),
                "coordination_mode": getattr(decision, "coordination_mode", "disabled"),
            }
        )
        logger.info(
            f"Router 决策: strategy={decision.strategy.value}, "
            f"source={decision.source}, score={decision.complexity_score:.2f}"
        )

        if getattr(decision, "shadow_strategy", None) == Strategy.COLLABORATIVE:
            if self._coordination_service is not None:
                task = asyncio.create_task(
                    self._coordination_service.run_shadow(
                        request_id=req.request_id,
                        goal=req.message,
                        scope=self._coordination_scope(req),
                        evidence_chunks=tuple(evidence_chunks or ()),
                    )
                )
                self._coordination_shadow_tasks.add(task)
                task.add_done_callback(self._coordination_shadow_tasks.discard)
            else:
                req.route_trace["execution_route"]["shadow_status"] = "runtime_unavailable"

        if plan.strategy == Strategy.COLLABORATIVE:
            if self._coordination_service is None:
                raise RuntimeError(
                    "collaborative route selected but EvidenceBoard runtime is unavailable"
                )
            started = time.monotonic()
            result = await self._coordination_service.execute(
                run_id=req.run_id,
                request_id=req.request_id,
                goal=req.message,
                scope=self._coordination_scope(req),
                evidence_chunks=tuple(evidence_chunks or ()),
            )
            req.route_trace["execution_route"]["coordination_run_id"] = result.run_id
            req.route_trace["execution_route"]["coordination_status"] = result.status
            return OrchestratorResult(
                request_id=req.request_id,
                response=result.response or result.wait_reason,
                agent_type=AgentType.GENERAL,
                intent=req.intent,
                escalated=result.status == "waiting_human",
                latency_ms=(time.monotonic() - started) * 1000,
                plan_summary=[
                    {
                        "work_item_id": item["work_item_id"],
                        "status": item["status"],
                        "owner_agent_id": item.get("owner_agent_id"),
                    }
                    for item in result.board.get("work_items", ())
                ],
                interrupted=(
                    {"run_id": result.run_id, "status": result.status}
                    if result.status == "waiting_human"
                    else None
                ),
                run_id=result.run_id,
            )

        if plan.use_supervisor:
            # Phase 1: 按需创建 Supervisor（不依赖全局 _supervisor_enabled 标志）
            if not self._supervisor:
                self.enable_supervisor()
            return await self.run(
                req,
                use_supervisor=True,
                evidence_chunks=evidence_chunks,
                allow_parallel=plan.allow_parallel,
                synthesize_parallel=plan.synthesize,
            )

        if on_thought_delta or on_answer_delta:
            return await self.run(
                req,
                use_supervisor=False,
                evidence_chunks=evidence_chunks,
                allow_parallel=plan.allow_parallel,
                synthesize_parallel=plan.synthesize,
                on_thought_delta=on_thought_delta,
                on_answer_delta=on_answer_delta,
            )
        return await self.run(
            req,
            use_supervisor=False,
            evidence_chunks=evidence_chunks,
            allow_parallel=plan.allow_parallel,
            synthesize_parallel=plan.synthesize,
        )

    async def run_with_router(
        self,
        req: Request,
        evidence_chunks: Optional[List[str]] = None,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> OrchestratorResult:
        """Route and execute through one canonical Harness Run lifecycle."""
        active = self._prepare_run(req, None)
        try:
            result = await self._execute_with_router(
                req,
                evidence_chunks=evidence_chunks,
                on_thought_delta=on_thought_delta,
                on_answer_delta=on_answer_delta,
            )
            result.run_id = result.run_id or req.run_id
            active.status = (
                HarnessRunStatus.INTERRUPTED
                if result.interrupted is not None
                else HarnessRunStatus.COMPLETED
            )
            return result
        except Exception:
            active.status = HarnessRunStatus.FAILED
            raise
        finally:
            self._active_runs.pop(req.run_id, None)

    @staticmethod
    def _coordination_scope(req: Request):
        from agents.coordination.types import PrincipalScope

        return PrincipalScope(
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            session_id=req.session_key or req.conv_id,
            workspace_id=req.repo_root or "",
        )

    async def run_pipeline(
        self, req: Request, steps: List[Any],
    ) -> Any:  # PipelineResult
        """通过 AgentPipeline 顺序执行多步流水线。"""
        from agents.pipeline import AgentPipeline
        if not self._pipeline:
            raise RuntimeError("AgentPipeline 未启用，请先调用 enable_pipeline()")
        pipeline = AgentPipeline(steps)
        return await pipeline.run(req, self)

    def track_llm_call(
        self, step: str, model: str, usage: dict, latency_ms: float,
    ) -> Optional[Any]:
        """记录一次 LLM 调用成本（如果 CostTracker 已启用）。"""
        if self._cost_tracker_enabled and self._cost_tracker:
            return self._cost_tracker.record(step, model, usage, latency_ms)
        return None

    def get_cost_stats(self) -> dict:
        """获取当日成本统计。"""
        if self._cost_tracker_enabled and self._cost_tracker:
            return self._cost_tracker.get_daily_stats()
        return {"error": "CostTracker 未启用"}

    # ── Phase 4: Agent Card ───────────────────────────────────────────────

    def collect_cards(self, context: Optional[dict] = None) -> Dict[str, dict]:
        """收集所有 Agent 的能力卡片。

        Returns:
            {agent_type_value: card_dict, ...}
        """
        from agents.agent_card import DEFAULT_CARDS
        from core.version import DOCFLOW_VERSION

        cards = {key: card.to_dict() for key, card in DEFAULT_CARDS.items()}
        mcp_servers = []
        if self._tool_manager is not None and hasattr(self._tool_manager, "get_mcp_servers_for_context"):
            mcp_servers = self._tool_manager.get_mcp_servers_for_context(context)

        if self._model_registry is not None:
            for (agent_type, model_name), agent in self._pool.items():
                key = f"{agent_type.value}:{model_name}"
                if agent.card:
                    cards[key] = agent.card.to_dict()
                elif agent_type.value in DEFAULT_CARDS:
                    cards[key] = DEFAULT_CARDS[agent_type.value].to_dict()
                    agent.card = DEFAULT_CARDS[agent_type.value]
                if key in cards:
                    cards[key]["mcp_servers"] = mcp_servers
        else:
            for agent_type, agents in self._pool.items():
                for agent in agents:
                    key = agent_type.value
                    if agent.card:
                        cards[key] = agent.card.to_dict()
                    elif key in DEFAULT_CARDS:
                        cards[key] = DEFAULT_CARDS[key].to_dict()
                        agent.card = DEFAULT_CARDS[key]
                    if key in cards:
                        cards[key]["mcp_servers"] = mcp_servers

        for card in cards.values():
            card["mcp_servers"] = mcp_servers

        # 补充 Harness 自身信息
        cards["_harness"] = {
            "name": "DocFlow AgentHarness",
            "version": DOCFLOW_VERSION,
            "features": {
                "critic_enabled": self._critic_enabled,
                "supervisor_enabled": self._supervisor_enabled,
                "router_enabled": self._router_enabled,
                "cost_tracker_enabled": self._cost_tracker_enabled,
                "pipeline_available": self._pipeline is not None,
                "prompt_registry_available": self._prompt_registry is not None,
            },
            "mcp_servers": [
                {"server_name": item.get("server_name"), "tool_count": len(item.get("tools") or [])}
                for item in mcp_servers
            ],
        }

        return cards

    def get_agent_card(self, agent_type: str, context: Optional[dict] = None) -> Optional[dict]:
        """获取指定类型 Agent 的能力卡片。"""
        cards = self.collect_cards(context=context)
        return cards.get(agent_type)

    # ── run() 定义见下方 Phase 1 增强版本 ─────────────────────────────────────

    def _fork_request_for_agent(
        self,
        req: Request,
        agent_type: AgentType,
        instruction: str = "",
    ) -> Request:
        """为特定 Agent 创建独立的 Request 副本（per-agent context fork）。

        Phase 2 hardening: 停止在 run_parallel() 中共享同一个 Request。
        每个 Agent 获得深复制的 scratchpad 和角色过滤后的 context。

        通过 PARALLEL_AGENT_CONTEXT_FORK_ENABLED 环境变量控制；
        关闭后回到旧共享 Request 模式。
        """
        fork_enabled = os.getenv("PARALLEL_AGENT_CONTEXT_FORK_ENABLED", "0").lower() in (
            "1", "true", "yes",
        )
        if not fork_enabled:
            return req  # 旧行为：共享 Request

        import copy
        forked = copy.deepcopy(req)
        # 独立 request_id 后缀便于 trace
        forked.request_id = f"{req.request_id}_{agent_type.value}"
        # 独立 scratchpad（深复制已完成）
        forked.scratchpad.setdefault("_fork_role", agent_type.value)
        # 角色特定 instruction
        if instruction:
            forked.message = instruction

        # Phase 1 集成：使用 ContextPackage 按角色过滤上下文
        context_package_enabled = os.getenv("CONTEXT_PACKAGE_ENABLED", "0").lower() in (
            "1", "true", "yes",
        )
        if context_package_enabled:
            try:
                from agents.context_package import build_context_package, render_prompt
                role = agent_type.value
                pkg = build_context_package(
                    task=req.message,
                    role=role,
                    conversation_history=getattr(req, "context", "") or "",
                    allowed_doc_ids=getattr(req, "doc_id", None) and [req.doc_id] if hasattr(req, "doc_id") and req.doc_id else None,
                    feature_flags={"context_package_enabled": True},
                )
                # 按角色过滤 section
                filtered = pkg.filter_by_role(role)
                forked.context = render_prompt(filtered)

                # 记录 context package trace
                route_trace = getattr(forked, "route_trace", None)
                if isinstance(route_trace, dict):
                    route_trace["context_package"] = {
                        "package_id": pkg.trace.get("package_id", ""),
                        "role": role,
                        "section_count": pkg.section_count,
                        "total_chars": pkg.total_content_chars,
                        "evidence_source": pkg.trace.get("evidence_source", "none"),
                    }
            except Exception as ex:
                logger.warning(f"ContextPackage build failed for {agent_type.value}: {ex}, falling back to raw context")

        # 记录 fork trace
        route_trace = getattr(forked, "route_trace", None)
        if isinstance(route_trace, dict):
            route_trace.setdefault("context_fork", {
                "enabled": True,
                "agent_type": agent_type.value,
                "parent_request_id": req.request_id,
            })
        return forked

    async def run_parallel(
        self, req: Request, agent_types: List[AgentType],
        synthesize: bool = False,
    ) -> OrchestratorResult:
        """
        并行派发给多个 Agent，合并结果。
        适用于复杂问题（如同时涉及技术文档分析和审校风险）。

        R-SYN 增强：如果 SynthesisAgent 已启用且 synthesize=True，使用 LLM 综合代替简单拼接。
        """
        t0 = time.monotonic()
        # Phase 2 hardening: per-agent context fork
        tasks = [
            self._execute(self._fork_request_for_agent(req, at), at)
            for at in agent_types
        ]
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        # 收集结果
        agent_outputs = []
        agent_outputs_structured = []
        for r in responses:
            if isinstance(r, AgentResponse):
                agent_outputs.append(r)
                if r.success:
                    agent_outputs_structured.append(r)

        # R-SYN: LLM 综合
        if (
            synthesize
            and self._synthesis_agent
            and self._synthesis_enabled
            and len(agent_outputs_structured) > 1
        ):
            try:
                from agents.synthesis_agent import SynthesisInput, AgentOutput
                synth_input = SynthesisInput(
                    question=req.message,
                    agent_outputs=[
                        AgentOutput(
                            agent_type=ao.agent_type.value,
                            agent_name=self._agent_display_name(ao.agent_type),
                            content=ao.content,
                            success=ao.success,
                        )
                        for ao in agent_outputs_structured
                    ],
                )
                synth_result = await self._synthesis_agent.synthesize(synth_input)
                combined = synth_result.content
                logger.info(
                    f"SynthesisAgent 综合完成 (agents={len(agent_outputs_structured)}, "
                    f"conflicts={len(synth_result.conflicts)})"
                )
            except Exception as ex:
                logger.error(f"SynthesisAgent 综合失败: {ex}，降级为拼接")
                combined = self._fallback_combine(agent_outputs)
        else:
            combined = self._fallback_combine(agent_outputs)

        escalated = any(isinstance(r, AgentResponse) and r.escalate for r in responses)

        return OrchestratorResult(
            request_id=req.request_id,
            response=combined,
            agent_type=agent_types[0],
            intent=req.intent,
            escalated=escalated,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_outputs=agent_outputs,
            react_traces=self._agent_traces(agent_outputs),
            reasoning_content=_join_reasoning_parts(
                r.reasoning_content for r in agent_outputs if isinstance(r, AgentResponse)
            ),
        )

    # ── 路由逻辑 ──────────────────────────────────────────────────────────────

    def _route(self, intent: Optional[IntentCategory], urgency: Optional[UrgencyLevel]) -> AgentType:
        """
        三层路由决策：
          1. 意图映射
          2. 紧急度覆盖（CRITICAL 直接升级）
          3. 默认 GENERAL
        """
        if urgency == UrgencyLevel.CRITICAL:
            return AgentType.ESCALATION

        if intent and intent in self._INTENT_ROUTING:
            target = self._INTENT_ROUTING[intent]
            if self._agent_type_available(target):
                return target

        return AgentType.GENERAL

    def _agent_type_available(self, agent_type: AgentType) -> bool:
        """Return whether an agent type can be executed in the current pool mode."""
        if self._model_registry is not None:
            return agent_type in getattr(self, "_agent_classes", {})
        return bool(self._pool.get(agent_type))

    def _collaboration_targets(self, req: Request) -> List[AgentType]:
        """
        判断是否需要多个 Agent 并行协作。

        意图识别通常只返回一个主意图；这里用文档处理关键词补充检测复合问题，
        例如"接口文档字段不一致且存在合同风险"需要分析和审校 Agent 同时处理。
        """
        msg = req.message.lower()
        targets: List[AgentType] = []

        technical_kws = ["接口", "api", "字段", "部署", "配置", "error", "500", "401", "技术文档"]
        review_kws = ["纠错", "错别字", "病句", "格式", "润色", "语法", "标点", "排版", "改写", "表达不清"]
        risk_review_kws = ["风险", "合同", "条款", "制度", "验收", "合规", "责任", "违约", "赔偿"]
        has_text_technical_signal = any(kw in msg for kw in technical_kws)
        has_risk_review_signal = any(kw in msg for kw in risk_review_kws)
        has_technical_signal = has_text_technical_signal or (
            req.intent == IntentCategory.TECHNICAL and not has_risk_review_signal
        )

        if has_technical_signal:
            targets.append(AgentType.TECHNICAL)
        if (
            req.intent in (IntentCategory.REVIEW, IntentCategory.PERMISSION)
            or any(kw in msg for kw in review_kws)
            or has_risk_review_signal
        ):
            targets.append(AgentType.REVIEW)

        # 保持顺序去重，并只返回当前有实例的 Agent 类型。
        deduped = list(dict.fromkeys(targets))
        return [agent_type for agent_type in deduped if self._agent_type_available(agent_type)]

    def _best_agent(self, agent_type: AgentType) -> Optional[BaseAgent]:
        """
        性能路由：从同类 Agent 中选 routing_score() 最高的。
        这是"基于在线表现动态调整路由"的核心。
        """
        if self._model_registry is not None:
            logger.warning("_best_agent 在新模型池下不支持，请用 _get_or_create_agent")
            return None
        agents = self._pool.get(agent_type, [])  # type: ignore
        if not agents:
            return None
        return max(agents, key=lambda a: a.stats.routing_score())

    def _get_agent(self, agent_type: AgentType) -> Optional[BaseAgent]:
        """从两种池模式中获取指定类型的 Agent 实例。

        有 model_registry 时从 _agent_classes 懒创建；
        无 model_registry 时通过 _best_agent 获取。
        """
        if self._model_registry is not None:
            # 新池：懒创建
            agent_cls = self._agent_classes.get(agent_type)
            if agent_cls is None:
                return None
            try:
                default_cfg = self._model_registry.get_default()
                model = getattr(default_cfg, "model_name", self._model)
                client = self._client
            except Exception:
                model = self._model
                client = self._client
            key = (agent_type.value, model)
            if key not in self._pool:
                inst = agent_cls(client, model)
                if self._tool_manager is not None:
                    inst.inject_tool_manager(self._tool_manager)
                self._pool[key] = inst
            return self._pool[key]
        # 旧池
        return self._best_agent(agent_type)

    async def _execute(
        self,
        req: Request,
        agent_type: AgentType,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> AgentResponse:
        """执行 Agent，失败时降级到 GeneralAgent。

        Phase B-2 改造：有 model_registry 时按请求模型选择 Agent。
        """
        model_name = getattr(req, 'model', None) or self._model

        if self._model_registry is not None:
            if on_thought_delta or on_answer_delta:
                return await self._execute_with_fallback(
                    req,
                    agent_type,
                    model_name,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            return await self._execute_with_fallback(
                req,
                agent_type,
                model_name,
            )
        else:
            # ── 旧路径：使用 _best_agent + 一维池（完全向后兼容）──
            agent = self._best_agent(agent_type)
            if agent is None:
                agent = self._best_agent(AgentType.GENERAL)
            if agent is None:
                return AgentResponse(
                    agent_type=AgentType.GENERAL,
                    content="服务暂时不可用，请稍后重试。",
                    success=False,
                )

            if on_thought_delta or on_answer_delta:
                response = await agent.handle(
                    req,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            else:
                response = await agent.handle(req)

            if getattr(response, "interrupted", None) is not None:
                return response

            if not response.success and agent_type != AgentType.GENERAL:
                logger.warning(f"{agent_type.value} 失败，降级到 GeneralAgent")
                fallback = self._best_agent(AgentType.GENERAL)
                if fallback:
                    if on_thought_delta or on_answer_delta:
                        response = await fallback.handle(
                            req,
                            on_thought_delta=on_thought_delta,
                            on_answer_delta=on_answer_delta,
                        )
                    else:
                        response = await fallback.handle(req)

            return response

    async def _execute_with_fallback(
        self,
        req: Request,
        agent_type: AgentType,
        model_name: str,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> AgentResponse:
        """执行 Agent，模型失败时按降级链切换模型。"""
        fallback_chain = self._build_fallback_chain(req, model_name)
        last_response: Optional[AgentResponse] = None

        for candidate_model in fallback_chain:
            if (
                getattr(req, "allow_model_fallback", True)
                and self._model_registry
                and self._model_registry.is_circuit_open(candidate_model)
            ):
                logger.info("模型 %s 熔断中，跳过", candidate_model)
                continue

            original_model = getattr(req, "model", None)
            original_cfg = getattr(req, "model_config", None)
            req.model = candidate_model
            if self._model_registry:
                req.model_config = self._model_registry.get(candidate_model)

            if self._accepts_stream_callbacks(self._execute_once):
                if on_thought_delta or on_answer_delta:
                    response = await self._execute_once(
                        req,
                        agent_type,
                        candidate_model,
                        on_thought_delta=on_thought_delta,
                        on_answer_delta=on_answer_delta,
                    )
                else:
                    response = await self._execute_once(req, agent_type, candidate_model)
            else:
                response = await self._execute_once(req, agent_type, candidate_model)
            last_response = response

            if getattr(response, "interrupted", None) is not None:
                return response

            if response.success:
                if self._model_registry:
                    self._model_registry.record_success(candidate_model)
                if candidate_model != model_name:
                    logger.warning("模型降级成功: %s -> %s", model_name, candidate_model)
                    req.route_trace["model_fallback"] = {
                        "from": model_name,
                        "to": candidate_model,
                        "reason": req.route_trace.get("last_model_error_type", "unknown"),
                    }
                req.route_trace["model_used"] = candidate_model
                return response

            error_type = self._classify_model_error(response.error)
            req.route_trace["last_model_error_type"] = error_type
            req.route_trace["last_model_error"] = response.error
            if self._model_registry:
                self._model_registry.record_failure(candidate_model, response.error or "unknown")

            if not self._is_retryable_model_error(error_type):
                req.model = original_model
                req.model_config = original_cfg
                return response

        if last_response is not None:
            return last_response
        return AgentResponse(
            agent_type=AgentType.GENERAL,
            content="服务暂时不可用，请稍后重试。",
            success=False,
            error="所有模型均不可用或处于熔断状态",
        )

    async def _execute_once(
        self,
        req: Request,
        agent_type: AgentType,
        model_name: str,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> AgentResponse:
        """使用指定模型执行一次，保留同模型 AgentType -> General 降级。"""
        agent = self._get_or_create_agent(agent_type, model_name)
        if on_thought_delta or on_answer_delta:
            response = await agent.handle(
                req,
                on_thought_delta=on_thought_delta,
                on_answer_delta=on_answer_delta,
            )
        else:
            response = await agent.handle(req)

        if getattr(response, "interrupted", None) is not None:
            return response

        if not response.success and agent_type != AgentType.GENERAL:
            logger.warning(
                "%s 失败，降级到 GeneralAgent（模型: %s）",
                agent_type.value,
                model_name,
            )
            fallback = self._get_or_create_agent(AgentType.GENERAL, model_name)
            if on_thought_delta or on_answer_delta:
                response = await fallback.handle(
                    req,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            else:
                response = await fallback.handle(req)

        return response

    def _build_fallback_chain(self, req: Request, model_name: str) -> List[str]:
        """构建模型降级链：Auto 决策链优先，其次同 provider/同能力/默认模型。"""
        chain: List[str] = [model_name]
        if not getattr(req, "allow_model_fallback", True):
            return chain
        route = req.route_trace.get("model_route", {}) if getattr(req, "route_trace", None) is not None else {}
        for name in route.get("fallback_chain") or []:
            if name and name not in chain:
                chain.append(name)
        for name in self._build_registry_fallback_chain(model_name):
            if name and name not in chain:
                chain.append(name)
        return chain

    def _build_registry_fallback_chain(self, model_name: str) -> List[str]:
        """从 ModelRegistry 构建默认降级链。"""
        if self._model_registry is None:
            return [model_name]
        model = self._model_registry.get(model_name)
        default = self._model_registry.get_default().name
        if model is None:
            return [model_name, default] if model_name != default else [default]

        chain = [model_name]
        models = self._model_registry.list_all()
        same_provider = [
            m.name for m in models
            if m.name != model_name and m.provider == model.provider
        ]
        shared_caps = [
            m.name for m in models
            if m.name != model_name
            and m.name not in same_provider
            and set(m.capabilities) & set(model.capabilities)
        ]
        for name in same_provider + shared_caps + [default]:
            if name not in chain:
                chain.append(name)
        return chain

    @staticmethod
    def _classify_model_error(error: Optional[str]) -> str:
        text = (error or "").lower()
        if any(marker in text for marker in ("401", "403", "auth", "unauthorized", "api key", "permission")):
            return "auth"
        if any(marker in text for marker in ("quota", "credit", "balance", "insufficient")):
            return "quota"
        if any(marker in text for marker in ("429", "rate limit", "too many requests")):
            return "rate_limit"
        if any(marker in text for marker in ("context_length", "context length", "prompt_too_long", "maximum context", "too many tokens")):
            return "context_length_exceeded"
        if any(marker in text for marker in ("timeout", "timed out", "readtimeout")):
            return "timeout"
        if any(marker in text for marker in ("500", "502", "503", "504", "5xx", "retryable")):
            return "provider_5xx"
        return "unknown"

    @staticmethod
    def _is_retryable_model_error(error_type: str) -> bool:
        return error_type in {
            "auth",
            "timeout",
            "rate_limit",
            "context_length_exceeded",
            "provider_5xx",
            "unknown",
        }

    # ── Phase B-2: 二维池 Agent 获取/创建 ──────────────────────────────────

    def _get_or_create_agent(self, agent_type: AgentType, model_name: str) -> BaseAgent:
        """按 (type, model) 获取或创建 Agent。

        向后兼容：model_registry 为 None 时回退到 _best_agent() 旧逻辑。
        """
        if self._model_registry is None:
            return self._best_agent(agent_type)  # type: ignore

        key = (agent_type, model_name)
        if key not in self._pool:
            model_cfg = self._model_registry.get(model_name)
            if not model_cfg:
                model_cfg = self._model_registry.get_default()
            from core.llm_client import AsyncLLMClient as _AsyncLLMClient

            # ── 构建 provider 专属默认参数 ──
            default_params: Dict[str, Any] = {}
            if getattr(model_cfg, 'provider', '') == "glm":
                # GLM-5.1 推荐启用 thinking 模式，提升推理质量
                default_params["thinking"] = {"type": "enabled"}

            client = _AsyncLLMClient(
                api_key=model_cfg.api_key,
                base_url=model_cfg.base_url,
                default_params=default_params,
                api_type=getattr(model_cfg, "api_type", "openai"),
            )
            agent_cls = self._agent_classes.get(agent_type, GeneralAgent)
            agent = self._construct_agent(
                agent_cls,
                client,
                model_cfg.model_id,
                getattr(self, "_prompt_registry", None),
            )
            if self._tool_manager is not None:
                agent.inject_tool_manager(self._tool_manager)
            for event, handler in getattr(self, "_middleware_registrations", []):
                self._apply_middleware_to_agent(agent, event, handler)
            self._pool[key] = agent
        return self._pool[key]

    # ── Phase 1: Critic 审查-修订闭环 ─────────────────────────────────────────

    # R-SR03: 质量评分（模块级常量 + 纯函数）
    @staticmethod
    def _compute_quality_score(result: Any) -> float:
        """计算 CriticResult 的质量评分。"""
        _SEVERITY_WEIGHTS = {"high": 3.0, "medium": 1.0, "low": 0.5}
        _BASE_SCORE = 10.0
        penalty = sum(_SEVERITY_WEIGHTS.get(i.severity, 0) for i in (result.issues or []))
        confidence_penalty = (1.0 - result.confidence) * 2.0 if getattr(result, 'confidence', None) else 0
        score = _BASE_SCORE - penalty - confidence_penalty
        return max(0.0, score)

    async def _review_and_revise(
        self,
        req: Request,
        agent_type: AgentType,
        evidence_chunks: Optional[List[str]] = None,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> AgentResponse:
        """带 Critic 审查的 Agent 执行。

        流程: Agent.handle() → Critic.review() → [修订] → Critic.review() → ...

        保护机制:
          - CRITIC_MAX_REVISIONS: 单次请求内最多修订次数（默认 2）
          - CRITIC_CONSECUTIVE_FAIL: 跨请求熔断阈值（默认 3）
          - 熔断后自动设置 self._critic.disabled，跳过后续审查
        """
        # 跳过条件检查
        if getattr(req, "disable_critic", False) or not self._critic_enabled or self._critic is None:
            if on_thought_delta or on_answer_delta:
                return await self._execute(
                    req,
                    agent_type,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            return await self._execute(
                req,
                agent_type,
            )

        intent_str = req.intent.value if req.intent else ""
        if hasattr(self, '_should_skip_critic') and self._should_skip_critic(req.message, intent_str):
            logger.debug(f"跳过 Critic 审查: message={req.message[:30]}...")
            if on_thought_delta or on_answer_delta:
                return await self._execute(
                    req,
                    agent_type,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )
            return await self._execute(
                req,
                agent_type,
            )

        # 首次执行
        response = await self._execute(req, agent_type)

        # R-SR03: 版本跟踪
        REVISION_STRATEGY = os.getenv("CRITIC_REVISION_STRATEGY", "latest")
        revisions: List[tuple] = []  # (response, result, score)

        # R-MACI05: 若 evidence_chunks 为空，从 Agent ReAct tool trace 提取文档证据
        chunks = list(evidence_chunks) if evidence_chunks else []
        if not chunks and hasattr(response, "react_traces") and response.react_traces:
            extracted = self._extract_evidence_from_react_trace(response.react_traces)
            if extracted:
                chunks = extracted
                logger.info(
                    f"Critic evidence extracted from ReAct trace: {len(chunks)} chunks "
                    f"(evidence_source=react_tool)"
                )
                # 记录 evidence 来源到 route_trace
                route_trace = getattr(req, "route_trace", None)
                if isinstance(route_trace, dict):
                    route_trace.setdefault("evidence", {})["source"] = "react_tool"
                    route_trace["evidence"]["chunk_count"] = len(chunks)
            else:
                logger.debug("Critic: no evidence from ReAct trace (evidence_source=none)")
                route_trace = getattr(req, "route_trace", None)
                if isinstance(route_trace, dict):
                    route_trace.setdefault("evidence", {})["source"] = "none"
        elif chunks:
            route_trace = getattr(req, "route_trace", None)
            if isinstance(route_trace, dict):
                route_trace.setdefault("evidence", {})["source"] = "pre_search"
                route_trace["evidence"]["chunk_count"] = len(chunks)

        for attempt in range(CRITIC_MAX_REVISIONS):
            # Critic 审查
            agent_ctx = req.context or ""
            try:
                self._record_component_prompt_trace(req, "critic", self._critic)
                result = await self._critic.review(
                    question=req.message,
                    answer=response.content,
                    evidence_chunks=chunks,
                    agent_used_context=agent_ctx,
                )
                # R-SR03: 记录版本评分
                score = self._compute_quality_score(result)
                revisions.append((response, result, score))
            except Exception as ex:
                logger.error(f"Critic 审查异常: {ex}，降级为通过")
                self._critic.consecutive_fail_count = 0
                break

            if result.passed:
                self._critic.consecutive_fail_count = 0
                logger.debug(f"Critic 审查通过 (confidence={result.confidence:.2f}, score={score:.1f})")
                break

            # 审查不通过 → 修订
            logger.warning(
                f"Critic 审查不通过 (attempt={attempt+1}/{CRITIC_MAX_REVISIONS}, "
                f"severity={result.severity}, issues={len(result.issues)})"
            )

            # 构建修订上下文
            issues_text = "\n".join(
                f"- [{i.dimension}] {i.detail}" for i in result.issues
            )
            revision_hint = (
                f"[审查反馈 - 请修正以下问题]\n{issues_text}\n\n"
                f"[原始问题]\n{req.message}"
            )
            revision_req = Request(
                message=revision_hint,
                user_id=req.user_id,
                conv_id=req.conv_id,
                context=req.context,
                history=req.history,
                intent=req.intent,
                urgency=req.urgency,
                request_id=req.request_id,
                answer_mode=req.answer_mode,
                scratchpad=req.scratchpad,
                route_trace=req.route_trace,
                model=req.model,
                model_config=req.model_config,
                allow_model_fallback=getattr(req, "allow_model_fallback", True),
                doc_id=req.doc_id,
                repo_root=getattr(req, "repo_root", None),
                permission_level=req.permission_level,
                web_search_enabled=req.web_search_enabled,
                disable_agent_tools=getattr(req, "disable_agent_tools", False),
                run_id=getattr(req, "run_id", ""),
                parent_execution_id=getattr(req, "execution_id", None),
                run_owner=False,
            )
            response = await self._execute(revision_req, agent_type)
        else:
            # 达到最大修订次数仍未通过
            self._critic.consecutive_fail_count += 1
            logger.warning(
                f"Critic 连续 {CRITIC_MAX_REVISIONS} 次修订不通过，escalate；"
                f"跨请求连续不通过计数: {self._critic.consecutive_fail_count}/{CRITIC_CONSECUTIVE_FAIL}"
            )
            if self._critic.consecutive_fail_count >= CRITIC_CONSECUTIVE_FAIL:
                logger.error(
                    f"Critic 跨请求连续 {self._critic.consecutive_fail_count} 次不通过，"
                    f"触发熔断：暂停审查直到人工恢复"
                )
                self.disable_critic()
            response.escalate = True

        # ── R-SR03: 回退择优（best_of 策略）──
        if REVISION_STRATEGY == "best_of" and len(revisions) >= 2:
            best_idx = max(range(len(revisions)), key=lambda i: revisions[i][2])
            best_score = revisions[best_idx][2]
            latest_score = revisions[-1][2]
            if best_score - latest_score > 1.0:
                logger.warning(
                    "Critic 修正回退: best=v%d(score=%.1f), latest=v%d(score=%.1f)",
                    best_idx + 1, best_score, len(revisions), latest_score,
                )
                response = revisions[best_idx][0]
                response.revision_regressed = True
                response.revision_best_version = best_idx + 1
                response.revision_total_versions = len(revisions) + (0 if result.passed else 1)

        return response

    @staticmethod
    def _extract_evidence_from_react_trace(react_traces: list) -> List[str]:
        """从 Agent ReAct tool trace 中提取文档证据片段（R-MACI05）。

        只提取 doc_search / document_knowledge_base_search 等文档检索工具的
        返回值中实际被 AgentOutput.content 引用的 chunk 子集。
        不把 Agent 中间探索性检索的所有结果都当作证据。
        """
        chunks = []
        # 常见的文档检索工具名
        doc_tool_patterns = ("doc_search", "document_search", "knowledge_base", "rag_search")

        for trace_item in react_traces:
            if not isinstance(trace_item, dict):
                continue
            tool_name = trace_item.get("tool_name", "")
            # 只处理文档检索工具
            if not any(p in tool_name.lower() for p in doc_tool_patterns):
                continue

            result = trace_item.get("result", trace_item.get("observation", ""))
            if isinstance(result, str) and result.strip():
                # 按段落切分，每个非空段落作为一个 evidence chunk
                paras = [p.strip() for p in result.split("\n\n") if p.strip()]
                for para in paras:
                    if len(para) > 50:  # 过滤过短的片段
                        chunks.append(para[:1000])  # 每个 chunk 最多 1000 字符
            elif isinstance(result, list):
                for item in result:
                    if isinstance(item, dict):
                        text = item.get("content", item.get("text", str(item)))
                    else:
                        text = str(item)
                    if len(text) > 50:
                        chunks.append(text[:1000])

        # 去重并限制数量
        seen = set()
        unique_chunks = []
        for c in chunks:
            key = c[:100]
            if key not in seen:
                seen.add(key)
                unique_chunks.append(c)
        return unique_chunks[:10]  # 最多 10 条证据

    # ── Phase 1: Supervisor 增强的 run() ───────────────────────────────────────

    async def _execute_run(
        self,
        req: Request,
        use_supervisor: bool = False,
        evidence_chunks: Optional[List[str]] = None,
        cancel_event: Optional[asyncio.Event] = None,
        allow_parallel: bool = True,
        synthesize_parallel: bool = False,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> OrchestratorResult:
        """
        处理一次请求的完整流程。

        Phase 1 增强（按优先级）:
          1. use_supervisor=True → Supervisor 分解 → DAG 执行
          2. 关键词协作检测 → 并行执行
          3. 单 Agent 执行 → Critic 审查
        """
        t0 = time.monotonic()

        # 1. 意图识别（如果调用方已识别则跳过）
        if req.intent is None:
            intent_result = await self._intent_recognizer.recognize(req.message, history=req.history)
            req.intent  = intent_result.intent
            req.urgency = intent_result.urgency
            req._intent_result = intent_result  # R-RF06: 保留完整意图结果供后续追问使用
        else:
            intent_result = getattr(req, '_intent_result', None)

        # 2. Supervisor 路径（LLM 任务分解 + DAG 执行）
        # Phase 1: use_supervisor=True 时不再检查 _supervisor_enabled（由 Router 按需创建）
        if use_supervisor and self._supervisor:
            return await self._run_with_supervisor(
                req,
                t0,
                cancel_event,
                evidence_chunks=evidence_chunks,
            )

        # 3. 复杂问题自动并行协作
        collaboration = self._collaboration_targets(req)
        if allow_parallel and len(collaboration) > 1:
            return await self.run_parallel(req, collaboration, synthesize=synthesize_parallel)

        # 4. 路由 + 单 Agent 执行（含 Critic 审查）
        if len(collaboration) == 1:
            agent_type = collaboration[0]
        else:
            agent_type = self._route(req.intent, req.urgency)
            if agent_type == AgentType.GENERAL and collaboration:
                agent_type = collaboration[0]
        if on_thought_delta or on_answer_delta:
            response = await self._review_and_revise(
                req,
                agent_type,
                evidence_chunks,
                on_thought_delta=on_thought_delta,
                on_answer_delta=on_answer_delta,
            )
        else:
            response = await self._review_and_revise(req, agent_type, evidence_chunks)

        # 5. 升级检查
        if getattr(response, "interrupted", None) is not None:
            return OrchestratorResult(
                request_id=req.request_id,
                response=response.content,
                agent_type=response.agent_type,
                intent=req.intent,
                latency_ms=(time.monotonic() - t0) * 1000,
                agent_outputs=[response],
                react_traces=response.react_traces,
                reasoning_content=response.reasoning_content,
                interrupted=response.interrupted,
            )

        # 5. 升级检查
        escalated = False
        if response.escalate or req.urgency == UrgencyLevel.CRITICAL or req.intent == IntentCategory.ESCALATION:
            escalated = True
            logger.warning(f"请求 {req.request_id} 触发升级: urgency={req.urgency}")

        return OrchestratorResult(
            request_id=req.request_id,
            response=response.content,
            agent_type=response.agent_type,
            intent=req.intent,
            escalated=escalated,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_outputs=[response],
            react_traces=response.react_traces,   # Phase 1: 透传 ReAct 步骤到 API 层
            reasoning_content=response.reasoning_content,
            clarification=intent_result.clarification if intent_result else (response.clarification if hasattr(response, 'clarification') and response.clarification else None),  # R-RF06 + R-TRS03
        )

    async def run(
        self,
        req: Request,
        use_supervisor: bool = False,
        evidence_chunks: Optional[List[str]] = None,
        cancel_event: Optional[asyncio.Event] = None,
        allow_parallel: bool = True,
        synthesize_parallel: bool = False,
        *,
        on_thought_delta: DeltaCallback = None,
        on_answer_delta: DeltaCallback = None,
    ) -> OrchestratorResult:
        """Execute one request through the canonical Harness lifecycle."""
        owns_active = not req.run_id or req.run_id not in self._active_runs
        active = self._prepare_run(req, cancel_event)
        try:
            if active.cancel_event.is_set():
                raise asyncio.CancelledError(f"run {req.run_id} cancelled before execution")
            result = await self._execute_run(
                req,
                use_supervisor=use_supervisor,
                evidence_chunks=evidence_chunks,
                cancel_event=active.cancel_event,
                allow_parallel=allow_parallel,
                synthesize_parallel=synthesize_parallel,
                on_thought_delta=on_thought_delta,
                on_answer_delta=on_answer_delta,
            )
            result.run_id = result.run_id or req.run_id
            active.status = (
                HarnessRunStatus.INTERRUPTED
                if result.interrupted is not None
                else HarnessRunStatus.COMPLETED
            )
            return result
        except asyncio.CancelledError:
            active.status = HarnessRunStatus.CANCEL_REQUESTED
            raise
        except Exception:
            active.status = HarnessRunStatus.FAILED
            raise
        finally:
            if owns_active:
                self._active_runs.pop(req.run_id, None)

    async def run_stream(self, req: Request, **kwargs: Any):
        """Yield callback-backed terminal events through the same run contract."""
        result = await self.run(req, **kwargs)
        yield {
            "event": "run.completed" if result.interrupted is None else "run.interrupted",
            "run_id": result.run_id,
            "request_id": result.request_id,
            "response": result.response,
        }

    async def _run_with_supervisor(
        self,
        req: Request,
        t0: float,
        cancel_event: Optional[asyncio.Event] = None,
        *,
        evidence_chunks: Optional[List[str]] = None,
    ) -> OrchestratorResult:
        """Supervisor 分解 → DAG 执行的完整流程。"""
        # 分解任务
        self._record_component_prompt_trace(req, "supervisor", self._supervisor)
        plan = await self._supervisor.decompose(req.message)

        if not plan.needs_decomposition:
            # Supervisor 判断无需分解 → 降级到正常单 Agent 流程
            logger.info("Supervisor 判断无需分解，降级到单 Agent 流程")
            agent_type = self._route(req.intent, req.urgency)
            response = await self._review_and_revise(req, agent_type, evidence_chunks)
            intent_result = getattr(req, '_intent_result', None)
            return OrchestratorResult(
                request_id=req.request_id,
                response=response.content,
                agent_type=response.agent_type,
                intent=req.intent,
                escalated=response.escalate,
                latency_ms=(time.monotonic() - t0) * 1000,
                agent_outputs=[response],
                react_traces=response.react_traces,
                reasoning_content=response.reasoning_content,
                clarification=intent_result.clarification if intent_result else None,
                interrupted=getattr(response, "interrupted", None),
            )

        # 执行 DAG
        logger.info(
            f"Supervisor 分解: {len(plan.tasks)} 个子任务, "
            f"strategy={plan.strategy}"
        )
        dag_result = await self._dag_executor.execute(
            plan,
            self,
            cancel_event,
            execution_mode=os.getenv("AGENT_HARNESS_DAG_EXECUTION_MODE", "inline"),
            parent_request=req,
        )

        if dag_result.waiting_human:
            interrupted_output = next(
                (
                    result.response
                    for result in dag_result.results
                    if result.response is not None
                    and getattr(result.response, "interrupted", None) is not None
                ),
                None,
            )
            return OrchestratorResult(
                request_id=req.request_id,
                response="Execution is waiting for human review.",
                agent_type=AgentType.GENERAL,
                intent=req.intent,
                latency_ms=(time.monotonic() - t0) * 1000,
                agent_outputs=[result.response for result in dag_result.results if result.response],
                interrupted=getattr(interrupted_output, "interrupted", None),
            )

        # 合并结果（R-SYN 增强）
        agent_outputs = []
        agent_outputs_structured = []
        for tr in dag_result.results:
            if tr.response:
                agent_outputs.append(tr.response)
                if tr.success and tr.response.success:
                    agent_outputs_structured.append(tr.response)

        if (
            self._synthesis_agent
            and self._synthesis_enabled
            and len(agent_outputs_structured) > 1
        ):
            try:
                from agents.synthesis_agent import SynthesisInput, AgentOutput
                synth_input = SynthesisInput(
                    question=req.message,
                    agent_outputs=[
                        AgentOutput(
                            agent_type=ao.agent_type.value,
                            agent_name=self._agent_display_name(ao.agent_type),
                            content=ao.content,
                            success=ao.success,
                        )
                        for ao in agent_outputs_structured
                    ],
                )
                synth_result = await self._synthesis_agent.synthesize(synth_input)
                combined = synth_result.content
                logger.info(
                    f"SynthesisAgent 综合完成 (DAG agents={len(agent_outputs_structured)}, "
                    f"conflicts={len(synth_result.conflicts)})"
                )
            except Exception as ex:
                logger.error(f"SynthesisAgent 综合失败: {ex}，降级为拼接")
                combined = self._fallback_combine(agent_outputs)
        else:
            combined = self._fallback_combine(agent_outputs)

        return OrchestratorResult(
            request_id=req.request_id,
            response=combined,
            agent_type=AgentType.GENERAL,
            intent=req.intent,
            escalated=False,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_outputs=agent_outputs,
            reasoning_content=_join_reasoning_parts(
                r.reasoning_content for r in agent_outputs if isinstance(r, AgentResponse)
            ),
            clarification=getattr(
                getattr(req, '_intent_result', None), 'clarification', None
            ),
        )

    # ── 统计（供 Monitor 读取）────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        result = {}
        if self._model_registry is not None:
            for (agent_type, model_name), agent in self._pool.items():
                key = f"{agent_type.value}:{model_name}"
                result[key] = {
                    "total":        agent.stats.total,
                    "success_rate": round(agent.stats.success_rate, 3),
                    "avg_ms":       round(agent.stats.avg_ms, 1),
                    "monitor_penalty": round(agent.stats.monitor_penalty, 3),
                    "routing_score": round(agent.stats.routing_score(), 3),
                }
            return result

        for agent_type, agents in self._pool.items():
            for i, agent in enumerate(agents):
                key = f"{agent_type.value}_{i}"
                result[key] = {
                    "total":        agent.stats.total,
                    "success_rate": round(agent.stats.success_rate, 3),
                    "avg_ms":       round(agent.stats.avg_ms, 1),
                    "monitor_penalty": round(agent.stats.monitor_penalty, 3),
                    "routing_score": round(agent.stats.routing_score(), 3),
                }
        return result

    def update_routing_penalties(self, penalties: Dict[str, float]) -> None:
        """
        接收 Monitor 的在线表现反馈，动态调整路由惩罚项。

        penalties 的 key 使用 get_stats() 中的 agent key，例如 technical_0。
        """
        if self._model_registry is not None:
            for (agent_type, model_name), agent in self._pool.items():
                key = f"{agent_type.value}:{model_name}"
                penalty = penalties.get(key, 0.0)
                agent.stats.monitor_penalty = min(max(penalty, 0.0), 0.9)
            return

        for agent_type, agents in self._pool.items():
            for i, agent in enumerate(agents):
                key = f"{agent_type.value}_{i}"
                penalty = penalties.get(key, 0.0)
                agent.stats.monitor_penalty = min(max(penalty, 0.0), 0.9)
