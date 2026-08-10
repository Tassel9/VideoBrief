# agents/supervisor_agent.py — LLM 驱动的任务分解与调度 Agent（R-MA02）
"""
SupervisorAgent — LLM 驱动的任务分解与调度。

职责边界（关键）：
- Supervisor 负责 Agent 间的任务分解和调度（"谁做什么"）
- 单个 Agent 内部仍使用 ReAct 循环做 Agent 内的工具调用（"怎么做"）
- 两层分工互不替代：Supervisor 不替代 ReAct planning，ReAct 不跨越 Agent 边界

DAGExecutor — 按拓扑排序执行 DAG 任务计划，支持：
- 并行执行无依赖任务
- 按 on_failure 策略处理上游失败（skip/retry/abort）
- cancel_event 中途取消
- 环检测
"""
import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Callable, TYPE_CHECKING

from core.llm_client import AsyncLLMClient
from agents.types import AgentType
from agents.json_utils import _safe_parse_json

if TYPE_CHECKING:
    from agents.harness import AgentHarness
    from agents.base import AgentResponse

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class SubTask:
    """单个子任务的描述。"""
    id: int
    agent: str             # Agent 类型名称: "general" | "technical" | "review"
    instruction: str       # 该子任务的具体指令
    mode: str = "react"    # "react" | "direct"
    depends_on: List[int] = field(default_factory=list)
    on_failure: str = "skip"  # "skip" | "retry" | "abort"
    acceptance_criteria: Optional[str] = None  # R-TG02: 可验证的完成标准


@dataclass
class TaskPlan:
    """Supervisor 输出的任务计划。"""
    tasks: List[SubTask]
    strategy: str = "sequential"  # "sequential" | "parallel" | "hybrid"
    needs_decomposition: bool = True
    raw_response: str = ""        # LLM 原始输出（调试用）

    @classmethod
    def from_dict(cls, data: dict) -> "TaskPlan":
        """从 LLM 输出的字典构建 TaskPlan。"""
        tasks_data = data.get("tasks", [])
        tasks = [
            SubTask(
                id=t.get("id", i + 1),
                agent=t.get("agent", "general"),
                instruction=t.get("instruction", ""),
                mode=t.get("mode", "react"),
                depends_on=t.get("depends_on", []),
                on_failure=t.get("on_failure", "skip"),
                acceptance_criteria=t.get("acceptance_criteria"),  # R-TG02: 允许 None
            )
            for i, t in enumerate(tasks_data)
        ]
        return cls(
            tasks=tasks,
            strategy=data.get("strategy", "sequential"),
            needs_decomposition=data.get("needs_decomposition", True),
        )

    def to_prompt_text(self) -> str:
        """将 TaskPlan 序列化为 LLM 可读的文本。"""
        lines = [f"策略: {self.strategy}"]
        for t in self.tasks:
            line = (
                f"  Task {t.id}: [{t.agent}] {t.instruction} "
                f"(mode={t.mode}, depends_on={t.depends_on}, on_failure={t.on_failure}"
            )
            if t.acceptance_criteria:  # R-TG02
                line += f", criteria={t.acceptance_criteria}"
            line += ")"
            lines.append(line)
        return "\n".join(lines)

    @classmethod
    def fallback_single_agent(cls, message: str) -> "TaskPlan":
        """降级方案：回退到单 Agent 模式。"""
        return cls(
            tasks=[SubTask(id=1, agent="general", instruction=message, mode="react")],
            strategy="sequential",
            needs_decomposition=False,
        )


class TaskResult:
    """单个子任务的执行结果。"""
    task_id: int
    agent_type: str
    response: Optional["AgentResponse"] = None
    success: bool = False
    error: Optional[str] = None
    cancelled: bool = False
    quality: dict = {}  # R-SR04: 质量审查结果
    waiting_human: bool = False

    def __init__(
        self,
        task_id: int,
        agent_type: str,
        response: Optional["AgentResponse"] = None,
        success: bool = False,
        error: Optional[str] = None,
        cancelled: bool = False,
        quality: Optional[dict] = None,  # R-SR04
        waiting_human: bool = False,
    ):
        self.task_id = task_id
        self.agent_type = agent_type
        self.response = response
        self.success = success
        self.error = error
        self.cancelled = cancelled
        self.quality = quality if quality is not None else {}
        self.waiting_human = waiting_human
    quality: dict = field(default_factory=dict)  # R-SR04: 质量审查结果


@dataclass
class DAGResult:
    """DAG 执行器的返回结果。"""
    results: List[TaskResult]
    success: bool
    total_tasks: int
    completed: int
    failed: int
    cancelled: int
    waiting_human: int = 0
    gate_ids: List[str] = field(default_factory=list)


# ── SupervisorAgent ───────────────────────────────────────────────────────────

class SupervisorAgent:
    """LLM 驱动的任务分解与调度 Agent。"""

    # 默认 system prompt（PromptRegistry 不可用时回退）
    DECOMPOSE_PROMPT = """你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

## 任务粒度规则（必须遵守）

1. **语义完整性**：每个子任务必须是一个完整的工作单元。
   ✅ 正确: "抽取文档A的关键技术指标"
   ❌ 错误: "打开文档A"（这是工具动作，不是规划层任务）
   ❌ 错误: "全面分析所有文档并给出建议"（目标过多，应拆分）

2. **工具边界**：如果一个子任务需要用不同类别的工具（检索 vs 分析 vs 审校），应拆分为独立子任务。
   ✅ 正确: Task1→technical"分析文档架构", Task2→review"检查格式错误"
   ❌ 错误: 一个 task 同时要求"分析架构并检查格式错误"

3. **可验证性**：每个 instruction 中应隐含判断标准，让执行者知道"怎样算完成"。
   ✅ 正确: "列出文档中不少于 3 个架构风险点，每个附原文引用"
   ❌ 错误: "看看文档有什么问题"（过于模糊，无法判断是否完成）

4. **失败代价**：涉及写操作、外部发送、审批提交的任务，拆成"准备→生成→校验→提交"阶段。
   ✅ 正确: Task1→"准备报告内容", Task2→"生成报告草稿", Task3→"校验格式和完整性", Task4→"确认提交"
   ❌ 错误: 一个 task 直接"生成报告并发送"

返回 JSON（仅 JSON，不要包含任何其他文本）：
{
  "needs_decomposition": true/false,
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "具体指令", "mode": "react", "depends_on": [], "on_failure": "skip", "acceptance_criteria": "怎样算完成（可选）"},
    {"id": 2, "agent": "review",    "instruction": "具体指令", "mode": "direct", "depends_on": [1], "on_failure": "abort"}
  ],
  "strategy": "sequential" | "parallel" | "hybrid"
}

mode 取值：
  - "react": Agent 收到 instruction 后走 ReAct 工具循环（检索文档、调用工具等），适合分析类任务
  - "direct": Agent 直接用 instruction 作为 prompt 生成回答（不调工具），适合格式化、简单总结

on_failure 取值：
  - "skip": 跳过下游依赖任务
  - "retry": 重试 1 次后跳过
  - "abort": 终止整个计划

acceptance_criteria 取值：可选字段，描述"怎样算完成这个子任务"。如果不填，执行者按 instruction 自行判断完成标准。

示例 1（单任务，语义完整无需拆分）：
用户请求: "总结这份文档"
{"needs_decomposition": false, "tasks": [{"id": 1, "agent": "general", "instruction": "用 3-5 个要点总结文档核心内容，每个要点附原文引用", "mode": "react", "depends_on": [], "on_failure": "skip", "acceptance_criteria": "输出 3-5 个要点，每个要点有原文引用"}], "strategy": "sequential"}

示例 2（跨工具边界，需要拆分）：
用户请求: "分析这份技术文档的架构，并检查其中的格式错误"
{"needs_decomposition": true, "tasks": [{"id": 1, "agent": "technical", "instruction": "分析文档架构，列出至少 3 个关键技术组件及其交互关系", "mode": "react", "depends_on": [], "on_failure": "skip"}, {"id": 2, "agent": "review", "instruction": "检查文档格式错误，列出发现的格式问题", "mode": "react", "depends_on": [], "on_failure": "skip"}], "strategy": "parallel"}

示例 3（高失败代价，需要分层拆分）：
用户请求: "生成项目总结报告并发送给团队"
{"needs_decomposition": true, "tasks": [{"id": 1, "agent": "technical", "instruction": "检索项目信息并准备报告内容大纲", "mode": "react", "depends_on": [], "on_failure": "abort"}, {"id": 2, "agent": "general", "instruction": "根据大纲生成报告草稿", "mode": "direct", "depends_on": [1], "on_failure": "retry"}, {"id": 3, "agent": "review", "instruction": "校验报告格式和内容完整性，确认无误", "mode": "direct", "depends_on": [2], "on_failure": "retry"}, {"id": 4, "agent": "general", "instruction": "确认校验通过后，提交发送", "mode": "direct", "depends_on": [3], "on_failure": "abort"}], "strategy": "sequential"}"""

    def __init__(
        self,
        client: AsyncLLMClient,
        model: str = "deepseek-v4-flash",
        *,
        prompt_registry: Optional[Any] = None,
        prompt_version: Optional[str] = None,
    ):
        self._client = client
        self._model = model
        self._prompt_registry = prompt_registry
        self._prompt_version = prompt_version
        self._prompt_selection: Optional[Any] = None
        self.decompose_prompt = self.DECOMPOSE_PROMPT
        self._load_registered_prompt()

    def set_prompt_registry(self, prompt_registry: Any, version: Optional[str] = None) -> None:
        """运行时注入 PromptRegistry，并刷新任务分解 prompt。"""
        self._prompt_registry = prompt_registry
        if version is not None:
            self._prompt_version = version
        self._load_registered_prompt()

    def _load_registered_prompt(self) -> None:
        if self._prompt_registry is None:
            return
        try:
            selection = self._prompt_registry.resolve("supervisor", self._prompt_version)
        except Exception as ex:
            logger.warning("Supervisor prompt registry load failed, using builtin prompt: %s", ex)
            return
        if selection.template:
            self._prompt_selection = selection
            self.decompose_prompt = selection.template

    def prompt_trace(self) -> Dict[str, str]:
        if self._prompt_selection is not None and hasattr(self._prompt_selection, "to_trace"):
            return self._prompt_selection.to_trace()
        return {
            "name": "supervisor",
            "version": "code",
            "requested_version": self._prompt_version or "code",
            "source": "supervisor_agent_class",
            "date": "",
            "changelog": "",
            "git_sha": "",
        }

    async def decompose(self, message: str) -> TaskPlan:
        """LLM 分解任务，返回 TaskPlan（含 DAG）。

        解析失败时降级回退到单 Agent 模式。
        """
        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=1024,
                system=self.decompose_prompt,
                messages=[{"role": "user", "content": f"用户请求: {message}"}],
            )
            raw = resp.content[0].text
        except Exception as ex:
            logger.error(f"Supervisor LLM 调用失败: {ex}，降级到单 Agent")
            plan = TaskPlan.fallback_single_agent(message)
            plan.raw_response = f"llm_error: {ex}"
            return plan

        try:
            data = _safe_parse_json(raw)
            plan = TaskPlan.from_dict(data)
            plan.raw_response = raw
        except (ValueError, KeyError) as ex:
            logger.warning(f"Supervisor JSON 解析失败，降级到快速路径: {ex}")
            plan = TaskPlan.fallback_single_agent(message)
            plan.raw_response = raw

        return plan

    async def revise_plan(
        self,
        original_plan: TaskPlan,
        completed_results: List[TaskResult],
    ) -> Optional[TaskPlan]:
        """基于已完成任务的结果，修订剩余计划。"""
        findings: List[str] = []
        for tr in completed_results:
            if tr.response and tr.response.success:
                findings.append(f"[{tr.task_id}] {tr.response.content[:300]}")

        if not findings:
            return None

        prompt = f"""原始计划:
{original_plan.to_prompt_text()}

已完成任务的结果:
{chr(10).join(findings)}

请判断剩余任务是否需要调整。如果需要，输出修订后的 JSON 计划（与原始格式相同）；
如果不需要，输出: {{"needs_revision": false}}"""

        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=1024, temperature=0.0,
                system="你是任务规划专家，根据中间结果判断是否需要调整后续计划。",
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            data = _safe_parse_json(raw)
            if data.get("needs_revision") is False:
                return None
            return TaskPlan.from_dict(data)
        except Exception as ex:
            logger.warning(f"revise_plan 失败: {ex}")
            return None


# ── DAGExecutor ───────────────────────────────────────────────────────────────

class DAGExecutor:
    """按拓扑排序执行 DAG 任务计划。

    支持：
    - 拓扑排序 + 环检测（有环则拒绝执行）
    - 无依赖任务并行执行
    - cancel_event 中途取消
    - 上游失败时按 on_failure 策略处理下游
    - mode="direct" 时跳过 ReAct 工具循环
    """

    def __init__(self, max_parallel: int = 4, execution_mode: str = "inline",
                 quality_gate: bool = False):  # R-SR04
        self._max_parallel = max_parallel
        self._execution_mode = execution_mode
        self._quality_gate = quality_gate
        self._semaphore: Optional[asyncio.Semaphore] = None  # 延迟初始化，避免无事件循环时报错

    async def execute(
        self,
        plan: TaskPlan,
        orchestrator: "AgentHarness",
        cancel_event: Optional[asyncio.Event] = None,
        checkpoint_callback: Optional[Callable] = None,
        *,
        execution_mode: Optional[str] = None,
        parent_request: Optional[Any] = None,
    ) -> DAGResult:
        """执行 TaskPlan，返回 DAGResult。

        Args:
            plan: Supervisor 输出的任务计划
            orchestrator: AgentHarness 实例，用于执行子任务
            cancel_event: 取消信号，设置后跳过剩余任务

        Returns:
            DAGResult: 包含所有子任务执行结果
        """
        if not plan.tasks:
            return DAGResult(results=[], success=True, total_tasks=0,
                             completed=0, failed=0, cancelled=0)

        # 1. 环检测
        if self._has_cycle(plan.tasks):
            logger.error("DAG 包含循环依赖，拒绝执行")
            return DAGResult(
                results=[], success=False, total_tasks=len(plan.tasks),
                completed=0, failed=len(plan.tasks), cancelled=0,
            )

        # 2. 拓扑排序
        try:
            sorted_ids = self._topological_sort(plan.tasks)
        except ValueError as ex:
            logger.error(f"DAG 拓扑排序失败: {ex}")
            return DAGResult(
                results=[], success=False, total_tasks=len(plan.tasks),
                completed=0, failed=len(plan.tasks), cancelled=0,
            )

        # 3. 按拓扑层级并行执行
        task_map = {t.id: t for t in plan.tasks}
        results: Dict[int, TaskResult] = {}
        abort_all = False

        # 按拓扑序分批执行（同一层无依赖的任务可并行）
        layers = self._topological_layers(plan.tasks, sorted_ids)

        for layer in layers:
            if cancel_event and cancel_event.is_set():
                logger.info("DAG 执行被取消")
                # 标记剩余未开始任务为 cancelled
                for tid in sorted_ids:
                    if tid not in results:
                        results[tid] = TaskResult(
                            task_id=tid, agent_type=task_map[tid].agent,
                            cancelled=True, success=False,
                        )
                break

            if abort_all:
                # 上游 abort → 剩余全部取消
                for tid in sorted_ids:
                    if tid not in results:
                        results[tid] = TaskResult(
                            task_id=tid, agent_type=task_map[tid].agent,
                            cancelled=True, success=False,
                        )
                break

            # 并行执行当前层的所有任务
            layer_tasks = []
            for tid in layer:
                task = task_map[tid]
                # 检查依赖是否都已满足且成功
                deps_failed = [
                    dep_id for dep_id in task.depends_on
                    if dep_id in results and not results[dep_id].success
                ]
                if deps_failed:
                    # 按 on_failure 策略处理
                    failed_task = results[deps_failed[0]]
                    upstream = task_map.get(deps_failed[0])
                    on_failure = (upstream.on_failure if upstream else "skip")
                    if on_failure == "abort":
                        results[tid] = TaskResult(
                            task_id=tid, agent_type=task.agent,
                            cancelled=True, success=False,
                            error=f"上游任务 {deps_failed[0]} 失败，策略=abort",
                        )
                        abort_all = True
                    else:
                        results[tid] = TaskResult(
                            task_id=tid, agent_type=task.agent,
                            cancelled=(on_failure == "skip"),
                            success=False,
                            error=f"上游任务 {deps_failed[0]} 失败，策略={on_failure}",
                        )
                    continue

                # 创建执行协程
                layer_tasks.append(self._execute_task(
                    tid, task, orchestrator, results, cancel_event,
                    execution_mode=execution_mode or self._execution_mode,
                    parent_request=parent_request,
                ))

            if layer_tasks:
                await asyncio.gather(*layer_tasks, return_exceptions=True)
                if checkpoint_callback is not None:
                    snapshot = {
                        "plan_tasks": [task.id for task in plan.tasks],
                        "results": {
                            task_id: {
                                "success": result.success,
                                "cancelled": result.cancelled,
                                "waiting_human": result.waiting_human,
                            }
                            for task_id, result in results.items()
                        },
                    }
                    callback_result = checkpoint_callback(snapshot)
                    if asyncio.iscoroutine(callback_result):
                        await callback_result

        # 4. 汇总结果
        all_results = [results.get(tid) for tid in sorted_ids if tid in results]
        completed = sum(1 for r in all_results if r.success)
        failed = sum(
            1 for r in all_results if not r.success and not r.cancelled and not r.waiting_human
        )
        cancelled = sum(1 for r in all_results if r.cancelled)
        waiting_human = sum(1 for r in all_results if r.waiting_human)
        gate_ids = [
            gate_id
            for result in all_results
            if result.response and getattr(result.response, "interrupted", None) is not None
            for gate_id in getattr(result.response.interrupted, "gate_ids", [])
        ]

        return DAGResult(
            results=all_results,
            success=(failed == 0 and waiting_human == 0 and not abort_all),
            total_tasks=len(plan.tasks),
            completed=completed,
            failed=failed,
            cancelled=cancelled,
            waiting_human=waiting_human,
            gate_ids=gate_ids,
        )

    @staticmethod
    def _agent_type_for_task(task: SubTask) -> AgentType:
        return {
            "general": AgentType.GENERAL,
            "technical": AgentType.TECHNICAL,
            "review": AgentType.REVIEW,
        }.get(task.agent, AgentType.GENERAL)

    @staticmethod
    def _profile_for_task(task: SubTask) -> str:
        return {
            "general": "research",
            "technical": "technical",
            "review": "review",
        }.get(task.agent, "research")

    @staticmethod
    def _upstream_context(task: SubTask, results: Dict[int, TaskResult]) -> Dict[str, Any]:
        parts: List[str] = []
        for dep_id in task.depends_on:
            dep = results.get(dep_id)
            if dep and dep.response:
                parts.append(f"[Task {dep_id} / {dep.agent_type}]\n{dep.response.content}")
        return {"context": "\n\n".join(parts)} if parts else {}

    async def _run_task_once(
        self,
        task: SubTask,
        orchestrator: "AgentHarness",
        results: Dict[int, TaskResult],
        *,
        execution_mode: str,
        parent_request: Optional[Any],
    ) -> "AgentResponse":
        agent_type = self._agent_type_for_task(task)
        if (execution_mode or "inline").lower() == "isolated":
            return await self._run_task_isolated(
                task,
                orchestrator,
                results,
                agent_type=agent_type,
                parent_request=parent_request,
            )

        from agents.base import Request

        req = Request(
            message=task.instruction,
            user_id="supervisor",
            conv_id="dag",
            tenant_id=getattr(parent_request, "tenant_id", "default"),
            run_id=getattr(parent_request, "run_id", ""),
            parent_execution_id=getattr(parent_request, "execution_id", None),
            run_owner=False,
        )
        return await orchestrator._execute(req, agent_type)

    async def _run_task_isolated(
        self,
        task: SubTask,
        orchestrator: "AgentHarness",
        results: Dict[int, TaskResult],
        *,
        agent_type: AgentType,
        parent_request: Optional[Any],
    ) -> "AgentResponse":
        from agents.base import AgentResponse
        from agents.subagent import spawn_subagent

        client = getattr(orchestrator, "_client", None)
        tool_manager = getattr(orchestrator, "_tool_manager", None)
        model = (
            getattr(parent_request, "model", None)
            or getattr(orchestrator, "_model", None)
            or ""
        )

        if client is None or tool_manager is None:
            return AgentResponse(
                agent_type=agent_type,
                content="子任务隔离执行失败：缺少 LLM client 或 tool_manager。",
                success=False,
                error="missing_client_or_tool_manager",
            )

        sub_result = await spawn_subagent(
            client=client,
            model=model,
            tool_manager=tool_manager,
            task=task.instruction,
            parent_request=parent_request,
            parent_context=self._upstream_context(task, results),
            profile=self._profile_for_task(task),
        )
        return AgentResponse(
            agent_type=agent_type,
            content=sub_result.content,
            success=sub_result.success,
            latency_ms=sub_result.latency_ms,
            error=sub_result.error,
            react_traces=sub_result.tool_traces,
        )

    async def _execute_task(
        self,
        task_id: int,
        task: SubTask,
        orchestrator: "AgentHarness",
        results: Dict[int, TaskResult],
        cancel_event: Optional[asyncio.Event],
        *,
        execution_mode: str = "inline",
        parent_request: Optional[Any] = None,
    ):
        """执行单个子任务。"""
        if cancel_event and cancel_event.is_set():
            results[task_id] = TaskResult(
                task_id=task_id, agent_type=task.agent,
                cancelled=True, success=False,
            )
            return

        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max_parallel)
        async with self._semaphore:
            try:
                response = await self._run_task_once(
                    task,
                    orchestrator,
                    results,
                    execution_mode=execution_mode,
                    parent_request=parent_request,
                )
                # R-SR04: quality_gate 检查（abort 级任务完成后自动触发 Critic 审查）
                qa_passed = True
                if (self._quality_gate
                        and task.on_failure == "abort"
                        and getattr(orchestrator, '_critic_enabled', False)
                        and response.success):
                    qa_passed = await self._run_quality_gate(task, response, orchestrator)
                    if not qa_passed:
                        logger.warning("质量门禁不通过，重做子任务 %d", task_id)
                        retry_response = await self._run_task_once(
                            task,
                            orchestrator,
                            results,
                            execution_mode=execution_mode,
                            parent_request=parent_request,
                        )
                        qa_passed = await self._run_quality_gate(task, retry_response, orchestrator)
                        if qa_passed:
                            response = retry_response
                        elif task.on_failure == "abort":
                            results[task_id] = TaskResult(
                                task_id=task_id, agent_type=task.agent,
                                success=False, error="quality_gate_failed_after_retry",
                                quality={"gate_passed": False},
                            )
                            return
                results[task_id] = TaskResult(
                    task_id=task_id,
                    agent_type=task.agent,
                    response=response,
                    success=response.success,
                    quality={"gate_passed": qa_passed},
                    waiting_human=getattr(response, "interrupted", None) is not None,
                )
                return
            except Exception as ex:
                logger.error(f"子任务 {task_id} ({task.agent}) 执行异常: {ex}")
                # 按 on_failure 策略
                if task.on_failure == "retry":
                    try:
                        response = await self._run_task_once(
                            task,
                            orchestrator,
                            results,
                            execution_mode=execution_mode,
                            parent_request=parent_request,
                        )
                        results[task_id] = TaskResult(
                            task_id=task_id, agent_type=task.agent,
                            response=response, success=response.success,
                        )
                        return
                    except Exception as retry_ex:
                        logger.error(f"子任务 {task_id} 重试也失败: {retry_ex}")

                results[task_id] = TaskResult(
                    task_id=task_id, agent_type=task.agent,
                    success=False, error=str(ex),
                )

    # ── R-SR04: 质量门禁 ──────────────────────────────────────────────────

    @staticmethod
    async def _run_quality_gate(task: SubTask, response: Any, orchestrator: Any) -> bool:
        """对子任务输出运行 Critic 质量审查。

        由于子任务没有独立的 evidence_chunks，暂时使用 response 内容做
        自洽性检查。完整的 Grounding 检查需要 DAG 层面传递证据上下文，
        留待后续迭代。
        """
        critic = getattr(orchestrator, '_critic', None)
        if critic is None:
            return True  # Critic 未启用 → 跳过
        try:
            content = response.content if hasattr(response, 'content') else str(response)
            result = await critic.review(
                question=task.instruction,
                answer=content,
                evidence_chunks=[],
            )
            return result.passed
        except Exception as ex:
            logger.warning("Quality gate check failed for task %d: %s", task.id, ex)
            return True  # 审查异常时不阻塞流程

    # ── 拓扑排序 ──────────────────────────────────────────────────────────

    @staticmethod
    def _has_cycle(tasks: List[SubTask]) -> bool:
        """检测 DAG 是否包含环路（DFS）。"""
        task_ids = {t.id for t in tasks}
        adj = {t.id: [d for d in t.depends_on if d in task_ids] for t in tasks}

        WHITE, GRAY, BLACK = 0, 1, 2
        color = {tid: WHITE for tid in task_ids}

        def dfs(node: int) -> bool:
            color[node] = GRAY
            for neighbor in adj.get(node, []):
                if color.get(neighbor) == GRAY:
                    return True  # 发现环路
                if color.get(neighbor) == WHITE:
                    if dfs(neighbor):
                        return True
            color[node] = BLACK
            return False

        for tid in task_ids:
            if color[tid] == WHITE:
                if dfs(tid):
                    return True
        return False

    @staticmethod
    def _topological_sort(tasks: List[SubTask]) -> List[int]:
        """拓扑排序（Kahn 算法），返回排序后的 task ID 列表。"""
        task_ids = {t.id for t in tasks}
        adj = {t.id: [] for t in tasks}
        in_degree = {t.id: 0 for t in tasks}

        for t in tasks:
            for dep in t.depends_on:
                if dep in task_ids:
                    adj[dep].append(t.id)
                    in_degree[t.id] = in_degree.get(t.id, 0) + 1

        queue = [tid for tid in task_ids if in_degree.get(tid, 0) == 0]
        result = []

        while queue:
            node = queue.pop(0)
            result.append(node)
            for neighbor in adj.get(node, []):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(result) != len(task_ids):
            raise ValueError(f"DAG 拓扑排序失败: 可能存在环路, sorted={result}, expected={len(task_ids)}")

        return result

    @staticmethod
    def _topological_layers(tasks: List[SubTask], sorted_ids: List[int]) -> List[List[int]]:
        """将拓扑排序结果分层，每层内的任务无相互依赖。"""
        task_map = {t.id: t for t in tasks}
        layers = []
        remaining = set(sorted_ids)

        while remaining:
            current_layer = []
            for tid in list(remaining):
                task = task_map[tid]
                deps_in_remaining = [d for d in task.depends_on if d in remaining]
                if not deps_in_remaining:
                    current_layer.append(tid)
            if not current_layer:
                # 不应出现（无环 DAG 每层至少一个）
                break
            for tid in current_layer:
                remaining.discard(tid)
            layers.append(current_layer)

        return layers
